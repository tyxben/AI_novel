"""v3.1–v4.4 Creative Studio & Analytics CLI commands."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import click
from rich.table import Table

from src.logger import console, log


# ---------------------------------------------------------------------------
# Shared Helpers
# ---------------------------------------------------------------------------


def _emit_json(payload: dict[str, Any]) -> None:
    """Print clean machine-readable JSON to stdout."""
    click.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _resolve_novel_project(project_path: str) -> tuple[Path, dict[str, Any], str]:
    """Validate project directory and load ``novel.json``."""
    novel_dir = Path(project_path).resolve()
    novel_json = novel_dir / "novel.json"
    if not novel_dir.is_dir() or not novel_json.is_file():
        raise click.ClickException(
            f"无效的小说项目目录（缺少 novel.json）: {project_path}"
        )
    try:
        novel_data = json.loads(novel_json.read_text(encoding="utf-8"))
        if not isinstance(novel_data, dict):
            raise ValueError("novel.json root must be an object")
    except Exception as exc:
        raise click.ClickException(f"读取 novel.json 失败: {exc}") from exc

    novel_id = str(novel_data.get("novel_id") or novel_dir.name).strip() or novel_dir.name
    return novel_dir, novel_data, novel_id


def _load_chapter_text_and_title(novel_dir: Path, chapter_num: int) -> tuple[str, str]:
    """Load chapter text & title from ``chapters/chapter_NNN.{json,txt}``."""
    chapters_dir = novel_dir / "chapters"
    ch_json = chapters_dir / f"chapter_{chapter_num:03d}.json"
    ch_txt = chapters_dir / f"chapter_{chapter_num:03d}.txt"

    title = f"第{chapter_num}章"
    text = ""
    if ch_json.is_file():
        try:
            data = json.loads(ch_json.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                title = str(data.get("title") or title)
                text = str(
                    data.get("full_text") or data.get("text") or data.get("content") or ""
                )
        except Exception as exc:
            log.warning("读取章节 JSON 失败 %s: %s", ch_json, exc)

    if not text and ch_txt.is_file():
        try:
            text = ch_txt.read_text(encoding="utf-8")
        except Exception as exc:
            log.warning("读取章节 TXT 失败 %s: %s", ch_txt, exc)

    if not text.strip():
        raise click.ClickException(f"第 {chapter_num} 章正文不存在或为空: {chapters_dir}")
    return text, title


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically write UTF-8 JSON to disk."""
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
            tf.write(json.dumps(data, ensure_ascii=False, indent=2))
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _split_csv(raw: str) -> list[str]:
    return [item.strip() for item in re.split(r"[,，]+", raw or "") if item.strip()]


def _resolve_volume_chapter_range(
    novel_data: dict[str, Any], volume: int
) -> tuple[int, int | None]:
    """Resolve ``(start_chapter, end_chapter)`` for a volume number."""
    if volume < 1:
        raise click.ClickException(f"卷号必须 >= 1，当前为 {volume}")

    outline = novel_data.get("outline")
    volumes = outline.get("volumes") if isinstance(outline, dict) else None
    if isinstance(volumes, list) and volumes:
        matched: dict[str, Any] | None = None
        for idx, vol in enumerate(volumes, start=1):
            if not isinstance(vol, dict):
                continue
            vnum = vol.get("volume_number", vol.get("number", idx))
            try:
                if int(vnum) == volume:
                    matched = vol
                    break
            except (TypeError, ValueError):
                continue
        if matched is not None:
            start_ch = matched.get("start_chapter")
            end_ch = matched.get("end_chapter")
            if start_ch is not None:
                return int(start_ch), (int(end_ch) if end_ch is not None else None)
            chs = matched.get("chapters")
            if isinstance(chs, list) and chs:
                nums: list[int] = []
                for c in chs:
                    if isinstance(c, int):
                        nums.append(c)
                    elif isinstance(c, dict) and c.get("chapter_number") is not None:
                        nums.append(int(c["chapter_number"]))
                if nums:
                    return min(nums), max(nums)

    return 1, None


def _fallback_edge_tts_line(line: Any, seg_path: Path) -> None:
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


