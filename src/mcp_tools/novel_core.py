"""Core novel pipeline & setting-edit MCP tools (10 legacy/core tools)."""

from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger("novel.mcp")


def novel_list_projects() -> list[dict[str, Any]]:
    """List all novel projects in the workspace.

    Scans workspace/novels/ for directories containing novel.json.

    Returns:
        List of project summaries with novel_id, title, status,
        current_chapter, and total_chapters.
    """
    import mcp_server as _m

    try:
        novels_dir = _m.Path(_m._DEFAULT_WORKSPACE) / "novels"
        if not novels_dir.exists():
            return []

        projects: list[dict[str, Any]] = []
        for d in sorted(novels_dir.iterdir()):
            if not d.is_dir():
                continue
            novel_json = d / "novel.json"
            if not novel_json.exists():
                continue
            try:
                with open(novel_json, encoding="utf-8") as f:
                    data = json.load(f)
                outline = data.get("outline", {})
                total_chapters = (
                    len(outline.get("chapters", []))
                    if isinstance(outline, dict)
                    else 0
                )
                projects.append(
                    {
                        "novel_id": data.get("novel_id", d.name),
                        "title": data.get("title", ""),
                        "status": data.get("status", "unknown"),
                        "current_chapter": data.get("current_chapter", 0),
                        "total_chapters": total_chapters,
                    }
                )
            except (json.JSONDecodeError, OSError) as exc:
                log.warning("跳过无效项目目录 %s: %s", d.name, exc)
        return projects
    except Exception as e:
        return [{"error": str(e)}]


def novel_create(
    genre: str,
    theme: str,
    target_words: int = 100000,
    style: str = "",
    template: str = "",
    custom_ideas: str = "",
    author_name: str = "",
    target_audience: str = "",
) -> dict[str, Any]:
    """[DEPRECATED] Create a novel project in one step (outline + world + characters).

    This tool is retained for backward compatibility and will be removed in a
    future version. For new integrations, prefer the three-stage interface:

    * ``novel_propose_project_setup`` — propose genre/theme/target_words draft
    * ``novel_accept_proposal`` — persist the accepted project setup
    * ``novel_propose_synopsis`` / ``novel_propose_main_outline`` /
      ``novel_propose_characters`` / ``novel_propose_world_setting`` — compose
      the rest of the skeleton chunk-by-chunk with review

    The three-stage flow lets the human (or AI assistant) review each draft
    before it lands in ``novel.json``, whereas ``novel_create`` writes the
    entire project in one shot.

    Args:
        genre: Novel genre (e.g. "玄幻", "都市", "科幻").
        theme: Core theme or premise of the novel.
        target_words: Target total word count (default 100000).
        style: Style preset key (e.g. "webnovel.shuangwen").
        template: Outline template name.
        custom_ideas: Additional creative ideas or references.
        author_name: Author pen name.
        target_audience: Target reader demographic.

    Returns:
        Project info dict with novel_id, workspace path, outline, characters, etc.
    """
    import mcp_server as _m

    try:
        pipe = _m._get_pipeline()
        return pipe.create_novel(
            genre=genre,
            theme=theme,
            target_words=target_words,
            style=style,
            template=template,
            custom_ideas=custom_ideas,
            author_name=author_name,
            target_audience=target_audience,
        )
    except Exception as e:
        return {"error": str(e)}


def novel_generate_chapters(
    project_path: str,
    batch_size: int = 5,
) -> dict[str, Any]:
    """Generate chapters in batch for an existing novel project.

    Automatically detects the next unwritten chapter and generates up to
    batch_size chapters from that point.

    Args:
        project_path: Path to the novel project directory
            (e.g. "workspace/novels/novel_abc12345").
        batch_size: Number of chapters to generate in this batch (default 5).

    Returns:
        Generation summary with chapters_generated list and error info.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        pipe = _m._get_pipeline()
        fm = pipe._get_file_manager()
        novel_id = validated.name

        # Determine start chapter from existing chapters
        completed = fm.list_chapters(novel_id)
        start_chapter = max(completed) + 1 if completed else 1

        # Determine total chapters from outline
        novel_data = fm.load_novel(novel_id)
        if novel_data is None:
            return {"error": f"项目不存在: {project_path}"}

        outline = novel_data.get("outline", {})
        total_chapters = (
            len(outline.get("chapters", []))
            if isinstance(outline, dict)
            else 0
        )

        if start_chapter > total_chapters:
            return {
                "novel_id": novel_id,
                "message": "所有章节已生成完成",
                "chapters_generated": [],
                "total_generated": 0,
            }

        end_chapter = min(start_chapter + batch_size - 1, total_chapters)

        return pipe.generate_chapters(
            project_path=project_path,
            start_chapter=start_chapter,
            end_chapter=end_chapter,
            silent=True,
        )
    except Exception as e:
        return {"error": str(e)}


def novel_get_status(project_path: str) -> dict[str, Any]:
    """Get detailed status of a novel project.

    Args:
        project_path: Path to the novel project directory.

    Returns:
        Status dict with title, current/total chapters, word counts, etc.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        pipe = _m._get_pipeline()
        return pipe.get_status(str(validated))
    except Exception as e:
        return {"error": str(e)}


