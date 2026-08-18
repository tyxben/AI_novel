"""NovelState - LangGraph 状态定义

小说创作流水线的共享状态，所有 Agent 节点通过该 TypedDict 传递数据。
累积字段（decisions / errors / completed_nodes）使用 operator.add reducer，
LangGraph 会自动合并各节点返回的列表。
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class Decision(TypedDict, total=False):
    """决策记录"""

    agent: str
    step: str
    decision: str
    reason: str
    data: dict | None
    timestamp: str


class NovelState(TypedDict, total=False):
    # === 输入 ===
    genre: str  # 题材
    theme: str  # 主题
    target_words: int  # 目标字数
    style_name: str  # 风格预设名 (e.g. "webnovel.shuangwen")
    custom_style_reference: str | None  # 自定义风格参考
    template: str  # 大纲模板名称

    # === 导入模式 ===
    import_mode: bool  # 是否导入已有稿件
    import_file_path: str | None

    # === 项目状态 ===
    novel_id: str
    workspace: str
    config: dict

    # === 创作流程控制 ===
    current_chapter: int  # 当前进度
    total_chapters: int
    review_interval: int  # 审核间隔（每 N 章暂停）
    silent_mode: bool  # 静默模式（仅质量不达标时暂停）
    auto_approve_threshold: float  # 自动通过阈值

    # === 核心数据 ===
    outline: dict | None  # Outline.model_dump()
    world_setting: dict | None  # WorldSetting.model_dump()
    characters: list[dict]  # list[CharacterProfile.model_dump()]
    main_storyline: dict  # {protagonist_goal, core_conflict, character_arc, stakes, theme_statement}
    chapters: list[dict]  # list[Chapter.model_dump()]
    volume_snapshots: list[dict]  # list[VolumeSnapshot.model_dump()]

    # === 当前章节工作区 ===
    current_chapter_outline: dict | None
    current_scenes: list[dict] | None
    current_chapter_mood: str | None
    current_rhythm_instruction: str | None
    current_chapter_text: str | None
    current_chapter_quality: dict | None

    # === 质量控制 ===
    retry_counts: dict[int, int]  # {chapter_number: retry_count}
    max_retries: int  # 最大重试次数

    # === 决策日志（累积） ===
    decisions: Annotated[list[Decision], operator.add]

    # === 错误日志（累积） ===
    errors: Annotated[list[dict], operator.add]

    # === 流程控制 ===
    should_continue: bool

    # === 读者反馈 ===
    feedback_entries: list[dict]
    feedback_analysis: dict | None
    rewrite_queue: list[int]
    rewrite_instructions: dict

    # === 断点续传 ===
    completed_nodes: Annotated[list[str], operator.add]
    resume: bool

    # === Writer 模式控制 ===
    budget_mode: bool  # Budget mode for writer
    feedback_prompt: str  # Feedback injection prompt
    debt_summary: str  # Debt summary for writer

    # === 质量反馈注入 ===
    feedback_injector: Any  # FeedbackInjector instance (bridges Reviewer → Writer feedback_prompt)

    # === 当前章重写反馈 ===
    current_chapter_rewrite_prompt: str  # Rewrite-specific feedback from Reviewer

    # === 风格锚定 (Intervention D) ===
    style_bible: dict | None  # StyleBible.model_dump() — per-project style anchoring
    current_volume: int | None  # Current volume number (for volume_overrides)

    # === Ledger / StyleProfile（Phase 1 基础设施，Phase 2-β Reviewer 使用） ===
    ledger_store: Any | None  # LedgerStore instance; None → Reviewer skips ledger dim
    style_profile: Any | None  # StyleProfile.model_dump()-like; None → Reviewer skips overuse dim

    # === Pipeline 注入的章节上下文（Phase B2 补声明） ===
    # 以下 key 由 pipeline._prepare_generation_state / _assemble_chapter_context
    # 在 graph.invoke 前写入 state，供 chapter_planner / writer / reviewer /
    # state_writeback 节点读取。langgraph 对未声明 key 静默丢弃，缺失声明会让
    # 这些 wiring 在真图路径下静默失效（B1 实测发现的 bug）。
    chapters_text: dict[int, str]  # {chapter_number: full_text}，ChapterPlanner 前章正文主通道
    novel_data: dict  # fm.load_novel() 的持久化数据，ChapterPlanner 角色名册 fallback
    continuity_brief: str  # BriefAssembler 拼接的连续性摘要（Writer/Planner 读取）
    current_chapter_brief: dict  # 本章 chapter_brief（Writer/StateWriteback 读取）
    volume_progress: dict  # 结构化卷进度（Intervention A，里程碑强制注入判据）
    scale_profile: dict  # ScaleProfile.to_state()，规模自适应阈值（可序列化 dict）
    beat_constraints: dict  # 桥段负面清单（P1-1）：{forbidden_beats, overused_beats}，ChapterPlanner/Writer 读取

    # === P1-2 审稿问题分级处置（pipeline 注入 / 维护） ===
    replan_counts: dict  # {chapter_number: replan 次数}，按章计数（每章 ≤1 次防循环；不同章互不影响）
    replan_feedback: list[str]  # 回流 ChapterPlanner 的结构问题清单（replan 当轮注入，用后清空）
    outline_level_issues: list[dict]  # outline 级审稿问题卷级待办，settle_volume 消费

    # === Narrative Control 服务实例（不可序列化，仅运行期） ===
    obligation_tracker: Any | None  # ObligationTracker；StateWriteback debt 兑现依赖
    brief_validator: Any | None  # BriefValidator
    debt_extractor: Any | None  # DebtExtractor
