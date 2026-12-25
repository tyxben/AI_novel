"""无人值守章节漫剧全自动生产管线（分镜 → 逐镜生图+d1-2B视觉质检重试 → 资产圣经剧照回流 → 多角色广播剧 → 9:16 成片 MP4 + SRT）。

核心设计：
1. 支持从零冷启动或复用已有分镜表与已确认分镜图；
2. 逐镜执行生图 + ``d1-2B`` 免费原生多模态视觉质检，未通过时自动提取质检反馈修正 Prompt 并重试，
   保留最高分版本并原子写入 ``storyboards/chapter_XXX_shot_YY.png``；
3. 无生图 API Key 或生图后端故障时自动降级为内置 Pillow 暗色电影分镜卡，确保无人值守生产永不崩溃；
4. 自动调用 ``sync_from_workshops(..., auto_fill_stills=True, sync_visuals=False)`` 将精选剧照回填至
   资产圣经空槽位（绝不覆盖用户锁定的画风）；
5. 自动补全整章多角色广播剧（继承资产圣经全局音色表），最后合成 9:16 H.264/AAC MP4 + UTF-8 SRT。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from src.novel.services.asset_bible import get_global_voice_map, sync_from_workshops
from src.tts.audio_drama import (
    AudioDramaScript,
    parse_chapter_to_script,
    render_audio_drama,
)
from src.video.d1_vision_qc import evaluate_frame_with_d1, load_default_decision_gate
from src.video.novel_to_storyboard import (
    ChapterStoryboard,
    _atomic_write_utf8,
    _load_novel_and_chapter,
    generate_chapter_storyboard,
    load_storyboard,
    resolve_safe_shot_image_path,
    resolve_shot_reference_image,
    save_storyboard,
    storyboard_shot_image_path,
)
from src.utils.usage_tracker import usage_context
from src.video.storyboard_renderer import (
    _render_placeholder_card,
    render_storyboard_to_video,
)

log = logging.getLogger("video.storyboard_auto_producer")


def _atomic_save_png_from_image(img: Image.Image, target_path: Path) -> Path:
    """将 PIL.Image 原子保存为标准 RGB PNG。"""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target_path.parent,
            prefix=f".{target_path.stem}_",
            suffix=".png",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
        img.convert("RGB").save(tmp_path, format="PNG")
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return target_path


def _atomic_copy_as_png(src_path: Path, target_path: Path) -> Path:
    """读取任意 Pillow 支持的图片并原子写入为单帧 RGB PNG。"""
    with Image.open(src_path) as raw_img:
        if getattr(raw_img, "is_animated", False):
            raw_img.seek(0)
        return _atomic_save_png_from_image(raw_img, target_path)


def _create_default_image_generator(image_provider: str | None = None) -> Any:
    """懒加载默认生图后端（支持通过 image_provider 覆盖 backend）。"""
    from src.config_manager import load_config
    from src.imagegen.image_generator import create_image_generator

    cfg = load_config()
    img_cfg = dict(cfg.get("imagegen") or {})
    if image_provider and str(image_provider).strip():
        img_cfg["backend"] = str(image_provider).strip()
    return create_image_generator(img_cfg)


def _invoke_generate_image_fn(
    fn: Callable[[str, Path], Any],
    prompt: str,
    candidate_path: Path,
) -> Path:
    """调用外部注入的 generate_image_fn 并规整返回本地图片路径。"""
    candidate_path.parent.mkdir(parents=True, exist_ok=True)
    result = fn(prompt, candidate_path)
    if isinstance(result, Image.Image):
        return _atomic_save_png_from_image(result, candidate_path)
    if isinstance(result, (str, Path)):
        res_path = Path(result)
        if res_path.is_file():
            return res_path
    if candidate_path.is_file():
        return candidate_path
    raise RuntimeError("generate_image_fn 未生成有效图片文件")


def _ensure_chapter_audio_drama(
    novel_dir: Path,
    novel_id: str,
    chapter_number: int,
    *,
    decision_gate: Any | None = None,
    tts_fn: Callable[..., Any] | None = None,
) -> tuple[bool, str | None]:
    """确保整章多角色广播剧 MP3 就绪（继承资产圣经全局音色映射）。"""
    drama_dir = novel_dir / "audio_drama"
    script_path = drama_dir / f"chapter_{chapter_number:03d}_script.json"
    audio_path = drama_dir / f"chapter_{chapter_number:03d}.mp3"

    if audio_path.is_file() and audio_path.stat().st_size > 0:
        return True, None

    try:
        script: AudioDramaScript | None = None
        if script_path.is_file():
            raw = json.loads(script_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                script = AudioDramaScript.from_dict(raw)

        if script is None:
            novel_data, ch_title, ch_text, _ = _load_novel_and_chapter(
                novel_dir, chapter_number
            )
            characters = novel_data.get("characters") or []
            global_voices = get_global_voice_map(novel_dir)
            script = parse_chapter_to_script(
                chapter_text=ch_text,
                characters=characters,
                novel_id=novel_id,
                chapter_number=chapter_number,
                title=ch_title,
                decision_gate=decision_gate,
                custom_cast=global_voices or None,
            )
            _atomic_write_utf8(
                script_path,
                json.dumps(script.to_dict(), ensure_ascii=False, indent=2),
            )

        if not script.lines:
            return False, f"第 {chapter_number} 章广播剧台本为空，已跳过整章广播剧合成"

        render_audio_drama(script, audio_path, tts_fn=tts_fn)
        ready = audio_path.is_file() and audio_path.stat().st_size > 0
        if not ready:
            return False, f"第 {chapter_number} 章广播剧输出音频为空"
        return True, None
    except Exception as exc:
        log.warning(
            "第 %d 章广播剧自动合成失败（非致命，将继续视频合成）: %s",
            chapter_number,
            exc,
        )
        return False, f"章节广播剧合成失败（已降级继续视频合成）：{exc}"


def auto_produce_chapter_storyboard(
    novel_dir: Path,
    chapter_number: int,
    *,
    target_shots: int = 8,
    max_qc_retries: int = 2,
    force_regenerate_images: bool = False,
    use_decision_gate: bool = True,
    use_audio_drama: bool = True,
    use_ai_video: bool = False,
    video_backend: str | None = None,
    max_ai_video_shots: int = 3,
    max_ai_video_budget_usd: float | None = None,
    reuse_cached_i2v: bool = True,
    sync_to_asset_bible: bool = True,
    image_provider: str | None = None,
    generate_image_fn: Callable[[str, Path], Path] | None = None,
    tts_fn: Callable[..., Any] | None = None,
    video_gen: Any | None = None,
    decision_gate: Any | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """一键无人值守全自动生产单章有声漫剧（含 d1-2B 视觉质检重试与离线降级兜底）。"""
    novel_path = Path(novel_dir)
    chapter_num = int(chapter_number)
    if chapter_num < 1:
        raise ValueError(f"Invalid chapter_number: {chapter_number}")

    normalized_video_backend: str | None = None
    if video_backend is not None and str(video_backend).strip():
        from src.videogen.video_generator import SUPPORTED_VIDEO_BACKENDS

        normalized_video_backend = str(video_backend).strip().lower()
        if normalized_video_backend not in SUPPORTED_VIDEO_BACKENDS:
            raise ValueError(
                f"不支持的 AI 视频后端 {video_backend!r}，可选: {', '.join(SUPPORTED_VIDEO_BACKENDS)}"
            )

    retries_limit = max(0, int(max_qc_retries))
    warnings: list[str] = []

    def _report(pct: float, msg: str) -> None:
        if progress_cb is not None:
            # 不捕获异常，允许 TaskCancelled 等协作取消信号正常中断管线
            progress_cb(max(0.0, min(1.0, float(pct))), msg)

    gate = (
        decision_gate
        if decision_gate is not None
        else (load_default_decision_gate() if use_decision_gate else None)
    )

    # ------------------------------------------------------------------
    # Step 1 (0.05 -> 0.15): Load or Generate Storyboard
    # ------------------------------------------------------------------
    _report(0.05, f"正在加载/生成第 {chapter_num} 章漫剧分镜表...")
    sb: ChapterStoryboard | None = load_storyboard(novel_path, chapter_num)
    if sb is None:
        sb = generate_chapter_storyboard(
            novel_path,
            chapter_num,
            target_shots=target_shots,
            decision_gate=gate,
        )
    if not sb.shots:
        raise ValueError(f"第 {chapter_num} 章分镜表为空，无法执行自动生产")
    _report(0.15, f"分镜表就绪（共 {len(sb.shots)} 镜），开始逐镜生成画面与质检...")

    # ------------------------------------------------------------------
    # Step 2 (0.15 -> 0.65): All-Shot Image Gen + d1-2B Vision QC Retries
    # ------------------------------------------------------------------
    images_generated = 0
    qc_retries_total = 0
    qc_passed_count = 0
    reference_guided_shots = 0
    image_fallback_shots: list[int] = []

    default_image_gen: Any | None = None
    default_image_gen_checked = False
    default_image_gen_error: str | None = None

    total_shots = len(sb.shots)

    with usage_context(project_id=sb.novel_id, stage="storyboard_auto_produce"):
        with tempfile.TemporaryDirectory(prefix="auto_produce_shots_") as tmp:
            tmp_dir = Path(tmp)

            for idx, shot in enumerate(sb.shots):
                shot_pct = 0.15 + 0.50 * (idx / max(1, total_shots))
                _report(
                    shot_pct,
                    f"正在处理第 {idx + 1}/{total_shots} 镜画面（shot_id={shot.shot_id}）...",
                )

                # 复用已有且位于受控 storyboards/ 目录内的分镜图
                if not force_regenerate_images and shot.image_path:
                    try:
                        existing = resolve_safe_shot_image_path(shot.image_path, novel_path)
                    except ValueError:
                        existing = None
                    if existing is not None and existing.is_file():
                        if shot.qc_passed is True:
                            qc_passed_count += 1
                        if shot.used_reference_image:
                            reference_guided_shots += 1
                        continue

                base_prompt = (
                    shot.visual_prompt
                    or shot.narration
                    or f"第{chapter_num}章 第{shot.shot_id}镜"
                ).strip()
                current_prompt = base_prompt

                ref_abs, ref_rel, ref_char = resolve_shot_reference_image(
                    sb,
                    shot,
                    novel_path,
                )

                best_img_path: Path | None = None
                best_qc_score: float | None = None
                best_qc_passed: bool | None = None
                best_qc_feedback: str = ""
                best_prompt: str = base_prompt
                best_used_ref: bool = False
                shot_retries = 0
                gen_failed_reason: str | None = None

                for attempt in range(1 + retries_limit):
                    if attempt > 0:
                        shot_retries += 1

                    cand_path = tmp_dir / f"ch{chapter_num:03d}_shot{shot.shot_id:02d}_try{attempt}.png"
                    produced_path: Path | None = None
                    attempt_used_ref = False

                    try:
                        if generate_image_fn is not None:
                            produced_path = _invoke_generate_image_fn(
                                generate_image_fn,
                                current_prompt,
                                cand_path,
                            )
                        else:
                            if not default_image_gen_checked:
                                default_image_gen_checked = True
                                try:
                                    default_image_gen = _create_default_image_generator(
                                        image_provider=image_provider
                                    )
                                except Exception as exc:
                                    default_image_gen = None
                                    default_image_gen_error = str(exc)

                            if default_image_gen is None:
                                raise RuntimeError(
                                    default_image_gen_error or "生图后端未配置或不可用"
                                )

                            if ref_abs is not None and hasattr(
                                default_image_gen, "generate_with_reference"
                            ):
                                pil_img, attempt_used_ref = (
                                    default_image_gen.generate_with_reference(
                                        current_prompt,
                                        reference_image=ref_abs,
                                    )
                                )
                            else:
                                pil_img = default_image_gen.generate(current_prompt)
                                attempt_used_ref = False

                            if not isinstance(pil_img, Image.Image):
                                raise RuntimeError(
                                    f"生图后端未返回 PIL.Image（得到 {type(pil_img).__name__}）"
                                )
                            produced_path = _atomic_save_png_from_image(pil_img, cand_path)
                    except Exception as exc:
                        gen_failed_reason = str(exc)
                        log.warning(
                            "分镜 shot_id=%d 第 %d 次生图失败: %s",
                            shot.shot_id,
                            attempt + 1,
                            exc,
                        )
                        break

                    # d1-2B 视觉质检 + 失败自动修正 Prompt 重试
                    if gate is not None:
                        try:
                            qc = evaluate_frame_with_d1(
                                produced_path,
                                current_prompt,
                                decision_gate=gate,
                            )
                            score = float(qc["score"])
                            passed = bool(qc["passed"])
                            feedback = str(qc.get("feedback") or "")

                            is_better = (
                                best_img_path is None
                                or (passed and best_qc_passed is not True)
                                or (
                                    (passed == bool(best_qc_passed))
                                    and (best_qc_score is None or score > best_qc_score)
                                )
                            )
                            if is_better:
                                best_img_path = produced_path
                                best_qc_score = score
                                best_qc_passed = passed
                                best_qc_feedback = feedback
                                best_prompt = current_prompt
                                best_used_ref = attempt_used_ref

                            if passed:
                                break

                            if attempt < retries_limit:
                                guidance = (
                                    feedback.strip()
                                    or "请强化主体贴合度、修复人物五官与肢体结构并提升构图电影感"
                                )
                                current_prompt = f"{base_prompt}，修正要求：{guidance}"
                        except Exception as exc:
                            log.warning(
                                "分镜 shot_id=%d d1 视觉质检异常（保留已生成图片）: %s",
                                shot.shot_id,
                                exc,
                            )
                            if best_img_path is None:
                                best_img_path = produced_path
                                best_prompt = current_prompt
                                best_used_ref = attempt_used_ref
                                best_qc_feedback = f"d1 质检跳过：{exc}"
                            break
                    else:
                        best_img_path = produced_path
                        best_prompt = current_prompt
                        best_used_ref = attempt_used_ref
                        break

                final_img_path = storyboard_shot_image_path(
                    novel_path, chapter_num, shot.shot_id
                )
                if best_img_path is not None:
                    _atomic_copy_as_png(best_img_path, final_img_path)
                    shot.image_path = str(final_img_path)
                    shot.visual_prompt = best_prompt
                    shot.used_reference_image = ref_rel if best_used_ref else None
                    shot.reference_character = ref_char if best_used_ref else None
                    if best_used_ref:
                        reference_guided_shots += 1
                    if best_qc_score is not None:
                        shot.qc_score = best_qc_score
                        shot.qc_passed = best_qc_passed
                    shot.qc_feedback = best_qc_feedback
                    images_generated += 1
                    qc_retries_total += shot_retries
                    if shot.qc_passed is True:
                        qc_passed_count += 1
                else:
                    # 优雅降级：渲染高质感暗色电影分镜卡，保证无人值守永不崩溃
                    card_tmp = tmp_dir / f"fallback_shot_{shot.shot_id:02d}.png"
                    _render_placeholder_card(shot, card_tmp)
                    _atomic_copy_as_png(card_tmp, final_img_path)
                    shot.image_path = str(final_img_path)
                    shot.used_reference_image = None
                    shot.reference_character = None
                    shot.qc_score = None
                    shot.qc_passed = None
                    shot.qc_feedback = (
                        f"生图降级电影分镜卡（原因：{gen_failed_reason or '后端未配置'}）"
                    )
                    image_fallback_shots.append(shot.shot_id)
                    warnings.append(
                        f"第 {shot.shot_id} 镜生图降级为内置电影分镜卡：{gen_failed_reason or '后端不可用'}"
                    )

    save_storyboard(novel_path, sb)
    _report(
        0.65,
        f"全部分镜画面完成（生成 {images_generated} 张，降级 {len(image_fallback_shots)} 张）",
    )

    # ------------------------------------------------------------------
    # Step 3 (0.65 -> 0.72): Sync Best Stills Back to Asset Bible
    # ------------------------------------------------------------------
    synced_stills_filled = 0
    if sync_to_asset_bible:
        _report(0.66, "正在回流精选分镜剧照至统一 IP 资产圣经...")
        try:
            _, synced_meta = sync_from_workshops(
                novel_path,
                chapter_number=chapter_num,
                auto_fill_stills=True,
                sync_visuals=False,
            )
            synced_stills_filled = int(synced_meta.get("stills_filled", 0))
        except Exception as exc:
            log.warning("资产圣经剧照自动同步失败（非致命）: %s", exc)
            warnings.append(f"资产圣经剧照同步失败：{exc}")
    _report(0.72, f"资产圣经剧照同步完成（自动填充 {synced_stills_filled} 个槽位）")

    # ------------------------------------------------------------------
    # Step 4 (0.72 -> 0.84): Ensure Chapter Multi-Role Audio Drama
    # ------------------------------------------------------------------
    audio_drama_ready = False
    if use_audio_drama:
        _report(0.73, f"正在准备第 {chapter_num} 章多角色有声广播剧...")
        audio_drama_ready, audio_warn = _ensure_chapter_audio_drama(
            novel_path,
            sb.novel_id,
            chapter_num,
            decision_gate=gate,
            tts_fn=tts_fn,
        )
        if audio_warn:
            warnings.append(audio_warn)
    _report(0.84, "音频准备完成，开始合成 9:16 竖屏有声漫剧成片与字幕...")

    # ------------------------------------------------------------------
    # Step 5 (0.84 -> 1.00): Render Final 9:16 MP4 + Vertical SRT
    # ------------------------------------------------------------------
    resolved_video_gen = video_gen
    owned_video_gen = None
    if (
        use_ai_video
        and resolved_video_gen is None
        and max(0, int(max_ai_video_shots)) > 0
    ):
        try:
            from src.config_manager import load_config
            from src.videogen.video_generator import (
                build_videogen_config,
                create_video_generator,
            )

            cfg = load_config()
            vg_cfg = build_videogen_config(
                cfg,
                normalized_video_backend,
                project_id=sb.novel_id,
                output_dir=novel_path / "storyboards" / "i2v_tmp",
            )
            resolved_video_gen = create_video_generator(vg_cfg)
            owned_video_gen = resolved_video_gen
        except Exception as exc:
            log.warning("AI 视频后端初始化失败，自动降级为 Ken Burns: %s", exc)
            warnings.append(f"AI 视频后端未就绪，已降级为 Ken Burns 运镜：{exc}")

    def _render_progress(sub_pct: float, msg: str) -> None:
        mapped = 0.84 + 0.15 * max(0.0, min(1.0, float(sub_pct)))
        _report(mapped, msg)

    try:
        render_res = render_storyboard_to_video(
            novel_path,
            chapter_num,
            use_multi_role_audio=use_audio_drama,
            use_ai_video=use_ai_video,
            decision_gate=gate,
            tts_fn=tts_fn,
            video_gen=resolved_video_gen,
            video_backend=normalized_video_backend,
            max_ai_video_shots=max_ai_video_shots,
            max_ai_video_budget_usd=max_ai_video_budget_usd,
            reuse_cached_i2v=reuse_cached_i2v,
            progress_callback=_render_progress,
        )
    finally:
        if owned_video_gen is not None:
            try:
                owned_video_gen.close()
            except Exception:
                pass

    _report(1.0, f"第 {chapter_num} 章全自动有声漫剧生产完成！")

    return {
        "status": "ok",
        "novel_id": sb.novel_id,
        "chapter_number": chapter_num,
        "shot_count": len(sb.shots),
        "images_generated": images_generated,
        "reference_guided_shots": reference_guided_shots,
        "qc_retries_total": qc_retries_total,
        "qc_passed_count": qc_passed_count,
        "image_fallback_count": len(image_fallback_shots),
        "image_fallback_shots": image_fallback_shots,
        "synced_stills_filled": synced_stills_filled,
        "audio_drama_ready": audio_drama_ready,
        "video_path": render_res.get("video_path"),
        "srt_path": render_res.get("srt_path"),
        "video_url": f"/api/novels/{sb.novel_id}/chapters/{chapter_num}/storyboard/video",
        "subtitle_url": f"/api/novels/{sb.novel_id}/chapters/{chapter_num}/storyboard/subtitle",
        "duration_sec": render_res.get("duration_sec", 0.0),
        "size_bytes": render_res.get("size_bytes", 0),
        "ai_video_shots": render_res.get("ai_video_shots", 0),
        "ai_video_cached_hits": render_res.get("ai_video_cached_hits", 0),
        "ai_video_generated": render_res.get("ai_video_generated", 0),
        "ai_video_budget_skipped": render_res.get("ai_video_budget_skipped", 0),
        "estimated_ai_video_cost_usd": render_res.get("estimated_ai_video_cost_usd", 0.0),
        "video_backend": render_res.get("video_backend"),
        "warnings": warnings,
    }


__all__ = ["auto_produce_chapter_storyboard"]
