"""角色定妆立绘生成与资产圣经自动绑定服务（v4.1 视觉一致性突破）。

核心职责：
1. 基于统一 IP 资产圣经（``asset_bible.json``）的画风与角色外貌设定，构建高质量正面半身定妆立绘 Prompt；
2. 优先调用已配置的云端生图后端（SiliconFlow / DashScope / Together），并配合 ``d1-2B`` 免费原生多模态
   视觉质检自动修正重试；
3. 当无可用生图 API Key 且 ``allow_offline_card=True`` 时，零成本渲染一张 ``768x1024`` 暗色电影感角色定妆
   参考卡（Pillow），确保离线与无 Key 体验依然完整可用；
4. 原子写入 ``{novel_dir}/assets/portrait_{slug}_{hash}.png``，并自动写回 ``asset_bible.json`` 中对应角色
   的 ``reference_image`` 与 ``locked=True``，供后续漫剧分镜真参考图 I2I 直接消费。
"""

from __future__ import annotations

import functools
import hashlib
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

from src.novel.services.asset_bible import (
    CharacterAssetEntry,
    load_or_init_asset_bible,
    resolve_safe_novel_asset_path,
    save_asset_bible,
    to_novel_rel_path,
)
from src.utils.api_keys import get_api_key
from src.utils.usage_tracker import usage_context
from src.video.d1_vision_qc import evaluate_frame_with_d1, load_default_decision_gate

log = logging.getLogger("novel.character_portrait")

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

_CLOUD_BACKEND_ENV_KEYS: tuple[tuple[str, str], ...] = (
    ("siliconflow", "SILICONFLOW_API_KEY"),
    ("dashscope", "DASHSCOPE_API_KEY"),
    ("together", "TOGETHER_API_KEY"),
)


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


def _wrap_text_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 8,
) -> list[str]:
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return []

    lines: list[str] = []
    buf = ""
    for ch in cleaned:
        candidate = buf + ch
        bbox = draw.textbbox((0, 0), candidate, font=font)
        w = bbox[2] - bbox[0]
        if w <= max_width or not buf:
            buf = candidate
        else:
            lines.append(buf)
            buf = ch
            if len(lines) >= max_lines:
                break
    if buf and len(lines) < max_lines:
        lines.append(buf)
    elif buf and lines:
        last = lines[-1]
        lines[-1] = (last[:-1] + "…") if len(last) > 1 else "…"
    return lines


def _atomic_save_png_from_image(
    img: Image.Image,
    target_path: Path,
    *,
    pnginfo: PngImagePlugin.PngInfo | None = None,
) -> Path:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target_path.parent,
            prefix=f".{target_path.stem}_",
            suffix=".png",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
        save_kwargs: dict[str, Any] = {"format": "PNG"}
        if pnginfo is not None:
            save_kwargs["pnginfo"] = pnginfo
        img.convert("RGB").save(tmp_path, **save_kwargs)
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return target_path


def _atomic_copy_as_png(src_path: Path, target_path: Path) -> Path:
    with Image.open(src_path) as raw_img:
        if getattr(raw_img, "is_animated", False):
            raw_img.seek(0)
        pnginfo: PngImagePlugin.PngInfo | None = None
        card_type = raw_img.info.get("ai_novel_card_type")
        if isinstance(card_type, str) and card_type:
            pnginfo = PngImagePlugin.PngInfo()
            pnginfo.add_text("ai_novel_card_type", card_type)
        return _atomic_save_png_from_image(raw_img, target_path, pnginfo=pnginfo)


