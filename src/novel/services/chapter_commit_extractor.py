"""ChapterCommitExtractor — 定稿后单次合并结构化提取器。

将原先分散在 4 处、每章重复调用 4 次 LLM 的后处理合并为**单次结构化提取**：
1. 章节场记板 ``ChapterHandoff``（时间/地点/在场人物状态/未完悬念/新确立事实/实录摘要）
2. 节拍指纹 ``BeatSignature``（地点类型/冲突形态/解决手段/1-3 个事件类型标签）
3. 叙事账本增量（角色状态变化、世界观变化、伏笔埋设/回收、弧线推进）
4. 新增叙事债务（``must_pay_next`` / ``pay_within_3`` / ``long_tail_payoff``）

设计保障：
- 仅在章节定稿（审稿通过或重试额度用尽）后由 ``commit_writeback`` 调用，
  废稿零提取、零污染；
- 内置防原文复读脱敏：若 ``unresolved_moment`` 与原文存在 ≥15 字重合，
  自动做客观状态脱敏改写，绝不像旧 ``PrevTailSummarizer`` 一刀切丢空；
- LLM 不可用或解析失败时优雅降级为纯规则提取，保证离线测试与鲁棒性。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from src.novel.models.chapter_handoff import (
    BeatSignature,
    ChapterHandoff,
    CharacterHandoffState,
)
from src.novel.services.beat_registry import extract_beats_rule_based, normalize_beats
from src.novel.services.prev_tail_summarizer import has_long_verbatim_overlap
from src.novel.utils import extract_json_from_llm

log = logging.getLogger("novel.commit_extractor")


_COMMIT_EXTRACT_SYSTEM = """\
你是资深长篇小说场记员与叙事状态分析师。阅读定稿章节后，用一次严谨的结构化 JSON 提取全量归档信息：

1. **handoff（场记板 — 供下一章开头精准衔接）**：
   - end_time: 章末定格时间点（如"第三日深夜""次日清晨"）
   - end_location: 章末定格地点
   - present_characters: 章末在场角色列表，每人含 name / location / physical_state / emotion / immediate_action
   - unresolved_moment: 用客观第三人称概括章末定格的未完成动作或悬念（≤120字，严禁照抄原文完整句子）
   - facts_established: 本章新确立且后续不可推翻的具体事实、约定、伤亡或数字（≤6条）
   - chapter_summary: 100-150字客观实录摘要（记录实际发生了什么）
2. **beat_signature（节拍指纹 — 用于后续章节差异化防重复）**：
   - setting_type: 地点类型（如：室内密谈/市集暗访/荒野伏击/宗门大殿/战场对峙）
   - conflict_type: 冲突形态（如：武力对抗/情报试探/利益博弈/信任危机/调查解谜/心理角力）
   - resolution_mode: 解决手段（如：以智破局/硬撼取胜/借力打力/战略撤退/代价交换/悬而未决）
   - scene_type: 主场景类型（战斗/对话/探索/修炼/交易/逃亡/日常）
   - beats: 1-3个泛化事件类型标签（4-8字，不含角色地名）
3. **ledger_changes（账本增量，只填明确发生的，不要臆测）**：
   - character_updates: [{"name": "...", "changes": {"health": "...", "location": "...", "emotion": "...", "new_ability": "...", "relationship": {"另一角色": "..."}}}]
   - world_updates: [{"type": "new_location|new_faction|new_rule|new_item", "name": "...", "description": "..."}]
   - foreshadowing_planted: [{"description": "...", "chapter": 章节号}]
   - foreshadowing_collected: [{"description": "...", "original_chapter": 原章节号或null}]
   - debts_added: [{"type": "must_pay_next|pay_within_3|long_tail_payoff", "description": "本章留下的明确未兑现承诺或紧迫悬念", "urgency_level": "normal|high"}]
   - arc_updates: [{"arc_name": "...", "progress_delta": 0.15, "phase_note": "..."}]

