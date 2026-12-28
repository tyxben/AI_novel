"""v4.10.0 Track B Dual-Audit Hardening Regression Tests.

Covers:
1. Task queue reliable cancellation, atomic pending claim, terminal status guard,
   queued Future cancellation, and shared KIMI_CODING_API_KEY allowlist.
2. Storyboard renderer TaskCancelled propagation before paid I2V calls, zero
   duplicate paid I2V submits on ValueError/TypeError, upfront budget/shot
   reservation on failure, and immediate per-shot cache persistence.
3. High-precision narrative debt reconciler (full-key dedup, future-intent
   blocking, same-sentence co-occurrence, character-name & combat-verb
   filtering, long_tail_payoff protection, and state_writeback wiring).
4. Inline rewriter finish_reason/truncated reporting and offline_rule vs
   offline_fallback error distinction (sync + SSE streaming).
5. Batch generation accurate completion status and current_chapter protection
   when tail chapters fail or produce empty output.
"""

from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from src.novel.agents.state_writeback import state_writeback_node
from src.novel.config import NovelConfig
from src.novel.pipeline import NovelPipeline
from src.novel.services.debt_reconciler import (
    _normalize_debt_key,
    reconcile_chapter_debts,
    reconcile_novel_debts,
)
from src.novel.services.inline_rewriter import (
    OFFLINE_FALLBACK_NOTICE,
    inline_rewrite_passage,
    stream_inline_rewrite_passage,
)
from src.novel.services.obligation_tracker import ObligationTracker
from src.task_queue.db import TaskDB
from src.task_queue.models import TaskStatus, TaskType
from src.task_queue.routes import register_task_routes
from src.task_queue.workers import (
    _ALLOWED_API_KEY_ENVS,
    _ALLOWED_ENV_KEYS,
    TaskCancelled,
    run_task,
)
from src.tts.audio_drama import DramaLine
from src.utils.api_keys import clear_thread_keys, get_api_key
from src.video.novel_to_storyboard import (
    ChapterStoryboard,
    StoryboardShot,
    load_storyboard,
    save_storyboard,
)
from src.video.storyboard_renderer import (
    _call_video_generator,
    render_storyboard_to_video,
    shot_i2v_clip_path,
)
from src.videogen.video_generator import VideoResult

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


# ---------------------------------------------------------------------------
# Offline Helpers
# ---------------------------------------------------------------------------


