"""Settings REST endpoints."""

from __future__ import annotations

import copy
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from src.tts.custom_voice_provider import (
    SUPPORTED_CUSTOM_TTS_PROVIDERS,
    CustomVoiceProviderConfig,
    synthesize_with_custom_provider,
    tts_origin_key,
    validate_tts_api_key_env,
    validate_tts_endpoint_url,
)

log = logging.getLogger("api.settings")

router = APIRouter(prefix="/api/settings", tags=["settings"])

_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config.yaml"


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class SettingsUpdateRequest(BaseModel):
    """Partial settings update."""
    llm: Optional[dict] = None
    imagegen: Optional[dict] = None
    tts: Optional[dict] = None
    subtitle: Optional[dict] = None
    video: Optional[dict] = None
    videogen: Optional[dict] = None
    novel: Optional[dict] = None


class TestKeyRequest(BaseModel):
    """Test an API key."""
    provider: str  # "openai" | "deepseek" | "gemini" | "siliconflow" | etc.
    api_key: str


class DecisionGateTestRequest(BaseModel):
    """Test native System One DecisionGate configuration."""
    backend: str = "local_d1"
    model: str = "LiquidAI/d1-2B"
    base_url: str = "http://localhost:11434/v1/systemone"
    api_key: str = ""
    pass_threshold: float = 0.75
    fail_threshold: float = 0.40
    allow_fast_skip_review: bool = False


class CustomTtsTestRequest(BaseModel):
    """Test custom clone / external TTS provider connectivity."""
    provider: str = "openai_compat"
    base_url: str
    api_key: str = ""
    model: str = "tts-1"
    default_voice: str = ""
    timeout: float = 15.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_KEY_ENV_NAMES = {
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "GEMINI_API_KEY",
    "SILICONFLOW_API_KEY",
    "MOONSHOT_API_KEY",
    "KIMI_CODING_API_KEY",
    "ZHIPU_API_KEY",
    "DASHSCOPE_API_KEY",
    "TOGETHER_API_KEY",
    "KLING_API_KEY",
    "SEEDANCE_API_KEY",
    "MINIMAX_API_KEY",
}


_SENSITIVE_KEYWORDS = ("KEY", "SECRET", "TOKEN", "PASSWORD")
_NON_SENSITIVE_KEY_FIELDS = frozenset({"api_key_origin", "api_key_env"})


def _is_sensitive_key(key: str) -> bool:
    """Return True if a config field name looks sensitive (api_key 等)。"""
    if key.lower() in _NON_SENSITIVE_KEY_FIELDS:
        return False
    return any(kw in key.upper() for kw in _SENSITIVE_KEYWORDS)


def _mask_value(key: str, value: Any) -> Any:
    """Mask sensitive values (API keys)."""
    if isinstance(value, str) and _is_sensitive_key(key):
        if len(value) > 8:
            return value[:4] + "****" + value[-4:]
        elif value:
            return "****"
    return value


def _sanitize_config(config: dict) -> dict:
    """Recursively mask sensitive values in config."""
    sanitized = {}
    for k, v in config.items():
        if isinstance(v, dict):
            sanitized[k] = _sanitize_config(v)
        else:
            sanitized[k] = _mask_value(k, v)
    return sanitized


