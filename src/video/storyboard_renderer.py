"""有声漫剧所见即所得成片渲染引擎（分镜图 + 动静路由 + 多角色情绪配音 + 字幕 → 9:16 MP4）。

核心职责：
1. 复用已落盘的分镜 JSON 与用户已抽卡确认的分镜图（绝不丢弃已有图片）；
   未抽卡镜头支持调用 ``image_gen`` 补图，或自动渲染高质感暗色电影风竖屏分镜卡。
2. 逐镜调用 ``src.tts.audio_drama`` 完成多角色台词归属、情绪韵律配音与精确时长探测，
   单镜视频时长自动对齐 ``max(2.0, audio_dur + 0.35)``，确保全片音画严格同步。
3. 动静路由：``asset_mode == "ai_video"`` 且启用 ``use_ai_video`` 且传入 ``video_gen`` 时走图生视频，
   其余镜头走免费 FFmpeg Ken Burns 动态运镜（奇数镜缓慢推近，偶数镜缓慢拉远平移）。
4. 自动生成精确时间轴 UTF-8 SRT 字幕，FFmpeg 拼接并可选混入循环 BGM，输出浏览器 ``<video>``
   原生可播的 H.264 + AAC 竖屏 MP4，并回写分镜 JSON 的 ``video_path``。
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Sequence

from PIL import Image, ImageDraw, ImageFont

from src.tts.audio_drama import (
    DEFAULT_NARRATOR_VOICE,
    EMOTION_PROSODY,
    NARRATOR_SPEAKER,
    AudioDramaScript,
    DramaLine,
    VoiceCastEntry,
    parse_chapter_to_script,
    render_audio_drama,
    resolve_safe_bgm_path,
)
from src.video.novel_to_storyboard import (
    StoryboardShot,
    load_storyboard,
    resolve_safe_shot_clip_path,
    resolve_safe_shot_image_path,
    save_storyboard,
    storyboard_shot_image_path,
)
from src.videogen.video_generator import (
    ESTIMATED_I2V_COST_PER_SHOT_USD,
    SUPPORTED_VIDEO_BACKENDS,
)

try:
    from src.task_queue.workers import TaskCancelled
except ImportError:  # pragma: no cover

    class TaskCancelled(Exception):  # type: ignore[no-redef]
        """Fallback cancellation sentinel when task_queue is unavailable."""

log = logging.getLogger("video.storyboard_renderer")

SUPPORTED_TRANSITIONS: tuple[str, ...] = (
    "none",
    "fade",
    "smoothleft",
    "wipeleft",
    "dissolve",
    "zoomin",
)


def compute_crossfade_timeline(
    durations: Sequence[float],
    transition: str,
    transition_duration: float,
) -> tuple[list[tuple[float, float]], list[float], float]:
    """计算 xfade 交叠后的精确 SRT 字幕时间窗、FFmpeg xfade 偏移量与成片总时长。

    返回 ``(srt_windows, xfade_offsets, total_duration)``：
    - 当 ``transition == "none"``、镜头数 < 2 或 ``transition_duration <= 0`` 时，返回连续无交叠时间轴；
    - 否则每个镜头边界的安全交叠为 ``ov_i = min(transition_duration, d_i * 0.35, d_{i+1} * 0.35)``，
      确保 ``srt_windows`` 单调、``start < end`` 且与 FFmpeg ``xfade`` 画面切换严格同步。
    """
    durs = [max(0.0, float(d)) for d in durations]
    if not durs:
        return [], [], 0.0

    norm_transition = str(transition or "none").strip().lower()
    td = max(0.0, float(transition_duration or 0.0))

    if norm_transition == "none" or len(durs) < 2 or td <= 0.0:
        windows: list[tuple[float, float]] = []
        cursor = 0.0
        for d in durs:
            windows.append((round(cursor, 4), round(cursor + d, 4)))
            cursor += d
        return windows, [], round(cursor, 4)

    offsets: list[float] = []
    starts: list[float] = [0.0]
    cum_duration = durs[0]

    for idx in range(len(durs) - 1):
        ov = min(td, durs[idx] * 0.35, durs[idx + 1] * 0.35)
        offset = max(starts[-1], cum_duration - ov)
        offsets.append(round(offset, 4))
        starts.append(offset)
        cum_duration = offset + durs[idx + 1]

    srt_windows: list[tuple[float, float]] = []
    for idx in range(len(durs)):
        start_t = starts[idx]
        end_t = starts[idx + 1] if idx + 1 < len(durs) else cum_duration
        srt_windows.append((round(start_t, 4), round(end_t, 4)))

    return srt_windows, offsets, round(cum_duration, 4)

# ---------------------------------------------------------------------------
# Output Path Helpers
# ---------------------------------------------------------------------------


def storyboard_video_path(novel_dir: Path, chapter_num: int) -> Path:
    """章节漫剧成片 MP4 落盘路径。"""
    return Path(novel_dir) / "storyboards" / f"chapter_{chapter_num:03d}_drama.mp4"


def storyboard_subtitle_path(novel_dir: Path, chapter_num: int) -> Path:
    """章节漫剧 SRT 字幕落盘路径。"""
    return Path(novel_dir) / "storyboards" / f"chapter_{chapter_num:03d}_drama.srt"


def shot_i2v_clip_path(novel_dir: Path, chapter_num: int, shot_id: int) -> Path:
    """单镜 I2V 动态片段缓存落盘路径。"""
    return (
        Path(novel_dir)
        / "storyboards"
        / f"chapter_{chapter_num:03d}_shot_{shot_id:02d}_i2v.mp4"
    )


def compute_shot_i2v_cache_key(
    visual_prompt: str,
    image_path: Path | None,
    backend_name: str,
    duration_sec: float,
) -> str:
    """计算单镜 I2V 缓存指纹（SHA1 前 16 位 hex），提示词/首帧图/后端/时长任一变化即失效。"""
    norm_prompt = " ".join((visual_prompt or "").strip().split())
    img_hash = "no-image"
    if image_path is not None:
        img_p = Path(image_path)
        if img_p.is_file():
            img_hash = hashlib.sha1(img_p.read_bytes()).hexdigest()
    norm_backend = (backend_name or "default").strip().lower()
    norm_dur = f"{round(float(duration_sec or 0.0), 1):.1f}"
    raw = f"{norm_prompt}|{img_hash}|{norm_backend}|{norm_dur}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _atomic_copy_file(src: Path, dst: Path) -> Path:
    """原子拷贝二进制文件至目标路径，防止中途中断污染缓存。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=dst.parent,
            prefix=f".{dst.stem}_",
            suffix=dst.suffix or ".tmp",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
        shutil.copyfile(src, tmp_path)
        os.replace(tmp_path, dst)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return dst


# ---------------------------------------------------------------------------
# FFmpeg & Media Helpers
# ---------------------------------------------------------------------------


def _run_ffmpeg(args: list[str], *, timeout: int = 300) -> None:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        raise RuntimeError(f"FFmpeg 执行失败 ({proc.returncode}): {err}")


def _probe_duration(media_path: Path) -> float:
    """用 ffprobe 读取音视频真实时长（秒）；失败时返回 0.0。"""
    if shutil.which("ffprobe") is None or not Path(media_path).is_file():
        return 0.0
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=15)
        if proc.returncode == 0 and proc.stdout.strip():
            val = float(proc.stdout.strip())
            return val if val > 0 else 0.0
    except Exception:
        pass
    return 0.0


