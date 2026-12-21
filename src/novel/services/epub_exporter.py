"""纯 Python 出版级 EPUB 3.0 电子书导出服务（v4.2）。

支持将单部小说及其资产圣经封面剧照、角色档案、全部正文原子打包为标准 EPUB 3.0（兼容 EPUB 2 NCX / Kindle）：
- ``mimetype`` 作为首个未压缩（``ZIP_STORED``）条目写入；
- 优先复用统一 IP 资产圣经锁定剧照（cover / protagonist）裁切为 ``1200x1600`` 封面，
  无剧照时自动使用 Pillow 渲染出版级中文字体排版封面；
- 完整输出 ``META-INF/container.xml``、``OEBPS/content.opf``、``OEBPS/nav.xhtml``、
  ``OEBPS/toc.ncx``、``OEBPS/styles.css``、``OEBPS/cover.xhtml``、``OEBPS/title_page.xhtml``、
  可选 ``OEBPS/characters.xhtml`` 以及按章编号的 ``OEBPS/ch_NNN.xhtml``；
- 全程使用 ``NamedTemporaryFile`` + ``os.replace`` 原子落盘，所有文本严格 XML 转义。
"""

from __future__ import annotations

import functools
import io
import json
import logging
import os
import re
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _sax_escape

from PIL import Image, ImageDraw, ImageFont, ImageOps

from src.novel.services.asset_bible import (
    load_or_init_asset_bible,
    resolve_deck_hero_images,
    resolve_safe_novel_asset_path,
)

log = logging.getLogger("novel.epub_exporter")

_CHAPTER_FILE_RE = re.compile(r"^chapter_(\d+)\.(json|txt)$", re.IGNORECASE)
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_INVALID_XML_CHAR_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f]"
)

_COVER_WIDTH = 1200
_COVER_HEIGHT = 1600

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

_EPUB_CSS = """\
@charset "UTF-8";

html, body {
  margin: 0;
  padding: 0;
  color: #1f2430;
  background-color: #ffffff;
  font-family: "Songti SC", "STSong", "Noto Serif CJK SC", "Source Han Serif SC", "PingFang SC", "Microsoft YaHei", serif;
  line-height: 1.85;
  font-size: 1em;
}

body.content-body {
  padding: 1.2em 1.1em 2em 1.1em;
}

body.cover-body {
  margin: 0;
  padding: 0;
  background-color: #0b1221;
  text-align: center;
}

.cover-wrap {
  width: 100%;
  margin: 0 auto;
  padding: 0;
  text-align: center;
}

img.cover-img {
  max-width: 100%;
  max-height: 100%;
  height: auto;
  display: block;
  margin: 0 auto;
}

.title-page {
  text-align: center;
  padding: 2.2em 1em 1.6em 1em;
}

.title-badge {
  display: inline-block;
  padding: 0.25em 0.9em;
  border: 1px solid #b8924a;
  color: #8f6b29;
  font-size: 0.82em;
  letter-spacing: 0.14em;
  border-radius: 999px;
  margin-bottom: 1.1em;
}

h1.book-title {
  font-size: 2em;
  line-height: 1.35;
  margin: 0.2em 0 0.45em 0;
  color: #121826;
  letter-spacing: 0.06em;
}

.book-author {
  font-size: 1.05em;
  color: #4a5568;
  margin: 0 0 1.4em 0;
}

.title-rule {
  width: 4.5em;
  height: 2px;
  background-color: #b8924a;
  border: none;
  margin: 1.2em auto 1.6em auto;
}

.meta-box {
  margin: 0 auto 1.6em auto;
  padding: 0.9em 1.2em;
  background-color: #f7f5ef;
  border-left: 3px solid #b8924a;
  text-align: left;
  font-size: 0.9em;
  color: #3a4252;
}

.meta-box p {
  text-indent: 0;
  margin: 0.28em 0;
}

.synopsis-box {
  text-align: left;
  margin-top: 1.4em;
}

.synopsis-box h2 {
  font-size: 1.05em;
  color: #1e293b;
  border-bottom: 1px solid #e2ddd2;
  padding-bottom: 0.35em;
  margin-bottom: 0.7em;
}

.chapter-header {
  margin: 0.6em 0 1.6em 0;
  padding-bottom: 0.75em;
  border-bottom: 1px solid #e5e0d5;
}

.chapter-kicker {
  font-size: 0.8em;
  color: #8f6b29;
  letter-spacing: 0.16em;
  text-indent: 0;
  margin: 0 0 0.35em 0;
}

h1.chapter-title {
  font-size: 1.45em;
  line-height: 1.4;
  color: #111827;
  margin: 0;
  font-weight: 700;
}

p {
  text-indent: 2em;
  margin: 0.55em 0;
  text-align: justify;
  word-break: break-word;
}

.char-card {
  border: 1px solid #e5e0d5;
  border-left: 4px solid #b8924a;
  background-color: #faf9f5;
  padding: 0.85em 1.05em;
  margin: 0.9em 0;
  border-radius: 4px;
}

.char-header {
  margin: 0 0 0.35em 0;
  text-indent: 0;
}

.char-name {
  font-size: 1.15em;
  font-weight: 700;
  color: #111827;
}

.char-role {
  display: inline-block;
  margin-left: 0.5em;
  padding: 0.08em 0.55em;
  font-size: 0.78em;
  background-color: #efe7d6;
  color: #7a591e;
  border-radius: 3px;
}

.char-meta {
  font-size: 0.86em;
  color: #5b6475;
  text-indent: 0;
  margin: 0.2em 0 0.45em 0;
}

.char-desc {
  font-size: 0.94em;
  color: #2d3748;
  text-indent: 0;
  margin: 0.25em 0;
}

nav#toc ol {
  list-style-type: none;
  padding-left: 0.4em;
}

nav#toc li {
  margin: 0.48em 0;
  border-bottom: 1px dotted #e2ddd2;
  padding-bottom: 0.28em;
}

nav#toc a {
  color: #1e293b;
  text-decoration: none;
}
"""


