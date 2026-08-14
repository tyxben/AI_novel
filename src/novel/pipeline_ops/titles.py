"""章节标题清洗与提取启发式（原 ``src.novel.pipeline`` 模块级纯函数）。"""

from __future__ import annotations


def _sanitize_title(title: str, ch_num: int) -> str:
    """Sanitize a chapter title, rejecting garbage and prompt fragments.

    Applied to both extracted and outline-provided titles so that no
    garbage leaks into saved chapter metadata.
    """
    # Check the raw input (pre-strip) for dialogue openers so we don't
    # accidentally sanitize a stripped dialogue fragment into a "title".
    # Uses the module-level _DIALOGUE_OPENERS (left quotes only).
    _raw = title if isinstance(title, str) else ""
    _raw_stripped = _raw.strip()
    if _raw_stripped and _raw_stripped[0] in _DIALOGUE_OPENERS:
        return f"第{ch_num}章"

    # Strip raw escape sequences that sometimes appear in LLM output
    title = title.replace("\\n", "").replace("\\t", "").replace("\\r", "")
    # Also strip actual whitespace / newlines
    title = title.strip().strip("\n\r\t ")

    # Strip leading/trailing quotation marks (Chinese & ASCII)
    _QUOTE_CHARS = '"\'“”‘’「」『』【】'
    title = title.strip(_QUOTE_CHARS)
    title = title.strip()

    # Reject titles that look like prompt instructions or meta-text
    _BAD_PATTERNS = [
        "字数", "场景", "目标", "要求", "注意", "提示", "格式",
        "左右", "以上", "以下", "不超过", "大约",
    ]
    if any(p in title for p in _BAD_PATTERNS):
        return f"第{ch_num}章"

    # Reject if still contains control-ish characters
    if "\n" in title or "\t" in title or "\r" in title:
        return f"第{ch_num}章"

    # Reject overly long titles (likely a full sentence leaked through).
    # Relaxed from 15 to 25 chars: legitimate Chinese chapter titles can run
    # up to 15-20 chars (e.g. "林辰首战定州之——群山开疆始"). Anything beyond
    # 25 chars is almost certainly a full sentence leak.
    if len(title) > 25:
        return f"第{ch_num}章"

    # Reject titles that are just punctuation
    import re as _re_san
    if _re_san.fullmatch(r"[\s\W_]+", title):
        return f"第{ch_num}章"

    # Reject too short or empty
    if not title or len(title) < 2:
        return f"第{ch_num}章"

    return title


# Only LEFT-quote openers count as "start of a dialogue line".  U+201D (right
# double quote) and U+300D/U+300F (right corner brackets) at the start of a
# paragraph usually mean a closing quote got orphaned by a line break —
# typically a dialogue attribution fragment, not a new dialogue line.
_DIALOGUE_OPENERS = ('"', "“", "「", "『")


def _is_dialogue_line(line: str) -> bool:
    """Return True if the line looks like pure dialogue (starts with a quote)."""
    s = line.strip()
    if not s:
        return False
    if s[0] in _DIALOGUE_OPENERS:
        return True
    return False


def _is_onomatopoeia(line: str) -> bool:
    """Return True if the line is a short sound effect / exclamation.

    e.g. "轰！", "咔嚓——", "砰！" — single/double Chinese char followed by
    onomatopoeia-style punctuation, no narrative content.

    NB: ``。`` (Chinese full stop) and ``…`` (ellipsis) are NOT sound-effect
    punctuation — every narrative sentence ends in ``。``.  Including them
    in the trigger set would misclassify short narrative lines like
    "启程。" or "林辰死了。" as onomatopoeia.  Only ``！`` / ``!`` / ``——``
    qualify.
    """
    import re as _re_o

    s = line.strip().strip("——!！？?。.…　 ")
    if not s:
        return False
    # 1-3 Chinese chars only, plus trailing punctuation in the original
    if len(s) <= 3 and _re_o.fullmatch(r"[一-龥]+", s):
        # And the original line had trailing exclamation / dash punctuation
        orig = line.strip()
        if any(p in orig for p in ("！", "!", "——")):
            return True
    return False


