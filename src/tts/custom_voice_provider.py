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
import re
import socket
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse, urlsplit, urlunsplit

import httpx

from src.config_manager import load_config
from src.utils.usage_tracker import record_media_usage

log = logging.getLogger("tts.custom_voice_provider")

SUPPORTED_CUSTOM_TTS_PROVIDERS: tuple[str, ...] = (
    "openai_compat",
    "fish_speech",
    "cosyvoice",
)

ALLOWED_CUSTOM_TTS_API_KEY_ENVS: frozenset[str] = frozenset(
    {
        "CUSTOM_TTS_API_KEY",
        "TTS_API_KEY",
        "OPENAI_API_KEY",
        "SILICONFLOW_API_KEY",
        "FISH_SPEECH_API_KEY",
        "COSYVOICE_API_KEY",
        "MINIMAX_API_KEY",
        "DASHSCOPE_API_KEY",
    }
)

ALLOWED_CUSTOM_TTS_API_KEY_ENV_PREFIXES: tuple[str, ...] = (
    "TTS_",
    "CUSTOM_TTS_",
)

_VALID_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")

ALLOWED_VOICE_REF_EXTENSIONS: set[str] = {
    ".wav",
    ".mp3",
    ".m4a",
    ".ogg",
    ".flac",
}

MAX_TTS_AUDIO_BYTES: int = 50 * 1024 * 1024
MAX_REF_AUDIO_BYTES: int = 10 * 1024 * 1024

_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset(
    {
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "instance-data",
        "metadata.azure.internal",
    }
)

_IPV4_LINK_LOCAL_NET = ipaddress.ip_network("169.254.0.0/16")
_ALIBABA_IMDS_NET = ipaddress.ip_network("100.100.100.200/32")
_IPV4_UNSPECIFIED_NET = ipaddress.ip_network("0.0.0.0/8")
_IPV6_LINK_LOCAL_NET = ipaddress.ip_network("fe80::/10")
_AWS_IPV6_IMDS_NET = ipaddress.ip_network("fd00:ec2::254/128")
_IPV6_UNSPECIFIED_NET = ipaddress.ip_network("::/128")


# ---------------------------------------------------------------------------
# Strict Security Validators
# ---------------------------------------------------------------------------


def _validate_ip_address(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    raw_host: str,
) -> None:
    """校验单个 IP 地址：放行本地 loopback 与 RFC1918 内网，拦截云元数据/链路本地/未指定/组播地址。"""
    ipv4_mapped = getattr(ip_obj, "ipv4_mapped", None)
    check_ip = ipv4_mapped if ipv4_mapped is not None else ip_obj

    if isinstance(check_ip, ipaddress.IPv4Address):
        if check_ip in _IPV4_LINK_LOCAL_NET or check_ip.is_link_local:
            raise ValueError(f"禁止访问链路本地/云元数据 IP 地址: {raw_host!r}")
        if check_ip in _ALIBABA_IMDS_NET:
            raise ValueError(f"禁止访问阿里云元数据 IP 地址: {raw_host!r}")
        if check_ip in _IPV4_UNSPECIFIED_NET or check_ip.is_unspecified:
            raise ValueError(f"禁止访问未指定 IP 地址: {raw_host!r}")
        if check_ip.is_multicast:
            raise ValueError(f"禁止访问组播 IP 地址: {raw_host!r}")
        return

    # IPv6 checks (also inspect embedded 6to4 / Teredo IPv4 addresses if present)
    if (
        check_ip in _IPV6_LINK_LOCAL_NET
        or check_ip in _AWS_IPV6_IMDS_NET
        or check_ip.is_link_local
    ):
        raise ValueError(f"禁止访问 IPv6 链路本地/云元数据地址: {raw_host!r}")
    if check_ip in _IPV6_UNSPECIFIED_NET or check_ip.is_unspecified:
        raise ValueError(f"禁止访问 IPv6 未指定地址: {raw_host!r}")
    if check_ip.is_multicast:
        raise ValueError(f"禁止访问 IPv6 组播地址: {raw_host!r}")

    sixtofour = getattr(check_ip, "sixtofour", None)
    if sixtofour is not None:
        _validate_ip_address(sixtofour, raw_host)
    teredo = getattr(check_ip, "teredo", None)
    if teredo is not None:
        _validate_ip_address(teredo[0], raw_host)
        _validate_ip_address(teredo[1], raw_host)


