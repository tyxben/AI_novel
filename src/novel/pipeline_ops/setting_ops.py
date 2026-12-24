"""设定修改操作（影响分析 / 保存备份 / 受影响章节传播重写）。

从 ``src/novel/pipeline.py`` 抽出，通过接收 ``pipeline`` 实例保持所有
``NovelPipeline.*`` 方法调用与 ``src.novel.pipeline.*`` patch 路径兼容。
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("novel")


def analyze_setting_impact(
    pipeline: Any,
    project_path: str,
    modified_field: str,
    new_value_json: str,
) -> dict:
    """分析设定修改对已写章节的影响。

    Args:
        pipeline: NovelPipeline 实例
        project_path: 项目路径
        modified_field: "world_setting" | "characters" | "outline"
        new_value_json: 新值的 JSON 字符串
    """
    from src.llm.llm_client import create_llm_client
    from src.novel import pipeline as _pipeline_mod
    from src.novel.services.setting_impact_analyzer import (
        SettingImpactAnalyzer,
    )

    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()
    novel_data = fm.load_novel(novel_id)
    if novel_data is None:
        return {"error": f"找不到项目: {project_path}"}

    # 获取旧值
    if modified_field == "world_setting":
        old_value = json.dumps(
            novel_data.get("world_setting", {}),
            ensure_ascii=False,
            indent=2,
        )
    elif modified_field == "characters":
        old_value = json.dumps(
            novel_data.get("characters", []),
            ensure_ascii=False,
            indent=2,
        )
    elif modified_field == "outline":
        old_value = json.dumps(
            novel_data.get("outline", {}),
            ensure_ascii=False,
            indent=2,
        )
    else:
        return {"error": f"未知的设定字段: {modified_field}"}

    # 从 checkpoint 获取 LLM 配置，fallback 到 auto
    state = pipeline._load_checkpoint(novel_id)
    llm_config = (
        _pipeline_mod.get_stage_llm_config(state, "consistency_check") if state else {}
    )
    llm = create_llm_client(llm_config)

    analyzer = SettingImpactAnalyzer(llm, fm)
    return analyzer.analyze_impact(
        novel_id, novel_data, modified_field, old_value, new_value_json
    )


def save_setting(
    pipeline: Any,
    project_path: str,
    modified_field: str,
    new_value_json: str,
) -> dict:
    """保存设定修改（自动备份旧版本）。

    Args:
        pipeline: NovelPipeline 实例
        project_path: 项目路径
        modified_field: "world_setting" | "characters" | "outline"
        new_value_json: 新值的 JSON 字符串
    """
    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()
    novel_data = fm.load_novel(novel_id)
    if novel_data is None:
        return {"error": f"找不到项目: {project_path}"}

    # 备份当前 novel.json
    novel_json_path = fm._novel_dir(novel_id) / "novel.json"
    backup_path_str: str | None = None
    if novel_json_path.exists():
        backup_dir = fm._novel_dir(novel_id) / "revisions"
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = backup_dir / f"novel_backup_{timestamp}.json"
        shutil.copy2(novel_json_path, backup_path)
        backup_path_str = str(backup_path)

    # 应用修改
    new_data = json.loads(new_value_json)

    if modified_field == "world_setting":
        novel_data["world_setting"] = new_data
    elif modified_field == "characters":
        novel_data["characters"] = new_data
    elif modified_field == "outline":
        novel_data["outline"] = new_data
    else:
        return {"error": f"未知的设定字段: {modified_field}"}

    # 更新时间戳
    novel_data["updated_at"] = datetime.now().isoformat()

    # 保存
    fm.save_novel(novel_id, novel_data)

    return {
        "saved": True,
        "modified_field": modified_field,
        "backup_path": backup_path_str,
    }


def rewrite_affected_chapters(
    pipeline: Any,
    project_path: str,
    impact: dict,
    progress_callback: Callable[[float, str], None] | None = None,
) -> dict:
    """根据影响评估结果，重写受影响的章节。"""
    from src.llm.llm_client import create_llm_client
    from src.novel import pipeline as _pipeline_mod
    from src.novel.agents.writer import Writer
    from src.novel.models.character import CharacterProfile
    from src.novel.models.novel import ChapterOutline
    from src.novel.models.world import WorldSetting

    novel_id = Path(project_path).name
    fm = pipeline._get_file_manager()
    novel_data = fm.load_novel(novel_id)
    if novel_data is None:
        return {"rewritten": [], "errors": [f"找不到项目: {project_path}"]}

    affected = impact.get("affected_chapters", [])
    if not affected:
        return {"rewritten": [], "errors": []}

    # 从 checkpoint 获取 LLM 配置
    state = pipeline._load_checkpoint(novel_id)
    llm_config = (
        _pipeline_mod.get_stage_llm_config(state, "scene_writing") if state else {}
    )
    llm = create_llm_client(llm_config)
    writer = Writer(llm)

    # 构建冲突信息 map
    conflict_map: dict[int, list[dict]] = {}
    for c in impact.get("conflicts", []):
        ch = c.get("chapter_number")
        if ch:
            conflict_map.setdefault(ch, []).append(c)

    # 大纲 chapter map
    outline = novel_data.get("outline", {})
    outline_chapters = {
        co["chapter_number"]: co
        for co in outline.get("chapters", [])
        if isinstance(co, dict) and "chapter_number" in co
    }

    # 角色 / 世界观
    char_profiles: list[CharacterProfile] = []
    for c in novel_data.get("characters", []):
        try:
            char_profiles.append(
                CharacterProfile(**c) if isinstance(c, dict) else c
            )
        except Exception:
            pass

    world_data = novel_data.get("world_setting")
    if world_data and isinstance(world_data, dict):
        try:
            world_setting = WorldSetting(**world_data)
        except Exception:
            world_setting = WorldSetting(era="未知", location="未知")
    else:
        world_setting = WorldSetting(era="未知", location="未知")

    style_name = novel_data.get("style_name", "webnovel.shuangwen")

    rewritten: list[dict] = []
    errors: list[str] = []

    for i, ch_num in enumerate(affected):
        if progress_callback:
            progress_callback(i / len(affected), f"重写第{ch_num}章...")

        try:
            old_text = fm.load_chapter_text(novel_id, ch_num)
            if not old_text:
                errors.append(f"第{ch_num}章: 文本不存在")
                continue

            # 备份
            fm.save_chapter_revision(
                novel_id,
                ch_num,
                old_text,
                metadata={"source": "before_setting_rewrite"},
            )

            # 构建重写指令
            conflicts = conflict_map.get(ch_num, [])
            instruction = f"设定已修改（{impact.get('summary', '')}）。"
            if conflicts:
                for c in conflicts:
                    instruction += (
                        f"\n- 矛盾: {c['reason']}。"
                        f"建议: {c.get('suggested_fix', '按新设定调整')}"
                    )

            co_data = outline_chapters.get(ch_num)
            if not co_data:
                errors.append(f"第{ch_num}章: 大纲不存在")
                continue

            try:
                co = ChapterOutline(**co_data)
            except Exception:
                errors.append(f"第{ch_num}章: 大纲解析失败")
                continue

            # 前章上下文：摘要而非生原文（rationale 见 _prev_tail_summary）。
            # 这是 setting-change 传播路径，没有独立的 Reviewer 步骤，
            # 故只需要喂 Writer 的摘要 context（无评估侧分支）。
            prev_text = (
                fm.load_chapter_text(novel_id, ch_num - 1) if ch_num > 1 else None
            )
            context = pipeline._prev_tail_summary(llm, prev_text)

            new_text = writer.rewrite_chapter(
                original_text=old_text,
                rewrite_instruction=instruction,
                chapter_outline=co,
                characters=char_profiles,
                world_setting=world_setting,
                context=context,
                style_name=style_name,
                is_propagation=True,
            )

            fm.save_chapter_text(novel_id, ch_num, new_text)

            # D4: 设定传播重写后内容已变，刷新 actual_summary 到 outline
            # H2: 传 previous_text=old_text；rewrite 实际未改字节时跳过 LLM
            pipeline._persist_chapter_actual_summary(
                fm,
                novel_id,
                ch_num,
                new_text,
                co_data.get("title", f"第{ch_num}章"),
                state=state,
                previous_text=old_text,
            )

            rewritten.append({
                "chapter_number": ch_num,
                "old_chars": len(old_text),
                "new_chars": len(new_text),
            })
        except Exception as e:
            log.error("重写第%d章失败: %s", ch_num, e)
            errors.append(f"第{ch_num}章: {e}")

    return {"rewritten": rewritten, "errors": errors}
