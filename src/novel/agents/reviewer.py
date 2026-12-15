"""Reviewer — 合并后的审稿编辑 Agent（Phase 2-β）。

取代以下三个 Agent：

* ``QualityReviewer``：打分 + 规则硬指标 → **删除** 打分维度，保留批评
  （P0-2 起批评改为 CheckEval 式**二元 checklist**：9 项是/否判定，
  fail 项转 CritiqueIssue，兼容旧自由文本 issues 结构）
* ``ConsistencyChecker``：LLM 事实提取/三层矛盾 → **退化**为 Ledger 快照对读
* ``StyleKeeper``：风格预设对比 + AI 黑名单 → **退化**为 StyleProfile.detect_overuse

审稿视野（P0-2）：除本章正文 + 上章末 500 字外，``reviewer_node`` 还会按
``ScaleProfile.recent_window``（≤10）从 state.outline 收集近 N 章
``actual_summary`` 注入 prompt，供 checklist 第 9 项跨章雷同判定。

核心理念（``specs/architecture-rework-2026/DESIGN.md`` Part 2 A5）：

1. **不打分** — 只标问题 / 给建议 / 写总评
2. **不触发自动重写** — ``need_rewrite`` 退化为信息标签
   （P1-2 例外在 pipeline 层：high 级 chapter_structure 问题由
   ``pipeline._triage_review_and_replan`` 回流 ChapterPlanner 重出 brief
   重写本章，每章 ≤1 次；Reviewer 自身仍只产报告。issue 分级见
   ``critique_result.LEVEL_BY_ISSUE_TYPE``）
3. watchlist 来自 **StyleProfile**（本书自己的口头禅）+ 用户显式 config
4. 可选接 **LedgerStore**，缺时优雅降级（仍可只跑 LLM 批评 + StyleProfile）

ChapterCritic 旧职责完全并入此处；``src/novel/agents/chapter_critic.py``
删除，老调用路径（``agent_chat._tool_critique_chapter`` / ``refine_chapter`` /
``refine_loop``）改 import ``Reviewer`` 并用其 ``review()`` 方法。

LangGraph 节点：``reviewer_node`` 是 chapter graph 的唯一审稿节点，
替代 ``consistency_checker + style_keeper + quality_reviewer`` 三节点并行/串行。
"""

from __future__ import annotations

import logging
import re as _re
from datetime import datetime, timezone
from typing import Any, Optional, get_args

try:
    from langchain_core.runnables import RunnableConfig
except ImportError:  # pragma: no cover
    RunnableConfig = dict  # type: ignore[misc, assignment]

from src.llm.llm_client import LLMClient
from src.novel.agents.state import Decision, NovelState
from src.novel.models.critique_result import (
    ConsistencyFlag,
    CritiqueIssue,
    CritiqueResult,
    Revision,
)
from src.novel.utils.json_extract import extract_json_obj

log = logging.getLogger("novel.reviewer")


# ---------------------------------------------------------------------------
# Prompt templates
# ---------------------------------------------------------------------------


_SYSTEM_PROMPT_TEMPLATE = """你是一位资深小说编辑，正在给一本中文长篇小说做结构化审稿。

审稿方式：逐条回答下面的**是非检查清单**（CheckEval 式二元判定）。
每条只判 "pass"（是 / 无问题）或 "fail"（否 / 存在问题），
不要泛泛打分，不要写套话。

检查清单（必须逐项判定，共 11 条）：
1. [pacing] 本章主冲突是否有实质推进，而非原地踏步或注水拖沓？
2. [characterization] 主要角色的言行是否符合其已建立的动机与性格，无性格漂移或配角脸谱化？
3. [world_consistency] 本章是否未与已建立的世界观/设定矛盾，新引入的元素均有铺垫？
4. [dialogue] 对话是否自然克制、人物口吻有区分且带潜台词（无雷同腔调、无水字数寒暄或长篇说教）？
5. [trope_overuse] 本章是否克制使用套路化表达？
   下面是本书的观察名单（watchlist，不是禁用名单）：{watchlist_block}
   判断准则（**根据场景判断**，不要机械数次数）：
     · 单次出现 + 场景匹配（如"瞳孔骤缩"用在惊愕反转处）→ pass
     · 同一短语在本章 ≥3 次，或用在不需要强烈情绪的场景 → fail
     · 全章弥漫套话堆砌 → fail 且 severity=high
6. [transition] 本章开头是否与上一章结尾衔接顺畅，无脱节、无首句复读、无悬念断裂？
7. [logic] 情节、时间线与人物动作是否合理自洽，无矛盾？
8. [consistency] 本章是否与前文事实、角色状态、伏笔承诺保持一致？
9. [cross_chapter_repetition] 本章的桥段/场景/解决手段是否与近几章（见用户消息里的
   近章摘要列表）明显雷同？未提供摘要列表时本条按 pass 处理。
10. [prose_register] 本章叙述与对话是否自然鲜活、符合人类小说家的书面语感（既无过多口语化/网络段子腔/直白情绪播报，也无过度极简冷硬的“AI 装逼金句腔”——如高频“不是A而是/更像B”“没有A只有B”排比、全员三五字冷峻对偶金句、缺乏活人烟火气）？若任一极端严重，判 fail 且 severity=high。
11. [narrative_immersion] 本章是否具备画面沉浸感、符合本书风格的段落呼吸与戏剧张力（无违背风格的干瘪电报体碎段、无纯问答流水账、场景有具体感官/物感锚点、高潮转折处有蓄势与情绪/旁观者反应镜头）？若全章干瘪平淡像案情纪要或事件清单，判 fail（严重时 severity=high）。

严格输出 JSON：
{{
  "checklist": [
    {{"id": 1, "dimension": "pacing", "pass": true,
     "severity": "medium", "evidence": ""}}
  ],
  "strengths": ["..."],
  "specific_revisions": [
    {{"target": "原文引用，≤80字", "suggestion": "改成什么样"}}
  ],
  "overall_assessment": "≤200字总评"
}}

要求：
- checklist 必须覆盖全部 11 项，id 与上面清单一一对应，不得遗漏、不得新增
- pass=false 时必须给 evidence（原文引用或一句说明，≤50字）；pass=true 时 evidence 留空
- severity 仅在 pass=false 时有意义：low|medium|high，拿不准用 medium
- specific_revisions：有 fail 项时至少 1 条，针对最严重的问题；全部 pass 时可给空数组
- 引用原文要精确，不要意译
- strengths 必须填
- 不要输出 JSON 之外的任何文字（不要 markdown 代码块）
"""


