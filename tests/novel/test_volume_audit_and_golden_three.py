"""Comprehensive tests for Direction B (v3.4):
- Volume-Level 128K Health Audit (src/novel/services/volume_health_audit.py)
- Golden Three Chapters Polish Studio (src/novel/services/golden_three_polish.py)
- Editorial REST API & mount check (src/api/editorial_routes.py & src/api/app.py)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.api.app import app as main_app
from src.api.helpers import get_workspace, set_workspace
from src.novel.services.golden_three_polish import (
    DIMENSIONS,
    apply_golden_three_variant,
    diagnose_golden_three,
    generate_golden_three_ab_variants,
)
from src.novel.services.volume_health_audit import (
    AUDIT_FILENAME,
    load_cached_volume_audit,
    run_volume_health_audit,
)


# ---------------------------------------------------------------------------
# Test Fixtures & Fakes
# ---------------------------------------------------------------------------


class FakeDecisionGate:
    """Fake System One d1-2B gate implementing single-pass evaluate()."""

    def __init__(self, answers: dict[str, dict[str, Any]], latency_ms: float = 88.5) -> None:
        self.answers = answers
        self.latency_ms = latency_ms
        self.calls: list[tuple[Any, dict[str, dict[str, Any]]]] = []

    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        media: Any = None,
    ) -> tuple[dict[str, dict[str, Any]], float]:
        self.calls.append((state, questions))
        return self.answers, self.latency_ms


class BrokenDecisionGate:
    """DecisionGate that always fails to verify safe fallback."""

    def evaluate(self, state: Any, questions: dict[str, dict[str, Any]], *, media: Any = None):
        raise RuntimeError("Simulated MPS OOM")


@dataclass
class _FakeLLMResp:
    content: str
    model: str = "fake-llm"


class FakeLLMClient:
    """Fake System Two LLM client returning structured A/B JSON."""

    def __init__(self, variant_a_text: str, variant_b_text: str) -> None:
        self.variant_a_text = variant_a_text
        self.variant_b_text = variant_b_text
        self.calls: list[list[dict[str, Any]]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        temperature: float = 0.7,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> _FakeLLMResp:
        self.calls.append(messages)
        payload = {
            "variant_a": {
                "style_summary": "LLM强冲突爆款改写",
                "full_text": self.variant_a_text,
            },
            "variant_b": {
                "style_summary": "LLM电影感悬念改写",
                "full_text": self.variant_b_text,
            },
        }
        return _FakeLLMResp(content=json.dumps(payload, ensure_ascii=False))


LORE_DUMP_WEAK_CH1 = """在很久以前，这片大陆分为东荒、南岭与北原三大势力，据史书记载，天地初开之时灵气充沛，修仙界分为炼气、筑基与金丹等九重境界，这是一个十分庞大的世界设定背景。

在这个世界里，林风并不是天才，而是普通的杂役。他没有惊人的血脉，只有安静的日常。这不是退缩，而是蛰伏。他不争抢，只等待。并没有喧闹，只有沉寂。内心翻涌着莫名的力量，他嘴角勾起一抹弧度，深邃的眸子望着窗外。

天色渐渐黑了下来。

街上很安静。

风吹过屋檐。

林风吃完了晚饭，洗漱睡下，一夜无话，一切恢复平静，明天再说吧。"""

HIGH_HOOK_STRONG_CH1 = """“林风，把虎符交出来，否则今晚让你血溅三尺！”

刀锋破空劈落，冷光映在林风骤然收缩的瞳孔里。他非但未退，反手拔剑格挡，铁器交击炸开一串火星。林风冷笑一声，顺势一脚踹翻火盆，滚烫的炭灰直扑刺客面门！

“就凭你们这群被主家抛弃的死士，也配审讯我？”林风压低声音喝道，身形猛地踏出一步，剑尖反指领头黑衣人的咽喉，当众识破这场栽赃陷阱。

