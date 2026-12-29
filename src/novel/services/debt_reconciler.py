"""Narrative Debt Auto-Reconciler (v4.9).

Automatically reconciles open narrative debts (``pending`` / ``overdue``)
against newly written chapters using a 3-stage cascade:

1. **Step A (Normalized Duplicate Cleanup)**: Deduplicates open debts sharing
   the same normalized description key, keeping the earliest one and archiving
   duplicates as ``abandoned``.
2. **Step B (System One ``d1-2B`` zero-token batch check)**: When an optional
   ``decision_gate`` is supplied, evaluates up to ``max_d1_batch`` open debts
   in a single concurrent ``decision_gate.evaluate(context, questions)`` call
   and marks debts with ``noul >= 0.72`` as ``fulfilled``.
3. **Step C (Deterministic Chinese lexical + short-term expiration)**:
   - Marks a debt ``fulfilled`` when the chapter text/summary matches
     sufficient meaningful Chinese content tokens from the debt description
     AND contains a resolution/completion signal.
   - Archives untouched ``must_pay_next`` debts that are 5+ chapters old
     (``source_chapter <= chapter_number - 5``) as ``abandoned``.
   - Never auto-abandons ``long_tail_payoff`` debts.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

log = logging.getLogger("novel.services.debt_reconciler")

_CHAPTER_FILE_RE = re.compile(r"^chapter_(\d+)\.(json|txt)$")
_DEBT_PREFIX_RE = re.compile(r"^\s*\[debt\]\s*", re.IGNORECASE)
_NON_WORD_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

_STOP_WORDS: tuple[str, ...] = (
    "必须", "需要", "继续", "进行", "相关", "问题", "章节", "主角",
    "之后", "目前", "当前", "已经", "应该", "可以", "这个", "那个",
    "没有", "因为", "所以", "如果", "但是", "并且", "或者", "自己",
    "他们", "我们", "她们", "然后", "开始", "一下", "一个", "怎么",
    "什么", "是否", "以及", "通过", "关于", "其中", "可能", "所有",
    "还是", "依然", "依旧", "即将", "尽快", "立刻", "马上", "接下来",
    "下一章", "本章", "前文", "遗留", "待办", "事项", "后续",
)

_SINGLE_CHAR_PARTICLES: frozenset[str] = frozenset(
    "的了在是和与对把被将向从到为之着过不也都要求会能就再并或而但给让使于第章回"
)

_RESOLUTION_SIGNALS: tuple[str, ...] = (
    "完成", "解决", "核对完毕", "驳回", "撤回", "查清", "交割",
    "落定", "揭晓", "化解", "了结", "平息", "达成", "揭穿",
    "签字", "收尾", "证实", "脱险", "归案", "清算",
)

_NEGATION_PREFIXES: tuple[str, ...] = (
    "暂未", "未能", "无法", "尚未", "还没", "绝不",
    "未", "没", "不", "无", "非", "难", "别", "勿", "尚",
)
_STRONG_CLAUSE_NEGATIONS: tuple[str, ...] = (
    "暂未", "未能", "无法", "尚未", "还没", "还未",
    "没能", "仍未", "并未", "未曾", "不曾", "绝不", "没有", "毫无",
    "没查清", "未查清",
)
_CONDITIONAL_MARKERS: tuple[str, ...] = (
    "如果", "假如", "倘若", "若是", "要是", "一旦",
)
_QUESTION_MARKERS: tuple[str, ...] = (
    "谁能", "能否", "是否", "何曾", "岂能", "了吗",
)
_BELIEF_MARKERS: tuple[str, ...] = (
    "以为", "误以为", "自以为", "原以为",
)
_NON_FACTUAL_BLOCKERS: tuple[str, ...] = (
    *_CONDITIONAL_MARKERS,
    *_QUESTION_MARKERS,
    *_BELIEF_MARKERS,
)
_FUTURE_INTENT_MARKERS: tuple[str, ...] = (
    "将要", "即将", "必须", "须在", "准备", "打算", "计划",
    "明天", "明日", "次日", "日后", "届时", "想要", "试图",
    "希望", "务必", "一定", "若能", "若是", "尚未", "还未",
    "待到", "等明天",
)
_COMPLETED_ASPECT_MARKERS: tuple[str, ...] = (
    "已", "已经", "终于", "彻底", "全部", "顺利", "当场", "果然", "正式",
)
_CLAUSE_BREAK_RE = re.compile(r"[。！？；，\n]")
_SENTENCE_WITH_PUNCT_RE = re.compile(r"[^。！？!?\n]+[。！？!?]*")
_HARD_CLAUSE_SPLIT_RE = re.compile(r"(?:[；;]|——)+")
_SOFT_CLAUSE_SPLIT_RE = re.compile(r"[，,]+")
_CONTRASTIVE_BREAK_RE = re.compile(r"(?:但是|不过|然而|可是|但)")
_CONTRASTIVE_OR_SHIFT_RE = re.compile(
    r"(?:但是|不过|然而|可是|但|却|只是|反而|反倒|虽然|尽管|固然|另外|此外|与此同时|另一边)"
)
_SEQUENTIAL_CONTINUATION_PREFIXES: tuple[str, ...] = (
    "随后", "随即", "接着", "紧接着", "最终", "终于",
    "此事", "此案", "案件终于", "真相终于", "事情终于",
    "一切终于", "问题终于", "风波终于", "纠纷终于",
)

_D1_FULFILL_THRESHOLD = 0.72
_MUST_PAY_EXPIRE_GAP = 5
_NEAR_SIGNAL_WINDOW = 120


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _normalize_debt_key(description: str) -> str:
    """Normalize debt description for duplicate detection.

    Strips leading ``[debt]`` prefix, whitespace, and punctuation,
    returning the full lowercased normalized string (never truncated)
    so distinct debts sharing a long prefix are never falsely merged.
    """
    cleaned = _DEBT_PREFIX_RE.sub("", str(description or ""))
    cleaned = _NON_WORD_RE.sub("", cleaned).lower()
    return cleaned


def _mark_debt_abandoned(
    obligation_tracker: Any,
    debt_id: str,
    chapter_number: int,
    note: str,
) -> None:
    """Mark a debt as ``abandoned`` across DB-backed, in-memory, or mock trackers."""
    if hasattr(obligation_tracker, "mark_debt_abandoned"):
        obligation_tracker.mark_debt_abandoned(debt_id, chapter_number, note=note)
        return

    mem_store = getattr(obligation_tracker, "_mem_store", None)
    if mem_store is not None:
        if debt_id in mem_store:
            mem_store[debt_id]["status"] = "abandoned"
            mem_store[debt_id]["fulfilled_at"] = str(chapter_number)
            mem_store[debt_id]["fulfillment_note"] = note
        return

    db = getattr(obligation_tracker, "db", None)
    if db is not None and hasattr(db, "update_debt_status"):
        db.update_debt_status(
            debt_id=debt_id,
            status="abandoned",
            fulfilled_at=str(chapter_number),
            note=note,
        )
        return

    log.debug(
        "Unable to mark debt %s abandoned: tracker has no supported mutation method",
        debt_id,
    )


def _extract_zh_segments(
    description: str,
    character_names: set[str] | None = None,
) -> list[str]:
    """Extract clean Chinese content segments after stripping character names, stop words, and particles."""
    text = _DEBT_PREFIX_RE.sub("", str(description or ""))
    # Strip known character names first so mentioning a character alone never counts as an event token
    if character_names:
        clean_names = sorted(
            (str(n).strip() for n in character_names if len(str(n).strip()) >= 2),
            key=len,
            reverse=True,
        )
        for cname in clean_names:
            if cname in text:
                text = text.replace(cname, "|")

    # Replace stop words with delimiters so adjacent words don't merge falsely
    for sw in sorted(_STOP_WORDS, key=len, reverse=True):
        if sw in text:
            text = text.replace(sw, "|")

    segments: list[str] = []
    for run in _ZH_RUN_RE.findall(text):
        # Split on single-char function particles
        buf: list[str] = []
        for ch in run:
            if ch in _SINGLE_CHAR_PARTICLES:
                if len(buf) >= 2:
                    segments.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        if len(buf) >= 2:
            segments.append("".join(buf))
    return segments


def _extract_content_tokens(
    description: str,
    character_names: set[str] | None = None,
) -> list[str]:
    """Extract meaningful 2–4 char Chinese content tokens from a debt description."""
    stop_set = set(_STOP_WORDS) | set(_RESOLUTION_SIGNALS)
    tokens: list[str] = []
    seen: set[str] = set()

    for seg in _extract_zh_segments(description, character_names=character_names):
        n = len(seg)
        if n <= 4:
            if seg not in stop_set and seg not in seen:
                seen.add(seg)
                tokens.append(seg)
            if n == 4:
                for sub in (seg[:2], seg[2:]):
                    if sub not in stop_set and sub not in seen:
                        seen.add(sub)
                        tokens.append(sub)
        else:
            # Slice into non-overlapping 2-char units (plus trailing 2-char if odd)
            for i in range(0, n - 1, 2):
                sub = seg[i : i + 2]
                if len(sub) == 2 and sub not in stop_set and sub not in seen:
                    seen.add(sub)
                    tokens.append(sub)
            if n % 2 == 1:
                tail = seg[-2:]
                if tail not in stop_set and tail not in seen:
                    seen.add(tail)
                    tokens.append(tail)
    return tokens


def _is_negated(text: str, pos: int) -> bool:
    """Return True if *text* has a Chinese negation prefix right before *pos*.

    Inspects up to 8 characters preceding *pos* within the current clause.
    """
    if pos <= 0 or not text:
        return False
    prefix = text[max(0, pos - 8) : pos]
    clause_prefix = _CLAUSE_BREAK_RE.split(prefix)[-1]
    return any(neg in clause_prefix for neg in _NEGATION_PREFIXES)


def _has_future_intent(sentence: str, sig_pos: int) -> bool:
    """Return True if the signal at *sig_pos* is preceded by a future/intent/plan marker.

    For the narrative temporal transition ``次日`` ("the next day"), if ``次日`` is
    the only matched marker and an explicit completion aspect marker (e.g. ``已``,
    ``已经``, ``终于``) appears between ``次日`` and the resolution signal (such as
    ``次日已查清失踪账本的伪造真相``), treat it as completed past narration rather
    than future intent.
    """
    if sig_pos <= 0 or not sentence:
        return False
    prefix = sentence[:sig_pos]
    active_prefix = _CONTRASTIVE_BREAK_RE.split(prefix)[-1]
    matched_markers = [m for m in _FUTURE_INTENT_MARKERS if m in active_prefix]
    if not matched_markers:
        return False
    if matched_markers == ["次日"]:
        after_next_day = active_prefix.rsplit("次日", 1)[-1]
        if any(cm in after_next_day for cm in _COMPLETED_ASPECT_MARKERS):
            return False
    return True


def _is_interrogative_sentence(sentence: str) -> bool:
    """Return True if *sentence* contains question punctuation (``？`` or ``?``)."""
    return bool(sentence) and ("？" in sentence or "?" in sentence)


def _has_non_factual_blocker(text: str) -> bool:
    """Return True if *text* contains conditional, question, or mistaken-belief markers."""
    if not text:
        return False
    return any(marker in text for marker in _NON_FACTUAL_BLOCKERS)


def _has_clause_blocker(clause: str) -> bool:
    """Return True if *clause* contains any negation, non-factual, or future-intent blocker."""
    if not clause:
        return False
    if _has_non_factual_blocker(clause):
        return True
    if any(neg in clause for neg in _STRONG_CLAUSE_NEGATIONS):
        return True
    matched_future = [m for m in _FUTURE_INTENT_MARKERS if m in clause]
    if matched_future:
        if matched_future == ["次日"]:
            after_next_day = clause.rsplit("次日", 1)[-1]
            if any(cm in after_next_day for cm in _COMPLETED_ASPECT_MARKERS):
                return False
        return True
    return False


def _is_signal_blocked_in_sentence(sentence: str, sig_pos: int) -> bool:
    """Return True if a resolution signal at *sig_pos* is negated, future-intended, or non-factual."""
    if _is_interrogative_sentence(sentence):
        return True
    if _has_non_factual_blocker(sentence):
        return True
    if _is_negated(sentence, sig_pos):
        return True
    if _has_future_intent(sentence, sig_pos):
        return True
    active_prefix = _CONTRASTIVE_BREAK_RE.split(sentence[:sig_pos])[-1]
    clause_prefix = _CLAUSE_BREAK_RE.split(active_prefix)[-1]
    return any(neg in clause_prefix for neg in _STRONG_CLAUSE_NEGATIONS)


def _find_valid_signal_in_clause(clause: str, preceding_context: str = "") -> str:
    """Return the first un-negated, non-future, factual resolution signal in *clause*."""
    if not clause or _is_interrogative_sentence(clause) or _has_non_factual_blocker(clause):
        return ""
    if preceding_context:
        clause_starts_contrastive = bool(
            _CONTRASTIVE_BREAK_RE.match(clause.lstrip())
        )
        if not clause_starts_contrastive:
            active_preceding = _CONTRASTIVE_BREAK_RE.split(preceding_context)[-1]
            if _has_non_factual_blocker(active_preceding):
                return ""
    for sig in _RESOLUTION_SIGNALS:
        search_from = 0
        while search_from < len(clause):
            sig_pos = clause.find(sig, search_from)
            if sig_pos == -1:
                break
            if not _is_signal_blocked_in_sentence(clause, sig_pos):
                return sig
            search_from = sig_pos + 1
    return ""


def _find_valid_signal_in_sentence(sentence: str) -> str:
    """Return the first un-negated, non-future, factual resolution signal in *sentence*."""
    return _find_valid_signal_in_clause(sentence)


def _extract_matched_tokens_in_text(
    segments: list[str],
    text: str,
    stop_set: set[str],
    signal_set: set[str],
) -> list[str]:
    """Return distinct matched debt event tokens found inside *text*."""
    matched_tokens: list[str] = []
    seen_matched: set[str] = set()

    for seg in segments:
        seg_len = len(seg)
        if seg_len < 2:
            continue

        # Greedy non-overlapping scan across the segment inside this clause/sentence
        i = 0
        while i <= seg_len - 2:
            matched_here = False
            for span in (4, 3, 2):
                if i + span > seg_len:
                    continue
                cand = seg[i : i + span]
                if cand in stop_set or cand in signal_set:
                    continue
                if cand in text:
                    if span == 4:
                        left, right = cand[:2], cand[2:]
                        for part in (left, right):
                            if (
                                part not in stop_set
                                and part not in signal_set
                                and part not in seen_matched
                            ):
                                seen_matched.add(part)
                                matched_tokens.append(part)
                    else:
                        if cand not in seen_matched:
                            seen_matched.add(cand)
                            matched_tokens.append(cand)
                    i += span
                    matched_here = True
                    break
            if not matched_here:
                i += 1

    return matched_tokens


def _tokens_sufficient(matched_tokens: list[str], total_slots: int) -> bool:
    """Check whether *matched_tokens* satisfies minimum debt token coverage."""
    if not matched_tokens:
        return False
    overlap_ratio = len(matched_tokens) / max(1, total_slots)
    is_short_desc = total_slots <= 2
    return len(matched_tokens) >= 2 or (is_short_desc and overlap_ratio >= 0.45)


def _match_debt_in_sentence(
    segments: list[str],
    total_slots: int,
    sentence: str,
    stop_set: set[str],
    signal_set: set[str],
) -> tuple[bool, list[str], str]:
    """Check whether *sentence* contains BOTH sufficient event tokens AND a valid signal
    within the same affirmative clause (or an uninterrupted affirmative comma continuation)."""
    if not sentence or _is_interrogative_sentence(sentence):
        return False, [], ""

    hard_segments = [
        seg.strip() for seg in _HARD_CLAUSE_SPLIT_RE.split(sentence) if seg.strip()
    ]
    hard_prefix_parts: list[str] = []

    for hard_seg in hard_segments:
        clauses = [c.strip() for c in _SOFT_CLAUSE_SPLIT_RE.split(hard_seg) if c.strip()]
        if not clauses:
            continue

        # Pass 1: Strict same-clause co-occurrence of debt event tokens + affirmative signal
        for idx, clause in enumerate(clauses):
            preceding = "，".join([*hard_prefix_parts, *clauses[:idx]])
            sig = _find_valid_signal_in_clause(clause, preceding_context=preceding)
            if not sig:
                continue
            tokens = _extract_matched_tokens_in_text(segments, clause, stop_set, signal_set)
            if _tokens_sufficient(tokens, total_slots):
                return True, tokens, sig

        # Pass 2: Uninterrupted affirmative sequential comma-chain within the same hard segment
        # (never crosses semicolons/em-dashes, contrastives like "但/却", or any blocked clause)
        preceding_hard = "；".join(hard_prefix_parts)
        hard_prefix_blocked = bool(
            preceding_hard
            and _has_non_factual_blocker(_CONTRASTIVE_BREAK_RE.split(preceding_hard)[-1])
        )
        if (
            len(clauses) >= 2
            and not hard_prefix_blocked
            and not any(_CONTRASTIVE_OR_SHIFT_RE.search(c) for c in clauses)
            and not any(_has_clause_blocker(c) for c in clauses)
        ):
            for idx in range(1, len(clauses)):
                clause = clauses[idx]
                sig = _find_valid_signal_in_clause(clause)
                if not sig:
                    continue
                clause_tokens = _extract_matched_tokens_in_text(
                    segments, clause, stop_set, signal_set
                )
                starts_with_cont = clause.startswith(_SEQUENTIAL_CONTINUATION_PREFIXES)
                has_cont_marker = starts_with_cont or any(
                    m in clause for m in _COMPLETED_ASPECT_MARKERS
                )
                if not ((clause_tokens and has_cont_marker) or starts_with_cont):
                    continue
                combined_tokens: list[str] = []
                seen_toks: set[str] = set()
                for prev_c in clauses[: idx + 1]:
                    for tok in _extract_matched_tokens_in_text(
                        segments, prev_c, stop_set, signal_set
                    ):
                        if tok not in seen_toks:
                            seen_toks.add(tok)
                            combined_tokens.append(tok)
                if _tokens_sufficient(combined_tokens, total_slots):
                    return True, combined_tokens, sig

        hard_prefix_parts.append(hard_seg)

    return False, [], ""


def _match_debt_in_text(
    description: str,
    haystack: str,
    chapter_summary: str = "",
    *,
    character_names: set[str] | None = None,
) -> tuple[bool, list[str], str]:
    """Determine if a debt description is lexically resolved in *haystack*.

    Splits *chapter_summary* and *haystack* into sentences while preserving
    terminal punctuation (``。！？!?``), rejects interrogative/conditional/
    belief/negated statements, and requires matched non-character event tokens
    AND an affirmative resolution signal within the same affirmative clause.

    Returns:
        ``(matched, matched_tokens, matched_signal)``
    """
    if (not haystack and not chapter_summary) or not description:
        return False, [], ""

    stop_set = set(_STOP_WORDS)
    signal_set = set(_RESOLUTION_SIGNALS)
    segments = _extract_zh_segments(description, character_names=character_names)
    if not segments:
        return False, [], ""

    # Count non-overlapping event content slots (excluding standalone signal-only segments)
    total_slots = 0
    for seg in segments:
        seg_len = len(seg)
        if seg_len < 2 or seg in signal_set:
            continue
        total_slots += max(1, (seg_len + 1) // 2) if seg_len >= 4 else 1

    if total_slots == 0:
        return False, [], ""

    candidate_sentences: list[str] = []
    for block in (chapter_summary, haystack):
        if not block:
            continue
        for raw_sent in _SENTENCE_WITH_PUNCT_RE.findall(block):
            sent = raw_sent.strip()
            if sent:
                candidate_sentences.append(sent)

    for sent in candidate_sentences:
        matched, tokens, sig = _match_debt_in_sentence(
            segments, total_slots, sent, stop_set, signal_set
        )
        if matched:
            return True, tokens, sig

    return False, [], ""


def _dedup_open_debts(
    obligation_tracker: Any,
    chapter_number: int,
    open_debts: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Step A: deduplicate open debts by ``(tier, normalized_description)``.

    Partitions ``long_tail_payoff`` debts into their own dedup tier separate
    from short-term debts (``must_pay_next`` / ``pay_within_3``) so a
    ``long_tail_payoff`` debt is NEVER deduplicated/abandoned against a
    short-term debt sharing the same description. Within each tier, keeps the
    earliest debt (lowest ``source_chapter``, then earliest timestamp/order)
    and marks exact normalized duplicates as ``abandoned``.

    Returns:
        ``(kept_debts_in_original_order, abandoned_items)``
    """
    if len(open_debts) <= 1:
        return list(open_debts), []

    indexed = list(enumerate(open_debts))
    # Sort chronologically to guarantee the earliest debt in each tier is always kept
    chronological = sorted(
        indexed,
        key=lambda pair: (
            int(pair[1].get("source_chapter") or 0),
            str(pair[1].get("created_at") or ""),
            pair[0],
        ),
    )

    seen_keys: dict[tuple[str, str], str] = {}
    duplicate_ids: set[str] = set()
    abandoned_items: list[dict[str, Any]] = []
    dedup_note = "重复叙事债自动去重归档"

    for _orig_idx, debt in chronological:
        debt_id = str(debt.get("debt_id") or "")
        desc = str(debt.get("description") or "")
        norm_key = _normalize_debt_key(desc)
        if not norm_key:
            continue
        debt_type = str(debt.get("type") or "")
        tier = "long_tail_payoff" if debt_type == "long_tail_payoff" else "short_term"
        key = (tier, norm_key)
        if key in seen_keys:
            _mark_debt_abandoned(
                obligation_tracker,
                debt_id,
                chapter_number,
                note=dedup_note,
            )
            duplicate_ids.add(debt_id)
            abandoned_items.append(
                {
                    "debt_id": debt_id,
                    "source_chapter": debt.get("source_chapter"),
                    "action": "abandoned",
                    "reason": "duplicate",
                    "duplicate_of": seen_keys[key],
                    "chapter": chapter_number,
                    "note": dedup_note,
                    "description": desc[:100],
                }
            )
        else:
            seen_keys[key] = debt_id

    kept = [
        d for d in open_debts if str(d.get("debt_id") or "") not in duplicate_ids
    ]
    return kept, abandoned_items