def _write_sine_wav(
    path: Path,
    duration_sec: float = 0.25,
    freq_hz: float = 440.0,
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
    _write_sine_wav(seg_path, duration_sec=0.25, freq_hz=440.0)


def _create_storyboard_project(tmp_path: Path, ai_shot_count: int = 3) -> Path:
    novel_dir = tmp_path / "workspace" / "novels" / "novel_v410_i2v"
    (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)
    (novel_dir / "storyboards").mkdir(parents=True, exist_ok=True)

    (novel_dir / "novel.json").write_text(
        json.dumps(
            {
                "novel_id": "novel_v410_i2v",
                "title": "霜刃破空",
                "genre": "仙侠",
                "characters": [{"name": "林尘", "role": "主角"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (novel_dir / "chapters" / "chapter_001.txt").write_text(
        "林尘挥剑劈开雷云。", encoding="utf-8"
    )

    shots: list[StoryboardShot] = []
    for idx in range(1, ai_shot_count + 1):
        img_path = novel_dir / "storyboards" / f"chapter_001_shot_{idx:02d}.png"
        Image.new("RGB", (180, 320), color=(30 * idx, 60, 100)).save(
            img_path, format="PNG"
        )
        shots.append(
            StoryboardShot(
                shot_id=idx,
                narration=f"第{idx}镜雷光炸裂，剑势逼人。",
                visual_prompt=f"国风仙侠动作镜头第{idx}镜，雷霆剑光",
                camera="低机位仰拍",
                characters_in_shot=["林尘"],
                asset_mode="ai_video",
                duration_sec=2.0,
                image_path=str(img_path),
            )
        )

    sb = ChapterStoryboard(
        novel_id="novel_v410_i2v",
        chapter_number=1,
        title="剑破雷云",
        style="国风仙侠电影感",
        shots=shots,
    )
    save_storyboard(novel_dir, sb)
    return novel_dir


def _make_tiny_mp4(out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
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
            "color=c=0x1e3a5f:s=180x320:r=8:d=0.5",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(out_path),
        ],
        check=True,
    )
    return out_path


# ===========================================================================
# 1. Task Queue Cancellation, Atomic Claim & Key Whitelist
# ===========================================================================


class TestTaskCancellationAndAtomicClaim:
    def test_claim_pending_task_atomic_and_terminal_guard(self, tmp_path: Path):
        db = TaskDB(db_path=tmp_path / "tasks.db")
        task = db.create_task(TaskType.novel_create, {"theme": "修仙"})

        # First atomic claim succeeds; second claim fails because status is now running
        assert db.claim_pending_task(task.task_id) is True
        assert db.get_task(task.task_id).status == TaskStatus.running
        assert db.claim_pending_task(task.task_id) is False

        # Cancel running task; subsequent update_status cannot overwrite terminal cancelled
        db.update_status(task.task_id, TaskStatus.cancelled)
        assert db.get_task(task.task_id).status == TaskStatus.cancelled

        db.update_status(task.task_id, TaskStatus.running)
        assert db.get_task(task.task_id).status == TaskStatus.cancelled

        db.update_status(task.task_id, TaskStatus.completed, result='{"stolen": true}')
        rec = db.get_task(task.task_id)
        assert rec.status == TaskStatus.cancelled
        assert rec.result is None

        db.update_status(task.task_id, TaskStatus.failed, error="late error")
        assert db.get_task(task.task_id).status == TaskStatus.cancelled

    def test_cancelled_pending_task_never_runs_dispatch(self, tmp_path: Path):
        db = TaskDB(db_path=tmp_path / "tasks_cancel.db")
        task = db.create_task(TaskType.novel_create, {"genre": "玄幻", "theme": "测试"})
        db.update_status(task.task_id, TaskStatus.cancelled)

        with patch("src.task_queue.workers._dispatch") as mock_dispatch:
            run_task(task.task_id, task.task_type, dict(task.params), db)

        mock_dispatch.assert_not_called()
        rec = db.get_task(task.task_id)
        assert rec is not None
        assert rec.status == TaskStatus.cancelled

    def test_cancel_route_cancels_queued_future_and_prevents_execution(
        self, tmp_path: Path
    ):
        db = TaskDB(db_path=tmp_path / "route_cancel.db")
        executor = ThreadPoolExecutor(max_workers=1)
        started_t1 = threading.Event()
        release_t1 = threading.Event()
        dispatched_ids: list[str] = []

        def fake_dispatch(task_type, params, progress_cb):
            label = params.get("label", "")
            dispatched_ids.append(label)
            if label == "t1":
                started_t1.set()
                release_t1.wait(timeout=5)
            return {"label": label}

        app = FastAPI()
        register_task_routes(
            app,
            get_db=lambda: db,
            get_executor=lambda: executor,
            get_runner=lambda: run_task,
        )
        client = TestClient(app)

        try:
            with patch("src.task_queue.workers._dispatch", side_effect=fake_dispatch):
                r1 = client.post(
                    "/api/tasks",
                    json={"task_type": "novel_create", "params": {"label": "t1"}},
                )
                assert r1.status_code == 201
                assert started_t1.wait(timeout=3), "t1 did not start in worker pool"

                # t2 is queued behind t1 in the single-worker executor
                r2 = client.post(
                    "/api/tasks",
                    json={"task_type": "novel_create", "params": {"label": "t2"}},
                )
                assert r2.status_code == 201
                t2_id = r2.json()["task_id"]

                # Cancel t2 while it is still queued pending
                rc = client.post(f"/api/tasks/{t2_id}/cancel")
                assert rc.status_code == 200
                assert rc.json()["msg"] == "Cancelled"
                assert db.get_task(t2_id).status == TaskStatus.cancelled

                # Release t1 and wait for pool to drain
                release_t1.set()
                executor.shutdown(wait=True)

            assert dispatched_ids == ["t1"]
            assert db.get_task(t2_id).status == TaskStatus.cancelled
        finally:
            release_t1.set()
            executor.shutdown(wait=False)

    def test_kimi_coding_api_key_allowed_in_async_worker(self, tmp_path: Path):
        assert "KIMI_CODING_API_KEY" in _ALLOWED_API_KEY_ENVS
        assert "KIMI_CODING_API_KEY" in _ALLOWED_ENV_KEYS

        db = TaskDB(db_path=tmp_path / "kimi_key.db")
        task = db.create_task(TaskType.novel_create, {"theme": "测试"})
        captured: dict[str, Any] = {}

        def fake_dispatch(task_type, params, progress_cb):
            captured["kimi_key"] = get_api_key("KIMI_CODING_API_KEY")
            return {"ok": True}

        clear_thread_keys()
        with patch("src.task_queue.workers._dispatch", side_effect=fake_dispatch):
            run_task(
                task.task_id,
                task.task_type,
                {"theme": "测试", "_keys": {"KIMI_CODING_API_KEY": "sk-kimi-coding-123"}},
                db,
            )

        assert captured["kimi_key"] == "sk-kimi-coding-123"
        assert get_api_key("KIMI_CODING_API_KEY") != "sk-kimi-coding-123"
        assert db.get_task(task.task_id).status == TaskStatus.completed


# ===========================================================================
# 2. Storyboard Renderer Cancellation, Zero Duplicate Submit & Budget Guards
# ===========================================================================


class TestStoryboardRendererHardening:
    def test_call_video_generator_does_not_retry_on_value_error_or_type_error(
        self, tmp_path: Path
    ):
        img = tmp_path / "frame.png"
        img.write_bytes(b"png")

        class _ExplodingVideoGen:
            def __init__(self, exc: Exception) -> None:
                self.exc = exc
                self.call_count = 0

            def generate(
                self,
                prompt: str,
                image_path: Path | None = None,
                duration: float = 2.0,
            ):
                self.call_count += 1
                raise self.exc

        # ValueError (e.g., SSRF blocked / download size limit exceeded) -> called ONCE
        vg_val = _ExplodingVideoGen(ValueError("下载视频大小超出上限"))
        with pytest.raises(ValueError, match="上限"):
            _call_video_generator(vg_val, "雷霆剑光", img, 3.0)
        assert vg_val.call_count == 1

        # TypeError raised inside generate() -> called ONCE
        vg_type = _ExplodingVideoGen(TypeError("unexpected backend payload"))
        with pytest.raises(TypeError, match="unexpected backend payload"):
            _call_video_generator(vg_type, "雷霆剑光", img, 3.0)
        assert vg_type.call_count == 1

    @pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
    def test_task_cancelled_propagates_and_stops_subsequent_paid_i2v_calls(
        self, tmp_path: Path
    ):
        novel_dir = _create_storyboard_project(tmp_path, ai_shot_count=3)
        cancel_after_first_shot = {"cancel": False}
        gen_calls: list[int] = []

        class _CountingGen:
            _provider_name = "siliconflow"
            _unit_cost_usd = 0.14

            def generate(
                self,
                prompt: str,
                image_path: Path | None = None,
                duration: float = 2.0,
            ) -> VideoResult:
                idx = len(gen_calls) + 1
                gen_calls.append(idx)
                cancel_after_first_shot["cancel"] = True
                mp4 = _make_tiny_mp4(tmp_path / f"paid_{idx}.mp4")
                return VideoResult(video_path=mp4, duration=0.5, width=180, height=320)

        def progress_cb(pct: float, msg: str = "") -> None:
            if cancel_after_first_shot["cancel"]:
                raise TaskCancelled("Cancelled by user after shot 1")

        with pytest.raises(TaskCancelled, match="Cancelled by user"):
            render_storyboard_to_video(
                novel_dir,
                1,
                use_multi_role_audio=False,
                use_ai_video=True,
                video_backend="siliconflow",
                max_ai_video_shots=3,
                video_gen=_CountingGen(),
                tts_fn=_fake_tts_fn,
                resolution=(180, 320),
                fps=8,
                transition="none",
                progress_callback=progress_cb,
            )

        # Paid I2V must only have been invoked for shot 1 — never shot 2 or 3!
        assert gen_calls == [1]

        # Shot 1's cache metadata MUST already be persisted on disk despite cancellation!
        sb_reloaded = load_storyboard(novel_dir, 1)
        assert sb_reloaded is not None
        assert sb_reloaded.shots[0].i2v_clip_path == (
            f"storyboards/{shot_i2v_clip_path(novel_dir, 1, 1).name}"
        )
        assert sb_reloaded.shots[0].i2v_cache_key is not None
        assert sb_reloaded.shots[1].i2v_clip_path is None

    @pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
    def test_upfront_budget_reservation_counts_failed_submissions_and_persists_success(
        self, tmp_path: Path
    ):
        novel_dir = _create_storyboard_project(tmp_path, ai_shot_count=4)
        call_log: list[str] = []

        class _Shot1OkRestFailGen:
            _provider_name = "siliconflow"
            _unit_cost_usd = 0.20

            def generate(
                self,
                prompt: str,
                image_path: Path | None = None,
                duration: float = 2.0,
            ) -> VideoResult:
                call_log.append(prompt)
                if len(call_log) == 1:
                    mp4 = _make_tiny_mp4(tmp_path / "shot1_ok.mp4")
                    return VideoResult(video_path=mp4, duration=0.5, width=180, height=320)
                raise ValueError("remote download failed after billing")

        # Budget allows at most 2 shots ($0.45 / $0.20 = 2).
        # Shot 1 succeeds ($0.20), shot 2 fails ($0.20 STILL reserved -> $0.40 spent).
        # Shot 3 & 4 must be budget-skipped (NOT attempted!).
        res = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=False,
            use_ai_video=True,
            video_backend="siliconflow",
            max_ai_video_shots=5,
            max_ai_video_budget_usd=0.45,
            video_gen=_Shot1OkRestFailGen(),
            tts_fn=_fake_tts_fn,
            resolution=(180, 320),
            fps=8,
            transition="none",
        )

        # Only shot 1 (succeeded) and shot 2 (failed) were submitted; shot 3 & 4 skipped!
        assert len(call_log) == 2
        assert res["ai_video_generated"] == 2
        assert res["ai_video_shots"] == 1
        assert res["ai_video_budget_skipped"] == 2
        assert res["static_shots"] == 3
        assert res["estimated_ai_video_cost_usd"] == pytest.approx(0.40)

        # Verify shot 1 persisted cache is reused for $0 on re-run
        second_gen = MagicMock()
        second_gen._provider_name = "siliconflow"
        second_gen._unit_cost_usd = 0.20
        res2 = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=False,
            use_ai_video=True,
            video_backend="siliconflow",
            max_ai_video_shots=0,
            reuse_cached_i2v=True,
            video_gen=second_gen,
            tts_fn=_fake_tts_fn,
            resolution=(180, 320),
            fps=8,
            transition="none",
        )
        second_gen.generate.assert_not_called()
        assert res2["ai_video_cached_hits"] == 1
        assert res2["ai_video_shots"] == 1


# ===========================================================================
# 3. High-Precision Narrative Debt Reconciler
# ===========================================================================


class TestHighPrecisionDebtReconciler:
    def test_full_normalized_key_does_not_truncate_at_48_chars(self):
        prefix = "调查青云宗北境分舵失踪弟子与十年前雾城沉船案幕后交易账本线索并且核实所有涉案长老名单"
        desc_a = prefix + "中的外门执事王某去向"
        desc_b = prefix + "中的内门长老赵某去向"
        assert len(_normalize_debt_key(desc_a)) > 48
        assert _normalize_debt_key(desc_a) != _normalize_debt_key(desc_b)

        tracker = ObligationTracker(None)
        tracker.add_debt("d_long_a", 1, "pay_within_3", desc_a)
        tracker.add_debt("d_long_b", 2, "pay_within_3", desc_b)

        res = reconcile_chapter_debts(
            tracker, chapter_number=3, chapter_text="众人各自休整，无事发生。"
        )
        assert res["abandoned"] == 0
        assert tracker._mem_store["d_long_a"]["status"] == "pending"
        assert tracker._mem_store["d_long_b"]["status"] == "pending"

    def test_future_intent_markers_block_false_fulfillment(self):
        tracker = ObligationTracker(None)
        tracker.add_debt("d_future", 1, "pay_within_3", "查清失踪账本的伪造真相")

        for future_text in (
            "明天必须查清失踪真相。",
            "林砚打算明日动身，一定要查清失踪账本的伪造真相。",
            "他准备日后彻底解决失踪账本伪造真相一事。",
            "若能查清失踪账本的伪造真相便好。",
            "众人约定次日再查清失踪账本的伪造真相。",
        ):
            res = reconcile_chapter_debts(
                tracker, chapter_number=2, chapter_text=future_text
            )
            assert res["fulfilled"] == 0, f"Should NOT fulfill for: {future_text}"
            assert tracker._mem_store["d_future"]["status"] == "pending"

    def test_cross_sentence_signal_rejected(self):
        tracker = ObligationTracker(None)
        tracker.add_debt("d_cross", 1, "pay_within_3", "找到失踪账本并查清去向")

        res = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text="失踪账本仍未找到。小队完成了例行训练。",
        )
        assert res["fulfilled"] == 0
        assert tracker._mem_store["d_cross"]["status"] == "pending"

    def test_character_name_and_generic_combat_verb_cannot_false_fulfill(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            "d_sect_mystery",
            1,
            "pay_within_3",
            "林尘调查青云宗失踪弟子下落",
        )

        # Generic cultivation verb "突破" removed + character name excluded
        res1 = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text="林尘回到青云宗后突破到炼气三层。",
            character_names={"林尘"},
        )
        assert res1["fulfilled"] == 0
        assert tracker._mem_store["d_sect_mystery"]["status"] == "pending"

        # Even with "完成", mentioning character + location alone is insufficient
        res2 = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text="林尘回到青云宗后完成了早课。",
            character_names={"林尘"},
        )
        assert res2["fulfilled"] == 0
        assert tracker._mem_store["d_sect_mystery"]["status"] == "pending"

    def test_genuine_same_sentence_resolution_succeeds(self):
        tracker = ObligationTracker(None)
        tracker.add_debt("d_genuine", 1, "pay_within_3", "查清失踪账本的伪造真相")

        res = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text="次日已查清失踪账本的伪造真相。",
            character_names={"林砚"},
        )
        assert res["fulfilled"] == 1
        assert tracker._mem_store["d_genuine"]["status"] == "fulfilled"

    def test_long_tail_payoff_preserved_when_allow_long_tail_heuristic_false(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            "d_long_tail",
            1,
            "long_tail_payoff",
            "查清失踪账本的伪造真相",
        )

        # Default allow_long_tail_heuristic=False -> heuristic Step C does NOT fulfill
        res_default = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text="次日已查清失踪账本的伪造真相。",
        )
        assert res_default["fulfilled"] == 0
        assert tracker._mem_store["d_long_tail"]["status"] == "pending"

        # Step B (d1-2B) CAN still resolve long_tail_payoff
        mock_gate = MagicMock()
        mock_gate.evaluate.return_value = ({"debt_0": {"noul": 0.91}}, 12.0)
        res_d1 = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text="次日已查清失踪账本的伪造真相。",
            decision_gate=mock_gate,
        )
        assert res_d1["fulfilled"] == 1
        assert tracker._mem_store["d_long_tail"]["status"] == "fulfilled"

    def test_state_writeback_passes_character_names_and_protects_long_tail(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            "d_wb_long",
            1,
            "long_tail_payoff",
            "查清失踪账本的伪造真相",
        )
        tracker.add_debt(
            "d_wb_char",
            1,
            "pay_within_3",
            "林尘调查青云宗异常灵气来源",
        )

        state = {
            "current_chapter": 2,
            "current_chapter_text": (
                "次日已查清失踪账本的伪造真相。"
                "林尘回到青云宗后突破到炼气三层。"
            ),
            "characters": [{"name": "林尘", "role": "主角"}],
            "world_setting": {},
            "outline": {"chapters": [{"chapter_number": 2, "title": "测试章"}]},
            "obligation_tracker": tracker,
        }

        with patch(
            "src.llm.llm_client.create_llm_client",
            side_effect=RuntimeError("offline"),
        ):
            state_writeback_node(state)

        assert tracker._mem_store["d_wb_long"]["status"] == "pending"
        assert tracker._mem_store["d_wb_char"]["status"] == "pending"

    def test_reconcile_novel_debts_loads_character_names_from_novel_json(
        self, tmp_path: Path
    ):
        from src.novel.storage.structured_db import StructuredDB

        novel_dir = tmp_path / "novels" / "novel_chars_rec"
        (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)
        (novel_dir / "novel.json").write_text(
            json.dumps(
                {
                    "title": "宗门迷案",
                    "characters": [{"name": "林尘", "role": "主角"}],
                    "outline": {"chapters": [{"chapter_number": 1}, {"chapter_number": 2}]},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (novel_dir / "chapters" / "chapter_001.txt").write_text("开端。", encoding="utf-8")
        (novel_dir / "chapters" / "chapter_002.txt").write_text(
            "林尘回到青云宗后突破到炼气三层。", encoding="utf-8"
        )

        db = StructuredDB(novel_dir / "memory.db")
        try:
            ObligationTracker(db).add_debt(
                "d_c1", 1, "pay_within_3", "林尘调查青云宗失踪弟子下落"
            )
        finally:
            db.close()

        res = reconcile_novel_debts(novel_dir, use_decision_gate=False)
        assert res["fulfilled_count"] == 0
        assert res["remaining_open"] == 1


# ===========================================================================
# 4. Inline Rewriter Truncation & Error vs Missing-Key Distinction
# ===========================================================================


@dataclass
class _FakeFinishResp:
    content: str
    model: str = "fake-model"
    finish_reason: str | None = "stop"


class TestInlineRewriterHardening:
    def test_sync_reports_finish_reason_and_truncated_flag(self):
        class _TruncatedLLM:
            def chat(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
                return _FakeFinishResp(
                    content="林砚凝视窗外骤雨，手指扣紧桌沿，正要推门而出",
                    finish_reason="length",
                )

        res = inline_rewrite_passage(
            "窗外下雨了，林砚准备推门出去看情况。",
            mode="expand",
            llm_client=_TruncatedLLM(),
        )
        assert res["generation_mode"] == "llm"
        assert res["finish_reason"] == "length"
        assert res["truncated"] is True
        assert "截断" in res["notice"]

        class _NormalLLM:
            def chat(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
                return _FakeFinishResp(
                    content="雨点拍打窗棂，林砚起身拉开了门。",
                    finish_reason="stop",
                )

        res_ok = inline_rewrite_passage(
            "窗外下雨了，林砚准备推门出去看情况。",
            mode="deai",
            llm_client=_NormalLLM(),
        )
        assert res_ok["finish_reason"] == "stop"
        assert res_ok["truncated"] is False
        assert res_ok["notice"] == ""

    def test_stream_reports_finish_reason_and_truncated_in_done_event(self):
        class _TruncatedChatOnlyLLM:
            def chat(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
                return _FakeFinishResp(
                    content="雨丝斜打在青石板上，林砚迈步走出檐下",
                    finish_reason="length",
                )

        events = list(
            stream_inline_rewrite_passage(
                "下雨了，林砚走出了屋檐下面。",
                mode="expand",
                llm_client=_TruncatedChatOnlyLLM(),
            )
        )
        done = events[-1]["data"]
        assert events[-1]["event"] == "done"
        assert done["finish_reason"] == "length"
        assert done["truncated"] is True

        class _TruncatedStreamLLM:
            def __init__(self) -> None:
                self.last_finish_reason = None

            def chat_stream(
                self, messages, temperature=0.7, json_mode=False, max_tokens=None
            ):
                yield "雨幕低垂，"
                yield "林砚尚未说完便被截断"
                self.last_finish_reason = "length"

        events_s = list(
            stream_inline_rewrite_passage(
                "下雨了，林砚开始说一段很长的话。",
                mode="expand",
                llm_client=_TruncatedStreamLLM(),
            )
        )
        done_s = events_s[-1]["data"]
        assert done_s["finish_reason"] == "length"
        assert done_s["truncated"] is True

    def test_llm_exception_uses_offline_fallback_not_missing_key_notice(self):
        class _BrokenLLM:
            def chat(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
                raise RuntimeError("HTTP 429 rate limit exceeded")

        res = inline_rewrite_passage(
            "他眼中不是恐惧，而是冷漠。",
            mode="deai",
            llm_client=_BrokenLLM(),
        )
        assert res["generation_mode"] == "offline_fallback"
        assert "大模型调用失败" in res["notice"]
        assert "HTTP 429 rate limit exceeded" in res["notice"]
        assert "未配置大模型 API Key" not in res["notice"]
        assert res["notice"] != OFFLINE_FALLBACK_NOTICE
        assert res["finish_reason"] is None
        assert res["truncated"] is False

    def test_true_no_key_still_reports_offline_rule(self, monkeypatch):
        for env_key in (
            "GEMINI_API_KEY",
            "DEEPSEEK_API_KEY",
            "SILICONFLOW_API_KEY",
            "OPENAI_API_KEY",
            "MOONSHOT_API_KEY",
            "KIMI_CODING_API_KEY",
            "MINIMAX_API_KEY",
            "ZHIPU_API_KEY",
        ):
            monkeypatch.delenv(env_key, raising=False)
        clear_thread_keys()

        res = inline_rewrite_passage("他眼中不是恐惧，而是冷漠。", mode="deai")
        assert res["generation_mode"] == "offline_rule"
        assert res["notice"] == OFFLINE_FALLBACK_NOTICE
        assert res["finish_reason"] is None
        assert res["truncated"] is False


# ===========================================================================
# 5. Batch Generation Accurate Completion Status
# ===========================================================================


def _make_outline(total_chapters: int = 3) -> dict[str, Any]:
    return {
        "template": "cyclic_upgrade",
        "acts": [
            {
                "name": "第一幕",
                "description": "开端",
                "start_chapter": 1,
                "end_chapter": total_chapters,
            }
        ],
        "volumes": [
            {
                "volume_number": 1,
                "title": "第一卷",
                "core_conflict": "冲突",
                "resolution": "解决",
                "chapters": list(range(1, total_chapters + 1)),
            }
        ],
        "chapters": [
            {
                "chapter_number": i,
                "title": f"第{i}章测试",
                "goal": f"目标{i}",
                "key_events": [f"事件{i}"],
                "estimated_words": 2000,
                "mood": "蓄力",
            }
            for i in range(1, total_chapters + 1)
        ],
    }


def _mock_nodes_with_writer(writer_fn):
    return {
        "novel_director": lambda s: {
            "outline": _make_outline(3),
            "total_chapters": 3,
            "current_chapter": 0,
            "should_continue": True,
            "style_name": "webnovel.shuangwen",
            "template": "cyclic_upgrade",
            "decisions": [],
            "errors": [],
            "completed_nodes": ["novel_director"],
        },
        "world_builder": lambda s: {
            "world_setting": {"era": "上古", "location": "九州", "rules": [], "terms": {}},
            "decisions": [],
            "errors": [],
            "completed_nodes": ["world_builder"],
        },
        "character_designer": lambda s: {
            "characters": [{"name": "林尘", "role": "主角"}],
            "decisions": [],
            "errors": [],
            "completed_nodes": ["character_designer"],
        },
        "chapter_planner": lambda s: {
            "current_scenes": [{"scene_number": 1, "target_words": 800, "summary": "场景1"}],
            "decisions": [],
            "errors": [],
            "completed_nodes": ["chapter_planner"],
        },
        "writer": writer_fn,
        "reviewer": lambda s: {
            "current_chapter_quality": {
                "need_rewrite": False,
                "rule_check": {"passed": True},
                "issues": [],
            },
            "decisions": [],
            "errors": [],
            "completed_nodes": ["reviewer"],
        },
    }


def _seed_offline_novel_project(
    pipe: NovelPipeline, novel_id: str = "novel_v410_batch", total_chapters: int = 3
) -> tuple[str, str]:
    """Create a minimal offline novel project + checkpoint without calling any LLM."""
    fm = pipe._get_file_manager()
    outline = _make_outline(total_chapters)
    characters = [{"name": "林尘", "role": "主角"}]
    world_setting = {"era": "上古", "location": "九州", "rules": [], "terms": {}}
    novel_data = {
        "novel_id": novel_id,
        "title": "批量测试",
        "genre": "玄幻",
        "theme": "测试",
        "target_words": 15000,
        "status": "initialized",
        "current_chapter": 0,
        "outline": outline,
        "characters": characters,
        "world_setting": world_setting,
        "style_name": "webnovel.shuangwen",
        "template": "cyclic_upgrade",
    }
    fm.save_novel(novel_id, novel_data)
    state = {
        "genre": "玄幻",
        "theme": "测试",
        "target_words": 15000,
        "style_name": "webnovel.shuangwen",
        "template": "cyclic_upgrade",
        "novel_id": novel_id,
        "workspace": pipe.workspace,
        "config": pipe.config.model_dump(),
        "current_chapter": 0,
        "total_chapters": total_chapters,
        "review_interval": 5,
        "silent_mode": True,
        "auto_approve_threshold": 6.0,
        "max_retries": 2,
        "outline": outline,
        "world_setting": world_setting,
        "characters": characters,
        "chapters": [],
        "decisions": [],
        "errors": [],
        "completed_nodes": [],
        "retry_counts": {},
        "should_continue": True,
    }
    pipe._save_checkpoint(novel_id, state)
    return novel_id, str(pipe._novel_dir(novel_id))


class TestBatchGenerationCompletionStatus:
    def test_failed_tail_chapter_does_not_mark_novel_completed_or_advance_current_chapter(
        self, tmp_path: Path
    ):
        ws = str(tmp_path / "workspace")
        pipe = NovelPipeline(config=NovelConfig(), workspace=ws)
        novel_id, project_path = _seed_offline_novel_project(pipe, "novel_fail_tail", 3)

        def writer_fail_tail(state: dict) -> dict:
            ch = state.get("current_chapter", 1)
            if ch == 3:
                raise RuntimeError("tail chapter LLM failure")
            return {
                "current_chapter_text": f"第{ch}章完整正文内容。" * 20,
                "decisions": [],
                "errors": [],
                "completed_nodes": ["writer"],
            }

        nodes = _mock_nodes_with_writer(writer_fail_tail)
        with (
            patch("src.novel.agents.graph._get_node_functions", return_value=nodes),
            patch("src.novel.agents.graph._LANGGRAPH_AVAILABLE", False),
        ):
            res = pipe.generate_chapters(
                project_path, start_chapter=1, end_chapter=3, silent=True
            )

        assert res["status"] == "partial"
        assert res["chapters_generated"] == [1, 2]
        novel_data = pipe._get_file_manager().load_novel(novel_id)
        assert novel_data["status"] != "completed"
        assert novel_data["current_chapter"] == 2
        ckpt = pipe._load_checkpoint(novel_id)
        assert ckpt["current_chapter"] == 2

    def test_empty_tail_chapter_does_not_mark_completed_or_advance_current_chapter(
        self, tmp_path: Path
    ):
        ws = str(tmp_path / "workspace")
        pipe = NovelPipeline(config=NovelConfig(), workspace=ws)
        novel_id, project_path = _seed_offline_novel_project(pipe, "novel_empty_tail", 3)

        def writer_empty_tail(state: dict) -> dict:
            ch = state.get("current_chapter", 1)
            if ch == 3:
                return {
                    "current_chapter_text": "   ",
                    "decisions": [],
                    "errors": [],
                    "completed_nodes": ["writer"],
                }
            return {
                "current_chapter_text": f"第{ch}章完整正文内容。" * 20,
                "decisions": [],
                "errors": [],
                "completed_nodes": ["writer"],
            }

        nodes = _mock_nodes_with_writer(writer_empty_tail)
        with (
            patch("src.novel.agents.graph._get_node_functions", return_value=nodes),
            patch("src.novel.agents.graph._LANGGRAPH_AVAILABLE", False),
        ):
            res = pipe.generate_chapters(
                project_path, start_chapter=1, end_chapter=3, silent=True
            )

        assert res["status"] == "partial"
        assert res["chapters_generated"] == [1, 2]
        novel_data = pipe._get_file_manager().load_novel(novel_id)
        assert novel_data["status"] != "completed"
        assert novel_data["current_chapter"] == 2
        ckpt = pipe._load_checkpoint(novel_id)
        assert ckpt["current_chapter"] == 2

    def test_all_chapters_non_empty_marks_novel_completed(self, tmp_path: Path):
        ws = str(tmp_path / "workspace")
        pipe = NovelPipeline(config=NovelConfig(), workspace=ws)
        novel_id, project_path = _seed_offline_novel_project(pipe, "novel_all_ok", 3)

        def writer_all_ok(state: dict) -> dict:
            ch = state.get("current_chapter", 1)
            return {
                "current_chapter_text": f"第{ch}章完整正文内容。" * 20,
                "decisions": [],
                "errors": [],
                "completed_nodes": ["writer"],
            }

        nodes = _mock_nodes_with_writer(writer_all_ok)
        with (
            patch("src.novel.agents.graph._get_node_functions", return_value=nodes),
            patch("src.novel.agents.graph._LANGGRAPH_AVAILABLE", False),
        ):
            res = pipe.generate_chapters(
                project_path, start_chapter=1, end_chapter=3, silent=True
            )

        assert res["status"] == "success"
        assert res["chapters_generated"] == [1, 2, 3]
        novel_data = pipe._get_file_manager().load_novel(novel_id)
        assert novel_data["status"] == "completed"
        assert novel_data["current_chapter"] == 3
