"""图片生成抽象接口与工厂函数。

定义 ImageGenerator 基类，所有图片生成后端均需实现 generate() 方法。
通过 create_image_generator() 工厂函数根据配置实例化具体后端。
"""

from __future__ import annotations

import base64
import io
from abc import ABC, abstractmethod
from pathlib import Path

from PIL import Image


def encode_reference_image_data_uri(
    ref_path: Path | str,
    *,
    max_side: int = 1024,
) -> str:
    """将本地参考图按最大边长缩放并编码为 PNG Base64 Data URI。"""
    path = Path(ref_path)
    side = max(64, int(max_side))
    with Image.open(path) as img:
        if getattr(img, "is_animated", False):
            img.seek(0)
        rgb = img.convert("RGB")
        rgb.thumbnail((side, side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


class ImageGenerator(ABC):
    """图片生成器抽象基类。"""

    @abstractmethod
    def generate(self, prompt: str) -> Image.Image:
        """根据文本提示词生成一张图片。

        Args:
            prompt: 用于图片生成的文本提示词。

        Returns:
            生成的 PIL Image 对象。
        """
        ...

    def generate_with_reference(
        self,
        prompt: str,
        reference_image: Path | str | None = None,
        *,
        reference_strength: float = 0.65,
    ) -> tuple[Image.Image, bool]:
        """Generate an image optionally guided by a character reference image.
        Returns (image, used_reference). Default falls back to generate(prompt).
        """
        return self.generate(prompt), False


def create_image_generator(config: dict) -> ImageGenerator:
    """根据配置创建图片生成器实例。

    Args:
        config: imagegen 配置字典，必须包含 backend 字段。

    Returns:
        对应后端的 ImageGenerator 实例。

    Raises:
        ValueError: 未知的后端名称。
    """
    backend = config.get("backend", "diffusers")
    if backend == "diffusers":
        from src.imagegen.diffusers_backend import DiffusersBackend

        return DiffusersBackend(config)
    elif backend == "together":
        from src.imagegen.together_backend import TogetherBackend

        return TogetherBackend(config)
    elif backend == "siliconflow":
        from src.imagegen.siliconflow_backend import SiliconFlowBackend

        return SiliconFlowBackend(config)
    elif backend == "dashscope":
        from src.imagegen.dashscope_backend import DashScopeBackend

        return DashScopeBackend(config)
    else:
        raise ValueError(f"Unknown image backend: {backend}")
