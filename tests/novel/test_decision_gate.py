"""Unit tests for System One NovelDecisionGate (Jev-style single-pass gating)
and its integration with LineEditor, Reviewer, and MilestoneTracker.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence
from unittest.mock import MagicMock

import pytest

from src.novel.agents.line_editor import line_editor_node
from src.novel.agents.reviewer import reviewer_node
from src.novel.agents.runtime import ChapterRuntime
from src.novel.config import DecisionGateConfig, NovelConfig
from src.novel.services.decision_gate import (
    NovelDecisionGate,
    create_decision_gate,
)
from src.novel.services.milestone_tracker import MilestoneTracker


# ---------------------------------------------------------------------------
# Fake deterministic DecisionBackend for fast offline unit tests
# ---------------------------------------------------------------------------


class _FakeSession:
    def __init__(self, context: str, scorer) -> None:
        self.context = context
        self.scorer = scorer
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def score_options(
        self, suffix_prompt: str, option_tokens: Sequence[str]
    ) -> tuple[list[float], float]:
        self.calls.append((suffix_prompt, tuple(option_tokens)))
        probs = self.scorer(self.context, suffix_prompt, option_tokens)
        return probs, 5.0


class _FakeDecisionBackend:
    model_name = "fake-jev-0.6b"

    def __init__(self, scorer) -> None:
        self._scorer = scorer
        self.sessions: list[_FakeSession] = []

    def open_session(self, context: str, system_prompt: str = "") -> _FakeSession:
        sess = _FakeSession(context, self._scorer)
        self.sessions.append(sess)
        return sess


# ---------------------------------------------------------------------------
# 1. Jev Primitives: Noul (debiased) / Choice / Score
# ---------------------------------------------------------------------------


def test_noul_symmetric_debiasing_cancels_position_bias():
    """Additive logit bias toward slot 'A' cancels out exactly in log-odds space."""
    import math

    # True semantic log-odds Δ = +1.2 (p_true = σ(1.2) ≈ 0.7685),
    # strong slot-A bias b_A = +3.0:
    #   Pass 1 (A=是): logit = +4.2 -> p1 ≈ 0.9852
    #   Pass 2 (B=是): logit = -1.8 -> p2 ≈ 0.1419
    # Linear avg would wrongly squash to 0.563; log-odds avg recovers exact 0.7685!
    p1 = 1.0 / (1.0 + math.exp(-4.2))
    p2 = 1.0 / (1.0 + math.exp(1.8))

    def biased_scorer(_ctx, suffix, _opts):
        if "A. 是" in suffix:
            return [p1, 1.0 - p1]
        return [1.0 - p2, p2]

    gate = NovelDecisionGate(
        _FakeDecisionBackend(biased_scorer),
        pass_threshold=0.70,
        fail_threshold=0.35,
        debiased=True,
    )
    dec = gate.noul("正文", "是否达标？")
    expected_true_p = 1.0 / (1.0 + math.exp(-1.2))
    assert dec.prob_yes == pytest.approx(expected_true_p, abs=1e-3)
    assert dec.zone == "confident_pass"
    assert dec.verdict is True


def test_choice_and_score_primitives():
    def scorer(_ctx, suffix, opts):
        if len(opts) == 3:
            return [0.10, 0.75, 0.15]
        # scale=5 -> expected = 1*0.05 + 2*0.05 + 3*0.2 + 4*0.5 + 5*0.2 = 3.75
        return [0.05, 0.05, 0.20, 0.50, 0.20]

    gate = NovelDecisionGate(_FakeDecisionBackend(scorer))
    ch = gate.choice("正文", "属于哪种路由？", ["replan", "line_edit", "commit"])
    assert ch.best_index == 1
    assert ch.best_option == "line_edit"
    assert ch.confidence == pytest.approx(0.75)

    sc = gate.score("正文", "文学质感", scale=5)
    assert sc.expected_score == pytest.approx(3.75, abs=1e-3)


# ---------------------------------------------------------------------------
# 2. LineEditor Gate Integration
# ---------------------------------------------------------------------------


def test_line_editor_node_skips_llm_when_gate_confident_pass():
    """High-confidence good draft skips System Two LineEditor LLM completely."""

    def all_pass_scorer(_ctx, suffix, _opts):
        return [0.92, 0.08] if "A. 是" in suffix else [0.08, 0.92]

    gate = NovelDecisionGate(_FakeDecisionBackend(all_pass_scorer), pass_threshold=0.68)
    mock_llm = MagicMock()
    runtime = ChapterRuntime(enable_line_edit=True, decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 6,
        "current_chapter_text": "青铜灯影晃动，沈砚按住账册，目光冷沉。" * 20,
        "style_name": "古风权谋",
        "budget_mode": False,
        "line_edit_feedback": [],
    }
    out = line_editor_node(state, config={"configurable": {"runtime": runtime}})
    assert runtime.get_llm.call_count == 0
    assert mock_llm.chat.call_count == 0
    assert any(d.get("step") == "decision_gate_line_edit" for d in out.get("decisions", []))


def test_line_editor_node_never_skips_targeted_rework():
    """Even if System One would pass, targeted Reviewer feedback MUST invoke LineEditor LLM."""

    def all_pass_scorer(_ctx, suffix, _opts):
        return [0.95, 0.05] if "A. 是" in suffix else [0.05, 0.95]

    gate = NovelDecisionGate(_FakeDecisionBackend(all_pass_scorer), pass_threshold=0.68)
    edited_text = "灯影微寒，沈砚抬眸望向长案，神色未动。" * 20
    mock_llm = MagicMock()
    mock_llm.chat.return_value = MagicMock(content=edited_text)

    runtime = ChapterRuntime(enable_line_edit=True, decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 6,
        "current_chapter_text": "沈砚坐在椅子上，觉得这事儿挺难办的。" * 20,
        "style_name": "古风权谋",
        "budget_mode": False,
        "line_edit_feedback": ["[prose_register] 对话偏口语化"],
    }
    out = line_editor_node(state, config={"configurable": {"runtime": runtime}})
    assert mock_llm.chat.call_count == 1
    assert out["current_chapter_text"] == edited_text


# ---------------------------------------------------------------------------
# 3. Reviewer Two-Tier Prescreen Integration
# ---------------------------------------------------------------------------


def test_reviewer_node_fast_approves_and_preserves_deterministic_checks():
    """When allow_fast_skip_review=True and all 11 checklist items are confident_pass,
    System Two LLM is skipped while StyleProfile overuse checks still execute."""

    def all_pass_scorer(_ctx, suffix, _opts):
        return [0.95, 0.05] if "A. 是" in suffix else [0.05, 0.95]

    backend = _FakeDecisionBackend(all_pass_scorer)
    gate = NovelDecisionGate(backend, pass_threshold=0.85, allow_fast_skip_review=True)

    mock_llm = MagicMock()
    runtime = ChapterRuntime(decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 6,
        "current_chapter_text": "青萍山雾气未散，沈砚摊开总账，指尖落在朱砂骑缝印上。" * 15,
        "current_chapter_outline": {"title": "功德券无功德", "goal": "揭穿储备为零"},
        "chapters": [],
        "outline": {"chapters": []},
        "characters": [{"name": "沈砚"}],
        "config": {},
    }
    out = reviewer_node(state, config={"configurable": {"runtime": runtime}})
    # Micro-slice prescreen opens compact per-group sessions (prose / char / struct) rather than 1 giant full-text dump
    assert 1 <= len(backend.sessions) <= 5
    # System Two LLM never invoked!
    assert mock_llm.chat.call_count == 0
    quality = out["current_chapter_quality"]
    assert quality["decision_gate_prescreen"]["can_fast_approve"] is True
    assert "System One" in quality["overall_assessment"]


def test_reviewer_node_quality_first_default_keeps_system_two_review():
    """Quality-first default (allow_fast_skip_review=False) NEVER skips System Two final review."""

    def all_pass_scorer(_ctx, suffix, _opts):
        return [0.95, 0.05] if "A. 是" in suffix else [0.05, 0.95]

    backend = _FakeDecisionBackend(all_pass_scorer)
    gate = NovelDecisionGate(backend, pass_threshold=0.85)  # allow_fast_skip_review=False by default

    mock_llm = MagicMock()
    mock_llm.chat.return_value = MagicMock(
        content='{"checklist": [], "strengths": ["好"], "specific_revisions": [], "overall_assessment": "通过"}'
    )
    runtime = ChapterRuntime(decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 6,
        "current_chapter_text": "青萍山雾气未散，沈砚摊开总账，指尖落在朱砂骑缝印上。" * 15,
        "current_chapter_outline": {"title": "功德券无功德", "goal": "揭穿储备为零"},
        "chapters": [],
        "outline": {"chapters": []},
        "characters": [{"name": "沈砚"}],
        "config": {},
    }
    out = reviewer_node(state, config={"configurable": {"runtime": runtime}})
    assert 1 <= len(backend.sessions) <= 5
    assert mock_llm.chat.call_count == 1
    assert out["current_chapter_quality"]["decision_gate_prescreen"]["can_fast_approve"] is False


def test_reviewer_node_escalates_uncertain_item_to_system_two():
    """If any checklist item falls in the uncertain gray zone, System Two LLM runs."""

    def one_uncertain_scorer(_ctx, suffix, _opts):
        if "书面文学质感" in suffix:
            return [0.52, 0.48]
        return [0.90, 0.10] if "A. 是" in suffix else [0.10, 0.90]

    gate = NovelDecisionGate(_FakeDecisionBackend(one_uncertain_scorer), pass_threshold=0.68)
    mock_llm = MagicMock()
    mock_llm.chat.return_value = MagicMock(
        content=(
            '{"checklist": [{"id": 10, "dimension": "prose_register", "pass": false, '
            '"severity": "medium", "evidence": "局部口语化"}], '
            '"strengths": ["节奏稳"], "specific_revisions": [], "overall_assessment": "局部润色即可"}'
        )
    )
    runtime = ChapterRuntime(decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 6,
        "current_chapter_text": "沈砚合上账册，冷冷扫了一眼众人。" * 15,
        "current_chapter_outline": {"title": "测试章", "goal": "推进"},
        "chapters": [],
        "outline": {"chapters": []},
        "characters": [{"name": "沈砚"}],
        "config": {},
    }
    out = reviewer_node(state, config={"configurable": {"runtime": runtime}})
    assert mock_llm.chat.call_count == 1
    quality = out["current_chapter_quality"]
    assert quality["decision_gate_prescreen"]["can_fast_approve"] is False
    assert "prose_register" in quality["decision_gate_prescreen"]["uncertain_dimensions"]
    assert any(i["type"] == "prose_register" for i in quality["issues"])


# ---------------------------------------------------------------------------
# 4. MilestoneTracker Semantic Gate Integration
# ---------------------------------------------------------------------------


def test_milestone_tracker_uses_decision_gate_and_blocks_negation_trap():
    novel_data = {
        "outline": {
            "volumes": [
                {
                    "volume_number": 1,
                    "start_chapter": 1,
                    "end_chapter": 12,
                    "narrative_milestones": [
                        {
                            "milestone_id": "m1",
                            "description": "三垣票号被彻底解散",
                            "target_chapter_range": [1, 12],
                            "verification_type": "auto_keyword",
                            "verification_criteria": ["三垣票号", "解散"],
                            "status": "pending",
                        },
                        {
                            "milestone_id": "m2",
                            "description": "沈砚揭穿功德池储备为零",
                            "target_chapter_range": [1, 12],
                            "verification_type": "auto_keyword",
                            "verification_criteria": ["永远匹配不到的词"],
                            "status": "pending",
                        },
                    ],
                }
            ]
        }
    }

    def milestone_scorer(_ctx, suffix, _opts):
        if "彻底解散" in suffix:
            # Confident fail (negation trap blocked!)
            return [0.05, 0.95] if "A. 是" in suffix else [0.95, 0.05]
        # Confident pass (paraphrased completion recognized!)
        return [0.90, 0.10] if "A. 是" in suffix else [0.10, 0.90]

    gate = NovelDecisionGate(_FakeDecisionBackend(milestone_scorer))
    mt = MilestoneTracker(novel_data)
    done = mt.check_milestone_completion(
        chapter_num=6,
        chapter_text="沈砚未能解散三垣票号，但当众翻开储备表，功德一栏赫然是零。",
        decision_gate=gate,
    )
    assert done == ["m2"]


# ---------------------------------------------------------------------------
# 5. Config & Safe Default
# ---------------------------------------------------------------------------


def test_line_editor_gate_catches_ai_hard_ban_cliches_deterministically():
    """Hard-ban AI cliches force LineEditor without even invoking the neural backend."""
    backend = _FakeDecisionBackend(lambda _c, _s, _o: [0.99, 0.01])
    gate = NovelDecisionGate(backend, pass_threshold=0.78)
    res = gate.should_run_line_editor("沈砚嘴角勾起一抹冷笑，内心翻涌着莫名的力量。")
    assert res.should_edit is True
    assert "trope_overuse" in res.weak_axes
    assert len(backend.sessions) == 0


def test_line_editor_node_forwards_weak_axis_hints_without_consuming_rework_budget():
    """When System One detects telegraphic weakness on initial pass, LineEditor runs with
    targeted immersion hint while keeping line_edit_count=0 (preserving Reviewer rework budget)."""

    def weak_immersion_scorer(_ctx, suffix, _opts):
        if "感官画面" in suffix:
            return [0.20, 0.80] if "A. 是" in suffix else [0.80, 0.20]
        return [0.95, 0.05] if "A. 是" in suffix else [0.05, 0.95]

    gate = NovelDecisionGate(_FakeDecisionBackend(weak_immersion_scorer), pass_threshold=0.78)
    edited_text = "夜雾低垂，青铜灯芯噼啪轻响，沈砚按住微潮的账册边缘，抬眸望向堂中众人。" * 10
    mock_llm = MagicMock()
    mock_llm.chat.return_value = MagicMock(content=edited_text)
    runtime = ChapterRuntime(enable_line_edit=True, decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 6,
        "current_chapter_text": "灯灭了。沈砚进门。众人沉默。" * 25,
        "style_name": "古风权谋",
        "budget_mode": False,
        "line_edit_feedback": [],
    }
    out = line_editor_node(state, config={"configurable": {"runtime": runtime}})
    assert mock_llm.chat.call_count == 1
    sent_prompt = mock_llm.chat.call_args.kwargs["messages"][1]["content"]
    assert "narrative_immersion" in sent_prompt
    assert out["line_edit_count"] == 0


def test_reviewer_node_injects_character_cards_and_focus_notes_on_escalation():
    """System One prescreen receives character cards + goal, and escalated System Two receives focus_notes."""

    def char_uncertain_scorer(_ctx, suffix, _opts):
        if "言行、修为表现与口吻" in suffix or "人物身份与性格动机" in suffix:
            return [0.55, 0.45]
        return [0.95, 0.05] if "A. 是" in suffix else [0.05, 0.95]

    backend = _FakeDecisionBackend(char_uncertain_scorer)
    gate = NovelDecisionGate(backend, pass_threshold=0.78)
    mock_llm = MagicMock()
    mock_llm.chat.return_value = MagicMock(
        content='{"checklist": [], "strengths": ["ok"], "specific_revisions": [], "overall_assessment": "ok"}'
    )
    runtime = ChapterRuntime(decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 7,
        "current_chapter_text": "姜无咎冷眼立在殿外，沈砚翻开总账，神色未动。" * 15,
        "current_chapter_outline": {"title": "三百宗债", "goal": "联合散修反击三垣"},
        "chapters": [],
        "outline": {"chapters": []},
        "characters": [
            {
                "name": "姜无咎",
                "role": "反派",
                "occupation": "三垣实控人·元婴中期",
                "personality": {"speech_style": "阴冷克制", "motivation": "维护功德池兑付体系"},
            }
        ],
        "config": {},
    }
    reviewer_node(state, config={"configurable": {"runtime": runtime}})
    all_ctx = "\n".join(s.context for s in backend.sessions)
    assert "姜无咎" in all_ctx
    assert "联合散修反击三垣" in all_ctx
    call_args = mock_llm.chat.call_args
    msgs = call_args.kwargs.get("messages") if "messages" in call_args.kwargs else call_args.args[0]
    sys2_prompt = msgs[1]["content"]
    assert "System One 预审重点核查区" in sys2_prompt
    assert "[characterization]" in sys2_prompt


def test_xianxia_immortal_age_and_volume_settlement_disk_count():
    """Regression tests for 2 real-world bugs caught in the 7-chapter marathon:
    1. CharacterProfile accepts age > 200 (xianxia immortals like 380-year-old elders).
    2. VolumeDirector.settle_volume counts written chapters via outline.actual_summary / file_manager.
    """
    from src.novel.agents.volume_director import VolumeDirector
    from src.novel.models.character import Appearance, CharacterProfile, Personality

    elder = CharacterProfile(
        name="姜无咎",
        gender="男",
        age=380,
        occupation="太虚外门元婴长老",
        role="反派",
        appearance=Appearance(
            height="182cm", build="清瘦", hair="霜白", eyes="寒目", clothing_style="玄青道袍"
        ),
        personality=Personality(
            traits=["城府深", "冷酷", "精于算计"],
            core_belief="大局高于个体",
            motivation="维持三垣信用体系",
            flaw="轻视底层修士",
            speech_style="淡漠威严",
        ),
    )
    assert elder.age == 380

    vd = VolumeDirector(MagicMock())
    novel_dict = {
        "novel_id": "novel_test",
        "outline": {
            "volumes": [{"volume_number": 1, "chapters": [1, 2, 3]}],
            "chapters": [
                {"chapter_number": 1, "actual_summary": "第1章完成"},
                {"chapter_number": 2, "actual_summary": "第2章完成"},
                {"chapter_number": 3, "actual_summary": ""},
            ],
        },
        "chapters": [],
    }
    report = vd.settle_volume(novel_dict, volume_number=1)
    assert report.chapter_count == 2


def test_micro_slice_extractors_and_new_jev_gates():
    """Verify Retrieve-then-Judge evidence extraction, paragraph flagging, beat repetition, and triage Choice."""
    from src.novel.services.decision_gate import (
        extract_character_focus_slice,
        extract_evidence_snippet,
    )

    long_chapter = "\n".join(
        [f"第{i}段无关铺垫场景，山风拂过青萍山石阶，远处钟声微鸣。" for i in range(1, 35)]
        + ["至于所谓功德储备，一栏赫然为零，三垣功德池里装的竟是底层修士的寿元。"]
        + [f"第{i}段收尾场景，众人散去，灯影渐暗。" for i in range(36, 55)]
    )
    snippet = extract_evidence_snippet(long_chapter, "沈砚揭露三垣功德池储备为零", top_k=2, max_chars=400)
    assert len(snippet) <= 500
    assert "功德储备" in snippet

    char_slice, names = extract_character_focus_slice(
        "第一段雨声。\n谢无咎身为筑基司账，此刻竟放出元婴威压！\n最后一段。",
        ["谢无咎（配角 / 筑基初期离职司账）"],
    )
    assert names == ["谢无咎"]
    assert "筑基初期" in char_slice and "元婴威压" in char_slice

    # Pre-write beat repetition + structured triage Choice
    gate = NovelDecisionGate(_FakeDecisionBackend(lambda _c, _s, opts: [0.1, 0.8, 0.1] if len(opts) == 3 else [0.2, 0.8]))
    rep = gate.check_beat_repetition("继续对质三垣假账", [{"chapter_number": 5, "summary": "对质三垣假账"}])
    assert rep.verdict is False or rep.zone != "confident_pass"
    route = gate.route_review_triage([{"type": "prose_register", "severity": "high", "reason": "口语化"}])
    assert route.best_option.startswith("line_edit")


def test_graph_review_triage_uses_jev_choice_for_multi_medium_issues():
    """When deterministic rules find no high trigger, >=2 medium issues can be
    escalated cleanly via Jev Choice (line_edit / replan) with telemetry."""
    from src.novel.agents.graph import review_triage_node

    def pick_line_edit(_ctx, _suffix, opts):
        # options = [replan, line_edit, commit] -> strongly favor line_edit
        return [0.05, 0.90, 0.05] if len(opts) == 3 else [0.9, 0.1]

    gate = NovelDecisionGate(_FakeDecisionBackend(pick_line_edit))
    runtime = ChapterRuntime(enable_line_edit=True, max_line_edit=1, decision_gate=gate)

    state = {
        "current_chapter": 8,
        "current_chapter_text": "正文内容。" * 40,
        "current_chapter_quality": {
            "issues": [
                {"type": "prose_register", "severity": "medium", "reason": "多处口语化"},
                {"type": "dialogue", "severity": "medium", "reason": "对话略水"},
            ]
        },
        "replan_counts": {},
        "line_edit_count": 0,
        "budget_mode": False,
    }
    out = review_triage_node(state, config={"configurable": {"runtime": runtime}})
    assert out["review_route"] == "line_edit"
    assert len(out["line_edit_feedback"]) == 2
    jev_t = out["decisions"][0]["data"]["jev_triage"]
    assert jev_t["recommended_route"] == "line_edit"
    assert jev_t["confidence"] == pytest.approx(0.90)


def test_settings_api_decision_gate_probe_test_and_local_yaml_isolation(tmp_path, monkeypatch):
    """Settings API exposes /decision-gate/probe & /decision-gate/test, and PUT /api/settings
    stores novel.decision_gate strictly in config.local.yaml without dirtying config.yaml."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api import settings_routes

    cfg_yaml = tmp_path / "config.yaml"
    cfg_yaml.write_text("llm:\n  provider: auto\n", encoding="utf-8")
    monkeypatch.setattr(settings_routes, "_CONFIG_PATH", cfg_yaml)

    # Stub out self-test so no real weights load during unit test
    monkeypatch.setattr(
        "src.novel.services.decision_gate.run_decision_gate_self_test",
        lambda dg_cfg: {
            "status": "ok",
            "backend": dg_cfg.get("backend"),
            "model": dg_cfg.get("model"),
            "passed": 3,
            "total": 3,
            "avg_latency_ms": 240.0,
            "checks": [],
        },
    )

    app = FastAPI()
    app.include_router(settings_routes.router)
    client = TestClient(app)

    # 1. PUT decision_gate -> writes ONLY config.local.yaml, leaves config.yaml clean
    put_res = client.put(
        "/api/settings",
        json={"novel": {"decision_gate": {"enabled": True, "model": "Qwen/Qwen3-4B"}}},
    )
    assert put_res.status_code == 200
    assert "decision_gate" not in cfg_yaml.read_text(encoding="utf-8")
    local_yaml = tmp_path / "config.local.yaml"
    assert local_yaml.exists()
    assert "Qwen/Qwen3-4B" in local_yaml.read_text(encoding="utf-8")

    # 2. GET probe returns hardware + recommendation + current_config
    probe_res = client.get("/api/settings/decision-gate/probe")
    assert probe_res.status_code == 200
    pdata = probe_res.json()
    assert pdata["status"] == "ok"
    assert "hardware" in pdata and "recommendation" in pdata
    assert pdata["current_config"]["enabled"] is True

    # 3. POST test returns structured self-test result
    test_res = client.post(
        "/api/settings/decision-gate/test",
        json={"backend": "local_hf", "model": "Qwen/Qwen3-4B"},
    )
    assert test_res.status_code == 200
    assert test_res.json()["passed"] == 3


