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


