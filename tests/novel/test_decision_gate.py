"""Tests for Native System One DecisionGate (LiquidAI/d1-2B + /v1/systemone) integration."""

from __future__ import annotations

from typing import Any, Callable, Sequence
from unittest.mock import MagicMock

import pytest

from src.novel.agents.graph import review_triage_node
from src.novel.agents.line_editor import line_editor_node
from src.novel.agents.reviewer import reviewer_node
from src.novel.agents.runtime import ChapterRuntime
from src.novel.config import DecisionGateConfig, NovelConfig
from src.novel.services.decision_gate import (
    NovelDecisionGate,
    create_decision_gate,
    detect_ai_minimalist_tics,
    extract_character_focus_slice,
    extract_evidence_snippet,
    extract_prose_probe_chunks,
    extract_seam_slice,
)
from src.novel.services.milestone_tracker import MilestoneTracker


class FakeSystemOneBackend:
    """Scriptable native System One backend returning multi-question answers in 1 pass."""

    def __init__(
        self,
        handler: Callable[[Any, dict[str, dict[str, Any]]], dict[str, dict[str, Any]]],
    ) -> None:
        self.model_name = "fake-d1-2B"
        self._handler = handler
        self.calls: list[tuple[Any, dict[str, dict[str, Any]]]] = []

    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        media: Sequence[Any] | None = None,
    ) -> tuple[dict[str, dict[str, Any]], float]:
        self.calls.append((state, questions))
        return self._handler(state, questions), 12.5


# ---------------------------------------------------------------------------
# 1. Native Multi-Question Primitives
# ---------------------------------------------------------------------------


def test_noul_choice_score_and_text_extract_primitives():
    def handler(state, questions):
        out = {}
        for k, q in questions.items():
            qtype = q["type"]
            if qtype == "noul":
                out[k] = {"noul": 0.88}
            elif qtype == "choice":
                keys = list(q["criteria"].keys())
                chosen = keys[1] if len(keys) > 1 else keys[0]
                out[k] = {
                    "choice": chosen,
                    "confidence": 0.91,
                    "probabilities": {ck: (0.91 if ck == chosen else 0.045) for ck in keys},
                }
            elif qtype == "score":
                out[k] = {
                    "score": 2.0,
                    "probabilities": {"0": 0.05, "1": 0.15, "2": 0.80},
                    "legend": {"0": "无伤", "1": "轻伤", "2": "重伤"},
                }
            elif qtype == "text":
                out[k] = {"text": "铸剑坊", "found": 0.93, "span": {"start": 0, "end": 3}}
        return out

    backend = FakeSystemOneBackend(handler)
    gate = NovelDecisionGate(backend, pass_threshold=0.75, fail_threshold=0.40)

    n = gate.noul("上下文", "测试布尔问题？")
    assert n.verdict is True
    assert n.prob_yes == pytest.approx(0.88)
    assert n.zone == "confident_pass"

    c = gate.choice("上下文", "选择路由？", {"replan": "重排", "line_edit": "精修", "commit": "入库"})
    assert c.best_option == "line_edit"
    assert c.best_index == 1
    assert c.confidence == pytest.approx(0.91)

    s = gate.score("上下文", "伤势评分", labels=["无伤", "轻伤", "重伤"])
    assert s.scale == 3
    assert s.expected_score == pytest.approx(1 * 0.05 + 2 * 0.15 + 3 * 0.80, abs=0.01)

    t = gate.extract_text("铸剑坊外雨声如瀑", "核心地点？")
    assert t.text == "铸剑坊"
    assert t.found == pytest.approx(0.93)


# ---------------------------------------------------------------------------
# 2. LineEditor Gate: 0.1ms AI Tics + Native 2-Question Probe
# ---------------------------------------------------------------------------


def test_line_editor_node_skips_llm_when_gate_confident_pass():
    backend = FakeSystemOneBackend(
        lambda _s, qs: {k: {"noul": 0.92} for k in qs}
    )
    gate = NovelDecisionGate(backend, pass_threshold=0.75, fail_threshold=0.40)
    mock_llm = MagicMock()
    runtime = ChapterRuntime(enable_line_edit=True, decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 3,
        "current_chapter_text": (
            "青石长街雨气微寒，灯火顺着檐角滴落。沈砚提着旧账册走过牌坊，脚下青砖映出半盏微光。\n\n"
            "他推开后院木门时，炉火尚余一点暗红，屋里弥漫着松烟与湿墨混杂的味道。"
        ) * 4,
        "style_name": "wuxia.classical",
        "budget_mode": False,
        "line_edit_feedback": [],
        "config": {},
    }
    out = line_editor_node(state, config={"configurable": {"runtime": runtime}})
    assert runtime.get_llm.call_count == 0
    assert mock_llm.chat.call_count == 0
    assert any(d.get("step") == "decision_gate_line_edit" for d in out.get("decisions", []))


