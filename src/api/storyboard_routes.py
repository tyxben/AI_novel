"""小说章节一键转推文漫剧分镜 REST 接口。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from src.api.helpers import (
    extract_api_keys,
    get_workspace,
    submit_to_queue,
    validate_id,
)
from src.utils.api_keys import clear_thread_keys, set_thread_keys
from src.video.d1_vision_qc import load_default_decision_gate
from src.video.novel_to_storyboard import (
    ChapterStoryboard,
    export_storyboard_script,
    generate_chapter_storyboard,
    load_storyboard,
    regenerate_shot_image,
    save_storyboard,
    storyboard_shot_image_path,
)

log = logging.getLogger("api.storyboard")

router = APIRouter(prefix="/api/novels", tags=["storyboard"])


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class StoryboardGenerateRequest(BaseModel):
    """生成章节分镜请求参数（均可选）。"""

    target_shots: int = Field(default=8, ge=1, le=24)
    style: str = "国风仙侠电影感"
    use_decision_gate: bool = True


class StoryboardSaveRequest(BaseModel):
    """保存前端编辑后的完整分镜表。"""

    storyboard: dict[str, Any]


class ShotRegenerateImageRequest(BaseModel):
    """重绘单个分镜画面请求参数（均可选）。"""

    visual_prompt: Optional[str] = None
    run_d1_qc: bool = True


class StoryboardRenderRequest(BaseModel):
    """提交分镜视频合成任务的可选配置。"""

    run_mode: str = "classic"
    budget_mode: bool = False
    quality_threshold: Optional[float] = None
    config: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _novel_dir(novel_id: str) -> Path:
    validate_id(novel_id)
    novel_dir = Path(get_workspace()) / "novels" / novel_id
    if not (novel_dir / "novel.json").exists():
        raise HTTPException(404, f"Novel not found: {novel_id}")
    return novel_dir


def _validate_chapter_num(chapter_num: int) -> None:
    if chapter_num < 1:
        raise HTTPException(400, f"Invalid chapter_num: {chapter_num}")


def _is_key_or_backend_config_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    keywords = (
        "api key",
        "api_key",
        "需要 api key",
        "未配置",
        "未设置",
        "token",
        "unauthorized",
        "401",
        "siliconflow",
        "dashscope",
        "together",
        "diffusers",
        "unknown image backend",
    )
    return any(k in msg for k in keywords)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/{novel_id}/chapters/{chapter_num}/storyboard")
def get_chapter_storyboard(novel_id: str, chapter_num: int):
    """读取章节漫剧分镜表（未生成时返回 exists=false）。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)
    sb = load_storyboard(novel_dir, chapter_num)
    return {
        "novel_id": novel_id,
        "chapter_number": chapter_num,
        "exists": sb is not None,
        "storyboard": sb.model_dump() if sb is not None else None,
        "shot_image_base_url": f"/api/novels/{novel_id}/chapters/{chapter_num}/storyboard/shots",
    }


@router.post("/{novel_id}/chapters/{chapter_num}/storyboard/generate")
def generate_storyboard_endpoint(
    novel_id: str,
    chapter_num: int,
    req: Optional[StoryboardGenerateRequest] = Body(default=None),
):
    """一键将小说章节转为漫剧分镜表并落盘。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)
    body = req or StoryboardGenerateRequest()

    gate = load_default_decision_gate() if body.use_decision_gate else None
    try:
        sb = generate_chapter_storyboard(
            novel_dir,
            chapter_num,
            target_shots=body.target_shots,
            style=body.style,
            decision_gate=gate,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:
        log.exception("生成章节分镜失败 novel=%s ch=%d", novel_id, chapter_num)
        raise HTTPException(500, f"生成章节分镜失败: {exc}") from exc

    return {
        "status": "ok",
        "storyboard": sb.model_dump(),
    }


@router.put("/{novel_id}/chapters/{chapter_num}/storyboard")
def save_storyboard_endpoint(
    novel_id: str,
    chapter_num: int,
    req: StoryboardSaveRequest,
):
    """校验并保存前端编辑后的完整分镜表。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)

    payload = dict(req.storyboard or {})
    payload.setdefault("novel_id", novel_id)
    payload["chapter_number"] = chapter_num

    try:
        sb = ChapterStoryboard.model_validate(payload)
    except ValidationError as exc:
        raise HTTPException(422, f"分镜表格式校验失败: {exc}") from exc

    save_storyboard(novel_dir, sb)
    return {
        "status": "ok",
        "storyboard": sb.model_dump(),
    }


