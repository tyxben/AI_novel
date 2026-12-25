"""v4.7 I2V Climax Motion Shot Engine 离线单元测试与集成验证。

覆盖范围：
1. SiliconFlow Wan2.1 I2V/T2V 后端：提交/轮询/下载、Base64 首帧编码、无图自动降级 T2V、
   SSRF 拦截、200MB 下载体积上限与原子落盘、缺失 API Key 报错、工厂注册与后端状态查询。
2. BaseVideoBackend.generate() 自动上报 ``category="video"`` 成本指标至 UsageTracker。
3. storyboard_renderer：单镜 I2V 缓存命中（$0 复用且不受新生成配额限制）、提示词变更缓存失效、
   单章镜头数上限熔断、单章美元预算熔断、恶意 i2v_clip_path 路径穿越拦截。
4. API 路由（video_backends 状态、非法 video_backend 400、PUT 校验 i2v_clip_path）、
   TaskQueue Worker、MCP 工具与 CLI 参数全链路贯通。
"""

from __future__ import annotations

import base64
import json
import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from main import cli
from src.api import helpers as api_helpers
from src.api.storyboard_routes import router as storyboard_router
from src.task_queue.models import TaskType
from src.task_queue.workers import _dispatch
from src.tts.audio_drama import DramaLine
from src.utils.api_keys import clear_thread_keys, set_thread_keys
from src.utils.usage_tracker import (
    get_analytics_summary,
    get_usage_db_path,
    set_usage_db_path,
)
from src.video.novel_to_storyboard import (
    ChapterStoryboard,
    StoryboardShot,
    load_storyboard,
    resolve_safe_shot_clip_path,
    save_storyboard,
)
from src.video.storyboard_renderer import (
    compute_shot_i2v_cache_key,
    render_storyboard_to_video,
    shot_i2v_clip_path,
)
from src.videogen import base_backend as base_backend_mod
from src.videogen.siliconflow_backend import SiliconFlowVideoBackend
from src.videogen.video_generator import (
    ESTIMATED_I2V_COST_PER_SHOT_USD,
    SUPPORTED_VIDEO_BACKENDS,
    VideoResult,
    build_videogen_config,
    create_video_generator,
    get_video_backends_status,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


# ---------------------------------------------------------------------------
# Offline Helpers
# ---------------------------------------------------------------------------


def _make_mock_response(
    *,
    status_code: int = 200,
    json_data: dict[str, Any] | None = None,
    content: bytes = b"",
    headers: dict[str, str] | None = None,
) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value=json_data or {})
    resp.content = content
    resp.headers = headers or {}
    return resp


def _write_sine_wav(
    path: Path,
    duration_sec: float = 0.3,
    freq_hz: float = 420.0,
    sample_rate: int = 16000,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, int(sample_rate * duration_sec))
    frames = bytearray()
    for i in range(n_frames):
        sample = int(8000 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
        frames.extend(struct.pack("<h", sample))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


def _fake_tts_fn(line: DramaLine, seg_path: Path) -> None:
    _write_sine_wav(seg_path, duration_sec=0.3, freq_hz=440.0)


class _FakeI2VGenerator:
    """用 ffmpeg 本地生成极短 MP4 片段，模拟带单价标注的云端 I2V 后端。"""

    def __init__(
        self,
        out_dir: Path,
        *,
        provider_name: str = "siliconflow",
        unit_cost_usd: float = 0.14,
    ) -> None:
        self.out_dir = out_dir
        self._provider_name = provider_name
        self._unit_cost_usd = unit_cost_usd
        self.calls: list[dict[str, Any]] = []

    def generate(
        self,
        prompt: str,
        image_path: Path | None = None,
        duration: float = 2.0,
    ) -> VideoResult:
        self.calls.append(
            {"prompt": prompt, "image_path": image_path, "duration": duration}
        )
        out = self.out_dir / f"gen_clip_{len(self.calls)}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=0x1e3a5f:s=180x320:r=8:d=0.6",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(out),
            ],
            check=True,
        )
        return VideoResult(video_path=out, duration=0.6, width=180, height=320)


