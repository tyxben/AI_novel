"""ChapterBrief — chapter-level writing brief produced by ChapterPlanner.

Architecture rework 2026-04 Phase 2-δ: this model is the canonical structured
output of :class:`~src.novel.agents.chapter_planner.ChapterPlanner`.  Unlike
the legacy ``chapter_brief`` dict embedded inside ``ChapterOutline`` which
was authored at outline time and never refreshed, ``ChapterBrief`` is
regenerated *right before* each chapter is written so that the Ledger
snapshot (foreshadowings, debts, active characters) is current.

See ``specs/architecture-rework-2026/DESIGN.md`` Part 2 A3 for the full
specification.  The dict returned by
``ChapterPlanner.propose_chapter_brief`` is a ``ChapterBriefProposal`` —
a ``ChapterBrief`` plus diagnostics.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SceneSummary(BaseModel):
    """Scene-level summary embedded inside a ChapterBrief."""

    summary: str = Field(..., description="Scene goal / one-line summary")
    characters: list[str] = Field(default_factory=list)

    # Optional hints the Writer can use; kept flexible so legacy
    # scene_plans dicts deserialize cleanly.
    title: str | None = None
    location: str | None = None
    time_anchor: str | None = None
    pov_character: str | None = None
    want: str | None = None
    obstacle: str | None = None
    turn: str | None = None
    exit_state: str | None = None
    value_shift: str | None = None
    subtext: str | None = None
    sensory_anchor: str | None = None
    reaction_focus: str | None = None
    target_words: int | None = None
    mood: str | None = None
    tension_level: float | None = None
    narrative_focus: str | None = None


class ChapterBrief(BaseModel):
    """Canonical per-chapter brief, assembled just before Writer runs.

    Fields marked "from Ledger" are re-fetched from
    :class:`~src.novel.services.ledger_store.LedgerStore` on every
    assembly so they reflect the latest narrative state rather than the
    stale copy stored on ``ChapterOutline.chapter_brief``.
    """

    chapter_number: int
    goal: str = ""
    scenes: list[SceneSummary] = Field(default_factory=list)

    # --- from Ledger --------------------------------------------------
    must_collect_foreshadowings: list[str] = Field(default_factory=list)
    must_fulfill_debts: list[str] = Field(default_factory=list)
    active_characters: list[str] = Field(default_factory=list)
    world_facts_to_respect: list[str] = Field(default_factory=list)

    # --- chapter-type driven -----------------------------------------
    target_words: int = 2500
    chapter_type: str = "buildup"   # setup / buildup / climax / resolution / interlude
    tone_notes: str = ""

    # --- end-hook section (absorbed from HookGenerator) ---------------
    end_hook: str = ""
    end_hook_type: str = ""

    # --- previous chapter continuity (no verbatim carry-over) ---------
    previous_chapter_tail_summary: str = Field(
        default="",
        description=(
            "上章结尾的结构化摘要（≤200 字，非原文）。由 ChapterPlanner 通过 LLM 压缩产出。"
        ),
    )
    previous_chapter_end_hook: str = Field(
        default="",
        description="上章 brief 的 end_hook（若可得），用于本章开头承接。",
    )

    # --- 桥段负面清单（P1-1 BeatRegistry，系统注入的约束数据） ---------
    forbidden_beats: list[str] = Field(
        default_factory=list,
        description="近 N 章已使用的桥段标签（N=ScaleProfile.beat_forbid_window），本章硬性禁止。",
    )
    overused_beats: list[str] = Field(
        default_factory=list,
        description="全书频次 ≥K 的桥段标签（K=ScaleProfile.beat_overuse_threshold），软性警告。",
    )

    # --- Writers' Room 连续性与差异化字段 -----------------------------
    opening_connection: str = Field(
        default="",
        description="开头如何承接上章场记板（时间/地点/动作）",
    )
    novelty_requirement: str = Field(
        default="",
        description="相对近 5-8 章的差异化设计（地点/冲突/解决手段变换）",
    )

    # --- legacy compatibility ----------------------------------------
    def to_legacy_chapter_brief(self) -> dict[str, Any]:
        """Return the dict shape expected by Writer prompts (修复旧版错位映射)."""
        return {
            "main_conflict": self.goal,
            "goal": self.goal,
            "tone_notes": self.tone_notes,
            "opening_connection": self.opening_connection,
            "novelty_requirement": self.novelty_requirement,
            "payoff": "；".join(self.must_fulfill_debts[:3]) if self.must_fulfill_debts else "",
            "character_arc_step": "",
            "foreshadowing_plant": [],
            "foreshadowing_collect": list(self.must_collect_foreshadowings),
            "must_collect_foreshadowings": list(self.must_collect_foreshadowings),
            "must_fulfill_debts": list(self.must_fulfill_debts),
            "world_facts_to_respect": list(self.world_facts_to_respect),
            "end_hook": self.end_hook,
            "end_hook_type": self.end_hook_type,
            "forbidden_beats": list(self.forbidden_beats),
            "overused_beats": list(self.overused_beats),
        }


class ChapterBriefProposal(BaseModel):
    """Envelope returned by :meth:`ChapterPlanner.propose_chapter_brief`.

    Wraps the ``ChapterBrief`` with optional diagnostics so callers can
    tell why a Ledger section ended up empty (e.g. LedgerStore missing)
    without inspecting logs.
    """

    brief: ChapterBrief
    source: str = "chapter_planner"
    warnings: list[str] = Field(default_factory=list)

    # Raw scene plan list in legacy dict shape — kept because the Writer
    # currently reads ``state["current_scenes"]`` directly as a list of
    # dicts rather than Pydantic models.
    scene_plans: list[dict[str, Any]] = Field(default_factory=list)
