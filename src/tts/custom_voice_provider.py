"""自定义语音克隆 / 外部专业 TTS Provider（支持 OpenAI 兼容 / Fish Speech / CosyVoice）。

特性与安全边界：
1. 支持三种常见零样本语音克隆与外部 TTS 接口：
   - ``openai_compat``：OpenAI `/v1/audio/speech` 兼容协议（如 OpenAI TTS / Kokoro / ChatTTS-API / OneAPI）
   - ``fish_speech``：Fish Speech `/v1/tts` JSON 接口（支持 base64 参考音频零样本克隆或 reference_id）
   - ``cosyvoice``：CosyVoice `/inference_zero_shot` multipart 表单接口（支持 `prompt_wav` 零样本克隆）
2. 严格 SSRF 校验：仅允许 `http://` 与 `https://`，放行本地 `localhost` / `127.0.0.1` 等自托管语音服务，
   严格拦截云元数据与链路本地地址（`169.254.0.0/16`、`fe80::/10`、`metadata.google.internal` 等）。
3. 严格参考音频路径隔离：仅允许位于 `{novel_dir}/assets/` 目录内的受控音频文件，拦截 `..` 穿越与符号链接越权。
4. 失败优雅降级：任何网络/HTTP/响应异常仅记录清晰警告并返回 `False`，绝不中断有声广播剧主流程。
"""

from __future__ import annotations

import base64
import ipaddress
import logging
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from src.config_manager import load_config
from src.utils.usage_tracker import record_media_usage

log = logging.getLogger("tts.custom_voice_provider")

SUPPORTED_CUSTOM_TTS_PROVIDERS: tuple[str, ...] = (
    "openai_compat",
    "fish_speech",
    "cosyvoice",
)

ALLOWED_VOICE_REF_EXTENSIONS: set[str] = {
    ".wav",
    ".mp3",
    ".m4a",
    ".ogg",
    ".flac",
}

_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset(
    {
        "169.254.169.254",
        "169.254.170.2",
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "instance-data",
        "metadata.azure.internal",
    }
)

_IPV4_LINK_LOCAL_NET = ipaddress.ip_network("169.254.0.0/16")
_IPV6_LINK_LOCAL_NET = ipaddress.ip_network("fe80::/10")
_AWS_IPV6_IMDS_NET = ipaddress.ip_network("fd00:ec2::254/128")


# ---------------------------------------------------------------------------
# Strict Security Validators
# ---------------------------------------------------------------------------


def validate_tts_endpoint_url(url: str) -> str:
    """校验外部 TTS 端点 URL：仅允许 http/https，放行本地服务，严格拦截云元数据与 link-local SSRF。"""
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("TTS 端点 URL 不能为空")
    if "\x00" in raw or any(ch in raw for ch in ("\r", "\n")):
        raise ValueError(f"非法的 TTS 端点 URL: {url!r}")

    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(
            f"不支持的 TTS 端点协议 {scheme!r}，仅允许 http:// 或 https://"
        )

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError(f"TTS 端点 URL 缺少有效主机名: {url!r}")

    if (
        hostname in _BLOCKED_METADATA_HOSTS
        or hostname.endswith(".metadata.google.internal")
        or hostname.endswith(".metadata.goog")
    ):
        raise ValueError(f"禁止访问云元数据地址: {hostname!r}")

    # 检查 IP 字面量（含 IPv4-mapped IPv6，例如 ::ffff:169.254.169.254）
    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        ipv4_mapped = getattr(ip_obj, "ipv4_mapped", None)
        check_ip = ipv4_mapped if ipv4_mapped is not None else ip_obj
        if isinstance(check_ip, ipaddress.IPv4Address):
            if check_ip in _IPV4_LINK_LOCAL_NET or check_ip.is_link_local:
                raise ValueError(f"禁止访问链路本地/云元数据 IP 地址: {hostname!r}")
        else:
            if (
                check_ip in _IPV6_LINK_LOCAL_NET
                or check_ip in _AWS_IPV6_IMDS_NET
                or check_ip.is_link_local
            ):
                raise ValueError(f"禁止访问 IPv6 链路本地/云元数据地址: {hostname!r}")

    return raw


