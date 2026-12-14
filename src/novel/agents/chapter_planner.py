"""ChapterPlanner — Phase 2-δ consolidated chapter brain.

Consolidates three previously-separate Agents / services into one:

* ``DynamicOutlinePlanner`` — pre-write outline revision based on what
  actually happened in earlier chapters.  (removed file)
* ``PlotPlanner`` — decomposes a chapter outline into concrete scenes.
  (removed file)
* ``HookGenerator`` — suggests / strengthens chapter-end suspense.
  (removed file)

Why merge? The three stages all need the same Ledger snapshot (debts,
foreshadowings, active characters).  Running them as separate LangGraph
nodes meant assembling that context three times; more importantly it
split the "what this chapter should accomplish" decision across nodes.

The new flow is::

    chapter_planner  (brief + scenes + hook)  →  writer  →  reviewer  →  state_writeback

``ChapterPlanner`` pulls the Ledger snapshot through
:class:`BriefAssembler` and writes the resulting ``ChapterBrief`` back
onto ``current_chapter_outline.chapter_brief`` so the Writer prompt
keeps working unchanged.

Backwards compatibility:
    * ``state["current_scenes"]`` — still a ``list[dict]`` (scene plans)
    * ``state["current_chapter_outline"]`` — dict, possibly revised
    * ``state["current_chapter_outline"]["chapter_brief"]`` — legacy dict
      filled from ``ChapterBrief.to_legacy_chapter_brief()`` + the LLM-
      derived scene hints, so the Writer's existing prompt section works.

See ``specs/architecture-rework-2026/DESIGN.md`` Part 2 A3 / Part 3 B2.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional

try:
    from langchain_core.runnables import RunnableConfig
except ImportError:  # pragma: no cover
    RunnableConfig = dict  # type: ignore[misc, assignment]

from src.llm.llm_client import LLMClient, LLMResponse, create_llm_client
from src.novel.llm_utils import get_stage_llm_config
from src.novel.models.chapter import MoodTag
from src.novel.models.chapter_brief import (
    ChapterBrief,
    ChapterBriefProposal,
    SceneSummary,
)
from src.novel.models.chapter_handoff import (
    ChapterBeatSheet,
    ChapterHandoff,
    StoryBeat,
)
from src.novel.models.character import CharacterProfile
from src.novel.models.novel import ChapterOutline
from src.novel.services.prev_tail_summarizer import (
    has_long_verbatim_overlap,
    summarize_previous_tail,
)
from src.novel.utils import extract_json_from_llm

if TYPE_CHECKING:  # pragma: no cover
    from src.novel.services.brief_assembler import BriefAssembler
    from src.novel.services.ledger_store import LedgerStore

log = logging.getLogger("novel.chapter_planner")

# ---------------------------------------------------------------------------
# Constants (copied from legacy plot_planner; kept minimal)
# ---------------------------------------------------------------------------

_MOOD_VALUES: dict[str, str] = {tag.value: tag.value for tag in MoodTag}

# chapter_type → target_words multiplier (DESIGN.md Part 6).  Base word
# target comes from the ChapterOutline; missing outlines fall back to
# the default 2500.
_CHAPTER_TYPE_MULTIPLIER: dict[str, float] = {
    "setup": 0.8,
    "buildup": 1.0,
    "climax": 1.5,
    "resolution": 1.2,
    "interlude": 0.6,
}

# Mood → default chapter_type mapping (keeps old MoodTag chapters working).
_MOOD_TO_CHAPTER_TYPE: dict[str, str] = {
    MoodTag.BUILDUP.value: "buildup",
    MoodTag.SMALL_WIN.value: "buildup",
    MoodTag.BIG_WIN.value: "climax",
    MoodTag.TRANSITION.value: "interlude",
    MoodTag.HEARTBREAK.value: "buildup",
    MoodTag.TWIST.value: "climax",
    MoodTag.DAILY.value: "interlude",
}

_DEFAULT_SCENE_COUNT = 3

# Strong hook indicators carried over from the old HookGenerator
_STRONG_HOOK_PATTERNS = [
    re.compile(r"[？?！!]\s*$"),
    re.compile(r"(突然|忽然|猛然|骤然)[^。]*[。！？]\s*$"),
    re.compile(r"(?:就在这时|与此同时|可就在|然而)[^。]*[。！？]\s*$"),
    re.compile(r"[^。]{0,30}(?:不见了|消失了|没了|断了)[。！？]\s*$"),
    re.compile(r"[\u2026\u22ef]{2,}\s*$"),
]

# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """\
你是一位网文章节规划师兼资深编剧室主笔，在写章之前用专业编剧的“因果节拍表（Beat Sheet）”思维为作家做好规划：
1. 严格承接上章场记板（时间、地点、在场人物即时状态、未完悬念），写明开篇第一段如何无缝衔接（opening_connection）
2. 对比近 5-8 章的「地点/冲突/解决手段」历史表，主动做差异化设计（novelty_requirement：三项至少变换两项，杜绝桥段与解决方式套路化）
3. 把本章设计为 2-4 个以“因此/但是（Therefore/But）”因果咬合的节拍（scenes），绝不是孤立拼凑的流水账：
   - 每个节拍必须给足 location（明确地点）、time_anchor（明确时间）、pov_character（视角人物）、want（此刻意图）、obstacle（阻碍/变故）、turn（局势转折）、exit_state（留给下一节拍的状态）
   - **戏剧张力与电影感四件套**（每个节拍必填，防止正文写干写平）：
     · value_shift：本节拍的价值/情绪极性翻转（如“占优→骤然被动”或“看似僵局→借细节反客为主”）
     · subtext：台面下的真实算盘（人物表面在谈什么，暗地里真正在试探/施压/隐瞒什么，杜绝纯问答式对白）
     · sensory_anchor：1-2 个具象感官/物感锚点（光线、声响、气味、器物肌理或环境细节，绝不在真空舞台里推进）
     · reaction_focus：情绪消化槽（Sequel：主角顶着压力的瞬时权衡或反差心态）或旁观者反应镜头（Reaction Shot：对手微失态、周围人的神态变化）
   - 至少在 1 个关键转折后留出简短的 Sequel 情绪消化/权衡呼吸，不要全程匀速问答轰炸
4. 从本章因果自然生出一个具体的章尾钩子（end_hook，不是生硬“突然出现神秘人”）

