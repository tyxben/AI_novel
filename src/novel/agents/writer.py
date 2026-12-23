"""Writer Agent - 章节正文生成

负责根据场景计划、角色档案、世界观设定和上下文，
逐场景生成章节正文，并支持基于反馈的重写。
"""

from __future__ import annotations

import logging
import re as _re
from datetime import datetime, timezone
from typing import Any, Optional

try:
    from langchain_core.runnables import RunnableConfig
except ImportError:  # pragma: no cover
    RunnableConfig = dict  # type: ignore[misc, assignment]

from src.llm.llm_client import LLMClient, LLMResponse, create_llm_client
from src.novel.llm_utils import get_stage_llm_config
from src.novel.models.chapter import Chapter, Scene
from src.novel.models.chapter_handoff import ChapterBeatSheet, ChapterHandoff
from src.novel.models.character import CharacterProfile
from src.novel.models.novel import ChapterOutline
from src.novel.models.world import WorldSetting
from src.novel.templates.style_presets import default_style_for_genre, get_style
from src.novel.tools.writer_postprocess import (
    DEDUP_HARD_DELETE as _DEDUP_HARD_DELETE,  # noqa: F401
    DEDUP_STRIP_OVERLAP as _DEDUP_STRIP_OVERLAP,  # noqa: F401
    SYSTEM_UI_ALLOWLIST as _SYSTEM_UI_ALLOWLIST_NEW,
    SYSTEM_UI_PATTERNS as _SYSTEM_UI_PATTERNS_NEW,
    check_character_names as _module_check_character_names,
    dedup_paragraphs as _module_dedup_paragraphs,
    sanitize_chapter_text as _module_sanitize_chapter_text,
    trim_to_hard_cap as _module_trim_to_hard_cap,
)
from src.novel.utils import count_words, truncate_text

log = logging.getLogger("novel")

# ---------------------------------------------------------------------------
# 系统 UI 元素清洗（移除游戏化系统提示，避免污染叙事文本）
# ---------------------------------------------------------------------------

# Patterns for system UI elements that should not appear in narrative text
_SYSTEM_UI_PATTERNS = _SYSTEM_UI_PATTERNS_NEW
_SYSTEM_UI_ALLOWLIST = _SYSTEM_UI_ALLOWLIST_NEW
_sanitize_chapter_text = _module_sanitize_chapter_text

# 续写相关常量
_MAX_CONTINUATIONS = 3  # 最多续写次数，防止无限循环

# ---------------------------------------------------------------------------
# 反 AI 味指令（写入每个 scene prompt）
# ---------------------------------------------------------------------------

_ANTI_AI_FLAVOR = (
    "【自然活人语感与反 AI 味底线（两极都要避开）】\n"
    "- 避开“低级口水腔”：杜绝播报腔与现代网络段子词（如“说实话”“老实讲”“不得不说”“简直了”“话说回来”），禁用“内心翻涌/莫名的力量/不由得/深深的/满满的/一股莫名的”等陈词滥调\n"
    "- 严禁“高级 AI 极简装逼腔”（重中之重！）：\n"
    "  1) 严禁高频使用「不是 A，而是/更像 B」「没有 A，没有 B，只有 C」「我不 X，我只 Y」等否定排比句式（整章合计最多 1 次！直接描写眼前发生的事与具体物感，不要靠否定排比硬凑文青格调）；\n"
    "  2) 严禁全员共用一张“冷峻五字金句嘴”（不要动不动三五个字一句、句句对偶押韵、人人像格言机器一样抖机灵）；\n"
    "  3) 恢复活人烟火气与语流舒展度：叙述用 25–60 字的自然复句从容铺陈，把人群动静、神态转变与人情世故写透；不同角色说话要有各自的长度、停顿、绕弯试探、客套或火气，只有极少数关键时刻才用短句落锤。\n"
    "- 情绪与紧张感通过具体动作、神态、语调变化与环境映照呈现，不直白播报“他非常愤怒/害怕/震惊”\n"
)

_ANTI_REPETITION = (
    "【反重复与叙事推进原则】\n"
    "1. 禁止重复前文已经写过的同类事件、桥段套路或比喻意象；前文已交代的信息直接向前推进，不再复述\n"
    "2. 每个节拍必须带来新的局势变化、信息增量或关系位移\n"
    "3. 不同角色语言节奏、用词克制度与表达方式必须有清晰区分，禁止不同角色说出雷同句式\n"
)

_NARRATIVE_LOGIC = (
    "【叙事因果与事实一致性】\n"
    "1. 角色行动遵循因果链（动机→行动→阻力→后果），禁止无铺垫巧合（deus ex machina）强行破局\n"
    "2. 出场角色的去向、伤势、生死与承诺必须前后自洽；已死或已离场角色不可违背设定出场\n"
    "3. 时间、地点、距离、数量等具体事实严格与前文及场记板一致\n"
)

_CHARACTER_NAME_LOCK = (
    "【角色名称锁定 — 绝对禁止违反】\n"
    "1. 每个角色只能使用【角色档案】中定义的名字，禁止自行给角色起新名字、加姓氏或改名\n"
    "2. 禁止使用占位符称呼：禁止写「角色A」「女学生B」「老人C」「男子D」「路人甲」等编号式称呼\n"
    "3. 如果需要引入新的路人/NPC，可以用职业/特征称呼（如「收银员」「保安」），但同一个NPC前后称呼必须一致\n"
    "4. 角色名字一旦出现在前文中，后续必须使用完全相同的名字，不能缩写或扩展（如「小玲」不能变成「李小玲」）\n"
)

# ---------------------------------------------------------------------------
# 正面写作指导（提升文笔质量、细节和逻辑）
# ---------------------------------------------------------------------------

_CINEMATIC_NARRATIVE_CRAFT = (
    "【电影级叙事质感、节奏起伏与画面血肉 — 必须落实】\n"
    "1. **段落呼吸与景别节奏（严禁把叙事写成干瘪清单）**：\n"
    "   - 常规场景铺陈、感官氛围与心理博弈使用 60–150 字的中长段，将动作、环境质感与人物反应揉进同一镜头；\n"
    "   - 严禁把条款、线索或事件写成逐行报账的项目清单，也不要连续 4 段以上一行一句的干瘪电报体（信息应融入人物动作、神态与交锋中）；\n"
    "   - 仅在骤然反转、关键落锤或窒息留白的瞬间使用单句短段制造视听冲击。\n"
    "2. **高潮慢镜头与蓄势起伏（Scene → Sequel 交替）**：\n"
    "   - 不可从头到尾匀速平推；每章至少 1–2 个核心转折点必须经历「蓄势压迫 → 细节特写（呼吸、视线、器物微响）→ 破局反转 → 反应与余韵」；\n"
    "   - 在重大压力或变故后，给视角人物留出 1–2 段贴身内心权衡与赌注盘算（Sequel），让读者切身感到风险、人物体温与性格锋芒，绝不把人物写成毫无波澜的播报机器。\n"
    "3. **潜台词交锋（严禁一问一答流水账）**：\n"
    "   - 角色不会老老实实直白问答；对话要带立场试探、身份压迫、反讽、打断、回避或反客为主，并在台词间穿插契合情境的微动作传递言外之意。\n"
    "4. **具象物感与旁观者反应镜头（Reaction Shot）**：\n"
    "   - 每个场景至少落地 2 种具体感官质感（光影温度、气味、材质触感、远近声响），让人物与真实器物/环境互动，杜绝真空舞台；\n"
    "   - 高潮交锋时，善用周围人物、下属或旁观者的神态变化、姿态异动或瞬间沉默来侧面烘托冲击力，代替空洞的情绪宣告。\n"
)

_CINEMATIC_NARRATIVE_CRAFT_SHORT_PARA = (
    "【快节奏叙事质感与画面血肉 — 必须落实】\n"
    "1. **保持明快段落节奏，但拒绝干瘪事件流水账**：允许使用短促有力的段落推进爽点，但不能把场景写成纯问答机或干巴巴的项目清单，关键动作必须伴随画面细节与物理反馈。\n"
    "2. **蓄势→反转→余韵**：每章高潮前需给足压迫感，反转落锤后写出对手的失态细节与周围人的即时反应镜头，放大情绪冲击。\n"
    "3. **潜台词与角色锋芒**：角色对话带立场交锋、嘲讽或试探，按身份区分口吻；每个场景至少嵌入 2 种具体感官细节，杜绝真空舞台。\n"
)

def _narrative_craft_for_style(style_name: str) -> str:
    """按风格预设返回对应的电影级叙事指导（爽文/校园轻小说保短段节奏，其余用中长段呼吸）。"""
    if style_name in ("webnovel.shuangwen", "light_novel.campus"):
        return _CINEMATIC_NARRATIVE_CRAFT_SHORT_PARA
    return _CINEMATIC_NARRATIVE_CRAFT


_CRAFT_QUALITY = (
    "【写作质量要求 — 必须遵守】\n"
    "1. **展示而非陈述（Show Don't Tell）**：\n"
    "   - 错误示范：「他很害怕」 → 正确：「他的手指不受控制地颤抖，嘴唇咬出了血痕」\n"
    "   - 错误示范：「她很生气」 → 正确：「她把茶杯重重搁在桌上，杯底在桃木面上磕出一道白印」\n"
    "   - 情绪必须通过具体的身体反应、微表情、小动作来传达，禁止直接写情绪词\n"
    "2. **感官细节**：每个场景至少调动2种以上感官（视觉+听觉/嗅觉/触觉/味觉）\n"
    "   - 室内场景写出光线质感、温度变化、物品触感\n"
    "   - 室外场景写出天气体感、地面质地、远近声音层次\n"
    "   - 战斗场面写出冲击力的物理反馈（地面震颤、气流扰动、关节酸麻）\n"
    "3. **因果逻辑链 — 每个行为必须有动机，每个结果必须有原因**：\n"
    "   - 角色做出决定前，必须交代他的顾虑、信息和权衡过程\n"
    "   - 角色改变态度，必须有具体的触发事件（一句话、一个发现、一次冲突）\n"
    "   - 战斗/冲突中的胜负翻转必须有铺垫：利用环境、对手的弱点、之前埋下的伏笔\n"
    "   - 禁止「突然」「忽然」解决问题（deus ex machina），所有转折必须可追溯\n"
    "4. **对话要有潜台词**：\n"
    "   - 人物不会直接说出自己的真实意图。想要求助的人会绕弯子，心虚的人会岔开话题\n"
    "   - 每句对话至少承担两个功能：推进剧情+揭示性格 / 传递信息+暗示情绪\n"
    "   - 对话间插入微动作（搅咖啡、整理衣角、回避视线）来表达言外之意\n"
    "5. **场景节奏**：\n"
    "   - 紧张交锋时句式收紧、动词密集，但仍保持连贯自然的叙事呼吸，不要写成两三个字一顿的破碎电报句\n"
    "   - 舒缓或铺垫场景用从容的中长句细写环境、人群声气与人物心理微澜，让文字有人的体温\n"
    "   - 一个场景内必须有至少一次节奏变化（从松到紧、或由闹转静）\n"
    "6. **环境不是背景板**：\n"
    "   - 环境描写必须与人物情绪或剧情走向呼应\n"
    "   - 角色与环境要有互动（踩到碎石、拂过树枝、被雨淋湿），而不是人物在真空中行动\n"
)