def _local_config_path() -> Path:
    """gitignored 的本地覆盖配置路径（与 config.yaml 同目录）。

    敏感字段（api_key 等）写到这个文件而不是被 git 跟踪的 config.yaml。
    """
    return _CONFIG_PATH.with_name(f"{_CONFIG_PATH.stem}.local.yaml")


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _write_yaml_atomic(path: Path, data: dict) -> None:
    """原子写入 YAML（唯一临时文件 + os.replace，避免并发覆盖与半截文件）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            yaml.dump(data, f, allow_unicode=True, default_flow_style=False)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _deep_merge(dst: dict, src: dict) -> dict:
    """递归合并 src 到 dst（dst 被就地修改并返回）。"""
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_merge(dst[k], v)
        else:
            dst[k] = v
    return dst


def _strip_client_managed_fields(values: dict) -> dict:
    """递归剥离只允许服务端计算写入的凭据元数据字段（如 ``api_key_origin``）。"""
    cleaned: dict = {}
    for k, v in values.items():
        if k == "api_key_origin":
            continue
        if isinstance(v, dict):
            cleaned[k] = _strip_client_managed_fields(v) if v else {}
        else:
            cleaned[k] = v
    return cleaned


def _strip_masked_sensitive_values(values: dict) -> dict:
    """递归剔除包含脱敏占位符（'****'）的敏感字段，防止表单保存覆盖真实密钥。

    显式传入空字符串 '' 仍会保留，允许用户主动清空已存密钥。
    """
    cleaned: dict = {}
    for k, v in values.items():
        if isinstance(v, dict):
            if not v:
                cleaned[k] = {}
            else:
                sub = _strip_masked_sensitive_values(v)
                if sub:
                    cleaned[k] = sub
        elif _is_sensitive_key(k) and isinstance(v, str) and "****" in v:
            continue
        else:
            cleaned[k] = v
    return cleaned


_LOCAL_ONLY_SECTIONS = frozenset({"decision_gate", "api_key_origin"})


def _split_updates(values: dict) -> tuple[dict, dict]:
    """把更新拆成 (非敏感, 敏感/本机专属) 两个同构嵌套 dict。"""
    base: dict = {}
    local: dict = {}
    for k, v in values.items():
        if k in _LOCAL_ONLY_SECTIONS:
            # 本机硬件/本地模型开关与凭据源元数据写入 gitignored 的 config.local.yaml，不污染 git 跟踪的 config.yaml
            local[k] = v
        elif isinstance(v, dict):
            sub_base, sub_local = _split_updates(v)
            if sub_base:
                base[k] = sub_base
            if sub_local:
                local[k] = sub_local
        elif _is_sensitive_key(k):
            local[k] = v
        else:
            base[k] = v
    return base, local


def _origin_key(url: str) -> tuple[str, str, int] | None:
    """Parse an http(s) URL into a normalized ``(scheme, host, effective_port)`` origin tuple."""
    raw = str(url or "").strip()
    if not raw:
        return None
    try:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return None
        hostname = (parsed.hostname or "").strip().lower().rstrip(".")
        if not hostname:
            return None
        port = parsed.port
        if port is None:
            port = 443 if scheme == "https" else 80
        return (scheme, hostname, port)
    except ValueError:
        return None


def _origin_key_str(url: str) -> str:
    """Normalize an http(s) URL into ``scheme://host:port`` for persisted origin checks."""
    return tts_origin_key(url)


def _load_config() -> dict:
    """Load config.yaml merged with the local (gitignored) override."""
    config = _read_yaml(_CONFIG_PATH)
    local = _read_yaml(_local_config_path())
    if local:
        _deep_merge(config, local)
    return config


def _save_config(config: dict) -> None:
    """Save config.yaml (atomic write)."""
    _write_yaml_atomic(_CONFIG_PATH, config)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("")
def get_settings():
    """Return current config (sanitized, no full API keys)."""
    config = _load_config()
    sanitized = _sanitize_config(config)

    # Add detected environment keys
    env_keys = {}
    for name in _KEY_ENV_NAMES:
        val = os.environ.get(name, "")
        if val:
            env_keys[name] = _mask_value(name, val)
        else:
            env_keys[name] = None

    return {
        "config": sanitized,
        "env_keys": env_keys,
    }


