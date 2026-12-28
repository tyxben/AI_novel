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
    "完成", "解决", "核对完毕", "核对", "驳回", "撤回", "查清", "交割",
    "落定", "揭晓", "化解", "了结", "平息", "达成", "揭穿", "到手",
    "突破", "击败", "斩杀", "签字", "收尾", "证实", "交付", "脱险",
    "逃出", "归案", "清算",
)

_NEGATION_PREFIXES: tuple[str, ...] = (
    "暂未", "未能", "无法", "尚未", "还没", "绝不",
    "未", "没", "不", "无", "非", "难", "别", "勿", "尚",
)
_CLAUSE_BREAK_RE = re.compile(r"[。！？；，\n]")

_D1_FULFILL_THRESHOLD = 0.72
_MUST_PAY_EXPIRE_GAP = 5
_NEAR_SIGNAL_WINDOW = 120


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _normalize_debt_key(description: str) -> str:
    """Normalize debt description for duplicate detection.

    Strips leading ``[debt]`` prefix, whitespace, and punctuation,
    and returns the first 48 normalized characters.
    """
    cleaned = _DEBT_PREFIX_RE.sub("", str(description or ""))
    cleaned = _NON_WORD_RE.sub("", cleaned).lower()
    return cleaned[:48]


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


def _extract_zh_segments(description: str) -> list[str]:
    """Extract clean Chinese content segments after stripping stop words/particles."""
    text = _DEBT_PREFIX_RE.sub("", str(description or ""))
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


def _extract_content_tokens(description: str) -> list[str]:
    """Extract meaningful 2–4 char Chinese content tokens from a debt description."""
    stop_set = set(_STOP_WORDS)
    tokens: list[str] = []
    seen: set[str] = set()

    for seg in _extract_zh_segments(description):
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


def _find_all_positions(text: str, needle: str) -> list[int]:
    """Return all start indices of *needle* inside *text*."""
    positions: list[int] = []
    if not text or not needle:
        return positions
    start = 0
    while True:
        pos = text.find(needle, start)
        if pos == -1:
            break
        positions.append(pos)
        start = pos + 1
    return positions


def _find_unnegated_signal_in_range(text: str, start: int, end: int) -> str:
    """Find the first un-negated resolution signal inside ``text[start:end]``."""
    if not text or start >= end:
        return ""
    for sig in _RESOLUTION_SIGNALS:
        search_from = start
        while search_from < end:
            sig_pos = text.find(sig, search_from, end)
            if sig_pos == -1:
                break
            if not _is_negated(text, sig_pos):
                return sig
            search_from = sig_pos + 1
    return ""


