"""ScaleProfile 规模自适应阈值测试（Phase A3）。

覆盖：
1. 三档分界（章节数 / 字数两个维度 + 冲突优先级）
2. 短篇档与历史硬编码逐项等价（行为等价的核心保证）
3. from_project 防御（0 章 / None / 非法类型）
4. state 序列化往返（to_state / from_state / resolve_scale）
"""

from __future__ import annotations

import json

from src.novel.services.scale_profile import (
    MEDIUM_MAX_CHAPTERS,
    MEDIUM_MAX_WORDS,
    SHORT_MAX_CHAPTERS,
    SHORT_MAX_WORDS,
    ScaleProfile,
    resolve_scale,
)

# 历史硬编码值（短篇档必须逐项等价）——改这里等于改行为契约
_LEGACY_HARDCODED = {
    "recent_window": 5,
    "tail_excerpt_chars": 300,
    "scene_repeat_window": 5,
    "scene_repeat_min_char_freq": 3,
    "entity_merge_interval": 5,
    "stale_outline_gap": 5,
    "max_consecutive_failures": 3,
    "style_bible_sample_chapters": 5,
    "previous_summary_window": 30,
    "milestone_inject_max": 3,
}


class TestTierBoundaries:
    """三档分界判定。"""

    def test_short_by_chapters(self):
        p = ScaleProfile.from_project(total_chapters=SHORT_MAX_CHAPTERS, target_words=200_000)
        assert p.tier == "short"

    def test_short_by_words(self):
        p = ScaleProfile.from_project(total_chapters=50, target_words=SHORT_MAX_WORDS)
        assert p.tier == "short"

    def test_medium_by_both_above_short(self):
        p = ScaleProfile.from_project(total_chapters=50, target_words=100_000)
        assert p.tier == "medium"

    def test_medium_at_upper_boundary(self):
        p = ScaleProfile.from_project(total_chapters=MEDIUM_MAX_CHAPTERS, target_words=100_000)
        assert p.tier == "medium"
        p = ScaleProfile.from_project(total_chapters=50, target_words=MEDIUM_MAX_WORDS)
        assert p.tier == "medium"

    def test_long_by_chapters(self):
        p = ScaleProfile.from_project(total_chapters=MEDIUM_MAX_CHAPTERS + 1, target_words=100_000)
        assert p.tier == "long"

    def test_long_by_words(self):
        p = ScaleProfile.from_project(total_chapters=50, target_words=MEDIUM_MAX_WORDS + 1)
        assert p.tier == "long"

    def test_conflict_short_chapters_long_words_goes_long(self):
        """10 章 × 50 万字：任一维度超规格按更激进档走。"""
        p = ScaleProfile.from_project(total_chapters=10, target_words=500_000)
        assert p.tier == "long"


class TestShortTierLegacyEquivalence:
    """短篇档与历史硬编码逐项等价（默认行为等价保证）。"""

    def test_short_equals_legacy_hardcoded(self):
        p = ScaleProfile.short()
        for field, legacy in _LEGACY_HARDCODED.items():
            assert getattr(p, field) == legacy, f"{field}: {getattr(p, field)} != {legacy}"

    def test_from_project_small_fixture_equals_legacy(self):
        """小规模 fixture（现有测试的规模）必须走短篇档且值等价。"""
        p = ScaleProfile.from_project(total_chapters=5, target_words=10_000)
        assert p == ScaleProfile.short()

    def test_dataclass_defaults_equal_legacy(self):
        """裸构造默认值也必须是短篇档（outline_ops 缺省回退路径）。"""
        p = ScaleProfile()
        for field, legacy in _LEGACY_HARDCODED.items():
            assert getattr(p, field) == legacy


class TestTierValueOrdering:
    """长篇档放宽方向 sanity check（窗口只增不减）。"""

    def test_long_windows_not_narrower_than_short(self):
        s, lg = ScaleProfile.short(), ScaleProfile.long()
        for field in (
            "recent_window",
            "tail_excerpt_chars",
            "scene_repeat_window",
            "stale_outline_gap",
            "max_consecutive_failures",
            "style_bible_sample_chapters",
            "previous_summary_window",
            "milestone_inject_max",
        ):
            assert getattr(lg, field) >= getattr(s, field), field

    def test_medium_between_short_and_long(self):
        s, m, lg = ScaleProfile.short(), ScaleProfile.medium(), ScaleProfile.long()
        assert s.entity_merge_interval <= m.entity_merge_interval <= lg.entity_merge_interval
        assert s.previous_summary_window <= m.previous_summary_window <= lg.previous_summary_window


class TestFromProjectDefensive:
    """边界/非法输入防御。"""

    def test_zero_chapters(self):
        assert ScaleProfile.from_project(0).tier == "short"

    def test_none_chapters(self):
        assert ScaleProfile.from_project(None).tier == "short"

    def test_none_target_words(self):
        p = ScaleProfile.from_project(total_chapters=50, target_words=None)
        assert p.tier == "medium"

    def test_none_both(self):
        assert ScaleProfile.from_project(None, None).tier == "short"

    def test_negative_values(self):
        assert ScaleProfile.from_project(-5, -1000).tier == "short"

    def test_garbage_types(self):
        assert ScaleProfile.from_project("abc", "xyz").tier == "short"

    def test_zero_chapters_but_huge_words(self):
        """章数未知（0）但字数明确超规格 → 字数维度生效。"""
        assert ScaleProfile.from_project(0, 500_000).tier == "long"


class TestStateSerialization:
    """to_state / from_state / resolve_scale。"""

    def test_state_roundtrip(self):
        p = ScaleProfile.long()
        state = {"scale_profile": p.to_state()}
        # 必须可 JSON 序列化（checkpoint 安全）
        json.dumps(state)
        restored = ScaleProfile.from_state(state)
        assert restored == p

    def test_from_state_missing(self):
        assert ScaleProfile.from_state({}) is None
        assert ScaleProfile.from_state(None) is None

    def test_from_state_tolerates_runtime_object(self):
        p = ScaleProfile.medium()
        assert ScaleProfile.from_state({"scale_profile": p}) is p

    def test_from_state_corrupt(self):
        assert ScaleProfile.from_state({"scale_profile": {"tier": 123, "recent_window": "x"}}) is None
        assert ScaleProfile.from_state({"scale_profile": "garbage"}) is None

    def test_from_state_ignores_unknown_keys(self):
        raw = ScaleProfile.short().to_state()
        raw["future_field"] = 999
        p = ScaleProfile.from_state({"scale_profile": raw})
        assert p == ScaleProfile.short()

    def test_resolve_scale_priority(self):
        explicit = ScaleProfile.long()
        state = {"scale_profile": ScaleProfile.medium().to_state()}
        assert resolve_scale(state, explicit) is explicit
        assert resolve_scale(state) == ScaleProfile.medium()
        assert resolve_scale({}) == ScaleProfile.short()
        assert resolve_scale(None, None) == ScaleProfile.short()