def _build_custom_tts_fn(provider_name: str, *, quiet: bool = False):
    """Build a per-line TTS callback for ``--custom-tts-provider``.

    Returns ``None`` (and logs a warning unless ``quiet=True``) when
    ``tts.custom_provider`` is not configured with a valid ``base_url``. On
    per-line custom synthesis failure, gracefully falls back to Edge TTS
    instead of raising.
    """
    from dataclasses import replace

    from src.tts.audio_drama import _rate_to_speed
    from src.tts.custom_voice_provider import (
        ALLOWED_VOICE_REF_EXTENSIONS,
        SUPPORTED_CUSTOM_TTS_PROVIDERS,
        load_configured_custom_tts,
        synthesize_with_custom_provider,
    )

    normalized = provider_name.strip().lower()
    if normalized not in SUPPORTED_CUSTOM_TTS_PROVIDERS:
        raise click.BadParameter(
            f"不支持的自定义 TTS 提供商 {provider_name!r}，可选: "
            f"{', '.join(SUPPORTED_CUSTOM_TTS_PROVIDERS)}"
        )

    cfg = load_configured_custom_tts()
    if cfg is None or not cfg.base_url:
        if not quiet:
            log.warning(
                "请求的自定义 TTS 提供商 (%s) 未配置有效的 tts.custom_provider.base_url，"
                "将自动回退默认语音引擎",
                normalized,
            )
        return None

    eff_cfg = replace(cfg, provider=normalized)

    def _tts_fn(line, seg_path: Path):
        ref_path: Path | None = None
        if getattr(line, "reference_audio", None):
            cand = Path(line.reference_audio)
            if cand.is_file() and cand.suffix.lower() in ALLOWED_VOICE_REF_EXTENSIONS:
                ref_path = cand
        ok = synthesize_with_custom_provider(
            line.text,
            seg_path,
            config=eff_cfg,
            voice=getattr(line, "voice", "") or eff_cfg.default_voice,
            speed=_rate_to_speed(getattr(line, "rate", None)),
            reference_audio=ref_path,
            reference_text=getattr(line, "reference_audio_text", "") or "",
        )
        if not (ok and seg_path.is_file() and seg_path.stat().st_size > 0):
            log.warning(
                "自定义 TTS (%s) 单句合成失败，自动回退 Edge TTS",
                normalized,
            )
            _fallback_edge_tts_line(line, seg_path)

    return _tts_fn


# ---------------------------------------------------------------------------
# 1. novel asset-bible
# ---------------------------------------------------------------------------


@click.command("asset-bible")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option("--sync", is_flag=True, help="从广播剧/漫剧工坊同步最新资产与剧照")
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_asset_bible(project_path: str, sync: bool, as_json: bool):
    """查看或同步统一 IP 资产圣经（IPAssetBible）。"""
    from src.novel.services.asset_bible import (
        compute_asset_bible_stats,
        list_novel_stills,
        load_or_init_asset_bible,
        sync_from_workshops,
    )

    novel_dir, novel_data, novel_id = _resolve_novel_project(project_path)

    try:
        synced_info: dict[str, int] | None = None
        if sync:
            bible, synced_info = sync_from_workshops(novel_dir)
        else:
            bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)

        stills = list_novel_stills(novel_dir, novel_id)
        stats = compute_asset_bible_stats(bible, stills)
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("资产圣经处理失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    payload: dict[str, Any] = {
        "status": "ok",
        "novel_id": novel_id,
        "synced": synced_info,
        "asset_bible": bible.model_dump(),
        "stills": stills,
        "stats": stats,
    }

    if as_json:
        _emit_json(payload)
        return

    title = str(novel_data.get("title") or novel_id)
    table = Table(title=f"统一 IP 资产圣经 - {title}")
    table.add_column("指标", style="cyan")
    table.add_column("值", style="green")
    table.add_row("小说 ID", novel_id)
    table.add_row("视觉画风", str(bible.visual_style or "未设定"))
    table.add_row("旁白音色", str(bible.narrator_voice or "未设定"))
    table.add_row("角色总数", str(stats.get("character_count", len(bible.characters))))
    table.add_row("已绑定音色", str(stats.get("voice_assigned_count", 0)))
    table.add_row("已锁定定妆", str(stats.get("visual_locked_count", 0)))
    table.add_row("可用剧照数", str(stats.get("still_count", len(stills))))
    table.add_row("PPT 剧照槽位", f"{stats.get('ppt_slots_filled', 0)}/4")
    if synced_info is not None:
        table.add_row("同步更新", json.dumps(synced_info, ensure_ascii=False))
    console.print(table)

    if bible.characters:
        ch_table = Table(title="角色资产表")
        ch_table.add_column("角色名", style="cyan")
        ch_table.add_column("定位", style="white")
        ch_table.add_column("音色", style="yellow")
        ch_table.add_column("定妆参考图", style="green")
        for ch in bible.characters[:20]:
            ch_table.add_row(
                ch.name,
                ch.role or "-",
                ch.voice or "-",
                ch.reference_image or "未生成",
            )
        console.print(ch_table)


# ---------------------------------------------------------------------------
# 2. novel portrait
# ---------------------------------------------------------------------------


