"""视频生成后端公共基类。

提取所有云端视频生成后端的共同逻辑：
- httpx.Client 懒加载
- 异步轮询框架
- 视频下载
- 资源清理
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import socket
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

from src.tts.custom_voice_provider import validate_tts_endpoint_url
from src.utils.usage_tracker import record_media_usage
from src.videogen.video_generator import (
    ESTIMATED_I2V_COST_PER_SHOT_USD,
    VideoGenerator,
)

if TYPE_CHECKING:
    from src.videogen.video_generator import VideoResult

log = logging.getLogger("novel")

MAX_VIDEO_DOWNLOAD_BYTES: int = 200 * 1024 * 1024
MAX_VIDEO_DOWNLOAD_REDIRECTS: int = 3
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
_SENSITIVE_REDIRECT_HEADERS: frozenset[str] = frozenset(
    {"authorization", "proxy-authorization", "cookie"}
)


_IPV4_LOOPBACK_AND_RFC1918_NETS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
)
_IPV6_LOOPBACK_AND_PRIVATE_NETS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _is_private_or_loopback_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """精确匹配回环、RFC1918 内网与 IPv6 ULA/链路本地地址（不误杀 198.18.0.0/15 等代理 Fake-IP）。"""
    check_ip = getattr(ip_obj, "ipv4_mapped", None) or ip_obj
    if isinstance(check_ip, ipaddress.IPv4Address):
        return any(check_ip in net for net in _IPV4_LOOPBACK_AND_RFC1918_NETS)
    return any(check_ip in net for net in _IPV6_LOOPBACK_AND_PRIVATE_NETS)


def _is_private_or_loopback_host(hostname: str, port: int) -> bool:
    """判断主机名是否指向回环或 RFC1918 内网地址（离线不可解析域名视为非内网放行）。"""
    host = (hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True

    host_no_zone = host.split("%", 1)[0]
    try:
        ip_obj = ipaddress.ip_address(host_no_zone)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        return _is_private_or_loopback_ip(ip_obj)

    try:
        packed_v4 = socket.inet_aton(host)
    except OSError:
        packed_v4 = None
    if packed_v4 is not None:
        return _is_private_or_loopback_ip(ipaddress.IPv4Address(packed_v4))

    try:
        addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False

    for _family, _socktype, _proto, _canonname, sockaddr in addr_infos:
        resolved_str = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(resolved_str)
        except ValueError:
            continue
        if _is_private_or_loopback_ip(resolved_ip):
            return True
    return False


def _url_origin(url: str) -> tuple[str, str, int]:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    port = parsed.port or (443 if scheme == "https" else 80)
    return (scheme, host, port)


class BaseVideoBackend(VideoGenerator):
    """云端视频生成后端公共基类。

    子类需实现:
        _submit_task(prompt, image_path, duration) -> str (task_id)
        _query_task(task_id) -> dict  {"state": "completed"|"failed"|"processing", ...}
        _get_video_url(task_result) -> str
        _get_video_metadata(task_result) -> dict  {"duration": float, "width": int, "height": int}
    """

    PROVIDER_NAME: str | None = None

    def __init__(self, config: dict) -> None:
        self._client = None
        self._poll_interval: int = config.get("poll_interval", 10)
        self._poll_timeout: int = config.get("poll_timeout", 300)
        self._output_dir: Path = Path(config.get("output_dir", "videos"))
        self._provider_name: str = str(
            config.get("backend")
            or self.PROVIDER_NAME
            or self.__class__.__name__.replace("Backend", "").lower()
        )
        self._model_name: str = str(config.get("model") or "")
        self._project_id: str | None = config.get("project_id")
        unit_cost_raw = config.get("unit_cost_usd")
        self._unit_cost_usd: float = (
            float(unit_cost_raw)
            if unit_cost_raw is not None
            else float(ESTIMATED_I2V_COST_PER_SHOT_USD.get(self._provider_name, 0.25))
        )

    def _get_client(self):
        """懒加载 httpx.Client。"""
        if self._client is None:
            import httpx

            self._client = httpx.Client(timeout=120)
        return self._client

    def close(self) -> None:
        """关闭 HTTP 客户端连接。"""
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _poll_task(self, task_id: str) -> dict:
        """轮询任务状态直到完成或超时。

        Args:
            task_id: 视频生成任务 ID。

        Returns:
            完成状态的任务结果字典。

        Raises:
            RuntimeError: 视频生成失败。
            TimeoutError: 轮询超时。
        """
        deadline = time.time() + self._poll_timeout
        while time.time() < deadline:
            result = self._query_task(task_id)
            state = result.get("state", "")

            if state == "completed":
                log.info("视频生成完成: task_id=%s", task_id)
                return result
            if state == "failed":
                error = result.get("error", "unknown")
                raise RuntimeError(f"视频生成失败: {error} (task_id={task_id})")

            log.debug(
                "视频生成中: task_id=%s, state=%s, 等待 %ds...",
                task_id,
                state,
                self._poll_interval,
            )
            time.sleep(self._poll_interval)

        raise TimeoutError(
            f"视频生成超时 ({self._poll_timeout}s): task_id={task_id}"
        )

    @staticmethod
    def _is_same_origin(url_a: str, url_b: str) -> bool:
        try:
            return _url_origin(url_a) == _url_origin(url_b)
        except Exception:
            return False

    @staticmethod
    def _strip_sensitive_headers(headers: dict[str, str]) -> dict[str, str] | None:
        cleaned = {
            k: v
            for k, v in headers.items()
            if k.lower() not in _SENSITIVE_REDIRECT_HEADERS
        }
        return cleaned or None

    def _backend_allows_private_downloads(self) -> bool:
        """仅当当前后端显式配置了本地回环/内网 _base_url 时，才放行私网视频下载 URL。"""
        base_url = getattr(self, "_base_url", None)
        if not base_url or not str(base_url).strip():
            return False
        try:
            parsed = urlparse(str(base_url).strip())
            hostname = (parsed.hostname or "").strip().lower().rstrip(".")
            if not hostname:
                return False
            port = parsed.port or (443 if (parsed.scheme or "").lower() == "https" else 80)
            return _is_private_or_loopback_host(hostname, port)
        except Exception:
            return False

    def _validate_download_url(self, url: str) -> str:
        """校验视频下载 URL：复用 SSRF 校验，并对公网云端后端额外拦截回环/RFC1918 内网地址。"""
        safe_url = validate_tts_endpoint_url(url)
        if not self._backend_allows_private_downloads():
            parsed = urlparse(safe_url)
            hostname = (parsed.hostname or "").strip().lower().rstrip(".")
            port = parsed.port or (443 if (parsed.scheme or "").lower() == "https" else 80)
            if _is_private_or_loopback_host(hostname, port):
                raise ValueError(
                    f"禁止云端视频后端下载本地回环或内网地址: {hostname!r}"
                )
        return safe_url

    @staticmethod
    def _extract_redirect_url(resp: Any, current_url: str) -> str | None:
        status_code = getattr(resp, "status_code", None)
        if not isinstance(status_code, int) or status_code not in _REDIRECT_STATUS_CODES:
            return None
        headers = getattr(resp, "headers", None)
        location = None
        if headers is not None and hasattr(headers, "get"):
            location = headers.get("location") or headers.get("Location")
        if not location or not str(location).strip():
            raise ValueError(f"视频下载重定向缺少 Location 头 (HTTP {status_code})")
        return urljoin(current_url, str(location).strip())

    def _download_video(
        self,
        url: str,
        output_path: Path,
        *,
        headers: dict[str, str] | None = None,
    ) -> Path:
        """安全校验下载 URL（含逐跳有界重定向校验）并流式/原子落盘视频到本地文件，网络错误自动重试最多 3 次。

        Args:
            url: 视频下载 URL（先经 SSRF 校验，拦截云元数据/链路本地/非 http(s) 地址，以及云端后端指向回环/内网的地址）。
            output_path: 本地保存路径。
            headers: 可选请求头（跨源重定向时自动剥离 Authorization/Cookie 等敏感头）。

        Returns:
            保存后的文件路径。

        Raises:
            ValueError: 下载 URL/重定向触发安全拦截、重定向超限或文件体积超出上限。
            RuntimeError: 3 次重试后仍然下载失败。
        """
        safe_url = self._validate_download_url(url)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        client = self._get_client()
        last_exc: Exception | None = None

        is_httpx_client = type(client).__module__.startswith("httpx")
        use_stream = (
            is_httpx_client
            and getattr(type(client).get, "__module__", "").startswith("httpx")
            and "get" not in getattr(client, "__dict__", {})
            and callable(getattr(client, "stream", None))
        )

        for attempt in range(3):
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=output_path.parent,
                    prefix=f".{output_path.stem}_",
                    suffix=".tmp",
                    delete=False,
                ) as tf:
                    tmp_path = Path(tf.name)
                    total_bytes = 0
                    current_url = safe_url
                    cur_headers = dict(headers) if headers else None

                    for hop in range(MAX_VIDEO_DOWNLOAD_REDIRECTS + 1):
                        if use_stream:
                            with client.stream(
                                "GET",
                                current_url,
                                headers=cur_headers,
                                timeout=300,
                                follow_redirects=False,
                            ) as resp:
                                next_url = self._extract_redirect_url(resp, current_url)
                                if next_url is not None:
                                    if hop >= MAX_VIDEO_DOWNLOAD_REDIRECTS:
                                        raise ValueError(
                                            f"视频下载重定向次数超出安全上限 ({MAX_VIDEO_DOWNLOAD_REDIRECTS})"
                                        )
                                    validated_next = self._validate_download_url(next_url)
                                    if cur_headers and not self._is_same_origin(
                                        current_url, validated_next
                                    ):
                                        cur_headers = self._strip_sensitive_headers(
                                            cur_headers
                                        )
                                    current_url = validated_next
                                    continue

                                resp.raise_for_status()
                                self._check_content_length_header(resp)
                                for chunk in resp.iter_bytes(chunk_size=65536):
                                    if not chunk:
                                        continue
                                    total_bytes += len(chunk)
                                    if total_bytes > MAX_VIDEO_DOWNLOAD_BYTES:
                                        raise ValueError(
                                            f"视频文件体积超出安全上限 ({MAX_VIDEO_DOWNLOAD_BYTES} bytes)"
                                        )
                                    tf.write(chunk)
                                break
                        else:
                            req_kwargs: dict[str, Any] = {"timeout": 300}
                            if cur_headers:
                                req_kwargs["headers"] = cur_headers
                            if is_httpx_client:
                                req_kwargs["follow_redirects"] = False
                            resp = client.get(current_url, **req_kwargs)
                            next_url = self._extract_redirect_url(resp, current_url)
                            if next_url is not None:
                                if hop >= MAX_VIDEO_DOWNLOAD_REDIRECTS:
                                    raise ValueError(
                                        f"视频下载重定向次数超出安全上限 ({MAX_VIDEO_DOWNLOAD_REDIRECTS})"
                                    )
                                validated_next = self._validate_download_url(next_url)
                                if cur_headers and not self._is_same_origin(
                                    current_url, validated_next
                                ):
                                    cur_headers = self._strip_sensitive_headers(
                                        cur_headers
                                    )
                                current_url = validated_next
                                continue

                            resp.raise_for_status()
                            self._check_content_length_header(resp)
                            content = resp.content
                            total_bytes = len(content)
                            if total_bytes > MAX_VIDEO_DOWNLOAD_BYTES:
                                raise ValueError(
                                    f"视频文件体积超出安全上限 ({MAX_VIDEO_DOWNLOAD_BYTES} bytes)"
                                )
                            tf.write(content)
                            break

                os.replace(tmp_path, output_path)
                tmp_path = None
                log.debug("视频已下载: %s (%d bytes)", output_path, total_bytes)
                return output_path
            except ValueError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt < 2:
                    delay = 2 ** attempt
                    log.warning(
                        "视频下载失败，%ds 后重试 (%d/3): %s",
                        delay,
                        attempt + 1,
                        exc,
                    )
                    time.sleep(delay)
            finally:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)

        raise RuntimeError(f"视频下载失败 (3次重试): {last_exc}") from last_exc

    @staticmethod
    def _check_content_length_header(resp) -> None:
        headers = getattr(resp, "headers", None)
        if not headers or not hasattr(headers, "get"):
            return
        raw_len = headers.get("content-length") or headers.get("Content-Length")
        if raw_len is None:
            return
        try:
            length = int(raw_len)
        except (TypeError, ValueError):
            return
        if length > MAX_VIDEO_DOWNLOAD_BYTES:
            raise ValueError(
                f"视频文件体积超出安全上限 ({MAX_VIDEO_DOWNLOAD_BYTES} bytes)"
            )

    def generate(
        self, prompt: str, image_path: Path | None = None, duration: float = 5.0
    ) -> "VideoResult":
        """编排完整的视频生成流程：提交 -> 轮询 -> 安全下载 -> 记录 video 成本。"""
        from src.videogen.video_generator import VideoResult

        t0 = time.monotonic()
        log.info("提交视频生成任务: prompt=%s..., image=%s", prompt[:50], image_path)
        task_id = self._submit_task(prompt, image_path, duration)
        log.info("任务已提交: task_id=%s", task_id)

        task_result = self._poll_task(task_id)

        video_url = self._get_video_url(task_result)
        safe_task_stem = (
            re.sub(r"[^A-Za-z0-9._-]", "_", str(task_id or "")).strip("._") or "video"
        )
        out_root = self._output_dir.resolve()
        output_path = (out_root / f"{safe_task_stem}.mp4").resolve()
        if not output_path.is_relative_to(out_root) or output_path == out_root:
            raise ValueError(f"非法的视频输出路径 (task_id={task_id!r})")

        self._download_video(video_url, output_path)

        metadata = self._get_video_metadata(task_result)
        result = VideoResult(
            video_path=output_path,
            duration=metadata.get("duration", duration),
            width=metadata.get("width", 0),
            height=metadata.get("height", 0),
        )
        latency_ms = (time.monotonic() - t0) * 1000.0
        record_media_usage(
            category="video",
            provider=self._provider_name,
            model=self._model_name,
            units=1.0,
            cost_usd=self._unit_cost_usd,
            latency_ms=latency_ms,
            project_id=self._project_id,
            stage="storyboard_i2v",
            meta={"duration": result.duration, "has_image": image_path is not None},
        )
        return result

    # --- 子类必须实现的方法 ---

    def _submit_task(
        self, prompt: str, image_path: Path | None, duration: float
    ) -> str:
        """提交视频生成任务，返回 task_id。"""
        raise NotImplementedError

    def _query_task(self, task_id: str) -> dict:
        """查询任务状态，返回包含 'state' 字段的字典。

        state 取值: 'completed', 'failed', 'processing'
        """
        raise NotImplementedError

    def _get_video_url(self, task_result: dict) -> str:
        """从完成的任务结果中提取视频下载 URL。"""
        raise NotImplementedError

    def _get_video_metadata(self, task_result: dict) -> dict:
        """从完成的任务结果中提取视频元信息。

        Returns:
            {"duration": float, "width": int, "height": int}
        """
        raise NotImplementedError
