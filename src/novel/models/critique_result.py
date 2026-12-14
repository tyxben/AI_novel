"""CritiqueResult — Reviewer 产出的结构化审稿报告。

Phase 2-β 架构重构：合并 QualityReviewer + ConsistencyChecker + StyleKeeper
为单一 Reviewer agent。Reviewer 不再打分，只标问题 + 出具建议。

字段设计（参考 ``specs/architecture-rework-2026/DESIGN.md`` Part 2 A5）：

- ``strengths``：本章优点（保留）
- ``issues``：待修问题（按 ``severity`` 分级）
- ``specific_revisions``：段落级修改建议（喂给 Writer.refine 的原料）
- ``overall_assessment``：≤200 字总评
- ``style_overuse_hits``：StyleProfile 命中（本书口头禅的回响）
- ``consistency_flags``：与 Ledger 事实冲突的点
- ``need_rewrite``：信息标签（仅供作者参考，不触发任何自动行为）

严格与旧 QualityReport 区别：
- 无 ``scores`` / ``retention_scores`` / ``quality_score`` 字段
- 无 ``rule_check`` 子字段（RuleCheckResult 已随 quality_check_tool 一起砍）
- ``need_rewrite`` 退化为信息标签，不再触发 Writer 回写

本模型旨在被 ``Reviewer.review()`` 返回，写进 ``state["current_chapter_quality"]``
继续走 state_writeback 持久化。未来（Phase 3+）可替换到一个更明确的
``critique_report`` state 字段里。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


IssueType = Literal[
    "pacing",
    "characterization",
    "world_consistency",
    "dialogue",
    "trope_overuse",
    "transition",
    "logic",
    "consistency",              # 与 ledger 冲突
    "style_overuse",            # 本书口头禅过密
    "cross_chapter_verbatim",   # 跨章 verbatim 复读（C 阶段 P2 兜底网，2026-04-28）
    "brief_fulfillment",        # 章节任务书未兑现（BriefValidator，reviewer_node 并入）
    "cross_chapter_repetition", # 与近 N 章桥段/场景雷同（P0-2 checklist 跨章项）
    "prose_register",           # 过于口语化 / 口水话 / 违背书面语域（Writers' Room 新增）
    "narrative_immersion",      # 叙事干瘪平淡 / 电报体碎段 / 缺画面感与反应镜头
    "other",
]


Severity = Literal["low", "medium", "high"]


# ---------------------------------------------------------------------------
# P1-2 问题分级处置：dimension → 处置级别映射
# ---------------------------------------------------------------------------
#
# 三级处置（集中一处可配；改动只需动这张表）：
#
# - ``prose``：文笔/对话/描写类。只记录，由作者手动走 apply_feedback。
# - ``chapter_structure``：章节结构级（没推进主冲突、没兑现 brief、与上章
#   脱节、桥段雷同复用等）。severity=high 时回流 ChapterPlanner 重出 brief
#   重写本章（每章最多 1 次 replan，防循环）。
# - ``outline``：大纲/卷级方向矛盾（与已建立世界观/前文事实冲突、里程碑
#   错位等）。不修本章，记入卷级待办供 settle_volume 消费 + decision 留痕。

IssueLevel = Literal["prose", "chapter_structure", "outline"]

LEVEL_BY_ISSUE_TYPE: dict[str, IssueLevel] = {
    # chapter_structure：重出 brief 再写本章即可解决的结构问题
    "pacing": "chapter_structure",
    "brief_fulfillment": "chapter_structure",
    "transition": "chapter_structure",
    "logic": "chapter_structure",
    "cross_chapter_repetition": "chapter_structure",
    "cross_chapter_verbatim": "chapter_structure",
    # outline：涉及已建立世界观/前文事实/卷级方向，重写本章未必能解决
    "world_consistency": "outline",
    "consistency": "outline",
    # prose：文笔执行层问题（high 级可在图内回流 LineEditor 局部提纯）
    "prose_register": "prose",
    "narrative_immersion": "prose",
    "dialogue": "prose",
    "trope_overuse": "prose",
    "style_overuse": "prose",
    "characterization": "prose",
    "other": "prose",
}

_LINE_EDIT_ELIGIBLE_TYPES: frozenset[str] = frozenset({
    "prose_register",
    "narrative_immersion",
    "dialogue",
    "trope_overuse",
    "style_overuse",
})

# 未知 dimension 一律落 prose（动作最少、最安全的一档）
_DEFAULT_ISSUE_LEVEL: IssueLevel = "prose"


def issue_level(issue_type: str) -> IssueLevel:
    """dimension → 处置级别。未知类型落 ``prose``。"""
    return LEVEL_BY_ISSUE_TYPE.get(issue_type, _DEFAULT_ISSUE_LEVEL)


class CritiqueIssue(BaseModel):
    """单条具体问题。

    ``level``（P1-2）为处置级别，缺省时由 ``type`` 按
    ``LEVEL_BY_ISSUE_TYPE`` 自动推导；显式传入优先（测试/人工修正用）。
    旧持久化数据无 level 字段时反序列化自动回填，向后兼容。
    """

    type: IssueType = "other"
    severity: Severity = "medium"
    level: IssueLevel | None = Field(
        default=None,
        description="处置级别：prose / chapter_structure / outline（缺省按 type 推导）",
    )
    quote: str = Field(default="", description="原文引用片段（≤200字，自动截断）")
    reason: str = Field(default="", description="问题描述")

    @field_validator("quote")
    @classmethod
    def _trim_quote(cls, v: str) -> str:
        return (v or "")[:200]

    @model_validator(mode="after")
    def _fill_level(self) -> "CritiqueIssue":
        if self.level is None:
            self.level = issue_level(self.type)
        return self


class Revision(BaseModel):
    """具体修改建议。"""

    target: str = Field(default="", description="原文引用片段（≤300字）")
    suggestion: str = Field(default="", description="建议改成什么样")

    @field_validator("target", "suggestion")
    @classmethod
    def _trim(cls, v: str) -> str:
        return (v or "")[:300]


class ConsistencyFlag(BaseModel):
    """Ledger 一致性标记（Reviewer 从 LedgerStore 快照检查的结果）。"""

    type: str = Field(
        default="other",
        description=(
            "标记类型：character_state / world_fact / foreshadowing / "
            "debt / other"
        ),
    )
    severity: Severity = "medium"
    detail: str = Field(default="", description="冲突描述")
    ref_chapter: int | None = Field(
        default=None, description="冲突涉及的历史章节号（若适用）"
    )


class CritiqueResult(BaseModel):
    """Reviewer 输出。

    所有字段均可为空；下游（state_writeback / UI）必须防御性取值。
    """

    chapter_number: int = Field(default=0, ge=0)
    strengths: list[str] = Field(default_factory=list)
    issues: list[CritiqueIssue] = Field(default_factory=list)
    specific_revisions: list[Revision] = Field(default_factory=list)
    overall_assessment: str = Field(
        default="", description="≤200 字总评"
    )

    # --- 附加信息通道 ---
    style_overuse_hits: list[str] = Field(
        default_factory=list,
        description="StyleProfile.detect_overuse 命中的短语（本书口头禅）",
    )
    consistency_flags: list[ConsistencyFlag] = Field(
        default_factory=list,
        description="与 LedgerStore 快照不一致的标记",
    )

    # --- 信息标签（不触发任何自动行为）---
    need_rewrite: bool = Field(
        default=False,
        description=(
            "信息标签：Reviewer 建议本章值得重写。"
            "仅供作者参考，不驱动任何写入。"
        ),
    )

    raw_response: str = Field(default="", exclude=True)

    # ------------------------------------------------------------------
    # Derived helpers
    # ------------------------------------------------------------------

    @property
    def high_severity_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "high")

    @property
    def medium_severity_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "medium")

    @property
    def needs_refine(self) -> bool:
        """是否值得再走一轮 refine（同 ChapterCritic 旧语义）。

        保留给 ``refine_loop`` 兼容：有任一 high 或 ≥2 medium 即认为值得。
        """
        return self.high_severity_count > 0 or self.medium_severity_count >= 2

    def to_writer_prompt(self) -> str:
        """格式化成给 Writer.refine 用的提示（兼容 ChapterCritic 旧接口）。"""
        if not self.issues and not self.specific_revisions:
            return ""
        lines = ["## 编辑批注（请按下列建议精修，保留 strengths 部分）"]
        if self.strengths:
            lines.append("\n### 保留的优点")
            for s in self.strengths[:5]:
                lines.append(f"- {s}")
        if self.issues:
            lines.append("\n### 待修问题")
            for i in self.issues:
                tag = {
                    "high": "[HIGH]",
                    "medium": "[MED]",
                    "low": "[LOW]",
                }.get(i.severity, "-")
                quote = f"「{i.quote}」" if i.quote else ""
                lines.append(f"- {tag} [{i.type}] {quote} {i.reason}")
        if self.specific_revisions:
            lines.append("\n### 具体改写建议")
            for r in self.specific_revisions[:8]:
                target = f"原: {r.target}" if r.target else ""
                lines.append(f"- {target}\n  改: {r.suggestion}")
        if self.style_overuse_hits:
            lines.append("\n### 本书口头禅（过密，考虑换说法）")
            lines.append("、".join(self.style_overuse_hits[:15]))
        if self.consistency_flags:
            lines.append("\n### 一致性提醒")
            for f in self.consistency_flags[:10]:
                ref = (
                    f"（参考第{f.ref_chapter}章）"
                    if f.ref_chapter is not None
                    else ""
                )
                lines.append(f"- [{f.type}/{f.severity}] {f.detail}{ref}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# P1-2 问题分桶（pipeline 分级处置入口）
# ---------------------------------------------------------------------------


def triage_issues(issues: list) -> dict[str, list[dict]]:
    """把 CritiqueIssue / issue-dict 混合列表按处置级别分桶。

    Args:
        issues: ``CritiqueIssue`` 或其 ``model_dump()`` dict（reviewer_node
            写进 ``state["current_chapter_quality"]["issues"]`` 的形态）。

    Returns:
        ``{"prose": [...], "chapter_structure": [...], "outline": [...],
        "replan_triggers": [...]}``，元素统一为 dict；
        ``replan_triggers`` 是 ``chapter_structure`` 且 ``severity=high``
        的子集（回流 ChapterPlanner 的触发条件）。
    """
    buckets: dict[str, list[dict]] = {
        "prose": [],
        "chapter_structure": [],
        "outline": [],
        "replan_triggers": [],
        "line_edit_triggers": [],
    }
    for item in issues or []:
        if isinstance(item, CritiqueIssue):
            d = item.model_dump()
        elif isinstance(item, dict):
            d = item
        else:
            continue
        level = d.get("level") or issue_level(str(d.get("type") or "other"))
        if level not in ("prose", "chapter_structure", "outline"):
            level = _DEFAULT_ISSUE_LEVEL
        entry = {
            "type": str(d.get("type") or "other"),
            "severity": str(d.get("severity") or "medium"),
            "level": level,
            "reason": str(d.get("reason") or ""),
        }
        buckets[level].append(entry)
        if level == "chapter_structure" and entry["severity"] == "high":
            buckets["replan_triggers"].append(entry)
        if (
            level == "prose"
            and entry["severity"] == "high"
            and entry["type"] in _LINE_EDIT_ELIGIBLE_TYPES
        ):
            buckets["line_edit_triggers"].append(entry)
    return buckets


# ---------------------------------------------------------------------------
# Backwards-compat aliases
# ---------------------------------------------------------------------------

# 旧 ChapterCritic 代码里 Issue/Revision 是独立类；保留别名让外部引用平滑。
Issue = CritiqueIssue