暗巷深处骤然响起急促的脚步声与刺耳警报。领头刺客被剑锋逼至墙角，却突然怪笑起来，吐出一口黑血：“林风，你以为逃出王府就赢了？你妹妹此刻正在——”话音未落，一支冷箭破空贯穿他的咽喉，而那箭羽上赫然刻着林家宗祠的私印！究竟是谁在暗中灭口？"""


def _write_chapter(
    novel_dir: Path,
    ch_num: int,
    title: str,
    text: str,
    *,
    summary: str = "",
) -> None:
    ch_dir = novel_dir / "chapters"
    ch_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "chapter_number": ch_num,
        "title": title,
        "word_count": len(text.replace("\n", "").replace(" ", "")),
        "actual_summary": summary,
    }
    (ch_dir / f"chapter_{ch_num:03d}.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (ch_dir / f"chapter_{ch_num:03d}.txt").write_text(text, encoding="utf-8")


def _create_six_chapter_novel(base_dir: Path, novel_id: str = "novel_audit_demo") -> Path:
    novel_dir = base_dir / novel_id
    novel_dir.mkdir(parents=True, exist_ok=True)
    novel_data = {
        "novel_id": novel_id,
        "title": "霜刃破局",
        "genre": "权谋武侠",
        "theme": "复仇与破局",
        "world_setting": {
            "power_system": "九品武道体系，一品绝巅不可越两品硬杀。",
        },
        "characters": [
            {"name": "林风", "role": "protagonist", "status": "alive", "personality": "冷静果决"},
            {"name": "苏清", "role": "supporting", "status": "alive", "personality": "情报高手"},
            {"name": "周铁", "role": "supporting", "status": "alive", "personality": "军中旧部"},
            {"name": "赵虎", "role": "villain", "status": "deceased", "death_chapter": 2},
            {"name": "柳老", "role": "mentor", "status": "deceased", "death_chapter": 1},
        ],
        "chapters": [
            {"chapter_number": i, "title": f"第{i}章", "word_count": 200}
            for i in range(1, 7)
        ],
        "narrative_debts": [
            {
                "id": "debt_1",
                "description": "林风答应在三日内查清王府失窃案真凶",
                "source_chapter": 1,
                "status": "overdue",
                "urgency": "high",
            },
            {
                "id": "debt_done",
                "description": "已回收的旧债",
                "source_chapter": 1,
                "status": "fulfilled",
                "urgency": "low",
            },
        ],
        "foreshadowing": [
            {
                "id": "fs_1",
                "description": "林家宗祠密室中的青铜残片来历未揭晓",
                "planted_chapter": 2,
                "status": "pending",
                "urgency": "medium",
            }
        ],
        "outline_level_issues": [
            {
                "id": "oi_1",
                "description": "北原使节入京动机尚未在正文中交代",
                "chapter_number": 3,
                "status": "open",
            }
        ],
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Ch 1: Strong opening with 林风 & 苏清 (苏清 will drop out for Ch 2..6 => absent 5 chapters >= 4!)
    _write_chapter(
        novel_dir,
        1,
        "暗巷杀机",
        HIGH_HOOK_STRONG_CH1 + "\n\n苏清从檐角翻身跃下，低声道：“林风，柳老临终托付的密信我已带出，快撤！”",
        summary="林风暗巷遭遇死士突袭，苏清现身送出密信，冷箭灭口露出林家私印。",
    )
    # Ch 2: High action, 赵虎 dies; 苏清 absent from here on; 周铁 never appears at all!
    _write_chapter(
        novel_dir,
        2,
        "血战黑风口",
        "“林风，今日便是你的死期！”赵虎挥刀劈来，杀意暴涨！林风拔剑迎击，血花飞溅，交锋十余合后一剑斩杀赵虎！\n\n"
        "危机尚未解除，山谷外突然传来战鼓轰鸣，大批包围者正疾驰逼近——究竟是谁调动了禁军？",
        summary="林风于黑风口血战斩杀赵虎，山谷外突现禁军包围。",
    )
    # Ch 3, 4, 5: Flat calm streak (tension < 35 for 3 consecutive chapters)
    # Also Ch 4 mentions 柳老 ONLY in a flashback (回忆/生前) -> must NOT trigger resurrection!
    # Ch 5 has 5+ AI minimalist tics -> triggers ai_flavor_spike!
    _write_chapter(
        novel_dir,
        3,
        "雨后茶寮",
        "清晨的薄雾慢慢散去，林风坐在窗边品茶，院子里的青石板被露水打湿。店小二端来一壶清茶和两碟点心，林风静静看着街上行人走过，思考着接下来几天的行程安排，午后阳光温暖，洗漱睡下，一夜无话。",
        summary="林风在茶寮休整饮茶，思考行程。",
    )
    _write_chapter(
        novel_dir,
        4,
        "旧日书信",
        "林风翻开旧书箱，凝望着墙上的遗像，不禁回忆起柳老生前教导自己练字的往事。昔日书房里的墨香仿佛还在，林风整理好书卷，傍晚散步归来，觉得一切恢复平静，很快睡着了。",
        summary="林风整理旧物，回忆已故柳老生前教诲。",
    )
    _write_chapter(
        novel_dir,
        5,
        "孤馆独坐",
        "这不是疲惫，而是倦意。\n\n"
        "没有喧哗，只有茶烟。\n\n"
        "并非迷茫，反倒是清醒。\n\n"
        "他不焦躁，只静候。\n\n"
        "未见风雨，却有凉意。\n\n"
        "林风合上册子，回房休息，安然入睡，明天再说。",
        summary="林风在客馆静坐思考，毫无波澜地度过一天。",
    )
    # Ch 6: Deceased 赵虎 (death_chapter=2) resurrects in active dialogue/action!
    _write_chapter(
        novel_dir,
        6,
        "密室重逢",
        "夜色沉沉，密室铁门轰然开启！赵虎冷笑着大步走入大殿，拔刀指着林风喝道：“林风，你以为黑风口那一剑真能杀我？今天便让你血债血偿！”\n\n"
        "林风瞳孔骤缩，握紧长剑厉声质问：“你明明已经断气，背后究竟是谁救了你？！”",
        summary="已死去的赵虎竟现身密室持刀质问林风。",
    )
    return novel_dir


# ---------------------------------------------------------------------------
# 1. Volume Health Audit Tests
# ---------------------------------------------------------------------------


def test_volume_audit_missing_novel_json(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        run_volume_health_audit(tmp_path / "does_not_exist", use_decision_gate=False)


def test_volume_audit_empty_chapters_report(tmp_path: Path) -> None:
    novel_dir = tmp_path / "empty_novel"
    novel_dir.mkdir()
    (novel_dir / "novel.json").write_text(
        json.dumps({"novel_id": "empty_novel", "title": "空书", "characters": []}),
        encoding="utf-8",
    )
    report = run_volume_health_audit(novel_dir, use_decision_gate=False)
    assert report["chapters_audited"] == 0
    assert report["pacing_curve"] == []
    assert report["missing_characters"] == []
    assert report["consistency_alerts"] == []
    assert report["d1_audit"]["used"] is False
    assert (novel_dir / AUDIT_FILENAME).is_file()


def test_volume_audit_full_six_chapters_and_d1_integration(tmp_path: Path) -> None:
    novel_dir = _create_six_chapter_novel(tmp_path)

    fake_gate = FakeDecisionGate(
        answers={
            "pacing_engaging": {"noul": 0.35},       # < 0.45 -> alert
            "power_consistent": {"noul": 0.28},      # < 0.45 -> high alert
            "character_coherent": {"noul": 0.82},    # >= 0.45 -> ok
            "volume_quality": {
                "score": 2.4,
                "probabilities": {"0": 0.05, "1": 0.15, "2": 0.35, "3": 0.35, "4": 0.10},
            },
        },
        latency_ms=112.4,
    )

    report = run_volume_health_audit(
        novel_dir,
        decision_gate=fake_gate,
        use_decision_gate=True,
    )

    # Pacing curve covers all 6 chapters in order
    assert report["chapters_audited"] == 6
    curve = report["pacing_curve"]
    assert [c["chapter_number"] for c in curve] == [1, 2, 3, 4, 5, 6]
    assert curve[0]["dialogue_ratio"] > 0.1
    assert curve[0]["tension_score"] > curve[2]["tension_score"]
    assert curve[0]["hook_score"] > curve[2]["hook_score"]
    assert curve[4]["ai_tic_count"] >= 5
    assert "林风" in curve[0]["active_characters"]
    assert "苏清" in curve[0]["active_characters"]

    # Supporting character dropout detection:
    # - 苏清 appeared only in Ch 1 (absent_since_last = 6 - 1 = 5 >= 4)
    # - 周铁 never appeared in 6-chapter volume (>= 5 chapters)
    # - Deceased 赵虎 & 柳老 excluded from missing_characters
    missing_by_name = {m["name"]: m for m in report["missing_characters"]}
    assert "苏清" in missing_by_name
    assert missing_by_name["苏清"]["last_chapter"] == 1
    assert missing_by_name["苏清"]["absent_since_last"] == 5
    assert "周铁" in missing_by_name
    assert missing_by_name["周铁"]["appearances_count"] == 0
    assert "赵虎" not in missing_by_name
    assert "柳老" not in missing_by_name

    # Consistency alerts:
    # 1) Deceased resurrection: 赵虎 in Ch 6 (high); 柳老 flashback in Ch 4 MUST NOT trigger!
    resurrections = [a for a in report["consistency_alerts"] if a["type"] == "deceased_resurrection"]
    assert len(resurrections) == 1
    assert resurrections[0]["character"] == "赵虎"
    assert resurrections[0]["chapter_number"] == 6
    assert resurrections[0]["severity"] == "high"

    # 2) Flat pacing streak across Ch 3-4-5
    flat_alerts = [a for a in report["consistency_alerts"] if a["type"] == "flat_pacing_streak"]
    assert len(flat_alerts) == 1
    assert flat_alerts[0]["chapters"] == [3, 4, 5]
    assert flat_alerts[0]["severity"] == "medium"

    # 3) AI-flavor spike on Ch 5
    ai_alerts = [a for a in report["consistency_alerts"] if a["type"] == "ai_flavor_spike"]
    assert len(ai_alerts) == 1
    assert ai_alerts[0]["chapter_number"] == 5

    # 4) 128K d1-2B single forward pass with 4 concurrent questions
    assert len(fake_gate.calls) == 1
    _state, asked_questions = fake_gate.calls[0]
    assert set(asked_questions.keys()) == {
        "pacing_engaging",
        "power_consistent",
        "character_coherent",
        "volume_quality",
    }
    assert report["d1_audit"]["used"] is True
    assert report["d1_audit"]["latency_ms"] == 112.4
    assert report["d1_audit"]["scores"]["power_consistent"] == 0.28
    d1_alert_types = {a["type"] for a in report["consistency_alerts"]}
    assert "d1_pacing" in d1_alert_types
    assert "d1_power_consistency" in d1_alert_types
    assert "d1_character_coherence" not in d1_alert_types

    # 5) Unfulfilled debts aggregated (excluding fulfilled debt_done)
    debt_ids = {d["id"] for d in report["unfulfilled_debts"]}
    assert {"debt_1", "fs_1", "oi_1"}.issubset(debt_ids)
    assert "debt_done" not in debt_ids

    # 6) Overall health score & recommendations & cache reload
    assert 0.0 <= report["health_score"] <= 100.0
    assert len(report["recommendations"]) >= 3
    assert report["audited_at"]

    cached = load_cached_volume_audit(novel_dir)
    assert cached is not None
    assert cached["health_score"] == report["health_score"]
    assert cached["audited_at"] == report["audited_at"]


def test_volume_audit_d1_exception_safe_fallback(tmp_path: Path) -> None:
    novel_dir = _create_six_chapter_novel(tmp_path, novel_id="novel_broken_d1")
    report = run_volume_health_audit(
        novel_dir,
        decision_gate=BrokenDecisionGate(),
        use_decision_gate=True,
    )
    assert report["chapters_audited"] == 6
    assert report["d1_audit"]["used"] is False
    assert "Simulated MPS OOM" in report["d1_audit"].get("error", "")


# ---------------------------------------------------------------------------
# 2. Golden Three Diagnosis Tests
# ---------------------------------------------------------------------------


def test_golden_three_diagnosis_differentiates_weak_vs_strong(tmp_path: Path) -> None:
    weak_dir = tmp_path / "weak_novel"
    weak_dir.mkdir()
    (weak_dir / "novel.json").write_text(
        json.dumps(
            {
                "novel_id": "weak_novel",
                "title": "慢热废稿",
                "characters": [{"name": "林风", "role": "protagonist"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    _write_chapter(weak_dir, 1, "世界观介绍", LORE_DUMP_WEAK_CH1)

    strong_dir = tmp_path / "strong_novel"
    strong_dir.mkdir()
    (strong_dir / "novel.json").write_text(
        json.dumps(
            {
                "novel_id": "strong_novel",
                "title": "高燃开局",
                "characters": [{"name": "林风", "role": "protagonist"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    _write_chapter(strong_dir, 1, "暗巷杀机", HIGH_HOOK_STRONG_CH1)

    weak_diag = diagnose_golden_three(weak_dir, use_decision_gate=False)
    strong_diag = diagnose_golden_three(strong_dir, use_decision_gate=False)

    assert weak_diag["chapters_analyzed"] == [1]
    assert strong_diag["chapters_analyzed"] == [1]

    # Strong chapter beats weak chapter across every single dimension!
    assert strong_diag["overall_score"] > weak_diag["overall_score"] + 25.0
    for dim in DIMENSIONS:
        assert (
            strong_diag["dimensions_avg"][dim] > weak_diag["dimensions_avg"][dim]
        ), f"Expected strong > weak on {dim}: {strong_diag['dimensions_avg'][dim]} vs {weak_diag['dimensions_avg'][dim]}"

    assert len(weak_diag["chapters"][0]["issues"]) >= 3
    assert weak_diag["top_priorities"]

    # Also verify optional d1-2B prose check integration
    fake_gate = FakeDecisionGate({"prose_natural": {"noul": 0.92}})
    d1_diag = diagnose_golden_three(strong_dir, decision_gate=fake_gate, use_decision_gate=True)
    assert d1_diag["used_decision_gate"] is True


# ---------------------------------------------------------------------------
# 3. Golden Three A/B Variants & Apply Tests
# ---------------------------------------------------------------------------


def test_golden_three_ab_offline_and_llm_modes_and_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensure no cloud LLM keys leak from developer environment during offline test
    for env_key in (
        "GEMINI_API_KEY", "DEEPSEEK_API_KEY", "SILICONFLOW_API_KEY",
        "OPENAI_API_KEY", "MOONSHOT_API_KEY", "KIMI_CODING_API_KEY",
        "MINIMAX_API_KEY", "ZHIPU_API_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)

    novel_dir = tmp_path / "polish_novel"
    novel_dir.mkdir()
    (novel_dir / "novel.json").write_text(
        json.dumps(
            {
                "novel_id": "polish_novel",
                "title": "破局者",
                "genre": "权谋武侠",
                "characters": [{"name": "林风", "role": "protagonist"}],
                "chapters": [{"chapter_number": 1, "title": "起风", "word_count": 100}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    _write_chapter(novel_dir, 1, "起风", LORE_DUMP_WEAK_CH1)

    # A) Offline deterministic rewrite mode
    offline_res = generate_golden_three_ab_variants(novel_dir, 1, focus="opening_hook")
    assert offline_res["generation_mode"] == "offline_rule"
    assert len(offline_res["variants"]) == 2
    assert {v["id"] for v in offline_res["variants"]} == {"variant_a", "variant_b"}
    assert offline_res["recommended_variant"] in ("variant_a", "variant_b")
    for v in offline_res["variants"]:
        assert v["score_delta"] > 0, f"Offline variant {v['id']} should improve weak draft"
        assert set(v["dimension_deltas"].keys()) == set(DIMENSIONS)
        assert len(v["full_text"]) > 40

    # B) Fake LLM mode
    fake_llm = FakeLLMClient(
        variant_a_text=HIGH_HOOK_STRONG_CH1,
        variant_b_text=(
            "冷雨顺着瓦檐砸在青石板上。林风握紧袖中短刃，盯着推门而入的陌生人。\n\n"
            "“你比约定的早了一刻钟。”林风低声开口，脚尖悄然挪向门侧死角。\n\n"
            "来人摘下斗笠，露出一张本该葬身火海的脸——门外此时骤然响起急促脚步声，究竟是谁引来了追兵？"
        ),
    )
    llm_res = generate_golden_three_ab_variants(
        novel_dir, 1, focus="opening_hook", llm_client=fake_llm
    )
    assert llm_res["generation_mode"] == "llm"
    assert len(fake_llm.calls) == 1
    assert llm_res["variants"][0]["id"] == "variant_a"
    assert llm_res["variants"][0]["score_delta"] > 20.0
    assert llm_res["recommended_variant"] in ("variant_a", "variant_b")

    # C) Reject chapter_number=4
    with pytest.raises(ValueError):
        generate_golden_three_ab_variants(novel_dir, 4)
    with pytest.raises(ValueError):
        apply_golden_three_variant(novel_dir, 4, HIGH_HOOK_STRONG_CH1)

    # D) Apply selected variant -> atomic backup + json/txt/novel.json update
    chosen_text = llm_res["variants"][0]["full_text"]
    applied = apply_golden_three_variant(novel_dir, 1, chosen_text)
    assert applied["status"] == "ok"
    assert applied["chapter_number"] == 1
    assert applied["backup_created"] is True
    assert applied["new_metrics"]["overall_score"] == llm_res["variants"][0]["overall_score"]

    bak_path = novel_dir / "chapters" / "chapter_001.bak.json"
    assert bak_path.is_file()
    bak_data = json.loads(bak_path.read_text(encoding="utf-8"))
    assert bak_data["previous_text"] == LORE_DUMP_WEAK_CH1
    assert "backed_up_at" in bak_data

    ch_json = json.loads((novel_dir / "chapters" / "chapter_001.json").read_text(encoding="utf-8"))
    ch_txt = (novel_dir / "chapters" / "chapter_001.txt").read_text(encoding="utf-8")
    assert ch_json["full_text"] == chosen_text.strip()
    assert ch_txt == chosen_text.strip()
    assert ch_json["word_count"] == applied["word_count"]

    updated_novel = json.loads((novel_dir / "novel.json").read_text(encoding="utf-8"))
    assert updated_novel["chapters"][0]["word_count"] == applied["word_count"]


# ---------------------------------------------------------------------------
# 4. Full FastAPI Lifecycle & Security Tests
# ---------------------------------------------------------------------------


def test_editorial_routes_mounted_on_main_app() -> None:
    paths = {getattr(route, "path", None) for route in main_app.routes}
    openapi_paths = set(main_app.openapi().get("paths", {}).keys())
    all_paths = paths | openapi_paths
    expected = {
        "/api/novels/{novel_id}/editorial/volume-audit",
        "/api/novels/{novel_id}/editorial/golden-three",
        "/api/novels/{novel_id}/editorial/golden-three/ab-rewrite",
        "/api/novels/{novel_id}/editorial/golden-three/apply",
    }
    assert expected.issubset(all_paths)


def test_editorial_api_full_lifecycle_and_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Clear cloud LLM keys so ab-rewrite runs deterministically offline in TestClient
    for env_key in (
        "GEMINI_API_KEY", "DEEPSEEK_API_KEY", "SILICONFLOW_API_KEY",
        "OPENAI_API_KEY", "MOONSHOT_API_KEY", "KIMI_CODING_API_KEY",
        "MINIMAX_API_KEY", "ZHIPU_API_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)

    old_ws = get_workspace()
    novels_root = tmp_path / "novels"
    novels_root.mkdir(parents=True)
    _create_six_chapter_novel(novels_root, novel_id="api_novel_1")

    set_workspace(str(tmp_path))
    try:
        client = TestClient(main_app)

        # 1. Path traversal / invalid ID -> HTTP 400
        r_bad = client.get("/api/novels/..%2Fsecret/editorial/volume-audit")
        assert r_bad.status_code in (400, 404)
        r_bad2 = client.get("/api/novels/bad.id!$/editorial/volume-audit")
        assert r_bad2.status_code == 400

        # 2. Missing novel -> HTTP 404
        r_404 = client.get("/api/novels/nonexistent_novel/editorial/volume-audit")
        assert r_404.status_code == 404

        # 3. GET volume-audit before running -> exists: False
        r_get_empty = client.get("/api/novels/api_novel_1/editorial/volume-audit")
        assert r_get_empty.status_code == 200
        assert r_get_empty.json() == {"status": "ok", "exists": False, "report": None}

        # 4. POST volume-audit -> runs audit & caches
        r_post_audit = client.post(
            "/api/novels/api_novel_1/editorial/volume-audit",
            json={"start_chapter": 1, "end_chapter": 6, "use_decision_gate": False},
        )
        assert r_post_audit.status_code == 200
        audit_body = r_post_audit.json()
        assert audit_body["status"] == "ok"
        assert audit_body["report"]["chapters_audited"] == 6

        # 5. GET volume-audit after running -> exists: True
        r_get_cached = client.get("/api/novels/api_novel_1/editorial/volume-audit")
        assert r_get_cached.status_code == 200
        cached_body = r_get_cached.json()
        assert cached_body["exists"] is True
        assert cached_body["report"]["audited_at"] == audit_body["report"]["audited_at"]

        # 6. GET golden-three diagnosis
        r_g3 = client.get("/api/novels/api_novel_1/editorial/golden-three?use_decision_gate=false")
        assert r_g3.status_code == 200
        g3_body = r_g3.json()
        assert g3_body["status"] == "ok"
        assert g3_body["diagnosis"]["chapters_analyzed"] == [1, 2, 3]

        # 7. POST ab-rewrite for chapter 1
        r_ab = client.post(
            "/api/novels/api_novel_1/editorial/golden-three/ab-rewrite",
            json={"chapter_number": 1, "focus": "opening_hook"},
        )
        assert r_ab.status_code == 200
        ab_body = r_ab.json()
        assert ab_body["status"] == "ok"
        assert len(ab_body["result"]["variants"]) == 2
        chosen = ab_body["result"]["variants"][0]["full_text"]

        # 7b. POST ab-rewrite forwards X-Api-Keys through api_key_context and cleans up afterwards
        from src.utils.api_keys import get_api_key, get_thread_keys

        seen_key_inside: list[str | None] = []
        orig_gen = __import__(
            "src.api.editorial_routes", fromlist=["generate_golden_three_ab_variants"]
        ).generate_golden_three_ab_variants

        def _spy_gen(*args: Any, **kwargs: Any) -> dict[str, Any]:
            seen_key_inside.append(get_api_key("DEEPSEEK_API_KEY"))
            return orig_gen(*args, llm_client=FakeLLMClient(HIGH_HOOK_STRONG_CH1, HIGH_HOOK_STRONG_CH1), **kwargs)

        monkeypatch.setattr("src.api.editorial_routes.generate_golden_three_ab_variants", _spy_gen)
        r_ab_key = client.post(
            "/api/novels/api_novel_1/editorial/golden-three/ab-rewrite",
            json={"chapter_number": 1, "focus": "opening_hook"},
            headers={"X-Api-Keys": json.dumps({"DEEPSEEK_API_KEY": "sk-test-editorial-123"})},
        )
        assert r_ab_key.status_code == 200
        assert seen_key_inside == ["sk-test-editorial-123"]
        assert get_thread_keys() == {}

        # 8. POST ab-rewrite & apply reject chapter_number=4 with 422
        r_ab_4 = client.post(
            "/api/novels/api_novel_1/editorial/golden-three/ab-rewrite",
            json={"chapter_number": 4, "focus": "opening_hook"},
        )
        assert r_ab_4.status_code == 422

        r_apply_4 = client.post(
            "/api/novels/api_novel_1/editorial/golden-three/apply",
            json={"chapter_number": 4, "new_text": chosen},
        )
        assert r_apply_4.status_code == 422

        # 9. POST apply for chapter 1 succeeds & creates backup
        r_apply = client.post(
            "/api/novels/api_novel_1/editorial/golden-three/apply",
            json={"chapter_number": 1, "new_text": chosen},
        )
        assert r_apply.status_code == 200
        apply_body = r_apply.json()
        assert apply_body["status"] == "ok"
        assert apply_body["applied"]["backup_created"] is True
        assert (novels_root / "api_novel_1" / "chapters" / "chapter_001.bak.json").is_file()
    finally:
        set_workspace(old_ws)