def _xml_escape(text: Any) -> str:
    """Escape XML special characters and strip illegal XML 1.0 control chars."""
    raw = str(text if text is not None else "")
    cleaned = _INVALID_XML_CHAR_RE.sub("", raw)
    return _sax_escape(cleaned, {'"': "&quot;", "'": "&apos;"})


def _sanitize_filename(name: str, fallback: str = "novel") -> str:
    cleaned = _UNSAFE_FILENAME_RE.sub("_", str(name or "").strip())
    cleaned = cleaned.replace("..", "_").strip(". _")
    return cleaned[:80] if cleaned else fallback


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


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 4,
) -> list[str]:
    cleaned = " ".join(str(text or "").strip().split())
    if not cleaned:
        return []
    lines: list[str] = []
    buf = ""
    for ch in cleaned:
        cand = buf + ch
        bbox = draw.textbbox((0, 0), cand, font=font)
        if (bbox[2] - bbox[0]) <= max_width or not buf:
            buf = cand
        else:
            lines.append(buf)
            buf = ch
            if len(lines) >= max_lines:
                break
    if buf and len(lines) < max_lines:
        lines.append(buf)
    if len(lines) == max_lines and len("".join(lines)) < len(cleaned):
        last = lines[-1]
        lines[-1] = (last[:-1] if len(last) > 1 else last) + "…"
    return lines


def _collect_chapters(
    novel_root: Path,
    novel_data: dict[str, Any],
) -> list[tuple[int, str, str]]:
    """Collect written chapters from chapters/chapter_*.json|.txt ordered by chapter_number."""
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
        ext = m.group(2).lower()
        by_num.setdefault(ch_num, {})[ext] = safe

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


def _find_cover_still(novel_root: Path) -> Path | None:
    """Resolve best available cover/protagonist/locked still for the book cover."""
    try:
        hero_slots = resolve_deck_hero_images(novel_root, auto_pick_if_empty=True)
    except Exception as exc:
        log.warning("解析资产圣经剧照失败，回退纯排版封面: %s", exc)
        hero_slots = {}

    for slot in ("cover", "protagonist", "world", "highlight"):
        if slot in hero_slots:
            cand_path = hero_slots[slot][0]
            if cand_path.is_file():
                return cand_path
    for _, (cand_path, _) in hero_slots.items():
        if cand_path.is_file():
            return cand_path

    # Secondary check: locked character/scene reference images in asset_bible.json
    try:
        bible = load_or_init_asset_bible(novel_root, persist_if_new=False)
        for entry in (*bible.characters, *bible.scenes):
            if entry.reference_image:
                try:
                    resolved = resolve_safe_novel_asset_path(
                        entry.reference_image, novel_root, must_exist=True
                    )
                    if resolved is not None and resolved.is_file():
                        return resolved
                except (ValueError, FileNotFoundError):
                    continue
    except Exception:
        pass

    return None


