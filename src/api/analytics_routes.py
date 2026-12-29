"""v4.0 Cost & Efficiency Analytics + First-Run Onboarding Status REST API."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request

from src.api.helpers import extract_api_keys, get_workspace
from src.utils.api_keys import get_api_key
from src.utils.usage_tracker import clear_usage_events, get_analytics_summary

log = logging.getLogger("api.analytics")

router = APIRouter(prefix="/api", tags=["analytics", "onboarding"])

# Mapping from environment variable / X-Api-Keys name to canonical provider slug
_LLM_KEY_PROVIDER_MAP: tuple[tuple[str, str], ...] = (
    ("DEEPSEEK_API_KEY", "deepseek"),
    ("OPENAI_API_KEY", "openai"),
    ("GEMINI_API_KEY", "gemini"),
    ("MINIMAX_API_KEY", "minimax"),
    ("MOONSHOT_API_KEY", "kimi"),
    ("KIMI_CODING_API_KEY", "kimi_coding"),
    ("ZHIPU_API_KEY", "zhipu"),
    ("DASHSCOPE_API_KEY", "dashscope"),
    ("SILICONFLOW_API_KEY", "siliconflow"),
    ("TOGETHER_API_KEY", "together"),
)

STARTER_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "xianxia_liquidation",
        "title": "仙界破产清算人",
        "genre": "仙侠",
        "style": "webnovel.shuangwen",
        "theme": "基层小账房接手濒临破产的没落宗门，用现代财务审计与清算手段拆穿仙门飞升贷骗局，逆袭重塑三界秩序",
        "target_words": 50000,
        "tag": "强钩子 · 热门脑洞",
    },
    {
        "id": "cyber_noir",
        "title": "霓虹深渊审计局",
        "genre": "悬疑",
        "style": "suspense.noir",
        "theme": "近未来记忆可交易的雨夜都市，一名失忆记忆清道夫发现自己正是连环记忆窃案的唯一目击者",
        "target_words": 50000,
        "tag": "电影质感 · 硬核推理",
    },
    {
        "id": "urban_finance",
        "title": "投行暗涌：百亿重组",
        "genre": "都市",
        "style": "realistic.urban",
        "theme": "背黑锅出局的并购经理带着老牌实业厂逆风翻盘，在资本围猎与产业升级中打响反击战",
        "target_words": 50000,
        "tag": "现实博弈 · 爽点扎实",
    },
]


def _load_merged_config_safe() -> dict[str, Any]:
    try:
        from src.api.settings_routes import _load_config

        cfg = _load_config()
        return cfg if isinstance(cfg, dict) else {}
    except Exception as exc:
        log.debug("Failed to load merged config for onboarding status: %s", exc)
        return {}


def _probe_d1_safe() -> dict[str, Any]:
    try:
        from src.novel.services.decision_gate import probe_decision_gate_environment

        info = probe_decision_gate_environment()
        return info if isinstance(info, dict) else {}
    except Exception as exc:
        log.debug("DecisionGate environment probe failed: %s", exc)
        return {}


def _detect_configured_providers(
    header_keys: dict[str, str],
    cfg: dict[str, Any],
    probe: dict[str, Any],
) -> list[str]:
    providers: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        slug = (name or "").strip().lower()
        if slug and slug not in seen:
            seen.add(slug)
            providers.append(slug)

    # 1. X-Api-Keys request header + thread-local overlay + os.environ
    for env_name, provider_slug in _LLM_KEY_PROVIDER_MAP:
        if header_keys.get(env_name) or get_api_key(env_name):
            _add(provider_slug)

    # 2. config.yaml + config.local.yaml inline api_key fields
    for section in (cfg.get("llm"), (cfg.get("novel") or {}).get("llm")):
        if isinstance(section, dict):
            inline_key = str(section.get("api_key") or "").strip()
            if inline_key:
                _add(str(section.get("provider") or "openai"))

    # 3. Local Ollama reachable
    ollama_info = probe.get("ollama") or {}
    if isinstance(ollama_info, dict) and ollama_info.get("running"):
        _add("ollama")

    return providers


def _scan_workspace_projects(workspace: Path) -> dict[str, int]:
    novel_count = 0
    novels_dir = workspace / "novels"
    if novels_dir.is_dir():
        for entry in novels_dir.iterdir():
            if entry.is_dir() and (entry / "novel.json").exists():
                novel_count += 1

    video_count = 0
    videos_dir = workspace / "videos"
    if videos_dir.is_dir():
        for entry in videos_dir.iterdir():
            if entry.is_dir():
                video_count += 1

    ppt_count = 0
    ppt_dir = workspace / "ppt"
    if ppt_dir.is_dir():
        for entry in ppt_dir.iterdir():
            if entry.is_dir():
                ppt_count += 1

    return {
        "novel_count": novel_count,
        "video_count": video_count,
        "ppt_count": ppt_count,
        "total_projects": novel_count + video_count + ppt_count,
    }


def _format_device_label(hw: dict[str, Any]) -> str:
    if hw.get("mps_available"):
        return "Apple Silicon (MPS)"
    if hw.get("cuda_available"):
        return "NVIDIA GPU (CUDA)"
    plat = str(hw.get("platform") or "").strip()
    return f"CPU ({plat})" if plat else "CPU"


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/analytics/summary")
def analytics_summary(
    days: int = Query(30, ge=1, le=365),
    project_id: str | None = None,
    exclude_test: bool = Query(False),
) -> dict[str, Any]:
    """Return aggregated cost, token, latency, and d1-2B savings analytics."""
    summary = get_analytics_summary(
        days=days,
        project_id=project_id,
        workspace=Path(get_workspace()),
        exclude_test=exclude_test,
    )
    return {"status": "ok", **summary}


@router.delete("/analytics/events")
def delete_analytics_events() -> dict[str, Any]:
    """Clear all recorded usage events from the local SQLite database."""
    deleted = clear_usage_events()
    return {"status": "ok", "deleted": deleted}


@router.get("/onboarding/status")
def onboarding_status(request: Request) -> dict[str, Any]:
    """Return first-run readiness checklist across LLM keys, d1-2B gate, and workspace projects."""
    header_keys = extract_api_keys(request)
    cfg = _load_merged_config_safe()
    probe = _probe_d1_safe()

    # Step 1: LLM readiness
    configured_providers = _detect_configured_providers(header_keys, cfg, probe)
    step1_llm_ready = len(configured_providers) > 0

    # Step 2: System One d1-2B readiness
    dg_cfg = (cfg.get("novel") or {}).get("decision_gate") or {}
    if not isinstance(dg_cfg, dict):
        dg_cfg = {}
    d1_enabled = bool(dg_cfg.get("enabled", False))

    hw = probe.get("hardware") if isinstance(probe.get("hardware"), dict) else {}
    rec = probe.get("recommendation") if isinstance(probe.get("recommendation"), dict) else {}
    local_models = probe.get("local_models") if isinstance(probe.get("local_models"), list) else []
    local_model_ready = any(
        isinstance(m, dict) and bool(m.get("complete"))
        for m in local_models
    )

    d1_probe = {
        "backend": str(dg_cfg.get("backend") or rec.get("backend") or "local_d1"),
        "model": str(dg_cfg.get("model") or rec.get("model") or "LiquidAI/d1-2B"),
        "local_model_ready": local_model_ready,
        "device_label": _format_device_label(hw),
        "ram_gb": hw.get("ram_gb"),
        "recommended_backend": str(rec.get("backend") or "local_d1"),
    }
    step2_d1_ready = bool(d1_enabled or local_model_ready)

    # Step 3: Existing workspace projects
    projects = _scan_workspace_projects(Path(get_workspace()))
    step3_has_projects = projects["total_projects"] > 0

    all_ready = step1_llm_ready and step2_d1_ready and step3_has_projects
    if not step1_llm_ready:
        recommended_step = 1
    elif not step2_d1_ready:
        recommended_step = 2
    else:
        recommended_step = 3

    return {
        "status": "ok",
        "step1_llm_ready": step1_llm_ready,
        "configured_providers": configured_providers,
        "step2_d1_ready": step2_d1_ready,
        "d1_enabled": d1_enabled,
        "d1_probe": d1_probe,
        "step3_has_projects": step3_has_projects,
        "projects": projects,
        "all_ready": all_ready,
        "recommended_step": recommended_step,
        "starter_templates": STARTER_TEMPLATES,
    }
