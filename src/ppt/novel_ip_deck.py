"""小说 → 影视/出版 IP 路演提案 PPT 一键生成引擎。

核心设计：
- 零额外 LLM 成本、秒级确定性从 ``novel.json`` 与已有样章提炼 10 页高信息密度中文 IP 商业提案；
- 内置 4 套商业级主题色板（``modern`` / ``business`` / ``creative`` / ``tech``），
  基于 ``python-pptx`` 直接生成 16:9 排版规整、层次清晰、零重叠溢出的真实 ``.pptx``；
- 严格遵循现有 ``workspace/ppt/{project_id}/`` 目录规范，同时落盘 ``output.pptx``、
  ``slides.json`` 与 ``checkpoint.json``，确保 ``GET /api/ppt`` 与 ``GET /api/ppt/{id}`` 即时识别；
- 落盘前自动运行 ``run_ppt_layout_qc`` 生成结构化排版质检报告。
"""

from __future__ import annotations

import io
import json
import logging
import os
import platform
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, ImageOps
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

from src.novel.services.asset_bible import resolve_deck_hero_images
from src.ppt.d1_layout_qc import run_ppt_layout_qc

log = logging.getLogger("ppt.novel_ip_deck")

# ---------------------------------------------------------------------------
# Theme Palettes (4 built-in themes: modern / business / creative / tech)
# ---------------------------------------------------------------------------


def _default_deck_font_family() -> str:
    sys_name = platform.system()
    if sys_name == "Darwin":
        return "PingFang SC"
    if sys_name == "Windows":
        return "Microsoft YaHei"
    return "Microsoft YaHei"


DEFAULT_DECK_FONT_FAMILY = _default_deck_font_family()


@dataclass(frozen=True)
class DeckPalette:
    name: str
    display_name: str
    bg: str              # Content slide background
    cover_bg: str        # Cover & dark hero background
    card_bg: str         # Card fill on content slides
    card_border: str     # Subtle card border
    primary: str         # Main heading / brand color
    secondary: str       # Secondary heading / supporting tone
    accent: str          # Highlight accent color
    text: str            # Primary body text
    muted: str           # Subtitle / metadata text
    on_dark: str         # Text color on cover_bg
    on_dark_muted: str   # Muted text on cover_bg
    font_family: str = DEFAULT_DECK_FONT_FAMILY


THEME_PALETTES: dict[str, DeckPalette] = {
    "modern": DeckPalette(
        name="modern",
        display_name="现代极简",
        bg="#F8FAFC",
        cover_bg="#0F172A",
        card_bg="#FFFFFF",
        card_border="#E2E8F0",
        primary="#0F172A",
        secondary="#334155",
        accent="#2563EB",
        text="#1E293B",
        muted="#64748B",
        on_dark="#F8FAFC",
        on_dark_muted="#94A3B8",
    ),
    "business": DeckPalette(
        name="business",
        display_name="经典商务",
        bg="#F7F8FA",
        cover_bg="#1B365D",
        card_bg="#FFFFFF",
        card_border="#D9E2EC",
        primary="#1B365D",
        secondary="#334E68",
        accent="#C59D5F",
        text="#1F2933",
        muted="#616E7C",
        on_dark="#FFFFFF",
        on_dark_muted="#BCCCDC",
    ),
    "creative": DeckPalette(
        name="creative",
        display_name="创意视觉",
        bg="#FFFBF7",
        cover_bg="#231942",
        card_bg="#FFFFFF",
        card_border="#F1E4D8",
        primary="#231942",
        secondary="#5E548E",
        accent="#E05A47",
        text="#2B263B",
        muted="#6D6875",
        on_dark="#FFFBF7",
        on_dark_muted="#D6CCE8",
    ),
    "tech": DeckPalette(
        name="tech",
        display_name="前沿科技",
        bg="#F3F6FA",
        cover_bg="#0B132B",
        card_bg="#FFFFFF",
        card_border="#D5E3F0",
        primary="#0B132B",
        secondary="#1C2541",
        accent="#0891B2",
        text="#14213D",
        muted="#526580",
        on_dark="#F0F9FF",
        on_dark_muted="#93C5FD",
    ),
}

SLIDE_WIDTH = Inches(13.333)
SLIDE_HEIGHT = Inches(7.5)

_SAFE_ID_CLEAN_RE = re.compile(r"[^a-zA-Z0-9_\-]+")
_WS_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# Text Distillation Helpers
# ---------------------------------------------------------------------------


