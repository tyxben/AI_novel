"""v4.4 音视频电影级升级测试：自定义语音克隆 Provider、资产圣经参考音、xfade 转场、同步 SRT 与 BGM 闪避。"""

from __future__ import annotations

import base64
import json
import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from src.api import helpers as api_helpers
from src.api.storyboard_routes import router as storyboard_router
from src.novel.services.asset_bible import (
    get_character_reference_audio_map,
    load_or_init_asset_bible,
    save_asset_bible,
)
from src.tts.audio_drama import (
    AudioDramaScript,
    DramaLine,
    _default_tts_synthesize,
    _rate_to_speed,
    render_audio_drama,
)
from src.tts.custom_voice_provider import (
    ALLOWED_VOICE_REF_EXTENSIONS,
    SUPPORTED_CUSTOM_TTS_PROVIDERS,
    CustomVoiceProviderConfig,
    load_configured_custom_tts,
    normalize_tts_endpoint_url,
    resolve_safe_reference_audio_path,
    synthesize_with_custom_provider,
    validate_tts_endpoint_url,
)
from src.utils import usage_tracker
from src.video.novel_to_storyboard import (
    ChapterStoryboard,
    StoryboardShot,
    save_storyboard,
)
from src.video.storyboard_renderer import (
    SUPPORTED_TRANSITIONS,
    compute_crossfade_timeline,
    render_storyboard_to_video,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


# ---------------------------------------------------------------------------
# Helpers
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
        val = int(12000 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
        frames.extend(struct.pack("<h", val))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


def _make_wav_bytes(duration_sec: float = 0.25, freq_hz: float = 440.0) -> bytes:
    import io

    sample_rate = 24000
    n_frames = max(1, int(sample_rate * duration_sec))
    buf = io.BytesIO()
    frames = bytearray()
    for i in range(n_frames):
        val = int(10000 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
        frames.extend(struct.pack("<h", val))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return buf.getvalue()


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


def _create_sample_novel(tmp_path: Path, novel_id: str = "novel_v44") -> Path:
    novel_dir = tmp_path / "workspace" / "novels" / novel_id
    (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)
    novel_data = {
        "novel_id": novel_id,
        "title": "霜雪剑鸣",
        "genre": "仙侠",
        "characters": [
            {
                "name": "沈砚",
                "gender": "男",
                "age": 24,
                "role": "主角",
                "appearance": "玄青长袍，腰悬古剑",
            },
            {
                "name": "苏清禾",
                "gender": "女",
                "age": 21,
                "role": "女主",
                "appearance": "月白广袖长裙",
            },
        ],
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return novel_dir


# ---------------------------------------------------------------------------
# 1. Endpoint SSRF & Reference Audio Path Security Tests
# ---------------------------------------------------------------------------


class TestSecurityValidators:
    def test_validate_tts_endpoint_url_allows_local_and_https(self):
        assert (
            validate_tts_endpoint_url("http://localhost:8880/v1/audio/speech")
            == "http://localhost:8880/v1/audio/speech"
        )
        assert (
            validate_tts_endpoint_url("http://127.0.0.1:8080/v1/tts")
            == "http://127.0.0.1:8080/v1/tts"
        )
        assert (
            validate_tts_endpoint_url("http://[::1]:50000/inference_zero_shot")
            == "http://[::1]:50000/inference_zero_shot"
        )
        assert (
            validate_tts_endpoint_url("https://api.openai.com/v1/audio/speech")
            == "https://api.openai.com/v1/audio/speech"
        )
        # RFC1918 private LAN addresses allowed for self-hosted TTS engines
        assert (
            validate_tts_endpoint_url("http://10.0.0.8:8080/v1/tts")
            == "http://10.0.0.8:8080/v1/tts"
        )
        assert (
            validate_tts_endpoint_url("http://172.16.1.20:8880/v1/audio/speech")
            == "http://172.16.1.20:8880/v1/audio/speech"
        )
        assert (
            validate_tts_endpoint_url("http://192.168.1.50:50000/inference_zero_shot")
            == "http://192.168.1.50:50000/inference_zero_shot"
        )

    @pytest.mark.parametrize(
        "bad_url",
        [
            "",
            "   ",
            "file:///etc/passwd",
            "ftp://localhost:21/audio.wav",
            "gopher://127.0.0.1:6379/_INFO",
            "http://169.254.169.254/latest/meta-data/",
            "http://169.254.170.2/v2/credentials",
            "http://169.254.10.20/v1/tts",
            "http://100.100.100.200/latest/meta-data/",
            "http://[::ffff:100.100.100.200]/latest/meta-data/",
            "http://0.0.0.0:8080/v1/tts",
            "http://0/v1/tts",
            "http://[::]:8080/v1/tts",
            "http://224.0.0.1/v1/tts",
            "http://[ff02::1]/v1/tts",
            # Alternative IPv4 encodings for 169.254.169.254 (caught offline via inet_aton)
            "http://2852039166/latest/meta-data/",
            "http://0xa9fea9fe/latest/meta-data/",
            "http://0251.0376.0251.0376/latest/meta-data/",
            "http://169.254.43518/latest/meta-data/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://sub.metadata.google.internal/",
            "http://[fe80::1]:8080/v1/tts",
            "http://[::ffff:169.254.169.254]/latest/meta-data/",
            "http://[fd00:ec2::254]/latest/meta-data/",
        ],
    )
    def test_validate_tts_endpoint_url_blocks_ssrf_and_bad_schemes(self, bad_url: str):
        with pytest.raises(ValueError):
            validate_tts_endpoint_url(bad_url)

    def test_validate_tts_endpoint_url_blocks_dns_resolved_imds_and_allows_offline_domain(
        self,
    ):
        import socket

        # Mocked DNS resolving to AWS IMDS, Alibaba IMDS, and IPv6 IMDS
        for host, resolved_ip, family in (
            ("169.254.169.254.nip.io", "169.254.169.254", socket.AF_INET),
            ("imds.ali.example.com", "100.100.100.200", socket.AF_INET),
            ("imds.v6.example.com", "fd00:ec2::254", socket.AF_INET6),
            ("unspec.example.com", "0.0.0.0", socket.AF_INET),
        ):
            fake_infos = [(family, socket.SOCK_STREAM, 6, "", (resolved_ip, 80))]
            with patch(
                "src.tts.custom_voice_provider.socket.getaddrinfo",
                return_value=fake_infos,
            ):
                with pytest.raises(ValueError):
                    validate_tts_endpoint_url(f"http://{host}/v1/tts")

        # Offline genuine domain (getaddrinfo raises gaierror) passes cleanly,
        # while decimal/hex/octal IPv4 shorthands are STILL blocked offline
        with patch(
            "src.tts.custom_voice_provider.socket.getaddrinfo",
            side_effect=socket.gaierror("offline"),
        ):
            assert (
                validate_tts_endpoint_url("https://tts.example.com/v1/audio/speech")
                == "https://tts.example.com/v1/audio/speech"
            )
            with pytest.raises(ValueError):
                validate_tts_endpoint_url("http://2852039166/latest/meta-data/")
            with pytest.raises(ValueError):
                validate_tts_endpoint_url("http://0xa9fea9fe/latest/meta-data/")

    def test_normalize_tts_endpoint_url_all_providers(self):
        # openai_compat
        assert (
            normalize_tts_endpoint_url("http://127.0.0.1:8880", "openai_compat")
            == "http://127.0.0.1:8880/v1/audio/speech"
        )
        assert (
            normalize_tts_endpoint_url("http://127.0.0.1:8880/", "openai_compat")
            == "http://127.0.0.1:8880/v1/audio/speech"
        )
        assert (
            normalize_tts_endpoint_url("http://127.0.0.1:8880/v1", "openai_compat")
            == "http://127.0.0.1:8880/v1/audio/speech"
        )
        assert (
            normalize_tts_endpoint_url(
                "http://127.0.0.1:8880/v1/?api-version=2024", "openai_compat"
            )
            == "http://127.0.0.1:8880/v1/audio/speech?api-version=2024"
        )
        assert (
            normalize_tts_endpoint_url(
                "http://127.0.0.1:8880/custom/speech", "openai_compat"
            )
            == "http://127.0.0.1:8880/custom/speech"
        )

        # fish_speech
        assert (
            normalize_tts_endpoint_url("http://127.0.0.1:8080", "fish_speech")
            == "http://127.0.0.1:8080/v1/tts"
        )
        assert (
            normalize_tts_endpoint_url("http://127.0.0.1:8080/?k=1", "fish_speech")
            == "http://127.0.0.1:8080/v1/tts?k=1"
        )
        assert (
            normalize_tts_endpoint_url("http://127.0.0.1:8080/api/tts", "fish_speech")
            == "http://127.0.0.1:8080/api/tts"
        )

        # cosyvoice
        assert (
            normalize_tts_endpoint_url("http://127.0.0.1:50000", "cosyvoice")
            == "http://127.0.0.1:50000/inference_zero_shot"
        )
        assert (
            normalize_tts_endpoint_url("http://127.0.0.1:50000/?lang=zh", "cosyvoice")
            == "http://127.0.0.1:50000/inference_zero_shot?lang=zh"
        )
        assert (
            normalize_tts_endpoint_url(
                "http://127.0.0.1:50000/inference_sft", "cosyvoice"
            )
            == "http://127.0.0.1:50000/inference_sft"
        )

    def test_resolve_safe_reference_audio_path_and_asset_bible_roundtrip(self, tmp_path: Path):
        novel_dir = _create_sample_novel(tmp_path)
        voice_file = _write_sine_wav(novel_dir / "assets" / "voices" / "shenyan.wav")

        # 合法相对路径与绝对路径均放行
        resolved_rel = resolve_safe_reference_audio_path(
            "assets/voices/shenyan.wav", novel_dir, must_exist=True
        )
        assert resolved_rel == voice_file.resolve()

        resolved_abs = resolve_safe_reference_audio_path(
            voice_file, novel_dir, must_exist=True
        )
        assert resolved_abs == voice_file.resolve()
        assert resolve_safe_reference_audio_path(None, novel_dir) is None
        assert resolve_safe_reference_audio_path("   ", novel_dir) is None

        # 越权、路径穿越、非音频扩展名、符号链接逃逸均拦截
        with pytest.raises(ValueError):
            resolve_safe_reference_audio_path("../outside.wav", novel_dir)
        with pytest.raises(ValueError):
            resolve_safe_reference_audio_path("assets/../../etc/passwd.wav", novel_dir)
        with pytest.raises(ValueError):
            resolve_safe_reference_audio_path("storyboards/shot_01.wav", novel_dir)
        with pytest.raises(ValueError):
            resolve_safe_reference_audio_path("assets/voices/shenyan.exe", novel_dir)
        with pytest.raises(ValueError):
            resolve_safe_reference_audio_path("/etc/passwd", novel_dir)

        outside_wav = _write_sine_wav(tmp_path / "secret_voice.wav")
        escape_link = novel_dir / "assets" / "voices" / "escape.wav"
        escape_link.symlink_to(outside_wav)
        with pytest.raises(ValueError):
            resolve_safe_reference_audio_path(escape_link, novel_dir)

        # Internal leaf symlink pointing inside assets/ is ALSO rejected for consistency
        internal_link = novel_dir / "assets" / "voices" / "internal_link.wav"
        internal_link.symlink_to(voice_file)
        with pytest.raises(ValueError):
            resolve_safe_reference_audio_path(internal_link, novel_dir)
        with pytest.raises(ValueError):
            resolve_safe_reference_audio_path(
                "assets/voices/internal_link.wav", novel_dir
            )

        # Asset Bible 保存与重载：规范化为 POSIX 相对路径并支持 get_character_reference_audio_map
        bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
        bible.characters[0].reference_audio = str(voice_file)
        bible.characters[0].reference_audio_text = "贵号账目有假，这山门封不得。"
        saved = save_asset_bible(novel_dir, bible)
        assert saved.characters[0].reference_audio == "assets/voices/shenyan.wav"
        assert saved.characters[0].reference_audio_text == "贵号账目有假，这山门封不得。"

        reloaded = load_or_init_asset_bible(novel_dir)
        assert reloaded.characters[0].reference_audio == "assets/voices/shenyan.wav"
        assert reloaded.characters[0].reference_audio_text == "贵号账目有假，这山门封不得。"

        ref_map = get_character_reference_audio_map(novel_dir)
        assert "沈砚" in ref_map
        assert ref_map["沈砚"][0] == voice_file.resolve()
        assert ref_map["沈砚"][1] == "贵号账目有假，这山门封不得。"

        # 坏路径保存被 save_asset_bible 严格拒绝
        reloaded.characters[0].reference_audio = "../../escape.wav"
        with pytest.raises(ValueError):
            save_asset_bible(novel_dir, reloaded)

        reloaded.characters[0].reference_audio = "assets/voices/bad.png"
        with pytest.raises(ValueError):
            save_asset_bible(novel_dir, reloaded)


# ---------------------------------------------------------------------------
# 2. Custom TTS Provider Protocol, Usage Tracking & Fallback Tests
# ---------------------------------------------------------------------------


class TestCustomVoiceProvider:
    def test_load_configured_custom_tts_states(self):
        assert SUPPORTED_CUSTOM_TTS_PROVIDERS == ("openai_compat", "fish_speech", "cosyvoice")
        assert ".wav" in ALLOWED_VOICE_REF_EXTENSIONS

        with patch("src.tts.custom_voice_provider.load_config", return_value={}):
            assert load_configured_custom_tts() is None

        with patch(
            "src.tts.custom_voice_provider.load_config",
            return_value={"tts": {"custom_provider": {"enabled": False, "base_url": "http://localhost:8880/v1/audio/speech"}}},
        ):
            assert load_configured_custom_tts() is None

        with patch(
            "src.tts.custom_voice_provider.load_config",
            return_value={
                "tts": {
                    "custom_provider": {
                        "enabled": True,
                        "provider": "fish_speech",
                        "base_url": "http://localhost:8080/v1/tts",
                        "model": "fish-speech-1.5",
                        "timeout": 30,
                    }
                }
            },
        ):
            cfg = load_configured_custom_tts()
            assert cfg is not None
            assert cfg.enabled is True
            assert cfg.provider == "fish_speech"
            assert cfg.base_url == "http://localhost:8080/v1/tts"
            assert cfg.model == "fish-speech-1.5"
            assert cfg.timeout == pytest.approx(30.0)

    def test_synthesize_openai_compat_and_usage_tracker_logged(
        self, tmp_path: Path
    ):
        # 隔离 usage_tracker SQLite 数据库，真实写入并断言 category="tts"
        usage_tracker.set_usage_db_path(tmp_path / "usage.db")
        try:
            wav_bytes = _make_wav_bytes(0.2)
            captured: dict[str, Any] = {}

            def _fake_post(self, url, *, json=None, data=None, files=None, headers=None):
                captured["url"] = url
                captured["json"] = json
                captured["headers"] = headers
                return httpx.Response(
                    200, content=wav_bytes, request=httpx.Request("POST", url)
                )

            cfg = CustomVoiceProviderConfig(
                enabled=True,
                provider="openai_compat",
                base_url="http://localhost:8880/v1/audio/speech",
                api_key="sk-local-demo",
                model="kokoro-v1",
                cost_per_100_chars_usd=0.002,
            )
            out_wav = tmp_path / "out_openai.wav"
            with patch.object(httpx.Client, "post", _fake_post):
                ok = synthesize_with_custom_provider(
                    "风雪夜归人，霜剑出鞘。",
                    out_wav,
                    config=cfg,
                    voice="zh-CN-YunjianNeural",
                    speed=1.15,
                )

            assert ok is True
            assert out_wav.read_bytes() == wav_bytes
            assert captured["url"] == "http://localhost:8880/v1/audio/speech"
            assert captured["headers"]["Authorization"] == "Bearer sk-local-demo"
            assert captured["json"]["model"] == "kokoro-v1"
            assert captured["json"]["voice"] == "zh-CN-YunjianNeural"
            assert captured["json"]["speed"] == pytest.approx(1.15)
            assert captured["json"]["response_format"] == "wav"

            summary = usage_tracker.get_analytics_summary(days=1)
            assert summary["totals"]["tts_calls"] == 1
            tts_cats = [
                row for row in summary.get("by_category", []) if row.get("category") == "tts"
            ]
            assert len(tts_cats) == 1
            assert tts_cats[0]["calls"] == 1
            assert tts_cats[0]["cost_usd"] > 0
        finally:
            usage_tracker.set_usage_db_path(None)

    def test_synthesize_fish_speech_with_and_without_reference_audio(self, tmp_path: Path):
        wav_bytes = _make_wav_bytes(0.2)
        ref_wav = _write_sine_wav(tmp_path / "ref.wav", duration_sec=0.15)
        requests_seen: list[dict[str, Any]] = []

        def _fake_post(self, url, *, json=None, data=None, files=None, headers=None):
            requests_seen.append({"url": url, "json": json})
            return httpx.Response(200, content=wav_bytes, request=httpx.Request("POST", url))

        cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="fish_speech",
            base_url="http://127.0.0.1:8080/v1/tts",
            model="fish-speech-1.5",
        )
        with (
            patch.object(httpx.Client, "post", _fake_post),
            patch("src.tts.custom_voice_provider.record_media_usage") as mock_usage,
        ):
            # 1. 带参考音：发送 base64 references
            ok1 = synthesize_with_custom_provider(
                "剑来！",
                tmp_path / "fish_ref.wav",
                config=cfg,
                reference_audio=ref_wav,
                reference_text="参考样音台词",
            )
            # 2. 无参考音：发送 reference_id
            ok2 = synthesize_with_custom_provider(
                "退下。",
                tmp_path / "fish_id.wav",
                config=cfg,
                voice="shenyan_v1",
            )

        assert ok1 is True and ok2 is True
        assert "references" in requests_seen[0]["json"]
        b64_sent = requests_seen[0]["json"]["references"][0]["audio"]
        assert base64.b64decode(b64_sent) == ref_wav.read_bytes()
        assert requests_seen[0]["json"]["references"][0]["text"] == "参考样音台词"
        assert requests_seen[1]["json"]["reference_id"] == "shenyan_v1"
        assert mock_usage.call_count == 2
        assert mock_usage.call_args.kwargs["category"] == "tts"
        assert mock_usage.call_args.kwargs["provider"] == "fish_speech"

    def test_synthesize_cosyvoice_multipart_and_failure_fallback_to_edge_tts(
        self, tmp_path: Path
    ):
        wav_bytes = _make_wav_bytes(0.2)
        ref_wav = _write_sine_wav(tmp_path / "prompt.wav", duration_sec=0.15)
        captured: dict[str, Any] = {}

        def _fake_post(self, url, *, json=None, data=None, files=None, headers=None):
            captured["data"] = data
            captured["files"] = files
            return httpx.Response(200, content=wav_bytes, request=httpx.Request("POST", url))

        cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="cosyvoice",
            base_url="http://localhost:50000/inference_zero_shot",
            model="cosyvoice-300m",
        )
        out_cosy = tmp_path / "cosy.wav"
        with (
            patch.object(httpx.Client, "post", _fake_post),
            patch("src.tts.custom_voice_provider.record_media_usage"),
        ):
            ok = synthesize_with_custom_provider(
                "今夜雪落寒山。",
                out_cosy,
                config=cfg,
                reference_audio=ref_wav,
                reference_text="样音文本",
            )
        assert ok is True
        assert captured["data"]["tts_text"] == "今夜雪落寒山。"
        assert captured["data"]["prompt_text"] == "样音文本"
        assert "prompt_wav" in captured["files"]
        assert captured["files"]["prompt_wav"][1] == ref_wav.read_bytes()

        # 模拟网络错误：synthesize_with_custom_provider 返回 False 不抛异常
        def _boom_post(self, url, **kwargs):
            raise httpx.ConnectError("connection refused")

        with patch.object(httpx.Client, "post", _boom_post):
            assert (
                synthesize_with_custom_provider(
                    "失败测试", tmp_path / "fail.wav", config=cfg
                )
                is False
            )

        # 验证 _default_tts_synthesize 在自定义 TTS 失败时自动回退至 edge-tts
        assert _rate_to_speed("+15%") == pytest.approx(1.15)
        assert _rate_to_speed("-12%") == pytest.approx(0.88)

        line = DramaLine(
            index=0,
            kind="dialogue",
            speaker="沈砚",
            text="不可轻举妄动。",
            rate="+15%",
            reference_audio=str(ref_wav),
            reference_audio_text="样音文本",
        )
        # 验证 DramaLine 序列化/反序列化保留参考音字段
        restored_line = DramaLine.from_dict(line.to_dict())
        assert restored_line.reference_audio == str(ref_wav)
        assert restored_line.reference_audio_text == "样音文本"

        seg_path = tmp_path / "fallback_seg.mp3"
        edge_called: list[str] = []

        async def _fake_edge(ln: DramaLine, path: Path) -> None:
            edge_called.append(ln.text)
            path.write_bytes(wav_bytes)

        with (
            patch(
                "src.tts.custom_voice_provider.load_configured_custom_tts",
                return_value=cfg,
            ),
            patch(
                "src.tts.custom_voice_provider.synthesize_with_custom_provider",
                return_value=False,
            ) as mock_custom,
            patch("src.tts.audio_drama._edge_tts_synthesize_line", side_effect=_fake_edge),
        ):
            _default_tts_synthesize(line, seg_path)

        mock_custom.assert_called_once()
        assert mock_custom.call_args.kwargs["speed"] == pytest.approx(1.15)
        assert mock_custom.call_args.kwargs["reference_audio"] == ref_wav
        assert edge_called == ["不可轻举妄动。"]
        assert seg_path.read_bytes() == wav_bytes

    def test_synthesize_normalizes_root_url_and_disables_redirects(
        self, tmp_path: Path
    ):
        wav_bytes = _make_wav_bytes(0.15)
        seen_client_kwargs: list[dict[str, Any]] = []
        seen_urls: list[str] = []

        class _FakeClient:
            def __init__(self, **kwargs):
                seen_client_kwargs.append(kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, **kwargs):
                seen_urls.append(url)
                return httpx.Response(
                    200, content=wav_bytes, request=httpx.Request("POST", url)
                )

        with (
            patch("src.tts.custom_voice_provider.httpx.Client", _FakeClient),
            patch("src.tts.custom_voice_provider.record_media_usage"),
        ):
            for provider, base_url, expected_url in (
                ("openai_compat", "http://127.0.0.1:8880/v1", "http://127.0.0.1:8880/v1/audio/speech"),
                ("fish_speech", "http://127.0.0.1:8080", "http://127.0.0.1:8080/v1/tts"),
                ("cosyvoice", "http://127.0.0.1:50000/", "http://127.0.0.1:50000/inference_zero_shot"),
            ):
                cfg = CustomVoiceProviderConfig(
                    enabled=True,
                    provider=provider,
                    base_url=base_url,
                )
                ok = synthesize_with_custom_provider(
                    "路径归一化测试",
                    tmp_path / f"{provider}.wav",
                    config=cfg,
                )
                assert ok is True
                assert seen_urls[-1] == expected_url
                assert seen_client_kwargs[-1]["follow_redirects"] is False


# ---------------------------------------------------------------------------
# 3. Crossfade Timeline Pure Math Tests
# ---------------------------------------------------------------------------


class TestCrossfadeTimeline:
    def test_empty_single_and_none_transitions(self):
        assert SUPPORTED_TRANSITIONS == (
            "none",
            "fade",
            "smoothleft",
            "wipeleft",
            "dissolve",
            "zoomin",
        )
        assert compute_crossfade_timeline([], "fade", 0.35) == ([], [], 0.0)

        w1, off1, tot1 = compute_crossfade_timeline([2.5], "fade", 0.35)
        assert w1 == [(0.0, 2.5)]
        assert off1 == []
        assert tot1 == pytest.approx(2.5)

        w_none, off_none, tot_none = compute_crossfade_timeline(
            [2.0, 3.0, 2.5], "none", 0.35
        )
        assert w_none == [(0.0, 2.0), (2.0, 5.0), (5.0, 7.5)]
        assert off_none == []
        assert tot_none == pytest.approx(7.5)

    def test_three_clips_with_fade_exact_math(self):
        windows, offsets, total = compute_crossfade_timeline(
            [3.0, 3.0, 3.0], "fade", 0.35
        )
        assert offsets == [pytest.approx(2.65), pytest.approx(5.3)]
        assert total == pytest.approx(8.3)
        assert windows == [
            (pytest.approx(0.0), pytest.approx(2.65)),
            (pytest.approx(2.65), pytest.approx(5.3)),
            (pytest.approx(5.3), pytest.approx(8.3)),
        ]

    def test_ultra_short_clip_overlap_clamping(self):
        # d0=0.4 -> 0.4*0.35=0.14; d2=0.5 -> 0.5*0.35=0.175
        windows, offsets, total = compute_crossfade_timeline(
            [0.4, 2.0, 0.5], "fade", 0.5
        )
        assert offsets == [pytest.approx(0.26), pytest.approx(2.085)]
        assert total == pytest.approx(2.585)
        assert len(windows) == 3
        for idx, (s, e) in enumerate(windows):
            assert s < e
            if idx > 0:
                assert s == pytest.approx(windows[idx - 1][1])
        assert windows[-1][1] == pytest.approx(total)


# ---------------------------------------------------------------------------
# 4. Real FFmpeg E2E: BGM Sidechain Ducking + Xfade Transitions + Synced SRT
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
class TestCinemaFFmpegE2E:
    def test_audio_drama_bgm_ducking_and_fallback(self, tmp_path: Path):
        script = AudioDramaScript(
            novel_id="n_duck",
            chapter_number=1,
            title="雪夜试剑",
            lines=[
                DramaLine(index=0, kind="narration", speaker="旁白", text="寒风吹过山门。"),
                DramaLine(index=1, kind="dialogue", speaker="沈砚", text="拔剑吧！", emotion="angry"),
            ],
        )

        def _fake_tts(line: DramaLine, seg_path: Path) -> None:
            _write_sine_wav(seg_path, duration_sec=0.35, freq_hz=440.0)

        bgm_wav = _write_sine_wav(tmp_path / "bgm.wav", duration_sec=0.5, freq_hz=180.0)
        out_ducked = tmp_path / "drama_ducked.mp3"
        info = render_audio_drama(
            script,
            out_ducked,
            tts_fn=_fake_tts,
            bgm_path=str(bgm_wav),
            bgm_volume=0.2,
            bgm_ducking=True,
        )
        assert out_ducked.is_file()
        assert info["size_bytes"] > 1000
        assert info["duration_sec"] >= 0.8

        # 验证 sidechaincompress 失败时自动回退至普通 amix 而不崩溃
        real_run = subprocess.run
        call_seen: list[bool] = []

        def _fail_sidechain_only(cmd, *args, **kwargs):
            if any("sidechaincompress" in str(a) for a in cmd):
                call_seen.append(True)
                return subprocess.CompletedProcess(
                    cmd, returncode=1, stdout="", stderr="No such filter: sidechaincompress"
                )
            return real_run(cmd, *args, **kwargs)

        out_fallback = tmp_path / "drama_amix_fallback.mp3"
        with patch("src.tts.audio_drama.subprocess.run", side_effect=_fail_sidechain_only):
            info_fb = render_audio_drama(
                script,
                out_fallback,
                tts_fn=_fake_tts,
                bgm_path=str(bgm_wav),
                bgm_volume=0.2,
                bgm_ducking=True,
            )
        assert call_seen == [True]
        assert out_fallback.is_file()
        assert info_fb["size_bytes"] > 1000

    def test_storyboard_xfade_fade_bgm_ducking_and_synced_srt(self, tmp_path: Path):
        novel_dir = _create_sample_novel(tmp_path, novel_id="novel_cinema")
        sb_dir = novel_dir / "storyboards"
        sb_dir.mkdir(parents=True, exist_ok=True)
        img1 = sb_dir / "chapter_001_shot_01.png"
        img2 = sb_dir / "chapter_001_shot_02.png"
        img3 = sb_dir / "chapter_001_shot_03.png"
        Image.new("RGB", (240, 426), color=(30, 60, 120)).save(img1, format="PNG")
        Image.new("RGB", (240, 426), color=(120, 40, 60)).save(img2, format="PNG")
        Image.new("RGB", (240, 426), color=(40, 110, 80)).save(img3, format="PNG")

        sb = ChapterStoryboard(
            novel_id="novel_cinema",
            chapter_number=1,
            title="霜剑破阵",
            style="国风仙侠电影感",
            shots=[
                StoryboardShot(
                    shot_id=1,
                    narration="第一镜：雪落山门，残阳映剑。",
                    visual_prompt="雪山古道远景",
                    camera="远景",
                    image_path=str(img1),
                ),
                StoryboardShot(
                    shot_id=2,
                    narration="第二镜：沈砚缓缓拔出霜剑。",
                    visual_prompt="拔剑特写",
                    camera="特写",
                    image_path=str(img2),
                ),
                StoryboardShot(
                    shot_id=3,
                    narration="第三镜：剑光劈开夜幕！",
                    visual_prompt="剑气纵横",
                    camera="低机位仰拍",
                    image_path=str(img3),
                ),
            ],
        )
        save_storyboard(novel_dir, sb)

        bgm_wav = _write_sine_wav(
            novel_dir / "bgm" / "cinema_bgm.wav", duration_sec=1.2, freq_hz=200.0
        )

        def _fake_tts(line: DramaLine, seg_path: Path) -> None:
            _write_sine_wav(seg_path, duration_sec=0.5, freq_hz=480.0)

        res = render_storyboard_to_video(
            novel_dir,
            1,
            use_multi_role_audio=True,
            tts_fn=_fake_tts,
            bgm_path=str(bgm_wav),
            bgm_volume=0.15,
            resolution=(240, 426),
            fps=12,
            transition="fade",
            transition_duration=0.35,
            bgm_ducking=True,
        )

        video_path = Path(res["video_path"])
        srt_path = Path(res["srt_path"])
        assert video_path.is_file()
        assert srt_path.is_file()
        assert res["transition"] == "fade"
        assert res["bgm_ducking"] is True
        assert res["shot_count"] == 3
        assert res["duration_sec"] >= 5.5
        assert res["size_bytes"] > 1024

        streams = _ffprobe_streams(video_path)
        assert {s.get("codec_type") for s in streams} == {"video", "audio"}
        v_stream = next(s for s in streams if s.get("codec_type") == "video")
        assert v_stream["codec_name"] == "h264"
        assert v_stream["width"] == 240
        assert v_stream["height"] == 426

        srt_text = srt_path.read_text(encoding="utf-8")
        assert "00:00:00,000 -->" in srt_text
        assert "第一镜" in srt_text
        assert "第二镜" in srt_text
        assert "第三镜" in srt_text

    def test_storyboard_route_forwards_transition_and_bgm_ducking(self, tmp_path: Path):
        novel_dir = _create_sample_novel(tmp_path, novel_id="novel_api_v44")
        sb = ChapterStoryboard(
            novel_id="novel_api_v44",
            chapter_number=1,
            title="路由透传测试",
            style="国风仙侠电影感",
            shots=[
                StoryboardShot(
                    shot_id=1,
                    narration="风雪初霁。",
                    visual_prompt="雪山",
                    camera="远景",
                )
            ],
        )
        save_storyboard(novel_dir, sb)

        prev_ws = api_helpers.get_workspace()
        api_helpers.set_workspace(str(novel_dir.parent.parent))
        app = FastAPI()
        app.include_router(storyboard_router)
        client = TestClient(app)
        try:
            mock_render = MagicMock(
                return_value={
                    "video_path": str(novel_dir / "storyboards" / "chapter_001_drama.mp4"),
                    "srt_path": str(novel_dir / "storyboards" / "chapter_001_drama.srt"),
                    "shot_count": 1,
                    "duration_sec": 2.5,
                    "size_bytes": 2048,
                    "used_multi_role_audio": True,
                    "ai_video_shots": 0,
                    "static_shots": 1,
                    "transition": "smoothleft",
                    "bgm_ducking": False,
                }
            )
            with (
                patch("src.api.storyboard_routes.load_default_decision_gate", return_value=None),
                patch("src.api.storyboard_routes.render_storyboard_to_video", mock_render),
            ):
                r = client.post(
                    "/api/novels/novel_api_v44/chapters/1/storyboard/render",
                    json={
                        "use_multi_role_audio": True,
                        "async_mode": False,
                        "transition": "smoothleft",
                        "transition_duration": 0.4,
                        "bgm_ducking": False,
                    },
                )
            assert r.status_code == 200
            assert mock_render.call_args.kwargs["transition"] == "smoothleft"
            assert mock_render.call_args.kwargs["transition_duration"] == pytest.approx(0.4)
            assert mock_render.call_args.kwargs["bgm_ducking"] is False

            # async_mode=True 同样将新参数透传至任务队列
            with patch(
                "src.api.storyboard_routes.submit_to_queue", return_value="task_v44"
            ) as mock_submit:
                r_async = client.post(
                    "/api/novels/novel_api_v44/chapters/1/storyboard/render",
                    json={
                        "async_mode": True,
                        "transition": "dissolve",
                        "transition_duration": 0.5,
                        "bgm_ducking": True,
                    },
                )
            assert r_async.status_code == 200
            queued_params = mock_submit.call_args.args[1]
            assert queued_params["transition"] == "dissolve"
            assert queued_params["transition_duration"] == pytest.approx(0.5)
            assert queued_params["bgm_ducking"] is True
        finally:
            api_helpers.set_workspace(prev_ws)
