"""Offline unit & API tests for v4.9:
1. Narrative Debt Auto-Reconciler (debt_reconciler.py + state_writeback.py + narrative_routes.py)
2. Inline Passage AI Rewriter Sync + SSE Streaming (inline_rewriter.py + novel_routes.py)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.api.helpers import configure_task_queue, set_workspace
from src.novel.services.debt_reconciler import (
    _is_negated,
    _load_novel_chapters,
    reconcile_chapter_debts,
    reconcile_novel_debts,
)
from src.novel.services.inline_rewriter import (
    INLINE_REWRITE_MODES,
    OFFLINE_FALLBACK_NOTICE,
    _clean_llm_output,
    inline_rewrite_passage,
    stream_inline_rewrite_passage,
)
from src.novel.services.obligation_tracker import ObligationTracker
from src.novel.storage.structured_db import StructuredDB
from src.utils.api_keys import clear_thread_keys, get_thread_keys


# ---------------------------------------------------------------------------
# Fixtures & Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _workspace(tmp_path: Path):
    set_workspace(str(tmp_path))
    clear_thread_keys()
    yield tmp_path
    clear_thread_keys()
    set_workspace("workspace")


@pytest.fixture()
def api_client():
    db = MagicMock()
    db.get_task = MagicMock(return_value=None)
    ex = MagicMock()
    configure_task_queue(db, ex)
    from src.api.app import create_app

    return TestClient(create_app())


@dataclass
class _FakeResp:
    content: str
    model: str = "fake-model"


class _FakeLLM:
    def __init__(self, reply: str, stream_chunks: list[str] | None = None):
        self.reply = reply
        self.stream_chunks = stream_chunks
        self.calls: list[list[dict[str, str]]] = []

    def chat(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
        self.calls.append(messages)
        return _FakeResp(content=self.reply)


class _FakeStreamingLLM(_FakeLLM):
    def chat_stream(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
        self.calls.append(messages)
        for ch in self.stream_chunks or [self.reply]:
            yield ch


def _create_novel_project(
    workspace: Path,
    novel_id: str = "novel_v49_test",
    chapters: dict[int, str] | None = None,
    with_audit_file: bool = False,
) -> Path:
    novel_dir = workspace / "novels" / novel_id
    chapters_dir = novel_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    chs = chapters or {
        1: "第一章开头。林砚发现陈家旧账本里藏着虚假单据，发誓要查清真相。",
        2: "第二章过渡。林砚在城南茶馆打探消息，暂未动身。",
    }
    outline_chs = [
        {
            "chapter_number": num,
            "title": f"第{num}章",
            "summary": f"第{num}章概要",
        }
        for num in sorted(chs)
    ]

    novel_data = {
        "title": "雾城审计录",
        "genre": "悬疑现实",
        "style_name": "冷峻写实",
        "status": "generating",
        "current_chapter": max(chs),
        "target_words": 80000,
        "outline": {"chapters": outline_chs},
        "characters": [{"name": "林砚", "role": "主角"}],
        "world_setting": {"name": "雾城"},
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    for num, text in chs.items():
        ch_json = {
            "chapter_number": num,
            "title": f"第{num}章",
            "full_text": text,
            "word_count": len(text),
        }
        (chapters_dir / f"chapter_{num:03d}.json").write_text(
            json.dumps(ch_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (chapters_dir / f"chapter_{num:03d}.txt").write_text(text, encoding="utf-8")

    if with_audit_file:
        (novel_dir / "volume_health_audit.json").write_text(
            json.dumps({"status": "ok", "chapters": len(chs)}), encoding="utf-8"
        )

    return novel_dir


def _parse_sse(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        ev_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            events.append({"event": ev_name, "data": json.loads("\n".join(data_lines))})
    return events


# ===========================================================================
# Part 1: Narrative Debt Auto-Reconciler Tests
# ===========================================================================


class TestReconcileChapterDebts:
    def test_step_a_deduplicates_normalized_debts_keeping_earliest(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            debt_id="d_early",
            source_chapter=1,
            debt_type="pay_within_3",
            description="[debt] 核对陈家旧账本的虚假单据！",
            urgency_level="normal",
        )
        # Later duplicate with higher urgency and different punctuation/prefix
        tracker.add_debt(
            debt_id="d_dup",
            source_chapter=2,
            debt_type="must_pay_next",
            description="核对陈家旧账本的虚假单据",
            urgency_level="critical",
        )

        res = reconcile_chapter_debts(
            tracker,
            chapter_number=3,
            chapter_text="林砚今天在公寓里喝茶看报纸，什么也没干。",
        )

        assert res["checked"] == 2
        assert res["abandoned"] == 1
        assert res["fulfilled"] == 0
        assert res["mode"] == "rule"
        assert tracker._mem_store["d_early"]["status"] == "pending"
        assert tracker._mem_store["d_dup"]["status"] == "abandoned"
        assert tracker._mem_store["d_dup"]["fulfillment_note"] == "重复叙事债自动去重归档"

    def test_step_c_lexical_fulfillment_and_non_false_positive(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            debt_id="d_ledger",
            source_chapter=1,
            debt_type="pay_within_3",
            description="主角必须核对陈家旧账本上的虚假单据并移交审计科",
        )
        tracker.add_debt(
            debt_id="d_unrelated",
            source_chapter=1,
            debt_type="pay_within_3",
            description="前往北境雪山寻找失落的玄冰花",
        )
        tracker.add_debt(
            debt_id="d_no_signal",
            source_chapter=1,
            debt_type="pay_within_3",
            description="追查黑衣人幕后主使的身份",
        )

        chapter_text = (
            "林砚摊开陈家旧账本，逐项核对了上面的虚假单据，随后正式签字并交付给审计科归档。"
            "路上他偶然瞥见一个黑衣人闪过巷口，但并未追上去。"
        )

        res = reconcile_chapter_debts(tracker, chapter_number=2, chapter_text=chapter_text)

        assert res["checked"] == 3
        assert res["fulfilled"] == 1
        assert res["abandoned"] == 0
        assert tracker._mem_store["d_ledger"]["status"] == "fulfilled"
        assert "第2章自动核销" in tracker._mem_store["d_ledger"]["fulfillment_note"]
        assert tracker._mem_store["d_unrelated"]["status"] == "pending"
        assert tracker._mem_store["d_no_signal"]["status"] == "pending"

    def test_step_c_must_pay_next_expires_after_5_chapters_but_long_tail_preserved(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            debt_id="d_short_expired",
            source_chapter=1,
            debt_type="must_pay_next",
            description="立刻回复门卫的盘问",
        )
        tracker.add_debt(
            debt_id="d_short_fresh",
            source_chapter=2,
            debt_type="must_pay_next",
            description="明天清晨找掌柜结清房钱",
        )
        tracker.add_debt(
            debt_id="d_long_tail",
            source_chapter=1,
            debt_type="long_tail_payoff",
            description="揭开十年前雾城沉船案的终极幕后真凶",
        )

        res = reconcile_chapter_debts(
            tracker,
            chapter_number=6,
            chapter_text="林砚在郊外图书馆静静翻阅地方志，思考下一步线索。",
        )

        assert res["abandoned"] == 1
        assert res["fulfilled"] == 0
        assert tracker._mem_store["d_short_expired"]["status"] == "abandoned"
        assert "已跨 5 章自然过期" in tracker._mem_store["d_short_expired"]["fulfillment_note"]
        # source_chapter=2 at chapter 6 => gap 4 (< 5), stays open
        assert tracker._mem_store["d_short_fresh"]["status"] == "pending"
        # long_tail_payoff is NEVER auto-abandoned
        assert tracker._mem_store["d_long_tail"]["status"] == "pending"

    def test_step_b_d1_2b_zero_token_concurrent_fulfillment(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            debt_id="d_resolved_by_d1",
            source_chapter=1,
            debt_type="pay_within_3",
            description="安抚受惊的证人周明情绪",
        )
        tracker.add_debt(
            debt_id="d_still_open",
            source_chapter=1,
            debt_type="long_tail_payoff",
            description="查明失踪的红木印章下落",
        )

        mock_gate = MagicMock()
        mock_gate.evaluate.return_value = (
            {
                "debt_0": {"noul": 0.88},
                "debt_1": {"noul": 0.21},
            },
            42.5,
        )

        res = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text="周明终于冷静下来，轻声道谢后坐上了返家的车。",
            decision_gate=mock_gate,
        )

        assert mock_gate.evaluate.call_count == 1
        _, questions_passed = mock_gate.evaluate.call_args[0]
        assert len(questions_passed) == 2
        assert all(q["type"] == "noul" for q in questions_passed.values())
        assert res["mode"] == "d1"
        assert res["fulfilled"] == 1
        assert tracker._mem_store["d_resolved_by_d1"]["status"] == "fulfilled"
        assert tracker._mem_store["d_still_open"]["status"] == "pending"

    def test_step_b_d1_error_falls_through_safely_to_rule(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            debt_id="d_fallback",
            source_chapter=1,
            debt_type="pay_within_3",
            description="核对旧账本上的虚假单据",
        )

        broken_gate = MagicMock()
        broken_gate.evaluate.side_effect = RuntimeError("d1 server unreachable")

        res = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text="林砚逐页核对旧账本，虚假单据已经全部查清落定。",
            decision_gate=broken_gate,
        )

        assert res["mode"] == "rule"
        assert res["fulfilled"] == 1
        assert tracker._mem_store["d_fallback"]["status"] == "fulfilled"

    def test_p0_1_negation_guard_blocks_false_fulfillment(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            debt_id="d_neg_investigate",
            source_chapter=1,
            debt_type="long_tail_payoff",
            description="查清陈家旧账本的虚假单据真相",
        )
        tracker.add_debt(
            debt_id="d_neg_solve",
            source_chapter=1,
            debt_type="pay_within_3",
            description="解决码头仓库走私纠纷",
        )
        tracker.add_debt(
            debt_id="d_generic_verb",
            source_chapter=1,
            debt_type="pay_within_3",
            description="处理雾城商会契约争议",
        )

        chapter_text = (
            "林砚翻遍了陈家旧账本上的虚假单据，却始终没能查清真相。"
            "码头仓库走私纠纷也悬而未决，问题尚未解决。"
            "雾城商会契约争议方面，对方只是口头答应明天再谈，协议并未正式生效。"
        )
        res = reconcile_chapter_debts(tracker, chapter_number=2, chapter_text=chapter_text)

        assert res["fulfilled"] == 0
        assert tracker._mem_store["d_neg_investigate"]["status"] == "pending"
        assert tracker._mem_store["d_neg_solve"]["status"] == "pending"
        assert tracker._mem_store["d_generic_verb"]["status"] == "pending"
        assert _is_negated("却始终没能查清真相", 5) is True
        assert _is_negated("问题尚未解决", 4) is True
        assert _is_negated("林砚终于查清真相", 4) is False

    def test_p0_1_distant_signal_does_not_fulfill_but_nearby_unnegated_does(self):
        tracker = ObligationTracker(None)
        tracker.add_debt(
            debt_id="d_long_tail_distant",
            source_chapter=1,
            debt_type="long_tail_payoff",
            description="揭开十年前雾城沉船案的幕后真凶",
        )

        filler = "雨声敲打着石板路，街角灯笼在夜风里微微摇晃。" * 75  # > 1500 chars
        chapter_distant = (
            "林砚在档案室里再次提到十年前雾城沉船案的幕后真凶，心头沉重。"
            + filler
            + "回到公寓后，他终于完成了今晚的例行工作汇报。"
        )
        res_distant = reconcile_chapter_debts(
            tracker, chapter_number=2, chapter_text=chapter_distant
        )
        assert res_distant["fulfilled"] == 0
        assert tracker._mem_store["d_long_tail_distant"]["status"] == "pending"

        # Later occurrence in the chapter has un-negated "查清" in the same sentence
        chapter_nearby = (
            "开篇林砚回忆起十年前雾城沉船案，那时毫无头绪。"
            + filler
            + "密室对质结束，林砚终于查清了雾城沉船案的幕后真凶。"
        )
        res_nearby = reconcile_chapter_debts(
            tracker,
            chapter_number=3,
            chapter_text=chapter_nearby,
            allow_long_tail_heuristic=True,
        )
        assert res_nearby["fulfilled"] == 1
        assert tracker._mem_store["d_long_tail_distant"]["status"] == "fulfilled"

    def test_p2_7_load_novel_chapters_prefers_txt_over_json(self, tmp_path: Path):
        novel_dir = _create_novel_project(
            tmp_path,
            novel_id="novel_txt_sot",
            chapters={1: "旧JSON正文", 2: "第二章JSON正文"},
        )
        # Overwrite chapter_001.txt with newer edited text; delete chapter_002.txt to test JSON fallback
        (novel_dir / "chapters" / "chapter_001.txt").write_text(
            "最新手工编辑的TXT正文", encoding="utf-8"
        )
        (novel_dir / "chapters" / "chapter_002.txt").unlink()

        loaded = _load_novel_chapters(novel_dir)
        by_ch = {num: text for num, text, _summary in loaded}
        assert by_ch[1] == "最新手工编辑的TXT正文"
        assert by_ch[2] == "第二章JSON正文"


class TestStateWritebackWiring:
    def test_state_writeback_node_runs_auto_reconciler_non_blocking(self):
        from src.novel.agents.state_writeback import state_writeback_node

        tracker = ObligationTracker(None)
        tracker.add_debt(
            debt_id="d_ch1_audit",
            source_chapter=1,
            debt_type="pay_within_3",
            description="核对陈家旧账本上的虚假单据",
        )

        state = {
            "current_chapter": 2,
            "current_chapter_text": "林砚打开陈家旧账本，核对了所有虚假单据，案件终于查清落定。",
            "characters": [{"name": "林砚", "role": "主角"}],
            "world_setting": {},
            "outline": {"chapters": [{"chapter_number": 2, "title": "查清账本"}]},
            "obligation_tracker": tracker,
        }

        with patch("src.llm.llm_client.create_llm_client", side_effect=RuntimeError("offline")):
            out = state_writeback_node(state)

        assert tracker._mem_store["d_ch1_audit"]["status"] == "fulfilled"
        wb_decisions = [d for d in out["decisions"] if d.get("step") == "state_writeback"]
        assert wb_decisions
        assert wb_decisions[0]["data"]["debts_fulfilled"] >= 1


class TestReconcileNovelDebtsAndAPI:
    def test_reconcile_novel_debts_end_to_end_sqlite(self, tmp_path: Path):
        chapters = {
            1: "第一章：林砚在档案室拿到陈家旧账本，并承诺次日找门卫核实出入记录。",
            2: "第二章：林砚继续调查码头仓库。",
            3: "第三章：林砚逐一核对陈家旧账本里的虚假单据，证据确凿，已全部查清并交付审计科。",
            4: "第四章：暴雨夜，林砚躲避跟踪。",
            5: "第五章：林砚潜入商会旧楼搜集新线索。",
            6: "第六章：林砚复盘整条线索链，静待收网。",
        }
        novel_dir = _create_novel_project(
            tmp_path,
            novel_id="novel_sqlite_rec",
            chapters=chapters,
            with_audit_file=True,
        )
        novel_json_before = (novel_dir / "novel.json").read_text(encoding="utf-8")

        db = StructuredDB(novel_dir / "memory.db")
        try:
            tracker = ObligationTracker(db)
            tracker.add_debt("d_ledger_1", 1, "pay_within_3", "核对陈家旧账本虚假单据并交付审计科")
            tracker.add_debt("d_ledger_dup", 2, "pay_within_3", "[debt] 核对陈家旧账本虚假单据并交付审计科！")
            tracker.add_debt("d_short_1", 1, "must_pay_next", "找门卫核实昨夜出入记录")
            tracker.add_debt("d_long_1", 1, "long_tail_payoff", "揭开十年前沉船案终极真凶")
            # Duplicate created on last chapter (chapter 6) caught by N+1 dedup pass
            tracker.add_debt("d_ch6_a", 6, "pay_within_3", "追查商会旧楼地下室钥匙")
            tracker.add_debt("d_ch6_b", 6, "pay_within_3", "追查商会旧楼地下室钥匙。")
        finally:
            db.close()

        result = reconcile_novel_debts(novel_dir, use_decision_gate=False)

        assert result["status"] == "ok"
        assert result["novel_id"] == "novel_sqlite_rec"
        assert result["chapters_scanned"] == 6
        assert result["total_before"] == 6
        assert result["fulfilled_count"] == 1
        assert result["abandoned_count"] == 3  # d_ledger_dup + d_short_1 + d_ch6_b
        assert result["remaining_open"] == 2  # d_long_1 + d_ch6_a
        assert result["mode"] == "rule"
        assert len(result["reconciled_items"]) == 4

        # novel.json MUST NOT be mutated
        assert (novel_dir / "novel.json").read_text(encoding="utf-8") == novel_json_before

        # Verify SQLite persisted state directly
        db2 = StructuredDB(novel_dir / "memory.db")
        try:
            by_id = {d["debt_id"]: d for d in db2.query_debts()}
            assert by_id["d_ledger_1"]["status"] == "fulfilled"
            assert by_id["d_ledger_dup"]["status"] == "abandoned"
            assert by_id["d_short_1"]["status"] == "abandoned"
            assert by_id["d_long_1"]["status"] == "pending"
            assert by_id["d_ch6_a"]["status"] == "pending"
            assert by_id["d_ch6_b"]["status"] == "abandoned"
        finally:
            db2.close()

    def test_api_reconcile_debts_endpoint(self, tmp_path: Path, api_client: TestClient):
        novel_dir = _create_novel_project(
            tmp_path,
            novel_id="novel_api_rec",
            chapters={
                1: "第一章：需要查清失踪账簿下落。",
                2: "第二章：林砚终于查清了失踪账簿的下落，将证据交付归案。",
            },
        )
        db = StructuredDB(novel_dir / "memory.db")
        try:
            ObligationTracker(db).add_debt("d_api_1", 1, "must_pay_next", "查清失踪账簿下落")
        finally:
            db.close()

        # Works with default empty POST body
        resp = api_client.post("/api/novels/novel_api_rec/narrative/reconcile-debts")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["novel_id"] == "novel_api_rec"
        assert body["total_before"] == 1
        assert body["fulfilled_count"] == 1
        assert body["remaining_open"] == 0

        # Missing novel -> 404
        resp_404 = api_client.post(
            "/api/novels/novel_does_not_exist/narrative/reconcile-debts",
            json={"use_decision_gate": False},
        )
        assert resp_404.status_code == 404

    def test_p2_6_reconcile_debts_does_not_double_probe_decision_gate(
        self, tmp_path: Path, api_client: TestClient
    ):
        _create_novel_project(
            tmp_path,
            novel_id="novel_single_probe",
            chapters={1: "第一章内容。", 2: "第二章内容。"},
        )
        with patch(
            "src.novel.services.decision_gate.load_configured_decision_gate",
            return_value=None,
        ) as mock_loader:
            resp = api_client.post(
                "/api/novels/novel_single_probe/narrative/reconcile-debts",
                json={"use_decision_gate": True},
            )
        assert resp.status_code == 200
        assert mock_loader.call_count == 1


# ===========================================================================
# Part 2: Inline Passage AI Rewriter + SSE Streaming Tests
# ===========================================================================


class TestInlineRewriterService:
    def test_offline_fallback_polishes_ai_tics_and_telegraph_lines(self, monkeypatch):
        # Ensure no API keys in environment
        for env_key in (
            "GEMINI_API_KEY", "DEEPSEEK_API_KEY", "SILICONFLOW_API_KEY",
            "OPENAI_API_KEY", "MOONSHOT_API_KEY", "KIMI_CODING_API_KEY",
            "MINIMAX_API_KEY", "ZHIPU_API_KEY",
        ):
            monkeypatch.delenv(env_key, raising=False)

        ai_text = (
            "他眼中不是恐惧，而是彻底的冷漠。\n"
            "空气里没有暖意，只有刺骨的寒气。\n"
            "他并未抬头。\n"
            "他未曾开口。\n"
            "窗外下着雨,街灯昏黄..."
        )
        res = inline_rewrite_passage(ai_text, mode="deai")

        assert res["status"] == "ok"
        assert res["mode"] == "deai"
        assert res["mode_label"] == INLINE_REWRITE_MODES["deai"]
        assert res["generation_mode"] == "offline_rule"
        assert res["notice"] == OFFLINE_FALLBACK_NOTICE
        assert res["original_text"] == ai_text
        rewritten = res["rewritten_text"]
        assert "不是恐惧，而是" not in rewritten
        assert "没有暖意，只有" not in rewritten
        assert "并未" not in rewritten
        assert "未曾" not in rewritten
        assert "，" in rewritten
        assert "……" in rewritten
        assert res["diff_stats"] == {
            "original_chars": len(ai_text),
            "rewritten_chars": len(rewritten),
            "delta_chars": len(rewritten) - len(ai_text),
        }

    def test_mocked_llm_rewrite_strips_fences_and_prefix_and_uses_context(self):
        chapter_text = (
            "前文铺垫：林砚推开沉重的铁门，走廊尽头飘来潮湿的铁锈味。"
            "他盯着桌上的旧账本，沉默片刻。"
            "后文承接：窗外忽然闪过一道车灯光束，映亮了半面墙。"
        )
        selected = "他盯着桌上的旧账本，沉默片刻。"
        fake_llm = _FakeLLM("```markdown\n修改后：林砚指腹缓缓摩挲过泛黄的账页，眼底一片冷寂。\n```")

        res = inline_rewrite_passage(
            selected,
            mode="expand",
            chapter_text=chapter_text,
            genre="悬疑现实",
            style_name="冷峻写实",
            llm_client=fake_llm,
        )

        assert res["generation_mode"] == "llm"
        assert res["notice"] == ""
        assert res["rewritten_text"] == "林砚指腹缓缓摩挲过泛黄的账页，眼底一片冷寂。"
        assert len(fake_llm.calls) == 1
        user_msg = fake_llm.calls[0][1]["content"]
        assert "前文铺垫" in user_msg
        assert "后文承接" in user_msg
        assert "悬疑现实" in user_msg

    def test_validation_errors(self):
        with pytest.raises(ValueError, match="过短"):
            inline_rewrite_passage("太短", mode="deai")

        with pytest.raises(ValueError, match="过长"):
            inline_rewrite_passage("字" * 4001, mode="deai")

        with pytest.raises(ValueError, match="不支持的改写模式"):
            inline_rewrite_passage("这是一段长度足够的正文内容。", mode="unknown_mode")

        with pytest.raises(ValueError, match="custom"):
            inline_rewrite_passage("这是一段长度足够的正文内容。", mode="custom", instruction="   ")

        with pytest.raises(ValueError, match="改写指令过长"):
            inline_rewrite_passage("这是一段长度足够的正文内容。", mode="custom", instruction="改" * 501)

    def test_stream_inline_rewrite_with_streaming_llm(self):
        fake_stream_llm = _FakeStreamingLLM(
            reply="",
            stream_chunks=["修改后：", "雨点砸在窗棂上，", "林砚合上账本，起身走向门外。"],
        )
        events = list(
            stream_inline_rewrite_passage(
                "下雨了，林砚合上账本走出去。",
                mode="intensify",
                llm_client=fake_stream_llm,
            )
        )

        assert events[0]["event"] == "meta"
        assert events[0]["data"]["mode"] == "intensify"
        assert events[0]["data"]["generation_mode"] == "llm"
        chunk_events = [e for e in events if e["event"] == "chunk"]
        assert len(chunk_events) == 3
        assert events[-1]["event"] == "done"
        done = events[-1]["data"]
        assert done["generation_mode"] == "llm"
        assert done["rewritten_text"] == "雨点砸在窗棂上，林砚合上账本，起身走向门外。"

    def test_p1_3_clean_llm_output_strips_unclosed_and_uppercase_think(self):
        assert _clean_llm_output("林砚合上账本。<think>未闭合的思考尾巴...") == "林砚合上账本。"
        assert _clean_llm_output("<THINK>全是未闭合思考") == ""
        assert (
            _clean_llm_output("前置思考</THINK>中间思考</think>最终改写正文。")
            == "最终改写正文。"
        )
        assert (
            _clean_llm_output("杂乱思考</THINK>修改后：窗外雨势渐大。")
            == "窗外雨势渐大。"
        )

    def test_p1_4_mid_stream_failure_does_not_append_offline_chunks(self):
        class _FailingStreamLLM:
            def chat_stream(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
                yield "断掉的前半句"
                raise RuntimeError("network reset mid-stream")

        events = list(
            stream_inline_rewrite_passage(
                "他脸上不是恐惧，而是冷漠。",
                mode="deai",
                llm_client=_FailingStreamLLM(),
            )
        )
        assert events[0]["event"] == "meta"
        assert events[0]["data"]["generation_mode"] == "llm"
        chunk_events = [e for e in events if e["event"] == "chunk"]
        # Only the partial LLM chunk emitted before failure; NO offline chunks appended
        assert [e["data"]["delta"] for e in chunk_events] == ["断掉的前半句"]
        assert events[-1]["event"] == "done"
        done = events[-1]["data"]
        assert done["generation_mode"] == "offline_fallback"
        assert "大模型调用失败" in done["notice"]
        assert "network reset mid-stream" in done["notice"]
        assert done["notice"] != OFFLINE_FALLBACK_NOTICE
        assert "断掉的前半句" not in done["rewritten_text"]
        assert "不是恐惧，而是" not in done["rewritten_text"]


class TestInlineRewriteEndpoints:
    def test_sync_inline_rewrite_endpoint_and_key_cleanup(
        self, tmp_path: Path, api_client: TestClient, monkeypatch
    ):
        for env_key in (
            "GEMINI_API_KEY", "DEEPSEEK_API_KEY", "SILICONFLOW_API_KEY",
            "OPENAI_API_KEY", "MOONSHOT_API_KEY", "KIMI_CODING_API_KEY",
            "MINIMAX_API_KEY", "ZHIPU_API_KEY",
        ):
            monkeypatch.delenv(env_key, raising=False)

        _create_novel_project(
            tmp_path,
            novel_id="novel_rw_sync",
            chapters={1: "前文。他脸上不是害怕，而是冷静。后文。"},
        )

        resp = api_client.post(
            "/api/novels/novel_rw_sync/chapters/1/inline-rewrite",
            json={
                "selected_text": "他脸上不是害怕，而是冷静。",
                "mode": "deai",
            },
            headers={"X-Api-Keys": json.dumps({"OPENAI_API_KEY": ""})},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["generation_mode"] == "offline_rule"
        assert "不是害怕，而是" not in body["rewritten_text"]
        assert get_thread_keys() == {}

    def test_stream_inline_rewrite_sse_endpoint_offline_and_mocked_llm(
        self, tmp_path: Path, api_client: TestClient, monkeypatch
    ):
        for env_key in (
            "GEMINI_API_KEY", "DEEPSEEK_API_KEY", "SILICONFLOW_API_KEY",
            "OPENAI_API_KEY", "MOONSHOT_API_KEY", "KIMI_CODING_API_KEY",
            "MINIMAX_API_KEY", "ZHIPU_API_KEY",
        ):
            monkeypatch.delenv(env_key, raising=False)

        _create_novel_project(
            tmp_path,
            novel_id="novel_rw_sse",
            chapters={1: "雨夜里，林砚并未退缩，眼中没有慌乱，只有沉着。"},
        )

        # 1. Offline rule SSE stream
        resp = api_client.post(
            "/api/novels/novel_rw_sse/chapters/1/inline-rewrite/stream",
            json={
                "selected_text": "雨夜里，林砚并未退缩，眼中没有慌乱，只有沉着。",
                "mode": "deai",
            },
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        assert resp.headers.get("cache-control") == "no-cache"
        assert resp.headers.get("x-accel-buffering") == "no"

        events = _parse_sse(resp.text)
        ev_names = [e["event"] for e in events]
        assert ev_names[0] == "meta"
        assert events[0]["data"]["generation_mode"] == "offline_rule"
        assert "chunk" in ev_names
        assert ev_names[-1] == "done"

        done_data = events[-1]["data"]
        assert done_data["status"] == "ok"
        assert done_data["generation_mode"] == "offline_rule"
        assert done_data["notice"] == OFFLINE_FALLBACK_NOTICE
        assert "没有慌乱，只有" not in done_data["rewritten_text"]
        assert get_thread_keys() == {}

        # 2. Mocked LLM SSE stream + X-Api-Keys isolation
        fake_llm = _FakeStreamingLLM(
            reply="",
            stream_chunks=["雨幕斜扫过檐角，", "林砚稳住呼吸，目光沉静地迎了上去。"],
        )
        with patch(
            "src.novel.services.inline_rewriter.create_llm_client",
            return_value=fake_llm,
        ):
            resp2 = api_client.post(
                "/api/novels/novel_rw_sse/chapters/1/inline-rewrite/stream",
                json={
                    "selected_text": "雨夜里，林砚并未退缩，眼中没有慌乱，只有沉着。",
                    "mode": "custom",
                    "instruction": "增加雨夜环境细节",
                },
                headers={"X-Api-Keys": json.dumps({"DEEPSEEK_API_KEY": "sk-test-key"})},
            )

        assert resp2.status_code == 200
        events2 = _parse_sse(resp2.text)
        assert events2[0]["event"] == "meta"
        assert events2[0]["data"]["generation_mode"] == "llm"
        chunks2 = [e["data"]["delta"] for e in events2 if e["event"] == "chunk"]
        assert "".join(chunks2) == "雨幕斜扫过檐角，林砚稳住呼吸，目光沉静地迎了上去。"
        assert events2[-1]["event"] == "done"
        assert events2[-1]["data"]["generation_mode"] == "llm"
        assert events2[-1]["data"]["rewritten_text"] == "雨幕斜扫过檐角，林砚稳住呼吸，目光沉静地迎了上去。"
        assert get_thread_keys() == {}

    def test_inline_rewrite_error_codes(self, tmp_path: Path, api_client: TestClient):
        _create_novel_project(
            tmp_path,
            novel_id="novel_rw_err",
            chapters={1: "第一章正文内容足够长，供测试使用。"},
        )

        # Missing chapter -> 404 (both sync and stream)
        r_404_sync = api_client.post(
            "/api/novels/novel_rw_err/chapters/99/inline-rewrite",
            json={"selected_text": "一段足够长的选中文本内容。", "mode": "deai"},
        )
        assert r_404_sync.status_code == 404

        r_404_stream = api_client.post(
            "/api/novels/novel_rw_err/chapters/99/inline-rewrite/stream",
            json={"selected_text": "一段足够长的选中文本内容。", "mode": "deai"},
        )
        assert r_404_stream.status_code == 404

        # Invalid mode -> 422 (Pydantic Literal validation)
        r_422 = api_client.post(
            "/api/novels/novel_rw_err/chapters/1/inline-rewrite",
            json={"selected_text": "一段足够长的选中文本内容。", "mode": "bogus"},
        )
        assert r_422.status_code == 422

        # Missing instruction for custom mode -> 400
        r_400_custom = api_client.post(
            "/api/novels/novel_rw_err/chapters/1/inline-rewrite/stream",
            json={"selected_text": "一段足够长的选中文本内容。", "mode": "custom", "instruction": ""},
        )
        assert r_400_custom.status_code == 400

        # Too-short selected_text -> 400
        r_400_short = api_client.post(
            "/api/novels/novel_rw_err/chapters/1/inline-rewrite",
            json={"selected_text": "短", "mode": "deai"},
        )
        assert r_400_short.status_code == 400

        # P2-1: chapter_num < 1 -> 400 (sync & stream)
        r_400_ch0_sync = api_client.post(
            "/api/novels/novel_rw_err/chapters/0/inline-rewrite",
            json={"selected_text": "一段足够长的选中文本内容。", "mode": "deai"},
        )
        assert r_400_ch0_sync.status_code == 400
        assert "chapter_num" in r_400_ch0_sync.json()["detail"]

        r_400_ch0_stream = api_client.post(
            "/api/novels/novel_rw_err/chapters/0/inline-rewrite/stream",
            json={"selected_text": "一段足够长的选中文本内容。", "mode": "deai"},
        )
        assert r_400_ch0_stream.status_code == 400

        # P2-2: whitespace-padded > 4200 char selected_text -> 400
        padded_payload = (" " * 4205) + "一段足够长的选中文本内容。"
        r_400_padded = api_client.post(
            "/api/novels/novel_rw_err/chapters/1/inline-rewrite",
            json={"selected_text": padded_payload, "mode": "deai"},
        )
        assert r_400_padded.status_code == 400

    def test_p1_1_sse_error_event_includes_error_and_message_and_p2_4_context_guard(
        self, tmp_path: Path, api_client: TestClient
    ):
        _create_novel_project(
            tmp_path,
            novel_id="novel_rw_sse_err",
            chapters={1: "敏感前文内容。目标改写段落内容。敏感后文内容。"},
        )

        # P1-1: SSE error event emits both `error` and `message`
        def _boom(*_args, **_kwargs):
            yield {"event": "meta", "data": {"mode": "deai", "generation_mode": "llm"}}
            raise RuntimeError("upstream boom")

        with patch(
            "src.novel.services.inline_rewriter.stream_inline_rewrite_passage",
            side_effect=_boom,
        ):
            resp = api_client.post(
                "/api/novels/novel_rw_sse_err/chapters/1/inline-rewrite/stream",
                json={"selected_text": "目标改写段落内容。", "mode": "deai"},
            )
        assert resp.status_code == 200
        events = _parse_sse(resp.text)
        err_events = [e for e in events if e["event"] == "error"]
        assert len(err_events) == 1
        assert err_events[0]["data"]["error"] == "upstream boom"
        assert err_events[0]["data"]["message"] == "upstream boom"

        # P2-4: when caller passes before_context, chapter_text is NOT auto-extracted for after_context
        captured_kwargs: dict[str, Any] = {}

        def _capture_sync(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return {
                "status": "ok",
                "mode": "deai",
                "mode_label": INLINE_REWRITE_MODES["deai"],
                "original_text": args[0],
                "rewritten_text": args[0],
                "generation_mode": "offline_rule",
                "diff_stats": {"original_chars": len(args[0]), "rewritten_chars": len(args[0]), "delta_chars": 0},
                "notice": "",
            }

        with patch(
            "src.novel.services.inline_rewriter.inline_rewrite_passage",
            side_effect=_capture_sync,
        ):
            resp_ctx = api_client.post(
                "/api/novels/novel_rw_sse_err/chapters/1/inline-rewrite",
                json={
                    "selected_text": "目标改写段落内容。",
                    "mode": "deai",
                    "before_context": "自定义上文",
                    "after_context": "",
                },
            )
        assert resp_ctx.status_code == 200
        assert captured_kwargs["chapter_text"] == ""