def test_line_editor_node_triggers_deterministic_cliche_guard_without_model_call():
    backend = FakeSystemOneBackend(
        lambda _s, qs: {k: {"noul": 0.99} for k in qs}
    )
    gate = NovelDecisionGate(backend)
    res = gate.should_run_line_editor("沈砚嘴角勾起一抹冷笑，深邃的眸子里内心翻涌。")
    assert res.should_edit is True
    assert "trope_overuse" in res.weak_axes
    assert res.flagged_spans[0].start_para == 1
    assert len(backend.calls) == 0


def test_detect_ai_minimalist_tics_catches_negative_parallelism_and_staccato():
    robotic = (
        "这不是一次普通问话，而是一场公开试探。\n"
        "他并非胆怯，只是不想过早暴露底牌。\n"
        "屋里没有茶香，只有冷铁锈味。\n"
        "他不辩解，只把契书拍在案上。\n"
        "风停了。\n"
        "灯暗了。\n"
        "门锁响了。\n"
    )
    spans = detect_ai_minimalist_tics(robotic, max_allowed=2)
    axes = {s.axis for s in spans}
    assert "ai_minimalism" in axes
    assert "ai_staccato" in axes

    natural = (
        "沈砚把那份旧契书摊在案上，窗外雨点打在芭蕉叶上沙沙作响，炭盆里的火星时不时噼啪炸开一粒。\n"
        "老账房摘下老花镜揉了揉眉心，慢吞吞地说道：“这笔旧账拖了三年，如今想翻出来，只怕三垣那边不会善罢甘休。”\n"
        "沈砚没有急着反驳，只顺手替他续了半盏热茶，把夹在账页里的半枚铜印推了过去。"
    )
    assert detect_ai_minimalist_tics(natural, max_allowed=2) == []

    synonym_robotic = (
        "账房里并未点香，反倒弥漫着一股陈年潮气。\n"
        "他未曾动怒，只是静静看着那纸印信。\n"
        "堂上未见哭声，只有算盘珠子脆响。\n"
        "他不曾抬头，反倒把账册又往前推了一寸。\n"
    )
    syn_spans = detect_ai_minimalist_tics(synonym_robotic, max_allowed=2)
    assert len([s for s in syn_spans if s.axis == "ai_minimalism"]) >= 4


# ---------------------------------------------------------------------------
# 3. Single-Pass Full-Chapter Reviewer Prescreen
# ---------------------------------------------------------------------------


def test_reviewer_prescreen_runs_in_single_forward_pass():
    backend = FakeSystemOneBackend(
        lambda _s, qs: {k: {"noul": 0.90} for k in qs}
    )
    gate = NovelDecisionGate(backend, pass_threshold=0.75, allow_fast_skip_review=True)
    mock_llm = MagicMock()
    runtime = ChapterRuntime(decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 2,
        "current_chapter_text": (
            "沈砚推开祠堂侧门，炭火余温尚在，案上摆着三本盖了朱印的旧账册。\n\n"
            "他逐页核对签名与日期，发现第三页末尾被人用淡墨改动过银两数目，便把那页折角收进袖中。"
        ) * 5,
        "current_chapter_outline": {"title": "旧账朱印", "goal": "查清旧账篡改痕迹"},
        "chapters": [],
        "outline": {"chapters": []},
        "characters": [{"name": "沈砚"}],
        "config": {},
    }
    out = reviewer_node(state, config={"configurable": {"runtime": runtime}})
    # 全部 11 项 checklist 仅用 1 次前向传播！
    assert len(backend.calls) == 1
    assert mock_llm.chat.call_count == 0
    quality = out["current_chapter_quality"]
    assert quality["decision_gate_prescreen"]["can_fast_approve"] is True
    assert "System One" in quality["overall_assessment"]


