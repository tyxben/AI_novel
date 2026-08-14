"""章节记录构建 + actual_summary 生成/回填（原 ``NovelPipeline`` 相关方法）。

全部为显式传参的模块级函数；``NovelPipeline`` 上的同名方法保留为
thin wrapper 委托到这里。state / outline 的变更保持原地修改语义。
"""

from __future__ import annotations

import logging

from src.novel.utils import count_words

from .titles import _extract_title_from_text, _sanitize_title

log = logging.getLogger("novel")


def _build_chapter_record(
    state: dict,
    ch_num: int,
    ch_title: str,
    chapter_text: str,
) -> dict:
    """Build the ch_data dict persisted for a chapter.

    Extracts the quality report from ``state["current_chapter_quality"]`` and
    merges it into the chapter record. Distinguishes four cases via two
    orthogonal flags (``rule_checked``, ``scored_by_llm``):

    +-----------------+--------------+---------------+
    | case            | rule_checked | scored_by_llm |
    +-----------------+--------------+---------------+
    | LLM-scored      | True         | True          |
    | Budget mode     | True         | False         |
    | Reviewer crash  | False        | False         |
    | Non-dict report | False        | False         |
    +-----------------+--------------+---------------+

    ``rule_checked=False`` is the only signal that the reviewer never
    produced a structured report. Downstream code that wants to re-score
    a chapter must check this flag, not ``scored_by_llm``.

    The helper is defensive against malformed reviewer output: any field
    that is not the expected dict type is treated as missing, and the
    ch_data dict is still built without raising.
    """
    raw_report = state.get("current_chapter_quality")
    quality_report = raw_report if isinstance(raw_report, dict) else {}

    scores_raw = quality_report.get("scores")
    scores = scores_raw if isinstance(scores_raw, dict) else {}

    retention_raw = quality_report.get("retention_scores")
    retention = retention_raw if isinstance(retention_raw, dict) else {}

    rule_check_raw = quality_report.get("rule_check")
    rule_check = rule_check_raw if isinstance(rule_check_raw, dict) else {}

    # Average only numeric values; silently drop strings/None/etc. so one
    # bad entry doesn't poison the whole score.
    quality_score: float | None = None
    if scores:
        numeric = [v for v in scores.values() if isinstance(v, (int, float))]
        if numeric:
            quality_score = sum(numeric) / len(numeric)

    scenes_raw = state.get("current_scenes")
    scenes = scenes_raw if isinstance(scenes_raw, list) else []

    return {
        "chapter_number": ch_num,
        "title": ch_title,
        "full_text": chapter_text,
        "word_count": count_words(chapter_text),
        "status": "draft",
        "quality_score": quality_score,
        "quality_scores": scores or None,
        "retention_scores": retention or None,
        "rule_passed": rule_check.get("passed", True),
        "rule_checked": bool(rule_check),
        "scored_by_llm": bool(scores),
        "scenes": scenes,
    }


def _generate_actual_summary(
    chapter_text: str,
    chapter_number: int,
    title: str,
    state: dict | None = None,
) -> str:
    """Generate a brief summary of what actually happened in a chapter.

    Used to backfill the outline so future planning has accurate context
    instead of relying on the planned goal which may diverge from reality.
    """
    if not chapter_text or len(chapter_text) < 50:
        return ""

    from src.llm.llm_client import create_llm_client
    from src.novel.llm_utils import get_stage_llm_config

    try:
        llm_config = get_stage_llm_config(state or {}, "outline_generation")
        llm = create_llm_client(llm_config)
    except Exception:
        # Fallback: use last 200 chars as summary
        return chapter_text[-200:].strip()

    # Use the ending portion for efficiency
    text_for_summary = chapter_text[-2000:] if len(chapter_text) > 2000 else chapter_text

    try:
        response = llm.chat(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "你是一位小说编辑助手。请用2-3句话总结本章实际发生的关键事件、"
                        "解决了什么问题、留下了什么悬念。重点描述结果而非过程。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"第{chapter_number}章「{title}」内容:\n{text_for_summary}\n\n"
                        f"请总结本章实际发生了什么（2-3句话）:"
                    ),
                },
            ],
            temperature=0.3,
            max_tokens=256,
        )
        return response.content.strip() if response.content else ""
    except Exception:
        # Fallback
        return chapter_text[-200:].strip()


