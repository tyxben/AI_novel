"""v4.10.0 Dual-Audit Hardening Sweep (Track A) regression tests.

Covers:
1. Claude P0-1: Web settings GET/PUT preserving outline.template/acts/volumes & world_setting.factions
2. Codex P0-1 / Claude P1-12: Custom TTS origin-bound credentials, Gemini header auth, audio payload validation
3. Codex P0-2 / P2-4: Audio drama reference_audio path sandboxing & Asset Bible auto-binding
4. Claude P1-5 / Codex P1-7: Atomic locked novel.json / chapter writes + ProjectUnitOfWork concurrency
5. Claude P1-10/11 / Codex P1-11 / P2: ALLOWED_API_KEY_ENVS, request_api_keys, contract aliases, conversations 404
6. Claude P1-14: `serve` lsof `-sTCP:LISTEN` flag so connected client PIDs are never killed
"""

from __future__ import annotations

import json
import math
import struct
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
import yaml
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import helpers as api_helpers
from src.api import settings_routes
from src.api.audio_drama_routes import router as audio_drama_router
from src.api.helpers import (
    ALLOWED_API_KEY_ENVS,
    configure_task_queue,
    request_api_keys,
    set_workspace,
)
from src.api.settings_routes import router as settings_router
from src.cli.server_commands import serve
from src.novel.services.asset_bible import (
    load_or_init_asset_bible,
    save_asset_bible,
)
from src.novel.storage.file_manager import FileManager
from src.novel.storage.unit_of_work import ProjectUnitOfWork
from src.tts.audio_drama import (
    AudioDramaScript,
    DramaLine,
    _default_tts_synthesize,
    render_audio_drama,
)
from src.tts.custom_voice_provider import (
    MAX_REF_AUDIO_BYTES,
    MAX_TTS_AUDIO_BYTES,
    CustomVoiceProviderConfig,
    load_configured_custom_tts,
    synthesize_with_custom_provider,
)
from src.utils.api_keys import clear_thread_keys, get_api_key, get_thread_keys


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


def _write_sine_wav(path: Path, duration_sec: float = 0.15) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sample_rate = 24000
    n_frames = max(1, int(sample_rate * duration_sec))
    frames = bytearray()
    for i in range(n_frames):
        val = int(10000 * math.sin(2.0 * math.pi * 440.0 * (i / sample_rate)))
        frames.extend(struct.pack("<h", val))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


