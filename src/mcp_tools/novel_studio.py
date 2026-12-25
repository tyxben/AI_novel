"""v3.1-v4.4 Creative Studio & Analytics MCP tools (12 tools).

Exposes Asset Bible management, character portraits, multi-voice audio drama,
storyboard planning/rendering, unattended auto-production, 128K volume health
audit, Golden Three Chapters A/B polish, EPUB3 export, publishing kit,
one-click IP delivery bundle export, and usage/cost analytics.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

log = logging.getLogger("novel.mcp.studio")

_SUPPORTED_PUBLISHING_PLATFORMS = frozenset(
    {"tomato", "qidian", "jinjiang", "xiaohongshu"}
)
_SUPPORTED_TRANSITIONS = frozenset(
    {"none", "fade", "smoothleft", "wipeleft", "dissolve", "zoomin"}
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _load_novel_json(novel_dir: Path) -> dict[str, Any]:
    novel_json = novel_dir / "novel.json"
    if not novel_json.is_file():
        raise FileNotFoundError(f"项目缺少 novel.json: {novel_dir}")
    data = json.loads(novel_json.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"novel.json 格式无效: {novel_dir}")
    return data


def _load_chapter_content(novel_dir: Path, chapter_number: int) -> tuple[str, str]:
    """Read chapter text & title supporting flat and nested chapter layouts."""
    if chapter_number < 1:
        raise ValueError(f"无效的章节号: {chapter_number}")

    chapters_dir = novel_dir / "chapters"
    candidates_json = (
        chapters_dir / f"chapter_{chapter_number:03d}.json",
        chapters_dir / f"chapter_{chapter_number:03d}" / "chapter.json",
    )
    candidates_txt = (
        chapters_dir / f"chapter_{chapter_number:03d}.txt",
        chapters_dir / f"chapter_{chapter_number:03d}" / "text.txt",
    )

    title = f"第{chapter_number}章"
    text = ""

    for ch_json in candidates_json:
        if ch_json.is_file():
            try:
                data = json.loads(ch_json.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    title = str(data.get("title") or title)
                    text = str(data.get("full_text") or data.get("text") or "")
                    if text.strip():
                        break
            except Exception as exc:
                log.warning("读取章节 JSON 失败 %s: %s", ch_json, exc)

    if not text.strip():
        for ch_txt in candidates_txt:
            if ch_txt.is_file():
                text = ch_txt.read_text(encoding="utf-8")
                if text.strip():
                    break

    if not text.strip():
        raise FileNotFoundError(f"第 {chapter_number} 章不存在或正文为空")

    return text, title


def _save_json_atomic(path: Path, payload: dict[str, Any]) -> None:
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
            tf.write(json.dumps(payload, ensure_ascii=False, indent=2))
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _split_csv_arg(raw: str) -> list[str]:
    if not raw or not raw.strip():
        return []
    return [part.strip() for part in re.split(r"[,，]+", raw) if part.strip()]


def _resolve_volume_chapter_range(
    novel_data: dict[str, Any],
    volume_number: int,
) -> tuple[int, int | None]:
    """Map a 1-based volume_number to (start_chapter, end_chapter)."""
    if volume_number < 1:
        raise ValueError(f"volume_number 必须 >= 1，当前为: {volume_number}")

    outline = novel_data.get("outline") or {}
    volumes = outline.get("volumes") if isinstance(outline, dict) else None
    if not isinstance(volumes, list) or not volumes:
        if volume_number == 1:
            return 1, None
        raise ValueError(f"大纲中未配置第 {volume_number} 卷信息")

    target_vol: dict[str, Any] | None = None
    for idx, vol in enumerate(volumes, start=1):
        if not isinstance(vol, dict):
            continue
        vnum = vol.get("volume_number", vol.get("number", idx))
        try:
            if int(vnum) == volume_number:
                target_vol = vol
                break
        except (TypeError, ValueError):
            continue

    if target_vol is None:
        if 1 <= volume_number <= len(volumes) and isinstance(
            volumes[volume_number - 1], dict
        ):
            target_vol = volumes[volume_number - 1]
        else:
            raise ValueError(f"大纲中不存在第 {volume_number} 卷")

    if "start_chapter" in target_vol:
        start = int(target_vol["start_chapter"])
        end = (
            int(target_vol["end_chapter"])
            if target_vol.get("end_chapter") is not None
            else None
        )
        return max(1, start), end

    vol_chapters = target_vol.get("chapters")
    if isinstance(vol_chapters, list) and vol_chapters:
        nums: list[int] = []
        for item in vol_chapters:
            if isinstance(item, int):
                nums.append(item)
            elif isinstance(item, dict) and item.get("chapter_number") is not None:
                try:
                    nums.append(int(item["chapter_number"]))
                except (TypeError, ValueError):
                    continue
        if nums:
            return max(1, min(nums)), max(nums)

    return 1, None


# ---------------------------------------------------------------------------
# 1. IP Asset Bible
# ---------------------------------------------------------------------------


def novel_asset_bible_get(project_path: str) -> dict[str, Any]:
    """Load and return the unified IP Asset Bible for a novel project.

    Cold-starts an in-memory bible from ``novel.json`` if ``asset_bible.json``
    has not been saved yet, alongside the project's still library and stats.

    Args:
        project_path: Path to the novel project directory within the workspace.

    Returns:
        Dict with ``status``, ``novel_id``, ``asset_bible``, ``stills``,
        and ``stats``. Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        from src.novel.services.asset_bible import (
            compute_asset_bible_stats,
            list_novel_stills,
            load_or_init_asset_bible,
        )

        bible = load_or_init_asset_bible(validated, persist_if_new=False)
        novel_id = bible.novel_id or validated.name
        stills = list_novel_stills(validated, novel_id)
        stats = compute_asset_bible_stats(bible, stills)
        return {
            "status": "ok",
            "novel_id": novel_id,
            "asset_bible": bible.model_dump(),
            "stills": stills,
            "stats": stats,
        }
    except Exception as e:
        return {"error": str(e)}