严格输出纯 JSON（不要 markdown 代码块或额外解释）。
"""


def _desensitize_verbatim(
    moment: str,
    chapter_tail: str,
    min_len: int = 15,
    chapter_number: int | None = None,
) -> str:
    """若 unresolved_moment 与章末原文存在 ≥min_len 字连续重合，做安全脱敏而非直接丢空。"""
    if not moment or not chapter_tail:
        return moment
    if not has_long_verbatim_overlap(moment, chapter_tail, min_len=min_len):
        return moment
    # 按句拆分，仅替换或剔除照抄原文的分句，保留客观状态骨架
    clauses = [c.strip() for c in re.split(r"[。！？；;\n]+", moment) if c.strip()]
    kept = [
        c for c in clauses
        if not has_long_verbatim_overlap(c, chapter_tail, min_len=min_len)
    ]
    if kept:
        return "；".join(kept)[:200]
    # 全部重合时做短语级摘要保留（截取核心名词片段，避免返回空串导致下章盲写）
    prefix = f"第{chapter_number}章" if chapter_number is not None else "上章"
    return f"承接{prefix}末未完事件（关键状态：{moment[:12]}…已待下章展开）"


class ChapterCommitExtractor:
    """定稿章节单次合并结构化提取器。"""

    def __init__(self, llm: Any | None = None) -> None:
        self.llm = llm

    def extract(
        self,
        *,
        chapter_text: str,
        chapter_number: int,
        title: str = "",
        characters: list[dict[str, Any]] | None = None,
        chapter_brief: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """单次提取全量归档包（LLM 优先，规则兜底）。"""
        if self.llm is not None and chapter_text:
            try:
                return self._extract_with_llm(
                    chapter_text=chapter_text,
                    chapter_number=chapter_number,
                    title=title,
                    characters=characters or [],
                    chapter_brief=chapter_brief,
                )
            except Exception as exc:
                log.warning("第%d章合并提取 LLM 失败，降级规则提取: %s", chapter_number, exc)

        return self._extract_rule_based(
            chapter_text=chapter_text,
            chapter_number=chapter_number,
            title=title,
            characters=characters or [],
        )

    def _extract_with_llm(
        self,
        *,
        chapter_text: str,
        chapter_number: int,
        title: str,
        characters: list[dict[str, Any]],
        chapter_brief: dict[str, Any] | None,
    ) -> dict[str, Any]:
        char_names = [
            c.get("name", "") for c in characters if isinstance(c, dict) and c.get("name")
        ]
        # 长章保留头尾，确保章末定格状态完整可见
        if len(chapter_text) > 5500:
            text_for_llm = chapter_text[:3000] + "\n……（中略）……\n" + chapter_text[-2500:]
        else:
            text_for_llm = chapter_text

        brief_hint = ""
        if chapter_brief and isinstance(chapter_brief, dict):
            goal = chapter_brief.get("goal") or chapter_brief.get("main_conflict") or ""
            if goal:
                brief_hint = f"\n本章原定目标：{goal}"

        user_prompt = (
            f"第{chapter_number}章正文（标题：「{title}」）\n"
            f"已知角色：{', '.join(char_names[:20]) or '无'}"
            f"{brief_hint}\n\n"
            f"【章节定稿正文】\n{text_for_llm}\n\n"
            "请输出包含 handoff / beat_signature / ledger_changes 三个顶层键的严格 JSON："
        )

        first_raw: dict[str, Any] | None = None
        final_raw: dict[str, Any] | None = None
        last_exc: Exception | None = None
        retry_hint = ""
        req_max_tokens = 3000

        for attempt in range(2):
            prompt = user_prompt + retry_hint
            # 仅对 LLM 调用（排除网络/鉴权 RuntimeError）与 JSON 解析做局部重试；
            # _normalize 留在循环外，避免确定性校验异常浪费二次 LLM 调用。
            try:
                resp = self.llm.chat(
                    messages=[
                        {"role": "system", "content": _COMMIT_EXTRACT_SYSTEM},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.2,
                    json_mode=True,
                    max_tokens=req_max_tokens,
                )
            except RuntimeError:
                # 鉴权/400/超时等底层后端错误不重试，直接交由上层降级
                raise
            except Exception as exc:
                last_exc = exc
                log.warning(
                    "ChapterCommitExtractor 第%d章第%d次调用异常: %s",
                    chapter_number,
                    attempt + 1,
                    exc,
                )
                if attempt == 0:
                    continue
                break

            if not resp or not resp.content:
                last_exc = ValueError("empty response from commit extractor")
                log.warning(
                    "ChapterCommitExtractor 第%d章第%d次返回空响应",
                    chapter_number,
                    attempt + 1,
                )
                if attempt == 0:
                    req_max_tokens = 4500
                    continue
                break

            try:
                raw = extract_json_from_llm(resp.content)
                if not isinstance(raw, dict):
                    raise ValueError("commit extractor returned non-dict JSON")
            except Exception as exc:
                last_exc = exc
                truncated = getattr(resp, "finish_reason", None) == "length"
                log.warning(
                    "ChapterCommitExtractor 第%d章第%d次 JSON 解析失败 (truncated=%s): %s",
                    chapter_number,
                    attempt + 1,
                    truncated,
                    exc,
                )
                if attempt == 0:
                    if truncated:
                        req_max_tokens = 4500
                    continue
                break

            if attempt == 0:
                first_raw = raw
                h_raw = raw.get("handoff") if isinstance(raw.get("handoff"), dict) else None
                # 仅在模型明确按新版 schema 返回了 handoff 对象却把时空锚点全留空时重试；
                # 兼容旧版平铺 ledger_changes JSON（无 handoff 键）不额外浪费二次调用。
                if h_raw is not None:
                    missing_fields = [
                        f for f in ("end_time", "end_location") if not str(h_raw.get(f) or "").strip()
                    ]
                    if len(missing_fields) == 2:
                        log.warning(
                            "ChapterCommitExtractor 第%d章首次提取缺少时空锚点 %s，自动重试一次",
                            chapter_number,
                            missing_fields,
                        )
                        retry_hint = (
                            "\n\n【重试提醒】上次输出缺少 handoff.end_time 与 handoff.end_location，"
                            "请务必根据正文结尾准确填写这两项字段，并保持完整 JSON 结构。"
                        )
                        continue
                final_raw = raw
                break
            else:
                final_raw = self._merge_raw_extracts(first_raw, raw) if first_raw is not None else raw
                break

        if final_raw is None and first_raw is not None:
            final_raw = first_raw
        if final_raw is not None:
            return self._normalize(final_raw, chapter_text=chapter_text, chapter_number=chapter_number)
        raise last_exc or ValueError("commit extractor failed")

    @staticmethod
    def _merge_raw_extracts(
        first: dict[str, Any], second: dict[str, Any]
    ) -> dict[str, Any]:
        """合并首次与重试提取结果：以第二次非空字段补齐 handoff，同时保留第一次已提取的账本增量。"""
        merged: dict[str, Any] = dict(first)
        for section in ("handoff", "beat_signature", "ledger_changes"):
            s1 = first.get(section) if isinstance(first.get(section), dict) else {}
            s2 = second.get(section) if isinstance(second.get(section), dict) else {}
            combined = dict(s1)
            for k, v in s2.items():
                if v not in (None, "", [], {}):
                    combined[k] = v
            merged[section] = combined
        for k, v in second.items():
            if k not in ("handoff", "beat_signature", "ledger_changes") and v not in (None, "", [], {}):
                merged[k] = v
        return merged

    def _normalize(
        self,
        raw: dict[str, Any],
        *,
        chapter_text: str,
        chapter_number: int,
    ) -> dict[str, Any]:
        h_raw = raw.get("handoff") if isinstance(raw.get("handoff"), dict) else {}
        bs_raw = raw.get("beat_signature") if isinstance(raw.get("beat_signature"), dict) else {}
        lc_raw = raw.get("ledger_changes") if isinstance(raw.get("ledger_changes"), dict) else {}

        # 若 LLM 直接把字段摊在顶层，也兼容承接
        if not lc_raw and any(k in raw for k in ("character_updates", "world_updates", "foreshadowing_planted")):
            lc_raw = raw

        present_chars: list[CharacterHandoffState] = []
        for item in (h_raw.get("present_characters") or []):
            if isinstance(item, dict) and item.get("name"):
                present_chars.append(
                    CharacterHandoffState(
                        name=str(item.get("name", ""))[:30],
                        location=str(item.get("location", ""))[:60],
                        physical_state=str(item.get("physical_state", ""))[:80],
                        emotion=str(item.get("emotion", ""))[:60],
                        immediate_action=str(item.get("immediate_action", ""))[:100],
                    )
                )

        tail = chapter_text[-600:] if chapter_text else ""
        unresolved = str(h_raw.get("unresolved_moment") or "").strip()[:220]
        unresolved = _desensitize_verbatim(
            unresolved, tail, chapter_number=chapter_number
        )

        summary = str(
            h_raw.get("chapter_summary")
            or raw.get("outline_summary")
            or raw.get("chapter_summary")
            or ""
        ).strip()[:200]
        if not summary and chapter_text:
            summary = self._fallback_summary(chapter_text)

        beats = normalize_beats(bs_raw.get("beats"))
        if not beats:
            rb = extract_beats_rule_based(chapter_text)
            beats = rb.get("beats") or []
            scene_type = str(bs_raw.get("scene_type") or rb.get("scene_type") or "")[:16]
        else:
            scene_type = str(bs_raw.get("scene_type") or "")[:16]

        beat_sig = BeatSignature(
            setting_type=str(bs_raw.get("setting_type") or "")[:30],
            conflict_type=str(bs_raw.get("conflict_type") or "")[:30],
            resolution_mode=str(bs_raw.get("resolution_mode") or "")[:30],
            scene_type=scene_type,
            beats=beats,
        )

        handoff = ChapterHandoff(
            chapter_number=chapter_number,
            end_time=str(h_raw.get("end_time") or "")[:60],
            end_location=str(h_raw.get("end_location") or "")[:80],
            present_characters=present_chars,
            unresolved_moment=unresolved,
            facts_established=[
                str(f).strip()[:120]
                for f in (h_raw.get("facts_established") or [])
                if str(f).strip()
            ][:8],
            chapter_summary=summary,
            beat_signature=beat_sig,
        )

        # 规范化账本增量（与 StateWriteback.write_back 契约对齐）
        changes = {
            "character_updates": [
                item for item in (lc_raw.get("character_updates") or [])
                if isinstance(item, dict) and item.get("name")
            ],
            "world_updates": [
                item for item in (lc_raw.get("world_updates") or [])
                if isinstance(item, dict) and item.get("name")
            ],
            "foreshadowing_planted": [
                {**item, "chapter": item.get("chapter", chapter_number)}
                for item in (lc_raw.get("foreshadowing_planted") or [])
                if isinstance(item, dict) and item.get("description")
            ],
            "foreshadowing_collected": [
                item for item in (lc_raw.get("foreshadowing_collected") or [])
                if isinstance(item, dict) and item.get("description")
            ],
            "arc_updates": [
                item for item in (lc_raw.get("arc_updates") or [])
                if isinstance(item, dict) and item.get("arc_name")
            ],
            "outline_summary": summary,
        }

        debts_added = [
            item for item in (lc_raw.get("debts_added") or [])
            if isinstance(item, dict) and item.get("description")
        ]

        return {
            "handoff": handoff.model_dump(),
            "actual_summary": summary,
            "beat_signature": beat_sig.model_dump(),
            "ledger_changes": changes,
            "debts_added": debts_added,
        }

    def _extract_rule_based(
        self,
        *,
        chapter_text: str,
        chapter_number: int,
        title: str,
        characters: list[dict[str, Any]],
    ) -> dict[str, Any]:
        from src.novel.agents.state_writeback import StateWriteback

        wb = StateWriteback(llm_client=None)
        changes = wb.extract_changes(
            chapter_text=chapter_text,
            chapter_number=chapter_number,
            characters=characters,
        )
        rb_beats = extract_beats_rule_based(chapter_text)
        summary = changes.get("outline_summary") or self._fallback_summary(chapter_text)

        # 规则推导在场人物（出现在章末 600 字中的已知角色）
        tail = chapter_text[-600:] if chapter_text else ""
        present = []
        for c in characters:
            name = c.get("name", "") if isinstance(c, dict) else ""
            if name and name in tail:
                present.append(CharacterHandoffState(name=name))

        # 规则模式下债务由上游注入的 debt_extractor 统一负责（避免绕过外部依赖注入）
        debts_added: list[dict[str, Any]] = []

        beat_sig = BeatSignature(
            scene_type=rb_beats.get("scene_type", ""),
            beats=rb_beats.get("beats", []),
        )
        handoff = ChapterHandoff(
            chapter_number=chapter_number,
            present_characters=present[:6],
            unresolved_moment=f"第{chapter_number}章「{title}」已收束，待承接后续发展。" if title else "",
            chapter_summary=summary,
            beat_signature=beat_sig,
        )
        return {
            "handoff": handoff.model_dump(),
            "actual_summary": summary,
            "beat_signature": beat_sig.model_dump(),
            "ledger_changes": changes,
            "debts_added": debts_added,
        }

    @staticmethod
    def _fallback_summary(chapter_text: str) -> str:
        if not chapter_text:
            return ""
        sentences = [s.strip() for s in re.split(r"[。！？\n]+", chapter_text) if len(s.strip()) >= 8]
        if not sentences:
            return chapter_text.strip()[:120]
        if len(sentences) <= 2:
            return "。".join(sentences)[:160]
        return f"{sentences[0]}。……{sentences[-1]}"[:180]


__all__ = ["ChapterCommitExtractor"]
