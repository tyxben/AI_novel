"""Few-shot Style Cloner service (v5.0).

Extracts a zero-cost quantitative style fingerprint from a user-supplied prose
sample, selects representative exemplar paragraphs, synthesizes a schema-valid
``StyleBible`` via an LLM-hybrid (online LLM + offline deterministic rule)
pipeline, and persists/resets it atomically in ``novel.json``.
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.llm.llm_client import create_llm_client
from src.novel.models.narrative_control import StyleBible
from src.novel.services.style_bible_generator import (
    compute_avg_sentence_length,
    compute_dialogue_ratio,
    compute_sensory_density,
)
from src.novel.storage.file_manager import FileManager
from src.novel.utils.json_extract import extract_json_obj
from src.utils.api_keys import get_api_key

log = logging.getLogger("novel.services.style_cloner")

_ORIG_CREATE_LLM_CLIENT = create_llm_client

MIN_SAMPLE_CHARS = 80
MAX_SAMPLE_CHARS = 15000

OFFLINE_RULE_NOTICE = (
    "当前未配置大模型 API Key，已基于样章量化风格指纹与本地规则生成 StyleBible；"
    "在设置页配置 API Key 后可解锁深度 AI 文风解构。"
)

_KNOWN_LLM_KEY_ENVS: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "SILICONFLOW_API_KEY",
    "OPENAI_API_KEY",
    "MOONSHOT_API_KEY",
    "KIMI_CODING_API_KEY",
    "MINIMAX_API_KEY",
    "ZHIPU_API_KEY",
)

# ---------------------------------------------------------------------------
# Curated Chinese preset samples (1-click try in UI)
# ---------------------------------------------------------------------------

SAMPLE_PRESETS: list[dict[str, str]] = [
    {
        "id": "noir_detective",
        "label": "冷峻硬汉悬疑",
        "genre_hint": "悬疑推理",
        "description": "第一人称贴身视角，短促凌厉与长短错落交替，雨夜质感与克制对白。",
        "sample_text": (
            "雨点敲在挡风玻璃上，像一把撒出去的碎铁钉。我把熄火的桑塔纳停在码头货仓外头，"
            "仪表盘的绿光映在手背上，凉得发青。卷烟抽到滤嘴，苦焦味顺着喉咙往下沉。\n\n"
            "仓库侧门虚掩着一条缝，潮湿的铁锈味混着鱼腥气钻进鼻腔。我推门进去，鞋底踩在积水上，"
            "发出闷沉的扑哧声。走廊尽头那盏白炽灯一明一暗，灯丝嗡嗡直响，照出一排锈迹斑斑的冷库铁门。\n\n"
            "“你迟到了七分钟。”老周靠在三号门边，手里转着一枚铜钥匙，声音沙哑得像砂纸磨过木头。\n\n"
            "“路上堵车。”我把档案袋递过去，“账本复印件齐了，缺的那一页在港务局副科长手里。”\n\n"
            "老周停下手里的动作，浑浊的眼睛在昏黄灯光里定住半秒，忽然低笑了一声。"
            "“那你最好祈祷，今晚这雨别下到天亮。”"
        ),
    },
    {
        "id": "classical_wuxia",
        "label": "新派意境武侠",
        "genre_hint": "武侠仙侠",
        "description": "第三人称有限视角，剑气风声入画，句式跌宕有锋芒，台词精炼藏机锋。",
        "sample_text": (
            "暮秋的风穿过残破的驿道酒旗，卷起半地枯叶。沈孤舟勒住枣红马，翻身落鞍时，靴尖几乎没有惊动尘土。"
            "客栈大堂里油灯昏暗，几张榆木方桌泛着经年的油光，空气里浮着劣质烧酒的辛辣与炖肉的咸香。\n\n"
            "角落里坐着个青衣剑客，面前只摆一碟盐水花生、一壶温过的老酒。他的手很稳，稳得连端杯时酒面都不起半点涟漪。"
            "窗外忽然劈下一道冷电，白光掠过他按在剑柄上的五指，指节苍白而修长。\n\n"
            "“阁下跟了我三百里。”沈孤舟在柜台前坐下，叩了叩桌面，“一壶竹叶青，烫热些。”\n\n"
            "青衣人头也不抬，慢条斯理剥开一粒花生。“我只跟活人，死人走不了三百里。”\n\n"
            "话音未落，檐下铁马骤然乱响。一股刺骨寒意贴着地面掠过，堂中烛火猛地矮了半寸。"
            "沈孤舟却笑了，端起滚烫的酒碗抿了一口，暖意顺着咽喉烧进胸口。“那就看看，今晚谁留在这间客栈里。”"
        ),
    },
    {
        "id": "literary_city",
        "label": "细腻烟火世情",
        "genre_hint": "都市现实",
        "description": "第三人称舒展绵长叙事，视听嗅味触细腻交织，人情世态与自然活人对话。",
        "sample_text": (
            "梅雨季刚过，老弄堂青石板缝里还渗着潮气，太阳一晒，便蒸出一股淡淡的青苔与旧砖味。"
            "林阿婆坐在煤炉边慢悠悠地扇着蒲扇，砂锅盖子被热气顶得咔哒咔哒轻跳，葱油和老鸭汤的香气顺着纱窗飘了半条巷子。"
            "院墙外头，修车铺的收音机正咿咿呀呀唱着评弹，夹杂着自行车铃清脆的叮当声，把午后拉得又长又软。\n\n"
            "许知遥提着两袋刚买的鲜菱角拐进院门，汗珠顺着鬓角滑进衣领，黏腻发痒。"
            "她把塑料袋往石桌上一放，顺手扯了张旧报纸给自己扇风，长长舒了口气。\n\n"
            "“回来了？瞧你晒得脸颊通红，冰箱里冰着绿豆汤，自己舀一碗解解暑。”林阿婆头也没回，只把火苗调小了些，"
            "“对了，刚才东头老陈家媳妇来过一趟，问你下个月铺子还续不续租，话里话外都在探口风呢。”\n\n"
            "许知遥端着冰凉的搪瓷碗抿了一大口，清甜的豆香凉透了舌尖。她望向屋檐下晾着的一排洗得发白的棉布衫，"
            "沉默片刻才笑道：“不急，等账目全盘清了再给她准话，咱们手里捏着主意，才不怕人拿捏。”"
        ),
    },
]

# ---------------------------------------------------------------------------
# Pure text-analysis patterns & lexicons
# ---------------------------------------------------------------------------

_DIALOGUE_RE = re.compile(
    r'["\u201c][^"\u201d]*["\u201d]|[\u300c][^\u300d]*[\u300d]|[\u300e][^\u300f]*[\u300f]'
)

# Capture sentence body + trailing sentence-end punctuation
_SENTENCE_CHUNK_RE = re.compile(r"([^。！？!?\n]+)([。！？!?]*)")
_WRAP_PUNCT_STRIP = " \t\r\n\"'“”‘’「」『』（）()《》【】—-·…"

# POV detection in non-dialogue narration
_FIRST_PERSON_RE = re.compile(r"(?<![自忘无敌你])我")
_THIRD_PERSON_RE = re.compile(r"[他她]")

# AI negative-parallelism & stiff negation clichés
_AI_TIC_NOT_BUT_RE = re.compile(
    r"(?:并不是|不是|并非|不再是)[^，。！？；\n]{1,24}[，、；](?:而是|恰恰是|反倒是|反而是|却是|更像|更像是)"
)
_AI_TIC_NO_ONLY_RE = re.compile(
    r"(?:不再有|没有|没了|并无|毫无|未见|不见)[^，。！？；\n]{1,20}[，、；](?:只有|只剩|唯有|尽是|全是)"
)
_AI_TIC_STIFF_NEG_RE = re.compile(r"并未|未曾|不曾")

# 4-channel sensory lexicons (matched longest-first to avoid double-counting)
_SENSORY_LEXICON: dict[str, tuple[str, ...]] = {
    "视觉": (
        "昏黄", "刺眼", "漆黑", "泛白", "苍白", "幽暗", "斑驳", "耀眼",
        "微光", "月色", "灯火", "烛火", "光芒", "光线", "白光", "绿光",
        "油光", "青石", "通红", "光", "亮", "暗", "闪", "影", "雾",
        "烟", "红", "白", "黑", "青", "灰", "银", "金", "映", "照",
    ),
    "听觉": (
        "窃窃私语", "脚步声", "低语", "嘶哑", "清脆", "沉闷", "寂静", "喧嚣",
        "呼啸", "喘息", "叹息", "咳嗽", "滴答", "沙沙", "哗哗", "嘎吱",
        "咔嚓", "咔哒", "叮当", "轰隆", "乱响", "扑哧", "嗡嗡", "声音",
        "声", "响", "鸣", "吼", "啸", "嗡", "砰", "啪", "铃",
    ),
    "嗅味觉": (
        "铁锈味", "鱼腥气", "焦糊", "苦涩", "甘甜", "清甜", "清香", "辛辣",
        "血腥", "酒气", "茶香", "豆香", "香气", "咸香", "苦焦", "烟草",
        "泥土", "腐朽", "气味", "气息", "臭", "香", "腥", "苦", "甜",
        "酸", "辣", "咸", "涩", "霉", "焦", "味",
    ),
    "触温觉": (
        "冰凉", "滚烫", "黏腻", "刺骨", "温热", "发抖", "哆嗦", "紧绷",
        "颤抖", "濡湿", "灼热", "阴冷", "潮湿", "干燥", "粗糙", "柔软",
        "坚硬", "寒意", "暖意", "热气", "潮气", "发痒", "冷", "热",
        "温", "凉", "烫", "寒", "湿", "潮", "痛", "麻", "刺", "滑",
    ),
}

_SENSORY_PATTERNS: dict[str, re.Pattern[str]] = {
    channel: re.compile(
        "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    )
    for channel, words in _SENSORY_LEXICON.items()
}


# ---------------------------------------------------------------------------
# 1. Pure Quantitative Style Fingerprint (0ms, zero LLM cost)
# ---------------------------------------------------------------------------


def _validate_sample_text(sample_text: Any) -> str:
    """Validate and return stripped sample text (80..15000 chars)."""
    if not isinstance(sample_text, str):
        raise ValueError("样章文本必须为字符串")
    stripped = sample_text.strip()
    length = len(stripped)
    if length < MIN_SAMPLE_CHARS:
        raise ValueError(
            f"样章字数不足（至少需要 {MIN_SAMPLE_CHARS} 字，当前 {length} 字），请粘贴 1-3 段完整正文"
        )
    if length > MAX_SAMPLE_CHARS:
        raise ValueError(
            f"样章字数过多（最多支持 {MAX_SAMPLE_CHARS} 字，当前 {length} 字），请节选代表性段落"
        )
    return stripped


def _extract_sentences_with_punct(text: str) -> list[tuple[str, str]]:
    """Split text into ``(cleaned_sentence_body, ending_punct)`` pairs."""
    pairs: list[tuple[str, str]] = []
    for match in _SENTENCE_CHUNK_RE.finditer(text):
        body = match.group(1).strip(_WRAP_PUNCT_STRIP)
        punct = match.group(2)
        if not body:
            continue
        pairs.append((body, punct))
    return pairs


def _compute_sensory_breakdown(text: str) -> dict[str, dict[str, Any]]:
    """Count 4 sensory channels with percentages summing cleanly to 100.0 (or 0.0)."""
    raw_counts: dict[str, int] = {
        channel: len(pat.findall(text))
        for channel, pat in _SENSORY_PATTERNS.items()
    }
    total = sum(raw_counts.values())

    if total == 0:
        return {
            channel: {"count": 0, "percentage": 0.0}
            for channel in _SENSORY_LEXICON
        }

    # Largest-remainder rounding to 1 decimal place so sum == 100.0 exactly
    channels = list(_SENSORY_LEXICON.keys())
    exact_tenths = {ch: (raw_counts[ch] * 1000.0) / total for ch in channels}
    floored = {ch: int(math.floor(exact_tenths[ch])) for ch in channels}
    remainder = 1000 - sum(floored.values())
    ranked = sorted(
        channels,
        key=lambda ch: (exact_tenths[ch] - floored[ch], raw_counts[ch]),
        reverse=True,
    )
    for ch in ranked[:remainder]:
        floored[ch] += 1

    return {
        ch: {
            "count": raw_counts[ch],
            "percentage": round(floored[ch] / 10.0, 1),
        }
        for ch in channels
    }


def _detect_pov(text: str) -> str:
    """Guess narrative POV from non-dialogue prose cues."""
    narration = _DIALOGUE_RE.sub(" ", text)
    first_hits = len(_FIRST_PERSON_RE.findall(narration))
    third_hits = len(_THIRD_PERSON_RE.findall(narration))

    if first_hits >= 2 and (third_hits == 0 or first_hits >= third_hits * 0.35):
        return "第一人称叙述"
    if first_hits >= 1 and third_hits == 0 and len(narration.strip()) < 300:
        return "第一人称叙述"
    return "第三人称有限视角"


def _classify_rhythm(avg_sentence_length: float, sentence_length_std: float) -> str:
    """Classify prose cadence label from sentence length average & spread.

    Uses both absolute spread and coefficient of variation (std / avg) so that:
    - Punchy short-sentence prose (<= 15 chars avg) classifies as ``短促凌厉``
    - High-contrast short+long alternation classifies as ``长短错落``
    - Consistently long flowing prose classifies as ``舒缓绵长``
    """
    cv = sentence_length_std / max(avg_sentence_length, 1.0)
    if avg_sentence_length <= 15.0 and sentence_length_std < 12.0:
        return "短促凌厉"
    if cv >= 0.55 and sentence_length_std >= 10.0:
        return "长短错落"
    if avg_sentence_length >= 25.0:
        return "舒缓绵长"
    if cv >= 0.40 and sentence_length_std >= 7.0:
        return "长短错落"
    if avg_sentence_length <= 16.5:
        return "短促凌厉"
    if avg_sentence_length >= 22.0:
        return "舒缓绵长"
    return "长短错落"


def _count_ai_tics(text: str) -> int:
    """Count AI negative-parallelism & stiff negation clichés in sample text."""
    return (
        len(_AI_TIC_NOT_BUT_RE.findall(text))
        + len(_AI_TIC_NO_ONLY_RE.findall(text))
        + len(_AI_TIC_STIFF_NEG_RE.findall(text))
    )


def extract_style_fingerprint(sample_text: str) -> dict[str, Any]:
    """Extract a deterministic, zero-cost quantitative literary fingerprint.

    Validates ``sample_text`` (stripped length 80..15000 chars; raises
    ``ValueError`` otherwise) and computes sentence cadence, dialogue ratio,
    sensory density & channel breakdown, POV guess, rhythm label, and AI tic count.
    """
    text = _validate_sample_text(sample_text)

    avg_sl = round(compute_avg_sentence_length(text), 1)
    dialogue_ratio = round(compute_dialogue_ratio(text), 3)
    sensory_density = round(compute_sensory_density(text), 2)

    paragraphs = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
    paragraph_count = len(paragraphs)

    sentence_pairs = _extract_sentences_with_punct(text)
    sentence_count = max(len(sentence_pairs), 1)

    if sentence_pairs:
        lengths = [len(body) for body, _ in sentence_pairs]
        mean_len = sum(lengths) / len(lengths)
        variance = sum((x - mean_len) ** 2 for x in lengths) / len(lengths)
        sentence_length_std = round(math.sqrt(variance), 2)
        exclamation_count = sum(
            1 for _, punct in sentence_pairs if "！" in punct or "!" in punct
        )
        exclamation_ratio = round(exclamation_count / len(sentence_pairs), 3)
    else:
        sentence_length_std = 0.0
        exclamation_ratio = 0.0

    para_sentence_counts = [
        max(len(_extract_sentences_with_punct(p)), 1) for p in paragraphs
    ]
    avg_paragraph_sentences = round(
        sum(para_sentence_counts) / max(len(para_sentence_counts), 1), 2
    )

    pov_guess = _detect_pov(text)
    sensory_breakdown = _compute_sensory_breakdown(text)
    rhythm_label = _classify_rhythm(avg_sl, sentence_length_std)
    ai_tic_count = _count_ai_tics(text)

    return {
        "avg_sentence_length": avg_sl,
        "dialogue_ratio": dialogue_ratio,
        "sensory_density": sensory_density,
        "avg_paragraph_sentences": avg_paragraph_sentences,
        "exclamation_ratio": exclamation_ratio,
        "sentence_length_std": sentence_length_std,
        "pov_guess": pov_guess,
        "sensory_breakdown": sensory_breakdown,
        "rhythm_label": rhythm_label,
        "ai_tic_count": ai_tic_count,
        "char_count": len(text),
        "paragraph_count": paragraph_count,
        "sentence_count": sentence_count,
    }


# ---------------------------------------------------------------------------
# 2. Representative Exemplar Paragraph Extraction
# ---------------------------------------------------------------------------


def _trim_paragraph_cleanly(text: str, max_chars: int = 320) -> str:
    """Trim a long paragraph at a natural Chinese sentence boundary <= max_chars."""
    clean = text.strip()
    if len(clean) <= max_chars:
        return clean

    window = clean[:max_chars]
    # Look for last sentence terminator in the latter half of the window
    best_pos = -1
    for sep in ("。", "！", "？", "!", "?"):
        pos = window.rfind(sep)
        if pos > best_pos:
            best_pos = pos
    if best_pos >= max_chars // 3:
        end_idx = best_pos + 1
        # Keep trailing closing quote if immediately following terminator
        if end_idx < len(clean) and clean[end_idx] in ('"', "”", "」", "』"):
            end_idx += 1
        return clean[:end_idx].strip()

    # Fall back to clause boundary
    for sep in ("；", "，", ","):
        pos = window.rfind(sep)
        if pos >= max_chars // 2:
            return clean[:pos].strip() + "。"

    return window.rstrip("，、；： ") + "……"


def _split_single_paragraph(text: str) -> list[str]:
    """Split a single long paragraph into two well-formed exemplars near midpoint."""
    clean = text.strip()
    if len(clean) < 2:
        return [clean, clean]

    mid = len(clean) // 2

    # Prefer sentence boundaries near the middle
    boundaries = [
        m.end()
        for m in re.finditer(r'[。！？!?]["”」』]?', clean)
        if 15 <= m.end() <= len(clean) - 15
    ]
    if boundaries:
        split_at = min(boundaries, key=lambda pos: abs(pos - mid))
        left = clean[:split_at].strip()
        right = clean[split_at:].strip()
        if left and right:
            return [_trim_paragraph_cleanly(left), _trim_paragraph_cleanly(right)]

    # Fall back to comma/semicolon boundaries
    clause_bounds = [
        m.end()
        for m in re.finditer(r"[；，,;]", clean)
        if 15 <= m.end() <= len(clean) - 15
    ]
    if clause_bounds:
        split_at = min(clause_bounds, key=lambda pos: abs(pos - mid))
        left = clean[:split_at].strip()
        right = clean[split_at:].strip()
        if left and right:
            return [_trim_paragraph_cleanly(left), _trim_paragraph_cleanly(right)]

    # Ultimate midpoint fallback
    return [
        _trim_paragraph_cleanly(clean[:mid].strip()),
        _trim_paragraph_cleanly(clean[mid:].strip()),
    ]


def extract_exemplar_paragraphs(sample_text: str, max_count: int = 3) -> list[str]:
    """Extract 2..5 representative exemplar paragraphs (~80-320 chars each).

    Merges consecutive short lines cleanly when needed and splits single-block
    samples at sentence boundaries so ``len(result) >= 2`` always satisfies
    ``StyleBible`` Pydantic validation.
    """
    text = _validate_sample_text(sample_text)
    target_max = max(2, min(int(max_count), 5))

    raw_paras = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
    if not raw_paras:
        raise ValueError("样章内容为空，无法抽取范例段落")

    # Merge short consecutive lines into cohesive ~80..260 char chunks
    merged: list[str] = []
    buf: list[str] = []
    buf_len = 0

    def _flush_buf() -> None:
        nonlocal buf, buf_len
        if buf:
            merged.append("\n".join(buf))
            buf = []
            buf_len = 0

    for para in raw_paras:
        plen = len(para)
        if plen >= 80:
            if buf:
                if buf_len < 70 and buf_len + plen <= 300:
                    buf.append(para)
                    buf_len += plen
                    _flush_buf()
                else:
                    _flush_buf()
                    merged.append(para)
            else:
                merged.append(para)
        else:
            if buf and buf_len + plen > 240:
                _flush_buf()
            buf.append(para)
            buf_len += plen
            if buf_len >= 120:
                _flush_buf()
    _flush_buf()

    # If merging left a trailing tiny stub and we already have >= 2 chunks, fold it in
    if len(merged) >= 3 and len(merged[-1]) < 60 and len(merged[-2]) + len(merged[-1]) <= 320:
        merged[-2] = merged[-2] + "\n" + merged[-1]
        merged.pop()

    # Guarantee at least 2 exemplars
    if len(merged) == 1:
        merged = _split_single_paragraph(merged[0])

    # Trim overly long paragraphs and rank representativeness while keeping order
    trimmed = [_trim_paragraph_cleanly(p, max_chars=320) for p in merged if p.strip()]
    if len(trimmed) < 2:
        trimmed = _split_single_paragraph(text)

    if len(trimmed) <= target_max:
        return trimmed

    # Score each candidate paragraph for ideal length (~120-260 chars) + richness
    scored: list[tuple[float, int, str]] = []
    for idx, p in enumerate(trimmed):
        plen = len(p)
        length_score = 1.0 - min(abs(plen - 180) / 180.0, 1.0)
        in_sweet_spot = 0.5 if 80 <= plen <= 300 else 0.0
        has_dialogue = 0.15 if _DIALOGUE_RE.search(p) else 0.0
        sensory_hits = sum(len(pat.findall(p)) for pat in _SENSORY_PATTERNS.values())
        sensory_score = min(sensory_hits * 0.08, 0.4)
        total_score = length_score + in_sweet_spot + has_dialogue + sensory_score
        scored.append((total_score, idx, p))

    top_indices = sorted(
        idx for _, idx, _ in sorted(scored, key=lambda x: (-x[0], x[1]))[:target_max]
    )
    return [trimmed[i] for i in top_indices]


# ---------------------------------------------------------------------------
# 3. Quantitative Target Calibration & Rule-Based Synthesis
# ---------------------------------------------------------------------------


def _calibrate_quantitative_targets(metrics: dict[str, Any]) -> dict[str, list[float]]:
    """Derive calibrated ``StyleBible.quantitative_targets`` intervals from metrics."""
    avg_sl = float(metrics.get("avg_sentence_length", 16.0))
    dr = float(metrics.get("dialogue_ratio", 0.25))
    ps = float(metrics.get("avg_paragraph_sentences", 3.0))
    sd = float(metrics.get("sensory_density", 4.0))
    er = float(metrics.get("exclamation_ratio", 0.05))

    sl_lo = round(max(6.0, avg_sl - 4.0), 1)
    sl_hi = round(max(sl_lo + 4.0, avg_sl + 5.0), 1)

    dr_lo = round(max(0.0, min(0.75, dr - 0.10)), 2)
    dr_hi = round(min(0.85 if dr <= 0.73 else 0.95, max(dr_lo + 0.08, dr + 0.12)), 2)

    ps_lo = round(max(1.0, ps - 1.5), 1)
    ps_hi = round(max(ps_lo + 1.5, ps + 2.0), 1)

    sd_lo = round(max(0.5, sd * 0.65), 1)
    sd_hi = round(max(sd_lo + 1.5, sd * 1.45 + 1.0), 1)

    er_lo = round(max(0.0, er - 0.04), 2)
    er_hi = round(min(0.45, max(er_lo + 0.05, er + 0.06)), 2)

    return {
        "avg_sentence_length": [sl_lo, sl_hi],
        "dialogue_ratio": [dr_lo, dr_hi],
        "paragraph_length": [ps_lo, ps_hi],
        "sensory_density": [sd_lo, sd_hi],
        "exclamation_ratio": [er_lo, er_hi],
    }


def _dominant_sensory_channels(sensory_breakdown: dict[str, dict[str, Any]]) -> list[str]:
    """Return top 1-2 sensory channel labels sorted by count descending."""
    ranked = sorted(
        sensory_breakdown.items(),
        key=lambda item: int(item[1].get("count", 0)),
        reverse=True,
    )
    return [ch for ch, info in ranked[:2] if int(info.get("count", 0)) > 0]


def _build_rule_style_profile(
    metrics: dict[str, Any],
    *,
    genre: str = "",
    style_name: str = "",
) -> dict[str, Any]:
    """Synthesize a high-quality Chinese StyleBible profile purely from metrics."""
    avg_sl = float(metrics["avg_sentence_length"])
    dr = float(metrics["dialogue_ratio"])
    sd = float(metrics["sensory_density"])
    ps = float(metrics["avg_paragraph_sentences"])
    er = float(metrics["exclamation_ratio"])
    pov = str(metrics["pov_guess"])
    rhythm = str(metrics["rhythm_label"])
    ai_tics = int(metrics["ai_tic_count"])
    top_senses = _dominant_sensory_channels(metrics["sensory_breakdown"])

    # Voice description (concise <= 300 chars)
    if rhythm == "短促凌厉":
        cadence_desc = "句式短促凌厉、推进果断，善用动作切镜制造压迫感"
    elif rhythm == "舒缓绵长":
        cadence_desc = "笔法舒缓绵长、细节铺陈细腻，讲究氛围浸润与情绪余韵"
    else:
        cadence_desc = "长短句错落有致，兼顾叙事张力与段落呼吸感"

    if dr >= 0.35:
        dialogue_brief = "以高密度对白与潜台词交锋推动情节"
    elif dr <= 0.12:
        dialogue_brief = "叙事沉稳克制，对白点到为止"
    else:
        dialogue_brief = "叙事描写与人物对白均衡呼应"

    if sd >= 12.0 and top_senses:
        sensory_brief = f"感官摹写丰沛，尤擅{'与'.join(top_senses)}细节"
    elif sd >= 5.0 and top_senses:
        sensory_brief = f"注重{'、'.join(top_senses)}等具象环境质感"
    else:
        sensory_brief = "重叙事干练推进，不作冗余辞藻堆砌"

    genre_prefix = f"适配{genre}题材，" if genre.strip() else ""
    voice_description = f"{genre_prefix}{cadence_desc}；{dialogue_brief}，{sensory_brief}。"
    voice_description = voice_description[:280]

    # Narrative POV
    narrative_pov = (
        "第一人称贴身叙述，强化主观观察与临场体感"
        if pov == "第一人称叙述"
        else "第三人称有限视角，贴近核心角色感知与心理距离"
    )

    # Register style
    if rhythm == "短促凌厉":
        register_style = (
            f"冷峻干练的中文书面叙事，单句均长控制在 {avg_sl:.0f} 字左右，"
            "杜绝网络段子腔与冗长心理播报，用具体动作与环境切面承载信息。"
        )
    elif rhythm == "舒缓绵长":
        register_style = (
            f"温润细腻的中文书面长篇语域，善用复句衔接场景与情态（均句长约 {avg_sl:.0f} 字），"
            "保持完整段落呼吸，避免切碎成一行一句的电报体。"
        )
    else:
        register_style = (
            f"自然克制的中文书面叙事，长短句错落交替（均句长约 {avg_sl:.0f} 字，每段约 {ps:.1f} 句），"
            "既杜绝口水话与网络腔，也避免僵硬做作的极简装酷腔。"
        )

    # Dialogue style
    if dr >= 0.35:
        dialogue_style = (
            "对白驱动叙事（对话占比偏高），台词自然带锋芒与潜台词，"
            "穿插简短神态动作锚定说话人，拉开不同角色的口吻差异。"
        )
    elif dr <= 0.12:
        dialogue_style = (
            "惜字如金、点到为止的克制对白，重要信息优先通过行动与细节显露，"
            "开口即有分量，避免无意义寒暄与反复解释。"
        )
    else:
        dialogue_style = (
            "对白与动作描写自然交织，台词贴合角色身份脾气，允许适度停顿与弦外之音，"
            "避免全员千篇一律的书面宣讲或三五字硬装金句。"
        )

    # Anti-patterns
    anti_patterns: list[str] = [
        "严禁高频使用「不是A，而是B」「没有A，只有B」「并未/未曾」等机械 AI 否定排比腔",
        "禁止直白情绪播报（如「他心里十分愤怒/震惊」），改为具体生理反应、动作与环境映照",
    ]
    if er < 0.05:
        anti_patterns.append("严控感叹号频率，避免廉价的情绪咆哮与夸张惊叹体")
    if rhythm == "舒缓绵长":
        anti_patterns.append("禁止将细腻叙事切碎成一行一句的碎片化电报体")
    elif rhythm == "短促凌厉":
        anti_patterns.append("避免冗长拖沓的背景说教与大段静态心理独白")
    if dr <= 0.15:
        anti_patterns.append("避免灌水式日常闲聊对话稀释叙事密度")
    else:
        anti_patterns.append("禁止全员使用同一套冷硬金句口吻说话，须保持人物语感区分")

    # Imitation notes
    sense_note = (
        f"高频感官通道为「{' / '.join(top_senses)}」（密度 {sd:.1f}/千字）"
        if top_senses
        else f"感官描写克制（密度 {sd:.1f}/千字），偏重事件与节奏推进"
    )
    tic_note = (
        f"；注意：样章本身检出 {ai_tics} 处 AI 否定排比/生硬否定词，实际写作时应主动规避"
        if ai_tics > 0
        else "；样章语流干净，未检出明显 AI 套话"
    )
    imitation_notes = (
        f"核心节奏为「{rhythm}」（平均句长 {avg_sl:.1f} 字，标准差 {metrics['sentence_length_std']:.1f}，"
        f"段落均 {ps:.1f} 句）；对白占比约 {dr * 100:.0f}%，采用{pov}；{sense_note}{tic_note}。"
    )

    return {
        "voice_description": voice_description,
        "narrative_pov": narrative_pov,
        "register_style": register_style,
        "dialogue_style": dialogue_style,
        "anti_patterns": anti_patterns[:5],
        "imitation_notes": imitation_notes,
    }


# ---------------------------------------------------------------------------
# 4. LLM Resolution & Hybrid Sample Style Analysis
# ---------------------------------------------------------------------------


def _load_llm_config() -> dict[str, Any]:
    """Load LLM section from config.yaml / config.local.yaml if present."""
    try:
        from src.config_manager import load_config

        cfg = load_config()
        llm_cfg = cfg.get("llm")
        if isinstance(llm_cfg, dict):
            return dict(llm_cfg)
    except Exception as exc:
        log.debug("style_cloner: failed to load config.yaml: %s", exc)
    return {}


def _format_llm_error_reason(exc: Exception) -> str:
    msg = re.sub(r"\s+", " ", str(exc or "").strip())
    if not msg:
        msg = exc.__class__.__name__
    return msg[:160]


def _resolve_llm_client_with_error(
    llm_client: Any | None = None,
) -> tuple[Any | None, str | None]:
    """Resolve an LLM client honoring config + thread-local X-Api-Keys."""
    if llm_client is not None:
        return llm_client, None

    llm_cfg = _load_llm_config()
    has_any_key = bool(llm_cfg.get("api_key")) or any(
        get_api_key(k) for k in _KNOWN_LLM_KEY_ENVS
    )
    provider = llm_cfg.get("provider", "auto")

    # Avoid unnecessary localhost Ollama probe when completely offline
    if (
        create_llm_client is _ORIG_CREATE_LLM_CLIENT
        and not has_any_key
        and provider != "ollama"
    ):
        return None, None

    call_cfg = dict(llm_cfg)
    call_cfg["allow_fallback"] = bool(has_any_key)

    try:
        return create_llm_client(call_cfg), None
    except Exception as exc:
        log.debug("style_cloner: LLM client unavailable (%s), using offline rule", exc)
        if has_any_key or provider == "ollama":
            return None, _format_llm_error_reason(exc)
        return None, None


_CLONE_SYSTEM_PROMPT = """\
你是资深中文文学编辑与文风分析师，擅长从样章中逆向提炼可落地的风格圣经（StyleBible）。