def _hex_to_rgb(hex_color: str) -> RGBColor:
    cleaned = hex_color.lstrip("#")
    return RGBColor(int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _clean_text(text: Any) -> str:
    if text is None:
        return ""
    return _WS_RE.sub(" ", str(text)).strip()


def _clip(text: Any, max_chars: int) -> str:
    s = _clean_text(text)
    if len(s) <= max_chars:
        return s
    if max_chars <= 3:
        return s[:max_chars]
    # Prefer cutting at sentence / clause punctuation near the limit
    window = s[: max_chars - 1]
    for sep in ("。", "；", "！", "？", "，", "、", " "):
        pos = window.rfind(sep)
        if pos >= int(max_chars * 0.62):
            return window[:pos].rstrip("，、；： ") + "…"
    return window.rstrip("，、；： ") + "…"


def _summarize_character_arc(arc: Any) -> str:
    """Format structured ``character_arc`` (str or dict) into clean Chinese prose."""
    if not arc:
        return ""
    if isinstance(arc, str):
        return _clean_text(arc)
    if isinstance(arc, dict):
        initial = _clean_text(arc.get("initial_state") or arc.get("start") or "")
        final = _clean_text(arc.get("final_state") or arc.get("end") or "")
        summary = _clean_text(arc.get("summary") or arc.get("description") or "")
        if initial and final:
            return f"从「{_clip(initial, 14)}」蜕变为「{_clip(final, 14)}」"
        if summary:
            return summary
        if initial:
            return initial
        if final:
            return final
        turning = arc.get("turning_points")
        if isinstance(turning, list) and turning:
            first_tp = turning[0]
            if isinstance(first_tp, dict):
                return _clean_text(first_tp.get("event") or first_tp.get("description") or "")
            return _clean_text(first_tp)
    return _clean_text(arc)


def _format_words_cn(word_count: int) -> str:
    if word_count <= 0:
        return "待定"
    if word_count >= 10000:
        wan = word_count / 10000.0
        if abs(wan - round(wan)) < 0.05:
            return f"{int(round(wan))}万字"
        return f"{wan:.1f}万字"
    return f"{word_count:,}字"


def _sanitize_novel_id(raw_id: str) -> str:
    cleaned = _SAFE_ID_CLEAN_RE.sub("_", (raw_id or "novel").strip()).strip("_")
    return cleaned[:32] or "novel"


def _load_written_chapters(novel_dir: Path, novel_data: dict[str, Any]) -> dict[str, Any]:
    """Read written chapters from chapters/ dir or novel.json for stats & excerpt."""
    chapters_dir = novel_dir / "chapters"
    chapter_entries: list[dict[str, Any]] = []

    if chapters_dir.is_dir():
        json_files = sorted(chapters_dir.glob("chapter_*.json"))
        txt_files = sorted(chapters_dir.glob("chapter_*.txt"))
        seen_nums: set[int] = set()

        for jf in json_files:
            try:
                cdata = json.loads(jf.read_text(encoding="utf-8"))
            except Exception:
                continue
            cnum = int(cdata.get("chapter_number") or (len(chapter_entries) + 1))
            seen_nums.add(cnum)
            ctitle = _clean_text(cdata.get("title") or f"第{cnum}章")

            # Extract prose text from sibling .txt, full_text, or scenes
            prose = ""
            sibling_txt = jf.with_suffix(".txt")
            if sibling_txt.is_file():
                try:
                    prose = sibling_txt.read_text(encoding="utf-8").strip()
                except Exception:
                    prose = ""
            if not prose:
                prose = str(cdata.get("full_text") or cdata.get("text") or "").strip()
            if not prose and isinstance(cdata.get("scenes"), list):
                scene_parts = [
                    str(sc.get("text") or sc.get("content") or "").strip()
                    for sc in cdata["scenes"]
                    if isinstance(sc, dict)
                ]
                prose = "\n".join(p for p in scene_parts if p)

            wc = int(cdata.get("word_count") or 0)
            if wc <= 0 and prose:
                wc = len(_WS_RE.sub("", prose))

            chapter_entries.append(
                {
                    "chapter_number": cnum,
                    "title": ctitle,
                    "word_count": wc,
                    "summary": _clean_text(cdata.get("actual_summary") or cdata.get("summary") or ""),
                    "text": prose,
                }
            )

        for tf in txt_files:
            m = re.search(r"(\d+)", tf.stem)
            cnum = int(m.group(1)) if m else (len(chapter_entries) + 1)
            if cnum in seen_nums:
                continue
            try:
                prose = tf.read_text(encoding="utf-8").strip()
            except Exception:
                continue
            chapter_entries.append(
                {
                    "chapter_number": cnum,
                    "title": f"第{cnum}章",
                    "word_count": len(_WS_RE.sub("", prose)),
                    "summary": "",
                    "text": prose,
                }
            )

    if not chapter_entries and isinstance(novel_data.get("chapters"), list):
        for idx, ch in enumerate(novel_data["chapters"], start=1):
            if not isinstance(ch, dict):
                continue
            prose = str(ch.get("full_text") or ch.get("text") or "").strip()
            wc = int(ch.get("word_count") or (len(_WS_RE.sub("", prose)) if prose else 0))
            chapter_entries.append(
                {
                    "chapter_number": int(ch.get("chapter_number") or idx),
                    "title": _clean_text(ch.get("title") or f"第{idx}章"),
                    "word_count": wc,
                    "summary": _clean_text(ch.get("actual_summary") or ch.get("summary") or ""),
                    "text": prose,
                }
            )

    chapter_entries.sort(key=lambda x: x["chapter_number"])
    total_words = sum(int(c["word_count"]) for c in chapter_entries)
    written_count = max(len(chapter_entries), int(novel_data.get("current_chapter") or 0))

    # Pick a crisp excerpt from Chapter 1 (or first chapter with text)
    excerpt = ""
    sample_titles: list[str] = []
    for ch in chapter_entries[:3]:
        if ch.get("title"):
            sample_titles.append(f"第{ch['chapter_number']}章《{_clip(ch['title'], 12)}》")
        if not excerpt and ch.get("text"):
            paras = [p.strip() for p in re.split(r"\n+", ch["text"]) if len(p.strip()) >= 24]
            # Skip bare chapter heading line
            chosen = ""
            for p in paras[:5]:
                if re.match(r"^第[\d一二三四五六七八九十百千]+章", p) and len(p) < 35:
                    continue
                chosen = p
                break
            excerpt = _clip(chosen or ch["text"], 72)

    return {
        "written_chapters": written_count,
        "actual_files": len(chapter_entries),
        "total_words": total_words,
        "sample_titles": sample_titles,
        "excerpt": excerpt,
        "chapters": chapter_entries[:3],
    }


def _extract_protagonist_and_cast(
    characters: list[dict[str, Any]],
    protagonist_names: list[str],
    main_storyline: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    valid_chars = [c for c in characters if isinstance(c, dict) and c.get("name")]
    if not valid_chars:
        return None, []

    target_names = {str(n).strip() for n in (protagonist_names or []) if str(n).strip()}
    if main_storyline.get("protagonist"):
        target_names.add(str(main_storyline["protagonist"]).strip())

    protagonist: dict[str, Any] | None = None
    for ch in valid_chars:
        role = str(ch.get("role") or "")
        name = str(ch.get("name") or "").strip()
        if name in target_names or "主角" in role or "男主" in role or "女主" in role:
            protagonist = ch
            break
    if protagonist is None:
        protagonist = valid_chars[0]

    others = [c for c in valid_chars if c is not protagonist]
    return protagonist, others


def _summarize_appearance(app: Any) -> str:
    if isinstance(app, str):
        return _clip(app, 32)
    if not isinstance(app, dict):
        return ""
    parts = [
        _clean_text(app.get(k))
        for k in ("clothing_style", "eyes", "hair", "build", "distinctive_features")
        if app.get(k)
    ]
    return _clip("；".join(parts[:2]), 34)


def _summarize_personality(pers: Any) -> str:
    if isinstance(pers, str):
        return _clip(pers, 34)
    if isinstance(pers, list):
        return _clip("、".join(_clean_text(x) for x in pers[:4] if x), 34)
    if isinstance(pers, dict):
        traits = pers.get("traits") or pers.get("core_traits") or []
        parts: list[str] = []
        if isinstance(traits, list) and traits:
            parts.append("、".join(_clean_text(t) for t in traits[:3] if t))
        for k in ("core_belief", "flaw", "speech_style", "summary"):
            if pers.get(k):
                parts.append(_clean_text(pers[k]))
        return _clip("；".join(parts[:2]), 34)
    return ""


def _summarize_power_system(ws: dict[str, Any]) -> str:
    ps = ws.get("power_system")
    if isinstance(ps, str) and ps.strip():
        return _clip(ps, 38)
    if isinstance(ps, dict):
        ps_name = _clean_text(ps.get("name") or "核心体系")
        levels = ps.get("levels") or []
        if isinstance(levels, list) and levels:
            lv_names = [
                _clean_text(lv.get("name") if isinstance(lv, dict) else lv)
                for lv in levels[:5]
                if lv
            ]
            lv_str = " → ".join(n for n in lv_names if n)
            return _clip(f"{ps_name}（{lv_str}）", 40)
        desc = _clean_text(ps.get("description") or ps.get("rules") or "")
        return _clip(f"{ps_name}：{desc}" if desc else ps_name, 40)
    rules = ws.get("rules") or ws.get("terms") or []
    if isinstance(rules, list) and rules:
        return _clip("；".join(_clean_text(r) for r in rules[:2]), 40)
    return "规则清晰、成长阶梯明确，具备强视觉化改编空间"


def _summarize_factions(ws: dict[str, Any]) -> str:
    factions = ws.get("factions") or ws.get("organizations") or ws.get("forces")
    if isinstance(factions, list) and factions:
        names: list[str] = []
        for f in factions[:4]:
            if isinstance(f, dict):
                n = _clean_text(f.get("name") or f.get("title"))
                if n:
                    names.append(n)
            elif f:
                names.append(_clean_text(f))
        if names:
            return _clip("、".join(names) + "多方博弈，利益冲突层层递进", 40)
    if isinstance(factions, dict) and factions:
        return _clip("、".join(str(k) for k in list(factions.keys())[:4]), 40)
    loc = _clean_text(ws.get("location") or "")
    if loc:
        return _clip(loc, 40)
    return "多阵营权力对立鲜明，冲突张力贯穿全书"


# ---------------------------------------------------------------------------
# Build 10-Slide Structured IP Pitch Deck
# ---------------------------------------------------------------------------


def build_novel_ip_slides(
    novel_data: dict[str, Any],
    chapter_stats: dict[str, Any],
    *,
    audience: str = "影视制片方 / 出版编辑",
) -> list[dict[str, Any]]:
    """确定性提炼 10 页高信息密度中文 IP 商业路演提案结构化数据。"""
    title = _clean_text(novel_data.get("title") or novel_data.get("novel_id") or "原创小说项目")
    genre = _clean_text(novel_data.get("genre") or "原创长篇")
    theme_text = _clean_text(novel_data.get("theme") or "")
    synopsis = _clean_text(novel_data.get("synopsis") or "")
    target_words = int(novel_data.get("target_words") or 0)
    target_audience = _clean_text(novel_data.get("target_audience") or "18-35岁网文与剧集核心受众")
    author_name = _clean_text(novel_data.get("author_name") or "")
    tags = [str(t).strip() for t in (novel_data.get("tags") or []) if str(t).strip()]
    style_name = _clean_text(novel_data.get("style_name") or "")
    style_bible = novel_data.get("style_bible") if isinstance(novel_data.get("style_bible"), dict) else {}
    world_setting = novel_data.get("world_setting") if isinstance(novel_data.get("world_setting"), dict) else {}
    characters = novel_data.get("characters") if isinstance(novel_data.get("characters"), list) else []
    outline = novel_data.get("outline") if isinstance(novel_data.get("outline"), dict) else {}
    main_storyline = (
        outline.get("main_storyline")
        if isinstance(outline.get("main_storyline"), dict)
        else {}
    )
    volumes = outline.get("volumes") if isinstance(outline.get("volumes"), list) else []
    acts = outline.get("acts") if isinstance(outline.get("acts"), list) else []
    outline_chapters = outline.get("chapters") if isinstance(outline.get("chapters"), list) else []
    protagonist_names = novel_data.get("protagonist_names") if isinstance(novel_data.get("protagonist_names"), list) else []

    written_chapters = int(chapter_stats.get("written_chapters") or 0)
    written_words = int(chapter_stats.get("total_words") or 0)
    target_words_label = _format_words_cn(target_words) if target_words else "长篇连载"
    written_words_label = _format_words_cn(written_words) if written_words else f"{written_chapters}章"

    protagonist, supporting_cast = _extract_protagonist_and_cast(
        characters, protagonist_names, main_storyline
    )
    protagonist_name = (
        _clean_text(protagonist.get("name"))
        if protagonist
        else _clean_text(main_storyline.get("protagonist") or "核心主角")
    )

    # --- P1: 封面页 ---
    cover_title = _clip(f"《{title}》", 22)
    cover_subtitle = _clip(f"{genre}原创 IP 路演提案 · 面向{audience}", 40)
    meta_bits = [f"规划体量 {target_words_label}", f"已成稿 {written_chapters} 章"]
    if author_name:
        meta_bits.append(f"作者：{author_name}")
    p1 = {
        "slide_number": 1,
        "layout": "title_hero",
        "title": cover_title,
        "subtitle": cover_subtitle,
        "bullets": [],
        "body_text": " | ".join(meta_bits),
        "badge": f"{genre} · IP 商业开发提案",
        "speaker_notes": f"开场介绍《{title}》项目定位，面向{audience}重点阐述其高概念题材稀缺性与改编潜力。",
    }

    # --- P2: 高概念与核心卖点 ---
    raw_logline = synopsis or theme_text or main_storyline.get("protagonist_goal") or f"{genre}强冲突类型长篇"
    tag_text = " / ".join(tags[:4]) if tags else f"{genre} / 强情节 / 强人物弧光"
    first_vol_conflict = (
        _clean_text(volumes[0].get("core_conflict"))
        if volumes and isinstance(volumes[0], dict)
        else ""
    )
    diff_point = _clip(
        main_storyline.get("theme_statement")
        or first_vol_conflict
        or world_setting.get("era")
        or "高概念反差设定结合强类型爽感，差异化识别度高",
        34,
    )
    p2 = {
        "slide_number": 2,
        "layout": "kpi_overview",
        "title": "高概念定位与核心卖点",
        "subtitle": _clip(f"{genre}赛道 · {target_audience}", 36),
        "metrics": [
            {"value": target_words_label, "label": "规划全书体量"},
            {"value": f"{written_chapters} 章", "label": f"已完稿（{written_words_label}）"},
            {"value": f"{max(1, len(volumes) or len(acts))} 阶段", "label": "分卷/分幕结构"},
        ],
        "bullets": [
            f"一句话卖点：{_clip(raw_logline, 34)}",
            f"受众与标签：{_clip(tag_text, 34)}",
            f"成稿进度：已成稿 {written_chapters} 章（{written_words_label}），可即刻审读",
            f"题材差异化：{diff_point}",
        ],
        "body_text": "",
        "speaker_notes": "用 30 秒交代一句话高概念、受众基本盘与当前成稿进度，建立立项信任感。",
    }

    # --- P3: 故事梗概与核心冲突钩子 ---
    goal_line = _clip(
        main_storyline.get("protagonist_goal") or synopsis or theme_text or f"{protagonist_name}在危机中破局逆袭",
        34,
    )
    conflict_line = _clip(
        main_storyline.get("core_conflict")
        or first_vol_conflict
        or "强弱悬殊的规则博弈，迫使主角不断升级破局手段",
        34,
    )
    stakes_line = _clip(
        main_storyline.get("stakes")
        or (acts[0].get("description") if acts and isinstance(acts[0], dict) else "")
        or "失败将付出不可逆代价，悬念压力层层递增",
        34,
    )
    theme_line = _clip(
        main_storyline.get("theme_statement")
        or theme_text
        or "小人物以智谋与坚守撬动既有秩序的燃向主题",
        34,
    )
    p3 = {
        "slide_number": 3,
        "layout": "two_column_cards",
        "title": "故事梗概与核心冲突钩子",
        "subtitle": "主线驱动力 × 不可逆生死赌注",
        "bullets": [
            f"核心目标：{goal_line}",
            f"核心冲突：{conflict_line}",
            f"戏剧赌注：{stakes_line}",
            f"价值内核：{theme_line}",
        ],
        "body_text": "",
        "speaker_notes": "重点强调强钩子开局与不可逆赌注，说明为何读者与观众会持续追更。",
    }

    # --- P4: 世界观架构与独特规则 ---
    era_line = _clip(
        world_setting.get("era") or world_setting.get("background") or f"独具辨识度的{genre}架空舞台",
        38,
    )
    power_line = _summarize_power_system(world_setting)
    faction_line = _summarize_factions(world_setting)
    p4 = {
        "slide_number": 4,
        "layout": "three_columns",
        "title": "世界观架构与独特规则",
        "subtitle": "时代舞台 · 核心法则 · 势力格局",
        "bullets": [
            f"时代舞台：{era_line}",
            f"力量与规则：{power_line}",
            f"势力格局：{faction_line}",
        ],
        "body_text": "",
        "speaker_notes": "世界观规则可直接转化为美术概念设定、道具系统与剧集视觉奇观。",
    }

    # --- P5: 主角画像与人物弧光 ---
    p_occ = _clean_text((protagonist or {}).get("occupation") or (protagonist or {}).get("role") or "核心主角")
    p_app = _summarize_appearance((protagonist or {}).get("appearance")) or "视觉辨识度鲜明，细节符号适合影视造型落地"
    p_pers = _summarize_personality((protagonist or {}).get("personality")) or "冷静果断、极具反差魅力与行动力"
    p_mot = _clip(
        (protagonist or {}).get("motivation")
        or main_storyline.get("protagonist_goal")
        or "在绝境中守住底线并反向改写规则",
        34,
    )
    p_arc = _clip(
        _summarize_character_arc((protagonist or {}).get("character_arc"))
        or _summarize_character_arc(main_storyline.get("character_arc"))
        or "从被动卷入的局外人蜕变为直面风暴的破局者",
        34,
    )
    p5 = {
        "slide_number": 5,
        "layout": "two_column_cards",
        "title": _clip(f"主角画像：{protagonist_name}", 22),
        "subtitle": _clip(p_occ, 38),
        "bullets": [
            f"身份与外型：{_clip(p_app, 34)}",
            f"性格底色：{_clip(p_pers, 34)}",
            f"核心动机：{p_mot}",
            f"成长弧光：{p_arc}",
        ],
        "body_text": "",
        "speaker_notes": f"剖析{protagonist_name}的人物反差感与完整成长弧光，突出其强代入感与演员发挥空间。",
    }

    # --- P6: 核心群像与人物关系矩阵 ---
    cast_bullets: list[str] = []
    for ch in supporting_cast[:4]:
        cname = _clean_text(ch.get("name"))
        crole = _clip(ch.get("role") or ch.get("occupation") or "核心角色", 10)
        ctrait = (
            _summarize_personality(ch.get("personality"))
            or _clip(ch.get("background") or ch.get("occupation") or "与主角形成鲜明立场碰撞", 26)
        )
        cast_bullets.append(f"{cname}（{crole}）：{_clip(ctrait, 26)}")

    if not cast_bullets:
        cast_bullets = [
            f"核心盟友：与{protagonist_name}互补破局，提供情感羁绊与专业助力",
            "镜像对手：代表既有强势阵营，与主角形成理念与利益双重对立",
            "灰色中间派：立场随局势摇摆，制造反转与博弈空间",
        ]
    p6 = {
        "slide_number": 6,
        "layout": "two_column_cards",
        "title": "核心群像与冲突张力",
        "subtitle": "配角阵容 · 反派对手 · 关系博弈",
        "bullets": cast_bullets[:4],
        "body_text": "",
        "speaker_notes": "群像角色各自带有明确利益诉求与秘密，支撑多线叙事与剧集群戏看点。",
    }

    # --- P7: 分卷结构与商业节奏路线图 ---
    roadmap_bullets: list[str] = []
    if volumes:
        for idx, vol in enumerate(volumes[:4], start=1):
            if not isinstance(vol, dict):
                continue
            vnum = vol.get("volume_number", idx)
            vtitle = _clip(vol.get("title") or f"第{vnum}卷", 12)
            vch = vol.get("chapters") or []
            ch_span = f"第{vch[0]}-{vch[-1]}章" if isinstance(vch, list) and vch else "阶段篇"
            milestones = vol.get("narrative_milestones") or []
            if milestones and isinstance(milestones[0], dict) and milestones[0].get("description"):
                highlight = _clip(milestones[0]["description"], 22)
            else:
                highlight = _clip(vol.get("core_conflict") or vol.get("resolution") or "主线冲突升级", 22)
            roadmap_bullets.append(f"卷{vnum}《{vtitle}》（{ch_span}）：{highlight}")
    if len(roadmap_bullets) < 2 and acts:
        roadmap_bullets = []
        for idx, act in enumerate(acts[:4], start=1):
            if not isinstance(act, dict):
                continue
            aname = _clip(act.get("name") or f"第{idx}幕", 14)
            s_ch = act.get("start_chapter")
            e_ch = act.get("end_chapter")
            span = f"第{s_ch}-{e_ch}章" if s_ch and e_ch else ""
            adesc = _clip(act.get("description") or "关键剧情推进", 22)
            label = f"{aname}（{span}）" if span else aname
            roadmap_bullets.append(f"{label}：{adesc}")
    if not roadmap_bullets:
        roadmap_bullets = [
            "第一阶段：强钩子开局，建立主角处境与核心规则",
            "第二阶段：冲突升级，盟友集结并揭露表层谜团",
            "第三阶段：多方博弈，迎来中期高潮与局势反转",
            "第四阶段：终局决战，收束伏笔并兑现人物弧光",
        ]
    p7 = {
        "slide_number": 7,
        "layout": "timeline",
        "title": "分卷结构与商业节奏路线图",
        "subtitle": "阶段高潮 · 付费卡点 · 季播切分",
        "bullets": roadmap_bullets[:4],
        "body_text": "",
        "speaker_notes": "每卷/每幕均设有清晰里程碑与强钩子收束，便于对应网文付费节点或影视分季结构。",
    }

    # --- P8: 样章亮点与叙事质感 ---
    pov_label = _clean_text(style_bible.get("narrative_pov") or "")
    reg_label = _clean_text(style_bible.get("register_style") or style_name or f"{genre}强叙事文风")
    style_anchor = _clip(f"{pov_label} / {reg_label}" if pov_label else reg_label, 32)
    sample_list = "、".join(chapter_stats.get("sample_titles") or [])
    if not sample_list and outline_chapters:
        sample_list = "、".join(
            f"第{c.get('chapter_number', i)}章《{_clip(c.get('title', ''), 10)}》"
            for i, c in enumerate(outline_chapters[:2], start=1)
            if isinstance(c, dict)
        )
    excerpt = chapter_stats.get("excerpt") or ""
    if not excerpt and outline_chapters and isinstance(outline_chapters[0], dict):
        excerpt = _clip(
            outline_chapters[0].get("chapter_summary")
            or outline_chapters[0].get("goal")
            or raw_logline,
            66,
        )
    if not excerpt:
        excerpt = _clip(raw_logline, 66)

    p8_bullets = [
        f"完稿实绩：已完成 {written_chapters} 章，累计 {written_words_label}",
        f"叙事锚点：{style_anchor}",
    ]
    if sample_list:
        p8_bullets.append(f"首批样章：{_clip(sample_list, 34)}")
    p8 = {
        "slide_number": 8,
        "layout": "showcase_quote",
        "title": "样章亮点与叙事质感",
        "subtitle": "真实文本实绩 × 精选首章高能片段",
        "bullets": p8_bullets[:3],
        "body_text": f"「{_clip(excerpt, 68)}」",
        "speaker_notes": "现场展示真实已成稿章节统计与原文节选，直观验证叙事节奏与画面感。",
    }

    # --- P9: 多模态衍生开发矩阵 ---
    p9 = {
        "slide_number": 9,
        "layout": "three_columns",
        "title": "多模态衍生开发路径",
        "subtitle": "文字连载 → 声音剧场 → 竖屏漫剧 → 影视出版",
        "bullets": [
            "文字连载：多平台首发养粉，快速验证留存与口碑数据",
            "多角色广播剧：角色声线与情绪定调，切入有声剧赛道",
            "9:16 推文漫剧：高能章转竖屏分镜，低成本短视频获客",
            "影视与出版：强分卷剧情适配微短剧、长剧与实体图书",
        ],
        "body_text": "",
        "speaker_notes": "展示本作品天然适配“一源多用”的跨媒介开发链路，降低单一渠道试错成本。",
    }

    # --- P10: 合作排期与下一步推进 ---
    p10 = {
        "slide_number": 10,
        "layout": "timeline",
        "title": "合作排期与下一步推进",
        "subtitle": _clip(f"面向{audience}的审读与立项节奏", 36),
        "bullets": [
            "第 1 周：提供前 3 章样章、人物小传与全书大纲审读包",
            "第 2–3 周：商定授权模式（买断 / 保底分成 / 联合开发）",
            "第 1 个月：同步交付音频样片与漫剧先行宣传素材",
            "下一步：预约主创团队闭门沟通，锁定优先改编窗口",
        ],
        "body_text": "",
        "speaker_notes": "给出清晰可落地的 30 天合作推进时间表，促成会后立即进入样章审读环节。",
    }

    return [p1, p2, p3, p4, p5, p6, p7, p8, p9, p10]


# ---------------------------------------------------------------------------
# Clean 16:9 python-pptx Renderer (Zero Overlap / Zero Overflow)
# ---------------------------------------------------------------------------


def _set_slide_bg(slide: Any, hex_color: str) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = _hex_to_rgb(hex_color)


def _add_rect(
    slide: Any,
    left: Any,
    top: Any,
    width: Any,
    height: Any,
    *,
    fill_hex: str,
    border_hex: str | None = None,
    rounded: bool = False,
) -> Any:
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(shape_type, left, top, width, height)
    shape.fill.solid()
    shape.fill.fore_color.rgb = _hex_to_rgb(fill_hex)
    if border_hex:
        shape.line.color.rgb = _hex_to_rgb(border_hex)
        shape.line.width = Pt(1)
    else:
        shape.line.fill.background()
    return shape


def _add_textbox(
    slide: Any,
    left: Any,
    top: Any,
    width: Any,
    height: Any,
    text: str,
    *,
    font_size: int,
    color_hex: str,
    font_family: str,
    bold: bool = False,
    italic: bool = False,
    align: Any = PP_ALIGN.LEFT,
    valign: Any = MSO_ANCHOR.TOP,
    line_spacing: float = 1.25,
) -> Any:
    box = slide.shapes.add_textbox(left, top, width, height)
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = valign
    tf.margin_left = Inches(0.06)
    tf.margin_right = Inches(0.06)
    tf.margin_top = Inches(0.04)
    tf.margin_bottom = Inches(0.04)

    lines = (text or "").split("\n")
    for idx, line in enumerate(lines):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.text = line
        p.alignment = align
        p.line_spacing = line_spacing
        p.font.size = Pt(font_size)
        p.font.bold = bold
        p.font.italic = italic
        p.font.name = font_family
        p.font.color.rgb = _hex_to_rgb(color_hex)
    return box


def _add_cropped_picture(
    slide: Any,
    img_path: Path,
    left: Any,
    top: Any,
    width: Any,
    height: Any,
    *,
    border_hex: str | None = None,
) -> Any:
    """使用 Pillow ImageOps.fit 按目标框比例无畸变居中裁剪并嵌入高清晰度 PNG。"""
    w_in = float(width) / 914400.0
    h_in = float(height) / 914400.0
    dpi = 160
    target_px_w = max(120, min(1400, int(round(w_in * dpi))))
    target_px_h = max(120, min(1400, int(round(h_in * dpi))))

    img: Image.Image | None = None
    rgb: Image.Image | None = None
    fitted: Image.Image | None = None
    buf = io.BytesIO()
    try:
        img = Image.open(img_path)
        rgb = img.convert("RGB")
        fitted = ImageOps.fit(
            rgb,
            (target_px_w, target_px_h),
            method=Image.Resampling.LANCZOS,
        )
        fitted.save(buf, format="PNG")
    finally:
        if fitted is not None and fitted is not rgb:
            fitted.close()
        if rgb is not None and rgb is not img:
            rgb.close()
        if img is not None:
            img.close()

    buf.seek(0)

    if border_hex:
        pad = Pt(2)
        frame = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            left - pad,
            top - pad,
            width + pad * 2,
            height + pad * 2,
        )
        frame.fill.solid()
        frame.fill.fore_color.rgb = _hex_to_rgb(border_hex)
        frame.line.color.rgb = _hex_to_rgb(border_hex)
        frame.line.width = Pt(1)

    return slide.shapes.add_picture(buf, left, top, width=width, height=height)


def _resolve_slide_image(slide_data: dict[str, Any]) -> Path | None:
    raw = slide_data.get("_image_path")
    if not raw:
        return None
    p = Path(str(raw))
    return p if p.is_file() else None


def _split_heading_desc(item: str) -> tuple[str, str]:
    for sep in ("：", ":"):
        if sep in item:
            head, rest = item.split(sep, 1)
            if head.strip() and rest.strip():
                return head.strip(), rest.strip()
    return "", item.strip()


def _render_header_and_footer(
    slide: Any,
    slide_data: dict[str, Any],
    palette: DeckPalette,
    deck_title: str,
    total_slides: int,
) -> None:
    _set_slide_bg(slide, palette.bg)
    # Top slim brand stripe
    _add_rect(slide, Inches(0), Inches(0), SLIDE_WIDTH, Inches(0.08), fill_hex=palette.accent)

    # Slide title
    _add_textbox(
        slide,
        Inches(0.75),
        Inches(0.45),
        Inches(11.8),
        Inches(0.65),
        slide_data["title"],
        font_size=28,
        color_hex=palette.primary,
        font_family=palette.font_family,
        bold=True,
    )
    # Subtitle
    if slide_data.get("subtitle"):
        _add_textbox(
            slide,
            Inches(0.75),
            Inches(1.12),
            Inches(11.8),
            Inches(0.4),
            slide_data["subtitle"],
            font_size=14,
            color_hex=palette.muted,
            font_family=palette.font_family,
        )
    # Subtle divider line
    _add_rect(slide, Inches(0.75), Inches(1.58), Inches(1.4), Inches(0.05), fill_hex=palette.accent)

    # Footer
    _add_rect(slide, Inches(0.75), Inches(6.95), Inches(11.83), Inches(0.015), fill_hex=palette.card_border)
    _add_textbox(
        slide,
        Inches(0.75),
        Inches(7.02),
        Inches(8.5),
        Inches(0.35),
        f"{deck_title} · IP 路演提案",
        font_size=10,
        color_hex=palette.muted,
        font_family=palette.font_family,
    )
    _add_textbox(
        slide,
        Inches(10.8),
        Inches(7.02),
        Inches(1.78),
        Inches(0.35),
        f"{slide_data['slide_number']:02d} / {total_slides:02d}",
        font_size=10,
        color_hex=palette.muted,
        font_family=palette.font_family,
        bold=True,
        align=PP_ALIGN.RIGHT,
    )


def _render_cover_slide(slide: Any, slide_data: dict[str, Any], palette: DeckPalette) -> None:
    _set_slide_bg(slide, palette.cover_bg)
    # Left architectural accent bar
    _add_rect(slide, Inches(0), Inches(0), Inches(0.28), SLIDE_HEIGHT, fill_hex=palette.accent)

    cover_img = _resolve_slide_image(slide_data)
    if cover_img is not None:
        # Subtle dark backdrop behind framed poster on right
        _add_rect(slide, Inches(8.35), Inches(0), Inches(4.983), SLIDE_HEIGHT, fill_hex=palette.secondary)
        _add_cropped_picture(
            slide,
            cover_img,
            Inches(8.55),
            Inches(0.65),
            Inches(4.2),
            Inches(6.2),
            border_hex=palette.accent,
        )
        text_w = Inches(7.15)
        title_w = Inches(7.15)
    else:
        # Subtle decorative geometric block on right
        _add_rect(slide, Inches(10.8), Inches(0), Inches(2.533), SLIDE_HEIGHT, fill_hex=palette.secondary)
        _add_rect(slide, Inches(10.8), Inches(4.8), Inches(2.533), Inches(0.08), fill_hex=palette.accent)
        text_w = Inches(9.0)
        title_w = Inches(9.2)

    # Badge pill
    badge = slide_data.get("badge") or "原创 IP 商业提案"
    pill = _add_rect(slide, Inches(1.05), Inches(1.65), Inches(3.8), Inches(0.48), fill_hex=palette.accent, rounded=True)
    pill.text_frame.word_wrap = True
    p = pill.text_frame.paragraphs[0]
    p.text = badge
    p.alignment = PP_ALIGN.CENTER
    p.font.size = Pt(13)
    p.font.bold = True
    p.font.name = palette.font_family
    p.font.color.rgb = _hex_to_rgb(palette.on_dark)

    # Main title
    _add_textbox(
        slide,
        Inches(1.0),
        Inches(2.4),
        title_w,
        Inches(1.3),
        slide_data["title"],
        font_size=44 if cover_img is None else 38,
        color_hex=palette.on_dark,
        font_family=palette.font_family,
        bold=True,
    )
    # Subtitle
    if slide_data.get("subtitle"):
        _add_textbox(
            slide,
            Inches(1.05),
            Inches(3.85),
            text_w,
            Inches(0.8),
            slide_data["subtitle"],
            font_size=20 if cover_img is None else 18,
            color_hex=palette.on_dark_muted,
            font_family=palette.font_family,
        )
    # Horizontal accent rule
    _add_rect(slide, Inches(1.05), Inches(4.95), Inches(2.2), Inches(0.06), fill_hex=palette.accent)
    # Meta line
    if slide_data.get("body_text"):
        _add_textbox(
            slide,
            Inches(1.05),
            Inches(5.25),
            text_w,
            Inches(0.55),
            slide_data["body_text"],
            font_size=14,
            color_hex=palette.on_dark_muted,
            font_family=palette.font_family,
        )


def _render_kpi_overview_slide(
    slide: Any,
    slide_data: dict[str, Any],
    palette: DeckPalette,
    deck_title: str,
    total_slides: int,
) -> None:
    _render_header_and_footer(slide, slide_data, palette, deck_title, total_slides)

    metrics = slide_data.get("metrics") or []
    card_w = Inches(3.72)
    gap = Inches(0.33)
    start_x = Inches(0.75)
    for idx, m in enumerate(metrics[:3]):
        cx = start_x + idx * (card_w + gap)
        _add_rect(
            slide, cx, Inches(1.85), card_w, Inches(1.38),
            fill_hex=palette.card_bg, border_hex=palette.card_border, rounded=True,
        )
        _add_rect(slide, cx, Inches(1.85), card_w, Inches(0.08), fill_hex=palette.accent)
        _add_textbox(
            slide, cx + Inches(0.2), Inches(2.05), card_w - Inches(0.4), Inches(0.6),
            str(m.get("value") or "-"),
            font_size=28, color_hex=palette.accent, font_family=palette.font_family, bold=True,
        )
        _add_textbox(
            slide, cx + Inches(0.2), Inches(2.68), card_w - Inches(0.4), Inches(0.4),
            str(m.get("label") or ""),
            font_size=13, color_hex=palette.muted, font_family=palette.font_family,
        )

    # Lower 2x2 cards for 4 bullets
    bullets = slide_data.get("bullets") or []
    bw = Inches(5.72)
    bh = Inches(1.42)
    col_gap = Inches(0.39)
    row_gap = Inches(0.26)
    base_y = Inches(3.52)
    for idx, item in enumerate(bullets[:4]):
        r, c = divmod(idx, 2)
        bx = start_x + c * (bw + col_gap)
        by = base_y + r * (bh + row_gap)
        _add_rect(
            slide, bx, by, bw, bh,
            fill_hex=palette.card_bg, border_hex=palette.card_border, rounded=True,
        )
        _add_rect(slide, bx, by + Inches(0.18), Inches(0.08), bh - Inches(0.36), fill_hex=palette.accent)
        head, desc = _split_heading_desc(item)
        if head:
            _add_textbox(
                slide, bx + Inches(0.25), by + Inches(0.14), bw - Inches(0.4), Inches(0.38),
                head, font_size=15, color_hex=palette.primary, font_family=palette.font_family, bold=True,
            )
            _add_textbox(
                slide, bx + Inches(0.25), by + Inches(0.54), bw - Inches(0.4), Inches(0.78),
                desc, font_size=13, color_hex=palette.text, font_family=palette.font_family,
            )
        else:
            _add_textbox(
                slide, bx + Inches(0.25), by + Inches(0.22), bw - Inches(0.4), Inches(1.0),
                desc, font_size=14, color_hex=palette.text, font_family=palette.font_family,
            )


def _render_two_column_cards_slide(
    slide: Any,
    slide_data: dict[str, Any],
    palette: DeckPalette,
    deck_title: str,
    total_slides: int,
) -> None:
    _render_header_and_footer(slide, slide_data, palette, deck_title, total_slides)
    bullets = slide_data.get("bullets") or []
    portrait_img = _resolve_slide_image(slide_data)

    if portrait_img is not None:
        _add_cropped_picture(
            slide,
            portrait_img,
            Inches(0.75),
            Inches(1.92),
            Inches(3.55),
            Inches(4.76),
            border_hex=palette.card_border,
        )
        start_x = Inches(4.58)
        bw = Inches(3.85)
        col_gap = Inches(0.30)
        head_fs = 15
        desc_fs = 13
    else:
        start_x = Inches(0.75)
        bw = Inches(5.72)
        col_gap = Inches(0.39)
        head_fs = 16
        desc_fs = 14

    base_y = Inches(1.92)
    bh = Inches(2.22)
    row_gap = Inches(0.32)

    for idx, item in enumerate(bullets[:4]):
        r, c = divmod(idx, 2)
        bx = start_x + c * (bw + col_gap)
        by = base_y + r * (bh + row_gap)
        _add_rect(
            slide, bx, by, bw, bh,
            fill_hex=palette.card_bg, border_hex=palette.card_border, rounded=True,
        )
        # Number badge
        badge = _add_rect(
            slide, bx + Inches(0.22), by + Inches(0.20), Inches(0.44), Inches(0.40),
            fill_hex=palette.accent, rounded=True,
        )
        bp = badge.text_frame.paragraphs[0]
        bp.text = f"{idx + 1:02d}"
        bp.alignment = PP_ALIGN.CENTER
        bp.font.size = Pt(12)
        bp.font.bold = True
        bp.font.name = palette.font_family
        bp.font.color.rgb = _hex_to_rgb(palette.on_dark)

        head, desc = _split_heading_desc(item)
        _add_textbox(
            slide,
            bx + Inches(0.78),
            by + Inches(0.20),
            bw - Inches(0.96),
            Inches(0.42),
            head or f"核心维度 {idx + 1}",
            font_size=head_fs,
            color_hex=palette.primary,
            font_family=palette.font_family,
            bold=True,
        )
        _add_textbox(
            slide,
            bx + Inches(0.22),
            by + Inches(0.76),
            bw - Inches(0.44),
            Inches(1.28),
            desc,
            font_size=desc_fs,
            color_hex=palette.text,
            font_family=palette.font_family,
            line_spacing=1.32,
        )


def _render_columns_slide(
    slide: Any,
    slide_data: dict[str, Any],
    palette: DeckPalette,
    deck_title: str,
    total_slides: int,
) -> None:
    _render_header_and_footer(slide, slide_data, palette, deck_title, total_slides)
    bullets = (slide_data.get("bullets") or [])[:4]
    count = max(1, len(bullets))
    concept_img = _resolve_slide_image(slide_data)

    if concept_img is not None:
        _add_cropped_picture(
            slide,
            concept_img,
            Inches(0.75),
            Inches(1.98),
            Inches(3.9),
            Inches(4.55),
            border_hex=palette.card_border,
        )
        stack_x = Inches(4.95)
        stack_w = Inches(7.63)
        total_h = 4.55
        v_gap = 0.18
        card_h_in = (total_h - v_gap * (count - 1)) / count
        for idx, item in enumerate(bullets):
            cy = Inches(1.98 + idx * (card_h_in + v_gap))
            ch = Inches(card_h_in)
            _add_rect(
                slide, stack_x, cy, stack_w, ch,
                fill_hex=palette.card_bg, border_hex=palette.card_border, rounded=True,
            )
            header_color = palette.accent if idx % 2 == 0 else palette.primary
            _add_rect(slide, stack_x, cy, Inches(0.12), ch, fill_hex=header_color)

            head, desc = _split_heading_desc(item)
            _add_textbox(
                slide,
                stack_x + Inches(0.28),
                cy + Inches(0.12),
                stack_w - Inches(0.48),
                Inches(0.38),
                f"0{idx + 1} · {head or f'板块 {idx + 1}'}",
                font_size=15,
                color_hex=palette.primary,
                font_family=palette.font_family,
                bold=True,
            )
            _add_textbox(
                slide,
                stack_x + Inches(0.28),
                cy + Inches(0.52),
                stack_w - Inches(0.48),
                max(Inches(0.55), ch - Inches(0.62)),
                desc,
                font_size=13,
                color_hex=palette.text,
                font_family=palette.font_family,
                line_spacing=1.3,
            )
        return

    total_w = 11.83
    gap = 0.28
    col_w = (total_w - gap * (count - 1)) / count
    start_x = 0.75
    top_y = Inches(1.98)
    card_h = Inches(4.55)

    for idx, item in enumerate(bullets):
        cx = Inches(start_x + idx * (col_w + gap))
        cw = Inches(col_w)
        _add_rect(
            slide, cx, top_y, cw, card_h,
            fill_hex=palette.card_bg, border_hex=palette.card_border, rounded=True,
        )
        header_color = palette.accent if idx % 2 == 0 else palette.primary
        _add_rect(slide, cx, top_y, cw, Inches(0.14), fill_hex=header_color)

        # Index tag
        _add_textbox(
            slide, cx + Inches(0.22), top_y + Inches(0.32), cw - Inches(0.44), Inches(0.42),
            f"0{idx + 1}",
            font_size=22, color_hex=header_color, font_family=palette.font_family, bold=True,
        )
        head, desc = _split_heading_desc(item)
        _add_textbox(
            slide, cx + Inches(0.22), top_y + Inches(0.86), cw - Inches(0.44), Inches(0.55),
            head or f"板块 {idx + 1}",
            font_size=16, color_hex=palette.primary, font_family=palette.font_family, bold=True,
        )
        _add_rect(slide, cx + Inches(0.22), top_y + Inches(1.48), Inches(0.6), Inches(0.04), fill_hex=palette.card_border)
        _add_textbox(
            slide, cx + Inches(0.22), top_y + Inches(1.68), cw - Inches(0.44), Inches(2.6),
            desc,
            font_size=14, color_hex=palette.text, font_family=palette.font_family, line_spacing=1.4,
        )


def _render_timeline_slide(
    slide: Any,
    slide_data: dict[str, Any],
    palette: DeckPalette,
    deck_title: str,
    total_slides: int,
) -> None:
    _render_header_and_footer(slide, slide_data, palette, deck_title, total_slides)
    bullets = (slide_data.get("bullets") or [])[:4]
    count = max(1, len(bullets))
    total_w = 11.83
    gap = 0.28
    col_w = (total_w - gap * (count - 1)) / count
    start_x = 0.75

    # Horizontal timeline track
    line_y = Inches(2.42)
    _add_rect(slide, Inches(1.2), line_y, Inches(10.9), Inches(0.05), fill_hex=palette.card_border)

    for idx, item in enumerate(bullets):
        cx = Inches(start_x + idx * (col_w + gap))
        cw = Inches(col_w)
        # Circular node
        node_size = Inches(0.56)
        node_x = cx + (cw - node_size) / 2
        node = slide.shapes.add_shape(MSO_SHAPE.OVAL, node_x, Inches(2.16), node_size, node_size)
        node.fill.solid()
        node.fill.fore_color.rgb = _hex_to_rgb(palette.accent if idx == 0 else palette.primary)
        node.line.fill.background()
        np = node.text_frame.paragraphs[0]
        np.text = str(idx + 1)
        np.alignment = PP_ALIGN.CENTER
        np.font.size = Pt(15)
        np.font.bold = True
        np.font.name = palette.font_family
        np.font.color.rgb = _hex_to_rgb(palette.on_dark)

        # Card below node
        card_top = Inches(3.02)
        card_h = Inches(3.52)
        _add_rect(
            slide, cx, card_top, cw, card_h,
            fill_hex=palette.card_bg, border_hex=palette.card_border, rounded=True,
        )
        head, desc = _split_heading_desc(item)
        _add_textbox(
            slide, cx + Inches(0.2), card_top + Inches(0.24), cw - Inches(0.4), Inches(0.72),
            head or f"阶段 {idx + 1}",
            font_size=15, color_hex=palette.primary, font_family=palette.font_family, bold=True,
        )
        _add_textbox(
            slide, cx + Inches(0.2), card_top + Inches(1.06), cw - Inches(0.4), Inches(2.2),
            desc,
            font_size=13, color_hex=palette.text, font_family=palette.font_family, line_spacing=1.4,
        )


def _render_showcase_quote_slide(
    slide: Any,
    slide_data: dict[str, Any],
    palette: DeckPalette,
    deck_title: str,
    total_slides: int,
) -> None:
    _render_header_and_footer(slide, slide_data, palette, deck_title, total_slides)

    highlight_img = _resolve_slide_image(slide_data)
    bullets = slide_data.get("bullets") or []
    quote = slide_data.get("body_text") or "样章已备妥，欢迎现场试读完整首章。"

    if highlight_img is not None:
        # Left narrowed quote + metrics stack (width = 7.65 in), right framed highlight still
        panel_x = Inches(0.75)
        panel_w = Inches(7.65)
        top_y = Inches(1.98)

        # Top dark editorial quote card
        quote_h = Inches(2.72)
        _add_rect(slide, panel_x, top_y, panel_w, quote_h, fill_hex=palette.cover_bg, rounded=True)
        _add_rect(slide, panel_x + Inches(0.36), top_y + Inches(0.28), Inches(0.65), Inches(0.05), fill_hex=palette.accent)
        _add_textbox(
            slide, panel_x + Inches(0.36), top_y + Inches(0.44), panel_w - Inches(0.72), Inches(0.34),
            "首章 / 样章高能节选",
            font_size=12, color_hex=palette.on_dark_muted, font_family=palette.font_family, bold=True,
        )
        _add_textbox(
            slide,
            panel_x + Inches(0.36),
            top_y + Inches(0.86),
            panel_w - Inches(0.72),
            Inches(1.68),
            quote,
            font_size=17,
            color_hex=palette.on_dark,
            font_family=palette.font_family,
            line_spacing=1.45,
        )

        # Bottom compact stats & style anchor strip
        strip_y = top_y + quote_h + Inches(0.20)
        strip_h = Inches(1.63)
        _add_rect(
            slide, panel_x, strip_y, panel_w, strip_h,
            fill_hex=palette.card_bg, border_hex=palette.card_border, rounded=True,
        )
        items = bullets[:3]
        cnt = max(1, len(items))
        inner_pad = 0.24
        col_gap = 0.20
        col_w_in = (7.65 - inner_pad * 2 - col_gap * (cnt - 1)) / cnt
        for idx, item in enumerate(items):
            head, desc = _split_heading_desc(item)
            ix = Inches(0.75 + inner_pad + idx * (col_w_in + col_gap))
            iw = Inches(col_w_in)
            _add_rect(slide, ix, strip_y + Inches(0.22), Inches(0.06), Inches(1.16), fill_hex=palette.accent)
            _add_textbox(
                slide, ix + Inches(0.16), strip_y + Inches(0.20), iw - Inches(0.18), Inches(0.32),
                head or "亮点",
                font_size=12, color_hex=palette.muted, font_family=palette.font_family, bold=True,
            )
            _add_textbox(
                slide, ix + Inches(0.16), strip_y + Inches(0.54), iw - Inches(0.18), Inches(0.92),
                desc,
                font_size=12, color_hex=palette.text, font_family=palette.font_family, line_spacing=1.28,
            )

        # Right framed highlight still
        _add_cropped_picture(
            slide,
            highlight_img,
            Inches(8.72),
            Inches(1.98),
            Inches(3.86),
            Inches(4.55),
            border_hex=palette.card_border,
        )
        return

    # Left panel: stats & style anchor
    left_x = Inches(0.75)
    left_w = Inches(4.85)
    top_y = Inches(1.96)
    panel_h = Inches(4.56)
    _add_rect(
        slide, left_x, top_y, left_w, panel_h,
        fill_hex=palette.card_bg, border_hex=palette.card_border, rounded=True,
    )
    _add_textbox(
        slide, left_x + Inches(0.28), top_y + Inches(0.26), left_w - Inches(0.56), Inches(0.44),
        "文本实绩与风格锚点",
        font_size=16, color_hex=palette.primary, font_family=palette.font_family, bold=True,
    )
    cur_y = top_y + Inches(0.92)
    for item in bullets[:3]:
        head, desc = _split_heading_desc(item)
        _add_rect(slide, left_x + Inches(0.28), cur_y + Inches(0.06), Inches(0.07), Inches(0.86), fill_hex=palette.accent)
        _add_textbox(
            slide, left_x + Inches(0.48), cur_y, left_w - Inches(0.76), Inches(0.34),
            head or "亮点",
            font_size=13, color_hex=palette.muted, font_family=palette.font_family, bold=True,
        )
        _add_textbox(
            slide, left_x + Inches(0.48), cur_y + Inches(0.32), left_w - Inches(0.76), Inches(0.68),
            desc,
            font_size=14, color_hex=palette.text, font_family=palette.font_family,
        )
        cur_y += Inches(1.16)

    # Right panel: dark editorial quote showcase
    right_x = Inches(5.95)
    right_w = Inches(6.63)
    _add_rect(slide, right_x, top_y, right_w, panel_h, fill_hex=palette.cover_bg, rounded=True)
    _add_rect(slide, right_x + Inches(0.45), top_y + Inches(0.45), Inches(0.7), Inches(0.06), fill_hex=palette.accent)
    _add_textbox(
        slide, right_x + Inches(0.45), top_y + Inches(0.68), right_w - Inches(0.9), Inches(0.42),
        "首章 / 样章高能节选",
        font_size=13, color_hex=palette.on_dark_muted, font_family=palette.font_family, bold=True,
    )
    _add_textbox(
        slide,
        right_x + Inches(0.45),
        top_y + Inches(1.32),
        right_w - Inches(0.9),
        Inches(2.85),
        quote,
        font_size=20,
        color_hex=palette.on_dark,
        font_family=palette.font_family,
        line_spacing=1.55,
    )


def render_ip_deck_pptx(
    slides: list[dict[str, Any]],
    output_path: Path,
    *,
    theme: str = "modern",
    deck_title: str = "IP 商业路演提案",
) -> Path:
    """将结构化 10 页提案渲染为真实可打开的 16:9 ``.pptx`` 文件。"""
    palette = THEME_PALETTES.get(theme, THEME_PALETTES["modern"])
    prs = Presentation()
    prs.slide_width = SLIDE_WIDTH
    prs.slide_height = SLIDE_HEIGHT
    blank_layout = prs.slide_layouts[6]
    total = len(slides)

    for slide_data in slides:
        slide = prs.slides.add_slide(blank_layout)
        layout = slide_data.get("layout", "two_column_cards")

        if layout == "title_hero":
            _render_cover_slide(slide, slide_data, palette)
        elif layout == "kpi_overview":
            _render_kpi_overview_slide(slide, slide_data, palette, deck_title, total)
        elif layout == "three_columns":
            _render_columns_slide(slide, slide_data, palette, deck_title, total)
        elif layout == "timeline":
            _render_timeline_slide(slide, slide_data, palette, deck_title, total)
        elif layout == "showcase_quote":
            _render_showcase_quote_slide(slide, slide_data, palette, deck_title, total)
        else:
            _render_two_column_cards_slide(slide, slide_data, palette, deck_title, total)

        notes = slide_data.get("speaker_notes")
        if notes:
            slide.notes_slide.notes_text_frame.text = str(notes)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output_path))
    return output_path