@router.put("")
def update_settings(req: SettingsUpdateRequest):
    """Update settings. Merges into existing config.

    敏感字段（api_key 等）写入 gitignored 的 config.local.yaml，
    其余字段仍写入 config.yaml，避免密钥随 git 入库。
    """
    raw_dump = req.model_dump(exclude_none=True)
    raw_tts = raw_dump.get("tts")
    raw_cp = (
        raw_tts.get("custom_provider")
        if isinstance(raw_tts, dict) and isinstance(raw_tts.get("custom_provider"), dict)
        else None
    )
    raw_api_key_val = (
        raw_cp.get("api_key") if isinstance(raw_cp, dict) and "api_key" in raw_cp else None
    )
    has_fresh_cp_api_key = (
        isinstance(raw_api_key_val, str)
        and bool(raw_api_key_val.strip())
        and "****" not in raw_api_key_val
    )
    explicitly_cleared_cp_key = (
        isinstance(raw_api_key_val, str) and not raw_api_key_val.strip()
    )

    updates = _strip_masked_sensitive_values(_strip_client_managed_fields(raw_dump))

    force_clear_cp_local_env = False
    force_clear_cp_base_env = False

    tts_update = updates.get("tts")
    if isinstance(tts_update, dict) and isinstance(tts_update.get("custom_provider"), dict):
        incoming_cp = tts_update["custom_provider"]
        # Defense-in-depth: never trust client-supplied api_key_origin
        incoming_cp.pop("api_key_origin", None)

        if "api_key_env" in incoming_cp:
            raw_env_val = incoming_cp["api_key_env"]
            if raw_env_val is None:
                incoming_cp["api_key_env"] = ""
            elif not isinstance(raw_env_val, str):
                raise HTTPException(400, "api_key_env must be a string")
            else:
                try:
                    incoming_cp["api_key_env"] = validate_tts_api_key_env(raw_env_val)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc

        existing_base_cfg = _read_yaml(_CONFIG_PATH)
        existing_local_cfg = _read_yaml(_local_config_path())
        existing_cfg = _load_config()
        existing_cp = (existing_cfg.get("tts") or {}).get("custom_provider")
        existing_cp_dict = existing_cp if isinstance(existing_cp, dict) else {}
        existing_base_cp = (existing_base_cfg.get("tts") or {}).get("custom_provider")
        existing_base_cp_dict = (
            existing_base_cp if isinstance(existing_base_cp, dict) else {}
        )
        existing_local_cp = (existing_local_cfg.get("tts") or {}).get("custom_provider")
        existing_local_cp_dict = (
            existing_local_cp if isinstance(existing_local_cp, dict) else {}
        )

        merged_cp: dict[str, Any] = copy.deepcopy(existing_cp_dict)
        _deep_merge(merged_cp, incoming_cp)

        eff_provider = str(merged_cp.get("provider") or "").strip().lower()
        if eff_provider and eff_provider not in SUPPORTED_CUSTOM_TTS_PROVIDERS:
            raise HTTPException(
                400,
                f"Unsupported custom TTS provider: {merged_cp.get('provider')!r}. "
                f"Supported: {', '.join(SUPPORTED_CUSTOM_TTS_PROVIDERS)}",
            )

        incoming_base_url = str(incoming_cp.get("base_url") or "").strip()
        if incoming_base_url:
            try:
                validate_tts_endpoint_url(incoming_base_url)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc

        if merged_cp.get("enabled"):
            eff_base_url = str(merged_cp.get("base_url") or "").strip()
            if not eff_base_url:
                raise HTTPException(
                    400,
                    "启用自定义 TTS 时必须提供有效的 base_url",
                )
            try:
                validate_tts_endpoint_url(eff_base_url)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc

        old_base_url = str(existing_cp_dict.get("base_url") or "").strip()
        old_origin = _origin_key(old_base_url)
        old_key_origin = _origin_key(
            str(existing_cp_dict.get("api_key_origin") or "").strip()
        )
        base_url_provided = "base_url" in incoming_cp
        eff_new_base_url = (
            incoming_base_url if base_url_provided else old_base_url
        )
        new_origin = _origin_key(eff_new_base_url)
        origin_changed = base_url_provided and (
            new_origin != old_origin
            or (old_key_origin is not None and new_origin != old_key_origin)
        )
        had_stored_creds = bool(
            existing_cp_dict.get("api_key")
            or existing_cp_dict.get("api_key_env")
            or existing_cp_dict.get("api_key_origin")
        )
        has_existing_real_key = bool(str(existing_cp_dict.get("api_key") or "").strip())

        if origin_changed and not has_fresh_cp_api_key:
            # base_url 切换至不同 origin 且未显式提供新密钥：清空旧凭据防止跨源泄露
            if old_origin is not None or old_key_origin is not None or had_stored_creds:
                incoming_cp["api_key"] = ""
                incoming_cp["api_key_origin"] = ""
                if "api_key_env" not in incoming_cp:
                    force_clear_cp_local_env = True
                    if existing_base_cp_dict.get("api_key_env") or existing_base_cp_dict.get("api_key"):
                        force_clear_cp_base_env = True
        elif has_fresh_cp_api_key:
            incoming_cp["api_key_origin"] = _origin_key_str(eff_new_base_url)
            if origin_changed and "api_key_env" not in incoming_cp:
                if existing_local_cp_dict.get("api_key_env"):
                    force_clear_cp_local_env = True
                if existing_base_cp_dict.get("api_key_env"):
                    force_clear_cp_base_env = True
        elif explicitly_cleared_cp_key:
            incoming_cp["api_key_origin"] = ""
        elif (
            has_existing_real_key
            and not origin_changed
            and new_origin is not None
            and old_origin == new_origin
            and old_key_origin is not None
            and old_key_origin == new_origin
        ):
            # Re-assert server-managed api_key_origin when preserving a bound key on the same origin
            incoming_cp["api_key_origin"] = _origin_key_str(eff_new_base_url)

    base_updates, local_updates = _split_updates(updates)

    if force_clear_cp_local_env:
        local_cp = local_updates.setdefault("tts", {}).setdefault("custom_provider", {})
        local_cp["api_key_env"] = ""
    if force_clear_cp_base_env:
        base_cp = base_updates.setdefault("tts", {}).setdefault("custom_provider", {})
        base_cp["api_key_env"] = ""

    if base_updates:
        config = _read_yaml(_CONFIG_PATH)
        _deep_merge(config, base_updates)
        _save_config(config)

    if local_updates:
        local_config = _read_yaml(_local_config_path())
        _deep_merge(local_config, local_updates)
        _write_yaml_atomic(_local_config_path(), local_config)

    return {"status": "ok", "config": _sanitize_config(_load_config())}