def test_reviewer_prescreen_default_quality_first_injects_focus_notes_and_still_calls_llm():
    def handler(_s, qs):
        return {k: {"noul": 0.52 if k == "prose_register" else 0.91} for k in qs}

    backend = FakeSystemOneBackend(handler)
    gate = NovelDecisionGate(backend, pass_threshold=0.75, allow_fast_skip_review=False)
    mock_llm = MagicMock()
    mock_llm.chat.return_value = MagicMock(
        content='{"checklist": [], "strengths": ["ok"], "specific_revisions": [], "overall_assessment": "ok"}'
    )
    runtime = ChapterRuntime(decision_gate=gate)
    runtime.get_llm = MagicMock(return_value=mock_llm)  # type: ignore[method-assign]

    state = {
        "current_chapter": 4,
        "current_chapter_text": "沈砚沿着雨巷一路走回客栈，心里琢磨着刚才那封密信上的落款究竟出自哪一房。" * 10,
        "current_chapter_outline": {"title": "雨巷密信", "goal": "追查密信落款"},
        "chapters": [],
        "outline": {"chapters": []},
        "characters": [{"name": "沈砚"}],
        "config": {},
    }
    out = reviewer_node(state, config={"configurable": {"runtime": runtime}})
    assert len(backend.calls) == 1
    assert mock_llm.chat.call_count == 1
    assert out["current_chapter_quality"]["decision_gate_prescreen"]["can_fast_approve"] is False
    assert "prose_register" in out["current_chapter_quality"]["decision_gate_prescreen"]["uncertain_dimensions"]


def test_reviewer_prescreen_deterministic_ai_rule_overrides_model_miss():
    backend = FakeSystemOneBackend(lambda _s, qs: {k: {"noul": 0.95} for k in qs})
    gate = NovelDecisionGate(backend, pass_threshold=0.75, allow_fast_skip_review=True)
    robotic = (
        "这不是警告，而是宣判。\n"
        "没有退路，只有死局。\n"
        "他并非犹豫，只是在等风停。\n"
        "他不辩解，只拔剑。\n"
    )
    res = gate.prescreen_checklist(
        robotic,
        [(1, "trope_overuse", "无套话"), (2, "pacing", "推进")],
    )
    assert "trope_overuse" in res.failed_dimensions
    assert res.can_fast_approve is False


# ---------------------------------------------------------------------------
# 4. Milestone Negation Trap + Beat Repetition + ReviewTriage + Multi-State
# ---------------------------------------------------------------------------


def test_milestone_tracker_blocks_negation_trap_via_d1():
    def handler(_state, qs):
        inst = str(qs.get("q", {}).get("instructions", ""))
        if "拆卖护山大阵" in inst:
            return {k: {"noul": 0.08} for k in qs}
        return {k: {"noul": 0.91} for k in qs}

    gate = NovelDecisionGate(FakeSystemOneBackend(handler))
    novel_data = {
        "outline": {
            "volumes": [
                {
                    "volume_number": 1,
                    "start_chapter": 1,
                    "end_chapter": 5,
                    "narrative_milestones": [
                        {
                            "milestone_id": "m1",
                            "description": "拆卖护山大阵",
                            "target_chapter_range": [1, 5],
                            "verification_type": "auto_keyword",
                            "verification_criteria": ["护山大阵", "拆卖"],
                            "status": "pending",
                        },
                        {
                            "milestone_id": "m2",
                            "description": "当众撕毁清欠令",
                            "target_chapter_range": [1, 5],
                            "verification_type": "auto_keyword",
                            "verification_criteria": ["匹配不到的关键词"],
                            "status": "pending",
                        },
                    ],
                }
            ]
        }
    }
    tracker = MilestoneTracker(novel_data)
    chapter_text = (
        "大长老拍案叫停，最终决定不再拆卖护山大阵。\n\n"
        "沈砚走上石阶，当众撕毁清欠令并掷进炭盆。"
    )
    completed = tracker.check_milestone_completion(
        chapter_num=3,
        chapter_text=chapter_text,
        decision_gate=gate,
    )
    assert completed == ["m2"]


def test_chapter_planner_pre_write_beat_repetition_gate():
    gate = NovelDecisionGate(
        FakeSystemOneBackend(lambda _s, qs: {k: {"noul": 0.12} for k in qs})
    )
    rep = gate.check_beat_repetition(
        "酒楼再次亮出令牌打脸纨绔子弟",
        [{"chapter_number": 4, "summary": "主角在坊市亮令牌打脸反派"}],
    )
    assert rep.verdict is False
    assert rep.zone == "confident_fail"


