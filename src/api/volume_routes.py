"""v5.0 Multi-Volume Console REST endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel

from src.api.helpers import get_workspace, request_api_keys, validate_id
from src.novel.services.volume_console import (
    get_volumes_console_data,
    plan_next_volume_for_novel,
    settle_volume_for_novel,
)
from src.novel.storage.file_manager import FileManager

log = logging.getLogger("api.volume")

router = APIRouter(prefix="/api/novels", tags=["novels"])


class SettleVolumeRequest(BaseModel):
    volume_hook: str = ""


class PlanNextVolumeRequest(BaseModel):
    title: str = ""
    core_conflict: str = ""
    volume_goal: str = ""
    num_chapters: int = 15


@router.get("/{novel_id}/volumes")
def get_volumes_console(novel_id: str):
    """Return full Multi-Volume Console data for a novel project."""
    validate_id(novel_id)
    workspace = get_workspace()
    fm = FileManager(workspace)
    try:
        return get_volumes_console_data(fm, novel_id, workspace)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/{novel_id}/volumes/{volume_number}/settle")
def settle_volume(
    novel_id: str,
    volume_number: int,
    req: SettleVolumeRequest = Body(default_factory=SettleVolumeRequest),
):
    """Settle a volume and persist the volume settlement report atomically."""
    validate_id(novel_id)
    workspace = get_workspace()
    fm = FileManager(workspace)
    try:
        return settle_volume_for_novel(
            fm,
            novel_id,
            volume_number,
            workspace,
            volume_hook=req.volume_hook,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/{novel_id}/volumes/plan-next")
def plan_next_volume(
    novel_id: str,
    request: Request,
    req: PlanNextVolumeRequest = Body(default_factory=PlanNextVolumeRequest),
):
    """Plan and append the next volume (LLM with offline fallback / offline rule)."""
    validate_id(novel_id)
    workspace = get_workspace()
    fm = FileManager(workspace)
    try:
        with request_api_keys(request):
            return plan_next_volume_for_novel(
                fm,
                novel_id,
                workspace,
                title=req.title,
                core_conflict=req.core_conflict,
                volume_goal=req.volume_goal,
                num_chapters=req.num_chapters,
            )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