@router.post("/test-key")
def test_key(req: TestKeyRequest):
    """Test an API key connectivity."""
    provider = req.provider.lower()
    api_key = req.api_key.strip()

    if not api_key:
        raise HTTPException(400, "api_key is required")

    try:
        if provider in ("openai", "deepseek"):
            import httpx
            base_url = "https://api.openai.com/v1" if provider == "openai" else "https://api.deepseek.com/v1"
            r = httpx.get(
                f"{base_url}/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10.0,
            )
            if r.status_code == 200:
                return {"status": "ok", "message": f"{provider} key is valid"}
            elif r.status_code == 401:
                return {"status": "error", "message": "Invalid API key (401 Unauthorized)"}
            else:
                return {"status": "error", "message": f"Unexpected status: {r.status_code}"}

        elif provider == "gemini":
            import httpx
            r = httpx.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": api_key},
                timeout=10.0,
            )
            if r.status_code == 200:
                return {"status": "ok", "message": "Gemini key is valid"}
            else:
                return {"status": "error", "message": f"Gemini API returned status {r.status_code}"}

        elif provider == "siliconflow":
            import httpx
            r = httpx.get(
                "https://api.siliconflow.cn/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10.0,
            )
            if r.status_code == 200:
                return {"status": "ok", "message": "SiliconFlow key is valid"}
            else:
                return {"status": "error", "message": f"SiliconFlow returned status {r.status_code}"}

        elif provider == "kimi":
            import httpx
            r = httpx.get(
                "https://api.moonshot.cn/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10.0,
            )
            if r.status_code == 200:
                return {"status": "ok", "message": "Kimi (Moonshot) key is valid"}
            elif r.status_code == 401:
                return {"status": "error", "message": "Invalid API key (401 Unauthorized)"}
            else:
                return {"status": "error", "message": f"Kimi returned status {r.status_code}"}

        elif provider == "kimi_coding":
            import httpx
            r = httpx.get(
                "https://api.kimi.com/coding/v1/models",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": "KimiCLI/1.0",
                },
                timeout=10.0,
            )
            if r.status_code == 200:
                return {"status": "ok", "message": "Kimi Code key is valid"}
            elif r.status_code == 401:
                return {"status": "error", "message": "Invalid API key (401 Unauthorized)"}
            else:
                return {"status": "error", "message": f"Kimi Code returned status {r.status_code}"}

        elif provider == "minimax":
            import httpx
            r = httpx.get(
                "https://api.minimaxi.com/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10.0,
            )
            if r.status_code == 200:
                return {"status": "ok", "message": "MiniMax key is valid"}
            elif r.status_code == 401:
                return {"status": "error", "message": "Invalid API key (401 Unauthorized)"}
            else:
                return {"status": "error", "message": f"MiniMax returned status {r.status_code}"}

        elif provider == "zhipu":
            import httpx
            r = httpx.get(
                "https://open.bigmodel.cn/api/paas/v4/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10.0,
            )
            if r.status_code == 200:
                return {"status": "ok", "message": "ZhipuAI (BigModel) key is valid"}
            elif r.status_code == 401:
                return {"status": "error", "message": "Invalid API key (401 Unauthorized)"}
            else:
                return {"status": "error", "message": f"ZhipuAI returned status {r.status_code}"}

        else:
            return {"status": "unknown", "message": f"No test implemented for provider: {provider}"}

    except Exception as exc:
        return {"status": "error", "message": f"Connection failed: {exc}"}


