"""项目级生命周期操作（立项 / 大纲规划 / 续跑 / 导出 / 状态 / 健康度报告）。

从 ``src/novel/pipeline.py`` 抽出，通过接收 ``pipeline`` 实例保持
``NovelPipeline`` 上全部方法签名与 ``unittest.mock.patch`` 路径兼容。
"""

from __future__ import annotations

import logging
import re as _re
import uuid
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("novel")


def extract_clean_title(outline: Any, genre: str, theme: str) -> str:
    """从大纲或主题中提取干净短书名，避免把 200 字 theme 直接塞进 title。"""
    if isinstance(outline, dict):
        raw_title = str(outline.get("title") or outline.get("novel_title") or "").strip()
        if raw_title and len(raw_title) <= 30:
            return raw_title

    theme_str = (theme or "").strip()
    if theme_str:
        # 优先提取《书名》
        m = _re.search(r"《([^》]{1,28})》", theme_str)
        if m:
            return m.group(1).strip()
        # 短 theme 保留原有 "{genre} - {theme}" 格式，兼容既有测试
        if len(theme_str) <= 24:
            return f"{genre} - {theme_str}" if genre else theme_str
        # 长 theme 取首句/冒号前主干并截断至 24 字
        head = _re.split(r"[：:，,。！？!\n]", theme_str, maxsplit=1)[0].strip()
        if head:
            return head[:24]
        return theme_str[:24]

    return f"{genre}小说" if genre else "未命名小说"