def novel_asset_bible_sync(project_path: str) -> dict[str, Any]:
    """Sync the IP Asset Bible from novel.json and audio/storyboard workshops.

    Pulls character/world metadata from ``novel.json`` together with the latest
    voice cast and storyboard visual stills, persists ``asset_bible.json``,
    and returns a structured sync summary.

    Args:
        project_path: Path to the novel project directory within the workspace.

    Returns:
        Dict with ``status``, ``novel_id``, ``synced``, ``stats``, and
        ``asset_bible``. Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        from src.novel.services.asset_bible import (
            compute_asset_bible_stats,
            list_novel_stills,
            sync_from_workshops,
        )

        bible, synced = sync_from_workshops(
            validated,
            auto_fill_stills=True,
            sync_visuals=True,
        )
        novel_id = bible.novel_id or validated.name
        stills = list_novel_stills(validated, novel_id)
        stats = compute_asset_bible_stats(bible, stills)
        return {
            "status": "ok",
            "novel_id": novel_id,
            "synced": synced,
            "stats": stats,
            "asset_bible": bible.model_dump(),
        }
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# 2. Character Portraits
# ---------------------------------------------------------------------------


def novel_generate_portraits(
    project_path: str,
    character_names: str = "",
    style: str = "",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate character portraits and lock them into the IP Asset Bible.

    Args:
        project_path: Path to the novel project directory within the workspace.
        character_names: Optional comma-separated list of character names to
            generate (empty string generates portraits for all characters).
        style: Optional visual style override (e.g. "anime", "chinese_ink").
        overwrite: If False (default), skip characters that already have an
            existing locked reference portrait on disk.

    Returns:
        Dict with ``status``, ``novel_id``, ``generated``, ``skipped``,
        ``errors``, and updated ``stats``. Returns ``{"error": ...}`` on error.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        from src.novel.services.asset_bible import (
            compute_asset_bible_stats,
            list_novel_stills,
            load_or_init_asset_bible,
            resolve_safe_novel_asset_path,
        )
        from src.novel.services.character_portrait import generate_character_portrait

        bible = load_or_init_asset_bible(validated, persist_if_new=False)
        novel_id = bible.novel_id or validated.name

        requested = _split_csv_arg(character_names)
        if requested:
            targets = requested
        else:
            targets = [c.name for c in bible.characters if c.name]

        bible_by_name = {c.name: c for c in bible.characters if c.name}
        style_arg = style.strip() or None

        generated: list[dict[str, Any]] = []
        skipped: list[str] = []
        errors: list[dict[str, str]] = []

        for name in targets:
            if not overwrite:
                existing = bible_by_name.get(name)
                if existing and existing.reference_image:
                    try:
                        resolved_img = resolve_safe_novel_asset_path(
                            existing.reference_image, validated, must_exist=True
                        )
                        if resolved_img is not None:
                            skipped.append(name)
                            continue
                    except (ValueError, FileNotFoundError):
                        pass

            try:
                res = generate_character_portrait(
                    validated,
                    name,
                    style=style_arg,
                )
                generated.append(res)
            except Exception as exc:
                errors.append({"character": name, "error": str(exc)})

        updated_bible = load_or_init_asset_bible(validated, persist_if_new=False)
        stills = list_novel_stills(validated, novel_id)
        stats = compute_asset_bible_stats(updated_bible, stills)

        if not generated and errors and not skipped:
            return {
                "error": errors[0]["error"],
                "novel_id": novel_id,
                "errors": errors,
            }

        return {
            "status": "ok" if not errors else "partial",
            "novel_id": novel_id,
            "generated": generated,
            "skipped": skipped,
            "errors": errors,
            "stats": stats,
        }
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# 3. Multi-Voice Audio Drama
# ---------------------------------------------------------------------------


def _synthesize_edge_tts_fallback(line: Any, seg_path: Path) -> None:
    """Direct Edge TTS + macOS say fallback without re-invoking custom TTS."""
    import asyncio
    import concurrent.futures

    from src.tts.audio_drama import (
        _edge_tts_synthesize_line,
        _macos_say_fallback,
    )

    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    asyncio.run, _edge_tts_synthesize_line(line, seg_path)
                )
                future.result()
        else:
            asyncio.run(_edge_tts_synthesize_line(line, seg_path))
    except Exception as exc:
        if _macos_say_fallback(line, seg_path):
            log.warning("edge-tts 合成失败（%s），已自动降级为 macOS 离线语音", exc)
            return
        raise


def novel_audio_drama_build(
    project_path: str,
    chapter_number: int,
    bgm_ducking: bool = True,
    custom_tts_provider: str = "",
) -> dict[str, Any]:
    """Parse a chapter into a multi-voice audio drama script and render audio.

    Inherits voice assignments and voice-cloning reference audio from the
    project's IP Asset Bible. Supports optional BGM ducking and custom TTS
    provider override.

    Args:
        project_path: Path to the novel project directory within the workspace.
        chapter_number: 1-based chapter number to build.
        bgm_ducking: Whether to enable FFmpeg sidechain BGM ducking (default True).
        custom_tts_provider: Optional custom TTS provider slug
            (``openai_compat`` / ``fish_speech`` / ``cosyvoice``).
            Empty string uses the configured default engine.

    Returns:
        Dict with script/audio paths, duration, line count, and cast summary.
        Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        if chapter_number < 1:
            return {"error": f"无效的章节号: {chapter_number}"}

        from src.novel.services.asset_bible import (
            get_character_reference_audio_map,
            get_global_voice_map,
        )
        from src.tts.audio_drama import parse_chapter_to_script, render_audio_drama

        novel_data = _load_novel_json(validated)
        novel_id = str(novel_data.get("novel_id") or validated.name)
        chapter_text, chapter_title = _load_chapter_content(validated, chapter_number)
        characters = novel_data.get("characters") or []

        global_voices = get_global_voice_map(validated)
        ref_audio_map = get_character_reference_audio_map(validated)

        script = parse_chapter_to_script(
            chapter_text=chapter_text,
            characters=characters,
            novel_id=novel_id,
            chapter_number=chapter_number,
            title=chapter_title,
            custom_cast=global_voices or None,
        )

        # Attach Asset Bible reference audio paths for voice cloning
        for line in script.lines:
            if line.speaker in ref_audio_map and not line.reference_audio:
                ref_path, ref_text = ref_audio_map[line.speaker]
                line.reference_audio = str(ref_path)
                line.reference_audio_text = ref_text

        if not script.lines:
            return {"error": f"第 {chapter_number} 章台本中没有有效台词"}

        script_path = (
            validated / "audio_drama" / f"chapter_{chapter_number:03d}_script.json"
        )
        _save_json_atomic(script_path, script.to_dict())

        tts_fn = None
        provider_slug = (custom_tts_provider or "").strip().lower()
        active_provider = "default"
        custom_tts_warning: str | None = None
        if provider_slug:
            from dataclasses import replace

            from src.tts.audio_drama import _rate_to_speed
            from src.tts.custom_voice_provider import (
                SUPPORTED_CUSTOM_TTS_PROVIDERS,
                load_configured_custom_tts,
                synthesize_with_custom_provider,
            )

            if provider_slug not in SUPPORTED_CUSTOM_TTS_PROVIDERS:
                return {
                    "error": (
                        f"不支持的自定义 TTS provider: {custom_tts_provider!r}，"
                        f"可选: {sorted(SUPPORTED_CUSTOM_TTS_PROVIDERS)}"
                    )
                }

            configured = load_configured_custom_tts()
            if configured is not None and configured.base_url:
                override_cfg = replace(configured, provider=provider_slug)
                active_provider = provider_slug

                def _custom_tts_fn(line: Any, seg_path: Path) -> None:
                    ref_p = Path(line.reference_audio) if line.reference_audio else None
                    ok = synthesize_with_custom_provider(
                        line.text,
                        seg_path,
                        config=override_cfg,
                        voice=line.voice,
                        speed=_rate_to_speed(line.rate),
                        reference_audio=ref_p,
                        reference_text=line.reference_audio_text or "",
                    )
                    if not (ok and seg_path.is_file() and seg_path.stat().st_size > 0):
                        log.warning(
                            "自定义 TTS (%s) 单句合成失败，直接回退 Edge TTS",
                            provider_slug,
                        )
                        _synthesize_edge_tts_fallback(line, seg_path)

                tts_fn = _custom_tts_fn
            else:
                custom_tts_warning = (
                    f"请求的自定义 TTS provider ({provider_slug}) 未配置有效的 "
                    f"tts.custom_provider.base_url，已回退默认语音引擎"
                )
                log.warning(custom_tts_warning)

        out_mp3 = validated / "audio_drama" / f"chapter_{chapter_number:03d}.mp3"
        render_info = render_audio_drama(
            script,
            out_mp3,
            tts_fn=tts_fn,
            bgm_ducking=bgm_ducking,
        )

        payload: dict[str, Any] = {
            "status": "ok",
            "novel_id": novel_id,
            "chapter_number": chapter_number,
            "script_path": str(script_path),
            "audio_path": str(out_mp3),
            "line_count": render_info.get("line_count", len(script.lines)),
            "duration_sec": render_info.get("duration_sec", 0.0),
            "size_bytes": render_info.get("size_bytes", 0),
            "bgm_ducking": bgm_ducking,
            "custom_tts_provider": active_provider,
            "reference_audio_speakers": sorted(ref_audio_map.keys()),
            "cast": [c.to_dict() for c in script.cast],
        }
        if custom_tts_warning:
            payload["custom_tts_warning"] = custom_tts_warning
        return payload
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# 4. Storyboard Planning & Rendering
# ---------------------------------------------------------------------------


