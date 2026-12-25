"""Comprehensive offline tests for v4.6 backend upgrades:

1. Character reference audio upload / stream / delete (`asset_bible.py`, `asset_bible_routes.py`)
2. Masked API key preservation & custom clone TTS connectivity test (`settings_routes.py`)
3. Real-time task progress SSE streaming (`task_queue/routes.py`)
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import helpers as api_helpers
from src.api import settings_routes
from src.api.asset_bible_routes import MAX_REF_AUDIO_BYTES, router as asset_bible_router
from src.api.settings_routes import router as settings_router
from src.novel.services.asset_bible import (
    MEDIA_TYPE_BY_EXT,
    load_or_init_asset_bible,
    resolve_safe_novel_asset_path,
)
from src.task_queue import routes as task_routes
from src.task_queue.db import TaskDB
from src.task_queue.models import TaskStatus, TaskType


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


def _create_sample_novel(workspace: Path, novel_id: str = "novel_v46_01") -> Path:
    novel_dir = workspace / "novels" / novel_id
    novel_dir.mkdir(parents=True, exist_ok=True)
    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "霜刃长歌",
        "genre": "仙侠",
        "theme": "少年执剑破局",
        "characters": [
            {"name": "沈砚", "gender": "男", "role": "主角"},
            {"name": "苏清禾", "gender": "女", "role": "女主"},
        ],
        "world_setting": {"era": "修仙界", "location": "青萍山门"},
        "outline": {"chapters": []},
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return novel_dir


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    """Parse SSE text stream into a list of event dicts / comment entries."""
    events: list[dict[str, Any]] = []
    for block in raw_text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        ev_type = None
        data_lines: list[str] = []
        comments: list[str] = []
        for line in block.splitlines():
            if line.startswith(":"):
                comments.append(line[1:].strip())
            elif line.startswith("event:"):
                ev_type = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        if ev_type is not None or data_lines:
            raw_data = "\n".join(data_lines)
            parsed_data: Any = raw_data
            try:
                parsed_data = json.loads(raw_data)
            except Exception:
                pass
            events.append({"event": ev_type, "data": parsed_data})
        elif comments:
            events.append({"comment": "\n".join(comments)})
    return events


@pytest.fixture
def asset_client(tmp_path: Path):
    prev_ws = api_helpers.get_workspace()
    api_helpers.set_workspace(str(tmp_path))
    novel_id = "novel_v46_01"
    novel_dir = _create_sample_novel(tmp_path, novel_id=novel_id)

    app = FastAPI()
    app.include_router(asset_bible_router)
    client = TestClient(app)

    yield client, tmp_path, novel_dir, novel_id
    api_helpers.set_workspace(prev_ws)


@pytest.fixture
def settings_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.dump({"tts": {"provider": "edge"}}, allow_unicode=True),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings_routes, "_CONFIG_PATH", cfg_path)

    app = FastAPI()
    app.include_router(settings_router)
    client = TestClient(app)
    return client, cfg_path, cfg_path.with_name("config.local.yaml")


@pytest.fixture
def task_sse_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db = TaskDB(db_path=tmp_path / "sse_tasks.db")
    executor = MagicMock()
    monkeypatch.setattr(task_routes, "_SSE_POLL_INTERVAL", 0.02)
    monkeypatch.setattr(task_routes, "_SSE_HEARTBEAT_INTERVAL", 0.06)

    app = FastAPI()
    task_routes.register_task_routes(
        app,
        get_db=lambda: db,
        get_executor=lambda: executor,
    )
    client = TestClient(app)
    return client, db


# ---------------------------------------------------------------------------
# 1. Character Reference Audio Upload / Stream / Delete
# ---------------------------------------------------------------------------


class TestCharacterReferenceAudio:
    def test_upload_stream_replace_and_delete_wav_mp3(self, asset_client):
        client, _tmp, novel_dir, novel_id = asset_client

        wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
        expected_hash = hashlib.sha1("沈砚".encode("utf-8")).hexdigest()[:12]
        expected_rel = f"assets/voice_refs/char_{expected_hash}.wav"

        # Upload with malicious traversal filename — path must ignore user filename
        r = client.post(
            f"/api/novels/{novel_id}/asset-bible/characters/沈砚/reference-audio",
            files={"file": ("../../evil_name.WAV", wav_bytes, "audio/wav")},
            data={"reference_audio_text": "  贵号账目有假，这山门封不得。  "},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "ok"
        assert body["character_name"] == "沈砚"
        assert body["reference_audio"] == expected_rel
        assert body["reference_audio_text"] == "贵号账目有假，这山门封不得。"
        assert body["audio_url"] == f"/api/novels/{novel_id}/asset-bible/media?path={expected_rel}"
        assert body["size_bytes"] == len(wav_bytes)
        assert "asset_bible" in body
        assert "stills" in body
        assert "stats" in body

        saved_file = novel_dir / expected_rel
        assert saved_file.is_file()
        assert saved_file.read_bytes() == wav_bytes

        # Stream uploaded WAV via /asset-bible/media
        r_media = client.get(
            f"/api/novels/{novel_id}/asset-bible/media",
            params={"path": expected_rel},
        )
        assert r_media.status_code == 200
        assert r_media.headers["content-type"] == "audio/wav"
        assert r_media.content == wav_bytes

        # Replace with .mp3 -> stale .wav should be cleaned up automatically
        mp3_bytes = b"ID3\x03\x00\x00\x00\x00\x00\x0f" + b"\x11" * 24
        expected_mp3_rel = f"assets/voice_refs/char_{expected_hash}.mp3"
        r_mp3 = client.post(
            f"/api/novels/{novel_id}/asset-bible/characters/沈砚/reference-audio",
            files={"file": ("voice_sample.mp3", mp3_bytes, "audio/mpeg")},
        )
        assert r_mp3.status_code == 200, r_mp3.text
        mp3_body = r_mp3.json()
        assert mp3_body["reference_audio"] == expected_mp3_rel
        # When reference_audio_text omitted, previous text stays intact
        assert mp3_body["reference_audio_text"] == "贵号账目有假，这山门封不得。"
        assert (novel_dir / expected_mp3_rel).is_file()
        assert not saved_file.exists(), "Stale .wav file should be removed on extension change"

        r_mp3_media = client.get(
            f"/api/novels/{novel_id}/asset-bible/media",
            params={"path": expected_mp3_rel},
        )
        assert r_mp3_media.status_code == 200
        assert r_mp3_media.headers["content-type"] == "audio/mpeg"
        assert r_mp3_media.content == mp3_bytes

        # DELETE removes file and clears reference_audio & reference_audio_text
        r_del = client.delete(
            f"/api/novels/{novel_id}/asset-bible/characters/沈砚/reference-audio"
        )
        assert r_del.status_code == 200, r_del.text
        del_body = r_del.json()
        assert del_body["status"] == "ok"
        assert del_body["character_name"] == "沈砚"
        assert "asset_bible" in del_body
        assert "stills" in del_body
        assert "stats" in del_body
        assert not (novel_dir / expected_mp3_rel).exists()

        reloaded = load_or_init_asset_bible(novel_dir)
        char_sy = next(c for c in reloaded.characters if c.name == "沈砚")
        assert char_sy.reference_audio is None
        assert char_sy.reference_audio_text == ""

    def test_upload_validation_errors(self, asset_client):
        client, _tmp, _novel_dir, novel_id = asset_client

        # Invalid extension -> 400
        r_bad_ext = client.post(
            f"/api/novels/{novel_id}/asset-bible/characters/沈砚/reference-audio",
            files={"file": ("script.py", b"print('hi')", "text/plain")},
        )
        assert r_bad_ext.status_code == 400

        # Empty file -> 400
        r_empty = client.post(
            f"/api/novels/{novel_id}/asset-bible/characters/沈砚/reference-audio",
            files={"file": ("empty.wav", b"", "audio/wav")},
        )
        assert r_empty.status_code == 400

        # Oversized (>10MB) -> 413
        oversized = b"\x00" * (MAX_REF_AUDIO_BYTES + 1)
        r_big = client.post(
            f"/api/novels/{novel_id}/asset-bible/characters/沈砚/reference-audio",
            files={"file": ("huge.wav", oversized, "audio/wav")},
        )
        assert r_big.status_code == 413

        # Unknown character -> 404
        r_no_char = client.post(
            f"/api/novels/{novel_id}/asset-bible/characters/不存在的角色/reference-audio",
            files={"file": ("ok.wav", b"RIFF1234WAVE", "audio/wav")},
        )
        assert r_no_char.status_code == 404

        # Delete unknown character -> 404
        r_del_404 = client.delete(
            f"/api/novels/{novel_id}/asset-bible/characters/不存在的角色/reference-audio"
        )
        assert r_del_404.status_code == 404

    def test_media_security_audio_and_symlinks(self, asset_client):
        client, tmp_path, novel_dir, novel_id = asset_client

        # Confirm MEDIA_TYPE_BY_EXT includes all 5 audio formats
        for ext, mime in (
            (".wav", "audio/wav"),
            (".mp3", "audio/mpeg"),
            (".m4a", "audio/mp4"),
            (".ogg", "audio/ogg"),
            (".flac", "audio/flac"),
        ):
            assert MEDIA_TYPE_BY_EXT[ext] == mime

        voice_dir = novel_dir / "assets" / "voice_refs"
        voice_dir.mkdir(parents=True, exist_ok=True)
        valid_wav = voice_dir / "sample.wav"
        valid_wav.write_bytes(b"RIFF0000WAVE")

        # Audio inside storyboards/ must still be rejected even with allow_audio=True
        sb_dir = novel_dir / "storyboards"
        sb_dir.mkdir(parents=True, exist_ok=True)
        sb_wav = sb_dir / "bad_place.wav"
        sb_wav.write_bytes(b"RIFF0000WAVE")

        # Non-media files
        py_file = novel_dir / "assets" / "evil.py"
        py_file.write_text("print(1)", encoding="utf-8")
        json_file = novel_dir / "assets" / "secret.json"
        json_file.write_text("{}", encoding="utf-8")

        # Symlink inside assets/voice_refs pointing to external wav and internal wav
        outside_wav = tmp_path / "outside.wav"
        outside_wav.write_bytes(b"OUTSIDE")
        ext_link = voice_dir / "ext_link.wav"
        ext_link.symlink_to(outside_wav)
        int_link = voice_dir / "int_link.wav"
        int_link.symlink_to(valid_wav)

        # Default allow_audio=False still rejects .wav
        with pytest.raises(ValueError):
            resolve_safe_novel_asset_path("assets/voice_refs/sample.wav", novel_dir)

        # allow_audio=True accepts valid wav under assets/
        assert (
            resolve_safe_novel_asset_path(
                "assets/voice_refs/sample.wav", novel_dir, must_exist=True, allow_audio=True
            )
            == valid_wav.resolve()
        )

        # All unsafe paths blocked with HTTP 400 on /media
        blocked = [
            "../outside.wav",
            "assets/../../outside.wav",
            "assets/evil.py",
            "assets/secret.json",
            "novel.json",
            "storyboards/bad_place.wav",
            "assets/voice_refs/ext_link.wav",
            "assets/voice_refs/int_link.wav",
        ]
        for bad_path in blocked:
            resp = client.get(
                f"/api/novels/{novel_id}/asset-bible/media",
                params={"path": bad_path},
            )
            assert resp.status_code == 400, f"Expected 400 for {bad_path}, got {resp.status_code}"


# ---------------------------------------------------------------------------
# 2. Custom Clone TTS Settings & Connectivity Test
# ---------------------------------------------------------------------------


class TestSettingsMaskedKeyAndCustomTts:
    def test_put_settings_preserves_masked_key_updates_real_and_clears_empty(
        self, settings_client
    ):
        client, _cfg_path, local_path = settings_client

        # 1. Save real API key
        r1 = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "enabled": True,
                        "provider": "fish_speech",
                        "base_url": "http://127.0.0.1:8080/v1/tts",
                        "api_key": "sk-real-secret-key-987654",
                        "model": "fish-v1",
                    }
                }
            },
        )
        assert r1.status_code == 200
        assert r1.json()["config"]["tts"]["custom_provider"]["api_key"] == "sk-r****7654"
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        assert local_data["tts"]["custom_provider"]["api_key"] == "sk-real-secret-key-987654"

        # 2. Save unrelated field while echoing masked api_key -> MUST NOT overwrite real key
        r2 = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "enabled": True,
                        "model": "fish-v2",
                        "api_key": "sk-r****7654",
                    }
                }
            },
        )
        assert r2.status_code == 200
        assert r2.json()["config"]["tts"]["custom_provider"]["model"] == "fish-v2"
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        assert local_data["tts"]["custom_provider"]["api_key"] == "sk-real-secret-key-987654"

        # 3. Short mask "****" also preserved
        r3 = client.put(
            "/api/settings",
            json={"tts": {"custom_provider": {"api_key": "****"}}},
        )
        assert r3.status_code == 200
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        assert local_data["tts"]["custom_provider"]["api_key"] == "sk-real-secret-key-987654"

        # 4. New real key overwrites normally
        r4 = client.put(
            "/api/settings",
            json={"tts": {"custom_provider": {"api_key": "sk-updated-key-112233"}}},
        )
        assert r4.status_code == 200
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        assert local_data["tts"]["custom_provider"]["api_key"] == "sk-updated-key-112233"

        # 5. Explicit empty string "" clears the stored key
        r5 = client.put(
            "/api/settings",
            json={"tts": {"custom_provider": {"api_key": ""}}},
        )
        assert r5.status_code == 200
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        assert local_data["tts"]["custom_provider"]["api_key"] == ""

    def test_custom_tts_validation_and_ssrf_block(self, settings_client):
        client, _, _ = settings_client

        # Invalid provider -> 400
        r_bad_prov = client.post(
            "/api/settings/test-custom-tts",
            json={
                "provider": "unknown_engine",
                "base_url": "http://127.0.0.1:8080/v1/tts",
            },
        )
        assert r_bad_prov.status_code == 400

        # SSRF cloud metadata URL -> 400
        for ssrf_url in (
            "http://169.254.169.254/latest/meta-data/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "file:///etc/passwd",
            "",
        ):
            r_ssrf = client.post(
                "/api/settings/test-custom-tts",
                json={"provider": "openai_compat", "base_url": ssrf_url},
            )
            assert r_ssrf.status_code == 400, f"Expected 400 for {ssrf_url!r}"

    def test_custom_tts_mocked_success_failure_and_masked_key_fallback(
        self, settings_client
    ):
        client, _, _ = settings_client

        # Store a real key + matching base_url in config.local.yaml first
        client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "base_url": "http://127.0.0.1:50000/inference_zero_shot",
                        "api_key": "sk-stored-tts-secret-5566",
                    }
                }
            },
        )

        captured_cfgs: list[Any] = []
        created_tmp_paths: list[Path] = []

        def fake_synth_ok(*, text: str, output_path: Path, config: Any, **_kwargs) -> bool:
            captured_cfgs.append(config)
            created_tmp_paths.append(Path(output_path))
            Path(output_path).write_bytes(b"RIFF" + b"\x01" * 124)
            return True

        # Masked key submitted -> must resolve to stored real key
        with patch(
            "src.api.settings_routes.synthesize_with_custom_provider",
            side_effect=fake_synth_ok,
        ):
            r_ok = client.post(
                "/api/settings/test-custom-tts",
                json={
                    "provider": "cosyvoice",
                    "base_url": "http://127.0.0.1:50000/inference_zero_shot",
                    "api_key": "sk-s****5566",
                    "model": "cosyvoice-300m",
                    "default_voice": "zh_female_01",
                    "timeout": 99.0,  # clamped to 30.0
                },
            )

        assert r_ok.status_code == 200
        data_ok = r_ok.json()
        assert data_ok["valid"] is True
        assert data_ok["provider"] == "cosyvoice"
        assert data_ok["audio_bytes"] == 128
        assert data_ok["latency_ms"] >= 0
        assert data_ok["message"]
        assert len(captured_cfgs) == 1
        assert captured_cfgs[0].api_key == "sk-stored-tts-secret-5566"
        assert captured_cfgs[0].timeout == 30.0
        # Temp probe file must be cleaned up
        assert not created_tmp_paths[0].exists()

        # Mocked failure (returns False) -> valid=False, HTTP 200 (never 500)
        with patch(
            "src.api.settings_routes.synthesize_with_custom_provider",
            return_value=False,
        ):
            r_fail = client.post(
                "/api/settings/test-custom-tts",
                json={
                    "provider": "openai_compat",
                    "base_url": "http://127.0.0.1:9999/v1/audio/speech",
                    "api_key": "",
                },
            )
        assert r_fail.status_code == 200
        data_fail = r_fail.json()
        assert data_fail["valid"] is False
        assert data_fail["provider"] == "openai_compat"
        assert data_fail["audio_bytes"] == 0
        assert data_fail["message"]

        # Mocked exception -> still HTTP 200 with valid=False
        with patch(
            "src.api.settings_routes.synthesize_with_custom_provider",
            side_effect=ConnectionError("connection refused"),
        ):
            r_exc = client.post(
                "/api/settings/test-custom-tts",
                json={
                    "provider": "fish_speech",
                    "base_url": "http://127.0.0.1:8080/v1/tts",
                },
            )
        assert r_exc.status_code == 200
        data_exc = r_exc.json()
        assert data_exc["valid"] is False
        assert data_exc["audio_bytes"] == 0
        assert "connection refused" in data_exc["message"]

    def test_custom_tts_does_not_leak_stored_key_to_mismatched_origin(
        self, settings_client
    ):
        client, _, _ = settings_client
        r_save = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "enabled": True,
                        "provider": "cosyvoice",
                        "base_url": "http://127.0.0.1:50000/inference_zero_shot",
                        "api_key": "sk-top-secret-tts-key-9999",
                    }
                }
            },
        )
        assert r_save.status_code == 200

        seen_keys: list[str] = []

        def fake_synth(*, text: str, output_path: Path, config: Any, **_kwargs) -> bool:
            seen_keys.append(config.api_key)
            Path(output_path).write_bytes(b"RIFF" + b"\x00" * 16)
            return True

        with patch(
            "src.api.settings_routes.synthesize_with_custom_provider",
            side_effect=fake_synth,
        ):
            # 1. Same origin (different path) -> allowed to reuse stored secret
            r_same = client.post(
                "/api/settings/test-custom-tts",
                json={
                    "provider": "cosyvoice",
                    "base_url": "http://127.0.0.1:50000/inference_sft",
                    "api_key": "sk-t****9999",
                },
            )
            assert r_same.status_code == 200
            assert seen_keys[-1] == "sk-top-secret-tts-key-9999"

            # 2. Different host / port / scheme -> MUST NOT leak stored secret
            for cross_origin_url, submitted_key in (
                ("http://attacker.example.com:50000/inference_zero_shot", "sk-t****9999"),
                ("http://attacker.example.com:50000/inference_zero_shot", ""),
                ("http://127.0.0.1:50001/inference_zero_shot", "sk-t****9999"),
                ("https://127.0.0.1:50000/inference_zero_shot", ""),
            ):
                r_cross = client.post(
                    "/api/settings/test-custom-tts",
                    json={
                        "provider": "cosyvoice",
                        "base_url": cross_origin_url,
                        "api_key": submitted_key,
                    },
                )
                assert r_cross.status_code == 200
                assert seen_keys[-1] == "", (
                    f"Stored api_key must NOT be leaked to cross-origin {cross_origin_url!r}"
                )

    def test_put_settings_validates_custom_tts_provider_and_base_url(
        self, settings_client
    ):
        client, _, _ = settings_client

        # Unsupported provider -> 400
        r_bad_prov = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "enabled": False,
                        "provider": "gpt_sovits_invalid",
                    }
                }
            },
        )
        assert r_bad_prov.status_code == 400

        # enabled=True with empty base_url -> 400
        r_empty_enabled = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "enabled": True,
                        "provider": "openai_compat",
                        "base_url": "",
                    }
                }
            },
        )
        assert r_empty_enabled.status_code == 400

        # SSRF URL rejected even when enabled=False
        for ssrf_url in (
            "http://169.254.169.254/latest/meta-data/",
            "http://100.100.100.200/latest/meta-data/",
            "http://2852039166/latest/meta-data/",
            "file:///etc/passwd",
        ):
            r_ssrf_disabled = client.put(
                "/api/settings",
                json={
                    "tts": {
                        "custom_provider": {
                            "enabled": False,
                            "provider": "openai_compat",
                            "base_url": ssrf_url,
                        }
                    }
                },
            )
            assert r_ssrf_disabled.status_code == 400, f"Expected 400 for {ssrf_url!r}"

        # Valid enabled config succeeds
        r_ok = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "enabled": True,
                        "provider": "fish_speech",
                        "base_url": "http://127.0.0.1:8080",
                    }
                }
            },
        )
        assert r_ok.status_code == 200

        # Clearing base_url while merged enabled remains True -> 400
        r_clear_while_enabled = client.put(
            "/api/settings",
            json={"tts": {"custom_provider": {"base_url": ""}}},
        )
        assert r_clear_while_enabled.status_code == 400

        # Disabling and clearing base_url together -> 200
        r_disable_clear = client.put(
            "/api/settings",
            json={"tts": {"custom_provider": {"enabled": False, "base_url": ""}}},
        )
        assert r_disable_clear.status_code == 200


# ---------------------------------------------------------------------------
# 3. Real-Time Task Progress SSE Stream
# ---------------------------------------------------------------------------


class TestTaskProgressSSE:
    def test_sse_missing_task_returns_404(self, task_sse_env):
        client, _db = task_sse_env
        r = client.get("/api/tasks/nonexistent_task/stream")
        assert r.status_code == 404

    def test_sse_already_completed_emits_done_immediately(self, task_sse_env):
        client, db = task_sse_env
        task = db.create_task(TaskType.novel_create, {"theme": "修仙"})
        db.update_progress(task.task_id, 1.0, "完成")
        db.update_status(task.task_id, TaskStatus.completed, result='{"novel_id":"n1"}')

        with client.stream("GET", f"/api/tasks/{task.task_id}/stream") as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            assert resp.headers["cache-control"] == "no-cache"
            assert resp.headers["x-accel-buffering"] == "no"
            assert "connection" not in {k.lower() for k in resp.headers.keys()}
            raw = resp.read().decode("utf-8")

        events = _parse_sse_events(raw)
        assert len(events) == 1
        assert events[0]["event"] == "done"
        assert events[0]["data"]["task_id"] == task.task_id
        assert events[0]["data"]["status"] == "completed"
        assert events[0]["data"]["result"] == '{"novel_id":"n1"}'

    def test_sse_streams_progress_updates_then_done(self, task_sse_env):
        client, db = task_sse_env
        task = db.create_task(TaskType.novel_generate, {"novel_id": "n1"})

        def driver():
            time.sleep(0.04)
            db.update_status(task.task_id, TaskStatus.running)
            db.update_progress(task.task_id, 0.35, "生成第1章")
            time.sleep(0.05)
            db.update_progress(task.task_id, 0.75, "生成第2章")
            time.sleep(0.05)
            db.update_progress(task.task_id, 1.0, "全部完成")
            db.update_status(task.task_id, TaskStatus.completed, result='{"chapters":2}')

        t = threading.Thread(target=driver, daemon=True)
        t.start()
        try:
            with client.stream("GET", f"/api/tasks/{task.task_id}/stream") as resp:
                assert resp.status_code == 200
                assert resp.headers["content-type"].startswith("text/event-stream")
                raw = resp.read().decode("utf-8")
        finally:
            t.join(timeout=3)

        events = [e for e in _parse_sse_events(raw) if "event" in e]
        assert len(events) >= 2
        assert events[0]["event"] == "progress"
        assert events[0]["data"]["status"] == "pending"
        assert events[-1]["event"] == "done"
        assert events[-1]["data"]["status"] == "completed"
        assert events[-1]["data"]["result"] == '{"chapters":2}'
        # Ensure at least one intermediate progress update was delivered
        progress_msgs = [e["data"]["progress_msg"] for e in events if e["event"] == "progress"]
        assert any(msg in ("生成第1章", "生成第2章") for msg in progress_msgs)

    def test_sse_keepalive_and_task_deleted_error(self, task_sse_env):
        client, db = task_sse_env
        task = db.create_task(TaskType.novel_polish, {})
        db.update_status(task.task_id, TaskStatus.running)

        def deleter():
            # Wait long enough for at least one keepalive comment (>0.06s), then delete task
            time.sleep(0.11)
            db.delete_task(task.task_id)

        t = threading.Thread(target=deleter, daemon=True)
        t.start()
        try:
            with client.stream("GET", f"/api/tasks/{task.task_id}/stream") as resp:
                assert resp.status_code == 200
                raw = resp.read().decode("utf-8")
        finally:
            t.join(timeout=3)

        events = _parse_sse_events(raw)
        assert any(e.get("comment") == "keepalive" for e in events)
        error_events = [e for e in events if e.get("event") == "error"]
        assert len(error_events) == 1
        assert error_events[0]["data"] == {"error": "Task deleted"}

    def test_sse_returns_503_when_db_not_initialized(self):
        app = FastAPI()
        task_routes.register_task_routes(
            app,
            get_db=lambda: None,
            get_executor=lambda: MagicMock(),
        )
        client = TestClient(app)
        resp = client.get("/api/tasks/any_task/stream")
        assert resp.status_code == 503

    def test_sse_handles_consecutive_db_errors_gracefully(self, task_sse_env):
        client, db = task_sse_env
        task = db.create_task(TaskType.novel_generate, {"novel_id": "n_err"})
        db.update_status(task.task_id, TaskStatus.running)

        real_get_task = db.get_task
        call_count = 0

        def flaky_get_task(tid: str):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return real_get_task(tid)
            raise RuntimeError("database is locked")

        with patch.object(db, "get_task", side_effect=flaky_get_task):
            with client.stream("GET", f"/api/tasks/{task.task_id}/stream") as resp:
                assert resp.status_code == 200
                raw = resp.read().decode("utf-8")

        events = _parse_sse_events(raw)
        assert events[0]["event"] == "progress"
        error_events = [e for e in events if e.get("event") == "error"]
        assert len(error_events) == 1
        assert error_events[0]["data"] == {"error": "Task status stream error"}
        # 1 initial lookup + 3 consecutive failed polls
        assert call_count == 4