def create_novel(
    pipeline: Any,
    genre: str,
    theme: str,
    target_words: int,
    style: str = "",
    template: str = "",
    custom_ideas: str = "",
    author_name: str = "",
    target_audience: str = "",
    progress_callback: Callable[[float, str], None] | None = None,
) -> dict:
    """Create a new novel project.

    1. Initialize workspace (FileManager)
    2. Run init graph (outline + world + characters)
    3. Save initial state to checkpoint

    Returns:
        Project info dict with keys: novel_id, workspace, outline, characters, world_setting
    """
    from src.novel import pipeline as _pipeline_mod

    novel_id = f"novel_{uuid.uuid4().hex[:8]}"
    fm = pipeline._get_file_manager()

    # 统一规范化默认文风：未显式指定时按题材推导，不再留空或锁死爽文
    if not (style or "").strip():
        from src.novel.templates.style_presets import default_style_for_genre

        style = default_style_for_genre(genre)
    else:
        style = style.strip()

    log.info(
        "创建小说项目: %s (题材=%s, 风格=%s, 主题=%s, 目标字数=%d)",
        novel_id,
        genre,
        style,
        theme,
        target_words,
    )

    # Build initial state
    state: dict[str, Any] = {
        "genre": genre,
        "theme": theme,
        "target_words": target_words,
        "style_name": style,
        "template": template,
        "custom_style_reference": custom_ideas if custom_ideas else None,
        "novel_id": novel_id,
        "workspace": pipeline.workspace,
        "config": pipeline.config.model_dump(),
        "current_chapter": 0,
        "total_chapters": 0,
        "review_interval": pipeline.config.human_in_loop.review_interval,
        "silent_mode": pipeline.config.human_in_loop.silent_mode,
        "auto_approve_threshold": pipeline.config.quality.auto_approve_threshold,
        "max_retries": pipeline.config.quality.max_retries,
        "outline": None,
        "world_setting": None,
        "characters": [],
        "main_storyline": {},
        "chapters": [],
        "decisions": [],
        "errors": [],
        "completed_nodes": [],
        "retry_counts": {},
        "should_continue": True,
    }

    # Run init graph nodes one by one with progress callbacks
    from src.novel.agents.graph import _get_node_functions

    nodes = _get_node_functions()

    if progress_callback:
        progress_callback(0.1, "正在生成大纲（可能需要1-2分钟）...")
    # Phase 3-B3：outline 由 ProjectArchitect.propose_main_outline 生成，
    # novel_director_node 已删除。
    try:
        from src.llm.llm_client import create_llm_client as _create_llm_outline
        from src.novel.agents.project_architect import ProjectArchitect as _PA_Outline

        _outline_llm_cfg = _pipeline_mod.get_stage_llm_config(state, "outline_generation")
        _outline_llm = _create_llm_outline(_outline_llm_cfg)
        _outline_architect = _PA_Outline(_outline_llm, config=pipeline.config)

        outline_proposal = _outline_architect.propose_main_outline(
            genre=genre,
            theme=theme,
            target_words=target_words,
            template_name=template,
            style_name=style,
            custom_ideas=custom_ideas,
        )
        state["outline"] = outline_proposal.outline
        state["template"] = outline_proposal.template
        state["style_name"] = outline_proposal.style_name
        state["style_bible"] = outline_proposal.style_bible
        state["total_chapters"] = outline_proposal.total_chapters
        state["current_chapter"] = 0
        state["should_continue"] = True
        state.setdefault("decisions", []).extend(outline_proposal.decisions)
        if outline_proposal.errors:
            state.setdefault("errors", []).extend(outline_proposal.errors)
        state.setdefault("completed_nodes", []).append(
            "project_architect.main_outline"
        )
    except Exception as e:
        log.error("大纲生成失败: %s", e)
        raise RuntimeError(f"大纲生成失败: {e}") from e

    # 校验大纲是否有效
    outline = state.get("outline")
    if not outline or not isinstance(outline, dict) or not outline.get("chapters"):
        errors = state.get("errors", [])
        err_msg = (
            f"大纲生成结果为空。errors={errors}"
            if errors
            else "大纲生成结果为空，请检查 LLM 配置和 API Key"
        )
        log.error(err_msg)
        raise RuntimeError(err_msg)

    # 提取主线信息
    state["main_storyline"] = outline.get("main_storyline", {})

    # Phase 2-γ: 替换 world_builder / character_designer 节点调用为
    # ProjectArchitect propose → accept 链路。pipeline 对外 API 不变。
    from src.llm.llm_client import create_llm_client as _create_llm_pa
    from src.novel.agents.project_architect import ProjectArchitect

    architect_meta = {
        "genre": genre,
        "theme": theme,
        "target_words": target_words,
        "target_length_class": (
            "webnovel" if target_words >= 300_000
            else "novel" if target_words >= 80_000
            else "novella" if target_words >= 30_000
            else "short"
        ),
        "custom_ideas": custom_ideas,
    }
    synopsis_for_arch = (
        (state.get("outline") or {}).get("main_storyline", {}).get("protagonist_goal", "")
        if isinstance(state.get("outline"), dict)
        else ""
    )

    try:
        _arch_llm = _create_llm_pa(
            _pipeline_mod.get_stage_llm_config(state, "character_design")
        )
        architect = ProjectArchitect(_arch_llm, config=pipeline.config)
    except Exception as e:  # pragma: no cover - defensive
        log.warning("ProjectArchitect 初始化失败，退回旧 world/character 节点: %s", e)
        architect = None

    if progress_callback:
        progress_callback(0.4, "正在构建世界观...")
    if architect is not None:
        try:
            world_proposal = architect.propose_world_setting(
                architect_meta, synopsis=synopsis_for_arch
            )
            state["world_setting"] = world_proposal.world.model_dump()
            state.setdefault("decisions", []).append({
                "agent": "ProjectArchitect",
                "step": "propose_world_setting",
                "decision": (
                    f"世界观生成完成: {world_proposal.world.era} - "
                    f"{world_proposal.world.location}"
                ),
                "reason": "Phase 2-γ ProjectArchitect propose → accept",
            })
            state.setdefault("completed_nodes", []).append("project_architect.world")
        except Exception as e:
            log.warning("世界观构建失败，继续: %s", e)
            state.setdefault("errors", []).append(
                {"agent": "ProjectArchitect", "message": f"世界观构建失败: {e}"}
            )
    else:
        try:
            result = nodes["world_builder"](state)
            state = _pipeline_mod._merge_state(state, result)
        except Exception as e:
            log.warning("世界观构建失败，继续: %s", e)

    if progress_callback:
        progress_callback(0.7, "正在设计角色...")
    if architect is not None:
        try:
            chars_proposal = architect.propose_main_characters(
                architect_meta, synopsis=synopsis_for_arch
            )
            state["characters"] = [c.model_dump() for c in chars_proposal.characters]
            state.setdefault("decisions", []).append({
                "agent": "ProjectArchitect",
                "step": "propose_main_characters",
                "decision": f"角色生成完成: {len(chars_proposal.characters)} 个",
                "reason": "Phase 2-γ ProjectArchitect propose → accept",
            })
            state.setdefault("completed_nodes", []).append("project_architect.characters")
        except Exception as e:
            log.warning("角色设计失败，继续: %s", e)
            state.setdefault("errors", []).append(
                {"agent": "ProjectArchitect", "message": f"角色设计失败: {e}"}
            )
    else:
        try:
            result = nodes["character_designer"](state)
            state = _pipeline_mod._merge_state(state, result)
        except Exception as e:
            log.warning("角色设计失败，继续: %s", e)

    # 校验角色
    if not state.get("characters"):
        log.warning("角色列表为空，项目仍可继续但质量可能受影响")

    # Extract protagonist names from characters
    protagonist_names = []
    for c in state.get("characters", []):
        if isinstance(c, dict):
            role = c.get("role", "")
            if "主角" in role or "protagonist" in role.lower():
                protagonist_names.append(c.get("name", ""))
    # If no explicit protagonist found, take first character
    if not protagonist_names and state.get("characters"):
        first = state["characters"][0]
        if isinstance(first, dict):
            protagonist_names.append(first.get("name", ""))

    # --- Story Arc Generation (optional) ---
    # Phase 3: drop the direct NovelDirector coupling — ProjectArchitect
    # is the single entry point for立项/骨架 generation. The architect
    # still defers the actual arc LLM call into NovelDirector internally
    # (legacy shim), but callers no longer know or care.
    try:
        from src.llm.llm_client import create_llm_client as _create_llm

        _llm_config = _pipeline_mod.get_stage_llm_config(state, "outline_generation")
        _llm = _create_llm(_llm_config)
        _arch = ProjectArchitect(_llm, config=pipeline.config)

        outline_data = state.get("outline", {})
        chapters = (
            outline_data.get("chapters", []) if isinstance(outline_data, dict) else []
        )
        if chapters:
            _arcs_proposal = _arch.propose_story_arcs(
                meta={"genre": genre, "outline": outline_data},
                synopsis=(
                    state.get("main_storyline", {}).get("protagonist_goal", "")
                    or theme
                ),
            )
            arcs = list(_arcs_proposal.arcs or [])
            if arcs:
                state.setdefault("story_arcs", []).extend(arcs)
                # Update chapter arc_ids
                for arc in arcs:
                    for ch_num in arc.get("chapters", []):
                        for ch in chapters:
                            if ch.get("chapter_number") == ch_num:
                                ch["arc_id"] = arc.get("arc_id")
                log.info("Generated %d story arcs", len(arcs))
    except Exception as e:
        log.warning("Story arc generation failed (non-critical): %s", e)

    # Generate synopsis from outline
    outline = state.get("outline", {})
    synopsis = outline.get("synopsis", "") if isinstance(outline, dict) else ""
    if not synopsis:
        # Build from theme + first few chapter goals
        chapters_list = (
            outline.get("chapters", []) if isinstance(outline, dict) else []
        )
        ch_goals = [ch.get("goal", "") for ch in chapters_list[:3] if ch.get("goal")]
        synopsis = f"{theme}。" + "；".join(ch_goals) if ch_goals else theme

    # Generate tags from genre + theme
    tags = [genre]
    if target_audience:
        tags.append(target_audience)
    # Extract mood types from outline chapters as tags
    moods: set[str] = set()
    outline_chapters = (
        outline.get("chapters", []) if isinstance(outline, dict) else []
    )
    for ch in outline_chapters:
        m = ch.get("mood")
        if m:
            moods.add(m)
    if moods:
        tags.extend(list(moods)[:3])

    # 提取干净短书名：优先大纲 title → theme 中《...》书名 → 短 theme 沿用旧格式 → 首句截断
    clean_title = pipeline._extract_clean_title(outline, genre, theme)

    # Save novel metadata
    novel_data = {
        "novel_id": novel_id,
        "title": clean_title,
        "genre": genre,
        "theme": theme,
        "target_words": target_words,
        "status": "initialized",
        "current_chapter": 0,
        "outline": state.get("outline"),
        "characters": state.get("characters", []),
        "world_setting": state.get("world_setting"),
        "style_name": state.get("style_name", style),
        "style_bible": state.get("style_bible"),
        "template": state.get("template", template),
        "author_name": author_name,
        "target_audience": target_audience,
        "protagonist_names": protagonist_names,
        "synopsis": synopsis,
        "tags": tags,
    }
    fm.save_novel(novel_id, novel_data)

    # Save checkpoint
    pipeline._save_checkpoint(novel_id, state)

    project_path = str(pipeline._novel_dir(novel_id))
    log.info("项目创建完成: %s", project_path)

    if progress_callback:
        progress_callback(1.0, "项目创建完成!")

    errors = state.get("errors", [])
    return {
        "status": "partial" if errors else "success",
        "novel_id": novel_id,
        "project_path": project_path,
        "workspace": project_path,  # alias for compat
        "outline": state.get("outline"),
        "characters": state.get("characters", []),
        "world_setting": state.get("world_setting"),
        "total_chapters": state.get("total_chapters", 0),
        "errors": errors,
        "author_name": author_name,
        "target_audience": target_audience,
        "protagonist_names": protagonist_names,
        "synopsis": synopsis,
        "tags": tags,
    }