def validate_tts_endpoint_url(url: str) -> str:
    """校验外部 TTS 端点 URL：仅允许 http/https，放行本地与内网服务，严格拦截云元数据、畸形 IP 与 DNS 重绑定 SSRF。"""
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

    # Accessing parsed.port validates port syntax/range (raises ValueError on invalid port)
    port = parsed.port or (443 if scheme == "https" else 80)

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError(f"TTS 端点 URL 缺少有效主机名: {url!r}")

    if (
        hostname in _BLOCKED_METADATA_HOSTS
        or hostname.endswith(".metadata.google.internal")
        or hostname.endswith(".metadata.goog")
    ):
        raise ValueError(f"禁止访问云元数据地址: {hostname!r}")

    # 1. 标准 IP 字面量（含 IPv4-mapped IPv6，例如 ::ffff:169.254.169.254）
    host_no_zone = hostname.split("%", 1)[0]
    try:
        ip_obj = ipaddress.ip_address(host_no_zone)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        _validate_ip_address(ip_obj, hostname)
        return raw

    # 2. 非标准 IPv4 编码字面量（十进制/十六进制/八进制/简写，如 2852039166 / 0xa9fea9fe / 0251.0376.0251.0376 / 169.254.43518）
    # 离线环境下亦可直接拦截，无需依赖 DNS
    try:
        packed_v4 = socket.inet_aton(hostname)
    except OSError:
        packed_v4 = None

    if packed_v4 is not None:
        _validate_ip_address(ipaddress.IPv4Address(packed_v4), hostname)
        return raw

    # 3. 域名 DNS 解析校验：拦截指向云元数据/链路本地/未指定/组播地址的域名（如 169.254.169.254.nip.io）
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        # 仅在 hostname 非 IP 字面量且处于离线/不可解析域名场景下放行（便于离线测试域名）
        return raw

    for _family, _socktype, _proto, _canonname, sockaddr in addr_infos:
        resolved_str = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(resolved_str)
        except ValueError:
            continue
        _validate_ip_address(resolved_ip, hostname)

    return raw


def normalize_tts_endpoint_url(url: str, provider: str) -> str:
    """按 provider 自动补全未填写完整端点路径的 ``base_url``，并保留 query string。

    - ``openai_compat``：空路径 / ``/`` / ``/v1`` / ``/v1/`` → 补全至 ``/v1/audio/speech``；其余自定义路径原样保留。
    - ``fish_speech``：空路径 / ``/`` → 补全至 ``/v1/tts``；其余自定义路径原样保留。
    - ``cosyvoice``：空路径 / ``/`` → 补全至 ``/inference_zero_shot``；其余自定义路径原样保留。
    """
    raw = str(url or "").strip()
    if not raw:
        return raw

    prov = str(provider or "").strip().lower()
    parsed = urlsplit(raw)
    path = parsed.path or ""
    stripped = path.rstrip("/")

    new_path = path
    if prov == "openai_compat":
        if stripped in ("", "/v1"):
            new_path = "/v1/audio/speech"
    elif prov == "fish_speech":
        if stripped == "":
            new_path = "/v1/tts"
    elif prov == "cosyvoice":
        if stripped == "":
            new_path = "/inference_zero_shot"

    if new_path == path:
        return raw
    return urlunsplit((parsed.scheme, parsed.netloc, new_path, parsed.query, parsed.fragment))


def is_allowed_tts_api_key_env(env_name: str) -> bool:
    """Return True iff *env_name* is on the safe TTS/AI environment variable allowlist."""
    cleaned = str(env_name or "").strip()
    if not cleaned:
        return False
    if not _VALID_ENV_VAR_RE.fullmatch(cleaned):
        return False
    if cleaned in ALLOWED_CUSTOM_TTS_API_KEY_ENVS:
        return True
    return any(
        cleaned.startswith(prefix) for prefix in ALLOWED_CUSTOM_TTS_API_KEY_ENV_PREFIXES
    )


