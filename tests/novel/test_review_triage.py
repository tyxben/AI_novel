"""P1-2 审稿问题分级处置测试。

覆盖三层：

1. **分级映射**（纯单测）：``LEVEL_BY_ISSUE_TYPE`` 全量维度映射、
   CritiqueIssue.level 自动回填/显式覆盖、未知维度落 prose、
   ``triage_issues`` 分桶 + replan_triggers 子集。
2. **pipeline 处置**（stub graph 单测）：high 级 structure 触发 replan、
   medium 不触发、每章最多 1 次（含 checkpoint str-key 形态）、replan 后
   reviewer 结果替换、replan 失败回滚首轮、outline 级记卷级待办
   （state + novel.json）、``_ChapterRunner`` fallback 兼容。
3. **端到端**（ScriptedFakeLLM 集成）：reviewer 首轮 high structure →
   replan 后全 pass 的场景，断言 brief 重出 + 章节重写 + decisions；
   outline 级问题不触发 replan、流转进 novel.json 并被
   ``VolumeDirector.settle_volume`` 消费。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.novel.agents.graph import _ChapterRunner
from src.novel.agents.volume_director import VolumeDirector
from src.novel.config import NovelConfig
from src.novel.models.critique_result import (
    LEVEL_BY_ISSUE_TYPE,
    CritiqueIssue,
    issue_level,
    triage_issues,
)
from src.novel.pipeline import NovelPipeline

from .fake_llm import ScriptedFakeLLM, install_fake_llm

pytestmark = [pytest.mark.no_stub_pa_outline]


# ---------------------------------------------------------------------------
# 1. 分级映射（纯单测）
# ---------------------------------------------------------------------------


class TestLevelMapping:
    def test_structure_dimensions(self):
        for dim in (
            "pacing",
            "brief_fulfillment",
            "transition",
            "logic",
            "cross_chapter_repetition",
            "cross_chapter_verbatim",
        ):
            assert issue_level(dim) == "chapter_structure", dim

    def test_outline_dimensions(self):
        for dim in ("world_consistency", "consistency"):
            assert issue_level(dim) == "outline", dim

    def test_prose_dimensions(self):
        for dim in (
            "dialogue",
            "trope_overuse",
            "style_overuse",
            "characterization",
            "other",
        ):
            assert issue_level(dim) == "prose", dim

    def test_mapping_table_covers_all_issue_types(self):
        from typing import get_args

        from src.novel.models.critique_result import IssueType

        for dim in get_args(IssueType):
            assert dim in LEVEL_BY_ISSUE_TYPE, f"{dim} 未在映射表中"

    def test_unknown_type_defaults_to_prose(self):
        assert issue_level("nonexistent_dimension") == "prose"

    def test_issue_level_auto_filled_from_type(self):
        assert CritiqueIssue(type="pacing").level == "chapter_structure"
        assert CritiqueIssue(type="dialogue").level == "prose"
        assert CritiqueIssue(type="world_consistency").level == "outline"

    def test_issue_level_explicit_override_wins(self):
        issue = CritiqueIssue(type="dialogue", level="outline")
        assert issue.level == "outline"

    def test_legacy_dict_without_level_deserializes(self):
        issue = CritiqueIssue.model_validate(
            {"type": "pacing", "severity": "high", "reason": "x"}
        )
        assert issue.level == "chapter_structure"
        assert issue.model_dump()["level"] == "chapter_structure"


class TestTriageIssues:
    def test_buckets_and_replan_triggers(self):
        buckets = triage_issues([
            CritiqueIssue(type="pacing", severity="high", reason="主冲突未推进"),
            CritiqueIssue(type="transition", severity="medium", reason="衔接弱"),
            CritiqueIssue(type="world_consistency", severity="high", reason="设定矛盾"),
            CritiqueIssue(type="dialogue", severity="low", reason="口吻单一"),
        ])
        assert len(buckets["chapter_structure"]) == 2
        assert len(buckets["outline"]) == 1
        assert len(buckets["prose"]) == 1
        # replan_triggers = structure 且 high 的子集
        assert [t["type"] for t in buckets["replan_triggers"]] == ["pacing"]

    def test_dict_input_from_quality_payload(self):
        """reviewer_node 写进 state 的 issues 是 model_dump dict 形态。"""
        buckets = triage_issues([
            {"type": "brief_fulfillment", "severity": "high", "reason": "未兑现"},
        ])
        assert buckets["replan_triggers"][0]["type"] == "brief_fulfillment"

    def test_empty_and_garbage_input(self):
        assert triage_issues(None)["replan_triggers"] == []
        assert triage_issues([])["prose"] == []
        assert triage_issues(["garbage", 42])["prose"] == []


# ---------------------------------------------------------------------------
# 2. pipeline 处置（stub graph 单测）
# ---------------------------------------------------------------------------


def _quality(pairs: list[tuple[str, str]]) -> dict:
    return {
        "issues": [
            {"type": t, "severity": s, "reason": f"{t} 问题"}
            for t, s in pairs
        ]
    }


class _StubGraph:
    """模拟 chapter graph：每次 invoke 消费一个预设结果。"""

    def __init__(self, results: list[dict]):
        self._results = list(results)
        self.invocations = 0
        self.feedback_seen: list[list[str]] = []

    def invoke(self, state: dict) -> dict:
        self.invocations += 1
        self.feedback_seen.append(list(state.get("replan_feedback") or []))
        idx = min(self.invocations, len(self._results)) - 1
        return dict(self._results[idx])


class _FailingGraph:
    def __init__(self):
        self.invocations = 0

    def invoke(self, state: dict) -> dict:
        self.invocations += 1
        raise RuntimeError("graph exploded")


@pytest.fixture
def triage_ctx(tmp_path: Path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    pipeline = NovelPipeline(config=NovelConfig(), workspace=str(ws))
    fm = pipeline._get_file_manager()
    novel_id = "novel_triage"
    fm.save_novel(novel_id, {
        "novel_id": novel_id,
        "outline": {
            "volumes": [
                {"volume_number": 1, "start_chapter": 1, "end_chapter": 10}
            ]
        },
    })

    def _make(state: dict, graph) -> dict:
        state.setdefault("decisions", [])
        state.setdefault("errors", [])
        state.setdefault("outline", {
            "volumes": [
                {"volume_number": 1, "start_chapter": 1, "end_chapter": 10}
            ]
        })
        return {
            "state": state,
            "novel_id": novel_id,
            "fm": fm,
            "chapter_graph": graph,
        }

    return pipeline, fm, novel_id, _make


def _triage_decisions(state: dict) -> list[dict]:
    return [d for d in state.get("decisions", []) if d.get("step") == "review_triage"]


class TestReplanTrigger:
    def test_high_structure_triggers_replan_and_replaces_review(self, triage_ctx):
        pipeline, _fm, _nid, make = triage_ctx
        round1 = {
            "current_chapter_text": "首稿正文",
            "current_chapter_quality": _quality([("pacing", "high")]),
        }
        round2 = {
            "current_chapter_text": "重稿正文",
            "current_chapter_quality": _quality([]),
        }
        graph = _StubGraph([round2])  # 首轮已在主循环跑过，这里只有 replan 轮
        state = dict(round1)
        ctx = make(state, graph)

        pipeline._triage_review_and_replan(ctx, 3)

        assert graph.invocations == 1
        # replan 后 reviewer 结果整体替换首轮
        assert state["current_chapter_text"] == "重稿正文"
        assert state["current_chapter_quality"]["issues"] == []
        assert state["replan_counts"][3] == 1
        # 问题清单注入后已清空，不泄漏到下一章
        assert state["replan_feedback"] == []
        assert graph.feedback_seen[0]
        assert "[pacing]" in graph.feedback_seen[0][0]
        decisions = _triage_decisions(state)
        assert len(decisions) == 1
        assert decisions[0]["data"]["replan_triggered"] is True
        assert decisions[0]["data"]["replan_triggers"][0]["type"] == "pacing"

    def test_medium_structure_does_not_trigger(self, triage_ctx):
        pipeline, _fm, _nid, make = triage_ctx
        graph = _StubGraph([])
        state = {
            "current_chapter_text": "正文",
            "current_chapter_quality": _quality([
                ("pacing", "medium"),
                ("brief_fulfillment", "low"),
            ]),
        }
        ctx = make(state, graph)

        pipeline._triage_review_and_replan(ctx, 3)

        assert graph.invocations == 0
        assert state["replan_counts"] == {}
        decisions = _triage_decisions(state)
        assert decisions[0]["data"]["replan_triggered"] is False
        assert decisions[0]["data"]["chapter_structure"] == 2

    def test_prose_high_does_not_trigger(self, triage_ctx):
        pipeline, _fm, _nid, make = triage_ctx
        graph = _StubGraph([])
        state = {
            "current_chapter_text": "正文",
            "current_chapter_quality": _quality([("dialogue", "high")]),
        }
        ctx = make(state, graph)

        pipeline._triage_review_and_replan(ctx, 3)

        assert graph.invocations == 0
        assert _triage_decisions(state)[0]["data"]["prose"] == 1

    @pytest.mark.parametrize("preset", [{3: 1}, {"3": 1}])
    def test_max_one_replan_per_chapter(self, triage_ctx, preset):
        """replan 额度已消耗（含 checkpoint JSON 的 str-key 形态）→ 不再回流。"""
        pipeline, _fm, _nid, make = triage_ctx
        graph = _StubGraph([])
        state = {
            "current_chapter_text": "正文",
            "current_chapter_quality": _quality([("pacing", "high")]),
            "replan_counts": dict(preset),
        }
        ctx = make(state, graph)

        pipeline._triage_review_and_replan(ctx, 3)

        assert graph.invocations == 0
        decisions = _triage_decisions(state)
        assert decisions[0]["data"]["replan_triggered"] is False
        assert decisions[0]["data"]["replan_exhausted"] is True

    def test_replan_failure_rolls_back_round1(self, triage_ctx):
        pipeline, _fm, _nid, make = triage_ctx
        round1 = {
            "current_chapter_text": "首稿正文",
            "current_chapter_quality": _quality([("pacing", "high")]),
        }
        graph = _FailingGraph()
        state = dict(round1)
        ctx = make(state, graph)

        pipeline._triage_review_and_replan(ctx, 3)

        assert graph.invocations == 1
        # 回滚首轮结果，replan 不会更差
        assert state["current_chapter_text"] == "首稿正文"
        assert state["current_chapter_quality"] == round1["current_chapter_quality"]
        # 失败也消耗额度（防循环）
        assert state["replan_counts"][3] == 1
        assert any("replan 失败" in e.get("message", "") for e in state["errors"])
        assert _triage_decisions(state)[0]["data"]["replan_triggered"] is False

    def test_replan_compatible_with_chapter_runner_fallback(self, triage_ctx):
        """langgraph 缺失时的 _ChapterRunner fallback 同样只暴露 invoke。"""
        pipeline, _fm, _nid, make = triage_ctx
        seen_feedback: list[list[str]] = []

        def _planner(state):
            seen_feedback.append(list(state.get("replan_feedback") or []))
            return {"current_chapter_outline": {}}

        def _writer(state):
            return {"current_chapter_text": "fallback 重写正文"}

        def _reviewer(state):
            return {"current_chapter_quality": _quality([])}

        runner = _ChapterRunner(nodes={
            "chapter_planner": _planner,
            "writer": _writer,
            "reviewer": _reviewer,
        })
        state = {
            "current_chapter_text": "首稿正文",
            "current_chapter_quality": _quality([("cross_chapter_repetition", "high")]),
        }
        ctx = make(state, runner)

        pipeline._triage_review_and_replan(ctx, 5)

        assert state["current_chapter_text"] == "fallback 重写正文"
        assert state["current_chapter_quality"]["issues"] == []
        assert state["replan_counts"][5] == 1
        assert seen_feedback and "[cross_chapter_repetition]" in seen_feedback[0][0]


class TestOutlineLevelRecording:
    def test_outline_issues_recorded_to_state_and_novel_json(self, triage_ctx):
        pipeline, fm, novel_id, make = triage_ctx
        graph = _StubGraph([])
        state = {
            "current_chapter_text": "正文",
            "current_chapter_quality": _quality([
                ("world_consistency", "high"),
                ("consistency", "medium"),
            ]),
        }
        ctx = make(state, graph)

        pipeline._triage_review_and_replan(ctx, 4)

        # outline 级不触发 replan（即使 severity=high）
        assert graph.invocations == 0
        entries = state["outline_level_issues"]
        assert len(entries) == 2
        assert entries[0]["chapter_number"] == 4
        assert entries[0]["volume"] == 1
        persisted = (fm.load_novel(novel_id) or {}).get("outline_level_issues", [])
        assert len(persisted) == 2
        decisions = _triage_decisions(state)
        assert decisions[0]["data"]["outline"] == 2
        assert decisions[0]["data"]["replan_triggered"] is False

    def test_no_issues_no_decision_noise(self, triage_ctx):
        pipeline, _fm, _nid, make = triage_ctx
        graph = _StubGraph([])
        state = {
            "current_chapter_text": "正文",
            "current_chapter_quality": _quality([]),
        }
        ctx = make(state, graph)

        pipeline._triage_review_and_replan(ctx, 1)

        assert graph.invocations == 0
        assert _triage_decisions(state) == []


class TestSettleVolumeConsumption:
    def test_settle_volume_surfaces_outline_issues_in_range(self):
        novel = {
            "outline": {
                "volumes": [{"volume_number": 1, "chapters": [1, 2, 3]}],
            },
            "chapters": [],
            "outline_level_issues": [
                {"chapter_number": 2, "volume": 1, "type": "world_consistency",
                 "severity": "high", "reason": "设定矛盾"},
                {"chapter_number": 9, "volume": 2, "type": "consistency",
                 "severity": "medium", "reason": "越界条目不应出现"},
            ],
        }
        report = VolumeDirector(llm=None).settle_volume(novel, 1)

        assert len(report.outline_issues) == 1
        assert report.outline_issues[0]["chapter_number"] == 2
        assert any("outline 级" in n for n in report.notes)
        assert report.to_dict()["outline_issues"] == report.outline_issues

    def test_settle_volume_without_outline_issues(self):
        novel = {
            "outline": {"volumes": [{"volume_number": 1, "chapters": [1]}]},
            "chapters": [],
        }
        report = VolumeDirector(llm=None).settle_volume(novel, 1)
        assert report.outline_issues == []
        assert not any("outline 级" in n for n in report.notes)


# ---------------------------------------------------------------------------
# 3. 端到端（ScriptedFakeLLM 集成）
# ---------------------------------------------------------------------------

_REVIEW_DIMS_2_TO_9 = [
    (2, "characterization"),
    (3, "world_consistency"),
    (4, "dialogue"),
    (5, "trope_overuse"),
    (6, "transition"),
    (7, "logic"),
    (8, "consistency"),
    (9, "cross_chapter_repetition"),
]


class _StructureReplanFakeLLM(ScriptedFakeLLM):
    """首次审稿返回 high 级 pacing 问题（structure），之后全部 pass。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.replan_brief_prompts: list[str] = []
        self._review_calls = 0

    def _review(self) -> dict:
        self._review_calls += 1
        if self._review_calls == 1:
            return {
                "checklist": [
                    {"id": 1, "dimension": "pacing", "pass": False,
                     "severity": "high", "evidence": "主冲突原地踏步"},
                    *[
                        {"id": i, "dimension": d, "pass": True, "evidence": ""}
                        for i, d in _REVIEW_DIMS_2_TO_9
                    ],
                ],
                "strengths": ["场景完整"],
                "specific_revisions": [],
                "overall_assessment": "主冲突未推进，需要重新规划。",
            }
        return super()._review()

    def _chapter_brief(self, user: str) -> dict:
        if "[pacing]" in user:
            self.replan_brief_prompts.append(user)
        return super()._chapter_brief(user)