def _render_offline_portrait_card(
    char: CharacterAssetEntry,
    visual_style: str,
    output_png: Path,
    resolution: tuple[int, int] = (768, 1024),
) -> Path:
    """渲染高质感 768x1024 暗色电影感角色定妆参考卡（无 API Key 时的零成本兜底）。"""
    width = max(320, int(resolution[0]))
    height = max(420, int(resolution[1]))

    # 1. 深邃夜空蓝黑纵向渐变
    h_seed = int(hashlib.sha256(char.name.encode("utf-8")).hexdigest()[:4], 16)
    accent_shift = h_seed % 3
    if accent_shift == 0:
        top_rgb, mid_rgb, bot_rgb = (12, 18, 36), (22, 34, 66), (8, 11, 20)
        glow_rgb = (78, 120, 200)
    elif accent_shift == 1:
        top_rgb, mid_rgb, bot_rgb = (22, 15, 36), (40, 26, 66), (10, 9, 20)
        glow_rgb = (132, 92, 196)
    else:
        top_rgb, mid_rgb, bot_rgb = (12, 24, 34), (20, 44, 58), (8, 12, 18)
        glow_rgb = (68, 150, 168)

    grad_strip = Image.new("RGB", (1, height))
    px = grad_strip.load()
    mid_y = int(height * 0.38)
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
        px[0, y] = (r, g, b)

    img = grad_strip.resize((width, height), Image.Resampling.BILINEAR)
    draw = ImageDraw.Draw(img, "RGBA")

    gold = (218, 180, 96, 235)
    gold_soft = (218, 180, 96, 90)
    ivory = (246, 242, 232, 255)
    muted = (182, 194, 218, 225)

    # 2. 柔和棚拍轮廓光晕
    cx, cy = width // 2, int(height * 0.34)
    for step in range(6, 0, -1):
        rad = int(width * 0.068 * step)
        alpha = int(12 * (7 - step))
        draw.ellipse(
            (cx - rad, cy - rad, cx + rad, cy + rad),
            fill=(glow_rgb[0], glow_rgb[1], glow_rgb[2], alpha),
        )

    # 双层金色影院画框
    m_outer = max(20, int(width * 0.036))
    m_inner = m_outer + 8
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

    scale = width / 768.0
    font_badge = _load_cjk_font(max(14, int(20 * scale)))
    font_name = _load_cjk_font(max(24, int(52 * scale)))
    font_role = _load_cjk_font(max(16, int(24 * scale)))
    font_body = _load_cjk_font(max(15, int(24 * scale)))
    font_meta = _load_cjk_font(max(13, int(18 * scale)))

    # 3. 顶部徽章
    badge_text = "CHARACTER PORTRAIT  ·  定妆参考卡"
    bx = m_inner + int(24 * scale)
    by = m_inner + int(24 * scale)
    tb = draw.textbbox((0, 0), badge_text, font=font_badge)
    pill_w = (tb[2] - tb[0]) + int(32 * scale)
    pill_h = (tb[3] - tb[1]) + int(18 * scale)
    draw.rounded_rectangle(
        (bx, by, bx + pill_w, by + pill_h),
        radius=max(6, int(12 * scale)),
        fill=(14, 20, 38, 220),
        outline=gold,
        width=1,
    )
    draw.text((bx + int(16 * scale), by + int(7 * scale)), badge_text, font=font_badge, fill=gold)

    # 4. 居中肖像剪影徽章圆框
    emblem_r = int(width * 0.19)
    draw.ellipse(
        (cx - emblem_r, cy - emblem_r, cx + emblem_r, cy + emblem_r),
        fill=(16, 22, 42, 200),
        outline=gold,
        width=2,
    )
    inner_r = emblem_r - 10
    draw.ellipse(
        (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
        outline=gold_soft,
        width=1,
    )
    # 简约半身剪影
    head_r = int(emblem_r * 0.28)
    head_cy = cy - int(emblem_r * 0.18)
    draw.ellipse(
        (cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r),
        fill=(218, 180, 96, 170),
    )
    sh_w = int(emblem_r * 0.62)
    sh_top = head_cy + head_r + int(10 * scale)
    sh_bot = cy + int(emblem_r * 0.78)
    draw.pieslice(
        (cx - sh_w, sh_top, cx + sh_w, sh_bot + int(emblem_r * 0.45)),
        start=180,
        end=360,
        fill=(218, 180, 96, 145),
    )

    # 5. 角色姓名与身份标签
    name_y = cy + emblem_r + int(34 * scale)
    nb = draw.textbbox((0, 0), char.name, font=font_name)
    name_w = nb[2] - nb[0]
    draw.text(((width - name_w) // 2, name_y), char.name, font=font_name, fill=ivory)

    role_str = (char.role or "核心角色").strip()
    role_line = f"{role_str}  ·  {visual_style}"
    rb = draw.textbbox((0, 0), role_line, font=font_role)
    role_w = rb[2] - rb[0]
    role_y = name_y + (nb[3] - nb[1]) + int(18 * scale)
    if role_w > width - 2 * (m_inner + 24):
        role_line = role_str
        rb = draw.textbbox((0, 0), role_line, font=font_role)
        role_w = rb[2] - rb[0]
    draw.text(((width - role_w) // 2, role_y), role_line, font=font_role, fill=gold)

    # 6. 下半区外貌定妆面板
    panel_x1 = m_inner + int(28 * scale)
    panel_x2 = width - m_inner - int(28 * scale)
    panel_y1 = role_y + (rb[3] - rb[1]) + int(30 * scale)
    panel_y2 = height - m_inner - int(66 * scale)
    draw.rounded_rectangle(
        (panel_x1, panel_y1, panel_x2, panel_y2),
        radius=max(8, int(14 * scale)),
        fill=(10, 14, 28, 210),
        outline=gold_soft,
        width=1,
    )

    desc = (char.appearance_prompt or "东方古风写实人物造型").strip()
    lines = _wrap_text_lines(
        draw,
        f"外貌定妆：{desc}",
        font_body,
        max_width=(panel_x2 - panel_x1) - int(44 * scale),
        max_lines=6,
    )
    text_y = panel_y1 + int(24 * scale)
    line_step = int(36 * scale)
    for ln in lines:
        if text_y + line_step > panel_y2 - int(12 * scale):
            break
        draw.text((panel_x1 + int(22 * scale), text_y), ln, font=font_body, fill=muted)
        text_y += line_step

    # 7. 底部状态注脚
    footer = "ASSET BIBLE LOCKED  ·  OFFLINE PORTRAIT CARD"
    fb = draw.textbbox((0, 0), footer, font=font_meta)
    fw = fb[2] - fb[0]
    draw.text(
        ((width - fw) // 2, height - m_inner - int(42 * scale)),
        footer,
        font=font_meta,
        fill=gold_soft,
    )

    pnginfo = PngImagePlugin.PngInfo()
    pnginfo.add_text("ai_novel_card_type", "offline_portrait")
    return _atomic_save_png_from_image(img, output_png, pnginfo=pnginfo)


def _create_available_image_generator() -> Any | None:
    """自动探测已配置且拥有有效 API Key 的云端生图后端；无可用后端时返回 None。"""
    from src.imagegen.image_generator import create_image_generator

    img_cfg: dict[str, Any] = {}
    try:
        from src.config_manager import load_config

        cfg = load_config()
        if isinstance(cfg, dict) and isinstance(cfg.get("imagegen"), dict):
            img_cfg = dict(cfg["imagegen"])
    except Exception as exc:
        log.debug("读取 imagegen 配置跳过，将回退环境变量探测: %s", exc)

    configured_backend = str(img_cfg.get("backend") or "").strip().lower()
    env_by_backend = dict(_CLOUD_BACKEND_ENV_KEYS)

    # 优先尝试配置里显式指定的云端后端（若带有 api_key 或对应 env/thread key）
    ordered_backends: list[str] = []
    if configured_backend in env_by_backend:
        ordered_backends.append(configured_backend)
    for backend_name, _ in _CLOUD_BACKEND_ENV_KEYS:
        if backend_name not in ordered_backends:
            ordered_backends.append(backend_name)

    for backend_name in ordered_backends:
        env_key = env_by_backend[backend_name]
        inline_key = (
            str(img_cfg.get("api_key") or "").strip()
            if backend_name == configured_backend
            else ""
        )
        resolved_key = inline_key or (get_api_key(env_key) or "").strip()
        if not resolved_key:
            continue

        cand_cfg: dict[str, Any] = {"backend": backend_name, "api_key": resolved_key}
        if backend_name == configured_backend:
            for k in ("model", "i2i_model", "width", "height", "image_size", "size", "steps"):
                if k in img_cfg and img_cfg[k] is not None:
                    cand_cfg[k] = img_cfg[k]
        if backend_name == "siliconflow":
            cand_cfg.setdefault("width", 768)
            cand_cfg.setdefault("height", 1024)
        elif backend_name == "together":
            cand_cfg.setdefault("width", 768)
            cand_cfg.setdefault("height", 1024)

        try:
            return create_image_generator(cand_cfg)
        except Exception as exc:
            log.warning("初始化生图后端 %s 失败，尝试下一个候选: %s", backend_name, exc)

    return None


def _invoke_generate_image_fn(
    fn: Callable[[str, Path], Any],
    prompt: str,
    candidate_path: Path,
) -> Path:
    candidate_path.parent.mkdir(parents=True, exist_ok=True)
    result = fn(prompt, candidate_path)
    if isinstance(result, Image.Image):
        return _atomic_save_png_from_image(result, candidate_path)
    if isinstance(result, (str, Path)):
        res_path = Path(result)
        if res_path.is_file():
            return res_path
    if candidate_path.is_file():
        return candidate_path
    raise RuntimeError("generate_image_fn 未生成有效图片文件")


def _build_portrait_rel_path(character_name: str, novel_path: Path) -> tuple[str, Path]:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", character_name).strip("_").lower()
    if not slug:
        slug = "char"
    short_hash = hashlib.sha256(character_name.encode("utf-8")).hexdigest()[:8]
    raw_rel = f"assets/portrait_{slug[:24]}_{short_hash}.png"
    resolved = resolve_safe_novel_asset_path(raw_rel, novel_path, must_exist=False)
    if resolved is None:
        raise ValueError(f"无法构建合法的角色立绘路径: {raw_rel!r}")
    return to_novel_rel_path(resolved, novel_path), resolved


def generate_character_portrait(
    novel_dir: Path,
    character_name: str,
    *,
    style: str | None = None,
    appearance_prompt: str | None = None,
    max_qc_retries: int = 2,
    use_decision_gate: bool = True,
    allow_offline_card: bool = True,
    generate_image_fn: Callable[[str, Path], Path] | None = None,
    decision_gate: Any | None = None,
) -> dict[str, Any]:
    """为指定角色生成定妆立绘，支持 d1-2B 视觉质检重试与无 Key 离线参考卡兜底。"""
    novel_path = Path(novel_dir)
    bible = load_or_init_asset_bible(novel_path, persist_if_new=False)

    char = next((c for c in bible.characters if c.name == character_name), None)
    if char is None:
        raise KeyError(f"角色未在资产圣经中找到: {character_name}")

    if appearance_prompt is not None and appearance_prompt.strip():
        char.appearance_prompt = appearance_prompt.strip()

    effective_style = (style or bible.visual_style or "国风动漫电影级光影").strip()
    base_prompt = (
        f"{effective_style}，角色定妆立绘，半身正面特写，五官端正面部清晰，"
        f"服饰材质细节精致，柔和棚拍轮廓光，无文字无水印。"
        f"角色：{char.name}（{char.role or '核心角色'}），"
        f"外貌特征：{char.appearance_prompt or '东方古风写实人物造型'}"
    )

    rel_path, target_abs = _build_portrait_rel_path(char.name, novel_path)
    retries_limit = max(0, int(max_qc_retries))

    gate = (
        decision_gate
        if decision_gate is not None
        else (load_default_decision_gate() if use_decision_gate else None)
    )

    image_gen = None
    if generate_image_fn is None:
        image_gen = _create_available_image_generator()

    best_img_path: Path | None = None
    best_qc_score: float | None = None
    best_qc_passed: bool | None = None
    best_qc_feedback: str = ""
    final_prompt = base_prompt
    attempts_run = 0
    generation_mode = "imagegen"

    with usage_context(project_id=bible.novel_id, stage="character_portrait"):
        with tempfile.TemporaryDirectory(prefix="char_portrait_") as tmp:
            tmp_dir = Path(tmp)

            if generate_image_fn is None and image_gen is None:
                if not allow_offline_card:
                    raise RuntimeError(
                        "未检测到可用的云端生图后端（请配置 SILICONFLOW_API_KEY / DASHSCOPE_API_KEY / TOGETHER_API_KEY）"
                    )
                card_tmp = tmp_dir / "offline_portrait_card.png"
                _render_offline_portrait_card(char, effective_style, card_tmp)
                best_img_path = card_tmp
                generation_mode = "offline_card"
                attempts_run = 1
                best_qc_feedback = "离线定妆参考卡（未配置云端生图 API Key）"
            else:
                current_prompt = base_prompt
                for attempt in range(1 + retries_limit):
                    attempts_run += 1
                    cand_path = tmp_dir / f"portrait_try_{attempt}.png"

                    try:
                        if generate_image_fn is not None:
                            produced_path = _invoke_generate_image_fn(
                                generate_image_fn,
                                current_prompt,
                                cand_path,
                            )
                        else:
                            pil_img = image_gen.generate(current_prompt)
                            if not isinstance(pil_img, Image.Image):
                                raise RuntimeError(
                                    f"生图后端未返回 PIL.Image（得到 {type(pil_img).__name__}）"
                                )
                            produced_path = _atomic_save_png_from_image(pil_img, cand_path)
                    except Exception as exc:
                        log.warning(
                            "角色 %s 第 %d 次立绘生图失败: %s",
                            char.name,
                            attempt + 1,
                            exc,
                        )
                        if best_img_path is None:
                            if allow_offline_card and generate_image_fn is None:
                                card_tmp = tmp_dir / "offline_portrait_card.png"
                                _render_offline_portrait_card(char, effective_style, card_tmp)
                                best_img_path = card_tmp
                                generation_mode = "offline_card"
                                best_qc_feedback = f"生图降级离线定妆参考卡（原因：{exc}）"
                                break
                            raise RuntimeError(f"角色立绘生成失败: {exc}") from exc
                        break

                    if gate is not None:
                        try:
                            qc = evaluate_frame_with_d1(
                                produced_path,
                                current_prompt,
                                decision_gate=gate,
                            )
                            score = float(qc["score"])
                            passed = bool(qc["passed"])
                            feedback = str(qc.get("feedback") or "")

                            is_better = (
                                best_img_path is None
                                or (passed and best_qc_passed is not True)
                                or (
                                    (passed == bool(best_qc_passed))
                                    and (best_qc_score is None or score > best_qc_score)
                                )
                            )
                            if is_better:
                                best_img_path = produced_path
                                best_qc_score = score
                                best_qc_passed = passed
                                best_qc_feedback = feedback
                                final_prompt = current_prompt

                            if passed:
                                break

                            if attempt < retries_limit:
                                guidance = (
                                    feedback.strip()
                                    or "请保持角色正面清晰、五官端正、服饰材质统一且无文字水印"
                                )
                                current_prompt = f"{base_prompt}，修正要求：{guidance}"
                        except Exception as exc:
                            log.warning(
                                "角色 %s d1 视觉质检异常（保留已生成图片）: %s",
                                char.name,
                                exc,
                            )
                            if best_img_path is None:
                                best_img_path = produced_path
                                final_prompt = current_prompt
                                best_qc_feedback = f"d1 质检跳过：{exc}"
                            break
                    else:
                        best_img_path = produced_path
                        final_prompt = current_prompt
                        break

            if best_img_path is None:
                raise RuntimeError(f"未能为角色 {char.name} 生成有效立绘图片")

            _atomic_copy_as_png(best_img_path, target_abs)

    char.reference_image = rel_path
    char.locked = True
    save_asset_bible(novel_path, bible)

    return {
        "status": "ok",
        "character_name": char.name,
        "rel_path": rel_path,
        "url": f"/api/novels/{bible.novel_id}/asset-bible/media?path={quote(rel_path, safe='/')}",
        "generation_mode": generation_mode,
        "attempts": attempts_run,
        "qc_score": best_qc_score,
        "qc_passed": best_qc_passed,
        "qc_feedback": best_qc_feedback,
        "prompt_used": final_prompt,
    }


__all__ = ["generate_character_portrait"]