def _load_novel_chapters(novel_dir: Path) -> list[tuple[int, str, str]]:
    """Load written chapters in ascending chapter order.

    Returns list of ``(chapter_number, chapter_text, chapter_summary)``.
    Prefers ``chapters/chapter_NNN.txt`` as single source of truth (matching
    ``FileManager.load_chapter``) and falls back to ``chapters/chapter_NNN.json``
    ``full_text`` only when ``.txt`` is missing or empty, without mutating
    ``novel.json``.
    """
    chapters_dir = novel_dir / "chapters"
    if not chapters_dir.exists():
        return []

    outline_summaries: dict[int, str] = {}
    novel_json = novel_dir / "novel.json"
    if novel_json.exists():
        try:
            ndata = json.loads(novel_json.read_text(encoding="utf-8"))
            for ch in (ndata.get("outline") or {}).get("chapters") or []:
                num = ch.get("chapter_number")
                summ = ch.get("chapter_summary") or ch.get("summary") or ""
                if isinstance(num, int) and summ:
                    outline_summaries[num] = str(summ)
        except Exception:
            pass

    by_num: dict[int, dict[str, Path]] = {}
    for p in chapters_dir.iterdir():
        if not p.is_file():
            continue
        m = _CHAPTER_FILE_RE.match(p.name)
        if not m:
            continue
        ch_num = int(m.group(1))
        ext = m.group(2)
        by_num.setdefault(ch_num, {})[ext] = p

    loaded: list[tuple[int, str, str]] = []
    for ch_num in sorted(by_num.keys()):
        files = by_num[ch_num]
        text = ""
        summary = ""
        if "txt" in files:
            try:
                txt_content = files["txt"].read_text(encoding="utf-8")
                if txt_content.strip():
                    text = txt_content
            except Exception as exc:
                log.debug("Failed reading chapter %d TXT: %s", ch_num, exc)
        if "json" in files:
            try:
                cdata = json.loads(files["json"].read_text(encoding="utf-8"))
                if not text:
                    text = str(cdata.get("full_text") or cdata.get("text") or "")
                summary = str(
                    cdata.get("actual_summary")
                    or cdata.get("summary")
                    or cdata.get("chapter_summary")
                    or ""
                )
            except Exception as exc:
                log.debug("Failed reading chapter %d JSON: %s", ch_num, exc)
        if not summary:
            summary = outline_summaries.get(ch_num, "")
        loaded.append((ch_num, text, summary))

    return loaded