def novel_storyboard_build(
    project_path: str,
    chapter_number: int,
    render_video: bool = False,
    transition: str = "fade",
    transition_duration: float = 0.45,
    bgm_ducking: bool = True,
    use_ai_video: bool = False,
    video_backend: str = "",
    max_ai_video_shots: int = 3,
    reuse_cached_i2v: bool = True,
) -> dict[str, Any]:
    """Plan storyboard shots for a chapter and optionally render MP4 + SRT.

    Args:
        project_path: Path to the novel project directory within the workspace.
        chapter_number: 1-based chapter number.
        render_video: If True, also synthesize the final MP4 video and synced
            UTF-8 SRT subtitle file (default False).
        transition: FFmpeg xfade transition preset (``none``, ``fade``,
            ``smoothleft``, ``wipeleft``, ``dissolve``, ``zoomin``).
        transition_duration: Crossfade transition duration in seconds (default 0.45).
        bgm_ducking: Enable BGM sidechain ducking under voiceover (default True).
        use_ai_video: Enable I2V motion generation for climax ``ai_video`` shots
            (default False).
        video_backend: Optional I2V video backend override
            (``siliconflow`` / ``kling`` / ``seedance`` / ``minimax`` / ``sora``).
        max_ai_video_shots: Per-chapter cap on newly paid I2V shots (default 3).
        reuse_cached_i2v: Reuse cached per-shot I2V clips when prompt/image
            haven't changed (default True).

    Returns:
        Dict with storyboard data and optional render outputs.
        Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        if chapter_number < 1:
            return {"error": f"无效的章节号: {chapter_number}"}
        if transition not in _SUPPORTED_TRANSITIONS:
            return {
                "error": (
                    f"不支持的转场效果: {transition!r}，"
                    f"可选: {sorted(_SUPPORTED_TRANSITIONS)}"
                )
            }
        norm_backend: str | None = None
        if video_backend and video_backend.strip():
            from src.videogen.video_generator import SUPPORTED_VIDEO_BACKENDS

            norm_backend = video_backend.strip().lower()
            if norm_backend not in SUPPORTED_VIDEO_BACKENDS:
                return {
                    "error": (
                        f"不支持的 AI 视频后端: {video_backend!r}，"
                        f"可选: {list(SUPPORTED_VIDEO_BACKENDS)}"
                    )
                }
        if max_ai_video_shots < 0:
            return {"error": f"max_ai_video_shots 必须 >= 0，当前为: {max_ai_video_shots}"}

        from src.video.novel_to_storyboard import (
            generate_chapter_storyboard,
            load_storyboard,
        )

        sb = None
        if render_video and reuse_cached_i2v:
            existing_sb = load_storyboard(validated, chapter_number)
            if existing_sb is not None and existing_sb.shots:
                sb = existing_sb
        if sb is None:
            sb = generate_chapter_storyboard(validated, chapter_number)
        result: dict[str, Any] = {
            "status": "ok",
            "novel_id": sb.novel_id or validated.name,
            "chapter_number": chapter_number,
            "shot_count": len(sb.shots),
            "storyboard": sb.model_dump(),
            "rendered": False,
        }

        if render_video:
            from src.video.storyboard_renderer import render_storyboard_to_video

            render_res = render_storyboard_to_video(
                validated,
                chapter_number,
                transition=transition,
                transition_duration=transition_duration,
                bgm_ducking=bgm_ducking,
                use_ai_video=use_ai_video,
                video_backend=norm_backend,
                max_ai_video_shots=max_ai_video_shots,
                reuse_cached_i2v=reuse_cached_i2v,
            )
            result["rendered"] = True
            result["render"] = render_res

        return result
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# 5. Unattended End-to-End Auto-Production
# ---------------------------------------------------------------------------


def novel_auto_produce(
    project_path: str,
    start_chapter: int = 1,
    end_chapter: int = 1,
    include_audio_drama: bool = True,
    include_storyboard: bool = True,
    include_ppt: bool = False,
) -> dict[str, Any]:
    """Run unattended end-to-end auto-production across a chapter range.

    Orchestrates storyboard planning, image generation + QC, audio drama
    synthesis, MP4 + SRT rendering, and optional IP pitch deck PPT generation.

    Args:
        project_path: Path to the novel project directory within the workspace.
        start_chapter: First chapter to produce (1-based, default 1).
        end_chapter: Last chapter to produce (inclusive, default 1).
        include_audio_drama: Synthesize multi-voice audio drama (default True).
        include_storyboard: Produce storyboard images & video (default True).
        include_ppt: Also generate an IP commercial pitch deck PPTX (default False).

    Returns:
        Dict with per-chapter production results, optional PPT info, and errors.
        Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        if start_chapter < 1 or end_chapter < start_chapter:
            return {
                "error": (
                    f"无效的章节范围: start_chapter={start_chapter}, "
                    f"end_chapter={end_chapter}"
                )
            }

        novel_data = _load_novel_json(validated)
        novel_id = str(novel_data.get("novel_id") or validated.name)

        chapters_out: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        if include_storyboard:
            from src.video.storyboard_auto_producer import (
                auto_produce_chapter_storyboard,
            )

            for ch in range(start_chapter, end_chapter + 1):
                try:
                    ch_res = auto_produce_chapter_storyboard(
                        validated,
                        ch,
                        use_audio_drama=include_audio_drama,
                    )
                    chapters_out.append({"chapter_number": ch, **ch_res})
                except Exception as exc:
                    errors.append({"chapter_number": ch, "error": str(exc)})
        elif include_audio_drama:
            from src.api.audio_drama_routes import batch_render_audio_drama

            ch_list = list(range(start_chapter, end_chapter + 1))
            batch_res = batch_render_audio_drama(
                validated,
                novel_id,
                chapters=ch_list,
                skip_existing=False,
            )
            chapters_out.append(batch_res)
            for item in batch_res.get("failed_chapters") or []:
                errors.append(item)

        ppt_result: dict[str, Any] | None = None
        if include_ppt:
            try:
                from src.ppt.novel_ip_deck import generate_novel_ip_deck

                workspace = _m.Path(_m._infer_workspace(str(validated)))
                ppt_result = generate_novel_ip_deck(
                    validated,
                    output_workspace=workspace,
                    use_asset_bible_stills=True,
                )
            except Exception as exc:
                errors.append({"stage": "ppt", "error": str(exc)})

        return {
            "status": "ok" if not errors else "partial",
            "novel_id": novel_id,
            "start_chapter": start_chapter,
            "end_chapter": end_chapter,
            "chapters": chapters_out,
            "ppt": ppt_result,
            "errors": errors,
        }
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# 6. Editorial: 128K Volume Health Audit & Golden Three Polish
# ---------------------------------------------------------------------------