def _probe_video_duration(media_path: Path) -> float:
    """用 ffprobe 读取视频流精确时长（秒），避免 AAC 尾部帧填充导致的 xfade 偏移漂移。"""
    if shutil.which("ffprobe") is None or not Path(media_path).is_file():
        return 0.0
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=15)
        if proc.returncode == 0 and proc.stdout.strip() and proc.stdout.strip() != "N/A":
            val = float(proc.stdout.strip())
            if val > 0:
                return val
    except Exception:
        pass
    return _probe_duration(media_path)


def _has_audio_stream(media_path: Path) -> bool:
    """探测媒体文件是否包含音频轨。"""
    if shutil.which("ffprobe") is None or not Path(media_path).is_file():
        return True
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a",
        "-show_entries",
        "stream=index",
        "-of",
        "csv=p=0",
        str(media_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=10)
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except Exception:
        return True


def _escape_concat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def _generate_silence_wav(output_wav: Path, duration_sec: float) -> None:
    dur = max(0.1, float(duration_sec))
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=stereo",
            "-t",
            f"{dur:.3f}",
            "-c:a",
            "pcm_s16le",
            str(output_wav),
        ]
    )


def _normalize_audio_to_duration(
    src_audio: Path,
    output_wav: Path,
    target_duration: float,
) -> None:
    """将输入音频规整为 44.1kHz stereo WAV，并尾部补静音/裁切至精确 target_duration。"""
    dur = max(0.1, float(target_duration))
    _run_ffmpeg(
        [
            "-i",
            str(src_audio),
            "-af",
            "aresample=44100,aformat=channel_layouts=stereo,apad",
            "-t",
            f"{dur:.3f}",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(output_wav),
        ]
    )


# ---------------------------------------------------------------------------
# Subtitle (SRT) Formatting
# ---------------------------------------------------------------------------


def _format_srt_timestamp(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000)))
    hours = ms_total // 3_600_000
    rem = ms_total % 3_600_000
    minutes = rem // 60_000
    rem %= 60_000
    secs = rem // 1000
    millis = rem % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


_SRT_BREAK_CHARS = "。！？；，、：!?;, "


def _wrap_srt_text(text: str, line_len: int = 15, max_lines: int = 3) -> str:
    """将长中文旁白按每行约 15 字自然折行（最多 3 行），优先在标点处断行。"""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned or len(cleaned) <= line_len:
        return cleaned

    lines: list[str] = []
    rest = cleaned
    while rest and len(lines) < max_lines:
        if len(rest) <= line_len:
            lines.append(rest)
            rest = ""
            break
        if len(lines) == max_lines - 1:
            cut = rest[:line_len]
            if len(rest) > line_len:
                cut = cut[:-1] + "…" if len(cut) > 1 else "…"
            lines.append(cut)
            rest = ""
            break

        # 优先在 [8, line_len] 区间内的标点处断行，避免生硬切开短句
        window = rest[:line_len]
        split_at = -1
        for i in range(len(window) - 1, min(len(window), 7) - 1, -1):
            if window[i] in _SRT_BREAK_CHARS:
                split_at = i + 1
                break
        if split_at <= 0:
            split_at = line_len
            if split_at < len(rest) and rest[split_at] in _NO_LINE_START_PUNCT:
                # 避免下一行以孤立标点开头：向前拉回一字
                if split_at > 2:
                    split_at -= 1
                else:
                    split_at += 1
        lines.append(rest[:split_at].strip())
        rest = rest[split_at:].lstrip()

    return "\n".join(ln for ln in lines if ln)


def _build_srt_content(entries: list[tuple[float, float, str]]) -> str:
    blocks: list[str] = []
    idx = 1
    for start_sec, end_sec, raw_text in entries:
        text = _wrap_srt_text(raw_text, line_len=15, max_lines=3)
        if not text:
            continue
        if end_sec <= start_sec:
            end_sec = start_sec + 0.5
        blocks.append(
            f"{idx}\n"
            f"{_format_srt_timestamp(start_sec)} --> {_format_srt_timestamp(end_sec)}\n"
            f"{text}\n"
        )
        idx += 1
    return "\n".join(blocks)


def _atomic_write_text(path: Path, content: str) -> None:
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
            tf.write(content)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# High-Quality Cinematic Placeholder Card (PIL)
# ---------------------------------------------------------------------------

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


@functools.lru_cache(maxsize=32)
def _load_cjk_font_cached(
    size: int, candidates: tuple[str, ...]
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for font_path in candidates:
        if os.path.isfile(font_path):
            try:
                return ImageFont.truetype(font_path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return _load_cjk_font_cached(size, tuple(_CJK_FONT_CANDIDATES))


_NO_LINE_START_PUNCT: set[str] = set("。！？，、；：”’》】）·…—!?,.;:)]}」』〉〕")
_NO_LINE_END_PUNCT: set[str] = set("“‘《【（([{「『〈〔")

_CARD_BOILERPLATE_ANCHOR_RE = re.compile(r"[，,。；;\s]*角色定妆[:：].*$", flags=re.DOTALL)
_CARD_SCENE_PREFIX_RE = re.compile(r"^.*?画面表现[:：]\s*", flags=re.DOTALL)
_CARD_BOILERPLATE_CLAUSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:国风|古风|东方|赛博朋克|现代|都市|唯美|暗黑|悬疑|玄幻|仙侠|武侠|科幻|动漫|二次元)[^，,。；;]{0,12}(?:电影感|光影|画风|质感)"
    ),
    re.compile(r"竖屏\s*9[:：]16\s*构图"),
    re.compile(r"9[:：]16\s*竖屏(?:构图)?"),
    re.compile(r"电影级光影与景深"),
    re.compile(r"电影级光影"),
    re.compile(r"细腻光影层次"),
    re.compile(r"开篇定场氛围"),
    re.compile(r"悬念张力定格"),
    re.compile(r"情绪拉满"),
    re.compile(r"动态张力瞬间"),
    re.compile(r"高速运动模糊与粒子特效"),
    re.compile(r"画面表现[:：]"),
    re.compile(r"无文字无水印"),
    re.compile(r"柔和棚拍轮廓光"),
    re.compile(r"^(?:远景横移|中景推进|双人中近景|低机位仰拍|特写镜头|过肩镜头|全景俯拍|推近特写|特写)$"),
)


def _clean_card_scene_text(visual_prompt: str, narration: str = "") -> str:
    """Strip internal image-gen prompt templates & character anchor dumps for viewer-facing cards."""
    text = (visual_prompt or "").strip()
    if text:
        # 1. Remove injected character appearance anchor dump (`角色定妆：...`)
        text = _CARD_BOILERPLATE_ANCHOR_RE.sub("", text).strip()

        # 2. If `画面表现：` marker exists, keep the cinematic scene description after it
        if "画面表现：" in text or "画面表现:" in text:
            text = _CARD_SCENE_PREFIX_RE.sub("", text).strip()

        # 3. Filter remaining internal image-gen style/camera/composition boilerplate tokens
        parts = [p.strip() for p in re.split(r"[，,；;]+", text) if p.strip()]
        kept: list[str] = []
        for part in parts:
            cleaned_part = part
            for pat in _CARD_BOILERPLATE_CLAUSE_PATTERNS:
                cleaned_part = pat.sub("", cleaned_part).strip()
            cleaned_part = cleaned_part.strip("，,、；; ")
            if cleaned_part:
                kept.append(cleaned_part)
        text = "，".join(kept).strip("，,、；; ")

    if not text:
        text = (narration or "").strip()
    return text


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
    max_lines: int = 8,
) -> list[str]:
    """按像素宽度对中英文混排文本做自然折行（含中文避头尾标点），超出 max_lines 时末尾省略。"""
    cleaned = " ".join((text or "").strip().split())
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

        candidate = buf + ch
        if _measure_text_w(draw, candidate, font) <= max_width or not buf:
            buf = candidate
            continue

        if ch == " ":
            all_lines.append(buf.rstrip())
            buf = ""
            continue

        if ch in _NO_LINE_START_PUNCT:
            # 避头标点：尽量拉前字共同换至下一行，杜绝孤立句号/逗号出现在行首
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
            # 极窄容器兜底：将标点挂在当前行尾，也不让它落到下一行首
            buf = buf + ch
            continue

        # 避尾标点：不让左引号/左括号孤悬行尾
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


