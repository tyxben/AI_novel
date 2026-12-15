"""Settings REST endpoints."""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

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


def _is_sensitive_key(key: str) -> bool:
    """Return True if a config field name looks sensitive (api_key 等)。"""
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


_LOCAL_ONLY_SECTIONS = frozenset({"decision_gate"})


def _split_updates(values: dict) -> tuple[dict, dict]:
    """把更新拆成 (非敏感, 敏感/本机专属) 两个同构嵌套 dict。"""
    base: dict = {}
    local: dict = {}
    for k, v in values.items():
        if k in _LOCAL_ONLY_SECTIONS:
            # 本机硬件/本地模型开关写入 gitignored 的 config.local.yaml，不污染 git 跟踪的 config.yaml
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
    updates = req.model_dump(exclude_none=True)
    base_updates, local_updates = _split_updates(updates)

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
                f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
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