# ---------------------------------------------------------------------------
# 上下文最大字符数
# ---------------------------------------------------------------------------

_MAX_CONTEXT_CHARS = 4000

# ---------------------------------------------------------------------------
# 场景去重阈值 — 实际值已在 src/novel/tools/writer_postprocess.py 模块定义，
# 这里通过文件顶部 import 重新导出 _DEDUP_HARD_DELETE / _DEDUP_STRIP_OVERLAP
# 给 _deduplicate_paragraphs wrapper + 上游测试使用。
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Writer 类
# ---------------------------------------------------------------------------


class Writer:
    """写手 Agent - 正文生成"""

    def __init__(self, llm_client: LLMClient) -> None:
        self.llm = llm_client
        self._main_storyline: dict[str, Any] | None = None
        self._story_position: dict[str, Any] | None = None
        self._chapter_brief: dict[str, Any] | None = None
        self._registry: Any | None = None
        self._novel_id: str | None = None

    def set_chapter_brief(self, chapter_brief: dict[str, Any] | None) -> None:
        """设置章节任务书，让场景生成时具有明确的叙事目标。"""
        self._chapter_brief = chapter_brief if chapter_brief else None

    def enable_prompt_registry(self, registry: "PromptRegistry", novel_id: str | None = None) -> None:  # noqa: F821
        """Enable dynamic prompts from Prompt Registry."""
        self._registry = registry
        self._novel_id = novel_id

    # ------------------------------------------------------------------
    # 场景类型检测（用于 Prompt Registry 模板匹配）
    # ------------------------------------------------------------------

    @staticmethod
    def _detect_scenario(scene_plan: dict) -> str:
        """Detect scene scenario from plan for template matching."""
        goal = (scene_plan.get("goal", "") + " " + scene_plan.get("summary", "")).lower()
        keywords = {
            "battle": ["战斗", "打斗", "攻击", "战争", "拳", "剑", "杀"],
            "dialogue": ["对话", "交谈", "说服", "谈判", "争论"],
            "emotional": ["感情", "离别", "重逢", "告白", "悲伤", "感动"],
            "strategy": ["谋略", "计划", "布局", "阴谋", "策略"],
        }
        for scenario, kws in keywords.items():
            if any(kw in goal for kw in kws):
                return scenario
        return "default"

    # ------------------------------------------------------------------
    # 续写辅助：检测截断并自动续写
    # ------------------------------------------------------------------

    def _continue_if_truncated(
        self,
        response: LLMResponse,
        messages: list[dict],
        temperature: float,
        max_tokens: int,
        soft_max_chars: int | None = None,
    ) -> str:
        """如果 LLM 回复因 max_tokens 被截断，自动续写直到完成。

        Args:
            response: 初始 LLM 回复
            messages: 原始消息列表
            temperature: 生成温度
            max_tokens: 单次最大 token 数
            soft_max_chars: 软上限（可选）。一旦当前文本已超过此长度，
                即使 finish_reason=length 也不再续写，避免无限扩张。
                不做硬截断 —— 当前已写的内容全部保留。

        Returns:
            完整的文本（可能经过多次续写拼接）
        """
        if not response or not response.content:
            raise ValueError("LLM 返回空响应")
        text = response.content.strip()

        if response.finish_reason != "length":
            return text

        if soft_max_chars is not None and len(text) >= soft_max_chars:
            log.warning(
                "LLM 已写 %d 字（≥软上限 %d），不再续写",
                len(text), soft_max_chars,
            )
            return text

        log.warning(
            "LLM 输出被截断（finish_reason=length, %d字），尝试续写...",
            len(text),
        )

        for attempt in range(1, _MAX_CONTINUATIONS + 1):
            # 构建续写消息：在原始对话后追加已生成内容 + 续写指令
            continuation_messages = messages + [
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": (
                        "你的上一段输出被截断了，请从断点处继续写完。"
                        "直接续写正文，不要重复已写内容，不要加任何前缀说明。"
                        "必须写出完整的结尾段落，让场景有收束感，不要在动作或对话中途停止。"
                    ),
                },
            ]

            cont_response = self.llm.chat(
                continuation_messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            if not cont_response or not cont_response.content:
                break
            continuation = cont_response.content.strip()

            if not continuation:
                break

            text = text + continuation
            log.info("续写第%d次，累计%d字", attempt, len(text))

            if cont_response.finish_reason != "length":
                break  # 正常结束

            # 在续写循环中也遵守软上限：已够长则停止而非继续扩张
            if soft_max_chars is not None and len(text) >= soft_max_chars:
                log.warning(
                    "续写后已达 %d 字（≥软上限 %d），停止扩张",
                    len(text), soft_max_chars,
                )
                break

        return text

    # ------------------------------------------------------------------
    # 字数硬截：last-resort enforcement layer
    # ------------------------------------------------------------------

    @staticmethod
    def _trim_to_hard_cap(text: str, hard_cap: int, target: int) -> str:
        """Backwards-compatible thin wrapper — see
        :func:`src.novel.tools.writer_postprocess.trim_to_hard_cap`.
        """
        return _module_trim_to_hard_cap(text, hard_cap, target)

    # ------------------------------------------------------------------
    # 主线上下文设置
    # ------------------------------------------------------------------

    def set_storyline_context(
        self,
        main_storyline: dict,
        current_chapter: int,
        total_chapters: int,
        storyline_progress: str = "",
    ) -> None:
        """设置主线上下文，让写作时具有全局意识。"""
        self._main_storyline = main_storyline

        # 计算故事位置和节奏指令
        progress_pct = int(current_chapter / max(total_chapters, 1) * 100)

        # 根据位置给出不同节奏指令
        if current_chapter == 1:
            pacing = (
                "开场章：必须在前500字内制造冲突或悬念，禁止慢热铺垫。"
                "用动作/对话/危机开场，不要用背景介绍开场。"
            )
        elif current_chapter <= 3:
            pacing = (
                "前期章节：核心矛盾必须在本章完全展开，读者必须能清楚感知主角面临的困境。"
                "节奏要快，每个场景都要有事件推进。"
            )
        elif progress_pct < 25:
            pacing = (
                "铺展期：在推进主线的同时可以适当展开世界观和人物关系，"
                "但每章必须有至少一个推动主线的关键事件。"
            )
        elif progress_pct < 50:
            pacing = (
                "发展期：矛盾开始升级，主角遭遇更大的挑战。"
                "可以设置小高潮和反转，保持读者紧张感。"
            )
        elif progress_pct < 75:
            pacing = (
                "高潮前期：赌注全面升级，主角面临最大考验。"
                "节奏加快，每章结尾必须有强钩子。"
            )
        elif progress_pct < 90:
            pacing = (
                "高潮期：故事进入最紧张阶段，核心冲突正面对决。"
                "禁止拖沓，每个场景都要推进剧情。"
            )
        else:
            pacing = "收束期：解决核心冲突，完成角色弧线。给读者满足感的同时留下回味。"

        self._story_position = {
            "current": current_chapter,
            "total": total_chapters,
            "progress_pct": progress_pct,
            "storyline_progress": storyline_progress,
            "pacing_instruction": pacing,
        }

    # ------------------------------------------------------------------
    # 场景生成
    # ------------------------------------------------------------------

    def generate_scene(
        self,
        scene_plan: dict[str, Any],
        chapter_outline: ChapterOutline,
        characters: list[CharacterProfile],
        world_setting: WorldSetting,
        context: str,
        style_name: str,
        scenes_written_summary: str = "",
        debt_summary: str = "",
        budget_mode: bool = False,
        feedback_prompt: str = "",
        continuity_brief: str = "",
    ) -> Scene:
        """生成单个场景正文。"""
        char_desc = self._build_character_description(characters)
        world_desc = self._build_world_description(world_setting)
        style = self._get_style_prompt(style_name)
        max_ctx = _MAX_CONTEXT_CHARS
        trimmed_context = truncate_text(context, max_ctx) if context else ""
        target_words = scene_plan.get("target_words", 800)

        # 构建主线提示
        main_storyline_prompt = ""
        if self._main_storyline:
            sl = self._main_storyline
            main_storyline_prompt = (
                f"\n【故事主线 — 写作时必须牢记】\n"
                f"主角目标：{sl.get('protagonist_goal', '')}\n"
                f"核心冲突：{sl.get('core_conflict', '')}\n"
                f"角色弧线：{sl.get('character_arc', '')}\n"
                f"赌注：{sl.get('stakes', '')}\n"
            )

        # 构建位置感提示
        position_prompt = ""
        if self._story_position:
            pos = self._story_position
            position_prompt = (
                f"\n【当前故事位置】\n"
                f"第 {pos.get('current', 1)} 章 / 共 {pos.get('total', 1)} 章"
                f"（进度 {pos.get('progress_pct', 0)}%）\n"
                f"本章主线推进：{pos.get('storyline_progress', '')}\n"
                f"节奏要求：{pos.get('pacing_instruction', '')}\n"
            )

        # 构建章节任务书提示（修复旧版只读错位字段、丢弃 end_hook / 伏笔 / 债务 / 事实的问题）
        chapter_brief_prompt = ""
        if self._chapter_brief and isinstance(self._chapter_brief, dict):
            brief = self._chapter_brief
            brief_lines = ["【本章任务书 — 必须自然落地】"]
            conflict = brief.get("goal") or brief.get("main_conflict")
            if conflict:
                brief_lines.append(f"- 本章核心目标：{conflict}")
            if brief.get("opening_connection"):
                brief_lines.append(f"- 开篇承接：{brief['opening_connection']}")
            if brief.get("tone_notes"):
                brief_lines.append(f"- 语感与节奏：{brief['tone_notes']}")
            if brief.get("novelty_requirement"):
                brief_lines.append(f"- 差异化要求：{brief['novelty_requirement']}")
            if brief.get("payoff"):
                brief_lines.append(f"- 本章必须兑现：{brief['payoff']}")
            if brief.get("character_arc_step"):
                brief_lines.append(f"- 角色变化：{brief['character_arc_step']}")
            for fs in (brief.get("must_collect_foreshadowings") or brief.get("foreshadowing_collect") or [])[:4]:
                brief_lines.append(f"- 回收伏笔：{fs}")
            for dt in (brief.get("must_fulfill_debts") or [])[:4]:
                brief_lines.append(f"- 兑现债务：{dt}")
            for wf in (brief.get("world_facts_to_respect") or [])[:5]:
                brief_lines.append(f"- 遵守前文事实：{wf}")
            if brief.get("end_hook"):
                ht = f"（{brief['end_hook_type']}）" if brief.get("end_hook_type") else ""
                brief_lines.append(f"- 章尾钩子{ht}：{brief['end_hook']}")
            elif brief.get("end_hook_type"):
                brief_lines.append(f"- 章尾钩子类型：{brief['end_hook_type']}")
            if len(brief_lines) > 1:
                chapter_brief_prompt = "\n".join(brief_lines) + "\n"

        # 桥段负面清单（P1-1 BeatRegistry）：与 _ANTI_REPETITION 静态块并列的
        # 显式禁止指令。静态 prompt 约束不了 LLM 的桥段分布收敛，必须系统层
        # 登记 + 逐章显式禁止。数据来自 ChapterBrief.forbidden_beats /
        # overused_beats（pipeline 注入的 beat_constraints，非 LLM 自编）。
        beat_avoidance_prompt = ""
        if self._chapter_brief and isinstance(self._chapter_brief, dict):
            brief = self._chapter_brief
            forbidden = [str(b) for b in (brief.get("forbidden_beats") or []) if b]
            overused = [str(b) for b in (brief.get("overused_beats") or []) if b]
            beat_lines = []
            if forbidden:
                beat_lines.append(
                    "- 本章不得使用以下桥段及其变体（近几章已出现，读者会审美疲劳）："
                    + "、".join(forbidden)
                )
            if overused:
                beat_lines.append(
                    "- 以下桥段全书已多次使用，本章尽量避免："
                    + "、".join(overused)
                )
            if beat_lines:
                beat_avoidance_prompt = (
                    "【桥段负面清单 — 硬性约束，优先级高于情节惯性】\n"
                    + "\n".join(beat_lines)
                    + "\n- 必须换用负面清单之外的事件类型推进剧情，"
                    "禁止仅替换角色名/地名的「换皮」复用。\n"
                )

        # Determine craft/anti-pattern prompt blocks: use registry if enabled, else hardcoded
        scenario = self._detect_scenario(scene_plan)
        if self._registry is not None:
            # Extract genre from style_name for registry lookup (e.g. "webnovel.shuangwen" -> "webnovel")
            _genre_for_registry = style_name.split(".")[0] if "." in style_name else style_name
            registry_prompt = self._registry.build_prompt(
                agent_name="writer",
                scenario=scenario,
                genre=_genre_for_registry,
            )
            if registry_prompt:
                craft_blocks = f"{registry_prompt}\n{_CRAFT_QUALITY}"
            else:
                # Registry returned empty -- fall back to hardcoded
                craft_blocks = (
                    f"{_CRAFT_QUALITY}\n"
                    f"{_ANTI_AI_FLAVOR}\n"
                    f"{_ANTI_REPETITION}\n"
                    f"{_NARRATIVE_LOGIC}\n"
                    f"{_CHARACTER_NAME_LOCK}"
                )
        else:
            craft_blocks = (
                f"{_CRAFT_QUALITY}\n"
                f"{_ANTI_AI_FLAVOR}\n"
                f"{_ANTI_REPETITION}\n"
                f"{_NARRATIVE_LOGIC}\n"
                f"{_CHARACTER_NAME_LOCK}"
            )

        # 连续性约束注入
        continuity_prompt = ""
        if continuity_brief:
            continuity_prompt = f"\n{continuity_brief}\n"

        # First scene of chapter: add explicit transition requirement
        is_first_scene = scene_plan.get('scene_number', 1) == 1
        if is_first_scene and chapter_outline.chapter_number > 1:
            continuity_prompt += (
                "\n【章节衔接要求 — 最高优先级】\n"
                "你正在写本章的第一个场景。必须遵守以下规则：\n"
                "1. 第一段必须与上章结尾在时间、空间、人物状态上无缝衔接\n"
                "2. 如果上章结尾有悬念（如出现神秘人物、计划了某个行动），本场景必须先交代其结果\n"
                "3. 禁止跳过时间段（如上章说'明天集合'，本章必须写到集合时刻）\n"
                "4. 禁止凭空开始新场景，必须先接续上章的动作/对话/事件\n"
                "5. 开头不要使用'却说''话说''且说'等跳跃性连接词\n\n"
            )

        # 结构化字数约束：用"硬上限 + 段落数 + 自检"三件套逼近目标
        # DeepSeek 对字数数字不敏感，但对"失败输出"和段落结构相对敏感
        hard_cap = int(target_words * 1.2)
        soft_floor = max(int(target_words * 0.7), 300)
        para_min = max(3, target_words // 200)
        para_max = max(para_min + 2, target_words // 100)

        system_prompt = (
            f"{style}\n\n"
            f"你是一位专业小说写手，正在创作第{chapter_outline.chapter_number}章"
            f"「{chapter_outline.title}」中的第{scene_plan.get('scene_number', 1)}个场景。\n"
            f"本章目标：{chapter_outline.goal}\n"
            f"本章情绪基调：{chapter_outline.mood}\n\n"
            f"{main_storyline_prompt}"
            f"{position_prompt}"
            f"{chapter_brief_prompt}"
            f"{beat_avoidance_prompt}"
            f"{continuity_prompt}"
            f"【字数硬约束 — 超出视为失败输出，不可交付】\n"
            f"- 本场景范围 {soft_floor}-{hard_cap} 字（含标点）。上限 {hard_cap} 字是硬线，超一字即失败。\n"
            f"- 目标 {target_words} 字，分 {para_min}-{para_max} 段，段与段之间空一行。\n"
            f"- 输出前必须心算总字数：超过 {hard_cap} 字则删减到 {target_words} 字以内再输出。\n"
            f"- 宁可在 {soft_floor} 字处收束，也不要水字数到 {hard_cap} 字以上。\n\n"
            f"【世界观设定】\n{world_desc}\n\n"
            f"【角色档案】\n{char_desc}\n\n"
            f"{craft_blocks}"
        )

        # 构建角色说话方式提醒 + 外貌锁定
        speech_style_prompt = ""
        character_lock_prompt = ""
        characters_involved_names = set(
            scene_plan.get("characters_involved", scene_plan.get("characters", []))
        )
        if characters and characters_involved_names:
            speech_lines = []
            lock_lines = []
            for c in characters:
                if c.name not in characters_involved_names:
                    continue
                # 说话方式
                if c.personality.speech_style:
                    line = f"- {c.name}: {c.personality.speech_style}"
                    if c.personality.catchphrases:
                        line += f"（口头禅：{'、'.join(c.personality.catchphrases)}）"
                    speech_lines.append(line)
                # 【修复】角色外貌锁定：每个场景都强制提醒角色外貌
                lock = f"- {c.name}（{c.gender}，{c.age}岁）"
                if c.appearance:
                    app = c.appearance
                    lock += f"：{app.build}体型，{app.hair}，{app.eyes}，{app.clothing_style}"
                    if app.distinctive_features:
                        lock += f"，{'/'.join(app.distinctive_features)}"
                if c.character_arc:
                    lock += f"  弧线：{c.character_arc.initial_state} → {c.character_arc.final_state}"
                lock_lines.append(lock)
            if speech_lines:
                speech_style_prompt = (
                    "\n【出场角色的说话方式 — 每个角色必须有区分度】\n"
                    + "\n".join(speech_lines)
                    + "\n"
                )
            if lock_lines:
                # 收集所有合法角色名（名字+别名）
                all_names = []
                for c in characters:
                    all_names.append(c.name)
                    if c.alias:
                        all_names.extend(c.alias)
                name_list = "、".join(all_names)
                character_lock_prompt = (
                    "\n【本场景出场角色外貌锁定 — 描写必须与以下一致，禁止偏离】\n"
                    + "\n".join(lock_lines)
                    + f"\n\n【合法角色名白名单】只允许使用以下名字：{name_list}\n"
                    + "禁止自行创造新角色名或给已有角色改名/加姓氏。路人用职业称呼即可。\n"
                )

        # 叙事债务注入
        debt_prompt = ""
        if debt_summary:
            debt_prompt = (
                f"【前文未了结的叙事义务 — 本场景应尽量推进以下事项】\n"
                f"{debt_summary}\n\n"
            )

        # 反馈约束注入
        feedback_constraint_prompt = ""
        if feedback_prompt:
            feedback_constraint_prompt = (
                f"【前文质量反馈 — 本场景写作必须遵守以下改进要求】\n"
                f"{feedback_prompt}\n\n"
            )

        user_prompt = (
            f"{feedback_constraint_prompt}"
            f"{debt_prompt}"
            f"【场景信息】\n"
            f"- 地点：{scene_plan.get('location', '未指定')}\n"
            f"- 时间：{scene_plan.get('time', '未指定')}\n"
            f"- 出场角色：{', '.join(scene_plan.get('characters_involved', scene_plan.get('characters', [])))}\n"
            f"- 场景目标：{scene_plan.get('goal', scene_plan.get('summary', '未指定'))}\n"
            f"- 情绪氛围：{scene_plan.get('mood', chapter_outline.mood)}\n"
            f"- 字数上限：{hard_cap} 字（目标 {target_words}，下限 {soft_floor}）\n\n"
        )

        if scenes_written_summary:
            user_prompt += f"【本章已写内容 — 严禁重复以下任何段落、描写或对话】\n{scenes_written_summary}\n\n"

        if trimmed_context:
            if is_first_scene and chapter_outline.chapter_number > 1:
                user_prompt += (
                    f"【上章衔接要点 — 必须在本场景开头自然承接，严禁照抄以下文字】\n"
                    f"{trimmed_context}\n\n"
                )
            else:
                user_prompt += f"【本章前文回顾】\n{trimmed_context}\n\n"

        if character_lock_prompt:
            user_prompt += f"{character_lock_prompt}\n"

        if speech_style_prompt:
            user_prompt += f"{speech_style_prompt}\n"

        user_prompt += (
            f"请直接输出场景正文，不要输出标题、序号或任何元信息。\n\n"
            f"【收束要求】\n"
            f"- 场景必须有明确的结尾段落：角色做出决定、事件有阶段性结果、或情绪有落点\n"
            f"- 禁止在对话、动作、战斗的中途戛然而止\n"
            f"- 结尾至少需要2-3个完整句子来收束当前场景的叙事\n"
            f"- 可以留悬念引出下文，但当前场景本身必须是完整的\n\n"
            f"【最终字数检查 — 最高优先级，输出前必读】\n"
            f"本场景输出 ≤ {hard_cap} 字（目标 {target_words}，分 {para_min}-{para_max} 段）。\n"
            f"写完请自检：超过 {hard_cap} 字必须删减后再交付，绝不能直接输出超长版本。"
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        # max_tokens: 按目标字数估算 token 预算（中文 1 字 ≈ 1.5 token）
        # 1.4x 倍率给 LLM 少量收束余地；配合 soft_max_chars=target*1.5 的续写
        # 软上限形成双保险（任一触发都不再扩张）。
        # 下限 900 token (~1350 字) 保证极短 target 也能完整写完一个段落；
        # 上限 4096 token 防止极端大 target 爆量。
        max_tokens = min(4096, max(900, int(target_words * 1.4)))
        # soft_max_chars 必须 < max_tokens 字符容量，否则对大 target 失效；
        # 按 1.4 字/token 留 margin，确保软上限总能在 LLM 输出前触发
        soft_max_chars = min(int(target_words * 1.5), int(max_tokens * 1.4))
        response = self.llm.chat(messages, temperature=0.85, max_tokens=max_tokens)
        scene_text = self._continue_if_truncated(
            response, messages, temperature=0.85, max_tokens=max_tokens,
            soft_max_chars=soft_max_chars,
        )

        # 后处理硬截：DeepSeek 不听 prompt 字数指令，在这里强制收口
        scene_text = self._trim_to_hard_cap(scene_text, hard_cap, target_words)

        # 清洗系统 UI 元素（避免游戏化提示泄漏到叙事文本）
        scene_text = _sanitize_chapter_text(scene_text)

        # 角色名称校验：检测占位符和未知名称
        scene_text = self._check_character_names(scene_text, characters)

        scene_chars = scene_plan.get("characters_involved", scene_plan.get("characters", []))
        result_scene = Scene(
            scene_number=scene_plan.get("scene_number", 1),
            location=scene_plan.get("location", "未指定"),
            time=scene_plan.get("time", "未指定"),
            characters=scene_chars if scene_chars else ["unknown"],
            goal=scene_plan.get("goal", scene_plan.get("summary", "未指定")),
            text=scene_text,
            word_count=count_words(scene_text),
            narrative_modes=scene_plan.get("narrative_modes", []),
        )

        # Record usage for quality tracking (fire-and-forget, don't block generation)
        if self._registry is not None:
            try:
                _genre_for_usage = style_name.split(".")[0] if "." in style_name else style_name
                template = self._registry.get_template_for("writer", scenario, _genre_for_usage)
                if template:
                    self._registry.record_usage(
                        template_id=template.template_id,
                        block_ids=[],
                        agent_name="writer",
                        scenario=scenario,
                        novel_id=self._novel_id,
                        chapter_number=chapter_outline.chapter_number,
                    )
            except Exception:
                log.debug("Failed to record prompt usage", exc_info=True)

        return result_scene

    # ------------------------------------------------------------------
    # 章节生成（顺序生成多个场景）
    # ------------------------------------------------------------------

    def generate_chapter(
        self,
        chapter_outline: ChapterOutline,
        scene_plans: list[dict[str, Any]],
        characters: list[CharacterProfile],
        world_setting: WorldSetting,
        context: str,
        style_name: str,
        debt_summary: str = "",
        budget_mode: bool = False,
        feedback_prompt: str = "",
        continuity_brief: str = "",
        *,
        writing_mode: str = "per_scene",
        beat_sheet: ChapterBeatSheet | dict[str, Any] | None = None,
        style_bible: dict[str, Any] | None = None,
        previous_handoff: ChapterHandoff | dict[str, Any] | None = None,
    ) -> Chapter:
        """统一章节生成入口：支持整章一气呵成（continuous）与分场景兼容（per_scene）。"""
        # 从 chapter_outline 设置章节任务书
        brief = getattr(chapter_outline, "chapter_brief", None)
        if brief and isinstance(brief, dict) and brief:
            self.set_chapter_brief(brief)

        if writing_mode == "continuous":
            return self.generate_chapter_continuous(
                chapter_outline=chapter_outline,
                beat_sheet=beat_sheet,
                characters=characters,
                world_setting=world_setting,
                style_name=style_name,
                style_bible=style_bible,
                previous_handoff=previous_handoff,
                fallback_context=context,
                continuity_brief=continuity_brief,
                debt_summary=debt_summary,
                feedback_prompt=feedback_prompt,
                scene_plans=scene_plans,
            )

        scenes: list[Scene] = []
        running_context = ""   # 本章内滑动窗口，不混入跨章 context

        for plan_idx, plan in enumerate(scene_plans):
            is_last_scene = (plan_idx == len(scene_plans) - 1)

            # 构建本章已写场景上下文（渐进式：最近场景全文，更早场景给摘要）
            # 这样既能有效检测重复，又控制 token 增长
            scenes_written_summary = ""
            if scenes:
                summaries = []
                for i, prev_scene in enumerate(scenes):
                    is_latest = (i == len(scenes) - 1)
                    if is_latest:
                        # 最近一个场景：给全文（去重最关键的参考）
                        summaries.append(
                            f"=== 场景{prev_scene.scene_number} 全文 ===\n{prev_scene.text}"
                        )
                    else:
                        # 更早的场景：给结尾300字（保留关键转折和承接点）
                        text = prev_scene.text
                        if len(text) > 300:
                            summary = "（前略）…" + text[-300:]
                        else:
                            summary = text
                        summaries.append(
                            f"=== 场景{prev_scene.scene_number} 摘要 ===\n{summary}"
                        )
                scenes_written_summary = "\n\n".join(summaries)

            # 最后一个场景需要强调章节结尾收束
            if is_last_scene:
                plan = dict(plan)  # don't mutate original
                existing_goal = plan.get("goal", plan.get("summary", ""))
                plan["goal"] = (
                    existing_goal + "\n"
                    "【这是本章最后一个场景】必须为整章写出完整的结尾：\n"
                    "- 本场景的事件必须有阶段性结论（不能悬在半空）\n"
                    "- 结尾用2-3段收束本章叙事，给读者一个「章节结束」的完整感\n"
                    "- 可以留一个引向下章的钩子（一句话暗示即可），但本章的主要情节必须闭合"
                )

            # 叙事债务：首场景与收束场景均可见，避免后半章遗忘债务
            scene_debt_summary = debt_summary if (plan_idx == 0 or is_last_scene) else ""

            # 修复双份前文喂入 Bug：第 2+ 场景已通过 scenes_written_summary 传递前文，
            # 不再把 running_context 重复塞进 context，防止两遍前文诱发章内复读。
            scene_context = context if plan_idx == 0 else ""
            # 修复 continuity_brief 跨场景重复注入：连续性大段摘要主给第 1 场景，
            # 后续场景专注推进，避免反复回绕上章结尾。
            scene_continuity = continuity_brief if plan_idx == 0 else ""
            scene = self.generate_scene(
                scene_plan=plan,
                chapter_outline=chapter_outline,
                characters=characters,
                world_setting=world_setting,
                context=scene_context,
                style_name=style_name,
                scenes_written_summary=scenes_written_summary,
                debt_summary=scene_debt_summary,
                budget_mode=budget_mode,
                feedback_prompt=feedback_prompt,
                continuity_brief=scene_continuity,
            )

            # 【修复】场景去重：移除与前文重复的段落
            if scenes:
                previous_texts = [s.text for s in scenes]
                original_text = scene.text
                deduped_text = self._deduplicate_paragraphs(original_text, previous_texts)
                if len(deduped_text) < len(original_text):
                    log.info(
                        "场景%d去重：%d字 → %d字",
                        scene.scene_number, len(original_text), len(deduped_text),
                    )
                    scene = Scene(
                        scene_number=scene.scene_number,
                        location=scene.location,
                        time=scene.time,
                        characters=scene.characters,
                        goal=scene.goal,
                        text=deduped_text,
                        word_count=count_words(deduped_text),
                        narrative_modes=scene.narrative_modes,
                    )

            scenes.append(scene)

            # 保留末尾（tail-keep），修复原先 truncate_text 砍尾留头 Bug
            combined = (running_context + "\n" + scene.text).strip()
            running_context = combined[-_MAX_CONTEXT_CHARS:] if len(combined) > _MAX_CONTEXT_CHARS else combined

        full_text = "\n\n".join(s.text for s in scenes)
        # 章节级 sanitize 由 post_writer 节点统一兜底（B 阶段瘦身）。
        # 各 scene 在 generate_scene 内部已 sanitize，joined 文本理论上
        # 不会有新的 UI 泄漏；post_writer 在 graph 里跑 sanitize_chapter_text
        # 兜底，pipeline 直调路径（rewrite_chapter / polish_chapter）由 user
        # 侧 API 自己负责清洁。
        total_words = count_words(full_text)

        return Chapter(
            chapter_number=chapter_outline.chapter_number,
            title=chapter_outline.title,
            scenes=scenes,
            full_text=full_text,
            word_count=total_words,
            outline=chapter_outline,
            status="draft",
        )

    # ------------------------------------------------------------------
    # 整章一气呵成生成（Writers' Room 默认主路径）
    # ------------------------------------------------------------------

    def generate_chapter_continuous(
        self,
        chapter_outline: ChapterOutline,
        beat_sheet: ChapterBeatSheet | dict[str, Any] | None,
        characters: list[CharacterProfile],
        world_setting: WorldSetting,
        style_name: str,
        *,
        style_bible: dict[str, Any] | None = None,
        previous_handoff: ChapterHandoff | dict[str, Any] | None = None,
        fallback_context: str = "",
        continuity_brief: str = "",
        debt_summary: str = "",
        feedback_prompt: str = "",
        scene_plans: list[dict[str, Any]] | None = None,
    ) -> Chapter:
        """整章单趟连贯生成（Writers' Room 主路径）。

        以专业作家“一气呵成写初稿”的范式替代 800 字硬拆拼接：
        - 高信噪比 4 块结构：1. 叙事声音与示范 -> 2. 世界与出场角色卡 -> 3. 上章场记板 -> 4. 编剧室因果节拍表；
        - 彻底消除场景边界断层、双份前文喂入与每 800 字强制收尾重启。
        """
        target_words = int(getattr(chapter_outline, "estimated_words", 0) or 2800)
        if isinstance(beat_sheet, dict) and beat_sheet.get("target_words"):
            target_words = int(beat_sheet["target_words"])
        elif isinstance(beat_sheet, ChapterBeatSheet):
            target_words = beat_sheet.target_words
        target_words = max(1200, min(target_words, 5000))
        soft_floor = max(int(target_words * 0.78), 1000)
        hard_cap = int(target_words * 1.25)

        # 1. 叙事声音块（VoiceBible 优先 + 风格预设示范）
        voice_parts = [self._get_style_prompt(style_name)]
        if style_bible and isinstance(style_bible, dict):
            sb_lines = ["【本书声音圣经（Voice Bible）】"]
            if style_bible.get("voice_description"):
                sb_lines.append(f"- 叙事语感：{style_bible['voice_description']}")
            if style_bible.get("narrative_pov"):
                sb_lines.append(f"- 叙述视角：{style_bible['narrative_pov']}")
            if style_bible.get("register_style"):
                sb_lines.append(f"- 书面语域：{style_bible['register_style']}")
            if style_bible.get("dialogue_style"):
                sb_lines.append(f"- 对话要求：{style_bible['dialogue_style']}")
            anti = style_bible.get("anti_patterns") or []
            if anti:
                sb_lines.append("- 禁用写法：" + "；".join(str(a) for a in anti[:5]))
            exemplars = style_bible.get("exemplar_paragraphs") or []
            if exemplars:
                sb_lines.append("【范文示范（学习节奏与笔触，勿照抄内容）】")
                sb_lines.append(str(exemplars[0]))
            if len(sb_lines) > 1:
                voice_parts.append("\n".join(sb_lines))
        voice_block = "\n\n".join(p for p in voice_parts if p)

        # 2. 桥段负面清单（保留于 system_prompt 供模型硬遵守）
        beat_avoidance = ""
        forbidden: list[str] = []
        overused: list[str] = []
        if isinstance(beat_sheet, ChapterBeatSheet):
            forbidden = list(beat_sheet.forbidden_beats)
            overused = list(beat_sheet.overused_beats)
        elif isinstance(beat_sheet, dict):
            forbidden = [str(b) for b in (beat_sheet.get("forbidden_beats") or []) if b]
            overused = [str(b) for b in (beat_sheet.get("overused_beats") or []) if b]
        elif self._chapter_brief and isinstance(self._chapter_brief, dict):
            forbidden = [str(b) for b in (self._chapter_brief.get("forbidden_beats") or []) if b]
            overused = [str(b) for b in (self._chapter_brief.get("overused_beats") or []) if b]
        if forbidden or overused:
            lines = ["【桥段负面清单 — 硬性约束，严禁换皮复用】"]
            if forbidden:
                lines.append(
                    "- 本章不得使用以下桥段及其变体（近几章已出现，严禁换皮复用）："
                    + "、".join(forbidden)
                )
            if overused:
                lines.append("- 全书高频桥段，本章尽量避开：" + "、".join(overused))
            beat_avoidance = "\n".join(lines) + "\n\n"

        # 3. 精炼高信噪比 System Prompt（保留 "你是一位专业小说写手" 路由标识）
        world_desc = self._build_world_description(world_setting)
        main_storyline_block = ""
        if self._main_storyline:
            sl = self._main_storyline
            main_storyline_block = (
                f"【故事主线】主角目标：{sl.get('protagonist_goal', '')} | "
                f"核心冲突：{sl.get('core_conflict', '')} | 赌注：{sl.get('stakes', '')}\n"
            )
        if self._story_position:
            pos = self._story_position
            main_storyline_block += (
                f"【当前故事位置】第 {pos.get('current', 1)} 章 / 共 {pos.get('total', 1)} 章"
                f"（进度 {pos.get('progress_pct', 0)}%），节奏要求：{pos.get('pacing_instruction', '')}\n"
            )
        if main_storyline_block:
            main_storyline_block += "\n"

        continuity_sys_block = (
            f"【连续性与伏笔账本约束】\n{continuity_brief[:1600]}\n\n"
            if continuity_brief
            else ""
        )

        is_short_para_style = style_name in ("webnovel.shuangwen", "light_novel.campus")
        narrative_craft_block = _narrative_craft_for_style(style_name)

        system_prompt = (
            f"{voice_block}\n\n"
            f"你是一位专业小说写手，正在创作第{chapter_outline.chapter_number}章"
            f"「{chapter_outline.title}」的完整正文（目标 {target_words} 字，范围 {soft_floor}-{hard_cap} 字）。\n\n"
            f"{main_storyline_block}"
            f"{beat_avoidance}"
            f"{continuity_sys_block}"
            f"【世界观底板】\n{world_desc}\n\n"
            f"{narrative_craft_block}\n"
            f"{_ANTI_AI_FLAVOR}\n"
            f"{_ANTI_REPETITION}\n"
            f"{_NARRATIVE_LOGIC}\n"
            f"{_CHARACTER_NAME_LOCK}"
        )

        # 4. 组装 User Prompt：出场角色卡 + 上章场记板 + 编剧室节拍表 + 事实底线
        user_sections: list[str] = []

        # 出场角色卡（优先过滤出场角色，避免无关角色稀释注意力）
        involved_names: set[str] = set()
        if isinstance(beat_sheet, ChapterBeatSheet):
            for b in beat_sheet.beats:
                involved_names.update(b.characters)
            involved_names.update(beat_sheet.active_characters)
        elif isinstance(beat_sheet, dict):
            for b in beat_sheet.get("beats") or []:
                if isinstance(b, dict):
                    involved_names.update(b.get("characters") or [])
        if scene_plans:
            for sp in scene_plans:
                if isinstance(sp, dict):
                    involved_names.update(sp.get("characters_involved") or sp.get("characters") or [])
        if chapter_outline.involved_characters:
            involved_names.update(chapter_outline.involved_characters)

        selected_chars = [c for c in characters if c.name in involved_names] or characters[:6]
        if selected_chars:
            char_lines = ["【本章出场角色卡与说话辨识度】"]
            all_valid_names: list[str] = []
            for c in characters:
                all_valid_names.append(c.name)
                if c.alias:
                    all_valid_names.extend(c.alias)
            for c in selected_chars[:8]:
                desc = f"- {c.name}（{c.gender}，{c.age}岁，{c.occupation}）"
                if c.appearance:
                    app = c.appearance
                    desc += f"：{app.build}，{app.hair}，{app.clothing_style}"
                if c.personality.speech_style:
                    desc += f" | 说话方式：{c.personality.speech_style}"
                if c.personality.catchphrases:
                    desc += f"（口头禅：{'、'.join(c.personality.catchphrases[:2])}）"
                char_lines.append(desc)
            char_lines.append(f"合法角色名白名单：{'、'.join(all_valid_names[:25])}（严禁改名或造占位符）")
            user_sections.append("\n".join(char_lines))

        # 上章场记板（精准时空/状态衔接，零生原文）
        handoff_text = ""
        if isinstance(previous_handoff, ChapterHandoff):
            handoff_text = previous_handoff.format_for_prompt()
        elif isinstance(previous_handoff, dict) and previous_handoff:
            try:
                handoff_text = ChapterHandoff(**previous_handoff).format_for_prompt()
            except Exception:
                handoff_text = ""
        if handoff_text:
            user_sections.append(handoff_text)
        elif fallback_context:
            user_sections.append(
                f"【上章衔接要点 — 开篇第一段必须自然承接，严禁照抄文字】\n{fallback_context}"
            )

        # 编剧室因果节拍表
        beat_block = ""
        if isinstance(beat_sheet, ChapterBeatSheet):
            beat_block = beat_sheet.format_for_writer()
        elif isinstance(beat_sheet, dict) and beat_sheet:
            try:
                beat_block = ChapterBeatSheet(**beat_sheet).format_for_writer()
            except Exception:
                beat_block = ""
        if beat_block:
            user_sections.append(beat_block)
        else:
            fallback_lines = [
                f"【第{chapter_outline.chapter_number}章 写作任务】",
                f"- 目标：{chapter_outline.goal}",
                f"- 情绪基调：{chapter_outline.mood}",
            ]
            if scene_plans:
                for idx, sp in enumerate(scene_plans, 1):
                    loc = sp.get("location") or ""
                    tm = sp.get("time_anchor") or sp.get("time") or ""
                    g = sp.get("summary") or sp.get("goal") or ""
                    line = f"  节拍{idx}（{tm} {loc}）：{g}"
                    extras = []
                    if sp.get("value_shift"):
                        extras.append(f"价值翻转:{sp['value_shift']}")
                    if sp.get("subtext"):
                        extras.append(f"潜台词:{sp['subtext']}")
                    if sp.get("sensory_anchor"):
                        extras.append(f"感官:{sp['sensory_anchor']}")
                    if sp.get("reaction_focus"):
                        extras.append(f"反应:{sp['reaction_focus']}")
                    if extras:
                        line += " | " + "；".join(extras)
                    fallback_lines.append(line)
            user_sections.append("\n".join(fallback_lines))

        # 精简后的债务与反馈补充（continuity_brief 已置于 system_prompt，避免重复塞入）
        if debt_summary:
            user_sections.append(f"【待推进的叙事债务与卷末收束】\n{debt_summary[:1200]}")
        if feedback_prompt:
            user_sections.append(f"【作者/审稿特别要求】\n{feedback_prompt[:800]}")

        para_delivery_note = (
            "保持明快短促的节奏同时写实画面细节与人物反应。"
            if is_short_para_style
            else "常规叙事用 60-150 字饱满中长段，高潮处短句落锤，严禁全篇一行一句的电报体或逐行清单。"
        )
        user_sections.append(
            "【成稿交付要求】\n"
            f"- 直接输出第{chapter_outline.chapter_number}章完整连贯正文，不要输出章节标题、节拍编号、小标题或任何元信息。\n"
            f"- 各节拍之间用自然叙事与时空过渡衔接，不要在节拍中间生硬收尾重启；整章结尾给出一句自然有力的章末钩子。\n"
            f"- 目标字数 {target_words} 字（保持在 {soft_floor}-{hard_cap} 字之间），{para_delivery_note}"
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n\n".join(user_sections)},
        ]

        # 单章输出 token 预算：中文 1 字约 1.5~1.8 token
        max_tokens = min(6144, max(2400, int(target_words * 1.8)))
        soft_max_chars = min(int(target_words * 1.45), int(max_tokens * 1.4))
        response = self.llm.chat(messages, temperature=0.8, max_tokens=max_tokens)
        full_text = self._continue_if_truncated(
            response,
            messages,
            temperature=0.8,
            max_tokens=max_tokens,
            soft_max_chars=soft_max_chars,
        )
        # 整章模式严禁在 1.25x 处粗暴拦腰砍断章尾高潮与钩子：
        # 仅在极端失控超长（>= 2.0x target）时才做安全硬截，常规篇幅由 LineEditor 自然精炼。
        runaway_cap = max(int(target_words * 2.0), hard_cap + 1200)
        full_text = self._trim_to_hard_cap(full_text, runaway_cap, target_words)
        full_text = _sanitize_chapter_text(full_text)
        full_text = self._check_character_names(full_text, characters)

        total_words = count_words(full_text)
        scene_obj = Scene(
            scene_number=1,
            location=(
                (scene_plans[0].get("location") if scene_plans and isinstance(scene_plans[0], dict) else "")
                or "整章连贯"
            ),
            time=(
                (scene_plans[0].get("time") if scene_plans and isinstance(scene_plans[0], dict) else "")
                or "连续推进"
            ),
            characters=[c.name for c in selected_chars[:6]] or ["unknown"],
            goal=chapter_outline.goal or "推进本章剧情",
            text=full_text,
            word_count=total_words,
        )

        return Chapter(
            chapter_number=chapter_outline.chapter_number,
            title=chapter_outline.title,
            scenes=[scene_obj],
            full_text=full_text,
            word_count=total_words,
            outline=chapter_outline,
            status="draft",
        )

    # ------------------------------------------------------------------
    # 场景重写
    # ------------------------------------------------------------------

    def rewrite_scene(
        self,
        scene: Scene,
        feedback: str,
        style_name: str,
    ) -> Scene:
        """根据质量反馈重写场景。"""
        style = self._get_style_prompt(style_name)

        system_prompt = (
            f"{style}\n\n"
            f"你是一位专业小说写手，需要根据反馈意见重写以下场景。\n"
            f"保持符合风格的段落呼吸与感官画面感，避免干瘪问答流水账。\n\n"
            f"{_ANTI_AI_FLAVOR}"
        )

        user_prompt = (
            f"【原始场景】\n{scene.text}\n\n"
            f"【反馈意见】\n{feedback}\n\n"
            f"请根据反馈意见重写此场景，保持场景的基本设定（地点、时间、角色、目标）不变，"
            f"改进文笔质量。直接输出重写后的正文，不要输出标题或元信息。"
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        response = self.llm.chat(messages, temperature=0.85)
        if not response or not response.content:
            raise ValueError("LLM 返回空响应")
        rewritten_text = response.content.strip()

        return Scene(
            scene_number=scene.scene_number,
            location=scene.location,
            time=scene.time,
            characters=scene.characters,
            goal=scene.goal,
            text=rewritten_text,
            word_count=count_words(rewritten_text),
            narrative_modes=scene.narrative_modes,
        )

    # ------------------------------------------------------------------
    # 章节重写
    # ------------------------------------------------------------------

    def rewrite_chapter(
        self,
        original_text: str,
        rewrite_instruction: str,
        chapter_outline: ChapterOutline,
        characters: list[CharacterProfile],
        world_setting: WorldSetting,
        context: str,
        style_name: str,
        is_propagation: bool = False,
    ) -> str:
        """根据反馈指令重写整章。

        Args:
            original_text: 原始章节文本
            rewrite_instruction: 具体重写指令
            chapter_outline: 章节大纲
            characters: 角色列表
            world_setting: 世界观
            context: 前文上下文
            style_name: 风格名
            is_propagation: 是否为传播调整（True=轻量修改）

        Returns:
            重写后的章节文本
        """
        char_desc = self._build_character_description(characters)
        style = self._get_style_prompt(style_name)
        trimmed_context = truncate_text(context, _MAX_CONTEXT_CHARS) if context else ""
        # Propagation needs full text for minimal edits; direct rewrite can use summary
        if is_propagation:
            original_summary = original_text
        else:
            original_summary = truncate_text(original_text, 3000)
        target_words = chapter_outline.estimated_words
        # 字数硬约束三件套（与 write_scene 保持一致的口径）
        hard_cap = int(target_words * 1.2)
        soft_floor = max(int(target_words * 0.7), 500)
        para_min = max(3, target_words // 200)
        para_max = max(para_min + 2, target_words // 100)

        if is_propagation:
            system_prompt = (
                f"{style}\n\n"
                f"你是一位专业小说写手。前面的章节做了修改，你需要微调当前章节以保持一致性。\n"
                f"只做必要的最小修改，保持原文风格和节奏。\n\n"
                f"【字数硬约束 — 超出视为失败】本章 {soft_floor}-{hard_cap} 字，分 {para_min}-{para_max} 段。\n\n"
                f"{_ANTI_AI_FLAVOR}"
            )
            user_prompt = (
                f"【第{chapter_outline.chapter_number}章「{chapter_outline.title}」原文】\n"
                f"{original_summary}\n\n"
                f"【需要调整的原因】\n{rewrite_instruction}\n\n"
            )
            if trimmed_context:
                user_prompt += (
                    f"【修改后的前章状态摘要 — 仅供衔接参考，严禁照抄】\n"
                    f"{trimmed_context}\n\n"
                )
            user_prompt += (
                f"请在原文基础上做最小必要修改，保持连贯。直接输出修改后的完整章节正文。\n\n"
                f"【最终字数检查 — 最高优先级，输出前必读】\n"
                f"本章 ≤ {hard_cap} 字（目标 {target_words}，下限 {soft_floor}）。\n"
                f"写完自检字数：超过 {hard_cap} 必须删减后再交付，绝不可直接输出超长版本。"
            )
        else:
            system_prompt = (
                f"{style}\n\n"
                f"你是一位专业小说写手，正在根据读者反馈重写第{chapter_outline.chapter_number}章"
                f"「{chapter_outline.title}」。\n"
                f"本章目标：{chapter_outline.goal}\n"
                f"本章情绪基调：{chapter_outline.mood}\n\n"
                f"【字数硬约束 — 超出视为失败输出】\n"
                f"- 本章 {soft_floor}-{hard_cap} 字（含标点），上限 {hard_cap} 字是硬线\n"
                f"- 分 {para_min}-{para_max} 段，输出前心算总字数，超出必须删减\n\n"
                f"【角色档案】\n{char_desc}\n\n"
                f"{_narrative_craft_for_style(style_name)}\n"
                f"{_CRAFT_QUALITY}\n"
                f"{_ANTI_AI_FLAVOR}"
            )
            user_prompt = (
                f"【原文摘要】\n{original_summary}\n\n"
                f"【读者反馈/修改指令】\n{rewrite_instruction}\n\n"
            )
            if trimmed_context:
                user_prompt += (
                    f"【前章状态摘要 — 仅供衔接参考，严禁照抄】\n"
                    f"{trimmed_context}\n\n"
                )
            user_prompt += (
                f"请根据修改指令重写此章节。直接输出重写后的完整正文，不要标题或元信息。\n\n"
                f"【最终字数检查 — 最高优先级，输出前必读】\n"
                f"本章 ≤ {hard_cap} 字（目标 {target_words}，下限 {soft_floor}，分 {para_min}-{para_max} 段）。\n"
                f"写完自检字数：超过 {hard_cap} 必须删减后再交付，绝不可直接输出超长版本。"
            )

        # max_tokens: 按目标字数估算 token 预算（中文 1 字 ≈ 1.5 token）
        # 1.4x 倍率给 LLM 少量收束余地；配合 soft_max_chars=target*1.5 的续写
        # 软上限形成双保险（任一触发都不再扩张）。
        # 下限 900 token (~1350 字) 保证极短 target 也能完整写完一个段落；
        # 上限 4096 token 防止极端大 target 爆量。
        max_tokens = min(4096, max(900, int(target_words * 1.4)))
        soft_max_chars = min(int(target_words * 1.5), int(max_tokens * 1.4))
        rewrite_messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response = self.llm.chat(
            messages=rewrite_messages,
            temperature=0.8,
            max_tokens=max_tokens,
        )

        rewritten = self._continue_if_truncated(
            response, rewrite_messages, temperature=0.8, max_tokens=max_tokens,
            soft_max_chars=soft_max_chars,
        )

        # 后处理硬截：见 _trim_to_hard_cap docstring
        rewritten = self._trim_to_hard_cap(rewritten, hard_cap, target_words)
        # Chapter-level sanitize 兜底（B 阶段 review H2 修）：pipeline 直调路径
        # 不经 post_writer graph 节点，需在 user-API 层补回 sanitize 防线，
        # 与 generate_scene 内部的 per-scene sanitize 对齐。
        rewritten = _sanitize_chapter_text(rewritten)

        return rewritten

    # ------------------------------------------------------------------
    # 精修
    # ------------------------------------------------------------------

    def polish_chapter(
        self,
        chapter_text: str,
        critique: str,
        chapter_outline: ChapterOutline,
        characters: list[CharacterProfile],
        world_setting: WorldSetting,
        context: str,
        style_name: str,
    ) -> str:
        """精修章节：根据 Reviewer 批注改稿。

        与 rewrite_chapter 的区别：
        - rewrite_chapter 是根据外部反馈重写（可能大改）
        - polish_chapter 是根据 Reviewer 批注精修（保留好的部分，只改有问题的部分）

        critique 参数固定接收 ``CritiqueResult.to_writer_prompt()`` 产出的结构化
        批注文本。调用方（pipeline.polish_chapters）在更上层用
        ``CritiqueResult.issues`` 判断是否跳过精修，这里不再做文本字面量守卫。
        """
        char_desc = self._build_character_description(characters)
        world_desc = self._build_world_description(world_setting)
        style = self._get_style_prompt(style_name)
        trimmed_context = truncate_text(context, _MAX_CONTEXT_CHARS) if context else ""
        target_words = chapter_outline.estimated_words
        # 字数硬约束三件套（与 write_scene/rewrite_chapter 保持一致）
        hard_cap = int(target_words * 1.2)
        soft_floor = max(int(target_words * 0.7), 500)
        para_min = max(3, target_words // 200)
        para_max = max(para_min + 2, target_words // 100)

        # 构建主线提示（如果有的话）
        main_storyline_prompt = ""
        if self._main_storyline:
            sl = self._main_storyline
            main_storyline_prompt = (
                f"\n【故事主线】\n"
                f"主角目标：{sl.get('protagonist_goal', '')}\n"
                f"核心冲突：{sl.get('core_conflict', '')}\n"
            )

        system_prompt = (
            f"{style}\n\n"
            f"你是一位专业小说写手，正在精修第{chapter_outline.chapter_number}章"
            f"「{chapter_outline.title}」。\n"
            f"本章目标：{chapter_outline.goal}\n"
            f"本章情绪基调：{chapter_outline.mood}\n"
            f"{main_storyline_prompt}\n"
            f"【字数硬约束 — 超出视为失败输出】\n"
            f"- 本章 {soft_floor}-{hard_cap} 字，上限 {hard_cap} 是硬线\n"
            f"- 分 {para_min}-{para_max} 段，精修不得显著扩张原文长度\n\n"
            f"【精修原则】\n"
            f"1. 保留原文好的部分（精彩描写、有力对话、关键情节）\n"
            f"2. 只改有问题的部分，不要重写没问题的段落\n"
            f"3. 修复编辑指出的每一个具体问题\n"
            f"4. 保持原文的整体结构和节奏\n"
            f"5. 修改后的文字要自然融入原文，不能有拼接感\n\n"
            f"【世界观设定】\n{world_desc}\n\n"
            f"【角色档案】\n{char_desc}\n\n"
            f"{_CRAFT_QUALITY}\n"
            f"{_ANTI_AI_FLAVOR}\n"
            f"{_ANTI_REPETITION}\n"
            f"{_NARRATIVE_LOGIC}"
        )

        user_prompt = f"【原文】\n{chapter_text}\n\n"
        user_prompt += f"【编辑审稿意见 — 必须逐条修复】\n{critique}\n\n"

        if trimmed_context:
            user_prompt += (
                f"【前章状态摘要 — 仅供衔接参考，严禁照抄】\n"
                f"{trimmed_context}\n\n"
            )

        user_prompt += (
            f"请输出精修后的完整章节正文。不要输出标题或元信息。\n\n"
            f"【最终字数检查 — 最高优先级，输出前必读】\n"
            f"本章 ≤ {hard_cap} 字（目标 {target_words}，下限 {soft_floor}）。\n"
            f"写完自检字数：超过 {hard_cap} 必须删减后再交付，宁可少写也不要超出。"
        )

        # max_tokens: 按目标字数估算 token 预算（中文 1 字 ≈ 1.5 token）
        # 1.4x 倍率给 LLM 少量收束余地；配合 soft_max_chars=target*1.5 的续写
        # 软上限形成双保险（任一触发都不再扩张）。
        # 下限 900 token (~1350 字) 保证极短 target 也能完整写完一个段落；
        # 上限 4096 token 防止极端大 target 爆量。
        max_tokens = min(4096, max(900, int(target_words * 1.4)))
        soft_max_chars = min(int(target_words * 1.5), int(max_tokens * 1.4))
        polish_messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response = self.llm.chat(
            messages=polish_messages,
            temperature=0.7,
            max_tokens=max_tokens,
        )

        polished = self._continue_if_truncated(
            response, polish_messages, temperature=0.7, max_tokens=max_tokens,
            soft_max_chars=soft_max_chars,
        )

        # 后处理硬截：见 _trim_to_hard_cap docstring
        polished = self._trim_to_hard_cap(polished, hard_cap, target_words)
        # Chapter-level sanitize 兜底（B 阶段 review H2 修）：pipeline 直调路径
        # 不经 post_writer graph 节点，需在 user-API 层补回 sanitize 防线。
        polished = _sanitize_chapter_text(polished)

        return polished

    # ------------------------------------------------------------------
    # 内部辅助方法
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # 场景去重
    # ------------------------------------------------------------------

    @staticmethod
    def _jaccard_similarity(text_a: str, text_b: str) -> float:
        """计算两段文本的段落级 Jaccard 相似度。

        将文本按句子切分，比较句子集合的重叠度。
        """

        def _split_sentences(text: str) -> set[str]:
            # 按句号、感叹号、问号分句，过滤短句（< 6 字）
            sents = _re.split(r'[。！？!?\n]', text)
            return {s.strip() for s in sents if len(s.strip()) >= 6}

        set_a = _split_sentences(text_a)
        set_b = _split_sentences(text_b)

        if not set_a or not set_b:
            return 0.0

        intersection = set_a & set_b
        union = set_a | set_b
        return len(intersection) / len(union) if union else 0.0

    def _deduplicate_paragraphs(
        self, new_text: str, previous_texts: list[str]
    ) -> str:
        """Backwards-compatible thin wrapper — see
        :func:`src.novel.tools.writer_postprocess.dedup_paragraphs`.
        """
        return _module_dedup_paragraphs(new_text, previous_texts)

    # ------------------------------------------------------------------
    # 角色名称校验 + 占位符替换
    # ------------------------------------------------------------------

    @staticmethod
    def _check_character_names(
        text: str, characters: list[CharacterProfile]
    ) -> str:
        """Backwards-compatible thin wrapper — see
        :func:`src.novel.tools.writer_postprocess.check_character_names`.
        """
        return _module_check_character_names(text, characters)

    # ------------------------------------------------------------------
    # 角色档案构建（完整版，含外貌锁定）
    # ------------------------------------------------------------------

    def _build_character_description(
        self, characters: list[CharacterProfile]
    ) -> str:
        if not characters:
            return "（无指定角色）"

        parts: list[str] = []
        for c in characters:
            traits = "、".join(c.personality.traits) if c.personality.traits else "未知"
            speech = c.personality.speech_style
            desc = (
                f"- {c.name}（{c.gender}，{c.age}岁，{c.occupation}）\n"
            )
            # 外貌锁定：每次都包含完整外貌描述，防止角色漂移
            if c.appearance:
                app = c.appearance
                desc += (
                    f"  外貌：身高{app.height}，{app.build}体型，"
                    f"{app.hair}，{app.eyes}，{app.clothing_style}"
                )
                if app.distinctive_features:
                    desc += f"，特征：{'、'.join(app.distinctive_features)}"
                desc += "\n"
            desc += (
                f"  性格：{traits}\n"
                f"  说话风格：{speech}\n"
                f"  核心信念：{c.personality.core_belief}\n"
                f"  缺陷：{c.personality.flaw}"
            )
            if c.personality.catchphrases:
                desc += f"\n  口头禅：{'、'.join(c.personality.catchphrases)}"
            # 角色弧线锁定
            if c.character_arc:
                desc += f"\n  初始状态：{c.character_arc.initial_state}"
                desc += f"\n  最终状态：{c.character_arc.final_state}"
            parts.append(desc)

        return "\n".join(parts)

    def _build_world_description(self, world_setting: WorldSetting) -> str:
        parts = [
            f"时代背景：{world_setting.era}",
            f"地域设定：{world_setting.location}",
        ]

        if world_setting.power_system:
            levels = ", ".join(
                lv.name for lv in world_setting.power_system.levels
            )
            parts.append(f"力量体系：{world_setting.power_system.name}（{levels}）")

        if world_setting.rules:
            parts.append("世界规则：" + "；".join(world_setting.rules))

        if world_setting.terms:
            term_list = [f"{k}={v}" for k, v in list(world_setting.terms.items())[:10]]
            parts.append("专有名词：" + "、".join(term_list))

        return "\n".join(parts)

    def _get_style_prompt(self, style_name: str) -> str:
        try:
            preset = get_style(style_name)
            prompt = preset.get("system_prompt", "")
            examples = preset.get("few_shot_examples", [])
            if examples:
                prompt += "\n\n【风格示例】\n" + "\n---\n".join(examples[:2])
            return prompt
        except KeyError:
            log.warning("未知风格预设 '%s'，使用默认写作指令", style_name)
            return "你是一位专业的小说作家，文笔流畅，善于刻画人物和营造氛围。"


# ---------------------------------------------------------------------------
# LangGraph 节点函数
# ---------------------------------------------------------------------------


def writer_node(state: dict, config: Optional[RunnableConfig] = None) -> dict:
    """LangGraph 节点函数：作家写初稿（默认整章一气呵成，可按需切回分场景模式）。"""
    decisions: list[dict] = []
    errors: list[dict] = []

    runtime = (config or {}).get("configurable", {}).get("runtime") if isinstance(config, dict) else None

    # 创建 LLM 客户端（优先复用 runtime，兼容独立测试调用）
    llm = None
    if runtime is not None and hasattr(runtime, "get_llm"):
        try:
            llm = runtime.get_llm("scene_writing", state)
        except Exception as exc:
            log.warning("Writer runtime LLM 获取失败: %s", exc)
    if llm is None:
        llm_config = get_stage_llm_config(state, "scene_writing")
        try:
            llm = create_llm_client(llm_config)
        except Exception as exc:
            return {
                "errors": [{"agent": "Writer", "message": f"LLM 初始化失败: {exc}"}],
                "completed_nodes": ["writer"],
            }

    writer = Writer(llm)

    current_chapter = state.get("current_chapter", 1)
    total_chapters = state.get("total_chapters", 1)
    scene_plans = state.get("current_scenes") or []
    genre = state.get("genre", "")
    style_name = state.get("style_name") or default_style_for_genre(genre)

    budget_mode_writer = state.get("budget_mode", False)
    feedback_prompt = state.get("feedback_prompt", "")
    debt_summary = state.get("debt_summary", "")
    continuity_brief = state.get("continuity_brief", "")
    style_bible = state.get("style_bible")
    previous_handoff = state.get("previous_handoff")
    beat_sheet = state.get("current_beat_sheet")

    current_rewrite = state.get("current_chapter_rewrite_prompt", "")
    if current_rewrite:
        feedback_prompt = current_rewrite
    elif not feedback_prompt:
        # 兼容 FeedbackInjector 通道（优先 runtime，其次 state）
        feedback_injector = (
            getattr(runtime, "feedback_injector", None) if runtime is not None else None
        ) or state.get("feedback_injector")
        novel_id = state.get("novel_id", "")
        if feedback_injector and novel_id:
            try:
                feedback_prompt = feedback_injector.get_feedback_prompt(
                    novel_id, current_chapter
                )
            except Exception:
                log.debug("Failed to get feedback prompt", exc_info=True)

    # 设置主线上下文和故事位置
    outline_data = state.get("outline")
    main_storyline = {}
    storyline_progress = ""
    if outline_data and isinstance(outline_data, dict):
        main_storyline = outline_data.get("main_storyline", {})
        ch_outline_for_progress = state.get("current_chapter_outline")
        if ch_outline_for_progress and isinstance(ch_outline_for_progress, dict):
            storyline_progress = (
                ch_outline_for_progress.get("storyline_progress", "")
                or ch_outline_for_progress.get("goal", "")
            )

    if main_storyline:
        writer.set_storyline_context(
            main_storyline=main_storyline,
            current_chapter=current_chapter,
            total_chapters=total_chapters,
            storyline_progress=storyline_progress,
        )

    # 设置章节任务书（优先读取最新 current_chapter_brief，再回退 outline 嵌套 dict）
    ch_outline_data = state.get("current_chapter_outline")
    chapter_brief_dict = (
        state.get("current_chapter_brief")
        or (ch_outline_data.get("chapter_brief") if isinstance(ch_outline_data, dict) else None)
    )
    if chapter_brief_dict and isinstance(chapter_brief_dict, dict):
        writer.set_chapter_brief(chapter_brief_dict)

    if not ch_outline_data:
        return {
            "errors": [{"agent": "Writer", "message": "当前章节大纲不存在"}],
            "completed_nodes": ["writer"],
        }

    try:
        chapter_outline = ChapterOutline(**ch_outline_data) if isinstance(ch_outline_data, dict) else ch_outline_data
    except Exception as exc:
        return {
            "errors": [{"agent": "Writer", "message": f"章节大纲解析失败: {exc}"}],
            "completed_nodes": ["writer"],
        }

    characters = []
    for c_data in state.get("characters", []):
        try:
            characters.append(CharacterProfile(**c_data) if isinstance(c_data, dict) else c_data)
        except Exception as exc:
            # 严禁静默丢弃角色！否则会导致 Writer 漏掉人物且 fix_surname_drift 误改角色姓氏
            if isinstance(c_data, dict) and c_data.get("name"):
                cname = str(c_data["name"]).strip()
                log.warning(
                    "角色「%s」CharacterProfile 严格校验失败(%s)，已以兜底档案保留以防漏人/姓氏误改",
                    cname, exc,
                )
                try:
                    from src.novel.models.character import Appearance, Personality

                    raw_gender = c_data.get("gender")
                    gender = raw_gender if raw_gender in ("男", "女", "其他") else "其他"
                    raw_age = c_data.get("age")
                    age = int(raw_age) if isinstance(raw_age, (int, float)) and raw_age >= 0 else 25
                    raw_app = c_data.get("appearance") if isinstance(c_data.get("appearance"), dict) else {}
                    raw_per = c_data.get("personality") if isinstance(c_data.get("personality"), dict) else {}
                    raw_traits = list(raw_per.get("traits") or [])
                    while len(raw_traits) < 3:
                        raw_traits.append("沉稳")
                    fallback_profile = CharacterProfile(
                        character_id=str(c_data.get("character_id") or cname),
                        name=cname,
                        alias=[str(a) for a in (c_data.get("alias") or []) if a],
                        gender=gender,
                        age=min(age, 1_000_000),
                        occupation=str(c_data.get("occupation") or "角色"),
                        role=str(c_data.get("role") or "配角"),
                        appearance=Appearance(
                            height=str(raw_app.get("height") or "中等"),
                            build=str(raw_app.get("build") or "匀称"),
                            hair=str(raw_app.get("hair") or "黑发"),
                            eyes=str(raw_app.get("eyes") or "黑眸"),
                            clothing_style=str(raw_app.get("clothing_style") or "常服"),
                            distinctive_features=list(raw_app.get("distinctive_features") or []),
                        ),
                        personality=Personality(
                            traits=raw_traits[:7],
                            core_belief=str(raw_per.get("core_belief") or "立足自身"),
                            motivation=str(raw_per.get("motivation") or "推进自身目标"),
                            flaw=str(raw_per.get("flaw") or "固执"),
                            speech_style=str(raw_per.get("speech_style") or "克制"),
                            catchphrases=list(raw_per.get("catchphrases") or []),
                        ),
                    )
                    characters.append(fallback_profile)
                except Exception as inner_exc:
                    log.warning("角色「%s」兜底构造仍失败: %s", cname, inner_exc)

    world_data = state.get("world_setting")
    world_setting = None
    if world_data:
        try:
            world_setting = WorldSetting(**world_data) if isinstance(world_data, dict) else world_data
        except Exception:
            pass
    if world_setting is None:
        world_setting = WorldSetting(era="未知", location="未知")

    # 降级衔接上下文（当缺少结构化 ChapterHandoff 时启用）
    context = ""
    if current_chapter > 1:
        brief = (
            state.get("current_chapter_brief")
            or (state.get("current_chapter_outline") or {}).get("chapter_brief")
            or state.get("chapter_brief")
            or {}
        )
        tail_summary = str(brief.get("previous_chapter_tail_summary", "") or "").strip()
        end_hook = str(brief.get("previous_chapter_end_hook", "") or "").strip()
        parts = []
        if tail_summary:
            parts.append(f"上章结尾状态：{tail_summary}")
        if end_hook:
            parts.append(f"上章钩子：{end_hook}")
        context = "\n".join(parts)

    if not scene_plans:
        scene_plans = [
            {"scene_number": i + 1, "target_words": chapter_outline.estimated_words // 3}
            for i in range(3)
        ]

    writing_mode = state.get("writing_mode", "continuous")
    try:
        chapter = writer.generate_chapter(
            chapter_outline=chapter_outline,
            scene_plans=scene_plans,
            characters=characters,
            world_setting=world_setting,
            context=context,
            style_name=style_name,
            debt_summary=debt_summary,
            budget_mode=budget_mode_writer,
            feedback_prompt=feedback_prompt,
            continuity_brief=continuity_brief,
            writing_mode=writing_mode,
            beat_sheet=beat_sheet,
            style_bible=style_bible,
            previous_handoff=previous_handoff,
        )

        decisions.append({
            "agent": "Writer",
            "step": "generate_chapter",
            "decision": f"生成第{current_chapter}章完成（{writing_mode}）",
            "reason": f"共{len(chapter.scenes)}幕，总字数{chapter.word_count}",
            "data": {
                "chapter_number": current_chapter,
                "writing_mode": writing_mode,
                "scene_count": len(chapter.scenes),
                "word_count": chapter.word_count,
            },
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

        return {
            "current_chapter_text": chapter.full_text,
            "current_scenes": [s.model_dump() for s in chapter.scenes],
            "decisions": decisions,
            "errors": errors,
            "completed_nodes": ["writer"],
        }

    except Exception as exc:
        log.error("Writer 章节生成失败: %s", exc)
        return {
            "errors": [{"agent": "Writer", "message": f"章节生成失败: {exc}"}],
            "decisions": [{
                "agent": "Writer",
                "step": "generate_chapter",
                "decision": "章节生成失败",
                "reason": str(exc),
                "data": None,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }],
            "completed_nodes": ["writer"],
        }