def _persist_chapter_actual_summary(
    fm,
    novel_id: str,
    ch_num: int,
    chapter_text: str,
    title: str,
    state: dict | None = None,
    previous_text: str | None = None,
    *,
    generate_summary=None,
    lookup_summary=None,
) -> str:
    """生成 actual_summary 并同步到 state.outline + novel.json.outline 两处。

    D4 修复：原主循环只写 state.outline，novel.json 持久化只同步
    characters/world_setting，导致 novel.json.outline.actual_summary 永远空。
    重写路径 (apply_feedback / rewrite_affected_chapters / polish_chapters)
    完全跳过 actual_summary 回填。本 helper 提供统一入口，确保两处一致。

    H2 成本优化（D4 follow-up）：``previous_text`` 显式传入"重写前的原文"。
    如与 ``chapter_text`` 字节完全相同，跳过 LLM 调用 + outline 写入（沿用
    现有 actual_summary）。polish 100 章中部分章未实质改动时省 LLM call。
    主循环新章不传 previous_text，永远生成。

    L1 关于 ``state.outline``：本 helper 仅 in-memory 修改 state.outline；
    polish/rewrite 路径不会显式 checkpoint state.outline 到磁盘。一致性靠
    novel.json 的同步写入承担（保存到 ``novel.json.outline``）。callers
    重启后从 novel.json 重建 state 即可拿到最新 actual_summary。

    ``generate_summary`` / ``lookup_summary`` 默认为本模块的
    ``_generate_actual_summary`` / ``_lookup_actual_summary``；
    ``NovelPipeline`` wrapper 显式传入 self 的同名方法，保证
    ``patch.object(pipe, "_generate_actual_summary")`` 等实例级 patch
    继续生效。

    失败仅 log warning，不 raise — actual_summary 是辅助字段，缺失不阻塞主流程。
    返回 summary 字符串（失败或跳过 LLM 返回沿用值；无值时 ""）。
    """
    if generate_summary is None:
        generate_summary = _generate_actual_summary
    if lookup_summary is None:
        lookup_summary = _lookup_actual_summary
    if not chapter_text or len(chapter_text) < 50:
        return ""
    # H2 成本优化：文本未变时不重新生成 LLM summary（直接复用 outline 现值）
    if previous_text is not None and previous_text == chapter_text:
        existing = lookup_summary(state, fm, novel_id, ch_num)
        if existing:
            log.debug(
                "第%d章文本未变，跳过 actual_summary 重新生成（沿用现有 %d 字摘要）",
                ch_num, len(existing),
            )
            return existing
        # 无现值：仍走 LLM 生成兜底（首次回填路径）
    try:
        summary = generate_summary(
            chapter_text, ch_num, title, state=state
        )
    except Exception as exc:
        log.warning("第%d章 actual_summary 生成失败: %s", ch_num, exc)
        return ""
    # 防御：_generate_actual_summary 在 mock/异常路径下可能返回非 str
    # （比如测试里 LLM 是 MagicMock，response.content.strip() 也是 MagicMock）。
    # 写入 outline 后 save_novel 会触发 JSON 序列化失败 → 直接拒绝。
    if not isinstance(summary, str) or not summary:
        return ""

    # 同步到 state.outline
    if state is not None:
        outline = state.get("outline") or {}
        if isinstance(outline, dict):
            for ch in outline.get("chapters", []) or []:
                if isinstance(ch, dict) and ch.get("chapter_number") == ch_num:
                    ch["actual_summary"] = summary
                    break

    # 同步到 novel.json.outline。fm.save_novel 内部用 _novel_lock 保护
    # 单次写；这里不嵌套外层锁（同 fd 重申请会抛 BlockingIOError）。
    # NOTE: load → mutate → save 仍非原子；与 fm 内其它单点写共享相同
    # "best-effort 单线程" 假设（pipeline 模块本来就没保护过 outline 写）。
    # 真并发场景由调用方（CLI / MCP / agent_chat）通过 session 串行规避。
    try:
        novel_data = fm.load_novel(novel_id) or {}
        nd_outline = novel_data.get("outline")
        if isinstance(nd_outline, dict):
            for ch in nd_outline.get("chapters", []) or []:
                if isinstance(ch, dict) and ch.get("chapter_number") == ch_num:
                    ch["actual_summary"] = summary
                    break
            novel_data["outline"] = nd_outline
            fm.save_novel(novel_id, novel_data)
    except Exception as exc:
        log.warning(
            "第%d章 actual_summary 持久化到 novel.json 失败: %s", ch_num, exc
        )
    return summary