# ---------------------------------------------------------------------------
# Main Public Entry
# ---------------------------------------------------------------------------


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(json.dumps(payload, ensure_ascii=False, indent=2))
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def generate_novel_ip_deck(
    novel_dir: Path,
    *,
    output_workspace: Path = Path("workspace"),
    audience: str = "影视制片方 / 出版编辑",
    theme: str = "modern",
    decision_gate: Any | None = None,
    use_asset_bible_stills: bool = True,
) -> dict[str, Any]:
    """从小说项目一键生成 10 页 IP 商业路演提案 PPT 与标准工作区项目。

    Args:
        novel_dir: 小说项目目录（包含 ``novel.json``）。
        output_workspace: 工作区根目录，默认 ``workspace``，PPT 项目写入
            ``{output_workspace}/ppt/{project_id}/``。
        audience: 目标受众定位（如 ``影视制片方 / 出版编辑``）。
        theme: 主题色板（``modern`` / ``business`` / ``creative`` / ``tech``）。
        decision_gate: 可选 ``LiquidAI/d1-2B`` 决策引擎实例。
        use_asset_bible_stills: 是否自动挂载资产圣经中的关键剧照（封面/世界观/主角/样章高光）。

    Returns:
        包含 ``project_id``、``novel_id``、``title``、``theme``、``audience``、
        ``slide_count``、``pptx_path``、``pptx_url``、``qc_report``、``slides``、
        ``attached_stills``、``visual_assets_count`` 的字典。
    """
    novel_path = Path(novel_dir)
    novel_json_path = novel_path / "novel.json"
    if not novel_json_path.is_file():
        raise FileNotFoundError(f"novel.json not found in: {novel_path}")

    novel_data = json.loads(novel_json_path.read_text(encoding="utf-8"))
    raw_novel_id = str(novel_data.get("novel_id") or novel_path.name)
    safe_novel_id = _sanitize_novel_id(raw_novel_id)
    novel_title = _clean_text(novel_data.get("title") or raw_novel_id)
    deck_title = f"《{novel_title}》IP 路演提案"

    resolved_theme = theme if theme in THEME_PALETTES else "modern"
    chapter_stats = _load_written_chapters(novel_path, novel_data)
    slides = build_novel_ip_slides(novel_data, chapter_stats, audience=audience)

    # Resolve & attach validated hero stills from Asset Bible (or rendered storyboards)
    attached_stills: dict[str, str] = {}
    if use_asset_bible_stills:
        hero_images = resolve_deck_hero_images(novel_path)
        slot_targets: dict[str, dict[str, Any] | None] = {
            "cover": next((s for s in slides if s.get("slide_number") == 1), None),
            "world": next((s for s in slides if s.get("slide_number") == 4), None),
            "protagonist": next((s for s in slides if s.get("slide_number") == 5), None),
            "highlight": next(
                (s for s in slides if s.get("layout") == "showcase_quote"), None
            ),
        }
        for slot, target_slide in slot_targets.items():
            if target_slide is None or slot not in hero_images:
                continue
            abs_img, rel_img = hero_images[slot]
            target_slide["_image_path"] = str(abs_img)
            target_slide["image_rel_path"] = rel_img
            attached_stills[slot] = rel_img

    # Create standard PPT workspace project directory
    project_id = f"ppt_ip_{safe_novel_id}_{uuid4().hex[:6]}"
    workspace_root = Path(output_workspace)
    project_dir = workspace_root / "ppt" / project_id
    project_dir.mkdir(parents=True, exist_ok=True)

    # Render real .pptx file
    pptx_path = project_dir / "output.pptx"
    render_ip_deck_pptx(
        slides,
        pptx_path,
        theme=resolved_theme,
        deck_title=f"《{novel_title}》",
    )

    # Strip internal filesystem paths before persisting JSON or returning API payload
    for s in slides:
        s.pop("_image_path", None)

    visual_assets_count = len(attached_stills)

    # Run layout QC (deterministic + optional d1-2B)
    qc_report = run_ppt_layout_qc(slides, decision_gate=decision_gate)

    now_iso = datetime.now(timezone.utc).isoformat()

    # Persist slides.json (consumed by layout-qc & frontend)
    slides_payload = {
        "project_id": project_id,
        "novel_id": raw_novel_id,
        "title": deck_title,
        "theme": resolved_theme,
        "audience": audience,
        "source_type": "novel_ip_deck",
        "created_at": now_iso,
        "slide_count": len(slides),
        "slides": slides,
        "qc_report": qc_report,
        "attached_stills": attached_stills,
        "visual_assets_count": visual_assets_count,
    }
    _atomic_write_json(project_dir / "slides.json", slides_payload)

    # Persist checkpoint.json so existing GET /api/ppt and GET /api/ppt/{id} recognize it 100%
    outline_entries = [
        {
            "page_number": s["slide_number"],
            "title": s["title"],
            "subtitle": s.get("subtitle", ""),
            "purpose": s.get("subtitle", ""),
            "layout": s.get("layout", ""),
            "key_points": list(s.get("bullets") or []),
            "bullet_points": list(s.get("bullets") or []),
            "speaker_notes": s.get("speaker_notes", ""),
        }
        for s in slides
    ]
    checkpoint_payload = {
        "stage": "completed",
        "timestamp": now_iso,
        "data": {
            "project_id": project_id,
            "novel_id": raw_novel_id,
            "title": deck_title,
            "theme": resolved_theme,
            "audience": audience,
            "source": "novel_ip_deck",
            "source_type": "novel_ip_deck",
            "quality_report": qc_report,
            "attached_stills": attached_stills,
            "visual_assets_count": visual_assets_count,
            "stages": {
                "outline": {"data": outline_entries},
                "design": {"theme": resolved_theme, "slide_count": len(slides)},
            },
        },
    }
    _atomic_write_json(project_dir / "checkpoint.json", checkpoint_payload)

    log.info(
        "Generated Novel IP Deck: project_id=%s novel=%s slides=%d stills=%d theme=%s qc=%.2f",
        project_id,
        raw_novel_id,
        len(slides),
        visual_assets_count,
        resolved_theme,
        qc_report["overall_score"],
    )

    return {
        "project_id": project_id,
        "novel_id": raw_novel_id,
        "title": deck_title,
        "theme": resolved_theme,
        "audience": audience,
        "slide_count": len(slides),
        "pptx_path": str(pptx_path),
        "pptx_url": f"/api/ppt/{project_id}/download",
        "qc_report": qc_report,
        "slides": slides,
        "attached_stills": attached_stills,
        "visual_assets_count": visual_assets_count,
    }