def _create_rich_novel(workspace: Path, novel_id: str = "novel_v410") -> Path:
    novel_dir = workspace / "novels" / novel_id
    (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)
    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "霜刃破劫",
        "genre": "仙侠",
        "theme": "少年逆境悟道",
        "status": "generating",
        "current_chapter": 1,
        "world_setting": {
            "era": "上古修仙纪元",
            "location": "青萍洲",
            "rules": ["灵气潮汐"],
            "factions": [
                {"name": "青萍剑宗", "alignment": "正道"},
                {"name": "玄冥殿", "alignment": "魔道"},
            ],
            "power_system": {"tiers": ["炼气", "筑基", "金丹"]},
        },
        "characters": [
            {"character_id": "char_001", "name": "沈砚", "gender": "男", "role": "主角"},
            {"character_id": "char_002", "name": "苏清禾", "gender": "女", "role": "女主"},
        ],
        "outline": {
            "template": "cyclic_upgrade",
            "acts": [{"act": 1, "name": "起势篇"}],
            "volumes": [{"volume_number": 1, "title": "第一卷 青萍初鸣", "chapters": [1, 2]}],
            "main_storyline": {"protagonist_goal": "重振剑宗"},
            "chapters": [
                {"chapter_number": 1, "title": "山门风雪", "summary": "初试锋芒"},
            ],
        },
        "published_chapters": [],
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    ch1 = {
        "chapter_number": 1,
        "title": "山门风雪",
        "word_count": 38,
        "full_text": "风雪漫过青石阶。\n沈砚沉声道：“把剑还给我。”\n苏清禾轻声道：“小心身后！”",
    }
    (novel_dir / "chapters" / "chapter_001.json").write_text(
        json.dumps({k: v for k, v in ch1.items() if k != "full_text"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (novel_dir / "chapters" / "chapter_001.txt").write_text(
        ch1["full_text"], encoding="utf-8"
    )
    return novel_dir


@pytest.fixture
def api_env(tmp_path: Path):
    prev_ws = api_helpers.get_workspace()
    set_workspace(str(tmp_path))

    tasks: dict[str, Any] = {}
    mock_db = MagicMock()

    def _create_task(task_type, params):
        rec = MagicMock()
        rec.task_id = f"task_{len(tasks):04d}"
        rec.task_type = task_type
        rec.params = dict(params)
        tasks[rec.task_id] = rec
        return rec

    mock_db.create_task = MagicMock(side_effect=_create_task)
    mock_db.get_task = MagicMock(side_effect=lambda tid: tasks.get(tid))
    mock_executor = MagicMock()
    configure_task_queue(mock_db, mock_executor)

    from src.api.app import create_app

    client = TestClient(create_app())
    yield client, tmp_path, mock_db, mock_executor
    set_workspace(prev_ws)
    clear_thread_keys()


@pytest.fixture
def settings_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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


# ---------------------------------------------------------------------------
# 1. Claude P0-1: Web Settings GET/PUT Preserves Full Outline & World Setting
# ---------------------------------------------------------------------------


class TestNovelSettingsPreservation:
    def test_get_and_put_settings_roundtrip_preserves_template_acts_volumes_and_factions(
        self, api_env
    ):
        client, tmp_path, _db, _ex = api_env
        novel_dir = _create_rich_novel(tmp_path, "novel_p01")

        # GET must return FULL outline and world_setting (not stripped)
        r_get = client.get("/api/novels/novel_p01/settings")
        assert r_get.status_code == 200
        got = r_get.json()
        assert got["outline"]["template"] == "cyclic_upgrade"
        assert got["outline"]["acts"] == [{"act": 1, "name": "起势篇"}]
        assert got["outline"]["volumes"][0]["title"] == "第一卷 青萍初鸣"
        assert got["world_setting"]["factions"][0]["name"] == "青萍剑宗"
        assert got["world_setting"]["power_system"]["tiers"] == ["炼气", "筑基", "金丹"]

        # PUT partial outline & partial world_setting (like a Web form that only edits subset fields)
        r_put = client.put(
            "/api/novels/novel_p01/settings",
            json={
                "outline": {
                    "main_storyline": {"protagonist_goal": "斩灭玄冥殿"},
                    "chapters": [
                        {"chapter_number": 1, "title": "风雪归剑", "summary": "改写后的摘要"}
                    ],
                },
                "world_setting": {
                    "era": "太古末年",
                    "location": "北境寒渊",
                },
            },
        )
        assert r_put.status_code == 200
        assert r_put.json()["saved"] is True

        # Verify on-disk novel.json preserved unedited keys AND applied new edits
        saved = json.loads((novel_dir / "novel.json").read_text(encoding="utf-8"))
        assert saved["outline"]["template"] == "cyclic_upgrade"
        assert saved["outline"]["acts"] == [{"act": 1, "name": "起势篇"}]
        assert saved["outline"]["volumes"][0]["title"] == "第一卷 青萍初鸣"
        assert saved["outline"]["main_storyline"]["protagonist_goal"] == "斩灭玄冥殿"
        assert saved["outline"]["chapters"][0]["title"] == "风雪归剑"

        assert saved["world_setting"]["era"] == "太古末年"
        assert saved["world_setting"]["location"] == "北境寒渊"
        assert saved["world_setting"]["factions"][0]["name"] == "青萍剑宗"
        assert saved["world_setting"]["power_system"]["tiers"] == ["炼气", "筑基", "金丹"]


# ---------------------------------------------------------------------------
# 2. Codex P0-1 & Claude P1-12: Custom TTS Origin Isolation, Gemini Header, Audio Validation
# ---------------------------------------------------------------------------


class TestCustomTtsCredentialIsolationAndValidation:
    def test_put_settings_origin_change_clears_stored_api_key_and_env(
        self, settings_env
    ):
        client, cfg_path, local_path = settings_env

        # Seed config.yaml with an api_key_env as well
        cfg_path.write_text(
            yaml.dump(
                {
                    "tts": {
                        "custom_provider": {
                            "enabled": True,
                            "provider": "openai_compat",
                            "base_url": "http://127.0.0.1:8880/v1/audio/speech",
                            "api_key_env": "OLD_TTS_KEY",
                        }
                    }
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )

        # Save real api_key on origin A -> records api_key_origin in config.local.yaml
        r1 = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "enabled": True,
                        "provider": "openai_compat",
                        "base_url": "http://127.0.0.1:8880/v1/audio/speech",
                        "api_key": "sk-origin-a-secret-1234",
                    }
                }
            },
        )
        assert r1.status_code == 200
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        assert local_data["tts"]["custom_provider"]["api_key"] == "sk-origin-a-secret-1234"
        assert local_data["tts"]["custom_provider"]["api_key_origin"] == "http://127.0.0.1:8880"

        # Same origin with different path + masked key -> preserves key
        r_same = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "base_url": "http://127.0.0.1:8880/v2/speech",
                        "api_key": "sk-o****1234",
                    }
                }
            },
        )
        assert r_same.status_code == 200
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        assert local_data["tts"]["custom_provider"]["api_key"] == "sk-origin-a-secret-1234"

        # Different origin WITHOUT fresh key (masked key echoed by UI) -> MUST clear old creds!
        r_diff = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "base_url": "http://other-host.example.com:9000/v1/audio/speech",
                        "api_key": "sk-o****1234",
                    }
                }
            },
        )
        assert r_diff.status_code == 200
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        base_data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        assert local_data["tts"]["custom_provider"]["api_key"] == ""
        assert local_data["tts"]["custom_provider"]["api_key_env"] == ""
        assert local_data["tts"]["custom_provider"]["api_key_origin"] == ""
        assert base_data["tts"]["custom_provider"]["api_key_env"] == ""

    def test_load_and_synthesize_refuse_api_key_on_origin_mismatch(self, tmp_path: Path):
        # 1. load_configured_custom_tts strips api_key if api_key_origin != base_url origin
        mismatched_cfg = {
            "tts": {
                "custom_provider": {
                    "enabled": True,
                    "provider": "openai_compat",
                    "base_url": "http://evil.example.com:8880/v1/audio/speech",
                    "api_key": "sk-must-not-leak",
                    "api_key_origin": "http://127.0.0.1:8880",
                }
            }
        }
        with patch("src.tts.custom_voice_provider.load_config", return_value=mismatched_cfg):
            loaded = load_configured_custom_tts()
        assert loaded is not None
        assert loaded.api_key == ""

        # 2. synthesize_with_custom_provider refuses Authorization header on origin mismatch
        seen_headers: list[dict[str, str]] = []
        wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32

        def _fake_post(self, url, *, json=None, data=None, files=None, headers=None):
            seen_headers.append(dict(headers or {}))
            return httpx.Response(200, content=wav_bytes, request=httpx.Request("POST", url))

        cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="openai_compat",
            base_url="http://evil.example.com:8880/v1/audio/speech",
            api_key="sk-must-not-leak",
            api_key_origin="http://127.0.0.1:8880",
        )
        with (
            patch.object(httpx.Client, "post", _fake_post),
            patch("src.tts.custom_voice_provider.record_media_usage"),
        ):
            ok = synthesize_with_custom_provider("测试文本", tmp_path / "out.wav", config=cfg)
        assert ok is True
        assert "Authorization" not in seen_headers[0]

    def test_gemini_test_key_uses_header_not_query_string(self, settings_env):
        client, _cfg, _local = settings_env
        captured: dict[str, Any] = {}

        def _fake_get(url, *, headers=None, timeout=None):
            captured["url"] = url
            captured["headers"] = dict(headers or {})
            return httpx.Response(200, json={"models": []}, request=httpx.Request("GET", url))

        with patch("httpx.get", side_effect=_fake_get):
            r = client.post(
                "/api/settings/test-key",
                json={"provider": "gemini", "api_key": "AIza-super-secret-token"},
            )
        assert r.status_code == 200
        assert r.json()["status"] == "ok"
        assert "AIza-super-secret-token" not in captured["url"]
        assert "?key=" not in captured["url"]
        assert captured["headers"].get("x-goog-api-key") == "AIza-super-secret-token"

    @pytest.mark.parametrize(
        "payload,content_type",
        [
            (b"<html><body>502 Bad Gateway</body></html>", "text/html"),
            (b"  <!DOCTYPE html><html>err</html>", ""),
            (b'{"error": "invalid model"}', "application/json"),
            (b'  {"detail": "not found"}', ""),
            (b'[{"msg": "error"}]', ""),
            (b"plain text error page", "text/plain"),
            (b"NOT_AUDIO_RANDOM_BYTES_123456", ""),
        ],
    )
    def test_synthesize_rejects_html_json_and_non_audio_200_responses(
        self, tmp_path: Path, payload: bytes, content_type: str
    ):
        def _fake_post(self, url, **kwargs):
            hdrs = {"content-type": content_type} if content_type else {}
            return httpx.Response(
                200,
                content=payload,
                headers=hdrs,
                request=httpx.Request("POST", url),
            )

        cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="openai_compat",
            base_url="http://127.0.0.1:8880/v1/audio/speech",
        )
        out_path = tmp_path / "rejected.wav"
        with patch.object(httpx.Client, "post", _fake_post):
            ok = synthesize_with_custom_provider("测试", out_path, config=cfg)

        assert ok is False
        assert not out_path.exists()

    def test_synthesize_rejects_oversized_response_by_content_length(self, tmp_path: Path):
        def _fake_post(self, url, **kwargs):
            return httpx.Response(
                200,
                content=b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32,
                headers={"content-length": str(MAX_TTS_AUDIO_BYTES + 1)},
                request=httpx.Request("POST", url),
            )

        cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="openai_compat",
            base_url="http://127.0.0.1:8880/v1/audio/speech",
        )
        out_path = tmp_path / "too_big.wav"
        with patch.object(httpx.Client, "post", _fake_post):
            ok = synthesize_with_custom_provider("测试", out_path, config=cfg)
        assert ok is False
        assert not out_path.exists()


