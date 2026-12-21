"""SiliconFlow (硅基流动) 图片生成后端 — FLUX.1 Schnell 免费。"""

from __future__ import annotations

import io
import logging
import time
from pathlib import Path

from PIL import Image

from src.imagegen.image_generator import (
    ImageGenerator,
    encode_reference_image_data_uri,
)
from src.utils.api_keys import get_api_key
from src.utils.usage_tracker import record_media_usage

log = logging.getLogger("novel")

_MAX_RETRIES = 5
_RETRY_BASE_DELAY = 3  # seconds


class SiliconFlowBackend(ImageGenerator):
    """基于 SiliconFlow REST API 的云端图片生成后端。

    免费模型 FLUX.1-schnell 默认 4 步，无需调整 steps。
    图片以 URL 形式返回（1小时有效），自动下载转为 PIL Image。
    """

    API_URL = "https://api.siliconflow.cn/v1/images/generations"

    def __init__(self, config: dict) -> None:
        self._client = None
        self._model = config.get("model", "black-forest-labs/FLUX.1-schnell")
        self._i2i_model = config.get("i2i_model") or self._model
        width = config.get("width", 1024)
        height = config.get("height", 1792)
        self._image_size = config.get("image_size", f"{width}x{height}")
        self._api_key = config.get("api_key") or get_api_key("SILICONFLOW_API_KEY")
        if not self._api_key:
            raise RuntimeError(
                "SiliconFlow 需要 API Key。请设置环境变量 SILICONFLOW_API_KEY。"
            )

    def _get_client(self):
        if self._client is None:
            import httpx

            self._client = httpx.Client(timeout=120)
        return self._client

    def close(self):
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __del__(self):
        self.close()

    def generate(self, prompt: str) -> Image.Image:
        """调用 SiliconFlow API 生成图片并下载，遇到 429 自动重试。"""
        client = self._get_client()
        t0 = time.monotonic()

        for attempt in range(_MAX_RETRIES):
            resp = client.post(
                self.API_URL,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self._model,
                    "prompt": prompt,
                    "image_size": self._image_size,
                },
            )
            if resp.status_code == 429:
                delay = _RETRY_BASE_DELAY * (2 ** attempt)
                log.warning("SiliconFlow 429 限流，%ds 后重试 (%d/%d)", delay, attempt + 1, _MAX_RETRIES)
                time.sleep(delay)
                continue
            resp.raise_for_status()
            break
        else:
            resp.raise_for_status()  # raise the last 429

        data = resp.json()
        image_url = data["images"][0]["url"]

        # 下载图片（URL 1小时有效）
        img_resp = client.get(image_url)
        img_resp.raise_for_status()
        image = Image.open(io.BytesIO(img_resp.content))

        latency_ms = (time.monotonic() - t0) * 1000.0
        try:
            record_media_usage(
                category="image",
                provider="siliconflow",
                model=self._model,
                units=1.0,
                cost_usd=0.0,
                latency_ms=latency_ms,
                stage="imagegen_t2i",
            )
        except Exception:
            pass

        log.debug("SiliconFlow 生成图片: %dx%d", image.width, image.height)
        return image

    def generate_with_reference(
        self,
        prompt: str,
        reference_image: Path | str | None = None,
        *,
        reference_strength: float = 0.65,
    ) -> tuple[Image.Image, bool]:
        """调用 SiliconFlow I2I 接口携带角色参考图生图，不支持时自动回退文生图。"""
        if reference_image is None:
            return self.generate(prompt), False
        ref_path = Path(reference_image)
        if not ref_path.is_file():
            return self.generate(prompt), False

        data_uri = encode_reference_image_data_uri(ref_path)
        client = self._get_client()
        t0 = time.monotonic()

        for attempt in range(_MAX_RETRIES):
            resp = client.post(
                self.API_URL,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self._i2i_model,
                    "prompt": prompt,
                    "image_size": self._image_size,
                    "image": data_uri,
                    "batch_size": 1,
                },
            )
            if resp.status_code == 429:
                delay = _RETRY_BASE_DELAY * (2 ** attempt)
                log.warning(
                    "SiliconFlow I2I 429 限流，%ds 后重试 (%d/%d)",
                    delay,
                    attempt + 1,
                    _MAX_RETRIES,
                )
                time.sleep(delay)
                continue
            if resp.status_code in (400, 422):
                log.warning(
                    "SiliconFlow I2I 模型 %s 不支持参考图参数 (HTTP %d)，回退至文生图 T2I",
                    self._i2i_model,
                    resp.status_code,
                )
                return self.generate(prompt), False
            resp.raise_for_status()
            break
        else:
            resp.raise_for_status()  # raise the last 429

        data = resp.json()
        image_url = data["images"][0]["url"]

        img_resp = client.get(image_url)
        img_resp.raise_for_status()
        image = Image.open(io.BytesIO(img_resp.content))

        latency_ms = (time.monotonic() - t0) * 1000.0
        try:
            record_media_usage(
                category="image",
                provider="siliconflow",
                model=self._i2i_model,
                units=1.0,
                cost_usd=0.0,
                latency_ms=latency_ms,
                stage="imagegen_i2i",
            )
        except Exception:
            pass

        log.debug("SiliconFlow 参考图生图完成: %dx%d", image.width, image.height)
        return image, True
