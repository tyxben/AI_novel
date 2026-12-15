"""多角色广播剧工坊 REST API 路由。"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import wave
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from src.api.helpers import get_workspace, validate_id
from src.novel.services.asset_bible import (
    get_global_voice_map,
    sync_voices_to_asset_bible,
)
from src.tts.audio_drama import (
    AVAILABLE_ZH_VOICES,
    AudioDramaScript,
    VoiceCastEntry,
    _probe_duration,
    parse_chapter_to_script,
    render_audio_drama,
    resolve_safe_bgm_path,
)

log = logging.getLogger("api.audio_drama")

router = APIRouter(prefix="/api/novels", tags=["audio-drama"])


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class GenerateScriptRequest(BaseModel):
    custom_cast: Optional[dict[str, str]] = None
    use_decision_gate: bool = True


class RenderAudioDramaRequest(BaseModel):
    script: Optional[dict[str, Any]] = None
    custom_cast: Optional[dict[str, str]] = None
    bgm_path: Optional[str] = None
    bgm_volume: float = Field(default=0.12, ge=0.0, le=1.0)
    sync_to_asset_bible: bool = False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _novels_dir() -> Path:
    return Path(get_workspace()) / "novels"


def _novel_dir(novel_id: str) -> Path:
    validate_id(novel_id)
    base = _novels_dir().resolve()
    target = (base / novel_id).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise HTTPException(400, f"Invalid novel_id: {novel_id!r}") from exc
    return target


def _validate_chapter_num(chapter_num: int) -> int:
    if chapter_num < 1:
        raise HTTPException(400, f"Invalid chapter number: {chapter_num}")
    return chapter_num


def _load_novel_json(novel_id: str) -> dict[str, Any]:
    path = _novel_dir(novel_id) / "novel.json"
    if not path.exists():
        raise HTTPException(404, f"Novel not found: {novel_id}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(500, f"Failed to load novel.json: {exc}") from exc


def _load_chapter_content(novel_id: str, chapter_num: int) -> tuple[str, str]:
    """读取章节正文与标题，兼容 FileManager JSON 与纯文本 .txt 两种格式。"""
    _validate_chapter_num(chapter_num)
    novel_dir = _novel_dir(novel_id)
    chapters_dir = novel_dir / "chapters"

    ch_json = chapters_dir / f"chapter_{chapter_num:03d}.json"
    ch_txt = chapters_dir / f"chapter_{chapter_num:03d}.txt"

    title = f"第{chapter_num}章"
    text = ""

    if ch_json.exists():
        try:
            data = json.loads(ch_json.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                title = str(data.get("title") or title)
                text = str(data.get("full_text") or data.get("text") or "")
        except Exception as exc:
            log.warning("读取章节 JSON 失败 %s: %s", ch_json, exc)

    if not text and ch_txt.exists():
        try:
            text = ch_txt.read_text(encoding="utf-8")
        except Exception as exc:
            log.warning("读取章节 TXT 失败 %s: %s", ch_txt, exc)

    if not text.strip():
        raise HTTPException(404, f"Chapter {chapter_num} not found or empty")

    return text, title


def _drama_dir(novel_id: str) -> Path:
    return _novel_dir(novel_id) / "audio_drama"


def _script_path(novel_id: str, chapter_num: int) -> Path:
    _validate_chapter_num(chapter_num)
    return _drama_dir(novel_id) / f"chapter_{chapter_num:03d}_script.json"


def _audio_path(novel_id: str, chapter_num: int) -> Path:
    _validate_chapter_num(chapter_num)
    return _drama_dir(novel_id) / f"chapter_{chapter_num:03d}.mp3"


def _audio_url(novel_id: str, chapter_num: int) -> str:
    return f"/api/novels/{novel_id}/chapters/{chapter_num}/audio-drama/audio"


def _save_script(novel_id: str, chapter_num: int, script: AudioDramaScript) -> Path:
    path = _script_path(novel_id, chapter_num)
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
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(json.dumps(script.to_dict(), ensure_ascii=False, indent=2))
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return path


def _load_saved_script(novel_id: str, chapter_num: int) -> dict[str, Any] | None:
    path = _script_path(novel_id, chapter_num)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception as exc:
        log.warning("读取广播剧台本失败 %s: %s", path, exc)
        return None


def _try_load_decision_gate() -> Any | None:
    """若本机配置启用了 decision_gate，通过权威配置加载器构建；否则静默返回 None。"""
    try:
        from src.novel.services.decision_gate import load_configured_decision_gate

        return load_configured_decision_gate()
    except Exception as exc:
        log.debug("未启用或无法加载 DecisionGate（广播剧将走规则模式）: %s", exc)
    return None


def _bgm_allowed_roots(novel_id: str) -> list[Path]:
    novel_dir = _novel_dir(novel_id)
    workspace = Path(get_workspace())
    return [
        novel_dir / "bgm",
        novel_dir / "audio_drama",
        workspace / "assets" / "bgm",
    ]


def _probe_audio_duration_safe(audio_file: Path) -> float | None:
    """轻量探测音频时长（优先 ffprobe，WAV 时回退 stdlib wave）。"""
    dur = _probe_duration(audio_file)
    if dur > 0:
        return round(dur, 2)
    try:
        with audio_file.open("rb") as f:
            head = f.read(4)
        if head == b"RIFF":
            with wave.open(str(audio_file), "rb") as wf:
                rate = wf.getframerate()
                if rate > 0:
                    return round(wf.getnframes() / float(rate), 2)
    except Exception:
        pass
    return None


def _apply_custom_cast(
    script: AudioDramaScript,
    custom_cast: dict[str, str] | None,
) -> AudioDramaScript:
    if not custom_cast:
        return script
    clean = {
        str(k).strip(): str(v).strip()
        for k, v in custom_cast.items()
        if str(k).strip() and str(v).strip()
    }
    if not clean:
        return script

    cast_map = {c.character: c for c in script.cast}
    for char_name, voice_id in clean.items():
        if char_name in cast_map:
            cast_map[char_name].voice = voice_id
        else:
            entry = VoiceCastEntry(
                character=char_name,
                gender="unknown",
                voice=voice_id,
                role_hint="自定义配音",
            )
            script.cast.append(entry)
            cast_map[char_name] = entry

    for line in script.lines:
        if line.speaker in clean:
            line.voice = clean[line.speaker]

    return script


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/{novel_id}/chapters/{chapter_num}/audio-drama")
def get_audio_drama_status(novel_id: str, chapter_num: int):
    """查询单章广播剧台本与成品音频状态。"""
    _validate_chapter_num(chapter_num)
    _load_novel_json(novel_id)

    script_dict = _load_saved_script(novel_id, chapter_num)
    audio_file = _audio_path(novel_id, chapter_num)
    size_bytes = audio_file.stat().st_size if audio_file.exists() else 0
    has_audio = size_bytes > 0
    duration_sec = _probe_audio_duration_safe(audio_file) if has_audio else None

    return {
        "novel_id": novel_id,
        "chapter_number": chapter_num,
        "has_script": script_dict is not None,
        "has_audio": has_audio,
        "script": script_dict,
        "audio_url": _audio_url(novel_id, chapter_num) if has_audio else None,
        "duration_sec": duration_sec,
        "size_bytes": size_bytes if has_audio else None,
        "available_voices": AVAILABLE_ZH_VOICES,
        "asset_bible_voice_count": len(get_global_voice_map(_novel_dir(novel_id))),
    }


@router.post("/{novel_id}/chapters/{chapter_num}/audio-drama/script")
def generate_audio_drama_script(
    novel_id: str,
    chapter_num: int,
    req: GenerateScriptRequest = Body(default_factory=GenerateScriptRequest),
):
    """解析章节正文生成多角色广播剧台本并持久化。"""
    _validate_chapter_num(chapter_num)
    novel_data = _load_novel_json(novel_id)
    chapter_text, chapter_title = _load_chapter_content(novel_id, chapter_num)

    characters = novel_data.get("characters") or []
    gate = _try_load_decision_gate() if req.use_decision_gate else None

    novel_dir = _novel_dir(novel_id)
    global_voices = get_global_voice_map(novel_dir)
    merged_cast = {**global_voices, **(req.custom_cast or {})}

    script = parse_chapter_to_script(
        chapter_text=chapter_text,
        characters=characters,
        novel_id=novel_id,
        chapter_number=chapter_num,
        title=chapter_title,
        decision_gate=gate,
        custom_cast=merged_cast or None,
    )
    _save_script(novel_id, chapter_num, script)

    return {
        "status": "ok",
        "script": script.to_dict(),
        "available_voices": AVAILABLE_ZH_VOICES,
        "inherited_from_asset_bible": bool(global_voices),
    }


@router.post("/{novel_id}/chapters/{chapter_num}/audio-drama/render")
def render_chapter_audio_drama(
    novel_id: str,
    chapter_num: int,
    req: RenderAudioDramaRequest = Body(default_factory=RenderAudioDramaRequest),
):
    """根据已有或前端编辑后的台本合成多角色广播剧 MP3。"""
    _validate_chapter_num(chapter_num)
    novel_data = _load_novel_json(novel_id)

    if req.script is not None:
        script_payload = dict(req.script)
        script_payload.setdefault("novel_id", novel_id)
        script_payload.setdefault("chapter_number", chapter_num)
        script = AudioDramaScript.from_dict(script_payload)
        script = _apply_custom_cast(script, req.custom_cast)
        _save_script(novel_id, chapter_num, script)
    else:
        saved = _load_saved_script(novel_id, chapter_num)
        if saved is not None:
            script = AudioDramaScript.from_dict(saved)
            if req.custom_cast:
                script = _apply_custom_cast(script, req.custom_cast)
                _save_script(novel_id, chapter_num, script)
        else:
            chapter_text, chapter_title = _load_chapter_content(novel_id, chapter_num)
            characters = novel_data.get("characters") or []
            gate = _try_load_decision_gate()
            global_voices = get_global_voice_map(_novel_dir(novel_id))
            merged_cast = {**global_voices, **(req.custom_cast or {})}
            script = parse_chapter_to_script(
                chapter_text=chapter_text,
                characters=characters,
                novel_id=novel_id,
                chapter_number=chapter_num,
                title=chapter_title,
                decision_gate=gate,
                custom_cast=merged_cast or None,
            )
            _save_script(novel_id, chapter_num, script)

    if not script.lines:
        raise HTTPException(400, "台本中没有任何有效台词，无法合成音频")

    try:
        safe_bgm = resolve_safe_bgm_path(req.bgm_path, _bgm_allowed_roots(novel_id))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    out_mp3 = _audio_path(novel_id, chapter_num)
    try:
        render_info = render_audio_drama(
            script,
            out_mp3,
            bgm_path=str(safe_bgm) if safe_bgm is not None else None,
            bgm_volume=req.bgm_volume,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        log.error("广播剧合成失败 (%s ch%d): %s", novel_id, chapter_num, exc)
        raise HTTPException(500, f"Audio drama render failed: {exc}") from exc

    if req.sync_to_asset_bible:
        cast_map = {
            c.character: c.voice
            for c in script.cast
            if c.character and c.voice
        }
        for line in script.lines:
            if line.speaker and line.voice and line.speaker not in cast_map:
                cast_map[line.speaker] = line.voice
        if cast_map:
            sync_voices_to_asset_bible(_novel_dir(novel_id), cast_map)

    return {
        "status": "ok",
        "audio_url": _audio_url(novel_id, chapter_num),
        "line_count": render_info["line_count"],
        "duration_sec": render_info["duration_sec"],
        "size_bytes": render_info["size_bytes"],
        "synced_to_asset_bible": bool(req.sync_to_asset_bible),
    }


@router.get("/{novel_id}/chapters/{chapter_num}/audio-drama/audio")
def get_audio_drama_file(novel_id: str, chapter_num: int):
    """下载/流式播放已合成的单章广播剧音频（按文件头自动识别 WAV / MP3 MIME）。"""
    _validate_chapter_num(chapter_num)
    audio_file = _audio_path(novel_id, chapter_num)
    if not audio_file.exists():
        raise HTTPException(404, f"Audio drama not rendered for chapter {chapter_num}")

    with audio_file.open("rb") as f:
        head = f.read(4)
    if head == b"RIFF":
        media_type = "audio/wav"
        filename = f"chapter_{chapter_num:03d}_drama.wav"
    else:
        media_type = "audio/mpeg"
        filename = f"chapter_{chapter_num:03d}_drama.mp3"

    return FileResponse(
        path=str(audio_file),
        media_type=media_type,
        filename=filename,
    )