@click.command("portrait")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option(
    "--characters",
    default=None,
    help="逗号分隔的角色名（默认全部角色）",
)
@click.option("--style", default=None, help="覆盖画风提示词")
@click.option("--overwrite", is_flag=True, help="覆盖已有定妆参考图")
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_portrait(
    project_path: str,
    characters: str | None,
    style: str | None,
    overwrite: bool,
    as_json: bool,
):
    """生成角色定妆立绘并自动锁定至资产圣经。"""
    from src.novel.services.asset_bible import (
        load_or_init_asset_bible,
        resolve_safe_novel_asset_path,
    )
    from src.novel.services.character_portrait import generate_character_portrait

    novel_dir, novel_data, novel_id = _resolve_novel_project(project_path)

    try:
        bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
        existing_map = {c.name: c for c in bible.characters}

        if characters:
            target_names = _split_csv(characters)
        else:
            target_names = [c.name for c in bible.characters if c.name]
            if not target_names:
                for raw_ch in novel_data.get("characters") or []:
                    if isinstance(raw_ch, dict) and raw_ch.get("name"):
                        target_names.append(str(raw_ch["name"]).strip())

        if not target_names:
            raise click.ClickException("项目中没有可生成定妆立绘的角色")

        generated: list[dict[str, Any]] = []
        skipped: list[str] = []
        errors: list[dict[str, str]] = []

        for name in target_names:
            entry = existing_map.get(name)
            if not overwrite and entry and entry.reference_image:
                try:
                    existing_file = resolve_safe_novel_asset_path(
                        entry.reference_image, novel_dir, must_exist=True
                    )
                    if existing_file is not None:
                        skipped.append(name)
                        continue
                except (ValueError, FileNotFoundError):
                    pass

            try:
                res = generate_character_portrait(
                    novel_dir,
                    name,
                    style=style,
                )
                generated.append(res)
            except Exception as exc:
                errors.append({"character": name, "error": str(exc)})
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("角色定妆立绘生成失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    payload = {
        "status": "ok" if not errors else "partial",
        "novel_id": novel_id,
        "generated": generated,
        "skipped": skipped,
        "errors": errors,
    }

    if as_json:
        _emit_json(payload)
        return

    table = Table(title=f"角色定妆立绘 - {novel_id}")
    table.add_column("角色", style="cyan")
    table.add_column("状态", style="green")
    table.add_column("参考图路径", style="white")
    table.add_column("模式", style="yellow")
    for item in generated:
        table.add_row(
            str(item.get("character_name", "")),
            "已生成并锁定",
            str(item.get("rel_path") or item.get("image_path") or ""),
            str(item.get("generation_mode") or item.get("source") or "ok"),
        )
    for name in skipped:
        table.add_row(name, "[yellow]已跳过（已存在）[/]", "-", "-")
    for err in errors:
        table.add_row(err["character"], f"[red]失败: {err['error']}[/]", "-", "-")
    console.print(table)


# ---------------------------------------------------------------------------
# 3. novel audio-drama
# ---------------------------------------------------------------------------


@click.command("audio-drama")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option("--chapter", "chapter_num", type=int, required=True, help="章节号（>= 1）")
@click.option(
    "--bgm-ducking/--no-bgm-ducking",
    default=True,
    help="启用或关闭 BGM 自动闪避（sidechain ducking）",
)
@click.option(
    "--custom-tts-provider",
    default=None,
    help="外部自定义 TTS 提供商（openai_compat / fish_speech / cosyvoice）",
)
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_audio_drama(
    project_path: str,
    chapter_num: int,
    bgm_ducking: bool,
    custom_tts_provider: str | None,
    as_json: bool,
):
    """为指定章节生成多角色广播剧台本与成品音频。"""
    from src.novel.services.asset_bible import (
        get_character_reference_audio_map,
        get_global_voice_map,
    )
    from src.tts.audio_drama import parse_chapter_to_script, render_audio_drama

    if chapter_num < 1:
        raise click.ClickException(f"章节号必须 >= 1，当前为 {chapter_num}")

    novel_dir, novel_data, novel_id = _resolve_novel_project(project_path)
    chapter_text, chapter_title = _load_chapter_text_and_title(novel_dir, chapter_num)

    tts_fn = None
    active_custom_provider: str | None = None
    custom_tts_warning: str | None = None
    if custom_tts_provider:
        tts_fn = _build_custom_tts_fn(custom_tts_provider, quiet=True)
        if tts_fn is not None:
            active_custom_provider = custom_tts_provider.strip().lower()
        else:
            custom_tts_warning = (
                f"请求的自定义 TTS ({custom_tts_provider.strip().lower()}) 未配置有效的 "
                f"tts.custom_provider.base_url，已回退默认语音引擎"
            )

    try:
        global_voices = get_global_voice_map(novel_dir)
        ref_audio_map = get_character_reference_audio_map(novel_dir)
        script = parse_chapter_to_script(
            chapter_text=chapter_text,
            characters=novel_data.get("characters") or [],
            novel_id=novel_id,
            chapter_number=chapter_num,
            title=chapter_title,
            custom_cast=global_voices or None,
        )
        # Attach Asset Bible reference audio paths for voice cloning
        for line in script.lines:
            if line.speaker in ref_audio_map and not line.reference_audio:
                ref_path, ref_text = ref_audio_map[line.speaker]
                line.reference_audio = str(ref_path)
                line.reference_audio_text = ref_text

        drama_dir = novel_dir / "audio_drama"
        script_path = drama_dir / f"chapter_{chapter_num:03d}_script.json"
        _atomic_write_json(script_path, script.to_dict())

        out_mp3 = drama_dir / f"chapter_{chapter_num:03d}.mp3"
        render_info = render_audio_drama(
            script,
            out_mp3,
            tts_fn=tts_fn,
            bgm_ducking=bgm_ducking,
        )
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("广播剧合成失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    payload: dict[str, Any] = {
        "status": "ok",
        "novel_id": novel_id,
        "chapter_number": chapter_num,
        "script_path": str(script_path),
        "audio_path": str(out_mp3),
        "bgm_ducking": bgm_ducking,
        "custom_tts_provider": active_custom_provider,
        "reference_audio_speakers": sorted(ref_audio_map.keys()),
        **render_info,
    }
    if custom_tts_warning:
        payload["custom_tts_warning"] = custom_tts_warning

    if as_json:
        _emit_json(payload)
        return

    if custom_tts_warning:
        console.print(f"[yellow]⚠️  {custom_tts_warning}[/]")

    table = Table(title=f"多角色广播剧 - 第 {chapter_num} 章")
    table.add_column("项目", style="cyan")
    table.add_column("值", style="green")
    table.add_row("小说 ID", novel_id)
    table.add_row("章节标题", chapter_title)
    table.add_row("台词条数", str(render_info.get("line_count", len(script.lines))))
    table.add_row("时长 (秒)", str(render_info.get("duration_sec", 0)))
    table.add_row("大小 (字节)", f"{int(render_info.get('size_bytes', 0)):,}")
    table.add_row("BGM 闪避", "开启" if bgm_ducking else "关闭")
    if active_custom_provider:
        table.add_row("自定义 TTS", active_custom_provider)
    table.add_row("音频路径", str(out_mp3))
    console.print(table)


