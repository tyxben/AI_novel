"""章节精修、反馈重写、AI 校对与人工编辑保存操作。

从 ``src/novel/pipeline.py`` 抽出，通过接收 ``pipeline`` 实例保持所有
``NovelPipeline.*`` 方法调用与 ``src.novel.pipeline.*`` patch 路径兼容。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("novel")


def polish_chapters(
    pipeline: Any,
    project_path: str,
    start_chapter: int = 1,
    end_chapter: int | None = None,
    progress_callback: Callable[[float, str], None] | None = None,
) -> dict:
    """精修章节：AI 自审自改，提升章节质量。

    与 apply_feedback 的区别：
    - apply_feedback 需要人工输入反馈文本
    - polish_chapters 是 AI 自己当编辑，自动发现问题并修改

    流程：审稿(Reviewer.review) → 精修(Writer.polish_chapter)

    Args:
        pipeline: NovelPipeline 实例
        project_path: 项目路径
        start_chapter: 起始章节号
        end_chapter: 结束章节号（None=所有章节）
        progress_callback: 进度回调

    Returns:
        dict with polished_chapters, skipped_chapters, errors
    """
    from src.llm.llm_client import create_llm_client
    from src.novel import pipeline as _pipeline_mod
    from src.novel.agents.reviewer import Reviewer
    from src.novel.agents.writer import Writer
    from src.novel.models.character import CharacterProfile
    from src.novel.models.novel import ChapterOutline
    from src.novel.models.world import WorldSetting
    from src.novel.tools.style_analysis_tool import StyleAnalysisTool

    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()
    style_tool = StyleAnalysisTool()

    # Load checkpoint
    state = pipeline._load_checkpoint(novel_id)
    if state is None:
        raise FileNotFoundError(f"找不到项目检查点: {project_path}")

    outline = state.get("outline")
    if not outline:
        raise ValueError("项目大纲不存在")

    outline_chapters = outline.get("chapters", [])
    total_chapters = len(outline_chapters)
    if end_chapter is None:
        end_chapter = total_chapters

    # Initialize LLM + Writer + Reviewer
    llm_config = _pipeline_mod.get_stage_llm_config(state, "scene_writing")
    llm = create_llm_client(llm_config)
    writer = Writer(llm)
    # 参考 chapter 生成图里的 Reviewer 构造（src/novel/agents/reviewer.py 的
    # build_and_review_node），把 ledger + watchlist 接进来；
    # 没有这两项 Reviewer 会静默退化（ledger consistency / style_overuse 失效）。
    # TODO(polish): 接 StyleProfile 进一步丰富 watchlist 与节拍命中
    #
    # LedgerStore 不可 JSON 序列化，_save_checkpoint 必然丢弃它，
    # 因此 state.get("ledger_store") 在 checkpoint 恢复后恒为 None。
    # 这里与 generate 主流程一致，经 _build_ledger_store 按需重建。
    ledger = None
    polish_memory = None
    try:
        from src.novel.storage.novel_memory import NovelMemory

        polish_memory = NovelMemory(novel_id, pipeline.workspace)
        ledger = pipeline._build_ledger_store(
            novel_id,
            novel_data=fm.load_novel(novel_id) or {},
            memory=polish_memory,
        )
    except Exception as exc:
        log.warning(
            "polish: LedgerStore 重建失败，Reviewer consistency 维度降级: %s",
            exc,
        )
        ledger = None
    quality_cfg = (state.get("config") or {}).get("quality", {}) or {}
    watchlist = quality_cfg.get("ai_flavor_watchlist") or None
    reviewer = Reviewer(llm, ledger=ledger, watchlist=watchlist)

    # 设置主线上下文
    main_storyline = state.get("main_storyline", {})
    if not main_storyline and isinstance(outline, dict):
        main_storyline = outline.get("main_storyline", {})

    # 恢复角色和世界观
    characters: list[CharacterProfile] = []
    for c_data in state.get("characters", []):
        try:
            characters.append(
                CharacterProfile(**c_data) if isinstance(c_data, dict) else c_data
            )
        except Exception:
            pass

    world_data = state.get("world_setting")
    if world_data:
        try:
            world_setting = (
                WorldSetting(**world_data)
                if isinstance(world_data, dict)
                else world_data
            )
        except Exception:
            world_setting = WorldSetting(era="未知", location="未知")
    else:
        world_setting = WorldSetting(era="未知", location="未知")

    style_name = state.get("style_name", "webnovel.shuangwen")

    # 加载所有章节文本
    chapter_texts: dict[int, str] = {}
    for ch_num in range(1, total_chapters + 1):
        text = fm.load_chapter_text(novel_id, ch_num)
        if text:
            chapter_texts[ch_num] = text

    # 精修结果
    result: dict = {
        "novel_id": novel_id,
        "polished_chapters": [],
        "skipped_chapters": [],
        "errors": [],
    }

    total_in_batch = end_chapter - start_chapter + 1

    for ch_num in range(start_chapter, end_chapter + 1):
        if progress_callback:
            done = ch_num - start_chapter
            pct = done / total_in_batch
            progress_callback(pct, f"正在精修第{ch_num}/{total_chapters}章...")

        chapter_text = chapter_texts.get(ch_num)
        if not chapter_text:
            log.warning("第%d章无文本，跳过精修", ch_num)
            result["skipped_chapters"].append(ch_num)
            continue

        # 获取章节大纲
        ch_outline_data = next(
            (ch for ch in outline_chapters if ch.get("chapter_number") == ch_num),
            None,
        )
        if not ch_outline_data:
            log.warning("第%d章无大纲，跳过精修", ch_num)
            result["skipped_chapters"].append(ch_num)
            continue

        try:
            ch_outline = ChapterOutline(**ch_outline_data)
        except Exception:
            log.warning("第%d章大纲解析失败，跳过", ch_num)
            result["skipped_chapters"].append(ch_num)
            continue

        # 设置主线上下文
        if main_storyline:
            storyline_progress = ch_outline_data.get(
                "storyline_progress", ""
            ) or ch_outline_data.get("goal", "")
            writer.set_storyline_context(
                main_storyline=main_storyline,
                current_chapter=ch_num,
                total_chapters=total_chapters,
                storyline_progress=storyline_progress,
            )

        # 前章上下文：信息边界分流（C3 真修 + code review H1，2026-04-26）。
        # - Writer (生成侧, context 入 polish_chapter)：拿摘要（构建
        #   rationale 见 _prev_tail_summary）。
        # - Reviewer (评估侧, previous_tail 入 review)：拿原文末 500 字，
        #   评估"上章末有 typo / 衔接错位 / 跨章伏笔"这类需要原始字面量
        #   的判断。摘要会丢失关键字面信息，不能喂给评估侧。
        prev_text = chapter_texts.get(ch_num - 1, "") if ch_num > 1 else ""
        raw_tail = prev_text[-500:] if prev_text else ""
        context = pipeline._prev_tail_summary(llm, prev_text)

        log.info("=== 精修第 %d/%d 章 ===", ch_num, total_chapters)

        try:
            # Step 0: 改前指标（零成本，纯规则）
            before_style = style_tool.analyze(chapter_text)

            # Step 1: 审稿（Reviewer）— 评估侧拿原文，见上方注释
            log.info("第%d章：审稿中...", ch_num)
            critique = reviewer.review(
                chapter_text=chapter_text,
                chapter_number=ch_outline.chapter_number,
                chapter_title=ch_outline.title,
                chapter_goal=ch_outline.goal,
                previous_tail=raw_tail,
            )

            log.info(
                "第%d章审稿意见:\n%s",
                ch_num,
                critique.overall_assessment[:200],
            )

            # Step 2: 精修
            # polish_chapters 是用户显式调用的"主动挑刺精修"入口，语义是
            # "只要 Reviewer 挑出任何 issue 就改"。不走 needs_refine（那是
            # refine_loop 更保守的阈值：high>0 or medium>=2）。
            if not critique.issues:
                log.info("第%d章审稿通过（无 issue），跳过精修", ch_num)
                result["skipped_chapters"].append(ch_num)
                continue

            log.info("第%d章：精修中...", ch_num)
            critique_prompt = critique.to_writer_prompt()
            polished_text = writer.polish_chapter(
                chapter_text=chapter_text,
                critique=critique_prompt,
                chapter_outline=ch_outline,
                characters=characters,
                world_setting=world_setting,
                context=context,
                style_name=style_name,
            )

            # Step 3: 改后指标（零成本，纯规则）
            after_style = style_tool.analyze(polished_text)

            # 审稿意见分类（直接取自 CritiqueResult.issues）
            issues = [
                {
                    "type": i.type,
                    "severity": i.severity,
                    "quote": i.quote,
                    "reason": i.reason,
                }
                for i in critique.issues
            ]

            # 备份原文，保存精修版
            fm.save_chapter_revision(novel_id, ch_num, chapter_text)
            fm.save_chapter_text(novel_id, ch_num, polished_text)

            # 更新内存中的章节文本（后续章节的上下文会用到）
            chapter_texts[ch_num] = polished_text

            # D4: 精修后内容已变，重新生成 actual_summary 同步到 outline
            # H2: 传 previous_text=原 chapter_text；polish 实际未改字节时跳过 LLM
            _ch_title = ""
            for _co in outline_chapters:
                if isinstance(_co, dict) and _co.get("chapter_number") == ch_num:
                    _ch_title = _co.get("title", "") or f"第{ch_num}章"
                    break
            pipeline._persist_chapter_actual_summary(
                fm,
                novel_id,
                ch_num,
                polished_text,
                _ch_title or f"第{ch_num}章",
                state=state,
                previous_text=chapter_text,
            )

            result["polished_chapters"].append({
                "chapter_number": ch_num,
                "original_chars": len(chapter_text),
                "polished_chars": len(polished_text),
                "critique_summary": critique.overall_assessment[:200],
                "critique_full": critique_prompt,
                "issues": issues,
                "before_style": before_style.model_dump(),
                "after_style": after_style.model_dump(),
            })

            log.info(
                "第%d章精修完成: %d → %d 字",
                ch_num,
                len(chapter_text),
                len(polished_text),
            )

        except Exception as exc:
            log.error("第%d章精修失败: %s", ch_num, exc)
            result["errors"].append({
                "chapter": ch_num,
                "error": str(exc),
            })

    # 更新小说状态
    novel_data = fm.load_novel(novel_id) or {}
    novel_data["status"] = "polished"
    fm.save_novel(novel_id, novel_data)

    # Close the NovelMemory opened for LedgerStore rebuild (if any)
    if polish_memory is not None:
        try:
            polish_memory.close()
        except Exception:
            pass

    if progress_callback:
        progress_callback(1.0, "精修完成!")

    return result


def apply_feedback(
    pipeline: Any,
    project_path: str,
    feedback_text: str,
    chapter_number: int | None = None,
    max_propagation: int = 10,
    dry_run: bool = False,
    progress_callback: Callable[[float, str], None] | None = None,
    rewrite_instructions: dict | None = None,
) -> dict:
    """应用读者反馈，重写受影响章节。

    Args:
        pipeline: NovelPipeline 实例
        project_path: 项目路径
        feedback_text: 反馈文本
        chapter_number: 针对的章节号（None=全局）
        max_propagation: 最大传播章节数
        dry_run: 仅分析不重写

    Returns:
        dict with analysis, rewritten_chapters, etc.
    """
    from src.llm.llm_client import create_llm_client
    from src.novel import pipeline as _pipeline_mod
    from src.novel.agents.feedback_analyzer import FeedbackAnalyzer
    from src.novel.agents.writer import Writer
    from src.novel.models.character import CharacterProfile
    from src.novel.models.novel import ChapterOutline
    from src.novel.models.world import WorldSetting

    # Load state
    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()
    state = pipeline._load_checkpoint(novel_id)
    if state is None:
        raise FileNotFoundError(f"找不到项目检查点: {project_path}")

    # ★ Refresh settings from novel.json (edit_service writes there)
    pipeline._refresh_state_from_novel(state, fm.load_novel(novel_id))

    # Initialize LLM (quality_review for analysis, scene_writing for rewrite)
    llm_config = _pipeline_mod.get_stage_llm_config(state, "quality_review")
    llm = create_llm_client(llm_config)

    # Analyze feedback (or use pre-computed instructions)
    outline_chapters = state.get("outline", {}).get("chapters", [])
    characters = state.get("characters", [])

    if rewrite_instructions:
        # Skip LLM analysis — use user-approved instructions directly
        log.info("使用预设重写指令，跳过 LLM 分析")
        # Parse chapter numbers from instruction keys
        target_chs = sorted(
            int(k) for k in rewrite_instructions.keys() if str(k).isdigit()
        )
        analysis = {
            "feedback_type": "user_approved",
            "severity": "medium",
            "target_chapters": target_chs,
            "propagation_chapters": [],
            "rewrite_instructions": rewrite_instructions,
            "summary": feedback_text,
        }
    else:
        if progress_callback:
            progress_callback(0.1, "正在分析反馈...")
        analyzer = FeedbackAnalyzer(llm)
        analysis = analyzer.analyze(
            feedback_text=feedback_text,
            chapter_number=chapter_number,
            outline_chapters=outline_chapters,
            characters=characters,
            max_propagation=max_propagation,
        )

    log.info(
        "反馈分析完成: 类型=%s, 严重度=%s, 直接修改%d章, 传播%d章",
        analysis.get("feedback_type"),
        analysis.get("severity"),
        len(analysis.get("target_chapters", [])),
        len(analysis.get("propagation_chapters", [])),
    )

    result: dict = {
        "analysis": analysis,
        "rewritten_chapters": [],
        "dry_run": dry_run,
    }

    if dry_run:
        if progress_callback:
            progress_callback(1.0, "分析完成!")
        return result

    # Prepare writer (with scene_writing model)
    writer_llm_config = _pipeline_mod.get_stage_llm_config(state, "scene_writing")
    writer_llm = create_llm_client(writer_llm_config)
    writer = Writer(writer_llm)

    # Restore models
    char_profiles: list[CharacterProfile] = []
    for c in characters:
        try:
            char_profiles.append(
                CharacterProfile(**c) if isinstance(c, dict) else c
            )
        except Exception:
            pass

    world_data = state.get("world_setting")
    if world_data:
        try:
            world_setting = (
                WorldSetting(**world_data)
                if isinstance(world_data, dict)
                else world_data
            )
        except Exception:
            world_setting = WorldSetting(era="未知", location="未知")
    else:
        world_setting = WorldSetting(era="未知", location="未知")

    style_name = state.get("style_name", "webnovel.shuangwen")

    # Build chapter map for context
    chapters_done = state.get("chapters") or []
    chapter_texts: dict[int, str] = {}
    for ch_data in chapters_done:
        ch_num = ch_data.get("chapter_number")
        ch_text = ch_data.get("full_text", "")
        if ch_num and ch_text:
            chapter_texts[ch_num] = ch_text
    # Also load from files
    for ch_num in range(1, len(outline_chapters) + 1):
        if ch_num not in chapter_texts:
            text = fm.load_chapter_text(novel_id, ch_num)
            if text:
                chapter_texts[ch_num] = text

    # --- Diagnosis chain: locate evidence + plan precise fix ---
    diagnosis = analysis.get("diagnosis")
    if diagnosis and analysis.get("target_chapters"):
        if progress_callback:
            progress_callback(0.2, "正在正文中定位问题...")
        # Collect texts for target + propagation chapters
        affected_chs = set(
            analysis.get("target_chapters", [])
            + analysis.get("propagation_chapters", [])
        )
        texts_subset = {
            ch: chapter_texts[ch] for ch in affected_chs if ch in chapter_texts
        }
        evidence = analyzer.locate_evidence(
            diagnosis=diagnosis,
            chapter_texts=texts_subset,
            chapter_number=chapter_number,
        )

        if evidence:
            if progress_callback:
                progress_callback(0.25, "基于证据生成精准修改方案...")
            enhanced = analyzer.plan_fix(
                diagnosis=diagnosis,
                evidence=evidence,
                outline_chapters=outline_chapters,
            )
            # Merge enhanced instructions into analysis
            if enhanced.get("rewrite_instructions"):
                analysis["rewrite_instructions"] = enhanced["rewrite_instructions"]
            if enhanced.get("target_chapters"):
                analysis["target_chapters"] = enhanced["target_chapters"]
            if enhanced.get("propagation_chapters"):
                analysis["propagation_chapters"] = enhanced["propagation_chapters"]
            analysis["evidence"] = evidence
            log.info(
                "诊断链完成: 找到%d条证据，已增强修改指令",
                len(evidence),
            )
        else:
            log.info("诊断链: 未在正文中找到确切证据，使用原始分析结果")

    # Rewrite chapters in order
    target_set = set(analysis.get("target_chapters", []))
    rewrite_queue = sorted(
        set(
            analysis.get("target_chapters", [])
            + analysis.get("propagation_chapters", [])
        )
    )

    # Filter out published chapters — they must not be auto-rewritten
    _novel_data = fm.load_novel(novel_id) or {}
    published_chapters = set(_novel_data.get("published_chapters", []))
    skipped_published = [ch for ch in rewrite_queue if ch in published_chapters]
    if skipped_published:
        log.warning(
            "跳过已发布章节的重写: %s（如需修改请先取消发布）",
            skipped_published,
        )
        result.setdefault("skipped_published", skipped_published)
        rewrite_queue = [ch for ch in rewrite_queue if ch not in published_chapters]

    rewrite_instructions = analysis.get("rewrite_instructions", {})

    for rw_idx, ch_num in enumerate(rewrite_queue):
        if progress_callback:
            pct = 0.3 + 0.7 * (rw_idx / max(len(rewrite_queue), 1))
            progress_callback(pct, f"正在重写第{ch_num}章...")
        original_text = chapter_texts.get(ch_num)
        if not original_text:
            log.warning("第%d章无原文，跳过重写", ch_num)
            continue

        # Save revision backup
        fm.save_chapter_revision(novel_id, ch_num, original_text)

        # Get outline for this chapter
        ch_outline_data = next(
            (ch for ch in outline_chapters if ch.get("chapter_number") == ch_num),
            None,
        )
        if not ch_outline_data:
            log.warning("第%d章无大纲，跳过重写", ch_num)
            continue

        try:
            ch_outline = ChapterOutline(**ch_outline_data)
        except Exception:
            log.warning("第%d章大纲解析失败，跳过", ch_num)
            continue

        # 前章上下文：摘要而非生原文（rationale 见 _prev_tail_summary）。
        prev_text = chapter_texts.get(ch_num - 1, "") if ch_num > 1 else ""
        context = pipeline._prev_tail_summary(llm, prev_text)

        # Get instruction
        instruction = rewrite_instructions.get(
            str(ch_num), rewrite_instructions.get(ch_num, feedback_text)
        )
        is_propagation = ch_num not in target_set

        log.info(
            "重写第%d章 (%s)...",
            ch_num,
            "传播调整" if is_propagation else "直接修改",
        )

        try:
            new_text = writer.rewrite_chapter(
                original_text=original_text,
                rewrite_instruction=instruction,
                chapter_outline=ch_outline,
                characters=char_profiles,
                world_setting=world_setting,
                context=context,
                style_name=style_name,
                is_propagation=is_propagation,
            )

            # Surgical dedup: strip intra-chapter dialogue echo runs
            try:
                from src.novel.services.dedup_dialogue import (
                    strip_intra_chapter_dialogue_repeats,
                )

                new_text = strip_intra_chapter_dialogue_repeats(new_text)
            except Exception as exc:
                log.warning("重写章节对白复读去重失败 (非关键): %s", exc)

            # Save rewritten chapter (text + json metadata)
            raw_title = ch_outline_data.get("title", f"第{ch_num}章")
            ch_json = {
                "chapter_number": ch_num,
                "title": _pipeline_mod._sanitize_title(raw_title, ch_num),
                "full_text": new_text,
                "word_count": len(new_text),
                "status": "draft",
                # Rewriting invalidates any previous quality scoring — the
                # old scores were computed against the old text. Explicitly
                # null them so downstream code knows this chapter needs to
                # be re-scored, rather than silently dropping the fields
                # (which would make them look "never scored").
                "quality_score": None,
                "quality_scores": None,
                "retention_scores": None,
                "rule_passed": True,
                "rule_checked": False,
                "scored_by_llm": False,
            }
            # Extract better title if current is placeholder
            if ch_json["title"] == f"第{ch_num}章":
                ch_json["title"] = _pipeline_mod._extract_title_from_text(
                    new_text, ch_num, ch_outline_data
                )
            fm.save_chapter(novel_id, ch_num, ch_json)
            chapter_texts[ch_num] = new_text  # update for subsequent chapters' context

            # Also update state chapters list (keep in sync with disk —
            # stale quality fields here would survive checkpointing).
            state["chapters"] = pipeline._upsert_rewritten_chapter(
                existing_chapters=state.get("chapters") or [],
                ch_num=ch_num,
                new_text=new_text,
                new_title=ch_json["title"],
            )

            # D4: 重写后内容已变，刷新 actual_summary 到 outline
            # H2: 传 previous_text=重写前原文；rewrite 失败/无改动时跳过 LLM
            pipeline._persist_chapter_actual_summary(
                fm,
                novel_id,
                ch_num,
                new_text,
                ch_json["title"],
                state=state,
                previous_text=original_text,
            )

            result["rewritten_chapters"].append({
                "chapter_number": ch_num,
                "title": ch_json["title"],
                "original_chars": len(original_text),
                "new_chars": len(new_text),
                "is_propagation": is_propagation,
            })

            log.info(
                "第%d章重写完成: %d → %d 字",
                ch_num,
                len(original_text),
                len(new_text),
            )

        except Exception as exc:
            log.error("第%d章重写失败: %s", ch_num, exc)
            result.setdefault("errors", []).append({
                "chapter": ch_num,
                "error": str(exc),
            })

    # Save updated state to checkpoint after rewrites
    if result.get("rewritten_chapters"):
        try:
            pipeline._save_checkpoint(novel_id, state)
        except Exception:
            pass

    return result


def proofread_chapter(
    pipeline: Any,
    project_path: str,
    chapter_number: int,
    text: str | None = None,
) -> list[dict]:
    """AI 校对章节，返回问题列表（不修改文本）。

    Args:
        pipeline: NovelPipeline 实例
        project_path: 项目路径
        chapter_number: 章节号
        text: 如果提供则校对此文本，否则从文件加载

    Returns:
        问题列表（dict 格式，Gradio 友好）
    """
    from src.llm.llm_client import create_llm_client
    from src.novel import pipeline as _pipeline_mod
    from src.novel.services.proofreader import Proofreader

    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()

    if text is None:
        text = fm.load_chapter_text(novel_id, chapter_number)
        if not text:
            return []

    # 从 checkpoint 获取 LLM 配置，fallback 到 auto
    state = pipeline._load_checkpoint(novel_id)
    llm_config = (
        _pipeline_mod.get_stage_llm_config(state, "quality_review") if state else {}
    )
    llm = create_llm_client(llm_config)

    proofreader = Proofreader(llm)
    issues = proofreader.proofread(text)

    # 转为 dict 格式（Gradio 友好）
    return [
        {
            "index": i,
            "issue_type": issue.issue_type.value,
            "original": issue.original,
            "correction": issue.correction,
            "explanation": issue.explanation,
        }
        for i, issue in enumerate(issues)
    ]


def apply_proofreading_fixes(
    pipeline: Any,
    project_path: str,
    chapter_number: int,
    text: str,
    issues: list[dict],
    selected_indices: list[int],
) -> tuple[str, list[str]]:
    """应用校对修正。

    Args:
        pipeline: NovelPipeline 实例
        project_path: 项目路径
        chapter_number: 章节号
        text: 当前文本
        issues: 问题列表（dict 格式）
        selected_indices: 用户选中的问题索引

    Returns:
        (修正后的文本, 失败的修正描述列表)
    """
    _ = (pipeline, project_path, chapter_number)
    from src.novel.models.refinement import (
        ProofreadingIssue,
        ProofreadingIssueType,
    )
    from src.novel.services.proofreader import Proofreader

    parsed_issues: list[ProofreadingIssue] = []
    for item in issues:
        parsed_issues.append(
            ProofreadingIssue(
                issue_type=ProofreadingIssueType(item["issue_type"]),
                original=item["original"],
                correction=item["correction"],
                explanation=item.get("explanation", ""),
            )
        )

    return Proofreader.apply_fixes(text, parsed_issues, selected_indices)


def save_edited_chapter(
    pipeline: Any,
    project_path: str,
    chapter_number: int,
    text: str,
) -> dict:
    """保存人工编辑的章节文本（自动备份旧版本）。

    Args:
        pipeline: NovelPipeline 实例
        project_path: 项目路径
        chapter_number: 章节号
        text: 新的章节文本

    Returns:
        保存结果信息
    """
    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()

    # 备份当前版本
    old_text = fm.load_chapter_text(novel_id, chapter_number)
    if old_text:
        fm.save_chapter_revision(
            novel_id,
            chapter_number,
            old_text,
            metadata={"source": "before_human_edit"},
        )

    # 保存新文本
    fm.save_chapter_text(novel_id, chapter_number, text)

    return {
        "saved": True,
        "chapter_number": chapter_number,
        "char_count": len(text),
        "old_char_count": len(old_text) if old_text else 0,
    }