@router.post("/test-custom-tts")
def test_custom_tts(req: CustomTtsTestRequest):
    """测试自定义语音克隆 / 外部专业 TTS 端点连通性与最小音频合成。"""
    provider = (req.provider or "").strip().lower()
    if provider not in SUPPORTED_CUSTOM_TTS_PROVIDERS:
        raise HTTPException(
            400,
            f"Unsupported custom TTS provider: {req.provider!r}. "
            f"Supported: {', '.join(SUPPORTED_CUSTOM_TTS_PROVIDERS)}",
        )

    try:
        safe_url = validate_tts_endpoint_url(req.base_url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    api_key = (req.api_key or "").strip()
    if not api_key or "****" in api_key:
        cfg_data = _load_config()
        stored_cp = (cfg_data.get("tts") or {}).get("custom_provider") or {}
        stored_origin = (
            _origin_key(str(stored_cp.get("base_url") or ""))
            if isinstance(stored_cp, dict)
            else None
        )
        stored_key_origin = (
            _origin_key(str(stored_cp.get("api_key_origin") or ""))
            if isinstance(stored_cp, dict)
            else None
        )
        target_origin = _origin_key(safe_url)
        key_origin_matches = (
            stored_key_origin is not None and stored_key_origin == target_origin
        )
        if (
            isinstance(stored_cp, dict)
            and target_origin is not None
            and stored_origin is not None
            and target_origin == stored_origin
            and key_origin_matches
        ):
            api_key = str(stored_cp.get("api_key") or "").strip()
        else:
            api_key = ""

    timeout = min(max(float(req.timeout or 15.0), 2.0), 30.0)
    cfg = CustomVoiceProviderConfig(
        enabled=True,
        provider=provider,
        base_url=safe_url,
        api_key=api_key,
        model=(req.model or "tts-1").strip() or "tts-1",
        default_voice=(req.default_voice or "").strip(),
        timeout=timeout,
    )

    t0 = time.perf_counter()
    audio_bytes = 0
    ok = False
    err_msg = ""
    with tempfile.TemporaryDirectory(prefix="custom_tts_test_") as tmp_dir:
        tmp_file = Path(tmp_dir) / "probe.wav"
        try:
            ok = bool(
                synthesize_with_custom_provider(
                    text="你好，音色连通性测试。",
                    output_path=tmp_file,
                    config=cfg,
                )
            )
            if ok and tmp_file.is_file():
                audio_bytes = tmp_file.stat().st_size
        except Exception as exc:
            ok = False
            err_msg = str(exc)

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    if ok and audio_bytes > 0:
        return {
            "valid": True,
            "provider": provider,
            "latency_ms": latency_ms,
            "audio_bytes": audio_bytes,
            "message": f"{provider} 连通性测试成功（返回 {audio_bytes} 字节音频，耗时 {latency_ms} ms）",
        }

    reason = err_msg or "语音合成返回空数据或连接失败，请检查端点地址、服务状态与认证密钥"
    return {
        "valid": False,
        "provider": provider,
        "latency_ms": latency_ms,
        "audio_bytes": 0,
        "message": f"{provider} 连通性测试失败：{reason}",
    }


@router.get("/decision-gate/probe")
def probe_decision_gate():
    """探测本机硬件、已缓存小模型与 Ollama/LM Studio 服务，返回一键启用建议及当前配置。"""
    from src.novel.services.decision_gate import probe_decision_gate_environment

    env_info = probe_decision_gate_environment()
    cfg = _load_config()
    dg_cfg = _sanitize_config((cfg.get("novel") or {}).get("decision_gate") or {})
    return {
        "status": "ok",
        "current_config": dg_cfg,
        **env_info,
    }


@router.post("/decision-gate/test")
def test_decision_gate(req: DecisionGateTestRequest):
    """对原生 System One 决策模型执行 4 题极速内置自检（口水话 / 否定陷阱 / 审稿路由 / 多问并发角色体检）。"""
    from src.novel.services.decision_gate import run_decision_gate_self_test

    try:
        return run_decision_gate_self_test(req.model_dump())
    except Exception as exc:
        return {
            "status": "error",
            "message": f"自检失败: {exc}",
            "passed": 0,
            "total": 4,
            "checks": [],
        }