def novel_editorial_audit(
    project_path: str,
    volume_number: int = 1,
) -> dict[str, Any]:
    """Run the 128K Volume-Level Health Audit for a novel volume.

    Checks pacing, dialogue ratio, tension curve, hook score, AI-flavor tics,
    supporting character dropouts, consistency issues, and narrative debts.

    Args:
        project_path: Path to the novel project directory within the workspace.
        volume_number: 1-based volume index to audit (default 1).

    Returns:
        Dict with ``status``, ``novel_id``, ``volume_number``, and ``report``.
        Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        novel_data = _load_novel_json(validated)
        novel_id = str(novel_data.get("novel_id") or validated.name)
        start_ch, end_ch = _resolve_volume_chapter_range(novel_data, volume_number)

        from src.novel.services.volume_health_audit import run_volume_health_audit

        report = run_volume_health_audit(
            validated,
            start_chapter=start_ch,
            end_chapter=end_ch,
        )
        return {
            "status": "ok",
            "novel_id": novel_id,
            "volume_number": volume_number,
            "start_chapter": start_ch,
            "end_chapter": end_ch,
            "report": report,
        }
    except Exception as e:
        return {"error": str(e)}


def novel_golden_three_polish(
    project_path: str,
    chapter_number: int = 1,
    apply: bool = False,
) -> dict[str, Any]:
    """Run Golden Three Chapters A/B polish and optionally apply the best variant.

    Generates two contrasting polished variants (A: high-conflict fast pacing,
    B: immersive cinematic suspense) with comparable retention scores. When
    ``apply=True``, atomically writes the highest-scoring recommended variant
    back to disk with an automatic ``.bak.json`` backup.

    Args:
        project_path: Path to the novel project directory within the workspace.
        chapter_number: Target chapter in the golden three range (1, 2, or 3).
        apply: If True, apply the recommended polished variant to the chapter
            file (default False).

    Returns:
        Dict with ``status``, ``novel_id``, ``chapter_number``, ``ab_result``,
        and ``applied`` (None unless ``apply=True``). Returns ``{"error": ...}``
        on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        if chapter_number not in (1, 2, 3):
            return {"error": f"黄金三章精修仅支持第 1-3 章，当前为: {chapter_number}"}

        from src.novel.services.golden_three_polish import (
            apply_golden_three_variant,
            generate_golden_three_ab_variants,
        )

        ab_result = generate_golden_three_ab_variants(validated, chapter_number)
        applied_info: dict[str, Any] | None = None

        if apply:
            rec_id = ab_result.get("recommended_variant")
            variants = ab_result.get("variants") or []
            chosen = next(
                (v for v in variants if v.get("id") == rec_id),
                variants[0] if variants else None,
            )
            if not chosen or not chosen.get("full_text"):
                return {"error": "未能从 A/B 精修结果中提取可应用的正文"}
            applied_info = apply_golden_three_variant(
                validated,
                chapter_number,
                str(chosen["full_text"]),
            )

        return {
            "status": "ok",
            "novel_id": ab_result.get("novel_id") or validated.name,
            "chapter_number": chapter_number,
            "ab_result": ab_result,
            "applied": applied_info,
        }
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# 7. Publishing: EPUB3 Export, Publishing Kit & IP Delivery Bundle
# ---------------------------------------------------------------------------


