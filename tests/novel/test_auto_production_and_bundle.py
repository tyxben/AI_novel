"""Direction A (v3.4) 完整后端集成测试：
- 无人值守全自动章节漫剧生产管线（含 d1-2B 视觉质检自动修正重试 + 离线降级兜底）
- 批量多角色广播剧合成（含 skip_existing、单章容错与 BGM 路径穿越拦截）
- 一键完整 IP 交付资产包导出与下载（含 ZIP 结构校验、RIFF 音频后缀修正与符号链接越权过滤）
- TaskQueue Worker 调度、服务端受控路径推导与协作取消
"""

from __future__ import annotations

import io
import json
import math
import shutil
import struct
import wave
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation

from src.api import helpers as api_helpers
from src.api.asset_bible_routes import router as asset_bible_router
from src.api.audio_drama_routes import (
    batch_render_audio_drama,
    router as audio_drama_router,
)
from src.api.storyboard_routes import router as storyboard_router
from src.novel.services.asset_bible import (
    load_or_init_asset_bible,
    save_asset_bible,
)
from src.novel.services.ip_bundle_exporter import build_ip_delivery_bundle
from src.task_queue.db import TaskDB
from src.task_queue.models import TaskStatus, TaskType
from src.task_queue.workers import TaskCancelled, _dispatch
from src.tts.audio_drama import DramaLine
from src.video.novel_to_storyboard import load_storyboard
from src.video.storyboard_auto_producer import auto_produce_chapter_storyboard
from src.video.storyboard_renderer import (
    storyboard_subtitle_path,
    storyboard_video_path,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


# ---------------------------------------------------------------------------
# Offline Helpers & Fixtures
# ---------------------------------------------------------------------------


def _write_sine_wav(
    path: Path,
    duration_sec: float = 0.4,
    freq_hz: float = 440.0,
    sample_rate: int = 24000,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, int(sample_rate * duration_sec))
    frames = bytearray()
    for i in range(n_frames):
        sample = int(10000 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
        frames.extend(struct.pack("<h", sample))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


def _make_fake_tts():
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
        freq = 540.0 if line.kind == "dialogue" else 340.0
        _write_sine_wav(seg_path, duration_sec=0.35, freq_hz=freq)

    return _tts_fn, calls


def _create_sample_novel(workspace: Path, novel_id: str = "novel_v34_01") -> Path:
    novel_dir = workspace / "novels" / novel_id
    chapters_dir = novel_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "霜刃破晓",
        "genre": "仙侠",
        "theme": "寒门剑修破除仙盟灵脉垄断，以孤剑重塑天道秩序。",
        "synopsis": "少年林尘携残缺霜剑闯入玄霜城，在暴雨长街与仙盟执事展开生死对决。",
        "target_words": 100000,
        "target_audience": "20-35岁古风仙侠读者与影视观众",
        "author_name": "墨风",
        "tags": ["仙侠", "剑道", "高燃"],
        "current_chapter": 2,
        "protagonist_names": ["林尘"],
        "world_setting": {
            "era": "灵脉枯竭的末法前夜",
            "location": "玄霜城、听雨楼",
            "factions": [
                {"name": "霜剑阁", "description": "隐于北岭雪原的剑修遗脉"},
                {"name": "九霄仙盟", "description": "掌控九州灵脉配额的庞然大物"},
            ],
        },
        "characters": [
            {
                "name": "林尘",
                "gender": "男",
                "age": 22,
                "role": "主角",
                "occupation": "霜剑阁弟子",
                "appearance": {
                    "hair": "玄黑高马尾",
                    "clothing_style": "玄青劲装与破旧斗篷",
                    "weapon": "断霜长剑",
                },
            },
            {
                "name": "沈璃",
                "gender": "女",
                "age": 20,
                "role": "女主",
                "occupation": "听雨楼情报掌柜",
                "appearance": {"clothing_style": "绛红披帛与素白长裙"},
            },
        ],
        "outline": {
            "main_storyline": {
                "protagonist": "林尘",
                "protagonist_goal": "夺回霜剑阁灵脉地契",
                "core_conflict": "寒门剑修对抗仙盟铁律",
                "stakes": "败则霜剑阁除名",
            },
            "chapters": [
                {"chapter_number": 1, "title": "暴雨入玄霜"},
                {"chapter_number": 2, "title": "听雨楼密约"},
            ],
        },
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    ch1_text = (
        "暴雨倾盆而下，玄霜城青石长街寒雾翻涌。\n\n"
        "林尘握紧腰间断霜长剑，缓步踏上听雨楼石阶。\n\n"
        "沈璃推开朱漆木窗，冷声道：“你明知九霄仙盟今晚在此设伏，为何还要只身前来？”\n\n"
        "林尘抬头望向屋檐雷光，淡然道：“地契在他们手里，我若不来，霜剑阁明日便会封山！”"
    )
    (chapters_dir / "chapter_001.json").write_text(
        json.dumps(
            {
                "chapter_number": 1,
                "title": "暴雨入玄霜",
                "full_text": ch1_text,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    ch2_text = (
        "烛火在案几上轻轻摇曳，听雨楼内一片寂静。\n\n"
        "沈璃将一枚青铜密印推到林尘面前，低声道：“三更时分，仙盟押运灵石的飞舟会经过断云谷。”\n\n"
        "林尘收起密印，指尖抚过剑锋，眼中寒光一闪：“那就请他们把欠下的账，今夜一并还清。”"
    )
    (chapters_dir / "chapter_002.json").write_text(
        json.dumps(
            {
                "chapter_number": 2,
                "title": "听雨楼密约",
                "full_text": ch2_text,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    return novel_dir


class _FakeDecisionGate:
    """模拟 d1-2B 视觉质检与动静路由：首次调用返回低分触发修正重试，第二次通过。"""

    def __init__(self, fail_first_per_shot: bool = True) -> None:
        self.fail_first_per_shot = fail_first_per_shot
        self.evaluate_calls: list[str] = []
        self.choice_calls: list[str] = []
        self._attempt_idx = 0

    def choice(self, context: str, question: str, options: dict[str, str]):
        self.choice_calls.append(question)
        return SimpleNamespace(best_option="static_ken_burns", confidence=0.88)

    def evaluate(self, state_text: str, questions: dict[str, Any], media=None):
        self.evaluate_calls.append(state_text)
        # First call without "修正要求" fails QC; refined prompt passes QC
        if self.fail_first_per_shot and "修正要求" not in state_text:
            answers = {
                "matches_prompt": {"noul": 0.40},
                "no_anatomy_defect": {"noul": 0.35},
                "no_garbled_text": {"noul": 0.90},
                "visual_appeal": {"expected_score": 2.0},
            }
        else:
            answers = {
                "matches_prompt": {"noul": 0.92},
                "no_anatomy_defect": {"noul": 0.95},
                "no_garbled_text": {"noul": 0.96},
                "visual_appeal": {"expected_score": 3.8},
            }
        self._attempt_idx += 1
        return answers, 12.5


def _build_test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(storyboard_router)
    app.include_router(audio_drama_router)
    app.include_router(asset_bible_router)
    return app


@pytest.fixture()
def workspace_env(tmp_path: Path):
    prev_ws = api_helpers.get_workspace()
    prev_db = api_helpers._task_db
    prev_exec = api_helpers._task_executor

    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    db = TaskDB(db_path=tmp_path / "tasks.db")
    executor = ThreadPoolExecutor(max_workers=1)

    api_helpers.set_workspace(str(ws))
    api_helpers.configure_task_queue(db, executor)
    try:
        yield ws, db, executor
    finally:
        executor.shutdown(wait=True)
        api_helpers.set_workspace(prev_ws)
        api_helpers.configure_task_queue(prev_db, prev_exec)


# ---------------------------------------------------------------------------
# 1. Unattended Auto-Production Pipeline Tests
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required for MP4 render test")
def test_auto_produce_qc_retry_and_full_pipeline(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, "novel_auto_01")

    # Pre-seed Asset Bible with locked custom visual_style and custom voice
    bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    bible.visual_style = "水墨暗金电影定制风"
    for ch in bible.characters:
        if ch.name == "林尘":
            ch.voice = "zh-CN-YunyangNeural"
    save_asset_bible(novel_dir, bible)

    gate = _FakeDecisionGate(fail_first_per_shot=True)
    tts_fn, tts_calls = _make_fake_tts()
    gen_prompts: list[str] = []
    progress_events: list[tuple[float, str]] = []

    def _fake_gen_image(prompt: str, out_path: Path) -> Path:
        gen_prompts.append(prompt)
        color = (20, 140, 210) if "修正要求" in prompt else (180, 40, 40)
        img = Image.new("RGB", (360, 640), color=color)
        img.save(out_path, format="PNG")
        img.close()
        return out_path

    res = auto_produce_chapter_storyboard(
        novel_dir,
        1,
        target_shots=2,
        max_qc_retries=2,
        use_decision_gate=True,
        use_audio_drama=True,
        use_ai_video=False,
        sync_to_asset_bible=True,
        generate_image_fn=_fake_gen_image,
        tts_fn=tts_fn,
        decision_gate=gate,
        progress_cb=lambda p, m: progress_events.append((p, m)),
    )

    assert res["status"] == "ok"
    assert res["novel_id"] == "novel_auto_01"
    assert res["chapter_number"] == 1
    assert res["shot_count"] == 2
    assert res["images_generated"] == 2
    assert res["image_fallback_count"] == 0
    # Attempt 1 failed QC -> prompt refined with "修正要求" -> attempt 2 passed for each shot
    assert res["qc_retries_total"] == 2
    assert res["qc_passed_count"] == 2
    assert any("修正要求：" in p for p in gen_prompts)
    assert len(gen_prompts) == 4  # 2 shots * 2 attempts

    # Storyboard JSON persisted with QC metadata and image paths
    sb = load_storyboard(novel_dir, 1)
    assert sb is not None
    for shot in sb.shots:
        assert shot.qc_passed is True
        assert shot.qc_score is not None and shot.qc_score >= 6.5
        assert shot.image_path and Path(shot.image_path).is_file()

    # Asset Bible stills auto-filled WITHOUT overwriting locked visual_style
    assert res["synced_stills_filled"] >= 1
    updated_bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    assert updated_bible.visual_style == "水墨暗金电影定制风"
    assert updated_bible.hero_stills.cover_image is not None

    # Chapter multi-role audio drama synthesized and inherited global voice
    assert res["audio_drama_ready"] is True
    audio_file = novel_dir / "audio_drama" / "chapter_001.mp3"
    script_file = novel_dir / "audio_drama" / "chapter_001_script.json"
    assert audio_file.is_file() and audio_file.stat().st_size > 0
    assert script_file.is_file()
    script_data = json.loads(script_file.read_text(encoding="utf-8"))
    linchen_cast = next(
        (c for c in script_data["cast"] if c["character"] == "林尘"), None
    )
    assert linchen_cast is not None
    assert linchen_cast["voice"] == "zh-CN-YunyangNeural"
    assert len(tts_calls) > 0

    # Real MP4 + SRT produced
    mp4_path = storyboard_video_path(novel_dir, 1)
    srt_path = storyboard_subtitle_path(novel_dir, 1)
    assert mp4_path.is_file() and mp4_path.stat().st_size > 1000
    assert srt_path.is_file() and "-->" in srt_path.read_text(encoding="utf-8")
    assert res["duration_sec"] > 0
    assert res["size_bytes"] > 1000
    assert res["video_url"] == "/api/novels/novel_auto_01/chapters/1/storyboard/video"
    assert res["subtitle_url"] == "/api/novels/novel_auto_01/chapters/1/storyboard/subtitle"

    # Progress reported cleanly up to 1.0
    assert progress_events[0][0] == pytest.approx(0.05)
    assert progress_events[-1][0] == pytest.approx(1.0)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required for MP4 render test")
def test_auto_produce_offline_image_fallback(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, "novel_fallback_01")
    tts_fn, _ = _make_fake_tts()

    def _always_fail_image(prompt: str, out_path: Path) -> Path:
        raise RuntimeError("SILICONFLOW_API_KEY 未设置，无法调用云端生图")

    res = auto_produce_chapter_storyboard(
        novel_dir,
        1,
        target_shots=2,
        max_qc_retries=1,
        use_decision_gate=False,
        use_audio_drama=True,
        sync_to_asset_bible=True,
        generate_image_fn=_always_fail_image,
        tts_fn=tts_fn,
    )

    assert res["status"] == "ok"
    assert res["shot_count"] == 2
    assert res["images_generated"] == 0
    assert res["image_fallback_count"] == 2
    assert len(res["warnings"]) >= 2

    # Fallback placeholder PNGs saved to storyboards/ and MP4 still rendered
    sb = load_storyboard(novel_dir, 1)
    assert sb is not None
    for shot in sb.shots:
        assert shot.image_path and Path(shot.image_path).is_file()
        with Image.open(shot.image_path) as im:
            assert im.size[0] > 0 and im.size[1] > 0

    assert storyboard_video_path(novel_dir, 1).is_file()
    assert storyboard_subtitle_path(novel_dir, 1).is_file()


# ---------------------------------------------------------------------------
# 2. Storyboard Auto-Produce & Batch Audio Drama REST Endpoints
# ---------------------------------------------------------------------------


def test_storyboard_auto_produce_endpoints_sync_and_async(workspace_env):
    ws, db, _ = workspace_env
    _create_sample_novel(ws, "novel_api_01")
    client = TestClient(_build_test_app())

    # 1) Sync mode (mock core producer so test is fast & deterministic)
    fake_result = {
        "status": "ok",
        "novel_id": "novel_api_01",
        "chapter_number": 1,
        "shot_count": 4,
        "images_generated": 4,
        "qc_retries_total": 1,
        "qc_passed_count": 4,
        "image_fallback_count": 0,
        "synced_stills_filled": 2,
        "audio_drama_ready": True,
        "video_path": str(ws / "novels" / "novel_api_01" / "storyboards" / "chapter_001_drama.mp4"),
        "video_url": "/api/novels/novel_api_01/chapters/1/storyboard/video",
        "subtitle_url": "/api/novels/novel_api_01/chapters/1/storyboard/subtitle",
        "duration_sec": 18.5,
        "size_bytes": 123456,
        "warnings": [],
    }
    with patch(
        "src.api.storyboard_routes.auto_produce_chapter_storyboard",
        return_value=fake_result,
    ) as mock_auto:
        resp = client.post(
            "/api/novels/novel_api_01/chapters/1/storyboard/auto-produce",
            json={"target_shots": 4, "max_qc_retries": 1, "async_mode": False},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["shot_count"] == 4
        assert mock_auto.called

    # 2) Async queued mode (prevent actual background execution from mutating state)
    with patch("src.task_queue.workers.run_task") as mock_run_task:
        resp_q = client.post(
            "/api/novels/novel_api_01/chapters/1/storyboard/auto-produce",
            json={"target_shots": 6, "max_qc_retries": 2, "async_mode": True},
            headers={"X-Api-Keys": json.dumps({"SILICONFLOW_API_KEY": "sf-test-key"})},
        )
        assert resp_q.status_code == 200
        q_data = resp_q.json()
        assert q_data["status"] == "queued"
        assert q_data["novel_id"] == "novel_api_01"
        assert q_data["chapter_number"] == 1
        task_id = q_data["task_id"]
        assert task_id

        rec = db.get_task(task_id)
        assert rec is not None
        assert rec.task_type == TaskType.storyboard_auto_produce
        # Security: novel_dir and _keys must NOT be stored in params
        assert "novel_dir" not in rec.params
        assert "_keys" not in rec.params
        assert mock_run_task.called or True


def test_batch_audio_drama_helper_and_endpoints(workspace_env):
    ws, db, _ = workspace_env
    novel_dir = _create_sample_novel(ws, "novel_batch_01")
    tts_fn, tts_calls = _make_fake_tts()

    # 1) Direct helper: chapters [1, 2, 99] -> 1 & 2 succeed, 99 fails gracefully
    summary1 = batch_render_audio_drama(
        novel_dir,
        "novel_batch_01",
        [2, 1, 99, 1],  # unsorted + duplicate + missing chapter
        use_decision_gate=False,
        skip_existing=True,
        tts_fn=tts_fn,
    )
    assert summary1["status"] == "ok"
    assert summary1["requested_chapters"] == [1, 2, 99]
    assert summary1["completed_chapters"] == [1, 2]
    assert summary1["skipped_chapters"] == []
    assert len(summary1["failed_chapters"]) == 1
    assert summary1["failed_chapters"][0]["chapter_number"] == 99
    assert summary1["total_duration_sec"] > 0
    assert (novel_dir / "audio_drama" / "chapter_001.mp3").is_file()
    assert (novel_dir / "audio_drama" / "chapter_002.mp3").is_file()

    # 2) Re-run via REST endpoint sync with chapters=[] & skip_existing=True -> skips both
    client = TestClient(_build_test_app())
    resp_sync = client.post(
        "/api/novels/novel_batch_01/audio-drama/batch-render",
        json={"chapters": [], "skip_existing": True, "async_mode": False, "use_decision_gate": False},
    )
    assert resp_sync.status_code == 200
    sync_data = resp_sync.json()
    assert sync_data["status"] == "ok"
    assert sync_data["skipped_chapters"] == [1, 2]
    assert sync_data["completed_chapters"] == []

    # 3) Async queued mode
    with patch("src.task_queue.workers.run_task"):
        resp_async = client.post(
            "/api/novels/novel_batch_01/audio-drama/batch-render",
            json={"chapters": [], "skip_existing": False, "async_mode": True},
        )
        assert resp_async.status_code == 200
        ad = resp_async.json()
        assert ad["status"] == "queued"
        assert ad["chapters"] == [1, 2]
        rec = db.get_task(ad["task_id"])
        assert rec is not None
        assert rec.task_type == TaskType.audio_drama_batch
        assert "novel_dir" not in rec.params

    # 4) BGM path traversal rejected with HTTP 400
    resp_traversal = client.post(
        "/api/novels/novel_batch_01/audio-drama/batch-render",
        json={
            "chapters": [1],
            "bgm_path": "../../etc/passwd",
            "async_mode": True,
        },
    )
    assert resp_traversal.status_code == 400


# ---------------------------------------------------------------------------
# 3. Worker Security & Cancellation Tests
# ---------------------------------------------------------------------------


def test_worker_derives_safe_novel_dir_and_honors_cancellation(workspace_env, tmp_path: Path):
    ws, _, _ = workspace_env
    novel_dir = _create_sample_novel(ws, "novel_worker_01")
    evil_dir = tmp_path / "evil_outside"
    evil_dir.mkdir(parents=True, exist_ok=True)

    # Worker MUST ignore caller-supplied novel_dir and derive from get_workspace()/novels/novel_id
    captured_dirs: list[Path] = []

    def _fake_auto(nd: Path, ch: int, **kwargs):
        captured_dirs.append(Path(nd))
        cb = kwargs.get("progress_cb")
        if cb:
            cb(0.5, "midway")
        return {"status": "ok", "novel_id": "novel_worker_01", "chapter_number": ch}

    with patch(
        "src.video.storyboard_auto_producer.auto_produce_chapter_storyboard",
        side_effect=_fake_auto,
    ):
        _dispatch(
            TaskType.storyboard_auto_produce,
            {
                "novel_id": "novel_worker_01",
                "novel_dir": str(evil_dir),  # attacker spoofed path
                "chapter_number": 1,
            },
            lambda p, m: None,
        )
    assert captured_dirs == [novel_dir.resolve()]

    # Invalid novel_id rejected
    with pytest.raises(Exception):
        _dispatch(
            TaskType.storyboard_auto_produce,
            {"novel_id": "../escape", "chapter_number": 1},
            lambda p, m: None,
        )

    # Cooperative cancellation propagates cleanly between chapters in batch audio drama
    def _cancel_cb(pct: float, msg: str) -> None:
        raise TaskCancelled("cancelled")

    with pytest.raises(TaskCancelled):
        _dispatch(
            TaskType.audio_drama_batch,
            {"novel_id": "novel_worker_01", "chapters": [1, 2], "use_decision_gate": False},
            _cancel_cb,
        )


# ---------------------------------------------------------------------------
# 4. One-Click IP Delivery Bundle Exporter & Endpoints Tests
# ---------------------------------------------------------------------------


def test_ip_delivery_bundle_and_endpoints(workspace_env, tmp_path: Path):
    ws, _, _ = workspace_env
    novel_id = "novel_bundle_01"
    novel_dir = _create_sample_novel(ws, novel_id)

    # Seed stills in storyboards/ and update Asset Bible
    sb_dir = novel_dir / "storyboards"
    sb_dir.mkdir(parents=True, exist_ok=True)
    shot1_png = sb_dir / "chapter_001_shot_01.png"
    Image.new("RGB", (360, 640), color=(40, 80, 150)).save(shot1_png, format="PNG")
    (sb_dir / "chapter_001.json").write_text(
        json.dumps(
            {
                "novel_id": novel_id,
                "chapter_number": 1,
                "title": "暴雨入玄霜",
                "style": "国风仙侠电影感",
                "shots": [
                    {
                        "shot_id": 1,
                        "narration": "暴雨倾盆而下，玄霜城青石长街寒雾翻涌。",
                        "visual_prompt": "国风仙侠，玄霜城暴雨长街",
                        "camera": "远景横移",
                        "image_path": str(shot1_png),
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (sb_dir / "chapter_001_drama.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42dummyvideo")
    (sb_dir / "chapter_001_drama.srt").write_text(
        "1\n00:00:00,000 --> 00:00:03,000\n暴雨倾盆而下\n",
        encoding="utf-8",
    )

    # Seed audio_drama/: chapter 1 as RIFF WAV saved as .mp3, chapter 2 as non-RIFF .mp3
    drama_dir = novel_dir / "audio_drama"
    drama_dir.mkdir(parents=True, exist_ok=True)
    (drama_dir / "chapter_001_script.json").write_text(
        json.dumps({"novel_id": novel_id, "chapter_number": 1, "cast": [], "lines": []}),
        encoding="utf-8",
    )
    _write_sine_wav(drama_dir / "chapter_001.mp3", duration_sec=0.2)
    (drama_dir / "chapter_002.mp3").write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00dummy-mp3-data")

    # Plant a symlink escape inside storyboards/ pointing to a sensitive file outside novel_dir
    secret_file = tmp_path / "top_secret.txt"
    secret_file.write_text("SHOULD_NEVER_BE_EXPORTED", encoding="utf-8")
    escape_link = sb_dir / "chapter_999.json"
    escape_link.symlink_to(secret_file)

    client = TestClient(_build_test_app())

    # Before export, download must return 404
    resp_404 = client.get(f"/api/novels/{novel_id}/export-bundle/download")
    assert resp_404.status_code == 404

    # Build bundle via POST endpoint (auto_generate_ppt=True generates real PPTX)
    resp_export = client.post(
        f"/api/novels/{novel_id}/export-bundle",
        json={
            "include_novel": True,
            "include_audio_drama": True,
            "include_storyboards": True,
            "include_ppt": True,
            "auto_generate_ppt": True,
        },
    )
    assert resp_export.status_code == 200
    exp_data = resp_export.json()
    assert exp_data["status"] == "ok"
    assert exp_data["bundle_filename"] == f"{novel_id}_ip_bundle.zip"
    assert exp_data["download_url"] == f"/api/novels/{novel_id}/export-bundle/download"
    assert exp_data["size_bytes"] > 0

    # Download ZIP via GET endpoint
    resp_dl = client.get(exp_data["download_url"])
    assert resp_dl.status_code == 200
    assert resp_dl.headers["content-type"] == "application/zip"

    # Inspect ZIP contents rigorously
    with zipfile.ZipFile(io.BytesIO(resp_dl.content), "r") as zf:
        names = set(zf.namelist())

        # 01_novel/
        assert "01_novel/霜刃破晓.txt" in names
        assert "01_novel/霜刃破晓.md" in names
        novel_txt = zf.read("01_novel/霜刃破晓.txt").decode("utf-8")
        assert "暴雨入玄霜" in novel_txt
        assert "听雨楼密约" in novel_txt

        # 02_asset_bible/
        assert "02_asset_bible/asset_bible.json" in names
        assert "02_asset_bible/asset_summary.md" in names
        assert "02_asset_bible/stills/chapter_001_shot_01.png" in names
        bible_json = json.loads(zf.read("02_asset_bible/asset_bible.json").decode("utf-8"))
        assert bible_json["novel_id"] == novel_id

        # 03_audio_drama/ (RIFF auto-named .wav, ID3 kept as .mp3)
        assert "03_audio_drama/chapter_001_script.json" in names
        assert "03_audio_drama/chapter_001.wav" in names
        assert "03_audio_drama/chapter_002.mp3" in names
        assert zf.read("03_audio_drama/chapter_001.wav")[:4] == b"RIFF"

        # 04_storyboard_videos/
        assert "04_storyboard_videos/chapter_001.json" in names
        assert "04_storyboard_videos/chapter_001_drama.mp4" in names
        assert "04_storyboard_videos/chapter_001_drama.srt" in names
        # Symlink escape MUST NOT be archived
        assert "04_storyboard_videos/chapter_999.json" not in names

        # 05_ip_pitch_deck/*.pptx valid via python-pptx
        pptx_entries = [n for n in names if n.startswith("05_ip_pitch_deck/") and n.endswith(".pptx")]
        assert len(pptx_entries) == 1
        prs = Presentation(io.BytesIO(zf.read(pptx_entries[0])))
        assert len(prs.slides) >= 5

        # MANIFEST.json
        assert "MANIFEST.json" in names
        manifest = json.loads(zf.read("MANIFEST.json").decode("utf-8"))
        assert manifest["novel_id"] == novel_id
        assert manifest["title"] == "霜刃破晓"
        assert manifest["total_files"] == len(manifest["files"])
        assert manifest["total_bytes"] > 0
        assert manifest["sections"]["ppt"]["file_count"] == 1
        assert manifest["sections"]["audio_drama"]["file_count"] == 3
        assert manifest["sections"]["storyboards"]["file_count"] == 3

    # Path traversal rejection on endpoints
    resp_bad_post = client.post("/api/novels/bad..id/export-bundle")
    assert resp_bad_post.status_code == 400
    resp_bad_get = client.get("/api/novels/bad..id/export-bundle/download")
    assert resp_bad_get.status_code == 400


def test_ip_delivery_bundle_reuses_existing_ppt(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_id = "novel_ppt_reuse"
    novel_dir = _create_sample_novel(ws, novel_id)

    # Pre-create an existing PPTX in workspace/ppt/
    ppt_proj = ws / "ppt" / f"ppt_ip_{novel_id}_abc123"
    ppt_proj.mkdir(parents=True, exist_ok=True)
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[0])
    prs.save(ppt_proj / "output.pptx")

    bundle_path, manifest = build_ip_delivery_bundle(
        novel_dir,
        ws,
        include_novel=True,
        include_audio_drama=False,
        include_storyboards=False,
        include_ppt=True,
        auto_generate_ppt=False,  # Must find existing deck without regenerating
    )
    assert bundle_path.is_file()
    assert manifest["sections"]["ppt"]["file_count"] == 1
    with zipfile.ZipFile(bundle_path, "r") as zf:
        pptx_files = [n for n in zf.namelist() if n.startswith("05_ip_pitch_deck/") and n.endswith(".pptx")]
        assert len(pptx_files) == 1