# ---------------------------------------------------------------------------
# 4. novel storyboard
# ---------------------------------------------------------------------------


@click.command("storyboard")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option("--chapter", "chapter_num", type=int, required=True, help="章节号（>= 1）")
@click.option("--render", is_flag=True, help="规划后直接合成 MP4 与同步 SRT 字幕")
@click.option(
    "--transition",
    type=click.Choice(["none", "fade", "smoothleft", "wipeleft", "dissolve", "zoomin"]),
    default="fade",
    help="镜头转场效果",
)
@click.option(
    "--transition-duration",
    type=float,
    default=0.45,
    help="转场时长（秒）",
)
@click.option(
    "--bgm-ducking/--no-bgm-ducking",
    default=True,
    help="启用或关闭 BGM 自动闪避",
)
@click.option(
    "--use-ai-video/--no-use-ai-video",
    default=False,
    help="高潮动作镜头启用 AI 图生视频（I2V）",
)
@click.option(
    "--video-backend",
    type=click.Choice(
        ["siliconflow", "kling", "seedance", "minimax", "sora"],
        case_sensitive=False,
    ),
    default=None,
    help="指定 AI 图生视频后端（默认 siliconflow）",
)
@click.option(
    "--max-ai-video-shots",
    type=int,
    default=3,
    help="单章新增付费 I2V 镜头数上限（默认 3）",
)
@click.option(
    "--reuse-cached-i2v/--no-reuse-cached-i2v",
    default=True,
    help="是否复用单镜已缓存的 I2V 动态片段",
)
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_storyboard(
    project_path: str,
    chapter_num: int,
    render: bool,
    transition: str,
    transition_duration: float,
    bgm_ducking: bool,
    use_ai_video: bool,
    video_backend: str | None,
    max_ai_video_shots: int,
    reuse_cached_i2v: bool,
    as_json: bool,
):
    """规划章节漫剧分镜，并可选渲染 MP4 与同步 SRT 字幕。"""
    from src.video.novel_to_storyboard import (
        generate_chapter_storyboard,
        load_storyboard,
    )
    from src.video.storyboard_renderer import render_storyboard_to_video

    if chapter_num < 1:
        raise click.ClickException(f"章节号必须 >= 1，当前为 {chapter_num}")
    if max_ai_video_shots < 0:
        raise click.ClickException(
            f"--max-ai-video-shots 必须 >= 0，当前为 {max_ai_video_shots}"
        )

    novel_dir, _, novel_id = _resolve_novel_project(project_path)

    try:
        sb = None
        if render and reuse_cached_i2v:
            existing_sb = load_storyboard(novel_dir, chapter_num)
            if existing_sb is not None and existing_sb.shots:
                sb = existing_sb
        if sb is None:
            sb = generate_chapter_storyboard(novel_dir, chapter_num)
        render_result: dict[str, Any] | None = None
        if render:
            render_result = render_storyboard_to_video(
                novel_dir,
                chapter_num,
                transition=transition,
                transition_duration=transition_duration,
                bgm_ducking=bgm_ducking,
                use_ai_video=use_ai_video,
                video_backend=video_backend.lower() if video_backend else None,
                max_ai_video_shots=max_ai_video_shots,
                reuse_cached_i2v=reuse_cached_i2v,
            )
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("分镜处理失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    sb_dict = sb.model_dump() if hasattr(sb, "model_dump") else dict(sb)
    shots = sb_dict.get("shots") or []

    payload: dict[str, Any] = {
        "status": "ok",
        "novel_id": novel_id,
        "chapter_number": chapter_num,
        "shot_count": len(shots),
        "storyboard": sb_dict,
        "rendered": bool(render),
        "render_result": render_result,
    }

    if as_json:
        _emit_json(payload)
        return

    table = Table(title=f"章节分镜表 - 第 {chapter_num} 章（共 {len(shots)} 镜）")
    table.add_column("镜号", style="cyan")
    table.add_column("模式", style="yellow")
    table.add_column("运镜", style="white")
    table.add_column("时长", style="green")
    table.add_column("旁白 / 台词", style="dim")
    for s in shots[:24]:
        table.add_row(
            str(s.get("shot_id", "")),
            str(s.get("asset_mode", "")),
            str(s.get("camera", "")),
            f"{s.get('duration_sec', 0)}s",
            str(s.get("narration") or s.get("visual_prompt") or "")[:45],
        )
    console.print(table)

    if render_result:
        console.print(
            f"\n[bold green]✅ 漫剧视频合成完成: "
            f"{render_result.get('video_path', '')}[/]"
        )
        if render_result.get("subtitle_path"):
            console.print(f"   字幕文件: {render_result['subtitle_path']}")


# ---------------------------------------------------------------------------
# 5. novel auto-produce
# ---------------------------------------------------------------------------


@click.command("auto-produce")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option("--start", type=int, default=1, help="起始章节号（默认 1）")
@click.option("--end", type=int, default=1, help="结束章节号（默认 1）")
@click.option("--no-audio-drama", is_flag=True, help="跳过多角色广播剧合成")
@click.option("--no-storyboard", is_flag=True, help="跳过分镜与漫剧视频生产")
@click.option("--ppt", "build_ppt", is_flag=True, help="同时生成 IP 商业路演提案 PPT")
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_auto_produce(
    project_path: str,
    start: int,
    end: int,
    no_audio_drama: bool,
    no_storyboard: bool,
    build_ppt: bool,
    as_json: bool,
):
    """无人值守全自动生产管线（多章广播剧 / 漫剧视频 / 可选路演 PPT）。"""
    from src.novel.services.asset_bible import (
        get_character_reference_audio_map,
        get_global_voice_map,
    )
    from src.ppt.novel_ip_deck import generate_novel_ip_deck
    from src.tts.audio_drama import parse_chapter_to_script, render_audio_drama
    from src.video.storyboard_auto_producer import auto_produce_chapter_storyboard

    if start < 1 or end < start:
        raise click.ClickException(f"无效的章节范围: start={start}, end={end}")

    novel_dir, novel_data, novel_id = _resolve_novel_project(project_path)
    workspace = novel_dir.parent.parent
    chapters = list(range(start, end + 1))

    chapter_results: list[dict[str, Any]] = []
    ppt_result: dict[str, Any] | None = None

    try:
        for ch_num in chapters:
            if not no_storyboard:
                res = auto_produce_chapter_storyboard(
                    novel_dir,
                    ch_num,
                    use_audio_drama=not no_audio_drama,
                )
                chapter_results.append({"chapter_number": ch_num, "mode": "storyboard", **res})
            elif not no_audio_drama:
                ch_text, ch_title = _load_chapter_text_and_title(novel_dir, ch_num)
                global_voices = get_global_voice_map(novel_dir)
                ref_audio_map = get_character_reference_audio_map(novel_dir)
                script = parse_chapter_to_script(
                    chapter_text=ch_text,
                    characters=novel_data.get("characters") or [],
                    novel_id=novel_id,
                    chapter_number=ch_num,
                    title=ch_title,
                    custom_cast=global_voices or None,
                )
                for line in script.lines:
                    if line.speaker in ref_audio_map and not line.reference_audio:
                        ref_path, ref_text = ref_audio_map[line.speaker]
                        line.reference_audio = str(ref_path)
                        line.reference_audio_text = ref_text
                drama_dir = novel_dir / "audio_drama"
                _atomic_write_json(
                    drama_dir / f"chapter_{ch_num:03d}_script.json", script.to_dict()
                )
                out_mp3 = drama_dir / f"chapter_{ch_num:03d}.mp3"
                audio_info = render_audio_drama(script, out_mp3)
                chapter_results.append(
                    {
                        "chapter_number": ch_num,
                        "mode": "audio_drama",
                        "audio_path": str(out_mp3),
                        **audio_info,
                    }
                )
            else:
                chapter_results.append(
                    {"chapter_number": ch_num, "mode": "skipped"}
                )

        if build_ppt:
            ppt_result = generate_novel_ip_deck(
                novel_dir,
                output_workspace=workspace,
            )
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("全自动生产失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    payload: dict[str, Any] = {
        "status": "ok",
        "novel_id": novel_id,
        "chapters": chapters,
        "results": chapter_results,
        "ppt": ppt_result,
    }

    if as_json:
        _emit_json(payload)
        return

    table = Table(title=f"全自动生产结果 - {novel_id}")
    table.add_column("章节", style="cyan")
    table.add_column("模式", style="yellow")
    table.add_column("输出", style="green")
    for item in chapter_results:
        out_desc = (
            item.get("video_path")
            or item.get("audio_path")
            or item.get("status")
            or "-"
        )
        table.add_row(
            f"第 {item['chapter_number']} 章",
            str(item.get("mode", "")),
            str(out_desc),
        )
    console.print(table)
    if ppt_result:
        console.print(
            f"\n[bold green]✅ IP 路演 PPT 已生成: "
            f"{ppt_result.get('pptx_path', '')}[/]"
        )


# ---------------------------------------------------------------------------
# 6. novel audit
# ---------------------------------------------------------------------------


@click.command("audit")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option("--volume", type=int, default=1, help="卷号（默认 1）")
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_audit(project_path: str, volume: int, as_json: bool):
    """运行 128K 卷级健康体检。"""
    from src.novel.services.volume_health_audit import run_volume_health_audit

    novel_dir, novel_data, novel_id = _resolve_novel_project(project_path)
    start_ch, end_ch = _resolve_volume_chapter_range(novel_data, volume)

    try:
        report = run_volume_health_audit(
            novel_dir,
            start_chapter=start_ch,
            end_chapter=end_ch,
        )
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("卷级健康体检失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    payload = {
        "status": "ok",
        "novel_id": novel_id,
        "volume": volume,
        "report": report,
    }

    if as_json:
        _emit_json(payload)
        return

    table = Table(title=f"128K 卷级健康体检 - 第 {volume} 卷")
    table.add_column("指标", style="cyan")
    table.add_column("值", style="green")
    table.add_row("小说 ID", novel_id)
    table.add_row("综合健康分", f"{report.get('health_score', 0)} / 100")
    table.add_row("审计章节数", str(report.get("chapters_audited", 0)))
    table.add_row("累计字数", f"{int(report.get('total_words', 0)):,}")
    table.add_row("一致性告警", str(len(report.get("consistency_alerts") or [])))
    table.add_row("掉线角色数", str(len(report.get("missing_characters") or [])))
    table.add_row("未回收叙事债", str(len(report.get("unfulfilled_debts") or [])))
    console.print(table)

    recs = report.get("recommendations") or []
    if recs:
        console.print("\n[bold cyan]优化建议:[/]")
        for rec in recs:
            console.print(f"  • {rec}")


# ---------------------------------------------------------------------------
# 7. novel golden-three
# ---------------------------------------------------------------------------


@click.command("golden-three")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option("--chapter", "chapter_num", type=int, default=1, help="黄金三章章号（1-3）")
@click.option("--apply", "apply_best", is_flag=True, help="将推荐精修变体自动写回章节")
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_golden_three(
    project_path: str,
    chapter_num: int,
    apply_best: bool,
    as_json: bool,
):
    """黄金三章五维留存诊断与 A/B 精修。"""
    from src.novel.services.golden_three_polish import (
        apply_golden_three_variant,
        diagnose_golden_three,
        generate_golden_three_ab_variants,
    )

    if chapter_num < 1 or chapter_num > 3:
        raise click.ClickException("黄金三章章号必须在 1–3 之间")

    novel_dir, _, novel_id = _resolve_novel_project(project_path)

    try:
        diagnosis = diagnose_golden_three(novel_dir)
        ab_result = generate_golden_three_ab_variants(novel_dir, chapter_num)
        applied: dict[str, Any] | None = None
        if apply_best:
            variants = ab_result.get("variants") or []
            rec_id = ab_result.get("recommended_variant")
            chosen = None
            for v in variants:
                if isinstance(v, dict) and (
                    v.get("variant_id") == rec_id
                    or v.get("id") == rec_id
                    or v.get("label") == rec_id
                ):
                    chosen = v
                    break
            if chosen is None and variants and isinstance(variants[0], dict):
                chosen = variants[0]
            new_text = str((chosen or {}).get("full_text") or "").strip()
            if not new_text:
                raise click.ClickException("未能从 A/B 变体中提取可应用的精修正文")
            applied = apply_golden_three_variant(novel_dir, chapter_num, new_text)
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("黄金三章精修失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    payload: dict[str, Any] = {
        "status": "ok",
        "novel_id": novel_id,
        "chapter_number": chapter_num,
        "diagnosis": diagnosis,
        "ab_result": ab_result,
        "applied": applied,
    }

    if as_json:
        _emit_json(payload)
        return

    orig = ab_result.get("original") or {}
    table = Table(title=f"黄金三章 A/B 精修 - 第 {chapter_num} 章")
    table.add_column("版本", style="cyan")
    table.add_column("综合分", style="green")
    table.add_column("字数", style="white")
    table.add_column("说明", style="yellow")
    table.add_row(
        "原稿",
        str(orig.get("overall_score", "-")),
        str(orig.get("word_count", "-")),
        "-",
    )
    for v in ab_result.get("variants") or []:
        if not isinstance(v, dict):
            continue
        vid = str(v.get("variant_id") or v.get("id") or v.get("label") or "变体")
        score = v.get("overall_score", "-")
        delta = v.get("score_delta")
        score_str = f"{score} ({delta:+.1f})" if isinstance(delta, (int, float)) else str(score)
        table.add_row(
            vid,
            score_str,
            str(v.get("word_count", "-")),
            str(v.get("strategy") or v.get("summary") or "")[:40],
        )
    console.print(table)
    if ab_result.get("recommended_variant"):
        console.print(f"\n推荐版本: [bold green]{ab_result['recommended_variant']}[/]")
    if applied:
        console.print(
            f"[bold green]✅ 已应用精修版本（备份: {applied.get('backup_path', '')}）[/]"
        )


# ---------------------------------------------------------------------------
# 8. novel epub
# ---------------------------------------------------------------------------


@click.command("epub")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option("--output", "-o", type=click.Path(), default=None, help="自定义输出 EPUB 路径")
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_epub(project_path: str, output: str | None, as_json: bool):
    """导出纯 Python 出版级 EPUB 3.0 电子书。"""
    from src.novel.services.epub_exporter import build_novel_epub

    novel_dir, _, novel_id = _resolve_novel_project(project_path)

    try:
        result = build_novel_epub(novel_dir)
        if output:
            src_epub = Path(result["epub_path"])
            dst_epub = Path(output).resolve()
            dst_epub.parent.mkdir(parents=True, exist_ok=True)
            if src_epub.resolve() != dst_epub:
                shutil.copy2(src_epub, dst_epub)
            result = {**result, "epub_path": str(dst_epub), "filename": dst_epub.name}
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("EPUB 导出失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    payload = {"status": "ok", "novel_id": novel_id, **result}

    if as_json:
        _emit_json(payload)
        return

    table = Table(title=f"EPUB3 电子书导出 - {novel_id}")
    table.add_column("项目", style="cyan")
    table.add_column("值", style="green")
    table.add_row("输出路径", str(result.get("epub_path", "")))
    table.add_row("章节数", str(result.get("chapter_count", 0)))
    table.add_row("总字数", f"{int(result.get('total_words', 0)):,}")
    table.add_row("文件大小", f"{int(result.get('size_bytes', 0)):,} bytes")
    table.add_row("定制剧照封面", "是" if result.get("has_cover_image") else "自动排版封面")
    console.print(table)


# ---------------------------------------------------------------------------
# 9. novel publish
# ---------------------------------------------------------------------------


@click.command("publish")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option(
    "--platforms",
    default="tomato",
    help="逗号分隔的目标平台（tomato/qidian/jinjiang/xiaohongshu）",
)
@click.option(
    "--promo-cards/--no-promo-cards",
    default=True,
    help="是否渲染 3:4 宣发海报 PNG",
)
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_publish(
    project_path: str,
    platforms: str,
    promo_cards: bool,
    as_json: bool,
):
    """执行网文合规预检、多平台宣发包装与海报渲染。"""
    from src.novel.services.publishing_kit import (
        PLATFORM_LABELS,
        generate_publishing_packaging,
        render_promo_card_image,
        run_compliance_check,
    )

    novel_dir, _, novel_id = _resolve_novel_project(project_path)
    platform_list = _split_csv(platforms) or ["tomato"]
    invalid = [p for p in platform_list if p not in PLATFORM_LABELS]
    if invalid:
        raise click.BadParameter(
            f"不支持的平台: {', '.join(invalid)}；可选: {', '.join(PLATFORM_LABELS)}"
        )

    try:
        compliance = run_compliance_check(novel_dir)
        packaging: dict[str, Any] = {}
        cards: dict[str, Any] = {}
        for plat in platform_list:
            packaging[plat] = generate_publishing_packaging(novel_dir, platform=plat)
            if promo_cards:
                cards[plat] = render_promo_card_image(novel_dir, platform=plat)
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("发布宣发套件执行失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    payload: dict[str, Any] = {
        "status": "ok",
        "novel_id": novel_id,
        "platforms": platform_list,
        "compliance": compliance,
        "packaging": packaging,
        "promo_cards": cards,
    }

    if as_json:
        _emit_json(payload)
        return

    comp_table = Table(title=f"合规预检 - {novel_id}")
    comp_table.add_column("项目", style="cyan")
    comp_table.add_column("值", style="green")
    comp_table.add_row("合规状态", "通过" if compliance.get("passed") else "[red]存在高风险项[/]")
    comp_table.add_row("合规分", str(compliance.get("compliance_score", 0)))
    comp_table.add_row("扫描章节数", str(compliance.get("total_chapters_scanned", 0)))
    comp_table.add_row(
        "高 / 中 / 低风险",
        f"{compliance.get('high_count', 0)} / {compliance.get('medium_count', 0)} / {compliance.get('low_count', 0)}",
    )
    console.print(comp_table)

    pkg_table = Table(title="平台宣发包装")
    pkg_table.add_column("平台", style="cyan")
    pkg_table.add_column("首选书名", style="white")
    pkg_table.add_column("宣发海报", style="green")
    for plat in platform_list:
        titles = packaging[plat].get("title_candidates") or []
        top_title = ""
        if titles:
            first = titles[0]
            top_title = first.get("title", "") if isinstance(first, dict) else str(first)
        card_rel = cards[plat].get("rel_path", "-") if plat in cards else "跳过"
        pkg_table.add_row(plat, top_title[:40], str(card_rel))
    console.print(pkg_table)


# ---------------------------------------------------------------------------
# 10. novel bundle
# ---------------------------------------------------------------------------


@click.command("bundle")
@click.argument("project_path", type=click.Path(exists=True, file_okay=False))
@click.option("--no-epub", is_flag=True, help="不包含正文与 EPUB 电子书")
@click.option("--no-audio", is_flag=True, help="不包含多角色广播剧音频")
@click.option("--no-storyboard", is_flag=True, help="不包含漫剧分镜与视频")
@click.option("--no-ppt", is_flag=True, help="不包含 IP 路演提案 PPT")
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def novel_bundle(
    project_path: str,
    no_epub: bool,
    no_audio: bool,
    no_storyboard: bool,
    no_ppt: bool,
    as_json: bool,
):
    """一键打包导出完整 IP 交付 ZIP 压缩包。"""
    from src.novel.services.ip_bundle_exporter import build_ip_delivery_bundle

    novel_dir, _, novel_id = _resolve_novel_project(project_path)
    workspace = novel_dir.parent.parent

    try:
        bundle_path, manifest = build_ip_delivery_bundle(
            novel_dir,
            workspace,
            include_novel=not no_epub,
            include_audio_drama=not no_audio,
            include_storyboards=not no_storyboard,
            include_ppt=not no_ppt,
            auto_generate_ppt=not no_ppt,
        )
    except click.ClickException:
        raise
    except Exception as exc:
        log.error("IP 交付包打包失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    size_bytes = bundle_path.stat().st_size if bundle_path.is_file() else 0
    payload = {
        "status": "ok",
        "novel_id": novel_id,
        "bundle_path": str(bundle_path),
        "bundle_filename": bundle_path.name,
        "size_bytes": size_bytes,
        "manifest": manifest,
    }

    if as_json:
        _emit_json(payload)
        return

    table = Table(title=f"IP 交付资产包 - {novel_id}")
    table.add_column("项目", style="cyan")
    table.add_column("值", style="green")
    table.add_row("压缩包路径", str(bundle_path))
    table.add_row("压缩包大小", f"{size_bytes:,} bytes")
    table.add_row("归档文件数", str(manifest.get("total_files", 0)))
    for sec_name, sec_info in (manifest.get("sections") or {}).items():
        inc = sec_info.get("included", False)
        cnt = sec_info.get("file_count", 0)
        table.add_row(f"分节: {sec_name}", f"{'包含' if inc else '排除'} ({cnt} 文件)")
    console.print(table)


# ---------------------------------------------------------------------------
# 11. analytics (top-level command)
# ---------------------------------------------------------------------------


@click.command("analytics")
@click.option("--days", type=int, default=30, help="统计最近 N 天（默认 30）")
@click.option("--project-id", default=None, help="按项目 ID 过滤")
@click.option("--json", "as_json", is_flag=True, help="以 JSON 格式输出")
def analytics_cmd(days: int, project_id: str | None, as_json: bool):
    """查看成本、Token 用量与本地 d1-2B 拦截节省统计。"""
    from src.utils.usage_tracker import get_analytics_summary

    if days < 1:
        raise click.ClickException("--days 必须 >= 1")

    try:
        summary = get_analytics_summary(
            days=days,
            project_id=project_id,
            workspace=Path("workspace"),
        )
    except Exception as exc:
        log.error("用量统计查询失败: %s", exc)
        raise click.ClickException(str(exc)) from exc

    payload = {"status": "ok", **summary}

    if as_json:
        _emit_json(payload)
        return

    totals = summary.get("totals") or {}
    table = Table(title=f"成本与 Token 用量统计（近 {days} 天）")
    table.add_column("指标", style="cyan")
    table.add_column("值", style="green")
    table.add_row("总调用次数", str(totals.get("total_calls", 0)))
    table.add_row("LLM 调用", str(totals.get("llm_calls", 0)))
    table.add_row("总 Token 数", f"{int(totals.get('total_tokens', 0)):,}")
    table.add_row(
        "估算花费",
        f"${totals.get('total_cost_usd', 0.0):.4f} / ¥{totals.get('total_cost_cny', 0.0):.2f}",
    )
    table.add_row("d1-2B 本地拦截", str(totals.get("d1_intercepts", 0)))
    table.add_row(
        "累计节省",
        f"${totals.get('total_saved_usd', 0.0):.4f} / ¥{totals.get('total_saved_cny', 0.0):.2f}",
    )
    table.add_row(
        "净节省率",
        f"{float(totals.get('net_savings_ratio', 0.0)) * 100:.1f}%",
    )
    console.print(table)

    by_model = summary.get("by_model") or []
    if by_model:
        m_table = Table(title="按模型明细")
        m_table.add_column("Provider", style="cyan")
        m_table.add_column("模型", style="white")
        m_table.add_column("调用数", style="yellow")
        m_table.add_column("Tokens", style="dim")
        m_table.add_column("花费 (USD)", style="green")
        for m in by_model[:15]:
            m_table.add_row(
                str(m.get("provider", "")),
                str(m.get("model", "")),
                str(m.get("calls", 0)),
                f"{int(m.get('total_tokens', 0)):,}",
                f"${float(m.get('cost_usd', 0.0)):.4f}",
            )
        console.print(m_table)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def register_studio_commands(novel_group: click.Group) -> None:
    """Register all v3.1–v4.4 creative studio subcommands on ``novel``."""
    novel_group.add_command(novel_asset_bible)
    novel_group.add_command(novel_portrait)
    novel_group.add_command(novel_audio_drama)
    novel_group.add_command(novel_storyboard)
    novel_group.add_command(novel_auto_produce)
    novel_group.add_command(novel_audit)
    novel_group.add_command(novel_golden_three)
    novel_group.add_command(novel_epub)
    novel_group.add_command(novel_publish)
    novel_group.add_command(novel_bundle)


def register_analytics_command(cli_group: click.Group) -> None:
    """Register top-level ``analytics`` command on root ``cli``."""
    cli_group.add_command(analytics_cmd)