def plan_chapters(
    pipeline: Any,
    project_path: str,
    start_chapter: int | None = None,
    end_chapter: int | None = None,
    progress_callback: Callable[[float, str], None] | None = None,
) -> dict:
    """Generate/revise outlines for a range of chapters WITHOUT writing text.

    For each chapter:
    1. Load or create placeholder outline
    2. Run dynamic_outline revision (considers previous chapters, debts, arcs, character states)
    3. Save revised outline to checkpoint

    Returns dict with planned outlines for review.
    """
    # Phase 2-δ: plan_chapters reuses ChapterPlanner's outline-revision
    # capability through chapter_planner_node (which merges the old
    # dynamic_outline + plot_planner nodes). We only need the node fn here.
    from src.novel.agents.chapter_planner import chapter_planner_node

    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()

    # Load checkpoint
    state = pipeline._load_checkpoint(novel_id)
    if state is None:
        raise FileNotFoundError(f"找不到项目检查点: {project_path}")

    # Refresh settings from novel.json
    pipeline._refresh_state_from_novel(state, fm.load_novel(novel_id))

    outline = state.get("outline")
    if not outline:
        raise ValueError("项目大纲不存在，请先运行 create_novel")

    total_chapters = len(outline.get("chapters", []))

    # Auto-detect start chapter if not specified
    if start_chapter is None:
        completed = fm.list_chapters(novel_id)
        start_chapter = (max(completed) + 1) if completed else 1

    if end_chapter is None:
        end_chapter = start_chapter + 3  # Default: plan 4 chapters

    # Extend outline if needed
    if end_chapter > total_chapters:
        log.info(
            "章节 %d-%d 超出当前大纲范围 (max=%d)，自动扩展大纲...",
            start_chapter,
            end_chapter,
            total_chapters,
        )
        pipeline._extend_outline(novel_id, state, end_chapter, progress_callback)
        outline = state.get("outline", {})
        total_chapters = len(outline.get("chapters", []))

    # Ensure main_storyline exists
    if not state.get("main_storyline"):
        outline_data = state.get("outline", {})
        if isinstance(outline_data, dict):
            state["main_storyline"] = outline_data.get("main_storyline", {})
        else:
            state["main_storyline"] = {}

    # Initialize chapters_text from existing chapters in state + disk
    pipeline._init_chapters_text(state, fm, novel_id)

    # Initialize NovelMemory (for continuity service + obligation tracker)
    pipeline._init_memory(novel_id)

    try:
        # Initialize narrative control services
        obligation_tracker = pipeline._init_obligation_tracker()

        planned_chapters = []
        overdue_debts = 0
        active_arcs = 0

        # Collect debt/arc stats
        if obligation_tracker:
            try:
                stats = obligation_tracker.get_debt_statistics()
                overdue_debts = stats.get("overdue_count", 0)
            except Exception:
                pass
        try:
            story_arcs = state.get("story_arcs", [])
            active_arcs = sum(
                1
                for a in story_arcs
                if a.get("status") in ("active", "in_progress", "planning")
            )
        except Exception:
            pass

        # Track events planned in this batch to prevent repetition
        batch_planned_events = []

        for ch_num in range(start_chapter, end_chapter + 1):
            if progress_callback:
                total_in_batch = end_chapter - start_chapter + 1
                done_in_batch = ch_num - start_chapter
                pct = done_in_batch / total_in_batch
                progress_callback(pct, f"正在规划第{ch_num}章大纲...")

            # Get or create chapter outline entry
            ch_outline = pipeline._get_chapter_outline(outline, ch_num)
            if ch_outline is None:
                log.warning("第%d章大纲条目不存在，跳过", ch_num)
                continue

            # plan_chapters is an explicit user action — always re-plan
            log.info("第%d章大纲重新规划中...", ch_num)
            state["_batch_planned_context"] = batch_planned_events
            ch_outline = pipeline._fill_placeholder_outline(state, ch_outline, ch_num)
            for i, existing_ch in enumerate(outline.get("chapters", [])):
                if existing_ch.get("chapter_number") == ch_num:
                    outline["chapters"][i] = ch_outline
                    break

            # Set up state context for dynamic_outline_node
            state["current_chapter"] = ch_num
            state["current_chapter_outline"] = ch_outline

            # Generate debt summary
            if obligation_tracker:
                try:
                    obligation_tracker.escalate_debts(ch_num)
                    state["debt_summary"] = obligation_tracker.get_summary_for_writer(ch_num)
                except Exception:
                    state["debt_summary"] = ""
            else:
                state["debt_summary"] = ""

            # Generate continuity brief via BriefAssembler
            try:
                pipeline._build_continuity_brief(
                    state, ch_num, ch_outline, obligation_tracker
                )
            except Exception as exc:
                log.warning("连续性摘要生成失败: %s", exc)
                state["continuity_brief"] = ""

            # Provide real novel_data so ChapterPlanner/BriefAssembler can
            # fall back to the persisted roster when the Ledger lacks active chars.
            try:
                state["novel_data"] = fm.load_novel(novel_id) or {}
            except Exception:
                state["novel_data"] = {}

            # Run chapter_planner_node to revise outline (and plan scenes).
            # We only keep the revised outline + reason; scenes generated here
            # are discarded because plan_chapters does not write text.
            revision_reason = ""
            try:
                result = chapter_planner_node(state)
                revised = result.get("current_chapter_outline")
                if revised:
                    ch_outline = revised
                    # Update outline in state
                    for i, existing_ch in enumerate(outline.get("chapters", [])):
                        if existing_ch.get("chapter_number") == ch_num:
                            outline["chapters"][i] = ch_outline
                            break

                # Extract revision reason from decisions
                for d in result.get("decisions", []):
                    if d.get("step") == "propose_chapter_brief":
                        revision_reason = d.get("reason", "")
                        break
            except Exception as exc:
                log.warning("第%d章大纲修订失败: %s", ch_num, exc)

            # Track this chapter's planned events for dedup in next iteration
            batch_planned_events.append(
                f"第{ch_num}章「{ch_outline.get('title', '')}」: {ch_outline.get('goal', '')}"
            )

            # Build planned chapter entry
            planned_entry = {
                "chapter_number": ch_num,
                "title": ch_outline.get("title", f"第{ch_num}章"),
                "goal": ch_outline.get("goal", ""),
                "key_events": ch_outline.get("key_events", []),
                "mood": ch_outline.get("mood", ""),
                "involved_characters": ch_outline.get("involved_characters", []),
                "chapter_brief": ch_outline.get("chapter_brief", {}),
                "revision_reason": revision_reason,
            }
            planned_chapters.append(planned_entry)

        # Save updated outlines to checkpoint and novel.json
        state["outline"] = outline
        pipeline._save_checkpoint(novel_id, state)

        # Also update novel.json
        novel_data = fm.load_novel(novel_id) or {}
        novel_data["outline"] = outline
        fm.save_novel(novel_id, novel_data)

        if progress_callback:
            progress_callback(1.0, f"大纲规划完成，共规划 {len(planned_chapters)} 章")

        return {
            "novel_id": novel_id,
            "planned_chapters": planned_chapters,
            "context": {
                "overdue_debts": overdue_debts,
                "active_arcs": active_arcs,
                "total_planned": len(planned_chapters),
            },
        }
    finally:
        # --- Cleanup: close NovelMemory (mirrors generate_chapters) ---
        pipeline._close_memory()


