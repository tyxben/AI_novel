"""小说章节一键转推文漫剧分镜 REST 接口。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from src.api.helpers import (
    extract_api_keys,
    get_workspace,
    submit_to_queue,
    validate_id,
)
from src.tts.audio_drama import resolve_safe_bgm_path
from src.utils.api_keys import clear_thread_keys, set_thread_keys
from src.video.d1_vision_qc import load_default_decision_gate
from src.video.novel_to_storyboard import (
    ChapterStoryboard,
    export_storyboard_script,
    generate_chapter_storyboard,
    load_storyboard,
    regenerate_shot_image,
    resolve_safe_shot_clip_path,
    resolve_safe_shot_image_path,
    save_storyboard,
    storyboard_shot_image_path,
)
from src.video.storyboard_auto_producer import auto_produce_chapter_storyboard
from src.video.storyboard_renderer import (
    _probe_duration,
    render_storyboard_to_video,
    storyboard_subtitle_path,
    storyboard_video_path,
)
from src.videogen.video_generator import (
    SUPPORTED_VIDEO_BACKENDS,
    get_video_backends_status,
)

log = logging.getLogger("api.storyboard")

router = APIRouter(prefix="/api/novels", tags=["storyboard"])


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class StoryboardGenerateRequest(BaseModel):
    """生成章节分镜请求参数（均可选）。"""

    target_shots: int = Field(default=8, ge=1, le=24)
    style: Optional[str] = None
    use_decision_gate: bool = True


class StoryboardSaveRequest(BaseModel):
    """保存前端编辑后的完整分镜表。"""

    storyboard: dict[str, Any]


class ShotRegenerateImageRequest(BaseModel):
    """重绘单个分镜画面请求参数（均可选）。"""

    visual_prompt: Optional[str] = None
    run_d1_qc: bool = True


class StoryboardRenderRequest(BaseModel):
    """分镜视频合成配置（支持新版所见即所得成片及旧版队列参数向后兼容）。"""

    use_multi_role_audio: bool = True
    use_ai_video: bool = False
    video_backend: Optional[str] = None
    max_ai_video_shots: int = Field(default=3, ge=0, le=20)
    max_ai_video_budget_usd: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    reuse_cached_i2v: bool = True
    async_mode: bool = False
    bgm_path: Optional[str] = None
    bgm_volume: float = Field(default=0.12, ge=0.0, le=1.0)
    transition: Literal[
        "none", "fade", "smoothleft", "wipeleft", "dissolve", "zoomin"
    ] = "fade"
    transition_duration: float = Field(default=0.35, ge=0.0, le=1.5)
    bgm_ducking: bool = True

    # 旧版 video_generate 队列兼容字段
    run_mode: str = "classic"
    budget_mode: bool = False
    quality_threshold: Optional[float] = None
    config: dict[str, Any] = Field(default_factory=dict)


class StoryboardAutoProduceRequest(BaseModel):
    """无人值守全自动章节漫剧生产配置。"""

    target_shots: int = Field(default=8, ge=1, le=24)
    max_qc_retries: int = Field(default=2, ge=0, le=3)
    force_regenerate_images: bool = False
    use_decision_gate: bool = True
    use_audio_drama: bool = True
    use_ai_video: bool = False
    video_backend: Optional[str] = None
    max_ai_video_shots: int = Field(default=3, ge=0, le=20)
    max_ai_video_budget_usd: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    reuse_cached_i2v: bool = True
    sync_to_asset_bible: bool = True
    image_provider: Optional[str] = None
    async_mode: bool = True


_LEGACY_RENDER_FIELDS = frozenset({"run_mode", "budget_mode", "quality_threshold", "config"})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _novel_dir(novel_id: str) -> Path:
    validate_id(novel_id)
    base = (Path(get_workspace()) / "novels").resolve()
    novel_dir = (base / novel_id).resolve()
    if not novel_dir.is_relative_to(base) or novel_dir == base:
        raise HTTPException(400, f"Invalid novel_id: {novel_id!r}")
    if not (novel_dir / "novel.json").exists():
        raise HTTPException(404, f"Novel not found: {novel_id}")
    return novel_dir


def _validate_chapter_num(chapter_num: int) -> None:
    if chapter_num < 1:
        raise HTTPException(400, f"Invalid chapter_num: {chapter_num}")


def _validate_shot_id(shot_id: int) -> None:
    if shot_id < 1:
        raise HTTPException(400, f"Invalid shot_id: {shot_id}")


def _validate_video_backend(video_backend: Optional[str]) -> Optional[str]:
    if video_backend is None or not str(video_backend).strip():
        return None
    norm = str(video_backend).strip().lower()
    if norm not in SUPPORTED_VIDEO_BACKENDS:
        raise HTTPException(
            400,
            f"不支持的 AI 视频后端 {video_backend!r}，可选: {', '.join(SUPPORTED_VIDEO_BACKENDS)}",
        )
    return norm


def _bgm_allowed_roots(novel_dir: Path) -> list[Path]:
    workspace = Path(get_workspace())
    return [
        novel_dir / "bgm",
        novel_dir / "audio_drama",
        workspace / "assets" / "bgm",
    ]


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


def _resolve_storyboard_video(novel_dir: Path, chapter_num: int, sb: ChapterStoryboard | None = None) -> Path | None:
    """安全定位已合成的章节漫剧 MP4 文件（仅限 storyboards/ 目录内）。"""
    default_path = storyboard_video_path(novel_dir, chapter_num)
    if default_path.is_file():
        return default_path

    if sb is None:
        sb = load_storyboard(novel_dir, chapter_num)
    if sb is not None and sb.video_path:
        cand = Path(sb.video_path)
        try:
            sb_root = (novel_dir / "storyboards").resolve()
            if cand.is_file() and cand.resolve().is_relative_to(sb_root):
                return cand
        except Exception:
            pass
    return None


@router.get("/{novel_id}/chapters/{chapter_num}/storyboard")
def get_chapter_storyboard(novel_id: str, chapter_num: int, request: Request):
    """读取章节漫剧分镜表（未生成时返回 exists=false），并附带成片与字幕状态。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)
    sb = load_storyboard(novel_dir, chapter_num)
    video_file = _resolve_storyboard_video(novel_dir, chapter_num, sb)
    srt_file = storyboard_subtitle_path(novel_dir, chapter_num)
    has_video = video_file is not None
    has_subtitle = srt_file.is_file()
    size_bytes = video_file.stat().st_size if video_file is not None else None
    duration_sec = None
    if video_file is not None:
        probed = _probe_duration(video_file)
        if probed > 0:
            duration_sec = round(probed, 2)

    keys = extract_api_keys(request)
    if keys:
        set_thread_keys(keys)
    try:
        try:
            from src.config_manager import load_config

            cfg = load_config()
        except Exception:
            cfg = None
        video_backends = get_video_backends_status(cfg)
    finally:
        if keys:
            clear_thread_keys()

    return {
        "novel_id": novel_id,
        "chapter_number": chapter_num,
        "exists": sb is not None,
        "shot_count": len(sb.shots) if sb is not None else 0,
        "storyboard": sb.model_dump() if sb is not None else None,
        "shot_image_base_url": f"/api/novels/{novel_id}/chapters/{chapter_num}/storyboard/shots",
        "has_video": has_video,
        "video_url": (
            f"/api/novels/{novel_id}/chapters/{chapter_num}/storyboard/video"
            if has_video
            else None
        ),
        "size_bytes": size_bytes,
        "duration_sec": duration_sec,
        "has_subtitle": has_subtitle,
        "subtitle_url": (
            f"/api/novels/{novel_id}/chapters/{chapter_num}/storyboard/subtitle"
            if has_subtitle
            else None
        ),
        "asset_bible_linked": (novel_dir / "asset_bible.json").is_file(),
        "video_backends": video_backends,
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

    # 严格校验所有 shot.image_path、shot.i2v_clip_path 与 video_path 位于 storyboards 受控目录内
    try:
        sb_root = (novel_dir / "storyboards").resolve()
        for shot in sb.shots:
            if shot.image_path:
                resolved = resolve_safe_shot_image_path(shot.image_path, novel_dir)
                shot.image_path = str(resolved) if resolved is not None else None
            if shot.i2v_clip_path:
                resolved_clip = resolve_safe_shot_clip_path(shot.i2v_clip_path, novel_dir)
                shot.i2v_clip_path = (
                    f"storyboards/{resolved_clip.relative_to(sb_root).as_posix()}"
                    if resolved_clip is not None
                    else None
                )
        if sb.video_path:
            resolved_vid = resolve_safe_shot_image_path(sb.video_path, novel_dir)
            sb.video_path = str(resolved_vid) if resolved_vid is not None else None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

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
    _validate_shot_id(shot_id)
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
    _validate_shot_id(shot_id)
    novel_dir = _novel_dir(novel_id)

    img_path = storyboard_shot_image_path(novel_dir, chapter_num, shot_id)
    if not img_path.exists():
        # 兼容分镜 JSON 中记录的相对/自定义路径（仅限 storyboards 目录内防越权）
        sb = load_storyboard(novel_dir, chapter_num)
        if sb is not None:
            for s in sb.shots:
                if s.shot_id == shot_id and s.image_path:
                    try:
                        cand = resolve_safe_shot_image_path(s.image_path, novel_dir)
                        if cand is not None and cand.is_file():
                            img_path = cand
                            break
                    except ValueError:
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
    """将确认后的分镜表合成为有声漫剧 MP4 + SRT（支持同步直出、异步队列与旧版兼容）。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)

    sb = load_storyboard(novel_dir, chapter_num)
    if sb is None:
        raise HTTPException(404, f"第 {chapter_num} 章分镜表尚未生成，请先生成分镜")
    if not sb.shots:
        raise HTTPException(400, "分镜表为空，无法提交视频合成任务")

    keys = extract_api_keys(request)

    # 向后兼容：无请求体或仅传旧版 video_generate 字段时，沿用原有后台脚本队列流程
    is_legacy_call = req is None or (
        bool(req.model_fields_set) and req.model_fields_set.issubset(_LEGACY_RENDER_FIELDS)
    )
    body = req or StoryboardRenderRequest()
    if is_legacy_call:
        script_path = export_storyboard_script(novel_dir, sb)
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

    # 提前校验 video_backend 与 bgm_path（无论同步还是异步模式，均直接返回 HTTP 400）
    norm_video_backend = _validate_video_backend(body.video_backend)

    safe_bgm_str: str | None = None
    if body.bgm_path:
        try:
            safe_bgm = resolve_safe_bgm_path(body.bgm_path, _bgm_allowed_roots(novel_dir))
            safe_bgm_str = str(safe_bgm) if safe_bgm is not None else None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    # 异步模式：提交 storyboard_render 任务队列
    if body.async_mode:
        script_path = export_storyboard_script(novel_dir, sb)
        task_id = submit_to_queue(
            "storyboard_render",
            {
                "novel_id": novel_id,
                "chapter_number": chapter_num,
                "use_multi_role_audio": body.use_multi_role_audio,
                "use_ai_video": body.use_ai_video,
                "video_backend": norm_video_backend,
                "max_ai_video_shots": body.max_ai_video_shots,
                "max_ai_video_budget_usd": body.max_ai_video_budget_usd,
                "reuse_cached_i2v": body.reuse_cached_i2v,
                "bgm_path": safe_bgm_str,
                "bgm_volume": body.bgm_volume,
                "transition": body.transition,
                "transition_duration": body.transition_duration,
                "bgm_ducking": body.bgm_ducking,
                "script_path": str(script_path),
            },
            keys=keys,
        )
        return {
            "status": "queued",
            "task_id": task_id,
            "script_path": str(script_path),
        }

    # 同步模式（默认）：所见即所得直接合成 MP4 + SRT
    if keys:
        set_thread_keys(keys)
    owned_video_gen = None
    try:
        video_gen = None
        if body.use_ai_video and body.max_ai_video_shots > 0:
            try:
                from src.config_manager import load_config
                from src.videogen.video_generator import (
                    build_videogen_config,
                    create_video_generator,
                )

                cfg = load_config()
                vg_cfg = build_videogen_config(
                    cfg,
                    norm_video_backend,
                    project_id=novel_id,
                    output_dir=novel_dir / "storyboards" / "i2v_tmp",
                )
                video_gen = create_video_generator(vg_cfg)
                owned_video_gen = video_gen
            except Exception as exc:
                log.warning("AI 视频后端初始化失败，将自动降级为 Ken Burns: %s", exc)

        gate = load_default_decision_gate()
        result = render_storyboard_to_video(
            novel_dir,
            chapter_num,
            use_multi_role_audio=body.use_multi_role_audio,
            use_ai_video=body.use_ai_video,
            video_backend=norm_video_backend,
            max_ai_video_shots=body.max_ai_video_shots,
            max_ai_video_budget_usd=body.max_ai_video_budget_usd,
            reuse_cached_i2v=body.reuse_cached_i2v,
            decision_gate=gate,
            video_gen=video_gen,
            bgm_path=safe_bgm_str,
            bgm_volume=body.bgm_volume,
            transition=body.transition,
            transition_duration=body.transition_duration,
            bgm_ducking=body.bgm_ducking,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        if "ffmpeg" in str(exc).lower():
            raise HTTPException(503, str(exc)) from exc
        if _is_key_or_backend_config_error(exc):
            raise HTTPException(400, str(exc)) from exc
        log.warning("漫剧成片合成失败 novel=%s ch=%d: %s", novel_id, chapter_num, exc)
        raise HTTPException(503, f"漫剧视频合成失败：{exc}") from exc
    except Exception as exc:
        log.exception("漫剧成片合成异常 novel=%s ch=%d", novel_id, chapter_num)
        raise HTTPException(503, f"漫剧视频合成失败：{exc}") from exc
    finally:
        if owned_video_gen is not None:
            try:
                owned_video_gen.close()
            except Exception:
                pass
        if keys:
            clear_thread_keys()

    return {
        "status": "ok",
        "video_url": f"/api/novels/{novel_id}/chapters/{chapter_num}/storyboard/video",
        "subtitle_url": f"/api/novels/{novel_id}/chapters/{chapter_num}/storyboard/subtitle",
        **result,
    }


@router.post("/{novel_id}/chapters/{chapter_num}/storyboard/auto-produce")
def auto_produce_storyboard_endpoint(
    novel_id: str,
    chapter_num: int,
    request: Request,
    req: Optional[StoryboardAutoProduceRequest] = Body(default=None),
):
    """无人值守一键全自动生产章节有声漫剧（分镜 → 逐镜生图+d1质检重试 → 资产圣经同步 → 广播剧 → MP4+SRT）。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)
    body = req or StoryboardAutoProduceRequest()
    norm_video_backend = _validate_video_backend(body.video_backend)
    keys = extract_api_keys(request)

    if body.async_mode:
        task_id = submit_to_queue(
            "storyboard_auto_produce",
            {
                "novel_id": novel_id,
                "chapter_number": chapter_num,
                "target_shots": body.target_shots,
                "max_qc_retries": body.max_qc_retries,
                "force_regenerate_images": body.force_regenerate_images,
                "use_decision_gate": body.use_decision_gate,
                "use_audio_drama": body.use_audio_drama,
                "use_ai_video": body.use_ai_video,
                "video_backend": norm_video_backend,
                "max_ai_video_shots": body.max_ai_video_shots,
                "max_ai_video_budget_usd": body.max_ai_video_budget_usd,
                "reuse_cached_i2v": body.reuse_cached_i2v,
                "sync_to_asset_bible": body.sync_to_asset_bible,
                "image_provider": body.image_provider,
            },
            keys=keys,
        )
        return {
            "status": "queued",
            "task_id": task_id,
            "novel_id": novel_id,
            "chapter_number": chapter_num,
        }

    if keys:
        set_thread_keys(keys)
    try:
        return auto_produce_chapter_storyboard(
            novel_dir,
            chapter_num,
            target_shots=body.target_shots,
            max_qc_retries=body.max_qc_retries,
            force_regenerate_images=body.force_regenerate_images,
            use_decision_gate=body.use_decision_gate,
            use_audio_drama=body.use_audio_drama,
            use_ai_video=body.use_ai_video,
            video_backend=norm_video_backend,
            max_ai_video_shots=body.max_ai_video_shots,
            max_ai_video_budget_usd=body.max_ai_video_budget_usd,
            reuse_cached_i2v=body.reuse_cached_i2v,
            sync_to_asset_bible=body.sync_to_asset_bible,
            image_provider=body.image_provider,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        if "ffmpeg" in str(exc).lower():
            raise HTTPException(503, str(exc)) from exc
        log.warning("全自动漫剧生产失败 novel=%s ch=%d: %s", novel_id, chapter_num, exc)
        raise HTTPException(503, f"全自动漫剧生产失败：{exc}") from exc
    except Exception as exc:
        log.exception("全自动漫剧生产异常 novel=%s ch=%d", novel_id, chapter_num)
        raise HTTPException(503, f"全自动漫剧生产失败：{exc}") from exc
    finally:
        if keys:
            clear_thread_keys()


@router.get("/{novel_id}/chapters/{chapter_num}/storyboard/video")
def get_storyboard_video_endpoint(novel_id: str, chapter_num: int):
    """返回已合成的章节漫剧 MP4 视频流。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)
    video_path = _resolve_storyboard_video(novel_dir, chapter_num)
    if video_path is None:
        raise HTTPException(404, f"第 {chapter_num} 章漫剧视频尚未合成")
    return FileResponse(
        str(video_path),
        media_type="video/mp4",
        filename=f"chapter_{chapter_num:03d}_drama.mp4",
    )


@router.get("/{novel_id}/chapters/{chapter_num}/storyboard/subtitle")
def get_storyboard_subtitle_endpoint(novel_id: str, chapter_num: int):
    """返回已生成的章节漫剧 UTF-8 SRT 字幕文件。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)
    srt_path = storyboard_subtitle_path(novel_dir, chapter_num)
    if not srt_path.is_file():
        raise HTTPException(404, f"第 {chapter_num} 章漫剧字幕尚未生成")
    return FileResponse(
        str(srt_path),
        media_type="text/plain; charset=utf-8",
        filename=f"chapter_{chapter_num:03d}_drama.srt",
    )