def _load_novel_character_names(novel_dir: Path) -> set[str]:
    """Read character names from ``novel.json`` (read-only) for token filtering."""
    novel_json = novel_dir / "novel.json"
    if not novel_json.is_file():
        return set()
    try:
        ndata = json.loads(novel_json.read_text(encoding="utf-8"))
        names: set[str] = set()
        for ch in ndata.get("characters") or []:
            if isinstance(ch, dict):
                name = str(ch.get("name") or "").strip()
                if len(name) >= 2:
                    names.add(name)
        return names
    except Exception:
        return set()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def reconcile_chapter_debts(
    obligation_tracker: Any,
    chapter_number: int,
    chapter_text: str,
    *,
    chapter_summary: str = "",
    decision_gate: Any | None = None,
    max_d1_batch: int = 8,
    character_names: set[str] | None = None,
    allow_long_tail_heuristic: bool = False,
) -> dict[str, Any]:
    """Reconcile open narrative debts strictly before *chapter_number*.

    Args:
        obligation_tracker: ``ObligationTracker`` instance.
        chapter_number: Current chapter number being evaluated.
        chapter_text: Full prose text of *chapter_number*.
        chapter_summary: Optional chapter summary text.
        decision_gate: Optional System One ``DecisionGate`` for zero-token
            concurrent ``noul`` fulfillment evaluation.
        max_d1_batch: Maximum number of open debts evaluated per single
            ``decision_gate.evaluate`` call.
        character_names: Optional set of known character names excluded from
            counting as event content tokens.
        allow_long_tail_heuristic: When ``False`` (default), Step C heuristic
            lexical matching never silently fulfills ``long_tail_payoff`` debts
            (only ``d1-2B``, explicit ``foreshadowing_collected``, or author
            confirmation may resolve long-tail payoffs).

    Returns:
        Dict ``{"checked", "fulfilled", "abandoned", "items", "mode"}``.
    """
    try:
        open_debts = list(obligation_tracker.get_debts_for_chapter(chapter_number))
    except Exception as exc:
        log.debug("reconcile_chapter_debts: failed to query open debts: %s", exc)
        return {
            "checked": 0,
            "fulfilled": 0,
            "abandoned": 0,
            "items": [],
            "mode": "rule",
        }

    if not open_debts:
        return {
            "checked": 0,
            "fulfilled": 0,
            "abandoned": 0,
            "items": [],
            "mode": "rule",
        }

    checked = len(open_debts)
    items: list[dict[str, Any]] = []
    fulfilled_count = 0
    abandoned_count = 0
    used_d1 = False

    # --- Step A: Normalized Duplicate Cleanup ---
    remaining_open, dedup_items = _dedup_open_debts(
        obligation_tracker, chapter_number, open_debts
    )
    if dedup_items:
        abandoned_count += len(dedup_items)
        items.extend(dedup_items)

    resolved_ids: set[str] = set()
    has_content = bool((chapter_text or "").strip() or (chapter_summary or "").strip())

    # --- Step B: System One (d1-2B) zero-token concurrent batch check ---
    if decision_gate is not None and remaining_open and has_content and max_d1_batch > 0:
        batch = remaining_open[:max_d1_batch]
        context_parts: list[str] = []
        if chapter_summary:
            context_parts.append(f"【第{chapter_number}章摘要】{chapter_summary.strip()}")
        if chapter_text:
            context_parts.append(f"【第{chapter_number}章正文】\n{chapter_text.strip()[:5500]}")
        context = "\n\n".join(context_parts)

        questions: dict[str, dict[str, Any]] = {}
        key_to_debt: dict[str, dict[str, Any]] = {}
        for idx, debt in enumerate(batch):
            q_key = f"debt_{idx}"
            src_ch = debt.get("source_chapter", "?")
            desc = str(debt.get("description") or "").strip()
            questions[q_key] = {
                "type": "noul",
                "instructions": (
                    f"前文第{src_ch}章待办事项：「{desc}」。"
                    "本章内容是否已解决、完成或自然终结该前文待办事项？"
                ),
            }
            key_to_debt[q_key] = debt

        try:
            raw_eval = decision_gate.evaluate(context, questions)
            if isinstance(raw_eval, tuple) and len(raw_eval) >= 1:
                answers = raw_eval[0] or {}
            elif isinstance(raw_eval, dict):
                answers = raw_eval
            else:
                answers = {}

            if isinstance(answers, dict):
                used_d1 = True
                for q_key, debt in key_to_debt.items():
                    debt_id = str(debt.get("debt_id") or "")
                    ans = answers.get(q_key) or answers.get(debt_id)
                    if not isinstance(ans, dict):
                        continue
                    try:
                        prob = float(ans.get("noul", 0.0))
                    except (TypeError, ValueError):
                        prob = 0.0
                    if prob >= _D1_FULFILL_THRESHOLD:
                        note = f"第{chapter_number}章 d1-2B 自动核销（P={prob:.2f}）"
                        obligation_tracker.mark_debt_fulfilled(
                            debt_id, chapter_number, note=note
                        )
                        resolved_ids.add(debt_id)
                        fulfilled_count += 1
                        items.append(
                            {
                                "debt_id": debt_id,
                                "source_chapter": debt.get("source_chapter"),
                                "action": "fulfilled",
                                "reason": "d1_noul",
                                "prob": round(prob, 4),
                                "chapter": chapter_number,
                                "note": note,
                                "description": str(debt.get("description") or "")[:100],
                            }
                        )
        except Exception as exc:
            log.debug(
                "reconcile_chapter_debts: decision_gate failed (falling through to rule): %s",
                exc,
            )

    # --- Step C: Deterministic Chinese lexical + short-term expiration ---
    char_name_set: set[str] | None = (
        {str(n).strip() for n in character_names if str(n).strip()}
        if character_names
        else None
    )

    for debt in remaining_open:
        debt_id = str(debt.get("debt_id") or "")
        if debt_id in resolved_ids:
            continue

        desc = str(debt.get("description") or "")
        debt_type = str(debt.get("type") or "")
        try:
            src_ch = int(debt.get("source_chapter") or 0)
        except (TypeError, ValueError):
            src_ch = 0

        if has_content and (allow_long_tail_heuristic or debt_type != "long_tail_payoff"):
            matched, matched_tokens, sig = _match_debt_in_text(
                desc,
                chapter_text or "",
                chapter_summary=chapter_summary or "",
                character_names=char_name_set,
            )
            if matched:
                note = f"第{chapter_number}章自动核销（剧情已推进解决）"
                obligation_tracker.mark_debt_fulfilled(
                    debt_id, chapter_number, note=note
                )
                resolved_ids.add(debt_id)
                fulfilled_count += 1
                items.append(
                    {
                        "debt_id": debt_id,
                        "source_chapter": src_ch,
                        "action": "fulfilled",
                        "reason": "lexical_match",
                        "matched_tokens": matched_tokens,
                        "signal": sig,
                        "chapter": chapter_number,
                        "note": note,
                        "description": desc[:100],
                    }
                )
                continue

        # Short-term immediate obligation expiration (NEVER auto-abandon long_tail_payoff)
        if (
            debt_type == "must_pay_next"
            and src_ch > 0
            and src_ch <= chapter_number - _MUST_PAY_EXPIRE_GAP
        ):
            gap = chapter_number - src_ch
            note = f"短期即刻待办已跨 {gap} 章自然过期，自动归档"
            _mark_debt_abandoned(
                obligation_tracker, debt_id, chapter_number, note=note
            )
            resolved_ids.add(debt_id)
            abandoned_count += 1
            items.append(
                {
                    "debt_id": debt_id,
                    "source_chapter": src_ch,
                    "action": "abandoned",
                    "reason": "expired_must_pay_next",
                    "chapter": chapter_number,
                    "note": note,
                    "description": desc[:100],
                }
            )

    return {
        "checked": checked,
        "fulfilled": fulfilled_count,
        "abandoned": abandoned_count,
        "items": items,
        "mode": "d1" if used_d1 else "rule",
    }