class _OutlineIssueFakeLLM(ScriptedFakeLLM):
    """每章审稿都返回 high 级 world_consistency 问题（outline 级）。"""

    def _review(self) -> dict:
        base = ScriptedFakeLLM._review()
        base["checklist"][2] = {
            "id": 3,
            "dimension": "world_consistency",
            "pass": False,
            "severity": "high",
            "evidence": "新增设定与前文世界观矛盾",
        }
        return base


@pytest.fixture
def fake_pipeline(tmp_path: Path) -> NovelPipeline:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return NovelPipeline(config=NovelConfig(), workspace=str(ws))


def _triage_decisions_from_checkpoint(pipeline: NovelPipeline, novel_id: str):
    ckpt = pipeline._load_checkpoint(novel_id) or {}
    return [d for d in ckpt.get("decisions", []) if d.get("step") == "review_triage"]


def test_e2e_high_structure_replans_and_rewrites(fake_pipeline, monkeypatch):
    """首轮 reviewer 报 high structure → brief 重出 + 本章重写 + 结果替换。"""
    fake = install_fake_llm(_StructureReplanFakeLLM(), monkeypatch)

    created = fake_pipeline.create_novel(
        genre="玄幻", theme="少年携上古遗宝逆天改命", target_words=5_000,
    )
    assert created["total_chapters"] == 2
    gen = fake_pipeline.generate_chapters(created["project_path"], silent=True)
    assert gen["chapters_generated"] == [1, 2], gen["errors"]

    # ch1：planner 首轮 + replan 轮 = 2 次；ch2：1 次
    assert fake.calls_by_kind["chapter_brief"] == 3
    # ch1：reviewer 首轮 + replan 轮 = 2 次；ch2：1 次
    assert fake.calls_by_kind["review"] == 3
    # replan 轮的规划 prompt 带着问题清单
    assert len(fake.replan_brief_prompts) == 1
    # 整章一气呵成模式：ch1 被写了两轮（2 次），ch2 一轮（1 次）
    ch1_scenes = [s for ch, s in fake.scene_system_prompts if ch == 1]
    ch2_scenes = [s for ch, s in fake.scene_system_prompts if ch == 2]
    assert len(ch1_scenes) == 2
    assert len(ch2_scenes) == 1

    # decisions：ch1 触发 replan；ch2 无问题不产生 review_triage 记录
    decisions = _triage_decisions_from_checkpoint(
        fake_pipeline, created["novel_id"]
    )
    assert len(decisions) == 1
    assert decisions[0]["data"]["replan_triggered"] is True
    assert decisions[0]["data"]["replan_triggers"][0]["type"] == "pacing"
    # 关键验证：写回在 replan 之后才执行，state_extraction 每章只执行 1 次（废稿零污染！）
    assert fake.calls_by_kind["state_extraction"] == 2

    # replan 后 reviewer 结果替换首轮：落盘章节不再携带 pacing 问题
    ckpt = fake_pipeline._load_checkpoint(created["novel_id"]) or {}
    ch1 = next(
        c for c in ckpt.get("chapters", []) if c.get("chapter_number") == 1
    )
    ch1_issues = (ch1.get("quality") or {}).get("issues") or ch1.get("issues") or []
    assert not any(i.get("type") == "pacing" for i in ch1_issues)


