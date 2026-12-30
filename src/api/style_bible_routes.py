"""Style Bible & Few-shot Style Cloner REST endpoints (v5.0)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from src.api.helpers import get_workspace, request_api_keys, validate_id
from src.novel.models.narrative_control import StyleBible
from src.novel.services.style_cloner import (
    analyze_sample_style,
    get_project_style_bible,
    reset_project_style_bible,
    save_project_style_bible,
)

log = logging.getLogger("api.style_bible")

router = APIRouter(prefix="/api/novels", tags=["novels"])


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class AnalyzeSampleRequest(BaseModel):
    sample_text: str = Field(..., description="1-3 段代表性中文正文样章（80-15000 字）")
    apply_immediately: bool = Field(
        default=False, description="分析完成后是否直接原子应用到本书 StyleBible"
    )


class SaveStyleBibleRequest(BaseModel):
    style_bible: dict[str, Any]
    imitation_notes: str = ""
    metrics: dict[str, Any] | None = None
    cloned_from_sample: bool = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ensure_novel_exists(novel_id: str) -> Path:
    """Validate novel_id and ensure ``novel.json`` exists (400 / 404)."""
    validate_id(novel_id)
    novel_dir = Path(get_workspace()) / "novels" / novel_id
    if not (novel_dir / "novel.json").is_file():
        raise HTTPException(404, f"Novel not found: {novel_id}")
    return novel_dir


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/{novel_id}/style-bible")
def get_style_bible(novel_id: str):
    """Get current project StyleBible, clone metadata, and curated presets."""
    _ensure_novel_exists(novel_id)
    try:
        return get_project_style_bible(get_workspace(), novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/{novel_id}/style-bible/analyze-sample")
def analyze_style_sample(novel_id: str, req: AnalyzeSampleRequest, request: Request):
    """Analyze a prose sample into quantitative metrics + proposed StyleBible."""
    _ensure_novel_exists(novel_id)
    workspace = get_workspace()

    try:
        project_info = get_project_style_bible(workspace, novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    with request_api_keys(request):
        try:
            result = analyze_sample_style(
                req.sample_text,
                genre=project_info.get("genre", ""),
                style_name=project_info.get("style_name", ""),
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    applied = False
    if req.apply_immediately:
        try:
            save_project_style_bible(
                workspace,
                novel_id,
                result["proposed_style_bible"],
                cloned_from_sample=True,
                imitation_notes=result.get("imitation_notes", ""),
                metrics=result.get("metrics"),
            )
            applied = True
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValidationError as exc:
            raise HTTPException(
                422, detail=exc.errors(include_context=False)
            ) from exc

    return {
        "status": "ok",
        "metrics": result["metrics"],
        "proposed_style_bible": result["proposed_style_bible"],
        "imitation_notes": result["imitation_notes"],
        "generation_mode": result["generation_mode"],
        "notice": result["notice"],
        "applied": applied,
    }


@router.put("/{novel_id}/style-bible")
def save_style_bible(novel_id: str, req: SaveStyleBibleRequest):
    """Validate and atomically save a project's StyleBible."""
    _ensure_novel_exists(novel_id)

    try:
        StyleBible.model_validate(req.style_bible)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail=exc.errors(include_context=False)
        ) from exc

    try:
        saved = save_project_style_bible(
            get_workspace(),
            novel_id,
            req.style_bible,
            cloned_from_sample=req.cloned_from_sample,
            imitation_notes=req.imitation_notes,
            metrics=req.metrics,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail=exc.errors(include_context=False)
        ) from exc

    return {
        "status": "ok",
        "novel_id": novel_id,
        "style_bible": saved["style_bible"],
        "style_clone_meta": saved["style_clone_meta"],
    }


@router.delete("/{novel_id}/style-bible")
def delete_style_bible(novel_id: str):
    """Atomically reset a project's StyleBible & clone metadata to default."""
    _ensure_novel_exists(novel_id)
    try:
        reset = reset_project_style_bible(get_workspace(), novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    return {
        "status": "ok",
        "novel_id": novel_id,
        "style_bible": reset["style_bible"],
        "style_clone_meta": reset["style_clone_meta"],
    }