# ---------------------------------------------------------------------------
# 3. Codex P0-2 & P2-4: Reference Audio Path Sandboxing & Auto-Binding
# ---------------------------------------------------------------------------


class TestAudioDramaReferenceAudioSandboxing:
    @pytest.fixture
    def drama_client(self, tmp_path: Path):
        prev_ws = api_helpers.get_workspace()
        set_workspace(str(tmp_path))
        novel_dir = _create_rich_novel(tmp_path, "novel_drama_sec")

        app = FastAPI()
        app.include_router(audio_drama_router)
        client = TestClient(app)
        yield client, tmp_path, novel_dir, "novel_drama_sec"
        set_workspace(prev_ws)

    @pytest.mark.parametrize(
        "bad_ref",
        [
            "/etc/passwd",
            "../../secret.wav",
            "../outside.wav",
            "assets/../../outside.wav",
            "storyboards/shot_01.wav",
            "assets/voice_refs/evil.exe",
        ],
    )
    def test_put_script_and_render_reject_external_reference_audio(
        self, drama_client, bad_ref: str
    ):
        client, _tmp, _novel_dir, nid = drama_client
        malicious_script = {
            "novel_id": nid,
            "chapter_number": 1,
            "title": "山门风雪",
            "cast": [],
            "lines": [
                {
                    "index": 0,
                    "kind": "dialogue",
                    "speaker": "沈砚",
                    "text": "把剑还给我。",
                    "reference_audio": bad_ref,
                }
            ],
        }

        # PUT script rejects with HTTP 400
        r_put = client.put(
            f"/api/novels/{nid}/chapters/1/audio-drama/script",
            json={"script": malicious_script},
        )
        assert r_put.status_code == 400, f"PUT should reject {bad_ref!r}"

        # POST render rejects with HTTP 400
        r_render = client.post(
            f"/api/novels/{nid}/chapters/1/audio-drama/render",
            json={"script": malicious_script},
        )
        assert r_render.status_code == 400, f"render should reject {bad_ref!r}"

    def test_generate_and_render_auto_bind_asset_bible_reference_audio(
        self, drama_client
    ):
        client, _tmp, novel_dir, nid = drama_client
        ref_wav = _write_sine_wav(novel_dir / "assets" / "voice_refs" / "shenyan.wav")

        bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
        char_sy = next(c for c in bible.characters if c.name == "沈砚")
        char_sy.reference_audio = str(ref_wav)
        char_sy.reference_audio_text = "寒山雪落，剑不出鞘。"
        save_asset_bible(novel_dir, bible)

        r_gen = client.post(
            f"/api/novels/{nid}/chapters/1/audio-drama/script",
            json={"use_decision_gate": False},
        )
        assert r_gen.status_code == 200
        lines = r_gen.json()["script"]["lines"]
        sy_lines = [ln for ln in lines if ln["speaker"] == "沈砚"]
        assert len(sy_lines) >= 1
        assert sy_lines[0]["reference_audio"] == "assets/voice_refs/shenyan.wav"
        assert sy_lines[0]["reference_audio_text"] == "寒山雪落，剑不出鞘。"

        # Render also passes novel_dir and keeps bound reference_audio
        seen_kwargs: dict[str, Any] = {}

        def _fake_render(script_obj, out_mp3, **kwargs):
            seen_kwargs.update(kwargs)
            out_mp3.parent.mkdir(parents=True, exist_ok=True)
            out_mp3.write_bytes(b"ID3" + b"\x00" * 32)
            return {
                "audio_path": str(out_mp3),
                "line_count": len(script_obj.lines),
                "duration_sec": 1.0,
                "size_bytes": 35,
            }

        with patch("src.api.audio_drama_routes.render_audio_drama", side_effect=_fake_render):
            r_render = client.post(
                f"/api/novels/{nid}/chapters/1/audio-drama/render",
                json={},
            )
        assert r_render.status_code == 200
        assert seen_kwargs.get("novel_dir") == novel_dir

    def test_render_audio_drama_infers_novel_dir_and_blocks_external_ref(
        self, tmp_path: Path
    ):
        novel_dir = _create_rich_novel(tmp_path, "novel_infer_dir")
        outside_wav = _write_sine_wav(tmp_path / "secret_outside.wav")
        out_mp3 = novel_dir / "audio_drama" / "chapter_001.mp3"

        bad_script = AudioDramaScript(
            novel_id="novel_infer_dir",
            chapter_number=1,
            title="越权测试",
            lines=[
                DramaLine(
                    index=0,
                    kind="dialogue",
                    speaker="沈砚",
                    text="测试越权参考音。",
                    reference_audio=str(outside_wav),
                )
            ],
        )

        # Even without explicit novel_dir, output inside audio_drama/ infers novel_dir and rejects!
        with pytest.raises(ValueError):
            render_audio_drama(bad_script, out_mp3)

        # Valid asset inside assets/ passes novel_dir through _default_tts_synthesize -> custom provider
        valid_ref = _write_sine_wav(novel_dir / "assets" / "voice_refs" / "valid.wav")
        line = DramaLine(
            index=0,
            kind="dialogue",
            speaker="沈砚",
            text="合规参考音测试。",
            reference_audio="assets/voice_refs/valid.wav",
            reference_audio_text="参考样音",
        )
        cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="fish_speech",
            base_url="http://127.0.0.1:8080/v1/tts",
        )
        seg = tmp_path / "seg.wav"

        def _fake_synth(text, out_p, **kwargs):
            assert kwargs["novel_dir"] == novel_dir
            assert kwargs["reference_audio"] == valid_ref.resolve()
            out_p.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32)
            return True

        with (
            patch(
                "src.tts.custom_voice_provider.load_configured_custom_tts",
                return_value=cfg,
            ),
            patch(
                "src.tts.custom_voice_provider.synthesize_with_custom_provider",
                side_effect=_fake_synth,
            ) as mock_synth,
        ):
            _default_tts_synthesize(line, seg, novel_dir=novel_dir)
        mock_synth.assert_called_once()

    def test_custom_provider_blocks_unsafe_reference_audio_with_and_without_novel_dir(
        self, tmp_path: Path
    ):
        novel_dir = _create_rich_novel(tmp_path, "novel_cp_sec")
        outside_wav = _write_sine_wav(tmp_path / "outside.wav")
        symlink_wav = novel_dir / "assets" / "voice_refs" / "sym.wav"
        symlink_wav.parent.mkdir(parents=True, exist_ok=True)
        symlink_wav.symlink_to(outside_wav)

        cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="fish_speech",
            base_url="http://127.0.0.1:8080/v1/tts",
        )
        out = tmp_path / "out.wav"

        # With novel_dir: external wav & symlink rejected before any HTTP call
        with patch.object(httpx.Client, "post", side_effect=AssertionError("Must not call HTTP")):
            assert (
                synthesize_with_custom_provider(
                    "测试", out, config=cfg, reference_audio=outside_wav, novel_dir=novel_dir
                )
                is False
            )
            assert (
                synthesize_with_custom_provider(
                    "测试", out, config=cfg, reference_audio=symlink_wav, novel_dir=novel_dir
                )
                is False
            )
            # Without novel_dir: /etc/passwd, .. traversal, symlink, and oversized file rejected
            assert (
                synthesize_with_custom_provider(
                    "测试", out, config=cfg, reference_audio="/etc/passwd"
                )
                is False
            )
            assert (
                synthesize_with_custom_provider(
                    "测试", out, config=cfg, reference_audio="../../secret.wav"
                )
                is False
            )
            assert (
                synthesize_with_custom_provider(
                    "测试", out, config=cfg, reference_audio=symlink_wav
                )
                is False
            )

        # Oversized reference audio (> MAX_REF_AUDIO_BYTES) rejected
        big_wav = tmp_path / "huge.wav"
        big_wav.write_bytes(b"RIFF" + b"\x00" * (MAX_REF_AUDIO_BYTES + 16))
        with patch.object(httpx.Client, "post", side_effect=AssertionError("Must not call HTTP")):
            assert (
                synthesize_with_custom_provider(
                    "测试", out, config=cfg, reference_audio=big_wav
                )
                is False
            )