def validate_tts_api_key_env(env_name: str) -> str:
    """Validate and normalize ``api_key_env`` (empty string allowed to clear).

    Raises ``ValueError`` for non-allowlisted environment variables such as
    ``AWS_SECRET_ACCESS_KEY``.
    """
    cleaned = str(env_name or "").strip()
    if not cleaned:
        return ""
    if not is_allowed_tts_api_key_env(cleaned):
        raise ValueError(
            f"不允许将环境变量 {cleaned!r} 绑定为自定义 TTS 凭据；"
            f"仅支持白名单变量（{', '.join(sorted(ALLOWED_CUSTOM_TTS_API_KEY_ENVS))}）"
            "或以 TTS_ / CUSTOM_TTS_ 为前缀的大写环境变量"
        )
    return cleaned


def tts_origin_key(url: str) -> str:
    """将 http(s) URL 规范化为 ``scheme://host:port`` 源标识字符串（用于凭据源隔离校验）。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return ""
        hostname = (parsed.hostname or "").strip().lower().rstrip(".")
        if not hostname:
            return ""
        port = parsed.port
        if port is None:
            port = 443 if scheme == "https" else 80
        host_fmt = f"[{hostname}]" if ":" in hostname else hostname
        return f"{scheme}://{host_fmt}:{port}"
    except ValueError:
        return ""


def _validate_standalone_reference_audio(raw_path: str | Path) -> Path:
    """无 ``novel_dir`` 时的独立参考音频校验：拦截 ``..``、符号链接、非法扩展名与超大文件。"""
    raw_str = str(raw_path).strip()
    if not raw_str or "\x00" in raw_str:
        raise ValueError(f"非法的参考音频路径: {raw_path!r}")
    raw_p = Path(raw_str)
    if ".." in raw_p.parts:
        raise ValueError(f"参考音频路径不允许包含 '..' 穿越段: {raw_path!r}")
    cand = raw_p.expanduser()
    if cand.is_symlink():
        raise ValueError(f"参考音频路径不允许为符号链接: {raw_path!r}")
    resolved = cand.resolve()
    if resolved.suffix.lower() not in ALLOWED_VOICE_REF_EXTENSIONS:
        raise ValueError(
            f"不支持的参考音频格式 {resolved.suffix!r}，仅允许: "
            f"{', '.join(sorted(ALLOWED_VOICE_REF_EXTENSIONS))}"
        )
    if not resolved.is_file():
        raise FileNotFoundError(f"参考音频文件不存在: {raw_path!r}")
    size = resolved.stat().st_size
    if size <= 0:
        raise ValueError(f"参考音频文件为空: {raw_path!r}")
    if size > MAX_REF_AUDIO_BYTES:
        raise ValueError(
            f"参考音频文件过大（{size} 字节，上限 {MAX_REF_AUDIO_BYTES} 字节）: {raw_path!r}"
        )
    return resolved


_NON_AUDIO_CONTENT_TYPES: tuple[str, ...] = (
    "text/html",
    "application/json",
    "text/plain",
    "application/xml",
    "text/xml",
)

_NON_AUDIO_BODY_PREFIXES: tuple[bytes, ...] = (
    b"<html",
    b"<!doc",
    b"<?xml",
    b"<body",
    b"<head",
    b"{",
    b"[",
)


def _is_valid_tts_audio_payload(
    data: bytes,
    content_type: str = "",
) -> tuple[bool, str]:
    """校验 TTS HTTP 响应体：限制最大体积、拦截 HTML/JSON 错误页并验证常见音频魔数。"""
    if not data:
        return False, "返回空音频数据"
    if len(data) > MAX_TTS_AUDIO_BYTES:
        return (
            False,
            f"音频响应体过大（{len(data)} 字节，超过上限 {MAX_TTS_AUDIO_BYTES} 字节）",
        )

    ct_clean = (content_type or "").split(";", 1)[0].strip().lower()
    if ct_clean and any(ct_clean.startswith(bad) for bad in _NON_AUDIO_CONTENT_TYPES):
        return False, f"响应 Content-Type 为非音频类型 ({ct_clean})"

    trimmed_head = data.lstrip()[:64].lower()
    if any(trimmed_head.startswith(prefix) for prefix in _NON_AUDIO_BODY_PREFIXES):
        return False, "响应内容疑似 HTML/JSON/XML 文本错误页，非有效音频数据"

    # 校验常见音频容器/编码魔数（WAV / MP3 / AAC / OGG / FLAC / M4A / AIFF / WebM）
    has_audio_magic = (
        data.startswith(b"RIFF")
        or data.startswith(b"ID3")
        or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)
        or data.startswith(b"OggS")
        or data.startswith(b"fLaC")
        or (len(data) >= 8 and data[4:8] == b"ftyp")
        or data.startswith(b"FORM")
        or data.startswith(b"\x1a\x45\xdf\xa3")
    )
    if has_audio_magic or ct_clean.startswith("audio/"):
        return True, ""

    return False, "响应数据未通过音频魔数校验，可能不是有效音频文件"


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
        full_cand = cand if cand.is_absolute() else (novel_root / cand)
        if full_cand.is_symlink():
            raise ValueError(f"参考音频路径不允许为符号链接: {raw_path!r}")
        resolved = full_cand.resolve()
    except ValueError:
        raise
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
    api_key_origin: str = ""
    model: str = "tts-1"
    default_voice: str = ""
    timeout: float = 45.0
    cost_per_100_chars_usd: float = 0.0


def load_configured_custom_tts() -> CustomVoiceProviderConfig | None:
    """从 ``config.yaml`` / ``config.local.yaml`` 读取 ``tts.custom_provider`` 配置。

    未配置、``enabled`` 为 False、协议不支持或缺少 ``base_url`` 时返回 ``None``。
    若记录了 ``api_key_origin`` 且与当前 ``base_url`` 的源不一致，自动剥离密钥防止跨源泄露。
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

    api_key_origin = str(cp.get("api_key_origin") or "").strip()
    cur_origin = tts_origin_key(base_url)
    recorded_origin = tts_origin_key(api_key_origin) if api_key_origin else ""
    raw_stored_key = str(cp.get("api_key") or "").strip()
    raw_key_env = str(cp.get("api_key_env") or "").strip()
    origin_mismatch = bool(api_key_origin) and (
        not cur_origin or recorded_origin != cur_origin
    )

    api_key = ""
    if raw_stored_key:
        if not api_key_origin:
            log.warning(
                "tts.custom_provider 存在缺少 api_key_origin 的未绑定历史 api_key，"
                "拒绝附加未绑定凭据（请重新保存自定义 TTS 配置以绑定源）"
            )
        elif origin_mismatch:
            log.warning(
                "tts.custom_provider api_key_origin (%r) 与当前 base_url 源 (%r) 不匹配，拒绝附加旧凭据",
                api_key_origin,
                cur_origin,
            )
        else:
            api_key = raw_stored_key

    if not api_key and raw_key_env:
        if origin_mismatch:
            log.warning(
                "tts.custom_provider api_key_origin (%r) 与当前 base_url 源 (%r) 不匹配，拒绝读取环境变量 %r",
                api_key_origin,
                cur_origin,
                raw_key_env,
            )
        elif not is_allowed_tts_api_key_env(raw_key_env):
            log.warning(
                "tts.custom_provider api_key_env=%r 不在安全白名单内，已拒绝读取该环境变量",
                raw_key_env,
            )
        else:
            api_key = str(os.environ.get(raw_key_env, "") or "").strip()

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
        api_key_origin=api_key_origin,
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
    reference_audio: Path | str | None = None,
    reference_text: str = "",
    novel_dir: Path | None = None,
) -> bool:
    """调用外部 TTS / 零样本语音克隆服务合成音频，原子写入 ``output_path``。

    - 成功时记录 ``record_media_usage(category="tts", ...)`` 并返回 ``True``；
    - 任何 URL 校验失败、参考音频越权、凭据源不匹配、网络异常、HTTP 错误、超大响应或非音频内容均记录清晰 warning 并返回 ``False``。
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

    safe_url = normalize_tts_endpoint_url(safe_url, provider)

    eff_voice = (voice or config.default_voice or "").strip()
    speed_float = max(0.25, min(4.0, float(speed or 1.0)))
    ref_path: Path | None = None
    if reference_audio is not None and str(reference_audio).strip():
        try:
            if novel_dir is not None:
                resolved_ref = resolve_safe_reference_audio_path(
                    reference_audio, novel_dir, must_exist=True
                )
                if resolved_ref is not None:
                    ref_size = resolved_ref.stat().st_size
                    if ref_size <= 0:
                        raise ValueError(f"参考音频文件为空: {reference_audio!r}")
                    if ref_size > MAX_REF_AUDIO_BYTES:
                        raise ValueError(
                            f"参考音频文件过大（{ref_size} 字节，上限 {MAX_REF_AUDIO_BYTES} 字节）"
                        )
                    ref_path = resolved_ref
            else:
                ref_path = _validate_standalone_reference_audio(reference_audio)
        except (ValueError, FileNotFoundError) as exc:
            log.warning(
                "自定义 TTS 参考音频安全校验失败 (%r): %s；已拒绝读取该文件",
                reference_audio,
                exc,
            )
            return False

    headers: dict[str, str] = {}
    eff_api_key = str(config.api_key or "").strip()
    key_origin_raw = str(getattr(config, "api_key_origin", "") or "").strip()
    if eff_api_key and key_origin_raw:
        if tts_origin_key(key_origin_raw) != tts_origin_key(safe_url):
            log.warning(
                "自定义 TTS api_key_origin (%r) 与请求目标源 (%r) 不一致，已拒绝附加 Authorization 头",
                key_origin_raw,
                tts_origin_key(safe_url),
            )
            eff_api_key = ""
    if eff_api_key:
        headers["Authorization"] = f"Bearer {eff_api_key}"

    t0 = time.perf_counter()
    try:
        with httpx.Client(
            timeout=float(config.timeout or 45.0),
            follow_redirects=False,
        ) as client:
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
            content_length_hdr = resp.headers.get("content-length")
            if content_length_hdr is not None:
                try:
                    if int(content_length_hdr) > MAX_TTS_AUDIO_BYTES:
                        log.warning(
                            "自定义 TTS 响应 Content-Length 超过上限 (%s > %d)",
                            content_length_hdr,
                            MAX_TTS_AUDIO_BYTES,
                        )
                        return False
                except ValueError:
                    pass
            content_type = resp.headers.get("content-type", "")
            audio_bytes = resp.content
    except Exception as exc:
        log.warning(
            "自定义 TTS 合成失败 (provider=%s, url=%s): %s；将自动回退默认语音引擎",
            provider,
            safe_url,
            exc,
        )
        return False

    valid_payload, reason = _is_valid_tts_audio_payload(audio_bytes, content_type)
    if not valid_payload:
        log.warning(
            "自定义 TTS 返回无效音频响应 (provider=%s, url=%s): %s；将自动回退默认语音引擎",
            provider,
            safe_url,
            reason,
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
    "ALLOWED_CUSTOM_TTS_API_KEY_ENVS",
    "ALLOWED_CUSTOM_TTS_API_KEY_ENV_PREFIXES",
    "ALLOWED_VOICE_REF_EXTENSIONS",
    "MAX_REF_AUDIO_BYTES",
    "MAX_TTS_AUDIO_BYTES",
    "SUPPORTED_CUSTOM_TTS_PROVIDERS",
    "CustomVoiceProviderConfig",
    "is_allowed_tts_api_key_env",
    "load_configured_custom_tts",
    "normalize_tts_endpoint_url",
    "resolve_safe_reference_audio_path",
    "synthesize_with_custom_provider",
    "tts_origin_key",
    "validate_tts_api_key_env",
    "validate_tts_endpoint_url",
]
