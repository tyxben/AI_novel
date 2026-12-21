"""OpenAI + DeepSeek 后端 (共用 OpenAI 兼容协议)。"""

import logging
import re
import time

from src.llm.llm_client import LLMClient, LLMResponse
from src.utils.api_keys import get_api_key

log = logging.getLogger("llm")

# 剥离推理模型（如 MiniMax-M2.5 / DeepSeek-R1 / QwQ）在 content 中夹带的 <think>...</think>
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


def _strip_think_tags(text: str) -> str:
    if not text or ("<think>" not in text and "</think>" not in text):
        return text
    # 1. 移除完整的 <think>...</think> 块
    cleaned = _THINK_BLOCK_RE.sub("", text)
    # 2. 处理仅出现孤立 </think> 的情况（例如预填 <think> 模板或前端截断开标签）
    if "</think>" in cleaned:
        cleaned = cleaned.rsplit("</think>", 1)[-1]
    # 3. 处理开头或正文中途出现的未闭合 <think>...（例如触达 max_tokens 被截断）
    if "<think>" in cleaned:
        cleaned = cleaned.split("<think>", 1)[0]
    return cleaned.strip()


_VALID_REASONING_EFFORTS: frozenset[str] = frozenset({
    "minimal", "low", "medium", "high", "xhigh", "max",
})


