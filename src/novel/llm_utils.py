"""LLM config utilities for per-stage model routing.

The novel module's ``LLMConfig`` defines per-stage model names (e.g.
``outline_generation``, ``scene_writing``).  The helper in this module
extracts the correct model for a given pipeline stage and returns a
clean config dict suitable for ``create_llm_client``.
"""

from __future__ import annotations

# All known stage keys defined in src/novel/config.py LLMConfig
_STAGE_KEYS = frozenset({
    "outline_generation",
    "character_design",
    "scene_writing",
    "quality_review",
    "consistency_check",
    "style_rewrite",
    "fast_model",
    "line_editing",
    "commit_extraction",
    "brief_validation",
})

_DEFAULT_STAGE_MODEL = "deepseek-chat"


def get_stage_llm_config(state: dict, stage_key: str) -> dict:
    """Build LLM config with a stage-specific model override.

    Reads ``state["config"]["llm"]`` (a dict produced by
    ``NovelConfig.model_dump()``), resolves fast/slow model tiering:
    - ``commit_extraction`` / ``brief_validation``: explicit -> ``fast_model`` -> ``quality_review``
    - ``quality_review``: uses ``fast_model`` only when ``fast_model`` is set and
      ``quality_review`` was left at its untouched default while ``scene_writing``
      was explicitly customized (so explicit ``quality_review="deepseek-chat"``
      with default main model is never silently hijacked)
    - ``line_editing``: explicit -> ``scene_writing``
    - other stages (``consistency_check``, creative stages): explicit stage model

    Strips all stage keys so they don't confuse ``create_llm_client``, and
    sets ``model`` to the resolved value.
    """
    config = state.get("config") or {}
    llm_cfg = dict(config.get("llm") or {})

    explicit = llm_cfg.get(stage_key)
    fast_model = llm_cfg.get("fast_model")
    scene_model = llm_cfg.get("scene_writing")
    review_model = llm_cfg.get("quality_review")

    if stage_key in ("commit_extraction", "brief_validation"):
        model = explicit or fast_model or review_model
    elif stage_key == "quality_review":
        if (
            fast_model
            and (not explicit or (explicit == _DEFAULT_STAGE_MODEL and scene_model and scene_model != _DEFAULT_STAGE_MODEL))
        ):
            model = fast_model
        else:
            model = explicit or fast_model
    elif stage_key == "line_editing":
        model = explicit or scene_model
    else:
        model = explicit

    # Remove all stage keys — they are not recognised by create_llm_client
    for key in _STAGE_KEYS:
        llm_cfg.pop(key, None)

    # reasoning_effort=None 表示“未配置、沿用后端默认”（如 MiniMax-M4 默认 low），
    # 剔除 None 键避免覆盖后端自动默认；显式 "" 或 "medium" 等非 None 值原样透传。
    if llm_cfg.get("reasoning_effort") is None:
        llm_cfg.pop("reasoning_effort", None)

    if model:
        llm_cfg["model"] = model

    return llm_cfg