def _create_novel_with_climax_shots(tmp_path: Path, ai_shot_count: int = 1) -> Path:
    novel_dir = tmp_path / "workspace" / "novels" / "novel_i2v_test"
    (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)
    (novel_dir / "storyboards").mkdir(parents=True, exist_ok=True)

    novel_data = {
        "novel_id": "novel_i2v_test",
        "title": "霜刃燃天",
        "genre": "仙侠",
        "characters": [
            {"name": "林尘", "gender": "男", "age": 22, "role": "主角"},
        ],
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (novel_dir / "chapters" / "chapter_001.txt").write_text(
        "林尘挥剑斩破雷云，剑气纵横百丈！",
        encoding="utf-8",
    )

    shots: list[StoryboardShot] = []
    for idx in range(1, ai_shot_count + 1):
        img_path = novel_dir / "storyboards" / f"chapter_001_shot_{idx:02d}.png"
        Image.new("RGB", (180, 320), color=(20 * idx, 50, 90)).save(
            img_path, format="PNG"
        )
        shots.append(
            StoryboardShot(
                shot_id=idx,
                narration=f"第{idx}镜高潮剑气轰鸣，雷霆撕裂长夜！",
                visual_prompt=f"国风仙侠高潮动作第{idx}镜，剑气炸裂雷云",
                camera="低机位仰拍",
                characters_in_shot=["林尘"],
                asset_mode="ai_video",
                duration_sec=2.0,
                image_path=str(img_path),
            )
        )

    sb = ChapterStoryboard(
        novel_id="novel_i2v_test",
        chapter_number=1,
        title="剑破雷云",
        style="国风仙侠电影感",
        shots=shots,
    )
    save_storyboard(novel_dir, sb)
    return novel_dir


# ---------------------------------------------------------------------------
# 1. SiliconFlow Wan2.1 Backend & Registry
# ---------------------------------------------------------------------------


class TestSiliconFlowVideoBackend:
    """SiliconFlow Wan2.1 I2V/T2V 后端与安全下载测试。"""

    def test_missing_api_key_raises_value_error(self, monkeypatch):
        monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
        clear_thread_keys()
        with pytest.raises(ValueError, match="SILICONFLOW_API_KEY"):
            SiliconFlowVideoBackend({})

    def test_malicious_base_url_blocked(self):
        with pytest.raises(ValueError):
            SiliconFlowVideoBackend(
                {
                    "api_key": "sf-test-key",
                    "base_url": "http://169.254.169.254/latest/meta-data",
                }
            )

    def test_factory_and_backends_status_never_leak_keys(self, monkeypatch):
        for env_name in (
            "SILICONFLOW_API_KEY",
            "KLING_API_KEY",
            "JIMENG_API_KEY",
            "SEEDANCE_API_KEY",
            "MINIMAX_API_KEY",
            "OPENAI_API_KEY",
        ):
            monkeypatch.delenv(env_name, raising=False)
        clear_thread_keys()

        assert SUPPORTED_VIDEO_BACKENDS == (
            "siliconflow",
            "kling",
            "seedance",
            "minimax",
            "sora",
        )
        assert ESTIMATED_I2V_COST_PER_SHOT_USD["siliconflow"] == pytest.approx(0.14)

        gen = create_video_generator(
            {"backend": "siliconflow", "api_key": "sf-factory-secret"}
        )
        assert isinstance(gen, SiliconFlowVideoBackend)
        assert gen._provider_name == "siliconflow"
        assert gen._unit_cost_usd == pytest.approx(0.14)

        set_thread_keys({"SILICONFLOW_API_KEY": "sf-thread-secret-999"})
        try:
            statuses = get_video_backends_status()
        finally:
            clear_thread_keys()

        assert [s["id"] for s in statuses] == list(SUPPORTED_VIDEO_BACKENDS)
        by_id = {s["id"]: s for s in statuses}
        assert by_id["siliconflow"]["configured"] is True
        assert by_id["siliconflow"]["unit_cost_usd"] == pytest.approx(0.14)
        assert by_id["kling"]["configured"] is False
        serialized = json.dumps(statuses, ensure_ascii=False)
        assert "sf-thread-secret-999" not in serialized

    def test_i2v_submit_poll_download_base64_image(self, tmp_path: Path):
        img_file = tmp_path / "keyframe.png"
        Image.new("RGB", (64, 64), color=(120, 30, 30)).save(img_file, format="PNG")
        expected_b64 = base64.b64encode(img_file.read_bytes()).decode("ascii")

        backend = SiliconFlowVideoBackend(
            {
                "api_key": "sf-live-key",
                "output_dir": str(tmp_path / "out"),
                "poll_interval": 0,
                "poll_timeout": 10,
            }
        )
        mock_client = MagicMock()
        mock_client.post = MagicMock(
            side_effect=[
                _make_mock_response(json_data={"requestId": "req-sf-001"}),
                _make_mock_response(json_data={"status": "InProgress"}),
                _make_mock_response(
                    json_data={
                        "status": "Succeed",
                        "results": {
                            "videos": [
                                {
                                    "url": "https://cdn.siliconflow.cn/videos/req-sf-001.mp4",
                                    "duration": 5.0,
                                }
                            ]
                        },
                    }
                ),
            ]
        )
        mock_client.get = MagicMock(
            return_value=_make_mock_response(content=b"\x00\x00\x00\x18ftypmp42sf-video")
        )
        backend._client = mock_client

        with patch("time.sleep"):
            result = backend.generate(
                "剑光斩破长夜", image_path=img_file, duration=5.0
            )

        assert result.video_path == tmp_path / "out" / "req-sf-001.mp4"
        assert result.video_path.read_bytes() == b"\x00\x00\x00\x18ftypmp42sf-video"
        assert result.width == 720
        assert result.height == 1280
        assert result.duration == pytest.approx(5.0)

        submit_call = mock_client.post.call_args_list[0]
        assert submit_call.args[0] == "https://api.siliconflow.cn/v1/video/submit"
        submit_payload = submit_call.kwargs["json"]
        assert submit_payload["model"] == "Wan-AI/Wan2.1-I2V-14B-720P"
        assert submit_payload["image_size"] == "720x1280"
        assert submit_payload["image"] == f"data:image/png;base64,{expected_b64}"

        status_call = mock_client.post.call_args_list[1]
        assert status_call.args[0] == "https://api.siliconflow.cn/v1/video/status"
        assert status_call.kwargs["json"] == {"requestId": "req-sf-001"}

    def test_t2v_auto_fallback_when_no_image(self, tmp_path: Path):
        backend = SiliconFlowVideoBackend(
            {
                "api_key": "sf-t2v-key",
                "output_dir": str(tmp_path / "out"),
                "poll_interval": 0,
            }
        )
        mock_client = MagicMock()
        mock_client.post = MagicMock(
            return_value=_make_mock_response(json_data={"requestId": "req-t2v-01"})
        )
        backend._client = mock_client

        task_id = backend._submit_task("雪山孤剑客", image_path=None, duration=5.0)
        assert task_id == "req-t2v-01"
        payload = mock_client.post.call_args.kwargs["json"]
        assert payload["model"] == "Wan-AI/Wan2.1-T2V-14B"
        assert "image" not in payload

        # 用户显式传入自定义 T2V 模型时保持原样
        custom_backend = SiliconFlowVideoBackend(
            {
                "api_key": "sf-t2v-key",
                "model": "Wan-AI/Wan2.1-T2V-14B-Turbo",
            }
        )
        custom_backend._client = mock_client
        custom_backend._submit_task("雪山孤剑客", image_path=None, duration=5.0)
        custom_payload = mock_client.post.call_args.kwargs["json"]
        assert custom_payload["model"] == "Wan-AI/Wan2.1-T2V-14B-Turbo"

    def test_ssrf_blocked_on_malicious_download_url(self, tmp_path: Path):
        backend = SiliconFlowVideoBackend(
            {"api_key": "sf-key", "output_dir": str(tmp_path / "out")}
        )
        mock_client = MagicMock()
        backend._client = mock_client

        for bad_url in (
            "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "file:///etc/passwd",
        ):
            out = tmp_path / "out" / "evil.mp4"
            with pytest.raises(ValueError):
                backend._download_video(bad_url, out)
            assert not out.exists()

        mock_client.get.assert_not_called()

    def test_download_size_cap_enforced_and_atomic(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(base_backend_mod, "MAX_VIDEO_DOWNLOAD_BYTES", 16)
        backend = SiliconFlowVideoBackend(
            {"api_key": "sf-key", "output_dir": str(tmp_path / "out")}
        )
        mock_client = MagicMock()
        mock_client.get = MagicMock(
            return_value=_make_mock_response(content=b"x" * 32)
        )
        backend._client = mock_client

        out = tmp_path / "out" / "oversized.mp4"
        with pytest.raises(ValueError, match="上限"):
            backend._download_video("https://cdn.example.com/big.mp4", out)
        assert not out.exists()
        assert list((tmp_path / "out").glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# 2. UsageTracker Integration (category="video")
# ---------------------------------------------------------------------------


class TestVideogenUsageTracking:
    """验证 BaseVideoBackend.generate() 自动记录 video 成本至 SQLite UsageTracker 且不破坏 DB 隔离。"""

    def test_generate_logs_video_usage_event_and_preserves_db_path(
        self, tmp_path: Path
    ):
        prev_db = get_usage_db_path()
        usage_db = tmp_path / "usage_v47.db"
        set_usage_db_path(usage_db)
        try:
            img_file = tmp_path / "frame.png"
            Image.new("RGB", (32, 32), color=(10, 20, 30)).save(img_file, format="PNG")

            backend = SiliconFlowVideoBackend(
                {
                    "backend": "siliconflow",
                    "api_key": "sf-usage-key",
                    "project_id": "novel_usage_47",
                    "output_dir": str(tmp_path / "vid"),
                    "poll_interval": 0,
                }
            )
            mock_client = MagicMock()
            mock_client.post = MagicMock(
                side_effect=[
                    _make_mock_response(json_data={"requestId": "req-usage-1"}),
                    _make_mock_response(
                        json_data={
                            "status": "Succeed",
                            "results": {
                                "videos": [
                                    {
                                        "url": "https://cdn.siliconflow.cn/v/usage1.mp4",
                                        "duration": 5.0,
                                    }
                                ]
                            },
                        }
                    ),
                ]
            )
            mock_client.get = MagicMock(
                return_value=_make_mock_response(content=b"mp4-bytes")
            )
            backend._client = mock_client

            with patch("time.sleep"):
                backend.generate("御剑飞天", image_path=img_file, duration=5.0)

            summary = get_analytics_summary(days=7, project_id="novel_usage_47")
            assert summary["totals"]["total_calls"] == 1
            assert summary["totals"]["video_calls"] == 1
            assert summary["totals"]["total_cost_usd"] == pytest.approx(0.14)
            by_cat = {c["category"]: c for c in summary["by_category"]}
            assert "video" in by_cat
            assert by_cat["video"]["calls"] == 1
            assert by_cat["video"]["cost_usd"] == pytest.approx(0.14)

            evt = summary["recent_events"][0]
            assert evt["category"] == "video"
            assert evt["provider"] == "siliconflow"
            assert evt["model"] == "Wan-AI/Wan2.1-I2V-14B-720P"
            assert evt["stage"] == "storyboard_i2v"
            assert evt["meta"]["has_image"] is True
        finally:
            set_usage_db_path(prev_db)

        assert get_usage_db_path() == prev_db


# ---------------------------------------------------------------------------
# 3. Per-Shot I2V Caching & Budget Circuit Breakers
# ---------------------------------------------------------------------------


class TestStoryboardI2VCachingAndCircuitBreakers:
    """单镜 I2V 缓存命中/失效、镜头数/预算双熔断与安全路径隔离测试。"""

    def test_cache_key_stability_and_invalidation(self, tmp_path: Path):
        img_a = tmp_path / "a.png"
        img_b = tmp_path / "b.png"
        Image.new("RGB", (16, 16), color=(1, 2, 3)).save(img_a, format="PNG")
        Image.new("RGB", (16, 16), color=(9, 8, 7)).save(img_b, format="PNG")

        k1 = compute_shot_i2v_cache_key("剑气  横扫", img_a, "siliconflow", 4.0)
        k2 = compute_shot_i2v_cache_key(" 剑气 横扫 ", img_a, "SiliconFlow", 4.04)
        assert len(k1) == 16
        assert k1 == k2

        # 提示词 / 图片 / 后端 / 时长任一变更均导致缓存失效
        assert compute_shot_i2v_cache_key("剑气纵横", img_a, "siliconflow", 4.0) != k1
        assert compute_shot_i2v_cache_key("剑气 横扫", img_b, "siliconflow", 4.0) != k1
        assert compute_shot_i2v_cache_key("剑气 横扫", img_a, "kling", 4.0) != k1
        assert compute_shot_i2v_cache_key("剑气 横扫", img_a, "siliconflow", 5.0) != k1

    def test_safe_clip_path_rejects_traversal_and_bad_extension(self, tmp_path: Path):
        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=1)
        for bad in (
            "/etc/passwd",
            "../../novel.json",
            "storyboards/../../etc/passwd",
            "storyboards/not_a_video.txt",
        ):
            with pytest.raises(ValueError):
                resolve_safe_shot_clip_path(bad, novel_dir)

        good = resolve_safe_shot_clip_path(
            "storyboards/chapter_001_shot_01_i2v.mp4", novel_dir
        )
        assert good == shot_i2v_clip_path(novel_dir, 1, 1).resolve()

    @pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
    def test_per_shot_i2v_cache_hit_and_invalidation_on_prompt_change(
        self, tmp_path: Path
    ):
        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=1)
        fake_gen = _FakeI2VGenerator(tmp_path / "gen_tmp")

        # 第 1 次渲染：付费生成 1 个 I2V 片段并写入缓存
        r1 = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=False,
            use_ai_video=True,
            video_backend="siliconflow",
            video_gen=fake_gen,
            tts_fn=_fake_tts_fn,
            resolution=(180, 320),
            fps=8,
            transition="none",
        )
        assert len(fake_gen.calls) == 1
        assert r1["ai_video_shots"] == 1
        assert r1["ai_video_generated"] == 1
        assert r1["ai_video_cached_hits"] == 0
        assert r1["ai_video_budget_skipped"] == 0
        assert r1["estimated_ai_video_cost_usd"] == pytest.approx(0.14)
        assert r1["video_backend"] == "siliconflow"

        cached_file = shot_i2v_clip_path(novel_dir, 1, 1)
        assert cached_file.is_file() and cached_file.stat().st_size > 0
        sb1 = load_storyboard(novel_dir, 1)
        assert sb1 is not None
        assert sb1.shots[0].i2v_clip_path == f"storyboards/{cached_file.name}"
        first_key = sb1.shots[0].i2v_cache_key
        assert first_key and len(first_key) == 16

        # 第 2 次渲染（即使 max_ai_video_shots=0）：命中缓存，$0 费用且不调用生成
        r2 = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=False,
            use_ai_video=True,
            video_backend="siliconflow",
            max_ai_video_shots=0,
            reuse_cached_i2v=True,
            video_gen=fake_gen,
            tts_fn=_fake_tts_fn,
            resolution=(180, 320),
            fps=8,
            transition="none",
        )
        assert len(fake_gen.calls) == 1
        assert r2["ai_video_shots"] == 1
        assert r2["ai_video_cached_hits"] == 1
        assert r2["ai_video_generated"] == 0
        assert r2["estimated_ai_video_cost_usd"] == 0.0

        # 修改该镜提示词 -> 缓存失效，重新生成
        sb1.shots[0].visual_prompt = "全新的紫霄神雷劈落雪峰镜头"
        save_storyboard(novel_dir, sb1)
        r3 = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=False,
            use_ai_video=True,
            video_backend="siliconflow",
            video_gen=fake_gen,
            tts_fn=_fake_tts_fn,
            resolution=(180, 320),
            fps=8,
            transition="none",
        )
        assert len(fake_gen.calls) == 2
        assert r3["ai_video_generated"] == 1
        assert r3["ai_video_cached_hits"] == 0
        sb3 = load_storyboard(novel_dir, 1)
        assert sb3 is not None
        assert sb3.shots[0].i2v_cache_key != first_key

    @pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
    def test_shot_count_circuit_breaker_downgrades_excess_to_ken_burns(
        self, tmp_path: Path
    ):
        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=4)
        fake_gen = _FakeI2VGenerator(tmp_path / "gen_tmp")

        res = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=False,
            use_ai_video=True,
            video_backend="siliconflow",
            max_ai_video_shots=2,
            video_gen=fake_gen,
            tts_fn=_fake_tts_fn,
            resolution=(180, 320),
            fps=8,
            transition="none",
        )
        assert len(fake_gen.calls) == 2
        assert res["ai_video_generated"] == 2
        assert res["ai_video_shots"] == 2
        assert res["ai_video_budget_skipped"] == 2
        assert res["static_shots"] == 2
        assert res["estimated_ai_video_cost_usd"] == pytest.approx(0.28)

    @pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
    def test_usd_budget_circuit_breaker_enforced(self, tmp_path: Path):
        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=4)
        fake_gen = _FakeI2VGenerator(
            tmp_path / "gen_tmp", provider_name="siliconflow", unit_cost_usd=0.14
        )

        res = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=False,
            use_ai_video=True,
            video_backend="siliconflow",
            max_ai_video_shots=10,
            max_ai_video_budget_usd=0.30,
            video_gen=fake_gen,
            tts_fn=_fake_tts_fn,
            resolution=(180, 320),
            fps=8,
            transition="none",
        )
        assert len(fake_gen.calls) == 2
        assert res["ai_video_generated"] == 2
        assert res["ai_video_budget_skipped"] == 2
        assert res["static_shots"] == 2
        assert res["estimated_ai_video_cost_usd"] == pytest.approx(0.28)

    @pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
    def test_tampered_i2v_clip_path_ignored_safely_during_render(self, tmp_path: Path):
        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=1)
        sb = load_storyboard(novel_dir, 1)
        assert sb is not None
        sb.shots[0].i2v_clip_path = "../../etc/passwd"
        sb.shots[0].i2v_cache_key = None
        save_storyboard(novel_dir, sb)

        res = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=False,
            use_ai_video=True,
            max_ai_video_shots=0,
            video_gen=None,
            tts_fn=_fake_tts_fn,
            resolution=(180, 320),
            fps=8,
            transition="none",
        )
        assert res["ai_video_cached_hits"] == 0
        assert res["ai_video_shots"] == 0
        assert res["static_shots"] == 1