# Checklist 定义：id → (dimension, 判定问题)。dimension 与 CritiqueIssue.type
# 对齐；fail 项由 _issues_from_checklist 转成 CritiqueIssue。
_CHECKLIST_ITEMS: tuple[tuple[int, str, str], ...] = (
    (1, "pacing", "本章主冲突是否有实质推进，而非原地踏步或注水拖沓"),
    (2, "characterization", "主要角色的言行是否符合其已建立的动机与性格"),
    (3, "world_consistency", "本章是否未与已建立的世界观/设定矛盾"),
    (4, "dialogue", "对话是否自然、人物口吻有区分且推进剧情"),
    (5, "trope_overuse", "本章是否克制使用套路化表达"),
    (6, "transition", "本章开头是否与上一章结尾衔接顺畅"),
    (7, "logic", "情节、时间线与人物动作是否合理自洽"),
    (8, "consistency", "本章是否与前文事实、角色状态、伏笔承诺保持一致"),
    (9, "cross_chapter_repetition", "本章桥段/场景/解决手段是否与近几章明显雷同"),
    (10, "prose_register", "本章叙述与对话是否自然鲜活（既无明显口水话/网络腔，也无满篇'不是A而是B/没有A只有B'或全员五字装酷金句的AI极简腔）"),
    (11, "narrative_immersion", "本章是否具备画面沉浸感、段落呼吸与戏剧张力（非电报体碎段、非纯问答流水账、高潮有蓄势与反应镜头）"),
)

_CHECKLIST_QUESTION_BY_ID: dict[int, tuple[str, str]] = {
    i: (dim, q) for i, dim, q in _CHECKLIST_ITEMS
}

# 近章摘要视野（P0-2）：上限与单条长度，token 预算 10×200 字可控。
_RECENT_SUMMARY_MAX = 10
_RECENT_SUMMARY_CHARS = 200


def _collect_recent_summaries(
    state: dict,
    chapter_number: int,
    limit: int,
) -> list[dict]:
    """从 state.outline.chapters 收集当前章之前的 actual_summary 列表。

    actual_summary 由 ``pipeline_ops.chapter_record._persist_chapter_actual_summary``
    在章节落盘时回填到 outline（state.outline 是其第一查找源）。返回按章节号
    升序的 ``[{"chapter_number": n, "summary": s}]``，最多 ``limit`` 条，
    每条截断到 ``_RECENT_SUMMARY_CHARS`` 字。
    """
    outline = state.get("outline") or {}
    if not isinstance(outline, dict):
        return []
    rows: list[tuple[int, str]] = []
    for ch in outline.get("chapters") or []:
        if not isinstance(ch, dict):
            continue
        num = ch.get("chapter_number")
        summary = ch.get("actual_summary")
        if not isinstance(num, int) or num >= chapter_number:
            continue
        if not isinstance(summary, str) or not summary.strip():
            continue
        rows.append((num, summary.strip()[:_RECENT_SUMMARY_CHARS]))
    rows.sort(key=lambda r: r[0])
    if limit <= 0:
        return []
    return [
        {"chapter_number": n, "summary": s} for n, s in rows[-limit:]
    ]


def _build_system_prompt(watchlist: dict[str, int] | list[str] | None) -> str:
    """Render the watchlist block.

    Accepts the two common shapes in this codebase:

    - ``dict[phrase, threshold]`` — legacy ``ai_flavor_watchlist`` config
    - ``list[phrase]`` — StyleProfile-derived overused phrases (no threshold)
    """
    if not watchlist:
        block = "（本次未提供观察名单）"
    elif isinstance(watchlist, dict):
        items = [f"{p}(≥{n}次需关注)" for p, n in watchlist.items()]
        block = "、".join(items) if items else "（空）"
    else:
        items = list(watchlist)
        block = "、".join(items) if items else "（空）"
    return _SYSTEM_PROMPT_TEMPLATE.format(watchlist_block=block)


# ---------------------------------------------------------------------------
# 跨章 verbatim 兜底维度（C 阶段 P2，2026-04-28）
# ---------------------------------------------------------------------------
#
# P0 (commit ffffda2) + C3 (commit 15095b3) 物理切断了 Writer 直读上章原文
# 的所有路径，但万一未来有新通道把生原文塞进 Writer prompt（e.g. 新加的
# pipeline 入口忘走 summarizer），本维度作为兜底网立刻报警。纯规则，零 LLM。
#
# 算法：char-level 5-gram Jaccard。比 sentence-level 更敏感——能抓"换标点
# 改一字"的浅改写抄袭。计算量 O(N+M) 对 N=2500 章节 + M=500 prev_tail 不
# 影响 review 性能（~ms 级）。

_CROSS_CHAPTER_NGRAM = 5
"""char n-gram length for cross-chapter verbatim detection."""

_CROSS_CHAPTER_JACCARD_THRESHOLD = 0.6
"""Jaccard ≥ 此值 → 视为跨章 verbatim 复读，加 high severity issue。

阈值 0.6 经验值：normal 续写衔接（"他点了点头" 类微量重叠）远低于 0.1；
P0 ch32 复读 ch31 末段 6000 字的事故 case 实测 5-gram Jaccard ≈ 0.85+。
0.6 是清晰分界线，false-positive 风险低。
"""