任务：结合用户提供的样章原文与已精确计算的量化指标，提炼该样章的核心叙事声音与仿写指南。
只输出合法 JSON 对象，禁止输出任何 Markdown 之外的说明文字。JSON 字段如下：
{
  "voice_description": "40-120字的核心叙事质感与节奏总结（不超过280字）",
  "narrative_pov": "精确的叙述视角与心理距离描述，如'第一人称冷峻贴身叙述'或'第三人称有限视角'",
  "register_style": "书面语域、句式呼吸与措辞底线要求",
  "dialogue_style": "对白风格、潜台词与人物口吻规范",
  "anti_patterns": ["应避免的写法1", "应避免的写法2", "应避免的写法3"],
  "imitation_notes": "给写手的实操仿写要点总结（80-200字）"
}
"""


def _build_clone_messages(
    sample_text: str,
    metrics: dict[str, Any],
    *,
    genre: str = "",
    style_name: str = "",
) -> list[dict[str, str]]:
    excerpt = sample_text[:3600]
    if len(sample_text) > 3600:
        excerpt += "\n……（后文省略）"

    meta_lines = []
    if genre:
        meta_lines.append(f"- 作品题材：{genre}")
    if style_name:
        meta_lines.append(f"- 原始预设：{style_name}")
    meta_block = ("\n## 项目信息\n" + "\n".join(meta_lines)) if meta_lines else ""

    metrics_json = json.dumps(metrics, ensure_ascii=False, indent=2)
    user_prompt = (
        f"{meta_block}\n\n"
        f"## 量化风格指纹（已由程序精确计算）\n```json\n{metrics_json}\n```\n\n"
        f"## 待仿写样章\n{excerpt}\n\n"
        "请深度解构该样章的语感、句式节奏、感官运用与对白特点，严格按指定 JSON 格式返回："
    ).strip()

    return [
        {"role": "system", "content": _CLONE_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]


def analyze_sample_style(
    sample_text: str,
    *,
    genre: str = "",
    style_name: str = "",
    llm_client: Any | None = None,
) -> dict[str, Any]:
    """Analyze a prose sample into a quantitative fingerprint + validated StyleBible.

    Uses an LLM when available (config / thread-local ``X-Api-Keys`` / injected
    ``llm_client``) and falls back cleanly to deterministic Chinese rule synthesis
    when offline or on LLM failure.
    """
    clean_text = _validate_sample_text(sample_text)
    metrics = extract_style_fingerprint(clean_text)
    exemplars = extract_exemplar_paragraphs(clean_text, max_count=3)
    quantitative_targets = _calibrate_quantitative_targets(metrics)
    rule_profile = _build_rule_style_profile(
        metrics, genre=genre, style_name=style_name
    )

    client, init_error = _resolve_llm_client_with_error(llm_client)
    llm_data: dict[str, Any] | None = None
    llm_error: str | None = init_error

    if client is not None:
        messages = _build_clone_messages(
            clean_text, metrics, genre=genre, style_name=style_name
        )
        try:
            resp = client.chat(
                messages,
                temperature=0.45,
                json_mode=True,
                max_tokens=1200,
            )
            content = resp.content if hasattr(resp, "content") else str(resp)
            parsed = extract_json_obj(content)
            if isinstance(parsed, dict) and parsed:
                llm_data = parsed
            else:
                llm_error = "模型未返回有效 JSON 对象"
        except Exception as exc:
            llm_error = _format_llm_error_reason(exc)
            log.warning(
                "analyze_sample_style: LLM analysis failed, falling back to offline rule: %s",
                exc,
            )

    if llm_data is not None:
        raw_voice = str(llm_data.get("voice_description") or "").strip()
        if len(raw_voice) < 5:
            raw_voice = rule_profile["voice_description"]
        elif len(raw_voice) > 300:
            raw_voice = raw_voice[:297].rstrip() + "…"

        raw_pov = str(llm_data.get("narrative_pov") or "").strip() or rule_profile["narrative_pov"]
        raw_register = str(llm_data.get("register_style") or "").strip() or rule_profile["register_style"]
        raw_dialogue = str(llm_data.get("dialogue_style") or "").strip() or rule_profile["dialogue_style"]

        raw_anti = llm_data.get("anti_patterns")
        if isinstance(raw_anti, list):
            anti_patterns = [str(item).strip() for item in raw_anti if str(item).strip()][:8]
        elif isinstance(raw_anti, str) and raw_anti.strip():
            anti_patterns = [s.strip() for s in raw_anti.splitlines() if s.strip()][:8]
        else:
            anti_patterns = []
        if not anti_patterns:
            anti_patterns = list(rule_profile["anti_patterns"])

        imitation_notes = (
            str(llm_data.get("imitation_notes") or "").strip()
            or rule_profile["imitation_notes"]
        )
        generation_mode = "llm"
        notice = ""
    else:
        raw_voice = rule_profile["voice_description"]
        raw_pov = rule_profile["narrative_pov"]
        raw_register = rule_profile["register_style"]
        raw_dialogue = rule_profile["dialogue_style"]
        anti_patterns = list(rule_profile["anti_patterns"])
        imitation_notes = rule_profile["imitation_notes"]
        if llm_error:
            generation_mode = "offline_fallback"
            notice = f"大模型风格解构失败（{llm_error}），已降级本地量化规则引擎生成 StyleBible。"
        else:
            generation_mode = "offline_rule"
            notice = OFFLINE_RULE_NOTICE

    bible = StyleBible.model_validate(
        {
            "quantitative_targets": quantitative_targets,
            "voice_description": raw_voice,
            "narrative_pov": raw_pov,
            "register_style": raw_register,
            "dialogue_style": raw_dialogue,
            "exemplar_paragraphs": exemplars,
            "anti_patterns": anti_patterns,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    return {
        "metrics": metrics,
        "proposed_style_bible": bible.model_dump(),
        "imitation_notes": imitation_notes,
        "generation_mode": generation_mode,
        "notice": notice,
    }


# ---------------------------------------------------------------------------
# 5. Atomic Persistence in novel.json
# ---------------------------------------------------------------------------


def _ensure_novel_file(workspace: str, novel_id: str) -> Path:
    fm = FileManager(workspace)
    novel_dir = fm._novel_dir(novel_id, create=False)
    novel_json = novel_dir / "novel.json"
    if not novel_json.is_file():
        raise FileNotFoundError(f"Novel not found: {novel_id}")
    return novel_json


def get_project_style_bible(workspace: str, novel_id: str) -> dict[str, Any]:
    """Read current StyleBible & clone metadata for a novel project."""
    _ensure_novel_file(workspace, novel_id)
    fm = FileManager(workspace)
    data = fm.load_novel(novel_id)
    if data is None:
        raise FileNotFoundError(f"Novel not found: {novel_id}")

    return {
        "novel_id": novel_id,
        "genre": str(data.get("genre") or ""),
        "style_name": str(data.get("style_name") or ""),
        "style_bible": data.get("style_bible"),
        "style_clone_meta": data.get("style_clone_meta"),
        "presets": SAMPLE_PRESETS,
    }


def save_project_style_bible(
    workspace: str,
    novel_id: str,
    style_bible: StyleBible | dict[str, Any],
    *,
    cloned_from_sample: bool = True,
    imitation_notes: str = "",
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and atomically persist ``style_bible`` + ``style_clone_meta``."""
    _ensure_novel_file(workspace, novel_id)

    payload = (
        style_bible.model_dump()
        if isinstance(style_bible, StyleBible)
        else dict(style_bible)
    )
    now_iso = datetime.now(timezone.utc).isoformat()
    if not payload.get("generated_at"):
        payload["generated_at"] = now_iso

    validated = StyleBible.model_validate(payload)
    dumped = validated.model_dump()

    meta: dict[str, Any] = {
        "cloned_from_sample": bool(cloned_from_sample),
        "updated_at": now_iso,
        "imitation_notes": str(imitation_notes or "").strip(),
        "metrics": dict(metrics) if isinstance(metrics, dict) else None,
    }

    def _mutate(data: dict[str, Any]) -> None:
        data["style_bible"] = dumped
        data["style_clone_meta"] = meta

    fm = FileManager(workspace)
    fm.update_novel_atomic(novel_id, _mutate)

    return {
        "style_bible": dumped,
        "style_clone_meta": meta,
    }


def reset_project_style_bible(workspace: str, novel_id: str) -> dict[str, Any]:
    """Atomically reset ``style_bible`` and ``style_clone_meta`` back to default."""
    _ensure_novel_file(workspace, novel_id)

    def _mutate(data: dict[str, Any]) -> None:
        data["style_bible"] = None
        data.pop("style_clone_meta", None)

    fm = FileManager(workspace)
    fm.update_novel_atomic(novel_id, _mutate)

    return {
        "style_bible": None,
        "style_clone_meta": None,
    }


__all__ = [
    "MAX_SAMPLE_CHARS",
    "MIN_SAMPLE_CHARS",
    "OFFLINE_RULE_NOTICE",
    "SAMPLE_PRESETS",
    "analyze_sample_style",
    "extract_exemplar_paragraphs",
    "extract_style_fingerprint",
    "get_project_style_bible",
    "reset_project_style_bible",
    "save_project_style_bible",
]
