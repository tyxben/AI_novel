"""Offline test suite for v5.0 Live Streaming Single-Chapter Writer."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import helpers as api_helpers
from src.api import stream_chapter_routes
from src.novel.services import stream_chapter_writer
from src.novel.services.stream_chapter_writer import (
    _KNOWN_LLM_KEY_ENVS,
    _StreamingLLMProxy,
    stream_generate_chapter,
)
from src.novel.storage.file_manager import FileManager
from src.utils.api_keys import clear_thread_keys, get_api_key, get_thread_keys
from tests.novel.fake_llm import FakeLLMResponse, ScriptedFakeLLM


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


def _build_minimal_novel_project(
    workspace: Path,
    novel_id: str = "novel_stream_test",
    *,
    with_checkpoint: bool = True,
) -> Path:
    """Create a self-contained novel project under *workspace* for offline tests."""
    fm = FileManager(str(workspace))
    novel_dir = workspace / "novels" / novel_id
    novel_dir.mkdir(parents=True, exist_ok=True)
    (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)

    outline = {
        "template": "cyclic_upgrade",
        "main_storyline": {
            "protagonist": "陆辰",
            "protagonist_goal": "查明青铜古镜背后的宗门秘辛",
            "core_conflict": "暗桩势力暗中围剿，争夺残缺古镜",
            "character_arc": "从隐忍试探到主动破局",
            "stakes": "失手则青云镇旧部尽毁",
            "theme_statement": "逆境破局",
        },
        "acts": [
            {
                "name": "第一幕：风起青云",
                "description": "雨夜查案，初现端倪",
                "start_chapter": 1,
                "end_chapter": 3,
            }
        ],
        "volumes": [
            {
                "volume_number": 1,
                "title": "第一卷 青云暗潮",
                "core_conflict": "古镜下落与暗桩渗透",
                "resolution": "揭破黑市交易并全身而退",
                "chapters": [1, 2, 3],
                "start_chapter": 1,
                "end_chapter": 3,
                "narrative_milestones": [
                    {
                        "milestone_id": "v1_m1",
                        "description": "雨夜查验古镜密文",
                        "target_chapter_range": [1, 2],
                        "verification_type": "auto_keyword",
                        "verification_criteria": ["古镜"],
                        "priority": "high",
                    }
                ],
            }
        ],
        "chapters": [
            {
                "chapter_number": 1,
                "title": "雨夜青云镇",
                "goal": "陆辰潜入青云镇旧书肆查探青铜古镜密文，遭遇沈孤鸿派来的暗桩试探。",
                "key_events": [
                    "雨夜抵达旧书肆，发现刻痕暗号",
                    "与暗桩在茶室展开潜台词试探交锋",
                    "识破陷阱并带走半页残谱",
                ],
                "involved_characters": ["陆辰", "沈孤鸿"],
                "plot_threads": ["古镜秘辛"],
                "estimated_words": 1500,
                "mood": "蓄力",
                "storyline_progress": "初获古镜密文线索",
                "chapter_summary": "陆辰雨夜潜入青云镇旧书肆查探古镜线索，智破暗桩试探。",
                "chapter_brief": {
                    "main_conflict": "茶室试探与暗号争夺",
                    "payoff": "陆辰反将一军逼退暗桩",
                    "character_arc_step": "展现临危不乱的算计",
                    "foreshadowing_plant": ["青铜古镜缺口"],
                    "foreshadowing_collect": [],
                    "end_hook_type": "悬疑",
                },
            },
            {
                "chapter_number": 2,
                "title": "暗巷听雨",
                "goal": "顺着残谱追查至听雨楼，揭开第二重线索。",
                "key_events": ["夜探听雨楼", "截获密信"],
                "involved_characters": ["陆辰"],
                "plot_threads": ["古镜秘辛"],
                "estimated_words": 1500,
                "mood": "小爽",
                "storyline_progress": "锁定幕后联络点",
                "chapter_summary": "陆辰夜探听雨楼截获密信。",
                "chapter_brief": {
                    "main_conflict": "密信截杀",
                    "payoff": "成功脱身并拿回实证",
                },
            },
        ],
    }

    characters = [
        {
            "character_id": "char_luchen",
            "name": "陆辰",
            "alias": [],
            "gender": "男",
            "age": 20,
            "occupation": "游方剑客",
            "role": "主角",
            "appearance": {
                "height": "180cm",
                "build": "修长",
                "hair": "束发",
                "eyes": "沉静黑眸",
                "clothing_style": "青灰长衫",
                "distinctive_features": ["左手虎口旧疤"],
            },
            "personality": {
                "traits": ["冷静", "机敏", "克制"],
                "core_belief": "谋定而后动",
                "motivation": "查清师门旧案",
                "flaw": "不轻信旁人",
                "speech_style": "简练留白",
                "catchphrases": [],
            },
        },
        {
            "character_id": "char_shen",
            "name": "沈孤鸿",
            "alias": [],
            "gender": "男",
            "age": 34,
            "occupation": "影阁执事",
            "role": "反派",
            "appearance": {
                "height": "178cm",
                "build": "精瘦",
                "hair": "披肩长发",
                "eyes": "狭长冷目",
                "clothing_style": "玄色鹤氅",
                "distinctive_features": ["腰佩墨玉算盘"],
            },
            "personality": {
                "traits": ["多疑", "阴鸷", "算计"],
                "core_belief": "利益至上",
                "motivation": "集齐古镜残片",
                "flaw": "自负",
                "speech_style": "温和中藏锋",
                "catchphrases": [],
            },
        },
    ]

    world_setting = {
        "era": "架空古代武侠",
        "location": "青云镇与江南暗市",
        "terms": {"青铜古镜": "镌刻残缺星图的上古秘器"},
        "rules": ["影阁耳目遍布各大城镇"],
    }

    style_bible = {
        "quantitative_targets": {
            "avg_sentence_length": [15, 35],
            "dialogue_ratio": [0.2, 0.4],
            "paragraph_length": [2, 5],
            "sensory_density": [2, 6],
            "exclamation_ratio": [0.0, 0.08],
        },
        "voice_description": "凝练克制的古典武侠书面叙事，重视光影与潜台词。",
        "narrative_pov": "第三人称有限视角（紧贴陆辰）",
        "register_style": "自然雅致书面语，杜绝现代网络口水腔",
        "dialogue_style": "对话短促有锋芒，话中有话",
        "exemplar_paragraphs": [
            "檐角雨水顺着青瓦连成细线，滴在石阶凹处发出清脆微响。陆辰并未急着推门，只借着门缝里漏出的半寸灯火，打量着廊下那双沾满黄泥的官靴。"
        ],
        "anti_patterns": ["播报式情绪词", "电报体碎段"],
    }

    novel_data = {
        "novel_id": novel_id,
        "title": "青云古镜录",
        "genre": "武侠",
        "theme": "江湖悬疑与暗局博弈",
        "target_words": 50000,
        "style_name": "wuxia.classical",
        "template": "cyclic_upgrade",
        "status": "initialized",
        "current_chapter": 0,
        "total_chapters": 2,
        "outline": outline,
        "world_setting": world_setting,
        "characters": characters,
        "main_storyline": outline["main_storyline"],
        "style_bible": style_bible,
        "chapters": [],
        "config": {"llm": {"provider": "auto"}},
    }
    fm.save_novel(novel_id, novel_data)

    if with_checkpoint:
        checkpoint_data = {
            "novel_id": novel_id,
            "workspace": str(workspace),
            "genre": "武侠",
            "theme": "江湖悬疑与暗局博弈",
            "target_words": 50000,
            "style_name": "wuxia.classical",
            "template": "cyclic_upgrade",
            "config": {"llm": {"provider": "auto"}},
            "outline": outline,
            "world_setting": world_setting,
            "characters": characters,
            "main_storyline": outline["main_storyline"],
            "style_bible": style_bible,
            "chapters": [],
            "current_chapter": 0,
            "total_chapters": 2,
            "silent_mode": True,
            "decisions": [],
            "errors": [],
            "completed_nodes": [],
        }
        (novel_dir / "checkpoint.json").write_text(
            json.dumps(checkpoint_data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    return novel_dir


class _PolishingFakeLLM(ScriptedFakeLLM):
    """Fake LLM whose line_edit genuinely polishes text so draft_replace fires."""

    def __init__(self, *, seed: int = 20261230) -> None:
        super().__init__(seed=seed)
        self.received_user_prompts: list[str] = []

    def chat(
        self,
        messages: list[dict],
        temperature: float = 0.7,
        json_mode: bool = False,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> FakeLLMResponse:
        for m in messages or []:
            if isinstance(m, dict) and m.get("role") == "user":
                self.received_user_prompts.append(str(m.get("content") or ""))
        return super().chat(
            messages,
            temperature=temperature,
            json_mode=json_mode,
            max_tokens=max_tokens,
            **kwargs,
        )

    @staticmethod
    def _line_edit(user: str) -> str:
        base = ScriptedFakeLLM._line_edit(user)
        # Apply a subtle polish keeping length firmly within [65%, 135%]
        return base + "\n\n夜雨渐歇，青石街角灯火微晃，陆辰将残谱收入袖中，身形悄然隐入长街雾气。"


class _OpenAIStreamFakeLLM(_PolishingFakeLLM):
    """Fake LLM exposing OpenAI-compatible raw_client.chat.completions.create(stream=True)."""

    def __init__(self) -> None:
        super().__init__()
        self.model = "fake-openai-stream"
        self.stream_calls = 0
        parent = self

        class _Completions:
            def create(self, **kwargs: Any):
                assert kwargs.get("stream") is True
                parent.stream_calls += 1
                messages = kwargs.get("messages") or []
                system = ""
                for m in messages:
                    if isinstance(m, dict) and m.get("role") == "system":
                        system = str(m.get("content") or "")
                        break
                prose = parent._scene_text(system)
                # Inject a split <think>...</think> block across chunk boundaries
                stream_pieces = [
                    "<thi",
                    "nk>内部草稿推理，绝不能泄漏到正文。</thi",
                    "nk>\n\n",
                ]
                for i in range(0, len(prose), 45):
                    stream_pieces.append(prose[i : i + 45])

                def _gen():
                    for idx, piece in enumerate(stream_pieces):
                        is_last = idx == len(stream_pieces) - 1
                        yield SimpleNamespace(
                            model="fake-openai-stream",
                            choices=[
                                SimpleNamespace(
                                    delta=SimpleNamespace(content=piece),
                                    finish_reason="stop" if is_last else None,
                                )
                            ],
                        )

                return _gen()

        self.raw_client = SimpleNamespace(
            chat=SimpleNamespace(completions=_Completions())
        )


def _parse_sse_body(raw_body: str) -> list[tuple[str, dict[str, Any]]]:
    """Parse standard SSE response text into ``[(event_name, parsed_data), ...]``."""
    events: list[tuple[str, dict[str, Any]]] = []
    normalized = raw_body.replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(":"):
            continue
        ev_name = "message"
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                val = line[5:]
                data_lines.append(val[1:] if val.startswith(" ") else val)
        if data_lines:
            events.append((ev_name, json.loads("\n".join(data_lines))))
    return events


@pytest.fixture
def isolated_no_keys(monkeypatch):
    """Ensure NO real API keys (env, thread-local, or config.local.yaml) leak into tests."""
    for env_key in _KNOWN_LLM_KEY_ENVS:
        monkeypatch.delenv(env_key, raising=False)
    clear_thread_keys()
    monkeypatch.setattr(stream_chapter_writer, "_load_llm_config", lambda: {})
    yield
    clear_thread_keys()


# ---------------------------------------------------------------------------
# Test 1: Offline No-Key Graceful Mode
# ---------------------------------------------------------------------------


def test_offline_no_key_mode_streams_preview_without_disk_mutation(
    tmp_path: Path, isolated_no_keys
):
    novel_dir = _build_minimal_novel_project(tmp_path, "novel_offline_01")
    novel_json_path = novel_dir / "novel.json"
    chapters_dir = novel_dir / "chapters"

    before_novel_json = novel_json_path.read_text(encoding="utf-8")
    before_chapters = list(chapters_dir.iterdir())

    events = list(
        stream_generate_chapter(
            str(novel_dir),
            chapter_number=None,  # auto-selects chapter 1
            guidance="加强茶室试探的剑拔弩张氛围",
            workspace=str(tmp_path),
        )
    )

    event_names = [name for name, _ in events]
    assert event_names[0] == "meta"
    assert event_names[-1] == "done"

    meta_data = events[0][1]
    assert meta_data["novel_id"] == "novel_offline_01"
    assert meta_data["chapter_number"] == 1
    assert meta_data["title"] == "雨夜青云镇"
    assert meta_data["has_llm"] is False
    assert meta_data["generation_mode"] == "offline_preview"

    stage_events = [data for name, data in events if name == "stage"]
    planning_statuses = [s["status"] for s in stage_events if s["stage"] == "planning"]
    writing_statuses = [s["status"] for s in stage_events if s["stage"] == "writing"]
    assert planning_statuses == ["running", "done"]
    assert writing_statuses == ["running", "done"]

    chunks = [data["delta"] for name, data in events if name == "chunk"]
    assert len(chunks) >= 2
    streamed_text = "".join(chunks)
    assert "雨夜青云镇" in streamed_text
    assert "加强茶室试探的剑拔弩张氛围" in streamed_text

    done_data = events[-1][1]
    assert done_data["status"] == "ok"
    assert done_data["committed"] is False
    assert done_data["generation_mode"] == "offline_preview"
    assert done_data["text"] == streamed_text
    assert done_data["word_count"] == len(streamed_text)
    assert "API Key" in done_data["notice"]

    # Guarantee ZERO mutations to chapters/ or novel.json
    assert list(chapters_dir.iterdir()) == before_chapters
    assert novel_json_path.read_text(encoding="utf-8") == before_novel_json


def test_stream_generate_chapter_validation_errors(tmp_path: Path, isolated_no_keys):
    missing = tmp_path / "novels" / "does_not_exist"
    with pytest.raises(FileNotFoundError):
        stream_generate_chapter(str(missing), workspace=str(tmp_path))

    novel_dir = _build_minimal_novel_project(tmp_path, "novel_val_01")
    with pytest.raises(ValueError):
        stream_generate_chapter(str(novel_dir), chapter_number=0, workspace=str(tmp_path))
    with pytest.raises(ValueError):
        stream_generate_chapter(
            str(novel_dir), chapter_number=10001, workspace=str(tmp_path)
        )


# ---------------------------------------------------------------------------
# Test 2: Full 5-Stage Injected Fake LLM Mode (+ OpenAI stream=True & <think> filter)
# ---------------------------------------------------------------------------


def test_injected_fake_llm_full_five_stages_chunks_draft_replace_and_atomic_commit(
    tmp_path: Path, isolated_no_keys
):
    novel_dir = _build_minimal_novel_project(tmp_path, "novel_full_01")
    fake_llm = _OpenAIStreamFakeLLM()

    events = list(
        stream_generate_chapter(
            str(novel_dir),
            chapter_number=1,
            budget_mode=False,
            guidance="强调青铜古镜在烛火下的细微异响",
            workspace=str(tmp_path),
            llm_client=fake_llm,
        )
    )

    event_names = [name for name, _ in events]
    assert event_names[0] == "meta"
    assert event_names[-1] == "done"

    meta_data = events[0][1]
    assert meta_data["has_llm"] is True
    assert meta_data["generation_mode"] == "llm"
    assert meta_data["chapter_number"] == 1

    # Verify all 5 stages executed and reached "done"
    stage_by_name: dict[str, list[str]] = {}
    for name, data in events:
        if name == "stage":
            stage_by_name.setdefault(data["stage"], []).append(data["status"])

    for stage_key in ("planning", "writing", "line_editing", "reviewing", "committing"):
        assert stage_key in stage_by_name, f"Missing stage: {stage_key}"
        assert "running" in stage_by_name[stage_key]
        assert "done" in stage_by_name[stage_key]

    # Verify real-time OpenAI stream=True chunks emitted & <think> block stripped
    assert fake_llm.stream_calls >= 1
    chunk_deltas = [data["delta"] for name, data in events if name == "chunk"]
    assert len(chunk_deltas) >= 3
    joined_chunks = "".join(chunk_deltas)
    assert "<think>" not in joined_chunks
    assert "</think>" not in joined_chunks
    assert "内部草稿推理" not in joined_chunks

    # Verify line_editing emitted draft_replace
    replace_events = [data for name, data in events if name == "draft_replace"]
    assert any(ev.get("stage") == "line_editing" for ev in replace_events)

    # Verify guidance propagated into prompts
    assert any("青铜古镜在烛火下的细微异响" in p for p in fake_llm.received_user_prompts)

    # Verify done payload
    done_data = events[-1][1]
    assert done_data["status"] == "ok"
    assert done_data["committed"] is True
    assert done_data["generation_mode"] == "llm"
    assert done_data["chapter_number"] == 1
    assert done_data["word_count"] == len(done_data["text"])
    assert done_data["word_count"] >= 400
    assert "身形悄然隐入长街雾气" in done_data["text"]

    # Verify atomic commit on disk (chapters/chapter_001.json + .txt + novel.json)
    ch_json_path = novel_dir / "chapters" / "chapter_001.json"
    ch_txt_path = novel_dir / "chapters" / "chapter_001.txt"
    assert ch_json_path.is_file()
    assert ch_txt_path.is_file()
    ch_record = json.loads(ch_json_path.read_text(encoding="utf-8"))
    assert ch_record["chapter_number"] == 1
    assert ch_record["word_count"] == done_data["word_count"]
    assert ch_txt_path.read_text(encoding="utf-8") == done_data["text"]
    fm = FileManager(str(tmp_path))
    loaded = fm.load_chapter("novel_full_01", 1)
    assert loaded is not None
    assert loaded["full_text"] == done_data["text"]

    updated_novel = json.loads((novel_dir / "novel.json").read_text(encoding="utf-8"))
    assert updated_novel["current_chapter"] >= 1

    # Next call with chapter_number=None automatically selects chapter 2
    next_events = list(
        stream_generate_chapter(
            str(novel_dir),
            chapter_number=None,
            budget_mode=True,
            workspace=str(tmp_path),
            llm_client=fake_llm,
        )
    )
    assert next_events[0][0] == "meta"
    assert next_events[0][1]["chapter_number"] == 2
    assert next_events[-1][0] == "done"
    assert next_events[-1][1]["committed"] is True
    assert (novel_dir / "chapters" / "chapter_002.txt").is_file()


def test_injected_llm_works_without_checkpoint_file(tmp_path: Path, isolated_no_keys):
    novel_dir = _build_minimal_novel_project(
        tmp_path, "novel_no_ckpt_01", with_checkpoint=False
    )
    assert not (novel_dir / "checkpoint.json").exists()
    fake_llm = _PolishingFakeLLM()

    events = list(
        stream_generate_chapter(
            str(novel_dir),
            chapter_number=1,
            budget_mode=True,
            workspace=str(tmp_path),
            llm_client=fake_llm,
        )
    )
    assert events[0][0] == "meta"
    assert events[-1][0] == "done"
    assert events[-1][1]["committed"] is True
    assert (novel_dir / "chapters" / "chapter_001.txt").is_file()


# ---------------------------------------------------------------------------
# Test 3: Budget Mode Skips Line Editing
# ---------------------------------------------------------------------------


def test_budget_mode_skips_line_editing_stage(tmp_path: Path, isolated_no_keys):
    novel_dir = _build_minimal_novel_project(tmp_path, "novel_budget_01")
    fake_llm = _PolishingFakeLLM()

    events = list(
        stream_generate_chapter(
            str(novel_dir),
            chapter_number=1,
            budget_mode=True,
            workspace=str(tmp_path),
            llm_client=fake_llm,
        )
    )

    line_edit_stages = [
        data for name, data in events if name == "stage" and data.get("stage") == "line_editing"
    ]
    assert len(line_edit_stages) == 1
    assert line_edit_stages[0]["status"] == "skipped"
    assert fake_llm.calls_by_kind["line_edit"] == 0

    done_events = [data for name, data in events if name == "done"]
    assert len(done_events) == 1
    assert done_events[0]["committed"] is True
    assert (novel_dir / "chapters" / "chapter_001.json").is_file()


# ---------------------------------------------------------------------------
# Test 4: Mid-Stream Cancellation Guarantees Zero Disk Commit
# ---------------------------------------------------------------------------


def test_cancel_event_mid_stream_aborts_cleanly_with_zero_disk_commit(
    tmp_path: Path, isolated_no_keys
):
    novel_dir = _build_minimal_novel_project(tmp_path, "novel_cancel_01")
    novel_json_path = novel_dir / "novel.json"
    chapters_dir = novel_dir / "chapters"
    before_novel_json = novel_json_path.read_text(encoding="utf-8")

    fake_llm = _OpenAIStreamFakeLLM()
    cancel_event = threading.Event()
    received_events: list[tuple[str, dict[str, Any]]] = []
    chunk_count = 0

    for ev_name, payload in stream_generate_chapter(
        str(novel_dir),
        chapter_number=1,
        workspace=str(tmp_path),
        cancel_event=cancel_event,
        llm_client=fake_llm,
    ):
        received_events.append((ev_name, payload))
        if ev_name == "chunk":
            chunk_count += 1
            if chunk_count >= 2:
                cancel_event.set()

    event_names = [name for name, _ in received_events]
    assert chunk_count >= 2
    assert "cancelled" in event_names
    assert "done" not in event_names

    cancelled_payload = next(p for n, p in received_events if n == "cancelled")
    assert cancelled_payload["committed"] is False
    assert "未写入磁盘" in cancelled_payload["message"]

    # Guarantee ZERO disk commit: no chapter file written, novel.json unchanged
    assert list(chapters_dir.iterdir()) == []
    assert novel_json_path.read_text(encoding="utf-8") == before_novel_json


# ---------------------------------------------------------------------------
# Test 5: FastAPI Router (404, 400 Traversal, 200 SSE, Thread-Local X-Api-Keys)
# ---------------------------------------------------------------------------


def test_fastapi_router_errors_sse_framing_and_thread_local_api_keys(
    tmp_path: Path, monkeypatch, isolated_no_keys
):
    monkeypatch.setattr(api_helpers, "_WORKSPACE", str(tmp_path))
    novel_dir = _build_minimal_novel_project(tmp_path, "novel_api_01")

    app = FastAPI()
    app.include_router(stream_chapter_routes.router)
    client = TestClient(app)

    # 1) 404 on nonexistent novel
    res_404 = client.post(
        "/api/novels/nonexistent_novel_xyz/chapters/generate/stream",
        json={"chapter_number": 1},
    )
    assert res_404.status_code == 404

    # 2) 400 on invalid novel ID / traversal attempt
    res_400_dot = client.post(
        "/api/novels/bad..traversal/chapters/generate/stream",
        json={"chapter_number": 1},
    )
    assert res_400_dot.status_code == 400

    res_400_encoded = client.post(
        "/api/novels/..%2Fsecret/chapters/generate/stream",
        json={"chapter_number": 1},
    )
    assert res_400_encoded.status_code in (400, 404)

    # 3) 200 text/event-stream valid SSE framing (offline preview path)
    res_ok = client.post(
        "/api/novels/novel_api_01/chapters/generate/stream",
        json={"chapter_number": 1, "budget_mode": True, "guidance": "测试路由流式"},
    )
    assert res_ok.status_code == 200
    assert res_ok.headers["content-type"].startswith("text/event-stream")
    assert res_ok.headers.get("cache-control") == "no-cache"
    assert res_ok.headers.get("x-accel-buffering") == "no"

    parsed = _parse_sse_body(res_ok.text)
    parsed_names = [n for n, _ in parsed]
    assert parsed_names[0] == "meta"
    assert "stage" in parsed_names
    assert "chunk" in parsed_names
    assert parsed_names[-1] == "done"
    assert parsed[-1][1]["committed"] is False
    assert parsed[-1][1]["generation_mode"] == "offline_preview"
    assert not (novel_dir / "chapters" / "chapter_001.json").exists()

    # 4) Verify X-Api-Keys thread-local scoping INSIDE streaming generator & cleanup after
    observed_inside: dict[str, Any] = {}
    worker_thread_id: list[int] = []

    def _spy_stream_generator(
        project_path: str,
        *,
        chapter_number: int | None = None,
        budget_mode: bool = False,
        guidance: str = "",
        cancel_event: threading.Event | None = None,
        workspace: str | None = None,
        llm_client: Any | None = None,
    ):
        worker_thread_id.append(threading.get_ident())
        observed_inside["deepseek"] = get_api_key("DEEPSEEK_API_KEY")
        observed_inside["thread_keys"] = get_thread_keys()
        yield (
            "meta",
            {
                "novel_id": "novel_api_01",
                "chapter_number": chapter_number or 1,
                "title": "测试章",
                "budget_mode": budget_mode,
                "has_llm": True,
                "generation_mode": "llm",
            },
        )
        yield ("chunk", {"delta": "测试正文流式片段。", "stage": "writing"})
        yield (
            "done",
            {
                "status": "ok",
                "novel_id": "novel_api_01",
                "chapter_number": chapter_number or 1,
                "title": "测试章",
                "text": "测试正文流式片段。",
                "word_count": 9,
                "committed": True,
                "generation_mode": "llm",
                "quality": None,
                "notice": "",
            },
        )

    monkeypatch.setattr(
        stream_chapter_routes, "stream_generate_chapter", _spy_stream_generator
    )

    secret_val = "sk-test-stream-key-987654321"
    res_keys = client.post(
        "/api/novels/novel_api_01/chapters/generate/stream",
        headers={"X-Api-Keys": json.dumps({"DEEPSEEK_API_KEY": secret_val})},
        json={"chapter_number": 1},
    )
    assert res_keys.status_code == 200
    assert observed_inside.get("deepseek") == secret_val
    assert observed_inside.get("thread_keys", {}).get("DEEPSEEK_API_KEY") == secret_val

    # Caller thread must never retain request keys
    assert get_thread_keys() == {}
    assert get_api_key("DEEPSEEK_API_KEY") is None

    # A subsequent request WITHOUT X-Api-Keys must NOT see leaked keys from prior worker thread
    observed_inside.clear()
    res_no_keys = client.post(
        "/api/novels/novel_api_01/chapters/generate/stream",
        json={"chapter_number": 1},
    )
    assert res_no_keys.status_code == 200
    assert observed_inside.get("deepseek") is None
    assert observed_inside.get("thread_keys") == {}


# ---------------------------------------------------------------------------
# Bonus Unit Test: _StreamingLLMProxy fallback slicing & think-tag stripping
# ---------------------------------------------------------------------------


def test_streaming_llm_proxy_fallback_strips_think_and_slices():
    import queue as queue_mod

    class _PlainLLM:
        def chat(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
            return FakeLLMResponse(
                content="<think>内部思考内容</think>\n第一段正文内容在这里展开，风声穿过廊柱，檐下铜铃轻响。",
                model="plain-fake",
                finish_reason="stop",
            )

    q: queue_mod.Queue[tuple[str, Any]] = queue_mod.Queue()
    proxy = _StreamingLLMProxy(_PlainLLM(), q)
    resp = proxy.chat([{"role": "user", "content": "写一段"}], json_mode=False)

    assert "<think>" not in resp.content
    assert "内部思考内容" not in resp.content
    assert resp.content.startswith("第一段正文内容")

    chunks = []
    while not q.empty():
        kind, piece = q.get_nowait()
        assert kind == "chunk"
        chunks.append(piece)
    assert len(chunks) >= 1
    assert "".join(chunks) == resp.content
