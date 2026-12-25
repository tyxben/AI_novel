"""视频生成抽象接口与工厂函数。

定义 VideoGenerator 基类，所有视频生成后端均需实现 generate() 方法。
通过 create_video_generator() 工厂函数根据配置实例化具体后端。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.utils.api_keys import get_api_key

SUPPORTED_VIDEO_BACKENDS: tuple[str, ...] = (
    "siliconflow",
    "kling",
    "seedance",
    "minimax",
    "sora",
)

ESTIMATED_I2V_COST_PER_SHOT_USD: dict[str, float] = {
    "siliconflow": 0.14,
    "kling": 0.28,
    "seedance": 0.25,
    "minimax": 0.30,
    "sora": 0.50,
}

_VIDEO_BACKEND_META: dict[str, tuple[str, tuple[str, ...]]] = {
    "siliconflow": ("SiliconFlow Wan2.1 (推荐·性价比)", ("SILICONFLOW_API_KEY",)),
    "kling": ("可灵 Kling I2V", ("KLING_API_KEY",)),
    "seedance": ("即梦 Seedance", ("JIMENG_API_KEY", "SEEDANCE_API_KEY")),
    "minimax": ("MiniMax 海螺 Hailuo", ("MINIMAX_API_KEY",)),
    "sora": ("OpenAI Sora", ("OPENAI_API_KEY",)),
}

_BACKEND_SPECIFIC_CONFIG_KEYS: tuple[str, ...] = (
    "api_key",
    "model",
    "base_url",
    "image_size",
    "size",
    "resolution",
    "mode",
    "aspect_ratio",
    "unit_cost_usd",
)


def build_videogen_config(
    cfg: dict[str, Any] | None,
    override_backend: str | None = None,
    *,
    project_id: str | None = None,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """构建安全隔离的视频生成配置，避免切换后端时泄露原后端的密钥、模型或端点。"""
    raw_cfg = cfg if isinstance(cfg, dict) else {}
    raw_vg = raw_cfg.get("videogen")
    vg_cfg = dict(raw_vg) if isinstance(raw_vg, dict) else {}

    orig_backend = str(vg_cfg.get("backend") or "").strip().lower()
    norm_override = (
        str(override_backend).strip().lower()
        if override_backend is not None and str(override_backend).strip()
        else ""
    )
    target_backend = norm_override or orig_backend or "siliconflow"

    result = dict(vg_cfg)
    if norm_override and orig_backend and target_backend != orig_backend:
        for key in _BACKEND_SPECIFIC_CONFIG_KEYS:
            result.pop(key, None)
        sub_cfg = vg_cfg.get(target_backend)
        if isinstance(sub_cfg, dict):
            result.update(sub_cfg)
    else:
        sub_cfg = vg_cfg.get(target_backend)
        if isinstance(sub_cfg, dict):
            for key, val in sub_cfg.items():
                result.setdefault(key, val)

    result["backend"] = target_backend
    if project_id is not None:
        result["project_id"] = project_id
    if output_dir is not None:
        result["output_dir"] = str(output_dir)
    return result


@dataclass
class VideoResult:
    """视频生成结果。"""

    video_path: Path  # 下载后的本地视频文件路径
    duration: float  # 视频时长（秒）
    width: int  # 视频宽度
    height: int  # 视频高度


class VideoGenerator(ABC):
    """视频生成器抽象基类。"""

    @abstractmethod
    def generate(
        self, prompt: str, image_path: Path | None = None, duration: float = 5.0
    ) -> VideoResult:
        """根据文本提示词（可选配合图片）生成视频。

        Args:
            prompt: 视频生成的文本提示词。
            image_path: 可选的首帧图片路径（图生视频模式）。
            duration: 视频时长（秒），默认 5.0。

        Returns:
            VideoResult 包含本地视频路径和元信息。
        """
        ...

    def close(self) -> None:
        """释放资源（子类可覆盖）。"""

    def __del__(self) -> None:
        self.close()


def create_video_generator(config: dict) -> VideoGenerator:
    """根据配置创建视频生成器实例。

    Args:
        config: videogen 配置字典，必须包含 backend 字段。

    Returns:
        对应后端的 VideoGenerator 实例。

    Raises:
        ValueError: 未知的后端名称。
    """
    backend = str(config.get("backend", "kling") or "kling").strip().lower()
    if backend == "siliconflow":
        from src.videogen.siliconflow_backend import SiliconFlowVideoBackend

        return SiliconFlowVideoBackend(config)
    elif backend == "kling":
        from src.videogen.kling_backend import KlingBackend

        return KlingBackend(config)
    elif backend == "seedance":
        from src.videogen.seedance_backend import SeedanceBackend

        return SeedanceBackend(config)
    elif backend == "minimax":
        from src.videogen.minimax_backend import MinimaxBackend

        return MinimaxBackend(config)
    elif backend == "sora":
        from src.videogen.sora_backend import SoraBackend

        return SoraBackend(config)
    else:
        raise ValueError(f"Unknown video backend: {backend}")


def get_video_backends_status(config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """返回所有受支持 AI 视频后端的成本估算与可用状态（绝不泄露任何 API Key）。"""
    cfg = config if isinstance(config, dict) else {}
    vg_cfg = cfg.get("videogen") if isinstance(cfg.get("videogen"), dict) else cfg
    configured_backend = str(vg_cfg.get("backend") or "").strip().lower()
    shared_api_key = str(vg_cfg.get("api_key") or "").strip()

    statuses: list[dict[str, Any]] = []
    for backend_id in SUPPORTED_VIDEO_BACKENDS:
        label, env_names = _VIDEO_BACKEND_META[backend_id]
        has_key = any(bool((get_api_key(env_name) or "").strip()) for env_name in env_names)
        if not has_key and shared_api_key and configured_backend == backend_id:
            has_key = True
        if not has_key and isinstance(vg_cfg.get(backend_id), dict):
            has_key = bool(str(vg_cfg[backend_id].get("api_key") or "").strip())

        statuses.append(
            {
                "id": backend_id,
                "label": label,
                "unit_cost_usd": ESTIMATED_I2V_COST_PER_SHOT_USD[backend_id],
                "configured": bool(has_key),
            }
        )
    return statuses
