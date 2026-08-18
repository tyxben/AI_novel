"""桥段登记库（P1-1）：打"重复性高、桥段单一"痛点。

问题：LLM 收敛到模板桥段是分布问题，静态 prompt 约束（Writer 的
``_ANTI_REPETITION`` 文本块）无效——模型在每个章节独立采样时都会落回
训练分布的高频桥段。本模块把 Avoidance Decoding 的"登记-惩罚"思想落到
系统层：

1. **登记**：每章写后处理时抽取 1-3 个 beat 标签（"偶遇强敌""秘境得宝"
   级别的事件类型，不要具体情节描述）+ 场景类型，双写 state 引用 +
   ``novel.json`` 持久化（``novel_data["beat_registry"]``）。幂等：重写
   同章替换而非追加。
2. **负面清单**：``constraints_for_chapter`` 组装两级清单——
   近 N 章用过的标签（硬性禁止，N 走 ``ScaleProfile.beat_forbid_window``）
   + 全书频次 ≥K 的标签（软性警告，K 走 ``beat_overuse_threshold``）。
   pipeline 在 graph.invoke 前注入 ``state["beat_constraints"]``，
   ChapterPlanner 把它写进规划 prompt + ChapterBrief，Writer 拼场景
   prompt 时生成显式禁止指令。

旧 novel.json 兼容：缺 ``beat_registry`` 字段视为空登记库。

存储规模：长篇小说 500 章 × 3 标签 = 1500 条小字符串，全量保留明细，
频次统计读取时现算（O(总标签数)，可忽略）。
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any

log = logging.getLogger("novel")

# novel.json 中登记库的顶层 key
NOVEL_JSON_KEY = "beat_registry"

# 每章最多登记的 beat 标签数
MAX_BEATS_PER_CHAPTER = 3

# 单个标签的最大长度（防御 LLM 输出整句）
_MAX_LABEL_CHARS = 16

# ---------------------------------------------------------------------------
# 规则降级关键词表：无 LLM / LLM 失败时粗提 beat 标签
# ---------------------------------------------------------------------------

_BEAT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "偶遇强敌": ("强敌", "拦路", "挑衅", "找茬", "叫嚣"),
    "当众打脸": ("打脸", "嘲讽", "讥笑", "羞辱", "目瞪口呆", "哄堂大笑"),
    "秘境得宝": ("秘境", "宝物", "传承", "机缘", "洞府", "遗址"),
    "突破升级": ("突破", "晋级", "进阶", "觉醒", "顿悟"),
    "英雄救美": ("救下", "相救", "解围", "挺身而出"),
    "身份揭露": ("真实身份", "竟是", "竟然是", "原来是"),
    "背叛反目": ("背叛", "反目", "翻脸", "出卖", "倒戈"),
    "逃亡追杀": ("追杀", "逃亡", "逃命", "追击", "围杀", "突围"),
    "比武夺魁": ("比武", "擂台", "比试", "斗法", "对决"),
    "拜师学艺": ("拜师", "收徒", "指点", "传授"),
    "密谋布局": ("密谋", "布局", "谋划", "筹划", "设局"),
    "久别重逢": ("重逢", "久别", "再见故人"),
    "拍卖争夺": ("拍卖", "竞价", "争夺"),
    "结怨结仇": ("结怨", "结仇", "记恨", "梁子", "得罪"),
    "探秘寻宝": ("探索", "寻找", "线索", "追查", "追踪"),
}

_SCENE_TYPE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "战斗": ("战", "杀", "剑", "刀", "拳", "轰", "斩"),
    "修炼": ("修炼", "突破", "运功", "吐纳", "炼丹"),
    "对话": ("说道", "问道", "笑道", "叹道", "低声"),
    "探索": ("探索", "寻找", "进入", "深入", "发现"),
    "交易": ("拍卖", "购买", "交易", "换取", "出价"),
    "逃亡": ("逃", "追", "撤", "退走"),
}

# ---------------------------------------------------------------------------
# LLM 抽取 prompt（system 首句是 fake_llm 的路由特征，勿改措辞）
# ---------------------------------------------------------------------------

_EXTRACTION_SYSTEM_PROMPT = """\
你是小说桥段登记员。从章节正文中提炼本章使用的"桥段标签"——即事件类型级别的概括，不要具体情节描述。

要求：
- 输出 1-3 个桥段标签（beats），每个 4-8 字，用动宾或主谓短语，
  粒度对标：偶遇强敌、秘境得宝、当众打脸、突破升级、英雄救美、身份揭露、
  背叛反目、逃亡追杀、比武夺魁、拜师学艺、久别重逢
- 同一标签在全书中会被重复使用检测，所以标签要泛化到事件类型，
  禁止包含角色名、地名等一次性细节
- 再输出 1 个场景类型（scene_type），如：战斗 / 对话 / 修炼 / 探索 / 交易 / 逃亡 / 日常

