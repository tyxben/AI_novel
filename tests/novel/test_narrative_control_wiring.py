"""narrative-control 断头路接线回归测试（DebtExtractor / BriefValidator）。

覆盖两条新接通的链路：

1. ``state_writeback_node`` → ``DebtExtractor.extract_from_chapter`` →
   ``ObligationTracker.add_debt``：章后债务自动进账本，幂等（同章重跑不
   重复登记），提取异常降级为非阻塞 warning。
2. ``reviewer_node`` → ``BriefValidator.validate_chapter``：任务书兑现
   缺口以 ``brief_fulfillment`` issue 并入 CritiqueResult（只标问题，
   不重写）。

末尾 ``test_debt_extraction_closed_loop`` 用真图 + ScriptedFakeLLM 跑
3 章小闭环：章后账本非空 → 下章 debt_summary 非空注入 → 伏笔回收时
债务被兑现。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.novel.agents import graph as graph_mod
from src.novel.agents.reviewer import reviewer_node
from src.novel.agents.state_writeback import state_writeback_node
from src.novel.services.debt_extractor import DebtExtractor
from src.novel.services.obligation_tracker import ObligationTracker

from .fake_llm import ScriptedFakeLLM, install_fake_llm


def _no_llm(monkeypatch):
    """让节点内 create_llm_client 抛异常 → 全部走纯规则降级路径。"""

    def _raise(config):
        raise RuntimeError("no llm in test")

    monkeypatch.setattr("src.llm.llm_client.create_llm_client", _raise)


_PROMISE_TEXT = (
    "他握紧拳头，发誓一定要为师父报仇雪恨，哪怕付出一切代价。"
    "次日清晨，他收拾行囊，启程赶往青云镇查探当年的真相。"
    "师父临终前留下的谜团始终压在他心头，久久无法释怀。"
) * 3


def _writeback_state(tracker, extractor, chapter: int = 3) -> dict:
    return {
        "current_chapter_text": _PROMISE_TEXT,
        "current_chapter": chapter,
        "characters": [],
        "world_setting": {},
        "obligation_tracker": tracker,
        "debt_extractor": extractor,
        # 无 novel_id/workspace → NovelMemory 跳过，纯内存验证
    }


# ---------------------------------------------------------------------------
# 1. DebtExtractor → state_writeback 接线
# ---------------------------------------------------------------------------


def test_writeback_registers_extracted_debts(monkeypatch):
    """章后写回把规则提取的债务登记进 ObligationTracker。"""
    _no_llm(monkeypatch)
    tracker = ObligationTracker(db=None)
    extractor = DebtExtractor(llm_client=None)  # 纯规则，离线安全

    out = state_writeback_node(_writeback_state(tracker, extractor))

    assert "state_writeback" in out["completed_nodes"]
    assert not out["errors"]
    assert tracker._mem_store, "账本仍为空：DebtExtractor 未接线"
    for debt in tracker._mem_store.values():
        assert debt["source_chapter"] == 3
        assert debt["status"] == "pending"
    # 决策摘要带上新增债务计数
    assert any(
        d.get("data", {}).get("debts_added", 0) > 0
        for d in out["decisions"]
    )
    # 债务进入后，下一章的 Writer 注入摘要有内容
    assert tracker.get_summary_for_writer(4)


def test_writeback_debt_extraction_idempotent(monkeypatch):
    """同章重跑（重写/续跑）不产生重复债务。"""
    _no_llm(monkeypatch)
    tracker = ObligationTracker(db=None)
    extractor = DebtExtractor(llm_client=None)
    state = _writeback_state(tracker, extractor)

    state_writeback_node(state)
    first_count = len(tracker._mem_store)
    assert first_count > 0

    state_writeback_node(state)
    assert len(tracker._mem_store) == first_count, "同章重跑产生了重复债务"


def test_writeback_debt_extraction_failure_degrades(monkeypatch):
    """提取异常不阻断写回主流程，仅记 warning。"""

    class _RaisingExtractor:
        def extract_from_chapter(self, **kwargs):
            raise RuntimeError("boom")

    _no_llm(monkeypatch)
    tracker = ObligationTracker(db=None)

    out = state_writeback_node(_writeback_state(tracker, _RaisingExtractor()))

    assert "state_writeback" in out["completed_nodes"]
    assert not out["errors"], "债务提取失败不应计入 errors"
    assert not tracker._mem_store
    assert any(
        d.get("data", {}).get("debts_added") == 0 for d in out["decisions"]
    )


def test_get_debts_by_source_mem_backend():
    """ObligationTracker.get_debts_by_source 内存后端按来源章节过滤（含非 pending）。"""
    tracker = ObligationTracker(db=None)
    tracker.add_debt("d1", 2, "pay_within_3", "甲债")
    tracker.add_debt("d2", 2, "must_pay_next", "乙债")
    tracker.add_debt("d3", 5, "pay_within_3", "丙债")
    tracker.mark_debt_fulfilled("d1", 3)

    debts = tracker.get_debts_by_source(2)
    assert {d["debt_id"] for d in debts} == {"d1", "d2"}  # fulfilled 也要返回
    assert tracker.get_debts_by_source(9) == []


# ---------------------------------------------------------------------------
# 2. BriefValidator → reviewer_node 接线
# ---------------------------------------------------------------------------


class _StubValidator:
    """记录调用并返回固定报告的 BriefValidator 替身。"""

    def __init__(self, report: dict):
        self.report = report
        self.calls: list[dict] = []

    def validate_chapter(self, chapter_text, chapter_brief, chapter_number=1):
        self.calls.append({
            "chapter_text": chapter_text,
            "chapter_brief": chapter_brief,
            "chapter_number": chapter_number,
        })
        return self.report


def _reviewer_state(**overrides) -> dict:
    state = {
        "current_chapter_text": "主角走进大殿，众人屏息。" * 40,
        "current_chapter": 5,
        "current_chapter_outline": {
            "title": "大殿对峙",
            "goal": "推进冲突",
            "chapter_brief": {
                "main_conflict": "主角与反派首次对决",
                "payoff": "获得秘籍",
            },
        },
        "current_chapter_brief": {
            "main_conflict": "主角与反派首次对决",
            "payoff": "获得秘籍",
        },
        "characters": [],
        "chapters": [],
        "config": {},
    }
    state.update(overrides)
    return state


def test_reviewer_node_merges_brief_violations(monkeypatch):
    """任务书未兑现项以 brief_fulfillment issue 并入审稿报告。"""
    _no_llm(monkeypatch)
    validator = _StubValidator({
        "chapter_number": 5,
        "overall_pass": False,
        "pass_rate": 0.5,
        "item_results": [
            {
                "item_name": "main_conflict",
                "expected": "主角与反派首次对决",
                "fulfilled": False,
                "evidence": "",
                "reason": "正文中未见对决场面",
            },
            {
                "item_name": "payoff",
                "expected": "获得秘籍",
                "fulfilled": True,
                "evidence": "他接过秘籍",
                "reason": "已兑现",
            },
        ],
        "unfulfilled_items": ["main_conflict"],
        "suggested_debts": [{"type": "must_pay_next", "description": "补对决"}],
    })

    out = reviewer_node(_reviewer_state(brief_validator=validator))

    assert len(validator.calls) == 1
    assert validator.calls[0]["chapter_number"] == 5

    payload = out["current_chapter_quality"]
    brief_issues = [
        i for i in payload["issues"] if i["type"] == "brief_fulfillment"
    ]
    assert len(brief_issues) == 1, "已兑现项不应标问题"
    assert brief_issues[0]["severity"] == "high"  # main_conflict → high
    assert "主角与反派首次对决" in brief_issues[0]["reason"]
    assert payload["brief_fulfillment"]["pass_rate"] == 0.5
    assert any(
        d.get("step") == "brief_validation" for d in out["decisions"]
    )


def test_reviewer_node_skips_brief_validation_when_unavailable(monkeypatch):
    """无 validator / 无 LLM / 任务书为空时跳过，不影响审稿主流程。"""
    _no_llm(monkeypatch)
    spy = _StubValidator({"overall_pass": False, "item_results": []})

    # 任务书为空 → 不调用 validator
    out = reviewer_node(_reviewer_state(
        brief_validator=spy,
        current_chapter_brief={},
        current_chapter_outline={"title": "t"},
    ))
    assert spy.calls == []
    assert out["current_chapter_quality"]["brief_fulfillment"] is None

    # 既无 state 注入的 validator，LLM 也不可用 → 安静跳过
    out2 = reviewer_node(_reviewer_state())
    assert "reviewer" in out2["completed_nodes"]
    assert out2["current_chapter_quality"]["brief_fulfillment"] is None


# ---------------------------------------------------------------------------
# 3. 闭环：3 章真图 + ScriptedFakeLLM
# ---------------------------------------------------------------------------

_DEBT_SENTENCE = "他必须做出抉择，是进是退，都将改写此后的命数。"


class _DebtLoopFakeLLM(ScriptedFakeLLM):
    """每个场景末尾追加一句确定性的承诺句（规则提取必然命中），
    第 2 章起 state_extraction 上报与之匹配的伏笔回收。"""

    def _scene_text(self, system: str) -> str:
        text = super()._scene_text(system)
        m = re.search(r"创作第\s*(\d+)\s*章「[^」]*」中的第\s*(\d+)\s*个场景", system)
        ch, sc = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        # 逐章逐场唯一前缀：避免章内段去重误删；承诺部分恒定 → 每章 1 条债务
        return text + f"\n\n第{ch}章第{sc}场将近尾声，{_DEBT_SENTENCE}"

    def _state_extraction(self, user: str) -> dict:
        data = super()._state_extraction(user)
        m = re.search(r"第\s*(\d+)\s*章正文", user)
        ch = int(m.group(1)) if m else 1
        if ch >= 2:
            data["foreshadowing_collected"] = [
                {"description": "他必须做出抉择，是进是退，都将改写此后的命数终于落定"},
            ]
        return data


@pytest.mark.no_stub_pa_outline
def test_debt_extraction_closed_loop(tmp_path: Path, monkeypatch):
    """3 章闭环：章后账本非空 → 下章 debt_summary 非空注入 → 回收兑现。"""
    if not graph_mod.is_langgraph_available():
        pytest.skip("langgraph 未安装")

    from src.novel.config import NovelConfig
    from src.novel.pipeline import NovelPipeline

    install_fake_llm(_DebtLoopFakeLLM(), monkeypatch)

    tracker = ObligationTracker(db=None)
    summary_calls: dict[int, str] = {}
    _orig_summary = tracker.get_summary_for_writer

    def _recording_summary(chapter_num: int, max_tokens: int = 1000) -> str:
        result = _orig_summary(chapter_num, max_tokens)
        summary_calls[chapter_num] = result
        return result

    monkeypatch.setattr(
        tracker, "get_summary_for_writer", _recording_summary
    )
    monkeypatch.setattr(
        NovelPipeline, "_init_obligation_tracker", lambda self: tracker
    )

    ws = tmp_path / "workspace"
    ws.mkdir()
    pipeline = NovelPipeline(config=NovelConfig(), workspace=str(ws))

    # 7500 / 2500 = 3 章
    created = pipeline.create_novel(
        genre="玄幻", theme="少年携上古遗宝逆天改命", target_words=7_500,
    )
    assert created["total_chapters"] == 3

    gen = pipeline.generate_chapters(created["project_path"], silent=True)
    assert gen["chapters_generated"] == [1, 2, 3], gen["errors"]

    # 1) 章后账本非空：DebtExtractor 规则命中承诺句，每章登记 1 条
    by_source = {}
    for d in tracker._mem_store.values():
        assert "必须做出抉择" in d["description"]
        by_source.setdefault(d["source_chapter"], []).append(d)
    assert set(by_source) == {1, 2, 3}, f"债务来源章节异常: {sorted(by_source)}"

    # 2) 下章 debt_summary 非空注入（pipeline 在 ch2/ch3 生成前取过摘要）
    assert summary_calls.get(2), "第2章 debt_summary 为空：账本数据未流入 Writer"
    assert summary_calls.get(3), "第3章 debt_summary 为空"
    assert "叙事债务" in summary_calls[2]

    # 3) 伏笔回收 → 债务兑现（ch2 写回时匹配 ch1 的债务）
    fulfilled = [
        d for d in tracker._mem_store.values() if d["status"] == "fulfilled"
    ]
    assert fulfilled, "伏笔回收未兑现任何债务"
    assert any(d["source_chapter"] == 1 for d in fulfilled)