def _match_debt_in_text(
    description: str,
    haystack: str,
    chapter_summary: str = "",
) -> tuple[bool, list[str], str]:
    """Determine if a debt description is lexically resolved in *haystack*.

    Uses greedy non-overlapping 2-char matching within cleaned Chinese segments
    so a single 3-char word (e.g. ``黑衣人``) cannot double-count as two
    overlapping bigrams. Requires either:
    - an un-negated resolution signal within ``±_NEAR_SIGNAL_WINDOW`` chars of
      any occurrence of a matched content token in *haystack*, OR
    - both matched token(s) and an un-negated resolution signal inside
      *chapter_summary*.

    Returns:
        ``(matched, matched_tokens, matched_signal)``
    """
    if not haystack or not description:
        return False, [], ""

    stop_set = set(_STOP_WORDS)
    segments = _extract_zh_segments(description)
    if not segments:
        return False, [], ""

    # Count total non-overlapping content slots (approx 2-char units)
    total_slots = 0
    matched_tokens: list[str] = []
    matched_spans: list[tuple[int, int]] = []
    seen_matched: set[str] = set()
    seen_spans: set[tuple[int, int]] = set()

    for seg in segments:
        seg_len = len(seg)
        if seg_len < 2:
            continue
        total_slots += max(1, (seg_len + 1) // 2) if seg_len >= 4 else 1

        # Greedy non-overlapping scan across the segment
        i = 0
        while i <= seg_len - 2:
            matched_here = False
            # Try 4, 3, 2 char spans preferring longer exact matches first
            for span in (4, 3, 2):
                if i + span > seg_len:
                    continue
                cand = seg[i : i + span]
                if cand in stop_set:
                    continue
                positions = _find_all_positions(haystack, cand)
                if positions:
                    if span == 4:
                        # A 4-char match represents two 2-char content concepts
                        left, right = cand[:2], cand[2:]
                        for part in (left, right):
                            if part not in stop_set and part not in seen_matched:
                                seen_matched.add(part)
                                matched_tokens.append(part)
                    else:
                        if cand not in seen_matched:
                            seen_matched.add(cand)
                            matched_tokens.append(cand)
                    for pos in positions:
                        span_key = (pos, span)
                        if span_key not in seen_spans:
                            seen_spans.add(span_key)
                            matched_spans.append(span_key)
                    i += span
                    matched_here = True
                    break
            if not matched_here:
                i += 1

    if not matched_tokens:
        return False, [], ""

    # Check token threshold:
    # - >= 2 distinct content tokens, OR
    # - >= 45% token overlap when description is short (total_slots <= 2)
    overlap_ratio = len(matched_tokens) / max(1, total_slots)
    is_short_desc = total_slots <= 2
    tokens_sufficient = len(matched_tokens) >= 2 or (
        is_short_desc and overlap_ratio >= 0.45
    )
    if not tokens_sufficient:
        return False, matched_tokens, ""

    # Option 1: BOTH matched token(s) AND an un-negated signal inside chapter_summary
    if chapter_summary and any(tok in chapter_summary for tok in matched_tokens):
        sig = _find_unnegated_signal_in_range(chapter_summary, 0, len(chapter_summary))
        if sig:
            return True, matched_tokens, sig

    # Option 2: Un-negated resolution signal within ±_NEAR_SIGNAL_WINDOW of ANY occurrence
    # of a matched content token (applies to BOTH >=2 tokens and 1-token short descriptions)
    haystack_len = len(haystack)
    for pos, tok_len in matched_spans:
        start = max(0, pos - _NEAR_SIGNAL_WINDOW)
        end = min(haystack_len, pos + tok_len + _NEAR_SIGNAL_WINDOW)
        sig = _find_unnegated_signal_in_range(haystack, start, end)
        if sig:
            return True, matched_tokens, sig

    return False, matched_tokens, ""


def _dedup_open_debts(
    obligation_tracker: Any,
    chapter_number: int,
    open_debts: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Step A: deduplicate open debts by normalized description key.

    Keeps the earliest debt (lowest ``source_chapter``, then earliest timestamp/order)
    and marks exact normalized duplicates as ``abandoned``.

    Returns:
        ``(kept_debts_in_original_order, abandoned_items)``
    """
    if len(open_debts) <= 1:
        return list(open_debts), []

    indexed = list(enumerate(open_debts))
    # Sort chronologically to guarantee the earliest debt is always kept
    chronological = sorted(
        indexed,
        key=lambda pair: (
            int(pair[1].get("source_chapter") or 0),
            str(pair[1].get("created_at") or ""),
            pair[0],
        ),
    )

    seen_keys: dict[str, str] = {}
    duplicate_ids: set[str] = set()
    abandoned_items: list[dict[str, Any]] = []
    dedup_note = "重复叙事债自动去重归档"

    for _orig_idx, debt in chronological:
        debt_id = str(debt.get("debt_id") or "")
        desc = str(debt.get("description") or "")
        key = _normalize_debt_key(desc)
        if not key:
            continue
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
    haystack = f"{chapter_summary or ''}\n{chapter_text or ''}".strip()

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

        if haystack:
            matched, matched_tokens, sig = _match_debt_in_text(
                desc, haystack, chapter_summary=chapter_summary or ""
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
