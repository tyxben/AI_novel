"""平台发行合规审查、分平台爆款包装与 3:4 宣发海报生成工具包（v4.2）。

提供三大核心出版发行能力：
1. ``run_compliance_check``：内置面向中文网文/出版场景的分级敏感词与合规风控词库
   （血腥暴力 / 低俗擦边 / 涉政敏感 / 赌博诈骗导流 / 违禁广告引流 + 自定义禁用词），
   避免对正常仙侠/玄幻/悬疑常用词造成误报，输出精准定位片段与改写建议。
2. ``generate_publishing_packaging``：按目标平台（番茄小说 / 起点读书 / 晋江文学城 / 小红书推文）
   生成定制化的候选书名、双版本简介、前三章标题升级建议与推文文案；
   配置 LLM Key 时走云端模型严格 JSON 产出，无 Key 或异常时无缝降级至本地高定规则引擎。
3. ``render_promo_card_image``：使用 Pillow 渲染 ``1080x1440``（3:4 小红书/抖音宣发比例）
   高清 PNG 宣发海报（支持 ``ink_gold`` / ``crimson_noir`` / ``jade_mist`` 三套配色），
   自动融合资产圣经锁定剧照或大气渐变底图并原子落盘。
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from src.novel.services.asset_bible import resolve_deck_hero_images

log = logging.getLogger("novel.publishing_kit")

_CHAPTER_FILE_RE = re.compile(r"^chapter_(\d+)\.(json|txt)$", re.IGNORECASE)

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

PLATFORM_LABELS: dict[str, str] = {
    "tomato": "番茄小说",
    "qidian": "起点读书",
    "jinjiang": "晋江文学城",
    "xiaohongshu": "小红书推文",
}

VALID_PROMO_STYLES: tuple[str, ...] = ("ink_gold", "crimson_noir", "jade_mist")

_PROMO_WIDTH = 1080
_PROMO_HEIGHT = 1440

_CJK_FONT_CANDIDATES: tuple[str, ...] = (
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyh.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

# ---------------------------------------------------------------------------
# Curated Chinese Web-Novel Compliance Lexicon
# (Carefully excludes everyday fantasy/wuxia/xianxia terms to avoid false positives)
# ---------------------------------------------------------------------------

COMPLIANCE_LEXICON: dict[str, list[tuple[str, str, str]]] = {
    "血腥暴力": [
        ("肢解碎尸", "high", "删去极端肢解细节，改为侧面环境描写或目击者反应留白"),
        ("凌迟处死", "high", "弱化酷刑过程，改为一句结果性交代避免极端暴力描写"),
        ("剥皮抽筋", "high", "避免极端残忍刑罚描写，改用冷峻压迫感替代"),
        ("开膛破肚", "high", "删去脏器暴露等直白画面，侧重冷兵器交锋的留白"),
        ("割腕自杀", "high", "弱化具体自残动作描写，避免对读者产生不良示范"),
        ("自杀教程", "high", "严禁出现自残或自杀方法诱导，请立即删除"),
        ("制作炸药", "high", "严禁出现现实危险爆炸物配制步骤，改为虚构符箓/机关"),
        ("血肉横飞", "medium", "建议淡化直白血腥词，突出招式节奏与战局张力"),
        ("虐杀", "medium", "弱化施虐感官细节，聚焦角色动机与冲突推进"),
    ],
    "低俗擦边": [
        ("强暴", "high", "网文审核红线：请删除性暴力描写，改为胁迫对峙与及时反制"),
        ("轮奸", "high", "严禁涉及恶性性侵害桥段，请彻底改写冲突动机"),
        ("迷奸", "high", "严禁涉及下药性侵描写，建议改为设局夺宝或套取情报"),
        ("裸体纠缠", "high", "删去露骨身体描写，改为氛围留白或场景切镜"),
        ("色情", "high", "移除露骨涉黄用语，保持克制的情感张力"),
        ("淫秽", "high", "移除低俗词汇，提升书面质感"),
        ("春宫图", "medium", "避免过度色情联想，建议替换为古画/秘卷等常规道具"),
        ("一夜情", "low", "部分平台对擦边感情词较敏感，建议改为含蓄情感表达"),
    ],
    "涉政敏感": [
        ("颠覆政权", "high", "避免现实政治敏感表述，架空题材请使用虚构宗门/王朝措辞"),
        ("分裂国家", "high", "严禁触及国家主权与领土完整敏感表达"),
        ("邪教组织", "high", "架空反派请使用虚构教派称谓，避免现实敏感定性"),
        ("政治迫害", "high", "避免现实政治映射，请替换为架空权谋与利益倾轧"),
        ("非法游行", "medium", "避免映射现实群体事件，建议改为虚构城邦风波"),
        ("贪官污吏", "low", "古风架空语境可用，但需注意避免影射现实机构或人物"),
    ],
    "赌博诈骗导流": [
        ("网络赌博", "high", "严禁涉及网络赌博表述，请删除或改为架空博弈情节"),
        ("博彩平台", "high", "涉嫌博彩导流违禁词，请立即删除"),
        ("洗钱套现", "high", "避免现实违法犯罪操作细节，建议高度泛化处理"),
        ("电信诈骗教程", "high", "严禁描写可复现的诈骗手法与话术"),
        ("刷单兼职", "high", "典型诈骗引流词，请立即删除"),
        ("高利贷套路", "medium", "建议弱化现实非法放贷细节，避免触发平台风控"),
    ],
    "违禁广告引流": [
        ("加微信", "high", "平台严禁正文夹带私域联系方式引流，请立即删除"),
        ("加QQ", "high", "平台严禁正文夹带私域联系方式引流，请立即删除"),
        ("扫码领取", "high", "平台严禁正文植入营销引流文案，请立即删除"),
        ("免费领红包", "high", "涉嫌违规营销诱导，请立即删除"),
        ("微信号", "medium", "避免在正文中出现私域账号引导词"),
        ("点击链接", "medium", "正文不应出现外链跳转诱导词，建议移除"),
    ],
}

_MAX_FINDINGS = 120


# ---------------------------------------------------------------------------
# Internal Utilities
# ---------------------------------------------------------------------------


def _sanitize_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(raw_id or "").strip())
    return cleaned or "novel"


def _has_symlink_component(path: Path, stop_at: Path) -> bool:
    cur = path
    stop_norm = stop_at.resolve()
    while True:
        if cur.is_symlink():
            return True
        if cur == stop_at:
            break
        try:
            if cur.resolve() == stop_norm:
                break
        except Exception:
            return True
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def _safe_file_within(path: Path, allowed_root: Path) -> Path | None:
    root_resolved = allowed_root.resolve()
    try:
        if path.is_symlink() or _has_symlink_component(path, allowed_root):
            return None
        resolved = path.resolve()
    except Exception:
        return None
    if not resolved.is_relative_to(root_resolved) or resolved == root_resolved:
        return None
    if not resolved.is_file():
        return None
    return resolved


def _load_novel_json(novel_root: Path) -> dict[str, Any]:
    novel_json = _safe_file_within(novel_root / "novel.json", novel_root)
    if novel_json is None:
        raise FileNotFoundError(f"novel.json not found in: {novel_root}")
    data = json.loads(novel_json.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid novel.json format in: {novel_root}")
    return data


def _collect_chapters(
    novel_root: Path,
    novel_data: dict[str, Any],
) -> list[tuple[int, str, str]]:
    chapters_dir = novel_root / "chapters"
    if not chapters_dir.is_dir() or chapters_dir.is_symlink():
        return []

    outline_titles: dict[int, str] = {}
    for ch in (novel_data.get("outline") or {}).get("chapters") or []:
        if isinstance(ch, dict) and ch.get("chapter_number") is not None:
            try:
                num = int(ch["chapter_number"])
                t = str(ch.get("title") or "").strip()
                if num >= 1 and t:
                    outline_titles[num] = t
            except (TypeError, ValueError):
                continue

    by_num: dict[int, dict[str, Path]] = {}
    for cand in sorted(chapters_dir.iterdir()):
        safe = _safe_file_within(cand, chapters_dir)
        if safe is None:
            continue
        m = _CHAPTER_FILE_RE.match(safe.name)
        if not m:
            continue
        ch_num = int(m.group(1))
        if ch_num < 1:
            continue
        by_num.setdefault(ch_num, {})[m.group(2).lower()] = safe

    results: list[tuple[int, str, str]] = []
    for ch_num in sorted(by_num):
        files = by_num[ch_num]
        title = outline_titles.get(ch_num, f"第{ch_num}章")
        text = ""
        if "json" in files:
            try:
                data = json.loads(files["json"].read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    title = str(data.get("title") or title).strip() or title
                    text = str(
                        data.get("full_text") or data.get("text") or data.get("content") or ""
                    ).strip()
            except Exception as exc:
                log.warning("读取章节 JSON 失败 %s: %s", files["json"], exc)
        if not text and "txt" in files:
            try:
                text = files["txt"].read_text(encoding="utf-8").strip()
            except Exception as exc:
                log.warning("读取章节 TXT 失败 %s: %s", files["txt"], exc)
        if text:
            results.append((ch_num, title, text))

    return results


def _extract_protagonist_name(novel_data: dict[str, Any]) -> str:
    pnames = novel_data.get("protagonist_names")
    if isinstance(pnames, list):
        for n in pnames:
            if isinstance(n, str) and n.strip():
                return n.strip()

    main_sl = (novel_data.get("outline") or {}).get("main_storyline")
    if isinstance(main_sl, dict):
        p = str(main_sl.get("protagonist") or "").strip()
        if p:
            return p

    chars = novel_data.get("characters")
    if isinstance(chars, list):
        for c in chars:
            if isinstance(c, dict):
                role = str(c.get("role") or "")
                name = str(c.get("name") or "").strip()
                if name and any(k in role for k in ("主角", "男主", "女主", "protagonist")):
                    return name
        for c in chars:
            if isinstance(c, dict) and str(c.get("name") or "").strip():
                return str(c["name"]).strip()
            if isinstance(c, str) and c.strip():
                return c.strip()

    return "主角"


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
        log.debug("LLM 客户端创建跳过，回退离线规则模式: %s", exc)
        return None


@functools.lru_cache(maxsize=32)
def _load_cjk_font_cached(
    size: int,
    candidates: tuple[str, ...],
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for font_path in candidates:
        if os.path.isfile(font_path):
            try:
                return ImageFont.truetype(font_path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return _load_cjk_font_cached(size, _CJK_FONT_CANDIDATES)


_PILLOW_UNSUPPORTED_EMOJI_RE = re.compile(
    "["
    "\u2300-\u23ff"
    "\u2600-\u27bf"
    "\ufe0e\ufe0f"
    "\u200d"
    "\U0001f000-\U0001faff"
    "]+"
)

# Chinese kinsoku (避头尾标点) sets for clean CJK line wrapping
_NO_LINE_START_PUNCT: frozenset[str] = frozenset(
    "。！？，、；：”’》】）·…—!?,.;:)]}」』〉〕"
)
_NO_LINE_END_PUNCT: frozenset[str] = frozenset("“‘《【（([{「『〈〔")

# Exact top/bottom gradient palette pairs rendered by character_portrait._render_offline_portrait_card
_OFFLINE_PORTRAIT_PALETTES: tuple[tuple[tuple[int, int, int], tuple[int, int, int]], ...] = (
    ((12, 18, 36), (8, 11, 20)),
    ((22, 15, 36), (10, 9, 20)),
    ((12, 24, 34), (8, 12, 18)),
)


def _sanitize_pillow_text(text: str) -> str:
    """Strip emojis, pictographs, and variation selectors unsupported by CJK Pillow fonts."""
    cleaned = _PILLOW_UNSUPPORTED_EMOJI_RE.sub("", str(text or ""))
    return " ".join(cleaned.strip().split())


def _rgb_close(a: tuple[int, int, int], b: tuple[int, int, int], tol: int = 3) -> bool:
    return (
        abs(a[0] - b[0]) <= tol
        and abs(a[1] - b[1]) <= tol
        and abs(a[2] - b[2]) <= tol
    )


def _is_offline_placeholder_card(path: Path) -> bool:
    """Detect Pillow-rendered offline character portrait cards (via PNG metadata or exact legacy signature)."""
    try:
        with Image.open(path) as img:
            if str(img.info.get("ai_novel_card_type") or "").strip().lower() == "offline_portrait":
                return True

            # Legacy fallback for offline portrait cards generated before PNG metadata chunk was added:
            # exact 768x1024 dimensions + portrait_* filename + exact 3-palette vertical gradient corners + gold frame.
            if not path.name.lower().startswith("portrait_"):
                return False
            if img.size != (768, 1024):
                return False

            rgb_img = img.convert("RGB")
            top_left = rgb_img.getpixel((0, 0))
            top_mid = rgb_img.getpixel((384, 0))
            top_right = rgb_img.getpixel((767, 0))
            bot_left = rgb_img.getpixel((0, 1023))
            bot_right = rgb_img.getpixel((767, 1023))

            palette_matched = any(
                _rgb_close(top_left, top_rgb)
                and _rgb_close(top_mid, top_rgb)
                and _rgb_close(top_right, top_rgb)
                and _rgb_close(bot_left, bot_rgb)
                and _rgb_close(bot_right, bot_rgb)
                for top_rgb, bot_rgb in _OFFLINE_PORTRAIT_PALETTES
            )
            if not palette_matched:
                return False

            # Double-check outer gold cinematic frame corner at m_outer = int(768 * 0.036) = 27
            frame_px = rgb_img.getpixel((27, 27))
            return (
                frame_px[0] >= 175
                and frame_px[1] >= 140
                and frame_px[2] <= 125
                and frame_px[0] > frame_px[1] > frame_px[2]
            )
    except Exception:
        return False


def _measure_text_w(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> int:
    if not text:
        return 0
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0])


def _wrap_text_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 4,
) -> list[str]:
    """Pixel-width text wrapper with Chinese kinsoku (避头尾标点) support."""
    cleaned = _sanitize_pillow_text(text)
    if not cleaned:
        return []

    all_lines: list[str] = []
    buf = ""
    for ch in cleaned:
        if not buf and ch == " ":
            continue
        if not buf and ch in _NO_LINE_START_PUNCT and all_lines:
            all_lines[-1] = all_lines[-1] + ch
            continue

        cand = buf + ch
        if _measure_text_w(draw, cand, font) <= max_width or not buf:
            buf = cand
            continue

        # Overflow: break cleanly while honoring Chinese kinsoku rules
        if ch == " ":
            all_lines.append(buf.rstrip())
            buf = ""
            continue

        if ch in _NO_LINE_START_PUNCT:
            # Pull preceding char(s) down with forbidden line-start punctuation so no line starts with it
            cut = len(buf) - 1
            while cut > 0 and buf[cut] in _NO_LINE_START_PUNCT:
                cut -= 1
            while cut > 0 and buf[cut - 1] in _NO_LINE_END_PUNCT:
                cut -= 1
            if cut > 0:
                candidate_next = buf[cut:].lstrip() + ch
                if (
                    candidate_next
                    and candidate_next[0] not in _NO_LINE_START_PUNCT
                    and _measure_text_w(draw, candidate_next, font) <= max_width
                ):
                    all_lines.append(buf[:cut].rstrip())
                    buf = candidate_next
                    continue
            # Rare edge case (e.g., ultra-narrow box or pure punctuation): hang punctuation onto current line
            buf = buf + ch
            continue

        # Avoid leaving opening quotes/brackets dangling at the end of a line
        cut = len(buf)
        while cut > 0 and buf[cut - 1] in _NO_LINE_END_PUNCT:
            cut -= 1
        if 0 < cut < len(buf):
            candidate_next = buf[cut:] + ch
            if _measure_text_w(draw, candidate_next, font) <= max_width:
                all_lines.append(buf[:cut].rstrip())
                buf = candidate_next
                continue

        all_lines.append(buf.rstrip())
        buf = ch

    if buf.strip():
        all_lines.append(buf.rstrip())

    if len(all_lines) <= max_lines:
        return all_lines

    lines = all_lines[:max_lines]
    last = lines[-1].rstrip()
    while last and last[-1] in _NO_LINE_END_PUNCT:
        last = last[:-1]
    while len(last) > 1 and _measure_text_w(draw, last + "…", font) > max_width:
        last = last[:-1]
        while len(last) > 1 and last[-1] in _NO_LINE_END_PUNCT:
            last = last[:-1]
    lines[-1] = (last if last else lines[-1][:1]) + "…"
    return lines


# ---------------------------------------------------------------------------
# 1. Compliance Check
# ---------------------------------------------------------------------------


def run_compliance_check(
    novel_dir: Path,
    *,
    chapters: list[int] | None = None,
    custom_words: list[str] | None = None,
) -> dict[str, Any]:
    """Scan novel chapters against curated Chinese web-novel compliance rules and custom words."""
    novel_root = Path(novel_dir).resolve()
    novel_data = _load_novel_json(novel_root)
    novel_id = str(novel_data.get("novel_id") or novel_data.get("id") or novel_root.name).strip() or novel_root.name

    all_chapters = _collect_chapters(novel_root, novel_data)
    if chapters:
        wanted = {int(c) for c in chapters}
        selected = [item for item in all_chapters if item[0] in wanted]
    else:
        selected = all_chapters

    # Compile active rule list: (category, keyword, severity, suggestion, pattern)
    rules: list[tuple[str, str, str, str, re.Pattern[str]]] = []
    for category, entries in COMPLIANCE_LEXICON.items():
        for kw, severity, suggestion in entries:
            rules.append(
                (category, kw, severity, suggestion, re.compile(re.escape(kw), re.IGNORECASE))
            )

    seen_custom: set[str] = set()
    for raw_word in custom_words or []:
        word = str(raw_word or "").strip()
        if not word or word.lower() in seen_custom:
            continue
        seen_custom.add(word.lower())
        rules.append(
            (
                "自定义禁用词",
                word,
                "high",
                f"命中自定义禁用词「{word}」，请按项目发行规范替换或删改",
                re.compile(re.escape(word), re.IGNORECASE),
            )
        )

    high_count = 0
    medium_count = 0
    low_count = 0
    category_counts: dict[str, int] = {}
    findings: list[dict[str, Any]] = []

    for ch_num, ch_title, ch_text in selected:
        haystack = f"{ch_title}\n{ch_text}"
        for category, kw, severity, suggestion, pattern in rules:
            for match in pattern.finditer(haystack):
                if severity == "high":
                    high_count += 1
                elif severity == "medium":
                    medium_count += 1
                else:
                    low_count += 1
                category_counts[category] = category_counts.get(category, 0) + 1

                if len(findings) < _MAX_FINDINGS:
                    start = max(0, match.start() - 18)
                    end = min(len(haystack), match.end() + 22)
                    snippet_raw = re.sub(r"\s+", " ", haystack[start:end]).strip()
                    prefix = "…" if start > 0 else ""
                    suffix = "…" if end < len(haystack) else ""
                    findings.append(
                        {
                            "chapter_number": ch_num,
                            "chapter_title": ch_title,
                            "category": category,
                            "severity": severity,
                            "keyword": kw,
                            "snippet": f"{prefix}{snippet_raw}{suffix}",
                            "suggestion": suggestion,
                        }
                    )

    score = round(
        max(0.0, 100.0 - high_count * 12.0 - medium_count * 4.0 - low_count * 1.5),
        1,
    )
    return {
        "novel_id": novel_id,
        "passed": high_count == 0,
        "compliance_score": score,
        "total_chapters_scanned": len(selected),
        "high_count": high_count,
        "medium_count": medium_count,
        "low_count": low_count,
        "category_counts": category_counts,
        "findings": findings,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# 2. Platform Publishing Packaging (LLM + Deterministic Offline Rule Engine)
# ---------------------------------------------------------------------------


def _extract_world_brief(novel_data: dict[str, Any]) -> str:
    ws = novel_data.get("world_setting")
    if isinstance(ws, str):
        return ws.strip()[:120]
    if isinstance(ws, dict):
        parts: list[str] = []
        for k in ("era", "location", "power_system", "summary"):
            val = ws.get(k)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
        factions = ws.get("factions")
        if isinstance(factions, list):
            names = [
                str(f.get("name") or "").strip()
                for f in factions[:3]
                if isinstance(f, dict) and str(f.get("name") or "").strip()
            ]
            if names:
                parts.append("势力：" + "、".join(names))
        return "；".join(parts)[:160]
    return ""


def _parse_packaging_llm_json(
    raw_content: str,
    *,
    platform_label: str,
) -> dict[str, Any] | None:
    text = (raw_content or "").strip()
    if not text:
        return None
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

    # Validate title_candidates
    raw_titles = data.get("title_candidates")
    if not isinstance(raw_titles, list) or len(raw_titles) < 1:
        return None
    title_candidates: list[dict[str, str]] = []
    for item in raw_titles[:3]:
        if isinstance(item, dict) and str(item.get("title") or "").strip():
            title_candidates.append(
                {
                    "title": str(item["title"]).strip(),
                    "hook_angle": str(item.get("hook_angle") or "强冲突开篇切入").strip(),
                    "score_hint": str(item.get("score_hint") or "高点击潜力").strip(),
                }
            )
    if not title_candidates:
        return None

    # Validate blurbs
    raw_blurbs = data.get("blurbs")
    blurbs: list[dict[str, str]] = []
    if isinstance(raw_blurbs, list):
        for item in raw_blurbs[:2]:
            if isinstance(item, dict) and str(item.get("content") or "").strip():
                blurbs.append(
                    {
                        "style": str(item.get("style") or "推荐简介").strip(),
                        "content": str(item["content"]).strip(),
                    }
                )
    if len(blurbs) < 2:
        return None

    # Validate chapter_title_upgrades
    raw_upgrades = data.get("chapter_title_upgrades")
    chapter_title_upgrades: list[dict[str, Any]] = []
    if isinstance(raw_upgrades, list):
        for item in raw_upgrades[:3]:
            if not isinstance(item, dict):
                continue
            try:
                ch_num = int(item.get("chapter_number", 0))
            except (TypeError, ValueError):
                continue
            if ch_num < 1:
                continue
            sugs = [
                str(s).strip()
                for s in (item.get("suggested_titles") or [])
                if str(s).strip()
            ][:2]
            if sugs:
                chapter_title_upgrades.append(
                    {
                        "chapter_number": ch_num,
                        "original_title": str(item.get("original_title") or f"第{ch_num}章").strip(),
                        "suggested_titles": sugs,
                    }
                )

    # Validate promo_posts
    raw_posts = data.get("promo_posts")
    promo_posts: list[dict[str, Any]] = []
    if isinstance(raw_posts, list):
        for item in raw_posts[:3]:
            if not isinstance(item, dict):
                continue
            headline = str(item.get("headline") or "").strip()
            body = str(item.get("body") or "").strip()
            if headline and body:
                tags = [
                    str(t).strip().lstrip("#")
                    for t in (item.get("hashtags") or [])
                    if str(t).strip()
                ]
                promo_posts.append(
                    {
                        "platform": str(item.get("platform") or platform_label).strip(),
                        "headline": headline,
                        "body": body,
                        "hashtags": [f"#{t}" for t in tags] if tags else [f"#{platform_label}"],
                    }
                )
    if not promo_posts:
        return None

    return {
        "title_candidates": title_candidates,
        "blurbs": blurbs,
        "chapter_title_upgrades": chapter_title_upgrades,
        "promo_posts": promo_posts,
    }


def _offline_build_packaging(
    *,
    platform: str,
    platform_label: str,
    title: str,
    genre: str,
    theme: str,
    synopsis: str,
    protagonist: str,
    world_brief: str,
    core_conflict: str,
    stakes: str,
    tags: list[str],
    early_chapters: list[tuple[int, str, str]],
) -> dict[str, Any]:
    g = genre or "原创"
    conflict_text = core_conflict or theme or f"{protagonist}在绝境中破局逆袭"
    stakes_text = stakes or f"稍有不慎，{protagonist}与身边之人便将万劫不复"
    summary_text = synopsis or theme or f"{protagonist}卷入{g}风暴中心，步步为营改写命局。"
    clean_tags = [t.lstrip("#") for t in tags if isinstance(t, str) and t.strip()][:4]
    base_hashtags = [f"#{title}", f"#{g}小说", *[f"#{t}" for t in clean_tags]]
    # Deduplicate hashtags preserving order
    dedup_tags: list[str] = []
    for ht in base_hashtags:
        if ht not in dedup_tags:
            dedup_tags.append(ht)

    first_ch_title = early_chapters[0][1] if early_chapters else "命运初启"
    first_excerpt = (
        re.sub(r"\s+", " ", early_chapters[0][2])[:78].rstrip("，,、 ") + "……"
        if early_chapters and early_chapters[0][2]
        else summary_text[:78]
    )

    if platform == "tomato":
        title_candidates = [
            {
                "title": f"{title}：开局{first_ch_title}，我靠狠辣杀穿全场",
                "hook_angle": "番茄爆款直给式：书名即卖点，首章危机与爽点前置",
                "score_hint": "首屏点击率预期 S 级",
            },
            {
                "title": f"逼我入绝境？{protagonist}反手掀翻整座棋局！",
                "hook_angle": "强情绪反问句 + 压抑反杀预期，精准触发信息流点击",
                "score_hint": "黄金三章留存友好",
            },
            {
                "title": f"全员算计我那天，{protagonist}亮出了真正底牌",
                "hook_angle": "反差打脸 + 底牌悬念，适配快节奏追更读者",
                "score_hint": "完读与催更转化高",
            },
        ]
        blurbs = [
            {
                "style": "短爆款吸睛版",
                "content": (
                    f"【{g}高燃×绝境反杀】\n"
                    f"人人都以为{protagonist}已是弃子，却不知他早已布下死局反杀！\n"
                    f"{summary_text}\n"
                    f"当对手步步紧逼、{stakes_text}，{protagonist}只冷笑一声：“既然你们不给活路，那就别怪我掀了这张桌子！”"
                ),
            },
            {
                "style": "深度质感推荐版",
                "content": (
                    f"《{title}》是一部节奏凌厉、矛盾直给的{g}新作。"
                    f"故事围绕「{conflict_text}」层层推进，{world_brief + '。' if world_brief else ''}"
                    f"主角{protagonist}杀伐果断、绝不圣母，从《{first_ch_title}》起便高潮迭起，全程无注水，越追越上头。"
                ),
            },
        ]
        promo_posts = [
            {
                "platform": "番茄小说 / 抖音推文",
                "headline": f"熬夜追平《{title}》！{protagonist}开局《{first_ch_title}》直接封神！",
                "body": (
                    f"书荒的兄弟姐妹直接冲这本《{title}》！\n"
                    f"开篇就是高能名场面：{first_excerpt}\n"
                    f"主角{protagonist}不憋屈、不拖沓，面对「{conflict_text}」直接硬刚到底，爽点密集到根本停不下来！"
                ),
                "hashtags": [*dedup_tags, "#番茄小说推文", "#熬夜必看"],
            },
            {
                "platform": "番茄书圈置顶帖",
                "headline": f"《{title}》追更指南：为什么大家都夸{protagonist}这步棋走绝了？",
                "body": (
                    f"如果你喜欢强冲突、智商在线的{g}爽文，一定别错过《{title}》。"
                    f"{summary_text} 前三章全程高能，欢迎在评论区押注后续反转！"
                ),
                "hashtags": [*dedup_tags, "#爽文推荐", "#书荒拯救"],
            },
        ]
    elif platform == "qidian":
        title_candidates = [
            {
                "title": f"{title}",
                "hook_angle": "凝练大气核心意象，符合起点精品长篇品牌沉淀",
                "score_hint": "长线订阅与 IP 辨识度高",
            },
            {
                "title": f"{title}：从{first_ch_title}开始重塑秩序",
                "hook_angle": "宏大世界观 + 主角成长主线，凸显升级与破局厚重感",
                "score_hint": "男频核心读者匹配度高",
            },
            {
                "title": f"{protagonist}的{g}破局录",
                "hook_angle": "人物志视角 + 硬核设定感，吸引老书虫点开试读",
                "score_hint": "次日留存与书架率稳健",
            },
        ]
        blurbs = [
            {
                "style": "短爆款吸睛版",
                "content": (
                    f"{world_brief + '。' if world_brief else ''}"
                    f"{conflict_text}，{stakes_text}。\n"
                    f"{protagonist}于微末中拔剑而起，自《{first_ch_title}》一步踏入风云漩涡——"
                    f"这世间规矩既然已烂到根里，那便由我亲手重定！"
                ),
            },
            {
                "style": "深度质感推荐版",
                "content": (
                    f"《{title}》以扎实的{g}世界架构与冷静克制的叙事笔力，展开一段关于抗争与秩序重构的史诗。"
                    f"{summary_text} 全书伏笔草蛇灰线、人物群像立体，既有硬核智斗交锋，亦有酣畅淋漓的破局时刻。"
                ),
            },
        ]
        promo_posts = [
            {
                "platform": "起点本章说 / 书友圈",
                "headline": f"十年老书虫强推《{title}》：设定扎实、{protagonist}智商全程在线",
                "body": (
                    f"最近在追的一本硬核{g}好书《{title}》：\n"
                    f"世界观铺陈非常克制，开篇《{first_ch_title}》直接切入核心矛盾「{conflict_text}」。"
                    f"没有降智反派，每一步博弈都有逻辑支撑，强烈建议养肥党先加书架！"
                ),
                "hashtags": [*dedup_tags, "#起点读书", "#硬核网文", "#书单推荐"],
            },
            {
                "platform": "知乎盐选 / 推书专栏",
                "headline": f"有哪些设定惊艳、主角不降智的{g}小说？强推《{title}》",
                "body": (
                    f"推荐《{title}》：{summary_text}\n"
                    f"最打动我的是开篇质感——“{first_excerpt}”——寥寥数语立住人物风骨与危机张力。"
                ),
                "hashtags": [*dedup_tags, "#高质量小说", "#书荒必看"],
            },
        ]
    elif platform == "jinjiang":
        title_candidates = [
            {
                "title": f"{title}",
                "hook_angle": "凝练诗意四字/短词结构，极具晋江收藏夹审美辨识度",
                "score_hint": "榜单点击与收藏转化佳",
            },
            {
                "title": f"在{first_ch_title}之后",
                "hook_angle": "宿命感与情绪留白兼具，精准吸引剧情感情双强读者",
                "score_hint": "长评互动与营养液潜力高",
            },
            {
                "title": f"{protagonist}不肯俯首的那一夜",
                "hook_angle": "高光人物弧光 + 强宿命张力，凸显晋江偏爱的人设魅力",
                "score_hint": "人设党收藏率突出",
            },
        ]
        blurbs = [
            {
                "style": "短爆款吸睛版",
                "content": (
                    f"【{g}×宿命对决×人设带感】\n"
                    f"世人皆道{protagonist}命数已定，却没人看见他藏在风雪里的锋芒。\n"
                    f"{summary_text}\n"
                    f"一念成局，步步惊心——当真相揭开那一刻，谁才是真正执棋的人？"
                ),
            },
            {
                "style": "深度质感推荐版",
                "content": (
                    f"《{title}》将凌厉的{g}悬念与细腻克制的人物羁绊融为一体。"
                    f"围绕「{conflict_text}」，主角{protagonist}在情义与存亡之间反复淬炼，文风清冽有画面感，"
                    f"适合喜欢强剧情、高质感人物弧光与余韵留白的读者。"
                ),
            },
        ]
        promo_posts = [
            {
                "platform": "晋江文学城 / 微博推文",
                "headline": f"【扫文推书】《{title}》：文笔细腻又高燃，{protagonist}人设太戳我了！",
                "body": (
                    f"近期挖到的宝藏{g}文《{title}》！\n"
                    f"文案直击人心：{summary_text}\n"
                    f"第一章《{first_ch_title}》氛围感拉满，人物拉扯与悬念节奏都恰到好处，一口气炫完根本不够看！"
                ),
                "hashtags": [*dedup_tags, "#晋江推文", "#宝藏小说", "#人设带感"],
            },
            {
                "platform": "豆瓣书影音 / 推文组",
                "headline": f"被《{title}》的开篇狠狠惊艳到了，这才是有效叙事",
                "body": (
                    f"摘一段开篇感受一下质感：“{first_excerpt}”\n"
                    f"没有废话铺垫，情绪与危机同步压上来，强烈安利给偏爱质感与人物张力的姐妹！"
                ),
                "hashtags": [*dedup_tags, "#小说安利", "#熬夜看完"],
            },
        ]
    else:  # xiaohongshu
        title_candidates = [
            {
                "title": f"熬夜看到凌晨3点！《{title}》这本{g}文后劲太大了",
                "hook_angle": "小红书爆款第一人称体验体，强真实感与情绪共鸣",
                "score_hint": "小红书封面点击率 S 级",
            },
            {
                "title": f"谁懂啊！《{title}》里{protagonist}那段反杀我反复看了五遍",
                "hook_angle": "高光名场面安利 + 评论区互动钩子",
                "score_hint": "点赞收藏比预期极高",
            },
            {
                "title": f"书荒急救清单｜年度必看{g}黑马《{title}》封神开局",
                "hook_angle": "合集盘点感标题，适配搜索长尾流量与收藏",
                "score_hint": "搜索与收藏长尾表现稳",
            },
        ]
        blurbs = [
            {
                "style": "短爆款吸睛版",
                "content": (
                    f"姐妹们信我！最近书荒直接闭眼冲《{title}》👇\n"
                    f"主角{protagonist}开局就是地狱难度：{summary_text}\n"
                    f"全程智商在线不憋屈，第一章《{first_ch_title}》直接把悬念拉满，看完满脑子都是后续反转！"
                ),
            },
            {
                "style": "深度质感推荐版",
                "content": (
                    f"好久没遇到画面感这么强的{g}小说了。《{title}》写的是「{conflict_text}」，"
                    f"文字既有电影镜头般的冷冽质感，又有扣人心弦的破局爽感。"
                    f"如果你也在找一本能一口气读完、角色立得住的精品好书，这本值得锁进年度书单。"
                ),
            },
        ]
        promo_posts = [
            {
                "platform": "小红书图文笔记",
                "headline": f"熬夜炫完《{title}》！这本{g}小说怎么才火啊😭",
                "body": (
                    f"本来只想睡前看两章，结果直接通宵……\n"
                    f"📖 书名：《{title}》\n"
                    f"✨ 核心看点：{conflict_text}\n"
                    f"🔥 名场面节选：“{first_excerpt}”\n"
                    f"主角{protagonist}真的又稳又狠，节奏丝滑零注水，强烈建议先马住！"
                ),
                "hashtags": [*dedup_tags, "#小红书推文", "#书荒拯救计划", "#小说推荐"],
            },
            {
                "platform": "小红书金句卡片笔记",
                "headline": f"《{title}》最让我头皮发麻的一幕，就是《{first_ch_title}》",
                "body": (
                    f"配图已存！{summary_text}\n"
                    f"评论区聊聊你最喜欢{protagonist}哪一个高光瞬间，同好集合～"
                ),
                "hashtags": [*dedup_tags, "#好书分享", "#高燃小说", "#追更日记"],
            },
        ]

    # Chapter title upgrades for Chapters 1–3
    chapter_title_upgrades: list[dict[str, Any]] = []
    target_chapters = early_chapters[:3]
    if not target_chapters:
        target_chapters = [(1, "初入危局", summary_text)]

    upgrade_patterns: dict[str, list[tuple[str, str]]] = {
        "tomato": [
            ("开局危机！{orig}，{hero}亮剑反杀", "{orig}：绝境压顶，谁敢动我底线？"),
            ("惊天密谋！{orig}暗藏致命杀机", "{orig}：一步错步步死，{hero}反手布局"),
            ("底牌揭晓！{orig}，全场彻底震动", "{orig}：今夜清算旧账，一个都别想走"),
        ],
        "qidian": [
            ("{orig}（危机骤临）", "风起于微：{orig}"),
            ("{orig}，棋落无悔", "暗潮涌动：{orig}"),
            ("{orig}，破局之始", "山雨欲来：{orig}"),
        ],
        "jinjiang": [
            ("{orig}·风雨欲来", "孤影入局：{orig}"),
            ("{orig}·暗夜密约", "一念成劫：{orig}"),
            ("{orig}·霜锋初露", "命运拐点：{orig}"),
        ],
        "xiaohongshu": [
            ("高能开局｜{orig}，第一幕就头皮发麻", "{orig}：{hero}最惊艳的一次破局"),
            ("反转预警｜{orig}，真正的猎手现身了", "{orig}：藏在暗处的秘密终于藏不住了"),
            ("名场面预警｜{orig}，这波反击太爽了", "{orig}：今夜之后，局势彻底改写"),
        ],
    }
    pats = upgrade_patterns.get(platform, upgrade_patterns["tomato"])
    for idx, (ch_num, orig_title, _) in enumerate(target_chapters):
        p1, p2 = pats[min(idx, len(pats) - 1)]
        clean_orig = re.sub(rf"^第\s*{ch_num}\s*章\s*", "", orig_title).strip() or orig_title
        chapter_title_upgrades.append(
            {
                "chapter_number": ch_num,
                "original_title": orig_title,
                "suggested_titles": [
                    p1.format(orig=clean_orig, hero=protagonist),
                    p2.format(orig=clean_orig, hero=protagonist),
                ],
            }
        )

    return {
        "title_candidates": title_candidates,
        "blurbs": blurbs,
        "chapter_title_upgrades": chapter_title_upgrades,
        "promo_posts": promo_posts,
    }


def generate_publishing_packaging(
    novel_dir: Path,
    *,
    platform: str = "tomato",
    llm_client: Any | None = None,
) -> dict[str, Any]:
    """Generate platform-tailored book titles, blurbs, chapter title upgrades, and promo posts."""
    if platform not in PLATFORM_LABELS:
        raise ValueError(
            f"Unsupported platform: {platform!r}. Must be one of {list(PLATFORM_LABELS)}"
        )

    novel_root = Path(novel_dir).resolve()
    novel_data = _load_novel_json(novel_root)
    novel_id = str(novel_data.get("novel_id") or novel_data.get("id") or novel_root.name).strip() or novel_root.name
    title = str(novel_data.get("title") or novel_id).strip() or novel_id
    genre = str(novel_data.get("genre") or "").strip()
    theme = str(novel_data.get("theme") or "").strip()
    synopsis = str(novel_data.get("synopsis") or "").strip()
    protagonist = _extract_protagonist_name(novel_data)
    world_brief = _extract_world_brief(novel_data)

    main_sl = (novel_data.get("outline") or {}).get("main_storyline") or {}
    core_conflict = str(main_sl.get("core_conflict") or "").strip() if isinstance(main_sl, dict) else ""
    stakes = str(main_sl.get("stakes") or "").strip() if isinstance(main_sl, dict) else ""
    tags = novel_data.get("tags") if isinstance(novel_data.get("tags"), list) else []

    all_chapters = _collect_chapters(novel_root, novel_data)
    early_chapters = [ch for ch in all_chapters if 1 <= ch[0] <= 3][:3]
    if not early_chapters:
        early_chapters = all_chapters[:3]

    platform_label = PLATFORM_LABELS[platform]
    client = _try_get_llm_client(llm_client)
    generation_mode = "offline_rule"
    packaged: dict[str, Any] | None = None

    if client is not None:
        ch_lines: list[str] = []
        for num, ct, txt in early_chapters:
            excerpt = re.sub(r"\s+", " ", txt)[:260]
            ch_lines.append(f"- 第{num}章《{ct}》开篇节选：{excerpt}")
        ch_block = "\n".join(ch_lines) or "（暂无已写章节，请结合大纲与简介创作）"

        sys_prompt = (
            f"你是资深中文网文发行主编，专精「{platform_label}」平台的书名包装、简介转化、前三章标题优化与爆款推文。"
            "请严格输出合法 JSON 对象，所有文案必须为地道、高转化的中文，紧扣作品真实人设与剧情，严禁空泛套话。"
        )
        user_prompt = (
            f"目标平台：{platform_label}（{platform}）\n"
            f"原书名：《{title}》\n"
            f"题材：{genre or '未标注'}\n"
            f"主角：{protagonist}\n"
            f"核心主题：{theme or '未标注'}\n"
            f"核心冲突：{core_conflict or '未标注'}\n"
            f"世界观：{world_brief or '未标注'}\n"
            f"作品简介：{synopsis or '未标注'}\n"
            f"前三章素材：\n{ch_block}\n\n"
            "请严格返回如下结构的 JSON：\n"
            "{\n"
            '  "title_candidates": [{"title": "...", "hook_angle": "...", "score_hint": "..."}],\n'
            '  "blurbs": [\n'
            '    {"style": "短爆款吸睛版", "content": "..."},\n'
            '    {"style": "深度质感推荐版", "content": "..."}\n'
            "  ],\n"
            '  "chapter_title_upgrades": [\n'
            '    {"chapter_number": 1, "original_title": "...", "suggested_titles": ["...", "..."]}\n'
            "  ],\n"
            '  "promo_posts": [\n'
            '    {"platform": "...", "headline": "...", "body": "...", "hashtags": ["#标签1", "#标签2"]}\n'
            "  ]\n"
            "}\n"
            "要求：title_candidates 恰好 3 条；blurbs 恰好 2 条（分别使用上述两个 style 名）；"
            "chapter_title_upgrades 覆盖前三章，每章提供 2 个升级标题；promo_posts 至少 2 条。"
        )
        try:
            resp = client.chat(
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.75,
                json_mode=True,
                max_tokens=2048,
            )
            parsed = _parse_packaging_llm_json(
                getattr(resp, "content", "") or "",
                platform_label=platform_label,
            )
            if parsed is not None:
                # Ensure chapter_title_upgrades is populated if LLM omitted it
                if not parsed["chapter_title_upgrades"]:
                    fallback_all = _offline_build_packaging(
                        platform=platform,
                        platform_label=platform_label,
                        title=title,
                        genre=genre,
                        theme=theme,
                        synopsis=synopsis,
                        protagonist=protagonist,
                        world_brief=world_brief,
                        core_conflict=core_conflict,
                        stakes=stakes,
                        tags=tags,
                        early_chapters=early_chapters,
                    )
                    parsed["chapter_title_upgrades"] = fallback_all["chapter_title_upgrades"]
                packaged = parsed
                generation_mode = "llm"
        except Exception as exc:
            log.warning("LLM 发行包装生成失败，自动降级离线规则模式: %s", exc)

    if packaged is None:
        packaged = _offline_build_packaging(
            platform=platform,
            platform_label=platform_label,
            title=title,
            genre=genre,
            theme=theme,
            synopsis=synopsis,
            protagonist=protagonist,
            world_brief=world_brief,
            core_conflict=core_conflict,
            stakes=stakes,
            tags=tags,
            early_chapters=early_chapters,
        )

    return {
        "novel_id": novel_id,
        "platform": platform,
        "platform_label": platform_label,
        "generation_mode": generation_mode,
        "title_candidates": packaged["title_candidates"],
        "blurbs": packaged["blurbs"],
        "chapter_title_upgrades": packaged["chapter_title_upgrades"],
        "promo_posts": packaged["promo_posts"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# 3. 1080x1440 (3:4) Promo Card Image Renderer
# ---------------------------------------------------------------------------

_PROMO_PALETTES: dict[str, dict[str, Any]] = {
    "ink_gold": {
        "stops": [(0.0, (11, 16, 32)), (0.52, (20, 29, 52)), (1.0, (10, 14, 26))],
        "scrim_rgb": (11, 15, 28),
        "accent": (216, 178, 104),
        "accent_soft": (146, 118, 64),
        "pill_bg": (22, 33, 60, 220),
        "text_primary": (247, 243, 233),
        "text_secondary": (196, 206, 224),
        "text_muted": (152, 164, 188),
        "quote_bg": (22, 31, 52, 210),
    },
    "crimson_noir": {
        "stops": [(0.0, (18, 9, 13)), (0.52, (43, 15, 24)), (1.0, (13, 8, 10))],
        "scrim_rgb": (16, 8, 12),
        "accent": (226, 93, 75),
        "accent_soft": (160, 66, 56),
        "pill_bg": (48, 16, 24, 220),
        "text_primary": (250, 242, 238),
        "text_secondary": (220, 196, 192),
        "text_muted": (176, 148, 144),
        "quote_bg": (38, 15, 22, 210),
    },
    "jade_mist": {
        "stops": [(0.0, (8, 27, 27)), (0.52, (18, 52, 52)), (1.0, (9, 22, 24))],
        "scrim_rgb": (9, 24, 25),
        "accent": (108, 212, 184),
        "accent_soft": (64, 142, 124),
        "pill_bg": (16, 48, 48, 220),
        "text_primary": (239, 248, 245),
        "text_secondary": (184, 216, 208),
        "text_muted": (138, 174, 166),
        "quote_bg": (15, 40, 42, 210),
    },
}


def _render_gradient_rgba(
    width: int,
    height: int,
    stops: list[tuple[float, tuple[int, int, int]]],
) -> Image.Image:
    img = Image.new("RGBA", (width, height), (*stops[0][1], 255))
    draw = ImageDraw.Draw(img)
    for y in range(height):
        t = y / max(1, height - 1)
        c0 = stops[0][1]
        c1 = stops[-1][1]
        local_t = 0.0
        for idx in range(len(stops) - 1):
            p0, col0 = stops[idx]
            p1, col1 = stops[idx + 1]
            if p0 <= t <= p1:
                c0, c1 = col0, col1
                local_t = (t - p0) / max(1e-6, p1 - p0)
                break
        r = int(c0[0] + (c1[0] - c0[0]) * local_t)
        g = int(c0[1] + (c1[1] - c0[1]) * local_t)
        b = int(c0[2] + (c1[2] - c0[2]) * local_t)
        draw.line([(0, y), (width, y)], fill=(r, g, b, 255))
    return img


def _find_promo_hero_still(novel_root: Path) -> Path | None:
    try:
        hero_slots = resolve_deck_hero_images(novel_root, auto_pick_if_empty=True)
    except Exception as exc:
        log.warning("解析宣发海报剧照失败，使用渐变背景: %s", exc)
        return None
    for slot in ("cover", "protagonist", "highlight", "world"):
        if slot in hero_slots and hero_slots[slot][0].is_file():
            cand = hero_slots[slot][0]
            if not _is_offline_placeholder_card(cand):
                return cand
    for _, (path, _) in hero_slots.items():
        if path.is_file() and not _is_offline_placeholder_card(path):
            return path
    return None


def render_promo_card_image(
    novel_dir: Path,
    *,
    platform: str = "xiaohongshu",
    headline: str | None = None,
    quote: str | None = None,
    style: str = "ink_gold",
) -> dict[str, Any]:
    """Render a 1080x1440 (3:4) PNG promotional poster card and save atomically."""
    if style not in VALID_PROMO_STYLES:
        raise ValueError(
            f"Unsupported promo card style: {style!r}. Must be one of {list(VALID_PROMO_STYLES)}"
        )

    novel_root = Path(novel_dir).resolve()
    novel_data = _load_novel_json(novel_root)
    raw_novel_id = str(novel_data.get("novel_id") or novel_data.get("id") or novel_root.name).strip()
    novel_id = _sanitize_id(raw_novel_id or novel_root.name)
    title = str(novel_data.get("title") or novel_id).strip() or novel_id
    genre = str(novel_data.get("genre") or "原创好书").strip() or "原创好书"
    author = str(novel_data.get("author_name") or novel_data.get("author") or "").strip()
    synopsis = str(novel_data.get("synopsis") or novel_data.get("theme") or "").strip()
    protagonist = _extract_protagonist_name(novel_data)
    tags = novel_data.get("tags") if isinstance(novel_data.get("tags"), list) else []

    chapters = _collect_chapters(novel_root, novel_data)
    first_excerpt = ""
    if chapters:
        paras = [p.strip() for p in re.split(r"\r?\n+", chapters[0][2]) if p.strip()]
        if paras:
            first_excerpt = " ".join(paras[:2])[:96]

    resolved_headline = (headline or "").strip() or (
        f"年度高燃{genre}力作 · {protagonist}破局逆袭"
        if not novel_data.get("theme")
        else str(novel_data["theme"]).strip()[:48]
    )
    resolved_quote = (quote or "").strip() or first_excerpt or synopsis[:96] or f"翻开《{title}》，步入一场不可逆转的命运风暴。"

    palette = _PROMO_PALETTES[style]
    canvas = _render_gradient_rgba(_PROMO_WIDTH, _PROMO_HEIGHT, palette["stops"])
    scrim_rgb: tuple[int, int, int] = palette["scrim_rgb"]
    used_hero_still = False

    hero_still = _find_promo_hero_still(novel_root)
    if hero_still is not None:
        try:
            hero_h = 820
            with Image.open(hero_still) as raw_img:
                fitted = ImageOps.fit(
                    raw_img.convert("RGB"),
                    (_PROMO_WIDTH, hero_h),
                    method=Image.Resampling.LANCZOS,
                ).convert("RGBA")
            canvas.paste(fitted, (0, 0))

            # Top vignette for pill contrast + strong bottom scrim reaching full opacity by y=635
            # (strictly above editorial title anchor cur_y=665 so hero art never collides with text)
            scrim = Image.new("RGBA", (_PROMO_WIDTH, _PROMO_HEIGHT), (0, 0, 0, 0))
            sdraw = ImageDraw.Draw(scrim)
            for y in range(0, 180):
                alpha = int(150 * (1.0 - y / 180.0))
                sdraw.line([(0, y), (_PROMO_WIDTH, y)], fill=(*scrim_rgb, alpha))
            fade_start = 300
            fade_end = 635
            for y in range(fade_start, fade_end + 1):
                ratio = (y - fade_start) / max(1, fade_end - fade_start)
                alpha = 255 if y >= fade_end else int(255 * (ratio ** 1.35))
                sdraw.line([(0, y), (_PROMO_WIDTH, y)], fill=(*scrim_rgb, min(255, alpha)))
            sdraw.rectangle([(0, fade_end), (_PROMO_WIDTH, _PROMO_HEIGHT)], fill=(*scrim_rgb, 255))
            canvas = Image.alpha_composite(canvas, scrim)
            used_hero_still = True
        except Exception as exc:
            log.warning("宣发海报融合剧照失败 %s，回退纯渐变版式: %s", hero_still, exc)

    draw = ImageDraw.Draw(canvas)
    accent = palette["accent"]
    accent_soft = palette["accent_soft"]

    # Outer architectural frame
    draw.rectangle(
        [(36, 36), (_PROMO_WIDTH - 36, _PROMO_HEIGHT - 36)],
        outline=(*accent_soft, 165),
        width=2,
    )

    # Top row: Genre pill (left) + Platform badge (right)
    pill_font = _load_cjk_font(30)
    pill_text = (_sanitize_pillow_text(genre) or "原创好书")[:12]
    pb = draw.textbbox((0, 0), pill_text, font=pill_font)
    pw = (pb[2] - pb[0]) + 48
    ph = (pb[3] - pb[1]) + 22
    draw.rounded_rectangle(
        [(76, 76), (76 + pw, 76 + ph)],
        radius=ph // 2,
        fill=palette["pill_bg"],
        outline=(*accent, 230),
        width=2,
    )
    draw.text((100, 84), pill_text, font=pill_font, fill=(*accent, 255))

    plat_label = _sanitize_pillow_text(PLATFORM_LABELS.get(platform, platform or "好书推荐")) or "好书推荐"
    plb = draw.textbbox((0, 0), plat_label, font=pill_font)
    plw = (plb[2] - plb[0]) + 42
    draw.rounded_rectangle(
        [(_PROMO_WIDTH - 76 - plw, 76), (_PROMO_WIDTH - 76, 76 + ph)],
        radius=ph // 2,
        fill=palette["pill_bg"],
        outline=(*accent_soft, 180),
        width=1,
    )
    draw.text(
        (_PROMO_WIDTH - 76 - plw + 21, 84),
        plat_label,
        font=pill_font,
        fill=(*palette["text_secondary"], 255),
    )

    # Editorial text anchor Y depends on whether hero still occupies top half
    cur_y = 665 if used_hero_still else 290

    # Small eyebrow accent bar
    draw.rectangle([(76, cur_y), (144, cur_y + 6)], fill=(*accent, 255))
    eyebrow_font = _load_cjk_font(24)
    eyebrow = _sanitize_pillow_text("NEW RELEASE · 精品推书")
    draw.text((162, cur_y - 11), eyebrow, font=eyebrow_font, fill=(*accent, 235))
    cur_y += 42

    # Book title
    safe_title = _sanitize_pillow_text(title) or novel_id
    title_display = _sanitize_pillow_text(f"《{safe_title}》")
    title_font = _load_cjk_font(74 if len(title_display) <= 10 else 60)
    title_lines = _wrap_text_lines(draw, title_display, title_font, _PROMO_WIDTH - 152, max_lines=2)
    title_step = 90 if len(title_display) <= 10 else 76
    for tl in title_lines:
        draw.text((76, cur_y), tl, font=title_font, fill=(*palette["text_primary"], 255))
        cur_y += title_step

    cur_y += 12

    # Hook headline
    safe_headline = _sanitize_pillow_text(resolved_headline) or f"年度高燃{pill_text}力作"
    head_font = _load_cjk_font(38)
    head_lines = _wrap_text_lines(draw, safe_headline, head_font, _PROMO_WIDTH - 152, max_lines=2)
    for hl in head_lines:
        draw.text((76, cur_y), hl, font=head_font, fill=(*accent, 255))
        cur_y += 54

    cur_y += 26

    # Quote block with vertical accent bar
    safe_quote = (
        _sanitize_pillow_text(resolved_quote).strip("“”\"'「」『』 ")
        or f"翻开《{safe_title}》，步入一场不可逆转的命运风暴。"
    )
    quote_font = _load_cjk_font(31)
    quote_lines = _wrap_text_lines(draw, f"“{safe_quote}”", quote_font, _PROMO_WIDTH - 220, max_lines=4)
    box_h = max(120, len(quote_lines) * 48 + 44)
    box_bottom = min(cur_y + box_h, _PROMO_HEIGHT - 190)
    draw.rounded_rectangle(
        [(76, cur_y), (_PROMO_WIDTH - 76, box_bottom)],
        radius=16,
        fill=palette["quote_bg"],
        outline=(*accent_soft, 110),
        width=1,
    )
    draw.rectangle([(76, cur_y + 18), (84, box_bottom - 18)], fill=(*accent, 255))

    qy = cur_y + 24
    for ql in quote_lines:
        if qy + 42 > box_bottom - 10:
            break
        draw.text((112, qy), ql, font=quote_font, fill=(*palette["text_secondary"], 255))
        qy += 48

    # Footer divider + author + hashtags
    footer_y = _PROMO_HEIGHT - 150
    draw.line([(76, footer_y), (_PROMO_WIDTH - 76, footer_y)], fill=(*accent_soft, 130), width=1)

    tag_items: list[str] = []
    for raw_tag in (pill_text, safe_title, *(t for t in tags[:3] if isinstance(t, str))):
        clean_tag = _sanitize_pillow_text(raw_tag).lstrip("#").strip()
        if clean_tag:
            ht = f"#{clean_tag}"
            if ht not in tag_items:
                tag_items.append(ht)
    if len(tag_items) < 4:
        tag_items.append("#书荒必看")
    hashtag_line = "  ".join(tag_items[:4])

    tag_font = _load_cjk_font(26)
    draw.text((76, footer_y + 28), hashtag_line, font=tag_font, fill=(*accent, 235))

    safe_author = _sanitize_pillow_text(author)
    credit = _sanitize_pillow_text(f"作者：{safe_author}" if safe_author else f"AI 创作工坊 · {plat_label}")
    cb = draw.textbbox((0, 0), credit, font=tag_font)
    draw.text(
        (_PROMO_WIDTH - 76 - (cb[2] - cb[0]), footer_y + 74),
        credit,
        font=tag_font,
        fill=(*palette["text_muted"], 255),
    )

    safe_platform = _sanitize_id((platform or "xiaohongshu").lower())[:24]
    filename = f"promo_{safe_platform}_{style}.png"
    exports_dir = novel_root / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    out_path = exports_dir / filename

    tmp_png: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=exports_dir,
            prefix=f".{filename}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_png = Path(tf.name)
        canvas.convert("RGB").save(tmp_png, format="PNG", optimize=True)
        os.replace(tmp_png, out_path)
        tmp_png = None
    finally:
        if tmp_png is not None:
            tmp_png.unlink(missing_ok=True)

    return {
        "filename": filename,
        "rel_path": f"exports/{filename}",
        "url": f"/api/novels/{novel_id}/publish/promo-card/{filename}",
        "width": _PROMO_WIDTH,
        "height": _PROMO_HEIGHT,
        "size_bytes": out_path.stat().st_size,
        "style": style,
        "platform": platform,
        "used_hero_still": used_hero_still,
    }


__all__ = [
    "COMPLIANCE_LEXICON",
    "PLATFORM_LABELS",
    "VALID_PROMO_STYLES",
    "generate_publishing_packaging",
    "render_promo_card_image",
    "run_compliance_check",
]
