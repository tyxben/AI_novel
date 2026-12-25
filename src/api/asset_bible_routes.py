"""统一 IP 资产圣经（IPAssetBible）REST API 路由。"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from src.api.helpers import extract_api_keys, get_workspace, validate_id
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
from src.novel.services.character_portrait import generate_character_portrait
from src.novel.services.ip_bundle_exporter import build_ip_delivery_bundle
from src.tts.audio_drama import AVAILABLE_ZH_VOICES
from src.tts.custom_voice_provider import ALLOWED_VOICE_REF_EXTENSIONS
from src.utils.api_keys import clear_thread_keys, get_thread_keys, set_thread_keys

log = logging.getLogger("api.asset_bible")

router = APIRouter(prefix="/api/novels", tags=["asset-bible"])

MAX_REF_AUDIO_BYTES = 10 * 1024 * 1024
_UPLOAD_CHUNK_SIZE = 256 * 1024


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


class GeneratePortraitRequest(BaseModel):
    """角色定妆立绘生成参数。"""

    style: Optional[str] = None
    appearance_prompt: Optional[str] = None
    max_qc_retries: int = Field(default=2, ge=0, le=3)
    use_decision_gate: bool = True
    allow_offline_card: bool = True


class ExportBundleRequest(BaseModel):
    """一键导出完整 IP 交付压缩包配置。"""

    include_novel: bool = True
    include_audio_drama: bool = True
    include_storyboards: bool = True
    include_ppt: bool = True
    auto_generate_ppt: bool = True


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


def _atomic_write_bytes(dest_path: Path, content: bytes) -> None:
    """原子写入二进制文件，避免并发覆盖或半截文件。"""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest_path.parent,
            prefix=f".{dest_path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(content)
        os.replace(tmp_path, dest_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _safe_unlink_voice_ref(novel_dir: Path, raw_ref_path: str | None) -> None:
    """安全删除位于 ``{novel_dir}/assets/voice_refs/`` 内的旧参考音频文件，忽略符号链接与越权路径。"""
    if not raw_ref_path:
        return
    raw_str = str(raw_ref_path).strip()
    if not raw_str or "\x00" in raw_str:
        return
    raw_p = Path(raw_str)
    if ".." in raw_p.parts:
        return

    novel_root = novel_dir.resolve()
    voice_refs_root = (novel_root / "assets" / "voice_refs").resolve()
    cand = raw_p if raw_p.is_absolute() else (novel_root / raw_p)
    if cand.is_symlink():
        return
    try:
        resolved = cand.resolve()
    except Exception:
        return
    if not (resolved.is_relative_to(voice_refs_root) and resolved != voice_refs_root):
        return
    if resolved.is_file():
        resolved.unlink(missing_ok=True)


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


@router.post("/{novel_id}/asset-bible/characters/{character_name}/generate-portrait")
def generate_character_portrait_endpoint(
    novel_id: str,
    character_name: str,
    request: Request,
    req: Optional[GeneratePortraitRequest] = Body(default=None),
):
    """一键生成角色定妆立绘并自动锁定绑定至统一 IP 资产圣经。"""
    novel_dir = _novel_dir(novel_id)
    body = req or GeneratePortraitRequest()
    keys = extract_api_keys(request)
    prev_keys = get_thread_keys()

    if keys:
        merged_keys = dict(prev_keys)
        merged_keys.update(keys)
        set_thread_keys(merged_keys)

    try:
        result = generate_character_portrait(
            novel_dir,
            character_name,
            style=body.style,
            appearance_prompt=body.appearance_prompt,
            max_qc_retries=body.max_qc_retries,
            use_decision_gate=body.use_decision_gate,
            allow_offline_card=body.allow_offline_card,
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        if keys:
            if prev_keys:
                set_thread_keys(prev_keys)
            else:
                clear_thread_keys()

    updated_bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    stills = list_novel_stills(novel_dir, novel_id)
    stats = compute_asset_bible_stats(updated_bible, stills)
    return {
        **result,
        "asset_bible": updated_bible.model_dump(),
        "stills": stills,
        "stats": stats,
    }


@router.post("/{novel_id}/asset-bible/characters/{character_name}/reference-audio")
async def upload_character_reference_audio(
    novel_id: str,
    character_name: str,
    file: UploadFile = File(...),
    reference_audio_text: Optional[str] = Form(default=None),
):
    """上传并绑定角色零样本克隆参考音频至 ``assets/voice_refs/``。"""
    novel_dir = _novel_dir(novel_id)

    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_VOICE_REF_EXTENSIONS:
        await file.close()
        raise HTTPException(
            400,
            f"不支持的参考音频格式 {ext or '(无扩展名)'}，仅支持: "
            f"{', '.join(sorted(ALLOWED_VOICE_REF_EXTENSIONS))}",
        )

    chunks: list[bytes] = []
    total_size = 0
    try:
        while True:
            chunk = await file.read(_UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            total_size += len(chunk)
            if total_size > MAX_REF_AUDIO_BYTES:
                raise HTTPException(
                    413,
                    f"参考音频文件过大，单文件上限为 {MAX_REF_AUDIO_BYTES // (1024 * 1024)} MB",
                )
            chunks.append(chunk)
    finally:
        await file.close()

    if total_size == 0:
        raise HTTPException(400, "参考音频文件不能为空（0 字节）")

    target_name = (character_name or "").strip()
    try:
        bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    matched = next((c for c in bible.characters if c.name.strip() == target_name), None)
    if matched is None:
        raise HTTPException(404, f"资产圣经中未找到角色: {target_name!r}")

    digest = hashlib.sha1(target_name.encode("utf-8")).hexdigest()[:12]
    filename = f"char_{digest}{ext}"
    rel_path = f"assets/voice_refs/{filename}"
    dest_path = (novel_dir / "assets" / "voice_refs" / filename).resolve()
    voice_refs_root = (novel_dir / "assets" / "voice_refs").resolve()
    if not dest_path.is_relative_to(voice_refs_root) or dest_path == voice_refs_root:
        raise HTTPException(400, "非法的参考音频保存路径")

    content = b"".join(chunks)
    old_ref = matched.reference_audio
    _atomic_write_bytes(dest_path, content)

    matched.reference_audio = rel_path
    if reference_audio_text is not None:
        matched.reference_audio_text = reference_audio_text.strip()

    try:
        saved = save_asset_bible(novel_dir, bible)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if old_ref and old_ref != rel_path:
        _safe_unlink_voice_ref(novel_dir, old_ref)

    stills = list_novel_stills(novel_dir, novel_id)
    stats = compute_asset_bible_stats(saved, stills)
    return {
        "status": "ok",
        "character_name": matched.name,
        "reference_audio": rel_path,
        "reference_audio_text": matched.reference_audio_text,
        "audio_url": f"/api/novels/{novel_id}/asset-bible/media?path={rel_path}",
        "size_bytes": len(content),
        "asset_bible": saved.model_dump(),
        "stills": stills,
        "stats": stats,
    }


@router.delete("/{novel_id}/asset-bible/characters/{character_name}/reference-audio")
def delete_character_reference_audio(
    novel_id: str,
    character_name: str,
):
    """清除角色参考音频绑定并安全删除 ``assets/voice_refs/`` 下的托管音频文件。"""
    novel_dir = _novel_dir(novel_id)
    target_name = (character_name or "").strip()

    try:
        bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    matched = next((c for c in bible.characters if c.name.strip() == target_name), None)
    if matched is None:
        raise HTTPException(404, f"资产圣经中未找到角色: {target_name!r}")

    old_ref = matched.reference_audio
    matched.reference_audio = None
    matched.reference_audio_text = ""

    try:
        saved = save_asset_bible(novel_dir, bible)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if old_ref:
        _safe_unlink_voice_ref(novel_dir, old_ref)

    stills = list_novel_stills(novel_dir, novel_id)
    stats = compute_asset_bible_stats(saved, stills)
    return {
        "status": "ok",
        "character_name": matched.name,
        "asset_bible": saved.model_dump(),
        "stills": stills,
        "stats": stats,
    }


@router.get("/{novel_id}/asset-bible/media")
def get_asset_bible_media(
    novel_id: str,
    path: str = Query(..., description="相对 novel_dir 的受控媒体路径，如 storyboards/chapter_001_shot_01.png 或 assets/voice_refs/char_xxx.wav"),
):
    """安全流式返回受控目录（storyboards/ 或 assets/）内的剧照图片与角色参考音频。"""
    novel_dir = _novel_dir(novel_id)

    try:
        resolved = resolve_safe_novel_asset_path(
            path, novel_dir, must_exist=True, allow_audio=True
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    if resolved is None:
        raise HTTPException(400, "媒体路径不能为空")

    media_type = MEDIA_TYPE_BY_EXT.get(resolved.suffix.lower(), "application/octet-stream")
    return FileResponse(str(resolved), media_type=media_type)


@router.post("/{novel_id}/export-bundle")
def export_ip_delivery_bundle(
    novel_id: str,
    req: Optional[ExportBundleRequest] = Body(default=None),
):
    """一键打包导出完整 IP 交付压缩包（正文+资产圣经+广播剧+漫剧视频+路演PPT+MANIFEST）。"""
    novel_dir = _novel_dir(novel_id)
    body = req or ExportBundleRequest()
    workspace = Path(get_workspace())

    try:
        bundle_path, manifest = build_ip_delivery_bundle(
            novel_dir,
            workspace,
            include_novel=body.include_novel,
            include_audio_drama=body.include_audio_drama,
            include_storyboards=body.include_storyboards,
            include_ppt=body.include_ppt,
            auto_generate_ppt=body.auto_generate_ppt,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        log.exception("导出 IP 交付资产包失败 novel=%s", novel_id)
        raise HTTPException(500, f"导出 IP 交付资产包失败: {exc}") from exc

    return {
        "status": "ok",
        "bundle_filename": bundle_path.name,
        "download_url": f"/api/novels/{novel_id}/export-bundle/download",
        "size_bytes": bundle_path.stat().st_size if bundle_path.is_file() else 0,
        "manifest": manifest,
    }


@router.get("/{novel_id}/export-bundle/download")
def download_ip_delivery_bundle(novel_id: str):
    """下载已打包的完整 IP 交付 ZIP 压缩包。"""
    novel_dir = _novel_dir(novel_id)
    exports_dir = (novel_dir / "exports").resolve()
    cand = exports_dir / f"{novel_id}_ip_bundle.zip"
    if cand.is_symlink():
        raise HTTPException(400, "Invalid bundle path")
    resolved = cand.resolve()
    if not resolved.is_relative_to(exports_dir) or resolved == exports_dir:
        raise HTTPException(400, "Invalid bundle path")
    if not resolved.is_file():
        raise HTTPException(404, f"IP delivery bundle not built yet for novel: {novel_id}")

    return FileResponse(
        path=str(resolved),
        media_type="application/zip",
        filename=resolved.name,
    )
