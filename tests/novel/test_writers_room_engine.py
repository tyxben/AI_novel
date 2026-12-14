"""Writers' Room 新引擎核心能力专项回归测试。

覆盖：
1. 真 LangGraph 条件状态图：结构/连续性 high -> 图内 replan（写回零污染）；
2. 真 LangGraph 条件状态图：口语化/prose_register high -> 图内 line_editor 定向精修（不重规划）；
3. replan 轮 Writer 失败 -> 图内自动恢复 best_draft_snapshot；
4. LineEditor 安全围栏（长度异常 / 元信息输出自动回退保留初稿；budget_mode 跳过）；
5. ChapterHandoff + ProjectUnitOfWork 跨章交接闭环 & 统一 graph.json；
6. Writer Prompt 去科幻污染 + ContinuityService 禁用原文泄漏并渲染 VoiceBible。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.llm.llm_client import LLMResponse
from src.novel.agents import graph as graph_mod
from src.novel.agents.line_editor import LineEditor, line_editor_node
from src.novel.agents.runtime import ChapterRuntime
from src.novel.config import NovelConfig
from src.novel.models.chapter_handoff import ChapterBeatSheet, ChapterHandoff, StoryBeat
from src.novel.pipeline import NovelPipeline
from src.novel.services.continuity_service import ContinuityService
from src.novel.storage.unit_of_work import ProjectUnitOfWork
from src.novel.templates.style_presets import default_style_for_genre

from .fake_llm import ScriptedFakeLLM, install_fake_llm

pytestmark = [pytest.mark.no_stub_pa_outline]


# ---------------------------------------------------------------------------
# 1. 条件图：replan 零写回污染 + line_edit 定向回流 + 失败快照恢复
# ---------------------------------------------------------------------------


def test_conditional_graph_replan_delays_writeback_until_final(monkeypatch):
    """replan 回流期间绝不触发 state_writeback，只有定稿后写回 1 次。"""
    calls: list[str] = []
    review_calls = 0

    def _planner(state):
        calls.append("chapter_planner")
        return {"current_chapter_outline": {"title": "试炼", "goal": "突破"}}

    def _writer(state):
        calls.append("writer")
        n = len([c for c in calls if c == "writer"])
        return {"current_chapter_text": f"第{n}轮正文。" * 80}

    def _line_editor(state):
        calls.append("line_editor")
        return {"line_edit_feedback": []}

    def _post_writer(state):
        calls.append("post_writer")
        return {}

    def _reviewer(state):
        nonlocal review_calls
        review_calls += 1
        calls.append("reviewer")
        if review_calls == 1:
            return {
                "current_chapter_quality": {
                    "issues": [
                        {
                            "type": "transition",
                            "severity": "high",
                            "reason": "开头与上章场记板脱节",
                        }
                    ]
                }
            }
        return {"current_chapter_quality": {"issues": []}}

    def _writeback(state):
        calls.append("state_writeback")
        return {"committed_extract": {"actual_summary": "定稿摘要"}}

    monkeypatch.setattr(
        graph_mod,
        "_get_node_functions",
        lambda: {
            "chapter_planner": _planner,
            "writer": _writer,
            "line_editor": _line_editor,
            "post_writer": _post_writer,
            "reviewer": _reviewer,
            "review_triage": graph_mod.review_triage_node,
            "state_writeback": _writeback,
        },
    )

    graph = graph_mod.build_chapter_graph()
    res = graph.invoke({
        "current_chapter": 2,
        "replan_counts": {},
        "line_edit_count": 0,
        "budget_mode": False,
    })

    assert calls.count("chapter_planner") == 2
    assert calls.count("writer") == 2
    assert calls.count("reviewer") == 2
    # 核心保证：state_writeback 只在最终定稿后运行 1 次，且在最后
    assert calls.count("state_writeback") == 1
    assert calls[-1] == "state_writeback"
    assert res["current_chapter_text"].startswith("第2轮正文。")


def test_conditional_graph_routes_high_prose_register_to_line_editor(monkeypatch):
    """审稿检出 high 级口语化(prose_register) -> 图内回流 line_editor，不重规划剧情。"""
    calls: list[str] = []
    seen_edit_feedback: list[list[str]] = []
    review_calls = 0

    def _planner(state):
        calls.append("chapter_planner")
        return {"current_chapter_outline": {"title": "暗巷", "goal": "试探"}}

    def _writer(state):
        calls.append("writer")
        return {"current_chapter_text": "说实话他真的特别生气，整个人都懵了。" * 40}

    def _line_editor(state):
        calls.append("line_editor")
        fb = list(state.get("line_edit_feedback") or [])
        seen_edit_feedback.append(fb)
        count = int(state.get("line_edit_count") or 0)
        if fb:
            return {
                "current_chapter_text": "他垂下眼睫，指节在茶盏沿上轻轻一扣，未发一言。" * 35,
                "line_edit_count": count + 1,
                "line_edit_feedback": [],
            }
        return {"line_edit_feedback": []}

    def _post_writer(state):
        calls.append("post_writer")
        return {}

    def _reviewer(state):
        nonlocal review_calls
        review_calls += 1
        calls.append("reviewer")
        if review_calls == 1:
            return {
                "current_chapter_quality": {
                    "issues": [
                        {
                            "type": "prose_register",
                            "severity": "high",
                            "reason": "叙述过于口语化，出现大量口水话",
                        }
                    ]
                }
            }
        return {"current_chapter_quality": {"issues": []}}

    def _writeback(state):
        calls.append("state_writeback")
        return {}

    monkeypatch.setattr(
        graph_mod,
        "_get_node_functions",
        lambda: {
            "chapter_planner": _planner,
            "writer": _writer,
            "line_editor": _line_editor,
            "post_writer": _post_writer,
            "reviewer": _reviewer,
            "review_triage": graph_mod.review_triage_node,
            "state_writeback": _writeback,
        },
    )

    graph = graph_mod.build_chapter_graph()
    res = graph.invoke({
        "current_chapter": 1,
        "replan_counts": {},
        "line_edit_count": 0,
        "budget_mode": False,
    })

    # 不重规划、不重写初稿，仅定向回流 line_editor 一次
    assert calls.count("chapter_planner") == 1
    assert calls.count("writer") == 1
    assert calls.count("line_editor") == 2
    assert calls.count("state_writeback") == 1
    assert len(seen_edit_feedback) == 2
    assert any("prose_register" in item for item in seen_edit_feedback[1])
    assert "指节在茶盏沿上轻轻一扣" in res["current_chapter_text"]


def test_conditional_graph_recovers_best_snapshot_when_replan_fails(monkeypatch):
    """replan 轮 Writer 失败返回空文本时，自动恢复首轮稿件快照再定稿。"""
    writer_calls = 0

    def _planner(state):
        return {"current_chapter_outline": {"title": "夜行", "goal": "撤离"}}

    def _writer(state):
        nonlocal writer_calls
        writer_calls += 1
        if writer_calls == 1:
            return {"current_chapter_text": "首轮可用稿件正文内容。" * 60}
        return {"current_chapter_text": ""}

    def _line_editor(state):
        return {"line_edit_feedback": []}

    def _post_writer(state):
        return {}

    def _reviewer(state):
        if not state.get("current_chapter_text"):
            return {"current_chapter_quality": None}
        return {
            "current_chapter_quality": {
                "issues": [{"type": "pacing", "severity": "high", "reason": "推进不足"}]
            }
        }

    committed_texts: list[str] = []

    def _writeback(state):
        committed_texts.append(state.get("current_chapter_text") or "")
        return {}

    monkeypatch.setattr(
        graph_mod,
        "_get_node_functions",
        lambda: {
            "chapter_planner": _planner,
            "writer": _writer,
            "line_editor": _line_editor,
            "post_writer": _post_writer,
            "reviewer": _reviewer,
            "review_triage": graph_mod.review_triage_node,
            "state_writeback": _writeback,
        },
    )

    graph = graph_mod.build_chapter_graph()
    res = graph.invoke({"current_chapter": 3, "replan_counts": {}})

    assert res["current_chapter_text"].startswith("首轮可用稿件正文内容。")
    assert committed_texts == [res["current_chapter_text"]]


# ---------------------------------------------------------------------------
# 2. LineEditor 安全围栏与 budget_mode
# ---------------------------------------------------------------------------


class _StaticLLM:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        return LLMResponse(content=self.reply, model="fake", finish_reason="stop")


def test_line_editor_rejects_short_or_meta_output():
    orig = "秋雨连绵，青石巷尽头的灯笼在风里晃了三晃，屋檐水滴在石阶上。" * 20
    # 1) 输出过短（缩水成摘要）→ 必须回退原稿
    ed_short = LineEditor(_StaticLLM("太短了。"))
    out, applied, reason = ed_short.edit_chapter(orig, chapter_number=1)
    assert applied is False
    assert out == orig
    assert "length_ratio_out_of_bounds" in reason

    # 2) 输出元信息 → 必须回退原稿
    ed_meta = LineEditor(_StaticLLM("【修改说明】本次删除了口水话：" + orig))
    out2, applied2, reason2 = ed_meta.edit_chapter(orig, chapter_number=1)
    assert applied2 is False
    assert out2 == orig
    assert reason2 == "meta_output_rejected"


def test_line_editor_node_skips_in_budget_mode():
    res = line_editor_node({
        "current_chapter": 1,
        "current_chapter_text": "正文" * 300,
        "budget_mode": True,
    })
    assert res["completed_nodes"] == ["line_editor"]
    assert "current_chapter_text" not in res


# ---------------------------------------------------------------------------
# 3. ChapterHandoff + ProjectUnitOfWork 跨章闭环 + 去污染检查
# ---------------------------------------------------------------------------


def test_handoff_persists_and_flows_to_next_chapter(tmp_path: Path, monkeypatch):
    """ch1 产出的结构化 ChapterHandoff 经 UoW 原子落盘并在 ch2 自动进入 Planner 与 Writer。"""
    fake = install_fake_llm(ScriptedFakeLLM(), monkeypatch)
    ws = tmp_path / "workspace"
    ws.mkdir()
    pipeline = NovelPipeline(config=NovelConfig(), workspace=str(ws))

    created = pipeline.create_novel(
        genre="玄幻",
        theme="少年追查古镜旧案",
        target_words=5_000,
    )
    gen = pipeline.generate_chapters(created["project_path"], silent=True)
    assert gen["chapters_generated"] == [1, 2], gen["errors"]

    # 验证 novel.json 中落盘了结构化 chapter_handoffs
    fm = pipeline._get_file_manager()
    novel_data = fm.load_novel(created["novel_id"]) or {}
    handoffs = novel_data.get("chapter_handoffs") or {}
    assert "1" in handoffs and "2" in handoffs
    assert handoffs["1"]["end_location"]
    assert handoffs["1"]["beat_signature"]["beats"]

    # 验证 Writer prompt 不再包含任何旧科幻硬编码污染
    for _ch, sys_prompt in fake.scene_system_prompts:
        assert "普通船员" not in sys_prompt
        assert "导弹攻击" not in sys_prompt
        assert "柯伊伯带" not in sys_prompt
        assert "新闻发布会" not in sys_prompt

    # 验证 LineEditor 在标准模式（非 budget_mode）下被真实调用
    assert fake.calls_by_kind["line_edit"] == 2

    # 验证知识图谱无错误子目录 memory/knowledge_graph.json
    wrong_graph = ws / "novels" / created["novel_id"] / "memory" / "knowledge_graph.json"
    assert not wrong_graph.exists()


def test_continuity_service_drops_verbatim_ending_and_renders_voice_bible():
    svc = ContinuityService()
    brief = svc.generate_brief(
        chapter_number=2,
        chapters=[
            {
                "chapter_number": 1,
                "title": "风起",
                "full_text": "夜色沉沉。他猛地推开木门，看见案上放着半块染血玉佩。门外传来急促脚步声。",
            }
        ],
        style_bible={
            "voice_description": "凝练克制的古典书面语，惜字如金",
            "narrative_pov": "第三人称贴身有限视角",
            "register_style": "书面克制，严禁口水话",
            "dialogue_style": "台词简短带潜台词",
            "quantitative_targets": {"avg_sentence_length": [16, 30]},
            "exemplar_paragraphs": ["青阶覆霜，他收剑入鞘。", "灯花轻爆，无人开口。"],
            "anti_patterns": ["禁止直白抒情"],
        },
    )
    rendered = svc.format_for_prompt(brief)
    assert "上章结尾原文" not in rendered
    assert "凝练克制的古典书面语" in rendered
    assert "第三人称贴身有限视角" in rendered
    assert "书面克制，严禁口水话" in rendered


def test_default_style_for_genre_not_locked_to_shuangwen():
    assert default_style_for_genre("悬疑") == "literary.suspense"
    assert default_style_for_genre("古典武侠") == "wuxia.classical"
    assert default_style_for_genre("硬科幻") == "scifi.hardscifi"
    assert default_style_for_genre("现实文学") == "literary.realism"
    assert default_style_for_genre("爽文升级") == "webnovel.shuangwen"


# ---------------------------------------------------------------------------
# 4. Code Review P1 & P2 回归门禁测试
# ---------------------------------------------------------------------------


def test_build_chapter_graph_emits_no_runnable_config_warnings(monkeypatch):
    """P0/P2-1: 所有节点使用 Optional[RunnableConfig]（PEP 563 兼容），真 LangGraph 零警告且真正注入 config.runtime。"""
    import warnings
    from typing import Optional
    from langchain_core.runnables import RunnableConfig

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        graph_mod.build_chapter_graph()
    bad = [
        str(w.message)
        for w in caught
        if "RunnableConfig" in str(w.message)
    ]
    assert bad == [], f"仍有 RunnableConfig 类型警告: {bad}"

    # 额外硬验证：真 LangGraph 下 invoke(..., config={"configurable": {"runtime": sentinel}})
    # 必须真实把 sentinel 注入节点（验证 PEP 563 字符串注解 "Optional[RunnableConfig]" 命中白名单）
    sentinel = ChapterRuntime(enable_line_edit=False, max_replan=0, max_line_edit=0)
    seen_runtimes: dict[str, Any] = {}

    def _make_spy(name: str):
        def _fn(state: dict, config: Optional[RunnableConfig] = None) -> dict:
            rt = (config or {}).get("configurable", {}).get("runtime") if isinstance(config, dict) else None
            seen_runtimes[name] = rt
            if name == "writer":
                return {"current_chapter_text": "正文" * 20, "completed_nodes": [name]}
            if name == "reviewer":
                return {
                    "current_chapter_quality": {
                        "issues": [{"type": "pacing", "severity": "high", "reason": "结构待改进"}]
                    },
                    "completed_nodes": [name],
                }
            return {"completed_nodes": [name]}

        return _fn

    monkeypatch.setattr(
        graph_mod,
        "_get_node_functions",
        lambda: {
            "chapter_planner": _make_spy("chapter_planner"),
            "writer": _make_spy("writer"),
            "line_editor": _make_spy("line_editor"),
            "post_writer": _make_spy("post_writer"),
            "reviewer": _make_spy("reviewer"),
            "review_triage": graph_mod.review_triage_node,  # 用真实 review_triage_node 验证其收到 max_replan=0!
            "state_writeback": _make_spy("state_writeback"),
        },
    )
    g = graph_mod.build_chapter_graph()
    res = g.invoke(
        {"current_chapter": 1, "replan_counts": {}, "line_edit_count": 0},
        config={"configurable": {"runtime": sentinel}},
    )
    for node_name in ("chapter_planner", "writer", "line_editor", "reviewer", "state_writeback"):
        assert seen_runtimes.get(node_name) is sentinel, f"节点 {node_name} 未收到 injected runtime!"
    # 真实 review_triage_node 收到 sentinel.max_replan=0，因此尽管有 pacing high 也不触发 replan，直接 commit
    assert res["review_route"] == "commit"
    assert res["completed_nodes"].count("chapter_planner") == 1


def test_state_writeback_node_returns_updated_world_setting_when_initially_none(monkeypatch):
    """P1-1: 当 state['world_setting'] 原为 None 时，writeback 新建的 world_setting 必须显式返回不丢失。"""
    from src.novel.agents import state_writeback as wb_mod
    from src.novel.services.chapter_commit_extractor import ChapterCommitExtractor

    monkeypatch.setattr(
        ChapterCommitExtractor,
        "extract",
        lambda self, **kw: {
            "handoff": {"chapter_number": 1},
            "actual_summary": "主角抵达青石镇",
            "beat_signature": {},
            "ledger_changes": {
                "character_updates": [],
                "world_updates": [
                    {"type": "new_location", "name": "青石镇", "description": "江南水镇"}
                ],
                "foreshadowing_planted": [],
                "foreshadowing_collected": [],
                "arc_updates": [],
                "outline_summary": "主角抵达青石镇",
            },
            "debts_added": [],
        },
    )

    state = {
        "current_chapter": 1,
        "current_chapter_text": "正文内容" * 30,
        "characters": [],
        "world_setting": None,
        "outline": {"chapters": [{"chapter_number": 1, "chapter_summary": ""}]},
    }
    res = wb_mod.state_writeback_node(state)
    assert isinstance(res.get("world_setting"), dict)
    locs = res["world_setting"].get("discovered_locations") or []
    assert any(loc.get("name") == "青石镇" for loc in locs)
    assert res["outline"]["chapters"][0]["chapter_summary"] == "主角抵达青石镇"


def test_state_writeback_debt_id_no_collision_on_rewrite(monkeypatch):
    """P1-5: 同章重写新增不同债务时 debt_id 不与已有 debt_N_0 碰撞。"""
    from src.novel.agents import state_writeback as wb_mod
    from src.novel.services.chapter_commit_extractor import ChapterCommitExtractor
    from src.novel.services.obligation_tracker import ObligationTracker

    tracker = ObligationTracker(db=None)
    tracker.add_debt(
        debt_id="debt_1_0",
        source_chapter=1,
        debt_type="must_pay_next",
        description="旧承诺：必须归还玉佩",
    )

    monkeypatch.setattr(
        ChapterCommitExtractor,
        "extract",
        lambda self, **kw: {
            "handoff": {"chapter_number": 1},
            "actual_summary": "重写摘要",
            "beat_signature": {},
            "ledger_changes": {
                "character_updates": [],
                "world_updates": [],
                "foreshadowing_planted": [],
                "foreshadowing_collected": [],
                "arc_updates": [],
                "outline_summary": "重写摘要",
            },
            "debts_added": [
                {"type": "must_pay_next", "description": "新承诺：午夜前往码头核对账册"}
            ],
        },
    )

    wb_mod.state_writeback_node({
        "current_chapter": 1,
        "current_chapter_text": "正文" * 30,
        "characters": [],
        "obligation_tracker": tracker,
    })
    ids = list(tracker._mem_store.keys())
    assert len(ids) == 2
    assert "debt_1_0" in ids


def test_writer_node_respects_feedback_injector_fallback():
    """P1-6: writer_node 在 feedback_prompt 为空时仍兼容从 feedback_injector 获取前章反馈。"""
    from unittest.mock import MagicMock, patch
    from src.novel.agents.writer import writer_node

    injector = MagicMock()
    injector.get_feedback_prompt.return_value = "减少解释性对话，加强动作描写"
    fake_llm = _StaticLLM("雨声拍打窗棂，他缓缓搁下茶盏。" * 40)

    state = {
        "config": {},
        "novel_id": "novel_fb",
        "current_chapter": 2,
        "current_chapter_outline": {
            "chapter_number": 2,
            "title": "夜探",
            "goal": "查账",
            "key_events": ["夜探当铺查账"],
            "mood": "蓄力",
            "estimated_words": 1500,
        },
        "current_scenes": [{"scene_number": 1, "target_words": 1500, "goal": "查账"}],
        "characters": [],
        "world_setting": {"era": "民国", "location": "江南"},
        "feedback_injector": injector,
    }
    with patch("src.novel.agents.writer.create_llm_client", return_value=fake_llm):
        res = writer_node(state)
    assert res.get("current_chapter_text")
    injector.get_feedback_prompt.assert_called_once_with("novel_fb", 2)


def test_uow_commit_chapter_is_idempotent_for_outline_issues_and_single_chapter_write(
    tmp_path: Path, monkeypatch
):
    """P1-2 & P1-5: UoW 同章重写幂等替换 outline_level_issues，且 pipeline 走 UoW 每章只 save_chapter 一次。"""
    ws = tmp_path / "workspace"
    ws.mkdir()
    nid = "novel_uow_idem"
    with ProjectUnitOfWork(str(ws), nid, enable_memory=False) as uow:
        uow.fm.save_novel(nid, {"novel_id": nid, "title": "测试", "outline": {"chapters": [{"chapter_number": 1}]}})
        uow.commit_chapter(
            chapter_number=1,
            chapter_record={"chapter_number": 1, "title": "一", "full_text": "正文1"},
            outline_issues=[{"chapter_number": 1, "type": "world_consistency", "severity": "high", "reason": "旧问题"}],
        )
        # 同章重写再次提交：旧条目应被替换，而非重复追加
        uow.commit_chapter(
            chapter_number=1,
            chapter_record={"chapter_number": 1, "title": "一", "full_text": "正文2"},
            outline_issues=[{"chapter_number": 1, "type": "consistency", "severity": "medium", "reason": "新问题"}],
        )
        data = uow.load_novel(refresh=True)
        issues = data.get("outline_level_issues") or []
        assert len(issues) == 1
        assert issues[0]["reason"] == "新问题"

    # 验证 pipeline 走 UoW 时每章只调一次 FileManager.save_chapter（无双写）
    fake = install_fake_llm(ScriptedFakeLLM(), monkeypatch)
    ws2 = tmp_path / "ws_single_write"
    ws2.mkdir()
    pipe = NovelPipeline(config=NovelConfig(), workspace=str(ws2))
    created = pipe.create_novel(genre="悬疑", theme="雨夜古案", target_words=5_000)
    # P1-4: create_novel 未传 style 时自动按题材推导 literary.suspense
    loaded_novel = pipe._get_file_manager().load_novel(created["novel_id"])
    assert loaded_novel["style_name"] == "literary.suspense"

    from src.novel.storage.file_manager import FileManager

    save_calls: list[int] = []
    orig_save_ch = FileManager.save_chapter

    def _spy_save_ch(self, novel_id, ch_num, data):
        save_calls.append(ch_num)
        return orig_save_ch(self, novel_id, ch_num, data)

    monkeypatch.setattr(FileManager, "save_chapter", _spy_save_ch)
    gen = pipe.generate_chapters(created["project_path"], start_chapter=1, end_chapter=2, silent=True)
    assert gen["chapters_generated"] == [1, 2]
    assert save_calls == [1, 2], f"UoW 路径应每章只落盘 1 次，实际: {save_calls}"


def test_checkpoint_drops_new_stale_providers_and_restores_replan_counts(tmp_path: Path, monkeypatch):
    """P1-3 & P2-5: checkpoint 复用 _PROVIDER_KEY_ENV 清除 kimi_coding/minimax/siliconflow，并恢复 replan_counts int key。"""
    from src.novel.pipeline_ops.checkpoint import load_checkpoint, save_checkpoint

    for provider in ("kimi_coding", "minimax", "siliconflow"):
        ckpt_path = tmp_path / f"ckpt_{provider}.json"
        save_checkpoint(
            ckpt_path,
            {
                "config": {"llm": {"provider": provider, "model": "some-model"}},
                "replan_counts": {1: 1, 2: 0},
            },
        )
        with monkeypatch.context() as m:
            for env_k in ("KIMI_CODING_API_KEY", "MINIMAX_API_KEY", "SILICONFLOW_API_KEY"):
                m.delenv(env_k, raising=False)
            loaded = load_checkpoint(ckpt_path)
        assert "provider" not in loaded["config"]["llm"], f"{provider} 未被清除"
        assert loaded["replan_counts"] == {1: 1, 2: 0}
        assert all(isinstance(k, int) for k in loaded["replan_counts"])


def test_p2_edge_guards_think_tags_desensitize_beatsheet_and_rollback(monkeypatch):
    """P2-2, P2-3, P2-6, P2-7: 边界防护回归。"""
    from src.llm.openai_backend import _strip_think_tags
    from src.novel.agents.chapter_planner import _build_beat_sheet_from_brief
    from src.novel.models.chapter_brief import ChapterBrief
    from src.novel.services.chapter_commit_extractor import _desensitize_verbatim

    # P2-6: 孤立 </think> 与正文中途未闭合 <think>
    assert _strip_think_tags("推理残片</think>\n最终正文") == "最终正文"
    assert _strip_think_tags("正常前文<think>中途未闭合思考") == "正常前文"
    assert _strip_think_tags("<think>完整思考</think>干净JSON") == "干净JSON"

    # P2-2: 脱敏文案含章节号、无 "第章末" 笔误
    tail = "他缓缓推开那扇积满灰尘的红漆木门，屋内的烛火猛地摇晃了一下。"
    out = _desensitize_verbatim(tail, tail, chapter_number=4)
    assert "第章末" not in out
    assert "第4章末" in out

    # P2-3: target_words < 800 不抛 ValidationError
    brief = ChapterBrief(chapter_number=1, goal="短章测试", target_words=400)
    sheet = _build_beat_sheet_from_brief(brief, [{"scene_number": 1, "target_words": 100}], "短章")
    assert sheet.target_words >= 800
    assert sheet.beats[0].target_words >= 200

    # P2-7: replan 回滚首轮快照时补记首轮 outline_level_issues，且按章去重不重复追加
    res = graph_mod.review_triage_node({
        "current_chapter": 2,
        "current_volume": 1,
        "current_chapter_text": "",
        "best_draft_snapshot": {
            "text": "首轮正文内容",
            "quality": {
                "issues": [
                    {"type": "world_consistency", "severity": "high", "reason": "设定偏差"},
                ]
            },
        },
        "outline_level_issues": [
            {"chapter_number": 1, "type": "consistency", "severity": "medium", "reason": "第1章旧问题"},
            {"chapter_number": 2, "type": "world_consistency", "severity": "high", "reason": "第2章旧问题应被替换"},
        ],
    })
    assert res["review_route"] == "commit"
    assert res["current_chapter_text"] == "首轮正文内容"
    assert len(res["outline_level_issues"]) == 2
    assert [it["chapter_number"] for it in res["outline_level_issues"]] == [1, 2]
    assert res["outline_level_issues"][1]["reason"] == "设定偏差"

    # commit 路径写入 state["outline_level_issues"] 同样按章去重
    res_commit = graph_mod.review_triage_node({
        "current_chapter": 2,
        "current_volume": 1,
        "current_chapter_text": "重写正文",
        "current_chapter_quality": {
            "issues": [
                {"type": "world_consistency", "severity": "medium", "reason": "第2章新问题"},
            ]
        },
        "outline_level_issues": [
            {"chapter_number": 1, "type": "consistency", "severity": "medium", "reason": "第1章旧问题"},
            {"chapter_number": 2, "type": "world_consistency", "severity": "high", "reason": "第2章旧问题"},
        ],
    })
    assert res_commit["review_route"] == "commit"
    assert len(res_commit["outline_level_issues"]) == 2
    assert res_commit["outline_level_issues"][1]["reason"] == "第2章新问题"


def test_reviewer_node_prefers_runtime_brief_validator(monkeypatch):
    """P2: reviewer_node 应优先从 ChapterRuntime 读取 brief_validator，再回退 state。"""
    from unittest.mock import MagicMock
    from src.novel.agents import reviewer as rev_mod
    from src.novel.agents.runtime import ChapterRuntime
    from src.novel.models.critique_result import CritiqueResult

    rt_validator = MagicMock()
    rt_validator.validate_chapter.return_value = {
        "overall_pass": False,
        "pass_rate": 0.0,
        "item_results": [
            {
                "item_name": "main_conflict",
                "fulfilled": False,
                "expected": "交付关键证物",
                "evidence": "",
                "reason": "未交付关键证物",
            }
        ],
        "unfulfilled_items": ["main_conflict"],
        "suggested_debts": [],
    }
    state_validator = MagicMock()

    monkeypatch.setattr(
        rev_mod.Reviewer,
        "review",
        lambda self, chapter_text, **kw: CritiqueResult(
            chapter_number=kw.get("chapter_number", 3),
            issues=[],
        ),
    )
    monkeypatch.setattr(
        "src.llm.llm_client.create_llm_client",
        lambda _cfg=None: _StaticLLM("{}"),
    )
    runtime = ChapterRuntime(brief_validator=rt_validator)
    res = rev_mod.reviewer_node(
        {
            "config": {},
            "current_chapter": 3,
            "current_chapter_text": "正文内容" * 30,
            "current_chapter_outline": {"chapter_number": 3, "chapter_brief": {"goal": "交付证物"}},
            "brief_validator": state_validator,
        },
        config={"configurable": {"runtime": runtime}},
    )
    rt_validator.validate_chapter.assert_called_once()
    state_validator.validate_chapter.assert_not_called()
    issues = res["current_chapter_quality"]["issues"]
    assert any(it.get("type") == "brief_fulfillment" for it in issues)


def test_surname_drift_fixes_real_drift_and_preserves_counterexamples():
    """P0-1 & P1-1: 同名异姓校正只修高置信真漂移，绝不误伤别名、称谓或正常汉语词语，且 LineEditor 节点同步复检。"""
    from unittest.mock import MagicMock
    from src.novel.agents.line_editor import line_editor_node
    from src.novel.models.character import CharacterProfile
    from src.novel.tools.writer_postprocess import check_character_names, fix_surname_drift

    def _mk_char(name: str, alias: list[str] | None = None) -> CharacterProfile:
        return CharacterProfile(
            name=name,
            alias=alias or [],
            gender="男",
            age=35,
            occupation="修士",
            appearance={
                "height": "178cm",
                "build": "清癯",
                "hair": "束发",
                "eyes": "冷峻",
                "clothing_style": "青袍",
            },
            personality={
                "traits": ["冷静", "克制", "多疑"],
                "core_belief": "契约至上",
                "motivation": "维护宗门利益",
                "flaw": "轻敌",
                "speech_style": "简练",
                "catchphrases": [],
            },
        )

    # 反例 1: 3 字别名含称谓（叶长老/沈公子/钱掌柜）绝不能误改其他角色的称谓
    alias_chars = [
        _mk_char("叶知秋", alias=["叶长老"]),
        _mk_char("沈砚", alias=["沈公子"]),
        _mk_char("钱多", alias=["钱掌柜"]),
    ]
    honorific_text = "陈长老与李长老对视一眼，赵公子冷笑，王掌柜赔笑。"
    assert check_character_names(honorific_text, alias_chars) == honorific_text

    # 反例 2-6: 高频构词字与无左边界词组绝不能被误改
    idiom_cases = [
        (_mk_char("叶青山"), "天边青山如黛，远山含雾。"),
        (_mk_char("沈明远"), "黎明远处的天际泛起鱼肚白。"),
        (_mk_char("李逍遥"), "天地任逍遥，何必拘泥俗礼。"),
        (_mk_char("霍震天"), "一声惊雷震天，雨幕倾盆而下。"),
        (_mk_char("陆青云"), "凌青云之志，终须脚踏实地。"),
    ]
    for char, text in idiom_cases:
        assert check_character_names(text, [char]) == text, f"不应误改: {text}"

    # 反例 7: 存在两位同名角色时不自动替换；普通词“并无咎”不误伤
    chars = [_mk_char("谢无咎"), _mk_char("陆明远"), _mk_char("周明远")]
    assert "并无咎责" in check_character_names("此事并无咎责，谢无咎亦点头。", chars)
    assert "陈明远" in check_character_names("陈明远与陆明远同行。", chars)

    # 反例 8: 孤立单次出现且本名不在本章出现时，只告警不静默替换
    isolated = "三垣票号代理人，姜无咎。"
    assert check_character_names(isolated, chars) == isolated

    # 正例 1: 本名同章出现 + 左边界合法 → 校正漂移名
    drift_with_canonical = "谢无咎立在碑前。碑文末行却写着：姜无咎。并无咎责之意。"
    fixed1 = check_character_names(drift_with_canonical, chars)
    assert "姜无咎" not in fixed1
    assert fixed1.count("谢无咎") == 2
    assert "并无咎责" in fixed1

    # 正例 2: 本名未在本章出现，但同一漂移名在左边界处出现 ≥2 次 → 校正
    drift_repeated = "“姜无咎经手。”众人望去，姜无咎却已拂袖而去。"
    fixed2 = fix_surname_drift(drift_repeated, ["谢无咎"])
    assert "姜无咎" not in fixed2
    assert fixed2.count("谢无咎") == 2

    # P1-1: line_editor_node 精修后也执行同名异姓校验，且保护账本中已登记配角
    draft_text = "谢无咎站在山门石阶上，风吹动他青色道袍的下摆，周围众人屏息注视着那道泛着冷光的查封法旨。" * 5
    edited_with_drift = "谢无咎站在山门石阶上，“姜无咎”却忽然冷笑出声，风吹动他青色道袍的下摆，众人屏息注视法旨。" * 5
    fake_llm = _StaticLLM(edited_with_drift)
    rt = MagicMock()
    rt.enable_line_edit = True
    rt.get_llm.return_value = fake_llm
    rt.ledger = None
    out = line_editor_node(
        {
            "current_chapter": 1,
            "current_chapter_text": draft_text,
            "characters": [{"name": "谢无咎"}],
            "style_name": "wuxia.modern",
        },
        config={"configurable": {"runtime": rt}},
    )
    assert "姜无咎" not in out["current_chapter_text"]
    assert "谢无咎" in out["current_chapter_text"]


def test_openai_backend_minimax_m4_reasoning_effort_and_ceiling(monkeypatch):
    """P1-5 & P2-4/5/6/7: MiniMax-M4 默认 low（via extra_body）、显式覆盖/关闭、前缀模型、model=None、ceiling 与 fallback 清参。"""
    from unittest.mock import MagicMock
    from src.llm import llm_client as lc_mod
    from src.llm.openai_backend import OpenAIBackend
    from src.novel.config import LLMConfig, NovelConfig
    from src.novel.llm_utils import get_stage_llm_config

    def _run_chat(backend: OpenAIBackend, max_tokens: int | None = 2000) -> dict:
        captured: dict = {}
        fake_client = MagicMock()
        fake_choice = MagicMock()
        fake_choice.message.content = "ok"
        fake_choice.finish_reason = "stop"
        fake_resp = MagicMock(choices=[fake_choice], model=backend._model, usage=None)

        def _create(**kw):
            captured.update(kw)
            return fake_resp

        fake_client.chat.completions.create.side_effect = _create
        backend._client = fake_client
        backend.chat([{"role": "user", "content": "hi"}], max_tokens=max_tokens)
        return captured

    # 1. MiniMax-M4 默认 reasoning_effort="low" 通过 extra_body 传递（兼容旧版 openai SDK）
    b_m4 = OpenAIBackend({"model": "MiniMax-M4", "api_key": "test", "reasoning_token_overhead": 6000, "max_tokens_ceiling": 32768})
    kw = _run_chat(b_m4, max_tokens=8192)
    assert "reasoning_effort" not in kw
    assert kw["extra_body"]["reasoning_effort"] == "low"
    assert kw["max_tokens"] == 14192

    # 2. 带前缀模型名同样命中（如 MiniMaxAI/MiniMax-M4）
    b_pref = OpenAIBackend({"model": "MiniMaxAI/MiniMax-M4", "api_key": "test"})
    assert _run_chat(b_pref)["extra_body"]["reasoning_effort"] == "low"

    # 3. 显式覆盖与显式空串关闭
    b_med = OpenAIBackend({"model": "MiniMax-M4", "api_key": "test", "reasoning_effort": " MEDIUM "})
    assert _run_chat(b_med)["extra_body"]["reasoning_effort"] == "medium"

    b_off = OpenAIBackend({"model": "MiniMax-M4", "api_key": "test", "reasoning_effort": ""})
    assert "extra_body" not in _run_chat(b_off)

    # 4. 非 M4 模型不传 reasoning_effort；model=None 不抛 AttributeError
    b_other = OpenAIBackend({"model": "MiniMax-M2.5", "api_key": "test"})
    assert "extra_body" not in _run_chat(b_other)

    b_none = OpenAIBackend({"model": None, "api_key": "test"})
    assert b_none._model == "gpt-4o-mini"
    assert "extra_body" not in _run_chat(b_none)

    # 5. 调用方 max_tokens 大于 ceiling 时不会被反向压低
    b_ceil = OpenAIBackend({"model": "MiniMax-M4", "api_key": "test", "reasoning_token_overhead": 6000, "max_tokens_ceiling": 10000})
    assert _run_chat(b_ceil, max_tokens=12000)["max_tokens"] == 12000

    # 6. NovelConfig.llm.reasoning_effort 透传：None 不写入（保留 M4 自动 low），显式值原样透传
    cfg_default = NovelConfig(llm=LLMConfig(scene_writing="MiniMax-M4")).model_dump()
    stage_default = get_stage_llm_config({"config": cfg_default}, "scene_writing")
    assert "reasoning_effort" not in stage_default

    cfg_explicit = NovelConfig(llm=LLMConfig(scene_writing="MiniMax-M4", reasoning_effort="")).model_dump()
    stage_off = get_stage_llm_config({"config": cfg_explicit}, "scene_writing")
    assert stage_off["reasoning_effort"] == ""

    # 7. allow_fallback=True 切换 provider 时剥离 minimax 专属参数
    seen_fallback_cfg: dict = {}

    def _fake_create(provider: str, cfg: dict):
        if provider == "minimax":
            raise RuntimeError("missing minimax key")
        seen_fallback_cfg.update(cfg)
        return _StaticLLM("ok")

    monkeypatch.setattr(lc_mod, "_create_for_provider", _fake_create)
    monkeypatch.setattr(lc_mod, "_detect_provider", lambda: ("deepseek", {}))
    lc_mod.create_llm_client({
        "provider": "minimax",
        "model": "MiniMax-M4",
        "reasoning_effort": "low",
        "max_tokens_ceiling": 32768,
        "reasoning_token_overhead": 6000,
        "allow_fallback": True,
    })
    for key in ("reasoning_effort", "max_tokens_ceiling", "reasoning_token_overhead"):
        assert key not in seen_fallback_cfg


def test_chapter_commit_extractor_retry_merges_and_isolates_normalize(monkeypatch):
    """P1-6: 重试时合并首次账本增量、二次失败回退首次结果、_normalize 异常与 RuntimeError 不触发二次调用。"""
    import pytest
    from src.novel.services.chapter_commit_extractor import ChapterCommitExtractor

    class _SeqLLM:
        def __init__(self, items):
            self.items = list(items)
            self.calls = 0

        def chat(self, messages, **kwargs):
            idx = min(self.calls, len(self.items) - 1)
            self.calls += 1
            item = self.items[idx]
            if isinstance(item, Exception):
                raise item
            return LLMResponse(content=item, model="fake")

    # 1. 首次缺时空锚点但有 ledger_changes，二次补齐 handoff 但丢了 ledger_changes → 合并两者
    llm1 = _SeqLLM([
        '{"handoff": {"end_time": "", "end_location": "", "chapter_summary": "首轮"}, '
        '"beat_signature": {}, "ledger_changes": {"world_updates": [{"type": "new_location", "name": "青萍山"}]}}',
        '{"handoff": {"end_time": "戌初", "end_location": "晒谷场", "unresolved_moment": "降级函悬空", "chapter_summary": "债权人夜会"}, '
        '"beat_signature": {"beats": ["公开对账"], "scene_type": "对话"}, "ledger_changes": {}}',
    ])
    out1 = ChapterCommitExtractor(llm=llm1).extract(
        chapter_text="戌初晒谷场对账正文" * 20, chapter_number=3, title="债权人夜会"
    )
    assert llm1.calls == 2
    assert out1["handoff"]["end_location"] == "晒谷场"
    assert out1["handoff"]["end_time"] == "戌初"
    assert out1["ledger_changes"]["world_updates"][0]["name"] == "青萍山"

    # 2. 第二次调用返回坏 JSON 时回退到第一次有效结果（不丢首次账本）
    llm2 = _SeqLLM([
        '{"handoff": {"end_time": "", "end_location": "", "chapter_summary": "首轮摘要"}, '
        '"beat_signature": {"beats": ["公开对账"]}, "ledger_changes": {"world_updates": [{"name": "旧档库"}]}}',
        "NOT VALID JSON {{{",
    ])
    out2 = ChapterCommitExtractor(llm=llm2).extract(
        chapter_text="旧档库正文" * 20, chapter_number=2, title="旧档库"
    )
    assert llm2.calls == 2
    assert out2["handoff"]["chapter_summary"] == "首轮摘要"
    assert out2["ledger_changes"]["world_updates"][0]["name"] == "旧档库"

    # 3. _normalize 抛异常时不重复调用 LLM（通过 extract 降级到规则提取，只调 1 次 LLM）
    llm3 = _SeqLLM([
        '{"handoff": {"end_time": "午初", "end_location": "账房", "chapter_summary": "ok"}, "beat_signature": {}, "ledger_changes": {}}'
    ])
    ext3 = ChapterCommitExtractor(llm=llm3)
    monkeypatch.setattr(ext3, "_normalize", lambda *a, **kw: (_ for _ in ()).throw(ValueError("norm boom")))
    out3 = ext3.extract(chapter_text="午初账房正文" * 20, chapter_number=1, title="账房")
    assert llm3.calls == 1
    assert out3["handoff"]["chapter_number"] == 1

    # 4. 底层 RuntimeError（鉴权/超时/400）不重试，直接降级（只调 1 次 LLM）
    llm4 = _SeqLLM([RuntimeError("OpenAI API 调用失败: 401")])
    out4 = ChapterCommitExtractor(llm=llm4).extract(
        chapter_text="正文" * 20, chapter_number=1, title="测试"
    )
    assert llm4.calls == 1
    assert out4["handoff"]["chapter_number"] == 1


def test_reviewer_11_item_checklist_and_narrative_immersion_line_edit():
    """P1-2 & P1-3: Reviewer 11 项清单解析与缺失兼容、narrative_immersion 路由与 LineEditor 1.5x 上限。"""
    import json
    from src.novel.agents.line_editor import LineEditor
    from src.novel.agents.reviewer import Reviewer, _CHECKLIST_ITEMS
    from src.novel.models.critique_result import triage_issues

    assert len(_CHECKLIST_ITEMS) == 11
    assert _CHECKLIST_ITEMS[-1][1] == "narrative_immersion"

    # 1. 第 11 项 fail (high) 正确产出 CritiqueIssue 并命中 line_edit_triggers
    payload_11 = {
        "checklist": [
            {"id": i, "dimension": dim, "pass": dim != "narrative_immersion",
             "severity": "high" if dim == "narrative_immersion" else "low",
             "evidence": "全篇电报体碎段、缺感官描写" if dim == "narrative_immersion" else ""}
            for i, dim, _ in _CHECKLIST_ITEMS
        ],
        "strengths": ["逻辑清晰"],
        "specific_revisions": [],
        "overall_assessment": "偏平淡",
    }
    rev = Reviewer(_StaticLLM(json.dumps(payload_11, ensure_ascii=False)))
    res = rev.review("正文内容" * 30, chapter_number=1)
    triaged = triage_issues(res.issues)
    assert len(triaged["line_edit_triggers"]) == 1
    assert triaged["line_edit_triggers"][0]["type"] == "narrative_immersion"

    # 2. 旧版只返回 10 项 checklist 时向后兼容不报错、缺失第 11 项默认 pass
    payload_10 = {
        "checklist": [
            {"id": i, "dimension": dim, "pass": True, "evidence": ""}
            for i, dim, _ in _CHECKLIST_ITEMS[:10]
        ],
        "strengths": ["ok"],
        "specific_revisions": [],
        "overall_assessment": "ok",
    }
    res10 = Reviewer(_StaticLLM(json.dumps(payload_10, ensure_ascii=False))).review("正文内容" * 30, chapter_number=1)
    assert res10.issues == []

    # 3. LineEditor 收到 narrative_immersion 定向回流时，1.42x 扩写被放行（常规模式 1.35x 会拒绝）
    base = "山门晨雾未散，查封法旨已悬在石阶上方。" * 20  # 360 字
    enriched = base + ("檐角积雨顺着石阶滴落，外门弟子抱着药篓后退半步，指节泛白。" * 5)  # ~1.42x
    ed_normal = LineEditor(_StaticLLM(enriched))
    _, applied_norm, reason_norm = ed_normal.edit_chapter(base, chapter_number=1)
    assert applied_norm is False
    assert "length_ratio_out_of_bounds" in reason_norm

    ed_immersion = LineEditor(_StaticLLM(enriched))
    out_imm, applied_imm, _ = ed_immersion.edit_chapter(
        base,
        chapter_number=1,
        targeted_feedback=["[narrative_immersion] 全章偏干瘪，缺少感官细节与旁观者反应镜头"],
    )
    assert applied_imm is True
    assert len(out_imm) > len(base)


def test_chapter_planner_craft_fields_passthrough_and_update_brief():
    """P1-4, P1-7 & P2-1: _validate_scenes / _build_beat_sheet_from_brief / update_chapter_brief 全链路透传与 None 兼容。"""
    from src.novel.agents.chapter_planner import ChapterPlanner, _build_beat_sheet_from_brief
    from src.novel.models.chapter_brief import ChapterBrief, SceneSummary

    raw_scenes = [
        {
            "scene_number": 1,
            "title": "风雪对峙",
            "location": "客栈大堂",
            "time_anchor": "亥时初",
            "pov_character": "沈砚",
            "characters_involved": ["沈砚", "谢无咎"],
            "want": "试探对方真实底牌",
            "obstacle": "对方亮出官印施压",
            "turn": "主角反指印文瑕疵",
            "value_shift": "被动受制→反客为主",
            "subtext": "表面谈程序，实则逼对方暴露幕后委托方",
            "sensory_anchor": "冷雨敲窗、指尖微凉、灯芯爆花",
            "reaction_focus": "掌柜手顿在算盘上，周围茶客骤然安静",
            "exit_state": "对手被迫暂退",
            "summary": "大堂试探与反制",
            "mood": "反转",
            "target_words": 1000,
        },
        {
            # 缺失/None 戏剧字段应安全降级为空串
            "scene_number": 2,
            "title": "旧案复核",
            "location": "后院书房",
            "time_anchor": "亥时三刻",
            "value_shift": None,
            "subtext": None,
            "summary": "核对账册",
        },
    ]
    validated = ChapterPlanner._validate_scenes(raw_scenes, total_words=2400)
    assert validated[0]["value_shift"] == "被动受制→反客为主"
    assert validated[0]["sensory_anchor"] == "冷雨敲窗、指尖微凉、灯芯爆花"
    assert validated[1]["value_shift"] == ""
    assert validated[1]["subtext"] == ""

    brief = ChapterBrief(
        chapter_number=1,
        goal="撬开第一道缺口",
        scenes=[SceneSummary(**{k: v for k, v in s.items() if k in SceneSummary.model_fields}) for s in validated],
    )
    sheet = _build_beat_sheet_from_brief(brief, validated, "风雪对峙")
    rendered = sheet.format_for_writer()
    assert "情绪/价值翻转：被动受制→反客为主" in rendered
    assert "潜台词博弈：表面谈程序" in rendered
    assert "感官/物感锚点：冷雨敲窗" in rendered
    assert "情绪消化/反应镜头：掌柜手顿在算盘上" in rendered

    # update_chapter_brief / _scene_summary_to_plan_dict 不再丢弃 location/want/戏剧四件套
    planner = ChapterPlanner(None)
    proposal = planner.update_chapter_brief(brief, {"goal": "更新后的目标"})
    sp0 = proposal.scene_plans[0]
    assert sp0["location"] == "客栈大堂"
    assert sp0["want"] == "试探对方真实底牌"
    assert sp0["value_shift"] == "被动受制→反客为主"
    assert sp0["reaction_focus"] == "掌柜手顿在算盘上，周围茶客骤然安静"


def test_fast_slow_model_tiering_routes_auxiliary_stages_to_fast_model():
    """V3 Phase 1.1: 配置 fast_model 时，审稿/场记板提取/任务书校验走快模型，创作/精修保持主模型。"""
    from src.novel.config import LLMConfig, NovelConfig
    from src.novel.llm_utils import get_stage_llm_config

    cfg = NovelConfig(
        llm=LLMConfig(
            outline_generation="MiniMax-M4",
            character_design="MiniMax-M4",
            scene_writing="MiniMax-M4",
            fast_model="MiniMax-M3.1-Flash",
        )
    ).model_dump()
    state = {"config": cfg}

    assert get_stage_llm_config(state, "scene_writing")["model"] == "MiniMax-M4"
    assert get_stage_llm_config(state, "line_editing")["model"] == "MiniMax-M4"
    assert get_stage_llm_config(state, "quality_review")["model"] == "MiniMax-M3.1-Flash"
    assert get_stage_llm_config(state, "commit_extraction")["model"] == "MiniMax-M3.1-Flash"
    assert get_stage_llm_config(state, "brief_validation")["model"] == "MiniMax-M3.1-Flash"
    for stage in ("scene_writing", "line_editing", "quality_review", "commit_extraction", "brief_validation"):
        resolved = get_stage_llm_config(state, stage)
        assert "fast_model" not in resolved
        assert "commit_extraction" not in resolved


def test_entity_extractor_denoises_quantifiers_and_preserves_proper_nouns():
    """V3 Phase 1.2 & P0-2: 规则实体提取剥离量词/虚词残片，同时零误伤 14 个经典专有名词。"""
    from src.novel.services.entity_extractor import RuleBasedExtractor

    ext = RuleBasedExtractor()
    text = (
        "他自袖中取出一枚缺角印，又按住法镜，而受理印已落。"
        "他修炼《九阳真经》多年，来到青萍宗与青云山，手中长剑名为玄天剑。"
        "众人站在山门前，毫无办法。"
        "名录载：天道宗、人间界、天地会、万道宗、无极宗、不周山、"
        "如意城、浮云城、落日城、破天剑、点苍派、盖世帮、守山阁、无名岛。"
    )
    names = {e.canonical_name for e in ext.extract_entities(text, chapter=1)}
    for expected in (
        "九阳真经", "青萍宗", "青云山", "玄天剑",
        "天道宗", "人间界", "天地会", "万道宗", "无极宗", "不周山",
        "如意城", "浮云城", "落日城", "破天剑", "点苍派", "盖世帮", "守山阁", "无名岛",
    ):
        assert expected in names, f"专有名词被误伤或截断: {expected} (实际: {names})"
    for bad in ("枚缺角印", "一枚缺角印", "住法镜", "而受理印", "山门", "办法", "极宗", "周山", "苍派"):
        assert bad not in names, f"脏实体未过滤: {bad}"


def test_milestone_smart_match_and_clean_short_title_extraction():
    """V3 Phase 1.3: 里程碑支持摘要+双字词根匹配与 4 中 3 放行；立项提取干净短书名。"""
    from src.novel.pipeline import NovelPipeline
    from src.novel.services.milestone_tracker import MilestoneTracker

    # 1. 短书名提取
    long_theme = "《仙界破产清算人》：现代破产清算律师穿越成濒临倒闭的青萍宗外门账房，接手三百年飞升贷。"
    assert NovelPipeline._extract_clean_title({}, "仙侠", long_theme) == "仙界破产清算人"
    assert NovelPipeline._extract_clean_title({"title": "青萍重整录"}, "仙侠", long_theme) == "青萍重整录"
    assert NovelPipeline._extract_clean_title({}, "玄幻", "废柴逆袭") == "玄幻 - 废柴逆袭"

    # 2. 里程碑智能匹配：正文中写“资产估值虚高/重复计算利息/自动续贷”，摘要补足“本息核减”
    vols = [{
        "volume_number": 1,
        "start_chapter": 1,
        "end_chapter": 10,
        "narrative_milestones": [{
            "milestone_id": "vol1_m2",
            "description": "核减虚高本息并揭露重复计息与资产高估",
            "target_chapter_range": [2, 4],
            "verification_type": "auto_keyword",
            "verification_criteria": ["真实本息", "自动续贷", "重复计息", "资产高估"],
            "status": "pending",
        }],
    }]
    tracker = MilestoneTracker({"outline": {"volumes": vols}})
    done = tracker.check_milestone_completion(
        chapter_num=3,
        chapter_text="沈砚指出资产估值高估，且票号擅自自动续贷，同一笔收益重复计息。",
        chapter_summary="本章完成本息核减并揭露高估与续贷漏洞。",
    )
    assert done == ["vol1_m2"]

    # P1-3 反例：否定句与远距词根绝不能触发假阳性
    neg_cases = [
        (["击败魔尊"], "魔尊没有被击败，反而重伤了他。"),
        (["突破金丹"], "他尚未突破，金丹仍有裂纹。"),
        (["宗门大比"], "宗门弟子在擂台大比上争执不休。"),
    ]
    for kws, txt in neg_cases:
        t_neg = MilestoneTracker({
            "outline": {
                "volumes": [{
                    "volume_number": 1,
                    "start_chapter": 1,
                    "end_chapter": 5,
                    "narrative_milestones": [{
                        "milestone_id": "m_neg",
                        "description": "反例测试",
                        "target_chapter_range": [1, 5],
                        "verification_type": "auto_keyword",
                        "verification_criteria": kws,
                        "status": "pending",
                    }],
                }]
            }
        })
        assert t_neg.check_milestone_completion(chapter_num=1, chapter_text=txt) == [], f"不应假阳性命中: {kws} <- {txt}"


def test_outline_level_issues_dedup_and_volume_settlement():
    """V3 Phase 2.2: review_triage 与 VolumeDirector.settle_volume 对同源 outline_level_issues 去重收敛。"""
    from src.novel.agents.volume_director import VolumeDirector

    # review_triage 同章重复 outline issue 去重、不同章独立保留
    res = graph_mod.review_triage_node({
        "current_chapter": 3,
        "current_volume": 1,
        "current_chapter_text": "正文" * 20,
        "current_chapter_quality": {
            "issues": [
                {"type": "world_consistency", "severity": "high", "reason": "灵脉品阶前后不一致：第1章写下品，本章写中品"},
                {"type": "world_consistency", "severity": "high", "reason": "灵脉品阶前后不一致：第1章写下品，本章写中品"},
                {"type": "consistency", "severity": "medium", "reason": "新发现的独立设定问题"},
            ]
        },
        "outline_level_issues": [
            {"chapter_number": 2, "volume": 1, "type": "world_consistency", "severity": "high", "reason": "第2章旧问题"},
        ],
    })
    assert len(res["outline_level_issues"]) == 3
    assert [it["chapter_number"] for it in res["outline_level_issues"]] == [2, 3, 3]

    # VolumeDirector.settle_volume 同章重复去重、跨章保留审计记录
    vd = VolumeDirector(llm=None)
    report = vd.settle_volume(
        novel={
            "outline": {"volumes": [{"volume_number": 1, "title": "第一卷", "chapters": [1, 2, 3]}]},
            "chapters": [{"chapter_number": 1}, {"chapter_number": 2}, {"chapter_number": 3}],
            "outline_level_issues": [
                {"chapter_number": 1, "type": "world_consistency", "severity": "high", "reason": "灵脉品阶前后不一致"},
                {"chapter_number": 1, "type": "world_consistency", "severity": "high", "reason": "灵脉品阶前后不一致"},
                {"chapter_number": 3, "type": "consistency", "severity": "medium", "reason": "角色年龄偏差"},
            ],
        },
        volume_number=1,
    )
    assert len(report.outline_issues) == 2


def test_openai_backend_chat_stream_strips_split_think_tags():
    """V3 Phase 3.3 & P1-4: chat_stream 剥离跨 chunk 完整/孤立 </think>，并在提前 break 时关闭流。"""
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from src.llm.openai_backend import OpenAIBackend

    class _ClosableStream:
        def __init__(self, pieces):
            self._it = iter([
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=p))])
                for p in pieces
            ])
            self.closed = False

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._it)

        def close(self):
            self.closed = True

    backend = OpenAIBackend({"model": "MiniMax-M3.1-Flash", "api_key": "test"})
    assert backend._reasoning_effort == "low"
    fake_client = MagicMock()
    backend._client = fake_client

    # 1. 跨 chunk <think>...</think>
    s1 = _ClosableStream(["<thi", "nk>内部推理", "内容</th", "ink>\n  正文第一句。", "正文第二句。"])
    fake_client.chat.completions.create.return_value = s1
    out1 = "".join(backend.chat_stream([{"role": "user", "content": "hi"}]))
    assert out1 == "正文第一句。正文第二句。"
    assert s1.closed is True

    # 2. 孤立 </think>（跨 chunk 闭标签与尾随空白被干净剥离）
    s2 = _ClosableStream(["思考</th", "ink>\n   干净正文输出。"])
    fake_client.chat.completions.create.return_value = s2
    out2 = "".join(backend.chat_stream([{"role": "user", "content": "hi"}]))
    assert out2 == "干净正文输出。"
    assert "</think>" not in out2
    assert s2.closed is True

    # 3. 调用方中途 break 同样在 finally 关闭连接
    s3 = _ClosableStream(["第一段很长足够超过缓冲窗口的正文内容。", "第二段正文。"])
    fake_client.chat.completions.create.return_value = s3
    gen = backend.chat_stream([{"role": "user", "content": "hi"}])
    first_chunk = next(gen)
    gen.close()
    assert first_chunk
    assert s3.closed is True


def test_api_writers_room_sse_and_settings_key_forwarding(tmp_path: Path, monkeypatch):
    """V3 Phase 3 & P0-1/P0-3/P1-5: /writers-room、SSE 归属校验与响应头、test-key 及 extract_api_keys 白名单。"""
    import json
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from src.api.app import create_app
    from src.api.helpers import configure_task_queue, extract_api_keys
    from src.novel.storage.knowledge_graph import KnowledgeGraph
    from src.task_queue.db import TaskDB
    from src.task_queue.models import TaskStatus, TaskType

    ws = tmp_path / "ws"
    novel_dir = ws / "novels" / "novel_wr01"
    novel_dir.mkdir(parents=True)
    (novel_dir / "novel.json").write_text(
        json.dumps(
            {
                "novel_id": "novel_wr01",
                "title": "仙界破产清算人",
                "genre": "仙侠",
                "style_name": "wuxia.modern",
                "style_bible": {"narrative_pov": "第三人称有限视角"},
                "chapter_handoffs": {"1": {"end_location": "青萍宗旧档库", "end_time": "午初"}},
                "beat_registry": {"chapters": {"1": {"beats": ["山门拦封"], "scene_type": "对话"}}},
                "outline_level_issues": [{"chapter_number": 1, "type": "consistency", "severity": "medium", "reason": "待核对"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (novel_dir / "checkpoint.json").write_text(
        json.dumps(
            {
                "replan_counts": {"1": 0},
                "decisions": [{"agent": "LineEditor", "step": "line_edit", "decision": "第1章文字精修完成"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr("src.api.novel_routes.get_workspace", lambda: str(ws))
    db = TaskDB(tmp_path / "tasks.db")
    task = db.create_task(TaskType("novel_generate"), {"novel_id": "novel_wr01", "start_chapter": 1})
    db.update_progress(task.task_id, 1.0, "done")
    db.update_status(task.task_id, TaskStatus.completed)
    configure_task_queue(db, None)

    app = create_app()
    client = TestClient(app)

    # 1. /writers-room 正常返回
    resp = client.get("/api/novels/novel_wr01/writers-room")
    assert resp.status_code == 200
    body = resp.json()
    assert body["title"] == "仙界破产清算人"
    assert body["chapter_handoffs"]["1"]["end_location"] == "青萍宗旧档库"
    assert len(body["outline_level_issues"]) == 1
    assert body["recent_decisions"][0]["agent"] == "LineEditor"

    # 2. P0-1 & P1-5: SSE 正常推送 + 响应头 + 跨项目越权返回 404
    sse_ok = client.get(f"/api/novels/novel_wr01/tasks/{task.task_id}/events")
    assert sse_ok.status_code == 200
    assert sse_ok.headers.get("cache-control") == "no-cache"
    assert sse_ok.headers.get("x-accel-buffering") == "no"
    assert "event: progress" in sse_ok.text
    assert "event: done" in sse_ok.text

    sse_denied = client.get(f"/api/novels/novel_other/tasks/{task.task_id}/events")
    assert sse_denied.status_code == 404

    # 3. P0-3: extract_api_keys 允许 MINIMAX_API_KEY 和 KIMI_CODING_API_KEY
    fake_req = SimpleNamespace(
        headers={"x-api-keys": json.dumps({"MINIMAX_API_KEY": "sk-mm", "KIMI_CODING_API_KEY": "sk-kc", "EVIL_KEY": "x"})}
    )
    extracted = extract_api_keys(fake_req)
    assert extracted == {"MINIMAX_API_KEY": "sk-mm", "KIMI_CODING_API_KEY": "sk-kc"}

    # 4. test-key 对 minimax / kimi_coding 的路由校验（mock httpx.get）
    seen_urls: list[tuple[str, dict]] = []

    def _fake_get(url, headers=None, timeout=10.0):
        seen_urls.append((url, dict(headers or {})))
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr("httpx.get", _fake_get)
    r_mm = client.post("/api/settings/test-key", json={"provider": "minimax", "api_key": "sk-test"})
    assert r_mm.status_code == 200 and r_mm.json()["status"] == "ok"
    r_kc = client.post("/api/settings/test-key", json={"provider": "kimi_coding", "api_key": "sk-test"})
    assert r_kc.status_code == 200 and r_kc.json()["status"] == "ok"
    assert any("minimaxi.com" in u for u, _ in seen_urls)
    assert any("kimi.com/coding" in u and h.get("User-Agent") == "KimiCLI/1.0" for u, h in seen_urls)

    # 5. P2: KnowledgeGraph 对 "links" 与 "edges" 两种格式对称兼容加载
    kg_links_path = tmp_path / "kg_links.json"
    kg_edges_path = tmp_path / "kg_edges.json"
    kg_base = KnowledgeGraph()
    kg_base.add_character("c1", "沈砚")
    kg_base.add_character("c2", "谢无咎")
    kg_base.add_relationship("c1", "c2", "对立", intensity=8, chapter=1)
    kg_base.save(str(kg_links_path))
    raw_kg = json.loads(kg_links_path.read_text(encoding="utf-8"))
    edge_key = "links" if "links" in raw_kg else "edges"
    raw_edges = {k: v for k, v in raw_kg.items() if k != edge_key}
    raw_edges["edges"] = raw_kg[edge_key]
    kg_edges_path.write_text(json.dumps(raw_edges, ensure_ascii=False), encoding="utf-8")

    assert KnowledgeGraph.load(str(kg_links_path)).graph.number_of_nodes() == 2
    assert KnowledgeGraph.load(str(kg_edges_path)).graph.number_of_nodes() == 2