def resume_novel(pipeline: Any, project_path: str) -> dict:
    """Resume from checkpoint. Loads state and continues generation.

    Returns:
        Generation summary dict.
    """
    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()

    state = pipeline._load_checkpoint(novel_id)
    if state is None:
        raise FileNotFoundError(f"找不到项目检查点: {project_path}")

    outline = state.get("outline")
    if not outline:
        raise ValueError("项目大纲不存在")

    total_chapters = len(outline.get("chapters", []))
    completed_chapters = fm.list_chapters(novel_id)
    if completed_chapters:
        start_chapter = max(completed_chapters) + 1
    else:
        start_chapter = 1

    if start_chapter > total_chapters:
        return {
            "novel_id": novel_id,
            "message": "所有章节已生成完成",
            "chapters_generated": [],
            "total_generated": 0,
        }

    log.info("从第%d章恢复生成（共%d章）", start_chapter, total_chapters)
    return pipeline.generate_chapters(
        project_path, start_chapter=start_chapter, silent=True
    )


def export_novel(
    pipeline: Any, project_path: str, output_path: str | None = None
) -> str:
    """Export all chapters as a single text file.

    Returns:
        Output file path.
    """
    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()
    result = fm.export_novel_txt(novel_id, output_path)
    return str(result)


def get_status(pipeline: Any, project_path: str) -> dict:
    """Get project status (current chapter, total, word count, etc.)."""
    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()
    status = fm.load_status(novel_id)

    # Enrich with checkpoint data
    ckpt = pipeline._load_checkpoint(novel_id)
    if ckpt:
        status["characters_count"] = len(ckpt.get("characters", []))
        status["has_world_setting"] = ckpt.get("world_setting") is not None
        status["errors_count"] = len(ckpt.get("errors", []))
        status["decisions_count"] = len(ckpt.get("decisions", []))

    return status


