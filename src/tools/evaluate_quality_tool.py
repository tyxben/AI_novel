"""图片质量评估工具 - 支持 LiquidAI/d1-2B 原生多模态免费质检与 Vision LLM 评分"""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from src.agents.state import QualityEvaluation
from src.agents.utils import extract_json_obj
from src.logger import log


class EvaluateQualityTool:
    """使用 LiquidAI/d1-2B 或 GPT-4V/Gemini Vision 评估图片质量。"""

    def __init__(self, config: dict, decision_gate: Any | None = None):
        self.config = config
        self._vision_llm = None
        self._decision_gate = decision_gate

    def _get_vision_llm(self):
        if self._vision_llm is not None:
            return self._vision_llm

        agent_cfg = self.config.get("agent", {})
        quality_cfg = agent_cfg.get("quality_check", {})
        provider = quality_cfg.get("vision_provider", "openai")

        if provider == "gemini":
            try:
                from langchain_google_genai import ChatGoogleGenerativeAI

                self._vision_llm = ChatGoogleGenerativeAI(
                    model="gemini-2.0-flash-exp"
                )
                return self._vision_llm
            except ImportError:
                log.warning("langchain-google-genai 未安装，回退到 openai")

        try:
            from langchain_openai import ChatOpenAI

            self._vision_llm = ChatOpenAI(model="gpt-4o", temperature=0)
        except Exception as e:
            log.warning("OpenAI 视觉模型不可用: %s", e)
            self._vision_llm = None
        return self._vision_llm

    def _try_d1_vision(
        self, image_path: Path, text: str, prompt: str, threshold: float
    ) -> QualityEvaluation | None:
        """优先尝试使用 d1-2B 原生多模态质检；未启用或推理失败时返回 None 供上游回退。"""
        from src.video.d1_vision_qc import (
            evaluate_frame_with_d1,
            load_default_decision_gate,
        )

        gate = self._decision_gate
        if gate is None:
            gate = load_default_decision_gate(self.config)
        if gate is None:
            gate = load_default_decision_gate()
        if gate is None:
            return None

        scene_prompt = (prompt or "").strip() or (text or "").strip()
        if prompt and text and text.strip() not in prompt:
            scene_prompt = f"{prompt.strip()}（原文：{text.strip()[:160]}）"

        try:
            d1_res = evaluate_frame_with_d1(
                image_path,
                scene_prompt,
                decision_gate=gate,
                pass_threshold=threshold,
            )
        except (FileNotFoundError, OSError):
            raise
        except Exception as exc:
            log.warning("d1_vision 视觉质检失败，回退传统 Vision LLM: %s", exc)
            return None

        details = d1_res.get("details") or {}
        visual_norm = float(details.get("visual_appeal_norm", 0.5))
        matches_prompt = float(details.get("matches_prompt", 0.5))
        no_anatomy = float(details.get("no_anatomy_defect", 0.5))
        no_garbled = float(details.get("no_garbled_text", 0.5))

        result: dict[str, Any] = {
            "score": float(d1_res["score"]),
            "composition": round(visual_norm * 2.0, 2),
            "clarity": round(no_garbled * 2.0, 2),
            "text_match": round(matches_prompt * 3.0, 2),
            "color": round(visual_norm * 2.0, 2),
            "consistency": round(no_anatomy * 1.0, 2),
            "feedback": str(d1_res.get("feedback", "")),
            "passed": bool(d1_res.get("passed", False)),
            "backend": "d1_vision",
            "latency_ms": float(d1_res.get("latency_ms", 0.0)),
            "details": details,
        }
        return result  # type: ignore[return-value]

    def run(self, image_path: Path, text: str, prompt: str) -> QualityEvaluation:
        """评估图片质量，返回 QualityEvaluation。"""
        quality_cfg = self.config.get("agent", {}).get("quality_check", {})
        provider = str(quality_cfg.get("vision_provider", "openai")).lower()
        threshold = float(quality_cfg.get("threshold", 6.0))

        if self._decision_gate is not None or provider in ("d1", "auto"):
            d1_eval = self._try_d1_vision(
                Path(image_path), text, prompt, threshold
            )
            if d1_eval is not None:
                return d1_eval

        vision_llm = self._get_vision_llm()
        if vision_llm is None:
            return QualityEvaluation(
                score=5.0,
                feedback="视觉模型不可用，跳过评估",
                passed=False,
                composition=0,
                clarity=0,
                text_match=0,
                color=0,
                consistency=0,
            )

        with open(image_path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode()

        eval_prompt = (
            "你是图片质量评估专家。评估这张 AI 生成的图片。\n\n"
            f"原文：{text[:200]}\n"
            f"Prompt：{prompt[:200]}\n\n"
            "评分维度（总分10分）：\n"
            "1. 构图(0-2) 2. 清晰度(0-2) 3. 文本匹配(0-3) 4. 色彩(0-2) 5. 一致性(0-1)\n\n"
            '输出 JSON：{{"score": 总分, "composition": 构图, "clarity": 清晰度, '
            '"text_match": 匹配度, "color": 色彩, "consistency": 一致性, "feedback": "反馈"}}'
        )

        try:
            from langchain_core.messages import HumanMessage

            message = HumanMessage(
                content=[
                    {"type": "text", "text": eval_prompt},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{image_b64}"
                        },
                    },
                ]
            )
            result = vision_llm.invoke([message])
            data = extract_json_obj(result.content)
            if data:
                score = float(data.get("score", 5.0))
                threshold = (
                    self.config.get("agent", {})
                    .get("quality_check", {})
                    .get("threshold", 6.0)
                )
                return QualityEvaluation(
                    score=score,
                    composition=float(data.get("composition", 0)),
                    clarity=float(data.get("clarity", 0)),
                    text_match=float(data.get("text_match", 0)),
                    color=float(data.get("color", 0)),
                    consistency=float(data.get("consistency", 0)),
                    feedback=data.get("feedback", ""),
                    passed=score >= threshold,
                )
        except Exception as e:
            log.warning("质量评估失败: %s", e)

        return QualityEvaluation(
            score=5.0,
            feedback="评估失败，使用默认分数",
            passed=False,
            composition=0,
            clarity=0,
            text_match=0,
            color=0,
            consistency=0,
        )
