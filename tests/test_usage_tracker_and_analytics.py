"""Tests for v4.0 Cost & Efficiency Observability (UsageTracker) and Analytics/Onboarding API."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.api.app import app
from src.api.helpers import get_workspace, set_workspace
from src.llm.gemini_backend import GeminiBackend
from src.llm.ollama_backend import OllamaBackend
from src.llm.openai_backend import OpenAIBackend
from src.novel.services.decision_gate import NovelDecisionGate
from src.utils import usage_tracker as ut


@pytest.fixture(autouse=True)
def isolated_usage_db(tmp_path: Path):
    """Ensure every test runs against its own clean SQLite DB."""
    db_file = tmp_path / "test_usage.db"
    ut.set_usage_db_path(db_file)
    yield db_file
    ut.set_usage_db_path(None)


@pytest.fixture()
def temp_workspace(tmp_path: Path):
    """Temporarily point API workspace to a clean test directory."""
    orig = get_workspace()
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    set_workspace(str(ws))
    try:
        yield ws
    finally:
        set_workspace(orig)


# ---------------------------------------------------------------------------
# 1. Pricing & Context Unit Tests
# ---------------------------------------------------------------------------


def test_estimate_llm_cost_pricing_accuracy():
    # Free local / ollama models
    assert ut.estimate_llm_cost_usd("qwen2.5:7b", 5000, 2000, provider="ollama") == 0.0
    assert ut.estimate_llm_cost_usd("LiquidAI/d1-2B", 5000, 0, provider="local_d1") == 0.0
    assert ut.estimate_llm_cost_usd("local/llama3", 5000, 2000, provider="local") == 0.0

    # DeepSeek-chat: $0.27/1M in, $1.10/1M out
    ds_cost = ut.estimate_llm_cost_usd("deepseek-chat", 1_000_000, 1_000_000, provider="deepseek")
    assert ds_cost == pytest.approx(0.27 + 1.10, rel=1e-6)

    # DeepSeek-reasoner: $0.55/1M in, $2.19/1M out
    dsr_cost = ut.estimate_llm_cost_usd("deepseek-reasoner", 1_000_000, 500_000, provider="deepseek")
    assert dsr_cost == pytest.approx(0.55 + 2.19 * 0.5, rel=1e-6)

    # GPT-4o-mini vs GPT-4o
    mini_cost = ut.estimate_llm_cost_usd("gpt-4o-mini", 1_000_000, 1_000_000, provider="openai")
    full_cost = ut.estimate_llm_cost_usd("gpt-4o", 1_000_000, 1_000_000, provider="openai")
    assert mini_cost == pytest.approx(0.75, rel=1e-6)
    assert full_cost == pytest.approx(12.50, rel=1e-6)

    # Gemini flash vs pro
    assert ut.estimate_llm_cost_usd("gemini-2.5-flash", 1_000_000, 1_000_000, provider="gemini") == pytest.approx(0.75)
    assert ut.estimate_llm_cost_usd("gemini-2.5-pro", 1_000_000, 1_000_000, provider="gemini") == pytest.approx(11.25)

    # MiniMax / Kimi / GLM / Fallback
    assert ut.estimate_llm_cost_usd("MiniMax-M2.5", 1_000_000, 1_000_000) == pytest.approx(1.50)
    assert ut.estimate_llm_cost_usd("kimi-k2", 1_000_000, 1_000_000) == pytest.approx(3.10)
    assert ut.estimate_llm_cost_usd("glm-4-plus", 1_000_000, 1_000_000) == pytest.approx(1.75)
    assert ut.estimate_llm_cost_usd("unknown-model-xyz", 1_000_000, 1_000_000) == pytest.approx(2.00)


def test_usage_context_nesting_and_env_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert ut.get_usage_context() == ("global", "general")
    with ut.usage_context(project_id="novel_alpha", stage="writer"):
        assert ut.get_usage_context() == ("novel_alpha", "writer")
        with ut.usage_context(stage="line_editor"):
            assert ut.get_usage_context() == ("novel_alpha", "line_editor")
        assert ut.get_usage_context() == ("novel_alpha", "writer")
    assert ut.get_usage_context() == ("global", "general")

    # Verify AI_NOVEL_USAGE_DB env fallback when override cleared
    env_db = tmp_path / "env_usage.db"
    ut.set_usage_db_path(None)
    monkeypatch.setenv("AI_NOVEL_USAGE_DB", str(env_db))
    assert ut.get_usage_db_path() == env_db


# ---------------------------------------------------------------------------
# 2. Recording, Aggregation, Title Resolution & Clear
# ---------------------------------------------------------------------------


def test_usage_tracker_record_aggregate_and_clear(tmp_path: Path, isolated_usage_db: Path):
    ws = tmp_path / "ws"
    novel_dir = ws / "novels" / "novel_001"
    novel_dir.mkdir(parents=True)
    (novel_dir / "novel.json").write_text(
        json.dumps({"title": "仙界破产清算人"}, ensure_ascii=False),
        encoding="utf-8",
    )

    with ut.usage_context(project_id="novel_001", stage="writer"):
        ut.record_llm_usage(
            provider="deepseek",
            model="deepseek-chat",
            prompt_tokens=2000,
            completion_tokens=1000,
            latency_ms=1200.0,
        )
        ut.record_llm_usage(
            provider="ollama",
            model="qwen2.5:7b",
            prompt_tokens=1500,
            completion_tokens=500,
            latency_ms=400.0,
        )
        ut.record_d1_usage(
            model="LiquidAI/d1-2B",
            latency_ms=80.0,
            intercepted=False,
            stage="system_one_eval",
        )
        ut.record_d1_usage(
            model="LiquidAI/d1-2B",
            latency_ms=120.0,
            intercepted=True,
            stage="line_editor_skip",
        )

    ut.record_media_usage(
        category="image",
        provider="siliconflow",
        model="flux-schnell",
        units=2.0,
        cost_usd=0.02,
        latency_ms=3500.0,
        project_id="novel_001",
        stage="storyboard",
    )
    ut.record_media_usage(
        category="tts",
        provider="edge_tts",
        model="zh-CN-YunxiNeural",
        units=1.0,
        cost_usd=0.0,
        latency_ms=300.0,
        project_id="global",
        stage="audio_drama",
    )

    summary = ut.get_analytics_summary(days=30, workspace=ws)
    totals = summary["totals"]
    assert totals["total_calls"] == 6
    assert totals["llm_calls"] == 2
    assert totals["image_calls"] == 1
    assert totals["video_calls"] == 0
    assert totals["tts_calls"] == 1
    assert totals["d1_calls"] == 2
    assert totals["d1_intercepts"] == 1
    assert totals["prompt_tokens"] == 3500
    assert totals["completion_tokens"] == 1500
    assert totals["total_tokens"] == 5000

    expected_ds_cost = (2000 * 0.27 + 1000 * 1.10) / 1_000_000.0
    expected_total_cost = expected_ds_cost + 0.02
    assert totals["total_cost_usd"] == pytest.approx(expected_total_cost, abs=1e-6)
    assert totals["total_cost_cny"] == pytest.approx(expected_total_cost * ut.USD_TO_CNY, abs=1e-4)
    assert totals["total_saved_usd"] == pytest.approx(ut.D1_INTERCEPT_SAVED_USD, abs=1e-6)
    assert totals["total_saved_cny"] == pytest.approx(ut.D1_INTERCEPT_SAVED_USD * ut.USD_TO_CNY, abs=1e-4)
    assert totals["net_savings_ratio"] == pytest.approx(
        ut.D1_INTERCEPT_SAVED_USD / (expected_total_cost + ut.D1_INTERCEPT_SAVED_USD),
        abs=1e-4,
    )
    assert totals["avg_llm_latency_ms"] == pytest.approx(800.0, abs=0.1)
    assert totals["avg_d1_latency_ms"] == pytest.approx(100.0, abs=0.1)

    # by_project title resolution
    by_proj = {p["project_id"]: p for p in summary["by_project"]}
    assert by_proj["novel_001"]["project_title"] == "仙界破产清算人"
    assert by_proj["novel_001"]["calls"] == 5
    assert by_proj["novel_001"]["d1_intercepts"] == 1
    assert "global" in by_proj

    # by_category Chinese labels
    by_cat = {c["category"]: c for c in summary["by_category"]}
    assert by_cat["llm"]["label"] == "大语言模型"
    assert by_cat["d1_gate"]["label"] == "本地 d1-2B 决策"
    assert by_cat["image"]["label"] == "AI 生图"
    assert by_cat["tts"]["label"] == "语音合成"

    # by_model
    models = {(m["provider"], m["model"]) for m in summary["by_model"]}
    assert ("deepseek", "deepseek-chat") in models
    assert ("ollama", "qwen2.5:7b") in models
    assert ("local_d1", "LiquidAI/d1-2B") in models

    # daily_trend chronological & recent_events reverse chronological
    assert len(summary["daily_trend"]) == 1
    assert summary["daily_trend"][0]["calls"] == 6
    assert len(summary["recent_events"]) == 6
    assert summary["recent_events"][0]["category"] == "tts"
    assert summary["recent_events"][-1]["model"] == "deepseek-chat"

    # Project filter
    filtered = ut.get_analytics_summary(days=30, project_id="novel_001", workspace=ws)
    assert filtered["totals"]["total_calls"] == 5
    assert filtered["totals"]["tts_calls"] == 0

    # Clear
    deleted = ut.clear_usage_events()
    assert deleted == 6
    assert ut.get_analytics_summary(days=30)["totals"]["total_calls"] == 0


def test_daily_trend_chronological_and_recent_events_capped_at_30(isolated_usage_db: Path):
    for i in range(35):
        ut.record_d1_usage(model="LiquidAI/d1-2B", latency_ms=50.0, intercepted=(i % 2 == 0))

    # Manually backdate first row to an earlier day to verify chronological sorting
    conn = sqlite3.connect(str(isolated_usage_db))
    conn.execute("UPDATE usage_events SET created_at = '2026-12-10T08:00:00+00:00' WHERE id = 1")
    conn.commit()
    conn.close()

    summary = ut.get_analytics_summary(days=365)
    assert summary["totals"]["total_calls"] == 35
    assert len(summary["recent_events"]) == 30
    assert summary["recent_events"][0]["id"] > summary["recent_events"][-1]["id"]
    dates = [d["date"] for d in summary["daily_trend"]]
    assert dates == sorted(dates)
    assert len(dates) >= 2


def test_recorders_never_raise_on_db_error(monkeypatch: pytest.MonkeyPatch):
    def _boom():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(ut, "_connect", _boom)
    # None of these should raise
    ut.record_llm_usage(provider="deepseek", model="deepseek-chat", prompt_tokens=100, completion_tokens=50)
    ut.record_media_usage(category="image", provider="siliconflow", cost_usd=0.01)
    ut.record_d1_usage(model="LiquidAI/d1-2B", latency_ms=42.0, intercepted=True)


# ---------------------------------------------------------------------------
# 3. Non-Breaking Hooks in LLM Backends & DecisionGate
# ---------------------------------------------------------------------------


def test_llm_backends_record_usage_non_breaking(monkeypatch: pytest.MonkeyPatch):
    # OpenAIBackend (DeepSeek)
    oa = OpenAIBackend({
        "model": "deepseek-chat",
        "api_key": "sk-test",
        "api_key_env": "DEEPSEEK_API_KEY",
    })
    mock_oa_client = MagicMock()
    mock_oa_client.chat.completions.create.return_value = SimpleNamespace(
        model="deepseek-chat",
        choices=[SimpleNamespace(message=SimpleNamespace(content="你好世界"), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150),
    )
    oa._client = mock_oa_client

    with ut.usage_context(project_id="proj_llm", stage="writer"):
        resp = oa.chat([{"role": "user", "content": "hi"}])
    assert resp.content == "你好世界"

    # Stub google.genai.types when google-genai is not installed in test venv
    fake_types = SimpleNamespace(
        Content=lambda **kw: kw,
        Part=lambda **kw: kw,
        GenerateContentConfig=lambda **kw: kw,
    )
    fake_genai = ModuleType("google.genai")
    fake_genai.types = fake_types  # type: ignore[attr-defined]
    fake_google = ModuleType("google")
    fake_google.genai = fake_genai  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)

    # GeminiBackend
    gm = GeminiBackend({"model": "gemini-2.5-flash", "api_key": "gem-test"})
    mock_gm_client = MagicMock()
    mock_gm_client.models.generate_content.return_value = SimpleNamespace(
        text="Gemini回复",
        usage_metadata=SimpleNamespace(
            prompt_token_count=200,
            candidates_token_count=80,
            total_token_count=280,
        ),
        candidates=[SimpleNamespace(finish_reason="STOP")],
    )
    gm._client = mock_gm_client
    with ut.usage_context(project_id="proj_llm", stage="reviewer"):
        g_resp = gm.chat([{"role": "user", "content": "check"}])
    assert g_resp.content == "Gemini回复"

    # OllamaBackend
    ol = OllamaBackend({"model": "qwen2.5:7b"})
    mock_ol_client = MagicMock()
    mock_ol_client.chat.return_value = {
        "message": {"content": "本地回复"},
        "prompt_eval_count": 300,
        "eval_count": 100,
        "done_reason": "stop",
    }
    ol._client = mock_ol_client
    with ut.usage_context(project_id="proj_llm", stage="local_draft"):
        o_resp = ol.chat([{"role": "user", "content": "draft"}])
    assert o_resp.content == "本地回复"

    summary = ut.get_analytics_summary(days=7, project_id="proj_llm")
    assert summary["totals"]["llm_calls"] == 3
    assert summary["totals"]["total_tokens"] == 150 + 280 + 400
    by_model = {(m["provider"], m["model"]): m for m in summary["by_model"]}
    assert by_model[("deepseek", "deepseek-chat")]["cost_usd"] > 0
    assert by_model[("gemini", "gemini-2.5-flash")]["cost_usd"] > 0
    assert by_model[("ollama", "qwen2.5:7b")]["cost_usd"] == 0.0


def test_decision_gate_records_intercept_savings():
    class _FakeBackend:
        model_name = "LiquidAI/d1-2B"

        def __init__(self, prob: float):
            self.prob = prob

        def evaluate(self, state, questions, *, media=None):
            return {k: {"noul": self.prob} for k in questions}, 25.0

    # 1. LineEditor skipped -> records intercepted=True with stage="line_editor_skip"
    gate_pass = NovelDecisionGate(_FakeBackend(0.92), pass_threshold=0.75, fail_threshold=0.40)
    with ut.usage_context(project_id="novel_gate"):
        res = gate_pass.should_run_line_editor(
            "青石长街雨气微寒，灯火顺着檐角滴落。沈砚提着旧账册走过牌坊，脚下青砖映出半盏微光。\n\n"
            "他推开后院木门时，炉火尚余一点暗红，屋里弥漫着松烟与湿墨混杂的味道。"
        )
    assert res.should_edit is False

    # 2. Beat repetition blocked -> records intercepted=True with stage="beat_repetition_block"
    gate_block = NovelDecisionGate(_FakeBackend(0.18), pass_threshold=0.75, fail_threshold=0.40)
    with ut.usage_context(project_id="novel_gate"):
        beat_dec = gate_block.check_beat_repetition(
            "主角在拍卖会压轴竞拍古剑并当场打脸反派",
            [{"chapter_number": 5, "summary": "主角在拍卖会竞拍丹药并打脸反派"}],
        )
    assert beat_dec.verdict is False

    summary = ut.get_analytics_summary(days=7, project_id="novel_gate")
    assert summary["totals"]["d1_calls"] == 2
    assert summary["totals"]["d1_intercepts"] == 2
    assert summary["totals"]["total_saved_usd"] == pytest.approx(ut.D1_INTERCEPT_SAVED_USD * 2, abs=1e-6)
    stages = {e["stage"] for e in summary["recent_events"]}
    assert stages == {"line_editor_skip", "beat_repetition_block"}


# ---------------------------------------------------------------------------
# 4. FastAPI Router Mount & Endpoint Tests
# ---------------------------------------------------------------------------


def test_analytics_and_onboarding_routes_mounted_on_app():
    openapi_paths = app.openapi().get("paths", {})
    assert "/api/analytics/summary" in openapi_paths
    assert "get" in openapi_paths["/api/analytics/summary"]
    assert "/api/analytics/events" in openapi_paths
    assert "delete" in openapi_paths["/api/analytics/events"]
    assert "/api/onboarding/status" in openapi_paths
    assert "get" in openapi_paths["/api/onboarding/status"]


def test_analytics_api_summary_and_delete(temp_workspace: Path):
    novel_dir = temp_workspace / "novels" / "novel_api"
    novel_dir.mkdir(parents=True)
    (novel_dir / "novel.json").write_text(
        json.dumps({"title": "霓虹深渊审计局"}, ensure_ascii=False),
        encoding="utf-8",
    )

    with ut.usage_context(project_id="novel_api", stage="writer"):
        ut.record_llm_usage(
            provider="deepseek",
            model="deepseek-chat",
            prompt_tokens=1000,
            completion_tokens=500,
            latency_ms=950.0,
        )
        ut.record_d1_usage(model="LiquidAI/d1-2B", latency_ms=65.0, intercepted=True)

    client = TestClient(app)
    r = client.get("/api/analytics/summary?days=7")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["totals"]["total_calls"] == 2
    assert body["totals"]["d1_intercepts"] == 1
    assert body["by_project"][0]["project_title"] == "霓虹深渊审计局"

    r_del = client.delete("/api/analytics/events")
    assert r_del.status_code == 200
    assert r_del.json() == {"status": "ok", "deleted": 2}

    r_after = client.get("/api/analytics/summary?days=7")
    assert r_after.status_code == 200
    assert r_after.json()["totals"]["total_calls"] == 0


def test_onboarding_status_steps_and_x_api_keys(temp_workspace: Path, monkeypatch: pytest.MonkeyPatch):
    # Clear LLM env keys so test is deterministic
    for env_name in (
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "MINIMAX_API_KEY",
        "MOONSHOT_API_KEY",
        "KIMI_CODING_API_KEY",
        "ZHIPU_API_KEY",
        "DASHSCOPE_API_KEY",
        "SILICONFLOW_API_KEY",
        "TOGETHER_API_KEY",
    ):
        monkeypatch.delenv(env_name, raising=False)

    fake_probe_not_ready = {
        "hardware": {"platform": "Darwin", "ram_gb": 16.0, "mps_available": True, "cuda_available": False},
        "local_models": [],
        "ollama": {"running": False, "models": []},
        "recommendation": {"backend": "local_d1", "model": "LiquidAI/d1-2B"},
    }

    client = TestClient(app)

    # Case 1: Fresh install — nothing configured yet
    with (
        patch("src.api.analytics_routes._load_merged_config_safe", return_value={}),
        patch("src.api.analytics_routes._probe_d1_safe", return_value=fake_probe_not_ready),
    ):
        r1 = client.get("/api/onboarding/status")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["status"] == "ok"
        assert d1["step1_llm_ready"] is False
        assert d1["configured_providers"] == []
        assert d1["step2_d1_ready"] is False
        assert d1["d1_enabled"] is False
        assert d1["d1_probe"]["device_label"] == "Apple Silicon (MPS)"
        assert d1["d1_probe"]["ram_gb"] == 16.0
        assert d1["step3_has_projects"] is False
        assert d1["projects"] == {"novel_count": 0, "video_count": 0, "ppt_count": 0, "total_projects": 0}
        assert d1["all_ready"] is False
        assert d1["recommended_step"] == 1
        assert len(d1["starter_templates"]) == 3
        assert {t["id"] for t in d1["starter_templates"]} == {
            "xianxia_liquidation",
            "cyber_noir",
            "urban_finance",
        }

        # Case 2: X-Api-Keys header supplies DeepSeek key -> Step 1 ready, recommends Step 2
        r2 = client.get(
            "/api/onboarding/status",
            headers={"X-Api-Keys": json.dumps({"DEEPSEEK_API_KEY": "sk-from-header"})},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["step1_llm_ready"] is True
        assert "deepseek" in d2["configured_providers"]
        assert d2["step2_d1_ready"] is False
        assert d2["recommended_step"] == 2

    # Case 3: Local d1 ready + workspace has projects -> all_ready True, recommended_step 3
    (temp_workspace / "novels" / "n1").mkdir(parents=True)
    (temp_workspace / "novels" / "n1" / "novel.json").write_text("{}", encoding="utf-8")
    (temp_workspace / "videos" / "v1").mkdir(parents=True)
    (temp_workspace / "ppt" / "p1").mkdir(parents=True)

    fake_probe_ready = {
        "hardware": {"platform": "Darwin", "ram_gb": 24.0, "mps_available": True, "cuda_available": False},
        "local_models": [{"name": "d1-2B", "complete": True}],
        "ollama": {"running": True, "models": ["qwen2.5:7b"]},
        "recommendation": {"backend": "local_d1", "model": "LiquidAI/d1-2B"},
    }
    fake_cfg = {"novel": {"decision_gate": {"enabled": True, "backend": "local_d1", "model": "LiquidAI/d1-2B"}}}

    with (
        patch("src.api.analytics_routes._load_merged_config_safe", return_value=fake_cfg),
        patch("src.api.analytics_routes._probe_d1_safe", return_value=fake_probe_ready),
    ):
        r3 = client.get("/api/onboarding/status")
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["step1_llm_ready"] is True
        assert "ollama" in d3["configured_providers"]
        assert d3["step2_d1_ready"] is True
        assert d3["d1_enabled"] is True
        assert d3["d1_probe"]["local_model_ready"] is True
        assert d3["step3_has_projects"] is True
        assert d3["projects"] == {"novel_count": 1, "video_count": 1, "ppt_count": 1, "total_projects": 3}
        assert d3["all_ready"] is True
        assert d3["recommended_step"] == 3
