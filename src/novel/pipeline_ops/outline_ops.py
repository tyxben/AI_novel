"""大纲查询/补全/扩卷/resize 操作（原 ``NovelPipeline`` 的大纲相关方法）。

全部为显式传参的模块级函数；``NovelPipeline`` 上的同名方法保留为
thin wrapper 委托到这里。state / outline 的变更保持原地修改语义。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from src.novel.services.scale_profile import ScaleProfile, resolve_scale

log = logging.getLogger("novel")


def _volume_chapter_bounds(vol: dict) -> tuple[int, int] | None:
    """从卷 dict 推导章节范围 [start, end]（闭区间）。

    优先 ``chapters`` 章节号列表（pydantic ``VolumeOutline`` 原生字段，
    propose/accept 链路 model_dump round-trip 后仍保留），其次
    ``start_chapter`` / ``end_chapter``（旧 checkpoint 与 volume_breakdown
    直写 dict 的额外字段）。两者皆缺返回 ``None``。
    """
    if not isinstance(vol, dict):
        return None
    nums = [
        int(c)
        for c in (vol.get("chapters") or [])
        if isinstance(c, (int, str)) and str(c).lstrip("-").isdigit()
    ]
    if nums:
        return min(nums), max(nums)
    start = vol.get("start_chapter") or 0
    end = vol.get("end_chapter") or 0
    if isinstance(start, int) and isinstance(end, int) and 0 < start <= end:
        return start, end
    return None


def _chapter_to_volume(chapter_number: int, outline: dict) -> int | None:
    """Determine which volume a chapter belongs to.

    Scans ``outline["volumes"]`` for chapter range membership —— 优先查
    ``chapters`` 章节号列表（``VolumeOutline`` 原生字段；旧实现只读
    ``start_chapter``/``end_chapter``，pydantic round-trip 后这两个键
    会被丢弃导致恒返回 None），其次旧格式的 start/end。
    Returns ``None`` if no volume information is available.
    """
    volumes = outline.get("volumes", [])
    if not volumes:
        return None
    for vol in volumes:
        if not isinstance(vol, dict):
            continue
        vol_num = vol.get("volume_number", 0)
        nums = {
            int(c)
            for c in (vol.get("chapters") or [])
            if isinstance(c, (int, str)) and str(c).lstrip("-").isdigit()
        }
        if chapter_number in nums:
            return vol_num
        ch_start = vol.get("start_chapter") or 0
        ch_end = vol.get("end_chapter") or 0
        if ch_start > 0 and ch_start <= chapter_number <= ch_end:
            return vol_num
    return None


def _infer_next_volume(outline: dict, outline_max: int) -> int | None:
    """根据 ``outline["volumes"]`` 的实际章节范围推下一个待生成大纲的卷号。

    卷章范围的 source of truth 是 volumes 自身的 chapters / start_chapter /
    end_chapter（见 ``_volume_chapter_bounds``），不是任何"每卷 N 章"常量
    —— 初始大纲每卷章数 = total_chapters // volume_count（如 500章/16卷 →
    31章/卷），按 30 硬编码反推会让卷号错位、整卷跳纲。

    - ``outline_max <= 0``（尚无任何章纲）→ 1；
    - ``outline_max`` 落在卷 v 范围内：等于末章 → v+1（v 已完整）；
      小于末章 → v（v 只生成了一半，重新生成补齐，既有章节会去重）；
    - ``outline_max`` 早于所有卷起点 → 最早一卷的卷号（异常数据兜底）；
    - ``outline_max`` 晚于所有卷末章 → 末章最大那卷的卷号 +1；
    - 所有卷都不带章节范围信息（旧格式 checkpoint）→ ``None``，由调用方
      退化为按每卷章数估算（与修前行为一致）。
    """
    if outline_max <= 0:
        return 1
    bounded: list[tuple[int, int, int]] = []  # (volume_number, start, end)
    for vol in outline.get("volumes", []) or []:
        bounds = _volume_chapter_bounds(vol)
        if bounds:
            bounded.append((vol.get("volume_number", 0), bounds[0], bounds[1]))
    if not bounded:
        return None
    bounded.sort(key=lambda x: x[1])
    for vol_num, start, end in bounded:
        if start <= outline_max <= end:
            return vol_num + 1 if outline_max >= end else vol_num
    if outline_max < bounded[0][1]:
        return bounded[0][0]
    return max(bounded, key=lambda x: x[2])[0] + 1


def _get_chapter_outline(outline: dict, chapter_number: int) -> dict | None:
    """Get chapter outline by chapter number."""
    for ch in outline.get("chapters", []):
        if ch.get("chapter_number") == chapter_number:
            return ch
    return None


def _is_placeholder_outline(ch_outline: dict) -> bool:
    """Check if a chapter outline is a placeholder (not yet planned)."""
    goal = ch_outline.get("goal", "")
    key_events = ch_outline.get("key_events", [])
    title = ch_outline.get("title", "")
    # Placeholder patterns: goal is "待规划", key_events is ["待规划"], or title is just "第N章"
    if goal == "待规划":
        return True
    if key_events == ["待规划"]:
        return True
    if not goal and not key_events:
        return True
    # Generic title + no actual_summary + no meaningful goal = placeholder
    import re
    if (re.match(r"^第\d+章\s*$", title.strip())
            and not ch_outline.get("actual_summary")
            and not goal):
        return True
    return False


def _is_stale_outline(
    ch_outline: dict,
    ch_num: int,
    state: dict,
    *,
    scale: ScaleProfile | None = None,
) -> bool:
    """Check if a chapter outline is stale (references outdated context).

    Detects:
    1. Outline explicitly references chapter numbers far behind current progress
    2. Outline's storyline_progress or goal references events from much earlier

    ``scale`` 缺省时从 state["scale_profile"] 恢复，再缺省落短篇档
    （stale_outline_gap=5，与历史硬编码一致）。
    """
    import re

    sp = resolve_scale(state, scale)

    # Combine text fields for analysis
    text_fields = " ".join(filter(None, [
        ch_outline.get("goal", ""),
        ch_outline.get("storyline_progress", ""),
        ch_outline.get("chapter_summary", ""),
        str(ch_outline.get("chapter_brief", {}).get("main_conflict", "")),
    ]))

    if not text_fields:
        return False

    # Detect references to chapter numbers far behind
    refs = re.findall(r"(?:承接|接续|延续|紧接|上接|第)(\d+)章", text_fields)
    if refs:
        max_ref = max(int(r) for r in refs)
        # If the outline references a chapter more than stale_outline_gap
        # chapters behind, it's stale (短篇档=5，与历史硬编码一致)
        if max_ref > 0 and ch_num - max_ref > sp.stale_outline_gap:
            return True

    # Detect if actual_summary exists on prior chapters that contradict outline assumptions
    # (lightweight: just check if outline was never updated after actual writing)

    # If this chapter's outline references the previous chapter but that chapter
    # has actual_summary that diverges significantly, mark as stale
    outline_data = state.get("outline", {})
    prev_ch_outline = None
    for c in outline_data.get("chapters", []):
        if c.get("chapter_number") == ch_num - 1:
            prev_ch_outline = c
            break

    if prev_ch_outline and prev_ch_outline.get("actual_summary"):
        # Previous chapter has been written - check if our outline assumes
        # something about the previous chapter that's contradicted
        prev_goal = prev_ch_outline.get("goal", "")
        prev_actual = prev_ch_outline.get("actual_summary", "")
        # If prev chapter had a goal that's completely different from actual,
        # and our outline references it, it's likely stale
        if prev_goal and prev_actual and ch_outline.get("goal", ""):
            # Simple heuristic: if outline goal starts with "承接" and prev
            # chapter's actual outcome differs from its planned goal
            if any(kw in text_fields for kw in ["承接", "延续", "紧接"]):
                # Check if the referenced content matches actual or planned
                if prev_goal not in text_fields and prev_actual not in text_fields:
                    return True

    return False


def _fill_placeholder_outline(
    state: dict,
    ch_outline: dict,
    ch_num: int,
    workspace: str | None = None,
    *,
    scale: ScaleProfile | None = None,
) -> dict:
    """Use LLM to fill in a placeholder chapter outline with proper details.

    Generates title, goal, key_events, mood based on the overall story arc,
    previous chapters, and main storyline.

    ``scale`` 缺省时从 state["scale_profile"] 恢复，再缺省落短篇档
    （各窗口阈值与历史硬编码一致）。
    """
    from src.llm.llm_client import create_llm_client
    from src.novel.llm_utils import get_stage_llm_config

    sp = resolve_scale(state, scale)

    try:
        llm_config = get_stage_llm_config(state, "outline_generation")
        llm = create_llm_client(llm_config)
    except Exception as exc:
        log.warning("LLM 不可用，无法补全大纲: %s", exc)
        return ch_outline

    outline_data = state.get("outline", {})
    main_storyline = outline_data.get("main_storyline", {}) or state.get("main_storyline", {})
    total_chapters = len(outline_data.get("chapters", []))

    # Gather previous chapter context — prefer actual text over outline goals
    prev_summaries = []
    novel_id = state.get("novel_id")
    fm = None
    if novel_id:
        try:
            from src.novel.storage.file_manager import FileManager
            ws = state.get("workspace") or workspace
            if ws:
                fm = FileManager(ws)
        except Exception:
            fm = None

    for ch in outline_data.get("chapters", []):
        ch_n = ch.get("chapter_number", 0)
        if ch_n >= ch_num or (ch.get("goal", "") == "待规划" and ch_n < ch_num):
            continue

        # Try to load actual chapter text for recent chapters
        if fm and novel_id and ch_n >= ch_num - sp.recent_window:
            try:
                txt = fm.load_chapter_text(novel_id, ch_n)
                if txt and len(txt) > 100:
                    # Extract ending for continuity
                    ending = txt[-sp.tail_excerpt_chars:].strip()
                    prev_summaries.append(
                        f"第{ch_n}章「{ch.get('title', '')}」\n"
                        f"  大纲目标: {ch.get('goal', '')[:60]}\n"
                        f"  实际结尾: ...{ending}"
                    )
                    continue
            except Exception:
                pass

        # Fallback: use outline goal or actual_summary
        actual = ch.get("actual_summary", "")
        goal = ch.get("goal", "")
        summary_text = actual if actual else goal
        if summary_text:
            label = "实际发生" if actual else "计划目标"
            prev_summaries.append(
                f"第{ch_n}章「{ch.get('title', '')}」({label}): {summary_text}"
            )

    recent_context = "\n\n".join(prev_summaries[-sp.recent_window:]) if prev_summaries else "暂无前文"

    # Volume info
    volume_info = ""
    for vol in outline_data.get("volumes", []):
        vol_chapters = vol.get("chapters", [])
        if ch_num in vol_chapters:
            volume_info = (
                f"当前卷: {vol.get('title', '')} "
                f"(核心冲突: {vol.get('core_conflict', '')})"
            )
            break

    # GlobalDirector: whole-book directorial guidance
    director_section = ""
    try:
        from src.novel.services.global_director import GlobalDirector
        novel_for_dir = (fm.load_novel(novel_id) if fm and novel_id else {}) or {}
        director = GlobalDirector(novel_for_dir, outline_data)
        recent_for_dir = []
        for _ch in outline_data.get("chapters", []):
            _cn = _ch.get("chapter_number", 0)
            if 0 < _cn < ch_num:
                recent_for_dir.append({
                    "chapter_number": _cn,
                    "title": _ch.get("title", ""),
                    "actual_summary": _ch.get("actual_summary", ""),
                })
        d_brief = director.analyze(ch_num, recent_for_dir[-sp.recent_window:])
        d_prompt = director.format_for_prompt(d_brief)
        if d_prompt:
            director_section = "\n" + d_prompt + "\n"
    except Exception as exc:
        log.debug("规划阶段 GlobalDirector 失败 (非关键): %s", exc)

    # Dead characters: from previous chapters' actual_summaries
    dead_chars_section = ""
    try:
        from src.novel.services.continuity_service import ContinuityService
        _svc = ContinuityService()
        _tmp_brief = {"forbidden_breaks": []}
        # Extract protagonist names from novel data to avoid false-positives
        _novel_for_chars = (fm.load_novel(novel_id) if fm and novel_id else {}) or {}
        _all_chars = _novel_for_chars.get("characters", [])
        _proto_names = ContinuityService._extract_protagonist_names(_all_chars)
        _svc._extract_dead_characters(
            _tmp_brief,
            outline_data.get("chapters", []),
            ch_num,
            protagonist_names=_proto_names,
        )
        if _tmp_brief["forbidden_breaks"]:
            dead_chars_section = (
                "\n## 已死亡/已离场角色（禁止当作活人使用）\n"
                + "\n".join(f"- {x}" for x in _tmp_brief["forbidden_breaks"])
                + "\n"
            )
    except Exception as exc:
        log.debug("规划阶段死亡检测失败 (非关键): %s", exc)

    # Anti-repetition: events already planned in this batch
    batch_ctx = state.get("_batch_planned_context", [])
    batch_section = ""
    if batch_ctx:
        batch_section = "\n已规划章节（不要重复这些事件）:\n" + "\n".join(batch_ctx)

    # Detect scene repetition by analyzing recent chapter titles
    scene_repetition_warning = ""
    recent_titles = []
    for ch in outline_data.get("chapters", []):
        cn = ch.get("chapter_number", 0)
        if 0 < cn < ch_num and cn >= ch_num - sp.scene_repeat_window:
            t = ch.get("title", "")
            if t:
                recent_titles.append(t)
    # Check single-char overlap (e.g., '矿' appearing in 3+ recent titles)
    if len(recent_titles) >= sp.scene_repeat_min_char_freq:
        char_counts: dict = {}
        for t in recent_titles[-sp.scene_repeat_window:]:
            for ch in set(t):
                if '一' <= ch <= '龥':
                    char_counts[ch] = char_counts.get(ch, 0) + 1
        common = [c for c, n in char_counts.items() if n >= sp.scene_repeat_min_char_freq]
        if common:
            scene_repetition_warning = (
                f"\n## ⚠️ 场景重复警告 ⚠️\n"
                f"最近 {sp.scene_repeat_window} 章标题中「{','.join(common)}」相关字符"
                f"出现 {sp.scene_repeat_min_char_freq} 次以上。\n"
                f"本章必须强制切换到完全不同的场景/视角/冲突类型，不允许再写：\n"
                f"- 包含「{','.join(common)}」相关元素的场景\n"
                f"- 与前几章相同的事件类型（守矿/立威/查内鬼/迎敌等）\n"
                f"必须开拓新地点、新角色互动或新势力冲突。\n"
            )

    prompt = f"""请为第{ch_num}章（共{total_chapters}章）补全详细大纲。