返回严格 JSON（不要加额外文字）：
{
  "revised_goal": "本章核心局势/价值变化目标（如无需修正则沿用原目标）",
  "revision_reason": "修正原因；无修正写 'no_revision'",
  "opening_connection": "第一段如何紧接上章定格时间/地点/动作的具体设计",
  "novelty_requirement": "相对近几章，本章在地点、冲突形态或解决手段上的具体变换",
  "scenes": [
    {
      "scene_number": 1,
      "title": "节拍标题",
      "location": "具体地点（必填）",
      "time_anchor": "具体时间点（必填，如紧接上章/次日清晨）",
      "pov_character": "本节拍视角人物",
      "characters_involved": ["角色A"],
      "want": "视角人物本节拍想达成什么",
      "obstacle": "遇到什么意外、阻力或对手反应",
      "turn": "因此/但是引发的局势翻转",
      "value_shift": "情绪/局势极性翻转（如：被动受制→反客为主）",
      "subtext": "台面下各方真实意图与试探（如：表面寒暄协商，实则暗探对方底牌）",
      "sensory_anchor": "本节拍具象物感与环境细节（如：冷雨敲窗、指尖微凉、远处渐近的脚步声）",
      "reaction_focus": "主角顶压权衡、对手微失态或周围人的神态反应镜头",
      "exit_state": "节拍结束时的局面与人物状态",
      "summary": "一句话概括本节拍核心推进",
      "mood": "蓄力|小爽|大爽|过渡|虐心|反转|日常",
      "tension_level": 0.5,
      "target_words": 900,
      "narrative_focus": "对话|动作|描写|心理"
    }
  ],
  "tone_notes": "本章整体书面语感、景别/节奏起伏（哪处放慢特写、哪处加快交锋）与情绪反差提示",
  "end_hook": "具体的一句章尾悬念或新代价",
  "end_hook_type": "悬疑|危机|反转|情感|发现"
}

规划硬原则：
- 第一个节拍的 location 和 time_anchor 必须与上章场记板严格连续，严禁无交代瞬移或跳过未完事件
- 节拍之间是因果链（上一节拍的 exit_state 直接触发下一节拍），绝不允许每节拍独立收尾再重启
- 账本给出的“应兑现债务”和“应回收伏笔”必须明确落位到某个节拍中
- 严格遵守账本角色状态（已死/重伤/离场角色禁止违背）
- 严禁复用桥段负面清单中的桥段或其换皮变体
- 若有上轮审稿退稿意见，必须逐条通过调整节拍结构彻底解决
"""

_USER_TEMPLATE = """\
## 原始章纲（第 {chapter_number} 章）
- 标题：{title}
- 目标：{goal}
- 关键事件：{key_events}
- 情绪基调：{mood}
- 涉及角色：{involved_characters}
- 目标字数：{target_words}

## 上章场记板（第 1 节拍必须无缝承接）
{previous_handoff_block}

## 近章实录摘要（已发生剧情，严禁重复或矛盾）
{previous_summaries}

## 近章桥段与手段对照表（本章须在地点/冲突/解决方式上至少变换两项）
{recent_beats_table}

## 账本快照（来自 Ledger，必须遵守）
{ledger_block}

## 连续性约束
{continuity_brief}

## 桥段负面清单（系统注入的硬约束，规划场景时必须避开）
{beat_constraints_block}

## 上轮审稿结构问题（图内 replan 回流；非空时新规划必须逐条解决）
{replan_block}

## 后续章纲（保持兼容）
{upcoming_outlines}