def _render_placeholder_card(
    shot: StoryboardShot,
    output_png: Path | str,
    resolution: tuple[int, int] = (720, 1280),
) -> Path:
    """用 PIL 生成暗色渐变电影风竖屏分镜卡（无生图 API Key 时的零成本高质感兜底）。"""
    width = max(160, int(resolution[0]))
    height = max(160, int(resolution[1]))
    # 确保偶数尺寸，兼容 H.264 yuv420p
    width -= width % 2
    height -= height % 2

    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. 深蓝黑纵向平滑渐变背景（随镜号微调色温，避免连镜单调）
    is_odd = (int(shot.shot_id) % 2) == 1
    top_rgb = (12, 18, 38) if is_odd else (18, 16, 40)
    mid_rgb = (20, 30, 62) if is_odd else (28, 24, 58)
    bot_rgb = (7, 10, 20)

    grad_strip = Image.new("RGB", (1, height))
    strip_px = grad_strip.load()
    mid_y = int(height * 0.42)
    for y in range(height):
        if y <= mid_y:
            t = y / max(1, mid_y)
            r = int(top_rgb[0] + (mid_rgb[0] - top_rgb[0]) * t)
            g = int(top_rgb[1] + (mid_rgb[1] - top_rgb[1]) * t)
            b = int(top_rgb[2] + (mid_rgb[2] - top_rgb[2]) * t)
        else:
            t = (y - mid_y) / max(1, height - mid_y - 1)
            r = int(mid_rgb[0] + (bot_rgb[0] - mid_rgb[0]) * t)
            g = int(mid_rgb[1] + (bot_rgb[1] - mid_rgb[1]) * t)
            b = int(mid_rgb[2] + (bot_rgb[2] - mid_rgb[2]) * t)
        strip_px[0, y] = (r, g, b)

    img = grad_strip.resize((width, height), Image.Resampling.BILINEAR)
    draw = ImageDraw.Draw(img, "RGBA")

    # 2. 氛围光晕与装饰性影院细线
    gold = (212, 175, 92, 230)
    gold_soft = (212, 175, 92, 95)
    ivory = (244, 240, 230, 255)
    muted = (176, 188, 212, 220)

    cx, cy = width // 2, int(height * 0.34)
    for step in range(5, 0, -1):
        rad = int(min(width, height) * 0.08 * step)
        alpha = int(14 * (6 - step))
        glow_color = (72, 108, 180, alpha) if is_odd else (112, 82, 168, alpha)
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=glow_color)

    # 双层金色细边框
    m_outer = max(18, int(width * 0.036))
    m_inner = m_outer + max(6, int(width * 0.012))
    draw.rectangle(
        (m_outer, m_outer, width - m_outer, height - m_outer),
        outline=gold,
        width=2,
    )
    draw.rectangle(
        (m_inner, m_inner, width - m_inner, height - m_inner),
        outline=gold_soft,
        width=1,
    )

    # 字体尺寸按画布比例自适应
    scale = width / 720.0
    font_badge = _load_cjk_font(max(14, int(22 * scale)))
    font_title = _load_cjk_font(max(18, int(36 * scale)))
    font_body = _load_cjk_font(max(16, int(30 * scale)))
    font_meta = _load_cjk_font(max(13, int(20 * scale)))

    # 3. 顶部镜号与景别徽章
    badge_y = m_inner + int(28 * scale)
    badge_x = m_inner + int(24 * scale)
    camera_label = (shot.camera or "中景推进").strip()
    mode_label = "AI 动态" if shot.asset_mode == "ai_video" else "Ken Burns"
    badge_text = f"SHOT {int(shot.shot_id):02d}  ·  {camera_label}"

    tb = draw.textbbox((0, 0), badge_text, font=font_badge)
    pad_x = int(18 * scale)
    pad_y = int(10 * scale)
    pill_w = (tb[2] - tb[0]) + pad_x * 2
    pill_h = (tb[3] - tb[1]) + pad_y * 2
    draw.rounded_rectangle(
        (badge_x, badge_y, badge_x + pill_w, badge_y + pill_h),
        radius=max(6, int(12 * scale)),
        fill=(14, 20, 42, 210),
        outline=gold,
        width=1,
    )
    draw.text((badge_x + pad_x, badge_y + pad_y - 2), badge_text, font=font_badge, fill=gold)

    # 右上角动静路由标签
    mb = draw.textbbox((0, 0), mode_label, font=font_meta)
    mode_w = (mb[2] - mb[0]) + int(22 * scale)
    mode_h = (mb[3] - mb[1]) + int(14 * scale)
    mode_x = width - m_inner - int(24 * scale) - mode_w
    mode_y = badge_y + max(0, (pill_h - mode_h) // 2)
    draw.rounded_rectangle(
        (mode_x, mode_y, mode_x + mode_w, mode_y + mode_h),
        radius=max(5, int(10 * scale)),
        fill=(32, 42, 74, 190),
        outline=gold_soft,
        width=1,
    )
    draw.text((mode_x + int(11 * scale), mode_y + int(6 * scale)), mode_label, font=font_meta, fill=muted)

    # 4. 中部视觉构图提示卡片（画面意境 + 出场角色标签）
    center_box_top = int(height * 0.22)
    center_box_bot = int(height * 0.56)
    box_margin = m_inner + int(28 * scale)
    draw.rounded_rectangle(
        (box_margin, center_box_top, width - box_margin, center_box_bot),
        radius=max(10, int(18 * scale)),
        fill=(10, 15, 32, 145),
        outline=gold_soft,
        width=1,
    )

    # 中心装饰徽标与分镜画面提示
    header_text = f"第 {int(shot.shot_id):02d} 镜 · 电影分镜"
    hb = draw.textbbox((0, 0), header_text, font=font_title)
    hx = (width - (hb[2] - hb[0])) // 2
    hy = center_box_top + int(34 * scale)
    draw.text((hx, hy), header_text, font=font_title, fill=gold)

    # 分隔金线
    line_y = hy + (hb[3] - hb[1]) + int(22 * scale)
    draw.line(
        (width // 2 - int(80 * scale), line_y, width // 2 + int(80 * scale), line_y),
        fill=gold,
        width=2,
    )

    # 画面提示摘要（清洗内部生图模板与角色定妆串，仅保留观影级画面描述）
    vp_text = _clean_card_scene_text(shot.visual_prompt or "", shot.narration or "")
    if vp_text:
        vp_lines = _wrap_text_lines(
            draw,
            vp_text,
            font_meta,
            max_width=width - 2 * (box_margin + int(28 * scale)),
            max_lines=5,
        )
        cur_y = line_y + int(24 * scale)
        line_step = int(32 * scale)
        for ln in vp_lines:
            lb = draw.textbbox((0, 0), ln, font=font_meta)
            lx = (width - (lb[2] - lb[0])) // 2
            draw.text((lx, cur_y), ln, font=font_meta, fill=muted)
            cur_y += line_step

    # 出场角色徽章
    if shot.characters_in_shot:
        chars_line = "出场角色：" + " / ".join(shot.characters_in_shot[:4])
        cb = draw.textbbox((0, 0), chars_line, font=font_meta)
        cx_text = (width - (cb[2] - cb[0])) // 2
        cy_text = center_box_bot - int(46 * scale)
        draw.text((cx_text, cy_text), chars_line, font=font_meta, fill=gold)

    # 5. 底部磨砂旁白面板（自动换行中文旁白）
    panel_top = int(height * 0.62)
    panel_bot = height - m_inner - int(32 * scale)
    draw.rounded_rectangle(
        (box_margin, panel_top, width - box_margin, panel_bot),
        radius=max(10, int(18 * scale)),
        fill=(6, 10, 22, 215),
        outline=gold,
        width=1,
    )

    narration_text = (shot.narration or "（无旁白）").strip()
    text_max_w = width - 2 * (box_margin + int(30 * scale))
    nar_lines = _wrap_text_lines(
        draw,
        narration_text,
        font_body,
        max_width=text_max_w,
        max_lines=7,
    )
    line_height = int(44 * scale)
    total_text_h = len(nar_lines) * line_height
    start_y = panel_top + max(int(24 * scale), (panel_bot - panel_top - total_text_h) // 2)
    for idx, ln in enumerate(nar_lines):
        lb = draw.textbbox((0, 0), ln, font=font_body)
        lx = (width - (lb[2] - lb[0])) // 2
        ly = start_y + idx * line_height
        # 轻阴影提升可读性
        draw.text((lx + 2, ly + 2), ln, font=font_body, fill=(0, 0, 0, 180))
        draw.text((lx, ly), ln, font=font_body, fill=ivory)

    img.convert("RGB").save(out_path, format="PNG")
    return out_path


# ---------------------------------------------------------------------------
# Shot Audio & Video Segment Builders
# ---------------------------------------------------------------------------


def _synthesize_shot_audio(
    shot: StoryboardShot,
    characters: list[dict[str, Any]],
    *,
    novel_id: str,
    chapter_num: int,
    title: str,
    use_multi_role_audio: bool,
    decision_gate: Any | None,
    tts_fn: Callable | None,
    tmp_dir: Path,
    shot_idx: int,
    extra_tail_sec: float = 0.0,
) -> tuple[Path, float]:
    """为单个分镜生成规整 WAV 音轨，并返回 ``(wav_path, clip_duration_sec)``。"""
    narration = (shot.narration or "").strip()
    norm_wav = tmp_dir / f"shot_{shot_idx:03d}_audio.wav"
    fallback_dur = max(2.5, float(shot.duration_sec or 2.5))
    tail_pad = max(0.0, float(extra_tail_sec or 0.0))

    if narration:
        raw_audio = tmp_dir / f"shot_{shot_idx:03d}_raw.mp3"
        try:
            if use_multi_role_audio:
                mini_script = parse_chapter_to_script(
                    narration,
                    characters,
                    novel_id=novel_id,
                    chapter_number=chapter_num,
                    title=title,
                    decision_gate=decision_gate,
                )
            else:
                prosody = EMOTION_PROSODY["calm"]
                mini_script = AudioDramaScript(
                    novel_id=novel_id,
                    chapter_number=chapter_num,
                    title=title,
                    cast=[
                        VoiceCastEntry(
                            character=NARRATOR_SPEAKER,
                            gender="male",
                            voice=DEFAULT_NARRATOR_VOICE,
                            role_hint="旁白叙述",
                        )
                    ],
                    lines=[
                        DramaLine(
                            index=0,
                            kind="narration",
                            speaker=NARRATOR_SPEAKER,
                            text=narration,
                            emotion="calm",
                            voice=DEFAULT_NARRATOR_VOICE,
                            rate=prosody["rate"],
                            pitch=prosody["pitch"],
                            confidence=1.0,
                        )
                    ],
                    used_decision_gate=False,
                )

            if mini_script.lines:
                res = render_audio_drama(
                    mini_script,
                    raw_audio,
                    tts_fn=tts_fn,
                )
                audio_dur = _probe_duration(raw_audio)
                if audio_dur <= 0:
                    audio_dur = float(res.get("duration_sec") or 0.0)
                if audio_dur > 0 and raw_audio.is_file() and raw_audio.stat().st_size > 0:
                    clip_dur = max(2.0, audio_dur + 0.35) + tail_pad
                    _normalize_audio_to_duration(raw_audio, norm_wav, clip_dur)
                    return norm_wav, clip_dur
        except Exception as exc:
            log.warning(
                "分镜 shot_id=%d 语音合成失败，自动降级为静音轨兜底: %s",
                shot.shot_id,
                exc,
            )

    # 旁白为空或合成失败：生成 max(2.5, shot.duration_sec) 秒静音轨兜底
    clip_dur = max(2.0, fallback_dur + 0.35) + tail_pad
    _generate_silence_wav(norm_wav, clip_dur)
    return norm_wav, clip_dur


def _render_ken_burns_clip(
    image_path: Path,
    audio_wav: Path,
    output_mp4: Path,
    *,
    shot_id: int,
    duration_sec: float,
    resolution: tuple[int, int],
    fps: int,
) -> None:
    """使用 FFmpeg scale + zoompan 将静图转为流畅 Ken Burns 动态 H.264 片段并与音轨合流。"""
    width = int(resolution[0]) - (int(resolution[0]) % 2)
    height = int(resolution[1]) - (int(resolution[1]) % 2)
    fps_int = max(1, int(fps))
    total_frames = max(2, int(round(duration_sec * fps_int)))
    denom = max(1, total_frames - 1)

    # 预放大 1.5x 居中裁切，保证 1.12x 推拉时不出现边缘黑边和像素抖动
    sw = int(round(width * 1.5))
    sh = int(round(height * 1.5))
    sw -= sw % 2
    sh -= sh % 2

    if int(shot_id) % 2 == 1:
        # 奇数镜：缓慢推近 1.0 -> 1.12
        z_expr = f"min(1.12,1.0+0.12*on/{denom})"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    else:
        # 偶数镜：缓慢拉远 1.12 -> 1.0 + 轻微横向平移
        z_expr = f"max(1.0,1.12-0.12*on/{denom})"
        x_expr = f"max(0,min(iw-iw/zoom,iw/2-(iw/zoom/2)+(iw*0.03)*(on/{denom}-0.5)))"
        y_expr = "ih/2-(ih/zoom/2)"

    vf = (
        f"[0:v]scale={sw}:{sh}:force_original_aspect_ratio=increase,"
        f"crop={sw}:{sh},"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':"
        f"d={total_frames}:s={width}x{height}:fps={fps_int},"
        f"format=yuv420p[v]"
    )

    _run_ffmpeg(
        [
            "-i",
            str(image_path),
            "-i",
            str(audio_wav),
            "-filter_complex",
            vf,
            "-map",
            "[v]",
            "-map",
            "1:a",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(fps_int),
            "-c:a",
            "aac",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-b:a",
            "128k",
            "-t",
            f"{duration_sec:.3f}",
            str(output_mp4),
        ]
    )


def _call_video_generator(
    video_gen: Any,
    prompt: str,
    image_path: Path,
    duration_sec: float,
) -> Path | None:
    """兼容标准 VideoGenerator.generate(prompt, image_path=..., duration=...) 与简化桩对象。

    仅对 ``inspect.signature`` 捕获 ``(ValueError, TypeError)``；真正调用
    ``fn(...)`` 在 try/except 之外执行，杜绝下载超限 / SSRF 拦截等运行时
    ``ValueError`` 触发二次付费提交。
    """
    fn = video_gen.generate
    kwargs: dict[str, Any] = {}
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        has_var_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        if "image_path" in params or has_var_kw:
            kwargs["image_path"] = image_path
        if "duration" in params or has_var_kw:
            kwargs["duration"] = duration_sec
    except (ValueError, TypeError):
        kwargs = {}

    res = fn(prompt, **kwargs) if kwargs else fn(prompt)

    if res is None:
        return None
    if hasattr(res, "video_path"):
        return Path(res.video_path)
    if isinstance(res, (str, Path)):
        return Path(res)
    if isinstance(res, dict) and res.get("video_path"):
        return Path(res["video_path"])
    return None


def _render_ai_video_clip(
    raw_video_path: Path,
    audio_wav: Path,
    output_mp4: Path,
    *,
    duration_sec: float,
    resolution: tuple[int, int],
    fps: int,
) -> None:
    """将 AI 生成视频规整至目标分辨率/帧率/时长并与该镜多角色音轨合流。"""
    width = int(resolution[0]) - (int(resolution[0]) % 2)
    height = int(resolution[1]) - (int(resolution[1]) % 2)
    fps_int = max(1, int(fps))

    vf = (
        f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},fps={fps_int},format=yuv420p[v]"
    )

    _run_ffmpeg(
        [
            "-stream_loop",
            "-1",
            "-i",
            str(raw_video_path),
            "-i",
            str(audio_wav),
            "-filter_complex",
            vf,
            "-map",
            "[v]",
            "-map",
            "1:a",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(fps_int),
            "-c:a",
            "aac",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-b:a",
            "128k",
            "-t",
            f"{duration_sec:.3f}",
            str(output_mp4),
        ]
    )


def _assemble_clips_with_xfade(
    clip_paths: list[Path],
    clip_durations: list[float],
    xfade_offsets: list[float],
    output_mp4: Path,
    *,
    transition: str,
    transition_duration: float,
    fps: int,
) -> None:
    """使用 FFmpeg xfade + acrossfade 将多镜合成为平滑电影转场成片。"""
    n = len(clip_paths)
    fps_int = max(1, int(fps))
    clips_have_audio = all(_has_audio_stream(p) for p in clip_paths)

    inputs: list[str] = []
    filter_parts: list[str] = []

    for i, clip_p in enumerate(clip_paths):
        inputs.extend(["-i", str(clip_p)])
        # 统一时基、帧率与像素格式，避免混合 Ken Burns 与 AI 视频时 xfade 时基不匹配报错
        filter_parts.append(
            f"[{i}:v]setpts=PTS-STARTPTS,fps={fps_int},settb=AVTB,format=yuv420p[v{i}]"
        )
        if clips_have_audio:
            filter_parts.append(
                f"[{i}:a]aresample=44100,aformat=channel_layouts=stereo[a{i}]"
            )

    prev_v = "[v0]"
    prev_a = "[a0]"
    for k in range(n - 1):
        ov = min(
            float(transition_duration),
            clip_durations[k] * 0.35,
            clip_durations[k + 1] * 0.35,
        )
        ov = max(0.02, ov)
        off = float(xfade_offsets[k])
        next_v = f"[vx{k + 1}]"
        filter_parts.append(
            f"{prev_v}[v{k + 1}]xfade=transition={transition}:duration={ov:.4f}:offset={off:.4f}{next_v}"
        )
        prev_v = next_v

        if clips_have_audio:
            next_a = f"[ax{k + 1}]"
            filter_parts.append(
                f"{prev_a}[a{k + 1}]acrossfade=d={ov:.4f}:c1=tri:c2=tri{next_a}"
            )
            prev_a = next_a

    # 最终输出帧再规整为 yuv420p，保证浏览器 <video> 100% 兼容
    filter_parts.append(f"{prev_v}format=yuv420p[vout]")

    cmd = [
        *inputs,
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[vout]",
    ]
    if clips_have_audio:
        cmd.extend(
            [
                "-map",
                prev_a,
                "-c:a",
                "aac",
                "-ar",
                "44100",
                "-ac",
                "2",
                "-b:a",
                "128k",
            ]
        )
    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(fps_int),
            "-movflags",
            "+faststart",
            str(output_mp4),
        ]
    )
    _run_ffmpeg(cmd)


