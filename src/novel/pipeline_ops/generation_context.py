"""章节生成上下文初始化与单章装配（Memory / 连续性摘要 / 运行态准备）。

从 ``src/novel/pipeline.py`` 抽出，通过接收 ``pipeline`` 实例并动态解析
``src.novel.pipeline`` 上的可 patch 符号，确保所有测试 mock 路径不变。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from src.novel.services.scale_profile import ScaleProfile
from src.novel.storage.file_manager import FileManager

log = logging.getLogger("novel")


def init_memory(pipeline: Any, novel_id: str) -> None:
    """Initialize NovelMemory for *novel_id* (generate / plan 共用)。"""
    try:
        from src.novel.storage.novel_memory import NovelMemory

        pipeline.memory = NovelMemory(novel_id, pipeline.workspace)
    except Exception as exc:
        log.warning("NovelMemory 初始化失败: %s", exc)
        pipeline.memory = None


def close_memory(pipeline: Any) -> None:
    """Close NovelMemory and clear the handle (idempotent)。"""
    if getattr(pipeline, "memory", None):
        try:
            pipeline.memory.close()
        except Exception:
            pass
        pipeline.memory = None


def init_chapters_text(
    pipeline: Any, state: dict, fm: FileManager, novel_id: str
) -> None:
    """Initialize ``state['chapters_text']`` from state metadata + disk.

    generate / plan 共用。已存在的条目不覆盖，只补缺。
    """
    _ = pipeline  # 保留统一首参约定
    if "chapters_text" not in state:
        state["chapters_text"] = {}
    _chapters_text_init = state["chapters_text"]
    # Populate from state["chapters"] metadata dicts (if they carry full_text)
    for _ch_init in state.get("chapters") or []:
        _ch_n_init = _ch_init.get("chapter_number")
        _ch_t_init = _ch_init.get("full_text", "")
        if _ch_n_init and _ch_t_init and _ch_n_init not in _chapters_text_init:
            _chapters_text_init[_ch_n_init] = _ch_t_init
    # Populate from disk for chapters not yet in memory
    try:
        _existing_on_disk = fm.list_chapters(novel_id)
        for _ch_disk_n in _existing_on_disk:
            if _ch_disk_n not in _chapters_text_init:
                _txt = fm.load_chapter_text(novel_id, _ch_disk_n)
                if _txt:
                    _chapters_text_init[_ch_disk_n] = _txt
    except Exception:
        pass


def init_obligation_tracker(pipeline: Any):
    """Construct an ObligationTracker bound to memory's structured_db when
    available (generate / plan 共用)。失败返回 None。"""
    try:
        from src.novel.services.obligation_tracker import ObligationTracker

        if (
            hasattr(pipeline, "memory")
            and pipeline.memory
            and hasattr(pipeline.memory, "structured_db")
        ):
            return ObligationTracker(pipeline.memory.structured_db)
        return ObligationTracker(db=None)  # in-memory fallback
    except Exception as e:
        log.warning("ObligationTracker init failed: %s", e)
        return None


def build_continuity_brief(
    pipeline: Any,
    state: dict,
    ch_num: int,
    ch_outline: dict | None,
    obligation_tracker: Any,
    *,
    chapters: list | None = None,
    current_volume: int | None = None,
    novel_data: dict | None = None,
) -> dict:
    """BriefAssembler 构造 + generate_brief + format_for_prompt（plan / generate 共用）。

    成功时写入 ``state['continuity_brief']`` 并返回结构化 brief；
    失败抛异常，由调用方决定 fallback（plan 只置空 continuity_brief，
    generate 还需置空 volume_progress）。
    """
    from src.novel.services.brief_assembler import BriefAssembler

    _mem = getattr(pipeline, "memory", None)
    assembler = BriefAssembler(
        db=getattr(_mem, "structured_db", None) if _mem else None,
        obligation_tracker=obligation_tracker,
        knowledge_graph=getattr(_mem, "knowledge_graph", None) if _mem else None,
        ledger=state.get("ledger_store"),
    )
    brief = assembler.generate_brief(
        chapter_number=ch_num,
        chapters=chapters if chapters is not None else (state.get("chapters") or []),
        chapter_brief=(ch_outline or {}).get("chapter_brief", {}),
        story_arcs=state.get("story_arcs", []),
        characters=state.get("characters", []),
        style_bible=state.get("style_bible"),
        current_volume=(
            current_volume
            if current_volume is not None
            else state.get("current_volume")
        ),
        novel_data=novel_data,
    )
    state["continuity_brief"] = assembler.format_for_prompt(brief)
    return brief


def prev_tail_summary(llm: Any, prev_text: str | None) -> str:
    """前章上下文：LLM 摘要而非生原文（C3 真修 + code review H1/M4，2026-04-26）。

    动态解析 ``src.novel.pipeline.summarize_previous_tail``，保证
    ``patch("src.novel.pipeline.summarize_previous_tail")`` 生效。
    """
    if not prev_text:
        return ""
    from src.novel import pipeline as _pipeline_mod

    return _pipeline_mod.summarize_previous_tail(llm, prev_text[-500:])


def prepare_generation_state(
    pipeline: Any,
    project_path: str,
    start_chapter: int,
    end_chapter: int | None,
    silent: bool,
    budget_mode: bool,
    progress_callback: Callable[[float, str], None] | None,
) -> dict:
    """加载校验 + 占位大纲预补全 + 运行环境初始化 + actual_summary 回填。

    Returns:
        ctx dict，供 generate_chapters 主循环 / _assemble_chapter_context /
        _postprocess_generated_chapter 共享（state / outline 等引用身份不变）。
    """
    from src.novel import pipeline as _pipeline_mod

    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()

    # Load checkpoint
    state = pipeline._load_checkpoint(novel_id)
    if state is None:
        raise FileNotFoundError(f"找不到项目检查点: {project_path}")

    # ★ Refresh settings from novel.json (edit_service writes there)
    pipeline._refresh_state_from_novel(state, fm.load_novel(novel_id))

    # Heal any duplicates from in-memory state built outside checkpoint.
    if "chapters" in state and isinstance(state["chapters"], list):
        state["chapters"] = pipeline._dedupe_chapters_list(state["chapters"])

    outline = state.get("outline")
    if not outline:
        raise ValueError("项目大纲不存在，请先运行 create_novel")

    total_chapters = len(outline.get("chapters", []))
    if end_chapter is None:
        end_chapter = total_chapters

    # Phase A3: 规模自适应阈值。须在 _extend_outline 之前写入 state，
    # 让扩卷路径（_build_previous_summary 等）也能读到正确档位。
    # asdict 存入 state 保证 checkpoint JSON 可序列化；
    # ctx 中放运行时对象供主循环/helper 直接使用。
    scale_profile = ScaleProfile.from_project(
        total_chapters=total_chapters,
        target_words=state.get("target_words"),
    )
    state["scale_profile"] = scale_profile.to_state()

    # 超长篇支持：当请求的章节范围超出当前大纲时，自动扩展大纲
    if end_chapter > total_chapters:
        log.info(
            "章节 %d-%d 超出当前大纲范围 (max=%d)，自动扩展大纲...",
            start_chapter,
            end_chapter,
            total_chapters,
        )
        pipeline._extend_outline(novel_id, state, end_chapter, progress_callback)
        # 重新获取 total_chapters
        outline = state.get("outline", {})
        total_chapters = len(outline.get("chapters", []))

    # --- Pre-check: ensure all target chapters have valid outlines ---
    outline_chapters = outline.get("chapters", [])
    outlined_nums = {ch.get("chapter_number") for ch in outline_chapters}
    placeholder_nums = []

    for ch_num in range(start_chapter, end_chapter + 1):
        if ch_num not in outlined_nums:
            placeholder_nums.append(ch_num)
        else:
            # Check if it's a placeholder
            ch = pipeline._get_chapter_outline(outline, ch_num)
            if ch and pipeline._is_placeholder_outline(ch):
                placeholder_nums.append(ch_num)

    if placeholder_nums:
        log.info(
            "发现 %d 个占位符大纲 (章节 %s)，生成前先补全...",
            len(placeholder_nums),
            placeholder_nums[:5],
        )
        filled_count = 0
        for ch_num in placeholder_nums:
            ch = pipeline._get_chapter_outline(outline, ch_num)
            if ch is None:
                # Chapter doesn't exist in outline at all — need to extend
                continue
            if pipeline._is_placeholder_outline(ch):
                try:
                    filled = pipeline._fill_placeholder_outline(state, ch, ch_num)
                    # Update outline in state
                    for i, existing_ch in enumerate(outline.get("chapters", [])):
                        if existing_ch.get("chapter_number") == ch_num:
                            outline["chapters"][i] = filled
                            break
                    filled_count += 1
                    log.info("第%d章大纲已补全: %s", ch_num, filled.get("title", "?"))
                except Exception as exc:
                    log.warning("第%d章大纲补全失败: %s", ch_num, exc)

        if filled_count > 0:
            # Save the updated outline to checkpoint
            state["outline"] = outline
            pipeline._save_checkpoint(novel_id, state)
            log.info("已补全 %d/%d 个占位符大纲", filled_count, len(placeholder_nums))

    # Determine effective silent mode
    effective_silent = silent or state.get("silent_mode", False)
    review_interval = state.get(
        "review_interval", pipeline.config.human_in_loop.review_interval
    )

    # 确保主线信息存在（从 checkpoint 恢复时可能缺失）
    if not state.get("main_storyline"):
        outline_data = state.get("outline", {})
        if isinstance(outline_data, dict):
            state["main_storyline"] = outline_data.get("main_storyline", {})
        else:
            state["main_storyline"] = {}

    # Pass writer mode flags into state
    state["budget_mode"] = budget_mode

    # P1-1: 允许已有项目在续跑时继承最新 NovelConfig / config.yaml 中显式设置的快慢模型分层参数
    if isinstance(state.get("config"), dict) and hasattr(pipeline.config, "llm"):
        llm_state = dict(state["config"].get("llm") or {})
        llm_cfg_dump = pipeline.config.llm.model_dump()
        explicit_fields = getattr(pipeline.config.llm, "model_fields_set", set())
        for k in (
            "fast_model",
            "line_editing",
            "commit_extraction",
            "brief_validation",
            "reasoning_effort",
        ):
            if k in explicit_fields or llm_cfg_dump.get(k) is not None:
                llm_state[k] = llm_cfg_dump.get(k)
        for k in (
            "outline_generation",
            "character_design",
            "scene_writing",
            "quality_review",
            "consistency_check",
            "style_rewrite",
        ):
            if k in explicit_fields and llm_cfg_dump.get(k):
                llm_state[k] = llm_cfg_dump.get(k)
        state["config"] = {**state["config"], "llm": llm_state}

    # Initialize chapters_text from existing chapters in state + disk
    # Must happen BEFORE style bible migration which needs chapter text.
    pipeline._init_chapters_text(state, fm, novel_id)

    # --- Style Bible migration (Intervention D) ---
    # If no style_bible exists yet (legacy project), auto-generate one
    # from the first N existing chapters (N = scale_profile 采样数).
    if not state.get("style_bible"):
        try:
            existing_chapters = state.get("chapters") or []
            style_name = state.get("style_name", "webnovel.shuangwen")
            genre = state.get("genre", "")
            # Ensure chapters have full_text
            _chapters_text = state.get("chapters_text", {})
            chapters_with_text = []
            for ch in existing_chapters:
                ch_copy = dict(ch)
                if not ch_copy.get("full_text"):
                    ch_copy["full_text"] = _chapters_text.get(
                        ch_copy.get("chapter_number", 0), ""
                    )
                if ch_copy.get("full_text") and len(ch_copy["full_text"]) > 100:
                    chapters_with_text.append(ch_copy)

            if chapters_with_text:
                # Use first N chapters for baseline (N = scale-adaptive)
                sample = sorted(
                    chapters_with_text, key=lambda c: c.get("chapter_number", 0)
                )[: scale_profile.style_bible_sample_chapters]
                from src.llm.llm_client import create_llm_client as _create_llm_sb
                from src.novel.services.style_bible_generator import StyleBibleGenerator

                _llm_cfg = _pipeline_mod.get_stage_llm_config(
                    state, "outline_generation"
                )
                _llm_sb = _create_llm_sb(_llm_cfg)
                bible_gen = StyleBibleGenerator(_llm_sb)
                bible = bible_gen.generate_from_existing_chapters(
                    chapters=sample,
                    style_name=style_name,
                    genre=genre,
                )
                state["style_bible"] = bible.model_dump()
                # Persist to novel.json
                novel_data_sb = fm.load_novel(novel_id) or {}
                novel_data_sb["style_bible"] = state["style_bible"]
                fm.save_novel(novel_id, novel_data_sb)
                log.info(
                    "风格圣经已从现有章节迁移生成 (ch%d-%d)",
                    sample[0]["chapter_number"],
                    sample[-1]["chapter_number"],
                )
            else:
                log.info("无现有章节，跳过风格圣经迁移（将在新项目创建时生成）")
        except Exception as exc:
            log.warning("风格圣经迁移生成失败（非阻塞）: %s", exc)

    # --- Initialize ProjectUnitOfWork（唯一存储事务边界 + 唯一 NovelMemory） ---
    from src.novel.agents.runtime import ChapterRuntime
    from src.novel.storage.unit_of_work import ProjectUnitOfWork

    uow = ProjectUnitOfWork(pipeline.workspace, novel_id).open()
    # 仅在兼容老扩展/测试访问 self.memory 时保留引用，主链路全经 ctx["uow"] 访问
    pipeline.memory = uow.memory

    # 共享 UoW 唯一 LedgerStore，避免重复打开底层存储句柄
    try:
        state["ledger_store"] = uow.ledger
        log.info("LedgerStore 已通过 ProjectUnitOfWork 初始化")
    except Exception as exc:
        log.warning("LedgerStore 初始化失败 (非关键): %s", exc)
        state["ledger_store"] = None

    # P1-1: 桥段登记库（BeatRegistry）。从 novel.json 恢复；旧项目无
    # 该字段时视为空登记库。写入 ctx 供 _assemble_chapter_context
    # （负面清单组装）与 _record_chapter_beats（章后登记）共享。
    try:
        from src.novel.services.beat_registry import BeatRegistry

        beat_registry = BeatRegistry.from_novel_data(fm.load_novel(novel_id) or {})
        if len(beat_registry):
            log.info("BeatRegistry 已恢复 (%d 章登记)", len(beat_registry))
    except Exception as exc:
        log.warning("BeatRegistry 初始化失败 (非关键): %s", exc)
        beat_registry = None

    chapter_graph = _pipeline_mod.build_chapter_graph()

    # --- Narrative Control (optional) ---
    obligation_tracker = None
    debt_extractor = None
    brief_validator = None
    try:
        from src.llm.llm_client import create_llm_client
        from src.novel.services.debt_extractor import DebtExtractor
        from src.novel.tools.brief_validator import BriefValidator

        brief_llm_cfg = _pipeline_mod.get_stage_llm_config(state, "brief_validation")
        brief_llm = create_llm_client(brief_llm_cfg)
        commit_llm_cfg = _pipeline_mod.get_stage_llm_config(state, "commit_extraction")
        commit_llm = (
            brief_llm
            if commit_llm_cfg == brief_llm_cfg
            else create_llm_client(commit_llm_cfg)
        )

        # Use memory's structured_db if available
        obligation_tracker = pipeline._init_obligation_tracker()

        debt_extractor = DebtExtractor(commit_llm)
        brief_validator = BriefValidator(brief_llm)
        log.info("Narrative control services initialized")
    except Exception as e:
        log.warning("Narrative control initialization failed (non-critical): %s", e)

    # Auto-backfill actual_summary for chapters that don't have it yet.
    # M2: 与 _persist_chapter_actual_summary helper 合流，统一走类型校验/失败 log。
    # 此路径下 chapter_text 来自磁盘历史章（首次回填），不传 previous_text，
    # helper 永远调 LLM 生成（无现值可复用）。
    try:
        fm_bf = FileManager(pipeline.workspace)
        outline_chapters = outline.get("chapters", [])
        backfill_targets: list[tuple[int, str, str]] = []
        for ch in outline_chapters:
            ch_n = ch.get("chapter_number", 0)
            if ch_n < 1 or ch_n >= start_chapter:
                continue
            if ch.get("actual_summary"):
                continue
            txt = fm_bf.load_chapter_text(novel_id, ch_n)
            if txt and len(txt) > 100:
                backfill_targets.append((ch_n, ch.get("title", f"第{ch_n}章"), txt))

        if backfill_targets:
            log.info("发现 %d 章需要补全 actual_summary", len(backfill_targets))
            for ch_n, title, txt in backfill_targets:
                summary = pipeline._persist_chapter_actual_summary(
                    fm_bf, novel_id, ch_n, txt, title, state=state
                )
                if summary:
                    log.info("第%d章 actual_summary 已补全", ch_n)
    except Exception as exc:
        log.warning("自动补全 actual_summary 失败: %s", exc)

    decision_gate = None
    try:
        from src.novel.services.decision_gate import create_decision_gate

        decision_gate = create_decision_gate(state.get("config"))
    except Exception as exc:
        log.warning("初始化 System One DecisionGate 失败（已忽略）: %s", exc)

    runtime = ChapterRuntime(
        uow=uow,
        enable_line_edit=not budget_mode,
        max_replan=1,
        max_line_edit=1,
        obligation_tracker=obligation_tracker,
        brief_validator=brief_validator,
        debt_extractor=debt_extractor,
        decision_gate=decision_gate,
    )

    return {
        "novel_id": novel_id,
        "fm": fm,
        "uow": uow,
        "runtime": runtime,
        "decision_gate": decision_gate,
        "state": state,
        "outline": outline,
        "total_chapters": total_chapters,
        "start_chapter": start_chapter,
        "end_chapter": end_chapter,
        "effective_silent": effective_silent,
        "review_interval": review_interval,
        "obligation_tracker": obligation_tracker,
        "debt_extractor": debt_extractor,
        "brief_validator": brief_validator,
        "chapter_graph": chapter_graph,
        "chapters_generated": [],
        "scale_profile": scale_profile,
        "beat_registry": beat_registry,
    }


def assemble_chapter_context(
    pipeline: Any,
    ctx: dict,
    ch_num: int,
    progress_callback: Callable[[float, str], None] | None,
) -> dict | None:
    """章节循环内 graph.invoke 之前的上下文装配。

    Returns:
        本章大纲 dict；返回 None 表示本章应跳过（大纲缺失/占位补全失败）。
    """
    from src.novel import pipeline as _pipeline_mod

    novel_id = ctx["novel_id"]
    fm = ctx["fm"]
    state = ctx["state"]
    outline = ctx["outline"]
    total_chapters = ctx["total_chapters"]
    start_chapter = ctx["start_chapter"]
    end_chapter = ctx["end_chapter"]
    obligation_tracker = ctx["obligation_tracker"]
    brief_validator = ctx["brief_validator"]
    debt_extractor = ctx["debt_extractor"]
    scale_profile = ctx.get("scale_profile") or ScaleProfile.short()

    # Report progress
    if progress_callback:
        total_in_batch = end_chapter - start_chapter + 1
        done_in_batch = ch_num - start_chapter
        pct = done_in_batch / total_in_batch
        progress_callback(pct, f"正在生成第{ch_num}/{total_chapters}章...")

    # --- Narrative Control: escalate overdue debts ---
    if obligation_tracker:
        try:
            escalated = obligation_tracker.escalate_debts(ch_num)
            if escalated > 0:
                log.info(
                    "Escalated %d overdue debts for chapter %d", escalated, ch_num
                )
        except Exception:
            pass

    # Set up current chapter in state
    ch_outline = pipeline._get_chapter_outline(outline, ch_num)
    if ch_outline is None:
        log.warning("第%d章大纲不存在，跳过", ch_num)
        return None

    # Detect placeholder outline and fill it via LLM before proceeding
    if pipeline._is_placeholder_outline(ch_outline):
        log.info("第%d章大纲为占位符，自动补全中...", ch_num)
        ch_outline = pipeline._fill_placeholder_outline(state, ch_outline, ch_num)
        # Update outline in state so downstream nodes see the filled version
        for i, ch in enumerate(outline.get("chapters", [])):
            if ch.get("chapter_number") == ch_num:
                outline["chapters"][i] = ch_outline
                break

    # After fill attempt, verify the outline is no longer a placeholder
    if pipeline._is_placeholder_outline(ch_outline):
        log.error(
            "第%d章大纲补全失败且仍为占位符，跳过生成以避免低质量输出",
            ch_num,
        )
        state.setdefault("errors", []).append({
            "agent": "pipeline",
            "message": f"第{ch_num}章大纲为占位符且补全失败，已跳过",
        })
        return None

    # Detect stale outline and regenerate
    if not pipeline._is_placeholder_outline(
        ch_outline
    ) and pipeline._is_stale_outline(ch_outline, ch_num, state):
        log.info("第%d章大纲已陈旧（引用过时上下文），自动重新规划...", ch_num)
        ch_outline = pipeline._fill_placeholder_outline(state, ch_outline, ch_num)
        for i, ch in enumerate(outline.get("chapters", [])):
            if ch.get("chapter_number") == ch_num:
                outline["chapters"][i] = ch_outline
                break

    state["current_chapter"] = ch_num
    state["current_chapter_outline"] = ch_outline
    state["current_chapter_text"] = None
    state["current_chapter_quality"] = None
    state["current_scenes"] = None
    state["current_beat_sheet"] = None
    state["line_edit_count"] = 0
    state["line_edit_feedback"] = []
    state["replan_feedback"] = []
    state["review_route"] = ""
    state["best_draft_snapshot"] = None
    state["committed_extract"] = None

    # 从 UoW 加载上章结构化场记板与近 8 章节拍指纹（事前差异化防重复）
    uow = ctx.get("uow")
    if uow is not None:
        state["previous_handoff"] = uow.get_latest_handoff(ch_num)
        state["recent_beat_signatures"] = uow.get_recent_beat_signatures(
            ch_num, window=min(scale_profile.recent_window, 8)
        )
    else:
        state["previous_handoff"] = None
        state["recent_beat_signatures"] = []

    # --- Narrative Control: pass services to state ---
    state["obligation_tracker"] = obligation_tracker
    state["brief_validator"] = brief_validator
    state["debt_extractor"] = debt_extractor
    # Pass memory info for state_writeback (not the object itself — unpicklable)
    state["novel_id"] = novel_id
    state["workspace"] = pipeline.workspace

    # --- Narrative Control: generate debt summary for Writer ---
    if obligation_tracker:
        try:
            state["debt_summary"] = obligation_tracker.get_summary_for_writer(ch_num)
        except Exception:
            state["debt_summary"] = ""
    else:
        state["debt_summary"] = ""

    # --- P1-1 桥段负面清单：近 N 章硬性禁止 + 全书高频软性警告 ---
    # N/K 走 ScaleProfile；graph.invoke 前写入 state，ChapterPlanner 读取
    # 注入规划 prompt + ChapterBrief，Writer 生成显式禁止指令。
    try:
        beat_registry = ctx.get("beat_registry")
        if beat_registry is not None:
            state["beat_constraints"] = beat_registry.constraints_for_chapter(
                ch_num,
                window=scale_profile.beat_forbid_window,
                overuse_threshold=scale_profile.beat_overuse_threshold,
            )
        else:
            state["beat_constraints"] = {"forbidden_beats": [], "overused_beats": []}
    except Exception as exc:
        log.warning("桥段负面清单组装失败 (非关键): %s", exc)
        state["beat_constraints"] = {"forbidden_beats": [], "overused_beats": []}

    # --- Narrative Control: volume settlement + arc progression ---
    if obligation_tracker:
        try:
            from src.novel.services.volume_settlement import VolumeSettlement

            outline_data = state.get("outline", {})
            _mem = getattr(pipeline, "memory", None)
            vs = VolumeSettlement(
                db=(
                    getattr(_mem, "structured_db", None)
                    if _mem and getattr(_mem, "structured_db", None)
                    else None
                ),
                outline=outline_data if isinstance(outline_data, dict) else {},
            )

            # Advance arc phases
            arc_changes = vs.advance_arc_phases(ch_num)
            if arc_changes:
                log.info(
                    "弧线推进: %s",
                    [
                        f"{a['name']}: {a['old_phase']}→{a['new_phase']}"
                        for a in arc_changes
                    ],
                )

            # Check volume settlement
            settlement = vs.get_settlement_brief(ch_num)
            if settlement.get("is_settlement_zone"):
                # Append settlement prompt to debt_summary
                existing_debt = state.get("debt_summary", "")
                arc_prompt = vs.get_arc_prompt(ch_num)
                state["debt_summary"] = "\n\n".join(
                    filter(
                        None,
                        [existing_debt, settlement["settlement_prompt"], arc_prompt],
                    )
                )
                log.info(
                    "卷末收束模式: %d个必须解决, %d个建议解决",
                    len(settlement.get("must_resolve", [])),
                    len(settlement.get("should_resolve", [])),
                )
            else:
                # Still add arc prompt even outside settlement zone
                arc_prompt = vs.get_arc_prompt(ch_num)
                if arc_prompt:
                    existing_debt = state.get("debt_summary", "")
                    state["debt_summary"] = "\n\n".join(
                        filter(None, [existing_debt, arc_prompt])
                    )
        except Exception as exc:
            log.warning("叙事控制扩展失败: %s", exc)

    # --- Narrative Control: add chapter_brief to state (Task 6.3) ---
    if ch_outline:
        state["current_chapter_brief"] = ch_outline.get("chapter_brief", {})
    else:
        state["current_chapter_brief"] = {}

    # --- Narrative Control: generate continuity brief (BriefAssembler) ---
    try:
        # Ensure chapters have full_text for continuity extraction
        _chapters_for_brief = []
        _chapters_text = state.get("chapters_text", {})
        for _bch in state.get("chapters") or []:
            _bch_copy = dict(_bch)
            if not _bch_copy.get("full_text"):
                _bch_copy["full_text"] = _chapters_text.get(
                    _bch_copy.get("chapter_number", 0), ""
                )
            _chapters_for_brief.append(_bch_copy)

        # Compute current_volume from chapter number and outline
        _current_volume = pipeline._chapter_to_volume(ch_num, outline)
        state["current_volume"] = _current_volume

        # Load novel_data for milestone tracking (Intervention A)
        _novel_data_for_milestones = None
        try:
            _novel_data_for_milestones = fm.load_novel(novel_id)
        except Exception:
            pass
        # Expose to ChapterPlanner via state (Phase 3: replace stub
        # {"characters": state["characters"]} with real novel_data).
        state["novel_data"] = _novel_data_for_milestones or {}

        # --- Auto-generate milestones if current volume has none ---
        if _novel_data_for_milestones and _current_volume:
            try:
                _outline_for_ms = _novel_data_for_milestones.get("outline", {})
                for _vol_ms in _outline_for_ms.get("volumes", []):
                    if _vol_ms.get("volume_number") == _current_volume:
                        if not _vol_ms.get("narrative_milestones"):
                            from src.llm.llm_client import create_llm_client
                            from src.novel.agents.novel_director import (
                                NovelDirector as _ND,
                            )

                            _llm_ms_cfg = _pipeline_mod.get_stage_llm_config(
                                state, "outline_generation"
                            )
                            _llm_ms = create_llm_client(_llm_ms_cfg)
                            _nd_ms = _ND(_llm_ms)
                            _vol_chapters = [
                                c
                                for c in _outline_for_ms.get("chapters", [])
                                if c.get("chapter_number", 0)
                                >= _vol_ms.get("start_chapter", 0)
                                and c.get("chapter_number", 0)
                                <= _vol_ms.get("end_chapter", 999)
                            ]
                            _new_ms = _nd_ms.generate_volume_milestones(
                                volume=_vol_ms,
                                chapter_outlines=_vol_chapters,
                                genre=state.get("genre", ""),
                            )
                            if _new_ms:
                                _vol_ms["narrative_milestones"] = _new_ms
                                fm.save_novel(novel_id, _novel_data_for_milestones)
                                log.info(
                                    "卷%d 首章自动生成 %d 个里程碑",
                                    _current_volume,
                                    len(_new_ms),
                                )
                        break
            except Exception as exc:
                log.warning("首章里程碑自动生成失败 (非关键): %s", exc)

        continuity_brief = pipeline._build_continuity_brief(
            state,
            ch_num,
            ch_outline,
            obligation_tracker,
            chapters=_chapters_for_brief,
            current_volume=_current_volume,
            novel_data=_novel_data_for_milestones,
        )
        # Store structured volume_progress for ChapterPlanner (Intervention A)
        state["volume_progress"] = continuity_brief.get("volume_progress", {})
    except Exception as exc:
        log.warning("连续性摘要生成失败: %s", exc)
        state["continuity_brief"] = ""
        state["volume_progress"] = {}

    # --- Global Director: whole-book directorial guidance ---
    try:
        from src.novel.services.global_director import GlobalDirector

        novel_data_for_dir = fm.load_novel(novel_id) or {}
        director = GlobalDirector(novel_data_for_dir, outline)
        # Build recent_summaries for repetition detection
        recent_summaries = []
        for _och in outline.get("chapters", []):
            _ocn = _och.get("chapter_number", 0)
            if _ocn > 0 and _ocn < ch_num:
                recent_summaries.append({
                    "chapter_number": _ocn,
                    "title": _och.get("title", ""),
                    "actual_summary": _och.get("actual_summary", ""),
                })
        director_brief = director.analyze(
            ch_num, recent_summaries[-scale_profile.recent_window :]
        )
        director_prompt = director.format_for_prompt(director_brief)
        if director_prompt:
            # Append to continuity_brief so Writer sees it
            existing = state.get("continuity_brief", "")
            state["continuity_brief"] = (
                existing + "\n\n" + director_prompt if existing else director_prompt
            )
    except Exception as exc:
        log.warning("全局导演分析失败: %s", exc)

    # --- Character Arc Tracker: per-character growth state ---
    try:
        from src.novel.services.character_arc_tracker import CharacterArcTracker

        arc_tracker = state.get("_arc_tracker")
        if arc_tracker is None:
            arc_tracker = CharacterArcTracker()
            # Restore from outline if persisted
            persisted = (fm.load_novel(novel_id) or {}).get(
                "character_arc_states", {}
            )
            if persisted:
                arc_tracker.from_dict({"states": persisted})
            state["_arc_tracker"] = arc_tracker

        # Share the canonical tracker with LedgerStore so
        # snapshot_for_chapter()/list_character_arcs() see the same
        # arc states. LedgerStore's own lazy default has no restore
        # path and would otherwise stay empty forever (dual-source
        # bug). Idempotent — re-assigns the same instance per chapter.
        _ledger_for_arc = state.get("ledger_store")
        if _ledger_for_arc is not None:
            _ledger_for_arc.character_arc_tracker = arc_tracker

        # Get characters that will appear in this chapter
        involved_names = (
            ch_outline.get("involved_characters", []) if ch_outline else []
        )
        if not involved_names:
            involved_names = [c.get("name", "") for c in state.get("characters", [])]
        arc_prompt = arc_tracker.format_for_prompt(involved_names, ch_num)
        if arc_prompt:
            existing = state.get("continuity_brief", "")
            state["continuity_brief"] = (
                existing + "\n\n" + arc_prompt if existing else arc_prompt
            )
    except Exception as exc:
        log.warning("角色弧线追踪失败: %s", exc)

    # --- Milestone enforcement: inject hard constraint before graph runs ---
    _vp = state.get("volume_progress", {})
    if _vp.get("progress_health") == "critical":
        _overdue_descs = _vp.get("milestones_overdue", [])
        if _overdue_descs:
            _enforce_text = (
                "\n\n## 【强制里程碑约束 — 系统级，不可忽略】\n"
                "以下里程碑已逾期，本章**必须**安排至少一个场景直接推进：\n"
            )
            for _od in _overdue_descs[: scale_profile.milestone_inject_max]:
                _enforce_text += f"  - {_od}\n"
            _enforce_text += (
                "ChapterPlanner 必须将第一个场景设定为推进上述里程碑。\n"
                "Writer 必须在该场景中产出实质性进展，不能仅提及。\n"
            )
            # Inject into both debt_summary (ChapterPlanner reads) and continuity_brief (Writer reads)
            state["debt_summary"] = (state.get("debt_summary", "") or "") + _enforce_text
            state["continuity_brief"] = (
                state.get("continuity_brief", "") or ""
            ) + _enforce_text
            log.warning(
                "里程碑强制约束注入: %d 个逾期里程碑写入 ChapterPlanner+Writer 约束",
                len(_overdue_descs[: scale_profile.milestone_inject_max]),
            )

    return ch_outline