请给出本章的完整编剧室节拍规划 JSON。"""


# ---------------------------------------------------------------------------
# ChapterPlanner
# ---------------------------------------------------------------------------


class ChapterPlanner:
    """Chapter-level brain: brief + scene decomposition + end-hook.

    Pulls Ledger context via :class:`BriefAssembler` on every call so the
    resulting ``ChapterBrief`` reflects current narrative state rather
    than the stale outline snapshot.

    Args:
        llm_client: sync LLM client.
        ledger: optional ``LedgerStore``.  Absent → Ledger-derived
            sections stay empty (planner still produces a brief).
        brief_assembler: optional pre-built ``BriefAssembler``.  When
            ``None`` and ``ledger`` is given, one will be lazily created.
        config: reserved for future knobs.
    """

    def __init__(
        self,
        llm_client: LLMClient,
        ledger: "LedgerStore | None" = None,
        brief_assembler: "BriefAssembler | None" = None,
        config: dict | None = None,
    ) -> None:
        self.llm = llm_client
        self.ledger = ledger
        self._brief_assembler = brief_assembler
        self.config = config or {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def propose_chapter_brief(
        self,
        novel: Any,
        volume_number: int,
        chapter_number: int,
        chapter_outline: ChapterOutline | dict | None = None,
        previous_tail: str | None = None,
        previous_summaries: str = "",
        continuity_brief: str = "",
        upcoming_outlines: str = "",
        forbidden_beats: list[str] | None = None,
        overused_beats: list[str] | None = None,
        replan_issues: list[str] | None = None,
        previous_handoff: dict[str, Any] | ChapterHandoff | None = None,
        recent_beat_signatures: list[dict[str, Any]] | None = None,
    ) -> ChapterBriefProposal:
        """Produce a ``ChapterBriefProposal`` (with Writers' Room beat sheet) for *chapter_number*."""
        forbidden = [str(b) for b in (forbidden_beats or []) if b]
        overused = [str(b) for b in (overused_beats or []) if b]
        replan = [str(s) for s in (replan_issues or []) if s][:10]
        # Normalize outline input
        co = self._normalize_outline(chapter_outline, chapter_number)

        # Pull Ledger context
        ledger_ctx = self._ledger_context(novel, volume_number, chapter_number)

        # Build previous-chapter handoff block (真正喂进 Planner LLM，修复原先算了没传的 Bug！)
        handoff_obj: ChapterHandoff | None = None
        if isinstance(previous_handoff, ChapterHandoff):
            handoff_obj = previous_handoff
        elif isinstance(previous_handoff, dict) and previous_handoff:
            try:
                handoff_obj = ChapterHandoff(**previous_handoff)
            except Exception:
                handoff_obj = None

        # 仅在缺少结构化场记板且存在上章文本时降级调用 PrevTailSummarizer
        if handoff_obj is not None and handoff_obj.unresolved_moment:
            tail_summary = handoff_obj.unresolved_moment
        else:
            tail_summary = self._summarize_previous_tail(previous_tail or "")
        prev_end_hook = self._lookup_previous_end_hook(novel, chapter_number)

        handoff_parts: list[str] = []
        if handoff_obj is not None:
            formatted = handoff_obj.format_for_prompt()
            if formatted:
                handoff_parts.append(formatted)
        elif tail_summary:
            handoff_parts.append(f"- 上章定格状态：{tail_summary}")
        if prev_end_hook:
            handoff_parts.append(f"- 上章留下的钩子：{prev_end_hook}")
        previous_handoff_block = (
            "\n".join(handoff_parts)
            if handoff_parts
            else ("（第一章开篇，无前章场记板）" if chapter_number == 1 else "（无上章场记板）")
        )

        # Call LLM
        (
            scenes_raw,
            revised_goal,
            tone_notes,
            end_hook,
            end_hook_type,
            opening_connection,
            novelty_requirement,
        ) = self._call_llm(
            chapter_outline=co,
            chapter_number=chapter_number,
            previous_handoff_block=previous_handoff_block,
            previous_summaries=previous_summaries,
            recent_beat_signatures=recent_beat_signatures or [],
            continuity_brief=continuity_brief,
            ledger_ctx=ledger_ctx,
            upcoming_outlines=upcoming_outlines,
            forbidden_beats=forbidden,
            overused_beats=overused,
            replan_issues=replan,
        )

        # Validate / normalize scenes (保留完整时空与因果节拍字段)
        target_words = self._resolve_target_words(co)
        scenes = self._validate_scenes(scenes_raw, target_words)

        # Build structured ChapterBrief
        brief = ChapterBrief(
            chapter_number=chapter_number,
            goal=revised_goal or (co.goal if co else ""),
            opening_connection=opening_connection or "",
            novelty_requirement=novelty_requirement or "",
            scenes=[
                SceneSummary(
                    summary=s.get("summary", ""),
                    characters=s.get("characters_involved", []) or [],
                    title=s.get("title"),
                    location=s.get("location"),
                    time_anchor=s.get("time_anchor") or s.get("time"),
                    pov_character=s.get("pov_character"),
                    want=s.get("want"),
                    obstacle=s.get("obstacle"),
                    turn=s.get("turn"),
                    exit_state=s.get("exit_state"),
                    value_shift=s.get("value_shift"),
                    subtext=s.get("subtext"),
                    sensory_anchor=s.get("sensory_anchor"),
                    reaction_focus=s.get("reaction_focus"),
                    target_words=s.get("target_words"),
                    mood=s.get("mood"),
                    tension_level=s.get("tension_level"),
                    narrative_focus=s.get("narrative_focus"),
                )
                for s in scenes
            ],
            must_collect_foreshadowings=list(
                ledger_ctx.get("must_collect_foreshadowings", [])
            ),
            must_fulfill_debts=list(
                ledger_ctx.get("must_fulfill_debts", [])
            ),
            active_characters=list(ledger_ctx.get("active_characters", [])),
            world_facts_to_respect=list(
                ledger_ctx.get("world_facts_to_respect", [])
            ),
            target_words=target_words,
            chapter_type=self._resolve_chapter_type(co),
            tone_notes=tone_notes or "",
            end_hook=end_hook or "",
            end_hook_type=end_hook_type or "",
            previous_chapter_tail_summary=tail_summary,
            previous_chapter_end_hook=prev_end_hook,
            forbidden_beats=forbidden,
            overused_beats=overused,
        )

        return ChapterBriefProposal(
            brief=brief,
            source="chapter_planner",
            warnings=list(ledger_ctx.get("warnings", [])),
            scene_plans=scenes,
        )

    def update_chapter_brief(
        self,
        brief: dict | ChapterBrief,
        edits: dict,
    ) -> ChapterBriefProposal:
        """Merge *edits* into *brief* and return an updated proposal.

        Used for manual author edits.  ``brief`` may be a dict (legacy
        serialization) or a ``ChapterBrief``; *edits* is a shallow
        override dict.
        """
        if isinstance(brief, ChapterBrief):
            data = brief.model_dump()
        elif isinstance(brief, dict):
            data = dict(brief)
        else:
            raise TypeError(f"Unsupported brief type: {type(brief).__name__}")

        # Apply edits, preserving nested scenes when not explicitly edited
        for key, value in (edits or {}).items():
            data[key] = value

        # Coerce scenes if passed as list[dict]
        scenes_in = data.get("scenes") or []
        scenes: list[SceneSummary] = []
        for s in scenes_in:
            if isinstance(s, SceneSummary):
                scenes.append(s)
            elif isinstance(s, dict):
                try:
                    scenes.append(SceneSummary(**s))
                except Exception:
                    # Skip malformed scene edits rather than failing hard
                    log.debug("malformed scene edit skipped: %r", s)
        data["scenes"] = scenes

        updated = ChapterBrief(**data)
        scene_plans = [self._scene_summary_to_plan_dict(s, i) for i, s in enumerate(scenes)]
        return ChapterBriefProposal(
            brief=updated,
            source="manual_edit",
            warnings=[],
            scene_plans=scene_plans,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _ledger_context(
        self,
        novel: Any,
        volume_number: int,
        chapter_number: int,
    ) -> dict[str, Any]:
        assembler = self._brief_assembler
        if assembler is None and self.ledger is not None:
            from src.novel.services.brief_assembler import BriefAssembler

            # Build an assembler that only consumes the ledger. Legacy
            # rule-based fields (dead-chars / hooks) come from the
            # pipeline's own ContinuityService call earlier in the flow.
            assembler = BriefAssembler(ledger=self.ledger)
            self._brief_assembler = assembler

        if assembler is None:
            # Still give callers a sensible ``active_characters`` default
            # by falling back to the novel roster — mirrors
            # ``BriefAssembler._default_active_characters``.
            from src.novel.services.brief_assembler import BriefAssembler as _BA
            return {
                "must_collect_foreshadowings": [],
                "must_fulfill_debts": [],
                "active_characters": _BA._default_active_characters(novel),
                "world_facts_to_respect": [],
                "pending_milestones": [],
                "warnings": ["no_ledger_or_assembler"],
            }

        return assembler.assemble_for_chapter(
            novel=novel,
            volume_number=volume_number,
            chapter_number=chapter_number,
        )

    def _call_llm(
        self,
        chapter_outline: ChapterOutline | None,
        chapter_number: int,
        previous_summaries: str,
        continuity_brief: str,
        ledger_ctx: dict[str, Any],
        upcoming_outlines: str,
        forbidden_beats: list[str] | None = None,
        overused_beats: list[str] | None = None,
        replan_issues: list[str] | None = None,
        previous_handoff_block: str = "",
        recent_beat_signatures: list[dict[str, Any]] | None = None,
    ) -> tuple[list[dict], str, str, str, str, str, str]:
        """Invoke the LLM; return (scenes, revised_goal, tone_notes, end_hook, hook_type, opening_connection, novelty_requirement)."""
        ledger_block = self._format_ledger_block(ledger_ctx)
        beat_block = self._format_beat_constraints_block(
            forbidden_beats or [], overused_beats or []
        )
        recent_beats_table = self._format_recent_beats_table(recent_beat_signatures or [])
        replan_block = (
            "\n".join(f"- {s}" for s in replan_issues)
            if replan_issues
            else "（无，本章为首次规划）"
        )

        if chapter_outline is not None:
            title = chapter_outline.title
            goal = chapter_outline.goal
            key_events = "、".join(chapter_outline.key_events or []) or "未指定"
            mood = chapter_outline.mood or "蓄力"
            involved = (
                "、".join(chapter_outline.involved_characters or [])
                or "未指定"
            )
            target_words = chapter_outline.estimated_words
        else:
            title = f"第{chapter_number}章"
            goal = ""
            key_events = "未指定"
            mood = "蓄力"
            involved = "未指定"
            target_words = 2500

        user_msg = _USER_TEMPLATE.format(
            chapter_number=chapter_number,
            title=title,
            goal=goal,
            key_events=key_events,
            mood=mood,
            involved_characters=involved,
            target_words=target_words,
            previous_handoff_block=previous_handoff_block or "（无上章场记板）",
            previous_summaries=previous_summaries or "（无前文）",
            recent_beats_table=recent_beats_table,
            ledger_block=ledger_block,
            continuity_brief=continuity_brief or "（无额外约束）",
            beat_constraints_block=beat_block,
            replan_block=replan_block,
            upcoming_outlines=upcoming_outlines or "（无后续章纲）",
        )

        messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_msg},
        ]

        try:
            response: LLMResponse = self.llm.chat(
                messages, temperature=0.6, json_mode=True, max_tokens=8192
            )
        except Exception as exc:
            log.warning("ChapterPlanner LLM call failed: %s", exc)
            return self._fallback_output(chapter_outline, chapter_number)

        if not response or not response.content:
            log.warning("ChapterPlanner LLM returned empty response")
            return self._fallback_output(chapter_outline, chapter_number)

        try:
            parsed = extract_json_from_llm(response.content)
        except Exception as exc:
            log.warning("ChapterPlanner JSON parse failed: %s", exc)
            return self._fallback_output(chapter_outline, chapter_number)

        scenes_raw = parsed.get("scenes")
        if not isinstance(scenes_raw, list) or not scenes_raw:
            scenes_raw = self._default_scenes(chapter_outline, chapter_number)

        revised_goal = parsed.get("revised_goal", "") or (
            chapter_outline.goal if chapter_outline else ""
        )
        tone_notes = str(parsed.get("tone_notes") or "")
        end_hook = str(parsed.get("end_hook") or "")
        end_hook_type = str(parsed.get("end_hook_type") or "")
        opening_connection = str(parsed.get("opening_connection") or "")
        novelty_requirement = str(parsed.get("novelty_requirement") or "")

        return (
            scenes_raw,
            revised_goal,
            tone_notes,
            end_hook,
            end_hook_type,
            opening_connection,
            novelty_requirement,
        )

    # ------------------------------------------------------------------
    # Formatting helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _format_ledger_block(ctx: dict[str, Any]) -> str:
        lines: list[str] = []
        if ctx.get("must_fulfill_debts"):
            lines.append("- 应兑现债务：")
            for d in ctx["must_fulfill_debts"][:5]:
                lines.append(f"  · {d}")
        if ctx.get("must_collect_foreshadowings"):
            lines.append("- 应回收伏笔：")
            for f in ctx["must_collect_foreshadowings"][:5]:
                lines.append(f"  · {f}")
        if ctx.get("active_characters"):
            lines.append(
                "- 活跃角色：" + "、".join(ctx["active_characters"][:10])
            )
        if ctx.get("pending_milestones"):
            lines.append("- 待推进里程碑：")
            for m in ctx["pending_milestones"][:3]:
                lines.append(f"  · {m}")
        if ctx.get("world_facts_to_respect"):
            lines.append(
                "- 世界观事实（不可违反）：" + "、".join(
                    ctx["world_facts_to_respect"][:10]
                )
            )
        return "\n".join(lines) if lines else "（账本为空）"

    @staticmethod
    def _format_recent_beats_table(signatures: list[dict[str, Any]]) -> str:
        """渲染近 5-8 章地点/冲突/解决手段对照表，驱动事前差异化。"""
        if not signatures:
            return "（尚无历史节拍记录）"
        lines: list[str] = []
        for row in signatures[-8:]:
            ch_n = row.get("chapter_number", "?")
            parts = []
            if row.get("setting_type"):
                parts.append(f"地点:{row['setting_type']}")
            if row.get("conflict_type"):
                parts.append(f"冲突:{row['conflict_type']}")
            if row.get("resolution_mode"):
                parts.append(f"手段:{row['resolution_mode']}")
            if row.get("beats"):
                parts.append("桥段:" + "/".join(row["beats"][:3]))
            if not parts and row.get("summary"):
                parts.append(row["summary"][:60])
            if parts:
                lines.append(f"- 第{ch_n}章：{' | '.join(parts)}")
        return "\n".join(lines) if lines else "（尚无历史节拍记录）"

    @staticmethod
    def _format_beat_constraints_block(
        forbidden_beats: list[str], overused_beats: list[str]
    ) -> str:
        """格式化桥段负面清单（P1-1 BeatRegistry 系统注入数据）。"""
        lines: list[str] = []
        if forbidden_beats:
            lines.append(
                "- 硬性禁止（近几章已使用过，本章规划场景时不得再用这些桥段及其变体）："
                + "、".join(forbidden_beats)
            )
        if overused_beats:
            lines.append(
                "- 软性警告（全书已多次使用，尽量避免，除非剧情必须）："
                + "、".join(overused_beats)
            )
        return "\n".join(lines) if lines else "（登记库为空，无限制）"

    @staticmethod
    def _normalize_outline(
        outline: ChapterOutline | dict | None,
        chapter_number: int,
    ) -> ChapterOutline | None:
        if outline is None:
            return None
        if isinstance(outline, ChapterOutline):
            return outline
        if isinstance(outline, dict):
            try:
                data = dict(outline)
                data.setdefault("chapter_number", chapter_number)
                return ChapterOutline(**data)
            except Exception as exc:
                log.debug("ChapterOutline coerce failed: %s", exc)
                return None
        return None

    def _resolve_target_words(self, outline: ChapterOutline | None) -> int:
        if outline is None:
            return 2500
        base = int(outline.estimated_words or 2500)
        return max(300, base)

    @staticmethod
    def _resolve_chapter_type(outline: ChapterOutline | None) -> str:
        if outline is None:
            return "buildup"
        mood = getattr(outline, "mood", "") or ""
        return _MOOD_TO_CHAPTER_TYPE.get(mood, "buildup")

    @staticmethod
    def _scene_summary_to_plan_dict(
        scene: SceneSummary, idx: int
    ) -> dict[str, Any]:
        return {
            "scene_number": idx + 1,
            "title": scene.title or f"场景{idx + 1}",
            "location": scene.location or "",
            "time": scene.time_anchor or "",
            "time_anchor": scene.time_anchor or "",
            "pov_character": scene.pov_character or "",
            "want": scene.want or "",
            "obstacle": scene.obstacle or "",
            "turn": scene.turn or "",
            "exit_state": scene.exit_state or "",
            "value_shift": scene.value_shift or "",
            "subtext": scene.subtext or "",
            "sensory_anchor": scene.sensory_anchor or "",
            "reaction_focus": scene.reaction_focus or "",
            "summary": scene.summary,
            "goal": scene.summary,
            "characters_involved": list(scene.characters or []),
            "mood": scene.mood or "蓄力",
            "tension_level": scene.tension_level
            if scene.tension_level is not None
            else 0.5,
            "target_words": scene.target_words or 800,
            "narrative_focus": scene.narrative_focus or "描写",
        }

    # ------------------------------------------------------------------
    # Scene validation + fallbacks
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_scenes(
        scenes_raw: list[dict], total_words: int
    ) -> list[dict]:
        valid_moods = {tag.value for tag in MoodTag}
        valid_focuses = {"对话", "动作", "描写", "心理"}
        out: list[dict] = []
        n = max(len(scenes_raw), 1)

        for i, s in enumerate(scenes_raw):
            if not isinstance(s, dict):
                continue
            mood = s.get("mood", "蓄力")
            if mood not in valid_moods:
                mood = "蓄力"
            focus = s.get("narrative_focus", "描写")
            if focus not in valid_focuses:
                focus = "描写"
            try:
                tension = float(s.get("tension_level", 0.5))
            except (TypeError, ValueError):
                tension = 0.5
            tension = max(0.0, min(1.0, tension))
            try:
                tw = int(s.get("target_words", max(200, total_words // n)))
            except (TypeError, ValueError):
                tw = max(200, total_words // n)
            tw = max(200, tw)

            out.append({
                "scene_number": s.get("scene_number", i + 1),
                "title": s.get("title", f"场景{i + 1}"),
                "location": str(s.get("location") or "").strip(),
                "time": str(s.get("time_anchor") or s.get("time") or "").strip(),
                "time_anchor": str(s.get("time_anchor") or s.get("time") or "").strip(),
                "pov_character": str(s.get("pov_character") or "").strip(),
                "want": str(s.get("want") or "").strip(),
                "obstacle": str(s.get("obstacle") or "").strip(),
                "turn": str(s.get("turn") or "").strip(),
                "exit_state": str(s.get("exit_state") or "").strip(),
                "value_shift": str(s.get("value_shift") or "").strip(),
                "subtext": str(s.get("subtext") or "").strip(),
                "sensory_anchor": str(s.get("sensory_anchor") or "").strip(),
                "reaction_focus": str(s.get("reaction_focus") or "").strip(),
                "summary": s.get("summary", ""),
                "goal": s.get("goal") or s.get("summary", ""),
                "characters_involved": list(s.get("characters_involved") or []),
                "mood": mood,
                "tension_level": tension,
                "target_words": tw,
                "narrative_focus": focus,
                "foreshadowing_to_plant": s.get("foreshadowing_to_plant"),
                "foreshadowing_to_collect": s.get("foreshadowing_to_collect"),
            })
        if not out:
            return [
                {
                    "scene_number": i + 1,
                    "title": f"场景{i + 1}",
                    "summary": "",
                    "characters_involved": [],
                    "mood": "蓄力",
                    "tension_level": 0.5,
                    "target_words": max(200, total_words // _DEFAULT_SCENE_COUNT),
                    "narrative_focus": "描写",
                }
                for i in range(_DEFAULT_SCENE_COUNT)
            ]
        return out

    @staticmethod
    def _default_scenes(
        outline: ChapterOutline | None,
        chapter_number: int,
    ) -> list[dict]:
        target = (outline.estimated_words if outline else 2500) or 2500
        per = max(200, target // _DEFAULT_SCENE_COUNT)
        goal = outline.goal if outline else ""
        return [
            {
                "scene_number": i + 1,
                "title": f"第{chapter_number}章·场景{i + 1}",
                "summary": goal or "推进剧情",
                "mood": "蓄力",
                "target_words": per,
            }
            for i in range(_DEFAULT_SCENE_COUNT)
        ]

    def _fallback_output(
        self,
        outline: ChapterOutline | None,
        chapter_number: int,
    ) -> tuple[list[dict], str, str, str, str, str, str]:
        return (
            self._default_scenes(outline, chapter_number),
            outline.goal if outline else "",
            "",
            "",
            "",
            "",
            "",
        )

    # ------------------------------------------------------------------
    # Previous chapter continuity helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _has_long_verbatim_overlap(
        summary: str, source: str, min_len: int = 15
    ) -> bool:
        """Backwards-compatible thin wrapper — see
        :func:`src.novel.services.prev_tail_summarizer.has_long_verbatim_overlap`.
        """
        return has_long_verbatim_overlap(summary, source, min_len=min_len)

    def _summarize_previous_tail(self, previous_tail: str) -> str:
        """Backwards-compatible thin wrapper — see
        :func:`src.novel.services.prev_tail_summarizer.summarize_previous_tail`.
        """
        return summarize_previous_tail(self.llm, previous_tail)

    @staticmethod
    def _lookup_previous_end_hook(novel: Any, chapter_number: int) -> str:
        """Return the previous chapter's ``chapter_brief.end_hook``.

        Robust to the two canonical shapes the pipeline hands in:

        * a ``Novel`` Pydantic object with ``outline.chapters`` list
        * a raw dict with ``outline.chapters`` or legacy
          ``volumes[*].chapters`` entries

        Any failure to locate the prior chapter returns ``""``.
        """
        if novel is None or chapter_number is None or chapter_number < 2:
            return ""
        target = chapter_number - 1

        def _brief_from(obj: Any) -> dict[str, Any]:
            if obj is None:
                return {}
            if isinstance(obj, dict):
                return obj.get("chapter_brief") or {}
            return getattr(obj, "chapter_brief", {}) or {}

        def _match_in_list(chapters: Any) -> str:
            if not isinstance(chapters, list):
                return ""
            for ch in chapters:
                ch_num: Any = None
                if isinstance(ch, dict):
                    ch_num = ch.get("chapter_number")
                else:
                    ch_num = getattr(ch, "chapter_number", None)
                if ch_num == target:
                    brief = _brief_from(ch)
                    if isinstance(brief, dict):
                        hook = brief.get("end_hook", "")
                        return str(hook) if hook else ""
            return ""

        try:
            outline = None
            if isinstance(novel, dict):
                outline = novel.get("outline")
            else:
                outline = getattr(novel, "outline", None)

            chapters: Any = None
            if outline is not None:
                if isinstance(outline, dict):
                    chapters = outline.get("chapters")
                else:
                    chapters = getattr(outline, "chapters", None)
            hook = _match_in_list(chapters)
            if hook:
                return hook

            volumes: Any = None
            if isinstance(novel, dict):
                volumes = novel.get("volumes")
            else:
                volumes = getattr(novel, "volumes", None)
            if isinstance(volumes, list):
                for vol in volumes:
                    vol_chapters: Any = None
                    if isinstance(vol, dict):
                        vol_chapters = vol.get("chapters")
                    else:
                        vol_chapters = getattr(vol, "chapters", None)
                    hook = _match_in_list(vol_chapters)
                    if hook:
                        return hook
        except (AttributeError, KeyError, TypeError, IndexError) as exc:
            log.debug("previous_end_hook 查询失败: %s", exc)
            return ""
        return ""

    # ------------------------------------------------------------------
    # End-hook evaluation (absorbed from HookGenerator)
    # ------------------------------------------------------------------

    @staticmethod
    def evaluate_hook(chapter_text: str) -> dict[str, Any]:
        """Lightweight end-hook quality check kept for pipeline compatibility.

        Returns ``{"score": int, "hook_type": str, "needs_improvement": bool}``.
        No LLM call.  The old ``HookGenerator.generate_hook`` LLM rewrite
        path is intentionally not replicated here — ChapterPlanner writes
        the hook *before* the chapter, so post-hoc rewrites are redundant.
        """
        if not chapter_text:
            return {"score": 0, "hook_type": "none", "needs_improvement": True}
        tail = chapter_text.strip()[-300:]
        last = tail.split("\n")[-1] if "\n" in tail else tail
        score = 5
        hook_type = "neutral"
        for pat in _STRONG_HOOK_PATTERNS:
            if pat.search(last):
                score += 2
                hook_type = "strong"
                break
        return {
            "score": max(0, min(10, score)),
            "hook_type": hook_type,
            "needs_improvement": score < 6,
        }


# ---------------------------------------------------------------------------
# LangGraph node
# ---------------------------------------------------------------------------


def _build_beat_sheet_from_brief(
    brief: ChapterBrief,
    scene_plans: list[dict[str, Any]],
    title: str,
) -> ChapterBeatSheet:
    """将 ChapterBrief + scene_plans 统一组装为强类型 ChapterBeatSheet。"""
    beats: list[StoryBeat] = []
    for idx, sp in enumerate(scene_plans):
        beats.append(
            StoryBeat(
                beat_number=int(sp.get("scene_number") or (idx + 1)),
                title=str(sp.get("title") or f"节拍{idx + 1}"),
                location=str(sp.get("location") or ""),
                time_anchor=str(sp.get("time_anchor") or sp.get("time") or ""),
                pov_character=str(sp.get("pov_character") or ""),
                characters=list(sp.get("characters_involved") or sp.get("characters") or []),
                want=str(sp.get("want") or ""),
                obstacle=str(sp.get("obstacle") or ""),
                turn=str(sp.get("turn") or ""),
                exit_state=str(sp.get("exit_state") or ""),
                value_shift=str(sp.get("value_shift") or ""),
                subtext=str(sp.get("subtext") or ""),
                sensory_anchor=str(sp.get("sensory_anchor") or ""),
                reaction_focus=str(sp.get("reaction_focus") or ""),
                summary=str(sp.get("summary") or sp.get("goal") or ""),
                target_words=max(200, int(sp.get("target_words") or 800)),
                mood=str(sp.get("mood") or "蓄力"),
                narrative_focus=str(sp.get("narrative_focus") or "动作与对话"),
            )
        )
    return ChapterBeatSheet(
        chapter_number=brief.chapter_number,
        title=title,
        goal=brief.goal,
        opening_connection=brief.opening_connection,
        beats=beats,
        target_words=max(800, int(brief.target_words or 2800)),
        chapter_type=brief.chapter_type,
        tone_notes=brief.tone_notes,
        end_hook=brief.end_hook,
        end_hook_type=brief.end_hook_type,
        must_fulfill_debts=list(brief.must_fulfill_debts),
        must_collect_foreshadowings=list(brief.must_collect_foreshadowings),
        world_facts_to_respect=list(brief.world_facts_to_respect),
        active_characters=list(brief.active_characters),
        novelty_requirement=brief.novelty_requirement,
        forbidden_beats=list(brief.forbidden_beats),
        overused_beats=list(brief.overused_beats),
    )


def chapter_planner_node(state: dict, config: Optional[RunnableConfig] = None) -> dict:
    """LangGraph node: plan the current chapter end-to-end (Writers' Room BeatPlanner)."""
    decisions: list[dict] = []
    errors: list[dict] = []

    chapter_number = state.get("current_chapter", 1)
    ch_outline_data = state.get("current_chapter_outline")
    if not ch_outline_data:
        return {
            "errors": [
                {"agent": "ChapterPlanner", "message": "当前章节大纲不存在"}
            ],
            "completed_nodes": ["chapter_planner"],
        }

    runtime = (config or {}).get("configurable", {}).get("runtime") if isinstance(config, dict) else None

    # --- LLM client (优先复用 runtime，兼容独立调用) ---
    llm = None
    if runtime is not None and hasattr(runtime, "get_llm"):
        try:
            llm = runtime.get_llm("outline_generation", state)
        except Exception as exc:
            log.warning("ChapterPlanner runtime LLM 获取失败: %s", exc)
    if llm is None:
        llm_config = get_stage_llm_config(state, "outline_generation")
        try:
            llm = create_llm_client(llm_config)
        except Exception as exc:
            return {
                "errors": [
                    {"agent": "ChapterPlanner", "message": f"LLM 初始化失败: {exc}"}
                ],
                "completed_nodes": ["chapter_planner"],
            }

    ledger = (
        getattr(runtime, "ledger", None)
        if runtime is not None
        else None
    ) or state.get("ledger_store")
    planner = ChapterPlanner(llm, ledger=ledger)

    # Coerce outline for prompt assembly
    try:
        chapter_outline = (
            ChapterOutline(**ch_outline_data)
            if isinstance(ch_outline_data, dict)
            else ch_outline_data
        )
    except Exception as exc:
        return {
            "errors": [
                {
                    "agent": "ChapterPlanner",
                    "message": f"章节大纲解析失败: {exc}",
                }
            ],
            "completed_nodes": ["chapter_planner"],
        }

    # 近 8-10 章实录摘要（优先读 outline.chapters[*].actual_summary，不再局限于 chapters[-2:] 截开头！）
    scale_profile = state.get("scale_profile") or {}
    recent_window = int(scale_profile.get("recent_window") or 8) if isinstance(scale_profile, dict) else 8
    recent_window = max(4, min(recent_window, 10))

    outline_data = state.get("outline")
    summary_by_num: dict[int, tuple[str, str]] = {}
    if isinstance(outline_data, dict):
        for ch in outline_data.get("chapters") or []:
            if not isinstance(ch, dict):
                continue
            n = ch.get("chapter_number")
            act = ch.get("actual_summary") or ch.get("chapter_summary") or ""
            if isinstance(n, int) and 0 < n < chapter_number and act:
                summary_by_num[n] = (str(ch.get("title") or f"第{n}章"), str(act).strip()[:200])

    # 补充 state["chapters"] 中尚未回填到 outline 的实录
    for ch in (state.get("chapters") or []):
        if not isinstance(ch, dict):
            continue
        n = ch.get("chapter_number")
        if not isinstance(n, int) or n >= chapter_number or n in summary_by_num:
            continue
        title = str(ch.get("title") or f"第{n}章")
        summary = ch.get("actual_summary") or ch.get("chapter_summary") or ""
        if not summary:
            text = ch.get("full_text", "")
            # 若无摘要则取首尾句而非纯截开头
            summary = (text[:120] + "……" + text[-120:]) if len(text) > 260 else text
        if summary:
            summary_by_num[n] = (title, str(summary).strip()[:200])

    sorted_nums = sorted(summary_by_num.keys())[-recent_window:]
    prev_summaries_lines = [
        f"第{n}章「{summary_by_num[n][0]}」: {summary_by_num[n][1]}"
        for n in sorted_nums
    ]
    previous_summaries = "\n".join(prev_summaries_lines) if prev_summaries_lines else ""

    upcoming_lines: list[str] = []
    if outline_data and isinstance(outline_data, dict):
        for ch in outline_data.get("chapters", []):
            n = ch.get("chapter_number", 0)
            if chapter_number < n <= chapter_number + 5:
                upcoming_lines.append(
                    f"- 第{n}章「{ch.get('title', '?')}」: "
                    f"{ch.get('goal', '?')}"
                )
    upcoming_outlines = "\n".join(upcoming_lines)

    continuity_brief = state.get("continuity_brief", "")
    volume_number = state.get("current_volume") or 1

    # 卷中设定自纠错：仅取「当前卷」前章的高优先级 outline_level_issues（最多 3 条去重摘要），
    # 避免已结算的旧卷问题继续幽灵般回灌，且安全解析 chapter_number 防止脏数据抛 ValueError。
    prior_outline_issues: list[dict[str, Any]] = []
    for it in (state.get("outline_level_issues") or []):
        if not isinstance(it, dict) or not it.get("reason"):
            continue
        if str(it.get("severity") or "").lower() != "high":
            continue
        try:
            it_ch = int(it.get("chapter_number") or 0)
        except (TypeError, ValueError):
            continue
        if it_ch <= 0 or it_ch >= chapter_number:
            continue
        it_vol = it.get("volume")
        if it_vol is not None:
            try:
                if int(it_vol) != int(volume_number):
                    continue
            except (TypeError, ValueError):
                pass
        prior_outline_issues.append(it)

    if prior_outline_issues:
        dedup_reasons: list[str] = []
        seen_r: set[str] = set()
        for it in reversed(prior_outline_issues):
            key = str(it["reason"])[:60]
            if key not in seen_r:
                seen_r.add(key)
                dedup_reasons.append(
                    f"- 第{it.get('chapter_number')}章[{it.get('type')}]: {str(it['reason'])[:100]}"
                )
            if len(dedup_reasons) >= 3:
                break
        if dedup_reasons:
            reminder = (
                "【本卷前文设定/一致性提醒（规划时注意自然收口，勿扩大矛盾）】\n"
                + "\n".join(dedup_reasons)
            )
            continuity_brief = (
                f"{continuity_brief}\n\n{reminder}".strip()
                if continuity_brief
                else reminder
            )

    novel_data = state.get("novel_data")
    if not novel_data:
        novel_data = {"characters": state.get("characters") or []}

    # 读取上章结构化场记板 + 近 8 章节拍指纹
    previous_handoff = state.get("previous_handoff")
    recent_beat_signatures = state.get("recent_beat_signatures") or []
    if runtime is not None and getattr(runtime, "uow", None) is not None:
        if not previous_handoff:
            previous_handoff = runtime.uow.get_latest_handoff(chapter_number)
        if not recent_beat_signatures:
            recent_beat_signatures = runtime.uow.get_recent_beat_signatures(
                chapter_number, window=recent_window
            )
    elif not previous_handoff and isinstance(novel_data, dict):
        handoffs = novel_data.get("chapter_handoffs")
        if isinstance(handoffs, dict) and chapter_number > 1:
            previous_handoff = handoffs.get(str(chapter_number - 1)) or handoffs.get(chapter_number - 1)

    prev_tail = ""
    if chapter_number > 1:
        prev_num = chapter_number - 1
        chapters_text = state.get("chapters_text") or {}
        if isinstance(chapters_text, dict):
            raw = chapters_text.get(prev_num)
            if raw is None:
                raw = chapters_text.get(str(prev_num))
            if isinstance(raw, str):
                prev_tail = raw
        if not prev_tail:
            for ch in (state.get("chapters") or []):
                if isinstance(ch, dict) and ch.get("chapter_number") == prev_num:
                    candidate = ch.get("full_text", "")
                    if isinstance(candidate, str):
                        prev_tail = candidate
                    break
        prev_tail = prev_tail[-500:] if prev_tail else ""

    try:
        beat_constraints = state.get("beat_constraints") or {}
        if not isinstance(beat_constraints, dict):
            beat_constraints = {}
        replan_feedback = state.get("replan_feedback") or []
        if not isinstance(replan_feedback, list):
            replan_feedback = []
        proposal = planner.propose_chapter_brief(
            novel=novel_data,
            volume_number=volume_number,
            chapter_number=chapter_number,
            chapter_outline=chapter_outline,
            previous_tail=prev_tail,
            previous_summaries=previous_summaries,
            continuity_brief=continuity_brief,
            upcoming_outlines=upcoming_outlines,
            forbidden_beats=beat_constraints.get("forbidden_beats") or [],
            overused_beats=beat_constraints.get("overused_beats") or [],
            replan_issues=[str(s) for s in replan_feedback if s],
            previous_handoff=previous_handoff,
            recent_beat_signatures=recent_beat_signatures,
        )
    except Exception as exc:
        log.error("ChapterPlanner 规划失败: %s", exc)
        errors.append(
            {"agent": "ChapterPlanner", "message": f"规划失败: {exc}"}
        )
        return {
            "current_scenes": [],
            "replan_feedback": [],
            "decisions": decisions,
            "errors": errors,
            "completed_nodes": ["chapter_planner"],
        }

    # --- System One（真·Jev）开写前防撞梗门控 ---
    # 节拍表刚出（~300字）先做一次 ~300ms 的跨章新鲜度判定：
    # 仅在首轮规划、有近期摘要且高置信判为撞梗（confident_fail）时触发 1 次节拍重规划，
    # 把套路雷同直接拦在动笔写 3,000 字之前！
    decision_gate = getattr(runtime, "decision_gate", None) if runtime is not None else None
    if (
        decision_gate is not None
        and not replan_feedback
        and previous_summaries
        and hasattr(decision_gate, "check_beat_repetition")
    ):
        try:
            scene_bits = [
                str(sp.get("summary") or sp.get("goal") or "")[:60]
                for sp in (proposal.scene_plans or [])[:4]
                if isinstance(sp, dict)
            ]
            beat_digest = f"目标：{proposal.brief.goal or ''}；节拍：{' / '.join(b for b in scene_bits if b)}"
            recent_for_gate = [
                {"chapter_number": n, "summary": prev_summary_map[n]}
                for n in sorted_nums[-5:]
                if n in prev_summary_map
            ]
            rep_dec = decision_gate.check_beat_repetition(beat_digest, recent_for_gate)
            decisions.append({
                "agent": "ChapterPlanner",
                "step": "decision_gate_beat_repetition",
                "decision": (
                    f"第{chapter_number}章开写前防撞梗拦截（P(fresh)={rep_dec.prob_yes:.2f}），自动重规划节拍"
                    if rep_dec.zone == "confident_fail"
                    else f"第{chapter_number}章开写前新鲜度通过（P(fresh)={rep_dec.prob_yes:.2f}）"
                ),
                "reason": f"zone={rep_dec.zone}, latency_ms={rep_dec.latency_ms:.0f}",
                "data": rep_dec.to_dict(),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            if rep_dec.zone == "confident_fail":
                log.info(
                    "第%d章 System One 开写前拦截撞梗节拍(P(fresh)=%.2f, %.0fms)，触发一次重出节拍",
                    chapter_number, rep_dec.prob_yes, rep_dec.latency_ms,
                )
                try:
                    retry_proposal = planner.propose_chapter_brief(
                        novel=novel_data,
                        volume_number=volume_number,
                        chapter_number=chapter_number,
                        chapter_outline=chapter_outline,
                        previous_tail=prev_tail,
                        previous_summaries=previous_summaries,
                        continuity_brief=continuity_brief,
                        upcoming_outlines=upcoming_outlines,
                        forbidden_beats=beat_constraints.get("forbidden_beats") or [],
                        overused_beats=beat_constraints.get("overused_beats") or [],
                        replan_issues=[
                            "[pre_write_repetition] System One 节拍预审判定本章节拍与近几章桥段高度雷同，"
                            "请彻底更换核心场景地点、冲突推进方式与破局手段，确保全新戏码！"
                        ],
                        previous_handoff=previous_handoff,
                        recent_beat_signatures=recent_beat_signatures,
                    )
                    if retry_proposal and retry_proposal.scene_plans:
                        proposal = retry_proposal
                except Exception as retry_exc:
                    log.warning("第%d章防撞梗重规划失败，保留原节拍: %s", chapter_number, retry_exc)
        except Exception as exc:
            log.warning("第%d章 System One 开写前防撞梗检查异常（已跳过）: %s", chapter_number, exc)

    brief = proposal.brief
    scene_plans = proposal.scene_plans

    revised_outline: dict = (
        dict(ch_outline_data)
        if isinstance(ch_outline_data, dict)
        else chapter_outline.model_dump()
    )
    if brief.goal and brief.goal != revised_outline.get("goal"):
        revised_outline["goal"] = brief.goal

    legacy = dict(revised_outline.get("chapter_brief") or {})
    legacy.update(brief.to_legacy_chapter_brief())
    revised_outline["chapter_brief"] = legacy

    beat_sheet = _build_beat_sheet_from_brief(
        brief, scene_plans, title=str(revised_outline.get("title") or f"第{chapter_number}章")
    )

    decisions.append({
        "agent": "ChapterPlanner",
        "step": "propose_chapter_brief",
        "decision": f"规划第{chapter_number}章：{len(scene_plans)} 节拍，目标 {brief.target_words} 字",
        "reason": (
            "replan" if replan_feedback else
            ("revised" if proposal.warnings else "ledger_snapshot")
        )
        + (f"; warnings={','.join(proposal.warnings)}" if proposal.warnings else ""),
        "data": {
            "scene_count": len(scene_plans),
            "target_words": brief.target_words,
            "chapter_type": brief.chapter_type,
            "forbidden_beats": len(brief.forbidden_beats),
            "overused_beats": len(brief.overused_beats),
            "replan": bool(replan_feedback),
            "has_handoff": bool(previous_handoff),
            "history_window": len(sorted_nums),
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })

    return {
        "current_chapter_outline": revised_outline,
        "current_scenes": scene_plans,
        "current_chapter_brief": brief.model_dump(),
        "current_beat_sheet": beat_sheet.model_dump(),
        "replan_feedback": [],
        "decisions": decisions,
        "errors": errors,
        "completed_nodes": ["chapter_planner"],
    }
