"""ScriptedFakeLLM — 剧本化假 LLM，用于真 Agent + 假 LLM 的离线规模测试（Phase B1）。

与 ``tests/novel/conftest.py`` 的 ``make_llm_client``（静态 return_value）不同，
本模块的 fake 按 **system/user 消息内容路由** 到各 Agent 期望的响应 schema，
并为场景正文生成 **逐章/逐场景变化** 的中文文本（避免触发跨章 verbatim 检测、
章内段落去重和 post_writer sanitize 的误报/误删）。

路由规则总表（按匹配顺序，先 json_mode=True 再 json_mode=False）：

| kind                  | 匹配特征（system / user 子串）            | 消费方 |
|-----------------------|-------------------------------------------|--------|
| main_outline          | user: "完整三层大纲"                       | ProjectArchitect._generate_outline |
| volume_outline        | user: "卷生成详细的章节大纲"               | NovelDirector.generate_volume_outline（扩卷分批） |
| story_arc             | user: "叙事弧线生成结构"                   | ProjectArchitect._generate_single_arc |
| milestones            | user: "叙事里程碑"                         | NovelDirector.generate_volume_milestones |
| chapter_outline_fill  | user: "补全详细大纲"                       | pipeline_ops.outline_ops._fill_placeholder_outline |
| world                 | user: "世界观设定"                         | WorldService.create_world_setting |
| power_system          | user: "设计力量体系"                       | WorldService.define_power_system |
| character_list        | user: "提取所有主要角色"                   | CharacterService.extract_characters |
| character_profile     | user: "生成完整档案"                       | CharacterService.generate_profile |
| synopsis              | user: "主线故事骨架"                       | ProjectArchitect.propose_synopsis |
| style_bible           | system+user: "风格圣经"                    | StyleBibleGenerator.generate |
| chapter_brief         | system: "你是一位网文章节规划师"           | ChapterPlanner._call_llm |
| review                | system: "结构化审稿"                       | Reviewer._run_llm_critique |
| state_extraction      | system: "叙事状态分析师"                   | StateWriteback._extract_via_llm |
| beat_extraction       | system: "桥段登记员"                       | beat_registry.extract_beats |
| generic_json          | 其它 json_mode 调用（兜底 "{}"）           | — |
| scene_text            | system: "你是一位专业小说写手"             | Writer.generate_scene |
| prev_tail_summary     | system: "你是小说大纲助手"                 | prev_tail_summarizer.summarize_previous_tail |
| actual_summary        | system: "你是一位小说编辑助手"             | pipeline_ops.chapter_record._generate_actual_summary |
| generic_text          | 其它非 json 调用（兜底）                   | — |

设计要点
--------
* ``finish_reason`` 恒为 ``"stop"`` —— 避免 Writer._continue_if_truncated 续写循环。
* 场景正文以 ``(chapter_number, scene_number)`` 为随机种子，每段嵌入一个全局唯一
  序数句（"这是他踏上征途后的第 N 个清晨"），保证：
  - 同章场景间段落级去重（dedup_paragraphs）不会误删整段；
  - 跨章 15 字 verbatim 窗口不可能命中（Reviewer 兜底网静默）；
  - 正文不含 【】/数值增减等游戏 UI 元素（post_writer sanitize 无操作）。
* prev_tail_summary 用词与场景正文模板完全不重叠（15 字窗口校验安全）。
* main_outline 路由在**超长篇模式**（prompt 含"只需要生成第1卷的详细章节大纲"）
  只返回第 1 卷的章纲（章数取 prompt 指定值，如 500章/16卷 → 31 章），后续卷
  由 ``_extend_outline`` 真实扩卷——这是"扩卷跳卷"bug（按 30 章/卷硬编码反推
  next_volume，31≠30 时卷边界错位跳卷）的回归前置条件。非超长篇仍一次性返回
  全部章纲。
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any


@dataclass
class FakeLLMResponse:
    """与 ``src.llm.llm_client.LLMResponse`` 接口一致的最小响应。"""

    content: str
    model: str = "scripted-fake"
    usage: dict | None = None
    finish_reason: str | None = "stop"


# ---------------------------------------------------------------------------
# 文本语料池（玄幻题材，够泛化即可；重点是组合爆炸 -> 低重复率）
# ---------------------------------------------------------------------------

_PLACES = [
    "断魂崖", "青云镇", "寒潭谷", "古剑冢", "天机阁", "赤霞岭",
    "幽篁里", "龙渊泽", "白鹭洲", "苍梧山", "落星原", "听雨楼",
    "焚天壑", "碧波潭", "孤鸿堡", "千机城", "望月坡", "锁龙井",
    "紫竹林", "黑风峡", "琉璃境", "忘川渡", "惊雷台", "归墟海",
]

_MOTIFS = [
    "青铜古镜", "赤色翎羽", "残破剑谱", "墨色玉佩", "星砂吊坠", "千年古灯",
    "兽皮密卷", "生锈铜铃", "白玉簪子", "血色晶石", "无名骨笛", "青铜残剑",
    "龙凤玉珏", "乌木念珠", "鎏金符诏", "寒铁指环", "紫晶矿脉", "远古图腾",
    "半截石碑", "神秘种子", "银色面具", "黑色羽翼", "琉璃珠串", "龙骨残片",
]

_WEATHERS = [
    "晨雾弥漫", "暮色四合", "骤雨初歇", "飞雪漫天", "烈阳当空",
    "阴云低垂", "夜风萧瑟", "霜气凝重", "雷电交加", "星河璀璨",
]

_EVENTS = [
    "惊变", "试炼", "密谋", "对决", "觉醒", "逃亡", "结盟", "背叛",
    "传承", "围猎", "破局", "立威", "寻访", "守夜", "夺宝", "问心",
]

_MOODS = ["蓄力", "小爽", "大爽", "过渡", "虐心", "反转", "日常"]

# P1-1 桥段登记 fake 标签池：每章确定性取 2 个（按章号轮转），
# 保证相邻章标签不同 —— 集成测试据此断言 ch1 登记的标签出现在
# ch2 的负面清单与 Writer 禁止指令里。
_BEAT_LABELS = [
    "当众打脸", "秘境得宝", "偶遇强敌", "突破升级",
    "英雄救美", "身份揭露", "背叛反目", "逃亡追杀",
    "比武夺魁", "密谋布局", "拜师学艺", "久别重逢",
]

_BEAT_SCENE_TYPES = ["战斗", "对话", "探索", "修炼", "交易", "日常"]

# 场景正文句子模板。{n} 是全局段序数（保证跨章唯一），{place}/{motif}/
# {weather}/{event} 按种子选取。刻意不用 【】、不含 "忠诚度：71→79" 类模式。
_SCENE_TEMPLATES = [
    "{weather}，{place}的石阶上落满碎叶，他抬头望向远处若隐若现的灯火，掌心渗出细汗。",
    "怀中的{motif}忽然微微发烫，仿佛在回应某种遥远的召唤，他心头一凛，加快了脚步。",
    "这是他踏上征途后的第{n}个清晨，前路依旧模糊，但胸中那口气始终未曾散去。",
    "四下寂静，只有风穿过{place}的断壁，发出呜咽般的低鸣，令人脊背发凉。",
    "他想起临行前老者的叮嘱：{motif}现世之日，便是{event}之局开启之时，半分也错不得。",
    "远处传来沉闷的钟声，一下，又一下，敲得人心神不宁，仿佛有什么东西正在苏醒。",
    "他蹲下身，指尖拂过地面的刻痕，那些纹路弯弯曲曲，隐约组成一幅残缺的星图。",
    "汗水顺着下颌滴落，他却顾不得擦拭，只死死盯着黑暗深处那一点摇曳的光。",
    "片刻之后，他缓缓吐出一口浊气，将翻涌的心绪压下，眼神重新变得锐利而沉静。",
    "这一日的{place}注定不会平静，暗处的眼睛比明处的刀锋更多，也更冷。",
    "他低声道：既然已经走到这里，便没有回头的道理，天大的局也要闯上一闯。",
    "第{n}次日落之前，他必须做出抉择，是进是退，都将改写此后的命数。",
]

_SCENE_CLOSERS = [
    "他最后回望了一眼来路，转身没入更深的暮色里，再没有任何迟疑。",
    "尘埃缓缓落定，他将{motif}贴身收好，心中已有了计较，只待天亮便动身。",
    "风声渐息，他靠着冰冷的石壁闭上眼，任思绪沉入黑暗，静静等待下一个黎明。",
    "这一夜很长，可他知道自己撑得过去，因为最艰难的一步已经迈了出去。",
]

# 上章结尾摘要模板：词汇与场景模板零重叠（15 字 verbatim 校验安全），长度 <150。
_TAIL_SUMMARIES = [
    "前章事态暂告段落，主要人物各自收拢心绪，一桩未解的悬念被留给了下一章。",
    "此前的纷争暂告一段落，当事人带着新的疑问启程，暗处的布局者仍未现身。",
    "上一段的冲突已经收束，幸存者们重整旗鼓，而真正的答案依旧藏在迷雾之后。",
    "风波暂息，众人各怀心事散去，只留下一个意味深长的暗示等待后文揭晓。",
]


def _pick(rng: random.Random, pool: list[str]) -> str:
    return pool[rng.randrange(len(pool))]


class ScriptedFakeLLM:
    """剧本化假 LLM 客户端，接口与 ``LLMClient.chat`` 完全兼容。

    Attributes:
        call_count: 总调用次数。
        calls_by_kind: 按路由 kind 分类的调用计数（Counter）。
    """

    def __init__(self, *, seed: int = 20260814) -> None:
        self.call_count: int = 0
        self.calls_by_kind: Counter[str] = Counter()
        self._seed = seed
        self._para_counter = 0  # 全局段序数，保证跨章句子唯一
        self._chapter_used_sents: dict[int, set] = {}  # 章级整句排重集合
        # P1-1：捕获 Writer 场景 system prompt（供负面清单注入断言）
        self.scene_system_prompts: list[tuple[int, str]] = []

    # ------------------------------------------------------------------
    # LLMClient 接口
    # ------------------------------------------------------------------

    def chat(
        self,
        messages: list[dict],
        temperature: float = 0.7,
        json_mode: bool = False,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> FakeLLMResponse:
        self.call_count += 1
        system = ""
        user_parts: list[str] = []
        for m in messages or []:
            if not isinstance(m, dict):
                continue
            if m.get("role") == "system" and not system:
                system = str(m.get("content") or "")
            elif m.get("role") == "user":
                user_parts.append(str(m.get("content") or ""))
        user = "\n".join(user_parts)

        kind, content = self._route(system, user, json_mode)
        self.calls_by_kind[kind] += 1
        return FakeLLMResponse(
            content=content,
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            finish_reason="stop",
        )

    # ------------------------------------------------------------------
    # 路由
    # ------------------------------------------------------------------

    def _route(self, system: str, user: str, json_mode: bool) -> tuple[str, str]:
        if json_mode:
            if "完整三层大纲" in user:
                return "main_outline", self._json(self._main_outline(user))
            if "卷生成详细的章节大纲" in user:
                return "volume_outline", self._json(self._volume_outline(user))
            if "叙事弧线生成结构" in user:
                return "story_arc", self._json(self._story_arc(user))
            if "叙事里程碑" in user:
                return "milestones", self._json(self._milestones(user))
            if "补全详细大纲" in user:
                return "chapter_outline_fill", self._json(self._chapter_outline_fill(user))
            if "提取所有主要角色" in user:
                return "character_list", self._json(self._character_list())
            if "生成完整档案" in user:
                return "character_profile", self._json(self._character_profile(user))
            if "世界观设定" in user:
                return "world", self._json(self._world_setting())
            if "设计力量体系" in user:
                return "power_system", self._json(self._power_system())
            if "主线故事骨架" in user:
                return "synopsis", self._json(self._synopsis())
            if "风格圣经" in system or "风格圣经" in user:
                return "style_bible", self._json(self._style_bible())
            if "网文章节规划师" in system:
                return "chapter_brief", self._json(self._chapter_brief(user))
            if "结构化审稿" in system:
                return "review", self._json(self._review())
            if "叙事状态分析师" in system:
                return "state_extraction", self._json(self._state_extraction(user))
            if "桥段登记员" in system:
                return "beat_extraction", self._json(self._beat_extraction(user))
            return "generic_json", "{}"

        # 非 JSON 路由
        if "文字责编" in system:
            return "line_edit", self._line_edit(user)
        if "你是一位专业小说写手" in system:
            return "scene_text", self._scene_text(system)
        if "你是小说大纲助手" in system:
            return "prev_tail_summary", self._prev_tail_summary(user)
        if "你是一位小说编辑助手" in system:
            return "actual_summary", self._actual_summary(user)
        return "generic_text", "他沉默片刻，点了点头。"

    # ------------------------------------------------------------------
    # JSON 各 schema 生成器
    # ------------------------------------------------------------------

    @staticmethod
    def _json(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False)

    def _chapter_seed_rng(self, chapter: int, salt: int = 0) -> random.Random:
        return random.Random(self._seed + chapter * 1009 + salt * 9176)

    def _chapter_outline_entry(self, ch: int) -> dict:
        rng = self._chapter_seed_rng(ch)
        place = _PLACES[ch % len(_PLACES)]
        motif = _MOTIFS[(ch * 7 + 3) % len(_MOTIFS)]
        event = _EVENTS[ch % len(_EVENTS)]
        return {
            "chapter_number": ch,
            "title": f"{place}{event}·其{ch}",
            "goal": f"主角在{place}追查{motif}的来历，与暗处势力的冲突骤然升级（{ch}）",
            "key_events": [
                f"{motif}现世引出风波（{ch}）",
                f"{place}遭遇伏击，主角临危破局",
                f"神秘人留下关于{event}的暗示",
            ],
            "involved_characters": ["陆辰"],
            "plot_threads": [],
            "estimated_words": 2500,
            "mood": _MOODS[ch % len(_MOODS)],
            "storyline_progress": f"本章通过{place}的{event}推进主线，主角离目标更近一步（{ch}）",
            "chapter_summary": f"主角抵达{place}，意外卷入{motif}引发的风波，经历一番{event}后带着新线索离开（{ch}）。",
            "chapter_brief": {
                "main_conflict": f"{motif}的归属之争（{ch}）",
                "payoff": f"主角在{place}当众破局，扬眉吐气",
                "character_arc_step": f"从被动应对到主动出击（{ch}）",
                "foreshadowing_plant": [f"{motif}的真正来历"],
                "foreshadowing_collect": [],
                "end_hook_type": "悬疑",
            },
        }

    def _main_outline(self, user: str) -> dict:
        m_total = re.search(r"总章节数：(\d+)", user)
        m_vol = re.search(r"卷数量：(\d+)", user)
        # 超长篇模式：prompt 要求 chapters 只写第 1 卷（第1-N章）
        m_first = re.search(r"只需要生成第1卷的详细章节大纲（第1-(\d+)章", user)
        total = int(m_total.group(1)) if m_total else 5
        vcount = int(m_vol.group(1)) if m_vol else 1
        total = max(total, 1)
        vcount = max(1, min(vcount, total))

        # 幕：三等分
        bounds = [1]
        for i in range(1, 4):
            bounds.append(max(bounds[-1], round(total * i / 3)))
        acts = [
            {
                "name": f"第{'一二三'[i]}幕：{['启程', '争锋', '决战'][i]}",
                "description": f"第{'一二三'[i]}幕的主线推进（{bounds[i]}-{bounds[i + 1]}）",
                "start_chapter": bounds[i],
                "end_chapter": bounds[i + 1],
            }
            for i in range(3)
        ]

        # 卷：超长篇模式第 1 卷章数取 prompt 指定值（= total//vcount，可能
        # 与 30 的硬编码假设不一致，如 500章/16卷 → 31章/卷），剩余章节
        # 均分给其余卷（故意不整除，覆盖 31/32 混合的不均匀卷边界）；
        # 非超长篇（短篇/单卷）全部章节归第 1 卷。
        if m_first and vcount > 1:
            first_size = max(1, min(int(m_first.group(1)), total))
            base, extra = divmod(total - first_size, vcount - 1)
            sizes = [first_size] + [
                base + (1 if i < extra else 0) for i in range(vcount - 1)
            ]
        else:
            base, extra = divmod(total, vcount)
            sizes = [base + (1 if i < extra else 0) for i in range(vcount)]

        volumes = []
        start = 1
        for v, size in enumerate(sizes, start=1):
            end = start + size - 1
            volumes.append({
                "volume_number": v,
                "title": f"第{v}卷 风云渐起",
                "core_conflict": f"第{v}卷核心矛盾：{motif_conflict(v)}",
                "resolution": f"第{v}卷以主角破局收束",
                "chapters": list(range(start, end + 1)),
                # 额外字段：pydantic model_dump 会丢弃，但 MilestoneTracker /
                # _chapter_to_volume 直读原始 dict 时可用
                "start_chapter": start,
                "end_chapter": end,
            })
            start = end + 1

        # chapters：超长篇模式只产第 1 卷的详细章纲（真实 LLM 行为），
        # 后续卷由 pipeline._extend_outline 按需扩卷 —— 刻意走真实扩卷
        # 路径，回归"扩卷跳卷"（31≠30 卷边界错位）场景。
        if m_first and vcount > 1:
            chapter_nums = volumes[0]["chapters"]
        else:
            chapter_nums = list(range(1, total + 1))

        return {
            "main_storyline": {
                "protagonist": "陆辰",
                "protagonist_goal": "查明身世之谜并登上武道巅峰",
                "core_conflict": "暗处势力对上古遗宝的争夺",
                "character_arc": "从懵懂少年成长为独当一面的强者",
                "stakes": "若失败，亲友与宗门都将覆灭",
                "theme_statement": "命运掌握在自己手中",
            },
            "acts": acts,
            "volumes": volumes,
            "chapters": [self._chapter_outline_entry(i) for i in chapter_nums],
        }

    def _volume_outline(self, user: str) -> dict:
        m = re.search(r"章节号从\s*(\d+)\s*开始，到\s*(\d+)\s*结束", user)
        if m:
            start, end = int(m.group(1)), int(m.group(2))
        else:
            m2 = re.search(r"第\s*(\d+)\s*-\s*(\d+)\s*章", user)
            start, end = (int(m2.group(1)), int(m2.group(2))) if m2 else (1, 30)
        return {"chapters": [self._chapter_outline_entry(i) for i in range(start, end + 1)]}

    def _story_arc(self, user: str) -> dict:
        m = re.search(r"第\s*(\d+)\s*卷第\s*(\d+)\s*段叙事弧线", user)
        vol, num = (int(m.group(1)), int(m.group(2))) if m else (1, 1)
        return {
            "name": f"第{num}段·风起云涌",
            "hook": f"第{vol}卷第{num}段由一场意外冲突开启",
            "closure_method": "主角在关键对决中胜出，阶段性收束",
            "residual_question": "幕后之人的身份仍未揭晓",
        }

    def _milestones(self, user: str) -> dict:
        m_vol = re.search(r"第\s*(\d+)\s*卷", user)
        m_range = re.search(r"第\s*(\d+)\s*章\s*-\s*第\s*(\d+)\s*章", user)
        vol = int(m_vol.group(1)) if m_vol else 1
        start, end = (int(m_range.group(1)), int(m_range.group(2))) if m_range else (1, 30)
        mid = (start + end) // 2
        milestones = [
            {
                "milestone_id": f"vol{vol}_m1",
                "description": f"第{vol}卷开局冲突爆发，主角被迫入局",
                "target_chapter_range": [start, mid],
                "verification_type": "auto_keyword",
                "verification_criteria": ["冲突", "入局"],
                "priority": "critical",
            },
            {
                "milestone_id": f"vol{vol}_m2",
                "description": f"第{vol}卷中段真相初露，主角获得关键线索",
                "target_chapter_range": [mid, end],
                "verification_type": "auto_keyword",
                "verification_criteria": ["线索"],
                "priority": "normal",
            },
        ]
        if end - 2 >= start:
            milestones.append({
                "milestone_id": f"vol{vol}_m3",
                "description": f"第{vol}卷卷末对决，主角完成阶段性突破",
                "target_chapter_range": [end - 2, end],
                "verification_type": "auto_keyword",
                "verification_criteria": ["突破"],
                "priority": "high",
            })
        return {"milestones": milestones}

    def _chapter_outline_fill(self, user: str) -> dict:
        m = re.search(r"请为第\s*(\d+)\s*章", user)
        ch = int(m.group(1)) if m else 1
        entry = self._chapter_outline_entry(ch)
        return {
            "title": entry["title"],
            "goal": entry["goal"],
            "key_events": entry["key_events"],
            "mood": entry["mood"],
            "chapter_summary": entry["chapter_summary"],
        }

    @staticmethod
    def _character_list() -> dict:
        return {
            "characters": [
                {"name": "陆辰", "role": "主角"},
                {"name": "沈孤鸿", "role": "反派"},
                {"name": "苏晚晴", "role": "爱情线"},
                {"name": "莫九霄", "role": "导师"},
            ]
        }

    @staticmethod
    def _character_profile(user: str) -> dict:
        m = re.search(r"角色姓名：(\S+)", user)
        name = m.group(1) if m else "陆辰"
        return {
            "name": name,
            "alias": [],
            "gender": "男",
            "age": 18,
            "occupation": "散修",
            "appearance": {
                "height": "178cm",
                "build": "修长",
                "hair": "束起的黑发",
                "eyes": "目光锐利",
                "clothing_style": "青色劲装",
                "distinctive_features": ["眉心一点朱砂痣"],
            },
            "personality": {
                "traits": ["坚韧", "机敏", "重义"],
                "core_belief": "我命由我不由天",
                "motivation": "查明身世，守护身边人",
                "flaw": "容易轻信他人",
                "speech_style": "简洁直接",
                "catchphrases": [],
            },
            "character_arc": {
                "initial_state": "懵懂少年",
                "turning_points": [{"chapter": 1, "event": "命运转折", "change": "踏上征途"}],
                "final_state": "独当一面的强者",
            },
        }

    @staticmethod
    def _world_setting() -> dict:
        return {
            "era": "架空古代修仙世界",
            "location": "广袤的九州大陆，宗门林立",
            "terms": {"灵气": "天地间的本源能量", "宗门": "修士结成的势力", "遗宝": "上古流传的神秘器物"},
            "rules": ["修行者以灵气淬体", "境界不可逾越天道桎梏", "遗宝择主而栖"],
        }

    @staticmethod
    def _power_system() -> dict:
        names = ["凝气", "筑基", "开光", "融合", "金丹", "元婴", "出窍", "分神", "合体", "渡劫"]
        return {
            "name": "修炼境界",
            "levels": [
                {
                    "rank": i + 1,
                    "name": n,
                    "description": f"{n}期修士的特征描述",
                    "typical_abilities": [f"{n}御物", f"{n}护体"],
                }
                for i, n in enumerate(names)
            ],
        }

    @staticmethod
    def _synopsis() -> dict:
        return {
            "synopsis": "少年陆辰身怀上古遗宝之秘，被卷入各方势力的争夺，在追查身世的过程中一步步踏上武道巅峰。",
            "main_storyline": {
                "protagonist": "陆辰",
                "protagonist_goal": "查明身世之谜并登上武道巅峰",
                "core_conflict": "暗处势力对上古遗宝的争夺",
                "character_arc": "从懵懂少年成长为独当一面的强者",
                "stakes": "若失败，亲友与宗门都将覆灭",
                "theme_statement": "命运掌握在自己手中",
            },
        }

    @staticmethod
    def _style_bible() -> dict:
        return {
            "quantitative_targets": {
                "avg_sentence_length": [10, 30],
                "dialogue_ratio": [0.2, 0.4],
                "paragraph_length": [2, 5],
                "sensory_density": [2, 6],
                "exclamation_ratio": [0.0, 0.1],
            },
            "voice_description": "快节奏网文叙事，短句为主，情绪外放。",
            "exemplar_paragraphs": [
                "风从峡谷里灌进来，他没有退。退一步就是深渊，进一步才有活路。",
                "众人屏息。他抬手，剑光如匹练横空，斩碎了所有质疑。",
            ],
            "anti_patterns": ["堆砌辞藻", "长篇内心独白"],
        }

    def _chapter_brief(self, user: str) -> dict:
        m_ch = re.search(r"原始章纲（第\s*(\d+)\s*章）", user)
        m_tw = re.search(r"目标字数：(\d+)", user)
        ch = int(m_ch.group(1)) if m_ch else 1
        target = int(m_tw.group(1)) if m_tw else 2500
        per_scene = max(200, target // 3)
        rng = self._chapter_seed_rng(ch, salt=77)
        place = _PLACES[ch % len(_PLACES)]
        return {
            "revised_goal": f"推进{place}一线的核心冲突（{ch}）",
            "revision_reason": "no_revision",
            "opening_connection": f"紧接第{max(1, ch - 1)}章末定格画面，在{place}展开行动",
            "novelty_requirement": f"切换至{place}并以非武力博弈推进",
            "scenes": [
                {
                    "scene_number": s,
                    "title": f"{place}·{_EVENTS[(ch + s) % len(_EVENTS)]}",
                    "location": f"{place}·第{s}区域",
                    "time_anchor": f"第{ch}日{'清晨' if s == 1 else '午后' if s == 2 else '入夜'}",
                    "pov_character": "陆辰",
                    "want": f"查明{_pick(rng, _MOTIFS)}的线索",
                    "obstacle": f"遭遇暗处势力拦截（{ch}-{s}）",
                    "turn": f"借势反制并发现新破绽（{ch}-{s}）",
                    "exit_state": f"携关键线索转入下一节拍（{ch}-{s}）",
                    "summary": f"第{s}场：围绕{_pick(rng, _MOTIFS)}展开行动",
                    "characters_involved": ["陆辰"],
                    "mood": _MOODS[(ch + s) % len(_MOODS)],
                    "tension_level": 0.3 + 0.2 * s,
                    "target_words": per_scene,
                    "narrative_focus": ["描写", "动作", "心理"][s - 1],
                }
                for s in (1, 2, 3)
            ],
            "tone_notes": "节奏紧凑，书面语感凝练，章尾留悬。",
            "end_hook": f"就在众人以为尘埃落定之时，{place}深处忽然传来一声异响（{ch}）。",
            "end_hook_type": "悬疑",
        }

    @staticmethod
    def _line_edit(user: str) -> str:
        """从 LineEditor user prompt 中提取原稿并微调返回（保持字数安全围栏）。"""
        marker = "初稿（约"
        idx = user.find(marker)
        if idx != -1:
            nl = user.find("\n", idx)
            if nl != -1:
                body = user[nl + 1:]
                tail_marker = "\n\n请在不改动任何剧情事实"
                end_idx = body.find(tail_marker)
                if end_idx != -1:
                    body = body[:end_idx]
                cleaned = body.strip()
                if cleaned:
                    return cleaned
        return "夜色渐沉，风掠过青石檐角，众人各自收拢思绪，静待天明。"

    @staticmethod
    def _review() -> dict:
        # P0-2：Reviewer 审稿已 checklist 化，fake 返回全 pass 的合法 checklist
        # JSON（dimension 与 reviewer._CHECKLIST_ITEMS 对齐）。
        dimensions = [
            "pacing", "characterization", "world_consistency", "dialogue",
            "trope_overuse", "transition", "logic", "consistency",
            "cross_chapter_repetition", "prose_register", "narrative_immersion",
        ]
        return {
            "checklist": [
                {"id": i + 1, "dimension": d, "pass": True, "evidence": ""}
                for i, d in enumerate(dimensions)
            ],
            "strengths": ["场景推进清晰", "章尾收束完整"],
            "specific_revisions": [],
            "overall_assessment": "结构完整，节奏稳定，无硬伤。",
        }

    def _state_extraction(self, user: str) -> dict:
        m = re.search(r"第\s*(\d+)\s*章", user)
        ch = int(m.group(1)) if m else 1
        place = _PLACES[ch % len(_PLACES)]
        beat1 = _BEAT_LABELS[(ch * 2) % len(_BEAT_LABELS)]
        beat2 = _BEAT_LABELS[(ch * 2 + 1) % len(_BEAT_LABELS)]
        return {
            "handoff": {
                "end_time": f"第{ch}日入夜",
                "end_location": place,
                "present_characters": [
                    {
                        "name": "陆辰",
                        "location": place,
                        "physical_state": "气息平稳",
                        "emotion": "警觉克制",
                        "immediate_action": f"驻足查探{place}异动",
                    }
                ],
                "unresolved_moment": f"第{ch}章尾声于{place}出现异兆，局势悬而未决。",
                "facts_established": [f"陆辰于第{ch}章抵达{place}并掌握新线索"],
                "chapter_summary": f"陆辰在第{ch}章前往{place}查明异象并破解暗算。",
            },
            "beat_signature": {
                "setting_type": place,
                "conflict_type": _EVENTS[ch % len(_EVENTS)],
                "resolution_mode": ["以智破局", "借力打力", "战略撤退", "硬撼取胜"][ch % 4],
                "scene_type": _BEAT_SCENE_TYPES[ch % len(_BEAT_SCENE_TYPES)],
                "beats": [beat1, beat2],
            },
            "character_updates": [],
            "world_updates": [],
            "foreshadowing_planted": [],
            "foreshadowing_collected": [],
            "arc_updates": [],
            "outline_summary": f"主角在{place}经历关键冲突并取得阶段性进展（{ch}）。",
        }

    def _beat_extraction(self, user: str) -> dict:
        """P1-1 桥段登记路由：每章确定性 2 个标签（按章号轮转标签池）。

        相邻章标签必然不同，供集成测试断言"ch1 登记的标签进入 ch2
        负面清单 + Writer 禁止指令"。
        """
        m = re.search(r"第\s*(\d+)\s*章正文", user)
        ch = int(m.group(1)) if m else 1
        n = len(_BEAT_LABELS)
        return {
            "beats": [_BEAT_LABELS[(ch * 2) % n], _BEAT_LABELS[(ch * 2 + 1) % n]],
            "scene_type": _BEAT_SCENE_TYPES[ch % len(_BEAT_SCENE_TYPES)],
        }

    # ------------------------------------------------------------------
    # 非 JSON 生成器
    # ------------------------------------------------------------------

    def _scene_text(self, system: str) -> str:
        m = re.search(r"创作第\s*(\d+)\s*章「([^」]*)」中的第\s*(\d+)\s*个场景", system)
        if m:
            ch, scene = int(m.group(1)), int(m.group(3))
        else:
            m_ch = re.search(r"创作第\s*(\d+)\s*章", system)
            ch = int(m_ch.group(1)) if m_ch else 1
            scene = 1
        self.scene_system_prompts.append((ch, system))
        m_tw = re.search(r"目标\s*(\d+)\s*字", system)
        target = int(m_tw.group(1)) if m_tw else 800

        rng = random.Random(self._seed + ch * 1009 + scene * 31)
        place = _PLACES[ch % len(_PLACES)]
        motif = _MOTIFS[(ch * 7 + 3) % len(_MOTIFS)]
        event = _EVENTS[(ch + scene) % len(_EVENTS)]

        # 目标长度：贴近 target 但绝不触碰 hard_cap（=1.25*target）
        want = min(max(int(target * 0.88), 600), 2600)

        # 章级句子去重：多数模板不含 {weather}，(模板,填充) 组合仍可能撞句，
        # 而 Writer.generate_chapter 的段间去重以整句为单位，重复率 ≥60% 会
        # 整段删除。这里按"已产出句子集合"硬性排重：撞句时前缀时间状语扰动，
        # 直到唯一为止。
        used = self._chapter_used_sents.setdefault(ch, set())
        adverbs = ["此时", "霎时间", "俄顷", "少顷", "须臾", "转眼之间", "不多时", "片刻之后", "良久", "骤然间"]

        def _sentence(n: int, salt: int) -> str:
            ti = rng.randrange(len(_SCENE_TEMPLATES))
            cand = _SCENE_TEMPLATES[ti].format(
                n=n, place=place, motif=motif, event=event,
                weather=_pick(rng, _WEATHERS),
            )
            tries = 0
            while cand in used and tries < len(adverbs):
                cand = f"{adverbs[(salt + tries) % len(adverbs)]}，" + cand
                tries += 1
            if cand in used:  # 极端兜底：序数后缀
                cand = f"{cand[:-1]}（其{n}）。"
            used.add(cand)
            return cand

        paragraphs: list[str] = []
        total = 0
        while total < want:
            self._para_counter += 1
            n = self._para_counter
            sents = [_sentence(n, s) for s in range(rng.randrange(2, 4))]
            para = "".join(sents)
            paragraphs.append(para)
            total += len(para)

        # 收束句同样要保证同章跨场景唯一：按 (ch + scene) 轮转取下标，
        # 同章 3 个场景必然落到 3 个不同收束句上。
        closer = _SCENE_CLOSERS[(ch + scene) % len(_SCENE_CLOSERS)].format(motif=motif)
        paragraphs.append(closer)
        return "\n\n".join(paragraphs)

    @staticmethod
    def _prev_tail_summary(user: str) -> str:
        idx = len(user) % len(_TAIL_SUMMARIES)
        return _TAIL_SUMMARIES[idx]

    @staticmethod
    def _actual_summary(user: str) -> str:
        m = re.search(r"第\s*(\d+)\s*章「", user)
        ch = int(m.group(1)) if m else 1
        place = _PLACES[ch % len(_PLACES)]
        motif = _MOTIFS[(ch * 7 + 3) % len(_MOTIFS)]
        return (
            f"本章围绕{place}的风波展开，主角取得与{motif}相关的关键进展，"
            f"悬念随之指向更深的布局（其{ch}）。"
        )


def motif_conflict(vol: int) -> str:
    return f"{_MOTIFS[(vol * 5) % len(_MOTIFS)]}的争夺"


# ---------------------------------------------------------------------------
# 安装 helper：最小 patch 点
# ---------------------------------------------------------------------------

# 需要 patch 的 create_llm_client 命名空间：
# - src.llm.llm_client：所有"函数内局部 import"的调用点（pipeline / reviewer /
#   state_writeback / outline_ops / chapter_record / edit_service 等）在调用时
#   才解析模块属性，patch 源头即可全覆盖；
# - src.llm：__init__ re-export，覆盖 ``from src.llm import create_llm_client``
#   的局部 import 调用点；
# - writer / chapter_planner / tool_facade / edit_service：这四个模块是
#   **模块级 from-import**，名字已在各自命名空间绑定，必须单独 patch。
_PATCH_TARGETS = (
    "src.llm.llm_client.create_llm_client",
    "src.llm.create_llm_client",
    "src.novel.agents.writer.create_llm_client",
    "src.novel.agents.chapter_planner.create_llm_client",
    "src.novel.services.tool_facade.create_llm_client",
    "src.novel.services.edit_service.create_llm_client",
)


def install_fake_llm(fake: ScriptedFakeLLM, monkeypatch) -> ScriptedFakeLLM:
    """把 *fake* 安装到所有 ``create_llm_client`` 获取点。

    用法::

        @pytest.fixture
        def fake_llm(monkeypatch):
            return install_fake_llm(ScriptedFakeLLM(), monkeypatch)

    注意：``tests/novel/conftest.py`` 的 autouse fixture
    ``_stub_pa_outline_when_graph_mocked`` 也会 patch
    ``src.llm.llm_client.create_llm_client``。依赖本 fake 的测试应打
    ``@pytest.mark.no_stub_pa_outline`` 让该 fixture 直接跳过，避免 patch
    顺序竞争。
    """

    def _factory(config: dict | None = None) -> ScriptedFakeLLM:
        return fake

    for target in _PATCH_TARGETS:
        monkeypatch.setattr(target, _factory)
    return fake