# ---------------------------------------------------------------------------
# 4. API Routes, Task Worker, MCP & CLI Wiring
# ---------------------------------------------------------------------------


class TestV47ApiWorkerMcpCliWiring:
    """API 路由、Worker、MCP 工具与 CLI 的 v4.7 I2V 参数贯通测试。"""

    @pytest.fixture
    def api_client(self, tmp_path: Path):
        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=2)
        workspace_root = novel_dir.parent.parent
        prev_ws = api_helpers.get_workspace()
        api_helpers.set_workspace(str(workspace_root))
        app = FastAPI()
        app.include_router(storyboard_router)
        try:
            yield TestClient(app), novel_dir
        finally:
            api_helpers.set_workspace(prev_ws)

    def test_get_storyboard_returns_video_backends_metadata(
        self, api_client, monkeypatch
    ):
        client, _ = api_client
        monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
        clear_thread_keys()

        r = client.get(
            "/api/novels/novel_i2v_test/chapters/1/storyboard",
            headers={"X-Api-Keys": json.dumps({"SILICONFLOW_API_KEY": "sf-hdr-secret"})},
        )
        assert r.status_code == 200
        body = r.json()
        assert "video_backends" in body
        backends = {b["id"]: b for b in body["video_backends"]}
        assert set(backends.keys()) == set(SUPPORTED_VIDEO_BACKENDS)
        assert backends["siliconflow"]["configured"] is True
        assert backends["siliconflow"]["unit_cost_usd"] == pytest.approx(0.14)
        assert "sf-hdr-secret" not in r.text

    def test_invalid_video_backend_returns_400(self, api_client):
        client, _ = api_client
        for async_mode in (False, True):
            r_render = client.post(
                "/api/novels/novel_i2v_test/chapters/1/storyboard/render",
                json={
                    "use_ai_video": True,
                    "video_backend": "unknown_video_engine",
                    "async_mode": async_mode,
                },
            )
            assert r_render.status_code == 400

            r_auto = client.post(
                "/api/novels/novel_i2v_test/chapters/1/storyboard/auto-produce",
                json={
                    "use_ai_video": True,
                    "video_backend": "unknown_video_engine",
                    "async_mode": async_mode,
                },
            )
            assert r_auto.status_code == 400

    def test_put_storyboard_validates_i2v_clip_path(self, api_client):
        client, novel_dir = api_client
        sb = load_storyboard(novel_dir, 1)
        assert sb is not None

        bad = sb.model_dump()
        bad["shots"][0]["i2v_clip_path"] = "/etc/passwd"
        assert (
            client.put(
                "/api/novels/novel_i2v_test/chapters/1/storyboard",
                json={"storyboard": bad},
            ).status_code
            == 400
        )

        bad_rel = sb.model_dump()
        bad_rel["shots"][0]["i2v_clip_path"] = "../../evil.mp4"
        assert (
            client.put(
                "/api/novels/novel_i2v_test/chapters/1/storyboard",
                json={"storyboard": bad_rel},
            ).status_code
            == 400
        )

        good = sb.model_dump()
        good["shots"][0]["i2v_clip_path"] = "storyboards/chapter_001_shot_01_i2v.mp4"
        r_ok = client.put(
            "/api/novels/novel_i2v_test/chapters/1/storyboard",
            json={"storyboard": good},
        )
        assert r_ok.status_code == 200
        assert (
            r_ok.json()["storyboard"]["shots"][0]["i2v_clip_path"]
            == "storyboards/chapter_001_shot_01_i2v.mp4"
        )

    def test_async_routes_and_workers_forward_i2v_params(self, api_client):
        client, novel_dir = api_client

        with patch(
            "src.api.storyboard_routes.submit_to_queue", return_value="task-v47-1"
        ) as mock_submit:
            r = client.post(
                "/api/novels/novel_i2v_test/chapters/1/storyboard/render",
                json={
                    "use_ai_video": True,
                    "video_backend": "siliconflow",
                    "max_ai_video_shots": 2,
                    "max_ai_video_budget_usd": 0.5,
                    "reuse_cached_i2v": False,
                    "async_mode": True,
                },
            )
        assert r.status_code == 200
        params = mock_submit.call_args.args[1]
        assert params["video_backend"] == "siliconflow"
        assert params["max_ai_video_shots"] == 2
        assert params["max_ai_video_budget_usd"] == pytest.approx(0.5)
        assert params["reuse_cached_i2v"] is False

        with (
            patch(
                "src.video.d1_vision_qc.load_default_decision_gate",
                return_value=None,
            ),
            patch(
                "src.video.storyboard_renderer.render_storyboard_to_video",
                return_value={"video_path": "v.mp4", "srt_path": "s.srt"},
            ) as mock_render,
        ):
            _dispatch(
                TaskType.storyboard_render,
                {
                    "novel_id": "novel_i2v_test",
                    "chapter_number": 1,
                    "use_ai_video": True,
                    "video_backend": "siliconflow",
                    "max_ai_video_shots": 2,
                    "max_ai_video_budget_usd": 0.45,
                    "reuse_cached_i2v": False,
                },
                lambda _p, _m="": None,
            )
        kw = mock_render.call_args.kwargs
        assert kw["video_backend"] == "siliconflow"
        assert kw["max_ai_video_shots"] == 2
        assert kw["max_ai_video_budget_usd"] == pytest.approx(0.45)
        assert kw["reuse_cached_i2v"] is False

        with patch(
            "src.video.storyboard_auto_producer.auto_produce_chapter_storyboard",
            return_value={"status": "ok"},
        ) as mock_auto:
            _dispatch(
                TaskType.storyboard_auto_produce,
                {
                    "novel_id": "novel_i2v_test",
                    "chapter_number": 1,
                    "use_ai_video": True,
                    "video_backend": "kling",
                    "max_ai_video_shots": 4,
                    "max_ai_video_budget_usd": 1.2,
                    "reuse_cached_i2v": True,
                },
                lambda _p, _m="": None,
            )
        auto_kw = mock_auto.call_args.kwargs
        assert auto_kw["video_backend"] == "kling"
        assert auto_kw["max_ai_video_shots"] == 4
        assert auto_kw["max_ai_video_budget_usd"] == pytest.approx(1.2)
        assert auto_kw["reuse_cached_i2v"] is True

    def test_mcp_and_cli_forward_i2v_params(self, tmp_path: Path):
        import mcp_server

        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=1)
        fake_sb = MagicMock()
        fake_sb.novel_id = "novel_i2v_test"
        fake_sb.shots = [SimpleNamespace(shot_id=1, narration="剑破雷云")]
        fake_sb.model_dump.return_value = {
            "novel_id": "novel_i2v_test",
            "chapter_number": 1,
            "shots": [{"shot_id": 1, "narration": "剑破雷云"}],
        }

        with (
            patch.object(mcp_server, "_validate_project_path", return_value=novel_dir),
            patch(
                "src.video.novel_to_storyboard.generate_chapter_storyboard",
                return_value=fake_sb,
            ),
            patch(
                "src.video.storyboard_renderer.render_storyboard_to_video",
                return_value={"video_path": "v.mp4", "ai_video_shots": 1},
            ) as mock_mcp_render,
        ):
            res = mcp_server.novel_storyboard_build(
                str(novel_dir),
                chapter_number=1,
                render_video=True,
                use_ai_video=True,
                video_backend="siliconflow",
                max_ai_video_shots=2,
                reuse_cached_i2v=False,
            )
            assert res["status"] == "ok"
            kw = mock_mcp_render.call_args.kwargs
            assert kw["use_ai_video"] is True
            assert kw["video_backend"] == "siliconflow"
            assert kw["max_ai_video_shots"] == 2
            assert kw["reuse_cached_i2v"] is False

            bad = mcp_server.novel_storyboard_build(
                str(novel_dir), chapter_number=1, video_backend="bad_backend"
            )
            assert "error" in bad

        runner = CliRunner()
        with (
            patch(
                "src.video.novel_to_storyboard.generate_chapter_storyboard",
                return_value=fake_sb,
            ),
            patch(
                "src.video.storyboard_renderer.render_storyboard_to_video",
                return_value={"video_path": "v.mp4", "ai_video_shots": 1},
            ) as mock_cli_render,
        ):
            cli_res = runner.invoke(
                cli,
                [
                    "novel",
                    "storyboard",
                    str(novel_dir),
                    "--chapter",
                    "1",
                    "--render",
                    "--use-ai-video",
                    "--video-backend",
                    "siliconflow",
                    "--max-ai-video-shots",
                    "2",
                    "--no-reuse-cached-i2v",
                    "--json",
                ],
            )
        assert cli_res.exit_code == 0, cli_res.output
        cli_kw = mock_cli_render.call_args.kwargs
        assert cli_kw["use_ai_video"] is True
        assert cli_kw["video_backend"] == "siliconflow"
        assert cli_kw["max_ai_video_shots"] == 2
        assert cli_kw["reuse_cached_i2v"] is False


