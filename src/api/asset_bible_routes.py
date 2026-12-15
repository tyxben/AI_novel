"""统一 IP 资产圣经（IPAssetBible）REST API 路由。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from src.api.helpers import get_workspace, validate_id
from src.novel.services.asset_bible import (
    MEDIA_TYPE_BY_EXT,
    IPAssetBible,
    assign_still_to_slot,
    compute_asset_bible_stats,
    list_novel_stills,
    load_or_init_asset_bible,
    resolve_safe_novel_asset_path,
    save_asset_bible,
    sync_from_workshops,
    sync_voices_to_asset_bible,
)
from src.tts.audio_drama import AVAILABLE_ZH_VOICES

log = logging.getLogger("api.asset_bible")

router = APIRouter(prefix="/api/novels", tags=["asset-bible"])


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class SyncFromWorkshopsRequest(BaseModel):
    chapter_number: Optional[int] = Field(default=None, ge=1)
    auto_fill_stills: bool = True
    sync_visuals: bool = True
    cast_overrides: Optional[dict[str, str]] = None


class AssignStillRequest(BaseModel):
    rel_path: str
    target: Literal["cover", "protagonist", "world", "highlight", "character"]
    character_name: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _novel_dir(novel_id: str) -> Path:
    validate_id(novel_id)
    base = (Path(get_workspace()) / "novels").resolve()
    novel_dir = (base / novel_id).resolve()
    if not novel_dir.is_relative_to(base) or novel_dir == base:
        raise HTTPException(400, f"Invalid novel_id: {novel_id!r}")
    if not (novel_dir / "novel.json").is_file():
        raise HTTPException(404, f"Novel not found: {novel_id}")
    return novel_dir


def _build_full_response(
    novel_id: str,
    novel_dir: Path,
    bible: IPAssetBible,
) -> dict[str, Any]:
    stills = list_novel_stills(novel_dir, novel_id)
    stats = compute_asset_bible_stats(bible, stills)
    return {
        "status": "ok",
        "asset_bible": bible.model_dump(),
        "stills": stills,
        "available_voices": AVAILABLE_ZH_VOICES,
        "stats": stats,
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/{novel_id}/asset-bible")
def get_asset_bible(novel_id: str):
    """读取（或自动冷启动引导）小说统一 IP 资产圣经与剧照库。"""
    novel_dir = _novel_dir(novel_id)
    try:
        bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return _build_full_response(novel_id, novel_dir, bible)


@router.put("/{novel_id}/asset-bible")
def update_asset_bible(
    novel_id: str,
    payload: dict[str, Any] = Body(...),
):
    """校验并原子保存统一 IP 资产圣经（支持 ``{asset_bible: {...}}`` 或平铺字段）。"""
    novel_dir = _novel_dir(novel_id)

    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid request body")

    raw = (
        dict(payload["asset_bible"])
        if isinstance(payload.get("asset_bible"), dict)
        else dict(payload)
    )
    raw["novel_id"] = novel_id

    try:
        bible = IPAssetBible.model_validate(raw)
    except ValidationError as exc:
        raise HTTPException(422, f"资产圣经格式校验失败: {exc}") from exc

    try:
        saved = save_asset_bible(novel_dir, bible)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    return _build_full_response(novel_id, novel_dir, saved)


@router.post("/{novel_id}/asset-bible/sync-from-workshops")
def sync_asset_bible_from_workshops(
    novel_id: str,
    req: Optional[SyncFromWorkshopsRequest] = Body(default=None),
):
    """从广播剧台本与漫剧分镜表拉取最新音色/定妆，并可选自动填充空 PPT 剧照槽位。"""
    novel_dir = _novel_dir(novel_id)
    body = req or SyncFromWorkshopsRequest()

    try:
        bible, synced = sync_from_workshops(
            novel_dir,
            chapter_number=body.chapter_number,
            auto_fill_stills=body.auto_fill_stills,
            sync_visuals=body.sync_visuals,
        )
        if body.cast_overrides:
            clean_overrides = {
                str(k).strip(): str(v).strip()
                for k, v in body.cast_overrides.items()
                if str(k).strip() and str(v).strip()
            }
            if clean_overrides:
                bible = sync_voices_to_asset_bible(novel_dir, clean_overrides)
                synced["voices_updated"] = max(
                    synced.get("voices_updated", 0), len(clean_overrides)
                )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    stills = list_novel_stills(novel_dir, novel_id)
    stats = compute_asset_bible_stats(bible, stills)
    return {
        "status": "ok",
        "synced": synced,
        "asset_bible": bible.model_dump(),
        "stills": stills,
        "stats": stats,
    }


@router.post("/{novel_id}/asset-bible/assign-still")
def assign_still_endpoint(
    novel_id: str,
    req: AssignStillRequest,
):
    """将指定剧照绑定至 PPT 关键槽位（cover/protagonist/world/highlight）或角色参考图。"""
    novel_dir = _novel_dir(novel_id)

    try:
        bible = assign_still_to_slot(
            novel_dir,
            req.rel_path,
            req.target,
            character_name=req.character_name,
        )
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc)) from exc

    stills = list_novel_stills(novel_dir, novel_id)
    stats = compute_asset_bible_stats(bible, stills)
    return {
        "status": "ok",
        "asset_bible": bible.model_dump(),
        "stills": stills,
        "stats": stats,
    }


@router.get("/{novel_id}/asset-bible/media")
def get_asset_bible_media(
    novel_id: str,
    path: str = Query(..., description="相对 novel_dir 的受控媒体路径，如 storyboards/chapter_001_shot_01.png"),
):
    """安全流式返回受控目录（storyboards/ 或 assets/）内的剧照图片。"""
    novel_dir = _novel_dir(novel_id)

    try:
        resolved = resolve_safe_novel_asset_path(path, novel_dir, must_exist=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    if resolved is None:
        raise HTTPException(400, "媒体路径不能为空")

    media_type = MEDIA_TYPE_BY_EXT.get(resolved.suffix.lower(), "application/octet-stream")
    return FileResponse(str(resolved), media_type=media_type)