# ---------------------------------------------------------------------------
# 4. Claude P1-5 & Codex P1-7: Atomic Locked novel.json / Chapter Writes
# ---------------------------------------------------------------------------


class TestAtomicLockedNovelStorage:
    def test_save_novel_atomic_preserves_old_file_on_write_failure(self, tmp_path: Path):
        fm = FileManager(str(tmp_path))
        nid = "novel_atomic"
        fm.save_novel(nid, {"novel_id": nid, "title": "旧版本", "version": 1})

        # Simulate failure during os.replace -> original novel.json intact & no .tmp residue
        with patch("src.novel.storage.file_manager.os.replace", side_effect=OSError("disk full")):
            with pytest.raises(OSError, match="disk full"):
                fm.save_novel(nid, {"novel_id": nid, "title": "坏版本", "version": 2})

        loaded = fm.load_novel(nid)
        assert loaded is not None
        assert loaded["title"] == "旧版本"
        assert loaded["version"] == 1
        novel_dir = tmp_path / "novels" / nid
        assert list(novel_dir.glob("*.tmp")) == []

    def test_update_novel_atomic_serializes_concurrent_writers_without_lost_updates(
        self, tmp_path: Path
    ):
        fm = FileManager(str(tmp_path))
        nid = "novel_conc"
        fm.save_novel(nid, {"novel_id": nid, "counter": 0, "tags": []})

        errors: list[Exception] = []

        def _worker(worker_id: int) -> None:
            try:
                for step in range(5):
                    def _mutate(d: dict[str, Any], wid=worker_id, st=step) -> dict[str, Any]:
                        val = int(d.get("counter", 0))
                        time.sleep(0.002)
                        d["counter"] = val + 1
                        d.setdefault("tags", []).append(f"w{wid}_{st}")
                        return d

                    fm.update_novel_atomic(nid, _mutate)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        assert errors == []
        final = fm.load_novel(nid)
        assert final is not None
        assert final["counter"] == 30
        assert len(final["tags"]) == 30

    def test_uow_commit_chapter_and_concurrent_web_update_never_drop_each_other(
        self, tmp_path: Path
    ):
        fm = FileManager(str(tmp_path))
        nid = "novel_uow_conc"
        fm.save_novel(
            nid,
            {
                "novel_id": nid,
                "title": "并发行书",
                "current_chapter": 0,
                "published_chapters": [],
                "outline": {"chapters": [{"chapter_number": 1, "title": "第一章"}]},
            },
        )

        errors: list[Exception] = []

        def _commit_worker():
            try:
                with ProjectUnitOfWork(str(tmp_path), nid, enable_memory=False) as uow:
                    uow.commit_chapter(
                        chapter_number=1,
                        chapter_record={
                            "chapter_number": 1,
                            "title": "第一章",
                            "full_text": "正文内容测试。",
                        },
                        actual_summary="第一章实际摘要",
                    )
            except Exception as exc:
                errors.append(exc)

        def _web_edit_worker():
            try:
                for ch in (1, 2, 3):
                    fm.update_novel_atomic(
                        nid,
                        lambda d, c=ch: {
                            **d,
                            "published_chapters": sorted(
                                set(d.get("published_chapters", [])) | {c}
                            ),
                        },
                    )
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_commit_worker)
        t2 = threading.Thread(target=_web_edit_worker)
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)

        assert errors == []
        saved = fm.load_novel(nid)
        assert saved is not None
        assert saved["current_chapter"] == 1
        assert saved["outline"]["chapters"][0]["actual_summary"] == "第一章实际摘要"
        assert saved["published_chapters"] == [1, 2, 3]


