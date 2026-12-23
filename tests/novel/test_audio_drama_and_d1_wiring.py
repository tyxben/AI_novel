"""Tests for Audio Drama Workshop + d1-2B AgentChat & StateWriteback wiring."""

from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import helpers as api_helpers
from src.api.audio_drama_routes import router as audio_drama_router
from src.novel.agents.runtime import ChapterRuntime
from src.novel.agents.state_writeback import state_writeback_node
from src.novel.services.agent_chat import run_agent_chat
from src.novel.services.decision_gate import CharacterStateCheck, ChoiceDecision
from src.tts.audio_drama import (
    AVAILABLE_ZH_VOICES,
    DEFAULT_NARRATOR_VOICE,
    EMOTION_PROSODY,
    AudioDramaScript,
    DramaLine,
    assign_voices,
    parse_chapter_to_script,
    render_audio_drama,
)


# ---------------------------------------------------------------------------
# Test Helpers
# ---------------------------------------------------------------------------


def _write_sine_wav(path: Path, duration_sec: float = 0.25, freq: float = 440.0) -> None:
    """生成真实有效的 PCM WAV 文件，供 FFmpeg 拼接测试离线使用。"""
    sample_rate = 24000
    n_frames = int(sample_rate * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            val = int(8000 * math.sin(2 * math.pi * freq * i / sample_rate))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))


def _sample_characters() -> list[dict[str, Any]]:
    return [
        {"name": "沈砚", "gender": "男", "age": 24, "role": "主角", "personality": "冷静沉稳"},
        {"name": "苏清禾", "gender": "女", "age": 21, "role": "女主", "personality": "温婉聪慧"},
        {"name": "赵虎", "gender": "男", "age": 46, "role": "反派长老", "personality": "阴狠老辣"},
        {"name": "林小宝", "gender": "男", "age": 15, "role": "少年随从", "personality": "机灵活泼"},
    ]


# ---------------------------------------------------------------------------
# 1. Audio Drama Engine: Voice Assignment & Script Parsing
# ---------------------------------------------------------------------------