def resolve_safe_reference_audio_path(
    raw_path: str | Path | None,
    novel_dir: Path,
    *,
    must_exist: bool = False,
) -> Path | None:
    """严格将角色参考音频路径约束在 ``{novel_dir}/assets/`` 内并校验扩展名白名单。

    - 空值返回 ``None``；
    - 拦截 ``..`` 穿越、空字节、符号链接逃逸、目录越权以及非白名单音频扩展名（抛出 ``ValueError``）；
    - 当 ``must_exist=True`` 且文件不存在时抛出 ``FileNotFoundError``。
    """
    if raw_path is None:
        return None
    raw_str = str(raw_path).strip()
    if not raw_str:
        return None
    if "\x00" in raw_str:
        raise ValueError(f"非法的参考音频路径（包含空字符）: {raw_path!r}")

    raw_p = Path(raw_str)
    if ".." in raw_p.parts:
        raise ValueError(f"参考音频路径不允许包含 '..' 穿越段: {raw_path!r}")

    novel_root = Path(novel_dir).resolve()
    assets_root = (novel_root / "assets").resolve()

    try:
        cand = raw_p.expanduser()
        resolved = cand.resolve() if cand.is_absolute() else (novel_root / cand).resolve()
    except Exception as exc:
        raise ValueError(f"无法解析参考音频路径: {raw_path!r}") from exc

    if not (resolved.is_relative_to(assets_root) and resolved != assets_root):
        raise ValueError(
            f"参考音频路径越权，必须位于 assets/ 目录内: {raw_path!r}"
        )

    if resolved.suffix.lower() not in ALLOWED_VOICE_REF_EXTENSIONS:
        raise ValueError(
            f"不支持的参考音频格式 {resolved.suffix!r}，仅允许: "
            f"{', '.join(sorted(ALLOWED_VOICE_REF_EXTENSIONS))}"
        )

    if must_exist and not resolved.is_file():
        raise FileNotFoundError(f"参考音频文件不存在: {raw_path!r}")

    return resolved


# ---------------------------------------------------------------------------
# Configuration Model & Loader
# ---------------------------------------------------------------------------


@dataclass
class CustomVoiceProviderConfig:
    """自定义外部 TTS / 语音克隆服务配置。"""

    enabled: bool = False
    provider: str = "openai_compat"
    base_url: str = ""
    api_key: str = ""
    model: str = "tts-1"
    default_voice: str = ""
    timeout: float = 45.0
    cost_per_100_chars_usd: float = 0.0


def load_configured_custom_tts() -> CustomVoiceProviderConfig | None:
    """从 ``config.yaml`` / ``config.local.yaml`` 读取 ``tts.custom_provider`` 配置。

    未配置、``enabled`` 为 False、协议不支持或缺少 ``base_url`` 时返回 ``None``。
    """
    try:
        cfg = load_config()
    except Exception as exc:
        log.debug("读取全局配置失败，跳过自定义 TTS Provider: %s", exc)
        return None

    if not isinstance(cfg, dict):
        return None
    tts_cfg = cfg.get("tts")
    if not isinstance(tts_cfg, dict):
        return None
    cp = tts_cfg.get("custom_provider")
    if not isinstance(cp, dict) or not cp.get("enabled"):
        return None

    provider = str(cp.get("provider") or "openai_compat").strip().lower()
    if provider not in SUPPORTED_CUSTOM_TTS_PROVIDERS:
        log.warning(
            "不支持的自定义 TTS provider=%r，仅支持 %s",
            provider,
            ", ".join(SUPPORTED_CUSTOM_TTS_PROVIDERS),
        )
        return None

    base_url = str(cp.get("base_url") or "").strip()
    if not base_url:
        log.warning("tts.custom_provider 已启用但缺少 base_url，自动回退默认 TTS")
        return None

    api_key = str(cp.get("api_key") or "").strip()
    if not api_key and cp.get("api_key_env"):
        api_key = str(os.environ.get(str(cp["api_key_env"]).strip(), "") or "").strip()

    try:
        timeout = max(1.0, float(cp.get("timeout", 45.0)))
    except (TypeError, ValueError):
        timeout = 45.0

    try:
        cost_per_100 = max(0.0, float(cp.get("cost_per_100_chars_usd", 0.0)))
    except (TypeError, ValueError):
        cost_per_100 = 0.0

    return CustomVoiceProviderConfig(
        enabled=True,
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model=str(cp.get("model") or "tts-1").strip(),
        default_voice=str(cp.get("default_voice") or "").strip(),
        timeout=timeout,
        cost_per_100_chars_usd=cost_per_100,
    )


# ---------------------------------------------------------------------------
# Synthesis Engine
# ---------------------------------------------------------------------------


