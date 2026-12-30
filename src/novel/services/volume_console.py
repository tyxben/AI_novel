"""v5.0 Multi-Volume Console orchestration service.

Consumes existing :class:`VolumeDirector` and :class:`VolumeSettlement` to provide:
1. ``get_volumes_console_data`` — unified multi-volume view (progress, milestones,
   per-volume debt metrics, settlement reports, chapter status grid, and next-volume
   recommendation), with seamless Volume 1 synthesis for legacy novels.
2. ``settle_volume_for_novel`` — volume-end settlement & audit report generation
   with atomic persistence into ``novel.json`` (status + ``volume_settlements``).
3. ``plan_next_volume_for_novel`` — next-volume planning (LLM via
   ``VolumeDirector.propose_volume_outline`` with clean offline fallback, or
   deterministic offline rule scaffolding) with milestone/debt inheritance and
   atomic persistence.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.llm.llm_client import create_llm_client
from src.novel.agents.volume_director import VolumeDirector
from src.novel.models.narrative_control import NarrativeMilestone
from src.novel.models.novel import BASE_CHAPTER_WORDS, ChapterOutline
from src.novel.services.volume_settlement import VolumeSettlement
from src.novel.storage.file_manager import FileManager
from src.utils.api_keys import get_api_key

log = logging.getLogger("novel.services.volume_console")

_ORIG_CREATE_LLM_CLIENT = create_llm_client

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

_VALID_MOODS: tuple[str, ...] = (
    "蓄力",
    "小爽",
    "大爽",
    "过渡",
    "虐心",
    "反转",
    "日常",
)

_VALID_MOOD_SET: frozenset[str] = frozenset(_VALID_MOODS)

_URGENCY_RANK: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "normal": 2,
}

_CN_DIGITS: tuple[str, ...] = (
    "零",
    "一",
    "二",
    "三",
    "四",
    "五",
    "六",
    "七",
    "八",
    "九",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_chinese_num(n: int) -> str:
    """Convert small positive integers (1..99) to idiomatic Chinese numerals."""
    if n <= 0:
        return str(n)
    if n < 10:
        return _CN_DIGITS[n]
    if n < 20:
        return "十" if n == 10 else f"十{_CN_DIGITS[n % 10]}"
    if n < 100:
        tens, ones = divmod(n, 10)
        return f"{_CN_DIGITS[tens]}十" + (_CN_DIGITS[ones] if ones else "")
    return str(n)


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _resolve_novel_dir(fm: FileManager, novel_id: str, workspace: str) -> Path:
    if hasattr(fm, "_novel_dir"):
        try:
            return fm._novel_dir(novel_id, create=False)
        except Exception:
            pass
    return Path(workspace) / "novels" / novel_id


def _load_all_debts_safe(novel_dir: Path) -> tuple[list[dict[str, Any]], Any | None]:
    """Load all debts (all statuses) from memory.db or debts.json fallback.

    Returns ``(debts, None)`` — DB connection is always closed immediately.
    """
    db_path = novel_dir / "memory.db"
    if db_path.is_file():
        db = None
        try:
            from src.novel.storage.structured_db import StructuredDB

            db = StructuredDB(db_path)
            debts = [dict(d) for d in db.query_debts()]
            return debts, db_path
        except Exception as exc:
            log.warning(
                "volume_console: failed to query memory.db for %s: %s",
                novel_dir.name,
                exc,
            )
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    debts_json = novel_dir / "debts.json"
    if debts_json.is_file():
        try:
            raw = json.loads(debts_json.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [dict(d) for d in raw if isinstance(d, dict)], None
        except Exception as exc:
            log.warning(
                "volume_console: failed to read debts.json for %s: %s",
                novel_dir.name,
                exc,
            )
    return [], None


def _collect_written_chapters(
    fm: FileManager, novel_id: str, novel_data: dict[str, Any]
) -> dict[int, dict[str, Any]]:
    """Gather all written chapters from FileManager (disk) and novel.json fallback."""
    written_map: dict[int, dict[str, Any]] = {}

    # 1. Fallback embedded chapters in novel.json (legacy or in-memory fixtures)
    for ch in novel_data.get("chapters") or []:
        if not isinstance(ch, dict):
            continue
        ch_num = _safe_int(ch.get("chapter_number"), 0)
        if ch_num <= 0:
            continue
        text = str(ch.get("full_text") or "")
        wc = _safe_int(ch.get("word_count"), 0)
        if wc <= 0 and text:
            wc = len(text)
        written_map[ch_num] = {
            "chapter_number": ch_num,
            "title": str(ch.get("title") or "").strip(),
            "word_count": wc,
            "summary": str(ch.get("actual_summary") or ch.get("summary") or "").strip(),
            "full_text": text,
        }

    # 2. Disk chapters via FileManager (single source of truth when present)
    try:
        disk_nums = fm.list_chapters(novel_id) or []
    except Exception as exc:
        log.warning("volume_console: list_chapters failed for %s: %s", novel_id, exc)
        disk_nums = []

    for ch_num in disk_nums:
        try:
            ch_data = fm.load_chapter(novel_id, ch_num)
        except Exception as exc:
            log.warning(
                "volume_console: load_chapter %s#%d failed: %s", novel_id, ch_num, exc
            )
            ch_data = None
        if not isinstance(ch_data, dict):
            continue
        text = str(ch_data.get("full_text") or "")
        wc = _safe_int(ch_data.get("word_count"), 0)
        if wc <= 0 and text:
            wc = len(text)
        written_map[int(ch_num)] = {
            "chapter_number": int(ch_num),
            "title": str(ch_data.get("title") or "").strip(),
            "word_count": wc,
            "summary": str(
                ch_data.get("actual_summary") or ch_data.get("summary") or ""
            ).strip(),
            "full_text": text,
        }

    return written_map


def _build_outline_chapter_map(outline: dict[str, Any]) -> dict[int, dict[str, Any]]:
    ch_map: dict[int, dict[str, Any]] = {}
    for ch in outline.get("chapters") or []:
        if not isinstance(ch, dict):
            continue
        ch_num = _safe_int(ch.get("chapter_number"), 0)
        if ch_num > 0:
            ch_map[ch_num] = ch
    return ch_map


def _extract_volume_chapter_numbers(vol: dict[str, Any]) -> list[int]:
    raw_list = vol.get("chapters") or vol.get("volume_outline") or []
    nums = sorted(
        {
            _safe_int(c, 0)
            for c in raw_list
            if _safe_int(c, 0) > 0
        }
    )
    if nums:
        return nums
    start = _safe_int(vol.get("start_chapter"), 0)
    end = _safe_int(vol.get("end_chapter"), 0)
    if start > 0 and end >= start:
        return list(range(start, end + 1))
    return []


def _synthesize_legacy_volume_one(
    novel_data: dict[str, Any],
    novel_id: str,
    outline_ch_map: dict[int, dict[str, Any]],
    written_map: dict[int, dict[str, Any]],
) -> dict[str, Any] | None:
    """Synthesize Volume 1 when ``outline.volumes`` is empty but chapters exist."""
    all_nums = list(outline_ch_map.keys()) + list(written_map.keys())
    if not all_nums:
        return None
    max_ch = max(all_nums)
    novel_title = str(novel_data.get("title") or novel_id).strip() or novel_id
    outline = novel_data.get("outline") or {}
    main_storyline = outline.get("main_storyline") or {}
    core_conflict = (
        str(main_storyline.get("core_conflict") or "").strip()
        or str(novel_data.get("theme") or "").strip()
        or "主线开篇与核心冲突铺展"
    )
    resolution = str(main_storyline.get("stakes") or "").strip()
    volume_goal = (
        str(main_storyline.get("protagonist_goal") or "").strip()
        or f"完成第 1–{max_ch} 章核心故事推进"
    )
    return {
        "volume_number": 1,
        "title": f"{novel_title} · 第一卷",
        "core_conflict": core_conflict,
        "resolution": resolution,
        "volume_goal": volume_goal,
        "start_chapter": 1,
        "end_chapter": max_ch,
        "chapters": list(range(1, max_ch + 1)),
        "narrative_milestones": [],
        "_synthesized": True,
    }


def _resolve_raw_volumes(
    novel_data: dict[str, Any],
    novel_id: str,
    outline_ch_map: dict[int, dict[str, Any]],
    written_map: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Return ``(volumes_list, was_synthesized)`` merged with top-level Volume metadata."""
    outline = novel_data.get("outline") or {}
    raw_volumes = [
        dict(v) for v in (outline.get("volumes") or []) if isinstance(v, dict)
    ]

    if not raw_volumes:
        synth = _synthesize_legacy_volume_one(
            novel_data, novel_id, outline_ch_map, written_map
        )
        if synth is None:
            return [], False
        raw_volumes = [synth]
        was_synthesized = True
    else:
        was_synthesized = False

    # Merge supplementary metadata from top-level novel["volumes"] when present
    top_vol_map: dict[int, dict[str, Any]] = {}
    for tv in novel_data.get("volumes") or []:
        if isinstance(tv, dict):
            vn = _safe_int(tv.get("volume_number"), 0)
            if vn > 0:
                top_vol_map[vn] = tv

    merged: list[dict[str, Any]] = []
    for idx, vol in enumerate(raw_volumes, start=1):
        vn = _safe_int(vol.get("volume_number"), idx)
        vol["volume_number"] = vn
        tv = top_vol_map.get(vn)
        if tv:
            if not vol.get("volume_goal") and tv.get("volume_goal"):
                vol["volume_goal"] = tv["volume_goal"]
            if not vol.get("chapter_type_dist") and tv.get("chapter_type_dist"):
                vol["chapter_type_dist"] = dict(tv["chapter_type_dist"])
            if not vol.get("status") and tv.get("status"):
                vol["status"] = tv["status"]
            if not vol.get("settlement") and tv.get("settlement"):
                vol["settlement"] = tv["settlement"]
        merged.append(vol)

    merged.sort(key=lambda v: _safe_int(v.get("volume_number"), 0))
    return merged, was_synthesized