def test_e2e_outline_level_flows_to_volume_settlement(fake_pipeline, monkeypatch):
    """outline 级问题：不触发 replan，记卷级待办并被 settle_volume 消费。"""
    fake = install_fake_llm(_OutlineIssueFakeLLM(), monkeypatch)

    created = fake_pipeline.create_novel(
        genre="玄幻", theme="少年携上古遗宝逆天改命", target_words=5_000,
    )
    gen = fake_pipeline.generate_chapters(created["project_path"], silent=True)
    assert gen["chapters_generated"] == [1, 2], gen["errors"]

    # 每章只审一次：outline 级（即使 high）不触发 replan
    assert fake.calls_by_kind["review"] == 2
    assert fake.calls_by_kind["chapter_brief"] == 2

    # 卷级待办落盘 novel.json
    fm = fake_pipeline._get_file_manager()
    novel_data = fm.load_novel(created["novel_id"]) or {}
    entries = novel_data.get("outline_level_issues") or []
    assert len(entries) == 2
    assert all(e["type"] == "world_consistency" for e in entries)

    # decisions：两章都有 review_triage，均不触发 replan
    decisions = _triage_decisions_from_checkpoint(
        fake_pipeline, created["novel_id"]
    )
    assert len(decisions) == 2
    assert all(d["data"]["replan_triggered"] is False for d in decisions)
    assert all(d["data"]["outline"] == 1 for d in decisions)

    # settle_volume 消费：本卷 2 条 outline 问题进结算报告
    report = VolumeDirector(llm=fake).settle_volume(novel_data, 1)
    assert len(report.outline_issues) == 2
    assert any("outline 级" in n for n in report.notes)
