"""PPT 反 AI 空话精修与 LiquidAI/d1-2B 原生视觉排版质检模块。

职责分工：
1. ``detect_ppt_ai_jargon_and_overflow`` — 0.1ms 确定性文本密度、超长标题、要点数量与中文 AI 空话套话检测；
2. ``evaluate_slide_visual_with_d1`` — 调用 ``LiquidAI/d1-2B`` 单次前向并发视觉评估（文字防溢出 / 留白均衡 / 视觉层级 / 质感打分）；
3. ``run_ppt_layout_qc`` — 融合确定性规则与可选 ``d1-2B`` 视觉评估，输出供 API 与前端渲染的统一结构化质检报告。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Sequence

log = logging.getLogger("ppt.d1_layout_qc")

# ---------------------------------------------------------------------------
# Constants & Lexicon
# ---------------------------------------------------------------------------

PPT_AI_JARGON_LEXICON: tuple[str, ...] = (
    "全面赋能",
    "深度赋能",
    "精准赋能",
    "全链路赋能",
    "打造闭环",
    "形成闭环",
    "生态闭环",
    "商业闭环",
    "核心抓手",
    "重要抓手",
    "关键抓手",
    "协同增效",
    "生态矩阵",
    "价值跃升",
    "持续迭代",
    "全方位立体化",
    "多维度立体",
    "全维度赋能",
    "多维联动",
    "生态共赢",
    "高质量跃升",
    "顶层设计",
    "降本增效",
    "全场景覆盖",
    "战略纵深",
    "势能释放",
)

DESIGN_QUALITY_CRITERIA: list[str] = [
    "排版混乱",
    "基础可用",
    "专业美观",
    "发布会级精品",
]

MAX_TITLE_CHARS = 24
MAX_SLIDE_BODY_CHARS = 180
MAX_BULLET_COUNT = 6
MIN_JARGON_HITS_PER_SLIDE = 2

_WHITESPACE_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _strip_ws_len(text: str) -> int:
    if not text:
        return 0
    return len(_WHITESPACE_RE.sub("", text))


def _normalize_slide_dict(raw: Any, default_number: int) -> dict[str, Any]:
    """Normalize a dict or SlideSpec-like object into a flat slide dict."""
    if isinstance(raw, dict):
        content = raw.get("content") if isinstance(raw.get("content"), dict) else {}
        slide_number = int(
            raw.get("slide_number")
            or raw.get("page_number")
            or default_number
        )
        title = str(raw.get("title") or content.get("title") or "").strip()
        subtitle = str(raw.get("subtitle") or content.get("subtitle") or "").strip()
        raw_bullets = (
            raw.get("bullets")
            if raw.get("bullets") is not None
            else (
                raw.get("bullet_points")
                if raw.get("bullet_points") is not None
                else (
                    raw.get("key_points")
                    if raw.get("key_points") is not None
                    else content.get("bullet_points") or []
                )
            )
        )
        bullets = [str(b).strip() for b in (raw_bullets or []) if str(b).strip()]

        body_parts: list[str] = []
        for key in ("body_text", "body", "quote", "data_description"):
            val = raw.get(key) or content.get(key)
            if val and str(val).strip():
                body_parts.append(str(val).strip())

        # Include structured columns/steps text if bullets are empty
        if not bullets:
            for col in raw.get("columns") or content.get("columns") or []:
                if isinstance(col, dict):
                    piece = "：".join(
                        p for p in (str(col.get("subtitle") or "").strip(), str(col.get("description") or "").strip()) if p
                    )
                    if piece:
                        bullets.append(piece)
            for step in raw.get("steps") or content.get("steps") or []:
                if isinstance(step, dict):
                    piece = "：".join(
                        p for p in (str(step.get("label") or "").strip(), str(step.get("description") or "").strip()) if p
                    )
                    if piece:
                        bullets.append(piece)

        return {
            "slide_number": slide_number,
            "title": title,
            "subtitle": subtitle,
            "bullets": bullets,
            "body_text": "\n".join(body_parts),
            "layout": str(raw.get("layout") or ""),
        }

    # Duck-typed SlideSpec
    content_obj = getattr(raw, "content", None)
    if content_obj is not None:
        slide_number = int(getattr(raw, "page_number", default_number))
        title = str(getattr(content_obj, "title", "") or "").strip()
        subtitle = str(getattr(content_obj, "subtitle", "") or "").strip()
        bullets = [str(b).strip() for b in (getattr(content_obj, "bullet_points", None) or []) if str(b).strip()]
        body_text = str(
            getattr(content_obj, "body_text", None)
            or getattr(content_obj, "quote", None)
            or ""
        ).strip()
        design_obj = getattr(raw, "design", None)
        layout_val = getattr(design_obj, "layout", "")
        layout = layout_val.value if hasattr(layout_val, "value") else str(layout_val or "")
        return {
            "slide_number": slide_number,
            "title": title,
            "subtitle": subtitle,
            "bullets": bullets,
            "body_text": body_text,
            "layout": layout,
        }

    return {
        "slide_number": default_number,
        "title": str(raw or "").strip(),
        "subtitle": "",
        "bullets": [],
        "body_text": "",
        "layout": "",
    }


def _parse_score_norm(ans: dict[str, Any], num_levels: int = 4) -> tuple[float, str]:
    """Parse a d1-2B ``score`` answer (0-based or 1-based, probs or scalar) into [0.0, 1.0]."""
    max_idx = max(1, num_levels - 1)
    raw_probs = ans.get("probabilities") or {}
    legend_raw = ans.get("legend") or {}

    if isinstance(raw_probs, dict) and raw_probs:
        is_zero_based = ("0" in legend_raw) or ("0" in raw_probs)
        weights: list[tuple[int, float]] = []
        for idx in range(num_levels):
            raw_k = str(idx if is_zero_based else idx + 1)
            if raw_k in raw_probs:
                weights.append((idx, max(0.0, float(raw_probs[raw_k]))))
        total_p = sum(p for _, p in weights)
        if total_p > 0:
            expected_idx = sum(idx * (p / total_p) for idx, p in weights)
            norm = _clamp(expected_idx / max_idx, 0.0, 1.0)
            nearest = max(0, min(max_idx, int(round(expected_idx))))
            label = DESIGN_QUALITY_CRITERIA[nearest] if nearest < len(DESIGN_QUALITY_CRITERIA) else str(nearest)
            return norm, label

    if "score" in ans and ans["score"] is not None:
        raw_s = float(ans["score"])
        is_zero_based = "0" in legend_raw
        is_one_based = (not is_zero_based) and (
            str(num_levels) in legend_raw or raw_s > max_idx
        )
        idx_val = (raw_s - 1.0) if is_one_based else raw_s
        norm = _clamp(idx_val / max_idx, 0.0, 1.0)
        nearest = max(0, min(max_idx, int(round(idx_val))))
        label = DESIGN_QUALITY_CRITERIA[nearest] if nearest < len(DESIGN_QUALITY_CRITERIA) else str(nearest)
        return norm, label

    return 0.5, DESIGN_QUALITY_CRITERIA[1]


# ---------------------------------------------------------------------------
# 1. Deterministic 0.1ms Text Density & Anti-AI-Jargon QC
# ---------------------------------------------------------------------------


def detect_ppt_ai_jargon_and_overflow(
    slides: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """0.1ms 确定性检测 PPT 文本溢出、标题过长、要点过多与中文 AI 空话堆砌。

    Args:
        slides: 幻灯片结构化列表（dict 或 SlideSpec）。

    Returns:
        包含 ``score`` (0-10)、``passed``、``total_slides``、``flagged_slides``、
        ``issues``、``summary`` 的结构化质检字典。
    """
    normalized = [
        _normalize_slide_dict(s, default_number=idx)
        for idx, s in enumerate(slides, start=1)
    ]
    total_slides = len(normalized)
    if total_slides == 0:
        return {
            "score": 10.0,
            "passed": True,
            "total_slides": 0,
            "flagged_slides": [],
            "issues": [],
            "summary": "暂无幻灯片内容需要检测。",
        }

    issues: list[dict[str, Any]] = []
    flagged_slides: list[dict[str, Any]] = []
    slide_scores: list[float] = []
    high_issue_count = 0

    for slide in normalized:
        slide_no = slide["slide_number"]
        title = slide["title"]
        subtitle = slide["subtitle"]
        bullets: list[str] = slide["bullets"]
        body_text = slide["body_text"]

        title_len = _strip_ws_len(title)
        body_and_bullets_chars = _strip_ws_len(body_text) + sum(
            _strip_ws_len(b) for b in bullets
        )
        bullet_count = len(bullets)

        full_text = "\n".join([title, subtitle, body_text, *bullets])
        jargon_hits = [term for term in PPT_AI_JARGON_LEXICON if term in full_text]

        slide_issues: list[dict[str, Any]] = []
        deduction = 0.0

        # Rule 1: 标题过长 (>24字)
        if title_len > MAX_TITLE_CHARS:
            sev = "high" if title_len > 32 else "medium"
            deduction += 3.0 if sev == "high" else 2.0
            if sev == "high":
                high_issue_count += 1
            slide_issues.append(
                {
                    "slide_number": slide_no,
                    "type": "title_too_long",
                    "severity": sev,
                    "message": f"第 {slide_no} 页标题过长（{title_len} 字，建议 ≤ {MAX_TITLE_CHARS} 字）",
                    "details": {"title_length": title_len, "limit": MAX_TITLE_CHARS},
                }
            )

        # Rule 2: 单页正文+要点总字数超标 (>180字)
        if body_and_bullets_chars > MAX_SLIDE_BODY_CHARS:
            deduction += 3.5
            high_issue_count += 1
            slide_issues.append(
                {
                    "slide_number": slide_no,
                    "type": "text_overflow",
                    "severity": "high",
                    "message": (
                        f"第 {slide_no} 页文字密度超标（正文与要点共 {body_and_bullets_chars} 字，"
                        f"超过 {MAX_SLIDE_BODY_CHARS} 字安全线，存在撑爆页面风险）"
                    ),
                    "details": {
                        "char_count": body_and_bullets_chars,
                        "limit": MAX_SLIDE_BODY_CHARS,
                    },
                }
            )

        # Rule 3: 要点条数过多 (>6条)
        if bullet_count > MAX_BULLET_COUNT:
            deduction += 2.5
            slide_issues.append(
                {
                    "slide_number": slide_no,
                    "type": "too_many_bullets",
                    "severity": "medium",
                    "message": f"第 {slide_no} 页要点条数过多（{bullet_count} 条，建议 ≤ {MAX_BULLET_COUNT} 条）",
                    "details": {
                        "bullet_count": bullet_count,
                        "limit": MAX_BULLET_COUNT,
                    },
                }
            )

        # Rule 4: 单页命中 >=2 个 AI 空话词
        if len(jargon_hits) >= MIN_JARGON_HITS_PER_SLIDE:
            sev = "high" if len(jargon_hits) >= 4 else "medium"
            if sev == "high":
                high_issue_count += 1
            extra = min(2.0, 0.5 * (len(jargon_hits) - MIN_JARGON_HITS_PER_SLIDE))
            deduction += 2.5 + extra
            slide_issues.append(
                {
                    "slide_number": slide_no,
                    "type": "ai_jargon_overuse",
                    "severity": sev,
                    "message": (
                        f"第 {slide_no} 页命中 {len(jargon_hits)} 个 AI 空话套话"
                        f"（{'、'.join(jargon_hits[:5])}），请替换为具体事实或量化指标"
                    ),
                    "details": {
                        "jargon_hits": jargon_hits,
                        "hit_count": len(jargon_hits),
                    },
                }
            )

        slide_score = round(max(0.0, 10.0 - deduction), 2)
        slide_scores.append(slide_score)

        if slide_issues:
            issues.extend(slide_issues)
            flagged_slides.append(
                {
                    "slide_number": slide_no,
                    "title": title,
                    "score": slide_score,
                    "title_length": title_len,
                    "char_count": body_and_bullets_chars,
                    "bullet_count": bullet_count,
                    "jargon_hits": jargon_hits,
                    "issues": slide_issues,
                }
            )

    overall_score = round(sum(slide_scores) / total_slides, 2)
    flagged_ratio = len(flagged_slides) / total_slides
    passed = (
        overall_score >= 7.0
        and high_issue_count == 0
        and (len(flagged_slides) == 0 or flagged_ratio <= 0.25)
    )

    if not issues:
        summary = f"全部 {total_slides} 页均通过文本密度与反 AI 空话检测（得分 {overall_score:.1f}/10）。"
    else:
        summary = (
            f"共检测 {total_slides} 页，发现 {len(issues)} 处问题"
            f"（涉及 {len(flagged_slides)} 页，其中高危 {high_issue_count} 处），"
            f"文本排版得分 {overall_score:.1f}/10。"
        )

    return {
        "score": overall_score,
        "passed": passed,
        "total_slides": total_slides,
        "flagged_slides": flagged_slides,
        "issues": issues,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# 2. Native LiquidAI/d1-2B Visual Layout QC
# ---------------------------------------------------------------------------


def evaluate_slide_visual_with_d1(
    image_path: str | Path,
    slide_title: str = "",
    *,
    decision_gate: Any | None = None,
    pass_threshold: float = 6.8,
) -> dict[str, Any]:
    """使用 LiquidAI/d1-2B 单次前向并发评估单页 PPT 渲染图的视觉排版质量。

    4 项并发评估维度：
    - ``no_text_overflow`` (noul, 权重 3.5)
    - ``balanced_whitespace`` (noul, 权重 2.5)
    - ``clear_hierarchy`` (noul, 权重 2.0)
    - ``design_quality`` (score 4档, 权重 2.0)
    """
    path = Path(image_path)
    if not path.is_file():
        raise FileNotFoundError(f"Slide image not found: {path}")

    if decision_gate is None:
        return {
            "score": 0.0,
            "passed": False,
            "feedback": "未注入 d1-2B 视觉决策引擎实例，无法执行页面截图视觉排版评估。",
            "suggestions": ["请启用并注入 LiquidAI/d1-2B decision_gate 后重试视觉质检。"],
            "backend": "d1_vision_unavailable",
            "latency_ms": 0.0,
            "details": {
                "slide_title": slide_title,
                "image_path": str(path),
                "pass_threshold": pass_threshold,
            },
        }

    from PIL import Image

    with Image.open(path) as raw_img:
        img = raw_img.convert("RGB")
    img.thumbnail((1280, 1280))

    title_hint = f"「{slide_title}」" if slide_title else "（未命名页面）"
    state_text = (
        f"这是一张演示文稿幻灯片渲染截图，页面标题为{title_hint}。"
        "请从商业路演与专业演示文稿视觉排版标准出发，严格检查文字边界、留白节奏、视觉层级与整体设计质感。"
    )
    questions: dict[str, dict[str, Any]] = {
        "no_text_overflow": {
            "type": "noul",
            "instructions": "页面所有文字与图表是否完整留在画布安全区内，没有溢出边框、截断或彼此重叠遮挡？",
        },
        "balanced_whitespace": {
            "type": "noul",
            "instructions": "页面留白和信息密度是否舒展均衡，而非密密麻麻像大段 Word 文档？",
        },
        "clear_hierarchy": {
            "type": "noul",
            "instructions": "标题、副标题、要点层级和对齐是否清晰易扫读？",
        },
        "design_quality": {
            "type": "score",
            "instructions": "整体演示文稿视觉质感评分",
            "criteria": list(DESIGN_QUALITY_CRITERIA),
        },
    }

    try:
        raw_result = decision_gate.evaluate(state_text, questions, media=[img])
    finally:
        img.close()
    if isinstance(raw_result, tuple) and len(raw_result) == 2:
        answers, latency_ms = raw_result
    elif isinstance(raw_result, dict):
        answers, latency_ms = raw_result, 0.0
    else:
        answers, latency_ms = {}, 0.0

    answers = answers if isinstance(answers, dict) else {}

    p_no_overflow = _clamp(
        float((answers.get("no_text_overflow") or {}).get("noul", 0.5)), 0.0, 1.0
    )
    p_whitespace = _clamp(
        float((answers.get("balanced_whitespace") or {}).get("noul", 0.5)), 0.0, 1.0
    )
    p_hierarchy = _clamp(
        float((answers.get("clear_hierarchy") or {}).get("noul", 0.5)), 0.0, 1.0
    )
    design_norm, design_level = _parse_score_norm(
        answers.get("design_quality") or {},
        num_levels=len(DESIGN_QUALITY_CRITERIA),
    )

    score = (
        p_no_overflow * 3.5
        + p_whitespace * 2.5
        + p_hierarchy * 2.0
        + design_norm * 2.0
    )
    score = round(_clamp(score, 0.0, 10.0), 2)
    passed = score >= pass_threshold

    suggestions: list[str] = []
    if p_no_overflow < 0.65:
        suggestions.append("检测到文字或元素接近/超出安全区，建议精简文案字数、调小正文号或扩大页边距。")
    if p_whitespace < 0.65:
        suggestions.append("页面信息过于拥挤，建议拆分为两页或压缩要点数量以保留 ≥35% 视觉留白。")
    if p_hierarchy < 0.65:
        suggestions.append("标题、副标题与正文层级对比偏弱，建议增强字号字重梯度并统一左对齐基线。")
    if design_norm < 0.55:
        suggestions.append("整体视觉质感偏基础，建议统一主题色板、加入卡片分组或强调色分割线。")

    if passed and not suggestions:
        feedback = (
            f"页面{title_hint}视觉排版通过（{score:.2f}/10，质感评级：{design_level}），"
            "安全区边界干净，留白与层级清晰。"
        )
    elif passed:
        feedback = (
            f"页面{title_hint}视觉排版基本通过（{score:.2f}/10，质感评级：{design_level}），"
            f"仍有 {len(suggestions)} 项细节可继续打磨。"
        )
    else:
        feedback = (
            f"页面{title_hint}视觉排版未达标（{score:.2f}/10 < {pass_threshold:.1f}，"
            f"质感评级：{design_level}），存在溢出、拥挤或层级不清风险。"
        )

    return {
        "score": score,
        "passed": passed,
        "feedback": feedback,
        "suggestions": suggestions,
        "backend": "d1_vision",
        "latency_ms": round(float(latency_ms), 2),
        "details": {
            "slide_title": slide_title,
            "image_path": str(path),
            "no_text_overflow": round(p_no_overflow, 4),
            "balanced_whitespace": round(p_whitespace, 4),
            "clear_hierarchy": round(p_hierarchy, 4),
            "design_quality_norm": round(design_norm, 4),
            "design_quality_level": design_level,
            "pass_threshold": pass_threshold,
        },
    }


# ---------------------------------------------------------------------------
# 3. Unified PPT Layout QC Pipeline
# ---------------------------------------------------------------------------


def run_ppt_layout_qc(
    slides: Sequence[dict[str, Any]],
    *,
    slide_images: Sequence[str | Path] | None = None,
    decision_gate: Any | None = None,
    pass_threshold: float = 6.8,
) -> dict[str, Any]:
    """融合确定性文本密度/反 AI 空话检测与可选 d1-2B 视觉排版质检。"""
    normalized = [
        _normalize_slide_dict(s, default_number=idx)
        for idx, s in enumerate(slides, start=1)
    ]
    text_qc = detect_ppt_ai_jargon_and_overflow(normalized)

    flagged_by_slide: dict[int, dict[str, Any]] = {
        int(f["slide_number"]): f for f in text_qc["flagged_slides"]
    }

    visual_qc: list[dict[str, Any]] = []
    visual_by_slide: dict[int, dict[str, Any]] = {}

    if slide_images and decision_gate is not None:
        for idx, raw_img_path in enumerate(slide_images):
            img_path = Path(raw_img_path)
            if not img_path.is_file():
                continue
            slide_info = normalized[idx] if idx < len(normalized) else {
                "slide_number": idx + 1,
                "title": f"第{idx + 1}页",
            }
            slide_no = int(slide_info["slide_number"])
            slide_title = str(slide_info.get("title") or f"第{slide_no}页")
            try:
                v_res = evaluate_slide_visual_with_d1(
                    img_path,
                    slide_title=slide_title,
                    decision_gate=decision_gate,
                    pass_threshold=pass_threshold,
                )
                v_entry = {"slide_number": slide_no, "title": slide_title, **v_res}
                visual_qc.append(v_entry)
                visual_by_slide[slide_no] = v_entry
            except Exception as exc:
                log.warning("d1-2B 视觉排版质检第 %s 页失败，跳过该页视觉评估: %s", slide_no, exc)

    used_d1_vision = len(visual_qc) > 0

    _RULE_SUGGESTIONS: dict[str, str] = {
        "title_too_long": f"建议将主标题精简至 {MAX_TITLE_CHARS} 字以内，提升大屏扫读速度。",
        "text_overflow": f"建议精简正文文案或拆分为两页，将单页字数控制在 {MAX_SLIDE_BODY_CHARS} 字以内。",
        "too_many_bullets": f"建议合并同类要点至 {MAX_BULLET_COUNT} 条以内，保留足够视觉留白。",
        "ai_jargon_overuse": "建议删除空泛套话，替换为具体业务事实、案例或量化指标。",
    }

    slide_reports: list[dict[str, Any]] = []
    for slide in normalized:
        slide_no = int(slide["slide_number"])
        title = slide["title"]
        flag_info = flagged_by_slide.get(slide_no)
        t_score = float(flag_info["score"]) if flag_info else 10.0
        t_issues = list(flag_info["issues"]) if flag_info else []
        v_entry = visual_by_slide.get(slide_no)

        if v_entry is not None:
            combined_score = round(0.45 * t_score + 0.55 * float(v_entry["score"]), 2)
            slide_passed = (not t_issues or t_score >= 7.0) and bool(v_entry["passed"])
        else:
            combined_score = round(t_score, 2)
            slide_passed = len(t_issues) == 0

        flat_issues: list[str] = [
            str(it.get("message") or "").strip()
            for it in t_issues
            if isinstance(it, dict) and str(it.get("message") or "").strip()
        ]
        if v_entry is not None and not bool(v_entry.get("passed")):
            v_fb = str(v_entry.get("feedback") or "").strip()
            if v_fb and v_fb not in flat_issues:
                flat_issues.append(v_fb)

        flat_suggestions: list[str] = []
        for it in t_issues:
            if isinstance(it, dict):
                sug = _RULE_SUGGESTIONS.get(str(it.get("type") or ""))
                if sug and sug not in flat_suggestions:
                    flat_suggestions.append(sug)
        if v_entry is not None:
            for v_sug in v_entry.get("suggestions") or []:
                s_txt = str(v_sug).strip()
                if s_txt and s_txt not in flat_suggestions:
                    flat_suggestions.append(s_txt)

        slide_reports.append(
            {
                "slide_number": slide_no,
                "title": title,
                "score": combined_score,
                "passed": slide_passed,
                "text_score": round(t_score, 2),
                "text_issues": t_issues,
                "visual": v_entry,
                "issues": flat_issues,
                "suggestions": flat_suggestions,
            }
        )

    if used_d1_vision:
        avg_visual_score = sum(float(v["score"]) for v in visual_qc) / len(visual_qc)
        overall_score = round(0.45 * float(text_qc["score"]) + 0.55 * avg_visual_score, 2)
        all_visual_passed = all(bool(v["passed"]) for v in visual_qc)
        passed = bool(
            overall_score >= pass_threshold
            and text_qc["passed"]
            and all_visual_passed
        )
        summary = (
            f"联合排版质检完成（共 {len(normalized)} 页，d1-2B 视觉复检 {len(visual_qc)} 页）："
            f"综合得分 {overall_score:.2f}/10（文本 {text_qc['score']:.1f}，视觉 {avg_visual_score:.2f}），"
            f"{'通过' if passed else '需优化'}。"
        )
    else:
        overall_score = round(float(text_qc["score"]), 2)
        passed = bool(text_qc["passed"])
        summary = text_qc["summary"]

    return {
        "overall_score": overall_score,
        "passed": passed,
        "used_d1_vision": used_d1_vision,
        "used_decision_gate": used_d1_vision,
        "total_slides": len(normalized),
        "text_qc": text_qc,
        "visual_qc": visual_qc,
        "slide_reports": slide_reports,
        "summary": summary,
    }
