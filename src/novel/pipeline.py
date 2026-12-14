"""NovelPipeline - 小说创作流水线编排

编排 init graph 和 chapter graph，管理 workspace、checkpoint、文件持久化。
所有方法均为 SYNC。
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src.novel.agents.graph import build_chapter_graph, _merge_state
from src.novel.config import NovelConfig, load_novel_config
from src.novel.llm_utils import get_stage_llm_config
from src.novel.pipeline_ops import chapter_record as _chapter_record_ops
from src.novel.pipeline_ops import checkpoint as _checkpoint_ops
from src.novel.pipeline_ops import outline_ops as _outline_ops
from src.novel.pipeline_ops.titles import (
    _DIALOGUE_OPENERS,
    _extract_title_from_text,
    _is_dialogue_line,
    _is_onomatopoeia,
    _sanitize_title,
    _title_from_outline,
)
from src.novel.services.prev_tail_summarizer import summarize_previous_tail
from src.novel.services.scale_profile import ScaleProfile
from src.novel.storage.file_manager import FileManager

log = logging.getLogger("novel")


# ---------------------------------------------------------------------------
# Helpers — 标题族纯函数已抽出到 src/novel/pipeline_ops/titles.py，
# 并在本模块顶部 re-export（保持 src.novel.pipeline._sanitize_title 等
# import / patch 路径继续有效）。
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 默认工作目录
# ---------------------------------------------------------------------------

_DEFAULT_WORKSPACE = "workspace"


# ---------------------------------------------------------------------------
# NovelPipeline
# ---------------------------------------------------------------------------


class NovelPipeline:
    """小说创作流水线 - 编排 init / chapter 两阶段图执行。"""

    def __init__(
        self,
        config: NovelConfig | None = None,
        workspace: str | None = None,
    ) -> None:
        self.config = config or load_novel_config()
        self.workspace = workspace or _DEFAULT_WORKSPACE
        self.file_manager: FileManager | None = None

    # ------------------------------------------------------------------
    # Lazy init helpers
    # ------------------------------------------------------------------

    def _get_file_manager(self) -> FileManager:
        if self.file_manager is None:
            self.file_manager = FileManager(self.workspace)
        return self.file_manager

    def _build_ledger_store(
        self,
        novel_id: str,
        novel_data: dict | None = None,
        memory: Any | None = None,
    ):
        """Construct a LedgerStore for *novel_id* (generate / polish 共用).

        LedgerStore wraps live handles (SQLite / KnowledgeGraph / Chroma)
        and is NOT JSON-serializable, so ``_save_checkpoint`` always drops
        it — every entry path must rebuild it on demand instead of reading
        it back from checkpoint state.

        Args:
            novel_id: Project id (directory name under ``workspace/novels``).
            novel_data: Optional novel.json dict (milestone queries degrade
                to empty when ``None``).
            memory: Optional existing ``NovelMemory`` to borrow db/kg/vector
                handles from; a fresh one is created when ``None``.

        Returns:
            A ``LedgerStore`` instance (possibly in degraded mode if the
            underlying memory stores are unavailable).
        """
        from src.novel.services.ledger_store import LedgerStore
        from src.novel.storage.novel_memory import NovelMemory

        if memory is None:
            memory = NovelMemory(novel_id, self.workspace)
        if novel_data is None:
            novel_data = self._get_file_manager().load_novel(novel_id) or {}
        return LedgerStore(
            project_path=str(self._novel_dir(novel_id)),
            db=getattr(memory, "structured_db", None),
            kg=getattr(memory, "knowledge_graph", None),
            vector_store=getattr(memory, "vector_store", None),
            novel_data=novel_data,
        )

    def _novel_dir(self, novel_id: str) -> Path:
        return Path(self.workspace) / "novels" / novel_id

    def _checkpoint_path(self, novel_id: str) -> Path:
        return self._novel_dir(novel_id) / "checkpoint.json"

    # ------------------------------------------------------------------
    # Checkpoint
    # ------------------------------------------------------------------

    def _dedupe_chapters_list(self, chapters: list) -> list:
        """Deduplicate ``state['chapters']`` by ``chapter_number``.

        实现已抽出到 ``pipeline_ops.checkpoint._dedupe_chapters_list``；
        本方法为 thin wrapper，保持 ``NovelPipeline._dedupe_chapters_list``
        调用/patch 路径不变。
        """
        return _checkpoint_ops._dedupe_chapters_list(chapters)

    @staticmethod
    def _upsert_rewritten_chapter(
        existing_chapters: list,
        ch_num: int,
        new_text: str,
        new_title: str,
    ) -> list:
        """Upsert a freshly-rewritten chapter into ``state['chapters']``.

        实现见 ``pipeline_ops.checkpoint._upsert_rewritten_chapter``。
        """
        return _checkpoint_ops._upsert_rewritten_chapter(
            existing_chapters, ch_num, new_text, new_title
        )

    def _save_checkpoint(self, novel_id: str, state: dict) -> None:
        """Save pipeline state as checkpoint JSON (atomic write)."""
        _checkpoint_ops.save_checkpoint(self._checkpoint_path(novel_id), state)

    def _load_checkpoint(self, novel_id: str) -> dict | None:
        """Load checkpoint JSON. Returns None if not found."""
        return _checkpoint_ops.load_checkpoint(self._checkpoint_path(novel_id))

    @staticmethod
    def _drop_stale_llm_provider(state: dict) -> None:
        """Strip checkpoint LLM provider whose API key is no longer in env.

        实现见 ``pipeline_ops.checkpoint._drop_stale_llm_provider``
        （原地修改 state）。
        """
        _checkpoint_ops._drop_stale_llm_provider(state)

    # ------------------------------------------------------------------
    # Refresh state from novel.json (canonical source of truth)
    # ------------------------------------------------------------------

    @staticmethod
    def _refresh_state_from_novel(state: dict, novel_data: dict | None) -> dict:
        """Merge authoritative fields from novel.json into runtime state.

        实现见 ``pipeline_ops.checkpoint._refresh_state_from_novel``
        （原地修改 state 并返回同一 dict）。
        """
        return _checkpoint_ops._refresh_state_from_novel(state, novel_data)

    # ------------------------------------------------------------------
    # create_novel
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_clean_title(outline: Any, genre: str, theme: str) -> str:
        """从大纲或主题中提取干净短书名，避免把 200 字 theme 直接塞进 title。"""
        import re as _re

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
        self,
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
        novel_id = f"novel_{uuid.uuid4().hex[:8]}"
        fm = self._get_file_manager()

        # 统一规范化默认文风：未显式指定时按题材推导，不再留空或锁死爽文
        if not (style or "").strip():
            from src.novel.templates.style_presets import default_style_for_genre

            style = default_style_for_genre(genre)
        else:
            style = style.strip()

        log.info("创建小说项目: %s (题材=%s, 风格=%s, 主题=%s, 目标字数=%d)", novel_id, genre, style, theme, target_words)

        # Build initial state
        state: dict[str, Any] = {
            "genre": genre,
            "theme": theme,
            "target_words": target_words,
            "style_name": style,
            "template": template,
            "custom_style_reference": custom_ideas if custom_ideas else None,
            "novel_id": novel_id,
            "workspace": self.workspace,
            "config": self.config.model_dump(),
            "current_chapter": 0,
            "total_chapters": 0,
            "review_interval": self.config.human_in_loop.review_interval,
            "silent_mode": self.config.human_in_loop.silent_mode,
            "auto_approve_threshold": self.config.quality.auto_approve_threshold,
            "max_retries": self.config.quality.max_retries,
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
            from src.novel.agents.project_architect import ProjectArchitect as _PA_Outline
            from src.llm.llm_client import create_llm_client as _create_llm_outline

            _outline_llm_cfg = get_stage_llm_config(state, "outline_generation")
            _outline_llm = _create_llm_outline(_outline_llm_cfg)
            _outline_architect = _PA_Outline(_outline_llm, config=self.config)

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
            err_msg = f"大纲生成结果为空。errors={errors}" if errors else "大纲生成结果为空，请检查 LLM 配置和 API Key"
            log.error(err_msg)
            raise RuntimeError(err_msg)

        # 提取主线信息
        state["main_storyline"] = outline.get("main_storyline", {})

        # Phase 2-γ: 替换 world_builder / character_designer 节点调用为
        # ProjectArchitect propose → accept 链路。pipeline 对外 API 不变。
        from src.novel.agents.project_architect import ProjectArchitect
        from src.llm.llm_client import create_llm_client as _create_llm_pa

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
            if isinstance(state.get("outline"), dict) else ""
        )

        try:
            _arch_llm = _create_llm_pa(get_stage_llm_config(state, "character_design"))
            architect = ProjectArchitect(_arch_llm, config=self.config)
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
                    "decision": f"世界观生成完成: {world_proposal.world.era} - {world_proposal.world.location}",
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
                state = _merge_state(state, result)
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
                state = _merge_state(state, result)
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
            from src.novel.agents.project_architect import ProjectArchitect
            from src.llm.llm_client import create_llm_client as _create_llm

            _llm_config = get_stage_llm_config(state, "outline_generation")
            _llm = _create_llm(_llm_config)
            _arch = ProjectArchitect(_llm, config=self.config)

            outline_data = state.get("outline", {})
            chapters = outline_data.get("chapters", []) if isinstance(outline_data, dict) else []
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
            chapters_list = outline.get("chapters", []) if isinstance(outline, dict) else []
            ch_goals = [ch.get("goal", "") for ch in chapters_list[:3] if ch.get("goal")]
            synopsis = f"{theme}。" + "；".join(ch_goals) if ch_goals else theme

        # Generate tags from genre + theme
        tags = [genre]
        if target_audience:
            tags.append(target_audience)
        # Extract mood types from outline chapters as tags
        moods: set[str] = set()
        outline_chapters = outline.get("chapters", []) if isinstance(outline, dict) else []
        for ch in outline_chapters:
            m = ch.get("mood")
            if m:
                moods.add(m)
        if moods:
            tags.extend(list(moods)[:3])

        # 提取干净短书名：优先大纲 title → theme 中《...》书名 → 短 theme 沿用旧格式 → 首句截断
        clean_title = self._extract_clean_title(outline, genre, theme)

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
        self._save_checkpoint(novel_id, state)

        project_path = str(self._novel_dir(novel_id))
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

    # ------------------------------------------------------------------
    # plan_chapters (outline-only, no text generation)
    # ------------------------------------------------------------------

    def plan_chapters(
        self,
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
        # dynamic_outline + plot_planner nodes).  We only need the node fn here.
        from src.novel.agents.chapter_planner import chapter_planner_node

        novel_id = Path(project_path).name
        fm = self._get_file_manager()

        # Load checkpoint
        state = self._load_checkpoint(novel_id)
        if state is None:
            raise FileNotFoundError(f"找不到项目检查点: {project_path}")

        # Refresh settings from novel.json
        self._refresh_state_from_novel(state, fm.load_novel(novel_id))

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
                start_chapter, end_chapter, total_chapters,
            )
            self._extend_outline(novel_id, state, end_chapter, progress_callback)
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
        # (Phase A2: 与 generate_chapters 共用 _init_chapters_text)
        self._init_chapters_text(state, fm, novel_id)

        # Initialize NovelMemory (for continuity service + obligation tracker)
        self._init_memory(novel_id)

        try:

            # Initialize narrative control services
            obligation_tracker = self._init_obligation_tracker()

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
                    1 for a in story_arcs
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
                ch_outline = self._get_chapter_outline(outline, ch_num)
                if ch_outline is None:
                    log.warning("第%d章大纲条目不存在，跳过", ch_num)
                    continue

                # plan_chapters is an explicit user action — always re-plan
                log.info("第%d章大纲重新规划中...", ch_num)
                state["_batch_planned_context"] = batch_planned_events
                ch_outline = self._fill_placeholder_outline(state, ch_outline, ch_num)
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

                # Generate continuity brief via BriefAssembler (Ledger-first +
                # inherited rule-based sections). Phase 3 swap — the returned
                # assembler is stashed on state so ChapterPlanner can reuse it.
                # (Phase A2: 构造 + generate_brief + format 与 generate_chapters
                #  共用 _build_continuity_brief)
                try:
                    self._build_continuity_brief(state, ch_num, ch_outline, obligation_tracker)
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
            self._save_checkpoint(novel_id, state)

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
            self._close_memory()

    # ------------------------------------------------------------------
    # generate_chapters
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # generate / plan 共享初始化 helper（Phase A2）
    #
    # 所有 helper 保留在本模块、以 NovelPipeline 方法形式存在：运行时解析
    # build_chapter_graph / get_stage_llm_config / load_novel_config 等模块级
    # 名字时仍命中 src.novel.pipeline 命名空间，测试 patch 路径不变。
    # ------------------------------------------------------------------

    def _init_memory(self, novel_id: str) -> None:
        """Initialize NovelMemory for *novel_id* (generate / plan 共用)。"""
        try:
            from src.novel.storage.novel_memory import NovelMemory
            self.memory = NovelMemory(novel_id, self.workspace)
        except Exception as exc:
            log.warning("NovelMemory 初始化失败: %s", exc)
            self.memory = None

    def _close_memory(self) -> None:
        """Close NovelMemory and clear the handle (idempotent)。"""
        if getattr(self, "memory", None):
            try:
                self.memory.close()
            except Exception:
                pass
            self.memory = None

    def _init_chapters_text(self, state: dict, fm: FileManager, novel_id: str) -> None:
        """Initialize ``state['chapters_text']`` from state metadata + disk.

        generate / plan 共用。已存在的条目不覆盖，只补缺。
        """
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

    def _init_obligation_tracker(self):
        """Construct an ObligationTracker bound to memory's structured_db when
        available (generate / plan 共用)。失败返回 None。"""
        try:
            from src.novel.services.obligation_tracker import ObligationTracker
            if hasattr(self, 'memory') and self.memory and hasattr(self.memory, 'structured_db'):
                return ObligationTracker(self.memory.structured_db)
            return ObligationTracker(db=None)  # in-memory fallback
        except Exception as e:
            log.warning("ObligationTracker init failed: %s", e)
            return None

    def _build_continuity_brief(
        self,
        state: dict,
        ch_num: int,
        ch_outline: dict | None,
        obligation_tracker,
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

        _mem = getattr(self, "memory", None)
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
                current_volume if current_volume is not None else state.get("current_volume")
            ),
            novel_data=novel_data,
        )
        state["continuity_brief"] = assembler.format_for_prompt(brief)
        return brief

    @staticmethod
    def _prev_tail_summary(llm, prev_text: str | None) -> str:
        """前章上下文：LLM 摘要而非生原文（C3 真修 + code review H1/M4，2026-04-26）。

        直接喂上章原文（哪怕 500 字）会诱导 Writer 跨章 verbatim 复读（P0 同源
        bug），三条 Writer 通道（polish_chapters / apply_feedback /
        rewrite_affected_chapters）统一走 summarize_previous_tail()：
        上章末 500 字 → ≤200 字结构化摘要 + 15-char verbatim 后校验。
        摘要为空时 context 也为空，绝不 fallback 塞生原文。
        必须取 [-500:] 末尾（truncate_text 从开头切，会喂错输入到 summarizer）。
        summarizer 用调用栈里现成的 llm（polish/rewrite_affected 是
        scene_writing 阶段，apply_feedback 是 quality_review，均与 Writer 同
        client），每章 +1 LLM call ~300 token。
        """
        if not prev_text:
            return ""
        return summarize_previous_tail(llm, prev_text[-500:])

    # ------------------------------------------------------------------
    # generate_chapters
    # ------------------------------------------------------------------

    def generate_chapters(
        self,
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
        ctx = self._prepare_generation_state(
            project_path, start_chapter, end_chapter, silent, budget_mode, progress_callback,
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

        try:
            for ch_num in range(start_chapter, end_chapter + 1):
                log.info("=== 生成第 %d/%d 章 ===", ch_num, total_chapters)

                ch_outline = self._assemble_chapter_context(ctx, ch_num, progress_callback)
                if ch_outline is None:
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
                    state.setdefault("errors", []).append(
                        {"agent": "pipeline", "message": f"第{ch_num}章生成失败: {exc}"}
                    )
                    self._save_checkpoint(novel_id, state)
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
                        self._triage_review_and_replan(ctx, ch_num)
                    except Exception as exc:
                        log.warning("第%d章审稿分级处置失败 (非关键): %s", ch_num, exc)

                self._postprocess_generated_chapter(ctx, ch_num, ch_outline)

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

            # Mark complete if all chapters done
            if end_chapter >= total_chapters:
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
                "project_path": str(self._novel_dir(novel_id)),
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
                self.memory = None
            else:
                self._close_memory()

    def _prepare_generation_state(
        self,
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
        novel_id = Path(project_path).name
        fm = self._get_file_manager()

        # Load checkpoint
        state = self._load_checkpoint(novel_id)
        if state is None:
            raise FileNotFoundError(f"找不到项目检查点: {project_path}")

        # ★ Refresh settings from novel.json (edit_service writes there)
        self._refresh_state_from_novel(state, fm.load_novel(novel_id))

        # Heal any duplicates from in-memory state built outside checkpoint.
        if "chapters" in state and isinstance(state["chapters"], list):
            state["chapters"] = self._dedupe_chapters_list(state["chapters"])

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
                start_chapter, end_chapter, total_chapters,
            )
            self._extend_outline(novel_id, state, end_chapter, progress_callback)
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
                ch = self._get_chapter_outline(outline, ch_num)
                if ch and self._is_placeholder_outline(ch):
                    placeholder_nums.append(ch_num)

        if placeholder_nums:
            log.info(
                "发现 %d 个占位符大纲 (章节 %s)，生成前先补全...",
                len(placeholder_nums),
                placeholder_nums[:5],
            )
            filled_count = 0
            for ch_num in placeholder_nums:
                ch = self._get_chapter_outline(outline, ch_num)
                if ch is None:
                    # Chapter doesn't exist in outline at all — need to extend
                    continue
                if self._is_placeholder_outline(ch):
                    try:
                        filled = self._fill_placeholder_outline(state, ch, ch_num)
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
                self._save_checkpoint(novel_id, state)
                log.info("已补全 %d/%d 个占位符大纲", filled_count, len(placeholder_nums))

        # Determine effective silent mode
        effective_silent = silent or state.get("silent_mode", False)
        review_interval = state.get("review_interval", self.config.human_in_loop.review_interval)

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
        if isinstance(state.get("config"), dict) and hasattr(self.config, "llm"):
            llm_state = dict(state["config"].get("llm") or {})
            llm_cfg_dump = self.config.llm.model_dump()
            explicit_fields = getattr(self.config.llm, "model_fields_set", set())
            for k in ("fast_model", "line_editing", "commit_extraction", "brief_validation", "reasoning_effort"):
                if k in explicit_fields or llm_cfg_dump.get(k) is not None:
                    llm_state[k] = llm_cfg_dump.get(k)
            for k in ("outline_generation", "character_design", "scene_writing", "quality_review", "consistency_check", "style_rewrite"):
                if k in explicit_fields and llm_cfg_dump.get(k):
                    llm_state[k] = llm_cfg_dump[k]
            state["config"] = {**state["config"], "llm": llm_state}

        # Initialize chapters_text from existing chapters in state + disk
        # Must happen BEFORE style bible migration which needs chapter text.
        self._init_chapters_text(state, fm, novel_id)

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
                    )[:scale_profile.style_bible_sample_chapters]
                    from src.novel.services.style_bible_generator import StyleBibleGenerator
                    from src.llm.llm_client import create_llm_client as _create_llm_sb

                    _llm_cfg = get_stage_llm_config(state, "outline_generation")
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
                    log.info("风格圣经已从现有章节迁移生成 (ch%d-%d)",
                             sample[0]["chapter_number"], sample[-1]["chapter_number"])
                else:
                    log.info("无现有章节，跳过风格圣经迁移（将在新项目创建时生成）")
            except Exception as exc:
                log.warning("风格圣经迁移生成失败（非阻塞）: %s", exc)

        # --- Initialize ProjectUnitOfWork（唯一存储事务边界 + 唯一 NovelMemory） ---
        from src.novel.agents.runtime import ChapterRuntime
        from src.novel.storage.unit_of_work import ProjectUnitOfWork

        uow = ProjectUnitOfWork(self.workspace, novel_id).open()
        # 仅在兼容老扩展/测试访问 self.memory 时保留引用，主链路全经 ctx["uow"] 访问
        self.memory = uow.memory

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

        chapter_graph = build_chapter_graph()

        # --- Narrative Control (optional) ---
        obligation_tracker = None
        debt_extractor = None
        brief_validator = None
        try:
            from src.novel.services.debt_extractor import DebtExtractor
            from src.novel.tools.brief_validator import BriefValidator
            from src.llm.llm_client import create_llm_client

            brief_llm_cfg = get_stage_llm_config(state, "brief_validation")
            brief_llm = create_llm_client(brief_llm_cfg)
            commit_llm_cfg = get_stage_llm_config(state, "commit_extraction")
            commit_llm = (
                brief_llm
                if commit_llm_cfg == brief_llm_cfg
                else create_llm_client(commit_llm_cfg)
            )

            # Use memory's structured_db if available
            obligation_tracker = self._init_obligation_tracker()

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
            from src.novel.storage.file_manager import FileManager
            fm_bf = FileManager(self.workspace)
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
                    summary = self._persist_chapter_actual_summary(
                        fm_bf, novel_id, ch_n, txt, title, state=state,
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

    def _assemble_chapter_context(
        self,
        ctx: dict,
        ch_num: int,
        progress_callback: Callable[[float, str], None] | None,
    ) -> dict | None:
        """章节循环内 graph.invoke 之前的上下文装配。

        Returns:
            本章大纲 dict；返回 None 表示本章应跳过（大纲缺失/占位补全失败）。
        """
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
                    log.info("Escalated %d overdue debts for chapter %d", escalated, ch_num)
            except Exception:
                pass

        # Set up current chapter in state
        ch_outline = self._get_chapter_outline(outline, ch_num)
        if ch_outline is None:
            log.warning("第%d章大纲不存在，跳过", ch_num)
            return None

        # Detect placeholder outline and fill it via LLM before proceeding
        if self._is_placeholder_outline(ch_outline):
            log.info("第%d章大纲为占位符，自动补全中...", ch_num)
            ch_outline = self._fill_placeholder_outline(state, ch_outline, ch_num)
            # Update outline in state so downstream nodes see the filled version
            for i, ch in enumerate(outline.get("chapters", [])):
                if ch.get("chapter_number") == ch_num:
                    outline["chapters"][i] = ch_outline
                    break

        # After fill attempt, verify the outline is no longer a placeholder
        if self._is_placeholder_outline(ch_outline):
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
        if not self._is_placeholder_outline(ch_outline) and self._is_stale_outline(ch_outline, ch_num, state):
            log.info("第%d章大纲已陈旧（引用过时上下文），自动重新规划...", ch_num)
            ch_outline = self._fill_placeholder_outline(state, ch_outline, ch_num)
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
        state["workspace"] = self.workspace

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
                vs = VolumeSettlement(
                    db=self.memory.structured_db if getattr(self, "memory", None) and getattr(self.memory, "structured_db", None) else None,
                    outline=outline_data if isinstance(outline_data, dict) else {},
                )

                # Advance arc phases
                arc_changes = vs.advance_arc_phases(ch_num)
                if arc_changes:
                    log.info(
                        "弧线推进: %s",
                        [f"{a['name']}: {a['old_phase']}→{a['new_phase']}" for a in arc_changes],
                    )

                # Check volume settlement
                settlement = vs.get_settlement_brief(ch_num)
                if settlement.get("is_settlement_zone"):
                    # Append settlement prompt to debt_summary
                    existing_debt = state.get("debt_summary", "")
                    arc_prompt = vs.get_arc_prompt(ch_num)
                    state["debt_summary"] = "\n\n".join(
                        filter(None, [existing_debt, settlement["settlement_prompt"], arc_prompt])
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
            for _bch in (state.get("chapters") or []):
                _bch_copy = dict(_bch)
                if not _bch_copy.get("full_text"):
                    _bch_copy["full_text"] = _chapters_text.get(
                        _bch_copy.get("chapter_number", 0), ""
                    )
                _chapters_for_brief.append(_bch_copy)

            # Compute current_volume from chapter number and outline
            _current_volume = self._chapter_to_volume(ch_num, outline)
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
                                from src.novel.agents.novel_director import NovelDirector as _ND
                                _llm_ms_cfg = get_stage_llm_config(state, "outline_generation")
                                from src.llm.llm_client import create_llm_client
                                _llm_ms = create_llm_client(_llm_ms_cfg)
                                _nd_ms = _ND(_llm_ms)
                                _vol_chapters = [
                                    c for c in _outline_for_ms.get("chapters", [])
                                    if c.get("chapter_number", 0) >= _vol_ms.get("start_chapter", 0)
                                    and c.get("chapter_number", 0) <= _vol_ms.get("end_chapter", 999)
                                ]
                                _new_ms = _nd_ms.generate_volume_milestones(
                                    volume=_vol_ms,
                                    chapter_outlines=_vol_chapters,
                                    genre=state.get("genre", ""),
                                )
                                if _new_ms:
                                    _vol_ms["narrative_milestones"] = _new_ms
                                    fm.save_novel(novel_id, _novel_data_for_milestones)
                                    log.info("卷%d 首章自动生成 %d 个里程碑", _current_volume, len(_new_ms))
                            break
                except Exception as exc:
                    log.warning("首章里程碑自动生成失败 (非关键): %s", exc)

            continuity_brief = self._build_continuity_brief(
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
            director_brief = director.analyze(ch_num, recent_summaries[-scale_profile.recent_window:])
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
                persisted = (fm.load_novel(novel_id) or {}).get("character_arc_states", {})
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
            involved_names = ch_outline.get("involved_characters", []) if ch_outline else []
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
                    f"以下里程碑已逾期，本章**必须**安排至少一个场景直接推进：\n"
                )
                for _od in _overdue_descs[:scale_profile.milestone_inject_max]:
                    _enforce_text += f"  - {_od}\n"
                _enforce_text += (
                    "ChapterPlanner 必须将第一个场景设定为推进上述里程碑。\n"
                    "Writer 必须在该场景中产出实质性进展，不能仅提及。\n"
                )
                # Inject into both debt_summary (ChapterPlanner reads) and continuity_brief (Writer reads)
                state["debt_summary"] = (state.get("debt_summary", "") or "") + _enforce_text
                state["continuity_brief"] = (state.get("continuity_brief", "") or "") + _enforce_text
                log.warning(
                    "里程碑强制约束注入: %d 个逾期里程碑写入 ChapterPlanner+Writer 约束",
                    len(_overdue_descs[:scale_profile.milestone_inject_max]),
                )

        return ch_outline

    # ------------------------------------------------------------------
    # P1-2 审稿问题分级处置（Reviewer 问题的后续动作）
    # ------------------------------------------------------------------

    def _triage_review_and_replan(self, ctx: dict, ch_num: int) -> None:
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
                replanned = self._replan_chapter(
                    ctx, ch_num, buckets["replan_triggers"]
                )
            else:
                replan_exhausted = True
                log.info(
                    "第%d章仍有 %d 个 high 级结构问题，但 replan 额度已用完，不再回流",
                    ch_num, len(buckets["replan_triggers"]),
                )

        # --- outline 级 → 卷级待办（取 replan 后的最终审稿结果） ---
        final_quality = state.get("current_chapter_quality") or {}
        final_issues = (
            final_quality.get("issues") if isinstance(final_quality, dict) else None
        ) or issues
        outline_entries = [
            e for e in triage_issues(final_issues)["outline"]
        ]
        if outline_entries:
            self._record_outline_issues(ctx, ch_num, outline_entries)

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

    def _replan_chapter(
        self,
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
        state = ctx["state"]
        replan_counts = state["replan_counts"]

        state["replan_feedback"] = [
            f"[{t['type']}] {t['reason']}" for t in triggers[:8]
        ]
        replan_counts[ch_num] = int(
            replan_counts.get(ch_num, replan_counts.get(str(ch_num), 0))
        ) + 1

        prev_text = state.get("current_chapter_text")
        prev_quality = state.get("current_chapter_quality")
        state["current_chapter_text"] = None
        state["current_chapter_quality"] = None
        try:
            log.info(
                "第%d章触发 replan（%d 个 high 级结构问题回流 ChapterPlanner）",
                ch_num, len(triggers),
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

    def _record_outline_issues(
        self,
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
        volume = self._chapter_to_volume(ch_num, state.get("outline") or {})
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

    def _postprocess_generated_chapter(
        self,
        ctx: dict,
        ch_num: int,
        ch_outline: dict | None,
    ) -> None:
        """graph.invoke 成功后的落盘/追踪/结算（章节保存 → checkpoint）。"""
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
            log.error(
                "第%d章文本包含原始工具调用JSON，跳过保存", ch_num
            )
            chapter_text = ""
        if chapter_text:
            # Get title: prefer revised outline title, fallback to extraction
            revised_outline = state.get("current_chapter_outline", ch_outline)
            _outline_for_title = (
                revised_outline
                if isinstance(revised_outline, dict)
                else ch_outline if isinstance(ch_outline, dict) else None
            )
            ch_title = _outline_for_title.get("title", "") if _outline_for_title else ""
            # Always sanitize outline-provided titles
            ch_title = _sanitize_title(ch_title, ch_num) if ch_title else ""
            if not ch_title or ch_title == f"第{ch_num}章":
                ch_title = _extract_title_from_text(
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
                        ch_num, ch_title, differentiated,
                    )
                    ch_title = differentiated

            # --- Hook evaluation (Phase 2-δ: absorbed into ChapterPlanner) ---
            # Post-hoc rewrite path removed: ChapterPlanner plans the
            # end-hook up-front via ``brief.end_hook`` so the old
            # HookGenerator.generate_hook path is redundant.  We keep
            # a cheap log-only quality signal for observability.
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

            ch_data = self._build_chapter_record(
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
            self._backfill_outline_entry(state, ch_num, chapter_text)

            # Validate transition from previous chapter
            if ch_num > 1:
                try:
                    prev_text = state.get("chapters_text", {}).get(ch_num - 1, "")
                    if not prev_text:
                        from src.novel.storage.file_manager import FileManager
                        _fm_t = FileManager(self.workspace)
                        prev_text = _fm_t.load_chapter_text(novel_id, ch_num - 1) or ""

                    if prev_text and chapter_text:
                        prev_ending = prev_text.strip()[-200:]
                        cur_opening = chapter_text.strip()[:200]
                        # Simple heuristic: check if opening references previous ending
                        # Extract key nouns from prev_ending (3+ char Chinese words)
                        import re
                        prev_keywords = set(re.findall(r'[\u4e00-\u9fa5]{3,}', prev_ending))
                        cur_keywords = set(re.findall(r'[\u4e00-\u9fa5]{3,}', cur_opening))
                        common = prev_keywords & cur_keywords
                        if not common and len(prev_keywords) > 3:
                            log.warning(
                                "第%d章衔接警告: 开头与上章结尾无共同关键词 (上章末尾: %s...)",
                                ch_num, prev_ending[:50]
                            )
                            state.setdefault("decisions", []).append({
                                "step": "transition_check",
                                "decision": f"第{ch_num}章可能存在衔接问题",
                                "reason": f"开头未引用上章结尾的关键元素",
                            })
                except Exception as exc:
                    log.debug("衔接验证失败 (非关键): %s", exc)

            # D4 & P1-1：优先消费 state_writeback 内 ChapterCommitExtractor 单次合并提取的
            # actual_summary / handoff / beat_signature，避免每章重复调 2 次冗余 LLM。
            committed = state.get("committed_extract") or {}
            actual_summary = str(committed.get("actual_summary") or "").strip()
            handoff_dict = committed.get("handoff") if isinstance(committed.get("handoff"), dict) else None
            if actual_summary:
                # 同步到 state.outline（落盘交由下方 UoW 一次性 commit_chapter）
                for _och in (outline.get("chapters") or []):
                    if isinstance(_och, dict) and _och.get("chapter_number") == ch_num:
                        _och["actual_summary"] = actual_summary
                        break
            else:
                actual_summary = self._persist_chapter_actual_summary(
                    fm, novel_id, ch_num, chapter_text, ch_title, state=state
                )

            # 桥段登记：优先复用单次合并提取出的 beat_signature，缺失时降级 _record_chapter_beats
            beat_registry = ctx.get("beat_registry")
            beat_sig = committed.get("beat_signature") if isinstance(committed.get("beat_signature"), dict) else None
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
                        "data": {"beats": beat_sig["beats"], "scene_type": beat_sig.get("scene_type", "")},
                    })
            else:
                self._record_chapter_beats(ctx, ch_num, chapter_text)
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
            _active_memory = uow.memory if uow is not None else getattr(self, "memory", None)
            _active_db = (
                uow.structured_db
                if uow is not None
                else (getattr(_active_memory, "structured_db", None) if _active_memory else None)
            )
            _active_kg = (
                uow.knowledge_graph
                if uow is not None
                else (getattr(_active_memory, "knowledge_graph", None) if _active_memory else None)
            )

            # --- Narrative Control: index chapter for vector consistency check ---
            if _active_memory is not None:
                try:
                    from src.novel.models.memory import ChapterSummary
                    from src.novel.tools.chapter_digest import create_digest

                    digest = create_digest(chapter_text)
                    summary_text = digest.get("digest_text", "") or chapter_text[:500]
                    if len(summary_text) < 50:
                        summary_text = chapter_text[:500] if len(chapter_text) >= 50 else chapter_text + "。" * (50 - len(chapter_text))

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
                        log.info("第%d章实体提取: %d 新实体, %d 更新", ch_num, _entity_result["new_count"], _entity_result["updated_count"])

                    if ch_num % scale_profile.entity_merge_interval == 0:
                        _merged = entity_svc.merge_aliases(dry_run=False)
                        if _merged > 0:
                            log.info("实体别名合并: %d 组", _merged)
            except Exception as exc:
                log.debug("实体提取失败（非阻塞）: %s", exc)

            # --- Foreshadowing graph update (共享唯一 memory.knowledge_graph) ---
            try:
                if _active_kg is not None:
                    from src.novel.services.foreshadowing_service import ForeshadowingService
                    _fs = ForeshadowingService(_active_kg)
                    _ch_brief = ch_outline.get("chapter_brief", {}) if ch_outline else {}
                    _fs.register_planned_foreshadowings(_ch_brief, ch_num)

                    _plants = _ch_brief.get("foreshadowing_plant", [])
                    _collects = _ch_brief.get("foreshadowing_collect", [])
                    if _plants or _collects:
                        _verify = _fs.verify_foreshadowings_in_text(
                            chapter_text=chapter_text,
                            chapter_number=ch_num,
                            planned_plants=_plants if isinstance(_plants, list) else [_plants] if _plants else [],
                            planned_collects=_collects if isinstance(_collects, list) else [_collects] if _collects else [],
                        )
                        if _verify.get("plants_missing"):
                            log.warning("第%d章伏笔埋设缺失: %s", ch_num, _verify["plants_missing"])
                        if _verify.get("collects_missing"):
                            log.warning("第%d章伏笔回收缺失: %s", ch_num, _verify["collects_missing"])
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
                    from src.novel.services.volume_settlement import VolumeSettlement as _VS
                    _vs = _VS(
                        db=_active_db,
                        outline=outline if isinstance(outline, dict) else {},
                    )
                    _report = _vs.settle_volume_milestones(
                        volume_number=_cur_vol["volume_number"],
                        novel_data=_novel_data_mt,
                    )
                    if _report:
                        log.info("Volume %d milestone settlement: %s", _cur_vol["volume_number"], _report)
                        volumes_to_save = _novel_data_mt.get("outline", {}).get("volumes", outline.get("volumes", []))
                        outline["volumes"] = volumes_to_save
            except Exception as exc:
                log.warning("里程碑追踪失败 (非关键): %s", exc)

            # --- 唯一一次原子提交：chapters/ch_XXX.json + novel.json + graph.json ---
            chapter_outline_issues = [
                it for it in (state.get("outline_level_issues") or [])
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
                novel_persist["current_chapter"] = ch_num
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
                    novel_persist.setdefault("chapter_handoffs", {})[str(ch_num)] = handoff_dict
                fm.save_novel(novel_id, novel_persist)

            chapters_generated.append(ch_num)
        else:
            # 无正文产出时仅更新元数据状态
            novel_data = fm.load_novel(novel_id) or {}
            novel_data["current_chapter"] = ch_num
            novel_data["status"] = "generating"
            fm.save_novel(novel_id, novel_data)

        # Save checkpoint
        self._save_checkpoint(novel_id, state)

    def _record_chapter_beats(
        self,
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

                llm_config = get_stage_llm_config(state, "quality_review")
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

    # ------------------------------------------------------------------
    # resume_novel
    # ------------------------------------------------------------------

    def resume_novel(self, project_path: str) -> dict:
        """Resume from checkpoint. Loads state and continues generation.

        Returns:
            Generation summary dict.
        """
        novel_id = Path(project_path).name
        fm = self._get_file_manager()

        state = self._load_checkpoint(novel_id)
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
        return self.generate_chapters(
            project_path, start_chapter=start_chapter, silent=True
        )

    # ------------------------------------------------------------------
    # export_novel
    # ------------------------------------------------------------------

    def export_novel(
        self, project_path: str, output_path: str | None = None
    ) -> str:
        """Export all chapters as a single text file.

        Returns:
            Output file path.
        """
        novel_id = Path(project_path).name
        fm = self._get_file_manager()
        result = fm.export_novel_txt(novel_id, output_path)
        return str(result)

    # ------------------------------------------------------------------
    # get_status
    # ------------------------------------------------------------------

    def get_status(self, project_path: str) -> dict:
        """Get project status (current chapter, total, word count, etc.)."""
        novel_id = Path(project_path).name
        fm = self._get_file_manager()
        status = fm.load_status(novel_id)

        # Enrich with checkpoint data
        ckpt = self._load_checkpoint(novel_id)
        if ckpt:
            status["characters_count"] = len(ckpt.get("characters", []))
            status["has_world_setting"] = ckpt.get("world_setting") is not None
            status["errors_count"] = len(ckpt.get("errors", []))
            status["decisions_count"] = len(ckpt.get("decisions", []))

        return status

    # ------------------------------------------------------------------
    # get_health_report
    # ------------------------------------------------------------------

    def get_health_report(self, project_path: str) -> dict:
        """获取项目健康度报告。

        Returns:
            dict with ``metrics`` (HealthMetrics.model_dump()) and
            ``report`` (formatted text string).
        """
        novel_id = Path(project_path).name
        fm = self._get_file_manager()

        # Load checkpoint for novel data
        novel_data = self._load_checkpoint(novel_id) or {}
        status_info = fm.load_status(novel_id) or {}
        current_chapter = status_info.get(
            "current_chapter", novel_data.get("current_chapter", 0)
        )

        # Initialise optional dependencies — each may fail independently
        memory = None
        try:
            from src.novel.storage.novel_memory import NovelMemory

            memory = NovelMemory(novel_id, self.workspace)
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

    # ------------------------------------------------------------------
    # polish_chapters
    # ------------------------------------------------------------------

    def polish_chapters(
        self,
        project_path: str,
        start_chapter: int = 1,
        end_chapter: int | None = None,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> dict:
        """精修章节：AI 自审自改，提升章节质量。

        与 apply_feedback 的区别：
        - apply_feedback 需要人工输入反馈文本
        - polish_chapters 是 AI 自己当编辑，自动发现问题并修改

        流程：审稿(Reviewer.review) → 精修(Writer.polish_chapter)

        Args:
            project_path: 项目路径
            start_chapter: 起始章节号
            end_chapter: 结束章节号（None=所有章节）
            progress_callback: 进度回调

        Returns:
            dict with polished_chapters, skipped_chapters, errors
        """
        from src.llm.llm_client import create_llm_client
        from src.novel.agents.reviewer import Reviewer
        from src.novel.agents.writer import Writer
        from src.novel.models.character import CharacterProfile
        from src.novel.models.novel import ChapterOutline
        from src.novel.models.world import WorldSetting
        from src.novel.tools.style_analysis_tool import StyleAnalysisTool

        novel_id = Path(project_path).name
        fm = self._get_file_manager()
        style_tool = StyleAnalysisTool()

        # Load checkpoint
        state = self._load_checkpoint(novel_id)
        if state is None:
            raise FileNotFoundError(f"找不到项目检查点: {project_path}")

        outline = state.get("outline")
        if not outline:
            raise ValueError("项目大纲不存在")

        outline_chapters = outline.get("chapters", [])
        total_chapters = len(outline_chapters)
        if end_chapter is None:
            end_chapter = total_chapters

        # Initialize LLM + Writer + Reviewer
        llm_config = get_stage_llm_config(state, "scene_writing")
        llm = create_llm_client(llm_config)
        writer = Writer(llm)
        # 参考 chapter 生成图里的 Reviewer 构造（src/novel/agents/reviewer.py 的
        # build_and_review_node），把 ledger + watchlist 接进来；
        # 没有这两项 Reviewer 会静默退化（ledger consistency / style_overuse 失效）。
        # TODO(polish): 接 StyleProfile 进一步丰富 watchlist 与节拍命中
        #
        # LedgerStore 不可 JSON 序列化，_save_checkpoint 必然丢弃它，
        # 因此 state.get("ledger_store") 在 checkpoint 恢复后恒为 None。
        # 这里与 generate 主流程一致，经 _build_ledger_store 按需重建。
        ledger = None
        polish_memory = None
        try:
            from src.novel.storage.novel_memory import NovelMemory

            polish_memory = NovelMemory(novel_id, self.workspace)
            ledger = self._build_ledger_store(
                novel_id,
                novel_data=fm.load_novel(novel_id) or {},
                memory=polish_memory,
            )
        except Exception as exc:
            log.warning(
                "polish: LedgerStore 重建失败，Reviewer consistency 维度降级: %s",
                exc,
            )
            ledger = None
        quality_cfg = (state.get("config") or {}).get("quality", {}) or {}
        watchlist = quality_cfg.get("ai_flavor_watchlist") or None
        reviewer = Reviewer(llm, ledger=ledger, watchlist=watchlist)

        # 设置主线上下文
        main_storyline = state.get("main_storyline", {})
        if not main_storyline and isinstance(outline, dict):
            main_storyline = outline.get("main_storyline", {})

        # 恢复角色和世界观
        characters: list[CharacterProfile] = []
        for c_data in state.get("characters", []):
            try:
                characters.append(
                    CharacterProfile(**c_data) if isinstance(c_data, dict) else c_data
                )
            except Exception:
                pass

        world_data = state.get("world_setting")
        if world_data:
            try:
                world_setting = (
                    WorldSetting(**world_data)
                    if isinstance(world_data, dict)
                    else world_data
                )
            except Exception:
                world_setting = WorldSetting(era="未知", location="未知")
        else:
            world_setting = WorldSetting(era="未知", location="未知")

        style_name = state.get("style_name", "webnovel.shuangwen")

        # 加载所有章节文本
        chapter_texts: dict[int, str] = {}
        for ch_num in range(1, total_chapters + 1):
            text = fm.load_chapter_text(novel_id, ch_num)
            if text:
                chapter_texts[ch_num] = text

        # 精修结果
        result: dict = {
            "novel_id": novel_id,
            "polished_chapters": [],
            "skipped_chapters": [],
            "errors": [],
        }

        total_in_batch = end_chapter - start_chapter + 1

        for ch_num in range(start_chapter, end_chapter + 1):
            if progress_callback:
                done = ch_num - start_chapter
                pct = done / total_in_batch
                progress_callback(pct, f"正在精修第{ch_num}/{total_chapters}章...")

            chapter_text = chapter_texts.get(ch_num)
            if not chapter_text:
                log.warning("第%d章无文本，跳过精修", ch_num)
                result["skipped_chapters"].append(ch_num)
                continue

            # 获取章节大纲
            ch_outline_data = next(
                (ch for ch in outline_chapters if ch.get("chapter_number") == ch_num),
                None,
            )
            if not ch_outline_data:
                log.warning("第%d章无大纲，跳过精修", ch_num)
                result["skipped_chapters"].append(ch_num)
                continue

            try:
                ch_outline = ChapterOutline(**ch_outline_data)
            except Exception:
                log.warning("第%d章大纲解析失败，跳过", ch_num)
                result["skipped_chapters"].append(ch_num)
                continue

            # 设置主线上下文
            if main_storyline:
                storyline_progress = ch_outline_data.get(
                    "storyline_progress", ""
                ) or ch_outline_data.get("goal", "")
                writer.set_storyline_context(
                    main_storyline=main_storyline,
                    current_chapter=ch_num,
                    total_chapters=total_chapters,
                    storyline_progress=storyline_progress,
                )

            # 前章上下文：信息边界分流（C3 真修 + code review H1，2026-04-26）。
            # - Writer (生成侧, context 入 polish_chapter)：拿摘要（构建
            #   rationale 见 _prev_tail_summary）。
            # - Reviewer (评估侧, previous_tail 入 review)：拿原文末 500 字，
            #   评估"上章末有 typo / 衔接错位 / 跨章伏笔"这类需要原始字面量
            #   的判断。摘要会丢失关键字面信息，不能喂给评估侧。
            prev_text = chapter_texts.get(ch_num - 1, "") if ch_num > 1 else ""
            raw_tail = prev_text[-500:] if prev_text else ""
            context = self._prev_tail_summary(llm, prev_text)

            log.info("=== 精修第 %d/%d 章 ===", ch_num, total_chapters)

            try:
                # Step 0: 改前指标（零成本，纯规则；rule_check 已随 quality_check_tool
                # 一起砍，这里只剩 style 指标）
                before_style = style_tool.analyze(chapter_text)

                # Step 1: 审稿（Reviewer）— 评估侧拿原文，见上方注释
                log.info("第%d章：审稿中...", ch_num)
                critique = reviewer.review(
                    chapter_text=chapter_text,
                    chapter_number=ch_outline.chapter_number,
                    chapter_title=ch_outline.title,
                    chapter_goal=ch_outline.goal,
                    previous_tail=raw_tail,
                )

                log.info(
                    "第%d章审稿意见:\n%s",
                    ch_num,
                    critique.overall_assessment[:200],
                )

                # Step 2: 精修
                # polish_chapters 是用户显式调用的"主动挑刺精修"入口，语义是
                # "只要 Reviewer 挑出任何 issue 就改"。不走 needs_refine（那是
                # refine_loop 更保守的阈值：high>0 or medium>=2）。
                if not critique.issues:
                    log.info("第%d章审稿通过（无 issue），跳过精修", ch_num)
                    result["skipped_chapters"].append(ch_num)
                    continue

                log.info("第%d章：精修中...", ch_num)
                critique_prompt = critique.to_writer_prompt()
                polished_text = writer.polish_chapter(
                    chapter_text=chapter_text,
                    critique=critique_prompt,
                    chapter_outline=ch_outline,
                    characters=characters,
                    world_setting=world_setting,
                    context=context,
                    style_name=style_name,
                )

                # Step 3: 改后指标（零成本，纯规则）
                after_style = style_tool.analyze(polished_text)

                # 审稿意见分类（直接取自 CritiqueResult.issues）
                issues = [
                    {
                        "type": i.type,
                        "severity": i.severity,
                        "quote": i.quote,
                        "reason": i.reason,
                    }
                    for i in critique.issues
                ]

                # 备份原文，保存精修版
                fm.save_chapter_revision(novel_id, ch_num, chapter_text)
                fm.save_chapter_text(novel_id, ch_num, polished_text)

                # 更新内存中的章节文本（后续章节的上下文会用到）
                chapter_texts[ch_num] = polished_text

                # D4: 精修后内容已变，重新生成 actual_summary 同步到 outline
                # H2: 传 previous_text=原 chapter_text；polish 实际未改字节时跳过 LLM
                _ch_title = ""
                for _co in outline_chapters:
                    if isinstance(_co, dict) and _co.get("chapter_number") == ch_num:
                        _ch_title = _co.get("title", "") or f"第{ch_num}章"
                        break
                self._persist_chapter_actual_summary(
                    fm, novel_id, ch_num, polished_text,
                    _ch_title or f"第{ch_num}章", state=state,
                    previous_text=chapter_text,
                )

                result["polished_chapters"].append({
                    "chapter_number": ch_num,
                    "original_chars": len(chapter_text),
                    "polished_chars": len(polished_text),
                    "critique_summary": critique.overall_assessment[:200],
                    "critique_full": critique_prompt,
                    "issues": issues,
                    "before_style": before_style.model_dump(),
                    "after_style": after_style.model_dump(),
                })

                log.info(
                    "第%d章精修完成: %d → %d 字",
                    ch_num,
                    len(chapter_text),
                    len(polished_text),
                )

            except Exception as exc:
                log.error("第%d章精修失败: %s", ch_num, exc)
                result["errors"].append({
                    "chapter": ch_num,
                    "error": str(exc),
                })

        # 更新小说状态
        novel_data = fm.load_novel(novel_id) or {}
        novel_data["status"] = "polished"
        fm.save_novel(novel_id, novel_data)

        # Close the NovelMemory opened for LedgerStore rebuild (if any)
        if polish_memory is not None:
            try:
                polish_memory.close()
            except Exception:
                pass

        if progress_callback:
            progress_callback(1.0, "精修完成!")

        return result

    # ------------------------------------------------------------------
    # apply_feedback
    # ------------------------------------------------------------------

    def apply_feedback(
        self,
        project_path: str,
        feedback_text: str,
        chapter_number: int | None = None,
        max_propagation: int = 10,
        dry_run: bool = False,
        progress_callback: Callable[[float, str], None] | None = None,
        rewrite_instructions: dict | None = None,
    ) -> dict:
        """应用读者反馈，重写受影响章节。

        Args:
            project_path: 项目路径
            feedback_text: 反馈文本
            chapter_number: 针对的章节号（None=全局）
            max_propagation: 最大传播章节数
            dry_run: 仅分析不重写

        Returns:
            dict with analysis, rewritten_chapters, etc.
        """
        from src.llm.llm_client import create_llm_client
        from src.novel.agents.feedback_analyzer import FeedbackAnalyzer
        from src.novel.agents.writer import Writer
        from src.novel.models.character import CharacterProfile
        from src.novel.models.novel import ChapterOutline
        from src.novel.models.world import WorldSetting
        from src.novel.utils import truncate_text

        # Load state
        novel_id = Path(project_path).name
        fm = self._get_file_manager()
        state = self._load_checkpoint(novel_id)
        if state is None:
            raise FileNotFoundError(f"找不到项目检查点: {project_path}")

        # ★ Refresh settings from novel.json (edit_service writes there)
        self._refresh_state_from_novel(state, fm.load_novel(novel_id))

        # Initialize LLM (quality_review for analysis, scene_writing for rewrite)
        llm_config = get_stage_llm_config(state, "quality_review")
        llm = create_llm_client(llm_config)

        # Analyze feedback (or use pre-computed instructions)
        outline_chapters = state.get("outline", {}).get("chapters", [])
        characters = state.get("characters", [])

        if rewrite_instructions:
            # Skip LLM analysis — use user-approved instructions directly
            log.info("使用预设重写指令，跳过 LLM 分析")
            # Parse chapter numbers from instruction keys
            target_chs = sorted(int(k) for k in rewrite_instructions.keys() if str(k).isdigit())
            analysis = {
                "feedback_type": "user_approved",
                "severity": "medium",
                "target_chapters": target_chs,
                "propagation_chapters": [],
                "rewrite_instructions": rewrite_instructions,
                "summary": feedback_text,
            }
        else:
            if progress_callback:
                progress_callback(0.1, "正在分析反馈...")
            analyzer = FeedbackAnalyzer(llm)
            analysis = analyzer.analyze(
                feedback_text=feedback_text,
                chapter_number=chapter_number,
                outline_chapters=outline_chapters,
                characters=characters,
                max_propagation=max_propagation,
            )

        log.info(
            "反馈分析完成: 类型=%s, 严重度=%s, 直接修改%d章, 传播%d章",
            analysis.get("feedback_type"),
            analysis.get("severity"),
            len(analysis.get("target_chapters", [])),
            len(analysis.get("propagation_chapters", [])),
        )

        result: dict = {
            "analysis": analysis,
            "rewritten_chapters": [],
            "dry_run": dry_run,
        }

        if dry_run:
            if progress_callback:
                progress_callback(1.0, "分析完成!")
            return result

        # Prepare writer (with scene_writing model)
        writer_llm_config = get_stage_llm_config(state, "scene_writing")
        writer_llm = create_llm_client(writer_llm_config)
        writer = Writer(writer_llm)

        # Restore models
        char_profiles: list[CharacterProfile] = []
        for c in characters:
            try:
                char_profiles.append(
                    CharacterProfile(**c) if isinstance(c, dict) else c
                )
            except Exception:
                pass

        world_data = state.get("world_setting")
        if world_data:
            try:
                world_setting = (
                    WorldSetting(**world_data)
                    if isinstance(world_data, dict)
                    else world_data
                )
            except Exception:
                world_setting = WorldSetting(era="未知", location="未知")
        else:
            world_setting = WorldSetting(era="未知", location="未知")

        style_name = state.get("style_name", "webnovel.shuangwen")

        # Build chapter map for context
        chapters_done = state.get("chapters") or []
        chapter_texts: dict[int, str] = {}
        for ch_data in chapters_done:
            ch_num = ch_data.get("chapter_number")
            ch_text = ch_data.get("full_text", "")
            if ch_num and ch_text:
                chapter_texts[ch_num] = ch_text
        # Also load from files
        for ch_num in range(1, len(outline_chapters) + 1):
            if ch_num not in chapter_texts:
                text = fm.load_chapter_text(novel_id, ch_num)
                if text:
                    chapter_texts[ch_num] = text

        # --- Diagnosis chain: locate evidence + plan precise fix ---
        diagnosis = analysis.get("diagnosis")
        if diagnosis and analysis.get("target_chapters"):
            if progress_callback:
                progress_callback(0.2, "正在正文中定位问题...")
            # Collect texts for target + propagation chapters
            affected_chs = set(
                analysis.get("target_chapters", [])
                + analysis.get("propagation_chapters", [])
            )
            texts_subset = {
                ch: chapter_texts[ch]
                for ch in affected_chs
                if ch in chapter_texts
            }
            evidence = analyzer.locate_evidence(
                diagnosis=diagnosis,
                chapter_texts=texts_subset,
                chapter_number=chapter_number,
            )

            if evidence:
                if progress_callback:
                    progress_callback(0.25, "基于证据生成精准修改方案...")
                enhanced = analyzer.plan_fix(
                    diagnosis=diagnosis,
                    evidence=evidence,
                    outline_chapters=outline_chapters,
                )
                # Merge enhanced instructions into analysis
                if enhanced.get("rewrite_instructions"):
                    analysis["rewrite_instructions"] = enhanced[
                        "rewrite_instructions"
                    ]
                if enhanced.get("target_chapters"):
                    analysis["target_chapters"] = enhanced["target_chapters"]
                if enhanced.get("propagation_chapters"):
                    analysis["propagation_chapters"] = enhanced[
                        "propagation_chapters"
                    ]
                analysis["evidence"] = evidence
                log.info(
                    "诊断链完成: 找到%d条证据，已增强修改指令",
                    len(evidence),
                )
            else:
                log.info("诊断链: 未在正文中找到确切证据，使用原始分析结果")

        # Rewrite chapters in order
        target_set = set(analysis.get("target_chapters", []))
        rewrite_queue = sorted(
            set(
                analysis.get("target_chapters", [])
                + analysis.get("propagation_chapters", [])
            )
        )

        # Filter out published chapters — they must not be auto-rewritten
        _novel_data = fm.load_novel(novel_id) or {}
        published_chapters = set(_novel_data.get("published_chapters", []))
        skipped_published = [ch for ch in rewrite_queue if ch in published_chapters]
        if skipped_published:
            log.warning(
                "跳过已发布章节的重写: %s（如需修改请先取消发布）",
                skipped_published,
            )
            result.setdefault("skipped_published", skipped_published)
            rewrite_queue = [ch for ch in rewrite_queue if ch not in published_chapters]

        rewrite_instructions = analysis.get("rewrite_instructions", {})

        for rw_idx, ch_num in enumerate(rewrite_queue):
            if progress_callback:
                pct = 0.3 + 0.7 * (rw_idx / max(len(rewrite_queue), 1))
                progress_callback(pct, f"正在重写第{ch_num}章...")
            original_text = chapter_texts.get(ch_num)
            if not original_text:
                log.warning("第%d章无原文，跳过重写", ch_num)
                continue

            # Save revision backup
            fm.save_chapter_revision(novel_id, ch_num, original_text)

            # Get outline for this chapter
            ch_outline_data = next(
                (
                    ch
                    for ch in outline_chapters
                    if ch.get("chapter_number") == ch_num
                ),
                None,
            )
            if not ch_outline_data:
                log.warning("第%d章无大纲，跳过重写", ch_num)
                continue

            try:
                ch_outline = ChapterOutline(**ch_outline_data)
            except Exception:
                log.warning("第%d章大纲解析失败，跳过", ch_num)
                continue

            # 前章上下文：摘要而非生原文（rationale 见 _prev_tail_summary）。
            prev_text = chapter_texts.get(ch_num - 1, "") if ch_num > 1 else ""
            context = self._prev_tail_summary(llm, prev_text)

            # Get instruction
            instruction = rewrite_instructions.get(
                str(ch_num), rewrite_instructions.get(ch_num, feedback_text)
            )
            is_propagation = ch_num not in target_set

            log.info(
                "重写第%d章 (%s)...",
                ch_num,
                "传播调整" if is_propagation else "直接修改",
            )

            try:
                new_text = writer.rewrite_chapter(
                    original_text=original_text,
                    rewrite_instruction=instruction,
                    chapter_outline=ch_outline,
                    characters=char_profiles,
                    world_setting=world_setting,
                    context=context,
                    style_name=style_name,
                    is_propagation=is_propagation,
                )

                # Surgical dedup: strip intra-chapter dialogue echo runs
                try:
                    from src.novel.services.dedup_dialogue import (
                        strip_intra_chapter_dialogue_repeats,
                    )
                    new_text = strip_intra_chapter_dialogue_repeats(new_text)
                except Exception as exc:
                    log.warning("重写章节对白复读去重失败 (非关键): %s", exc)

                # Save rewritten chapter (text + json metadata)
                raw_title = ch_outline_data.get("title", f"第{ch_num}章")
                ch_json = {
                    "chapter_number": ch_num,
                    "title": _sanitize_title(raw_title, ch_num),
                    "full_text": new_text,
                    "word_count": len(new_text),
                    "status": "draft",
                    # Rewriting invalidates any previous quality scoring — the
                    # old scores were computed against the old text. Explicitly
                    # null them so downstream code knows this chapter needs to
                    # be re-scored, rather than silently dropping the fields
                    # (which would make them look "never scored").
                    "quality_score": None,
                    "quality_scores": None,
                    "retention_scores": None,
                    "rule_passed": True,
                    "rule_checked": False,
                    "scored_by_llm": False,
                }
                # Extract better title if current is placeholder
                if ch_json["title"] == f"第{ch_num}章":
                    ch_json["title"] = _extract_title_from_text(
                        new_text, ch_num, ch_outline_data
                    )
                fm.save_chapter(novel_id, ch_num, ch_json)
                chapter_texts[ch_num] = new_text  # update for subsequent chapters' context

                # Also update state chapters list (keep in sync with disk —
                # stale quality fields here would survive checkpointing).
                # The helper wipes ALL entries for this chapter_number,
                # builds a canonical new entry with quality fields nulled,
                # and handles the zero-entry case defensively.
                state["chapters"] = self._upsert_rewritten_chapter(
                    existing_chapters=state.get("chapters") or [],
                    ch_num=ch_num,
                    new_text=new_text,
                    new_title=ch_json["title"],
                )

                # D4: 重写后内容已变，刷新 actual_summary 到 outline
                # H2: 传 previous_text=重写前原文；rewrite 失败/无改动时跳过 LLM
                self._persist_chapter_actual_summary(
                    fm, novel_id, ch_num, new_text, ch_json["title"], state=state,
                    previous_text=original_text,
                )

                result["rewritten_chapters"].append(
                    {
                        "chapter_number": ch_num,
                        "title": ch_json["title"],
                        "original_chars": len(original_text),
                        "new_chars": len(new_text),
                        "is_propagation": is_propagation,
                    }
                )

                log.info(
                    "第%d章重写完成: %d → %d 字",
                    ch_num,
                    len(original_text),
                    len(new_text),
                )

            except Exception as exc:
                log.error("第%d章重写失败: %s", ch_num, exc)
                result.setdefault("errors", []).append(
                    {
                        "chapter": ch_num,
                        "error": str(exc),
                    }
                )

        # Save updated state to checkpoint after rewrites
        if result.get("rewritten_chapters"):
            try:
                self._save_checkpoint(novel_id, state)
            except Exception:
                pass

        return result

    # ------------------------------------------------------------------
    # Chapter editing & AI proofreading
    # ------------------------------------------------------------------

    def proofread_chapter(
        self,
        project_path: str,
        chapter_number: int,
        text: str | None = None,
    ) -> list[dict]:
        """AI 校对章节，返回问题列表（不修改文本）。

        Args:
            project_path: 项目路径
            chapter_number: 章节号
            text: 如果提供则校对此文本，否则从文件加载

        Returns:
            问题列表（dict 格式，Gradio 友好）
        """
        from src.llm.llm_client import create_llm_client
        from src.novel.services.proofreader import Proofreader

        novel_id = Path(project_path).name
        fm = self._get_file_manager()

        if text is None:
            text = fm.load_chapter_text(novel_id, chapter_number)
            if not text:
                return []

        # 从 checkpoint 获取 LLM 配置，fallback 到 auto
        state = self._load_checkpoint(novel_id)
        llm_config = (
            get_stage_llm_config(state, "quality_review") if state else {}
        )
        llm = create_llm_client(llm_config)

        proofreader = Proofreader(llm)
        issues = proofreader.proofread(text)

        # 转为 dict 格式（Gradio 友好）
        return [
            {
                "index": i,
                "issue_type": issue.issue_type.value,
                "original": issue.original,
                "correction": issue.correction,
                "explanation": issue.explanation,
            }
            for i, issue in enumerate(issues)
        ]

    def apply_proofreading_fixes(
        self,
        project_path: str,
        chapter_number: int,
        text: str,
        issues: list[dict],
        selected_indices: list[int],
    ) -> tuple[str, list[str]]:
        """应用校对修正。

        Args:
            project_path: 项目路径
            chapter_number: 章节号
            text: 当前文本
            issues: 问题列表（dict 格式）
            selected_indices: 用户选中的问题索引

        Returns:
            (修正后的文本, 失败的修正描述列表)
        """
        from src.novel.models.refinement import (
            ProofreadingIssue,
            ProofreadingIssueType,
        )
        from src.novel.services.proofreader import Proofreader

        parsed_issues: list[ProofreadingIssue] = []
        for item in issues:
            parsed_issues.append(
                ProofreadingIssue(
                    issue_type=ProofreadingIssueType(item["issue_type"]),
                    original=item["original"],
                    correction=item["correction"],
                    explanation=item.get("explanation", ""),
                )
            )

        return Proofreader.apply_fixes(text, parsed_issues, selected_indices)

    def save_edited_chapter(
        self,
        project_path: str,
        chapter_number: int,
        text: str,
    ) -> dict:
        """保存人工编辑的章节文本（自动备份旧版本）。

        Args:
            project_path: 项目路径
            chapter_number: 章节号
            text: 新的章节文本

        Returns:
            保存结果信息
        """
        novel_id = Path(project_path).name
        fm = self._get_file_manager()

        # 备份当前版本
        old_text = fm.load_chapter_text(novel_id, chapter_number)
        if old_text:
            fm.save_chapter_revision(
                novel_id,
                chapter_number,
                old_text,
                metadata={"source": "before_human_edit"},
            )

        # 保存新文本
        fm.save_chapter_text(novel_id, chapter_number, text)

        return {
            "saved": True,
            "chapter_number": chapter_number,
            "char_count": len(text),
            "old_char_count": len(old_text) if old_text else 0,
        }

    # ------------------------------------------------------------------
    # Setting revision (影响分析 / 保存 / 重写)
    # ------------------------------------------------------------------

    def analyze_setting_impact(
        self,
        project_path: str,
        modified_field: str,
        new_value_json: str,
    ) -> dict:
        """分析设定修改对已写章节的影响。

        Args:
            project_path: 项目路径
            modified_field: "world_setting" | "characters" | "outline"
            new_value_json: 新值的 JSON 字符串
        """
        from src.llm.llm_client import create_llm_client
        from src.novel.services.setting_impact_analyzer import (
            SettingImpactAnalyzer,
        )

        novel_id = Path(project_path).name
        fm = self._get_file_manager()
        novel_data = fm.load_novel(novel_id)
        if novel_data is None:
            return {"error": f"找不到项目: {project_path}"}

        # 获取旧值
        if modified_field == "world_setting":
            old_value = json.dumps(
                novel_data.get("world_setting", {}),
                ensure_ascii=False,
                indent=2,
            )
        elif modified_field == "characters":
            old_value = json.dumps(
                novel_data.get("characters", []),
                ensure_ascii=False,
                indent=2,
            )
        elif modified_field == "outline":
            old_value = json.dumps(
                novel_data.get("outline", {}),
                ensure_ascii=False,
                indent=2,
            )
        else:
            return {"error": f"未知的设定字段: {modified_field}"}

        # 从 checkpoint 获取 LLM 配置，fallback 到 auto
        state = self._load_checkpoint(novel_id)
        llm_config = (
            get_stage_llm_config(state, "consistency_check") if state else {}
        )
        llm = create_llm_client(llm_config)

        analyzer = SettingImpactAnalyzer(llm, fm)
        return analyzer.analyze_impact(
            novel_id, novel_data, modified_field, old_value, new_value_json
        )

    def save_setting(
        self,
        project_path: str,
        modified_field: str,
        new_value_json: str,
    ) -> dict:
        """保存设定修改（自动备份旧版本）。

        Args:
            project_path: 项目路径
            modified_field: "world_setting" | "characters" | "outline"
            new_value_json: 新值的 JSON 字符串
        """
        import shutil
        from datetime import datetime

        novel_id = Path(project_path).name
        fm = self._get_file_manager()
        novel_data = fm.load_novel(novel_id)
        if novel_data is None:
            return {"error": f"找不到项目: {project_path}"}

        # 备份当前 novel.json
        novel_json_path = fm._novel_dir(novel_id) / "novel.json"
        backup_path_str: str | None = None
        if novel_json_path.exists():
            backup_dir = fm._novel_dir(novel_id) / "revisions"
            backup_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = backup_dir / f"novel_backup_{timestamp}.json"
            shutil.copy2(novel_json_path, backup_path)
            backup_path_str = str(backup_path)

        # 应用修改
        new_data = json.loads(new_value_json)

        if modified_field == "world_setting":
            novel_data["world_setting"] = new_data
        elif modified_field == "characters":
            novel_data["characters"] = new_data
        elif modified_field == "outline":
            novel_data["outline"] = new_data
        else:
            return {"error": f"未知的设定字段: {modified_field}"}

        # 更新时间戳
        novel_data["updated_at"] = datetime.now().isoformat()

        # 保存
        fm.save_novel(novel_id, novel_data)

        return {
            "saved": True,
            "modified_field": modified_field,
            "backup_path": backup_path_str,
        }

    def rewrite_affected_chapters(
        self,
        project_path: str,
        impact: dict,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> dict:
        """根据影响评估结果，重写受影响的章节。"""
        from src.llm.llm_client import create_llm_client
        from src.novel.agents.writer import Writer
        from src.novel.models.character import CharacterProfile
        from src.novel.models.novel import ChapterOutline
        from src.novel.models.world import WorldSetting

        novel_id = Path(project_path).name
        fm = self._get_file_manager()
        novel_data = fm.load_novel(novel_id)
        if novel_data is None:
            return {"rewritten": [], "errors": [f"找不到项目: {project_path}"]}

        affected = impact.get("affected_chapters", [])
        if not affected:
            return {"rewritten": [], "errors": []}

        # 从 checkpoint 获取 LLM 配置
        state = self._load_checkpoint(novel_id)
        llm_config = (
            get_stage_llm_config(state, "scene_writing") if state else {}
        )
        llm = create_llm_client(llm_config)
        writer = Writer(llm)

        # 构建冲突信息 map
        conflict_map: dict[int, list[dict]] = {}
        for c in impact.get("conflicts", []):
            ch = c.get("chapter_number")
            if ch:
                conflict_map.setdefault(ch, []).append(c)

        # 大纲 chapter map
        outline = novel_data.get("outline", {})
        outline_chapters = {
            co["chapter_number"]: co
            for co in outline.get("chapters", [])
            if isinstance(co, dict) and "chapter_number" in co
        }

        # 角色 / 世界观
        char_profiles: list[CharacterProfile] = []
        for c in novel_data.get("characters", []):
            try:
                char_profiles.append(
                    CharacterProfile(**c) if isinstance(c, dict) else c
                )
            except Exception:
                pass

        world_data = novel_data.get("world_setting")
        if world_data and isinstance(world_data, dict):
            try:
                world_setting = WorldSetting(**world_data)
            except Exception:
                world_setting = WorldSetting(era="未知", location="未知")
        else:
            world_setting = WorldSetting(era="未知", location="未知")

        style_name = novel_data.get(
            "style_name", "webnovel.shuangwen"
        )

        rewritten: list[dict] = []
        errors: list[str] = []

        for i, ch_num in enumerate(affected):
            if progress_callback:
                progress_callback(i / len(affected), f"重写第{ch_num}章...")

            try:
                old_text = fm.load_chapter_text(novel_id, ch_num)
                if not old_text:
                    errors.append(f"第{ch_num}章: 文本不存在")
                    continue

                # 备份
                fm.save_chapter_revision(
                    novel_id,
                    ch_num,
                    old_text,
                    metadata={"source": "before_setting_rewrite"},
                )

                # 构建重写指令
                conflicts = conflict_map.get(ch_num, [])
                instruction = f"设定已修改（{impact.get('summary', '')}）。"
                if conflicts:
                    for c in conflicts:
                        instruction += (
                            f"\n- 矛盾: {c['reason']}。"
                            f"建议: {c.get('suggested_fix', '按新设定调整')}"
                        )

                co_data = outline_chapters.get(ch_num)
                if not co_data:
                    errors.append(f"第{ch_num}章: 大纲不存在")
                    continue

                try:
                    co = ChapterOutline(**co_data)
                except Exception:
                    errors.append(f"第{ch_num}章: 大纲解析失败")
                    continue

                # 前章上下文：摘要而非生原文（rationale 见 _prev_tail_summary）。
                # 这是 setting-change 传播路径，没有独立的 Reviewer 步骤，
                # 故只需要喂 Writer 的摘要 context（无评估侧分支）。
                prev_text = fm.load_chapter_text(novel_id, ch_num - 1) if ch_num > 1 else None
                context = self._prev_tail_summary(llm, prev_text)

                new_text = writer.rewrite_chapter(
                    original_text=old_text,
                    rewrite_instruction=instruction,
                    chapter_outline=co,
                    characters=char_profiles,
                    world_setting=world_setting,
                    context=context,
                    style_name=style_name,
                    is_propagation=True,
                )

                fm.save_chapter_text(novel_id, ch_num, new_text)

                # D4: 设定传播重写后内容已变，刷新 actual_summary 到 outline
                # H2: 传 previous_text=old_text；rewrite 实际未改字节时跳过 LLM
                self._persist_chapter_actual_summary(
                    fm, novel_id, ch_num, new_text,
                    co_data.get("title", f"第{ch_num}章"),
                    state=state,
                    previous_text=old_text,
                )

                rewritten.append(
                    {
                        "chapter_number": ch_num,
                        "old_chars": len(old_text),
                        "new_chars": len(new_text),
                    }
                )
            except Exception as e:
                log.error("重写第%d章失败: %s", ch_num, e)
                errors.append(f"第{ch_num}章: {e}")

        return {"rewritten": rewritten, "errors": errors}

    # ------------------------------------------------------------------
    # VolumeDirector entry points (Phase 2-α, 架构重构 2026-04)
    #
    # 这两个入口提供卷级进/出规划的工具调用，当前 **不自动触发**，
    # 只作为 CLI / MCP / Agent Chat 后续 wire 的预留接口。
    # ``generate_chapters`` 主流程暂未走 VolumeDirector。
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _chapter_to_volume(chapter_number: int, outline: dict) -> int | None:
        """Determine which volume a chapter belongs to.

        实现见 ``pipeline_ops.outline_ops._chapter_to_volume``。
        """
        return _outline_ops._chapter_to_volume(chapter_number, outline)

    def _get_chapter_outline(self, outline: dict, chapter_number: int) -> dict | None:
        """Get chapter outline by chapter number."""
        return _outline_ops._get_chapter_outline(outline, chapter_number)

    @staticmethod
    def _is_placeholder_outline(ch_outline: dict) -> bool:
        """Check if a chapter outline is a placeholder (not yet planned)."""
        return _outline_ops._is_placeholder_outline(ch_outline)

    @staticmethod
    def _is_stale_outline(ch_outline: dict, ch_num: int, state: dict) -> bool:
        """Check if a chapter outline is stale (references outdated context).

        实现见 ``pipeline_ops.outline_ops._is_stale_outline``。
        """
        return _outline_ops._is_stale_outline(ch_outline, ch_num, state)

    def _fill_placeholder_outline(self, state: dict, ch_outline: dict, ch_num: int) -> dict:
        """Use LLM to fill in a placeholder chapter outline with proper details.

        实现见 ``pipeline_ops.outline_ops._fill_placeholder_outline``。
        """
        return _outline_ops._fill_placeholder_outline(
            state, ch_outline, ch_num, workspace=self.workspace
        )

    # ------------------------------------------------------------------
    # resize_novel — change total chapter count
    # ------------------------------------------------------------------

    def resize_novel(
        self,
        project_path: str,
        new_total: int,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> dict:
        """Resize a novel's outline to *new_total* chapters.

        实现见 ``pipeline_ops.outline_ops.resize_novel``。
        """
        return _outline_ops.resize_novel(
            project_path,
            new_total,
            file_manager=self._get_file_manager(),
            load_checkpoint=self._load_checkpoint,
            save_checkpoint=self._save_checkpoint,
            extend_outline=self._extend_outline,
            progress_callback=progress_callback,
        )

    # ------------------------------------------------------------------
    # Outline extension (volume-based generation for long novels)
    # ------------------------------------------------------------------

    def _extend_outline(
        self,
        novel_id: str,
        state: dict,
        target_chapter: int,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> None:
        """Extend the outline to cover up to *target_chapter*.

        实现见 ``pipeline_ops.outline_ops._extend_outline``
        （原地扩展 state["outline"] 并逐卷落盘）。
        """
        _outline_ops._extend_outline(
            novel_id,
            state,
            target_chapter,
            file_manager=self._get_file_manager(),
            save_checkpoint=self._save_checkpoint,
            progress_callback=progress_callback,
        )

    def _build_previous_summary(
        self, novel_id: str, fm: "FileManager", up_to_chapter: int
    ) -> str:
        """Build a concise summary of previously written chapters.

        实现见 ``pipeline_ops.outline_ops._build_previous_summary``。
        """
        return _outline_ops._build_previous_summary(novel_id, fm, up_to_chapter)

    @staticmethod
    def _build_chapter_record(
        state: dict,
        ch_num: int,
        ch_title: str,
        chapter_text: str,
    ) -> dict:
        """Build the ch_data dict persisted for a chapter.

        实现见 ``pipeline_ops.chapter_record._build_chapter_record``。
        """
        return _chapter_record_ops._build_chapter_record(
            state, ch_num, ch_title, chapter_text
        )

    def _generate_actual_summary(self, chapter_text: str, chapter_number: int, title: str, state: dict | None = None) -> str:
        """Generate a brief summary of what actually happened in a chapter.

        实现见 ``pipeline_ops.chapter_record._generate_actual_summary``。
        """
        return _chapter_record_ops._generate_actual_summary(
            chapter_text, chapter_number, title, state=state
        )

    def _persist_chapter_actual_summary(
        self,
        fm: "FileManager",
        novel_id: str,
        ch_num: int,
        chapter_text: str,
        title: str,
        state: dict | None = None,
        previous_text: str | None = None,
    ) -> str:
        """生成 actual_summary 并同步到 state.outline + novel.json.outline 两处。

        实现见 ``pipeline_ops.chapter_record._persist_chapter_actual_summary``。
        显式把 self 的 ``_generate_actual_summary`` / ``_lookup_actual_summary``
        作为 callable 传入，保证实例级 patch 继续生效。
        """
        return _chapter_record_ops._persist_chapter_actual_summary(
            fm, novel_id, ch_num, chapter_text, title,
            state=state, previous_text=previous_text,
            generate_summary=self._generate_actual_summary,
            lookup_summary=self._lookup_actual_summary,
        )

    @staticmethod
    def _lookup_actual_summary(
        state: dict | None,
        fm: "FileManager",
        novel_id: str,
        ch_num: int,
    ) -> str:
        """查 state.outline → novel.json.outline 顺序找已有 actual_summary。

        实现见 ``pipeline_ops.chapter_record._lookup_actual_summary``。
        """
        return _chapter_record_ops._lookup_actual_summary(state, fm, novel_id, ch_num)

    @staticmethod
    def _backfill_outline_entry(state: dict, ch_num: int, chapter_text: str) -> None:
        """Update placeholder outline entries with data from generated chapter.

        实现见 ``pipeline_ops.chapter_record._backfill_outline_entry``
        （原地修改 state["outline"]）。
        """
        _chapter_record_ops._backfill_outline_entry(state, ch_num, chapter_text)
