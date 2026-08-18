"""规模自适应的生成阈值配置（Phase A3）。

将小说生成管线中散布的硬编码阈值（近 5 章上下文窗口、每 5 章实体别名
合并、连续 3 次失败中止、陈旧大纲 >5 章等）收敛为一个 ``ScaleProfile``
dataclass，按项目规模分三档：

- **短篇**（short）：≤15 章 或 ≤3 万字。所有取值与历史硬编码完全一致，
  保证既有小规模项目/测试 fixture 零行为变化。
- **中篇**（medium）：≤100 章 或 ≤30 万字（网文常规体量）。窗口维持短篇
  水平，仅放宽摊薄型阈值（实体合并频率、扩卷前文摘要条数）。
- **长篇**（long）：>100 章 或 >30 万字。窗口整体放宽，理由逐字段见
  ``long()`` 注释。

档位判定规则（``from_project``）：先判 long（任一指标超 medium 上限），
再判 short（任一指标落在 short 上限内），否则 medium。冲突情形
（如 10 章 × 50 万字）按更激进的一档走——章节数和字数任一维度超规格，
窗口需求都以超规格方为准。

防御：``total_chapters`` / ``target_words`` 传 0 或 None 视为"未知"，
落回 short（= 现状行为）。
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, fields
from typing import Any

log = logging.getLogger("novel")

# 档位分界（章节数 / 目标字数）
SHORT_MAX_CHAPTERS = 15
SHORT_MAX_WORDS = 30_000
MEDIUM_MAX_CHAPTERS = 100
MEDIUM_MAX_WORDS = 300_000


@dataclass(frozen=True)
class ScaleProfile:
    """规模自适应阈值集。字段默认值 = 短篇档 = 历史硬编码值。"""

    tier: str = "short"

    # --- 上下文窗口类 ---
    recent_window: int = 5
    """"最近 N 章"窗口：GlobalDirector 近期摘要、占位大纲补全的前文范围。"""

    tail_excerpt_chars: int = 300
    """补全大纲时取近章正文结尾的字符数（连续性锚点）。"""

    scene_repeat_window: int = 5
    """场景重复检测扫描的最近章数（标题单字统计窗口）。"""

    scene_repeat_min_char_freq: int = 3
    """场景重复警告触发门槛：单字在窗口内标题中出现次数下限（同时是最小样本量）。"""

    # --- 维护/节拍类 ---
    entity_merge_interval: int = 5
    """每 N 章执行一次实体别名合并（EntityService.merge_aliases）。"""

    stale_outline_gap: int = 5
    """陈旧大纲判定：大纲引用的章节号落后当前章超过 N 章即视为陈旧。"""

    max_consecutive_failures: int = 3
    """批量生成连续失败 N 章后中止。"""

    # --- 采样/注入类 ---
    style_bible_sample_chapters: int = 5
    """style_bible 迁移时取前 N 章作为风格基线样本。"""

    previous_summary_window: int = 30
    """扩卷时 _build_previous_summary 最多收录的前文章节数。"""

    milestone_inject_max: int = 3
    """里程碑逾期 critical 时强制注入 prompt 的最大条数。"""

    # --- 桥段负面清单类（P1-1 BeatRegistry） ---
    beat_forbid_window: int = 5
    """桥段硬性禁止窗口：近 N 章用过的 beat 标签进入 brief 负面清单。"""

    beat_overuse_threshold: int = 3
    """桥段过用软性警告门槛：全书频次 ≥K 的 beat 标签标记为 overused。"""

    # ------------------------------------------------------------------
    # 档位构造
    # ------------------------------------------------------------------

    @classmethod
    def short(cls) -> "ScaleProfile":
        """短篇档：与历史硬编码逐项等价。"""
        return cls(tier="short")

    @classmethod
    def medium(cls) -> "ScaleProfile":
        """中篇档（网文常规）：窗口与短篇一致，仅放宽摊薄型阈值。

        - entity_merge_interval 5→10：章节数上来后实体量增长，
          别名合并是近 O(n²) 的全表扫描，降频摊薄成本；
        - previous_summary_window 30→50：扩卷时给 NovelDirector
          更完整的前文，中篇已可能跨 2-3 卷。
        """
        return cls(
            tier="medium",
            entity_merge_interval=10,
            previous_summary_window=50,
            # 桥段负面清单：中篇篇幅拉长，近章禁止窗口与过用门槛同步放宽
            beat_forbid_window=10,
            beat_overuse_threshold=4,
        )

    @classmethod
    def long(cls) -> "ScaleProfile":
        """长篇档：窗口整体放宽。

        - recent_window 5→10 / tail_excerpt_chars 300→500：长篇伏笔与
          呼应跨度大，近章窗口加倍（tail 与 _prev_tail_summary 的 500 对齐）；
        - scene_repeat_window 5→10 且 scene_repeat_min_char_freq 3→4：
          扫描面加宽后同字偶然共现概率上升，提高触发门槛避免误报；
        - entity_merge_interval 5→20：实体注册表随章节线性膨胀，
          合并频率降到 1/4 以摊薄全表扫描成本；
        - stale_outline_gap 5→10：长篇大纲常合法引用十余章前的伏笔，
          5 章 gap 会误判为陈旧触发无谓重规划；
        - max_consecutive_failures 3→5：长批量中偶发 LLM 抖动概率更高，
          过早中止会让数百章的批量前功尽弃；
        - style_bible_sample_chapters 5→10：样本翻倍，风格基线更稳；
        - previous_summary_window 30→100：长篇扩卷跨度大，给足前文摘要；
        - milestone_inject_max 3→5：长篇单卷里程碑更多，允许多注入。
        """
        return cls(
            tier="long",
            recent_window=10,
            tail_excerpt_chars=500,
            scene_repeat_window=10,
            scene_repeat_min_char_freq=4,
            entity_merge_interval=20,
            stale_outline_gap=10,
            max_consecutive_failures=5,
            style_bible_sample_chapters=10,
            previous_summary_window=100,
            milestone_inject_max=5,
            # 桥段负面清单：长篇桥段消耗快，禁止窗口 5→15、过用门槛 3→5，
            # 避免同一事件类型在数百章里高频复用
            beat_forbid_window=15,
            beat_overuse_threshold=5,
        )

    # ------------------------------------------------------------------
    # 档位判定 / 序列化
    # ------------------------------------------------------------------

    @classmethod
    def from_project(
        cls,
        total_chapters: int | None,
        target_words: int | None = None,
    ) -> "ScaleProfile":
        """按项目规模（总章数 / 目标字数）判定档位。

        防御：0 / None / 非法类型视为"未知"（该维度不参与判定），
        两个维度都未知时落回短篇档（= 现状硬编码行为）。
        """
        try:
            chapters = max(int(total_chapters or 0), 0)
        except (TypeError, ValueError):
            chapters = 0
        try:
            words = max(int(target_words or 0), 0)
        except (TypeError, ValueError):
            words = 0

        ch_known = chapters > 0
        words_known = words > 0

        if (ch_known and chapters > MEDIUM_MAX_CHAPTERS) or (
            words_known and words > MEDIUM_MAX_WORDS
        ):
            return cls.long()
        if (ch_known and chapters <= SHORT_MAX_CHAPTERS) or (
            words_known and words <= SHORT_MAX_WORDS
        ):
            return cls.short()
        if ch_known or words_known:
            return cls.medium()
        return cls.short()

    def to_state(self) -> dict:
        """序列化为可 JSON 化的 dict，存入 checkpoint state。"""
        return asdict(self)

    @classmethod
    def from_state(cls, state: dict | None) -> "ScaleProfile | None":
        """从 checkpoint state 恢复；缺失/损坏时返回 None（调用方落短篇档）。

        同时容忍运行时直接塞入的 ``ScaleProfile`` 对象。
        """
        if not isinstance(state, dict):
            return None
        raw = state.get("scale_profile")
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, dict):
            return None
        valid_keys = {f.name for f in fields(cls)}
        try:
            profile = cls(**{k: v for k, v in raw.items() if k in valid_keys})
        except (TypeError, ValueError):
            log.debug("state.scale_profile 损坏，忽略: %r", raw)
            return None
        # dataclass 不做运行时类型校验，手动挡掉损坏数据
        if profile.tier not in ("short", "medium", "long"):
            log.debug("state.scale_profile tier 非法，忽略: %r", raw)
            return None
        if any(
            not isinstance(getattr(profile, f.name), int)
            for f in fields(cls)
            if f.name != "tier"
        ):
            log.debug("state.scale_profile 字段类型非法，忽略: %r", raw)
            return None
        return profile


def resolve_scale(state: dict | None, scale: "ScaleProfile | None" = None) -> ScaleProfile:
    """统一的 profile 解析顺序：显式参数 > state 恢复 > 短篇档默认。

    供 pipeline_ops 显式传参风格的函数使用：新增 keyword 参数默认 None，
    老调用方/测试 patch 不受影响（落回短篇档 = 现状硬编码值）。
    """
    if scale is not None:
        return scale
    return ScaleProfile.from_state(state) or ScaleProfile.short()