# ---------------------------------------------------------------------------
# 5. Claude P1-10/11, Codex P1-11 & P2 Conversations 404
# ---------------------------------------------------------------------------


class TestApiKeysWhitelistRequestContractsAndConversations404:
    def test_allowed_api_key_envs_and_request_api_keys_context_manager(self):
        required_keys = {
            "KIMI_CODING_API_KEY",
            "MOONSHOT_API_KEY",
            "MINIMAX_API_KEY",
            "DEEPSEEK_API_KEY",
            "OPENAI_API_KEY",
            "GEMINI_API_KEY",
            "SILICONFLOW_API_KEY",
            "DASHSCOPE_API_KEY",
            "ZHIPU_API_KEY",
            "TOGETHER_API_KEY",
            "KLING_API_KEY",
            "JIMENG_API_KEY",
            "SEEDANCE_API_KEY",
        }
        assert required_keys.issubset(ALLOWED_API_KEY_ENVS)

        fake_req = SimpleNamespace(
            headers={
                "x-api-keys": json.dumps(
                    {
                        "KIMI_CODING_API_KEY": "sk-kimi-123",
                        "MALICIOUS_ENV": "evil",
                    }
                )
            }
        )
        clear_thread_keys()
        with request_api_keys(fake_req) as keys:
            assert keys == {"KIMI_CODING_API_KEY": "sk-kimi-123"}
            assert get_api_key("KIMI_CODING_API_KEY") == "sk-kimi-123"
            assert get_api_key("MALICIOUS_ENV") is None
        assert get_thread_keys() == {}

        # Restores/clears even if exception raised inside block
        with pytest.raises(RuntimeError):
            with request_api_keys(fake_req):
                assert get_api_key("KIMI_CODING_API_KEY") == "sk-kimi-123"
                raise RuntimeError("boom")
        assert get_thread_keys() == {}

    def test_sync_endpoints_propagate_and_clear_x_api_keys(self, api_env):
        client, tmp_path, _db, _ex = api_env
        _create_rich_novel(tmp_path, "novel_keys")
        headers = {"X-Api-Keys": json.dumps({"DEEPSEEK_API_KEY": "sk-ds-header-999"})}

        # 1. POST /edit
        seen_in_edit: list[str | None] = []
        with patch("src.novel.services.edit_service.NovelEditService") as mock_edit_cls:
            def _fake_edit(**kwargs):
                seen_in_edit.append(get_api_key("DEEPSEEK_API_KEY"))
                return MagicMock(
                    change_id="c1",
                    status="success",
                    change_type="update",
                    entity_type="character",
                    entity_id="char_001",
                    old_value={},
                    new_value={},
                    effective_from_chapter=1,
                    reasoning="ok",
                    error=None,
                )

            mock_edit_cls.return_value.edit.side_effect = _fake_edit
            r_edit = client.post(
                "/api/novels/novel_keys/edit",
                json={"instruction": "给沈砚加一把副剑"},
                headers=headers,
            )
        assert r_edit.status_code == 200
        assert seen_in_edit == ["sk-ds-header-999"]
        assert get_thread_keys() == {}

        # 2. POST /chapters/1/proofread
        seen_in_proof: list[str | None] = []
        with patch("src.novel.pipeline.NovelPipeline") as mock_pipe_cls:
            def _fake_proofread(*args, **kwargs):
                seen_in_proof.append(get_api_key("DEEPSEEK_API_KEY"))
                return []

            mock_pipe_cls.return_value.proofread_chapter.side_effect = _fake_proofread
            r_proof = client.post(
                "/api/novels/novel_keys/chapters/1/proofread",
                headers=headers,
            )
        assert r_proof.status_code == 200
        assert seen_in_proof == ["sk-ds-header-999"]
        assert get_thread_keys() == {}

        # 3. POST /settings/analyze-impact (using setting_type alias!)
        seen_in_impact: list[tuple[str | None, str]] = []
        with patch("src.novel.pipeline.NovelPipeline") as mock_pipe_cls:
            def _fake_impact(_proj, field_name, _new_val):
                seen_in_impact.append((get_api_key("DEEPSEEK_API_KEY"), field_name))
                return {"affected_chapters": [1], "severity": "low", "summary": "ok"}

            mock_pipe_cls.return_value.analyze_setting_impact.side_effect = _fake_impact
            r_imp = client.post(
                "/api/novels/novel_keys/settings/analyze-impact",
                json={"setting_type": "world_setting", "new_value": {"era": "近未来"}},
                headers=headers,
            )
        assert r_imp.status_code == 200
        assert seen_in_impact == [("sk-ds-header-999", "world_setting")]
        assert get_thread_keys() == {}

    def test_request_contract_aliases_for_generate_plan_and_rewrite_affected(
        self, api_env
    ):
        client, tmp_path, mock_db, _ex = api_env
        _create_rich_novel(tmp_path, "novel_alias")

        # generate accepts target_total_chapters & num_chapters
        r_gen = client.post(
            "/api/novels/novel_alias/generate",
            json={"target_total_chapters": 50, "num_chapters": 6},
        )
        assert r_gen.status_code == 201
        gen_params = mock_db.create_task.call_args.args[1]
        assert gen_params["target_total"] == 50
        assert gen_params["batch_size"] == 6

        # plan-chapters accepts batch_size & target_total_chapters
        r_plan = client.post(
            "/api/novels/novel_alias/plan-chapters",
            json={"batch_size": 8, "target_total_chapters": 60},
        )
        assert r_plan.status_code == 201
        plan_params = mock_db.create_task.call_args.args[1]
        assert plan_params["num_chapters"] == 8
        assert plan_params["target_total"] == 60

        # rewrite-affected accepts flat payload {affected_chapters, severity, summary}
        r_flat = client.post(
            "/api/novels/novel_alias/settings/rewrite-affected",
            json={
                "affected_chapters": [1, 2],
                "severity": "high",
                "summary": "世界观调整影响前两章",
            },
        )
        assert r_flat.status_code == 201
        flat_params = mock_db.create_task.call_args.args[1]
        assert flat_params["impact"]["affected_chapters"] == [1, 2]
        assert flat_params["impact"]["severity"] == "high"
        assert flat_params["impact"]["summary"] == "世界观调整影响前两章"

    def test_conversations_on_nonexistent_novel_returns_404_without_creating_dir(
        self, api_env
    ):
        client, tmp_path, _db, _ex = api_env
        ghost_id = "novel_does_not_exist_999"
        ghost_dir = tmp_path / "novels" / ghost_id

        r_list = client.get(f"/api/novels/{ghost_id}/conversations")
        assert r_list.status_code == 404
        assert not ghost_dir.exists()

        r_create = client.post(
            f"/api/novels/{ghost_id}/conversations",
            json={"title": "幽灵对话"},
        )
        assert r_create.status_code == 404
        assert not ghost_dir.exists()