def novel_read_chapter(
    project_path: str,
    chapter_number: int,
) -> dict[str, Any]:
    """Read a specific chapter's text and metadata.

    Args:
        project_path: Path to the novel project directory.
        chapter_number: The chapter number to read (1-based).

    Returns:
        Dict with chapter_number, title, text, and word_count.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        pipe = _m._get_pipeline()
        fm = pipe._get_file_manager()
        novel_id = validated.name

        text = fm.load_chapter_text(novel_id, chapter_number)
        metadata = fm.load_chapter(novel_id, chapter_number)

        if text is None and metadata is None:
            return {"error": f"第{chapter_number}章不存在"}

        result: dict[str, Any] = {
            "chapter_number": chapter_number,
            "title": (
                metadata.get("title", f"第{chapter_number}章")
                if metadata
                else f"第{chapter_number}章"
            ),
            "text": (
                text or metadata.get("full_text", "")
                if metadata
                else (text or "")
            ),
            "word_count": (
                len(text)
                if text
                else (metadata.get("word_count", 0) if metadata else 0)
            ),
        }
        if metadata:
            result["status"] = metadata.get("status", "unknown")
        return result
    except Exception as e:
        return {"error": str(e)}


def novel_apply_feedback(
    project_path: str,
    feedback_text: str,
    chapter_number: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Apply reader feedback to rewrite affected chapters.

    Analyzes the feedback, identifies affected chapters, and optionally
    rewrites them. Use dry_run=True to preview the analysis without changes.

    Args:
        project_path: Path to the novel project directory.
        feedback_text: The reader feedback or revision instruction.
        chapter_number: Specific chapter the feedback targets (None for global).
        dry_run: If True, only analyze without rewriting (default False).

    Returns:
        Dict with analysis results and list of rewritten chapters.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        pipe = _m._get_pipeline()
        return pipe.apply_feedback(
            project_path=str(validated),
            feedback_text=feedback_text,
            chapter_number=chapter_number,
            dry_run=dry_run,
        )
    except Exception as e:
        return {"error": str(e)}


def novel_export(project_path: str) -> dict[str, Any]:
    """Export the complete novel as a single TXT file.

    Args:
        project_path: Path to the novel project directory.

    Returns:
        Dict with the output file path.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        pipe = _m._get_pipeline()
        output_path = pipe.export_novel(str(validated))
        return {"output_path": output_path}
    except Exception as e:
        return {"error": str(e)}


def novel_edit_setting(
    project_path: str,
    instruction: str,
    effective_from_chapter: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Edit novel settings (characters, outline, world-building) via natural language.

    Examples:
    - "添加一个30岁女剑客反派角色柳青鸾，第10章出场"
    - "把第5章的情绪改为大爽"
    - "世界观增加魔法学院的设定"
    - "删除角色张三"

    Args:
        project_path: Path to the novel project directory
            (e.g. "workspace/novels/novel_abc12345").
        instruction: Natural language edit instruction.
        effective_from_chapter: Chapter from which the change takes effect
            (None = auto-infer as current_chapter + 1).
        dry_run: If True, only preview the change without applying (default False).

    Returns:
        Dict with change_id, status, change_type, entity_type, and details.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        from dataclasses import asdict

        from src.novel.services.edit_service import NovelEditService

        workspace = _m._infer_workspace(str(validated))
        service = NovelEditService(workspace=workspace)
        result = service.edit(
            project_path=str(validated),
            instruction=instruction,
            effective_from_chapter=effective_from_chapter,
            dry_run=dry_run,
        )
        return asdict(result)
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def novel_get_change_history(
    project_path: str,
    limit: int = 20,
) -> dict[str, Any]:
    """Query the change history of novel settings.

    Args:
        project_path: Path to the novel project directory
            (e.g. "workspace/novels/novel_abc12345").
        limit: Maximum number of entries to return (default 20).

    Returns:
        Dict with changes list and total count.
    """
    import mcp_server as _m

    try:
        validated = _m._validate_project_path(project_path)
        from src.novel.services.edit_service import NovelEditService

        workspace = _m._infer_workspace(str(validated))
        service = NovelEditService(workspace=workspace)
        limit = max(1, min(limit, 100))
        changes = service.get_history(project_path=str(validated), limit=limit)
        return {"changes": changes, "total": len(changes)}
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def novel_analyze_change_impact(
    project_path: str,
    instruction: str,
    effective_from_chapter: int | None = None,
) -> dict[str, Any]:
    """Analyze the impact of a proposed change without applying it.

    Runs the edit service in dry_run mode and returns the impact analysis
    (affected chapters, severity, conflicts, warnings) produced by
    ImpactAnalyzer. No changes are written to disk.

    Args:
        project_path: Path to the novel project directory
            (e.g. "workspace/novels/novel_abc12345").
        instruction: Natural language edit instruction to analyze.
        effective_from_chapter: Chapter from which the change takes effect
            (None = auto-infer as current_chapter + 1).

    Returns:
        Dict with change metadata and impact_report
        {affected_chapters, severity, conflicts, warnings, summary}.
        On failure returns {"status": "failed", "error": ...}.
    """
    import mcp_server as _m

    try:
        if not instruction or not instruction.strip():
            return {
                "status": "failed",
                "error": "instruction 不能为空",
            }

        validated = _m._validate_project_path(project_path)
        from dataclasses import asdict

        from src.novel.services.edit_service import NovelEditService

        workspace = _m._infer_workspace(str(validated))
        service = NovelEditService(workspace=workspace)
        result = service.edit(
            project_path=str(validated),
            instruction=instruction,
            effective_from_chapter=effective_from_chapter,
            dry_run=True,
        )
        return asdict(result)
    except Exception as e:
        return {"status": "failed", "error": str(e)}


TOOLS = (
    novel_list_projects,
    novel_create,
    novel_generate_chapters,
    novel_get_status,
    novel_read_chapter,
    novel_apply_feedback,
    novel_export,
    novel_edit_setting,
    novel_get_change_history,
    novel_analyze_change_impact,
)


def register_tools(mcp: Any) -> dict[str, Any]:
    """Register all core novel tools on ``mcp``."""
    return {fn.__name__: mcp.tool()(fn) for fn in TOOLS}
