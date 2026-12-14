"""Writers' Room 核心数据契约：场记板（ChapterHandoff）与因果节拍表（ChapterBeatSheet）。

本模块统一 BeatPlanner → DraftWriter → LineEditor → ChiefEditorReviewer → CommitWriteback
五方的数据契约，彻底替代原先错位的 ``to_legacy_chapter_brief()`` 映射与缺失
``location`` / ``time`` 锚点的松散 dict。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_validator


# ---------------------------------------------------------------------------
# ChapterHandoff（场记板：章节间精准状态交接）
# ---------------------------------------------------------------------------


class CharacterHandoffState(BaseModel):
    """章末定格时在场角色的即时状态。"""

    name: str
    location: str = ""
    physical_state: str = ""      # 如：左肩擦伤、内力耗尽、体力完好
    emotion: str = ""             # 如：警觉克制、暗自震动
    immediate_action: str = ""    # 如：正推开石门、握剑守在巷口


class BeatSignature(BaseModel):
    """单章节拍指纹：用于事前差异化规划，避免桥段与手段雷同。"""

    setting_type: str = ""        # 地点形态：室内密谈 / 荒野追逐 / 市集暗访 / 战场对峙...
    conflict_type: str = ""       # 冲突形态：武力对抗 / 情报试探 / 利益谈判 / 信任危机 / 生存解谜...
    resolution_mode: str = ""     # 解决手段：以智破局 / 硬撼取胜 / 借力打力 / 战略撤退 / 代价换取 / 悬而未决...
    scene_type: str = ""          # 兼容 BeatRegistry.scene_type
    beats: list[str] = Field(default_factory=list)  # 1-3 个事件类型标签


class ChapterHandoff(BaseModel):
    """强结构化章节场记板（供下一章 Planner 与 Writer 共享）。

    与旧 ``PrevTailSummarizer`` 的根本区别：
    - 强制显式携带时间、空间、在场人物状态、未完悬念、新确立事实与实录摘要；
    - 全第三人称客观陈述，严禁携带上章原话段落，避免诱发跨章复读；
    - 兼容旧项目：缺少持久化 handoff 时可通过 ``from_legacy_chapter`` 降级构造。
    """

    chapter_number: int = Field(..., ge=1)
    end_time: str = Field(default="", description="章末定格时间点，如 '第三日黄昏'")
    end_location: str = Field(default="", description="章末定格地点，如 '城西废弃药铺'")
    present_characters: list[CharacterHandoffState] = Field(default_factory=list)
    unresolved_moment: str = Field(
        default="",
        description="章末定格的未完成动作或悬念（第三人称客观状态，非原文照抄）",
    )
    facts_established: list[str] = Field(
        default_factory=list,
        description="本章新确立的不可推翻事实、数字、约定或伤亡",
    )
    chapter_summary: str = Field(
        default="",
        description="100-150 字本章实录摘要",
    )
    beat_signature: BeatSignature = Field(default_factory=BeatSignature)

    def format_for_prompt(self) -> str:
        """格式化为高信噪比的场记板提示块（Planner & Writer 共用）。"""
        lines = [f"【上章场记板（第{self.chapter_number}章定格状态 — 本章开头必须严格承接）】"]
        if self.end_time or self.end_location:
            anchor = " / ".join(p for p in (self.end_time, self.end_location) if p)
            lines.append(f"- 定格时空：{anchor}")
        if self.present_characters:
            char_parts = []
            for ch in self.present_characters[:6]:
                bits = [ch.name]
                if ch.physical_state:
                    bits.append(f"状态:{ch.physical_state}")
                if ch.emotion:
                    bits.append(f"情绪:{ch.emotion}")
                if ch.immediate_action:
                    bits.append(f"动作:{ch.immediate_action}")
                char_parts.append("（".join([bits[0], "，".join(bits[1:]) + "）"]) if len(bits) > 1 else bits[0])
            lines.append("- 在场人物：" + "；".join(char_parts))
        if self.unresolved_moment:
            lines.append(f"- 定格瞬间/未完悬念：{self.unresolved_moment}")
        if self.facts_established:
            lines.append("- 上章已确立事实（严禁推翻）：")
            for fact in self.facts_established[:6]:
                lines.append(f"  · {fact}")
        if len(lines) == 1 and self.chapter_summary:
            lines.append(f"- 上章实录：{self.chapter_summary}")
        return "\n".join(lines) if len(lines) > 1 else ""

    @classmethod
    def from_legacy_chapter(
        cls,
        chapter_number: int,
        summary: str = "",
        tail_summary: str = "",
        end_hook: str = "",
    ) -> "ChapterHandoff":
        """从旧项目数据无损降级构造场记板，保证老项目可读可用。"""
        unresolved = tail_summary or end_hook or ""
        return cls(
            chapter_number=chapter_number,
            unresolved_moment=unresolved[:220],
            chapter_summary=(summary or tail_summary or "")[:200],
        )


# ---------------------------------------------------------------------------
# ChapterBeatSheet（编剧室因果节拍表）
# ---------------------------------------------------------------------------


class StoryBeat(BaseModel):
    """单个因果节拍（遵循 Scene & Sequel 与 Therefore/But 推进原则）。"""

    beat_number: int = Field(default=1, ge=1)
    title: str = Field(default="")
    location: str = Field(default="", description="明确空间锚点")
    time_anchor: str = Field(default="", description="明确时间锚点")
    pov_character: str = Field(default="", description="本节拍视角人物")
    characters: list[str] = Field(default_factory=list)
    want: str = Field(default="", description="视角人物此刻想达成什么")
    obstacle: str = Field(default="", description="遭遇的阻碍、变故或对手反应")
    turn: str = Field(default="", description="因果转折（因此/但是导致的局势变化）")
    exit_state: str = Field(default="", description="节拍结束时留给下一节拍的状态")
    value_shift: str = Field(default="", description="价值/情绪极性翻转（如：占优→被动 / 窒息死局→冷峻反制）")
    subtext: str = Field(default="", description="人物潜台词与暗算（台面谈什么、台面下真正在争什么）")
    sensory_anchor: str = Field(default="", description="本节拍的具象感官/物感锚点（气味、光影、材质、声响或物品细节）")
    reaction_focus: str = Field(default="", description="情绪消化(Sequel)或旁观者反应镜头(Reaction Shot)")
    summary: str = Field(default="", description="一句话节拍概括（兼容旧字段）")
    target_words: int = Field(default=800, ge=200)
    mood: str = Field(default="蓄力")
    narrative_focus: str = Field(default="动作与对话")

    @model_validator(mode="after")
    def _ensure_summary(self) -> "StoryBeat":
        if not self.summary:
            parts = [p for p in (self.want, self.obstacle, self.turn) if p]
            self.summary = "；".join(parts)[:180]
        return self

    def to_scene_plan_dict(self) -> dict[str, Any]:
        """兼容旧版 Writer / 测试读取的 scene_plan dict 形态。"""
        return {
            "scene_number": self.beat_number,
            "title": self.title or f"节拍{self.beat_number}",
            "location": self.location or "延续上场景",
            "time": self.time_anchor or "紧接上文",
            "pov_character": self.pov_character,
            "characters_involved": list(self.characters),
            "characters": list(self.characters),
            "goal": self.summary,
            "summary": self.summary,
            "want": self.want,
            "obstacle": self.obstacle,
            "turn": self.turn,
            "exit_state": self.exit_state,
            "value_shift": self.value_shift,
            "subtext": self.subtext,
            "sensory_anchor": self.sensory_anchor,
            "reaction_focus": self.reaction_focus,
            "mood": self.mood,
            "target_words": self.target_words,
            "narrative_focus": self.narrative_focus,
        }


class ChapterBeatSheet(BaseModel):
    """编剧室产出的统一章节任务书与节拍表。"""

    chapter_number: int = Field(..., ge=1)
    title: str = Field(default="")
    goal: str = Field(default="", description="本章核心推进目标（价值/局势变化）")
    opening_connection: str = Field(
        default="",
        description="开头第一段如何自然承接上一章场记板（时间/地点/动作）",
    )
    beats: list[StoryBeat] = Field(default_factory=list)
    target_words: int = Field(default=2800, ge=800)
    chapter_type: str = Field(default="buildup")
    tone_notes: str = Field(default="", description="本章叙事语感与节奏变化提示")
    end_hook: str = Field(default="", description="章末自然生出的悬念或新代价（具体内容）")
    end_hook_type: str = Field(default="")

    # 账本硬约束
    must_fulfill_debts: list[str] = Field(default_factory=list)
    must_collect_foreshadowings: list[str] = Field(default_factory=list)
    world_facts_to_respect: list[str] = Field(default_factory=list)
    active_characters: list[str] = Field(default_factory=list)

    # 事前差异化防重复
    novelty_requirement: str = Field(
        default="",
        description="相对近 5-8 章，本章在地点/冲突/解决手段上的差异化设计",
    )
    forbidden_beats: list[str] = Field(default_factory=list)
    overused_beats: list[str] = Field(default_factory=list)

    def to_scene_plans(self) -> list[dict[str, Any]]:
        return [b.to_scene_plan_dict() for b in self.beats]

    def format_for_writer(self) -> str:
        """渲染成供 DraftWriter 整章一气呵成写作的高信噪比任务书。"""
        lines = [
            f"【第{self.chapter_number}章 编剧室节拍表：{self.title or f'第{self.chapter_number}章'}】",
            f"- 核心目标：{self.goal}",
        ]
        if self.opening_connection:
            lines.append(f"- 开篇承接：{self.opening_connection}")
        if self.tone_notes:
            lines.append(f"- 节奏与语感：{self.tone_notes}")
        if self.novelty_requirement:
            lines.append(f"- 差异化要求：{self.novelty_requirement}")

        if self.beats:
            lines.append("\n【因果节拍推进（请一气呵成自然过渡，切勿每节拍强行收尾重启）】")
            for b in self.beats:
                header = f"节拍{b.beat_number}"
                if b.title:
                    header += f"「{b.title}」"
                meta = []
                if b.time_anchor:
                    meta.append(f"时间:{b.time_anchor}")
                if b.location:
                    meta.append(f"地点:{b.location}")
                if b.pov_character:
                    meta.append(f"视角:{b.pov_character}")
                if b.characters:
                    meta.append("出场:" + "、".join(b.characters))
                lines.append(f"{header}（{' | '.join(meta)}）")
                if b.want:
                    lines.append(f"  · 意图：{b.want}")
                if b.obstacle:
                    lines.append(f"  · 阻碍/变故：{b.obstacle}")
                if b.turn:
                    lines.append(f"  · 因果转折：{b.turn}")
                if b.value_shift:
                    lines.append(f"  · 情绪/价值翻转：{b.value_shift}")
                if b.subtext:
                    lines.append(f"  · 潜台词博弈：{b.subtext}")
                if b.sensory_anchor:
                    lines.append(f"  · 感官/物感锚点：{b.sensory_anchor}")
                if b.reaction_focus:
                    lines.append(f"  · 情绪消化/反应镜头：{b.reaction_focus}")
                if b.exit_state:
                    lines.append(f"  · 出口状态：{b.exit_state}")
                if not (b.want or b.obstacle or b.turn) and b.summary:
                    lines.append(f"  · 概要：{b.summary}")

        if self.end_hook:
            hook_tag = f"（{self.end_hook_type}）" if self.end_hook_type else ""
            lines.append(f"\n- 章尾钩子{hook_tag}：{self.end_hook}")

        obligations = []
        for d in self.must_fulfill_debts[:5]:
            obligations.append(f"兑现债务：{d}")
        for f in self.must_collect_foreshadowings[:5]:
            obligations.append(f"回收伏笔：{f}")
        if obligations:
            lines.append("\n【本章必须落地的伏笔与债务】")
            for item in obligations:
                lines.append(f"- {item}")

        if self.world_facts_to_respect:
            lines.append("\n【不可违背的前文事实】")
            for wf in self.world_facts_to_respect[:8]:
                lines.append(f"- {wf}")

        if self.forbidden_beats or self.overused_beats:
            lines.append("\n【避免套路重复】")
            if self.forbidden_beats:
                lines.append("- 近几章已用过，本章禁止复用或换皮：" + "、".join(self.forbidden_beats))
            if self.overused_beats:
                lines.append("- 全书高频桥段，尽量避开：" + "、".join(self.overused_beats))

        return "\n".join(lines)


__all__ = [
    "CharacterHandoffState",
    "BeatSignature",
    "ChapterHandoff",
    "StoryBeat",
    "ChapterBeatSheet",
]
