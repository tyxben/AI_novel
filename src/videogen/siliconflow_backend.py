"""SiliconFlow Wan2.1 图生视频 / 文生视频后端。

异步流程：
1. POST {base_url}/video/submit -> {"requestId": "..."}
2. POST {base_url}/video/status {"requestId": "..."} -> {"status": "Succeed"|"Failed"|"InQueue"|"InProgress", "results": {"videos": [{"url": "..."}]}}
3. 通过 BaseVideoBackend 安全下载视频到本地文件并记录 videogen 成本指标。
"""

from __future__ import annotations

import base64
import logging
import os
from pathlib import Path
from typing import Any

from src.tts.custom_voice_provider import validate_tts_endpoint_url
from src.utils.api_keys import get_api_key
from src.videogen.base_backend import BaseVideoBackend

log = logging.getLogger("novel")

_EXT_TO_MIME_SUBTYPE: dict[str, str] = {
    "png": "png",
    "jpg": "jpeg",
    "jpeg": "jpeg",
    "webp": "webp",
    "gif": "gif",
    "bmp": "bmp",
}


class SiliconFlowVideoBackend(BaseVideoBackend):
    """基于 SiliconFlow Wan2.1 API 的云端 I2V/T2V 视频生成后端。"""

    PROVIDER_NAME = "siliconflow"
    DEFAULT_BASE_URL = "https://api.siliconflow.cn/v1"
    DEFAULT_I2V_MODEL = "Wan-AI/Wan2.1-I2V-14B-720P"
    DEFAULT_T2V_MODEL = "Wan-AI/Wan2.1-T2V-14B"
    DEFAULT_IMAGE_SIZE = "720x1280"

    def __init__(self, config: dict) -> None:
        super().__init__(config)
        api_key = (
            config.get("api_key")
            or get_api_key("SILICONFLOW_API_KEY")
            or os.environ.get("SILICONFLOW_API_KEY", "")
        )
        if not api_key or not str(api_key).strip():
            raise ValueError(
                "缺少 SILICONFLOW_API_KEY，请在设置页或环境变量中配置 SiliconFlow API Key。"
            )
        self._api_key: str = str(api_key).strip()

        raw_base_url = str(config.get("base_url") or self.DEFAULT_BASE_URL).strip()
        self._base_url: str = validate_tts_endpoint_url(raw_base_url).rstrip("/")

        self._model: str = (
            str(config.get("model") or self.DEFAULT_I2V_MODEL).strip()
            or self.DEFAULT_I2V_MODEL
        )
        self._model_name = self._model
        self._image_size: str = (
            str(config.get("image_size") or self.DEFAULT_IMAGE_SIZE).strip()
            or self.DEFAULT_IMAGE_SIZE
        )

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _parse_image_size(image_size: str) -> tuple[int, int]:
        raw = str(image_size or "").strip().lower().replace("*", "x")
        if "x" in raw:
            parts = raw.split("x", 1)
            try:
                w, h = int(parts[0].strip()), int(parts[1].strip())
                if w > 0 and h > 0:
                    return w, h
            except (TypeError, ValueError):
                pass
        return 720, 1280

    # ------------------------------------------------------------------
    # BaseVideoBackend 必需实现
    # ------------------------------------------------------------------

    def _submit_task(
        self, prompt: str, image_path: Path | None, duration: float
    ) -> str:
        """提交视频生成任务至 SiliconFlow ``/video/submit``。"""
        del duration  # SiliconFlow Wan2.1 按模型默认时长生成
        img_p: Path | None = None
        if image_path is not None:
            img_p = Path(image_path)
            if not img_p.is_file():
                raise FileNotFoundError(f"首帧图片不存在: {image_path}")
        has_image = img_p is not None

        effective_model = self._model
        if image_path is None and "I2V" in effective_model.upper():
            effective_model = self.DEFAULT_T2V_MODEL
        self._model_name = effective_model

        payload: dict[str, Any] = {
            "model": effective_model,
            "prompt": prompt,
            "image_size": self._image_size,
        }

        if has_image and img_p is not None:
            raw_ext = img_p.suffix.lower().lstrip(".")
            mime_sub = _EXT_TO_MIME_SUBTYPE.get(raw_ext, "png")
            b64_str = base64.b64encode(img_p.read_bytes()).decode("ascii")
            payload["image"] = f"data:image/{mime_sub};base64,{b64_str}"

        client = self._get_client()
        resp = client.post(
            f"{self._base_url}/video/submit",
            headers=self._auth_headers(),
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()

        request_id = str(data.get("requestId") or data.get("request_id") or "").strip()
        if not request_id:
            raise RuntimeError(f"SiliconFlow API 未返回 requestId: {data}")

        log.debug(
            "SiliconFlow 视频任务已提交: requestId=%s, model=%s, image_size=%s, has_image=%s",
            request_id,
            effective_model,
            self._image_size,
            has_image,
        )
        return request_id

    def _query_task(self, task_id: str) -> dict:
        """查询 SiliconFlow 视频任务状态 ``POST /video/status``。"""
        client = self._get_client()
        resp = client.post(
            f"{self._base_url}/video/status",
            headers=self._auth_headers(),
            json={"requestId": task_id},
        )
        resp.raise_for_status()
        data = resp.json()

        raw_status = str(data.get("status") or "").strip()
        if raw_status == "Succeed":
            state = "completed"
        elif raw_status == "Failed":
            state = "failed"
        else:
            state = "processing"

        error_msg = ""
        if state == "failed":
            error_msg = str(
                data.get("reason")
                or data.get("error")
                or data.get("message")
                or "unknown error"
            )

        return {
            "state": state,
            "results": data.get("results"),
            "error": error_msg,
            "raw": data,
        }

    def _get_video_url(self, task_result: dict) -> str:
        """从 ``results.videos[0].url`` 提取视频下载 URL。"""
        results = task_result.get("results")
        videos = results.get("videos") if isinstance(results, dict) else None
        if not isinstance(videos, list) or not videos:
            raise RuntimeError(f"SiliconFlow 任务结果中无视频: {task_result}")

        first = videos[0]
        url = str(first.get("url") or "").strip() if isinstance(first, dict) else ""
        if not url:
            raise RuntimeError(f"SiliconFlow 视频条目中无 URL: {first}")
        return url

    def _get_video_metadata(self, task_result: dict) -> dict:
        """解析 ``image_size`` 与可选时长信息。"""
        width, height = self._parse_image_size(self._image_size)
        duration = 5.0
        results = task_result.get("results")
        if isinstance(results, dict):
            videos = results.get("videos")
            if isinstance(videos, list) and videos and isinstance(videos[0], dict):
                raw_dur = videos[0].get("duration")
                if raw_dur is not None:
                    try:
                        parsed = float(raw_dur)
                        if parsed > 0:
                            duration = parsed
                    except (TypeError, ValueError):
                        pass
        return {
            "duration": duration,
            "width": width,
            "height": height,
        }


__all__ = ["SiliconFlowVideoBackend"]