def test_review_triage_routes_medium_issues_via_jev_choice():
    gate = NovelDecisionGate(
        FakeSystemOneBackend(
            lambda _s, qs: {
                k: {
                    "choice": "line_edit",
                    "confidence": 0.94,
                    "probabilities": {"replan": 0.03, "line_edit": 0.94, "commit": 0.03},
                }
                for k in qs
            }
        )
    )
    runtime = ChapterRuntime(enable_line_edit=True, max_line_edit=1, decision_gate=gate)
    state = {
        "current_chapter": 2,
        "current_chapter_text": "正文内容。" * 40,
        "line_edit_count": 0,
        "replan_counts": {},
        "budget_mode": False,
        "current_chapter_quality": {
            "issues": [
                {"type": "prose_register", "severity": "medium", "level": "prose", "reason": "多处口语化"},
                {"type": "dialogue", "severity": "medium", "level": "prose", "reason": "对白偏干"},
            ]
        },
        "config": {},
    }
    out = review_triage_node(state, config={"configurable": {"runtime": runtime}})
    assert out["review_route"] == "line_edit"
    jev_t = out["decisions"][0]["data"]["jev_triage"]
    assert jev_t["recommended_route"] == "line_edit"
    assert jev_t["confidence"] == pytest.approx(0.94)


def test_inspect_character_state_and_cross_workshop_primitives():
    def handler(_s, qs):
        out = {}
        for k, q in qs.items():
            if k == "is_dead":
                out[k] = {"noul": 0.96}
            elif k == "stance":
                out[k] = {"choice": "enemy", "confidence": 0.95}
            elif k == "injury":
                out[k] = {"score": 2.0, "legend": {"0": "无伤", "1": "轻伤", "2": "重伤"}}
            elif k == "location":
                out[k] = {"text": "黑风谷", "found": 0.94}
            elif k == "speaker":
                out[k] = {"choice": "赵大总管", "confidence": 0.97}
            elif k == "emotion":
                out[k] = {"choice": "angry", "confidence": 0.92}
            elif q["type"] == "choice":
                out[k] = {"choice": "query_ledger", "confidence": 0.93}
        return out

    backend = FakeSystemOneBackend(handler)
    gate = NovelDecisionGate(backend)

    st = gate.inspect_character_state("黑风谷口，赵虎断气倒地。", "赵虎", protagonist_name="沈砚")
    assert st.is_dead is True
    assert st.stance == "enemy"
    assert st.injury_level == 2
    assert st.location == "黑风谷"
    assert len(backend.calls) == 1  # 4 问 1 次前向并发！

    dl = gate.classify_dialogue_line("赵大总管暴喝道：“滚出去！”", {"沈砚": "主角", "赵大总管": "总管"})
    assert dl["speaker"] == "赵大总管"
    assert dl["emotion"] == "angry"

    intent = gate.classify_user_intent("帮我查一下青铜钥匙伏笔回收了吗？")
    assert intent.best_option == "query_ledger"


# ---------------------------------------------------------------------------
# 5. Config Compatibility, Slicers, and Settings API
# ---------------------------------------------------------------------------


def test_decision_gate_config_defaults_and_legacy_backend_migration():
    cfg = NovelConfig()
    assert isinstance(cfg.decision_gate, DecisionGateConfig)
    assert cfg.decision_gate.enabled is False
    assert cfg.decision_gate.backend == "local_d1"
    assert cfg.decision_gate.model == "LiquidAI/d1-2B"
    assert create_decision_gate(cfg.model_dump()) is None

    # 兼容旧 config.local.yaml 里的 local_hf / openai_logprobs
    migrated_local = DecisionGateConfig(enabled=True, backend="local_hf")
    assert migrated_local.backend == "local_d1"
    migrated_http = DecisionGateConfig(enabled=True, backend="openai_logprobs")
    assert migrated_http.backend == "system_one_http"


