"""Volume-Level 128K Health Audit service (Direction B / v3.4).

Analyzes an entire volume (or chapter range) in a novel workspace:
- Per-chapter pacing, dialogue ratio, tension curve, hook score, AI tic count, active characters
- Supporting character dropout alerts (absent >= 4 chapters or missing in >= 5-chapter volume)
- Consistency & power-jump alerts (deceased resurrection, flat pacing streak, AI-flavor spike)
- Optional single-pass 128K ``d1-2B`` System One whole-volume audit (4 concurrent questions)
- Unfulfilled foreshadowing & narrative debts aggregation (novel.json + optional LedgerStore)
- Atomic persistence to ``{novel_dir}/volume_health_audit.json``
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

log = logging.getLogger("novel.services.volume_health_audit")

AUDIT_FILENAME = "volume_health_audit.json"

_CHAPTER_FILE_RE = re.compile(r"^chapter_(\d+)\.(json|txt)$")
_DIALOGUE_QUOTE_RE = re.compile(
    r"“[^”\n]*”|\"[^\"\n]*\"|「[^」\n]*」|『[^』\n]*』"
)

_TENSION_KEYWORDS: tuple[str, ...] = (
    "杀", "死", "血", "刀", "剑", "战", "斩", "轰", "炸", "危",
    "逼近", "冷笑", "怒吼", "崩溃", "惊变", "反转", "突袭", "包围", "追杀", "陷阱",
    "震怒", "爆发", "对峙", "压迫", "嘶吼", "剧痛", "鲜血", "破空", "交锋", "绝境",
    "威胁", "质问", "背叛", "阴谋", "刺客", "警报", "骤变", "惊骇", "杀意", "死局",
    "骤然", "陡然", "刹那", "猛然", "瞬间", "喝道", "厉声", "拔剑", "冲杀", "围攻",
    "退婚", "驱逐", "审讯", "通缉", "中毒", "失控", "撞碎", "崩塌", "血战", "决战",
)

_TURNING_MARKERS: tuple[str, ...] = (
    "然而", "却", "突然", "骤然", "猛地", "不料", "就在这时", "就在此时",
    "下一秒", "刹那间", "轰然", "咔嚓", "话音未落", "变故突生",
)

_HOOK_POSITIVE_MARKERS: tuple[str, ...] = (
    "突然", "骤然", "猛然", "异变", "黑影", "脚步声", "冷笑", "秘密", "真相",
    "是谁", "究竟", "只见", "赫然", "瞬间", "下一秒", "就在此时", "警报",
    "血", "刀光", "剑气", "推开门", "来不及", "眼神一凛", "危机", "失踪",
    "死", "杀意", "话音未落", "响起", "传出", "目光一凝", "倒吸一口凉气",
    "不敢置信", "瞳孔骤缩", "居然", "竟然", "难道", "怎么可能", "暗算", "背叛",
)

_HOOK_FLAT_WRAPUP_MARKERS: tuple[str, ...] = (
    "就这样", "平安度过", "一夜无话", "洗漱睡下", "陷入沉睡", "明天再说",
    "一切恢复平静", "各自散去", "结束了今天", "静静地睡去", "安然入睡",
    "毫无波澜", "风平浪静", "总而言之", "这一天就这样", "回房休息",
    "很快睡着了", "各自回去休息", "度过了平静的一天", "一切都结束了",
)

_FLASHBACK_KEYWORDS: tuple[str, ...] = (
    "回忆", "生前", "遗像", "昔日", "想起", "梦中", "梦到", "坟前",
    "墓碑", "悼念", "缅怀", "往事", "当年", "遗物", "遗言", "故人",
    "早已死去", "已故", "祭拜", "忌日", "追忆", "曾经说过", "生前的",
)

_ACTIVE_PRESENCE_CUES: tuple[str, ...] = (
    "说", "道", "喊", "笑", "怒", "喝", "问", "答", "走", "站", "坐",
    "看", "盯", "拔", "挥", "拍", "抓", "冲", "推", "拉", "冷笑", "点头",
    "摇头", "开口", "起身", "转身", "出手", "举起", "抬手", "迈步", "挡在",
    "“", "「", '"',
)

_DECEASED_STATUSES: frozenset[str] = frozenset({
    "deceased", "dead", "killed", "已故", "死亡", "阵亡", "身亡",
})

_RESOLVED_DEBT_STATUSES: frozenset[str] = frozenset({
    "fulfilled", "resolved", "collected", "closed", "done", "completed",
    "abandoned", "已回收", "已解决", "已完成", "已关闭",
})

_CORE_ROLE_MARKERS: tuple[str, ...] = (
    "protagonist", "main", "lead", "deuteragonist", "hero", "heroine",
    "主角", "男主", "女主", "核心", "主要", "反派", "大反派",
)


# ---------------------------------------------------------------------------
# Atomic File I/O & Chapter Loading Helpers
# ---------------------------------------------------------------------------


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write JSON via NamedTemporaryFile in target dir + os.replace."""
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
            json.dump(data, tf, ensure_ascii=False, indent=2)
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


def count_words(text: str) -> int:
    """Count non-whitespace characters (standard Chinese novel word count)."""
    if not text:
        return 0
    return len(re.sub(r"\s+", "", text))