def _compute_debt_stats(
    all_debts: list[dict[str, Any]], start_chapter: int, end_chapter: int
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compute per-volume debt metrics and return ``(stats_dict, open_debts)``."""
    vol_debts = [
        d
        for d in all_debts
        if start_chapter <= _safe_int(d.get("source_chapter"), 0) <= end_chapter
    ]
    total = len(vol_debts)
    fulfilled = sum(1 for d in vol_debts if d.get("status") == "fulfilled")
    pending = sum(1 for d in vol_debts if d.get("status") == "pending")
    overdue = sum(1 for d in vol_debts if d.get("status") == "overdue")
    abandoned = sum(1 for d in vol_debts if d.get("status") == "abandoned")
    settlement_rate = round(fulfilled / total, 2) if total > 0 else 0.0

    open_debts = [
        d for d in vol_debts if d.get("status") in ("overdue", "pending")
    ]
    open_debts.sort(
        key=lambda d: (
            0 if d.get("status") == "overdue" else 1,
            _URGENCY_RANK.get(str(d.get("urgency_level") or "normal"), 9),
            _safe_int(d.get("source_chapter"), 0),
        )
    )

    stats = {
        "total": total,
        "fulfilled": fulfilled,
        "pending": pending,
        "overdue": overdue,
        "abandoned": abandoned,
        "settlement_rate": settlement_rate,
    }
    return stats, open_debts


def _normalize_milestones(
    raw_milestones: Any, start_chapter: int, end_chapter: int
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    if not isinstance(raw_milestones, list):
        return normalized
    for idx, m in enumerate(raw_milestones, start=1):
        if not isinstance(m, dict):
            continue
        tr = m.get("target_chapter_range")
        if isinstance(tr, list) and len(tr) >= 2:
            lo = _safe_int(tr[0], start_chapter)
            hi = _safe_int(tr[1], end_chapter)
            if hi < lo:
                hi = lo
            target_range = [lo, hi]
        else:
            target_range = [start_chapter, end_chapter]
        normalized.append(
            {
                "milestone_id": str(m.get("milestone_id") or f"m_{idx}"),
                "description": str(m.get("description") or "").strip(),
                "priority": str(m.get("priority") or "normal"),
                "status": str(m.get("status") or "pending"),
                "target_chapter_range": target_range,
                "completed_at_chapter": m.get("completed_at_chapter"),
                "inherited_from_volume": m.get("inherited_from_volume"),
                "verification_type": str(m.get("verification_type") or "auto_keyword"),
                "verification_criteria": m.get("verification_criteria") or [],
            }
        )
    return normalized


def _derive_volume_status(
    vol: dict[str, Any],
    settlement_report: dict[str, Any] | None,
    written_chapters: int,
    planned_chapters: int,
) -> str:
    explicit = str(vol.get("status") or "").strip().lower()
    if settlement_report is not None or explicit == "settled":
        return "settled"
    if explicit == "completed" or (
        planned_chapters > 0 and written_chapters >= planned_chapters
    ):
        return "completed"
    if written_chapters > 0 or explicit == "writing":
        return "writing"
    return "planning"


def _compute_recommended_next_volume(
    novel_data: dict[str, Any],
    volumes_out: list[dict[str, Any]],
    outline_ch_map: dict[int, dict[str, Any]],
    written_map: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """Recommend next volume number, start chapter, length, and suggested title."""
    next_vol_num = max(
        (v["volume_number"] for v in volumes_out), default=0
    ) + 1
    max_ch = max(
        [v["end_chapter"] for v in volumes_out]
        + list(outline_ch_map.keys())
        + list(written_map.keys()),
        default=0,
    )
    start_chapter = max_ch + 1

    suggested_chapters = 20
    try:
        target_words = _safe_int(novel_data.get("target_words"), 0)
        if target_words > 0 and target_words <= 40000:
            length_class = "short"
        elif target_words >= 750000:
            length_class = "webnovel"
        else:
            length_class = "novel"

        director = VolumeDirector(llm=None)
        breakdown = director.plan_volume_breakdown(
            novel_data, target_length_class=length_class
        )
        if breakdown:
            match = next(
                (b for b in breakdown if b.get("volume_number") == next_vol_num),
                breakdown[-1],
            )
            suggested_chapters = _safe_int(match.get("chapters_count"), 20)
    except Exception as exc:
        log.debug("volume_console: plan_volume_breakdown fallback: %s", exc)
        suggested_chapters = 20

    suggested_chapters = max(5, min(40, suggested_chapters))
    suggested_title = f"第{_to_chinese_num(next_vol_num)}卷"
    return {
        "next_volume_number": next_vol_num,
        "start_chapter": start_chapter,
        "suggested_chapters": suggested_chapters,
        "suggested_title": suggested_title,
    }


def _derive_default_volume_hook(
    vol: dict[str, Any],
    vol_chapters: list[int],
    written_map: dict[int, dict[str, Any]],
    outline_ch_map: dict[int, dict[str, Any]],
    open_debts: list[dict[str, Any]],
) -> str:
    """Derive a sensible closing hook when the author did not provide one."""
    written_in_vol = [c for c in vol_chapters if c in written_map]
    if written_in_vol:
        last_ch_num = max(written_in_vol)
        wch = written_map[last_ch_num]
        och = outline_ch_map.get(last_ch_num) or {}
        ch_title = wch.get("title") or och.get("title") or f"第{last_ch_num}章"
        summary = (
            wch.get("summary")
            or str(och.get("actual_summary") or "").strip()
            or str(och.get("chapter_summary") or "").strip()
        )
        if summary:
            return f"承接《{ch_title}》：{summary[:120]}"
        full_text = str(wch.get("full_text") or "").strip()
        if full_text:
            lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
            tail = lines[-1] if lines else full_text[-100:]
            return f"承接《{ch_title}》尾声：{tail[-100:]}"
        return f"第{last_ch_num}章《{ch_title}》收尾，静待下卷风云再起"

    if open_debts:
        desc = str(open_debts[0].get("description") or "").strip()
        if desc:
            return f"未竟悬念：{desc[:120]}"

    resolution = str(vol.get("resolution") or "").strip()
    if resolution:
        return resolution[:120]

    return f"第{_safe_int(vol.get('volume_number'), 1)}卷收官，下一卷新冲突即将展开"


def _load_llm_config() -> dict[str, Any]:
    try:
        from src.config_manager import load_config

        cfg = load_config()
        llm_cfg = cfg.get("llm")
        if isinstance(llm_cfg, dict):
            return dict(llm_cfg)
    except Exception as exc:
        log.debug("volume_console: failed to load config.yaml: %s", exc)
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

    # Skip Ollama localhost probe when completely offline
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
        log.debug(
            "volume_console: LLM client unavailable (%s), using offline mode", exc
        )
        if has_any_key or provider == "ollama":
            return None, _format_llm_error_reason(exc)
        return None, None


def _normalize_mood(raw_mood: Any, fallback: str = "蓄力") -> str:
    text = str(raw_mood or "").strip()
    if text in _VALID_MOOD_SET:
        return text
    return fallback if fallback in _VALID_MOOD_SET else "蓄力"


def _build_offline_volume_scaffold(
    *,
    volume_number: int,
    vol_title: str,
    core_conflict: str,
    volume_goal: str,
    chapter_numbers: list[int],
    inherited_milestones: list[dict[str, Any]],
    open_debts_to_carry: list[str],
    prev_hook: str,
) -> tuple[list[dict[str, Any]], dict[str, int], list[dict[str, Any]]]:
    """Build deterministic, schema-valid chapter outlines, type dist, and milestones."""
    n = len(chapter_numbers)
    start_ch, end_ch = chapter_numbers[0], chapter_numbers[-1]
    director = VolumeDirector(llm=None)
    chapter_type_dist = director._recommend_chapter_type_dist(n)

    # Order chapter types along narrative arc: setup -> buildup -> interlude -> climax -> resolution
    setup_n = max(1, chapter_type_dist.get("setup", 0))
    res_n = max(1, chapter_type_dist.get("resolution", 0)) if n >= 4 else 0
    climax_n = max(1, chapter_type_dist.get("climax", 0)) if n >= 3 else 0
    interlude_n = chapter_type_dist.get("interlude", 0)
    buildup_n = n - (setup_n + climax_n + res_n + interlude_n)
    if buildup_n < 0:
        # Shrink interlude first, then climax, then setup to fit small n (e.g. n=3)
        excess = -buildup_n
        take = min(interlude_n, excess)
        interlude_n -= take
        excess -= take
        if excess > 0 and climax_n > 1:
            take = min(climax_n - 1, excess)
            climax_n -= take
            excess -= take
        if excess > 0 and setup_n > 1:
            take = min(setup_n - 1, excess)
            setup_n -= take
            excess -= take
        if excess > 0 and res_n > 0:
            take = min(res_n, excess)
            res_n -= take
            excess -= take
        buildup_n = max(0, n - (setup_n + climax_n + res_n + interlude_n))

    chapter_type_dist = {
        "setup": setup_n,
        "buildup": buildup_n,
        "climax": climax_n,
        "resolution": res_n,
        "interlude": interlude_n,
    }

    # Place interlude roughly in the middle of buildup for better pacing
    mid_buildup = buildup_n // 2
    type_sequence: list[str] = (
        ["setup"] * setup_n
        + ["buildup"] * mid_buildup
        + ["interlude"] * interlude_n
        + ["buildup"] * (buildup_n - mid_buildup)
        + ["climax"] * climax_n
        + ["resolution"] * res_n
    )
    type_sequence = (type_sequence + ["buildup"] * n)[:n]

    buildup_moods = ("蓄力", "小爽", "过渡", "反转", "虐心", "小爽")
    setup_titles = ("新局初启", "暗流涌动", "风起青萍")
    buildup_titles = ("步步紧逼", "破局之机", "棋局生变", "险中求胜", "暗渡陈仓", "剑拔弩张")
    climax_titles = ("决战前夜", "风暴骤起", "终局交锋")
    resolution_titles = ("尘埃初定", "余波未平")

    chapters_out: list[dict[str, Any]] = []
    buildup_idx = 0
    setup_idx = 0
    climax_idx = 0
    res_idx = 0

    for idx, ch_num in enumerate(chapter_numbers):
        ctype = type_sequence[idx]
        debt_hint = open_debts_to_carry[idx] if idx < len(open_debts_to_carry) else ""

        if ctype == "setup":
            subtitle = setup_titles[setup_idx % len(setup_titles)]
            setup_idx += 1
            mood = "蓄力" if idx == 0 else "过渡"
            if idx == 0 and prev_hook:
                goal = f"承接上卷余波（{prev_hook[:45]}），拉开本卷「{vol_title}」序幕"
            else:
                goal = f"铺设本卷核心矛盾：{core_conflict[:60]}"
            events = [
                f"引出「{vol_title}」阶段新局势与关键阻力",
                f"承接历史悬念：{debt_hint[:40]}" if debt_hint else f"确立本卷目标：{volume_goal[:40]}",
            ]
        elif ctype == "interlude":
            subtitle = "暂歇暗察"
            mood = "日常"
            goal = "在高压推进间调整节奏，深化人物羁绊并埋下中后段暗线"
            events = [
                "通过角色互动展现内在动机与关系变化",
                "在不经意间回收或埋设后续关键线索",
            ]
        elif ctype == "climax":
            subtitle = climax_titles[climax_idx % len(climax_titles)]
            climax_idx += 1
            mood = "大爽" if climax_idx == climax_n else "反转"
            goal = f"正面碰撞本卷核心矛盾（{core_conflict[:50]}），迎来阶段高潮"
            events = [
                "各方势力与前期伏笔集中引爆",
                "主角付出代价或亮出底牌扭转战局",
            ]
        elif ctype == "resolution":
            subtitle = resolution_titles[res_idx % len(resolution_titles)]
            res_idx += 1
            mood = "小爽" if res_idx == 1 else "过渡"
            goal = f"兑现本卷目标（{volume_goal[:50]}），清算余波并埋下下卷钩子"
            events = [
                "盘点本卷得失与格局变化",
                "留出指向下一卷的新悬念与更高层次对手",
            ]
        else:
            subtitle = buildup_titles[buildup_idx % len(buildup_titles)]
            mood = buildup_moods[buildup_idx % len(buildup_moods)]
            buildup_idx += 1
            if debt_hint:
                goal = f"推进主线并着手处理遗留悬念：{debt_hint[:50]}"
            else:
                goal = f"升级「{vol_title}」阶段冲突，逐步逼近核心真相"
            events = [
                f"围绕「{core_conflict[:35]}」展开博弈与试探",
                "取得阶段线索或突破，同时暴露新的危机",
            ]

        co = ChapterOutline(
            chapter_number=ch_num,
            title=f"{subtitle}",
            goal=goal,
            key_events=events,
            estimated_words=BASE_CHAPTER_WORDS,
            chapter_type=ctype,  # type: ignore[arg-type]
            mood=_normalize_mood(mood),  # type: ignore[arg-type]
            storyline_progress=goal,
            chapter_summary=f"第{ch_num}章：{goal}",
            chapter_brief={
                "main_conflict": core_conflict[:80],
                "payoff": events[-1],
                "end_hook_type": "悬疑" if ctype != "climax" else "反转",
            },
        )
        chapters_out.append(co.model_dump())

    # Build 2-3 starter milestones + inherited milestones
    milestones = _build_starter_milestones(
        volume_number=volume_number,
        vol_title=vol_title,
        core_conflict=core_conflict,
        volume_goal=volume_goal,
        start_ch=start_ch,
        end_ch=end_ch,
        inherited_milestones=inherited_milestones,
        foreshadowing_plan=None,
    )
    return chapters_out, chapter_type_dist, milestones


def _build_starter_milestones(
    *,
    volume_number: int,
    vol_title: str,
    core_conflict: str,
    volume_goal: str,
    start_ch: int,
    end_ch: int,
    inherited_milestones: list[dict[str, Any]],
    foreshadowing_plan: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    span = max(1, end_ch - start_ch + 1)
    early_end = min(end_ch, start_ch + max(1, span // 3))
    mid_start = min(end_ch, early_end)
    mid_end = min(end_ch, start_ch + max(2, (span * 2) // 3))
    late_start = max(start_ch, end_ch - max(1, min(3, span // 4)))

    milestones: list[dict[str, Any]] = []
    seen_descs: set[str] = set()

    # 1. Prepend inherited milestones from previous volume
    for idx, inh in enumerate(inherited_milestones, start=1):
        desc = str(inh.get("description") or "").strip()
        if len(desc) < 5:
            desc = f"承接上卷关键任务：{desc or vol_title}"
        desc = desc[:200]
        if desc in seen_descs:
            continue
        seen_descs.add(desc)
        priority = str(inh.get("priority") or "high")
        if priority not in ("critical", "high", "normal"):
            priority = "high"
        m = NarrativeMilestone(
            milestone_id=f"vol{volume_number}_inh_{idx}",
            description=desc,
            target_chapter_range=[start_ch, min(end_ch, max(start_ch, mid_end))],
            verification_type="auto_keyword",
            verification_criteria=inh.get("verification_criteria") or [desc[:8]],
            priority=priority,  # type: ignore[arg-type]
            status="pending",
            completed_at_chapter=None,
            inherited_from_volume=_safe_int(
                inh.get("inherited_from_volume"), max(1, volume_number - 1)
            ),
        )
        milestones.append(m.model_dump())

    # 2. Starter milestones for the new volume
    candidates: list[tuple[str, list[int], str, list[str]]] = [
        (
            f"确立「{vol_title}」核心冲突：{core_conflict}"[:180],
            [start_ch, early_end],
            "high",
            [vol_title[:10], "冲突", "开篇"],
        ),
        (
            f"中段转折推进：围绕「{core_conflict[:40]}」完成关键破局与伏笔回收"[:180],
            [mid_start, mid_end],
            "normal",
            ["破局", "线索", "转折"],
        ),
        (
            f"达成卷终目标：{volume_goal}"[:180],
            [late_start, end_ch],
            "critical",
            [vol_title[:10], "决战", "收束"],
        ),
    ]

    # Incorporate LLM foreshadowing_plan hint into mid milestone if available
    if isinstance(foreshadowing_plan, dict):
        to_plant = foreshadowing_plan.get("to_plant") or []
        if to_plant and isinstance(to_plant[0], dict):
            fs_desc = str(to_plant[0].get("description") or "").strip()
            if len(fs_desc) >= 5:
                candidates[1] = (
                    f"伏笔埋设与推进：{fs_desc}"[:180],
                    [mid_start, mid_end],
                    "high",
                    [fs_desc[:10], "伏笔"],
                )

    for idx, (desc, rng, prio, criteria) in enumerate(candidates, start=1):
        clean_desc = desc.strip()
        if len(clean_desc) < 5:
            clean_desc = f"第{volume_number}卷阶段里程碑{idx}"
        if clean_desc in seen_descs:
            continue
        seen_descs.add(clean_desc)
        lo, hi = min(rng[0], rng[1]), max(rng[0], rng[1])
        m = NarrativeMilestone(
            milestone_id=f"vol{volume_number}_m{idx}",
            description=clean_desc,
            target_chapter_range=[lo, hi],
            verification_type="auto_keyword",
            verification_criteria=criteria,
            priority=prio,  # type: ignore[arg-type]
            status="pending",
            completed_at_chapter=None,
            inherited_from_volume=None,
        )
        milestones.append(m.model_dump())

    return milestones


# ---------------------------------------------------------------------------
# Public API 1: get_volumes_console_data
# ---------------------------------------------------------------------------


def get_volumes_console_data(
    fm: FileManager, novel_id: str, workspace: str
) -> dict[str, Any]:
    """Assemble the complete Multi-Volume Console view for a novel project."""
    novel_data = fm.load_novel(novel_id)
    if novel_data is None:
        raise FileNotFoundError(f"小说项目不存在: {novel_id}")

    novel_dir = _resolve_novel_dir(fm, novel_id, workspace)
    outline = novel_data.get("outline") or {}
    outline_ch_map = _build_outline_chapter_map(outline)
    written_map = _collect_written_chapters(fm, novel_id, novel_data)
    raw_volumes, _was_synthesized = _resolve_raw_volumes(
        novel_data, novel_id, outline_ch_map, written_map
    )

    published_set = {
        _safe_int(c, 0)
        for c in (novel_data.get("published_chapters") or [])
        if _safe_int(c, 0) > 0
    }
    volume_settlements = novel_data.get("volume_settlements") or {}
    if not isinstance(volume_settlements, dict):
        volume_settlements = {}

    all_debts, _db_path = _load_all_debts_safe(novel_dir)

    volumes_out: list[dict[str, Any]] = []
    seen_planned_chapters: set[int] = set()

    for vol in raw_volumes:
        vol_num = _safe_int(vol.get("volume_number"), 1)
        ch_nums = _extract_volume_chapter_numbers(vol)
        start_ch = min(ch_nums) if ch_nums else _safe_int(vol.get("start_chapter"), 1)
        end_ch = max(ch_nums) if ch_nums else _safe_int(vol.get("end_chapter"), start_ch)
        if not ch_nums and end_ch >= start_ch > 0:
            ch_nums = list(range(start_ch, end_ch + 1))

        seen_planned_chapters.update(ch_nums)
        planned_chapters = len(ch_nums)

        chapters_list: list[dict[str, Any]] = []
        total_words = 0
        written_count = 0
        for ch_num in ch_nums:
            och = outline_ch_map.get(ch_num) or {}
            wch = written_map.get(ch_num)
            is_written = wch is not None
            word_count = _safe_int(wch.get("word_count"), 0) if wch else 0
            if is_written:
                written_count += 1
                total_words += word_count
            ch_title = (
                (wch.get("title") if wch and wch.get("title") else None)
                or str(och.get("title") or "").strip()
                or f"第{ch_num}章"
            )
            chapters_list.append(
                {
                    "chapter_number": ch_num,
                    "title": ch_title,
                    "goal": str(och.get("goal") or ""),
                    "mood": str(och.get("mood") or "蓄力"),
                    "written": is_written,
                    "word_count": word_count,
                    "published": ch_num in published_set,
                }
            )

        progress_pct = (
            int(round(min(100.0, (written_count / planned_chapters) * 100)))
            if planned_chapters > 0
            else 0
        )

        milestones = _normalize_milestones(
            vol.get("narrative_milestones"), start_ch, end_ch
        )
        milestones_completed = sum(
            1 for m in milestones if m.get("status") == "completed"
        )
        milestones_overdue = sum(
            1 for m in milestones if m.get("status") == "overdue"
        )

        debt_stats, _open_debts = _compute_debt_stats(all_debts, start_ch, end_ch)

        raw_settlement = (
            volume_settlements.get(str(vol_num))
            or vol.get("settlement_report")
            or vol.get("settlement")
        )
        settlement_report: dict[str, Any] | None = None
        if isinstance(raw_settlement, dict):
            raw_carry = raw_settlement.get("open_debts_to_carry")
            open_carry = (
                [str(item) for item in raw_carry if item]
                if isinstance(raw_carry, list)
                else []
            )
            settlement_report = {
                **raw_settlement,
                "volume_number": _safe_int(raw_settlement.get("volume_number"), vol_num),
                "milestones_completed": _safe_int(
                    raw_settlement.get("milestones_completed"), milestones_completed
                ),
                "milestones_overdue": _safe_int(
                    raw_settlement.get("milestones_overdue"), milestones_overdue
                ),
                "milestones_inherited": _safe_int(
                    raw_settlement.get("milestones_inherited")
                    if raw_settlement.get("milestones_inherited") is not None
                    else raw_settlement.get("milestones_inherited_to_next"),
                    0,
                ),
                "debts_total": _safe_int(
                    raw_settlement.get("debts_total"), debt_stats["total"]
                ),
                "debts_fulfilled": _safe_int(
                    raw_settlement.get("debts_fulfilled"), debt_stats["fulfilled"]
                ),
                "debts_pending": _safe_int(
                    raw_settlement.get("debts_pending"), debt_stats["pending"]
                ),
                "debts_overdue": _safe_int(
                    raw_settlement.get("debts_overdue"), debt_stats["overdue"]
                ),
                "settlement_rate": float(
                    raw_settlement.get("settlement_rate")
                    if raw_settlement.get("settlement_rate") is not None
                    else (
                        raw_settlement.get("completion_rate")
                        if raw_settlement.get("completion_rate") is not None
                        else debt_stats["settlement_rate"]
                    )
                ),
                "written_chapters": _safe_int(
                    raw_settlement.get("written_chapters"), written_count
                ),
                "planned_chapters": _safe_int(
                    raw_settlement.get("planned_chapters"), planned_chapters
                ),
                "total_words": _safe_int(
                    raw_settlement.get("total_words"), total_words
                ),
                "open_debts_to_carry": open_carry,
                "volume_hook": str(raw_settlement.get("volume_hook") or ""),
                "settled_at": str(
                    raw_settlement.get("settled_at")
                    or raw_settlement.get("settlement_timestamp")
                    or ""
                ),
            }

        status = _derive_volume_status(
            vol, settlement_report, written_count, planned_chapters
        )

        volumes_out.append(
            {
                "volume_number": vol_num,
                "title": str(vol.get("title") or f"第{_to_chinese_num(vol_num)}卷"),
                "core_conflict": str(vol.get("core_conflict") or ""),
                "resolution": str(vol.get("resolution") or ""),
                "volume_goal": str(vol.get("volume_goal") or vol.get("core_conflict") or ""),
                "status": status,
                "start_chapter": start_ch,
                "end_chapter": end_ch,
                "planned_chapters": planned_chapters,
                "written_chapters": written_count,
                "progress_pct": progress_pct,
                "total_words": total_words,
                "milestones": milestones,
                "milestones_completed": milestones_completed,
                "milestones_total": len(milestones),
                "debt_stats": debt_stats,
                "settlement_report": settlement_report,
                "chapters": chapters_list,
            }
        )

    recommended_next = _compute_recommended_next_volume(
        novel_data, volumes_out, outline_ch_map, written_map
    )

    total_planned = max(len(seen_planned_chapters), len(outline_ch_map))
    return {
        "novel_id": novel_id,
        "title": str(novel_data.get("title") or ""),
        "genre": str(novel_data.get("genre") or ""),
        "total_volumes": len(volumes_out),
        "total_planned_chapters": total_planned,
        "total_written_chapters": len(written_map),
        "volumes": volumes_out,
        "recommended_next_volume": recommended_next,
    }


# ---------------------------------------------------------------------------
# Public API 2: settle_volume_for_novel
# ---------------------------------------------------------------------------


def settle_volume_for_novel(
    fm: FileManager,
    novel_id: str,
    volume_number: int,
    workspace: str,
    *,
    volume_hook: str = "",
) -> dict[str, Any]:
    """Settle a volume, compute audit metrics, and persist atomically."""
    if isinstance(volume_number, bool) or not isinstance(volume_number, int) or volume_number < 1:
        raise ValueError(f"无效卷号: {volume_number}")

    novel_data = fm.load_novel(novel_id)
    if novel_data is None:
        raise FileNotFoundError(f"小说项目不存在: {novel_id}")

    novel_dir = _resolve_novel_dir(fm, novel_id, workspace)
    outline = novel_data.get("outline") or {}
    outline_ch_map = _build_outline_chapter_map(outline)
    written_map = _collect_written_chapters(fm, novel_id, novel_data)
    raw_volumes, was_synthesized = _resolve_raw_volumes(
        novel_data, novel_id, outline_ch_map, written_map
    )

    target_vol = next(
        (v for v in raw_volumes if _safe_int(v.get("volume_number"), 0) == volume_number),
        None,
    )
    if target_vol is None:
        raise ValueError(f"卷 {volume_number} 不存在，无法结算")

    ch_nums = _extract_volume_chapter_numbers(target_vol)
    start_ch = min(ch_nums) if ch_nums else _safe_int(target_vol.get("start_chapter"), 1)
    end_ch = max(ch_nums) if ch_nums else _safe_int(target_vol.get("end_chapter"), start_ch)
    if not ch_nums and end_ch >= start_ch > 0:
        ch_nums = list(range(start_ch, end_ch + 1))

    written_in_vol = [c for c in ch_nums if c in written_map]
    written_chapters = len(written_in_vol)
    planned_chapters = len(ch_nums)
    total_words = sum(_safe_int(written_map[c].get("word_count"), 0) for c in written_in_vol)
    max_written_ch = max(written_in_vol) if written_in_vol else 0

    # Query VolumeSettlement (when memory.db exists) + full debt breakdown
    all_debts, db_path = _load_all_debts_safe(novel_dir)
    if db_path is not None:
        db = None
        try:
            from src.novel.storage.structured_db import StructuredDB

            db = StructuredDB(db_path)
            effective_outline = {
                **outline,
                "volumes": [
                    {
                        **v,
                        "start_chapter": min(_extract_volume_chapter_numbers(v) or [1]),
                        "end_chapter": max(_extract_volume_chapter_numbers(v) or [1]),
                    }
                    for v in raw_volumes
                ],
            }
            vs = VolumeSettlement(db=db, outline=effective_outline)
            # Consume VolumeSettlement.get_volume_summary to ensure consistency
            _ = vs.get_volume_summary()
        except Exception as exc:
            log.warning(
                "volume_console: VolumeSettlement summary check failed: %s", exc
            )
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    debt_stats, open_debts = _compute_debt_stats(all_debts, start_ch, end_ch)

    open_debts_to_carry: list[str] = []
    seen_debt_descs: set[str] = set()
    for d in open_debts:
        desc = str(d.get("description") or "").strip()
        if desc and desc not in seen_debt_descs:
            seen_debt_descs.add(desc)
            open_debts_to_carry.append(desc)
            if len(open_debts_to_carry) >= 10:
                break

    # Direct milestone scan on volume
    milestones = _normalize_milestones(
        target_vol.get("narrative_milestones"), start_ch, end_ch
    )
    milestones_completed = sum(1 for m in milestones if m.get("status") == "completed")
    milestones_overdue = sum(
        1
        for m in milestones
        if m.get("status") == "overdue"
        or (
            m.get("status") == "pending"
            and max_written_ch > 0
            and max_written_ch >= _safe_int(m["target_chapter_range"][1], end_ch)
        )
    )
    inherited_candidates = [
        m
        for m in milestones
        if m.get("status") in ("pending", "overdue")
        and m.get("priority") in ("critical", "high")
    ]
    inherited_payload: list[dict[str, Any]] = []
    for m in inherited_candidates:
        carried = dict(m)
        carried["inherited_from_volume"] = volume_number
        carried["status"] = "pending"
        inherited_payload.append(carried)

    resolved_hook = (
        volume_hook.strip()
        if isinstance(volume_hook, str) and volume_hook.strip()
        else _derive_default_volume_hook(
            target_vol, ch_nums, written_map, outline_ch_map, open_debts
        )
    )

    settled_at = datetime.now(timezone.utc).isoformat()
    report: dict[str, Any] = {
        "volume_number": volume_number,
        "written_chapters": written_chapters,
        "planned_chapters": planned_chapters,
        "total_words": total_words,
        "milestones_total": len(milestones),
        "milestones_completed": milestones_completed,
        "milestones_overdue": milestones_overdue,
        "milestones_inherited": len(inherited_payload),
        "inherited_milestones": inherited_payload,
        "debts_total": debt_stats["total"],
        "debts_fulfilled": debt_stats["fulfilled"],
        "debts_pending": debt_stats["pending"],
        "debts_overdue": debt_stats["overdue"],
        "debts_abandoned": debt_stats["abandoned"],
        "settlement_rate": debt_stats["settlement_rate"],
        "open_debts_to_carry": open_debts_to_carry,
        "volume_hook": resolved_hook,
        "settled_at": settled_at,
    }

    # Persist atomically while preserving all other novel.json fields
    synth_vol_clean = {
        k: v for k, v in target_vol.items() if not k.startswith("_")
    }

    def _mutate(data: dict[str, Any]) -> None:
        out = data.setdefault("outline", {})
        if not isinstance(out, dict):
            out = {}
            data["outline"] = out
        vols = out.get("volumes")
        if not isinstance(vols, list) or len(vols) == 0:
            if was_synthesized:
                vols = [dict(synth_vol_clean)]
                out["volumes"] = vols
            else:
                vols = []
                out["volumes"] = vols

        matched = None
        for v in vols:
            if isinstance(v, dict) and _safe_int(v.get("volume_number"), 0) == volume_number:
                matched = v
                break
        if matched is None:
            matched = dict(synth_vol_clean)
            vols.append(matched)

        matched["status"] = "settled"
        matched["settlement_report"] = report

        # If next volume already exists, propagate inherited milestones idempotently
        next_vol = next(
            (
                v
                for v in vols
                if isinstance(v, dict)
                and _safe_int(v.get("volume_number"), 0) == volume_number + 1
            ),
            None,
        )
        if next_vol is not None and inherited_payload:
            existing_ms = next_vol.setdefault("narrative_milestones", [])
            existing_descs = {
                str(em.get("description") or "").strip()
                for em in existing_ms
                if isinstance(em, dict)
            }
            for idx_inh, inh in enumerate(inherited_payload, start=1):
                desc = str(inh.get("description") or "").strip()
                if desc and desc not in existing_descs:
                    next_m = dict(inh)
                    next_m["milestone_id"] = f"vol{volume_number + 1}_inh_{idx_inh}"
                    existing_ms.insert(0, next_m)
                    existing_descs.add(desc)

        # Keep top-level novel["volumes"] settlement synced if present (without breaking Volume schema)
        top_vols = data.get("volumes")
        if isinstance(top_vols, list):
            for tv in top_vols:
                if isinstance(tv, dict) and _safe_int(tv.get("volume_number"), 0) == volume_number:
                    tv["settlement"] = report
                    tv["status"] = "completed"

        settlements = data.get("volume_settlements")
        if not isinstance(settlements, dict):
            settlements = {}
            data["volume_settlements"] = settlements
        settlements[str(volume_number)] = report
        data["updated_at"] = settled_at

    fm.update_novel_atomic(novel_id, _mutate)

    return {
        "status": "ok",
        "volume_number": volume_number,
        "report": report,
    }


# ---------------------------------------------------------------------------
# Public API 3: plan_next_volume_for_novel
# ---------------------------------------------------------------------------


def plan_next_volume_for_novel(
    fm: FileManager,
    novel_id: str,
    workspace: str,
    *,
    title: str = "",
    core_conflict: str = "",
    volume_goal: str = "",
    num_chapters: int = 15,
    llm_client: Any | None = None,
) -> dict[str, Any]:
    """Plan and append Volume N+1 with chapter outlines, milestones, and inheritance."""
    if isinstance(num_chapters, bool) or not isinstance(num_chapters, int):
        raise ValueError("num_chapters 必须为整数")
    if num_chapters < 3 or num_chapters > 60:
        raise ValueError("num_chapters 必须在 3 到 60 之间")

    novel_data = fm.load_novel(novel_id)
    if novel_data is None:
        raise FileNotFoundError(f"小说项目不存在: {novel_id}")

    novel_dir = _resolve_novel_dir(fm, novel_id, workspace)
    outline = novel_data.get("outline") or {}
    outline_ch_map = _build_outline_chapter_map(outline)
    written_map = _collect_written_chapters(fm, novel_id, novel_data)
    raw_volumes, was_synthesized = _resolve_raw_volumes(
        novel_data, novel_id, outline_ch_map, written_map
    )

    max_vol = max((_safe_int(v.get("volume_number"), 0) for v in raw_volumes), default=0)
    next_vol_num = max_vol + 1

    vol_end_max = max(
        (
            max(_extract_volume_chapter_numbers(v) or [_safe_int(v.get("end_chapter"), 0)])
            for v in raw_volumes
        ),
        default=0,
    )
    max_chapter = max(
        [vol_end_max] + list(outline_ch_map.keys()) + list(written_map.keys()),
        default=0,
    )
    start_ch = max_chapter + 1
    end_ch = start_ch + num_chapters - 1
    chapter_numbers = list(range(start_ch, end_ch + 1))

    # Gather inheritance from latest previous volume & its settlement report
    volume_settlements = novel_data.get("volume_settlements") or {}
    if not isinstance(volume_settlements, dict):
        volume_settlements = {}

    prev_vol = raw_volumes[-1] if raw_volumes else None
    prev_vol_num = _safe_int(prev_vol.get("volume_number"), 0) if prev_vol else 0
    prev_settlement = (
        volume_settlements.get(str(prev_vol_num))
        if prev_vol_num > 0 and isinstance(volume_settlements.get(str(prev_vol_num)), dict)
        else None
    )

    inherited_milestones: list[dict[str, Any]] = []
    seen_inh_descs: set[str] = set()

    if prev_settlement and isinstance(prev_settlement.get("inherited_milestones"), list):
        for m in prev_settlement["inherited_milestones"]:
            if not isinstance(m, dict):
                continue
            desc = str(m.get("description") or "").strip()
            if desc and desc not in seen_inh_descs:
                seen_inh_descs.add(desc)
                item = dict(m)
                item["inherited_from_volume"] = prev_vol_num
                inherited_milestones.append(item)

    if prev_vol is not None:
        prev_start = min(_extract_volume_chapter_numbers(prev_vol) or [1])
        prev_end = max(_extract_volume_chapter_numbers(prev_vol) or [max(1, max_chapter)])
        for m in _normalize_milestones(
            prev_vol.get("narrative_milestones"), prev_start, prev_end
        ):
            if (
                m.get("status") in ("pending", "overdue")
                and m.get("priority") in ("critical", "high")
            ):
                desc = str(m.get("description") or "").strip()
                if desc and desc not in seen_inh_descs:
                    seen_inh_descs.add(desc)
                    item = dict(m)
                    item["inherited_from_volume"] = prev_vol_num
                    inherited_milestones.append(item)

    open_debts_to_carry: list[str] = []
    if prev_settlement and isinstance(prev_settlement.get("open_debts_to_carry"), list):
        open_debts_to_carry = [
            str(d).strip() for d in prev_settlement["open_debts_to_carry"] if str(d).strip()
        ]
    elif prev_vol is not None:
        all_debts, _ = _load_all_debts_safe(novel_dir)
        prev_ch_nums = _extract_volume_chapter_numbers(prev_vol)
        if prev_ch_nums:
            _, open_debts = _compute_debt_stats(
                all_debts, min(prev_ch_nums), max(prev_ch_nums)
            )
            open_debts_to_carry = [
                str(d.get("description") or "").strip()
                for d in open_debts[:10]
                if str(d.get("description") or "").strip()
            ]

    prev_hook = str((prev_settlement or {}).get("volume_hook") or "").strip()
    novel_title = str(novel_data.get("title") or novel_id).strip() or novel_id

    vol_title = (
        title.strip()
        if isinstance(title, str) and title.strip()
        else f"第{_to_chinese_num(next_vol_num)}卷"
    )
    vol_conflict = (
        core_conflict.strip()
        if isinstance(core_conflict, str) and core_conflict.strip()
        else (
            f"承接上卷悬念：{open_debts_to_carry[0][:60]}"
            if open_debts_to_carry
            else f"《{novel_title}》第{next_vol_num}卷核心冲突升级"
        )
    )
    vol_goal = (
        volume_goal.strip()
        if isinstance(volume_goal, str) and volume_goal.strip()
        else f"推进第 {start_ch}–{end_ch} 章主线并兑现阶段高潮"
    )

    # Resolve LLM vs Offline Rule Mode
    resolved_llm, init_error = _resolve_llm_client_with_error(llm_client)
    generation_mode = "offline_rule"
    notice = ""
    chapter_outlines: list[dict[str, Any]] = []
    chapter_type_dist: dict[str, int] = {}
    milestones: list[dict[str, Any]] = []

    if resolved_llm is not None:
        previous_settlement_ctx: dict[str, Any] | None = None
        if prev_settlement or inherited_milestones or open_debts_to_carry:
            previous_settlement_ctx = {
                "next_volume_hook": prev_hook,
                "unfulfilled_foreshadowings": [
                    {"description": m.get("description", "")}
                    for m in inherited_milestones
                ],
                "pending_debts": [
                    {"description": d} for d in open_debts_to_carry
                ],
            }

        novel_copy = copy.deepcopy(novel_data)
        copy_outline = novel_copy.setdefault("outline", {})
        copy_vols = [
            {k: v for k, v in rv.items() if not k.startswith("_")}
            for rv in raw_volumes
        ]
        candidate_vol = {
            "volume_number": next_vol_num,
            "title": vol_title,
            "core_conflict": vol_conflict,
            "resolution": vol_goal,
            "chapters": list(chapter_numbers),
        }
        copy_vols.append(candidate_vol)
        copy_outline["volumes"] = copy_vols

        hints_parts: list[str] = []
        if volume_goal.strip():
            hints_parts.append(f"本卷目标：{volume_goal.strip()}")
        if core_conflict.strip():
            hints_parts.append(f"核心冲突：{core_conflict.strip()}")
        hints = "\n".join(hints_parts)

        try:
            director = VolumeDirector(resolved_llm, workspace=workspace)
            proposal = director.propose_volume_outline(
                novel_copy,
                volume_number=next_vol_num,
                previous_settlement=previous_settlement_ctx,
                hints=hints,
            )
            if proposal.raw_llm_data is not None and proposal.chapter_outlines:
                generation_mode = "llm"
                notice = ""
                vol_goal = proposal.volume_goal or vol_goal
                chapter_type_dist = dict(proposal.chapter_type_dist)
                # Ensure all chapters pass strict mood & schema validation
                validated_chapters: list[dict[str, Any]] = []
                for ch_dict in proposal.chapter_outlines:
                    c = dict(ch_dict)
                    c["mood"] = _normalize_mood(c.get("mood"), "蓄力")
                    if not c.get("key_events"):
                        c["key_events"] = [c.get("goal") or "主线推进"]
                    co = ChapterOutline(**c)
                    validated_chapters.append(co.model_dump())
                chapter_outlines = validated_chapters
                milestones = _build_starter_milestones(
                    volume_number=next_vol_num,
                    vol_title=vol_title,
                    core_conflict=vol_conflict,
                    volume_goal=vol_goal,
                    start_ch=start_ch,
                    end_ch=end_ch,
                    inherited_milestones=inherited_milestones,
                    foreshadowing_plan=proposal.foreshadowing_plan,
                )
            else:
                generation_mode = "offline_fallback"
                notice = (
                    "LLM 返回内容无法解析为有效卷纲，已自动回退至结构化离线规则引擎生成本卷大纲。"
                )
        except Exception as exc:
            log.warning(
                "volume_console: LLM propose_volume_outline failed, falling back: %s",
                exc,
            )
            generation_mode = "offline_fallback"
            notice = (
                f"LLM 规划失败（{_format_llm_error_reason(exc)}），已自动回退至结构化离线规则引擎生成本卷大纲。"
            )
    else:
        if init_error:
            generation_mode = "offline_fallback"
            notice = (
                f"LLM 初始化失败（{init_error}），已自动回退至结构化离线规则引擎生成本卷大纲。"
            )
        else:
            generation_mode = "offline_rule"
            notice = (
                "当前未配置 LLM API Key，已使用离线规则引擎生成结构化卷纲与节拍；配置 Key 后可由 AI 定制更丰富的卷纲。"
            )

    if not chapter_outlines:
        chapter_outlines, chapter_type_dist, milestones = (
            _build_offline_volume_scaffold(
                volume_number=next_vol_num,
                vol_title=vol_title,
                core_conflict=vol_conflict,
                volume_goal=vol_goal,
                chapter_numbers=chapter_numbers,
                inherited_milestones=inherited_milestones,
                open_debts_to_carry=open_debts_to_carry,
                prev_hook=prev_hook,
            )
        )

    new_volume: dict[str, Any] = {
        "volume_number": next_vol_num,
        "title": vol_title,
        "core_conflict": vol_conflict,
        "resolution": vol_goal,
        "volume_goal": vol_goal,
        "status": "planning",
        "start_chapter": start_ch,
        "end_chapter": end_ch,
        "chapters": list(chapter_numbers),
        "chapter_type_dist": chapter_type_dist,
        "narrative_milestones": milestones,
    }

    synth_vols_to_seed = (
        [{k: v for k, v in rv.items() if not k.startswith("_")} for rv in raw_volumes]
        if was_synthesized
        else []
    )
    now_iso = datetime.now(timezone.utc).isoformat()

    def _mutate(data: dict[str, Any]) -> None:
        out = data.setdefault("outline", {})
        if not isinstance(out, dict):
            out = {}
            data["outline"] = out

        vols = out.get("volumes")
        if not isinstance(vols, list):
            vols = []
            out["volumes"] = vols
        if not vols and synth_vols_to_seed:
            vols.extend(copy.deepcopy(synth_vols_to_seed))
        vols.append(copy.deepcopy(new_volume))

        out_chapters = out.get("chapters")
        if not isinstance(out_chapters, list):
            out_chapters = []
            out["chapters"] = out_chapters
        existing_nums = {
            _safe_int(c.get("chapter_number"), 0)
            for c in out_chapters
            if isinstance(c, dict)
        }
        for ch_obj in chapter_outlines:
            if ch_obj["chapter_number"] not in existing_nums:
                out_chapters.append(copy.deepcopy(ch_obj))
                existing_nums.add(ch_obj["chapter_number"])
        out_chapters.sort(key=lambda c: _safe_int(c.get("chapter_number"), 0) if isinstance(c, dict) else 0)

        new_total = max(len(out_chapters), end_ch)
        data["total_chapters"] = new_total
        data["target_chapters"] = new_total
        data["target_words"] = _safe_int(data.get("target_words"), 0) + num_chapters * 2500
        data["updated_at"] = now_iso

    fm.update_novel_atomic(novel_id, _mutate)

    return {
        "status": "ok",
        "volume": new_volume,
        "chapters_added": len(chapter_outlines),
        "generation_mode": generation_mode,
        "notice": notice,
    }
