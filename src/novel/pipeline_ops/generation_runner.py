"""章节生成主循环、审稿分级处置与章后落盘后处理。

从 ``src/novel/pipeline.py`` 抽出，通过接收 ``pipeline`` 实例保持所有
``NovelPipeline.*`` 方法调用与 ``src.novel.pipeline.*`` patch 路径兼容。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable

from src.novel.services.scale_profile import ScaleProfile

log = logging.getLogger("novel")


def generate_chapters(
    pipeline: Any,
    project_path: str,
    start_chapter: int = 1,
    end_chapter: int | None = None,
    silent: bool = False,
    progress_callback: Callable[[float, str], None] | None = None,
    budget_mode: bool = False,
) -> dict:
    """Generate chapters for an existing project.

    1. Load checkpoint
    2. For each chapter: run chapter graph
    3. After each chapter: save checkpoint, save chapter text
    4. Every N chapters: pause for review (unless silent mode)

    Returns:
        Generation summary dict.
    """
    ctx = pipeline._prepare_generation_state(
        project_path,
        start_chapter,
        end_chapter,
        silent,
        budget_mode,
        progress_callback,
    )
    novel_id = ctx["novel_id"]
    fm = ctx["fm"]
    state = ctx["state"]
    total_chapters = ctx["total_chapters"]
    end_chapter = ctx["end_chapter"]
    effective_silent = ctx["effective_silent"]
    review_interval = ctx["review_interval"]
    obligation_tracker = ctx["obligation_tracker"]
    chapter_graph = ctx["chapter_graph"]
    chapters_generated = ctx["chapters_generated"]
    scale_profile = ctx["scale_profile"]
    uow = ctx.get("uow")
    runtime = ctx.get("runtime")
    consecutive_failures = 0
    failed_chapters: list[int] = []
    initial_novel_data = fm.load_novel(novel_id) or {}
    last_valid_chapter = int(
        initial_novel_data.get("current_chapter")
        or state.get("current_chapter")
        or 0
    )

    try:
        for ch_num in range(start_chapter, end_chapter + 1):
            log.info("=== 生成第 %d/%d 章 ===", ch_num, total_chapters)

            ch_outline = pipeline._assemble_chapter_context(
                ctx, ch_num, progress_callback
            )
            if ch_outline is None:
                failed_chapters.append(ch_num)
                continue

            # Run chapter conditional graph (通过 configurable 注入 ChapterRuntime)
            prev_completed_len = len(state.get("completed_nodes") or [])
            try:
                invoke_config = (
                    {"configurable": {"runtime": runtime}}
                    if runtime is not None
                    else None
                )
                if invoke_config is not None:
                    try:
                        graph_result = chapter_graph.invoke(state, config=invoke_config)
                    except TypeError:
                        # 兼容外部单测只接收单参数 state 的 mock graph
                        graph_result = chapter_graph.invoke(state)
                else:
                    graph_result = chapter_graph.invoke(state)
                for key, value in graph_result.items():
                    state[key] = value
            except Exception as exc:
                log.error("第%d章生成失败: %s", ch_num, exc)
                failed_chapters.append(ch_num)
                state["current_chapter"] = last_valid_chapter
                state.setdefault("errors", []).append(
                    {"agent": "pipeline", "message": f"第{ch_num}章生成失败: {exc}"}
                )
                pipeline._save_checkpoint(novel_id, state)
                consecutive_failures += 1
                if consecutive_failures >= scale_profile.max_consecutive_failures:
                    log.error("连续 %d 章生成失败，中止批量生成", consecutive_failures)
                    break
                continue

            # Reset consecutive failure counter on success
            consecutive_failures = 0

            # 若本轮 graph 已在图内执行 review_triage（含写回前 replan/line_edit），
            # 不再重复跑外部 replan；仅当外部单测替换旧 mock 图未执行 review_triage 时兜底。
            new_completed = (state.get("completed_nodes") or [])[prev_completed_len:]
            if "review_triage" not in new_completed:
                try:
                    pipeline._triage_review_and_replan(ctx, ch_num)
                except Exception as exc:
                    log.warning("第%d章审稿分级处置失败 (非关键): %s", ch_num, exc)

            prev_generated_count = len(chapters_generated)
            pipeline._postprocess_generated_chapter(ctx, ch_num, ch_outline)
            if len(chapters_generated) > prev_generated_count:
                last_valid_chapter = max(last_valid_chapter, ch_num)
            else:
                failed_chapters.append(ch_num)

            # Review pause
            if (
                not effective_silent
                and review_interval > 0
                and ch_num % review_interval == 0
                and ch_num < end_chapter
            ):
                log.info("已生成 %d 章，暂停审核（静默模式可跳过）", ch_num)
                # In CLI mode, the caller decides whether to pause
                # For now, just log and continue

        # Mark complete ONLY when actual non-empty written chapters cover total_chapters
        # AND zero chapters failed or produced empty output in this run.
        written_chapter_nums: set[int] = set()
        try:
            for disk_ch in fm.list_chapters(novel_id):
                txt = fm.load_chapter_text(novel_id, disk_ch)
                if txt and txt.strip():
                    written_chapter_nums.add(disk_ch)
        except Exception as exc:
            log.debug("核验已落盘非空章节集合失败: %s", exc)

        if (
            total_chapters > 0
            and end_chapter >= total_chapters
            and not failed_chapters
            and len(written_chapter_nums) >= total_chapters
        ):
            novel_data = fm.load_novel(novel_id) or {}
            novel_data["status"] = "completed"
            fm.save_novel(novel_id, novel_data)

        if progress_callback:
            progress_callback(1.0, f"章节生成完成 ({len(chapters_generated)}章)")

        errors = state.get("errors", [])
        if errors:
            status = "partial"
        elif chapters_generated:
            status = "success"
        else:
            status = "noop"
        result = {
            "status": status,
            "novel_id": novel_id,
            "project_path": str(pipeline._novel_dir(novel_id)),
            "chapters_generated": chapters_generated,
            "chapters_written": chapters_generated,  # alias
            "total_generated": len(chapters_generated),
            "errors": errors,
        }

        # --- Narrative Control: include debt statistics ---
        if obligation_tracker:
            try:
                result["debt_statistics"] = obligation_tracker.get_debt_statistics()
            except Exception:
                pass

        return result
    finally:
        # --- Cleanup: 优先通过 UoW 唯一入口关闭记忆资源（杜绝双实例泄漏） ---
        if uow is not None:
            try:
                uow.close()
            except Exception:
                pass
            pipeline.memory = None
        else:
            pipeline._close_memory()


def triage_review_and_replan(pipeline: Any, ctx: dict, ch_num: int) -> None:
    """graph.invoke 之后、落盘之前的审稿问题分级处置。

    按 ``LEVEL_BY_ISSUE_TYPE``（critique_result.py，集中可配）把
    Reviewer 检出的问题分三级：

    - ``prose``：只记录（作者手动 apply_feedback，维持"零自动重写"）；
    - ``chapter_structure`` + severity=high：回流 ChapterPlanner ——
      问题清单写入 ``state["replan_feedback"]`` 后重跑 chapter graph，
      按新 brief 重写本章；每章最多 1 次 replan（防循环），replan 后
      Reviewer 结果整体替换首轮结果；
    - ``outline``：不修本章，记入卷级待办（state + novel.json 的
      ``outline_level_issues``，供 VolumeDirector.settle_volume 消费）。

    分级统计与处置动作写 decisions（无问题时不产生噪音记录）。
    """
    from src.novel.models.critique_result import triage_issues

    state = ctx["state"]
    quality = state.get("current_chapter_quality") or {}
    issues = quality.get("issues") if isinstance(quality, dict) else None
    if not issues:
        return

    buckets = triage_issues(issues)

    # --- chapter_structure + high → replan 回流（每章 ≤1 次） ---
    replanned = False
    replan_exhausted = False
    replan_counts = state.setdefault("replan_counts", {})
    if not isinstance(replan_counts, dict):
        replan_counts = {}
        state["replan_counts"] = replan_counts
    # checkpoint JSON round-trip 会把 int key 变 str，两种形态都查
    used = replan_counts.get(ch_num, replan_counts.get(str(ch_num), 0))
    if buckets["replan_triggers"]:
        if used < 1:
            replanned = pipeline._replan_chapter(
                ctx, ch_num, buckets["replan_triggers"]
            )
        else:
            replan_exhausted = True
            log.info(
                "第%d章仍有 %d 个 high 级结构问题，但 replan 额度已用完，不再回流",
                ch_num,
                len(buckets["replan_triggers"]),
            )

    # --- outline 级 → 卷级待办（取 replan 后的最终审稿结果） ---
    final_quality = state.get("current_chapter_quality") or {}
    final_issues = (
        final_quality.get("issues") if isinstance(final_quality, dict) else None
    ) or issues
    outline_entries = [e for e in triage_issues(final_issues)["outline"]]
    if outline_entries:
        pipeline._record_outline_issues(ctx, ch_num, outline_entries)

    # --- decisions：分级统计 + 处置动作 ---
    final_buckets = triage_issues(final_issues)
    state.setdefault("decisions", []).append({
        "agent": "pipeline",
        "step": "review_triage",
        "decision": (
            f"第{ch_num}章问题分级: prose={len(final_buckets['prose'])} "
            f"structure={len(final_buckets['chapter_structure'])} "
            f"outline={len(final_buckets['outline'])}"
            + ("，已 replan 重写" if replanned else "")
            + ("，replan 额度已用完" if replan_exhausted else "")
        ),
        "reason": (
            f"replan_triggers={[t['type'] for t in buckets['replan_triggers']]}"
            if buckets["replan_triggers"]
            else "无 high 级结构问题"
        ),
        "data": {
            "prose": len(final_buckets["prose"]),
            "chapter_structure": len(final_buckets["chapter_structure"]),
            "outline": len(final_buckets["outline"]),
            "replan_triggered": replanned,
            "replan_exhausted": replan_exhausted,
            "replan_triggers": [
                {"type": t["type"], "reason": t["reason"][:80]}
                for t in buckets["replan_triggers"]
            ],
            "outline_issues": [
                {"type": e["type"], "reason": e["reason"][:80]}
                for e in outline_entries
            ],
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


def replan_chapter(
    pipeline: Any,
    ctx: dict,
    ch_num: int,
    triggers: list[dict],
) -> bool:
    """带问题清单重跑 chapter graph（ChapterPlanner 重出 brief → 重写本章）。

    replan 次数按章计数（state["replan_counts"]），**尝试即计数**（失败
    也消耗额度），从机制上杜绝循环。失败时回滚到首轮文本/审稿结果，
    保证"replan 不会让结果更差"。兼容 langgraph 缺失时的
    ``_ChapterRunner`` fallback（同样只暴露 ``invoke``）。

    Returns:
        True 表示重跑成功且新文本/新审稿结果已就位。
    """
    _ = pipeline  # 保留统一首参约定
    state = ctx["state"]
    replan_counts = state["replan_counts"]

    state["replan_feedback"] = [
        f"[{t['type']}] {t['reason']}" for t in triggers[:8]
    ]
    replan_counts[ch_num] = (
        int(replan_counts.get(ch_num, replan_counts.get(str(ch_num), 0))) + 1
    )

    prev_text = state.get("current_chapter_text")
    prev_quality = state.get("current_chapter_quality")
    state["current_chapter_text"] = None
    state["current_chapter_quality"] = None
    try:
        log.info(
            "第%d章触发 replan（%d 个 high 级结构问题回流 ChapterPlanner）",
            ch_num,
            len(triggers),
        )
        graph_result = ctx["chapter_graph"].invoke(state)
        for key, value in graph_result.items():
            state[key] = value
        if not state.get("current_chapter_text"):
            raise RuntimeError("replan 后 Writer 未产出文本")
        return True
    except Exception as exc:
        log.warning("第%d章 replan 失败，保留首轮结果: %s", ch_num, exc)
        state["current_chapter_text"] = prev_text
        state["current_chapter_quality"] = prev_quality
        state.setdefault("errors", []).append({
            "agent": "pipeline",
            "message": f"第{ch_num}章 replan 失败: {exc}",
        })
        return False
    finally:
        # 用后清空，防止泄漏到下一章的规划 prompt
        state["replan_feedback"] = []


def record_outline_issues(
    pipeline: Any,
    ctx: dict,
    ch_num: int,
    outline_entries: list[dict],
) -> None:
    """outline 级审稿问题记入卷级待办（state + novel.json）。

    novel.json 的 ``outline_level_issues`` 是
    ``VolumeDirector.settle_volume`` 的读取挂载点；state 侧副本供
    同次运行内观测。非阻塞：持久化失败只记日志。
    """
    state = ctx["state"]
    novel_id = ctx["novel_id"]
    fm = ctx["fm"]
    volume = pipeline._chapter_to_volume(ch_num, state.get("outline") or {})
    entries = [
        {
            "chapter_number": ch_num,
            "volume": volume,
            "type": e["type"],
            "severity": e["severity"],
            "reason": e["reason"][:200],
        }
        for e in outline_entries
    ]
    state.setdefault("outline_level_issues", []).extend(entries)
    try:
        novel_data = fm.load_novel(novel_id) or {}
        novel_data.setdefault("outline_level_issues", []).extend(entries)
        fm.save_novel(novel_id, novel_data)
    except Exception as exc:
        log.warning("outline 级问题持久化失败 (非关键): %s", exc)


def postprocess_generated_chapter(
    pipeline: Any,
    ctx: dict,
    ch_num: int,
    ch_outline: dict | None,
) -> None:
    """graph.invoke 成功后的落盘/追踪/结算（章节保存 → checkpoint）。"""
    from src.novel import pipeline as _pipeline_mod

    novel_id = ctx["novel_id"]
    fm = ctx["fm"]
    state = ctx["state"]
    outline = ctx["outline"]
    chapters_generated = ctx["chapters_generated"]
    scale_profile = ctx.get("scale_profile") or ScaleProfile.short()

    # Save chapter
    chapter_text = state.get("current_chapter_text", "")
    # Guard: reject chapter text that is raw tool-call JSON
    if chapter_text and chapter_text.strip().startswith(
        ('{"thinking"', '{"tool"', '{"draft_preview"')
    ):
        log.error("第%d章文本包含原始工具调用JSON，跳过保存", ch_num)
        chapter_text = ""
    if chapter_text and chapter_text.strip():
        # Get title: prefer revised outline title, fallback to extraction
        revised_outline = state.get("current_chapter_outline", ch_outline)
        _outline_for_title = (
            revised_outline
            if isinstance(revised_outline, dict)
            else ch_outline if isinstance(ch_outline, dict) else None
        )
        ch_title = _outline_for_title.get("title", "") if _outline_for_title else ""
        # Always sanitize outline-provided titles
        ch_title = _pipeline_mod._sanitize_title(ch_title, ch_num) if ch_title else ""
        if not ch_title or ch_title == f"第{ch_num}章":
            ch_title = _pipeline_mod._extract_title_from_text(
                chapter_text, ch_num, _outline_for_title
            )

        # Uniqueness: avoid identical titles across previously
        # generated chapters in this run. If a collision occurs,
        # append a differentiator derived from the chapter number.
        if ch_title and ch_title != f"第{ch_num}章":
            existing_titles = {
                (ch_prev.get("title") or "").strip()
                for ch_prev in (state.get("chapters") or [])
                if ch_prev.get("chapter_number") != ch_num
            }
            if ch_title in existing_titles:
                differentiated = f"{ch_title}·续"
                if differentiated in existing_titles:
                    differentiated = f"{ch_title}·其{ch_num}"
                log.info(
                    "第%d章标题与已有章节重复，已重命名：%s → %s",
                    ch_num,
                    ch_title,
                    differentiated,
                )
                ch_title = differentiated

        # --- Hook evaluation (Phase 2-δ: absorbed into ChapterPlanner) ---
        try:
            from src.novel.agents.chapter_planner import ChapterPlanner

            eval_result = ChapterPlanner.evaluate_hook(chapter_text)
            if eval_result.get("needs_improvement"):
                log.info(
                    "第%d章结尾较弱 (评分%d, 类型%s)",
                    ch_num,
                    eval_result.get("score", 0),
                    eval_result.get("hook_type", "?"),
                )
        except Exception as exc:
            log.warning("钩子评估失败 (非关键): %s", exc)

        # --- Surgical dedup: strip intra-chapter dialogue echo runs ---
        try:
            from src.novel.services.dedup_dialogue import (
                strip_intra_chapter_dialogue_repeats,
                strip_repeated_paragraph_blocks,
            )

            chapter_text = strip_intra_chapter_dialogue_repeats(chapter_text)
            # 段落整块重复（章节收束拼接 bug 导致的"章末复读"）
            chapter_text = strip_repeated_paragraph_blocks(chapter_text)
        except Exception as exc:
            log.warning("章内去重失败 (非关键): %s", exc)

        ch_data = pipeline._build_chapter_record(
            state=state,
            ch_num=ch_num,
            ch_title=ch_title,
            chapter_text=chapter_text,
        )
        uow = ctx.get("uow")
        # UoW 路径不在中途提前落盘，统一在末尾 uow.commit_chapter 单点原子提交；
        # 仅在无 UoW 的旧测试 fallback 路径下直接写章节文件。
        if uow is None:
            fm.save_chapter(novel_id, ch_num, ch_data)

        # Backfill outline for placeholder chapters
        pipeline._backfill_outline_entry(state, ch_num, chapter_text)

        # Validate transition from previous chapter
        if ch_num > 1:
            try:
                prev_text = state.get("chapters_text", {}).get(ch_num - 1, "")
                if not prev_text:
                    from src.novel.storage.file_manager import FileManager

                    _fm_t = FileManager(pipeline.workspace)
                    prev_text = _fm_t.load_chapter_text(novel_id, ch_num - 1) or ""

                if prev_text and chapter_text:
                    prev_ending = prev_text.strip()[-200:]
                    cur_opening = chapter_text.strip()[:200]
                    # Simple heuristic: check if opening references previous ending
                    # Extract key nouns from prev_ending (3+ char Chinese words)
                    import re

                    prev_keywords = set(re.findall(r"[\u4e00-\u9fa5]{3,}", prev_ending))
                    cur_keywords = set(re.findall(r"[\u4e00-\u9fa5]{3,}", cur_opening))
                    common = prev_keywords & cur_keywords
                    if not common and len(prev_keywords) > 3:
                        log.warning(
                            "第%d章衔接警告: 开头与上章结尾无共同关键词 (上章末尾: %s...)",
                            ch_num,
                            prev_ending[:50],
                        )
                        state.setdefault("decisions", []).append({
                            "step": "transition_check",
                            "decision": f"第{ch_num}章可能存在衔接问题",
                            "reason": "开头未引用上章结尾的关键元素",
                        })
            except Exception as exc:
                log.debug("衔接验证失败 (非关键): %s", exc)

        # D4 & P1-1：优先消费 state_writeback 内 ChapterCommitExtractor 单次合并提取的
        # actual_summary / handoff / beat_signature，避免每章重复调 2 次冗余 LLM。
        committed = state.get("committed_extract") or {}
        actual_summary = str(committed.get("actual_summary") or "").strip()
        handoff_dict = (
            committed.get("handoff")
            if isinstance(committed.get("handoff"), dict)
            else None
        )
        if actual_summary:
            # 同步到 state.outline（落盘交由下方 UoW 一次性 commit_chapter）
            for _och in outline.get("chapters") or []:
                if isinstance(_och, dict) and _och.get("chapter_number") == ch_num:
                    _och["actual_summary"] = actual_summary
                    break
        else:
            actual_summary = pipeline._persist_chapter_actual_summary(
                fm, novel_id, ch_num, chapter_text, ch_title, state=state
            )

        # 桥段登记：优先复用单次合并提取出的 beat_signature，缺失时降级 _record_chapter_beats
        beat_registry = ctx.get("beat_registry")
        beat_sig = (
            committed.get("beat_signature")
            if isinstance(committed.get("beat_signature"), dict)
            else None
        )
        beat_registry_data: dict | None = None
        if beat_registry is not None and beat_sig and beat_sig.get("beats"):
            changed = beat_registry.record(
                ch_num, beat_sig["beats"], str(beat_sig.get("scene_type") or "")
            )
            if changed:
                beat_registry_data = beat_registry.to_dict()
                state.setdefault("decisions", []).append({
                    "agent": "BeatRegistry",
                    "step": "record_chapter_beats",
                    "decision": f"第{ch_num}章登记 {len(beat_sig['beats'])} 个桥段标签",
                    "reason": "由单次合并提取写入（零额外 LLM 调用）",
                    "data": {
                        "beats": beat_sig["beats"],
                        "scene_type": beat_sig.get("scene_type", ""),
                    },
                })
        else:
            pipeline._record_chapter_beats(ctx, ch_num, chapter_text)
            if beat_registry is not None:
                beat_registry_data = beat_registry.to_dict()

        # Update character arc tracker from this chapter's events
        arc_states_to_save: dict | None = None
        try:
            arc_tracker = state.get("_arc_tracker")
            if arc_tracker is not None and actual_summary:
                arc_tracker.update_from_chapter(
                    chapter_number=ch_num,
                    actual_summary=actual_summary,
                    characters=state.get("characters", []),
                )
                arc_states_to_save = arc_tracker.to_dict()["states"]
        except Exception as exc:
            log.warning("第%d章角色弧线更新失败: %s", ch_num, exc)

        # Update chapters list in state (replace stale entry or append)
        chapters = state.get("chapters") or []
        replaced = False
        for i, existing_ch in enumerate(chapters):
            if existing_ch.get("chapter_number") == ch_num:
                chapters[i] = ch_data
                replaced = True
                break
        if not replaced:
            chapters.append(ch_data)
        state["chapters"] = chapters

        # Maintain chapters_text for consistency checker
        chapters_text = state.get("chapters_text", {})
        chapters_text[ch_num] = chapter_text
        state["chapters_text"] = chapters_text

        # 统一从 UoW 读取唯一 memory 句柄，避免依赖实例属性 self.memory 造成并发串库
        _active_memory = (
            uow.memory if uow is not None else getattr(pipeline, "memory", None)
        )
        _active_db = (
            uow.structured_db
            if uow is not None
            else (
                getattr(_active_memory, "structured_db", None)
                if _active_memory
                else None
            )
        )
        _active_kg = (
            uow.knowledge_graph
            if uow is not None
            else (
                getattr(_active_memory, "knowledge_graph", None)
                if _active_memory
                else None
            )
        )

        # --- Narrative Control: index chapter for vector consistency check ---
        if _active_memory is not None:
            try:
                from src.novel.models.memory import ChapterSummary
                from src.novel.tools.chapter_digest import create_digest

                digest = create_digest(chapter_text)
                summary_text = digest.get("digest_text", "") or chapter_text[:500]
                if len(summary_text) < 50:
                    summary_text = (
                        chapter_text[:500]
                        if len(chapter_text) >= 50
                        else chapter_text + "。" * (50 - len(chapter_text))
                    )

                key_events = digest.get("key_sentences", [])[:5]
                if not key_events:
                    key_events = [summary_text[:100]]

                summary = ChapterSummary(
                    chapter=ch_num,
                    summary=summary_text,
                    key_events=key_events,
                )
                _active_memory.add_chapter_summary(summary)
            except Exception as exc:
                log.debug("章节向量索引失败: %s", exc)

        # --- Entity extraction (P0: Entity Registry) ---
        try:
            from src.novel.services.entity_service import EntityService

            if _active_db is not None:
                entity_svc = EntityService(_active_db)
                _entity_result = entity_svc.extract_and_register(
                    chapter_text=chapter_text,
                    chapter_number=ch_num,
                    use_llm=False,
                )
                if _entity_result.get("new_count", 0) > 0:
                    log.info(
                        "第%d章实体提取: %d 新实体, %d 更新",
                        ch_num,
                        _entity_result["new_count"],
                        _entity_result["updated_count"],
                    )

                if ch_num % scale_profile.entity_merge_interval == 0:
                    _merged = entity_svc.merge_aliases(dry_run=False)
                    if _merged > 0:
                        log.info("实体别名合并: %d 组", _merged)
        except Exception as exc:
            log.debug("实体提取失败（非阻塞）: %s", exc)

        # --- Foreshadowing graph update (共享唯一 memory.knowledge_graph) ---
        try:
            if _active_kg is not None:
                from src.novel.services.foreshadowing_service import (
                    ForeshadowingService,
                )

                _fs = ForeshadowingService(_active_kg)
                _ch_brief = ch_outline.get("chapter_brief", {}) if ch_outline else {}
                _fs.register_planned_foreshadowings(_ch_brief, ch_num)

                _plants = _ch_brief.get("foreshadowing_plant", [])
                _collects = _ch_brief.get("foreshadowing_collect", [])
                if _plants or _collects:
                    _verify = _fs.verify_foreshadowings_in_text(
                        chapter_text=chapter_text,
                        chapter_number=ch_num,
                        planned_plants=(
                            _plants
                            if isinstance(_plants, list)
                            else [_plants] if _plants else []
                        ),
                        planned_collects=(
                            _collects
                            if isinstance(_collects, list)
                            else [_collects] if _collects else []
                        ),
                    )
                    if _verify.get("plants_missing"):
                        log.warning(
                            "第%d章伏笔埋设缺失: %s", ch_num, _verify["plants_missing"]
                        )
                    if _verify.get("collects_missing"):
                        log.warning(
                            "第%d章伏笔回收缺失: %s",
                            ch_num,
                            _verify["collects_missing"],
                        )
        except Exception as exc:
            log.debug("伏笔图谱更新失败（非阻塞）: %s", exc)

        # --- Milestone Tracking (Intervention A): check completion + overdue ---
        volumes_to_save: list | None = None
        try:
            from src.novel.services.milestone_tracker import MilestoneTracker

            _novel_data_mt = (
                uow.load_novel() if uow is not None else (fm.load_novel(novel_id) or {})
            )
            mt = MilestoneTracker(_novel_data_mt)
            _completed_ms = mt.check_milestone_completion(
                chapter_num=ch_num,
                chapter_text=chapter_text,
                chapter_summary=actual_summary or None,
                decision_gate=ctx.get("decision_gate"),
            )
            if _completed_ms:
                log.info("Completed milestones at ch%d: %s", ch_num, _completed_ms)
            _overdue_ms = mt.mark_overdue_milestones(ch_num)
            if _overdue_ms:
                log.warning("Overdue milestones at ch%d: %s", ch_num, _overdue_ms)

            if _completed_ms or _overdue_ms:
                volumes_to_save = mt.volumes
                outline["volumes"] = mt.volumes

            _cur_vol = mt._get_volume_by_chapter(ch_num)
            if _cur_vol and ch_num == _cur_vol.get("end_chapter"):
                from src.novel.services.volume_settlement import (
                    VolumeSettlement as _VS,
                )

                _vs = _VS(
                    db=_active_db,
                    outline=outline if isinstance(outline, dict) else {},
                )
                _report = _vs.settle_volume_milestones(
                    volume_number=_cur_vol["volume_number"],
                    novel_data=_novel_data_mt,
                )
                if _report:
                    log.info(
                        "Volume %d milestone settlement: %s",
                        _cur_vol["volume_number"],
                        _report,
                    )
                    volumes_to_save = _novel_data_mt.get("outline", {}).get(
                        "volumes", outline.get("volumes", [])
                    )
                    outline["volumes"] = volumes_to_save
        except Exception as exc:
            log.warning("里程碑追踪失败 (非关键): %s", exc)

        # --- 唯一一次原子提交：chapters/ch_XXX.json + novel.json + graph.json ---
        chapter_outline_issues = [
            it
            for it in (state.get("outline_level_issues") or [])
            if isinstance(it, dict) and it.get("chapter_number") == ch_num
        ]
        if uow is not None:
            uow.commit_chapter(
                chapter_number=ch_num,
                chapter_record=ch_data,
                handoff=handoff_dict,
                actual_summary=actual_summary,
                characters=state.get("characters") or None,
                world_setting=state.get("world_setting") or None,
                beat_registry_data=beat_registry_data,
                character_arc_states=arc_states_to_save,
                outline_volumes=volumes_to_save,
                outline_issues=chapter_outline_issues,
                status="generating",
            )
        else:
            novel_persist = fm.load_novel(novel_id) or {}
            novel_persist["current_chapter"] = max(
                int(novel_persist.get("current_chapter") or 0), ch_num
            )
            novel_persist["status"] = "generating"
            if state.get("characters"):
                novel_persist["characters"] = state["characters"]
            if state.get("world_setting"):
                novel_persist["world_setting"] = state["world_setting"]
            if arc_states_to_save is not None:
                novel_persist["character_arc_states"] = arc_states_to_save
            if volumes_to_save is not None:
                novel_persist.setdefault("outline", {})["volumes"] = volumes_to_save
            if handoff_dict is not None:
                novel_persist.setdefault("chapter_handoffs", {})[str(ch_num)] = (
                    handoff_dict
                )
            fm.save_novel(novel_id, novel_persist)

        chapters_generated.append(ch_num)
    else:
        # 无正文产出时绝不推进 current_chapter，记录错误并维持 generating 状态
        log.warning("第%d章未产出有效正文，跳过保存且不推进 current_chapter", ch_num)
        state.setdefault("errors", []).append(
            {"agent": "pipeline", "message": f"第{ch_num}章未产出有效正文，跳过保存"}
        )
        novel_data = fm.load_novel(novel_id) or {}
        prev_cur = int(novel_data.get("current_chapter") or 0)
        state["current_chapter"] = prev_cur
        if novel_data.get("status") != "generating":
            novel_data["status"] = "generating"
            fm.save_novel(novel_id, novel_data)

    # Save checkpoint
    pipeline._save_checkpoint(novel_id, state)


def record_chapter_beats(
    pipeline: Any,
    ctx: dict,
    ch_num: int,
    chapter_text: str,
) -> None:
    """P1-1 桥段登记：抽取本章 beat 标签写入 BeatRegistry 并持久化。

    模式对齐 DebtExtractor 的章后接线（``_extract_and_record_debts``）：
    - 幂等：重写同章在 BeatRegistry.record 内整体替换而非追加；
    - 非阻塞：任何异常只 log warning，不影响主流程；
    - 双写：ctx 中的运行期 BeatRegistry + novel.json 持久化
      （``novel_data["beat_registry"]``），决策记录进 state.decisions。

    登记库为空抽取结果（LLM 与规则降级都无命中）时跳过登记。
    """
    _ = pipeline  # 保留统一首参约定
    from src.novel import pipeline as _pipeline_mod

    state = ctx["state"]
    fm = ctx["fm"]
    novel_id = ctx["novel_id"]
    registry = ctx.get("beat_registry")
    if registry is None:
        return
    try:
        from src.novel.services.beat_registry import extract_beats

        # LLM 可选：不可用时 extract_beats 自动降级规则提取
        llm = None
        try:
            from src.llm.llm_client import create_llm_client

            llm_config = _pipeline_mod.get_stage_llm_config(state, "quality_review")
            llm = create_llm_client(llm_config)
        except Exception:
            log.debug("BeatRegistry: LLM 不可用，使用规则提取")

        extracted = extract_beats(chapter_text, ch_num, llm=llm)
        beats = extracted.get("beats") or []
        scene_type = extracted.get("scene_type") or ""
        if not beats:
            log.debug("第%d章 beat 抽取无命中，跳过登记", ch_num)
            return

        changed = registry.record(ch_num, beats, scene_type)
        if not changed:
            return

        # 持久化到 novel.json（旧 novel.json 无该字段，直接新增）
        try:
            novel_data = fm.load_novel(novel_id) or {}
            novel_data["beat_registry"] = registry.to_dict()
            fm.save_novel(novel_id, novel_data)
        except Exception as exc:
            log.warning("第%d章 beat_registry 持久化失败: %s", ch_num, exc)

        state.setdefault("decisions", []).append({
            "agent": "BeatRegistry",
            "step": "record_chapter_beats",
            "decision": f"第{ch_num}章登记 {len(beats)} 个桥段标签",
            "reason": "P1-1 桥段登记库：为后续章节负面清单提供数据",
            "data": {"beats": beats, "scene_type": scene_type},
        })
        log.info("第%d章登记桥段标签: %s", ch_num, beats)
    except Exception as exc:
        log.warning("第%d章桥段登记失败（非阻塞）: %s", ch_num, exc)