def load_novel_data(novel_dir: Path) -> dict[str, Any]:
    """Load novel.json from *novel_dir*; raise FileNotFoundError if missing."""
    novel_path = Path(novel_dir) / "novel.json"
    if not novel_path.is_file():
        raise FileNotFoundError(f"novel.json not found in {novel_dir}")
    with open(novel_path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid novel.json format in {novel_dir}")
    return data


def _outline_chapter_map(novel_data: dict[str, Any]) -> dict[int, dict[str, Any]]:
    outline = novel_data.get("outline")
    if not isinstance(outline, dict):
        return {}
    out: dict[int, dict[str, Any]] = {}
    for ch in outline.get("chapters") or []:
        if isinstance(ch, dict) and ch.get("chapter_number") is not None:
            try:
                out[int(ch["chapter_number"])] = ch
            except (TypeError, ValueError):
                continue
    return out


def load_written_chapters(
    novel_dir: Path,
    novel_data: dict[str, Any],
    *,
    start_chapter: int = 1,
    end_chapter: int | None = None,
) -> list[dict[str, Any]]:
    """Load written chapters from ``chapters/chapter_*.json`` & ``.txt`` ordered by number."""
    chapters_dir = Path(novel_dir) / "chapters"
    if not chapters_dir.is_dir():
        return []

    by_num: dict[int, dict[str, Path]] = {}
    for entry in chapters_dir.iterdir():
        if not entry.is_file():
            continue
        m = _CHAPTER_FILE_RE.match(entry.name)
        if not m:
            continue
        num = int(m.group(1))
        ext = m.group(2)
        if num < start_chapter:
            continue
        if end_chapter is not None and num > end_chapter:
            continue
        by_num.setdefault(num, {})[ext] = entry

    outline_map = _outline_chapter_map(novel_data)
    chapters: list[dict[str, Any]] = []

    for num in sorted(by_num):
        files = by_num[num]
        meta: dict[str, Any] = {}
        if "json" in files:
            try:
                with open(files["json"], encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception as exc:
                log.warning("Failed to read %s: %s", files["json"], exc)

        text = ""
        if "txt" in files:
            try:
                text = files["txt"].read_text(encoding="utf-8")
            except Exception as exc:
                log.warning("Failed to read %s: %s", files["txt"], exc)

        if not text.strip():
            raw = meta.get("full_text") or meta.get("text") or meta.get("content") or ""
            text = str(raw) if raw else ""

        if not text.strip():
            continue

        outline_ch = outline_map.get(num, {})
        title = str(
            meta.get("title")
            or outline_ch.get("title")
            or f"第{num}章"
        ).strip()
        summary = str(
            meta.get("actual_summary")
            or meta.get("summary")
            or outline_ch.get("goal")
            or outline_ch.get("summary")
            or ""
        ).strip()

        chapters.append({
            "chapter_number": num,
            "title": title,
            "text": text,
            "word_count": count_words(text),
            "summary": summary,
            "meta": meta,
        })

    return chapters


# ---------------------------------------------------------------------------
# Per-Chapter Quantitative Metrics
# ---------------------------------------------------------------------------


def compute_dialogue_ratio(text: str) -> float:
    """Proportion of dialogue characters inside Chinese/English quotes (0.0 - 1.0)."""
    total = count_words(text)
    if total == 0:
        return 0.0
    quoted_chars = 0
    for m in _DIALOGUE_QUOTE_RE.finditer(text):
        inner = m.group(0)[1:-1]
        quoted_chars += len(re.sub(r"\s+", "", inner))
    return round(min(1.0, max(0.0, quoted_chars / total)), 3)


def compute_tension_score(text: str) -> float:
    """Compute chapter dramatic tension score (0 - 100) from conflict/action/escalation density."""
    cleaned = re.sub(r"\s+", "", text or "")
    length = len(cleaned)
    if length == 0:
        return 0.0

    # 1. Conflict/action keyword density (per 500 chars)
    kw_hits = sum(text.count(kw) for kw in _TENSION_KEYWORDS)
    turn_hits = sum(text.count(mk) for mk in _TURNING_MARKERS)
    scale = max(length / 500.0, 0.5)
    kw_density = kw_hits / scale
    turn_density = turn_hits / scale

    # 2. Exclamation / question punctuation intensity
    excl_hits = text.count("！") + text.count("!") + text.count("？") + text.count("?")
    excl_density = excl_hits / scale

    # 3. Short punchy sentence burst ratio
    sentences = [
        s.strip()
        for s in re.split(r"[。！？!?；;\n]+", text)
        if s.strip()
    ]
    short_ratio = (
        sum(1 for s in sentences if 2 <= len(s) <= 18) / max(1, len(sentences))
    )

    # Combine with smooth saturation
    kw_pts = min(52.0, kw_density * 7.5)
    turn_pts = min(16.0, turn_density * 4.5)
    excl_pts = min(18.0, excl_density * 3.8)
    # Only reward short bursts if there's at least mild conflict/punctuation activity
    burst_pts = min(14.0, short_ratio * 20.0) if (kw_hits + excl_hits) >= 2 else min(4.0, short_ratio * 6.0)

    raw_score = 10.0 + kw_pts + turn_pts + excl_pts + burst_pts

    # Dampen purely placid chapters with almost no conflict signals
    if kw_hits <= 1 and excl_hits <= 1:
        raw_score = min(raw_score, 26.0)

    return round(max(0.0, min(100.0, raw_score)), 1)


def compute_hook_score(text: str) -> float:
    """Evaluate chapter ending (~300 chars) for cliffhanger/suspense vs flat wrap-up (0 - 100)."""
    ending = extract_ending_slice(text, chars=300).strip()
    if not ending:
        return 0.0

    score = 42.0

    # Positive hook markers
    pos_hits = sum(1 for mk in _HOOK_POSITIVE_MARKERS if mk in ending)
    score += min(34.0, pos_hits * 7.5)

    # Terminal punctuation / cut signals in the final 60 chars
    tail = ending[-60:]
    if tail.endswith(("？", "?", "……", "...", "——", "！", "!")):
        score += 14.0
    elif any(ch in tail for ch in ("？", "?", "！", "!", "……", "——")):
        score += 7.0

    # Unresolved dialogue / dramatic reveal in final 100 chars
    tail100 = ending[-100:]
    if any(q in tail100 for q in ("“", "「", '"')) and any(
        p in tail100 for p in ("？", "?", "！", "!", "……", "——")
    ):
        score += 8.0

    # Negative flat wrap-up markers
    flat_hits = sum(1 for mk in _HOOK_FLAT_WRAPUP_MARKERS if mk in ending)
    score -= flat_hits * 18.0

    return round(max(0.0, min(100.0, score)), 1)


def _normalize_characters(novel_data: dict[str, Any]) -> list[dict[str, Any]]:
    raw_chars = novel_data.get("characters")
    if not isinstance(raw_chars, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw_chars:
        if isinstance(item, str) and item.strip():
            result.append({"name": item.strip(), "role": "supporting", "status": "alive"})
        elif isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            aliases = [
                str(a).strip()
                for a in (item.get("aliases") or [])
                if isinstance(a, str) and a.strip()
            ]
            result.append({
                "name": name,
                "role": str(item.get("role") or "supporting").strip(),
                "status": str(item.get("status") or "alive").strip(),
                "death_chapter": item.get("death_chapter"),
                "aliases": aliases,
                "personality": str(item.get("personality") or item.get("goal") or "").strip(),
            })
    return result


def _character_matches_text(char: dict[str, Any], text: str) -> bool:
    name = char["name"]
    if name in text:
        return True
    for alias in char.get("aliases") or []:
        if len(alias) >= 2 and alias in text:
            return True
    return False


def _is_deceased(char: dict[str, Any]) -> bool:
    return str(char.get("status") or "").strip().lower() in _DECEASED_STATUSES


def _is_core_role(role: str) -> bool:
    low = (role or "").lower()
    return any(mk in low for mk in _CORE_ROLE_MARKERS)


# ---------------------------------------------------------------------------
# Consistency Checks
# ---------------------------------------------------------------------------


def _detect_deceased_resurrections(
    chapters: list[dict[str, Any]],
    characters: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    for char in characters:
        if not _is_deceased(char):
            continue
        raw_death_ch = char.get("death_chapter")
        if raw_death_ch is None:
            continue
        try:
            death_ch = int(raw_death_ch)
        except (TypeError, ValueError):
            continue

        name = char["name"]
        for ch in chapters:
            ch_num = ch["chapter_number"]
            if ch_num <= death_ch:
                continue
            text = ch["text"]
            if name not in text:
                continue

            # Split into sentences/paragraphs and check non-flashback occurrences
            segments = [s.strip() for s in re.split(r"[。！？!?\n]+", text) if s.strip()]
            suspicious_excerpt = ""
            for seg in segments:
                if name not in seg:
                    continue
                if any(fb in seg for fb in _FLASHBACK_KEYWORDS):
                    continue
                # Ignore explicit statements about the character being dead
                if any(dead_mk in seg for dead_mk in ("已死", "死了", "之死", "尸骨", "尸体", "墓", "葬")):
                    continue
                if any(cue in seg for cue in _ACTIVE_PRESENCE_CUES) or len(seg) >= len(name) + 3:
                    suspicious_excerpt = seg[:80]
                    break

            if suspicious_excerpt:
                alerts.append({
                    "type": "deceased_resurrection",
                    "severity": "high",
                    "chapter_number": ch_num,
                    "chapters": [ch_num],
                    "character": name,
                    "death_chapter": death_ch,
                    "title": f"已故角色「{name}」疑似复活穿帮",
                    "message": (
                        f"角色「{name}」设定于第 {death_ch} 章死亡，但在第 {ch_num} 章非回忆语境中再次出场："
                        f"「{suspicious_excerpt}」"
                    ),
                    "suggestion": (
                        f"核对第 {ch_num} 章中「{name}」的戏份：若是回忆或幻觉请补足明确提示，"
                        "若是误写请替换为在世角色并修正剧情。"
                    ),
                })
    return alerts


def _detect_flat_pacing_streaks(
    pacing_curve: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    streak: list[int] = []

    def _flush() -> None:
        if len(streak) >= 3:
            alerts.append({
                "type": "flat_pacing_streak",
                "severity": "medium",
                "chapter_number": streak[0],
                "chapters": list(streak),
                "title": f"连续 {len(streak)} 章节奏平淡（第{streak[0]}-{streak[-1]}章）",
                "message": (
                    f"第 {streak[0]} 至第 {streak[-1]} 章连续 {len(streak)} 章张力得分均低于 35，"
                    "存在明显追读流失风险。"
                ),
                "suggestion": (
                    f"建议在第 {streak[1]} 章前后插入阶段性冲突、外部威胁或反转爆点，打破连续平缓段。"
                ),
            })

    for item in pacing_curve:
        if float(item["tension_score"]) < 35.0:
            streak.append(int(item["chapter_number"]))
        else:
            _flush()
            streak = []
    _flush()
    return alerts


def _detect_ai_flavor_spikes(
    pacing_curve: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    for item in pacing_curve:
        tic_count = int(item["ai_tic_count"])
        if tic_count >= 5:
            ch_num = int(item["chapter_number"])
            alerts.append({
                "type": "ai_flavor_spike",
                "severity": "medium",
                "chapter_number": ch_num,
                "chapters": [ch_num],
                "title": f"第 {ch_num} 章 AI 模板腔偏高（{tic_count} 处）",
                "message": (
                    f"第 {ch_num} 章《{item['title']}》检测到 {tic_count} 处 AI 极简否定排比或电报体碎段，"
                    "文风机械感较重。"
                ),
                "suggestion": (
                    f"建议对第 {ch_num} 章运行精修，拆解「不是A，而是B / 没有A，只有B」套式，改写为具象动作与自然语感。"
                ),
            })
    return alerts


# ---------------------------------------------------------------------------
# 128K d1-2B Whole-Volume Audit (Single Forward Pass)
# ---------------------------------------------------------------------------


def _build_volume_digest(
    novel_data: dict[str, Any],
    chapters: list[dict[str, Any]],
    pacing_curve: list[dict[str, Any]],
    characters: list[dict[str, Any]],
    max_chars: int = 56000,
) -> str:
    parts: list[str] = []
    title = novel_data.get("title") or novel_data.get("novel_id") or "未命名小说"
    genre = novel_data.get("genre") or ""
    theme = novel_data.get("theme") or ""
    parts.append(f"【作品信息】《{title}》 题材：{genre} 主题：{theme}")

    ws = novel_data.get("world_setting")
    if isinstance(ws, dict):
        ps = ws.get("power_system") or ws.get("rules") or ws.get("magic_system")
        if ps:
            ps_str = json.dumps(ps, ensure_ascii=False) if isinstance(ps, (dict, list)) else str(ps)
            parts.append(f"【战力体系与世界规则】\n{ps_str[:1500]}")

    if characters:
        char_lines = []
        for c in characters[:20]:
            status_note = f"状态:{c['status']}"
            if c.get("death_chapter") is not None:
                status_note += f"(第{c['death_chapter']}章死亡)"
            extra = f" | {c['personality'][:60]}" if c.get("personality") else ""
            char_lines.append(f"- {c['name']}({c['role']}, {status_note}){extra}")
        parts.append("【核心角色档案】\n" + "\n".join(char_lines))

    curve_map = {c["chapter_number"]: c for c in pacing_curve}
    ch_lines: list[str] = []
    per_ch_budget = max(160, min(600, (max_chars - 3000) // max(1, len(chapters))))
    for ch in chapters:
        num = ch["chapter_number"]
        pc = curve_map.get(num, {})
        summary = ch["summary"]
        if not summary:
            head = ch["text"].strip()[: per_ch_budget // 2].replace("\n", " ")
            tail = ch["text"].strip()[-(per_ch_budget // 2) :].replace("\n", " ")
            summary = f"{head} ... {tail}" if len(ch["text"]) > per_ch_budget else head
        else:
            summary = summary[:per_ch_budget]
        ch_lines.append(
            f"第{num}章《{ch['title']}》(字数:{ch['word_count']}, 张力:{pc.get('tension_score', 0)}, 钩子:{pc.get('hook_score', 0)}): {summary}"
        )
    parts.append("【全卷章节脉络】\n" + "\n".join(ch_lines))
    return "\n\n".join(parts)[:max_chars]


def _extract_score_0_to_4(ans: dict[str, Any]) -> float:
    """Parse d1-2B score answer normalized onto 0.0 .. 4.0."""
    if not isinstance(ans, dict):
        return 2.0
    raw_probs = ans.get("probabilities")
    legend = ans.get("legend") or {}
    if isinstance(raw_probs, dict) and raw_probs:
        is_zero_based = "0" in raw_probs or "0" in legend
        total_p = 0.0
        weighted = 0.0
        for i in range(5):
            k = str(i if is_zero_based else i + 1)
            p = max(0.0, float(raw_probs.get(k, 0.0)))
            weighted += i * p
            total_p += p
        if total_p > 0:
            return max(0.0, min(4.0, weighted / total_p))
    if "score" in ans and ans["score"] is not None:
        val = float(ans["score"])
        is_one_based = bool(legend) and "0" not in legend and "1" in legend
        if is_one_based or val > 4.0:
            val -= 1.0
        return max(0.0, min(4.0, val))
    if "expected_score" in ans and ans["expected_score"] is not None:
        return max(0.0, min(4.0, float(ans["expected_score"])))
    return 2.0


def _run_d1_volume_audit(
    novel_data: dict[str, Any],
    chapters: list[dict[str, Any]],
    pacing_curve: list[dict[str, Any]],
    characters: list[dict[str, Any]],
    *,
    decision_gate: Any | None = None,
    use_decision_gate: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run optional single-pass 128K d1-2B whole-volume audit. Never raises."""
    gate = decision_gate
    if gate is None and use_decision_gate:
        try:
            from src.novel.services.decision_gate import load_configured_decision_gate

            gate = load_configured_decision_gate()
        except Exception as exc:
            log.debug("Failed to load configured DecisionGate: %s", exc)
            gate = None

    if gate is None or not chapters:
        return {"used": False, "latency_ms": 0.0, "scores": {}}, []

    digest = _build_volume_digest(novel_data, chapters, pacing_curve, characters)
    questions: dict[str, dict[str, Any]] = {
        "pacing_engaging": {
            "type": "noul",
            "instructions": "整卷节奏是否张弛有度、高潮推进清晰？",
        },
        "power_consistent": {
            "type": "noul",
            "instructions": "全卷战力体系与世界规则是否前后一致、无突然战力崩坏？",
        },
        "character_coherent": {
            "type": "noul",
            "instructions": "核心人物动机与性格在跨章推进中是否连贯不OOC？",
        },
        "volume_quality": {
            "type": "score",
            "instructions": "整卷综合可读性与追读黏性评级",
            "criteria": [
                "0分：结构松散或严重崩坏",
                "1分：节奏拖沓、漏洞较多",
                "2分：中规中矩、记忆点不足",
                "3分：流畅抓人、追读黏性强",
                "4分：精品水准、高潮迭起",
            ],
        },
    }

    try:
        answers, latency_ms = gate.evaluate(digest, questions)
    except Exception as exc:
        log.warning("128K d1-2B volume audit failed (safe fallback): %s", exc)
        return {"used": False, "latency_ms": 0.0, "scores": {}, "error": str(exc)}, []

    if not isinstance(answers, dict):
        return {"used": False, "latency_ms": 0.0, "scores": {}}, []

    p_pacing = max(0.0, min(1.0, float((answers.get("pacing_engaging") or {}).get("noul", 0.5))))
    p_power = max(0.0, min(1.0, float((answers.get("power_consistent") or {}).get("noul", 0.5))))
    p_char = max(0.0, min(1.0, float((answers.get("character_coherent") or {}).get("noul", 0.5))))
    v_quality = _extract_score_0_to_4(answers.get("volume_quality") or {})

    d1_info = {
        "used": True,
        "latency_ms": round(float(latency_ms), 1),
        "scores": {
            "pacing_engaging": round(p_pacing, 4),
            "power_consistent": round(p_power, 4),
            "character_coherent": round(p_char, 4),
            "volume_quality": round(v_quality, 3),
        },
    }

    alerts: list[dict[str, Any]] = []
    ch_nums = [c["chapter_number"] for c in chapters]

    if p_pacing < 0.45:
        alerts.append({
            "type": "d1_pacing",
            "severity": "medium",
            "chapter_number": ch_nums[0],
            "chapters": ch_nums,
            "title": "全卷节奏推进乏力（d1-2B 128K 审计预警）",
            "message": f"128K 整卷节奏判定 P(张弛有度)={p_pacing:.2f}（低于阈值 0.45），高潮梯度不够清晰。",
            "suggestion": "梳理本卷中后段主线节点，压缩过渡章节并在卷中安排一次阶段性大高潮。",
        })
    if p_power < 0.45:
        alerts.append({
            "type": "d1_power_consistency",
            "severity": "high",
            "chapter_number": ch_nums[0],
            "chapters": ch_nums,
            "title": "战力体系或世界规则疑似崩坏（d1-2B 128K 审计预警）",
            "message": f"128K 全卷规则一致性判定 P(一致)={p_power:.2f}（低于阈值 0.45），疑似存在越级战力跳跃或设定矛盾。",
            "suggestion": "核对跨章境界/战力表现与世界规则，补充代价、铺垫或修正冲突段落。",
        })
    if p_char < 0.45:
        alerts.append({
            "type": "d1_character_coherence",
            "severity": "high",
            "chapter_number": ch_nums[0],
            "chapters": ch_nums,
            "title": "核心人物动机或性格跨章漂移（d1-2B 128K 审计预警）",
            "message": f"128K 人物连贯性判定 P(不OOC)={p_char:.2f}（低于阈值 0.45），存在跨章人设割裂风险。",
            "suggestion": "回看核心角色各章决策动机，补足情绪转折铺垫以维持人设统一。",
        })
    if (v_quality / 4.0) < 0.45:
        alerts.append({
            "type": "d1_volume_quality",
            "severity": "medium",
            "chapter_number": ch_nums[0],
            "chapters": ch_nums,
            "title": "整卷综合追读黏性偏低（d1-2B 128K 评级预警）",
            "message": f"128K 整卷综合可读性评级 {v_quality:.2f}/4.0，整体追读驱动力有待加强。",
            "suggestion": "优先强化前三章开篇钩子与各章末尾悬念，并加快主线核心冲突兑现速度。",
        })

    return d1_info, alerts


# ---------------------------------------------------------------------------
# Unfulfilled Foreshadowing & Narrative Debts Aggregation
# ---------------------------------------------------------------------------


_DEBT_WRAPPER_PREFIX_RE = re.compile(
    r"^(?:\[[^\]]+\]\s*|(?:应兑现的叙事债务未体现|未兑现伏笔|未回收伏笔|叙事债|伏笔未回收)[:：]\s*)+"
)
_DEBT_NORM_PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:'\"“”‘’()（）【】\[\]《》—\-_…·]+")


def _normalize_debt_dedup_key(desc: str) -> str:
    """Normalize debt description for semantic deduplication across wrappers/punctuation/whitespace."""
    stripped = _DEBT_WRAPPER_PREFIX_RE.sub("", str(desc or "").strip()).strip()
    base = stripped or str(desc or "").strip()
    norm = _DEBT_NORM_PUNCT_RE.sub("", base).lower()
    return norm[:80]


def _normalize_urgency(raw_urgency: Any, status: str) -> str:
    low = str(raw_urgency or "").strip().lower()
    if low in {"high", "urgent", "critical", "must_pay_next", "高", "紧急"} or status == "overdue":
        return "high"
    if low in {"low", "long_tail_payoff", "低"}:
        return "low"
    return "medium"


def _aggregate_unfulfilled_debts(
    novel_dir: Path,
    novel_data: dict[str, Any],
) -> list[dict[str, Any]]:
    raw_items: list[tuple[str, dict[str, Any]]] = []

    for key in ("narrative_debts", "obligations", "foreshadowing", "foreshadowings", "outline_level_issues"):
        vals = novel_data.get(key)
        if isinstance(vals, list):
            for idx, item in enumerate(vals):
                if isinstance(item, dict):
                    raw_items.append((f"novel.json:{key}", item))
                elif isinstance(item, str) and item.strip():
                    raw_items.append((
                        f"novel.json:{key}",
                        {"id": f"{key}_{idx + 1}", "description": item.strip(), "status": "open"},
                    ))

    # Check debts.json fallback file if present
    debts_json = Path(novel_dir) / "debts.json"
    if debts_json.is_file():
        try:
            loaded = json.loads(debts_json.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                for item in loaded:
                    if isinstance(item, dict):
                        raw_items.append(("debts.json", item))
        except Exception as exc:
            log.debug("Failed to read debts.json: %s", exc)

    # Optional LedgerStore aggregation if memory.db or graph.json exists
    db_path = Path(novel_dir) / "memory.db"
    graph_path = Path(novel_dir) / "graph.json"
    if db_path.is_file() or graph_path.is_file():
        db = None
        try:
            from src.novel.services.ledger_store import LedgerStore

            kg = None
            if db_path.is_file():
                from src.novel.storage.structured_db import StructuredDB

                db = StructuredDB(db_path)
            if graph_path.is_file():
                from src.novel.storage.knowledge_graph import KnowledgeGraph

                kg = KnowledgeGraph.load(str(graph_path))

            ledger = LedgerStore(project_path=novel_dir, db=db, kg=kg, novel_data=novel_data)
            for debt in ledger.list_debts():
                if isinstance(debt, dict):
                    raw_items.append(("ledger_store:debts", debt))
            for fs in ledger.list_foreshadowings(status="pending"):
                if isinstance(fs, dict):
                    raw_items.append(("ledger_store:foreshadowing", fs))
        except Exception as exc:
            log.debug("Optional LedgerStore read skipped: %s", exc)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    seen: set[str] = set()
    results: list[dict[str, Any]] = []

    for idx, (source, item) in enumerate(raw_items, start=1):
        status = str(item.get("status") or "pending").strip().lower()
        if status in _RESOLVED_DEBT_STATUSES or item.get("fulfilled") is True or item.get("resolved") is True:
            continue

        desc = str(
            item.get("description")
            or item.get("content")
            or item.get("summary")
            or item.get("reason")
            or item.get("title")
            or ""
        ).strip()
        if not desc:
            continue

        item_id = str(
            item.get("id")
            or item.get("debt_id")
            or item.get("foreshadowing_id")
            or item.get("node_id")
            or f"debt_{idx}"
        ).strip()

        raw_src_ch = (
            item.get("source_chapter")
            if item.get("source_chapter") is not None
            else item.get("planted_chapter", item.get("chapter_number"))
        )
        src_ch: int | None = None
        if raw_src_ch is not None:
            try:
                src_ch = int(raw_src_ch)
            except (TypeError, ValueError):
                src_ch = None

        dedup_key = _normalize_debt_dedup_key(desc)
        if not dedup_key or dedup_key in seen:
            continue
        seen.add(dedup_key)

        urgency = _normalize_urgency(
            item.get("urgency") or item.get("urgency_level") or item.get("severity") or item.get("debt_type"),
            status,
        )
        results.append({
            "id": item_id,
            "description": desc,
            "source_chapter": src_ch,
            "status": status or "pending",
            "urgency": urgency,
            "source": source,
        })

    urgency_rank = {"high": 0, "medium": 1, "low": 2}
    results.sort(key=lambda d: (urgency_rank.get(d["urgency"], 1), d["source_chapter"] or 9999))
    return results


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load_cached_volume_audit(novel_dir: Path) -> dict[str, Any] | None:
    """Load previously persisted ``volume_health_audit.json`` if present."""
    path = Path(novel_dir) / AUDIT_FILENAME
    if not path.is_file():
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception as exc:
        log.warning("Failed to load cached volume audit %s: %s", path, exc)
        return None


def run_volume_health_audit(
    novel_dir: Path,
    *,
    start_chapter: int = 1,
    end_chapter: int | None = None,
    decision_gate: Any | None = None,
    use_decision_gate: bool = True,
) -> dict[str, Any]:
    """Run a comprehensive volume-level 128K health audit and persist atomically."""
    novel_dir = Path(novel_dir)
    novel_data = load_novel_data(novel_dir)
    novel_id = str(novel_data.get("novel_id") or novel_dir.name)
    novel_title = str(novel_data.get("title") or novel_id)

    chapters = load_written_chapters(
        novel_dir,
        novel_data,
        start_chapter=start_chapter,
        end_chapter=end_chapter,
    )
    unfulfilled_debts = _aggregate_unfulfilled_debts(novel_dir, novel_data)
    audited_at = datetime.now(timezone.utc).isoformat()

    if not chapters:
        empty_report: dict[str, Any] = {
            "novel_id": novel_id,
            "title": novel_title,
            "chapter_range": {"start": start_chapter, "end": end_chapter},
            "chapters_audited": 0,
            "total_words": 0,
            "health_score": 0.0,
            "pacing_curve": [],
            "missing_characters": [],
            "consistency_alerts": [],
            "unfulfilled_debts": unfulfilled_debts,
            "d1_audit": {"used": False, "latency_ms": 0.0, "scores": {}},
            "recommendations": ["当前范围内暂无已写章节，请先完成章节创作后再执行卷级健康体检。"],
            "audited_at": audited_at,
        }
        atomic_write_json(novel_dir / AUDIT_FILENAME, empty_report)
        return empty_report

    characters = _normalize_characters(novel_data)

    # 1. Per-chapter pacing & tension curve
    pacing_curve: list[dict[str, Any]] = []
    char_appearances: dict[str, list[int]] = {c["name"]: [] for c in characters}

    for ch in chapters:
        ch_num = ch["chapter_number"]
        text = ch["text"]
        active_chars: list[str] = []
        for c in characters:
            if _character_matches_text(c, text):
                active_chars.append(c["name"])
                char_appearances[c["name"]].append(ch_num)

        ai_tics = detect_ai_minimalist_tics(text, max_allowed=0)
        pacing_curve.append({
            "chapter_number": ch_num,
            "title": ch["title"],
            "word_count": ch["word_count"],
            "dialogue_ratio": compute_dialogue_ratio(text),
            "tension_score": compute_tension_score(text),
            "hook_score": compute_hook_score(text),
            "ai_tic_count": len(ai_tics),
            "active_characters": active_chars,
        })

    # 2. Supporting character dropout alerts
    max_ch = chapters[-1]["chapter_number"]
    missing_characters: list[dict[str, Any]] = []
    for c in characters:
        if _is_deceased(c):
            continue
        name = c["name"]
        role = c["role"]
        apps = sorted(char_appearances.get(name) or [])
        count = len(apps)
        first_ch = apps[0] if apps else None
        last_ch = apps[-1] if apps else None
        absent_since_last = (max_ch - last_ch) if last_ch is not None else len(chapters)

        internal_gaps = [apps[i] - apps[i - 1] - 1 for i in range(1, len(apps))]
        max_gap = max([absent_since_last, *internal_gaps]) if apps else len(chapters)

        flagged = False
        reason = ""
        if last_ch is not None and absent_since_last >= 4:
            flagged = True
            reason = f"角色「{name}」自第 {last_ch} 章后再未出场，已连续缺席 {absent_since_last} 章"
        elif count == 0 and len(chapters) >= 5:
            flagged = True
            reason = f"角色「{name}」在本卷（共 {len(chapters)} 章）中从未出场"

        if flagged:
            severity = (
                "high"
                if (_is_core_role(role) or absent_since_last >= 6)
                else "medium"
            )
            missing_characters.append({
                "name": name,
                "role": role,
                "first_chapter": first_ch,
                "last_chapter": last_ch,
                "appearances_count": count,
                "absent_since_last": absent_since_last,
                "max_gap": max_gap,
                "severity": severity,
                "message": reason,
            })

    sev_rank = {"high": 0, "medium": 1, "low": 2}
    missing_characters.sort(
        key=lambda m: (sev_rank.get(m["severity"], 1), -int(m["absent_since_last"]))
    )

    # 3. Deterministic consistency & pacing alerts
    consistency_alerts: list[dict[str, Any]] = []
    consistency_alerts.extend(_detect_deceased_resurrections(chapters, characters))
    consistency_alerts.extend(_detect_flat_pacing_streaks(pacing_curve))
    consistency_alerts.extend(_detect_ai_flavor_spikes(pacing_curve))

    # 4. Optional 128K d1-2B whole-volume audit (single forward pass)
    d1_audit, d1_alerts = _run_d1_volume_audit(
        novel_data,
        chapters,
        pacing_curve,
        characters,
        decision_gate=decision_gate,
        use_decision_gate=use_decision_gate,
    )
    consistency_alerts.extend(d1_alerts)

    # Apply subtle d1-2B calibration to per-chapter tension & hook scores when available
    if d1_audit.get("used"):
        d1_scores = d1_audit.get("scores") or {}
        pacing_delta = (float(d1_scores.get("pacing_engaging", 0.5)) - 0.5) * 10.0
        quality_delta = ((float(d1_scores.get("volume_quality", 2.0)) / 4.0) - 0.5) * 10.0
        for point in pacing_curve:
            point["tension_score"] = round(
                max(0.0, min(100.0, float(point["tension_score"]) + pacing_delta)), 1
            )
            point["hook_score"] = round(
                max(0.0, min(100.0, float(point["hook_score"]) + quality_delta)), 1
            )

    consistency_alerts.sort(
        key=lambda a: (sev_rank.get(a.get("severity", "medium"), 1), a.get("chapter_number") or 0)
    )

    # 5. Compute Overall Health Score (0 - 100) with per-category caps
    avg_tension = sum(p["tension_score"] for p in pacing_curve) / len(pacing_curve)
    avg_hook = sum(p["hook_score"] for p in pacing_curve) / len(pacing_curve)
    avg_tics = sum(p["ai_tic_count"] for p in pacing_curve) / len(pacing_curve)

    score = 92.0
    if avg_tension < 35.0:
        score -= (35.0 - avg_tension) * 0.45
    if avg_hook < 48.0:
        score -= (48.0 - avg_hook) * 0.35

    avg_tic_penalty = min(12.0, (avg_tics - 2.0) * 3.0) if avg_tics > 2.0 else 0.0

    cat_penalties: dict[str, float] = {
        "deceased_resurrection": 0.0,
        "d1_critical": 0.0,
        "flat_pacing_streak": 0.0,
        "ai_flavor_spike": 0.0,
        "other": 0.0,
    }
    for alert in consistency_alerts:
        atype = str(alert.get("type") or "")
        if atype == "deceased_resurrection":
            cat_penalties["deceased_resurrection"] += 14.0
        elif atype in {"d1_power_consistency", "d1_character_coherence"}:
            cat_penalties["d1_critical"] += 10.0
        elif atype == "flat_pacing_streak":
            cat_penalties["flat_pacing_streak"] += 6.0
        elif atype == "ai_flavor_spike":
            cat_penalties["ai_flavor_spike"] += 3.0
        else:
            cat_penalties["other"] += 4.0

    # Combine average AI-tic deduction and per-chapter ai_flavor_spike under a single -15.0 cap
    ai_spike_penalty = min(12.0, cat_penalties["ai_flavor_spike"])
    score -= min(15.0, avg_tic_penalty + ai_spike_penalty)
    score -= min(28.0, cat_penalties["deceased_resurrection"])
    score -= min(20.0, cat_penalties["d1_critical"])
    score -= min(12.0, cat_penalties["flat_pacing_streak"])
    score -= min(12.0, cat_penalties["other"])

    missing_penalty = sum(
        7.0 if mc["severity"] == "high" else 3.5 for mc in missing_characters
    )
    score -= min(14.0, missing_penalty)

    high_debts = sum(1 for d in unfulfilled_debts if d["urgency"] == "high")
    other_debts = len(unfulfilled_debts) - high_debts
    score -= min(12.0, high_debts * 3.5 + other_debts * 1.0)

    if d1_audit.get("used"):
        v_q_pct = (float((d1_audit.get("scores") or {}).get("volume_quality", 2.0)) / 4.0) * 100.0
        score = score * 0.8 + v_q_pct * 0.2

    health_score = round(max(0.0, min(100.0, score)), 1)

    # 6. Actionable recommendations
    recommendations: list[str] = []
    resurrection_alerts = [a for a in consistency_alerts if a["type"] == "deceased_resurrection"]
    if resurrection_alerts:
        names = "、".join(dict.fromkeys(str(a.get("character", "")) for a in resurrection_alerts))
        recommendations.append(f"【最高优先】修复已故角色穿帮：{names} 在死亡章节后再次出场，请核对并修改对应段落。")

    flat_alerts = [a for a in consistency_alerts if a["type"] == "flat_pacing_streak"]
    if flat_alerts:
        recommendations.append(
            f"【节奏拉升】存在 {len(flat_alerts)} 段连续平淡章节（{flat_alerts[0]['title']}），建议插入冲突事件或危机转折。"
        )

    if missing_characters:
        top_missing = "、".join(m["name"] for m in missing_characters[:3])
        recommendations.append(
            f"【配角召回】{top_missing} 已连续多章掉线，建议在后续 1–2 章安排返场或交代动向。"
        )

    ai_alerts = [a for a in consistency_alerts if a["type"] == "ai_flavor_spike"]
    if ai_alerts:
        chs = "、".join(f"第{a['chapter_number']}章" for a in ai_alerts[:3])
        recommendations.append(
            f"【文风去AI味】{chs} AI 否定排比/电报体偏高，建议运行 LineEditor 或黄金三章精修。"
        )

    if unfulfilled_debts:
        recommendations.append(
            f"【叙事债回收】当前共有 {len(unfulfilled_debts)} 条未兑现伏笔/叙事债（其中高优先 {high_debts} 条），建议在卷末前安排回收。"
        )

    if avg_hook < 52.0:
        recommendations.append(
            f"【章末钩子】本卷平均章末钩子得分 {avg_hook:.1f}，建议减少平淡收尾，强化未决悬念与反转切出。"
        )

    if not recommendations:
        recommendations.append("本卷整体节奏、人物出场与设定一致性表现良好，可继续按当前节奏推进或开启下卷规划。")

    report: dict[str, Any] = {
        "novel_id": novel_id,
        "title": novel_title,
        "chapter_range": {
            "start": chapters[0]["chapter_number"],
            "end": chapters[-1]["chapter_number"],
        },
        "chapters_audited": len(chapters),
        "total_words": sum(c["word_count"] for c in chapters),
        "health_score": health_score,
        "pacing_curve": pacing_curve,
        "missing_characters": missing_characters,
        "consistency_alerts": consistency_alerts,
        "unfulfilled_debts": unfulfilled_debts,
        "d1_audit": d1_audit,
        "recommendations": recommendations,
        "audited_at": audited_at,
    }

    atomic_write_json(novel_dir / AUDIT_FILENAME, report)
    return report


__all__ = [
    "AUDIT_FILENAME",
    "atomic_write_json",
    "compute_dialogue_ratio",
    "compute_hook_score",
    "compute_tension_score",
    "count_words",
    "load_cached_volume_audit",
    "load_novel_data",
    "load_written_chapters",
    "run_volume_health_audit",
]
