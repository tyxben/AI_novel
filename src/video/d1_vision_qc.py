"""LiquidAI/d1-2B 原生多模态免费视觉质检 + 分镜动静成本路由。

能力：
1. ``evaluate_frame_with_d1``：
   单次前向并发评估 4 项视觉维度（Prompt 匹配、人物五官/肢体解剖正常、无乱码水印、构图电影感），
   零输出 token、毫秒级折算 0–10 综合分与中文质检建议，替代昂贵的 GPT-4V / Gemini Vision 质检。
2. ``route_shot_motion_with_d1``：
   将分镜路由至 ``static_ken_burns``（免费静态图 + Ken Burns 运镜）或 ``ai_video``（AI 动态视频），
   无 ``decision_gate`` 时自动降级为动作关键词确定性规则。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from PIL import Image

log = logging.getLogger("video.d1_vision_qc")

_VISUAL_APPEAL_CRITERIA: list[str] = [
    "粗糙崩坏",
    "普通可用",
    "构图精良",
    "电影级大片",
]

_MOTION_ACTION_RE = re.compile(
    r"(挥剑|劈砍|斩杀|剑气|刀光|爆炸|轰鸣|炸裂|爆裂|追杀|追逐|狂奔|逃窜|"
    r"冲锋|突袭|崩塌|坍塌|碎裂|飞跃|腾空|激战|搏杀|交手|厮杀|雷劫|雷霆|"
    r"火海|巨浪|疾驰|俯冲|格挡|反杀|血战|横扫|疾掠|战马|箭雨|破空|震碎|"
    r"轰然|翻涌炸开|凌空一击|对轰|大战|爆破|"
    r"battle|explosion|chase|fighting|slash|combat|collapsing)",
    re.IGNORECASE,
)


def _clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(val)))


def load_default_decision_gate(config: dict[str, Any] | None = None) -> Any | None:
    """从显式配置或 ``config.yaml`` / ``config.local.yaml`` 懒加载 DecisionGate。

    若未启用或依赖不可用，返回 ``None``（不抛异常），便于上游平滑降级。
    """
    from src.novel.services.decision_gate import create_decision_gate

    cfg: dict[str, Any] = {}
    if isinstance(config, dict):
        cfg = config
    else:
        try:
            from src.config_manager import load_config

            cfg = load_config()
        except Exception:
            # 兜底直接读取项目根目录 config.yaml + config.local.yaml
            try:
                import yaml

                root = Path(__file__).resolve().parent.parent.parent
                for fname in ("config.yaml", "config.local.yaml"):
                    p = root / fname
                    if p.exists():
                        with open(p, encoding="utf-8") as f:
                            loaded = yaml.safe_load(f)
                        if isinstance(loaded, dict):
                            for k, v in loaded.items():
                                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                                    cfg[k].update(v)
                                else:
                                    cfg[k] = v
            except Exception:
                return None

    dg_cfg = cfg.get("decision_gate")
    if not isinstance(dg_cfg, dict):
        novel_cfg = cfg.get("novel")
        if isinstance(novel_cfg, dict):
            dg_cfg = novel_cfg.get("decision_gate")

    if not isinstance(dg_cfg, dict) or not dg_cfg.get("enabled", False):
        return None

    return create_decision_gate({"decision_gate": dg_cfg})


def _extract_noul_prob(ans: dict[str, Any] | None, default: float = 0.5) -> float:
    if not isinstance(ans, dict):
        return default
    if "noul" in ans and ans["noul"] is not None:
        return _clamp(float(ans["noul"]), 0.0, 1.0)
    if "prob_yes" in ans and ans["prob_yes"] is not None:
        return _clamp(float(ans["prob_yes"]), 0.0, 1.0)
    if "verdict" in ans:
        return 0.85 if bool(ans["verdict"]) else 0.15
    return default


def _extract_visual_appeal(
    ans: dict[str, Any] | None,
    scale: int = 4,
) -> tuple[float, float]:
    """解析 score 题结果，返回 ``(expected_1_to_scale, norm_0_to_1)``。"""
    if not isinstance(ans, dict) or not ans:
        mid = (scale + 1) / 2.0
        return mid, 0.5

    raw_probs = ans.get("probabilities") or {}
    legend_raw = ans.get("legend") or {}
    is_zero_based = "0" in legend_raw or "0" in raw_probs

    if isinstance(raw_probs, dict) and raw_probs:
        prob_map: dict[int, float] = {}
        for i in range(scale):
            raw_k = str(i if is_zero_based else i + 1)
            val = raw_probs.get(raw_k)
            if val is None and (i if is_zero_based else i + 1) in raw_probs:
                val = raw_probs[i if is_zero_based else i + 1]
            prob_map[i + 1] = max(0.0, float(val or 0.0))
        total_p = sum(prob_map.values())
        if total_p > 0:
            expected = sum(k * (p / total_p) for k, p in prob_map.items())
            norm = _clamp((expected - 1.0) / max(1.0, float(scale - 1)), 0.0, 1.0)
            return expected, norm

    if "expected_score" in ans and ans["expected_score"] is not None:
        expected = _clamp(float(ans["expected_score"]), 1.0, float(scale))
        norm = _clamp((expected - 1.0) / max(1.0, float(scale - 1)), 0.0, 1.0)
        return expected, norm

    if "score" in ans and ans["score"] is not None:
        raw_s = float(ans["score"])
        if is_zero_based or raw_s < 1.0:
            expected = _clamp(raw_s + 1.0, 1.0, float(scale))
        else:
            expected = _clamp(raw_s, 1.0, float(scale))
        norm = _clamp((expected - 1.0) / max(1.0, float(scale - 1)), 0.0, 1.0)
        return expected, norm

    mid = (scale + 1) / 2.0
    return mid, 0.5


def evaluate_frame_with_d1(
    image_path: str | Path,
    scene_prompt: str,
    *,
    decision_gate: Any | None = None,
    pass_threshold: float = 6.5,
) -> dict[str, Any]:
    """使用 LiquidAI/d1-2B 原生多模态能力对分镜图执行单次前向 4 问并发质检。

    Args:
        image_path: 图片路径。
        scene_prompt: 分镜画面描述 Prompt。
        decision_gate: 可选外部注入的 ``NovelDecisionGate``（或实现 ``evaluate`` 的对象）；
            为 ``None`` 时尝试从 ``config.local.yaml`` / ``config.yaml`` 懒加载。
        pass_threshold: 通过分数阈值（0–10，默认 6.5）。

    Returns:
        包含 ``score`` / ``passed`` / ``feedback`` / ``backend`` / ``latency_ms`` / ``details`` 的字典。

    Raises:
        FileNotFoundError: 图片文件不存在。
        RuntimeError: 未启用或无法初始化 d1 DecisionGate。
    """
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"待质检图片不存在: {path}")

    gate = decision_gate if decision_gate is not None else load_default_decision_gate()
    if gate is None:
        raise RuntimeError(
            "d1 DecisionGate 未启用或不可用，无法执行 d1_vision 视觉质检（请在配置中启用 decision_gate 或传入自定义 gate）"
        )

    with Image.open(path) as raw_img:
        img = raw_img.convert("RGB")

    prompt_clean = (scene_prompt or "").strip()[:600]
    state_text = (
        "你是专业影视与漫剧分镜视觉质检师。请结合附带图片与下方目标分镜描述，客观评估画面质量：\n"
        f"【目标分镜描述】{prompt_clean or '（未提供额外描述，仅评估画面自然度与构图质量）'}"
    )

    questions: dict[str, dict[str, Any]] = {
        "matches_prompt": {
            "type": "noul",
            "instructions": "画面主体、环境与动作是否符合所给分镜描述？",
        },
        "no_anatomy_defect": {
            "type": "noul",
            "instructions": "画面中的人物五官、手部和肢体结构是否正常，没有明显多手多指或畸形崩坏？",
        },
        "no_garbled_text": {
            "type": "noul",
            "instructions": "画面是否干净自然，没有乱码文字、畸形水印或残缺字幕？",
        },
        "visual_appeal": {
            "type": "score",
            "instructions": "画面构图光影与电影质感评分",
            "criteria": list(_VISUAL_APPEAL_CRITERIA),
        },
    }

    answers, latency_ms = gate.evaluate(state_text, questions, media=[img])
    answers = answers or {}

    matches_prompt = _extract_noul_prob(answers.get("matches_prompt"), default=0.5)
    no_anatomy_defect = _extract_noul_prob(answers.get("no_anatomy_defect"), default=0.5)
    no_garbled_text = _extract_noul_prob(answers.get("no_garbled_text"), default=0.5)
    visual_expected, visual_norm = _extract_visual_appeal(
        answers.get("visual_appeal"), scale=len(_VISUAL_APPEAL_CRITERIA)
    )

    score = (
        matches_prompt * 3.5
        + no_anatomy_defect * 3.0
        + no_garbled_text * 1.5
        + visual_norm * 2.0
    )
    score = round(_clamp(score, 0.0, 10.0), 2)
    passed = score >= float(pass_threshold)

    issues: list[str] = []
    if matches_prompt < 0.65:
        issues.append(f"画面与分镜描述匹配度偏低（{matches_prompt:.2f}）")
    if no_anatomy_defect < 0.65:
        issues.append(f"人物五官或手部肢体存在崩坏风险（{no_anatomy_defect:.2f}）")
    if no_garbled_text < 0.65:
        issues.append(f"画面疑似存在乱码文字或异常水印（{no_garbled_text:.2f}）")
    if visual_norm < 0.50:
        issues.append(f"画面构图与电影光影质感偏弱（{visual_expected:.2f}/4）")

    if passed:
        if issues:
            feedback = f"视觉质检通过（{score:.2f}分），可继续优化：{'；'.join(issues)}。"
        else:
            feedback = (
                f"视觉质检通过（{score:.2f}分）：主体贴合分镜描述、人物结构自然、画面干净无乱码，"
                "构图光影表现良好。"
            )
    else:
        if not issues:
            # 各项均处临界区间导致总分未达标，明确指出最弱项
            dims = [
                (matches_prompt, f"画面与分镜匹配度偏低（{matches_prompt:.2f}）"),
                (no_anatomy_defect, f"人物五官/肢体自然度偏低（{no_anatomy_defect:.2f}）"),
                (no_garbled_text, f"画面洁净度偏低（{no_garbled_text:.2f}）"),
                (visual_norm, f"构图电影质感偏弱（{visual_expected:.2f}/4）"),
            ]
            dims.sort(key=lambda x: x[0])
            issues.append(dims[0][1])
        feedback = f"视觉质检未通过（{score:.2f}分 < {pass_threshold:.1f}分）：{'；'.join(issues)}。建议微调 Prompt 后重新抽卡。"

    return {
        "score": score,
        "passed": passed,
        "feedback": feedback,
        "backend": "d1_vision",
        "latency_ms": round(float(latency_ms), 1),
        "details": {
            "matches_prompt": round(matches_prompt, 4),
            "no_anatomy_defect": round(no_anatomy_defect, 4),
            "no_garbled_text": round(no_garbled_text, 4),
            "visual_appeal": round(visual_expected, 3),
            "visual_appeal_norm": round(visual_norm, 4),
            "pass_threshold": float(pass_threshold),
        },
    }


def route_shot_motion_with_d1(
    narration: str,
    visual_prompt: str,
    *,
    decision_gate: Any | None = None,
) -> dict[str, Any]:
    """判定分镜资产模式：``static_ken_burns``（免费静态图+运镜）或 ``ai_video``（AI 动态视频）。

    有 ``decision_gate`` 时调用 ``decision_gate.choice(...)``；无 gate 或调用异常时自动退回
    确定性动作词规则，返回 ``source="rule"``。
    """
    narration_clean = (narration or "").strip()
    prompt_clean = (visual_prompt or "").strip()

    if decision_gate is not None:
        context = (
            f"【分镜旁白/台词】{narration_clean[:300]}\n"
            f"【画面描述】{prompt_clean[:400]}"
        )
        options = {
            "static_ken_burns": (
                "免费静态图 + Ken Burns 缩放平移：适合人物对话、心理描写、静物特写、"
                "环境空镜或情绪铺垫，成本极低"
            ),
            "ai_video": (
                "AI 动态视频：适合激烈打斗、兵器交锋、高速追逐、法术爆炸、"
                "建筑崩塌或大场面剧烈运动镜头"
            ),
        }
        try:
            dec = decision_gate.choice(
                context,
                "综合画面动态幅度与制作成本，这个分镜应该选用免费静态图运镜还是 AI 动态视频？",
                options,
            )
            raw_opt = str(getattr(dec, "best_option", "") or "").strip().lower()
            asset_mode = "ai_video" if "ai_video" in raw_opt else "static_ken_burns"
            conf = round(_clamp(float(getattr(dec, "confidence", 0.75)), 0.0, 1.0), 4)
            reason = (
                "d1-2B 判定为高动态打斗/大场面镜头，建议使用 AI 动态视频增强冲击力"
                if asset_mode == "ai_video"
                else "d1-2B 判定为对话/氛围/静态镜头，使用免费静态图 + Ken Burns 运镜即可"
            )
            return {
                "asset_mode": asset_mode,
                "confidence": conf,
                "reason": reason,
                "source": "d1",
            }
        except Exception as exc:
            log.warning("d1 动静路由调用失败，降级为规则路由: %s", exc)

    combined = f"{narration_clean}\n{prompt_clean}"
    matches = _MOTION_ACTION_RE.findall(combined)
    if matches:
        uniq = list(dict.fromkeys(m for m in matches if m))
        conf = round(min(0.92, 0.72 + 0.05 * len(uniq)), 4)
        return {
            "asset_mode": "ai_video",
            "confidence": conf,
            "reason": f"命中高动态动作词（{'、'.join(uniq[:3])}），建议使用 AI 动态视频",
            "source": "rule",
        }

    return {
        "asset_mode": "static_ken_burns",
        "confidence": 0.78,
        "reason": "未命中激烈打斗或大场面动作词，采用免费静态图 + Ken Burns 运镜节省成本",
        "source": "rule",
    }


__all__ = [
    "evaluate_frame_with_d1",
    "load_default_decision_gate",
    "route_shot_motion_with_d1",
]