def reconcile_novel_debts(
    novel_dir: Path | str,
    *,
    use_decision_gate: bool = False,
    decision_gate: Any | None = None,
) -> dict[str, Any]:
    """Scan all written chapters of a novel project and reconcile its debt ledger.

    Opens ``{novel_dir}/memory.db`` via ``StructuredDB`` (closing cleanly in
    ``finally``), runs :func:`reconcile_chapter_debts` across chapters ``2..N``
    plus a final dedup pass at ``N + 1``, and never mutates ``novel.json``.
    """
    novel_path = Path(novel_dir)
    novel_id = novel_path.name

    gate = decision_gate
    if use_decision_gate and gate is None:
        try:
            from src.novel.services.decision_gate import load_configured_decision_gate

            gate = load_configured_decision_gate()
        except Exception as exc:
            log.debug("reconcile_novel_debts: failed to load decision_gate: %s", exc)
            gate = None

    chapters = _load_novel_chapters(novel_path)
    character_names = _load_novel_character_names(novel_path)
    # Check volume_health_audit.json existence (read-only check; never mutate novel.json)
    _audit_exists = (novel_path / "volume_health_audit.json").exists()
    if _audit_exists:
        log.debug("reconcile_novel_debts: volume_health_audit.json present for %s", novel_id)

    db_path = novel_path / "memory.db"
    if not db_path.exists():
        return {
            "status": "ok",
            "novel_id": novel_id,
            "chapters_scanned": len(chapters),
            "total_before": 0,
            "fulfilled_count": 0,
            "abandoned_count": 0,
            "remaining_open": 0,
            "mode": "rule",
            "reconciled_items": [],
        }

    from src.novel.services.obligation_tracker import ObligationTracker
    from src.novel.storage.structured_db import StructuredDB

    db = StructuredDB(db_path)
    try:
        tracker = ObligationTracker(db)
        all_before = db.query_debts()
        before_count = sum(
            1 for d in all_before if d.get("status") in ("pending", "overdue")
        )

        total_fulfilled = 0
        total_abandoned = 0
        items: list[dict[str, Any]] = []
        used_mode = "rule"

        for ch_num, ch_text, ch_summary in chapters:
            if ch_num < 2:
                continue
            res = reconcile_chapter_debts(
                tracker,
                ch_num,
                ch_text,
                chapter_summary=ch_summary,
                decision_gate=gate,
                character_names=character_names,
            )
            total_fulfilled += int(res.get("fulfilled", 0))
            total_abandoned += int(res.get("abandoned", 0))
            items.extend(res.get("items") or [])
            if res.get("mode") == "d1":
                used_mode = "d1"

        # Final dedup pass at N + 1 to clean duplicates introduced in chapter N
        if chapters:
            max_ch = chapters[-1][0]
        elif all_before:
            max_ch = max(int(d.get("source_chapter") or 0) for d in all_before)
        else:
            max_ch = 0

        if max_ch >= 1:
            final_open = tracker.get_debts_for_chapter(max_ch + 1)
            _, final_dedup_items = _dedup_open_debts(tracker, max_ch + 1, final_open)
            if final_dedup_items:
                total_abandoned += len(final_dedup_items)
                items.extend(final_dedup_items)

        all_after = db.query_debts()
        after_count = sum(
            1 for d in all_after if d.get("status") in ("pending", "overdue")
        )
    finally:
        db.close()

    return {
        "status": "ok",
        "novel_id": novel_id,
        "chapters_scanned": len(chapters),
        "total_before": before_count,
        "fulfilled_count": total_fulfilled,
        "abandoned_count": total_abandoned,
        "remaining_open": after_count,
        "mode": used_mode,
        "reconciled_items": items[:50],
    }