def _extract_title_from_text(
    chapter_text: str, ch_num: int, ch_outline: dict | None = None
) -> str:
    """Extract a short, meaningful title from chapter text.

    Uses heuristics: finds the most "interesting" short phrase from the
    first few paragraphs — a character action, a location reveal, or a
    key event.

    Skips:
    - markdown headers (lines starting with ``#``)
    - chapter-number headers (``第N章 ...``)
    - pure dialogue lines (start with ``"``, ``"``, ``「``, ``『``)
    - short onomatopoeia / sound-effect lines (e.g. ``轰！``)

    Fallback chain:
    1. Narrative phrase from first ~5 lines (4-15 chars).
    2. Phrase derived from ``ch_outline["goal"]`` or ``key_events[0]``.
    3. Placeholder ``第N章`` as absolute last resort.
    """
    import re

    if not chapter_text or not chapter_text.strip():
        return _title_from_outline(ch_outline, ch_num)

    lines = [ln.strip() for ln in chapter_text.split("\n") if ln.strip()]
    if not lines:
        return _title_from_outline(ch_outline, ch_num)

    # Pass 1: pick a narrative phrase from first 5 non-skipped lines.
    narrative_lines: list[str] = []
    for line in lines[:8]:
        if line.startswith("#"):
            continue
        if re.match(r"^第\d+章", line):
            continue
        if _is_dialogue_line(line):
            continue
        if _is_onomatopoeia(line):
            continue
        if len(line) < 2:
            continue
        narrative_lines.append(line)
        if len(narrative_lines) >= 5:
            break

    for line in narrative_lines:
        # Split into sentences
        sentences = re.split(r"[。！？]", line)
        for sent in sentences:
            sent = sent.strip().strip("\"'“”「」『』")
            # Good narrative title candidate: 4-15 chars
            if 4 <= len(sent) <= 15:
                candidate = _sanitize_title(sent, ch_num)
                if candidate != f"第{ch_num}章":
                    return candidate

    # Pass 2: narrative line truncated at natural boundary.
    for line in narrative_lines:
        if len(line) > 10:
            for sep in ("，", "。", "！", "？", "、"):
                idx = line.find(sep)
                if 3 <= idx <= 15:
                    candidate = _sanitize_title(line[:idx], ch_num)
                    if candidate != f"第{ch_num}章":
                        return candidate
            candidate = _sanitize_title(line[:12], ch_num)
            if candidate != f"第{ch_num}章":
                return candidate
        if len(line) >= 4:
            candidate = _sanitize_title(line, ch_num)
            if candidate != f"第{ch_num}章":
                return candidate

    # Pass 3: outline-derived fallback.
    return _title_from_outline(ch_outline, ch_num)


def _title_from_outline(ch_outline: dict | None, ch_num: int) -> str:
    """Derive a short title from a chapter outline's goal or first key event.

    Used as the final non-placeholder fallback before returning ``第N章``.
    """
    import re as _re_o

    if not isinstance(ch_outline, dict):
        return f"第{ch_num}章"

    # Try goal first
    goal = (ch_outline.get("goal") or "").strip()
    if goal:
        # Cut to first natural phrase
        phrase = _re_o.split(r"[，,。.！!？?；;、]", goal)[0].strip()
        if 2 <= len(phrase) <= 12:
            candidate = _sanitize_title(phrase, ch_num)
            if candidate != f"第{ch_num}章":
                return candidate
        # Or take first 8 chars of goal
        candidate = _sanitize_title(goal[:8], ch_num)
        if candidate != f"第{ch_num}章":
            return candidate

    # Try key_events[0]
    key_events = ch_outline.get("key_events") or []
    if isinstance(key_events, list) and key_events:
        first = str(key_events[0] or "").strip()
        if first:
            phrase = _re_o.split(r"[，,。.！!？?；;、]", first)[0].strip()
            if 2 <= len(phrase) <= 12:
                candidate = _sanitize_title(phrase, ch_num)
                if candidate != f"第{ch_num}章":
                    return candidate
            candidate = _sanitize_title(first[:8], ch_num)
            if candidate != f"第{ch_num}章":
                return candidate

    return f"第{ch_num}章"