# ---------------------------------------------------------------------------
# 6. Claude P1-14: `serve` Uses `lsof -ti :{port} -sTCP:LISTEN`
# ---------------------------------------------------------------------------


class TestServeCommandListenOnlyKill:
    def test_serve_invokes_lsof_with_stcp_listen(self):
        lsof_calls: list[list[str]] = []
        killed_pids: list[int] = []

        def _fake_run(cmd, **kwargs):
            lsof_calls.append(list(cmd))
            return SimpleNamespace(stdout="99999\n", returncode=0)

        class _FakeProc:
            pid = 12345

            def poll(self):
                return 0  # immediately exits loop cleanly via _cleanup -> SystemExit(0)

            def terminate(self):
                pass

            def wait(self, timeout=None):
                pass

            def kill(self):
                pass

        runner = CliRunner()
        with (
            patch("subprocess.run", side_effect=_fake_run),
            patch("subprocess.Popen", return_value=_FakeProc()),
            patch("os.kill", side_effect=lambda pid, sig: killed_pids.append(pid)),
            patch("time.sleep"),
        ):
            runner.invoke(serve, ["--no-frontend", "--api-port", "8123"])

        assert lsof_calls == [["lsof", "-ti", ":8123", "-sTCP:LISTEN"]]
        assert killed_pids == [99999]