def _char_ngrams(text: str, n: int = _CROSS_CHAPTER_NGRAM) -> set[str]:
    """Char n-gram set。空白标准化后切，过滤 < n 字的输入。"""
    if not text:
        return set()
    # 压缩连续空白：保留汉字/字母/数字 + 标点都按字符算
    cleaned = _re.sub(r"\s+", "", text)
    if len(cleaned) < n:
        return set()
    return {cleaned[i : i + n] for i in range(len(cleaned) - n + 1)}


def _ngram_jaccard(a: str, b: str, n: int = _CROSS_CHAPTER_NGRAM) -> float:
    """Char n-gram Jaccard 相似度。两侧任一 n-gram set 为空 → 0.0。"""
    set_a = _char_ngrams(a, n)
    set_b = _char_ngrams(b, n)
    if not set_a or not set_b:
        return 0.0
    inter = set_a & set_b
    union = set_a | set_b
    return len(inter) / len(union) if union else 0.0


# ---------------------------------------------------------------------------
# Reviewer
# ---------------------------------------------------------------------------


class Reviewer:
    """审稿编辑：只标问题不打分，不触发自动重写。

    Args:
        llm: LLMClient。必须传入，空则 :meth:`review` 只能返回纯规则部分。
        ledger: 可选 :class:`LedgerStore`。接入后 :meth:`review` 会
            根据章节号拉 snapshot 做一致性比对。缺失时 ``consistency_flags``
            返回空。
        style_profile: 可选 :class:`StyleProfile`（本书的用词指纹）。
            接入后 :meth:`review` 会用 ``detect_overuse`` 检查新文本里的
            本书口头禅。
        style_profile_service: 可选 :class:`StyleProfileService`。
            缺省时会按需 lazy 构造（用于 ``detect_overuse``）。
        watchlist: 用户显式配置的观察名单（``{phrase: threshold}``）。
            与 StyleProfile 的 overused_phrases 合并后送进系统提示。
    """

    def __init__(
        self,
        llm: LLMClient | None,
        *,
        ledger: Any | None = None,
        style_profile: Any | None = None,
        style_profile_service: Any | None = None,
        watchlist: dict[str, int] | None = None,
    ) -> None:
        self.llm = llm
        self.ledger = ledger
        self.style_profile = style_profile
        self.watchlist = dict(watchlist or {})
        self._style_service = style_profile_service

    # ------------------------------------------------------------------
    # Main entry
    # ------------------------------------------------------------------

    def review(
        self,
        chapter_text: str,
        *,
        chapter_number: int = 0,
        chapter_title: str = "",
        chapter_goal: str = "",
        previous_tail: str = "",
        prior_critiques: list[CritiqueResult] | None = None,
        chapter_brief: dict | None = None,
        active_characters: list[str] | None = None,
        recent_summaries: list[dict] | None = None,
        focus_notes: list[str] | None = None,
    ) -> CritiqueResult:
        """对章节执行审稿。

        内部顺序：

        1. 质量维度（LLM checklist 批评）— 取代 QualityReviewer 的非打分部分
        2. 风格维度 — StyleProfile.detect_overuse 命中（本书自己的口头禅）
        3. 一致性维度 — 对 LedgerStore.snapshot_for_chapter 做规则对读

        Args:
            chapter_text: 已 sanitize 过的章节正文。
            chapter_number: 本章章节号（用于 ledger 查询与报告标识）。
            chapter_title: 本章标题（可选，注入 LLM prompt）。
            chapter_goal: 本章目标（可选，注入 LLM prompt）。
            previous_tail: 上一章末尾若干字（用于检查衔接）。
            prior_critiques: 同章节之前批评轮次（避免重复指出已修复）。
            chapter_brief: 章节任务书（可选，用于 ledger 对读）。
            active_characters: 本章活跃角色名（可选，用于 ledger 对读）。
            recent_summaries: 近 N 章 actual_summary 列表
                （``[{"chapter_number": n, "summary": s}]``，可选），
                注入审稿 prompt 供跨章雷同/节奏单调判定。

        Returns:
            CritiqueResult。LLM 失败时返回仅含规则部分的 result（raw_response
            标注错误）。
        """
        # ---- 1. LLM checklist 批评维度（可选）----
        llm_result = self._run_llm_critique(
            chapter_text=chapter_text,
            chapter_number=chapter_number,
            chapter_title=chapter_title,
            chapter_goal=chapter_goal,
            previous_tail=previous_tail,
            prior_critiques=prior_critiques or [],
            recent_summaries=recent_summaries or [],
            focus_notes=focus_notes or [],
        )

        # ---- 2. StyleProfile overuse 维度（纯规则）----
        overuse_hits = self._detect_style_overuse(chapter_text)
        # 命中≥3个且每个在本章至少出现2次 → 额外加一条 style_overuse issue
        if overuse_hits:
            dense = self._dense_overuse_hits(chapter_text, overuse_hits)
            if dense:
                llm_result.issues.append(
                    CritiqueIssue(
                        type="style_overuse",
                        severity="medium" if len(dense) < 5 else "high",
                        quote="、".join(dense[:8]),
                        reason=(
                            f"本章命中 {len(dense)} 个本书高频短语（口头禅），"
                            "考虑用更个性化的表达替换部分出现点"
                        ),
                    )
                )

        # ---- 3. Ledger 一致性维度（纯规则）----
        consistency_flags = self._check_ledger_consistency(
            chapter_text=chapter_text,
            chapter_number=chapter_number,
            chapter_brief=chapter_brief,
            active_characters=active_characters,
        )
        # 任一 high-severity consistency flag → 加条 issue，便于作者看总结时注意
        for flag in consistency_flags:
            if flag.severity == "high":
                llm_result.issues.append(
                    CritiqueIssue(
                        type="consistency",
                        severity="high",
                        quote="",
                        reason=f"[{flag.type}] {flag.detail}",
                    )
                )

        # ---- 4. 跨章 verbatim 兜底维度（纯规则，C 阶段 P2 加）----
        # P0/C3 已物理切断 Writer 直读上章原文的所有通道。万一未来新加的
        # pipeline 入口忘走 summarizer，本兜底网立刻报警。
        cross_issue = self._check_cross_chapter_verbatim(
            chapter_text=chapter_text,
            previous_tail=previous_tail,
        )
        if cross_issue is not None:
            llm_result.issues.append(cross_issue)

        llm_result.chapter_number = chapter_number
        llm_result.style_overuse_hits = overuse_hits
        llm_result.consistency_flags = consistency_flags
        llm_result.need_rewrite = bool(
            llm_result.high_severity_count > 0
            or llm_result.medium_severity_count >= 2
            or any(f.severity == "high" for f in consistency_flags)
        )
        return llm_result

    # Backwards-compat alias for old ChapterCritic callers.
    critique = review

    # ------------------------------------------------------------------
    # LLM critique
    # ------------------------------------------------------------------

    def _run_llm_critique(
        self,
        *,
        chapter_text: str,
        chapter_number: int,
        chapter_title: str,
        chapter_goal: str,
        previous_tail: str,
        prior_critiques: list[CritiqueResult],
        recent_summaries: list[dict] | None = None,
        focus_notes: list[str] | None = None,
    ) -> CritiqueResult:
        if self.llm is None:
            return CritiqueResult(
                chapter_number=chapter_number,
                raw_response="LLM 不可用，仅运行规则维度",
            )

        user_prompt = self._build_user_prompt(
            chapter_text=chapter_text,
            chapter_number=chapter_number,
            chapter_title=chapter_title,
            chapter_goal=chapter_goal,
            prev_chapter_tail=previous_tail,
            prior_critiques=prior_critiques,
            recent_summaries=recent_summaries or [],
            focus_notes=focus_notes or [],
        )
        # watchlist 合并：用户 config + StyleProfile 的 top-N overused
        effective_watchlist: dict[str, int] | list[str]
        if self.style_profile and getattr(self.style_profile, "overused_phrases", None):
            # list form (no threshold)
            sp_list = [
                p.phrase
                for p in self.style_profile.overused_phrases[:20]
                if getattr(p, "phrase", "")
            ]
            if self.watchlist:
                # mix both shapes: dict takes precedence, append phrases
                merged_list = list(self.watchlist.keys()) + [
                    w for w in sp_list if w not in self.watchlist
                ]
                effective_watchlist = merged_list
            else:
                effective_watchlist = sp_list
        else:
            effective_watchlist = self.watchlist

        messages = [
            {"role": "system", "content": _build_system_prompt(effective_watchlist)},
            {"role": "user", "content": user_prompt},
        ]
        try:
            resp = self.llm.chat(
                messages,
                temperature=0.3,
                json_mode=True,
                max_tokens=2048,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Reviewer LLM call failed: %s", exc)
            return CritiqueResult(
                chapter_number=chapter_number,
                raw_response=f"LLM 调用失败: {exc}",
            )

        raw = (resp.content or "").strip()
        return self._parse_response(raw, chapter_number=chapter_number)

    # ------------------------------------------------------------------
    # StyleProfile overuse
    # ------------------------------------------------------------------

    def _detect_style_overuse(self, text: str) -> list[str]:
        """用 StyleProfile 检测本章命中的本书口头禅。缺失时返回 []。"""
        if not self.style_profile or not text:
            return []
        try:
            if self._style_service is None:
                from src.novel.services.style_profile_service import (
                    StyleProfileService,
                )

                self._style_service = StyleProfileService()
            return list(
                self._style_service.detect_overuse(text, self.style_profile)
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Reviewer detect_overuse failed: %s", exc)
            return []

    @staticmethod
    def _dense_overuse_hits(text: str, phrases: list[str]) -> list[str]:
        """从命中短语里筛出"本章出现 >= 2 次"的那些。"""
        dense: list[str] = []
        for p in phrases:
            if not p:
                continue
            # 粗略计数（本书 phrase 是 bi/tri-gram，直接 count 就行）
            try:
                if text.count(p) >= 2:
                    dense.append(p)
            except Exception:
                continue
        return dense

    # ------------------------------------------------------------------
    # 跨章 verbatim 兜底（C 阶段 P2，2026-04-28）
    # ------------------------------------------------------------------

    @staticmethod
    def _check_cross_chapter_verbatim(
        chapter_text: str,
        previous_tail: str,
        threshold: float = _CROSS_CHAPTER_JACCARD_THRESHOLD,
    ) -> CritiqueIssue | None:
        """检查当前章节 vs 上一章末段的 char-5gram Jaccard 相似度。

        C 阶段 P2 兜底网：P0/C3 已物理切断 Writer 直读上章原文的所有通道，
        但万一未来新加的 pipeline 入口忘走 summarizer，本规则立刻报警。

        Args:
            chapter_text: 当前章节正文。
            previous_tail: 上一章末尾若干字（C3 修复后是 500 字原文）。
            threshold: Jaccard 阈值，默认 0.6。命中即报 high severity。

        Returns:
            ``CritiqueIssue`` 当 Jaccard >= threshold；否则 ``None``。

            空文本 / previous_tail 为空 / 任一 n-gram set 为空 → 静默返回
            ``None``（既不是问题也不是错误）。
        """
        if not chapter_text or not previous_tail:
            return None
        # 5-gram set 至少要有交集才计算（小输入早退）
        score = _ngram_jaccard(
            chapter_text, previous_tail, n=_CROSS_CHAPTER_NGRAM
        )
        if score < threshold:
            return None
        return CritiqueIssue(
            type="cross_chapter_verbatim",
            severity="high",
            quote="",
            reason=(
                f"本章与上一章末段 char-5gram Jaccard={score:.2f}"
                f"（阈值 {threshold:.2f}），疑似跨章 verbatim 复读。"
                f"检查 ChapterPlanner / Writer 通道是否绕过 summarize_previous_tail。"
            ),
        )

    # ------------------------------------------------------------------
    # Ledger consistency
    # ------------------------------------------------------------------

    def _check_ledger_consistency(
        self,
        *,
        chapter_text: str,
        chapter_number: int,
        chapter_brief: dict | None,
        active_characters: list[str] | None,
    ) -> list[ConsistencyFlag]:
        """规则化的 ledger 快照比对，替代旧 ConsistencyChecker 的三层 LLM 检查。

        只做四种低成本检查：

        1. **伏笔到期未兑现**：``collectable_foreshadowings`` 里的 detail
           未在 chapter_text 中出现
        2. **债务应兑现未兑现**：``pending_debts`` 里 urgency=high/urgent
           的描述未出现
        3. **角色状态冲突**：``active_characters`` 中的角色若 ledger 显示
           ``health=dead`` 但本章正文出现其姓名 + 行动词
        4. **里程碑未达**：``pending_milestones`` 里 target_chapter_range
           含当前章号但未在文中显式出现描述关键字
        """
        if self.ledger is None:
            return []

        try:
            snap = self.ledger.snapshot_for_chapter(chapter_number)
        except Exception as exc:  # noqa: BLE001
            log.debug("Reviewer ledger snapshot failed: %s", exc)
            return []

        flags: list[ConsistencyFlag] = []

        # ---- 1. 伏笔应兑现 ----
        for f in (snap.get("collectable_foreshadowings") or [])[:10]:
            detail = str(
                f.get("detail")
                or f.get("description")
                or f.get("title")
                or ""
            ).strip()
            if not detail:
                continue
            # 核心词命中检查：取 detail 中长度 >=3 的关键子串做近似匹配
            keyword = detail[:12]
            if keyword and keyword not in chapter_text:
                flags.append(
                    ConsistencyFlag(
                        type="foreshadowing",
                        severity="medium",
                        detail=f"应回收的伏笔未在本章兑现：{detail[:80]}",
                        ref_chapter=f.get("planted_chapter"),
                    )
                )

        # ---- 2. 债务应兑现 ----
        for d in (snap.get("pending_debts") or [])[:10]:
            urgency = str(d.get("urgency_level") or d.get("urgency") or "").lower()
            if urgency not in {"high", "urgent", "critical"}:
                continue
            desc = str(d.get("description") or "").strip()
            if not desc:
                continue
            keyword = desc[:12]
            if keyword and keyword not in chapter_text:
                flags.append(
                    ConsistencyFlag(
                        type="debt",
                        severity="high" if urgency in {"urgent", "critical"} else "medium",
                        detail=f"应兑现的叙事债务未体现：{desc[:80]}",
                        ref_chapter=d.get("source_chapter"),
                    )
                )

        # ---- 3. 角色状态冲突（死人复活）----
        names = active_characters or []
        # 如果 caller 没传，从 ledger active_characters 提取
        if not names:
            names = [
                a.get("name", "")
                for a in (snap.get("active_characters") or [])
                if a.get("name")
            ]
        for name in names[:20]:
            if not name or name not in chapter_text:
                continue
            try:
                state = self.ledger.get_character_state(name, chapter_number)
            except Exception:
                state = None
            if not state:
                continue
            health = str(state.get("health") or "").lower()
            if health in {"dead", "死", "已死亡", "deceased"}:
                # 本章正文里出现了该角色，但 ledger 显示已死
                flags.append(
                    ConsistencyFlag(
                        type="character_state",
                        severity="high",
                        detail=(
                            f"角色 {name} 在前文已标记为死亡，"
                            "但本章仍出现其姓名，请复核是否需要铺垫"
                        ),
                    )
                )

        # ---- 4. 里程碑未达（低优先级信息）----
        for m in (snap.get("pending_milestones") or [])[:5]:
            desc = str(m.get("description") or "").strip()
            if not desc:
                continue
            keyword = desc[:10]
            if keyword and keyword not in chapter_text:
                flags.append(
                    ConsistencyFlag(
                        type="milestone",
                        severity="low",
                        detail=f"本章期望达成的里程碑似未提及：{desc[:80]}",
                    )
                )

        return flags

    # ------------------------------------------------------------------
    # Prompt building + parsing (adapted from ChapterCritic)
    # ------------------------------------------------------------------

    def _build_user_prompt(
        self,
        *,
        chapter_text: str,
        chapter_number: int,
        chapter_title: str,
        chapter_goal: str,
        prev_chapter_tail: str,
        prior_critiques: list[CritiqueResult],
        recent_summaries: list[dict] | None = None,
        focus_notes: list[str] | None = None,
    ) -> str:
        parts = [f"## 第{chapter_number}章 {chapter_title}".rstrip()]
        if chapter_goal:
            parts.append(f"\n本章目标：{chapter_goal}")
        if recent_summaries:
            lines = [
                f"- 第{s.get('chapter_number')}章：{s.get('summary')}"
                for s in recent_summaries
                if isinstance(s, dict) and s.get("summary")
            ]
            if lines:
                parts.append(
                    f"\n【近 {len(lines)} 章剧情摘要（仅供跨章比对，非待审内容）】\n"
                    + "\n".join(lines)
                )
        if prev_chapter_tail:
            parts.append(
                f"\n【上一章结尾节选】\n{prev_chapter_tail[:500]}"
            )
        if prior_critiques:
            past_issues: list[str] = []
            for c in prior_critiques[-2:]:
                for i in c.issues:
                    past_issues.append(f"- [{i.type}/{i.severity}] {i.reason}")
            if past_issues:
                parts.append(
                    "\n【先前批注（已尝试修复，不要重复指出已解决的问题）】\n"
                    + "\n".join(past_issues[:10])
                )
        if focus_notes:
            parts.append(
                "\n【System One 预审重点核查区（请优先逐句深查以下存疑/风险维度，同时补全全部 11 项判定）】\n"
                + "\n".join(focus_notes[:8])
            )
        parts.append(f"\n【待审章节正文】\n{chapter_text}")
        return "\n".join(parts)

    def _parse_response(self, raw: str, *, chapter_number: int) -> CritiqueResult:
        if not raw:
            return CritiqueResult(
                chapter_number=chapter_number,
                raw_response="LLM 返回空响应",
            )
        try:
            data = extract_json_obj(raw)
        except Exception as exc:  # noqa: BLE001
            log.warning("Reviewer JSON parse failed: %s", exc)
            return CritiqueResult(chapter_number=chapter_number, raw_response=raw)
        if not isinstance(data, dict):
            return CritiqueResult(chapter_number=chapter_number, raw_response=raw)
        try:
            # checklist 主路径：fail 项 → CritiqueIssue
            issues: list[CritiqueIssue] = []
            checklist = data.get("checklist")
            if isinstance(checklist, list):
                issues.extend(self._issues_from_checklist(checklist))
            # 兼容旧自由文本结构（无 checklist 但给了 issues）以及
            # LLM 在 checklist 之外额外补的 issues：逐条容错解析。
            for i in (data.get("issues") or []):
                if not isinstance(i, dict):
                    continue
                try:
                    issues.append(CritiqueIssue.model_validate(i))
                except Exception:  # noqa: BLE001
                    continue
            # Build the result manually — pydantic won't coerce lists of plain
            # dicts without the right field names, and we want to preserve the
            # schema's defaults for everything the LLM omitted.
            result = CritiqueResult(
                chapter_number=chapter_number,
                strengths=[str(s) for s in (data.get("strengths") or []) if s],
                issues=issues,
                specific_revisions=[
                    Revision.model_validate(r)
                    for r in (data.get("specific_revisions") or [])
                    if isinstance(r, dict)
                ],
                overall_assessment=str(data.get("overall_assessment") or "")[:500],
                raw_response=raw,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Reviewer schema validation failed: %s", exc)
            return CritiqueResult(chapter_number=chapter_number, raw_response=raw)
        return result

    # ------------------------------------------------------------------
    # Checklist 二元判定 → CritiqueIssue（P0-2）
    # ------------------------------------------------------------------

    @staticmethod
    def _coerce_pass(value: Any) -> bool:
        """把 checklist 项的 pass 字段宽容地转成 bool。

        缺省视为 pass（宁可漏标也不错标）；字符串 "false"/"否"/"fail"
        等按 fail 处理。
        """
        if value is None:
            return True
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() not in {
            "false", "fail", "failed", "no", "0", "否", "不通过", "未通过",
        }

    def _issues_from_checklist(self, checklist: list[Any]) -> list[CritiqueIssue]:
        """把 checklist JSON 数组里的 fail 项转成 CritiqueIssue。

        - ``dimension`` 必须落在 IssueType 允许集合内，否则归 ``other``；
        - ``severity`` 非法时落回 ``medium``（不丢问题信号）；
        - 单项损坏跳过，不影响其它项；最多取 12 条 fail 防刷屏。
        """
        from src.novel.models.critique_result import IssueType

        valid_types = set(get_args(IssueType))
        out: list[CritiqueIssue] = []
        for item in checklist:
            if not isinstance(item, dict):
                continue
            if self._coerce_pass(item.get("pass")):
                continue
            dim = str(item.get("dimension") or "").strip()
            # 按 id 回填 dimension / 问题原文（LLM 漏写 dimension 时兜底）
            question = ""
            item_id = item.get("id")
            if isinstance(item_id, int) and item_id in _CHECKLIST_QUESTION_BY_ID:
                known_dim, question = _CHECKLIST_QUESTION_BY_ID[item_id]
                if not dim:
                    dim = known_dim
            if not question:
                for _, known_dim, q in _CHECKLIST_ITEMS:
                    if known_dim == dim:
                        question = q
                        break
            severity = str(item.get("severity") or "medium").strip().lower()
            if severity not in ("low", "medium", "high"):
                severity = "medium"
            evidence = str(item.get("evidence") or "").strip()
            out.append(
                CritiqueIssue(
                    type=dim if dim in valid_types else "other",
                    severity=severity,
                    quote=evidence,
                    reason=(
                        f"检查项未通过：{question}。" if question else "检查项未通过。"
                    )
                    + (f"证据：{evidence}" if evidence else ""),
                )
            )
            if len(out) >= 12:
                break
        return out


# ---------------------------------------------------------------------------
# Decision helper
# ---------------------------------------------------------------------------


def _make_decision(
    step: str,
    decision: str,
    reason: str,
    data: dict[str, Any] | None = None,
) -> Decision:
    return Decision(
        agent="Reviewer",
        step=step,
        decision=decision,
        reason=reason,
        data=data,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


def _level_counts(result: CritiqueResult) -> dict[str, int]:
    """P1-2 分级统计：按 CritiqueIssue.level 聚合 issues 数量。"""
    counts = {"prose": 0, "chapter_structure": 0, "outline": 0}
    for issue in result.issues:
        level = issue.level or "prose"
        counts[level if level in counts else "prose"] += 1
    return counts


# ---------------------------------------------------------------------------
# LangGraph node
# ---------------------------------------------------------------------------


def reviewer_node(state: NovelState, config: Optional[RunnableConfig] = None) -> dict[str, Any]:
    """LangGraph 节点：Reviewer（主编审稿，驱动图内条件路由：replan / line_edit / commit）。"""
    from src.llm.llm_client import create_llm_client
    from src.novel.llm_utils import get_stage_llm_config

    decisions: list[Decision] = []
    errors: list[dict] = []

    chapter_text = state.get("current_chapter_text") or ""
    chapter_number = state.get("current_chapter", 0)

    if not chapter_text:
        return {
            "errors": [
                {"agent": "Reviewer", "message": "当前章节文本为空，跳过审稿"}
            ],
            "completed_nodes": ["reviewer"],
        }

    runtime = (config or {}).get("configurable", {}).get("runtime") if isinstance(config, dict) else None

    # --- LLM (优先复用 runtime) ---
    llm = None
    if runtime is not None and hasattr(runtime, "get_llm"):
        try:
            llm = runtime.get_llm("quality_review", state)
        except Exception:
            llm = None
    if llm is None:
        try:
            llm_config = get_stage_llm_config(state, "quality_review")
            llm = create_llm_client(llm_config)
        except Exception:
            log.info("LLM 不可用，Reviewer 仅跑规则维度")

    # --- LedgerStore (优先 runtime) ---
    ledger = (
        getattr(runtime, "ledger", None)
        if runtime is not None
        else None
    ) or state.get("ledger_store")

    # --- StyleProfile (可选) ---
    style_profile = state.get("style_profile")

    # --- watchlist (来自 config) ---
    quality_cfg = (state.get("config", {}) or {}).get("quality", {}) or {}
    watchlist = quality_cfg.get("ai_flavor_watchlist") or None

    reviewer = Reviewer(
        llm,
        ledger=ledger,
        style_profile=style_profile,
        watchlist=watchlist,
    )

    ch_outline = state.get("current_chapter_outline") or {}
    if not isinstance(ch_outline, dict):
        ch_outline = {}

    chapters_done = state.get("chapters") or []
    prev_tail = ""
    if chapters_done:
        prev = chapters_done[-1]
        if isinstance(prev, dict):
            prev_tail = str(prev.get("full_text") or "")[-500:]

    # --- 近 N 章摘要视野（P0-2）：N 取 ScaleProfile.recent_window，≤10 ---
    from src.novel.services.scale_profile import resolve_scale

    scale = resolve_scale(state)
    recent_summaries = _collect_recent_summaries(
        state, chapter_number, limit=min(scale.recent_window, _RECENT_SUMMARY_MAX)
    )

    active_chars: list[str] = []
    character_cards: list[str] = []
    characters_state = state.get("characters") or []
    if isinstance(characters_state, list):
        for c in characters_state[:10]:
            if not isinstance(c, dict) or not c.get("name"):
                continue
            cname = str(c["name"])
            active_chars.append(cname)
            role = str(c.get("role") or "配角")
            occ = str(c.get("occupation") or "")
            per = c.get("personality") if isinstance(c.get("personality"), dict) else {}
            speech = str(per.get("speech_style") or "")
            motiv = str(per.get("motivation") or "")
            bits = [b for b in (role, occ, f"口吻:{speech}" if speech else "", f"动机:{motiv[:25]}" if motiv else "") if b]
            character_cards.append(f"{cname}（{' / '.join(bits)}）")

    # --- System One（Jev 范式）两级联审预筛 ---
    # 用极小模型一次共享前缀 KV Cache 扫完 11 项 Checklist（带人物档案与章节目标）：
    # 全部高置信通过 → 跳过慢速 System Two 审稿 LLM（仍保留确定性 Ledger/StyleProfile 规则检查）；
    # 存在任意灰区/不合格项 → 透明升级交由 System Two 大模型做【重点深查聚焦】精审！
    prescreen_report: dict[str, Any] | None = None
    focus_notes: list[str] = []
    decision_gate = getattr(runtime, "decision_gate", None) if runtime is not None else None
    effective_reviewer = reviewer
    if (
        llm is not None
        and decision_gate is not None
        and getattr(decision_gate, "enable_reviewer_prescreen", True)
    ):
        try:
            prescreen = decision_gate.prescreen_checklist(
                chapter_text,
                _CHECKLIST_ITEMS,
                prev_tail=prev_tail,
                recent_summaries=recent_summaries,
                character_cards=character_cards,
                chapter_goal=str(ch_outline.get("goal") or ""),
            )
            prescreen_report = prescreen.to_dict()
            if prescreen.can_fast_approve:
                log.info(
                    "第%d章 System One 预审全项高置信通过（%d项, %.0fms），跳过 System Two 审稿 LLM",
                    chapter_number, len(prescreen.passed_dimensions), prescreen.total_latency_ms,
                )
                effective_reviewer = Reviewer(
                    None,
                    ledger=ledger,
                    style_profile=style_profile,
                    watchlist=watchlist,
                )
                decisions.append(
                    _make_decision(
                        step="decision_gate_prescreen",
                        decision="System One 预审全项高置信通过，免调大模型审稿",
                        reason=(
                            f"passed={len(prescreen.passed_dimensions)}, "
                            f"latency_ms={prescreen.total_latency_ms:.0f}"
                        ),
                        data=prescreen_report,
                    )
                )
            else:
                diag_by_dim: dict[str, str] = {}
                for note in getattr(prescreen, "diagnostic_notes", ()) or ():
                    if note.startswith("[") and "]" in note:
                        dkey = note[1 : note.index("]")]
                        diag_by_dim[dkey] = note
                for dim in list(prescreen.failed_dimensions) + list(prescreen.uncertain_dimensions):
                    dec_item = prescreen.items.get(dim)
                    tag = "高风险" if dim in prescreen.failed_dimensions else "存疑"
                    prob_s = f"P(pass)={dec_item.prob_yes:.2f}" if dec_item else ""
                    extra_diag = f" | {diag_by_dim[dim]}" if dim in diag_by_dim else ""
                    focus_notes.append(f"- [{dim}] {tag}({prob_s}{extra_diag})，请重点逐句核查是否存在穿帮、违和或质量退化")
                log.info(
                    "第%d章 System One 预审发现存疑/风险项（uncertain=%s, failed=%s, %.0fms），升级 System Two 重点深查",
                    chapter_number,
                    list(prescreen.uncertain_dimensions),
                    list(prescreen.failed_dimensions),
                    prescreen.total_latency_ms,
                )
                decisions.append(
                    _make_decision(
                        step="decision_gate_prescreen",
                        decision="System One 预审检出存疑项，升级 System Two 大模型重点深查",
                        reason=(
                            f"uncertain={list(prescreen.uncertain_dimensions)}, "
                            f"failed={list(prescreen.failed_dimensions)}, "
                            f"latency_ms={prescreen.total_latency_ms:.0f}"
                        ),
                        data=prescreen_report,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("第%d章 System One 审稿预筛异常，安全回退 System Two 全量审稿: %s", chapter_number, exc)
            prescreen_report = None

    try:
        result = effective_reviewer.review(
            chapter_text,
            chapter_number=chapter_number,
            chapter_title=str(ch_outline.get("title") or ""),
            chapter_goal=str(ch_outline.get("goal") or ""),
            previous_tail=prev_tail,
            chapter_brief=ch_outline.get("chapter_brief"),
            active_characters=active_chars,
            recent_summaries=recent_summaries,
            focus_notes=focus_notes or None,
        )
        if prescreen_report and prescreen_report.get("can_fast_approve") and not result.overall_assessment:
            result.overall_assessment = (
                f"System One 极速预审全项高置信通过（{prescreen_report.get('passed_count', 0)}项，"
                f"耗时 {prescreen_report.get('total_latency_ms', 0):.0f}ms）"
            )
    except Exception as exc:  # noqa: BLE001
        log.error("Reviewer.review 异常: %s", exc)
        errors.append({"agent": "Reviewer", "message": str(exc)})
        result = CritiqueResult(
            chapter_number=chapter_number,
            raw_response=f"Reviewer error: {exc}",
        )

    # --- BriefValidator：章节任务书兑现验证（只标问题，不重写） ---
    # 与口头禅/ledger 规则项同级并入 issues。LLM 驱动：llm 不可用或
    # 任务书为空时跳过；任何异常降级为"不标"，绝不阻断审稿。
    brief_report: dict[str, Any] | None = None
    brief = state.get("current_chapter_brief") or ch_outline.get("chapter_brief") or {}
    validator = (
        getattr(runtime, "brief_validator", None) if runtime is not None else None
    ) or state.get("brief_validator")
    if validator is None and llm is not None:
        try:
            from src.novel.tools.brief_validator import BriefValidator

            validator = BriefValidator(llm)
        except Exception:  # noqa: BLE001
            validator = None
    if validator is not None and isinstance(brief, dict) and any(brief.values()):
        try:
            brief_report = validator.validate_chapter(
                chapter_text=chapter_text,
                chapter_brief=brief,
                chapter_number=chapter_number,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("BriefValidator 验证失败（非阻塞）: %s", exc)
            brief_report = None

    if brief_report and not brief_report.get("overall_pass", True):
        for item in brief_report.get("item_results", []):
            if item.get("fulfilled", True):
                continue
            item_name = str(item.get("item_name") or "?")
            result.issues.append(
                CritiqueIssue(
                    type="brief_fulfillment",
                    severity=(
                        "high"
                        if item_name in ("main_conflict", "payoff")
                        else "medium"
                    ),
                    quote=str(item.get("evidence") or "")[:200],
                    reason=(
                        f"任务书未兑现 [{item_name}]："
                        f"预期「{item.get('expected', '')}」，"
                        f"{item.get('reason') or '正文中未见兑现'}"
                    ),
                )
            )
        decisions.append(
            _make_decision(
                step="brief_validation",
                decision="任务书兑现存在缺口(仅报告)",
                reason=(
                    f"pass_rate={brief_report.get('pass_rate', 0):.2f}, "
                    f"unfulfilled={brief_report.get('unfulfilled_items', [])}"
                ),
                data={"suggested_debts": brief_report.get("suggested_debts", [])},
            )
        )

    decisions.append(
        _make_decision(
            step="review_chapter",
            decision=(
                "标记需修订(仅报告)" if result.need_rewrite else "审稿通过"
            ),
            reason=(
                f"issues={len(result.issues)}, "
                f"overuse={len(result.style_overuse_hits)}, "
                f"consistency_flags={len(result.consistency_flags)}"
            ),
            data={
                "high_severity_count": result.high_severity_count,
                "medium_severity_count": result.medium_severity_count,
                "overuse_hits": result.style_overuse_hits[:10],
                # P1-2 分级统计（prose/chapter_structure/outline），
                # 供 pipeline 分级处置与观测使用
                "level_counts": _level_counts(result),
            },
        )
    )

    # Persist to the same state slot as the old trio so state_writeback /
    # _build_chapter_record keep working without schema changes. The shape is
    # dict-of-dict-compatible (no scores field, but rule_passed stays True).
    quality_payload: dict[str, Any] = {
        "chapter_number": chapter_number,
        "need_rewrite": result.need_rewrite,
        "strengths": list(result.strengths),
        "issues": [i.model_dump() for i in result.issues],
        "specific_revisions": [r.model_dump() for r in result.specific_revisions],
        "overall_assessment": result.overall_assessment,
        "style_overuse_hits": result.style_overuse_hits,
        "consistency_flags": [f.model_dump() for f in result.consistency_flags],
        "brief_fulfillment": brief_report,
        "decision_gate_prescreen": prescreen_report,
        # Back-compat keys expected by _build_chapter_record (always empty/trivial now):
        "rule_check": {"passed": True},
        "scores": {},
        "retention_scores": {},
        "suggestions": [r.suggestion for r in result.specific_revisions if r.suggestion],
    }

    return {
        "current_chapter_quality": quality_payload,
        "decisions": decisions,
        "errors": errors,
        "completed_nodes": ["reviewer"],
        # Clear rewrite prompt slot so stale feedback doesn't leak into next chapter.
        "current_chapter_rewrite_prompt": "",
    }
