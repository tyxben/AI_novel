"""NovelPipeline - 小说创作流水线编排

编排 init graph 和 chapter graph，管理 workspace、checkpoint、文件持久化。
所有方法均为 SYNC。

具体领域实现已模块化拆至 ``src/novel/pipeline_ops/`` 下的 9 个子模块；
本文件保留 ``NovelPipeline`` 薄委托门面与全部顶层 re-export，保证所有外部
import 与 ``unittest.mock.patch("src.novel.pipeline.*")`` 路径 100% 兼容。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from src.novel.agents.graph import _merge_state, build_chapter_graph  # noqa: F401
from src.novel.config import NovelConfig, load_novel_config
from src.novel.llm_utils import get_stage_llm_config  # noqa: F401
from src.novel.pipeline_ops import chapter_record as _chapter_record_ops
from src.novel.pipeline_ops import checkpoint as _checkpoint_ops
from src.novel.pipeline_ops import generation_context as _generation_context_ops
from src.novel.pipeline_ops import generation_runner as _generation_runner_ops
from src.novel.pipeline_ops import outline_ops as _outline_ops
from src.novel.pipeline_ops import project_ops as _project_ops
from src.novel.pipeline_ops import revision_ops as _revision_ops
from src.novel.pipeline_ops import setting_ops as _setting_ops
from src.novel.pipeline_ops.titles import (  # noqa: F401
    _DIALOGUE_OPENERS,
    _extract_title_from_text,
    _is_dialogue_line,
    _is_onomatopoeia,
    _sanitize_title,
    _title_from_outline,
)
from src.novel.services.prev_tail_summarizer import (  # noqa: F401
    summarize_previous_tail,
)
from src.novel.storage.file_manager import FileManager

log = logging.getLogger("novel")

_DEFAULT_WORKSPACE = "workspace"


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
        """Construct a LedgerStore for *novel_id* (generate / polish 共用)."""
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
    # Checkpoint (pipeline_ops.checkpoint)
    # ------------------------------------------------------------------

    def _dedupe_chapters_list(self, chapters: list) -> list:
        """Deduplicate ``state['chapters']`` by ``chapter_number``."""
        return _checkpoint_ops._dedupe_chapters_list(chapters)

    @staticmethod
    def _upsert_rewritten_chapter(
        existing_chapters: list, ch_num: int, new_text: str, new_title: str
    ) -> list:
        """Upsert a freshly-rewritten chapter into ``state['chapters']``."""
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
        """Strip checkpoint LLM provider whose API key is no longer in env."""
        _checkpoint_ops._drop_stale_llm_provider(state)

    @staticmethod
    def _refresh_state_from_novel(state: dict, novel_data: dict | None) -> dict:
        """Merge authoritative fields from novel.json into runtime state."""
        return _checkpoint_ops._refresh_state_from_novel(state, novel_data)

    # ------------------------------------------------------------------
    # Project lifecycle (pipeline_ops.project_ops)
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_clean_title(outline: Any, genre: str, theme: str) -> str:
        """从大纲或主题中提取干净短书名，避免把 200 字 theme 直接塞进 title。"""
        return _project_ops.extract_clean_title(outline, genre, theme)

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
        """Create a new novel project."""
        return _project_ops.create_novel(
            self, genre, theme, target_words, style=style, template=template,
            custom_ideas=custom_ideas, author_name=author_name,
            target_audience=target_audience, progress_callback=progress_callback,
        )

    def plan_chapters(
        self,
        project_path: str,
        start_chapter: int | None = None,
        end_chapter: int | None = None,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> dict:
        """Generate/revise outlines for a range of chapters WITHOUT writing text."""
        return _project_ops.plan_chapters(
            self, project_path, start_chapter=start_chapter,
            end_chapter=end_chapter, progress_callback=progress_callback,
        )

    def resume_novel(self, project_path: str) -> dict:
        """Resume from checkpoint. Loads state and continues generation."""
        return _project_ops.resume_novel(self, project_path)

    def export_novel(self, project_path: str, output_path: str | None = None) -> str:
        """Export all chapters as a single text file."""
        return _project_ops.export_novel(self, project_path, output_path)

    def get_status(self, project_path: str) -> dict:
        """Get project status (current chapter, total, word count, etc.)."""
        return _project_ops.get_status(self, project_path)

    def get_health_report(self, project_path: str) -> dict:
        """获取项目健康度报告。"""
        return _project_ops.get_health_report(self, project_path)

    # ------------------------------------------------------------------
    # Generation context & initialization (pipeline_ops.generation_context)
    # ------------------------------------------------------------------

    def _init_memory(self, novel_id: str) -> None:
        """Initialize NovelMemory for *novel_id* (generate / plan 共用)。"""
        _generation_context_ops.init_memory(self, novel_id)

    def _close_memory(self) -> None:
        """Close NovelMemory and clear the handle (idempotent)。"""
        _generation_context_ops.close_memory(self)

    def _init_chapters_text(
        self, state: dict, fm: FileManager, novel_id: str
    ) -> None:
        """Initialize ``state['chapters_text']`` from state metadata + disk."""
        _generation_context_ops.init_chapters_text(self, state, fm, novel_id)

    def _init_obligation_tracker(self):
        """Construct an ObligationTracker bound to memory's structured_db."""
        return _generation_context_ops.init_obligation_tracker(self)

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
        """BriefAssembler 构造 + generate_brief + format_for_prompt（plan / generate 共用）。"""
        return _generation_context_ops.build_continuity_brief(
            self, state, ch_num, ch_outline, obligation_tracker,
            chapters=chapters, current_volume=current_volume, novel_data=novel_data,
        )

    @staticmethod
    def _prev_tail_summary(llm, prev_text: str | None) -> str:
        """前章上下文：LLM 摘要而非生原文。"""
        return _generation_context_ops.prev_tail_summary(llm, prev_text)

    # 直接绑定函数描述符，使 inspect.getsource(NovelPipeline._prepare_generation_state)
    # 仍可检索到真实实现源码（兼容 M2 静态契约测试）。
    _prepare_generation_state = _generation_context_ops.prepare_generation_state

    def _assemble_chapter_context(
        self,
        ctx: dict,
        ch_num: int,
        progress_callback: Callable[[float, str], None] | None,
    ) -> dict | None:
        """章节循环内 graph.invoke 之前的上下文装配。"""
        return _generation_context_ops.assemble_chapter_context(
            self, ctx, ch_num, progress_callback
        )

    # ------------------------------------------------------------------
    # Chapter generation runner (pipeline_ops.generation_runner)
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
        """Generate chapters for an existing project."""
        return _generation_runner_ops.generate_chapters(
            self, project_path, start_chapter=start_chapter,
            end_chapter=end_chapter, silent=silent,
            progress_callback=progress_callback, budget_mode=budget_mode,
        )

    def _triage_review_and_replan(self, ctx: dict, ch_num: int) -> None:
        """graph.invoke 之后、落盘之前的审稿问题分级处置。"""
        _generation_runner_ops.triage_review_and_replan(self, ctx, ch_num)

    def _replan_chapter(self, ctx: dict, ch_num: int, triggers: list[dict]) -> bool:
        """带问题清单重跑 chapter graph（ChapterPlanner 重出 brief → 重写本章）。"""
        return _generation_runner_ops.replan_chapter(self, ctx, ch_num, triggers)

    def _record_outline_issues(
        self, ctx: dict, ch_num: int, outline_entries: list[dict]
    ) -> None:
        """outline 级审稿问题记入卷级待办（state + novel.json）。"""
        _generation_runner_ops.record_outline_issues(
            self, ctx, ch_num, outline_entries
        )

    def _postprocess_generated_chapter(
        self, ctx: dict, ch_num: int, ch_outline: dict | None
    ) -> None:
        """graph.invoke 成功后的落盘/追踪/结算（章节保存 → checkpoint）。"""
        _generation_runner_ops.postprocess_generated_chapter(
            self, ctx, ch_num, ch_outline
        )

    def _record_chapter_beats(
        self, ctx: dict, ch_num: int, chapter_text: str
    ) -> None:
        """P1-1 桥段登记：抽取本章 beat 标签写入 BeatRegistry 并持久化。"""
        _generation_runner_ops.record_chapter_beats(self, ctx, ch_num, chapter_text)

    # ------------------------------------------------------------------
    # Chapter revision / polish / feedback / proofreading (pipeline_ops.revision_ops)
    # ------------------------------------------------------------------

    def polish_chapters(
        self,
        project_path: str,
        start_chapter: int = 1,
        end_chapter: int | None = None,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> dict:
        """精修章节：AI 自审自改，提升章节质量。"""
        return _revision_ops.polish_chapters(
            self, project_path, start_chapter=start_chapter,
            end_chapter=end_chapter, progress_callback=progress_callback,
        )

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
        """应用读者反馈，重写受影响章节。"""
        return _revision_ops.apply_feedback(
            self, project_path, feedback_text, chapter_number=chapter_number,
            max_propagation=max_propagation, dry_run=dry_run,
            progress_callback=progress_callback,
            rewrite_instructions=rewrite_instructions,
        )

    def proofread_chapter(
        self, project_path: str, chapter_number: int, text: str | None = None
    ) -> list[dict]:
        """AI 校对章节，返回问题列表（不修改文本）。"""
        return _revision_ops.proofread_chapter(
            self, project_path, chapter_number, text=text
        )

    def apply_proofreading_fixes(
        self,
        project_path: str,
        chapter_number: int,
        text: str,
        issues: list[dict],
        selected_indices: list[int],
    ) -> tuple[str, list[str]]:
        """应用校对修正。"""
        return _revision_ops.apply_proofreading_fixes(
            self, project_path, chapter_number, text, issues, selected_indices
        )

    def save_edited_chapter(
        self, project_path: str, chapter_number: int, text: str
    ) -> dict:
        """保存人工编辑的章节文本（自动备份旧版本）。"""
        return _revision_ops.save_edited_chapter(
            self, project_path, chapter_number, text
        )

    # ------------------------------------------------------------------
    # Setting revision (pipeline_ops.setting_ops)
    # ------------------------------------------------------------------

    def analyze_setting_impact(
        self, project_path: str, modified_field: str, new_value_json: str
    ) -> dict:
        """分析设定修改对已写章节的影响。"""
        return _setting_ops.analyze_setting_impact(
            self, project_path, modified_field, new_value_json
        )

    def save_setting(
        self, project_path: str, modified_field: str, new_value_json: str
    ) -> dict:
        """保存设定修改（自动备份旧版本）。"""
        return _setting_ops.save_setting(
            self, project_path, modified_field, new_value_json
        )

    def rewrite_affected_chapters(
        self,
        project_path: str,
        impact: dict,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> dict:
        """根据影响评估结果，重写受影响的章节。"""
        return _setting_ops.rewrite_affected_chapters(
            self, project_path, impact, progress_callback=progress_callback
        )

    # ------------------------------------------------------------------
    # Outline helpers (pipeline_ops.outline_ops)
    # ------------------------------------------------------------------

    @staticmethod
    def _chapter_to_volume(chapter_number: int, outline: dict) -> int | None:
        """Determine which volume a chapter belongs to."""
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
        """Check if a chapter outline is stale (references outdated context)."""
        return _outline_ops._is_stale_outline(ch_outline, ch_num, state)

    def _fill_placeholder_outline(
        self, state: dict, ch_outline: dict, ch_num: int
    ) -> dict:
        """Use LLM to fill in a placeholder chapter outline with proper details."""
        return _outline_ops._fill_placeholder_outline(
            state, ch_outline, ch_num, workspace=self.workspace
        )

    def resize_novel(
        self,
        project_path: str,
        new_total: int,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> dict:
        """Resize a novel's outline to *new_total* chapters."""
        return _outline_ops.resize_novel(
            project_path, new_total, file_manager=self._get_file_manager(),
            load_checkpoint=self._load_checkpoint,
            save_checkpoint=self._save_checkpoint,
            extend_outline=self._extend_outline,
            progress_callback=progress_callback,
        )

    def _extend_outline(
        self,
        novel_id: str,
        state: dict,
        target_chapter: int,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> None:
        """Extend the outline to cover up to *target_chapter*."""
        _outline_ops._extend_outline(
            novel_id, state, target_chapter,
            file_manager=self._get_file_manager(),
            save_checkpoint=self._save_checkpoint,
            progress_callback=progress_callback,
        )

    def _build_previous_summary(
        self, novel_id: str, fm: FileManager, up_to_chapter: int
    ) -> str:
        """Build a concise summary of previously written chapters."""
        return _outline_ops._build_previous_summary(novel_id, fm, up_to_chapter)

    # ------------------------------------------------------------------
    # Chapter record & actual_summary (pipeline_ops.chapter_record)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_chapter_record(
        state: dict, ch_num: int, ch_title: str, chapter_text: str
    ) -> dict:
        """Build the ch_data dict persisted for a chapter."""
        return _chapter_record_ops._build_chapter_record(
            state, ch_num, ch_title, chapter_text
        )

    def _generate_actual_summary(
        self,
        chapter_text: str,
        chapter_number: int,
        title: str,
        state: dict | None = None,
    ) -> str:
        """Generate a brief summary of what actually happened in a chapter."""
        return _chapter_record_ops._generate_actual_summary(
            chapter_text, chapter_number, title, state=state
        )

    def _persist_chapter_actual_summary(
        self,
        fm: FileManager,
        novel_id: str,
        ch_num: int,
        chapter_text: str,
        title: str,
        state: dict | None = None,
        previous_text: str | None = None,
    ) -> str:
        """生成 actual_summary 并同步到 state.outline + novel.json.outline 两处。"""
        return _chapter_record_ops._persist_chapter_actual_summary(
            fm, novel_id, ch_num, chapter_text, title,
            state=state, previous_text=previous_text,
            generate_summary=self._generate_actual_summary,
            lookup_summary=self._lookup_actual_summary,
        )

    @staticmethod
    def _lookup_actual_summary(
        state: dict | None, fm: FileManager, novel_id: str, ch_num: int
    ) -> str:
        """查 state.outline → novel.json.outline 顺序找已有 actual_summary。"""
        return _chapter_record_ops._lookup_actual_summary(
            state, fm, novel_id, ch_num
        )

    @staticmethod
    def _backfill_outline_entry(state: dict, ch_num: int, chapter_text: str) -> None:
        """Update placeholder outline entries with data from generated chapter."""
        _chapter_record_ops._backfill_outline_entry(state, ch_num, chapter_text)