@router.post("/{novel_id}/chapters/{chapter_num}/storyboard/shots/{shot_id}/regenerate-image")
def regenerate_shot_image_endpoint(
    novel_id: str,
    chapter_num: int,
    shot_id: int,
    request: Request,
    req: Optional[ShotRegenerateImageRequest] = Body(default=None),
):
    """重绘指定分镜画面，并按需触发 d1-2B 免费视觉质检。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)
    body = req or ShotRegenerateImageRequest()
    keys = extract_api_keys(request)

    if keys:
        set_thread_keys(keys)
    try:
        gate = load_default_decision_gate() if body.run_d1_qc else None
        shot = regenerate_shot_image(
            novel_dir,
            chapter_num,
            shot_id,
            custom_prompt=body.visual_prompt,
            decision_gate=gate,
            run_d1_qc=body.run_d1_qc,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        if "shot_id" in str(exc):
            raise HTTPException(404, str(exc)) from exc
        raise HTTPException(400, f"生图参数或配置无效: {exc}") from exc
    except (RuntimeError, ImportError) as exc:
        if _is_key_or_backend_config_error(exc):
            raise HTTPException(
                400,
                f"当前生图后端未就绪或缺少 API Key，请先在设置页配置生图 Key：{exc}",
            ) from exc
        raise HTTPException(503, f"图片生成服务暂不可用：{exc}") from exc
    except Exception as exc:
        if _is_key_or_backend_config_error(exc):
            raise HTTPException(
                400,
                f"当前生图后端未就绪或缺少 API Key，请先在设置页配置生图 Key：{exc}",
            ) from exc
        log.warning("重绘分镜图片失败 novel=%s ch=%d shot=%d: %s", novel_id, chapter_num, shot_id, exc)
        raise HTTPException(503, f"生图请求失败：{exc}") from exc
    finally:
        if keys:
            clear_thread_keys()

    return {
        "status": "ok",
        "shot": shot.model_dump(),
    }


@router.get("/{novel_id}/chapters/{chapter_num}/storyboard/shots/{shot_id}/image")
def get_shot_image_endpoint(novel_id: str, chapter_num: int, shot_id: int):
    """返回指定分镜已生成的 PNG 预览图。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)

    img_path = storyboard_shot_image_path(novel_dir, chapter_num, shot_id)
    if not img_path.exists():
        # 兼容分镜 JSON 中记录的相对/自定义路径（仅限 storyboards 目录内防越权）
        sb = load_storyboard(novel_dir, chapter_num)
        if sb is not None:
            for s in sb.shots:
                if s.shot_id == shot_id and s.image_path:
                    cand = Path(s.image_path)
                    try:
                        sb_root = (novel_dir / "storyboards").resolve()
                        if cand.exists() and cand.resolve().is_relative_to(sb_root):
                            img_path = cand
                            break
                    except Exception:
                        pass

    if not img_path.exists():
        raise HTTPException(
            404,
            f"分镜图尚未生成: chapter={chapter_num}, shot_id={shot_id}",
        )

    return FileResponse(str(img_path), media_type="image/png")


@router.post("/{novel_id}/chapters/{chapter_num}/storyboard/render")
def render_storyboard_endpoint(
    novel_id: str,
    chapter_num: int,
    request: Request,
    req: Optional[StoryboardRenderRequest] = Body(default=None),
):
    """将确认后的分镜表导出为脚本并提交后台 ``video_generate`` 渲染任务。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)
    body = req or StoryboardRenderRequest()

    sb = load_storyboard(novel_dir, chapter_num)
    if sb is None:
        raise HTTPException(404, f"第 {chapter_num} 章分镜表尚未生成，请先生成分镜")
    if not sb.shots:
        raise HTTPException(400, "分镜表为空，无法提交视频合成任务")

    script_path = export_storyboard_script(novel_dir, sb)
    keys = extract_api_keys(request)
    task_id = submit_to_queue(
        "video_generate",
        {
            "input_file": str(script_path),
            "run_mode": body.run_mode,
            "budget_mode": body.budget_mode,
            "quality_threshold": body.quality_threshold,
            "config": body.config,
            "novel_id": novel_id,
            "chapter_number": chapter_num,
        },
        keys=keys,
    )
    return {
        "status": "queued",
        "task_id": task_id,
        "script_path": str(script_path),
    }