def get_health_report(pipeline: Any, project_path: str) -> dict:
    """获取项目健康度报告。

    Returns:
        dict with ``metrics`` (HealthMetrics.model_dump()) and
        ``report`` (formatted text string).
    """
    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()

    # Load checkpoint for novel data
    novel_data = pipeline._load_checkpoint(novel_id) or {}
    status_info = fm.load_status(novel_id) or {}
    current_chapter = status_info.get(
        "current_chapter", novel_data.get("current_chapter", 0)
    )

    # Initialise optional dependencies — each may fail independently
    memory = None
    try:
        from src.novel.storage.novel_memory import NovelMemory

        memory = NovelMemory(novel_id, pipeline.workspace)
    except Exception:
        pass

    obligation_tracker = None
    try:
        from src.novel.services.obligation_tracker import ObligationTracker

        db = getattr(memory, "structured_db", None) if memory else None
        if db is not None:
            obligation_tracker = ObligationTracker(db)
    except Exception:
        pass

    milestone_tracker = None
    try:
        from src.novel.services.milestone_tracker import MilestoneTracker

        milestone_tracker = MilestoneTracker(novel_data)
    except Exception:
        pass

    from src.novel.services.health_service import HealthService

    svc = HealthService(
        structured_db=(
            getattr(memory, "structured_db", None) if memory else None
        ),
        knowledge_graph=(
            getattr(memory, "knowledge_graph", None) if memory else None
        ),
        obligation_tracker=obligation_tracker,
        milestone_tracker=milestone_tracker,
    )
    metrics = svc.compute_health_metrics(current_chapter, novel_data)
    report_text = svc.format_report(metrics)

    # Close memory resources if we opened them
    if memory is not None:
        try:
            memory.close()
        except Exception:
            pass

    return {
        "metrics": metrics.model_dump(),
        "report": report_text,
    }