{f"主线信息: 主角目标={main_storyline.get('protagonist_goal', '')}, 核心冲突={main_storyline.get('core_conflict', '')}" if main_storyline else ""}
{volume_info}
{director_section}
{dead_chars_section}
{scene_repetition_warning}
前文概要（注意区分"大纲目标"和"实际结尾"——以实际结尾为准）:
{recent_context}
{batch_section}

【重要约束 — 必须严格遵守】
1. 仔细阅读上方"实际结尾"，本章必须从那里接续，推进到新的情节
2. 前面章节已完成的事件（如制度落地、内鬼抓获、矿道封锁等）严禁重复
3. 本章必须让故事产生实质性进展，不能在同一场景重复同样的事
4. 标题必须具体且与最近 {sp.scene_repeat_window} 章不同，不能用"第N章"格式
5. 已死亡角色（见上方列表）严禁作为活人活动；其势力名称作为帮派指代时也应改用"余部/残部/旧部"形式
6. 严格遵守"全局导演视角"中的阶段指引
7. ⚠️ 如果上方有"场景重复警告"，必须强制切换场景，不接受任何借口
8. 当卷已进入新阶段（如从卷一进入卷二），必须开启全新主题，不继续写卷一的残留情节

请严格按 JSON 格式返回:
{{
  "title": "具体的章节标题（不要用'第N章'这种格式）",
  "goal": "本章要推进的核心目标（一句话）",
  "key_events": ["关键事件1", "关键事件2", "关键事件3"],
  "mood": "蓄力/小爽/大爽/过渡/虐心/反转/日常（选一个）",
  "chapter_summary": "本章概要（2-3句话）"
}}"""

    try:
        response = llm.chat(
            messages=[
                {"role": "system", "content": "你是一位专业的网文大纲规划师。根据前文和主线信息，为指定章节补全详细大纲。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.7,
            json_mode=True,
            max_tokens=1024,
        )

        from src.novel.utils.json_extract import extract_json_obj
        result = extract_json_obj(response.content)
        if result:
            title = result.get("title") or ch_outline.get("title") or f"第{ch_num}章"
            goal = result.get("goal") or ch_outline.get("goal") or "承接前文，推进主线"
            key_events = result.get("key_events") or ch_outline.get("key_events") or ["承接前文"]
            mood = result.get("mood") or ch_outline.get("mood") or "蓄力"
            # Validate: ChapterOutline requires min_length=1 for title/goal, and key_events non-empty
            if not title or title == f"第{ch_num}章":
                title = goal[:20] if goal else f"第{ch_num}章·续"
            if isinstance(key_events, list) and len(key_events) == 0:
                key_events = [goal or "推进主线"]
            # Validate mood is a valid literal
            valid_moods = {"蓄力", "小爽", "大爽", "过渡", "虐心", "反转", "日常"}
            if mood not in valid_moods:
                mood = "蓄力"
            ch_outline["title"] = title
            ch_outline["goal"] = goal
            ch_outline["key_events"] = key_events
            ch_outline["mood"] = mood
            ch_outline["chapter_summary"] = result.get("chapter_summary", "")
            log.info("第%d章大纲补全成功: 「%s」", ch_num, ch_outline["title"])
        else:
            log.warning("第%d章大纲补全失败: LLM 返回无法解析", ch_num)
            # Set safe defaults so pipeline can still proceed
            if not ch_outline.get("goal") or ch_outline["goal"] == "待规划":
                ch_outline["goal"] = "承接前文，推进主线"
            if not ch_outline.get("key_events") or ch_outline["key_events"] == ["待规划"]:
                ch_outline["key_events"] = ["承接前文"]
    except Exception as exc:
        log.warning("第%d章大纲补全异常: %s", ch_num, exc)

    return ch_outline


def resize_novel(
    project_path: str,
    new_total: int,
    *,
    file_manager,
    load_checkpoint,
    save_checkpoint,
    extend_outline,
    progress_callback: Callable[[float, str], None] | None = None,
) -> dict:
    """Resize a novel's outline to *new_total* chapters.

    - **Expand** (new_total > current): uses ``_extend_outline()`` to
      generate additional volume outlines via LLM.
    - **Shrink** (new_total < current): truncates the outline, keeping
      only the first *new_total* chapter entries.  Already-written
      chapter files are **not** deleted (they remain on disk for safety).

    ``load_checkpoint`` / ``save_checkpoint`` / ``extend_outline`` 为
    ``NovelPipeline`` 同名方法的 bound callable（签名一致）。

    Returns a summary dict with old/new counts.
    """
    from pathlib import Path

    novel_id = Path(project_path).name
    fm = file_manager
    state = load_checkpoint(novel_id)
    if state is None:
        raise FileNotFoundError(f"找不到项目检查点: {project_path}")

    outline = state.get("outline")
    if not outline:
        raise ValueError("项目大纲不存在")

    chapters = outline.get("chapters", [])
    old_total = len(chapters)

    if new_total < 1:
        raise ValueError("目标章节数必须 >= 1")

    if new_total == old_total:
        return {"novel_id": novel_id, "old_total": old_total, "new_total": old_total, "action": "none"}

    if new_total > old_total:
        # Expand
        extend_outline(novel_id, state, new_total, progress_callback)
        action = "expanded"
    else:
        # Shrink — truncate outline entries beyond new_total
        outline["chapters"] = chapters[:new_total]
        state["outline"] = outline
        action = "shrunk"

    final_chapters = state["outline"].get("chapters", [])
    final_total = len(final_chapters)

    def _compute_target_words(existing_target_words: Any) -> int:
        if (
            isinstance(existing_target_words, (int, float))
            and existing_target_words > 0
            and old_total > 0
        ):
            return max(1, int(round(existing_target_words * final_total / old_total)))
        summed = sum(
            int(ch.get("target_words") or ch.get("estimated_words") or 2500)
            for ch in final_chapters
            if isinstance(ch, dict)
        )
        return summed if summed > 0 else max(1, final_total * 2500)

    def _apply_resize(data: dict) -> dict:
        new_target_words = _compute_target_words(data.get("target_words"))
        data["outline"] = state["outline"]
        data["total_chapters"] = final_total
        data["target_chapters"] = final_total
        data["target_words"] = new_target_words
        return data

    # Update novel.json atomically under lock via real FileManager methods
    if hasattr(fm, "update_novel_atomic"):
        updated_novel = fm.update_novel_atomic(novel_id, _apply_resize)
    else:
        loaded = fm.load_novel(novel_id) or {}
        updated_novel = _apply_resize(loaded)
        fm.save_novel(novel_id, updated_novel)

    state["total_chapters"] = final_total
    state["target_chapters"] = final_total
    state["target_words"] = updated_novel["target_words"]

    # Save checkpoint
    save_checkpoint(novel_id, state)

    log.info("小说 %s 章节数调整: %d → %d (%s)", novel_id, old_total, final_total, action)

    return {
        "novel_id": novel_id,
        "old_total": old_total,
        "new_total": final_total,
        "target_words": updated_novel["target_words"],
        "action": action,
    }


def _extend_outline(
    novel_id: str,
    state: dict,
    target_chapter: int,
    *,
    file_manager,
    save_checkpoint,
    progress_callback: Callable[[float, str], None] | None = None,
) -> None:
    """Extend the outline to cover up to *target_chapter*.

    For long novels whose initial outline only covers the first volume,
    this method dynamically generates chapter outlines for subsequent
    volumes using ``NovelDirector.generate_volume_outline``.

    The *state* dict is mutated in-place (outline.chapters extended) and
    the checkpoint + novel.json are saved after each volume expansion.
    ``save_checkpoint`` 为 ``NovelPipeline._save_checkpoint`` 的 bound
    callable（签名 ``(novel_id, state)``）。
    """
    from src.novel.agents.novel_director import NovelDirector, _CHAPTERS_PER_VOLUME
    from src.llm.llm_client import create_llm_client
    from src.novel.llm_utils import get_stage_llm_config

    llm_config = get_stage_llm_config(state, "outline_generation")
    llm = create_llm_client(llm_config)
    director = NovelDirector(llm)
    fm = file_manager

    outline = state.get("outline", {})
    chapters = outline.get("chapters", [])
    outline_max = max(
        (ch.get("chapter_number", 0) for ch in chapters), default=0
    )
    sp = resolve_scale(state)

    while outline_max < target_chapter:
        # Determine which volume to generate next —— 从 outline.volumes 的
        # 实际章节范围推导（source of truth），不按 _CHAPTERS_PER_VOLUME=30
        # 硬编码反推：初始大纲每卷章数 = total_chapters // volume_count
        # （ProjectArchitect 侧 500章/16卷 → 31章/卷），31≠30 时旧算法会把
        # next_volume 算成 3 而跳过整卷（实测 32-62 章永远缺纲被静默跳过）。
        next_volume = _infer_next_volume(outline, outline_max)
        if next_volume is None:
            # 兼容旧格式 checkpoint：volumes 不含任何章节范围信息
            # （chapters 空且无 start/end_chapter），退化为历史估算
            # （30 章/卷，与修前行为逐章一致）。
            next_volume = ((outline_max - 1) // _CHAPTERS_PER_VOLUME) + 2

        if progress_callback:
            progress_callback(
                0.0,
                f"正在生成第{next_volume}卷大纲 (第{outline_max + 1}章起)...",
            )

        # Build a summary of previously written content
        previous_summary = _build_previous_summary(
            novel_id, fm, outline_max, max_chapters=sp.previous_summary_window
        )

        # Load full novel data so the director can see world/character info
        novel_data = fm.load_novel(novel_id) or {}
        # Ensure the latest outline is in novel_data (state may be more recent)
        novel_data["outline"] = outline

        # Generate new volume outline
        new_chapters = director.generate_volume_outline(
            novel_data=novel_data,
            volume_number=next_volume,
            previous_summary=previous_summary,
        )

        # --- Auto-generate milestones for the new volume ---
        try:
            # Find the volume dict for next_volume
            _vol_for_ms = None
            for _v in outline.get("volumes", []):
                if _v.get("volume_number") == next_volume:
                    _vol_for_ms = _v
                    break
            if _vol_for_ms is None:
                # Build minimal volume dict from new_chapters
                _nc_nums = [c.get("chapter_number", 0) for c in new_chapters]
                _vol_for_ms = {
                    "volume_number": next_volume,
                    "title": f"第{next_volume}卷",
                    "start_chapter": min(_nc_nums) if _nc_nums else outline_max + 1,
                    "end_chapter": max(_nc_nums) if _nc_nums else outline_max + _CHAPTERS_PER_VOLUME,
                }
            if not _vol_for_ms.get("narrative_milestones"):
                _ms = director.generate_volume_milestones(
                    volume=_vol_for_ms,
                    chapter_outlines=new_chapters,
                    genre=novel_data.get("genre", ""),
                )
                if _ms:
                    _vol_for_ms["narrative_milestones"] = _ms
                    # Update in outline volumes list (or append if not found)
                    _ms_found = False
                    for _vi, _vv in enumerate(outline.get("volumes", [])):
                        if _vv.get("volume_number") == next_volume:
                            outline["volumes"][_vi] = _vol_for_ms
                            _ms_found = True
                            break
                    if not _ms_found:
                        outline.setdefault("volumes", []).append(_vol_for_ms)
                    log.info("卷%d 自动生成 %d 个里程碑", next_volume, len(_ms))
        except Exception as exc:
            log.warning("卷%d 里程碑自动生成失败 (非关键): %s", next_volume, exc)

        # Append to outline chapters
        existing_nums = {ch.get("chapter_number", 0) for ch in chapters}
        for ch_data in new_chapters:
            ch_num = ch_data.get("chapter_number", 0)
            if ch_num not in existing_nums:
                chapters.append(ch_data)
                existing_nums.add(ch_num)

        # Re-sort
        chapters.sort(key=lambda c: c.get("chapter_number", 0))
        outline["chapters"] = chapters

        # --- 卷边界回写：把本卷实际生成的章节范围写回 outline.volumes ---
        # 让 volumes 成为卷章映射的 source of truth（供 _infer_next_volume /
        # _chapter_to_volume / 里程碑 start_chapter/end_chapter 读取），
        # 同时兼容只给了卷框架（chapters 为空）的初始大纲——扩完一卷即自愈。
        new_nums = sorted(
            n for n in (c.get("chapter_number", 0) for c in new_chapters) if n > 0
        )
        if new_nums:
            _vols = outline.setdefault("volumes", [])
            _target_vol = next(
                (v for v in _vols if v.get("volume_number") == next_volume), None
            )
            if _target_vol is None:
                _target_vol = {
                    "volume_number": next_volume,
                    "title": f"第{next_volume}卷",
                }
                _vols.append(_target_vol)
            _merged = sorted(
                {
                    int(c)
                    for c in (_target_vol.get("chapters") or [])
                    if isinstance(c, (int, str)) and str(c).lstrip("-").isdigit()
                }
                | set(new_nums)
            )
            _target_vol["chapters"] = _merged
            _target_vol["start_chapter"] = _merged[0]
            _target_vol["end_chapter"] = _merged[-1]

        state["outline"] = outline

        outline_max = max(
            (ch.get("chapter_number", 0) for ch in chapters), default=0
        )

        # Persist
        save_checkpoint(novel_id, state)
        novel_data["outline"] = outline
        fm.save_novel(novel_id, novel_data)

        log.info("大纲已扩展至第 %d 章 (卷%d)", outline_max, next_volume)


def _build_previous_summary(
    novel_id: str,
    fm,
    up_to_chapter: int,
    *,
    max_chapters: int | None = None,
) -> str:
    """Build a concise summary of previously written chapters.

    Reads chapter texts (up to *up_to_chapter*) and condenses each into
    a short excerpt to stay within reasonable token limits.

    ``max_chapters`` 缺省落短篇档常量（30，与历史硬编码一致）。
    """
    cap = max_chapters or ScaleProfile.short().previous_summary_window
    summaries: list[str] = []
    written_chapters = fm.list_chapters(novel_id)
    for ch_num in sorted(written_chapters):
        if ch_num > up_to_chapter:
            break
        text = fm.load_chapter_text(novel_id, ch_num)
        if text:
            # Take the first ~200 chars as a summary
            preview = text.replace("\n", " ").strip()[:200]
            summaries.append(f"第{ch_num}章: {preview}")
        if len(summaries) >= cap:
            # Cap to avoid token explosion
            summaries.append("...（更早章节省略）")
            break

    if not summaries:
        return "（尚未生成任何章节）"
    return "\n".join(summaries)
