"""LineEditor — 专职文字编辑 Agent（二遍精修，去口语化与文风提纯）。

设计理念（Writers' Room 职责分离）：
- Writer 初稿负责“一气呵成讲好故事、打通因果与人物动机”；
- LineEditor 负责“文字减脂增肌”：清除口语化/口水话、消除直白情绪播报、
  打磨对话潜台词、去除相邻段落句式/意象重复、严格对齐本书 VoiceBible。

不可违背的铁律：
1. **绝对保真**：严禁改动任何剧情事实、人物生死伤势、地点/时间锚点、
   角色名字、新确立的约定与章末钩子；
2. **安全兜底**：若精修失败、输出空文本、长度偏离初稿 [65%, 135%] 区间
   或检出元信息/JSON 泄漏，自动回退保留初稿，保证精修“只增不损”。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

try:
    from langchain_core.runnables import RunnableConfig
except ImportError:  # pragma: no cover
    RunnableConfig = dict  # type: ignore[misc, assignment]

from src.llm.llm_client import LLMClient, LLMResponse
from src.novel.templates.style_presets import get_style
from src.novel.tools.writer_postprocess import fix_surname_drift, sanitize_chapter_text
from src.novel.utils import count_words

log = logging.getLogger("novel.line_editor")


_LINE_EDITOR_SYSTEM = """\
你是一位顶尖长篇小说文字责编（Line Editor）。你的唯一工作是对初稿进行文字精修，提升书面文学质感，**彻底根除口语化、口水话与 AI 套话**。

【绝对红线 — 严禁违反】
1. **零剧情篡改**：不得增删任何核心事件、不得改变角色生死/伤势/去向/决定、不得更改任何角色姓名、时间点、地名、数字或章末悬念。
2. **去水不减肉（严禁削干削平）**：
   - 精修只砍“口水废话、播报腔与重复套话”，**严禁把饱满的感官描写、环境氛围、人物冷幽默反差、高潮慢镜头与旁观者反应镜头删成干瘪的案情纪要**；
   - **尊重目标风格的段落呼吸**：除快节奏短段爽文外，严禁把中长叙事段切碎成一行一句的电报体或逐行清单；若初稿出现过多过碎电报体或纯问答流水账，应将同镜头内的动作、环境与对话自然融合为流畅中长段，仅在关键转折或高潮落锤处留短段。
3. **直出正文**：只输出精修后的完整章节正文，禁止输出任何说明、修改总结、标题前缀、Markdown 代码块或元信息。

【精修核心动作】
1. **去口语化，同时根治“高级 AI 极简装逼腔”**：
   - 将叙述段落中的口水连接词、现代网梗、播报腔（如“说实话”“老实讲”“不得不说”“话说回来”“简直了”“整个人都懵了”）改写为自然流畅的书面叙事；
   - **重点拆解 AI 否定排比与刻意金句**：将密集出现的「不是 A，而是/更像 B」「没有 A，没有 B，只有 C」「我不 X，我只 Y」改写为直接、具体、有温度的正面描写；把僵硬的“全员三五字冷峻对偶台词”舒展为符合各自身份与脾气的活人说话方式（允许适度的人情圆滑、火气毛边、语气停顿与生活气息），**切忌把活生生的句子越修越短、越修越冷硬**。
2. **动作替代情绪陈述（Show Don't Tell）**：
   - 将“他心里非常愤怒/害怕/震惊/难过”“一股莫名的情绪涌上心头”等直白情绪播报，改为贴合人物性格的身体反应、微动作、眼神或环境映照。
3. **清扫 AI 味与句式复读**：
   - 清除高频 AI 痕迹词（“不由得”“深深的”“满满的”“仿佛/宛如”滥用、“瞳孔骤缩”“嘴角微扬”高频复读）；
   - 打散相邻段落雷同的句式开头与重复意象，让中长复句与短句自然错落、文气舒展连贯。