def _assemble_clips_with_concat(
    clip_paths: list[Path],
    output_mp4: Path,
    *,
    tmp_dir: Path,
) -> None:
    """无转场或 xfade 失败兜底时，使用 FFmpeg concat demuxer 无损快速拼接。"""
    concat_list = tmp_dir / "concat_clips.txt"
    concat_list.write_text(
        "\n".join(f"file '{_escape_concat_path(p)}'" for p in clip_paths) + "\n",
        encoding="utf-8",
    )
    _run_ffmpeg(
        [
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(output_mp4),
        ]
    )


def _mix_bgm_onto_video(
    assembled_mp4: Path,
    bgm_file: Path,
    output_mp4: Path,
    *,
    bgm_volume: float,
    bgm_ducking: bool,
) -> bool:
    """将循环 BGM 混入视频音轨（支持人声触发 sidechaincompress 自动闪避，失败时降级 amix）。

    返回实际是否使用了 ``sidechaincompress`` 闪避。
    """
    vol = max(0.0, min(1.0, float(bgm_volume)))
    if bgm_ducking:
        duck_filter = (
            "[0:a]asplit=2[voice_out][voice_sc];"
            f"[1:a]aresample=44100,aformat=channel_layouts=stereo,volume={vol:.3f}[bgm_raw];"
            "[bgm_raw][voice_sc]sidechaincompress=threshold=0.03:ratio=6:attack=30:release=350[bgm_ducked];"
            "[voice_out][bgm_ducked]amix=inputs=2:duration=first:dropout_transition=2[aout]"
        )
        try:
            _run_ffmpeg(
                [
                    "-i",
                    str(assembled_mp4),
                    "-stream_loop",
                    "-1",
                    "-i",
                    str(bgm_file),
                    "-filter_complex",
                    duck_filter,
                    "-map",
                    "0:v",
                    "-map",
                    "[aout]",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    "-b:a",
                    "128k",
                    "-movflags",
                    "+faststart",
                    str(output_mp4),
                ]
            )
            return True
        except Exception as exc:
            log.warning(
                "漫剧 BGM 自动闪避（sidechaincompress）失败，降级普通 amix 混音: %s",
                exc,
            )

    _run_ffmpeg(
        [
            "-i",
            str(assembled_mp4),
            "-stream_loop",
            "-1",
            "-i",
            str(bgm_file),
            "-filter_complex",
            (
                f"[1:a]volume={vol:.3f},aresample=44100,aformat=channel_layouts=stereo[bgm];"
                "[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
            ),
            "-map",
            "0:v",
            "-map",
            "[aout]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(output_mp4),
        ]
    )
    return False


