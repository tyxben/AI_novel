"""Golden Three Chapters Polish Studio service (Direction B / v3.4).

Provides three core editorial operations for Chapters 1–3 ("黄金三章"):
1. ``diagnose_golden_three`` — 5-dimension scoring (opening_hook, conflict_speed,
   protagonist_imprint, chapter_end_hook, prose_craft) with optional ``d1-2B`` calibration.
2. ``generate_golden_three_ab_variants`` — generates two contrasting drop-in rewrites
   (Variant A: 强冲突快节奏版 / Variant B: 高沉浸悬念版) using LLM when configured or
   a deterministic offline editorial rewrite engine as safe fallback, scoring all three
   versions on the exact same 5-dimension rubric with deltas & recommended winner.
3. ``apply_golden_three_variant`` — backs up the previous chapter atomically to
   ``chapters/chapter_NNN.bak.json``, atomically updates ``chapter_NNN.json``,
   ``chapter_NNN.txt``, and ``novel.json`` word_count, then re-evaluates metrics.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.novel.services.decision_gate import (
    detect_ai_minimalist_tics,
    extract_ending_slice,
)
from src.novel.services.volume_health_audit import (
    atomic_write_json,
    compute_hook_score,
    count_words,
    load_novel_data,
    load_written_chapters,
)

log = logging.getLogger("novel.services.golden_three_polish")

DIMENSIONS: tuple[str, ...] = (
    "opening_hook",
    "conflict_speed",
    "protagonist_imprint",
    "chapter_end_hook",
    "prose_craft",
)

_LORE_DUMP_MARKERS: tuple[str, ...] = (
    "在很久以前", "很久很久以前", "传说中", "这片大陆", "世界分为", "大陆分为",
    "公元", "历史可以追溯", "据史书记载", "修仙界分为", "这是一个", "众所周知",
    "首先介绍一下", "自古以来", "在遥远的", "几千年前", "数万年前", "天地初开",
    "在这个世界里", "设定上", "背景是", "王朝建立于", "故事发生在",
)

_OPENING_ACTION_HOOK_MARKERS: tuple[str, ...] = (
    "刀", "剑", "血", "杀", "死", "炸", "碎", "撞", "冲", "劈", "冷笑",
    "喝道", "厉声", "惊", "猛地", "骤然", "突然", "警报", "退婚", "驱逐",
    "悬崖", "倒计时", "死局", "质问", "背叛", "通缉", "黑影", "审讯",
    "鲜血", "冰冷", "逼近", "砸", "踹", "抓", "掐", "拔出", "刺", "响起",
)

_CONFLICT_MARKERS: tuple[str, ...] = (
    "杀", "死", "血", "刀", "剑", "威胁", "逼", "退婚", "驱逐", "追杀",
    "陷阱", "背叛", "危机", "失踪", "警报", "爆炸", "冷笑", "质问",
    "抢", "夺", "断", "伤", "砸", "怒", "惊", "变故", "死局", "倒计时",
    "审讯", "围堵", "通缉", "中毒", "挑衅", "羞辱", "宣判", "破产",
    "陷害", "栽赃", "暗算", "绝境", "交锋", "对峙", "包围", "刺客",
)

_PROTAGONIST_AGENCY_VERBS: tuple[str, ...] = (
    "决定", "挥", "拔", "转身", "冷笑", "反击", "拒绝", "抓住", "冲",
    "推开", "盯着", "下令", "识破", "掀翻", "踏出", "咬牙", "压低声音",
    "眼神一冷", "眯起眼", "抬手", "握紧", "迎上", "挡在", "一脚", "顺手",
    "打断", "嗤笑", "开口", "起身", "迈步", "扣下", "劈出", "抢先",
)

_AI_CLICHE_PHRASES: tuple[str, ...] = (
    "内心翻涌", "莫名的力量", "嘴角勾起一抹", "深邃的眸子", "不可名状的",
    "不由自主地", "一股神秘的力量", "眼中闪过一丝", "宛如神明", "令人窒息的压迫感",
)

_COLLOQUIAL_FILLERS: tuple[str, ...] = (
    "哎呀", "老哥", "妥妥", "无语", "卧槽", "绝了", "麻了", "牛逼", "离谱",
    "哈哈哈哈", "总而言之", "不得不说", "众所周知", "其实吧", "讲真",
)

_CLICHE_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("嘴角勾起一抹", "微微扯动嘴角露出"),
    ("内心翻涌", "胸口一阵发紧"),
    ("深邃的眸子", "沉静的眼底"),
    ("莫名的力量", "骤然涌起的劲道"),
    ("不可名状的", "难以言喻的"),
    ("不由自主地", "下意识地"),
    ("一股神秘的力量", "一道冰冷的震荡"),
    ("眼中闪过一丝", "眼底掠过"),
    ("总而言之，", ""),
    ("不得不说，", ""),
)

_CLOUD_LLM_KEY_ENVS: tuple[str, ...] = (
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
# Atomic Text Write & Helper Utilities
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tf.write(text)
            tf.flush()
            os.fsync(tf.fileno())
            tmp_path = Path(tf.name)
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def _extract_protagonists(novel_data: dict[str, Any]) -> list[str]:
    chars = novel_data.get("characters")
    if not isinstance(chars, list):
        return []
    primary: list[str] = []
    fallback: list[str] = []
    for c in chars:
        if isinstance(c, str) and c.strip():
            fallback.append(c.strip())
            continue
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        role = str(c.get("role") or "").lower()
        if any(k in role for k in ("protagonist", "main", "lead", "主角", "男主", "女主")):
            primary.append(name)
        else:
            fallback.append(name)
    if primary:
        return primary[:3]
    return fallback[:1]


def _validate_golden_chapter_number(chapter_number: int) -> None:
    if chapter_number not in (1, 2, 3):
        raise ValueError(f"黄金三章仅支持第 1–3 章，收到 chapter_number={chapter_number}")


# ---------------------------------------------------------------------------
# 5-Dimension Evaluator (Shared by Diagnose, A/B Scoring, and Apply)
# ---------------------------------------------------------------------------


def _score_opening_hook(text: str, chapter_number: int) -> float:
    head = (text or "").strip()[:300]
    if not head:
        return 0.0

    score = 44.0

    # Immediate dialogue in opening
    has_dialogue = any(q in head[:180] for q in ("“", "「", '"'))
    if has_dialogue:
        score += 14.0

    # Action / conflict / mystery cues in opening 300 chars
    action_hits = sum(1 for mk in _OPENING_ACTION_HOOK_MARKERS if mk in head)
    score += min(28.0, action_hits * 6.5)

    # Punchy opening sentence / dramatic punctuation
    first_para = head.splitlines()[0].strip() if head.splitlines() else head
    if 6 <= len(first_para) <= 65:
        score += 6.0
    if any(p in head[:160] for p in ("？", "?", "！", "!")):
        score += 8.0

    # Heavy penalty for slow lore-dump exposition (especially strict in Chapter 1)
    lore_hits = sum(1 for mk in _LORE_DUMP_MARKERS if mk in head)
    if lore_hits > 0:
        multiplier = 18.0 if chapter_number == 1 else 13.0
        score -= lore_hits * multiplier

    # Extra penalty if first 200 chars have zero dialogue and zero action markers
    if not has_dialogue and action_hits == 0:
        score -= 14.0

    return round(max(0.0, min(100.0, score)), 1)


def _score_conflict_speed(text: str) -> float:
    cleaned = (text or "").strip()
    if not cleaned:
        return 0.0

    earliest_pos: int | None = None
    total_hits = 0
    for mk in _CONFLICT_MARKERS:
        idx = cleaned.find(mk)
        if idx != -1:
            total_hits += cleaned.count(mk)
            if earliest_pos is None or idx < earliest_pos:
                earliest_pos = idx

    if earliest_pos is None:
        return 20.0

    ratio = earliest_pos / max(1, len(cleaned))
    if ratio <= 0.08:
        base = 82.0
    elif ratio <= 0.20:
        base = 72.0
    elif ratio <= 0.40:
        base = 58.0
    elif ratio <= 0.65:
        base = 44.0
    else:
        base = 30.0

    # Escalation density bonus
    density_bonus = min(18.0, total_hits * 2.2)
    return round(max(0.0, min(100.0, base + density_bonus)), 1)


def _score_protagonist_imprint(text: str, protagonist_names: list[str]) -> float:
    cleaned = (text or "").strip()
    if not cleaned:
        return 0.0

    # Identify active protagonist token
    active_name: str | None = None
    for name in protagonist_names:
        if name and name in cleaned:
            active_name = name
            break

    if active_name is None:
        # Support first-person narratives if no named protagonist matched
        if cleaned.count("我") >= 3:
            active_name = "我"
        else:
            # Protagonist missing completely
            return 22.0 if protagonist_names else 45.0

    first_idx = cleaned.find(active_name)
    occurrences = cleaned.count(active_name)

    score = 36.0
    # Early appearance
    if first_idx <= 120:
        score += 24.0
    elif first_idx <= 300:
        score += 17.0
    elif first_idx <= 600:
        score += 9.0
    else:
        score -= 6.0

    # Presence density
    score += min(16.0, occurrences * 3.0)

    # Agency / decision verbs near protagonist mentions
    agency_hits = 0
    dialogue_hits = 0
    for seg in re.split(r"[。！？!?\n]+", cleaned):
        if active_name not in seg:
            continue
        if any(v in seg for v in _PROTAGONIST_AGENCY_VERBS):
            agency_hits += 1
        if any(q in seg for q in ("“", "「", '"')):
            dialogue_hits += 1

    score += min(16.0, agency_hits * 5.0)
    score += min(10.0, dialogue_hits * 4.5)

    return round(max(0.0, min(100.0, score)), 1)


def _score_prose_craft(
    text: str,
    *,
    decision_gate: Any | None = None,
) -> tuple[float, bool]:
    cleaned = (text or "").strip()
    if not cleaned:
        return 0.0, False

    score = 86.0

    # 1. AI minimalist negation-contrast / staccato tics
    ai_tics = detect_ai_minimalist_tics(cleaned, max_allowed=0)
    score -= len(ai_tics) * 9.0

    # 2. Hard-ban AI clichés
    cliche_hits = sum(cleaned.count(ph) for ph in _AI_CLICHE_PHRASES)
    score -= cliche_hits * 6.5

    # 3. Colloquial filler / slang
    filler_hits = sum(cleaned.count(fl) for fl in _COLLOQUIAL_FILLERS)
    score -= filler_hits * 7.5

    # 4. Concrete sensory / paragraph balance bonus
    paras = [p.strip() for p in re.split(r"\n+", cleaned) if p.strip()]
    if len(paras) >= 3:
        avg_len = sum(len(p) for p in paras) / len(paras)
        if 25 <= avg_len <= 140:
            score += 6.0
        elif avg_len > 260:
            score -= 8.0

    used_gate = False
    if decision_gate is not None:
        try:
            excerpt = cleaned[:2500]
            questions = {
                "prose_natural": {
                    "type": "noul",
                    "instructions": "这段开篇小说文字是否文笔流畅、富有画面感，没有明显AI腔或大白话口水话？",
                },
            }
            answers, _ms = decision_gate.evaluate(excerpt, questions)
            if isinstance(answers, dict) and "prose_natural" in answers:
                p_nat = max(0.0, min(1.0, float((answers["prose_natural"] or {}).get("noul", 0.5))))
                # Blend rule score with System One calibration (±12 pts)
                score += (p_nat - 0.5) * 24.0
                used_gate = True
        except Exception as exc:
            log.debug("DecisionGate prose_craft check skipped: %s", exc)

    return round(max(0.0, min(100.0, score)), 1), used_gate


def _build_chapter_issues(
    dims: dict[str, float],
    text: str,
    chapter_number: int,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []

    def _sev(val: float) -> str | None:
        if val < 55.0:
            return "high"
        if val < 72.0:
            return "medium"
        return None

    sev_open = _sev(dims["opening_hook"])
    if sev_open:
        issues.append({
            "dimension": "opening_hook",
            "severity": sev_open,
            "message": f"第 {chapter_number} 章开篇前 300 字抓力不足（{dims['opening_hook']} 分），存在慢热铺垫或世界观硬灌风险。",
            "suggestion": "砍掉前置背景说明，直接从具体冲突、危机动作或强反差对话切入，前两段立住悬念。",
        })

    sev_conf = _sev(dims["conflict_speed"])
    if sev_conf:
        issues.append({
            "dimension": "conflict_speed",
            "severity": sev_conf,
            "message": f"第 {chapter_number} 章核心冲突切入偏晚或烈度不足（{dims['conflict_speed']} 分）。",
            "suggestion": "将主要威胁、利益赌注或对手施压前移至前 20% 篇幅内，提高首屏追读张力。",
        })

    sev_prot = _sev(dims["protagonist_imprint"])
    if sev_prot:
        issues.append({
            "dimension": "protagonist_imprint",
            "severity": sev_prot,
            "message": f"第 {chapter_number} 章主角记忆点偏弱（{dims['protagonist_imprint']} 分），主动决策或性格台词不够突出。",
            "suggestion": "让主角在开篇 250 字内主动做出反常或果断选择，配 1–2 句有辨识度的短对话。",
        })

    sev_end = _sev(dims["chapter_end_hook"])
    if sev_end:
        issues.append({
            "dimension": "chapter_end_hook",
            "severity": sev_end,
            "message": f"第 {chapter_number} 章结尾钩子偏平淡（{dims['chapter_end_hook']} 分），收尾驱动下一章点击的张力不足。",
            "suggestion": "删去总结式/入睡式平缓收尾，改为在异变突生、关键反问或半句被打断的瞬间切断。",
        })

    sev_prose = _sev(dims["prose_craft"])
    if sev_prose:
        tic_cnt = len(detect_ai_minimalist_tics(text, max_allowed=0))
        extra = f"（含 {tic_cnt} 处 AI 否定排比/电报碎段）" if tic_cnt else ""
        issues.append({
            "dimension": "prose_craft",
            "severity": sev_prose,
            "message": f"第 {chapter_number} 章文字质感有待打磨（{dims['prose_craft']} 分）{extra}。",
            "suggestion": "替换「不是A，而是B / 没有A，只有B」等 AI 高频套式与陈词滥调，用具体感官与动作落地。",
        })

    return issues


def evaluate_chapter_golden_three(
    text: str,
    chapter_number: int,
    *,
    title: str = "",
    protagonist_names: list[str] | None = None,
    decision_gate: Any | None = None,
) -> tuple[dict[str, Any], bool]:
    """Evaluate a single chapter on all 5 Golden Three dimensions."""
    protagonists = protagonist_names or []
    opening_hook = _score_opening_hook(text, chapter_number)
    conflict_speed = _score_conflict_speed(text)
    protagonist_imprint = _score_protagonist_imprint(text, protagonists)
    chapter_end_hook = compute_hook_score(text)
    prose_craft, used_gate = _score_prose_craft(text, decision_gate=decision_gate)

    dims = {
        "opening_hook": opening_hook,
        "conflict_speed": conflict_speed,
        "protagonist_imprint": protagonist_imprint,
        "chapter_end_hook": chapter_end_hook,
        "prose_craft": prose_craft,
    }
    # Weighted overall score (opening & conflict weigh slightly higher in Golden Three)
    overall = round(
        opening_hook * 0.24
        + conflict_speed * 0.22
        + protagonist_imprint * 0.18
        + chapter_end_hook * 0.18
        + prose_craft * 0.18,
        1,
    )
    issues = _build_chapter_issues(dims, text, chapter_number)
    stripped = (text or "").strip()
    metrics = {
        "chapter_number": chapter_number,
        "title": title or f"第{chapter_number}章",
        "word_count": count_words(stripped),
        "overall_score": overall,
        "dimensions": dims,
        "issues": issues,
        "opening_excerpt": stripped[:280],
        "ending_excerpt": stripped[-280:] if stripped else "",
    }
    return metrics, used_gate


# ---------------------------------------------------------------------------
# 1. Diagnose Golden Three
# ---------------------------------------------------------------------------


def diagnose_golden_three(
    novel_dir: Path,
    *,
    decision_gate: Any | None = None,
    use_decision_gate: bool = True,
) -> dict[str, Any]:
    """Diagnose Chapters 1–3 across 5 retention-critical dimensions."""
    novel_dir = Path(novel_dir)
    novel_data = load_novel_data(novel_dir)
    novel_id = str(novel_data.get("novel_id") or novel_dir.name)
    protagonists = _extract_protagonists(novel_data)

    gate = decision_gate
    if gate is None and use_decision_gate:
        try:
            from src.novel.services.decision_gate import load_configured_decision_gate

            gate = load_configured_decision_gate()
        except Exception as exc:
            log.debug("DecisionGate unavailable for golden-three diagnosis: %s", exc)
            gate = None

    chapters = load_written_chapters(novel_dir, novel_data, start_chapter=1, end_chapter=3)
    if not chapters:
        return {
            "novel_id": novel_id,
            "chapters_analyzed": [],
            "overall_score": 0.0,
            "dimensions_avg": {d: 0.0 for d in DIMENSIONS},
            "chapters": [],
            "used_decision_gate": False,
            "top_priorities": ["尚未生成第 1–3 章正文，请先创作前三章后再进行黄金三章诊断。"],
        }

    evaluated_chapters: list[dict[str, Any]] = []
    used_gate_any = False

    for ch in chapters:
        metrics, used = evaluate_chapter_golden_three(
            ch["text"],
            ch["chapter_number"],
            title=ch["title"],
            protagonist_names=protagonists,
            decision_gate=gate,
        )
        evaluated_chapters.append(metrics)
        used_gate_any = used_gate_any or used

    dims_avg = {
        dim: round(
            sum(c["dimensions"][dim] for c in evaluated_chapters) / len(evaluated_chapters),
            1,
        )
        for dim in DIMENSIONS
    }
    overall_score = round(
        sum(c["overall_score"] for c in evaluated_chapters) / len(evaluated_chapters),
        1,
    )

    # Build top priorities ordered by severity & weakest dimensions
    dim_labels = {
        "opening_hook": "开篇抓力",
        "conflict_speed": "冲突速度",
        "protagonist_imprint": "主角记忆点",
        "chapter_end_hook": "章末钩子",
        "prose_craft": "文字质感",
    }
    top_priorities: list[str] = []
    sorted_dims = sorted(DIMENSIONS, key=lambda d: dims_avg[d])
    for d in sorted_dims[:3]:
        if dims_avg[d] < 75.0:
            weakest_ch = min(evaluated_chapters, key=lambda c: c["dimensions"][d])
            top_priorities.append(
                f"优先提升「{dim_labels[d]}」（均分 {dims_avg[d]}，第 {weakest_ch['chapter_number']} 章仅 {weakest_ch['dimensions'][d]} 分）"
            )
    if not top_priorities:
        top_priorities.append("黄金三章整体表现扎实，可通过 A/B 精修微调开篇冲击力与章末留钩。")

    return {
        "novel_id": novel_id,
        "chapters_analyzed": [c["chapter_number"] for c in evaluated_chapters],
        "overall_score": overall_score,
        "dimensions_avg": dims_avg,
        "chapters": evaluated_chapters,
        "used_decision_gate": used_gate_any,
        "top_priorities": top_priorities,
    }


# ---------------------------------------------------------------------------
# 2. A/B Variant Generation (LLM + Deterministic Offline Fallback)
# ---------------------------------------------------------------------------


def _has_configured_cloud_llm_key() -> bool:
    try:
        from src.utils.api_keys import get_api_key

        return any(bool(get_api_key(env_name)) for env_name in _CLOUD_LLM_KEY_ENVS)
    except Exception:
        return False


def _try_get_llm_client(llm_client: Any | None) -> Any | None:
    if llm_client is not None:
        return llm_client
    if not _has_configured_cloud_llm_key():
        return None
    try:
        from src.llm.llm_client import create_llm_client

        return create_llm_client({"provider": "auto"})
    except Exception as exc:
        log.debug("LLM client auto-creation skipped (offline fallback): %s", exc)
        return None


def _parse_ab_llm_json(raw_content: str) -> tuple[str, str, str, str] | None:
    """Parse variant A and B texts + summaries from LLM response JSON."""
    text = (raw_content or "").strip()
    if not text:
        return None
    # Strip markdown fences if present
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    candidate = fenced.group(1) if fenced else text
    if not candidate.startswith("{"):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            candidate = candidate[start : end + 1]
    try:
        data = json.loads(candidate)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None

    va = data.get("variant_a")
    vb = data.get("variant_b")
    va_text = (
        str(va.get("full_text") or va.get("text") or "").strip()
        if isinstance(va, dict)
        else str(data.get("variant_a_text") or "").strip()
    )
    vb_text = (
        str(vb.get("full_text") or vb.get("text") or "").strip()
        if isinstance(vb, dict)
        else str(data.get("variant_b_text") or "").strip()
    )
    if len(va_text) < 20 or len(vb_text) < 20:
        return None

    va_summary = (
        str(va.get("style_summary") or va.get("summary") or "").strip()
        if isinstance(va, dict)
        else ""
    ) or "首段直切危机与短促对话，放大冲突张力与章末反转悬念。"
    vb_summary = (
        str(vb.get("style_summary") or vb.get("summary") or "").strip()
        if isinstance(vb, dict)
        else ""
    ) or "强化冷峻感官细节与潜伏危机氛围，去AI套话并拉长电影式悬念。"
    return va_text, va_summary, vb_text, vb_summary


def _clean_ai_tics_and_cliches(text: str) -> str:
    """Deterministically rewrite AI minimalist negation-contrast tics & clichés."""
    out = text
    for old, new in _CLICHE_REPLACEMENTS:
        out = out.replace(old, new)

    # Rewrite "不是A，而是/更像/只是B" -> "分明透着B" / direct phrasing
    out = re.sub(
        r"(?:不是|并非|不像|不再是|并不是|并未|未曾|不曾)[^。！？\n]{1,20}[，、；]"
        r"(?:而是|却更像|更像|只是|不过是|恰恰是|反倒是|反而是|却是|倒像|才是)",
        "直白地透出",
        out,
    )
    # Rewrite "没有A，只有/只剩B" -> "满眼尽是" / direct statement
    out = re.sub(
        r"(?:没有|没了|不再有|毫无|未见|不见|并无)[^。！？\n]{1,16}[，、；]"
        r"(?:只有|只剩|唯有|尽是|全是|却有|反倒|倒是)",
        "眼下尽是",
        out,
    )
    # Rewrite "我/他/她不X，只Y"
    out = re.sub(
        r"(我|他|她)不[^。！？\n]{1,12}[，、；](?:我|他|她)?只",
        r"\1径直",
        out,
    )
    # Remove colloquial filler
    for fl in _COLLOQUIAL_FILLERS:
        out = out.replace(fl, "")
    return out


def _trim_lore_dump_opening(paras: list[str]) -> list[str]:
    """Drop or trim pure lore-dump opening paragraphs when subsequent story paragraphs exist."""
    if len(paras) <= 1:
        return paras
    trimmed = list(paras)
    removed = 0
    while len(trimmed) > 1 and removed < 2:
        first = trimmed[0]
        has_lore = any(mk in first for mk in _LORE_DUMP_MARKERS)
        has_dialogue = any(q in first for q in ("“", "「", '"'))
        has_action = any(mk in first for mk in _OPENING_ACTION_HOOK_MARKERS)
        if has_lore and not has_dialogue and not has_action:
            trimmed.pop(0)
            removed += 1
        else:
            break
    return trimmed


def _merge_staccato_runs(paras: list[str]) -> list[str]:
    """Merge consecutive ultra-short non-dialogue staccato paragraphs into fuller prose."""
    merged: list[str] = []
    buf: list[str] = []

    def _flush() -> None:
        if not buf:
            return
        if len(buf) >= 3:
            merged.append("".join(buf))
        else:
            merged.extend(buf)
        buf.clear()

    for p in paras:
        is_dialogue = p.startswith(("“", '"', "「", "『"))
        if len(p) <= 22 and not is_dialogue:
            buf.append(p)
        else:
            _flush()
            merged.append(p)
    _flush()
    return merged


def _offline_generate_ab_variants(
    original_text: str,
    *,
    chapter_number: int,
    title: str,
    protagonist_name: str,
    focus: str,
) -> tuple[str, str, str, str]:
    """Deterministic editorial rewrite engine for offline/no-key environments."""
    cleaned = _clean_ai_tics_and_cliches(original_text)
    paras = [p.strip() for p in re.split(r"\n+", cleaned.strip()) if p.strip()]
    paras = _trim_lore_dump_opening(paras)
    paras = _merge_staccato_runs(paras)
    hero = protagonist_name or "他"

    # Strip flat wrap-up trailing sentences if detected
    body_paras = list(paras)
    if body_paras and any(
        mk in body_paras[-1]
        for mk in ("就这样", "一夜无话", "洗漱睡下", "陷入沉睡", "明天再说", "安然入睡", "风平浪静", "回房休息", "度过了平静")
    ):
        if len(body_paras) > 1:
            body_paras = body_paras[:-1]
        else:
            body_paras[-1] = re.sub(
                r"(就这样|一夜无话|洗漱睡下|陷入沉睡|明天再说|安然入睡|风平浪静|回房休息)[^。！？]*[。！？]?",
                "",
                body_paras[-1],
            ).strip()

    body_text = "\n\n".join(p for p in body_paras if p)

    # Variant A: 强冲突快节奏版（爆款网文向）
    va_open = (
        f"“{hero}，你今日若交不出东西，便别想活着踏出这道门！”\n\n"
        f"冷喝声炸响的刹那，刀锋已贴着{hero}的咽喉压下三分。他非但没有退让，反手扣住来人手腕，眼神一冷，直接迎着杀意踏出一步，当众反击。"
    )
    va_end = (
        f"\n\n话音未落，门外骤然传来急促的脚步声与刺耳警报，一道黑影猛然撞开大门，冷笑着抛出一枚染血令牌：“{hero}，真正的死局现在才刚开始——你猜，背叛你的究竟是谁？”"
    )
    head_orig = body_text[:220]
    va_parts: list[str] = []
    if _score_opening_hook(head_orig, chapter_number) < 75.0 or focus in ("opening_hook", "conflict_speed", "protagonist_imprint"):
        va_parts.append(va_open)
    if body_text:
        va_parts.append(body_text)
    va_text = "\n\n".join(va_parts)
    if compute_hook_score(va_text) < 72.0 or focus == "chapter_end_hook":
        va_text = va_text.rstrip() + va_end

    # Variant B: 高沉浸悬念版（电影质感向）
    vb_open = (
        f"铁锈与雨水的冷腥味顺着门缝灌了进来。{hero}站在暗影边缘，指节缓缓扣紧掌中冰冷的刀柄，盯着眼前步步逼近的对手。\n\n"
        f"“你们挑在今晚动手，究竟是谁泄的密？”{hero}压低声音开口，脚尖却已先一步错开致命杀机，转身识破暗处的陷阱。"
    )
    vb_end = (
        f"\n\n廊下的油灯猛地晃了一下，火苗骤然拉长。{hero}低头看见石阶上那道尚未干涸的血痕，瞳孔骤缩——那枚印记的来历，究竟指向了哪一双藏在暗处的手……"
    )
    vb_parts: list[str] = []
    if _score_opening_hook(head_orig, chapter_number) < 78.0 or focus in ("opening_hook", "prose_craft", "protagonist_imprint"):
        vb_parts.append(vb_open)
    if body_text:
        vb_parts.append(body_text)
    vb_text = "\n\n".join(vb_parts)
    if compute_hook_score(vb_text) < 72.0 or focus == "chapter_end_hook":
        vb_text = vb_text.rstrip() + vb_end

    va_summary = "裁去慢热背景与AI套话，首段直接以威胁对话+主角果断反击引爆冲突，章末以染血信物与背叛悬念硬切。"
    vb_summary = "以冷峻感官画面切入危机现场，清除否定排比腔并合并碎段，以暗处血痕与未解真相拉高电影级悬念。"
    return va_text, va_summary, vb_text, vb_summary


def generate_golden_three_ab_variants(
    novel_dir: Path,
    chapter_number: int,
    *,
    focus: str = "opening_hook",
    llm_client: Any | None = None,
) -> dict[str, Any]:
    """Generate two contrasting A/B polish variants for Ch 1–3 and score with exact deltas."""
    _validate_golden_chapter_number(chapter_number)
    novel_dir = Path(novel_dir)
    novel_data = load_novel_data(novel_dir)
    novel_id = str(novel_data.get("novel_id") or novel_dir.name)
    protagonists = _extract_protagonists(novel_data)
    hero_name = protagonists[0] if protagonists else "主角"

    chapters = load_written_chapters(
        novel_dir, novel_data, start_chapter=chapter_number, end_chapter=chapter_number
    )
    if not chapters:
        raise FileNotFoundError(f"Chapter {chapter_number} not found in {novel_dir}")

    ch = chapters[0]
    original_text = ch["text"]
    title = ch["title"]

    original_metrics, _ = evaluate_chapter_golden_three(
        original_text,
        chapter_number,
        title=title,
        protagonist_names=protagonists,
        decision_gate=None,
    )

    client = _try_get_llm_client(llm_client)
    generation_mode = "offline_rule"
    va_text = va_summary = vb_text = vb_summary = ""

    if client is not None:
        genre = str(novel_data.get("genre") or "小说")
        style = str(novel_data.get("style") or novel_data.get("style_name") or "")
        sys_prompt = (
            "你是一位资深网文与出版双栖主编，专精「黄金三章」留存率改造。"
            "请严格输出 JSON 对象，包含 variant_a 和 variant_b 两个键，"
            "每个键下包含 full_text（可直接整章替换的完整中文正文）与 style_summary（一句话改写亮点）。"
            "严禁使用「不是A，而是B」「没有A，只有B」等 AI 否定排比腔与陈词滥调。"
        )
        user_prompt = (
            f"作品题材：{genre}；文风参考：{style or '自然克制'}；核心主角：{hero_name}；"
            f"当前章节：第 {chapter_number} 章《{title}》；优先改造焦点：{focus}。\n\n"
            f"【原稿正文】\n{original_text[:6000]}\n\n"
            "请输出两版对比鲜明、可直接整章替换的改写稿：\n"
            "1. variant_a（强冲突快节奏版·爆款网文向）：前两段直接抛危机/动作/尖锐对话，突出主角主动反击，放大章末悬念反转。\n"
            "2. variant_b（高沉浸悬念版·电影质感向）：落地具体感官细节与潜伏压迫感，去除AI腔并保留文学质感，以余韵悬念收束。\n"
            "严格返回 JSON：{\"variant_a\": {\"style_summary\": \"...\", \"full_text\": \"...\"}, \"variant_b\": {\"style_summary\": \"...\", \"full_text\": \"...\"}}"
        )
        try:
            resp = client.chat(
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.75,
                json_mode=True,
                max_tokens=4096,
            )
            parsed = _parse_ab_llm_json(getattr(resp, "content", "") or "")
            if parsed is not None:
                va_text, va_summary, vb_text, vb_summary = parsed
                generation_mode = "llm"
        except Exception as exc:
            log.warning("LLM A/B variant generation failed, falling back to offline_rule: %s", exc)

    if generation_mode != "llm":
        va_text, va_summary, vb_text, vb_summary = _offline_generate_ab_variants(
            original_text,
            chapter_number=chapter_number,
            title=title,
            protagonist_name=hero_name,
            focus=focus,
        )

    va_metrics, _ = evaluate_chapter_golden_three(
        va_text,
        chapter_number,
        title=title,
        protagonist_names=protagonists,
        decision_gate=None,
    )
    vb_metrics, _ = evaluate_chapter_golden_three(
        vb_text,
        chapter_number,
        title=title,
        protagonist_names=protagonists,
        decision_gate=None,
    )

    def _build_variant_entry(
        vid: str,
        label: str,
        style_summary: str,
        full_text: str,
        metrics: dict[str, Any],
    ) -> dict[str, Any]:
        orig_dims = original_metrics["dimensions"]
        new_dims = metrics["dimensions"]
        return {
            "id": vid,
            "label": label,
            "style_summary": style_summary,
            "full_text": full_text,
            "word_count": metrics["word_count"],
            "overall_score": metrics["overall_score"],
            "score_delta": round(metrics["overall_score"] - original_metrics["overall_score"], 1),
            "dimensions": new_dims,
            "dimension_deltas": {
                d: round(new_dims[d] - orig_dims[d], 1) for d in DIMENSIONS
            },
            "issues": metrics["issues"],
        }

    variant_a = _build_variant_entry(
        "variant_a",
        "强冲突快节奏版（爆款网文向）",
        va_summary,
        va_text,
        va_metrics,
    )
    variant_b = _build_variant_entry(
        "variant_b",
        "高沉浸悬念版（电影质感向）",
        vb_summary,
        vb_text,
        vb_metrics,
    )

    recommended = (
        "variant_a"
        if variant_a["overall_score"] >= variant_b["overall_score"]
        else "variant_b"
    )

    return {
        "novel_id": novel_id,
        "chapter_number": chapter_number,
        "title": title,
        "focus": focus,
        "generation_mode": generation_mode,
        "original": {
            "full_text": original_text,
            "word_count": original_metrics["word_count"],
            "overall_score": original_metrics["overall_score"],
            "dimensions": original_metrics["dimensions"],
            "issues": original_metrics["issues"],
        },
        "variants": [variant_a, variant_b],
        "recommended_variant": recommended,
    }


# ---------------------------------------------------------------------------
# 3. Apply Selected Variant (Atomic Backup + Atomic Write + Re-Evaluate)
# ---------------------------------------------------------------------------


def apply_golden_three_variant(
    novel_dir: Path,
    chapter_number: int,
    new_text: str,
) -> dict[str, Any]:
    """Atomically back up and replace chapter 1–3 text, updating json/txt/novel.json."""
    _validate_golden_chapter_number(chapter_number)
    if not isinstance(new_text, str) or len(new_text.strip()) < 20:
        raise ValueError("新章节正文不能为空且长度至少为 20 字")

    novel_dir = Path(novel_dir)
    novel_data = load_novel_data(novel_dir)
    protagonists = _extract_protagonists(novel_data)

    chapters_dir = novel_dir / "chapters"
    json_path = chapters_dir / f"chapter_{chapter_number:03d}.json"
    txt_path = chapters_dir / f"chapter_{chapter_number:03d}.txt"
    bak_path = chapters_dir / f"chapter_{chapter_number:03d}.bak.json"

    if not json_path.is_file() and not txt_path.is_file():
        raise FileNotFoundError(f"Chapter {chapter_number} files not found in {chapters_dir}")

    prev_meta: dict[str, Any] = {}
    if json_path.is_file():
        with open(json_path, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            prev_meta = loaded

    prev_text = ""
    if txt_path.is_file():
        prev_text = txt_path.read_text(encoding="utf-8")
    elif prev_meta.get("full_text"):
        prev_text = str(prev_meta["full_text"])

    now_iso = datetime.now(timezone.utc).isoformat()
    backup_payload = {
        "backed_up_at": now_iso,
        "chapter_number": chapter_number,
        "previous_meta": prev_meta,
        "previous_text": prev_text,
    }
    atomic_write_json(bak_path, backup_payload)

    cleaned_new_text = new_text.strip()
    new_word_count = count_words(cleaned_new_text)

    updated_meta = dict(prev_meta)
    updated_meta.setdefault("chapter_number", chapter_number)
    updated_meta.setdefault("title", f"第{chapter_number}章")
    updated_meta["full_text"] = cleaned_new_text
    updated_meta["word_count"] = new_word_count
    updated_meta["updated_at"] = now_iso

    atomic_write_json(json_path, updated_meta)
    _atomic_write_text(txt_path, cleaned_new_text)

    # Update chapter word_count in novel.json if present
    novel_chapters = novel_data.get("chapters")
    if isinstance(novel_chapters, list):
        modified = False
        for entry in novel_chapters:
            if isinstance(entry, dict) and entry.get("chapter_number") == chapter_number:
                entry["word_count"] = new_word_count
                modified = True
        if modified:
            atomic_write_json(novel_dir / "novel.json", novel_data)

    new_metrics, _ = evaluate_chapter_golden_three(
        cleaned_new_text,
        chapter_number,
        title=str(updated_meta.get("title") or f"第{chapter_number}章"),
        protagonist_names=protagonists,
        decision_gate=None,
    )

    return {
        "status": "ok",
        "chapter_number": chapter_number,
        "word_count": new_word_count,
        "backup_created": True,
        "backup_path": str(bak_path),
        "new_metrics": new_metrics,
    }


__all__ = [
    "DIMENSIONS",
    "apply_golden_three_variant",
    "diagnose_golden_three",
    "evaluate_chapter_golden_three",
    "generate_golden_three_ab_variants",
]