def test_micro_slicers_extract_compact_signals():
    chapter = "\n\n".join(
        [
            "沈砚推开祠堂门，雨声渐歇。",
            "账房里摆着三本旧册子，上面记着天算票号的往来明细。",
            "长老拍案大怒，宣布决定不再拆卖护山大阵。",
            "他起身熄灯，把红印放回木匣。",
        ]
    )
    ev = extract_evidence_snippet(chapter, "拆卖护山大阵", max_chars=250)
    assert "护山大阵" in ev
    assert len(ev) <= 250

    seam = extract_seam_slice("上章结尾：黑影闪入巷口。", chapter)
    assert "上一章结尾" in seam and "本章开头" in seam

    char_slice, names = extract_character_focus_slice(chapter, ["沈砚：三垣清欠使，心思缜密"])
    assert "沈砚" in names
    assert "角色档案" in char_slice

    chunks = extract_prose_probe_chunks(chapter, chunk_chars=120, max_chunks=2)
    assert 1 <= len(chunks) <= 2


def test_settings_api_decision_gate_probe_test_and_local_yaml_isolation(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import src.api.settings_routes as sr
    from src.api.app import app

    cfg_yaml = tmp_path / "config.yaml"
    cfg_yaml.write_text("llm:\n  provider: deepseek\n", encoding="utf-8")
    monkeypatch.setattr(sr, "_CONFIG_PATH", cfg_yaml)

    monkeypatch.setattr(
        "src.novel.services.decision_gate.run_decision_gate_self_test",
        lambda payload: {
            "status": "ok",
            "backend": payload.get("backend"),
            "model": payload.get("model"),
            "passed": 4,
            "total": 4,
            "avg_latency_ms": 82.0,
            "checks": [],
        },
    )

    client = TestClient(app)

    res = client.put(
        "/api/settings",
        json={"novel": {"decision_gate": {"enabled": True, "backend": "local_d1", "model": "LiquidAI/d1-2B"}}},
    )
    assert res.status_code == 200
    assert "decision_gate" not in cfg_yaml.read_text(encoding="utf-8")
    local_yaml = tmp_path / "config.local.yaml"
    assert local_yaml.exists()
    assert "LiquidAI/d1-2B" in local_yaml.read_text(encoding="utf-8")

    probe_res = client.get("/api/settings/decision-gate/probe")
    assert probe_res.status_code == 200
    pdata = probe_res.json()
    assert pdata["current_config"]["model"] == "LiquidAI/d1-2B"
    assert "recommendation" in pdata

    test_res = client.post(
        "/api/settings/decision-gate/test",
        json={"backend": "local_d1", "model": "LiquidAI/d1-2B"},
    )
    assert test_res.status_code == 200
    assert test_res.json()["passed"] == 4


# ---------------------------------------------------------------------------
# 6. Security (RCE / SSRF), Concurrency Locks, Config Loader & Deep Merge
# ---------------------------------------------------------------------------


def test_validate_local_d1_model_id_blocks_untrusted_repos_and_traversal(tmp_path, monkeypatch):
    from src.novel.services.decision_gate import (
        LocalD1DecisionBackend,
        run_decision_gate_self_test,
        validate_local_d1_model_id,
    )

    assert validate_local_d1_model_id("LiquidAI/d1-2B") == "LiquidAI/d1-2B"

    # 受控缓存子目录允许
    fake_home = tmp_path / "home"
    trusted_dir = fake_home / ".cache" / "decision_models" / "d1-2B"
    trusted_dir.mkdir(parents=True)
    monkeypatch.setattr("pathlib.Path.home", lambda: fake_home)
    assert validate_local_d1_model_id(str(trusted_dir)) == str(trusted_dir.resolve())

    # 恶意仓库名、任意路径、穿越路径均拒绝
    for bad in (
        "attacker/evil-rce-model",
        "LiquidAI/d1-../../evil",
        "/etc/passwd",
        str(tmp_path / "untrusted_model"),
        str(fake_home / ".cache" / "decision_models" / ".." / "evil"),
        "",
    ):
        with pytest.raises(ValueError, match="不受信任"):
            validate_local_d1_model_id(bad)

    with pytest.raises(ValueError, match="不受信任"):
        LocalD1DecisionBackend(model_name="attacker/evil-rce-model")

    st_err = run_decision_gate_self_test({"backend": "local_d1", "model": "attacker/evil-rce-model"})
    assert st_err["status"] == "error"
    assert "不受信任" in st_err["message"]


def test_validate_system_one_url_blocks_metadata_ssrf_and_http_media_raises():
    from src.novel.services.decision_gate import (
        SystemOneHTTPBackend,
        run_decision_gate_self_test,
        validate_system_one_url,
    )

    assert validate_system_one_url("http://localhost:11434/v1/systemone") == "http://localhost:11434/v1/systemone"

    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://169.254.170.2/v2/credentials",
        "http://metadata.google.internal/computeMetadata/v1/",
        "file:///etc/passwd",
        "ftp://localhost:21/v1",
    ):
        with pytest.raises(ValueError):
            validate_system_one_url(bad_url)
        with pytest.raises(ValueError):
            SystemOneHTTPBackend(base_url=bad_url)

    st_err = run_decision_gate_self_test({
        "backend": "system_one_http",
        "base_url": "http://169.254.169.254/latest/meta-data",
    })
    assert st_err["status"] == "error"

    # 传 media 必须抛 NotImplementedError，绝不静默丢弃图片盲评
    backend = SystemOneHTTPBackend(base_url="http://localhost:11434/v1/systemone")
    with pytest.raises(NotImplementedError, match="暂不支持远端多模态图像质检"):
        backend.evaluate("state", {"q": {"type": "noul", "instructions": "ok?"}}, media=[object()])
    backend.close()