# ---------------------------------------------------------------------------
# Main Public Entry Point
# ---------------------------------------------------------------------------


def render_storyboard_to_video(
    novel_dir: Path,
    chapter_num: int,
    *,
    use_multi_role_audio: bool = True,
    use_ai_video: bool = False,
    decision_gate: Any | None = None,
    tts_fn: Callable | None = None,
    image_gen: Any | None = None,
    video_gen: Any | None = None,
    bgm_path: str | None = None,
    bgm_volume: float = 0.12,
    resolution: tuple[int, int] = (720, 1280),
    fps: int = 24,
    progress_callback: Callable[[float, str], None] | None = None,
    allowed_bgm_roots: Sequence[Path] | None = None,
    transition: str = "fade",
    transition_duration: float = 0.35,
    bgm_ducking: bool = True,
    max_ai_video_shots: int = 3,
    max_ai_video_budget_usd: float | None = None,
    reuse_cached_i2v: bool = True,
    video_backend: str | None = None,
) -> dict[str, Any]:
    """将已确认的章节漫剧分镜表所见即所得地合成为 9:16 H.264/AAC MP4 + UTF-8 SRT 字幕。"""
    novel_dir = Path(novel_dir)

    requested_transition = str(transition or "none").strip().lower()
    if requested_transition not in SUPPORTED_TRANSITIONS:
        raise ValueError(
            f"不支持的转场效果 {transition!r}，可选: {', '.join(SUPPORTED_TRANSITIONS)}"
        )
    td = max(0.0, min(1.5, float(transition_duration or 0.0)))

    normalized_video_backend: str | None = None
    if video_backend is not None and str(video_backend).strip():
        normalized_video_backend = str(video_backend).strip().lower()
        if normalized_video_backend not in SUPPORTED_VIDEO_BACKENDS:
            raise ValueError(
                f"不支持的 AI 视频后端 {video_backend!r}，可选: {', '.join(SUPPORTED_VIDEO_BACKENDS)}"
            )

    max_shots_cap = max(0, int(max_ai_video_shots))
    budget_cap: float | None = (
        max(0.0, float(max_ai_video_budget_usd))
        if max_ai_video_budget_usd is not None
        else None
    )

    valid_bgm: Path | None = None
    if bgm_path and str(bgm_path).strip():
        if allowed_bgm_roots is not None:
            bgm_roots = list(allowed_bgm_roots)
        else:
            workspace_root = novel_dir.parent.parent
            bgm_roots = [
                novel_dir / "bgm",
                novel_dir / "audio_drama",
                workspace_root / "assets" / "bgm",
            ]
        valid_bgm = resolve_safe_bgm_path(bgm_path, bgm_roots)

    def _report(pct: float, msg: str) -> None:
        if progress_callback is not None:
            try:
                progress_callback(max(0.0, min(1.0, float(pct))), msg)
            except TaskCancelled:
                raise
            except Exception as exc:
                if exc.__class__.__name__ == "TaskCancelled":
                    raise
                pass

    # 1. 加载分镜表与角色表
    storyboard = load_storyboard(novel_dir, chapter_num)
    if storyboard is None:
        raise FileNotFoundError(f"第 {chapter_num} 章分镜表尚未生成，请先生成分镜")
    if not storyboard.shots:
        raise ValueError(f"第 {chapter_num} 章分镜表为空，无法合成视频")

    characters: list[dict[str, Any]] = []
    novel_json = novel_dir / "novel.json"
    if novel_json.is_file():
        try:
            novel_data = json.loads(novel_json.read_text(encoding="utf-8"))
            raw_chars = novel_data.get("characters")
            if isinstance(raw_chars, list):
                characters = [c for c in raw_chars if isinstance(c, dict)]
        except Exception as exc:
            log.warning("读取 novel.json 角色表失败（回退空角色列表）: %s", exc)

    # 2. 检查 FFmpeg 可用性
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("未检测到 FFmpeg，请先安装 FFmpeg 后再合成视频")

    # 2b. 先确定配置默认后端（保证无 Key / max_ai_video_shots=0 时也能离线命中缓存）
    cfg: dict[str, Any] | None = None
    vg_cfg_raw: dict[str, Any] = {}
    if use_ai_video and video_gen is None:
        try:
            from src.config_manager import load_config

            cfg = load_config()
            if isinstance(cfg, dict) and isinstance(cfg.get("videogen"), dict):
                vg_cfg_raw = dict(cfg["videogen"])
        except Exception as exc:
            log.warning("读取 videogen 配置失败，默认回退 siliconflow: %s", exc)

    configured_backend = (
        str(normalized_video_backend or vg_cfg_raw.get("backend") or "siliconflow")
        .strip()
        .lower()
        or "siliconflow"
    )

    # 仅在需要新生成 I2V 镜头（max_shots_cap > 0）且未注入 video_gen 时实例化后端
    owned_video_gen: Any | None = None
    if use_ai_video and video_gen is None and max_shots_cap > 0:
        try:
            from src.videogen.video_generator import (
                build_videogen_config,
                create_video_generator,
            )

            vg_cfg = build_videogen_config(
                cfg,
                normalized_video_backend,
                project_id=storyboard.novel_id,
                output_dir=novel_dir / "storyboards" / "i2v_tmp",
            )
            video_gen = create_video_generator(vg_cfg)
            owned_video_gen = video_gen
        except Exception as exc:
            log.warning("AI 视频后端初始化失败，将自动降级为 Ken Burns: %s", exc)

    if normalized_video_backend:
        effective_backend_name = normalized_video_backend
    elif video_gen is not None and getattr(video_gen, "_provider_name", None):
        effective_backend_name = str(video_gen._provider_name).strip().lower()
    elif video_gen is not None:
        effective_backend_name = video_gen.__class__.__name__.lower()
    else:
        effective_backend_name = configured_backend

    try:
        return _render_storyboard_body(
            novel_dir=novel_dir,
            chapter_num=chapter_num,
            storyboard=storyboard,
            characters=characters,
            use_multi_role_audio=use_multi_role_audio,
            use_ai_video=use_ai_video,
            decision_gate=decision_gate,
            tts_fn=tts_fn,
            image_gen=image_gen,
            video_gen=video_gen,
            valid_bgm=valid_bgm,
            bgm_volume=bgm_volume,
            resolution=resolution,
            fps=fps,
            requested_transition=requested_transition,
            td=td,
            bgm_ducking=bgm_ducking,
            max_shots_cap=max_shots_cap,
            budget_cap=budget_cap,
            reuse_cached_i2v=reuse_cached_i2v,
            normalized_video_backend=normalized_video_backend,
            effective_backend_name=effective_backend_name,
            report_fn=_report,
        )
    finally:
        if owned_video_gen is not None:
            try:
                owned_video_gen.close()
            except Exception:
                pass