class OpenAIBackend(LLMClient):
    """基于 OpenAI SDK 的后端，支持 OpenAI 及所有 OpenAI 兼容服务。"""

    def __init__(self, config: dict) -> None:
        self._model = config.get("model") or "gpt-4o-mini"
        self._base_url = config.get("base_url")
        self._api_key_env = config.get("api_key_env", "OPENAI_API_KEY")
        self._default_headers = config.get("default_headers")
        self._fixed_temperature = config.get("fixed_temperature")
        # 推理思考模型（如 kimi-for-coding / MiniMax-M2.5 / R1）的思维链消耗计入 max_tokens，
        # 若调用方只给 2500~4500 往往被思考过程吃光导致正文空响应或 JSON 截断。
        self._reasoning_token_overhead = int(config.get("reasoning_token_overhead") or 0)
        self._max_tokens_ceiling = int(config.get("max_tokens_ceiling") or 16384)
        # MiniMax-M4 等自适应推理模型省略 reasoning_effort 时默认走最高档 max，
        # 极易耗尽 max_tokens 导致正文为空；未显式指定时自动使用 "low" 兼顾质量与稳定性。
        # 用户显式传 reasoning_effort="" 或 False 时可关闭自动默认。
        model_lower = (self._model or "").lower()
        if "reasoning_effort" in config:
            raw_effort = config.get("reasoning_effort")
            if raw_effort in (False, "", None):
                self._reasoning_effort = None
            else:
                norm_effort = str(raw_effort).strip().lower()
                if norm_effort in _VALID_REASONING_EFFORTS:
                    self._reasoning_effort = norm_effort
                else:
                    log.warning("未知 reasoning_effort=%r，忽略该参数", raw_effort)
                    self._reasoning_effort = None
        elif any(tag in model_lower for tag in ("minimax-m4", "minimax-m3")):
            self._reasoning_effort = "low"
        else:
            self._reasoning_effort = None
        self._api_key = config.get("api_key") or get_api_key(self._api_key_env)
        if not self._api_key:
            raise RuntimeError(
                f"未找到 API Key。请设置环境变量 {self._api_key_env} "
                f"或在配置中指定 api_key。"
            )
        self._client = None

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI

            kwargs = {}
            if self._api_key:
                kwargs["api_key"] = self._api_key
            if self._base_url:
                kwargs["base_url"] = self._base_url
            if self._default_headers:
                kwargs["default_headers"] = dict(self._default_headers)
            kwargs["timeout"] = 600.0
            self._client = OpenAI(**kwargs)
        return self._client

    def _build_chat_kwargs(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.7,
        json_mode: bool = False,
        max_tokens: int | None = None,
        stream: bool = False,
    ) -> dict:
        eff_temp = (
            float(self._fixed_temperature)
            if self._fixed_temperature is not None
            else temperature
        )
        kwargs: dict = {
            "model": self._model,
            "temperature": eff_temp,
            "messages": messages,
        }
        if stream:
            kwargs["stream"] = True
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if self._reasoning_effort:
            # 通过 extra_body 透传，兼容所有 openai>=1.0 SDK 版本与兼容端点
            extra_body = dict(kwargs.get("extra_body") or {})
            extra_body["reasoning_effort"] = self._reasoning_effort
            kwargs["extra_body"] = extra_body
        if max_tokens is not None:
            eff_max_tokens = max_tokens
            if self._reasoning_token_overhead > 0:
                eff_max_tokens = max(
                    max_tokens,
                    min(
                        self._max_tokens_ceiling,
                        max_tokens + self._reasoning_token_overhead,
                    ),
                )
            # Newer OpenAI models (gpt-5+, o3+) require max_completion_tokens
            model = (self._model or "").lower()
            if any(model.startswith(p) for p in ("gpt-5", "o3", "o4")):
                kwargs["max_completion_tokens"] = eff_max_tokens
            else:
                kwargs["max_tokens"] = eff_max_tokens
        return kwargs

    def _infer_provider(self) -> str:
        env_u = (self._api_key_env or "").upper()
        url_l = (self._base_url or "").lower()
        mdl_l = (self._model or "").lower()
        if "DEEPSEEK" in env_u or "deepseek" in url_l or "deepseek" in mdl_l:
            return "deepseek"
        if "KIMI" in env_u or "MOONSHOT" in env_u or "kimi" in url_l or "moonshot" in url_l or "kimi" in mdl_l:
            return "kimi"
        if "MINIMAX" in env_u or "minimax" in url_l or "minimax" in mdl_l:
            return "minimax"
        if "ZHIPU" in env_u or "bigmodel" in url_l or "glm" in mdl_l:
            return "zhipu"
        if "SILICONFLOW" in env_u or "siliconflow" in url_l:
            return "siliconflow"
        if "DASHSCOPE" in env_u or "dashscope" in url_l:
            return "dashscope"
        if "TOGETHER" in env_u or "together" in url_l:
            return "together"
        return "openai"

    def chat(
        self,
        messages: list[dict],
        temperature: float = 0.7,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        client = self._get_client()
        kwargs = self._build_chat_kwargs(
            messages,
            temperature=temperature,
            json_mode=json_mode,
            max_tokens=max_tokens,
            stream=False,
        )

        t0 = time.perf_counter()
        try:
            response = client.chat.completions.create(**kwargs)
        except Exception as exc:
            # 统一包装 OpenAI SDK 异常 (APIError, RateLimitError, APITimeoutError, APIConnectionError 等)
            raise RuntimeError(f"OpenAI API 调用失败: {exc}") from exc
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        choice = response.choices[0]
        usage = None
        if response.usage:
            usage = {
                "prompt_tokens": response.usage.prompt_tokens,
                "completion_tokens": response.usage.completion_tokens,
                "total_tokens": response.usage.total_tokens,
            }

        try:
            from src.utils.usage_tracker import record_llm_usage

            record_llm_usage(
                provider=self._infer_provider(),
                model=response.model or self._model,
                prompt_tokens=(usage or {}).get("prompt_tokens", 0) or 0,
                completion_tokens=(usage or {}).get("completion_tokens", 0) or 0,
                total_tokens=(usage or {}).get("total_tokens"),
                latency_ms=elapsed_ms,
            )
        except Exception:
            pass

        raw_content = choice.message.content or ""
        return LLMResponse(
            content=_strip_think_tags(raw_content),
            model=response.model,
            usage=usage,
            finish_reason=choice.finish_reason,
        )

    def chat_stream(
        self,
        messages: list[dict],
        temperature: float = 0.7,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ):
        """流式生成文本块（自动剥离完整/孤立 <think>...</think> 思考段，确保异常包装与连接关闭）。"""
        client = self._get_client()
        kwargs = self._build_chat_kwargs(
            messages,
            temperature=temperature,
            json_mode=json_mode,
            max_tokens=max_tokens,
            stream=True,
        )

        try:
            stream = client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise RuntimeError(f"OpenAI 流式 API 调用失败: {exc}") from exc

        in_think = False
        strip_leading_ws = False
        buf = ""
        try:
            for chunk in stream:
                if not getattr(chunk, "choices", None):
                    continue
                delta = chunk.choices[0].delta
                piece = getattr(delta, "content", None) or ""
                if not piece:
                    continue
                buf += piece
                while True:
                    if in_think:
                        end_idx = buf.find("</think>")
                        if end_idx == -1:
                            buf = buf[-8:] if len(buf) > 8 else buf
                            break
                        buf = buf[end_idx + len("</think>"):]
                        in_think = False
                        strip_leading_ws = True
                    else:
                        # 同时检测孤立 </think>（预填思考模板场景）与完整 <think>
                        start_idx = buf.find("<think>")
                        orphan_end = buf.find("</think>")
                        if orphan_end != -1 and (start_idx == -1 or orphan_end < start_idx):
                            buf = buf[orphan_end + len("</think>"):]
                            strip_leading_ws = True
                            continue
                        if start_idx == -1:
                            # 保留尾部最多 8 字符防跨 chunk 截断 "<think>" / "</think>"
                            if len(buf) > 8:
                                out_chunk = buf[:-8]
                                buf = buf[-8:]
                                if strip_leading_ws:
                                    out_chunk = out_chunk.lstrip()
                                    if out_chunk:
                                        strip_leading_ws = False
                                if out_chunk:
                                    yield out_chunk
                            break
                        if start_idx > 0:
                            out_chunk = buf[:start_idx]
                            if strip_leading_ws:
                                out_chunk = out_chunk.lstrip()
                                if out_chunk:
                                    strip_leading_ws = False
                            if out_chunk:
                                yield out_chunk
                        buf = buf[start_idx + len("<think>"):]
                        in_think = True
            if not in_think and buf:
                out_chunk = buf.lstrip() if strip_leading_ws else buf
                if out_chunk:
                    yield out_chunk
        except Exception as exc:
            raise RuntimeError(f"OpenAI 流式读取失败: {exc}") from exc
        finally:
            close_fn = getattr(stream, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
