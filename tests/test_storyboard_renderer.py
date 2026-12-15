"""有声漫剧所见即所得成片渲染引擎 + FastAPI 端点 + 任务队列集成测试。"""

from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from src.api import helpers as api_helpers
from src.api.storyboard_routes import router as storyboard_router
from src.task_queue.models import TaskType
from src.task_queue.workers import _dispatch
from src.tts.audio_drama import DramaLine
from src.video.novel_to_storyboard import (
    ChapterStoryboard,
    StoryboardShot,
    generate_chapter_storyboard,
    load_storyboard,
    save_storyboard,
)
from src.video.storyboard_renderer import (
    _render_placeholder_card,
    render_storyboard_to_video,
    storyboard_subtitle_path,
    storyboard_video_path,
)
from src.videogen.video_generator import VideoResult

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


# ---------------------------------------------------------------------------
# Offline Helpers & Fixtures
# ---------------------------------------------------------------------------


def _write_sine_wav(
    path: Path,
    duration_sec: float = 0.8,
    freq_hz: float = 440.0,
    sample_rate: int = 24000,
) -> Path:
    """用纯标准库 wave 生成可被 FFmpeg 解码的正弦波音频（完全离线）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, int(sample_rate * duration_sec))
    frames = bytearray()
    for i in range(n_frames):
        sample = int(12000 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
        frames.extend(struct.pack("<h", sample))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


def _make_fake_tts():
    """返回离线 fake tts_fn 与调用记录列表，按角色区分音高频率。"""
    calls: list[dict[str, Any]] = []

    def _tts_fn(line: DramaLine, seg_path: Path) -> None:
        calls.append(
            {
                "speaker": line.speaker,
                "voice": line.voice,
                "emotion": line.emotion,
                "text": line.text,
            }
        )
        freq = 520.0 if line.kind == "dialogue" else 360.0
        _write_sine_wav(seg_path, duration_sec=0.55, freq_hz=freq)

    return _tts_fn, calls


def _ffprobe_streams(media_path: Path) -> list[dict[str, Any]]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-of",
            "json",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout).get("streams", [])


class _FakeImageGen:
    def __init__(self, color: tuple[int, int, int] = (30, 120, 180)) -> None:
        self.color = color
        self.prompts: list[str] = []

    def generate(self, prompt: str) -> Image.Image:
        self.prompts.append(prompt)
        return Image.new("RGB", (360, 640), color=self.color)


class _FakeVideoGen:
    """用 ffmpeg 本地生成极短彩色测试视频段，模拟云端图生视频后端。"""

    def __init__(self, out_dir: Path) -> None:
        self.out_dir = out_dir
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
        out = self.out_dir / f"fake_ai_{len(self.calls)}.mp4"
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
                "color=c=0x224466:s=360x640:r=12:d=1.5",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(out),
            ],
            check=True,
        )
        return VideoResult(video_path=out, duration=1.5, width=360, height=640)


@pytest.fixture
def sample_novel_with_storyboard(tmp_path: Path) -> Path:
    """构造含 novel.json、第 1 章正文与 3 镜分镜表的测试小说目录。"""
    novel_dir = tmp_path / "workspace" / "novels" / "novel_drama_01"
    (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)

    novel_data = {
        "novel_id": "novel_drama_01",
        "title": "霜剑问道",
        "genre": "国风仙侠",
        "characters": [
            {
                "name": "沈砚",
                "gender": "男",
                "age": 22,
                "role": "主角",
                "appearance": "玄青道袍，背负古剑",
            },
            {
                "name": "林青鸾",
                "gender": "女",
                "age": 20,
                "role": "女主",
                "appearance": "月白广袖裙，腰佩玉葫芦",
            },
        ],
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    ch_text = (
        "暮雪覆盖寒山古道，残阳如血。\n\n"
        "“砚公子，今夜当真要闯入剑冢吗？”林青鸾轻声问道。\n\n"
        "沈砚反手拔剑挥剑横扫，赤红剑气瞬间炸裂石阶！"
    )
    (novel_dir / "chapters" / "chapter_001.txt").write_text(ch_text, encoding="utf-8")

    # 预先写入第 1 镜的既有分镜图，验证所见即所得复用逻辑
    sb_dir = novel_dir / "storyboards"
    sb_dir.mkdir(parents=True, exist_ok=True)
    shot1_png = sb_dir / "chapter_001_shot_01.png"
    Image.new("RGB", (360, 640), color=(90, 40, 40)).save(shot1_png, format="PNG")

    sb = ChapterStoryboard(
        novel_id="novel_drama_01",
        chapter_number=1,
        title="寒山试剑",
        style="国风仙侠电影感",
        shots=[
            StoryboardShot(
                shot_id=1,
                narration="暮雪覆盖寒山古道，山风掠过断碑。",
                visual_prompt="国风仙侠，远景横移，雪山古道残阳",
                camera="远景横移",
                characters_in_shot=["沈砚"],
                asset_mode="static_ken_burns",
                duration_sec=2.5,
                image_path=str(shot1_png),
            ),
            StoryboardShot(
                shot_id=2,
                narration="林青鸾忧心问道：“砚公子，你当真要在今夜闯入剑冢？”",
                visual_prompt="国风仙侠，双人中近景，梅林灯笼下的沈砚与林青鸾",
                camera="双人中近景",
                characters_in_shot=["林青鸾", "沈砚"],
                asset_mode="static_ken_burns",
                duration_sec=2.5,
                image_path=None,
            ),
            StoryboardShot(
                shot_id=3,
                narration="沈砚反手拔剑挥剑横扫，赤红剑气轰然炸裂！",
                visual_prompt="国风仙侠，低机位仰拍，霜白剑光与赤红剑气对撞",
                camera="低机位仰拍",
                characters_in_shot=["沈砚"],
                asset_mode="ai_video",
                duration_sec=2.5,
                image_path=None,
            ),
        ],
    )
    save_storyboard(novel_dir, sb)
    return novel_dir


@pytest.fixture
def renderer_client(sample_novel_with_storyboard: Path):
    workspace_root = sample_novel_with_storyboard.parent.parent
    prev_ws = api_helpers.get_workspace()
    api_helpers.set_workspace(str(workspace_root))

    app = FastAPI()
    app.include_router(storyboard_router)
    client = TestClient(app)
    try:
        yield client, sample_novel_with_storyboard
    finally:
        api_helpers.set_workspace(prev_ws)


# ---------------------------------------------------------------------------
# 1. Placeholder Card & Error Handling Tests (No FFmpeg Required)
# ---------------------------------------------------------------------------


class TestPlaceholderCardAndErrors:
    def test_render_placeholder_card_creates_valid_png(self, tmp_path: Path):
        shot = StoryboardShot(
            shot_id=1,
            narration="暮雪覆盖寒山古道，山风卷起碎冰掠过断碑，沈砚独自立于石阶尽头。",
            visual_prompt="国风仙侠电影感，远景横移，雪山残阳，角色定妆：沈砚（玄青道袍）",
            camera="远景横移",
            characters_in_shot=["沈砚", "林青鸾"],
            asset_mode="static_ken_burns",
        )
        out_png = tmp_path / "cards" / "shot_01.png"
        result = _render_placeholder_card(shot, out_png, resolution=(360, 640))

        assert result == out_png
        assert out_png.is_file()
        assert out_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        with Image.open(out_png) as img:
            assert img.size == (360, 640)
            assert img.mode == "RGB"
            # 确认不是纯单色图（有渐变、金框和文字渲染）
            extrema = img.getextrema()
            assert any(hi > lo for lo, hi in extrema)

    def test_render_placeholder_card_fallback_when_no_system_fonts(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.setattr(
            "src.video.storyboard_renderer._CJK_FONT_CANDIDATES", ()
        )
        shot = StoryboardShot(
            shot_id=2,
            narration="无系统字体环境下也能平稳生成占位分镜卡。",
            visual_prompt="暗黑渐变测试",
            camera="特写",
            asset_mode="ai_video",
        )
        out_png = tmp_path / "fallback_card.png"
        _render_placeholder_card(shot, out_png, resolution=(240, 426))
        assert out_png.is_file()
        with Image.open(out_png) as img:
            assert img.size == (240, 426)

    def test_render_missing_storyboard_raises_file_not_found(self, tmp_path: Path):
        novel_dir = tmp_path / "empty_novel"
        novel_dir.mkdir()
        with pytest.raises(FileNotFoundError, match="分镜表尚未生成"):
            render_storyboard_to_video(novel_dir, 1)

    def test_render_without_ffmpeg_raises_clear_chinese_runtime_error(
        self, sample_novel_with_storyboard: Path
    ):
        with patch("src.video.storyboard_renderer.shutil.which", return_value=None):
            with pytest.raises(RuntimeError, match="未检测到 FFmpeg"):
                render_storyboard_to_video(sample_novel_with_storyboard, 1)


# ---------------------------------------------------------------------------
# 2. Real FFmpeg End-to-End Video + Audio + Subtitle Tests
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
class TestStoryboardRendererFFmpeg:
    def test_wysiwyg_render_with_multi_role_audio_ai_video_and_srt(
        self,
        sample_novel_with_storyboard: Path,
        tmp_path: Path,
    ):
        tts_fn, tts_calls = _make_fake_tts()
        fake_img_gen = _FakeImageGen(color=(25, 110, 175))
        fake_vid_gen = _FakeVideoGen(tmp_path / "ai_clips")

        res = render_storyboard_to_video(
            sample_novel_with_storyboard,
            1,
            use_multi_role_audio=True,
            use_ai_video=True,
            tts_fn=tts_fn,
            image_gen=fake_img_gen,
            video_gen=fake_vid_gen,
            resolution=(360, 640),
            fps=12,
        )

        video_path = Path(res["video_path"])
        srt_path = Path(res["srt_path"])
        assert video_path == storyboard_video_path(sample_novel_with_storyboard, 1)
        assert srt_path == storyboard_subtitle_path(sample_novel_with_storyboard, 1)
        assert video_path.is_file()
        assert srt_path.is_file()
        assert res["shot_count"] == 3
        assert res["duration_sec"] >= 6.0
        assert res["size_bytes"] > 1024
        assert res["used_multi_role_audio"] is True
        assert res["ai_video_shots"] == 1
        assert res["static_shots"] == 2

        # 验证 WYSIWYG：第 1 镜已有图片不被重绘，仅第 2、3 镜调用 image_gen
        assert len(fake_img_gen.prompts) == 2
        assert len(fake_vid_gen.calls) == 1

        # 验证多角色配音解析生效（同时含旁白与林青鸾对白）
        speakers = {c["speaker"] for c in tts_calls}
        assert "旁白" in speakers
        assert "林青鸾" in speakers

        # 验证 ffprobe：真实 H.264 视频轨 + AAC 音频轨 + 正确 9:16 分辨率
        streams = _ffprobe_streams(video_path)
        video_streams = [s for s in streams if s.get("codec_type") == "video"]
        audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
        assert len(video_streams) == 1
        assert len(audio_streams) == 1
        assert video_streams[0]["codec_name"] == "h264"
        assert video_streams[0]["width"] == 360
        assert video_streams[0]["height"] == 640
        assert audio_streams[0]["codec_name"] == "aac"

        # 验证 SRT 字幕格式合法且包含全部 3 镜旁白
        srt_text = srt_path.read_text(encoding="utf-8")
        assert "-->" in srt_text
        assert "00:00:00,000 -->" in srt_text
        assert "暮雪覆盖寒山古道" in srt_text
        assert "林青鸾忧心问道" in srt_text
        assert "赤红剑气轰然炸裂" in srt_text

        # 验证分镜 JSON 已更新 video_path 及新生成的 image_path
        reloaded = load_storyboard(sample_novel_with_storyboard, 1)
        assert reloaded is not None
        assert reloaded.video_path == str(video_path)
        assert reloaded.shots[1].image_path is not None
        assert Path(reloaded.shots[1].image_path).name == "chapter_001_shot_02.png"

    def test_placeholder_card_and_bgm_and_empty_narration_fallback(
        self,
        sample_novel_with_storyboard: Path,
        tmp_path: Path,
    ):
        # 将第 2 镜旁白清空以测试静音轨兜底，且不传 image_gen 测试占位卡渲染
        sb = load_storyboard(sample_novel_with_storyboard, 1)
        assert sb is not None
        sb.shots = sb.shots[:2]
        sb.shots[0].image_path = None
        sb.shots[1].narration = ""
        sb.shots[1].duration_sec = 2.5
        save_storyboard(sample_novel_with_storyboard, sb)

        bgm_wav = _write_sine_wav(
            sample_novel_with_storyboard / "bgm" / "bgm.wav",
            duration_sec=1.5,
            freq_hz=220.0,
        )
        tts_fn, _ = _make_fake_tts()

        res = render_storyboard_to_video(
            sample_novel_with_storyboard,
            1,
            use_multi_role_audio=False,
            use_ai_video=False,
            tts_fn=tts_fn,
            image_gen=None,
            bgm_path=str(bgm_wav),
            bgm_volume=0.15,
            resolution=(240, 426),
            fps=12,
        )

        video_path = Path(res["video_path"])
        assert video_path.is_file()
        assert res["shot_count"] == 2
        assert res["static_shots"] == 2
        assert res["ai_video_shots"] == 0
        assert res["used_multi_role_audio"] is False

        streams = _ffprobe_streams(video_path)
        codec_types = {s.get("codec_type") for s in streams}
        assert codec_types == {"video", "audio"}


# ---------------------------------------------------------------------------
# 3. FastAPI Endpoints & Worker Dispatch Tests
# ---------------------------------------------------------------------------


class TestStoryboardRenderEndpoints:
    def test_get_storyboard_video_subtitle_states_and_404_before_render(
        self, renderer_client
    ):
        client, _ = renderer_client
        nid = "novel_drama_01"

        r_sb = client.get(f"/api/novels/{nid}/chapters/1/storyboard")
        assert r_sb.status_code == 200
        d = r_sb.json()
        assert d["exists"] is True
        assert d["has_video"] is False
        assert d["video_url"] is None
        assert d["has_subtitle"] is False
        assert d["subtitle_url"] is None

        assert client.get(f"/api/novels/{nid}/chapters/1/storyboard/video").status_code == 404
        assert client.get(f"/api/novels/{nid}/chapters/1/storyboard/subtitle").status_code == 404

    def test_post_render_sync_mocked_and_ffmpeg_missing_returns_503(
        self, renderer_client
    ):
        client, novel_dir = renderer_client
        nid = "novel_drama_01"

        fake_video = storyboard_video_path(novel_dir, 1)
        fake_srt = storyboard_subtitle_path(novel_dir, 1)
        fake_result = {
            "video_path": str(fake_video),
            "srt_path": str(fake_srt),
            "shot_count": 3,
            "duration_sec": 9.6,
            "size_bytes": 123456,
            "used_multi_role_audio": True,
            "ai_video_shots": 0,
            "static_shots": 3,
        }

        def _fake_render(*args, **kwargs):
            fake_video.parent.mkdir(parents=True, exist_ok=True)
            fake_video.write_bytes(b"\x00\x00\x00\x18ftypmp42mockvideo")
            fake_srt.write_text(
                "1\n00:00:00,000 --> 00:00:03,000\n暮雪覆盖寒山古道。\n",
                encoding="utf-8",
            )
            return fake_result

        with (
            patch(
                "src.api.storyboard_routes.load_default_decision_gate",
                return_value=None,
            ),
            patch(
                "src.api.storyboard_routes.render_storyboard_to_video",
                side_effect=_fake_render,
            ) as mock_render,
        ):
            r = client.post(
                f"/api/novels/{nid}/chapters/1/storyboard/render",
                json={"use_multi_role_audio": True, "use_ai_video": False, "async_mode": False},
            )

        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "ok"
        assert data["video_url"] == f"/api/novels/{nid}/chapters/1/storyboard/video"
        assert data["subtitle_url"] == f"/api/novels/{nid}/chapters/1/storyboard/subtitle"
        assert data["shot_count"] == 3
        assert data["duration_sec"] == pytest.approx(9.6)
        assert data["used_multi_role_audio"] is True
        mock_render.assert_called_once()

        # GET /storyboard 应反映 has_video=True & has_subtitle=True
        r_sb = client.get(f"/api/novels/{nid}/chapters/1/storyboard")
        assert r_sb.status_code == 200
        sb_json = r_sb.json()
        assert sb_json["has_video"] is True
        assert sb_json["video_url"] == f"/api/novels/{nid}/chapters/1/storyboard/video"
        assert sb_json["has_subtitle"] is True
        assert sb_json["subtitle_url"] == f"/api/novels/{nid}/chapters/1/storyboard/subtitle"

        # GET /video 与 GET /subtitle 均可正常返回
        r_vid = client.get(f"/api/novels/{nid}/chapters/1/storyboard/video")
        assert r_vid.status_code == 200
        assert r_vid.headers["content-type"].startswith("video/mp4")
        assert b"ftypmp42" in r_vid.content

        r_sub = client.get(f"/api/novels/{nid}/chapters/1/storyboard/subtitle")
        assert r_sub.status_code == 200
        assert "text/plain" in r_sub.headers["content-type"]
        assert "暮雪覆盖寒山古道" in r_sub.text

        # 模拟缺少 FFmpeg 时返回友好 503
        with (
            patch(
                "src.api.storyboard_routes.load_default_decision_gate",
                return_value=None,
            ),
            patch(
                "src.api.storyboard_routes.render_storyboard_to_video",
                side_effect=RuntimeError("未检测到 FFmpeg，请先安装 FFmpeg 后再合成视频"),
            ),
        ):
            r_err = client.post(
                f"/api/novels/{nid}/chapters/1/storyboard/render",
                json={"async_mode": False},
            )
        assert r_err.status_code == 503
        assert "FFmpeg" in r_err.json()["detail"]

    def test_security_rejects_bgm_and_shot_image_path_traversal_and_invalid_shot_id(
        self, renderer_client
    ):
        client, novel_dir = renderer_client
        nid = "novel_drama_01"

        # 1. render_storyboard_to_video 直接调用拒绝越权 bgm_path
        with pytest.raises(ValueError, match="BGM"):
            render_storyboard_to_video(novel_dir, 1, bgm_path="/etc/passwd")

        # 2. HTTP POST /render 同步与异步均拒绝越权 bgm_path (400)
        for async_mode in (False, True):
            r_bgm = client.post(
                f"/api/novels/{nid}/chapters/1/storyboard/render",
                json={"bgm_path": "/etc/passwd", "async_mode": async_mode},
            )
            assert r_bgm.status_code == 400
            assert "BGM" in r_bgm.json()["detail"]

        # 3. PUT /storyboard 拒绝越权 shot.image_path (400) 且不覆盖已落盘分镜
        sb = load_storyboard(novel_dir, 1)
        assert sb is not None
        bad_payload = sb.model_dump()
        bad_payload["shots"][0]["image_path"] = "/etc/passwd"
        r_put = client.put(
            f"/api/novels/{nid}/chapters/1/storyboard",
            json={"storyboard": bad_payload},
        )
        assert r_put.status_code == 400
        reloaded = load_storyboard(novel_dir, 1)
        assert reloaded is not None
        assert reloaded.shots[0].image_path != "/etc/passwd"

        bad_rel_payload = sb.model_dump()
        bad_rel_payload["shots"][0]["image_path"] = "../../novel.json"
        r_put_rel = client.put(
            f"/api/novels/{nid}/chapters/1/storyboard",
            json={"storyboard": bad_rel_payload},
        )
        assert r_put_rel.status_code == 400

        # 4. shot_id < 1 返回 400
        assert client.get(f"/api/novels/{nid}/chapters/1/storyboard/shots/0/image").status_code == 400
        assert client.post(
            f"/api/novels/{nid}/chapters/1/storyboard/shots/0/regenerate-image",
            json={},
        ).status_code == 400

        # 5. GET /storyboard 包含 shot_count / size_bytes / duration_sec
        r_get = client.get(f"/api/novels/{nid}/chapters/1/storyboard")
        assert r_get.status_code == 200
        gdata = r_get.json()
        assert gdata["shot_count"] == len(sb.shots)
        assert "size_bytes" in gdata
        assert "duration_sec" in gdata

    def test_worker_ignores_external_novel_dir_and_validates_bgm(self, sample_novel_with_storyboard: Path):
        workspace_root = sample_novel_with_storyboard.parent.parent
        prev_ws = api_helpers.get_workspace()
        api_helpers.set_workspace(str(workspace_root))
        try:
            with (
                patch("src.video.d1_vision_qc.load_default_decision_gate", return_value=None),
                patch(
                    "src.video.storyboard_renderer.render_storyboard_to_video",
                    return_value={"video_path": "v.mp4", "srt_path": "s.srt"},
                ) as mock_render,
            ):
                _dispatch(
                    TaskType.storyboard_render,
                    {
                        "novel_dir": "/tmp/attacker_dir",
                        "novel_id": "novel_drama_01",
                        "chapter_number": 1,
                    },
                    lambda _pct, _msg="": None,
                )
            passed_novel_dir = mock_render.call_args.args[0]
            assert Path(passed_novel_dir).resolve() == sample_novel_with_storyboard.resolve()

            with pytest.raises(ValueError, match="BGM"):
                _dispatch(
                    TaskType.storyboard_render,
                    {
                        "novel_id": "novel_drama_01",
                        "chapter_number": 1,
                        "bgm_path": "/etc/passwd",
                    },
                    lambda _pct, _msg="": None,
                )
        finally:
            api_helpers.set_workspace(prev_ws)

    def test_srt_wraps_long_chinese_narration_within_three_lines(self):
        from src.video.storyboard_renderer import _build_srt_content

        long_text = "这是一段非常非常长的中文旁白用来验证字幕能够按十五字自动换行并且最多不超过三行以便竖屏手机端舒适阅读体验。"
        srt = _build_srt_content([(0.0, 4.0, long_text)])
        content_lines = srt.strip().splitlines()[2:]
        assert 2 <= len(content_lines) <= 3
        assert all(len(ln) <= 15 for ln in content_lines)

    def test_post_render_async_mode_queues_storyboard_render_task(
        self, renderer_client
    ):
        client, novel_dir = renderer_client
        nid = "novel_drama_01"

        with patch(
            "src.api.storyboard_routes.submit_to_queue",
            return_value="task_sb_render_99",
        ) as mock_submit:
            r = client.post(
                f"/api/novels/{nid}/chapters/1/storyboard/render",
                json={
                    "use_multi_role_audio": True,
                    "use_ai_video": True,
                    "async_mode": True,
                    "bgm_volume": 0.2,
                },
                headers={"X-Api-Keys": json.dumps({"KLING_API_KEY": "k-123"})},
            )

        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "queued"
        assert data["task_id"] == "task_sb_render_99"
        assert Path(data["script_path"]).is_file()

        mock_submit.assert_called_once()
        task_type_arg, params_arg = mock_submit.call_args.args[:2]
        assert task_type_arg == "storyboard_render"
        assert params_arg["novel_id"] == nid
        assert params_arg["chapter_number"] == 1
        assert params_arg["use_multi_role_audio"] is True
        assert params_arg["use_ai_video"] is True
        assert params_arg["bgm_volume"] == pytest.approx(0.2)
        assert mock_submit.call_args.kwargs["keys"] == {"KLING_API_KEY": "k-123"}

    def test_worker_dispatch_storyboard_render(self, sample_novel_with_storyboard: Path):
        progress_events: list[tuple[float, str]] = []
        fake_res = {
            "video_path": str(storyboard_video_path(sample_novel_with_storyboard, 1)),
            "srt_path": str(storyboard_subtitle_path(sample_novel_with_storyboard, 1)),
            "shot_count": 3,
            "duration_sec": 8.0,
            "size_bytes": 4096,
            "used_multi_role_audio": True,
            "ai_video_shots": 0,
            "static_shots": 3,
        }
        with (
            patch(
                "src.video.d1_vision_qc.load_default_decision_gate",
                return_value=None,
            ),
            patch(
                "src.video.storyboard_renderer.render_storyboard_to_video",
                return_value=fake_res,
            ) as mock_render,
        ):
            out = _dispatch(
                TaskType.storyboard_render,
                {
                    "novel_dir": str(sample_novel_with_storyboard),
                    "novel_id": "novel_drama_01",
                    "chapter_number": 1,
                    "use_multi_role_audio": True,
                    "use_ai_video": False,
                },
                lambda pct, msg="": progress_events.append((pct, msg)),
            )

        assert out["video_url"] == "/api/novels/novel_drama_01/chapters/1/storyboard/video"
        assert out["subtitle_url"] == "/api/novels/novel_drama_01/chapters/1/storyboard/subtitle"
        mock_render.assert_called_once()

    @pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
    def test_full_http_render_and_stream_mp4_srt_e2e(self, renderer_client):
        client, novel_dir = renderer_client
        nid = "novel_drama_01"

        # 缩减为 2 镜加快测试速度，同时保留真实 FFmpeg + 离线 sine TTS
        sb = load_storyboard(novel_dir, 1)
        assert sb is not None
        sb.shots = sb.shots[:2]
        save_storyboard(novel_dir, sb)

        tts_fn, _ = _make_fake_tts()
        with (
            patch(
                "src.api.storyboard_routes.load_default_decision_gate",
                return_value=None,
            ),
            patch(
                "src.tts.audio_drama._default_tts_synthesize",
                side_effect=tts_fn,
            ),
        ):
            r_render = client.post(
                f"/api/novels/{nid}/chapters/1/storyboard/render",
                json={"use_multi_role_audio": True, "async_mode": False},
            )

        assert r_render.status_code == 200
        body = r_render.json()
        assert body["status"] == "ok"
        assert body["shot_count"] == 2
        assert body["size_bytes"] > 1024

        r_vid = client.get(body["video_url"])
        assert r_vid.status_code == 200
        assert r_vid.headers["content-type"].startswith("video/mp4")
        assert len(r_vid.content) == body["size_bytes"]

        r_srt = client.get(body["subtitle_url"])
        assert r_srt.status_code == 200
        assert "-->" in r_srt.text
        assert "暮雪覆盖寒山古道" in r_srt.text