def _render_storyboard_body(
    *,
    novel_dir: Path,
    chapter_num: int,
    storyboard: Any,
    characters: list[dict[str, Any]],
    use_multi_role_audio: bool,
    use_ai_video: bool,
    decision_gate: Any | None,
    tts_fn: Callable | None,
    image_gen: Any | None,
    video_gen: Any | None,
    valid_bgm: Path | None,
    bgm_volume: float,
    resolution: tuple[int, int],
    fps: int,
    requested_transition: str,
    td: float,
    bgm_ducking: bool,
    max_shots_cap: int,
    budget_cap: float | None,
    reuse_cached_i2v: bool,
    normalized_video_backend: str | None,
    effective_backend_name: str,
    report_fn: Callable[[float, str], None],
) -> dict[str, Any]:
    _report = report_fn

    raw_unit_cost = (
        getattr(video_gen, "_unit_cost_usd", None) if video_gen is not None else None
    )
    if isinstance(raw_unit_cost, (int, float)) and raw_unit_cost >= 0:
        unit_cost = float(raw_unit_cost)
    else:
        unit_cost = float(
            ESTIMATED_I2V_COST_PER_SHOT_USD.get(effective_backend_name, 0.25)
        )

    _report(0.05, f"开始合成第 {chapter_num} 章有声漫剧（共 {len(storyboard.shots)} 镜）...")

    out_video = storyboard_video_path(novel_dir, chapter_num)
    out_srt = storyboard_subtitle_path(novel_dir, chapter_num)
    out_video.parent.mkdir(parents=True, exist_ok=True)

    clip_paths: list[Path] = []
    clip_durations: list[float] = []
    ai_video_shots = 0
    ai_video_cached_hits = 0
    ai_video_generated = 0
    ai_video_budget_skipped = 0
    estimated_ai_video_cost_usd = 0.0
    static_shots = 0
    total_shots = len(storyboard.shots)
    fps_int = max(1, int(fps))

    effective_transition = (
        requested_transition
        if (requested_transition != "none" and total_shots >= 2 and td > 0.0)
        else "none"
    )
    # 为非末镜预留整帧对齐的转场 handle，避免交叉淡入淡出吃掉台词尾音并保持成片节奏充沛
    transition_handle_sec = (
        math.ceil(td * fps_int) / float(fps_int)
        if effective_transition != "none"
        else 0.0
    )

    with tempfile.TemporaryDirectory(prefix="storyboard_render_") as tmp:
        tmp_dir = Path(tmp)

        # 3. 逐镜处理（所见即所得，绝不丢弃已有分镜图）
        for idx, shot in enumerate(storyboard.shots):
            _report(
                0.08 + 0.72 * (idx / max(1, total_shots)),
                f"正在处理第 {idx + 1}/{total_shots} 镜（shot_id={shot.shot_id}）...",
            )

            # 3a. 画面准备（安全校验 storyboards 边界，并统一经 PIL 转单帧静态 PNG 防止多帧 GIF/坏图崩溃）
            shot_img_path: Path | None = None
            hash_img_path: Path | None = None
            if shot.image_path:
                try:
                    safe_cand = resolve_safe_shot_image_path(shot.image_path, novel_dir)
                except ValueError as exc:
                    log.warning("分镜 shot_id=%d 图片路径越权，已忽略: %s", shot.shot_id, exc)
                    safe_cand = None
                if safe_cand is not None and safe_cand.is_file():
                    static_png = tmp_dir / f"shot_{idx:03d}_static.png"
                    try:
                        with Image.open(safe_cand) as raw_img:
                            if getattr(raw_img, "is_animated", False):
                                raw_img.seek(0)
                            raw_img.convert("RGB").save(static_png, format="PNG")
                        shot_img_path = static_png
                        hash_img_path = safe_cand
                    except Exception as exc:
                        log.warning(
                            "分镜 shot_id=%d 图片损坏或不可解码，将尝试补图/占位卡: %s",
                            shot.shot_id,
                            exc,
                        )
                        shot_img_path = None

            if shot_img_path is None and image_gen is not None:
                try:
                    gen_img = image_gen.generate(shot.visual_prompt)
                    if isinstance(gen_img, Image.Image):
                        saved_img = storyboard_shot_image_path(
                            novel_dir, chapter_num, shot.shot_id
                        )
                        saved_img.parent.mkdir(parents=True, exist_ok=True)
                        gen_img.convert("RGB").save(saved_img, format="PNG")
                        shot.image_path = str(saved_img)
                        shot_img_path = saved_img
                        hash_img_path = saved_img
                    elif isinstance(gen_img, (str, Path)) and Path(gen_img).is_file():
                        static_png = tmp_dir / f"shot_{idx:03d}_gen.png"
                        with Image.open(gen_img) as raw_img:
                            if getattr(raw_img, "is_animated", False):
                                raw_img.seek(0)
                            raw_img.convert("RGB").save(static_png, format="PNG")
                        shot.image_path = str(gen_img)
                        shot_img_path = static_png
                        hash_img_path = Path(gen_img)
                except Exception as exc:
                    log.warning(
                        "分镜 shot_id=%d 自动补图失败，降级使用内置电影分镜卡: %s",
                        shot.shot_id,
                        exc,
                    )

            if shot_img_path is None:
                card_path = tmp_dir / f"placeholder_shot_{shot.shot_id:02d}.png"
                shot_img_path = _render_placeholder_card(
                    shot,
                    card_path,
                    resolution=resolution,
                )
                hash_img_path = shot_img_path

            # 3b. 逐镜配音（音画严格同步）
            extra_tail = transition_handle_sec if idx < total_shots - 1 else 0.0
            shot_audio_wav, clip_dur = _synthesize_shot_audio(
                shot,
                characters,
                novel_id=storyboard.novel_id,
                chapter_num=chapter_num,
                title=storyboard.title,
                use_multi_role_audio=use_multi_role_audio,
                decision_gate=decision_gate,
                tts_fn=tts_fn,
                tmp_dir=tmp_dir,
                shot_idx=idx,
                extra_tail_sec=extra_tail,
            )

            # 3c. 单镜视频片段（动静路由 + 单镜 I2V 缓存 + 镜头数/预算双熔断）
            clip_mp4 = tmp_dir / f"clip_{idx:03d}.mp4"
            rendered_as_ai = False
            if shot.asset_mode == "ai_video" and use_ai_video:
                expected_key = compute_shot_i2v_cache_key(
                    shot.visual_prompt,
                    hash_img_path,
                    effective_backend_name,
                    float(shot.duration_sec or clip_dur),
                )

                # 1) 优先尝试命中安全沙箱内的单镜 I2V 缓存（$0 消耗且不占新生成配额）
                if reuse_cached_i2v and shot.i2v_clip_path:
                    cached_clip: Path | None = None
                    try:
                        cached_clip = resolve_safe_shot_clip_path(
                            shot.i2v_clip_path, novel_dir
                        )
                    except ValueError as exc:
                        log.warning(
                            "分镜 shot_id=%d I2V 缓存路径越权，已忽略: %s",
                            shot.shot_id,
                            exc,
                        )
                    if (
                        cached_clip is not None
                        and cached_clip.is_file()
                        and cached_clip.stat().st_size > 0
                        and bool(shot.i2v_cache_key)
                        and shot.i2v_cache_key == expected_key
                    ):
                        try:
                            _render_ai_video_clip(
                                cached_clip,
                                shot_audio_wav,
                                clip_mp4,
                                duration_sec=clip_dur,
                                resolution=resolution,
                                fps=fps_int,
                            )
                            rendered_as_ai = True
                            ai_video_cached_hits += 1
                            ai_video_shots += 1
                            log.info(
                                "分镜 shot_id=%d 命中 I2V 缓存 (%s)，省去付费生成",
                                shot.shot_id,
                                cached_clip.name,
                            )
                        except Exception as exc:
                            log.warning(
                                "分镜 shot_id=%d 缓存 I2V 片段解码失败，将尝试重新生成或降级: %s",
                                shot.shot_id,
                                exc,
                            )

                # 2) 未命中缓存：执行镜头数上限与美元预算双重熔断检查
                if not rendered_as_ai:
                    if ai_video_generated >= max_shots_cap:
                        ai_video_budget_skipped += 1
                        log.info(
                            "分镜 shot_id=%d 已达单章新增 I2V 镜头数上限 (%d)，自动降级为 Ken Burns 运镜",
                            shot.shot_id,
                            max_shots_cap,
                        )
                    elif (
                        budget_cap is not None
                        and (estimated_ai_video_cost_usd + unit_cost) > budget_cap + 1e-9
                    ):
                        ai_video_budget_skipped += 1
                        log.info(
                            "分镜 shot_id=%d 触发单章 I2V 预算熔断 (已用 $%.3f + 单镜 $%.3f > 上限 $%.3f)，自动降级为 Ken Burns 运镜",
                            shot.shot_id,
                            estimated_ai_video_cost_usd,
                            unit_cost,
                            budget_cap,
                        )
                    elif video_gen is not None:
                        # 每次发起付费 I2V 提交前立即检测协作取消，避免取消后继续烧钱
                        _report(
                            0.08 + 0.72 * ((idx + 0.5) / max(1, total_shots)),
                            f"正在为第 {idx + 1}/{total_shots} 镜提交 AI 动态视频（shot_id={shot.shot_id}）...",
                        )
                        # 提交前预先扣减镜头配额与美元预算，确保失败/超时请求也计入上限
                        ai_video_generated += 1
                        estimated_ai_video_cost_usd += unit_cost
                        try:
                            raw_ai_video = _call_video_generator(
                                video_gen,
                                shot.visual_prompt,
                                shot_img_path,
                                clip_dur,
                            )
                            if raw_ai_video is not None and raw_ai_video.is_file():
                                cached_target = shot_i2v_clip_path(
                                    novel_dir, chapter_num, shot.shot_id
                                )
                                _atomic_copy_file(raw_ai_video, cached_target)
                                i2v_tmp_root = (
                                    novel_dir / "storyboards" / "i2v_tmp"
                                ).resolve()
                                try:
                                    raw_resolved = raw_ai_video.resolve()
                                    if (
                                        raw_resolved != cached_target.resolve()
                                        and raw_resolved.is_relative_to(i2v_tmp_root)
                                    ):
                                        raw_resolved.unlink(missing_ok=True)
                                except Exception as cleanup_exc:
                                    log.debug(
                                        "清理临时 I2V 文件失败（已忽略）: %s",
                                        cleanup_exc,
                                    )
                                if (
                                    cached_target.is_file()
                                    and cached_target.stat().st_size > 0
                                ):
                                    shot.i2v_clip_path = (
                                        f"storyboards/{cached_target.name}"
                                    )
                                    shot.i2v_cache_key = expected_key
                                    # 立即落盘分镜缓存元数据，后续镜头或 FFmpeg 失败重跑可 $0 命中
                                    try:
                                        save_storyboard(novel_dir, storyboard)
                                    except Exception as save_exc:
                                        log.warning(
                                            "分镜 shot_id=%d I2V 缓存元数据即时落盘失败（非阻塞）: %s",
                                            shot.shot_id,
                                            save_exc,
                                        )
                                _render_ai_video_clip(
                                    cached_target,
                                    shot_audio_wav,
                                    clip_mp4,
                                    duration_sec=clip_dur,
                                    resolution=resolution,
                                    fps=fps_int,
                                )
                                rendered_as_ai = True
                                ai_video_shots += 1
                        except TaskCancelled:
                            raise
                        except Exception as exc:
                            if exc.__class__.__name__ == "TaskCancelled":
                                raise
                            log.warning(
                                "分镜 shot_id=%d AI 视频生成失败，自动降级为 Ken Burns 运镜: %s",
                                shot.shot_id,
                                exc,
                            )

            if not rendered_as_ai:
                _render_ken_burns_clip(
                    shot_img_path,
                    shot_audio_wav,
                    clip_mp4,
                    shot_id=shot.shot_id,
                    duration_sec=clip_dur,
                    resolution=resolution,
                    fps=fps_int,
                )
                static_shots += 1

            actual_clip_dur = _probe_video_duration(clip_mp4) or clip_dur
            clip_paths.append(clip_mp4)
            clip_durations.append(actual_clip_dur)

        # 4. 整章拼接（优先 xfade 电影转场，失败降级 concat）+ 同步 SRT + 可选 BGM 自动闪避混音
        _report(0.85, "正在拼接全章漫剧成片与生成同步字幕...")

        srt_windows, xfade_offsets, expected_total_dur = compute_crossfade_timeline(
            clip_durations,
            effective_transition,
            td,
        )

        assembled_mp4 = tmp_dir / "assembled.mp4"
        if effective_transition != "none" and len(clip_paths) >= 2 and xfade_offsets:
            try:
                _assemble_clips_with_xfade(
                    clip_paths,
                    clip_durations,
                    xfade_offsets,
                    assembled_mp4,
                    transition=effective_transition,
                    transition_duration=td,
                    fps=fps_int,
                )
            except Exception as exc:
                log.warning(
                    "FFmpeg xfade 转场 (%s) 执行失败，自动降级为无损 concat 拼接: %s",
                    effective_transition,
                    exc,
                )
                effective_transition = "none"
                srt_windows, _, expected_total_dur = compute_crossfade_timeline(
                    clip_durations,
                    "none",
                    0.0,
                )
                _assemble_clips_with_concat(clip_paths, assembled_mp4, tmp_dir=tmp_dir)
        else:
            effective_transition = "none"
            _assemble_clips_with_concat(clip_paths, assembled_mp4, tmp_dir=tmp_dir)

        srt_entries = [
            (srt_windows[i][0], srt_windows[i][1], storyboard.shots[i].narration)
            for i in range(len(clip_paths))
        ]
        srt_content = _build_srt_content(srt_entries)
        _atomic_write_text(out_srt, srt_content)

        tmp_final_mp4: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=out_video.parent,
                prefix=f".{out_video.stem}_",
                suffix=".mp4",
                delete=False,
            ) as tf:
                tmp_final_mp4 = Path(tf.name)

            if valid_bgm is not None:
                _mix_bgm_onto_video(
                    assembled_mp4,
                    valid_bgm,
                    tmp_final_mp4,
                    bgm_volume=bgm_volume,
                    bgm_ducking=bgm_ducking,
                )
            else:
                shutil.copyfile(assembled_mp4, tmp_final_mp4)

            os.replace(tmp_final_mp4, out_video)
            tmp_final_mp4 = None
        finally:
            if tmp_final_mp4 is not None:
                tmp_final_mp4.unlink(missing_ok=True)

    final_dur = _probe_duration(out_video)
    if final_dur <= 0:
        final_dur = expected_total_dur
    size_bytes = out_video.stat().st_size if out_video.exists() else 0

    # 更新分镜 JSON 的 video_path 并落盘
    storyboard.video_path = str(out_video)
    save_storyboard(novel_dir, storyboard)
    _report(1.0, "有声漫剧成片合成完成")

    return {
        "video_path": str(out_video),
        "srt_path": str(out_srt),
        "shot_count": total_shots,
        "duration_sec": round(final_dur, 2),
        "size_bytes": size_bytes,
        "used_multi_role_audio": bool(use_multi_role_audio),
        "ai_video_shots": ai_video_shots,
        "ai_video_cached_hits": ai_video_cached_hits,
        "ai_video_generated": ai_video_generated,
        "ai_video_budget_skipped": ai_video_budget_skipped,
        "estimated_ai_video_cost_usd": round(estimated_ai_video_cost_usd, 4),
        "video_backend": effective_backend_name if use_ai_video else normalized_video_backend,
        "static_shots": static_shots,
        "transition": effective_transition,
        "bgm_ducking": bool(bgm_ducking),
    }


__all__ = [
    "SUPPORTED_TRANSITIONS",
    "_render_placeholder_card",
    "compute_crossfade_timeline",
    "compute_shot_i2v_cache_key",
    "render_storyboard_to_video",
    "shot_i2v_clip_path",
    "storyboard_subtitle_path",
    "storyboard_video_path",
]