def _atomic_write_bytes(output_path: Path, data: bytes) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=output_path.parent,
            prefix=f".{output_path.stem}_",
            suffix=output_path.suffix or ".wav",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(data)
        os.replace(tmp_path, output_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def synthesize_with_custom_provider(
    text: str,
    output_path: Path,
    *,
    config: CustomVoiceProviderConfig,
    voice: str = "",
    speed: float = 1.0,
    reference_audio: Path | None = None,
    reference_text: str = "",
) -> bool:
    """调用外部 TTS / 零样本语音克隆服务合成音频，原子写入 ``output_path``。

    - 成功时记录 ``record_media_usage(category="tts", ...)`` 并返回 ``True``；
    - 任何 URL 校验失败、网络异常、HTTP 错误或空响应均记录清晰 warning 并返回 ``False``。
    """
    clean_text = (text or "").strip()
    if not clean_text:
        return False

    provider = str(config.provider or "").strip().lower()
    if provider not in SUPPORTED_CUSTOM_TTS_PROVIDERS:
        log.warning("不支持的自定义 TTS provider=%r", provider)
        return False

    try:
        safe_url = validate_tts_endpoint_url(config.base_url)
    except ValueError as exc:
        log.warning("自定义 TTS 端点校验失败（%s），将自动回退默认语音引擎", exc)
        return False

    eff_voice = (voice or config.default_voice or "").strip()
    speed_float = max(0.25, min(4.0, float(speed or 1.0)))
    ref_path: Path | None = None
    if reference_audio is not None:
        cand_ref = Path(reference_audio)
        if cand_ref.is_file() and cand_ref.suffix.lower() in ALLOWED_VOICE_REF_EXTENSIONS:
            ref_path = cand_ref

    headers: dict[str, str] = {}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"

    t0 = time.perf_counter()
    try:
        with httpx.Client(timeout=float(config.timeout or 45.0)) as client:
            if provider == "openai_compat":
                payload = {
                    "model": config.model or "tts-1",
                    "voice": eff_voice or "alloy",
                    "input": clean_text,
                    "speed": speed_float,
                    "response_format": "wav",
                }
                resp = client.post(safe_url, json=payload, headers=headers)
            elif provider == "fish_speech":
                if ref_path is not None:
                    ref_b64 = base64.b64encode(ref_path.read_bytes()).decode("ascii")
                    payload = {
                        "text": clean_text,
                        "format": "wav",
                        "references": [
                            {
                                "audio": ref_b64,
                                "text": (reference_text or "").strip(),
                            }
                        ],
                    }
                else:
                    payload = {
                        "text": clean_text,
                        "format": "wav",
                        "reference_id": eff_voice,
                    }
                resp = client.post(safe_url, json=payload, headers=headers)
            else:  # cosyvoice
                form_data = {
                    "tts_text": clean_text,
                    "prompt_text": (reference_text or "").strip(),
                }
                if ref_path is not None:
                    files = {
                        "prompt_wav": (
                            ref_path.name,
                            ref_path.read_bytes(),
                            "audio/wav",
                        )
                    }
                    resp = client.post(
                        safe_url,
                        data=form_data,
                        files=files,
                        headers=headers,
                    )
                else:
                    if eff_voice:
                        form_data["spk_id"] = eff_voice
                    resp = client.post(safe_url, data=form_data, headers=headers)

            resp.raise_for_status()
            audio_bytes = resp.content
    except Exception as exc:
        log.warning(
            "自定义 TTS 合成失败 (provider=%s, url=%s): %s；将自动回退默认语音引擎",
            provider,
            safe_url,
            exc,
        )
        return False

    if not audio_bytes:
        log.warning(
            "自定义 TTS 返回空音频流 (provider=%s, url=%s)；将自动回退默认语音引擎",
            provider,
            safe_url,
        )
        return False

    try:
        _atomic_write_bytes(Path(output_path), audio_bytes)
    except Exception as exc:
        log.warning("写入自定义 TTS 音频文件失败 (%s): %s", output_path, exc)
        return False

    latency_ms = (time.perf_counter() - t0) * 1000.0
    units = max(1.0, len(clean_text) / 100.0)
    cost_usd = max(0.0, float(config.cost_per_100_chars_usd or 0.0) * units)
    try:
        record_media_usage(
            category="tts",
            provider=provider,
            model=config.model or provider,
            units=units,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            stage="custom_tts",
        )
    except Exception:
        pass

    return True


__all__ = [
    "ALLOWED_VOICE_REF_EXTENSIONS",
    "SUPPORTED_CUSTOM_TTS_PROVIDERS",
    "CustomVoiceProviderConfig",
    "load_configured_custom_tts",
    "resolve_safe_reference_audio_path",
    "synthesize_with_custom_provider",
    "validate_tts_endpoint_url",
]
