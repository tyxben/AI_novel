"""LLM 统一抽象接口 + 工厂函数 + 自动检测。"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from src.utils.api_keys import get_api_key

log = logging.getLogger("llm")

# OpenAI 兼容协议的各 Provider 默认配置表（收敛重复分支）
_OPENAI_COMPAT_PROVIDERS: dict[str, dict] = {
    "deepseek": {
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
        "model": "deepseek-chat",
    },
    "siliconflow": {
        "base_url": "https://api.siliconflow.cn/v1",
        "api_key_env": "SILICONFLOW_API_KEY",
        "model": "zai-org/GLM-4.6",
    },
    "kimi": {
        "base_url": "https://api.moonshot.cn/v1",
        "api_key_env": "MOONSHOT_API_KEY",
        "model": "moonshot-v1-auto",
    },
    "kimi_coding": {
        "base_url": "https://api.kimi.com/coding/v1",
        "api_key_env": "KIMI_CODING_API_KEY",
        "model": "kimi-for-coding",
        "default_headers": {"User-Agent": "KimiCLI/1.0"},
        "fixed_temperature": 1.0,
        "reasoning_token_overhead": 6000,
    },
    "minimax": {
        "base_url": "https://api.minimaxi.com/v1",
        "api_key_env": "MINIMAX_API_KEY",
        "model": "MiniMax-M2.5",
        "reasoning_token_overhead": 6000,
        "max_tokens_ceiling": 32768,
    },
    "zhipu": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key_env": "ZHIPU_API_KEY",
        "model": "glm-4.6",
    },
}

# provider -> 对应的环境变量 key 名（用于可用性检查与自动检测）
_PROVIDER_KEY_ENV: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "siliconflow": "SILICONFLOW_API_KEY",
    "openai": "OPENAI_API_KEY",
    "kimi": "MOONSHOT_API_KEY",
    "kimi_coding": "KIMI_CODING_API_KEY",
    "minimax": "MINIMAX_API_KEY",
    "zhipu": "ZHIPU_API_KEY",
}


@dataclass
class LLMResponse:
    """LLM 调用返回结果。"""

    content: str
    model: str
    usage: dict | None = field(default=None)
    finish_reason: str | None = field(default=None)
    """停止原因: "stop"=正常结束, "length"=触达 max_tokens 被截断。"""


class LLMClient(ABC):
    """LLM 客户端抽象基类。所有后端需实现 chat() 方法。"""

    @abstractmethod
    def chat(
        self,
        messages: list[dict],
        temperature: float = 0.7,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """发送消息并获取回复。

        Args:
            messages: OpenAI 格式消息列表 [{"role": "system", "content": ...}, ...]
            temperature: 生成温度。
            json_mode: 是否要求返回 JSON 格式。
            max_tokens: 最大输出 token 数（None 使用后端默认值）。

        Returns:
            LLMResponse 对象。
        """
        ...


def _detect_provider() -> tuple[str, dict]:
    """按优先级检测可用的 LLM provider。

    Returns:
        (provider_name, extra_config) 元组。
    """
    if get_api_key("GEMINI_API_KEY"):
        log.info("自动检测 LLM: 使用 gemini provider")
        return "gemini", {}

    if get_api_key("DEEPSEEK_API_KEY"):
        log.info("自动检测 LLM: 使用 deepseek provider")
        return "deepseek", {}

    if get_api_key("SILICONFLOW_API_KEY"):
        log.info("自动检测 LLM: 使用 siliconflow provider")
        return "siliconflow", {}

    if get_api_key("OPENAI_API_KEY"):
        log.info("自动检测 LLM: 使用 openai provider")
        return "openai", {}

    if get_api_key("MOONSHOT_API_KEY"):
        log.info("自动检测 LLM: 使用 kimi provider")
        return "kimi", {}

    if get_api_key("KIMI_CODING_API_KEY"):
        log.info("自动检测 LLM: 使用 kimi_coding provider")
        return "kimi_coding", {}

    if get_api_key("MINIMAX_API_KEY"):
        log.info("自动检测 LLM: 使用 minimax provider")
        return "minimax", {}

    if get_api_key("ZHIPU_API_KEY"):
        log.info("自动检测 LLM: 使用 zhipu provider")
        return "zhipu", {}

    # 检测本地 Ollama（使用 stdlib 避免额外依赖）
    try:
        import urllib.request

        req = urllib.request.Request("http://localhost:11434/api/tags")
        with urllib.request.urlopen(req, timeout=2) as resp:
            if resp.status == 200:
                log.info("自动检测 LLM: 使用 ollama provider")
                return "ollama", {}
    except Exception:
        log.debug("Ollama 服务未响应，跳过")

    raise RuntimeError(
        "未找到可用的 LLM provider。请设置以下环境变量之一: "
        "GEMINI_API_KEY, DEEPSEEK_API_KEY, SILICONFLOW_API_KEY, OPENAI_API_KEY, MOONSHOT_API_KEY, ZHIPU_API_KEY，"
        "或启动本地 Ollama 服务。"
    )


def create_llm_client(config: dict | None = None) -> LLMClient:
    """根据配置创建 LLM 客户端。

    Args:
        config: LLM 配置字典，可包含 provider, model, api_key, allow_fallback 等字段。
                provider 支持: auto, openai, deepseek, gemini, ollama, siliconflow,
                kimi, kimi_coding, minimax, zhipu。
                当显式指定 provider（非 "auto"）且不可用时，默认直接抛 RuntimeError，
                不再静默切换到其他模型；仅当显式传入 ``allow_fallback=True`` 时才回退自动检测。

    Returns:
        对应后端的 LLMClient 实例。
    """
    config = config or {}
    provider = config.get("provider", "auto")
    original_provider = provider
    allow_fallback = bool(config.get("allow_fallback", False))

    if provider == "auto":
        provider, extra = _detect_provider()
        config = {**config, **extra}

    try:
        return _create_for_provider(provider, config)
    except RuntimeError:
        if original_provider != "auto" and allow_fallback:
            log.warning(
                "指定的 provider '%s' 不可用（allow_fallback=True），尝试自动检测...",
                original_provider,
            )
            try:
                fallback_provider, extra = _detect_provider()
                fallback_config = {
                    k: v
                    for k, v in config.items()
                    if k not in (
                        "provider",
                        "model",
                        "api_key",
                        "api_key_env",
                        "base_url",
                        "allow_fallback",
                        "reasoning_effort",
                        "max_tokens_ceiling",
                        "reasoning_token_overhead",
                        "fixed_temperature",
                        "default_headers",
                    )
                }
                fallback_config.update(extra)
                return _create_for_provider(fallback_provider, fallback_config)
            except RuntimeError:
                pass  # auto-detect also failed, raise original error
        raise


def _create_for_provider(provider: str, config: dict) -> "LLMClient":
    """Create LLM client for a specific provider."""
    if provider == "openai":
        from src.llm.openai_backend import OpenAIBackend

        return OpenAIBackend(config)

    if provider in _OPENAI_COMPAT_PROVIDERS:
        from src.llm.openai_backend import OpenAIBackend

        merged = dict(_OPENAI_COMPAT_PROVIDERS[provider])
        for k, v in config.items():
            if v is not None:
                merged[k] = v
        return OpenAIBackend(merged)

    if provider == "gemini":
        from src.llm.gemini_backend import GeminiBackend

        return GeminiBackend(config)

    if provider == "ollama":
        from src.llm.ollama_backend import OllamaBackend

        return OllamaBackend(config)

    raise ValueError(f"未知的 LLM provider: {provider}")


def _is_ollama_reachable() -> bool:
    """探测本地 Ollama 服务是否可达。"""
    try:
        import urllib.request

        req = urllib.request.Request("http://localhost:11434/api/tags")
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def is_llm_available(config: dict | None = None) -> bool:
    """检测指定的（或自动检测的）LLM provider 是否真实可用（不创建客户端）。"""
    config = config or {}
    provider = config.get("provider", "auto")
    if provider == "auto":
        try:
            _detect_provider()
            return True
        except RuntimeError:
            return False

    if config.get("api_key"):
        return True
    if provider == "ollama":
        return _is_ollama_reachable()
    env_key = config.get("api_key_env") or _PROVIDER_KEY_ENV.get(provider)
    if env_key:
        return bool(get_api_key(env_key))
    return False