class TestAudioDramaEngine:
    def test_assign_voices_differentiates_and_respects_custom_cast(self):
        assert len(AVAILABLE_ZH_VOICES) >= 8
        cast = assign_voices(_sample_characters())
        cast_map = {c.character: c for c in cast}

        assert cast[0].character == "旁白"
        assert cast[0].voice == DEFAULT_NARRATOR_VOICE
        assert cast_map["苏清禾"].gender == "female"
        assert cast_map["苏清禾"].voice.startswith("zh-CN-Xiao")
        assert cast_map["赵虎"].voice == "zh-CN-YunyangNeural"
        assert cast_map["林小宝"].voice == "zh-CN-YunxiaNeural"
        # 4 个角色 + 旁白，音色均差异化
        voices = [c.voice for c in cast]
        assert len(set(voices)) == len(voices)

        # custom_cast 覆盖旁白与指定角色
        custom_cast = assign_voices(
            _sample_characters(),
            custom_cast={"旁白": "zh-CN-YunyangNeural", "沈砚": "zh-CN-YunxiaNeural"},
        )
        custom_map = {c.character: c.voice for c in custom_cast}
        assert custom_map["旁白"] == "zh-CN-YunyangNeural"
        assert custom_map["沈砚"] == "zh-CN-YunxiaNeural"

    def test_parse_chapter_offline_rules_multi_quotes_and_emotions(self):
        chapter_text = (
            "雨夜的演武场寒风呼啸。\n"
            "赵虎怒喝一声：“找死！今日便让你血溅三尺！”\n"
            "沈砚冷笑一声，淡然道：「就凭你这点微末伎俩，也敢大放厥词？」\n"
            "苏清禾眼眶微红，哽咽道：『师兄，对不起，都是我连累了你。』\n"
            "林小宝浑身发抖，颤声道：“救命，饶命啊！”"
        )
        script = parse_chapter_to_script(
            chapter_text=chapter_text,
            characters=_sample_characters(),
            novel_id="n_test",
            chapter_number=2,
            title="雨夜对峙",
        )

        assert script.used_decision_gate is False
        assert script.novel_id == "n_test"
        assert script.chapter_number == 2
        assert script.title == "雨夜对峙"

        narrations = [line for line in script.lines if line.kind == "narration"]
        dialogues = [line for line in script.lines if line.kind == "dialogue"]
        assert len(narrations) >= 4
        assert len(dialogues) == 4

        assert dialogues[0].speaker == "赵虎"
        assert dialogues[0].emotion == "angry"
        assert dialogues[0].rate == EMOTION_PROSODY["angry"]["rate"]
        assert dialogues[0].pitch == EMOTION_PROSODY["angry"]["pitch"]

        assert dialogues[1].speaker == "沈砚"
        assert dialogues[1].emotion == "sarcastic"

        assert dialogues[2].speaker == "苏清禾"
        assert dialogues[2].emotion == "sad"

        assert dialogues[3].speaker == "林小宝"
        assert dialogues[3].emotion == "fearful"

        # 序列化反序列化往返一致
        restored = AudioDramaScript.from_dict(script.to_dict())
        assert len(restored.lines) == len(script.lines)
        assert restored.lines[0].text == script.lines[0].text

    def test_parse_chapter_with_fake_decision_gate_and_fallback(self):
        calls: list[tuple[str, dict[str, str]]] = []

        class FakeGate:
            def classify_dialogue_line(self, ctx: str, candidate_speakers: dict[str, str]):
                calls.append((ctx, candidate_speakers))
                if len(calls) == 1:
                    assert "快跑" in ctx
                    return {
                        "speaker": "苏清禾",
                        "speaker_confidence": 0.94,
                        "emotion": "excited",
                        "emotion_confidence": 0.89,
                        "latency_ms": 42.0,
                    }
                raise RuntimeError("simulated transient error")

        chapter_text = (
            "“快跑，大门已经打开了！”\n"
            "赵虎拍案怒喝：“休想逃出我的掌心！”"
        )
        script = parse_chapter_to_script(
            chapter_text=chapter_text,
            characters=_sample_characters(),
            novel_id="n_dg",
            chapter_number=1,
            decision_gate=FakeGate(),
        )

        assert script.used_decision_gate is True
        assert len(calls) == 2
        assert "旁白" in calls[0][1]
        assert "沈砚" in calls[0][1]

        dialogues = [line for line in script.lines if line.kind == "dialogue"]
        assert dialogues[0].speaker == "苏清禾"
        assert dialogues[0].emotion == "excited"
        assert dialogues[0].confidence == pytest.approx(0.94)
        # 第二句触发异常，平滑降级到确定性规则
        assert dialogues[1].speaker == "赵虎"
        assert dialogues[1].emotion == "angry"

    def test_render_audio_drama_ffmpeg_concat_skip_failure_and_bgm(self, tmp_path: Path):
        script = AudioDramaScript(
            novel_id="n_render",
            chapter_number=1,
            title="测试渲染",
            lines=[
                DramaLine(index=0, kind="narration", speaker="旁白", text="雨夜微凉。"),
                DramaLine(index=1, kind="dialogue", speaker="沈砚", text="动手吧。", emotion="calm"),
                DramaLine(index=2, kind="dialogue", speaker="沈砚", text="这一句故意失败。", emotion="angry"),
                DramaLine(index=3, kind="dialogue", speaker="沈砚", text="同人连说。"),
            ],
        )

        def fake_tts(line: DramaLine, seg_path: Path) -> None:
            if "故意失败" in line.text:
                raise RuntimeError("mock tts error")
            freq = 330.0 if line.speaker == "旁白" else 520.0
            _write_sine_wav(seg_path, duration_sec=0.25, freq=freq)

        out_mp3 = tmp_path / "drama_no_bgm.mp3"
        info = render_audio_drama(script, out_mp3, tts_fn=fake_tts)

        assert out_mp3.exists()
        assert info["line_count"] == 3  # 1 句失败被安全跳过
        assert info["size_bytes"] > 1000
        # 3 * 0.25s + 0.32s(换人) + 0.16s(同人) ≈ 1.23s
        assert info["duration_sec"] >= 1.0

        # 验证 BGM 循环混音分支
        bgm_wav = tmp_path / "bgm.wav"
        _write_sine_wav(bgm_wav, duration_sec=0.20, freq=220.0)
        out_bgm_mp3 = tmp_path / "drama_with_bgm.mp3"
        info_bgm = render_audio_drama(
            script,
            out_bgm_mp3,
            tts_fn=fake_tts,
            bgm_path=str(bgm_wav),
            bgm_volume=0.15,
        )
        assert out_bgm_mp3.exists()
        assert info_bgm["line_count"] == 3
        assert info_bgm["size_bytes"] > 1000
        assert info_bgm["duration_sec"] >= 1.0