def test_line_editor_gate_catches_ai_minimalist_negative_parallelism():
    """Spammed '不是A，而是/更像B' and '没有A，只有B' AI epigram formulas trigger LineEditor."""
    from src.novel.services.decision_gate import detect_ai_minimalist_tics

    ai_prose = (
        "没有霞光，没有钟鸣，只有一口浊气吐出。\n"
        "那不是威压，更像一口深不见底的井。\n"
        "厅内未见铺天盖地的剑光，只有一线极细的白。\n"
        "铁扣并未四散飞溅，而是被剑意齐齐切成两列。\n"
        "“我不拦你。”她说，“我只斩你的链。”\n"
    )
    hits = detect_ai_minimalist_tics(ai_prose, max_allowed=2)
    assert len(hits) >= 5
    assert all(h.axis == "ai_minimalism" for h in hits)

    backend = _FakeDecisionBackend(lambda _c, _s, _o: [0.99, 0.01])
    gate = NovelDecisionGate(backend, pass_threshold=0.85)
    res = gate.should_run_line_editor(ai_prose)
    assert res.should_edit is True
    assert "ai_minimalism" in res.weak_axes
    assert len(res.flagged_spans) >= 3
    assert len(backend.sessions) == 0


def test_config_default_disabled_returns_none():
    cfg = NovelConfig()
    assert isinstance(cfg.decision_gate, DecisionGateConfig)
    assert cfg.decision_gate.enabled is False
    assert create_decision_gate(cfg.model_dump()) is None
