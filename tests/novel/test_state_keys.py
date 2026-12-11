"""NovelState 声明完整性回归测试（Phase B2）。

B1 实测发现：langgraph 1.2.11 对 TypedDict 未声明的 state key **静默丢弃**。
pipeline 在 ``graph.invoke`` 前往 state 写入的
``chapters_text`` / ``novel_data`` / ``continuity_brief`` /
``current_chapter_brief`` / ``volume_progress`` / ``scale_profile`` /
``obligation_tracker`` / ``brief_validator`` / ``debt_extractor``
此前均未在 ``NovelState`` 声明，导致真图路径下：

- ChapterPlanner 的 ``chapters_text`` 前章正文主通道静默失效；
- Writer/Planner 的 ``continuity_brief`` 注入失效；
- StateWriteback 拿不到 ``obligation_tracker``，debt 兑现恒为 0。

本模块两条测试：
1. ``test_pipeline_injected_keys_survive_real_graph`` —— 纯图层验证：
   真实 StateGraph + spy 节点，断言注入 key 在每个节点内可见且
   invoke 结果中保留。
2. ``test_debt_fulfillment_wiring_restored`` —— 端到端验证：真图 +
   ScriptedFakeLLM 跑 2 章，预置债务 + fake 提取上报兑现，断言
   StateWriteback 真的把债务标记为 fulfilled（修复前恒为 0）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.novel.agents import graph as graph_mod
from src.novel.config import NovelConfig
from src.novel.pipeline import NovelPipeline

from .fake_llm import ScriptedFakeLLM, install_fake_llm

pytestmark = [pytest.mark.no_stub_pa_outline]

# pipeline._assemble_chapter_context / _prepare_generation_state 在
# graph.invoke 前注入、且图内节点（chapter_planner / writer /
# state_writeback）实际读取的 key。修复前全部未声明。
INJECTED_KEYS = (
    "chapters_text",
    "novel_data",
    "continuity_brief",
    "current_chapter_brief",
    "volume_progress",
    "scale_profile",
    "beat_constraints",
    "replan_counts",
    "replan_feedback",
    "outline_level_issues",
    "current_beat_sheet",
    "previous_handoff",
    "recent_beat_signatures",
    "writing_mode",
    "line_edit_count",
    "line_edit_feedback",
    "review_route",
    "best_draft_snapshot",
    "committed_extract",
    "story_arcs",
    "obligation_tracker",
    "brief_validator",
    "debt_extractor",
)

_REAL_GRAPH_NODE_NAMES = (
    "chapter_planner",
    "writer",
    "post_writer",
    "reviewer",
    "state_writeback",
)


def _require_langgraph() -> None:
    if not graph_mod.is_langgraph_available():
        pytest.skip("langgraph 未安装：fallback 路径不做 key 过滤，无此回归")


# ---------------------------------------------------------------------------
# 1. 图层 key 保留验证（无 LLM，spy 节点）
# ---------------------------------------------------------------------------


def test_pipeline_injected_keys_survive_real_graph(monkeypatch):
    """真实 StateGraph：注入 key 对每个节点可见，且 invoke 结果不丢 key。"""
    _require_langgraph()

    seen_by_node: dict[str, set[str]] = {}

    def _make_spy(name: str):
        def _fn(state: dict) -> dict:
            seen_by_node[name] = set(state.keys())
            return {"completed_nodes": [name]}

        return _fn

    nodes = {name: _make_spy(name) for name in _REAL_GRAPH_NODE_NAMES}
    # _get_node_functions 还要求这两个 legacy key 存在
    nodes["world_builder"] = _make_spy("world_builder")
    nodes["character_designer"] = _make_spy("character_designer")
    monkeypatch.setattr(graph_mod, "_get_node_functions", lambda: nodes)

    graph = graph_mod.build_chapter_graph()

    sentinel = object()
    initial_state = {
        "novel_id": "novel_test",
        "workspace": "/tmp",
        "current_chapter": 1,
        # 注入 key：值形态对齐 pipeline 实际写入
        "chapters_text": {1: "前章正文"},
        "novel_data": {"characters": []},
        "continuity_brief": "连续性摘要",
        "current_chapter_brief": {"main_conflict": "冲突"},
        "volume_progress": {"progress_health": "ok"},
        "scale_profile": {"tier": "short"},
        "beat_constraints": {"forbidden_beats": ["当众打脸"], "overused_beats": []},
        "replan_counts": {},
        "replan_feedback": [],
        "outline_level_issues": [],
        "current_beat_sheet": {"chapter_number": 1, "beats": []},
        "previous_handoff": {"chapter_number": 1, "end_location": "青石巷"},
        "recent_beat_signatures": [{"chapter_number": 1, "setting_type": "室内"}],
        "writing_mode": "continuous",
        "line_edit_count": 0,
        "line_edit_feedback": [],
        "review_route": "commit",
        "best_draft_snapshot": None,
        "committed_extract": None,
        "story_arcs": [{"arc_id": "a1", "name": "主弧"}],
        "obligation_tracker": sentinel,
        "brief_validator": sentinel,
        "debt_extractor": sentinel,
    }
    result = graph.invoke(initial_state)

    # 每个真实节点都应当看到这些 key（修复前：langgraph 静默丢弃，节点内不可见）
    for node_name in _REAL_GRAPH_NODE_NAMES:
        visible = seen_by_node.get(node_name, set())
        for key in INJECTED_KEYS:
            assert key in visible, f"节点 {node_name} 内看不到 state[{key!r}]"

    # invoke 返回值中 key 不丢失、对象身份不变（不可序列化对象原样传递）
    for key in INJECTED_KEYS:
        assert key in result, f"graph.invoke 结果丢失 state[{key!r}]"
    assert result["obligation_tracker"] is sentinel


# ---------------------------------------------------------------------------
# 2. Debt 兑现 wiring 端到端验证（真图 + ScriptedFakeLLM）
# ---------------------------------------------------------------------------

_DEBT_DESC = "青铜古镜的真正来历必须在近期揭晓"


class _DebtCollectingFakeLLM(ScriptedFakeLLM):
    """state_extraction 上报一条与预置债务匹配的 foreshadowing_collected。"""

    def _state_extraction(self, user: str) -> dict:
        data = super()._state_extraction(user)
        data["foreshadowing_collected"] = [
            {"description": _DEBT_DESC, "original_chapter": 1},
        ]
        return data


@pytest.fixture
def debt_pipeline(tmp_path: Path) -> NovelPipeline:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return NovelPipeline(config=NovelConfig(), workspace=str(ws))


def test_debt_fulfillment_wiring_restored(debt_pipeline: NovelPipeline, monkeypatch):
    """真图路径下 StateWriteback 能拿到 obligation_tracker 并完成债务兑现。

    修复前 langgraph 丢弃未声明的 ``obligation_tracker`` key，
    ``_mark_collected_debts`` 恒拿到 None → debts_fulfilled 恒为 0。
    """
    _require_langgraph()
    install_fake_llm(_DebtCollectingFakeLLM(), monkeypatch)

    from src.novel.services.obligation_tracker import ObligationTracker

    tracker = ObligationTracker(db=None)  # 内存模式，可直读状态
    tracker.add_debt(
        debt_id="debt_mirror",
        source_chapter=1,
        debt_type="pay_within_3",
        description=_DEBT_DESC,
        target_chapter=2,
        urgency_level="high",
    )
    # pipeline 内部每次 generate 都新建 tracker；替换成我们预置债务的实例
    monkeypatch.setattr(
        NovelPipeline, "_init_obligation_tracker", lambda self: tracker
    )

    # 5000 / 2500 = 2 章
    created = debt_pipeline.create_novel(
        genre="玄幻",
        theme="少年携上古遗宝逆天改命",
        target_words=5_000,
    )
    assert created["total_chapters"] == 2

    gen = debt_pipeline.generate_chapters(created["project_path"], silent=True)
    assert gen["chapters_generated"] == [1, 2], gen["errors"]

    debt = tracker._mem_store["debt_mirror"]
    assert debt["status"] == "fulfilled", (
        f"债务未兑现（status={debt['status']}）：StateWriteback 未拿到 "
        "obligation_tracker 或匹配失败"
    )
    assert debt["fulfilled_at"] is not None