# ---------------------------------------------------------------------------
# 2. FastAPI Audio Drama Routes (Mounted on Standalone Test App)
# ---------------------------------------------------------------------------


class TestAudioDramaRoutes:
    @pytest.fixture
    def client_and_workspace(self, tmp_path: Path):
        old_ws = api_helpers.get_workspace()
        api_helpers.set_workspace(str(tmp_path))

        novel_id = "novel_drama_demo"
        novel_dir = tmp_path / "novels" / novel_id
        chapters_dir = novel_dir / "chapters"
        chapters_dir.mkdir(parents=True)

        (novel_dir / "novel.json").write_text(
            json.dumps(
                {
                    "novel_id": novel_id,
                    "title": "风起青萍",
                    "characters": _sample_characters(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (chapters_dir / "chapter_001.json").write_text(
            json.dumps(
                {
                    "chapter_number": 1,
                    "title": "初入青萍镇",
                    "full_text": (
                        "青石镇夜色沉沉。\n"
                        "赵虎怒喝：“把账册交出来！”\n"
                        "沈砚淡然道：“阁下未免太心急了。”"
                    ),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        test_app = FastAPI()
        test_app.include_router(audio_drama_router)
        client = TestClient(test_app)

        yield client, tmp_path, novel_id
        api_helpers.set_workspace(old_ws)

    def test_four_audio_drama_endpoints_end_to_end(self, client_and_workspace):
        client, tmp_path, novel_id = client_and_workspace

        # 1) 初始状态查询
        r0 = client.get(f"/api/novels/{novel_id}/chapters/1/audio-drama")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["novel_id"] == novel_id
        assert d0["chapter_number"] == 1
        assert d0["has_script"] is False
        assert d0["has_audio"] is False
        assert d0["script"] is None
        assert d0["audio_url"] is None
        assert len(d0["available_voices"]) >= 8

        # 未合成时下载音频返回 404
        r_missing = client.get(f"/api/novels/{novel_id}/chapters/1/audio-drama/audio")
        assert r_missing.status_code == 404

        # 2) 生成台本（显式关闭 decision_gate 确保离线执行）
        r1 = client.post(
            f"/api/novels/{novel_id}/chapters/1/audio-drama/script",
            json={
                "custom_cast": {"沈砚": "zh-CN-YunxiaNeural"},
                "use_decision_gate": False,
            },
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["status"] == "ok"
        assert d1["script"]["title"] == "初入青萍镇"
        assert len(d1["script"]["lines"]) >= 4
        script_file = tmp_path / "novels" / novel_id / "audio_drama" / "chapter_001_script.json"
        assert script_file.exists()

        # 3) 用户在前端编辑台本后触发合成（注入离线 fake tts_fn 真实走 FFmpeg）
        edited_script = d1["script"]
        edited_script["lines"][-1]["emotion"] = "sarcastic"

        def _offline_render(script_obj, output_mp3, *, bgm_path=None, bgm_volume=0.12):
            return render_audio_drama(
                script_obj,
                output_mp3,
                tts_fn=lambda _line, seg: _write_sine_wav(seg, duration_sec=0.15),
                bgm_path=bgm_path,
                bgm_volume=bgm_volume,
            )

        with patch("src.api.audio_drama_routes.render_audio_drama", side_effect=_offline_render):
            r2 = client.post(
                f"/api/novels/{novel_id}/chapters/1/audio-drama/render",
                json={"script": edited_script},
            )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["status"] == "ok"
        assert d2["audio_url"] == f"/api/novels/{novel_id}/chapters/1/audio-drama/audio"
        assert d2["line_count"] == len(edited_script["lines"])
        assert d2["size_bytes"] > 500
        assert d2["duration_sec"] > 0.3

        # 4) 下载音频接口返回 200 且 MIME 与实际音频魔数匹配（有 FFmpeg 为 audio/mpeg，降级 WAV 为 audio/wav）
        r3 = client.get(d2["audio_url"])
        assert r3.status_code == 200
        expected_mime = "audio/wav" if r3.content[:4] == b"RIFF" else "audio/mpeg"
        assert r3.headers["content-type"].startswith(expected_mime)
        assert len(r3.content) == d2["size_bytes"]

        # 再次查询状态，has_script 与 has_audio 均为 True，且保留前端编辑后的情绪
        r4 = client.get(f"/api/novels/{novel_id}/chapters/1/audio-drama")
        assert r4.status_code == 200
        d4 = r4.json()
        assert d4["has_script"] is True
        assert d4["has_audio"] is True
        assert d4["audio_url"] == d2["audio_url"]
        assert d4["script"]["lines"][-1]["emotion"] == "sarcastic"

    def test_invalid_novel_id_rejected(self, client_and_workspace):
        client, _tmp, _nid = client_and_workspace
        resp = client.get("/api/novels/..%2Fevil/chapters/1/audio-drama")
        assert resp.status_code in (400, 404)


# ---------------------------------------------------------------------------
# 3. AgentChat d1-2B Intent Routing Wiring
# ---------------------------------------------------------------------------


class TestAgentChatIntentWiring:
    def _make_workspace(self, tmp_path: Path) -> tuple[str, str]:
        novel_id = "novel_chat_dg"
        ndir = tmp_path / "novels" / novel_id
        ndir.mkdir(parents=True)
        (ndir / "novel.json").write_text(
            json.dumps({"novel_id": novel_id, "title": "测试书"}, ensure_ascii=False),
            encoding="utf-8",
        )
        return str(tmp_path), novel_id

    def test_high_confidence_intent_injects_system_prompt_and_returns_metadata(self, tmp_path: Path):
        ws, novel_id = self._make_workspace(tmp_path)
        captured_messages: list[list[dict]] = []

        class FakeLLM:
            model = "fake-llm"

            def chat(self, messages, **_kwargs):
                captured_messages.append(messages)
                return SimpleNamespace(content=json.dumps({"reply": "已为你查好伏笔状态。"}, ensure_ascii=False))

        fake_gate = MagicMock()
        fake_gate.classify_user_intent.return_value = ChoiceDecision(
            best_index=2,
            best_option="query_ledger",
            probs={"rewrite_prose": 0.03, "edit_outline": 0.04, "query_ledger": 0.91, "export_novel": 0.02},
            confidence=0.91,
            latency_ms=65.2,
        )

        with patch("src.llm.llm_client.create_llm_client", return_value=FakeLLM()):
            result = run_agent_chat(
                workspace=ws,
                novel_id=novel_id,
                message="帮我查一下目前还有哪些伏笔没回收？",
                decision_gate=fake_gate,
            )

        fake_gate.classify_user_intent.assert_called_once()
        assert result["reply"] == "已为你查好伏笔状态。"
        assert result["detected_intent"]["intent"] == "query_ledger"
        assert result["detected_intent"]["confidence"] == pytest.approx(0.91)
        assert captured_messages
        sys_prompt = captured_messages[0][0]["content"]
        assert "System One 路由聚焦" in sys_prompt
        assert "query_ledger" in sys_prompt

    def test_low_confidence_intent_does_not_inject_prompt_and_exception_is_safe(self, tmp_path: Path):
        ws, novel_id = self._make_workspace(tmp_path)
        captured_messages: list[list[dict]] = []

        class FakeLLM:
            model = "fake-llm"

            def chat(self, messages, **_kwargs):
                captured_messages.append(messages)
                return SimpleNamespace(content=json.dumps({"reply": "收到。"}, ensure_ascii=False))

        # 低置信度不注入路由聚焦
        low_gate = MagicMock()
        low_gate.classify_user_intent.return_value = ChoiceDecision(
            best_index=0,
            best_option="rewrite_prose",
            probs={"rewrite_prose": 0.55, "edit_outline": 0.45},
            confidence=0.55,
            latency_ms=50.0,
        )
        with patch("src.llm.llm_client.create_llm_client", return_value=FakeLLM()):
            res_low = run_agent_chat(ws, novel_id, "随便聊聊", decision_gate=low_gate)
        assert res_low["detected_intent"]["intent"] == "rewrite_prose"
        assert "System One 路由聚焦" not in captured_messages[0][0]["content"]

        # decision_gate 抛异常时静默跳过，不破坏正常对话
        broken_gate = MagicMock()
        broken_gate.classify_user_intent.side_effect = RuntimeError("gate down")
        with patch("src.llm.llm_client.create_llm_client", return_value=FakeLLM()):
            res_err = run_agent_chat(ws, novel_id, "你好", decision_gate=broken_gate)
        assert res_err["reply"] == "收到。"
        assert "detected_intent" not in res_err


# ---------------------------------------------------------------------------
# 4. StateWriteback d1-2B Character Objective State Cross-Check Wiring
# ---------------------------------------------------------------------------


class TestStateWritebackDecisionGateWiring:
    def test_detects_character_death_updates_status_and_caps_at_top_3(self):
        inspected: list[tuple[str, str]] = []

        class FakeGate:
            def inspect_character_state(
                self,
                chapter_snippet: str,
                character_name: str,
                *,
                protagonist_name: str = "主角",
            ) -> CharacterStateCheck:
                inspected.append((character_name, protagonist_name))
                if character_name == "赵虎":
                    return CharacterStateCheck(
                        character_name="赵虎",
                        is_dead=True,
                        prob_dead=0.94,
                        stance="enemy",
                        stance_confidence=0.91,
                        injury_level=2,
                        location="黑风谷口",
                        latency_ms=88.5,
                    )
                return CharacterStateCheck(
                    character_name=character_name,
                    is_dead=False,
                    prob_dead=0.05,
                    stance="ally",
                    stance_confidence=0.88,
                    injury_level=0,
                    location="黑风谷口",
                    latency_ms=72.0,
                )

        # 5 个角色：沈砚(4次)、赵虎(3次)、苏清禾(2次)、林小宝(1次)、未出场角色(0次)
        chapter_text = (
            "黑风谷口血雾弥漫。沈砚持剑而立，沈砚盯紧前方的赵虎。\n"
            "赵虎挥刀劈向沈砚，苏清禾急声提醒，苏清禾顺手掷出银针。\n"
            "沈砚反手一剑贯穿赵虎咽喉，赵虎双眼圆睁倒地，彻底断绝生机。\n"
            "远处的林小宝看得目瞪口呆。"
        )
        characters = [
            {"name": "沈砚", "role": "主角", "status": {"health": "良好"}},
            {"name": "赵虎", "role": "反派", "status": {"health": "健康", "faction": "血刀门"}},
            {"name": "苏清禾", "role": "女主", "status": {"health": "良好"}},
            {"name": "林小宝", "role": "配角", "status": {"health": "良好"}},
            {"name": "路人甲", "role": "龙套", "status": {"health": "良好"}},
        ]

        runtime = ChapterRuntime(decision_gate=FakeGate())
        runtime.get_llm = MagicMock(return_value=None)  # type: ignore[method-assign]

        state: dict[str, Any] = {
            "current_chapter": 7,
            "current_chapter_text": chapter_text,
            "characters": characters,
            "world_setting": {},
            "outline": {"chapters": [{"chapter_number": 7, "title": "谷口死战"}]},
        }

        out = state_writeback_node(state, config={"configurable": {"runtime": runtime}})

        # 仅核验出场频次最高的 3 名角色（林小宝、路人甲不触发）
        inspected_names = [n for n, _ in inspected]
        assert inspected_names == ["沈砚", "赵虎", "苏清禾"]
        assert all(protag == "沈砚" for _, protag in inspected)

        # 赵虎状态被同步标记死亡，且保留已有 faction 字段
        updated_chars = {c["name"]: c for c in out["characters"]}
        zhao_status = updated_chars["赵虎"]["status"]
        assert zhao_status["is_dead"] is True
        assert zhao_status["death_chapter"] == 7
        assert "已死亡" in zhao_status["health"]
        assert zhao_status["faction"] == "血刀门"
        assert zhao_status["location"] == "黑风谷口"

        # decisions 中写入 step="decision_gate_character_state" 且包含全部核验详情
        dg_decisions = [
            d for d in out["decisions"]
            if d.get("step") == "decision_gate_character_state"
        ]
        assert len(dg_decisions) == 1
        assert "赵虎" in dg_decisions[0]["decision"]
        assert dg_decisions[0]["data"]["newly_marked_dead"] == ["赵虎"]
        assert len(dg_decisions[0]["data"]["checks"]) == 3

    def test_already_dead_or_low_prob_does_not_overwrite_status(self):
        class FakeGate:
            def inspect_character_state(self, _snippet: str, name: str, **_kw):
                if name == "旧反派":
                    return CharacterStateCheck(
                        character_name=name,
                        is_dead=True,
                        prob_dead=0.98,
                        stance="enemy",
                        stance_confidence=0.9,
                        injury_level=2,
                        location=None,
                        latency_ms=40.0,
                    )
                return CharacterStateCheck(
                    character_name=name,
                    is_dead=True,
                    prob_dead=0.60,  # 低于 0.75 阈值，不应改写
                    stance="neutral",
                    stance_confidence=0.6,
                    injury_level=1,
                    location=None,
                    latency_ms=40.0,
                )

        characters = [
            {"name": "旧反派", "role": "反派", "status": {"health": "已死亡", "is_dead": True}},
            {"name": "受伤甲", "role": "配角", "status": {"health": "轻伤"}},
        ]
        runtime = ChapterRuntime(decision_gate=FakeGate())
        runtime.get_llm = MagicMock(return_value=None)  # type: ignore[method-assign]

        state: dict[str, Any] = {
            "current_chapter": 8,
            "current_chapter_text": "旧反派的尸身仍在原地，受伤甲扶着墙壁站起身。",
            "characters": characters,
            "world_setting": {},
        }
        out = state_writeback_node(state, config={"configurable": {"runtime": runtime}})
        updated_chars = {c["name"]: c for c in out["characters"]}
        assert updated_chars["受伤甲"]["status"].get("is_dead") is not True
        dg_decisions = [
            d for d in out["decisions"]
            if d.get("step") == "decision_gate_character_state"
        ]
        assert len(dg_decisions) == 1
        assert dg_decisions[0]["data"]["newly_marked_dead"] == []

    def test_death_marks_character_profile_status_as_deceased_enum_and_preserves_snapshot(self):
        from src.novel.models.character import CharacterProfile

        class FakeGate:
            def inspect_character_state(self, _snippet: str, name: str, **_kw):
                return CharacterStateCheck(
                    character_name=name,
                    is_dead=(name == "赵虎"),
                    prob_dead=0.95 if name == "赵虎" else 0.05,
                    stance="enemy",
                    stance_confidence=0.9,
                    injury_level=2 if name == "赵虎" else 0,
                    location="断崖",
                    latency_ms=40.0,
                )

        profile = CharacterProfile(
            name="赵虎",
            gender="男",
            age=40,
            occupation="镖头",
            role="反派",
            status="active",
            appearance={
                "height": "182cm",
                "build": "魁梧",
                "hair": "短黑发",
                "eyes": "浓眉虎目",
                "clothing_style": "玄铁劲装",
            },
            personality={
                "traits": ["暴躁", "狠辣", "多疑"],
                "core_belief": "强者为尊",
                "motivation": "夺取秘籍",
                "flaw": "刚愎自用",
                "speech_style": "江湖粗豪",
            },
        )
        orig_dict = profile.model_dump()
        characters = [orig_dict]

        runtime = ChapterRuntime(decision_gate=FakeGate())
        runtime.get_llm = MagicMock(return_value=None)  # type: ignore[method-assign]

        state: dict[str, Any] = {
            "current_chapter": 9,
            "current_chapter_text": "赵虎胸口中剑，倒在断崖边彻底咽气身亡。",
            "characters": characters,
            "world_setting": {},
        }
        out = state_writeback_node(state, config={"configurable": {"runtime": runtime}})

        # 原输入快照未被原地修改
        assert orig_dict["status"] == "active"

        # 返回列表中的角色严格使用合法枚举 "deceased"，且通过 CharacterProfile.model_validate
        updated_zhao = out["characters"][0]
        assert updated_zhao["status"] == "deceased"
        assert updated_zhao["death_chapter"] == 9
        assert "d1-2B" in updated_zhao["death_note"]
        validated = CharacterProfile.model_validate(updated_zhao)
        assert validated.status == "deceased"


class TestAudioDramaSecurityAndFallbacks:
    def test_bgm_path_traversal_rejected_in_engine_and_route(self, tmp_path: Path):
        script = AudioDramaScript(
            novel_id="n_sec",
            chapter_number=1,
            title="安全测试",
            lines=[DramaLine(index=0, kind="narration", speaker="旁白", text="测试文本。")],
        )
        out_mp3 = tmp_path / "novels" / "n_sec" / "audio_drama" / "chapter_001.mp3"
        with pytest.raises(ValueError, match="BGM"):
            render_audio_drama(
                script,
                out_mp3,
                tts_fn=lambda _line, seg: _write_sine_wav(seg, duration_sec=0.1),
                bgm_path="/etc/passwd",
            )

        # HTTP 路由返回 400
        old_ws = api_helpers.get_workspace()
        api_helpers.set_workspace(str(tmp_path))
        try:
            novel_dir = tmp_path / "novels" / "n_sec"
            (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)
            (novel_dir / "novel.json").write_text(
                json.dumps({"novel_id": "n_sec", "title": "测试"}, ensure_ascii=False),
                encoding="utf-8",
            )
            (novel_dir / "chapters" / "chapter_001.txt").write_text("雨夜微凉。", encoding="utf-8")

            app = FastAPI()
            app.include_router(audio_drama_router)
            client = TestClient(app)

            r = client.post(
                "/api/novels/n_sec/chapters/1/audio-drama/render",
                json={"bgm_path": "/etc/passwd"},
            )
            assert r.status_code == 400
            assert "BGM" in r.json()["detail"]
        finally:
            api_helpers.set_workspace(old_ws)

    def test_macos_say_fallback_uses_double_dash_separator_and_afconvert(self, tmp_path: Path):
        from src.tts.audio_drama import _macos_say_fallback

        called_cmds: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            called_cmds.append(list(cmd))
            if cmd[0] == "say":
                out_idx = cmd.index("-o") + 1
                Path(cmd[out_idx]).write_bytes(b"FORMfakeaiff")
                return SimpleNamespace(returncode=0, stderr="", stdout="")
            if "afconvert" in cmd[0]:
                Path(cmd[-1]).write_bytes(b"RIFFfakewav")
                return SimpleNamespace(returncode=0, stderr="", stdout="")
            return SimpleNamespace(returncode=0, stderr="", stdout="")

        line = DramaLine(index=0, kind="dialogue", speaker="沈砚", text="-v Evil --flag 文本")
        seg = tmp_path / "seg.mp3"
        with (
            patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            ok = _macos_say_fallback(line, seg)

        assert ok is True
        assert called_cmds
        say_cmd = called_cmds[0]
        assert say_cmd[0] == "say"
        assert "--" in say_cmd
        dash_idx = say_cmd.index("--")
        assert say_cmd[dash_idx + 1] == line.text

    def test_drama_line_from_dict_sanitizes_invalid_prosody_and_wav_mime(self, tmp_path: Path):
        line = DramaLine.from_dict(
            {"text": "怒喝台词", "emotion": "angry", "rate": "bad_rate", "pitch": "invalid"}
        )
        assert line.rate == EMOTION_PROSODY["angry"]["rate"]
        assert line.pitch == EMOTION_PROSODY["angry"]["pitch"]

        # WAV 文件头返回 audio/wav，且 GET /audio-drama 带 duration_sec & size_bytes
        old_ws = api_helpers.get_workspace()
        api_helpers.set_workspace(str(tmp_path))
        try:
            novel_dir = tmp_path / "novels" / "n_wav"
            (novel_dir / "audio_drama").mkdir(parents=True, exist_ok=True)
            (novel_dir / "novel.json").write_text(
                json.dumps({"novel_id": "n_wav", "title": "测试"}, ensure_ascii=False),
                encoding="utf-8",
            )
            wav_file = novel_dir / "audio_drama" / "chapter_001.mp3"
            _write_sine_wav(wav_file, duration_sec=0.5)

            app = FastAPI()
            app.include_router(audio_drama_router)
            client = TestClient(app)

            r_audio = client.get("/api/novels/n_wav/chapters/1/audio-drama/audio")
            assert r_audio.status_code == 200
            assert r_audio.headers["content-type"].startswith("audio/wav")

            r_status = client.get("/api/novels/n_wav/chapters/1/audio-drama")
            assert r_status.status_code == 200
            st_data = r_status.json()
            assert st_data["has_audio"] is True
            assert st_data["size_bytes"] == wav_file.stat().st_size
            assert st_data["duration_sec"] >= 0.4
        finally:
            api_helpers.set_workspace(old_ws)