# ---------------------------------------------------------------------------
# 5. Pre-Commit v4.7.0 Security & Audit Regression Tests
# ---------------------------------------------------------------------------


class TestV47PreCommitSecurityAuditRegressions:
    """覆盖 v4.7.0 预提交安全审计全部 P0/P1/P2 修复点的专项回归测试。"""

    # --- P0-1: remote task_id path traversal sanitization & containment ---

    @pytest.mark.parametrize(
        "malicious_task_id,expected_filename",
        [
            ("../../escape", "escape.mp4"),
            ("/tmp/evil", "tmp_evil.mp4"),
            ("../../../..", "video.mp4"),
            ("task_123", "task_123.mp4"),
        ],
    )
    def test_p0_1_task_id_sanitized_and_contained_in_output_dir(
        self, tmp_path: Path, malicious_task_id: str, expected_filename: str
    ):
        out_dir = tmp_path / "safe_out"
        backend = SiliconFlowVideoBackend(
            {
                "api_key": "sf-p01-key",
                "output_dir": str(out_dir),
                "poll_interval": 0,
                "poll_timeout": 10,
            }
        )
        mock_client = MagicMock()
        mock_client.post = MagicMock(
            side_effect=[
                _make_mock_response(json_data={"requestId": malicious_task_id}),
                _make_mock_response(
                    json_data={
                        "status": "Succeed",
                        "results": {
                            "videos": [
                                {
                                    "url": "https://cdn.siliconflow.cn/v/safe.mp4",
                                    "duration": 5.0,
                                }
                            ]
                        },
                    }
                ),
            ]
        )
        mock_client.get = MagicMock(
            return_value=_make_mock_response(content=b"safe-mp4-bytes")
        )
        backend._client = mock_client

        with patch("time.sleep"):
            result = backend.generate("安全路径测试", image_path=None, duration=5.0)

        out_root = out_dir.resolve()
        assert result.video_path.resolve().is_relative_to(out_root)
        assert result.video_path.parent.resolve() == out_root
        assert result.video_path.name == expected_filename
        assert result.video_path.read_bytes() == b"safe-mp4-bytes"
        assert not (tmp_path / "escape.mp4").exists()

    # --- P0-2: cross-backend credential/model/base_url isolation ---

    def test_p0_2_build_videogen_config_strips_foreign_backend_keys(self):
        cfg = {
            "videogen": {
                "backend": "kling",
                "api_key": "kling-secret-key",
                "model": "kling-v2-6",
                "base_url": "https://api.klingai.com",
                "mode": "pro",
                "aspect_ratio": "9:16",
                "unit_cost_usd": 0.28,
                "poll_interval": 5,
                "siliconflow": {
                    "api_key": "sf-sub-key",
                    "model": "Wan-AI/Wan2.1-I2V-14B-720P",
                    "image_size": "720x1280",
                },
            }
        }

        switched = build_videogen_config(
            cfg,
            override_backend="siliconflow",
            project_id="novel_p02",
            output_dir="/tmp/i2v_tmp",
        )
        assert switched["backend"] == "siliconflow"
        assert switched["api_key"] == "sf-sub-key"
        assert switched["model"] == "Wan-AI/Wan2.1-I2V-14B-720P"
        assert switched["image_size"] == "720x1280"
        assert "base_url" not in switched
        assert "mode" not in switched
        assert "aspect_ratio" not in switched
        assert "unit_cost_usd" not in switched
        assert switched["poll_interval"] == 5
        assert switched["project_id"] == "novel_p02"
        assert switched["output_dir"] == "/tmp/i2v_tmp"

        # Switching to a backend without a sub-dict must NOT inherit Kling's keys
        switched_sora = build_videogen_config(cfg, override_backend="sora")
        assert switched_sora["backend"] == "sora"
        for stripped in (
            "api_key",
            "model",
            "base_url",
            "image_size",
            "size",
            "resolution",
            "mode",
            "aspect_ratio",
            "unit_cost_usd",
        ):
            assert stripped not in switched_sora

        # Keeping the same backend preserves top-level config intact
        same = build_videogen_config(cfg, override_backend="kling")
        assert same["backend"] == "kling"
        assert same["api_key"] == "kling-secret-key"
        assert same["model"] == "kling-v2-6"

    # --- P1-2: locally created VideoGenerator always closed in finally ---

    def test_p1_2_locally_created_video_gen_closed_on_error(self, tmp_path: Path):
        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=1)
        mock_gen = MagicMock()
        mock_gen._provider_name = "siliconflow"
        mock_gen._unit_cost_usd = 0.14

        # 1) storyboard_renderer closes owned video_gen even when rendering raises
        with (
            patch(
                "src.video.storyboard_renderer.shutil.which",
                return_value="/usr/bin/ffmpeg",
            ),
            patch("src.config_manager.load_config", return_value={"videogen": {}}),
            patch(
                "src.videogen.video_generator.create_video_generator",
                return_value=mock_gen,
            ),
            patch(
                "src.video.storyboard_renderer._render_storyboard_body",
                side_effect=RuntimeError("boom-render"),
            ),
        ):
            with pytest.raises(RuntimeError, match="boom-render"):
                render_storyboard_to_video(
                    novel_dir,
                    1,
                    use_ai_video=True,
                    max_ai_video_shots=2,
                )
        mock_gen.close.assert_called_once()

        # 2) Caller-injected video_gen must NOT be closed by storyboard_renderer
        injected_gen = MagicMock()
        injected_gen._provider_name = "siliconflow"
        with (
            patch(
                "src.video.storyboard_renderer.shutil.which",
                return_value="/usr/bin/ffmpeg",
            ),
            patch(
                "src.video.storyboard_renderer._render_storyboard_body",
                side_effect=RuntimeError("boom-injected"),
            ),
        ):
            with pytest.raises(RuntimeError, match="boom-injected"):
                render_storyboard_to_video(
                    novel_dir,
                    1,
                    use_ai_video=True,
                    video_gen=injected_gen,
                    max_ai_video_shots=2,
                )
        injected_gen.close.assert_not_called()

        # 3) Worker _run_storyboard_render closes owned video_gen even on error
        workspace_root = novel_dir.parent.parent
        prev_ws = api_helpers.get_workspace()
        api_helpers.set_workspace(str(workspace_root))
        worker_gen = MagicMock()
        try:
            with (
                patch("src.config_manager.load_config", return_value={"videogen": {}}),
                patch(
                    "src.videogen.video_generator.create_video_generator",
                    return_value=worker_gen,
                ),
                patch(
                    "src.video.d1_vision_qc.load_default_decision_gate",
                    return_value=None,
                ),
                patch(
                    "src.video.storyboard_renderer.render_storyboard_to_video",
                    side_effect=RuntimeError("boom-worker"),
                ),
            ):
                with pytest.raises(RuntimeError, match="boom-worker"):
                    _dispatch(
                        TaskType.storyboard_render,
                        {
                            "novel_id": "novel_i2v_test",
                            "chapter_number": 1,
                            "use_ai_video": True,
                            "video_backend": "siliconflow",
                            "max_ai_video_shots": 2,
                        },
                        lambda _p, _m="": None,
                    )
        finally:
            api_helpers.set_workspace(prev_ws)
        worker_gen.close.assert_called_once()

    # --- P1-4: download SSRF loopback/RFC1918 block + bounded redirect validation + Sora ---

    def test_p1_4_download_blocks_loopback_private_and_validates_redirects(
        self, tmp_path: Path
    ):
        backend = SiliconFlowVideoBackend(
            {"api_key": "sf-ssrf-key", "output_dir": str(tmp_path / "out")}
        )
        mock_client = MagicMock()
        backend._client = mock_client

        # Cloud backend must reject loopback and RFC1918 private download URLs
        for blocked_url in (
            "http://127.0.0.1:8000/api/settings",
            "http://[::1]:8000/secret",
            "http://localhost:8000/internal",
            "http://10.0.0.5/private.mp4",
            "http://192.168.1.10/private.mp4",
        ):
            out = tmp_path / "out" / "blocked.mp4"
            with pytest.raises(ValueError, match="回环|内网"):
                backend._download_video(blocked_url, out)
            assert not out.exists()
        mock_client.get.assert_not_called()

        # Redirect hop pointing to loopback must be rejected BEFORE following
        mock_client.get = MagicMock(
            return_value=_make_mock_response(
                status_code=302,
                headers={"Location": "http://127.0.0.1:8000/admin"},
            )
        )
        out_redir_bad = tmp_path / "out" / "redir_bad.mp4"
        with pytest.raises(ValueError, match="回环|内网"):
            backend._download_video(
                "https://cdn.siliconflow.cn/v/start.mp4", out_redir_bad
            )
        assert mock_client.get.call_count == 1
        assert not out_redir_bad.exists()

        # Exceeding max redirect hops (3) raises ValueError
        mock_client.get = MagicMock(
            return_value=_make_mock_response(
                status_code=302,
                headers={"Location": "https://cdn.siliconflow.cn/v/next.mp4"},
            )
        )
        out_redir_loop = tmp_path / "out" / "redir_loop.mp4"
        with pytest.raises(ValueError, match="重定向次数"):
            backend._download_video(
                "https://cdn.siliconflow.cn/v/start.mp4", out_redir_loop
            )
        assert mock_client.get.call_count == 4

        # Valid public cross-origin redirect succeeds and strips Authorization header
        from src.videogen.sora_backend import SoraBackend

        sora = SoraBackend({"api_key": "openai-secret-key"})
        sora_client = MagicMock()
        sora_client.get = MagicMock(
            side_effect=[
                _make_mock_response(
                    status_code=302,
                    headers={"Location": "https://cdn.example.com/final.mp4"},
                ),
                _make_mock_response(status_code=200, content=b"sora-redirected-mp4"),
            ]
        )
        sora._client = sora_client
        out_sora = tmp_path / "out" / "sora_ok.mp4"
        sora._download_video("https://api.openai.com/v1/videos/vid1/content", out_sora)
        assert out_sora.read_bytes() == b"sora-redirected-mp4"
        first_call_headers = sora_client.get.call_args_list[0].kwargs.get("headers")
        second_call_headers = sora_client.get.call_args_list[1].kwargs.get("headers")
        assert first_call_headers == {"Authorization": "Bearer openai-secret-key"}
        assert second_call_headers is None

        # SoraBackend also blocks SSRF loopback URLs via BaseVideoBackend
        with pytest.raises(ValueError):
            sora._download_video("http://127.0.0.1:8000/secret", tmp_path / "out" / "s.mp4")

    # --- P1-5: SiliconFlowVideoBackend raises FileNotFoundError on missing image_path ---

    def test_p1_5_siliconflow_missing_image_path_raises_file_not_found(
        self, tmp_path: Path
    ):
        backend = SiliconFlowVideoBackend(
            {"api_key": "sf-p15-key", "output_dir": str(tmp_path / "out")}
        )
        mock_client = MagicMock()
        backend._client = mock_client

        missing_img = tmp_path / "does_not_exist.png"
        with pytest.raises(FileNotFoundError, match="首帧图片不存在"):
            backend._submit_task("雷云剑气", image_path=missing_img, duration=5.0)
        mock_client.post.assert_not_called()

    # --- P1-6 + P2-1 + P2-2: strict cache key, offline cache hit without video_gen, i2v_tmp cleanup ---

    @pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
    def test_p1_6_p2_1_p2_2_strict_cache_offline_hit_and_tmp_cleanup(
        self, tmp_path: Path, monkeypatch
    ):
        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=1)
        i2v_tmp_dir = novel_dir / "storyboards" / "i2v_tmp"
        fake_gen = _FakeI2VGenerator(i2v_tmp_dir, provider_name="siliconflow")

        # 1) First render generates raw clip inside storyboards/i2v_tmp -> copied to cache -> tmp cleaned up (P2-1)
        r1 = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=False,
            use_ai_video=True,
            video_backend="siliconflow",
            video_gen=fake_gen,
            tts_fn=_fake_tts_fn,
            resolution=(180, 320),
            fps=8,
            transition="none",
        )
        assert r1["ai_video_generated"] == 1
        assert shot_i2v_clip_path(novel_dir, 1, 1).is_file()
        # Raw clip inside storyboards/i2v_tmp must have been unlinked after caching
        assert list(i2v_tmp_dir.glob("*.mp4")) == []

        # 2) Offline render (no API key, video_gen=None, max_ai_video_shots=0) hits cached siliconflow clip
        #    WITHOUT ever calling create_video_generator (P1-6 + P2-2)
        monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
        clear_thread_keys()
        with (
            patch("src.config_manager.load_config", return_value={"videogen": {}}),
            patch(
                "src.videogen.video_generator.create_video_generator",
                side_effect=AssertionError("create_video_generator must not be called when max_ai_video_shots=0"),
            ),
        ):
            r_offline = render_storyboard_to_video(
                novel_dir,
                1,
                use_multi_role_audio=False,
                use_ai_video=True,
                max_ai_video_shots=0,
                reuse_cached_i2v=True,
                video_gen=None,
                tts_fn=_fake_tts_fn,
                resolution=(180, 320),
                fps=8,
                transition="none",
            )
        assert r_offline["ai_video_cached_hits"] == 1
        assert r_offline["ai_video_shots"] == 1
        assert r_offline["ai_video_generated"] == 0
        assert r_offline["video_backend"] == "siliconflow"

        # 3) Missing i2v_cache_key (None) must NOT serve stale cache (P1-6)
        sb = load_storyboard(novel_dir, 1)
        assert sb is not None
        sb.shots[0].i2v_cache_key = None
        save_storyboard(novel_dir, sb)

        with patch("src.config_manager.load_config", return_value={"videogen": {}}):
            r_stale = render_storyboard_to_video(
                novel_dir,
                1,
                use_multi_role_audio=False,
                use_ai_video=True,
                max_ai_video_shots=0,
                reuse_cached_i2v=True,
                video_gen=None,
                tts_fn=_fake_tts_fn,
                resolution=(180, 320),
                fps=8,
                transition="none",
            )
        assert r_stale["ai_video_cached_hits"] == 0
        assert r_stale["ai_video_shots"] == 0
        assert r_stale["static_shots"] == 1

    def test_p1_6_mcp_and_cli_reuse_existing_storyboard_when_rendering_with_cache(
        self, tmp_path: Path
    ):
        import mcp_server

        novel_dir = _create_novel_with_climax_shots(tmp_path, ai_shot_count=1)
        sb = load_storyboard(novel_dir, 1)
        assert sb is not None
        sb.shots[0].i2v_clip_path = "storyboards/chapter_001_shot_01_i2v.mp4"
        sb.shots[0].i2v_cache_key = "0123456789abcdef"
        save_storyboard(novel_dir, sb)

        with (
            patch.object(mcp_server, "_validate_project_path", return_value=novel_dir),
            patch(
                "src.video.novel_to_storyboard.generate_chapter_storyboard",
                side_effect=AssertionError("should reuse existing storyboard instead of overwriting"),
            ),
            patch(
                "src.video.storyboard_renderer.render_storyboard_to_video",
                return_value={"video_path": "v.mp4", "ai_video_cached_hits": 1},
            ),
        ):
            res = mcp_server.novel_storyboard_build(
                str(novel_dir),
                chapter_number=1,
                render_video=True,
                use_ai_video=True,
                reuse_cached_i2v=True,
            )
        assert res["status"] == "ok"
        assert res["storyboard"]["shots"][0]["i2v_cache_key"] == "0123456789abcdef"

        runner = CliRunner()
        with (
            patch(
                "src.video.novel_to_storyboard.generate_chapter_storyboard",
                side_effect=AssertionError("should reuse existing storyboard instead of overwriting"),
            ),
            patch(
                "src.video.storyboard_renderer.render_storyboard_to_video",
                return_value={"video_path": "v.mp4", "ai_video_cached_hits": 1},
            ),
        ):
            cli_res = runner.invoke(
                cli,
                [
                    "novel",
                    "storyboard",
                    str(novel_dir),
                    "--chapter",
                    "1",
                    "--render",
                    "--use-ai-video",
                    "--json",
                ],
            )
        assert cli_res.exit_code == 0, cli_res.output
        data = json.loads(cli_res.output)
        assert data["storyboard"]["shots"][0]["i2v_cache_key"] == "0123456789abcdef"