def _draw_vertical_gradient(
    width: int,
    height: int,
    stops: list[tuple[float, tuple[int, int, int]]],
) -> Image.Image:
    """Render a smooth multi-stop vertical RGB gradient."""
    img = Image.new("RGB", (width, height), stops[0][1])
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
        draw.line([(0, y), (width, y)], fill=(r, g, b))
    return img


def _render_cover_jpeg(
    novel_root: Path,
    *,
    title: str,
    author: str,
    genre: str,
    synopsis: str,
) -> tuple[bytes, bool]:
    """Build a 1200x1600 publication-grade JPEG cover.

    Returns ``(jpeg_bytes, has_custom_still)``.
    """
    still_path = _find_cover_still(novel_root)
    if still_path is not None:
        try:
            with Image.open(still_path) as raw_img:
                base = ImageOps.fit(
                    raw_img.convert("RGB"),
                    (_COVER_WIDTH, _COVER_HEIGHT),
                    method=Image.Resampling.LANCZOS,
                )
            # Overlay subtle bottom editorial gradient band for title & author legibility
            canvas = base.convert("RGBA")
            scrim = Image.new("RGBA", (_COVER_WIDTH, _COVER_HEIGHT), (0, 0, 0, 0))
            sdraw = ImageDraw.Draw(scrim)
            band_start = int(_COVER_HEIGHT * 0.60)
            for y in range(band_start, _COVER_HEIGHT):
                ratio = (y - band_start) / max(1, _COVER_HEIGHT - band_start)
                alpha = int(218 * (ratio ** 1.35))
                sdraw.line([(0, y), (_COVER_WIDTH, y)], fill=(10, 14, 26, alpha))
            canvas = Image.alpha_composite(canvas, scrim)
            draw = ImageDraw.Draw(canvas)

            # Subtle gold inner frame
            draw.rectangle(
                [(36, 36), (_COVER_WIDTH - 36, _COVER_HEIGHT - 36)],
                outline=(216, 178, 104, 150),
                width=2,
            )

            title_font = _load_cjk_font(78 if len(title) <= 8 else 62)
            author_font = _load_cjk_font(34)
            genre_font = _load_cjk_font(28)

            # Top-left genre badge
            if genre:
                pill_text = f" {genre} "
                tb = draw.textbbox((0, 0), pill_text, font=genre_font)
                pw = (tb[2] - tb[0]) + 44
                ph = (tb[3] - tb[1]) + 22
                draw.rounded_rectangle(
                    [(72, 72), (72 + pw, 72 + ph)],
                    radius=ph // 2,
                    fill=(15, 23, 42, 195),
                    outline=(216, 178, 104, 210),
                    width=2,
                )
                draw.text((94, 80), pill_text, font=genre_font, fill=(242, 217, 155, 255))

            # Title & author in bottom editorial band
            title_lines = _wrap_text(draw, title, title_font, _COVER_WIDTH - 160, max_lines=2)
            cur_y = _COVER_HEIGHT - 140 - len(title_lines) * 94
            for line in title_lines:
                lb = draw.textbbox((0, 0), line, font=title_font)
                lw = lb[2] - lb[0]
                x = (_COVER_WIDTH - lw) // 2
                draw.text((x + 2, cur_y + 3), line, font=title_font, fill=(0, 0, 0, 160))
                draw.text((x, cur_y), line, font=title_font, fill=(250, 246, 236, 255))
                cur_y += 94

            # Gold hairline
            draw.line(
                [(_COVER_WIDTH // 2 - 90, cur_y + 12), (_COVER_WIDTH // 2 + 90, cur_y + 12)],
                fill=(216, 178, 104, 220),
                width=3,
            )

            author_line = f"{author}  著"
            ab = draw.textbbox((0, 0), author_line, font=author_font)
            ax = (_COVER_WIDTH - (ab[2] - ab[0])) // 2
            draw.text((ax, cur_y + 32), author_line, font=author_font, fill=(224, 214, 192, 240))

            buf = io.BytesIO()
            canvas.convert("RGB").save(buf, format="JPEG", quality=90, optimize=True)
            return buf.getvalue(), True
        except Exception as exc:
            log.warning("处理封面剧照失败 %s，回退纯排版封面: %s", still_path, exc)

    # Typographic publication cover (deep indigo/ink gradient + gold accents)
    img = _draw_vertical_gradient(
        _COVER_WIDTH,
        _COVER_HEIGHT,
        [
            (0.0, (11, 18, 33)),
            (0.50, (20, 33, 61)),
            (1.0, (13, 19, 36)),
        ],
    )
    draw = ImageDraw.Draw(img)

    # Outer & inner gold border lines
    gold = (212, 175, 55)
    muted_gold = (140, 114, 51)
    draw.rectangle([(48, 48), (_COVER_WIDTH - 48, _COVER_HEIGHT - 48)], outline=gold, width=3)
    draw.rectangle([(66, 66), (_COVER_WIDTH - 66, _COVER_HEIGHT - 66)], outline=muted_gold, width=1)

    # Corner ornaments
    for cx, cy in ((66, 66), (_COVER_WIDTH - 66, 66), (66, _COVER_HEIGHT - 66), (_COVER_WIDTH - 66, _COVER_HEIGHT - 66)):
        draw.ellipse([(cx - 6, cy - 6), (cx + 6, cy + 6)], fill=gold)

    # Genre pill at top
    pill_label = genre or "原创典藏"
    genre_font = _load_cjk_font(32)
    gb = draw.textbbox((0, 0), pill_label, font=genre_font)
    gw = (gb[2] - gb[0]) + 64
    gh = (gb[3] - gb[1]) + 28
    gx = (_COVER_WIDTH - gw) // 2
    gy = 170
    draw.rounded_rectangle(
        [(gx, gy), (gx + gw, gy + gh)],
        radius=gh // 2,
        fill=(25, 40, 72),
        outline=gold,
        width=2,
    )
    draw.text((gx + 32, gy + 10), pill_label, font=genre_font, fill=(240, 214, 140))

    # Main book title
    title_size = 96 if len(title) <= 6 else (78 if len(title) <= 12 else 62)
    title_font = _load_cjk_font(title_size)
    title_lines = _wrap_text(draw, title, title_font, _COVER_WIDTH - 220, max_lines=3)
    cur_y = 430
    line_step = int(title_size * 1.35)
    for line in title_lines:
        lb = draw.textbbox((0, 0), line, font=title_font)
        lw = lb[2] - lb[0]
        x = (_COVER_WIDTH - lw) // 2
        draw.text((x, cur_y), line, font=title_font, fill=(248, 244, 232))
        cur_y += line_step

    # Decorative divider
    rule_y = cur_y + 42
    draw.line([(_COVER_WIDTH // 2 - 140, rule_y), (_COVER_WIDTH // 2 + 140, rule_y)], fill=gold, width=3)
    draw.ellipse([(_COVER_WIDTH // 2 - 6, rule_y - 6), (_COVER_WIDTH // 2 + 6, rule_y + 6)], fill=gold)

    # Optional synopsis teaser
    if synopsis:
        syn_font = _load_cjk_font(32)
        syn_lines = _wrap_text(draw, synopsis, syn_font, _COVER_WIDTH - 260, max_lines=4)
        sy = rule_y + 72
        for sl in syn_lines:
            sb = draw.textbbox((0, 0), sl, font=syn_font)
            sx = (_COVER_WIDTH - (sb[2] - sb[0])) // 2
            draw.text((sx, sy), sl, font=syn_font, fill=(186, 198, 219))
            sy += 52

    # Bottom author & edition mark
    author_font = _load_cjk_font(40)
    author_text = f"{author}  著"
    ab = draw.textbbox((0, 0), author_text, font=author_font)
    draw.text(
        ((_COVER_WIDTH - (ab[2] - ab[0])) // 2, _COVER_HEIGHT - 255),
        author_text,
        font=author_font,
        fill=(235, 224, 198),
    )

    footer_font = _load_cjk_font(24)
    footer_text = "EPUB 3.0 精排出版典藏版"
    fb = draw.textbbox((0, 0), footer_text, font=footer_font)
    draw.text(
        ((_COVER_WIDTH - (fb[2] - fb[0])) // 2, _COVER_HEIGHT - 165),
        footer_text,
        font=footer_font,
        fill=(152, 165, 190),
    )

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90, optimize=True)
    return buf.getvalue(), False


def _format_chapter_heading(ch_num: int, ch_title: str) -> str:
    cleaned = str(ch_title or "").strip()
    if not cleaned:
        return f"第{ch_num}章"
    if re.match(rf"^第\s*{ch_num}\s*章", cleaned):
        return cleaned
    return f"第{ch_num}章 {cleaned}"


def _build_cover_xhtml(title: str) -> str:
    esc_title = _xml_escape(title)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">\n'
        "<head>\n"
        f"  <title>{esc_title} - 封面</title>\n"
        '  <link rel="stylesheet" type="text/css" href="styles.css"/>\n'
        "</head>\n"
        '<body class="cover-body">\n'
        '  <div class="cover-wrap" epub:type="cover">\n'
        f'    <img class="cover-img" src="images/cover.jpg" alt="{esc_title} 封面"/>\n'
        "  </div>\n"
        "</body>\n"
        "</html>\n"
    )


def _build_title_page_xhtml(
    *,
    title: str,
    author: str,
    genre: str,
    synopsis: str,
    chapter_count: int,
    total_words: int,
    export_date: str,
) -> str:
    esc_title = _xml_escape(title)
    esc_author = _xml_escape(author)
    esc_genre = _xml_escape(genre or "原创文学")
    syn_paras = [p.strip() for p in re.split(r"\r?\n+", synopsis or "") if p.strip()]
    syn_html = ""
    if syn_paras:
        body = "\n".join(f"      <p>{_xml_escape(p)}</p>" for p in syn_paras)
        syn_html = (
            '    <section class="synopsis-box">\n'
            "      <h2>内容简介</h2>\n"
            f"{body}\n"
            "    </section>\n"
        )

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">\n'
        "<head>\n"
        f"  <title>{esc_title} - 扉页</title>\n"
        '  <link rel="stylesheet" type="text/css" href="styles.css"/>\n'
        "</head>\n"
        '<body class="content-body">\n'
        '  <section class="title-page" epub:type="titlepage">\n'
        f'    <div class="title-badge">{esc_genre}</div>\n'
        f'    <h1 class="book-title">{esc_title}</h1>\n'
        f'    <p class="book-author">作者：{esc_author}</p>\n'
        '    <hr class="title-rule"/>\n'
        '    <div class="meta-box">\n'
        f"      <p><strong>作品题材：</strong>{esc_genre}</p>\n"
        f"      <p><strong>收录章节：</strong>共 {chapter_count} 章</p>\n"
        f"      <p><strong>全书字数：</strong>约 {total_words:,} 字</p>\n"
        f"      <p><strong>制书日期：</strong>{_xml_escape(export_date)}</p>\n"
        "    </div>\n"
        f"{syn_html}"
        "  </section>\n"
        "</body>\n"
        "</html>\n"
    )


def _format_appearance(appearance: Any) -> str:
    if isinstance(appearance, str):
        return appearance.strip()
    if isinstance(appearance, dict):
        parts = [f"{v}" for v in appearance.values() if isinstance(v, str) and v.strip()]
        return "，".join(parts)
    return ""


def _build_characters_xhtml(title: str, characters: list[Any]) -> str:
    esc_title = _xml_escape(title)
    cards: list[str] = []
    for raw in characters:
        if isinstance(raw, str) and raw.strip():
            name = raw.strip()
            cards.append(
                '  <div class="char-card">\n'
                f'    <p class="char-header"><span class="char-name">{_xml_escape(name)}</span></p>\n'
                "  </div>"
            )
            continue
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        role = str(raw.get("role") or raw.get("archetype") or "").strip()
        meta_bits: list[str] = []
        if raw.get("gender"):
            meta_bits.append(f"性别：{raw['gender']}")
        if raw.get("age") not in (None, ""):
            meta_bits.append(f"年龄：{raw['age']}")
        if raw.get("occupation"):
            meta_bits.append(f"身份：{raw['occupation']}")
        if raw.get("faction"):
            meta_bits.append(f"阵营：{raw['faction']}")

        desc_bits: list[str] = []
        personality = raw.get("personality")
        if isinstance(personality, dict):
            traits = personality.get("traits")
            if isinstance(traits, list) and traits:
                desc_bits.append("性格特征：" + "、".join(str(t) for t in traits if t))
            speech = personality.get("speech_style")
            if speech:
                desc_bits.append(f"说话风格：{speech}")
        elif isinstance(personality, str) and personality.strip():
            desc_bits.append(f"性格：{personality.strip()}")

        for key, label in (
            ("background", "背景"),
            ("bio", "简介"),
            ("description", "设定"),
            ("motivation", "核心动机"),
        ):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                desc_bits.append(f"{label}：{val.strip()}")

        app_str = _format_appearance(raw.get("appearance"))
        if app_str:
            desc_bits.append(f"外貌特征：{app_str}")

        role_span = f'<span class="char-role">{_xml_escape(role)}</span>' if role else ""
        meta_p = (
            f'    <p class="char-meta">{_xml_escape(" ｜ ".join(meta_bits))}</p>\n'
            if meta_bits
            else ""
        )
        desc_ps = "".join(
            f'    <p class="char-desc">{_xml_escape(d)}</p>\n' for d in desc_bits
        )
        cards.append(
            '  <div class="char-card">\n'
            f'    <p class="char-header"><span class="char-name">{_xml_escape(name)}</span>{role_span}</p>\n'
            f"{meta_p}"
            f"{desc_ps}"
            "  </div>"
        )

    cards_html = "\n".join(cards)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">\n'
        "<head>\n"
        f"  <title>{esc_title} - 人物档案</title>\n"
        '  <link rel="stylesheet" type="text/css" href="styles.css"/>\n'
        "</head>\n"
        '<body class="content-body">\n'
        '  <header class="chapter-header">\n'
        '    <p class="chapter-kicker">CHARACTER ARCHIVE</p>\n'
        '    <h1 class="chapter-title">核心人物档案</h1>\n'
        "  </header>\n"
        f"{cards_html}\n"
        "</body>\n"
        "</html>\n"
    )


def _build_chapter_xhtml(ch_num: int, ch_title: str, ch_text: str) -> str:
    heading = _format_chapter_heading(ch_num, ch_title)
    esc_heading = _xml_escape(heading)
    paragraphs = [p.strip() for p in re.split(r"\r?\n+", ch_text) if p.strip()]
    para_html = "\n".join(f"    <p>{_xml_escape(p)}</p>" for p in paragraphs)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">\n'
        "<head>\n"
        f"  <title>{esc_heading}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="styles.css"/>\n'
        "</head>\n"
        '<body class="content-body">\n'
        '  <section epub:type="chapter">\n'
        '    <header class="chapter-header">\n'
        f'      <p class="chapter-kicker">CHAPTER {ch_num:03d}</p>\n'
        f'      <h1 class="chapter-title">{esc_heading}</h1>\n'
        "    </header>\n"
        f"{para_html}\n"
        "  </section>\n"
        "</body>\n"
        "</html>\n"
    )


def _build_nav_xhtml(title: str, nav_items: list[tuple[str, str]]) -> str:
    esc_title = _xml_escape(title)
    li_lines = "\n".join(
        f'      <li><a href="{_xml_escape(href)}">{_xml_escape(label)}</a></li>'
        for href, label in nav_items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">\n'
        "<head>\n"
        f"  <title>{esc_title} - 目录</title>\n"
        '  <link rel="stylesheet" type="text/css" href="styles.css"/>\n'
        "</head>\n"
        '<body class="content-body">\n'
        '  <nav epub:type="toc" id="toc">\n'
        '    <h1 class="chapter-title">目录</h1>\n'
        "    <ol>\n"
        f"{li_lines}\n"
        "    </ol>\n"
        "  </nav>\n"
        "</body>\n"
        "</html>\n"
    )


def _build_toc_ncx(book_uid: str, title: str, nav_items: list[tuple[str, str]]) -> str:
    esc_uid = _xml_escape(book_uid)
    esc_title = _xml_escape(title)
    points: list[str] = []
    for order, (href, label) in enumerate(nav_items, start=1):
        points.append(
            f'    <navPoint id="navPoint-{order}" playOrder="{order}">\n'
            f"      <navLabel><text>{_xml_escape(label)}</text></navLabel>\n"
            f'      <content src="{_xml_escape(href)}"/>\n'
            "    </navPoint>"
        )
    nav_map_html = "\n".join(points)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1" xml:lang="zh-CN">\n'
        "  <head>\n"
        f'    <meta name="dtb:uid" content="{esc_uid}"/>\n'
        '    <meta name="dtb:depth" content="1"/>\n'
        '    <meta name="dtb:totalPageCount" content="0"/>\n'
        '    <meta name="dtb:maxPageNumber" content="0"/>\n'
        "  </head>\n"
        "  <docTitle>\n"
        f"    <text>{esc_title}</text>\n"
        "  </docTitle>\n"
        "  <navMap>\n"
        f"{nav_map_html}\n"
        "  </navMap>\n"
        "</ncx>\n"
    )


def _build_content_opf(
    *,
    book_uid: str,
    title: str,
    author: str,
    genre: str,
    synopsis: str,
    modified_iso: str,
    include_characters_page: bool,
    chapter_files: list[tuple[str, str]],
) -> str:
    esc_uid = _xml_escape(book_uid)
    esc_title = _xml_escape(title)
    esc_author = _xml_escape(author)
    desc_tag = (
        f"    <dc:description>{_xml_escape(synopsis[:500])}</dc:description>\n"
        if synopsis
        else ""
    )
    subject_tag = (
        f"    <dc:subject>{_xml_escape(genre)}</dc:subject>\n" if genre else ""
    )

    manifest_items = [
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="css" href="styles.css" media-type="text/css"/>',
        '    <item id="cover-image" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>',
        '    <item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>',
        '    <item id="title-page" href="title_page.xhtml" media-type="application/xhtml+xml"/>',
    ]
    spine_items = [
        '    <itemref idref="cover"/>',
        '    <itemref idref="title-page"/>',
    ]

    if include_characters_page:
        manifest_items.append(
            '    <item id="characters" href="characters.xhtml" media-type="application/xhtml+xml"/>'
        )
        spine_items.append('    <itemref idref="characters"/>')

    for item_id, href in chapter_files:
        manifest_items.append(
            f'    <item id="{_xml_escape(item_id)}" href="{_xml_escape(href)}" media-type="application/xhtml+xml"/>'
        )
        spine_items.append(f'    <itemref idref="{_xml_escape(item_id)}"/>')

    manifest_str = "\n".join(manifest_items)
    spine_str = "\n".join(spine_items)

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
        'unique-identifier="BookId" xml:lang="zh-CN">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="BookId">{esc_uid}</dc:identifier>\n'
        f"    <dc:title>{esc_title}</dc:title>\n"
        f"    <dc:creator>{esc_author}</dc:creator>\n"
        "    <dc:language>zh-CN</dc:language>\n"
        f"{subject_tag}"
        f"{desc_tag}"
        f'    <meta property="dcterms:modified">{_xml_escape(modified_iso)}</meta>\n'
        '    <meta name="cover" content="cover-image"/>\n'
        "  </metadata>\n"
        "  <manifest>\n"
        f"{manifest_str}\n"
        "  </manifest>\n"
        '  <spine toc="ncx">\n'
        f"{spine_str}\n"
        "  </spine>\n"
        "  <guide>\n"
        '    <reference type="cover" title="封面" href="cover.xhtml"/>\n'
        '    <reference type="title-page" title="扉页" href="title_page.xhtml"/>\n'
        '    <reference type="toc" title="目录" href="nav.xhtml"/>\n'
        "  </guide>\n"
        "</package>\n"
    )


_CONTAINER_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


def build_novel_epub(
    novel_dir: Path,
    *,
    author: str = "",
    include_characters: bool = True,
) -> dict[str, Any]:
    """Build a publication-grade EPUB 3.0 file for a novel directory.

    Args:
        novel_dir: Path to the novel project directory containing ``novel.json``.
        author: Optional author override (defaults to ``novel.json`` author_name).
        include_characters: Whether to include ``OEBPS/characters.xhtml`` if characters exist.

    Returns:
        Summary metadata dict including ``epub_path``, ``filename``, ``display_filename``,
        ``size_bytes``, ``chapter_count``, ``total_words``, ``has_cover_image``,
        and ``included_characters``.
    """
    novel_root = Path(novel_dir).resolve()
    novel_json_path = _safe_file_within(novel_root / "novel.json", novel_root)
    if novel_json_path is None:
        raise FileNotFoundError(f"novel.json not found in: {novel_root}")

    novel_data = json.loads(novel_json_path.read_text(encoding="utf-8"))
    if not isinstance(novel_data, dict):
        raise ValueError(f"Invalid novel.json format in: {novel_root}")

    chapters = _collect_chapters(novel_root, novel_data)
    if not chapters:
        raise ValueError(f"No written chapters found in: {novel_root}")

    raw_novel_id = str(novel_data.get("novel_id") or novel_data.get("id") or novel_root.name).strip()
    safe_novel_id = _sanitize_id(raw_novel_id or novel_root.name)
    title = str(novel_data.get("title") or safe_novel_id).strip() or safe_novel_id
    safe_title = _sanitize_filename(title, fallback=safe_novel_id)
    resolved_author = (
        (author or "").strip()
        or str(novel_data.get("author_name") or novel_data.get("author") or "").strip()
        or "匿名作者"
    )
    genre = str(novel_data.get("genre") or "").strip()
    synopsis = str(novel_data.get("synopsis") or novel_data.get("theme") or "").strip()

    raw_characters = novel_data.get("characters")
    characters = [
        c
        for c in (raw_characters if isinstance(raw_characters, list) else [])
        if (isinstance(c, dict) and str(c.get("name") or "").strip())
        or (isinstance(c, str) and c.strip())
    ]
    included_characters = bool(include_characters and characters)

    total_words = sum(len(re.sub(r"\s+", "", text)) for _, _, text in chapters)
    now_utc = datetime.now(timezone.utc)
    modified_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    export_date = now_utc.strftime("%Y-%m-%d")
    book_uid = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'ai-novel:{safe_novel_id}')}"

    cover_jpeg, has_custom_still = _render_cover_jpeg(
        novel_root,
        title=title,
        author=resolved_author,
        genre=genre,
        synopsis=synopsis,
    )

    nav_items: list[tuple[str, str]] = [("title_page.xhtml", "扉页")]
    if included_characters:
        nav_items.append(("characters.xhtml", "核心人物档案"))

    chapter_entries: list[tuple[str, str, str]] = []
    chapter_manifest_files: list[tuple[str, str]] = []
    for idx, (ch_num, ch_title, ch_text) in enumerate(chapters, start=1):
        href = f"ch_{idx:03d}.xhtml"
        item_id = f"ch_{idx:03d}"
        heading = _format_chapter_heading(ch_num, ch_title)
        nav_items.append((href, heading))
        chapter_manifest_files.append((item_id, href))
        chapter_entries.append((href, heading, _build_chapter_xhtml(ch_num, ch_title, ch_text)))

    cover_xhtml = _build_cover_xhtml(title)
    title_page_xhtml = _build_title_page_xhtml(
        title=title,
        author=resolved_author,
        genre=genre,
        synopsis=synopsis,
        chapter_count=len(chapters),
        total_words=total_words,
        export_date=export_date,
    )
    characters_xhtml = (
        _build_characters_xhtml(title, characters) if included_characters else None
    )
    nav_xhtml = _build_nav_xhtml(title, nav_items)
    toc_ncx = _build_toc_ncx(book_uid, title, nav_items)
    content_opf = _build_content_opf(
        book_uid=book_uid,
        title=title,
        author=resolved_author,
        genre=genre,
        synopsis=synopsis,
        modified_iso=modified_iso,
        include_characters_page=included_characters,
        chapter_files=chapter_manifest_files,
    )

    exports_dir = novel_root / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    out_path = exports_dir / f"{safe_novel_id}.epub"

    tmp_epub: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=exports_dir,
            prefix=f".{safe_novel_id}_",
            suffix=".epub.tmp",
            delete=False,
        ) as tf:
            tmp_epub = Path(tf.name)

        with zipfile.ZipFile(tmp_epub, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            # 1. mimetype MUST be the very first entry, stored uncompressed
            mt_info = zipfile.ZipInfo("mimetype")
            mt_info.compress_type = zipfile.ZIP_STORED
            zf.writestr(mt_info, b"application/epub+zip")

            # 2. META-INF/container.xml
            zf.writestr("META-INF/container.xml", _CONTAINER_XML.encode("utf-8"))

            # 3. OEBPS/styles.css
            zf.writestr("OEBPS/styles.css", _EPUB_CSS.encode("utf-8"))

            # 4. Cover image & cover page
            zf.writestr("OEBPS/images/cover.jpg", cover_jpeg)
            zf.writestr("OEBPS/cover.xhtml", cover_xhtml.encode("utf-8"))

            # 5. Title page
            zf.writestr("OEBPS/title_page.xhtml", title_page_xhtml.encode("utf-8"))

            # 6. Optional characters page
            if characters_xhtml is not None:
                zf.writestr("OEBPS/characters.xhtml", characters_xhtml.encode("utf-8"))

            # 7. Chapters
            for href, _, ch_xhtml in chapter_entries:
                zf.writestr(f"OEBPS/{href}", ch_xhtml.encode("utf-8"))

            # 8. EPUB3 nav.xhtml & EPUB2 toc.ncx
            zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"))
            zf.writestr("OEBPS/toc.ncx", toc_ncx.encode("utf-8"))

            # 9. OEBPS/content.opf
            zf.writestr("OEBPS/content.opf", content_opf.encode("utf-8"))

        os.replace(tmp_epub, out_path)
        tmp_epub = None
    finally:
        if tmp_epub is not None:
            tmp_epub.unlink(missing_ok=True)

    return {
        "epub_path": str(out_path),
        "filename": f"{safe_novel_id}.epub",
        "display_filename": f"{safe_title}.epub",
        "size_bytes": out_path.stat().st_size,
        "chapter_count": len(chapters),
        "total_words": total_words,
        "has_cover_image": has_custom_still,
        "included_characters": included_characters,
    }


__all__ = ["build_novel_epub"]