输出严格 JSON（不要加额外文字）：
{"beats": ["桥段A", "桥段B"], "scene_type": "场景类型"}
"""


def normalize_beats(beats: Any) -> list[str]:
    """清洗 LLM / 规则产出的标签列表：去空、去重、截断、限量。"""
    if not isinstance(beats, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for b in beats:
        if not isinstance(b, str):
            continue
        label = b.strip().strip("。，、；; ")[:_MAX_LABEL_CHARS]
        if not label or label in seen:
            continue
        seen.add(label)
        out.append(label)
        if len(out) >= MAX_BEATS_PER_CHAPTER:
            break
    return out


def extract_beats_rule_based(chapter_text: str) -> dict:
    """规则降级：关键词表粗提 beat 标签 + 场景类型。

    无命中时返回空 beats（调用方跳过登记，不阻塞主流程）。
    """
    beats: list[str] = []
    if chapter_text:
        for label, keywords in _BEAT_KEYWORDS.items():
            if any(kw in chapter_text for kw in keywords):
                beats.append(label)
            if len(beats) >= MAX_BEATS_PER_CHAPTER:
                break
    scene_type = ""
    if chapter_text:
        best, best_hits = "", 0
        for st, keywords in _SCENE_TYPE_KEYWORDS.items():
            hits = sum(chapter_text.count(kw) for kw in keywords)
            if hits > best_hits:
                best, best_hits = st, hits
        scene_type = best
    return {"beats": beats, "scene_type": scene_type}


def extract_beats(
    chapter_text: str,
    chapter_number: int,
    llm: Any | None = None,
) -> dict:
    """抽取本章 beat 标签 + 场景类型（LLM 优先，规则降级）。

    Returns:
        ``{"beats": [...], "scene_type": str}``；两者都可能为空，
        调用方对空 beats 跳过登记。
    """
    if not chapter_text:
        return {"beats": [], "scene_type": ""}

    if llm is not None:
        try:
            from src.novel.utils import extract_json_from_llm

            response = llm.chat(
                messages=[
                    {"role": "system", "content": _EXTRACTION_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": (
                            f"第{chapter_number}章正文：\n"
                            f"{chapter_text[:4000]}"
                        ),
                    },
                ],
                temperature=0.2,
                json_mode=True,
                max_tokens=256,
            )
            if response and response.content:
                parsed = extract_json_from_llm(response.content)
                if isinstance(parsed, dict):
                    beats = normalize_beats(parsed.get("beats"))
                    scene_type = str(parsed.get("scene_type") or "")[:_MAX_LABEL_CHARS]
                    if beats:
                        return {"beats": beats, "scene_type": scene_type}
        except Exception as exc:
            log.warning("第%d章 beat LLM 抽取失败，降级规则提取: %s", chapter_number, exc)

    return extract_beats_rule_based(chapter_text)


class BeatRegistry:
    """全书桥段登记库。

    内部结构::

        {"chapters": {3: {"beats": ["当众打脸", ...], "scene_type": "战斗"}}}

    序列化（``to_dict``）后章节号 key 转为 str（JSON 兼容）；
    ``from_novel_data`` 容忍 str/int key 混合与损坏条目。
    """

    def __init__(self, data: dict | None = None) -> None:
        self._chapters: dict[int, dict[str, Any]] = {}
        if isinstance(data, dict):
            chapters = data.get("chapters")
            if isinstance(chapters, dict):
                for raw_num, entry in chapters.items():
                    try:
                        num = int(raw_num)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(entry, dict):
                        continue
                    self._chapters[num] = {
                        "beats": normalize_beats(entry.get("beats")),
                        "scene_type": str(entry.get("scene_type") or ""),
                    }

    # ------------------------------------------------------------------
    # 序列化
    # ------------------------------------------------------------------

    @classmethod
    def from_novel_data(cls, novel_data: dict | None) -> "BeatRegistry":
        """从 fm.load_novel() 的 dict 恢复；缺字段/损坏 → 空登记库。"""
        if not isinstance(novel_data, dict):
            return cls()
        return cls(novel_data.get(NOVEL_JSON_KEY))

    def to_dict(self) -> dict:
        return {
            "chapters": {
                str(num): {"beats": list(entry["beats"]), "scene_type": entry["scene_type"]}
                for num, entry in sorted(self._chapters.items())
            }
        }

    # ------------------------------------------------------------------
    # 写入（幂等）
    # ------------------------------------------------------------------

    def record(
        self,
        chapter_number: int,
        beats: list[str],
        scene_type: str = "",
    ) -> bool:
        """登记某章的 beat 标签。幂等：重录同章整体替换而非追加。

        Returns:
            True = 登记内容发生变化（新增或替换后不同）。
        """
        cleaned = normalize_beats(beats)
        entry = {"beats": cleaned, "scene_type": str(scene_type or "")[:_MAX_LABEL_CHARS]}
        if self._chapters.get(chapter_number) == entry:
            return False
        self._chapters[chapter_number] = entry
        return True

    def beats_of(self, chapter_number: int) -> list[str]:
        entry = self._chapters.get(chapter_number) or {}
        return list(entry.get("beats", []))

    def __len__(self) -> int:
        return len(self._chapters)

    # ------------------------------------------------------------------
    # 负面清单组装
    # ------------------------------------------------------------------

    def constraints_for_chapter(
        self,
        chapter_number: int,
        window: int,
        overuse_threshold: int,
    ) -> dict[str, list[str]]:
        """组装 *chapter_number* 的两级负面清单。

        - ``forbidden_beats``：近 *window* 章（[ch-window, ch-1]）用过的
          全部标签，硬性禁止；
        - ``overused_beats``：全书（当前章之前）出现频次 ≥ *overuse_threshold*
          的标签，软性警告。已在硬性禁止内的标签不重复列入。

        window / threshold ≤0 时对应清单为空（可用来整体关停）。
        """
        forbidden: list[str] = []
        seen: set[str] = set()
        if window > 0:
            lo = max(1, chapter_number - window)
            for n in range(lo, chapter_number):
                for b in self._chapters.get(n, {}).get("beats", []):
                    if b not in seen:
                        seen.add(b)
                        forbidden.append(b)

        overused: list[str] = []
        if overuse_threshold > 0:
            counts: Counter[str] = Counter()
            for n, entry in self._chapters.items():
                if n >= chapter_number:
                    continue
                counts.update(entry.get("beats", []))
            overused = [
                b for b, c in counts.most_common()
                if c >= overuse_threshold and b not in seen
            ]

        return {"forbidden_beats": forbidden, "overused_beats": overused}