def novel_export_epub(
    project_path: str,
    output_path: str = "",
) -> dict[str, Any]:
    """Export a novel project as a publication-grade EPUB 3.0 e-book.

    Uses pure Python packaging with Asset Bible cover stills (or Pillow
    rendered typography cover), character profiles, EPUB3 nav.xhtml, and
    EPUB2 toc.ncx.

    Args:
        project_path: Path to the novel project directory within the workspace.
        output_path: Optional custom destination ``.epub`` path inside the
            workspace. Empty string writes to ``<project>/exports/<id>.epub``.

    Returns:
        Dict with ``status``, ``epub_path``, ``filename``, ``size_bytes``,
        ``chapter_count``, and ``total_words``. Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        ws_root = _m.Path(_m._DEFAULT_WORKSPACE).resolve()
        dest_path: Path | None = None
        if output_path and output_path.strip():
            dest_path = _m._validate_project_path(output_path)
            if not dest_path.is_dir():
                if dest_path.suffix.lower() != ".epub" or dest_path.resolve() == ws_root:
                    return {"error": "output_path 必须为 .epub 文件路径或目录"}

        from src.novel.services.epub_exporter import build_novel_epub

        result = build_novel_epub(validated)

        if dest_path is not None:
            src_epub = Path(result["epub_path"])
            if dest_path.is_dir():
                dest_path = dest_path / src_epub.name
            if dest_path.suffix.lower() != ".epub" or dest_path.resolve() == ws_root:
                return {"error": "output_path 必须为 .epub 文件路径或目录"}
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            if dest_path.resolve() != src_epub.resolve():
                shutil.copy2(src_epub, dest_path)
            result = {
                **result,
                "epub_path": str(dest_path),
                "filename": dest_path.name,
                "size_bytes": dest_path.stat().st_size,
            }

        return {"status": "ok", **result}
    except Exception as e:
        return {"error": str(e)}


def novel_publishing_kit(
    project_path: str,
    platforms: str = "",
    generate_promo_cards: bool = True,
) -> dict[str, Any]:
    """Run compliance pre-check, platform packaging, and optional promo cards.

    Args:
        project_path: Path to the novel project directory within the workspace.
        platforms: Optional comma-separated target platforms from
            ``tomato``, ``qidian``, ``jinjiang``, ``xiaohongshu``
            (defaults to ``"tomato"`` when empty).
        generate_promo_cards: If True (default), render 1080x1440 (3:4) PNG
            promotional posters for each requested platform.

    Returns:
        Dict with ``status``, ``novel_id``, ``compliance``, ``packaging``,
        and ``promo_cards``. Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        target_platforms = _split_csv_arg(platforms) or ["tomato"]
        invalid = [
            p for p in target_platforms if p not in _SUPPORTED_PUBLISHING_PLATFORMS
        ]
        if invalid:
            return {
                "error": (
                    f"不支持的发布平台: {invalid}，"
                    f"可选: {sorted(_SUPPORTED_PUBLISHING_PLATFORMS)}"
                )
            }

        from src.novel.services.publishing_kit import (
            generate_publishing_packaging,
            render_promo_card_image,
            run_compliance_check,
        )

        compliance = run_compliance_check(validated)
        packaging: dict[str, Any] = {}
        promo_cards: dict[str, Any] = {}

        for plat in target_platforms:
            packaging[plat] = generate_publishing_packaging(validated, platform=plat)
            if generate_promo_cards:
                promo_cards[plat] = render_promo_card_image(validated, platform=plat)

        return {
            "status": "ok",
            "novel_id": validated.name,
            "platforms": target_platforms,
            "compliance": compliance,
            "packaging": packaging,
            "promo_cards": promo_cards,
        }
    except Exception as e:
        return {"error": str(e)}


