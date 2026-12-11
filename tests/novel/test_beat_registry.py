"""P1-1 桥段登记库 + brief 负面清单测试。

覆盖：
- BeatRegistry：登记幂等 / 持久化往返 / 旧 novel.json 兼容 / 损坏容忍
- 负面清单组装：近 N 章硬性禁止（ScaleProfile 窗口）+ 全书频次软性警告
- 抽取：规则降级、LLM 路径、LLM 异常降级
- ChapterPlanner：负面清单进规划 prompt + ChapterBrief 字段
- Writer：场景 system prompt 含显式禁止指令
- 集成：fake LLM 3 章闭环，ch1 登记的 beat 出现在 ch2 负面清单与
  Writer prompt
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.novel.agents.chapter_planner import ChapterPlanner
from src.novel.agents.writer import Writer
from src.novel.models.novel import ChapterOutline
from src.novel.models.world import WorldSetting
from src.novel.services.beat_registry import (
    BeatRegistry,
    extract_beats,
    extract_beats_rule_based,
    normalize_beats,
)

from .fake_llm import _BEAT_LABELS, FakeLLMResponse, ScriptedFakeLLM, install_fake_llm

pytestmark = [pytest.mark.no_stub_pa_outline]


# ---------------------------------------------------------------------------
# Stub LLM（捕获 messages，可控返回）
# ---------------------------------------------------------------------------


class _CaptureLLM:
    def __init__(self, content: str = "场景正文。他向前走去。"):
        self.calls: list[list[dict]] = []
        self._content = content

    def chat(self, messages, **kwargs):
        self.calls.append(messages)
        return FakeLLMResponse(content=self._content, finish_reason="stop")


def _make_outline(ch: int = 2) -> ChapterOutline:
    return ChapterOutline(
        chapter_number=ch,
        title=f"第{ch}章 试炼",
        goal="推进主线冲突",
        key_events=["冲突爆发"],
        estimated_words=2500,
        mood="蓄力",
    )


# ---------------------------------------------------------------------------
# BeatRegistry 登记 / 持久化
# ---------------------------------------------------------------------------


def test_record_idempotent_replace():
    """重写同章：整体替换而非追加；同内容重录返回 False。"""
    reg = BeatRegistry()
    assert reg.record(3, ["当众打脸", "秘境得宝"], "战斗") is True
    assert reg.record(3, ["偶遇强敌"], "对话") is True
    assert reg.beats_of(3) == ["偶遇强敌"]
    assert len(reg) == 1
    # 同内容重录：无变化
    assert reg.record(3, ["偶遇强敌"], "对话") is False
    assert reg.beats_of(3) == ["偶遇强敌"]


def test_record_normalizes_labels():
    """超长/空白/重复标签被清洗，超过 3 个被截断。"""
    reg = BeatRegistry()
    reg.record(1, [" 当众打脸 ", "当众打脸", "", "a" * 40, "秘境得宝", "偶遇强敌"])
    beats = reg.beats_of(1)
    assert beats[0] == "当众打脸"
    assert len(beats) == 3  # MAX_BEATS_PER_CHAPTER
    assert all(len(b) <= 16 for b in beats)


def test_persistence_roundtrip():
    """to_dict → novel_data → from_novel_data 往返一致。"""
    reg = BeatRegistry()
    reg.record(1, ["当众打脸"], "战斗")
    reg.record(2, ["秘境得宝", "突破升级"], "探索")
    novel_data = {"beat_registry": reg.to_dict()}
    restored = BeatRegistry.from_novel_data(novel_data)
    assert restored.beats_of(1) == ["当众打脸"]
    assert restored.beats_of(2) == ["秘境得宝", "突破升级"]
    assert restored.to_dict() == reg.to_dict()


def test_legacy_novel_json_without_registry_is_empty():
    """旧 novel.json 无 beat_registry 字段 → 空登记库，不报错。"""
    reg = BeatRegistry.from_novel_data({"outline": {}, "characters": []})
    assert len(reg) == 0
    assert reg.constraints_for_chapter(5, window=5, overuse_threshold=3) == {
        "forbidden_beats": [],
        "overused_beats": [],
    }
    # None / 非 dict 同样容忍
    assert len(BeatRegistry.from_novel_data(None)) == 0
    assert len(BeatRegistry.from_novel_data("junk")) == 0


def test_corrupt_entries_skipped():
    reg = BeatRegistry({
        "chapters": {
            "1": {"beats": ["当众打脸"], "scene_type": "战斗"},
            "bad": {"beats": ["x"]},
            "2": "not-a-dict",
            3: {"beats": "not-a-list"},
        }
    })
    assert reg.beats_of(1) == ["当众打脸"]
    assert reg.beats_of(3) == []
    assert len(reg) == 2  # "bad" key 与 "2" 的非 dict 条目被跳过


# ---------------------------------------------------------------------------
# 负面清单组装
# ---------------------------------------------------------------------------


def test_constraints_recent_window_hard_forbid():
    """近 N 章（window=5）的标签硬性禁止，窗口外的不在内。"""
    reg = BeatRegistry()
    labels = ["A", "B", "C", "D", "E", "F"]
    for i, label in enumerate(labels, start=1):
        reg.record(i, [f"桥段{label}"])
    cons = reg.constraints_for_chapter(7, window=5, overuse_threshold=0)
    # 窗口 [2,6]：B-F；A 在窗口外
    assert cons["forbidden_beats"] == ["桥段B", "桥段C", "桥段D", "桥段E", "桥段F"]
    assert cons["overused_beats"] == []


def test_constraints_overused_soft_warn():
    """全书频次 ≥K 软性警告；已在硬性禁止内的不重复列入。"""
    reg = BeatRegistry()
    # "当众打脸" 全书 4 次；其中 ch8 在近窗口内
    for n in (1, 3, 5, 8):
        reg.record(n, ["当众打脸"])
    reg.record(9, ["秘境得宝"])
    cons = reg.constraints_for_chapter(10, window=2, overuse_threshold=3)
    assert cons["forbidden_beats"] == ["当众打脸", "秘境得宝"]
    assert cons["overused_beats"] == []  # 高频但已在硬性禁止内 → 不重复

    # 窗口外的高频标签进 overused
    cons2 = reg.constraints_for_chapter(10, window=0, overuse_threshold=3)
    assert cons2["forbidden_beats"] == []
    assert cons2["overused_beats"] == ["当众打脸"]


def test_constraints_first_chapter_empty():
    reg = BeatRegistry()
    reg.record(1, ["当众打脸"])
    cons = reg.constraints_for_chapter(1, window=5, overuse_threshold=1)
    assert cons == {"forbidden_beats": [], "overused_beats": []}


# ---------------------------------------------------------------------------
# 抽取（规则降级 / LLM / 异常降级）
# ---------------------------------------------------------------------------


def test_extract_rule_based_keywords():
    text = "他站上擂台，拔剑与对手比试三百回合，最终夺得头名。众人目瞪口呆。"
    result = extract_beats_rule_based(text)
    assert "当众打脸" in result["beats"] or "比武夺魁" in result["beats"]
    assert len(result["beats"]) <= 3
    assert result["scene_type"]


def test_extract_empty_text():
    assert extract_beats("", 1, llm=None) == {"beats": [], "scene_type": ""}


def test_extract_via_llm():
    llm = _CaptureLLM(content='{"beats": ["秘境得宝", "偶遇强敌"], "scene_type": "探索"}')
    result = extract_beats("任意正文", 4, llm=llm)
    assert result == {"beats": ["秘境得宝", "偶遇强敌"], "scene_type": "探索"}
    # 确认走的是 json_mode LLM 调用
    assert llm.calls and "桥段登记员" in llm.calls[0][0]["content"]


def test_extract_llm_failure_falls_back_to_rule():
    class _BoomLLM:
        def chat(self, messages, **kwargs):
            raise RuntimeError("api down")

    text = "他突破境界，气息暴涨。"
    result = extract_beats(text, 2, llm=_BoomLLM())
    assert "突破升级" in result["beats"]


# ---------------------------------------------------------------------------
# ChapterPlanner：负面清单进 prompt + brief
# ---------------------------------------------------------------------------


def test_planner_brief_carries_beat_constraints():
    llm = _CaptureLLM(
        content=(
            '{"revised_goal": "推进冲突", "revision_reason": "no_revision",'
            ' "scenes": [{"scene_number": 1, "title": "s1", "summary": "x",'
            ' "characters_involved": [], "mood": "蓄力", "tension_level": 0.5,'
            ' "target_words": 800, "narrative_focus": "描写"}],'
            ' "tone_notes": "", "end_hook": "", "end_hook_type": "悬疑"}'
        )
    )
    planner = ChapterPlanner(llm, ledger=None)
    proposal = planner.propose_chapter_brief(
        novel={"characters": []},
        volume_number=1,
        chapter_number=2,
        chapter_outline=_make_outline(2),
        forbidden_beats=["当众打脸", "秘境得宝"],
        overused_beats=["突破升级"],
    )
    brief = proposal.brief
    assert brief.forbidden_beats == ["当众打脸", "秘境得宝"]
    assert brief.overused_beats == ["突破升级"]
    # 规划 prompt 中作为系统约束数据出现
    user_msg = llm.calls[0][1]["content"]
    assert "当众打脸" in user_msg and "秘境得宝" in user_msg
    assert "硬性禁止" in user_msg
    assert "突破升级" in user_msg and "软性警告" in user_msg
    # legacy 透传（Writer 经 current_chapter_outline.chapter_brief 读取）
    legacy = brief.to_legacy_chapter_brief()
    assert legacy["forbidden_beats"] == ["当众打脸", "秘境得宝"]
    assert legacy["overused_beats"] == ["突破升级"]


def test_planner_default_empty_constraints():
    llm = _CaptureLLM(
        content=(
            '{"revised_goal": "g", "scenes": [{"scene_number": 1, "summary": "x"}],'
            ' "tone_notes": "", "end_hook": "", "end_hook_type": ""}'
        )
    )
    planner = ChapterPlanner(llm, ledger=None)
    proposal = planner.propose_chapter_brief(
        novel={"characters": []},
        volume_number=1,
        chapter_number=1,
        chapter_outline=_make_outline(1),
    )
    assert proposal.brief.forbidden_beats == []
    assert proposal.brief.overused_beats == []
    assert "（登记库为空，无限制）" in llm.calls[0][1]["content"]


# ---------------------------------------------------------------------------
# Writer：场景 prompt 含显式禁止指令
# ---------------------------------------------------------------------------


def test_writer_prompt_contains_beat_prohibition():
    llm = _CaptureLLM()
    writer = Writer(llm)
    writer.set_chapter_brief({
        "main_conflict": "遗宝之争",
        "forbidden_beats": ["当众打脸", "秘境得宝"],
        "overused_beats": ["突破升级"],
    })
    writer.generate_scene(
        scene_plan={"scene_number": 1, "target_words": 800},
        chapter_outline=_make_outline(2),
        characters=[],
        world_setting=WorldSetting(era="架空", location="九州"),
        context="",
        style_name="webnovel.shuangwen",
    )
    system = llm.calls[0][0]["content"]
    assert "本章不得使用以下桥段及其变体" in system
    assert "当众打脸" in system and "秘境得宝" in system
    assert "全书已多次使用" in system and "突破升级" in system


def test_writer_prompt_without_beats_unchanged():
    llm = _CaptureLLM()
    writer = Writer(llm)
    writer.set_chapter_brief({"main_conflict": "遗宝之争"})
    writer.generate_scene(
        scene_plan={"scene_number": 1, "target_words": 800},
        chapter_outline=_make_outline(1),
        characters=[],
        world_setting=WorldSetting(era="架空", location="九州"),
        context="",
        style_name="webnovel.shuangwen",
    )
    system = llm.calls[0][0]["content"]
    assert "本章不得使用以下桥段" not in system


# ---------------------------------------------------------------------------
# 集成：fake LLM 3 章闭环
# ---------------------------------------------------------------------------


def test_beat_registry_end_to_end(tmp_path: Path, monkeypatch):
    """3 章闭环：ch1 登记的 beat 出现在 ch2 的负面清单与 Writer prompt。"""
    from src.novel.config import NovelConfig
    from src.novel.pipeline import NovelPipeline

    fake = install_fake_llm(ScriptedFakeLLM(), monkeypatch)
    ws = tmp_path / "workspace"
    ws.mkdir()
    pipeline = NovelPipeline(config=NovelConfig(), workspace=str(ws))

    created = pipeline.create_novel(
        genre="玄幻",
        theme="少年携上古遗宝逆天改命",
        target_words=7_500,  # 3 章
    )
    assert created["total_chapters"] == 3
    gen = pipeline.generate_chapters(created["project_path"], silent=True)
    assert gen["chapters_generated"] == [1, 2, 3], gen["errors"]

    # 1) 桥段抽取已合并进 ChapterCommitExtractor（state_extraction）或独立 beat_extraction
    assert (
        fake.calls_by_kind["beat_extraction"] + fake.calls_by_kind["state_extraction"]
    ) >= 3

    # 2) 登记库持久化到 novel.json，标签与 fake 路由一致
    fm = pipeline._get_file_manager()
    novel_id = created["novel_id"]
    novel_data = fm.load_novel(novel_id)
    raw = novel_data.get("beat_registry")
    assert raw and raw.get("chapters"), "novel.json 缺少 beat_registry"
    registry = BeatRegistry.from_novel_data(novel_data)
    n = len(_BEAT_LABELS)
    ch1_beats = [_BEAT_LABELS[2 % n], _BEAT_LABELS[3 % n]]
    assert registry.beats_of(1) == ch1_beats
    assert len(registry.beats_of(2)) == 2
    assert len(registry.beats_of(3)) == 2

    # 3) 负面清单组装：ch2 的硬性禁止 = ch1 标签（短篇档 window=5）
    cons = registry.constraints_for_chapter(2, window=5, overuse_threshold=3)
    assert cons["forbidden_beats"] == ch1_beats

    # 4) Writer 场景 prompt：ch2 含显式禁止指令 + ch1 标签；ch1 没有
    ch1_prompts = "\n".join(s for ch, s in fake.scene_system_prompts if ch == 1)
    ch2_prompts = "\n".join(s for ch, s in fake.scene_system_prompts if ch == 2)
    ch3_prompts = "\n".join(s for ch, s in fake.scene_system_prompts if ch == 3)
    assert "本章不得使用以下桥段" not in ch1_prompts
    assert "本章不得使用以下桥段" in ch2_prompts
    for label in ch1_beats:
        assert label in ch2_prompts, f"ch2 Writer prompt 缺少禁止标签 {label}"
    # ch3 的禁止清单应含 ch2 标签（滚动窗口）
    ch2_beats = [_BEAT_LABELS[4 % n], _BEAT_LABELS[5 % n]]
    for label in ch2_beats:
        assert label in ch3_prompts, f"ch3 Writer prompt 缺少禁止标签 {label}"


def test_normalize_beats():
    assert normalize_beats([" a ", "a", "", None, 123, "b"]) == ["a", "b"]
    assert normalize_beats("not-a-list") == []