4. **严格对齐目标叙事声音**（见下方风格锚定与示范）。
"""


def _build_voice_anchor(
    style_name: str,
    style_bible: dict[str, Any] | None,
) -> str:
    """组装高信噪比的目标叙事声音锚定块。"""
    parts: list[str] = []

    if style_bible and isinstance(style_bible, dict):
        if style_bible.get("voice_description"):
            parts.append(f"- 核心语感：{style_bible['voice_description']}")
        if style_bible.get("narrative_pov"):
            parts.append(f"- 叙述视角：{style_bible['narrative_pov']}")
        if style_bible.get("register_style"):
            parts.append(f"- 书面语域：{style_bible['register_style']}")
        if style_bible.get("dialogue_style"):
            parts.append(f"- 对话要求：{style_bible['dialogue_style']}")
        anti = style_bible.get("anti_patterns") or []
        if anti:
            parts.append("- 本书禁用写法：" + "；".join(str(a) for a in anti[:5]))
        exemplars = style_bible.get("exemplar_paragraphs") or []
        if exemplars:
            parts.append("\n【目标文风范例（学习其语感与节奏，勿照抄内容）】")
            for idx, ex in enumerate(exemplars[:2], 1):
                parts.append(f"范例{idx}：{ex}")

    if not parts and style_name:
        try:
            preset = get_style(style_name)
            if preset.get("system_prompt"):
                parts.append(f"- 风格基调：{preset['system_prompt']}")
            examples = preset.get("few_shot_examples") or []
            if examples:
                parts.append(f"\n【目标文风范例】\n{examples[0]}")
        except KeyError:
            parts.append("- 风格基调：自然鲜活、长短句错落的中文书面长篇叙事，兼顾世情烟火气与人物说话辨识度，避免极简冷硬的 AI 金句腔。")

    return "\n".join(parts)


class LineEditor:
    """专职文字精修编辑。"""

    def __init__(self, llm: LLMClient) -> None:
        self.llm = llm

    def edit_chapter(
        self,
        chapter_text: str,
        *,
        chapter_number: int = 1,
        style_name: str = "",
        style_bible: dict[str, Any] | None = None,
        targeted_feedback: list[str] | None = None,
        character_names: list[str] | None = None,
    ) -> tuple[str, bool, str]:
        """对整章初稿执行去口语化与文笔提纯。

        Returns:
            ``(edited_text, applied, reason)``：若校验不通过或异常，回退返回原稿
            且 ``applied=False``。
        """
        if not chapter_text or len(chapter_text.strip()) < 200:
            return chapter_text, False, "text_too_short"

        orig_words = count_words(chapter_text)
        voice_anchor = _build_voice_anchor(style_name, style_bible)

        feedback_block = ""
        is_immersion_rework = False
        if targeted_feedback:
            items = "\n".join(f"- {fb}" for fb in targeted_feedback[:6])
            is_immersion_rework = any(
                k in items
                for k in ("narrative_immersion", "干瘪", "平淡", "电报体", "感官", "反应镜头", "画面")
            )
            enrichment_note = (
                "\n（本次包含画面沉浸感/叙事干瘪定向回流：在不改变任何既定剧情事实、"
                "人物去向、数字与章末悬念的前提下，允许为过干的段落补足具象感官细节、"
                "环境氛围、角色微动作与旁观者反应镜头，并将过碎的电报体合并成有呼吸感的中长段。）\n"
                if is_immersion_rework
                else ""
            )
            feedback_block = (
                "\n【主编定向修改意见（必须逐条修正）】\n"
                f"{items}\n"
                f"{enrichment_note}"
            )

        names_block = ""
        if character_names:
            names_block = (
                f"\n【合法角色名（精修时严禁改动拼写）】：{'、'.join(character_names[:20])}\n"
            )

        user_prompt = (
            f"【目标叙事声音】\n{voice_anchor}\n"
            f"{names_block}"
            f"{feedback_block}\n"
            f"【待精修的第{chapter_number}章初稿（约{orig_words}字）】\n"
            f"{chapter_text}\n\n"
            "请在不改动任何剧情事实、人物动作结果和章末钩子的前提下，输出精修后的完整章节正文："
        )

        # 输出 token 预算留足余量（约 2x 中文字符数）
        max_tokens = min(max(int(len(chapter_text) * 2.2), 2048), 8192)

        try:
            response: LLMResponse = self.llm.chat(
                messages=[
                    {"role": "system", "content": _LINE_EDITOR_SYSTEM},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.55,
                json_mode=False,
                max_tokens=max_tokens,
            )
        except Exception as exc:
            log.warning("第%d章 LineEditor LLM 调用失败，保留初稿: %s", chapter_number, exc)
            return chapter_text, False, f"llm_error:{exc}"

        if not response or not response.content or not response.content.strip():
            return chapter_text, False, "empty_response"

        raw_out = response.content.strip()
        # 防止 LLM 输出元信息/JSON 垃圾覆盖正文（须在 sanitize 前检测，避免方括号被洗掉后残留说明句）
        if raw_out.startswith(("{", "```", "修改说明", "精修说明", "【修改", "【精修")):
            log.warning("第%d章 LineEditor 输出含元信息，保留初稿", chapter_number)
            return chapter_text, False, "meta_output_rejected"

        edited = sanitize_chapter_text(raw_out)
        if not edited:
            return chapter_text, False, "empty_after_sanitize"

        # 长度安全围栏：常规精修 [65%, 135%]；画面沉浸感补血肉定向回流放宽上限至 150%
        upper_ratio = 1.50 if is_immersion_rework else 1.35
        edited_words = count_words(edited)
        ratio = edited_words / max(orig_words, 1)
        if ratio < 0.65 or ratio > upper_ratio:
            log.warning(
                "第%d章 LineEditor 长度比例异常 (%.2f: %d→%d字, 上限%.2f)，保留初稿",
                chapter_number, ratio, orig_words, edited_words, upper_ratio,
            )
            return chapter_text, False, f"length_ratio_out_of_bounds:{ratio:.2f}"

        return edited, True, f"edited:{orig_words}->{edited_words}"


def line_editor_node(state: dict, config: Optional[RunnableConfig] = None) -> dict[str, Any]:
    """LangGraph 节点：专职文字编辑（支持 budget_mode 跳过与审稿定向回流）。"""
    chapter_text = state.get("current_chapter_text") or ""
    chapter_number = int(state.get("current_chapter") or 1)
    budget_mode = bool(state.get("budget_mode", False))
    targeted_feedback = list(state.get("line_edit_feedback") or [])

    # 从 configurable runtime 读取可选开关
    runtime = (config or {}).get("configurable", {}).get("runtime") if isinstance(config, dict) else None
    enable_line_edit = getattr(runtime, "enable_line_edit", True) if runtime is not None else True

    # budget_mode 或关闭精修且非审稿定向回流时直接透传
    if not chapter_text or (not targeted_feedback and (budget_mode or not enable_line_edit)):
        return {
            "line_edit_feedback": [],
            "completed_nodes": ["line_editor"],
        }

    # System One（Jev 范式）前置门控：仅在首轮无定向退稿意见时评估，
    # 初稿书面质感与画面沉浸均高置信达标则直接跳过慢速精修；
    # 若检出具体弱项（口语化/干瘪碎段/AI硬禁套话），将定向提示透传给 LineEditor 精准修补。
    decision_gate = getattr(runtime, "decision_gate", None) if runtime is not None else None
    gate_hints: list[str] = []
    if (
        not targeted_feedback
        and decision_gate is not None
        and getattr(decision_gate, "enable_line_edit_gate", True)
    ):
        try:
            quality_cfg = (state.get("config", {}) or {}).get("quality", {}) or {}
            hard_ban = quality_cfg.get("ai_flavor_hard_ban")
            gate_res = decision_gate.should_run_line_editor(
                chapter_text,
                style_anchor=str(state.get("style_name") or ""),
                hard_ban_phrases=hard_ban,
            )
            if not gate_res.should_edit:
                log.info("第%d章 %s (%.0fms)", chapter_number, gate_res.reason, gate_res.total_latency_ms)
                return {
                    "line_edit_feedback": [],
                    "decisions": [{
                        "agent": "LineEditor",
                        "step": "decision_gate_line_edit",
                        "decision": f"第{chapter_number}章 System One 门控放行，跳过首轮精修",
                        "reason": gate_res.reason,
                        "data": gate_res.to_dict(),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }],
                    "completed_nodes": ["line_editor"],
                }
            log.info("第%d章 %s (%.0fms)", chapter_number, gate_res.reason, gate_res.total_latency_ms)
            _AXIS_HINT_MAP = {
                "prose_register": "[prose_register] 重点消除口语化/网络腔，同时根治过度极简的“AI金句腔”，恢复自然舒展的活人语流",
                "narrative_immersion": "[narrative_immersion] 重点补足感官画面、人群烟火气与段落呼吸，避免电报体碎段或纯问答流水账",
                "trope_overuse": f"[trope_overuse] {gate_res.reason}，请以具体物感/动作替换陈词滥调",
                "ai_minimalism": f"[ai_minimalism] {gate_res.reason}，请将“不是A而是/更像B”“没有A只有B”“不X只Y”等 AI 否定排比与刻意冷峻短句改写为自然从容、有活人温度的正面叙述与对话",
            }
            spans = getattr(gate_res, "flagged_spans", ()) or ()
            if spans:
                for sp in spans[:4]:
                    base_hint = _AXIS_HINT_MAP.get(sp.axis, f"[{sp.axis}] 请重点精修")
                    gate_hints.append(
                        f"{base_hint}（精准定位：第{sp.start_para}-{sp.end_para}段，如「{sp.excerpt[:40]}…」；其余达标段落请尽量保持原貌）"
                    )
            else:
                for ax in gate_res.weak_axes:
                    if ax in _AXIS_HINT_MAP:
                        gate_hints.append(_AXIS_HINT_MAP[ax])
        except Exception as exc:
            log.warning("第%d章 System One LineEditor 门控异常，安全回退至正常精修: %s", chapter_number, exc)

    # 获取 LLM（优先复用 runtime 注入，否则走标准工厂）
    llm = None
    if runtime is not None and hasattr(runtime, "get_llm"):
        try:
            llm = runtime.get_llm("line_editing", state)
        except Exception as exc:
            log.warning("LineEditor 获取 runtime LLM 失败: %s", exc)
    if llm is None:
        try:
            from src.llm.llm_client import create_llm_client
            from src.novel.llm_utils import get_stage_llm_config

            llm_cfg = get_stage_llm_config(state, "line_editing")
            llm = create_llm_client(llm_cfg)
        except Exception as exc:
            log.warning("LineEditor LLM 初始化失败，保留初稿: %s", exc)
            return {
                "line_edit_feedback": [],
                "completed_nodes": ["line_editor"],
            }

    char_names: list[str] = []
    all_known_names: set[str] = set()
    for c in (state.get("characters") or []):
        if isinstance(c, dict) and c.get("name"):
            char_names.append(str(c["name"]))
            all_known_names.add(str(c["name"]))
            for al in (c.get("alias") or []):
                if al:
                    all_known_names.add(str(al))
    # 并入节拍表/账本已登记的次要角色名，防止误将合法同名配角改写为主角名
    beat_sheet = state.get("current_beat_sheet")
    if isinstance(beat_sheet, dict):
        for n in (beat_sheet.get("active_characters") or []):
            if n:
                all_known_names.add(str(n))
    ledger = (
        getattr(runtime, "ledger", None) if runtime is not None else None
    ) or state.get("ledger_store")
    if ledger is not None and hasattr(ledger, "snapshot_for_chapter"):
        try:
            snap = ledger.snapshot_for_chapter(chapter_number)
            for a in (snap.get("active_characters") or []):
                if isinstance(a, dict) and a.get("name"):
                    all_known_names.add(str(a["name"]))
        except Exception:
            pass

    editor = LineEditor(llm)
    effective_feedback = targeted_feedback or gate_hints or None
    edited_text, applied, reason = editor.edit_chapter(
        chapter_text,
        chapter_number=chapter_number,
        style_name=state.get("style_name", ""),
        style_bible=state.get("style_bible"),
        targeted_feedback=effective_feedback,
        character_names=char_names,
    )
    if applied and edited_text and char_names:
        edited_text = fix_surname_drift(
            edited_text, char_names, all_known_names=all_known_names
        )

    line_edit_count = int(state.get("line_edit_count") or 0)
    if targeted_feedback:
        line_edit_count += 1

    decision = {
        "agent": "LineEditor",
        "step": "line_edit_rework" if targeted_feedback else "line_edit",
        "decision": f"第{chapter_number}章文字精修{'完成' if applied else '跳过/回退'} ({reason})",
        "reason": "审稿定向文风回流" if targeted_feedback else "常规去口语化与书面提纯",
        "data": {"applied": applied, "reason": reason, "targeted": bool(targeted_feedback)},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    return {
        "current_chapter_text": edited_text,
        "line_edit_count": line_edit_count,
        "line_edit_feedback": [],
        "decisions": [decision],
        "completed_nodes": ["line_editor"],
    }


__all__ = ["LineEditor", "line_editor_node"]