def novel_export_ip_bundle(
    project_path: str,
    include_epub: bool = True,
    include_audio: bool = True,
    include_storyboard: bool = True,
    include_ppt: bool = True,
) -> dict[str, Any]:
    """Export a one-click ``.zip`` IP Delivery Bundle for a novel project.

    Packages manuscript + EPUB3, IP Asset Bible & stills, audio drama scripts
    and audio, storyboard videos + SRT subtitles, IP pitch deck PPTX, and
    ``MANIFEST.json``.

    Args:
        project_path: Path to the novel project directory within the workspace.
        include_epub: Include novel manuscript & EPUB3 section (default True).
        include_audio: Include multi-voice audio drama section (default True).
        include_storyboard: Include storyboard JSON/MP4/SRT section (default True).
        include_ppt: Include IP pitch deck PPTX section (default True).

    Returns:
        Dict with ``status``, ``novel_id``, ``bundle_path``, ``bundle_filename``,
        ``size_bytes``, and ``manifest``. Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        workspace = _m.Path(_m._infer_workspace(str(validated)))

        from src.novel.services.ip_bundle_exporter import build_ip_delivery_bundle

        bundle_path, manifest = build_ip_delivery_bundle(
            validated,
            workspace,
            include_novel=include_epub,
            include_audio_drama=include_audio,
            include_storyboards=include_storyboard,
            include_ppt=include_ppt,
            auto_generate_ppt=include_ppt,
        )
        return {
            "status": "ok",
            "novel_id": manifest.get("novel_id") or validated.name,
            "bundle_path": str(bundle_path),
            "bundle_filename": bundle_path.name,
            "size_bytes": bundle_path.stat().st_size if bundle_path.is_file() else 0,
            "manifest": manifest,
        }
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# 8. Cost & Usage Analytics
# ---------------------------------------------------------------------------


def analytics_usage_summary(
    days: int = 30,
    project_id: str = "",
) -> dict[str, Any]:
    """Return aggregated token, image, TTS, video, and cost usage analytics.

    Reads recorded usage events from the local SQLite usage tracker and
    aggregates totals, per-provider breakdown, and System One d1-2B savings.

    Args:
        days: Rolling lookback window in days (1-365, default 30).
        project_id: Optional project/novel ID filter (empty for all projects).

    Returns:
        Dict with ``status`` and aggregated analytics summary.
        Returns ``{"error": ...}`` on failure.
    """
    import mcp_server as _m

    try:
        if days < 1 or days > 365:
            return {"error": f"days 必须在 1 到 365 之间，当前为: {days}"}

        from src.utils.usage_tracker import get_analytics_summary

        summary = get_analytics_summary(
            days=days,
            project_id=project_id.strip() or None,
            workspace=_m.Path(_m._DEFAULT_WORKSPACE),
        )
        return {"status": "ok", **summary}
    except Exception as e:
        return {"error": str(e)}


TOOLS = (
    novel_asset_bible_get,
    novel_asset_bible_sync,
    novel_generate_portraits,
    novel_audio_drama_build,
    novel_storyboard_build,
    novel_auto_produce,
    novel_editorial_audit,
    novel_golden_three_polish,
    novel_export_epub,
    novel_publishing_kit,
    novel_export_ip_bundle,
    analytics_usage_summary,
)


def register_tools(mcp: Any) -> dict[str, Any]:
    """Register all v3.1-v4.4 creative studio & analytics tools on ``mcp``."""
    return {fn.__name__: mcp.tool()(fn) for fn in TOOLS}