def _lookup_actual_summary(
    state: dict | None,
    fm,
    novel_id: str,
    ch_num: int,
) -> str:
    """查 state.outline → novel.json.outline 顺序找已有 actual_summary。

    H2 成本优化：``_persist_chapter_actual_summary`` 在 previous_text 与
    chapter_text 相同时调用本方法复用旧值，避免重新调 LLM。
    """
    if state is not None:
        outline = state.get("outline") or {}
        if isinstance(outline, dict):
            for ch in outline.get("chapters", []) or []:
                if isinstance(ch, dict) and ch.get("chapter_number") == ch_num:
                    s = ch.get("actual_summary")
                    if isinstance(s, str) and s:
                        return s
                    break
    try:
        novel_data = fm.load_novel(novel_id) or {}
        outline = novel_data.get("outline") or {}
        if isinstance(outline, dict):
            for ch in outline.get("chapters", []) or []:
                if isinstance(ch, dict) and ch.get("chapter_number") == ch_num:
                    s = ch.get("actual_summary")
                    if isinstance(s, str) and s:
                        return s
                    break
    except Exception:
        pass
    return ""


def _backfill_outline_entry(state: dict, ch_num: int, chapter_text: str) -> None:
    """Update placeholder outline entries with data from generated chapter.

    When the LLM returns fewer chapters than requested during outline
    generation, missing slots are filled with placeholder data (title=
    "第N章", goal="待规划"). After a chapter is actually written, this
    method patches the outline entry so it reflects real content.

    IMPORTANT: Only patches title and chapter_summary. Does NOT overwrite
    goal or key_events with raw chapter text — doing so would pollute the
    outline and cause subsequent chapters to repeat the same content.
    """
    outline = state.get("outline")
    if not outline or not isinstance(outline, dict):
        return
    chapters = outline.get("chapters", [])
    for ch in chapters:
        if ch.get("chapter_number") != ch_num:
            continue
        # Only patch if it's still a placeholder
        if ch.get("goal") not in ("待规划", ""):
            return

        # Title: prefer current_chapter_outline's title (from ChapterPlanner)
        cur_outline = state.get("current_chapter_outline", {})
        title = cur_outline.get("title", "")
        # Always sanitize outline-provided titles
        title = _sanitize_title(title, ch_num) if title else ""
        if not title or title == f"第{ch_num}章":
            # Extract a short title from the chapter text
            title = _extract_title_from_text(chapter_text, ch_num, cur_outline or ch)
        ch["title"] = title

        # chapter_summary: short preview for display purposes only
        preview = chapter_text.replace("\n", " ").strip()[:100]
        ch["chapter_summary"] = preview + ("..." if len(chapter_text) > 100 else "")

        # goal: generate a functional goal, NOT raw text
        # Use current_chapter_outline goal if available (from _fill_placeholder)
        cur_goal = cur_outline.get("goal", "")
        if cur_goal and cur_goal != "待规划":
            ch["goal"] = cur_goal
        else:
            ch["goal"] = f"第{ch_num}章剧情推进"

        # key_events: keep existing if valid, otherwise minimal fallback
        existing_events = ch.get("key_events", [])
        if not existing_events or existing_events == ["待规划"]:
            cur_events = cur_outline.get("key_events", [])
            if cur_events and cur_events != ["待规划"]:
                ch["key_events"] = cur_events
            else:
                ch["key_events"] = [f"第{ch_num}章核心事件"]
        return