def test_local_d1_backend_has_infer_lock_and_shared_per_model_lock(monkeypatch):
    import contextlib
    import sys
    import threading
    import types
    from src.novel.services.decision_gate import LocalD1DecisionBackend

    # CI 环境无 torch：注入轻量桩模块以在全环境验证推理互斥锁行为
    fake_torch = types.SimpleNamespace(
        no_grad=contextlib.nullcontext,
        mps=types.SimpleNamespace(synchronize=lambda: None),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    shared_lock = threading.Lock()
    lock_held_during_infer = []

    class FakeModel:
        def system_one(self, state, questions, media=None):
            lock_held_during_infer.append(shared_lock.locked())
            return {"answers": {k: {"noul": 0.9} for k in questions}}

    monkeypatch.setattr(
        "src.novel.services.decision_gate._load_d1_model",
        lambda model_id, device="auto": (FakeModel(), "cpu", shared_lock),
    )

    backend = LocalD1DecisionBackend(model_name="LiquidAI/d1-2B", device="cpu")
    assert hasattr(backend, "_infer_lock")
    answers, _ms = backend.evaluate("测试上下文", {"q": {"type": "noul", "instructions": "好吗？"}})
    assert answers["q"]["noul"] == 0.9
    assert backend._infer_lock is shared_lock
    assert lock_held_during_infer == [True]


def test_load_configured_decision_gate_respects_enabled_flag(monkeypatch):
    from src.novel.services.decision_gate import load_configured_decision_gate

    monkeypatch.setattr(
        "src.config_manager.load_config",
        lambda _p=None: {"novel": {"decision_gate": {"enabled": False, "backend": "local_d1"}}},
    )
    assert load_configured_decision_gate() is None

    monkeypatch.setattr(
        "src.config_manager.load_config",
        lambda _p=None: {
            "novel": {
                "decision_gate": {
                    "enabled": True,
                    "backend": "local_d1",
                    "model": "LiquidAI/d1-2B",
                }
            }
        },
    )
    gate = load_configured_decision_gate()
    assert gate is not None


def test_put_settings_deep_merges_nested_dicts_preserving_siblings(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import yaml

    import src.api.settings_routes as sr
    from src.api.app import app

    cfg_yaml = tmp_path / "config.yaml"
    cfg_yaml.write_text(
        yaml.dump(
            {
                "novel": {
                    "llm": {"provider": "deepseek", "model": "deepseek-chat", "temperature": 0.7},
                    "default_genre": "玄幻",
                }
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(sr, "_CONFIG_PATH", cfg_yaml)

    client = TestClient(app)
    res = client.put(
        "/api/settings",
        json={"novel": {"llm": {"model": "deepseek-reasoner"}}},
    )
    assert res.status_code == 200

    saved = yaml.safe_load(cfg_yaml.read_text(encoding="utf-8"))
    assert saved["novel"]["llm"]["model"] == "deepseek-reasoner"
    assert saved["novel"]["llm"]["provider"] == "deepseek"
    assert saved["novel"]["llm"]["temperature"] == pytest.approx(0.7)
    assert saved["novel"]["default_genre"] == "玄幻"
