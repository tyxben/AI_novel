"""Novel workspace REST endpoints."""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from src.api.helpers import (
    extract_api_keys,
    get_task_db,
    get_workspace,
    request_api_keys,
    submit_to_queue,
    validate_id,
)

log = logging.getLogger("api.novel")

router = APIRouter(prefix="/api/novels", tags=["novels"])


# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------

class NovelCreateRequest(BaseModel):
    # Phase 0 架构重构：零默认体裁。立项必须显式指定 genre，不给 fallback。
    genre: str = Field(..., min_length=1, description="题材（必填）")
    theme: str
    target_words: int = 100000
    style: str = ""
    template: str = "cyclic_upgrade"
    custom_ideas: str = ""
    author_name: str = ""
    target_audience: str = "通用"


class NovelGenerateRequest(BaseModel):
    start_chapter: Optional[int] = None
    end_chapter: Optional[int] = None
    batch_size: Optional[int] = None
    num_chapters: Optional[int] = None
    target_total: Optional[int] = None
    target_total_chapters: Optional[int] = None
    silent: bool = False


GenerateChaptersRequest = NovelGenerateRequest


class NovelPolishRequest(BaseModel):
    start_chapter: Optional[int] = None
    end_chapter: Optional[int] = None


class FeedbackAnalyzeRequest(BaseModel):
    feedback_text: str
    chapter_number: Optional[int] = None


class FeedbackApplyRequest(BaseModel):
    feedback_text: str
    chapter_number: Optional[int] = None
    rewrite_instructions: Optional[dict] = None


class NovelPlanRequest(BaseModel):
    start_chapter: Optional[int] = None
    end_chapter: Optional[int] = None
    num_chapters: Optional[int] = None
    batch_size: Optional[int] = None
    target_total: Optional[int] = None
    target_total_chapters: Optional[int] = None


PlanChaptersRequest = NovelPlanRequest


class NovelEditRequest(BaseModel):
    instruction: str
    effective_from_chapter: Optional[int] = None


class NovelResizeRequest(BaseModel):
    new_total: int


class ChapterPublishRequest(BaseModel):
    """Mark chapters as published/unpublished."""
    chapters: list[int]
    published: bool = True


class AgentChatRequest(BaseModel):
    """Natural language instruction to the novel agent."""
    message: str
    context_chapters: Optional[list[int]] = None
    history: Optional[list[dict]] = None
    session_id: Optional[str] = None


class CreateConversationRequest(BaseModel):
    title: str = "新对话"


class ChapterMetadataUpdate(BaseModel):
    title: str | None = None


class ChapterSaveRequest(BaseModel):
    text: str


class InlineRewriteRequest(BaseModel):
    selected_text: str
    mode: Literal["deai", "expand", "intensify", "dialogue", "custom"] = "deai"
    instruction: str = ""
    before_context: str = ""
    after_context: str = ""


class ApplyFixesRequest(BaseModel):
    issues: list[dict] = Field(default_factory=list)
    text: str
    selected_indices: list[int] = Field(default_factory=list)


class SettingsSaveRequest(BaseModel):
    world_setting: Optional[dict] = None
    characters: Optional[list] = None
    outline: Optional[dict] = None


class SettingImpactRequest(BaseModel):
    modified_field: Optional[str] = Field(
        default=None, description="world_setting | characters | outline"
    )
    setting_type: Optional[str] = Field(
        default=None, description="Alias for modified_field"
    )
    new_value: Any = Field(..., description="New value for the modified field")


AnalyzeImpactRequest = SettingImpactRequest


class RewriteAffectedRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    impact: Optional[dict[str, Any]] = Field(
        default=None, description="Impact analysis result from analyze-impact"
    )
    affected_chapters: Optional[list[int]] = None
    conflicts: Optional[list[dict[str, Any]]] = None
    severity: Optional[str] = None
    summary: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _novels_dir() -> Path:
    return Path(get_workspace()) / "novels"


def _load_novel_json(novel_id: str) -> dict[str, Any]:
    """Load novel.json for a validated novel_id, raise 404 if missing."""
    validate_id(novel_id)
    path = _novels_dir() / novel_id / "novel.json"
    if not path.exists():
        raise HTTPException(404, f"Novel not found: {novel_id}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _project_path(novel_id: str) -> str:
    """Return the canonical project_path string."""
    return str(_novels_dir() / novel_id)


def _ensure_novel_exists(novel_id: str) -> Path:
    """Validate novel_id and ensure ``novel.json`` exists, raising HTTP 404 otherwise."""
    validate_id(novel_id)
    novel_dir = _novels_dir() / novel_id
    if not (novel_dir / "novel.json").is_file():
        raise HTTPException(404, f"Novel not found: {novel_id}")
    return novel_dir


def _get_structured_db(novel_id: str):
    """Return a StructuredDB instance for an existing novel (404 if missing)."""
    import os
    from src.novel.storage.structured_db import StructuredDB

    _ensure_novel_exists(novel_id)
    project_path = _project_path(novel_id)
    db_path = os.path.join(project_path, "memory.db")
    return StructuredDB(db_path)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("", status_code=201)
def create_novel(req: NovelCreateRequest, request: Request):
    """Create a novel project. Submits to task queue, returns task_id."""
    if not req.theme or not req.theme.strip():
        raise HTTPException(400, "theme is required")

    keys = extract_api_keys(request)
    task_id = submit_to_queue("novel_create", {
        "workspace": get_workspace(),
        "genre": req.genre,
        "theme": req.theme.strip(),
        "target_words": req.target_words,
        "style": req.style,
        "template": req.template,
        "custom_ideas": req.custom_ideas,
        "author_name": req.author_name,
        "target_audience": req.target_audience,
    }, keys=keys)
    return {"task_id": task_id}


@router.get("")
def list_novels():
    """List all novel projects from workspace/novels/."""
    novels_dir = _novels_dir()
    if not novels_dir.exists():
        return []

    projects = []
    for d in sorted(novels_dir.iterdir()):
        if not d.is_dir() or not (d / "novel.json").exists():
            continue
        try:
            data = json.loads((d / "novel.json").read_text(encoding="utf-8"))
            # Count chapters
            chapters_dir = d / "chapters"
            chapter_count = 0
            if chapters_dir.exists():
                chapter_count = len(list(chapters_dir.glob("chapter_*.json")))

            # Total chapters from outline
            outline = data.get("outline") or {}
            total_chapters = len(outline.get("chapters", []))

            published = data.get("published_chapters", [])
            projects.append({
                "id": d.name,
                "title": data.get("title", d.name),
                "genre": data.get("genre", ""),
                "status": data.get("status", "unknown"),
                "current_chapter": data.get("current_chapter", 0),
                "total_chapters": total_chapters,
                "completed_chapters": chapter_count,
                "published_count": len(published),
                "target_words": data.get("target_words", 0),
                "style_name": data.get("style_name", ""),
                "author_name": data.get("author_name", ""),
                "synopsis": data.get("synopsis", ""),
            })
        except Exception as exc:
            log.warning("Failed to read novel %s: %s", d.name, exc)
            projects.append({"id": d.name, "title": d.name, "status": "error"})

    return projects


@router.get("/{novel_id}")
def get_novel(novel_id: str):
    """Get full novel project detail."""
    validate_id(novel_id)
    data = _load_novel_json(novel_id)
    novel_dir = _novels_dir() / novel_id

    # Enumerate chapters
    published_chapters = set(data.get("published_chapters", []))
    chapters_info = []
    chapters_dir = novel_dir / "chapters"
    if chapters_dir.exists():
        for p in sorted(chapters_dir.glob("chapter_*.json")):
            try:
                ch_data = json.loads(p.read_text(encoding="utf-8"))
                num = int(p.stem.split("_")[1])
                chapters_info.append({
                    "chapter_number": num,
                    "title": ch_data.get("title", f"第{num}章"),
                    "word_count": ch_data.get("word_count", 0),
                    "published": num in published_chapters,
                })
            except Exception:
                continue

    outline = data.get("outline") or {}
    total_chapters = len(outline.get("chapters", []))
    characters = data.get("characters", [])

    return {
        "id": novel_id,
        "title": data.get("title", ""),
        "genre": data.get("genre", ""),
        "theme": data.get("theme", ""),
        "status": data.get("status", "unknown"),
        "style_name": data.get("style_name", ""),
        "author_name": data.get("author_name", ""),
        "target_audience": data.get("target_audience", ""),
        "target_words": data.get("target_words", 0),
        "current_chapter": data.get("current_chapter", 0),
        "total_chapters": total_chapters,
        "synopsis": data.get("synopsis", ""),
        "tags": data.get("tags", []),
        "protagonist_names": data.get("protagonist_names", []),
        "outline": outline,
        "characters": characters,
        "world_setting": data.get("world_setting"),
        "chapters": chapters_info,
        "published_chapters": sorted(published_chapters),
        "progress": len(chapters_info) / total_chapters if total_chapters > 0 else 0,
        "created_at": data.get("created_at", ""),
        "updated_at": data.get("updated_at", ""),
    }


@router.post("/{novel_id}/generate", status_code=201)
def generate_chapters(novel_id: str, req: NovelGenerateRequest, request: Request):
    """Generate chapters. Submits to task queue, returns task_id."""
    validate_id(novel_id)
    _load_novel_json(novel_id)
    keys = extract_api_keys(request)

    params: dict[str, Any] = {
        "workspace": get_workspace(),
        "project_path": _project_path(novel_id),
        "silent": req.silent,
    }
    effective_batch = (
        req.batch_size if req.batch_size is not None else req.num_chapters
    )
    effective_target_total = (
        req.target_total
        if req.target_total is not None
        else req.target_total_chapters
    )
    if req.start_chapter is not None:
        params["start_chapter"] = req.start_chapter
    if req.end_chapter is not None:
        params["end_chapter"] = req.end_chapter
    if effective_batch is not None:
        params["batch_size"] = effective_batch
    if effective_target_total is not None:
        params["target_total"] = effective_target_total

    task_id = submit_to_queue("novel_generate", params, keys=keys)
    return {"task_id": task_id}


@router.post("/{novel_id}/plan-chapters", status_code=201)
def plan_chapters(novel_id: str, req: NovelPlanRequest, request: Request):
    """Plan chapter outlines without generating text. Submits to task queue, returns task_id."""
    validate_id(novel_id)
    _load_novel_json(novel_id)
    keys = extract_api_keys(request)

    params: dict[str, Any] = {
        "workspace": get_workspace(),
        "project_path": _project_path(novel_id),
    }
    effective_num_chapters = (
        req.num_chapters
        if req.num_chapters is not None
        else (req.batch_size if req.batch_size is not None else 4)
    )
    effective_target_total = (
        req.target_total
        if req.target_total is not None
        else req.target_total_chapters
    )
    if req.start_chapter is not None:
        params["start_chapter"] = req.start_chapter
    if req.end_chapter is not None:
        params["end_chapter"] = req.end_chapter
    if effective_num_chapters:
        params["num_chapters"] = effective_num_chapters
    if effective_target_total is not None:
        params["target_total"] = effective_target_total

    task_id = submit_to_queue("novel_plan", params, keys=keys)
    return {"task_id": task_id}


@router.post("/{novel_id}/polish", status_code=201)
def polish_chapters(novel_id: str, req: NovelPolishRequest, request: Request):
    """Polish chapters. Submits to task queue, returns task_id."""
    validate_id(novel_id)
    _load_novel_json(novel_id)
    keys = extract_api_keys(request)

    params: dict[str, Any] = {
        "workspace": get_workspace(),
        "project_path": _project_path(novel_id),
    }
    if req.start_chapter is not None:
        params["start_chapter"] = req.start_chapter
    if req.end_chapter is not None:
        params["end_chapter"] = req.end_chapter

    task_id = submit_to_queue("novel_polish", params, keys=keys)
    return {"task_id": task_id}


@router.post("/{novel_id}/feedback/analyze", status_code=201)
def analyze_feedback(novel_id: str, req: FeedbackAnalyzeRequest, request: Request):
    """Analyze feedback (dry_run=True). Submits to task queue, returns task_id."""
    validate_id(novel_id)
    _load_novel_json(novel_id)
    keys = extract_api_keys(request)

    if not req.feedback_text or not req.feedback_text.strip():
        raise HTTPException(400, "feedback_text is required")

    params: dict[str, Any] = {
        "workspace": get_workspace(),
        "project_path": _project_path(novel_id),
        "feedback_text": req.feedback_text.strip(),
        "dry_run": True,
    }
    if req.chapter_number is not None:
        params["chapter_number"] = req.chapter_number

    task_id = submit_to_queue("novel_feedback", params, keys=keys)
    return {"task_id": task_id}


@router.post("/{novel_id}/feedback/apply", status_code=201)
def apply_feedback(novel_id: str, req: FeedbackApplyRequest, request: Request):
    """Apply feedback. Submits to task queue, returns task_id."""
    validate_id(novel_id)
    _load_novel_json(novel_id)
    keys = extract_api_keys(request)

    if not req.feedback_text or not req.feedback_text.strip():
        raise HTTPException(400, "feedback_text is required")

    params: dict[str, Any] = {
        "workspace": get_workspace(),
        "project_path": _project_path(novel_id),
        "feedback_text": req.feedback_text.strip(),
        "dry_run": False,
    }
    if req.chapter_number is not None:
        params["chapter_number"] = req.chapter_number
    if req.rewrite_instructions is not None:
        params["rewrite_instructions"] = req.rewrite_instructions

    task_id = submit_to_queue("novel_feedback", params, keys=keys)
    return {"task_id": task_id}


@router.post("/{novel_id}/edit")
def edit_novel(novel_id: str, req: NovelEditRequest, request: Request):
    """AI edit settings. Runs synchronously, returns result."""
    validate_id(novel_id)
    _load_novel_json(novel_id)

    if not req.instruction or not req.instruction.strip():
        raise HTTPException(400, "instruction is required")

    from src.novel.services.edit_service import NovelEditService

    with request_api_keys(request):
        svc = NovelEditService(workspace=get_workspace())
        result = svc.edit(
            project_path=_project_path(novel_id),
            instruction=req.instruction.strip(),
            effective_from_chapter=req.effective_from_chapter,
        )

    if result.status == "failed":
        raise HTTPException(500, result.error or "Edit failed")

    return {
        "change_id": result.change_id,
        "status": result.status,
        "change_type": result.change_type,
        "entity_type": result.entity_type,
        "entity_id": result.entity_id,
        "old_value": result.old_value,
        "new_value": result.new_value,
        "effective_from_chapter": result.effective_from_chapter,
        "reasoning": result.reasoning,
    }


@router.post("/{novel_id}/resize")
def resize_novel(novel_id: str, req: NovelResizeRequest, request: Request):
    """Resize novel outline (expand or shrink). Submits to task queue for expansion."""
    validate_id(novel_id)
    _load_novel_json(novel_id)

    if req.new_total < 1:
        raise HTTPException(400, "new_total must be >= 1")

    # Check current total
    data = _load_novel_json(novel_id)
    outline = data.get("outline") or {}
    current_total = len(outline.get("chapters", []))

    if req.new_total == current_total:
        return {"old_total": current_total, "new_total": current_total, "action": "none"}

    if req.new_total > current_total:
        # Expansion needs LLM — submit to task queue
        keys = extract_api_keys(request)
        task_id = submit_to_queue("novel_resize", {
            "workspace": get_workspace(),
            "project_path": _project_path(novel_id),
            "new_total": req.new_total,
        }, keys=keys)
        return {"task_id": task_id, "action": "expanding", "old_total": current_total, "new_total": req.new_total}
    else:
        # Shrink is fast — do it synchronously
        from src.novel.pipeline import NovelPipeline
        pipe = NovelPipeline(workspace=get_workspace())
        result = pipe.resize_novel(_project_path(novel_id), req.new_total)
        return result


@router.post("/{novel_id}/chapters/publish")
def publish_chapters(novel_id: str, req: ChapterPublishRequest):
    """Mark chapters as published or unpublished."""
    _ensure_novel_exists(novel_id)

    from src.novel.storage.file_manager import FileManager

    fm = FileManager(get_workspace())

    def _mutate(data: dict[str, Any]) -> dict[str, Any]:
        published_set = set(data.get("published_chapters", []))
        for ch in req.chapters:
            if req.published:
                published_set.add(ch)
            else:
                published_set.discard(ch)
        data["published_chapters"] = sorted(published_set)
        return data

    updated = fm.update_novel_atomic(novel_id, _mutate)
    return {"published_chapters": updated["published_chapters"]}


# ---------------------------------------------------------------------------
# Conversation endpoints (Agent Chat session persistence)
# ---------------------------------------------------------------------------

@router.get("/{novel_id}/conversations")
def list_conversations(novel_id: str):
    """List all chat conversations for a novel."""
    _ensure_novel_exists(novel_id)
    with _get_structured_db(novel_id) as db:
        return db.list_conversations(novel_id)


@router.post("/{novel_id}/conversations", status_code=201)
def create_conversation(novel_id: str, req: CreateConversationRequest):
    """Create a new chat conversation."""
    _ensure_novel_exists(novel_id)
    with _get_structured_db(novel_id) as db:
        return db.create_conversation(novel_id, title=req.title)


@router.get("/{novel_id}/conversations/{session_id}/messages")
def get_conversation_messages(novel_id: str, session_id: str):
    """Get all messages in a conversation."""
    _ensure_novel_exists(novel_id)
    with _get_structured_db(novel_id) as db:
        return db.get_conversation_messages(session_id)


@router.delete("/{novel_id}/conversations/{session_id}")
def delete_conversation(novel_id: str, session_id: str):
    """Delete a conversation and its messages."""
    _ensure_novel_exists(novel_id)
    with _get_structured_db(novel_id) as db:
        db.delete_conversation(session_id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Agent Chat
# ---------------------------------------------------------------------------

@router.post("/{novel_id}/agent-chat", status_code=201)
def agent_chat(novel_id: str, req: AgentChatRequest, request: Request):
    """Natural language agent chat — interpret user instruction and execute.

    Works like Claude Code: user sends a message, agent figures out what to do
    (edit settings, modify chapters, adjust outline, etc.) and returns results.
    """
    validate_id(novel_id)
    _load_novel_json(novel_id)
    keys = extract_api_keys(request)

    if not req.message or not req.message.strip():
        raise HTTPException(400, "message is required")

    # Session persistence: create or reuse conversation (ensure DB closed)
    with _get_structured_db(novel_id) as db:
        session_id = req.session_id
        if not session_id:
            title = req.message[:20].strip() + ("..." if len(req.message) > 20 else "")
            conv = db.create_conversation(novel_id, title=title)
            session_id = conv["session_id"]

        # Save user message immediately
        db.add_message(session_id, "user", req.message.strip())

    task_id = submit_to_queue("novel_agent_chat", {
        "workspace": get_workspace(),
        "project_path": _project_path(novel_id),
        "message": req.message.strip(),
        "context_chapters": req.context_chapters,
        "history": req.history,
        "session_id": session_id,
    }, keys=keys)
    return {"task_id": task_id, "session_id": session_id}


@router.get("/{novel_id}/chapters/{chapter_num}")
def read_chapter(novel_id: str, chapter_num: int):
    """Read a specific chapter's text and metadata."""
    validate_id(novel_id)
    novel_dir = _novels_dir() / novel_id
    if not (novel_dir / "novel.json").exists():
        raise HTTPException(404, f"Novel not found: {novel_id}")

    from src.novel.storage.file_manager import FileManager

    fm = FileManager(get_workspace())
    ch_data = fm.load_chapter(novel_id, chapter_num)
    if ch_data is None:
        raise HTTPException(404, f"Chapter {chapter_num} not found")

    text = ch_data.get("full_text", "")
    if not text:
        text = fm.load_chapter_text(novel_id, chapter_num) or ""

    # Check published status & attach Writers' Room handoff / beats metadata
    novel_data = _load_novel_json(novel_id)
    published_chapters = novel_data.get("published_chapters", [])
    handoffs = novel_data.get("chapter_handoffs") or {}
    handoff = handoffs.get(str(chapter_num))
    beat_reg = (novel_data.get("beat_registry") or {}).get("chapters") or {}
    beats_meta = beat_reg.get(str(chapter_num))

    return {
        "number": chapter_num,
        "title": ch_data.get("title", f"Chapter {chapter_num}"),
        "word_count": ch_data.get("word_count", 0),
        "text": text,
        "quality_score": ch_data.get("quality_score"),
        "style_score": ch_data.get("style_score"),
        "published": chapter_num in published_chapters,
        "handoff": handoff,
        "beats": beats_meta,
    }


@router.get("/{novel_id}/writers-room")
def get_writers_room_telemetry(novel_id: str):
    """返回项目的 Writers' Room 编剧室可视化状态（StyleBible / 场记板 / 节拍库 / 卷级待办 / 精修与回流日志）。"""
    validate_id(novel_id)
    novel_data = _load_novel_json(novel_id)
    novel_dir = _novels_dir() / novel_id
    ckpt_path = novel_dir / "checkpoint.json"
    ckpt: dict[str, Any] = {}
    if ckpt_path.exists():
        try:
            ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        except Exception:
            ckpt = {}

    decisions = ckpt.get("decisions") or []
    writers_room_decisions = [
        d for d in decisions
        if isinstance(d, dict)
        and (
            d.get("agent") in ("LineEditor", "GraphRouter")
            or d.get("step") in ("review_triage", "line_edit", "line_edit_rework", "replan", "replan_rollback")
        )
    ][-20:]

    # 仅返回最近 20 章场记板，避免超长篇（500章）单接口负载过大
    all_handoffs = novel_data.get("chapter_handoffs") or {}
    sorted_h_keys = sorted(
        all_handoffs.keys(),
        key=lambda k: int(k) if str(k).isdigit() else 0,
    )[-20:]
    recent_handoffs = {k: all_handoffs[k] for k in sorted_h_keys}

    return {
        "novel_id": novel_id,
        "title": novel_data.get("title", ""),
        "style_name": novel_data.get("style_name", ""),
        "style_bible": novel_data.get("style_bible") or {},
        "chapter_handoffs": recent_handoffs,
        "beat_registry": novel_data.get("beat_registry") or {},
        "outline_level_issues": (novel_data.get("outline_level_issues") or [])[-30:],
        "replan_counts": ckpt.get("replan_counts") or {},
        "recent_decisions": writers_room_decisions,
    }


def _task_belongs_to_novel(task: Any, novel_id: str) -> bool:
    """校验任务归属，防止通过任意 novel_id 读取其他小说或视频任务数据。"""
    params = getattr(task, "params", None)
    if not isinstance(params, dict):
        return False
    if params.get("novel_id") == novel_id:
        return True
    proj = str(params.get("project_path") or "")
    if proj and Path(proj).name == novel_id:
        return True
    return False


@router.get("/{novel_id}/tasks/{task_id}/events")
async def stream_task_events(novel_id: str, task_id: str):
    """SSE 流式推送章节生成任务进度，消除前端轮询与黑屏等待。"""
    import asyncio
    from fastapi.responses import StreamingResponse

    validate_id(novel_id)
    validate_id(task_id)
    db = get_task_db()

    # 预先同步校验任务存在性与归属，非法访问直接返回标准 HTTP 404
    initial_task = await asyncio.to_thread(db.get_task, task_id)
    if not initial_task or not _task_belongs_to_novel(initial_task, novel_id):
        raise HTTPException(404, f"Task {task_id} not found for novel {novel_id}")

    async def _event_gen():
        last_payload = ""
        idle_ticks = 0
        for _ in range(600):
            task = await asyncio.to_thread(db.get_task, task_id)
            if not task or not _task_belongs_to_novel(task, novel_id):
                yield f"event: error\ndata: {json.dumps({'message': 'Task not found'}, ensure_ascii=False)}\n\n"
                return
            payload_obj = {
                "task_id": task_id,
                "status": task.status.value if hasattr(task.status, "value") else str(task.status),
                "progress": task.progress,
                "progress_msg": task.progress_msg,
                "result": task.result,
                "error": task.error,
            }
            payload = json.dumps(payload_obj, ensure_ascii=False)
            if payload != last_payload:
                yield f"event: progress\ndata: {payload}\n\n"
                last_payload = payload
                idle_ticks = 0
            else:
                idle_ticks += 1
                if idle_ticks >= 15:
                    yield ": keepalive\n\n"
                    idle_ticks = 0
            if payload_obj["status"] in ("completed", "failed", "cancelled"):
                yield f"event: done\ndata: {payload}\n\n"
                return
            await asyncio.sleep(1.0)
        yield f"event: timeout\ndata: {json.dumps({'task_id': task_id, 'message': 'stream timeout'}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.patch("/{novel_id}/chapters/{chapter_num}")
def update_chapter_metadata(novel_id: str, chapter_num: int, req: ChapterMetadataUpdate):
    """Update chapter metadata (title, etc.) without modifying content."""
    validate_id(novel_id)
    novel_dir = _novels_dir() / novel_id
    json_path = novel_dir / "chapters" / f"chapter_{chapter_num:03d}.json"

    if not json_path.exists():
        raise HTTPException(404, f"Chapter {chapter_num} not found")

    from src.novel.storage.file_manager import (
        FileManager,
        _atomic_write_json,
        _get_novel_lock,
    )

    with _get_novel_lock(novel_id):
        data = json.loads(json_path.read_text(encoding="utf-8"))
        if req.title is not None:
            data["title"] = req.title
        _atomic_write_json(json_path, data)

    # Also atomically update outline in novel.json
    if (novel_dir / "novel.json").is_file():
        try:
            fm = FileManager(get_workspace())

            def _update_outline_title(novel_data: dict[str, Any]) -> dict[str, Any]:
                outline = novel_data.get("outline")
                if isinstance(outline, dict):
                    for ch in outline.get("chapters") or []:
                        if isinstance(ch, dict) and ch.get("chapter_number") == chapter_num:
                            if req.title is not None:
                                ch["title"] = req.title
                            break
                return novel_data

            fm.update_novel_atomic(novel_id, _update_outline_title)
        except Exception:
            pass

    return {"success": True, "chapter_number": chapter_num, "title": req.title}


@router.get("/{novel_id}/export")
def export_novel(novel_id: str):
    """Export novel as TXT. Returns file path and text content."""
    validate_id(novel_id)
    _load_novel_json(novel_id)

    from src.novel.pipeline import NovelPipeline

    pipe = NovelPipeline(workspace=get_workspace())
    try:
        output_path = pipe.export_novel(_project_path(novel_id))
    except Exception as exc:
        raise HTTPException(500, f"Export failed: {exc}")

    # Read exported text
    text = ""
    try:
        text = Path(output_path).read_text(encoding="utf-8")
    except Exception:
        pass

    return {
        "path": output_path,
        "text": text,
    }


@router.delete("/{novel_id}", status_code=204)
def delete_novel(novel_id: str):
    """Delete a novel project directory."""
    validate_id(novel_id)
    novel_dir = _novels_dir() / novel_id
    if not novel_dir.exists():
        raise HTTPException(404, f"Novel not found: {novel_id}")

    shutil.rmtree(novel_dir)


# ---------------------------------------------------------------------------
# Chapter Save
# ---------------------------------------------------------------------------

@router.put("/{novel_id}/chapters/{chapter_num}")
def save_chapter(novel_id: str, chapter_num: int, req: ChapterSaveRequest):
    """Save edited chapter text (auto-backs up old version)."""
    validate_id(novel_id)
    _load_novel_json(novel_id)

    if not req.text or not req.text.strip():
        raise HTTPException(400, "text is required")

    from src.novel.pipeline import NovelPipeline

    pipe = NovelPipeline(workspace=get_workspace())
    try:
        result = pipe.save_edited_chapter(
            _project_path(novel_id), chapter_num, req.text
        )
    except Exception as exc:
        raise HTTPException(500, f"Save failed: {exc}")

    return result


# ---------------------------------------------------------------------------
# Chapter Proofread
# ---------------------------------------------------------------------------

@router.post("/{novel_id}/chapters/{chapter_num}/proofread")
def proofread_chapter(novel_id: str, chapter_num: int, request: Request):
    """AI proofread a chapter. Returns list of issues."""
    validate_id(novel_id)
    _load_novel_json(novel_id)

    from src.novel.pipeline import NovelPipeline

    with request_api_keys(request):
        pipe = NovelPipeline(workspace=get_workspace())
        try:
            issues = pipe.proofread_chapter(_project_path(novel_id), chapter_num)
        except Exception as exc:
            raise HTTPException(500, f"Proofread failed: {exc}")

    return {"issues": issues, "count": len(issues)}


# ---------------------------------------------------------------------------
# Apply Proofread Fixes
# ---------------------------------------------------------------------------

@router.post("/{novel_id}/chapters/{chapter_num}/apply-fixes")
def apply_proofread_fixes(
    novel_id: str, chapter_num: int, req: ApplyFixesRequest
):
    """Apply selected proofread fixes to chapter text."""
    validate_id(novel_id)
    _load_novel_json(novel_id)

    if not req.text or not req.text.strip():
        raise HTTPException(400, "text is required")
    if not req.issues:
        raise HTTPException(400, "issues list is required")
    if not req.selected_indices:
        raise HTTPException(400, "selected_indices is required")

    from src.novel.pipeline import NovelPipeline

    pipe = NovelPipeline(workspace=get_workspace())
    try:
        fixed_text, failures = pipe.apply_proofreading_fixes(
            _project_path(novel_id),
            chapter_num,
            req.text,
            req.issues,
            req.selected_indices,
        )
    except Exception as exc:
        raise HTTPException(500, f"Apply fixes failed: {exc}")

    applied = len(req.selected_indices) - len(failures)
    return {
        "text": fixed_text,
        "applied": applied,
        "total": len(req.selected_indices),
        "failures": failures,
    }


# ---------------------------------------------------------------------------
# Polish Diff
# ---------------------------------------------------------------------------

@router.get("/{novel_id}/chapters/{chapter_num}/polish-diff")
def get_polish_diff(novel_id: str, chapter_num: int):
    """Get before/after text for a polished chapter."""
    validate_id(novel_id)
    _load_novel_json(novel_id)

    from src.novel.storage.file_manager import FileManager

    fm = FileManager(get_workspace())

    revisions = fm.list_chapter_revisions(novel_id, chapter_num)
    if not revisions:
        raise HTTPException(404, f"Chapter {chapter_num} has no revision history")

    latest_rev = max(revisions)
    original_text = fm.load_chapter_revision(novel_id, chapter_num, latest_rev) or ""
    polished_text = fm.load_chapter_text(novel_id, chapter_num) or ""

    return {
        "original_text": original_text,
        "polished_text": polished_text,
        "revision": latest_rev,
        "original_chars": len(original_text),
        "polished_chars": len(polished_text),
    }


# ---------------------------------------------------------------------------
# Inline Passage AI Rewriter (Sync + SSE Streaming)
# ---------------------------------------------------------------------------


def _load_chapter_for_inline_rewrite(
    novel_id: str, chapter_num: int
) -> tuple[dict[str, Any], str]:
    """Validate novel + chapter existence and return ``(novel_data, chapter_text)``."""
    validate_id(novel_id)
    if chapter_num < 1:
        raise HTTPException(400, "chapter_num must be >= 1")
    novel_data = _load_novel_json(novel_id)

    from src.novel.storage.file_manager import FileManager

    fm = FileManager(get_workspace())
    ch_data = fm.load_chapter(novel_id, chapter_num)
    if ch_data is None:
        ch_text = fm.load_chapter_text(novel_id, chapter_num)
        if ch_text is None:
            raise HTTPException(404, f"Chapter {chapter_num} not found")
        return novel_data, ch_text

    text = ch_data.get("full_text", "") or fm.load_chapter_text(novel_id, chapter_num) or ""
    return novel_data, text


@router.post("/{novel_id}/chapters/{chapter_num}/inline-rewrite")
def inline_rewrite_chapter_passage(
    novel_id: str,
    chapter_num: int,
    req: InlineRewriteRequest,
    request: Request,
):
    """Synchronously rewrite a selected passage within a chapter."""
    from src.novel.services.inline_rewriter import (
        inline_rewrite_passage,
        validate_inline_rewrite_input,
    )

    novel_data, chapter_text = _load_chapter_for_inline_rewrite(novel_id, chapter_num)

    try:
        validate_inline_rewrite_input(req.selected_text, req.mode, req.instruction)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    with request_api_keys(request):
        return inline_rewrite_passage(
            req.selected_text,
            mode=req.mode,
            instruction=req.instruction,
            before_context=req.before_context,
            after_context=req.after_context,
            chapter_text=chapter_text if (not req.before_context and not req.after_context) else "",
            genre=str(novel_data.get("genre") or ""),
            style_name=str(novel_data.get("style_name") or ""),
        )


@router.post("/{novel_id}/chapters/{chapter_num}/inline-rewrite/stream")
async def stream_inline_rewrite_chapter_passage(
    novel_id: str,
    chapter_num: int,
    req: InlineRewriteRequest,
    request: Request,
):
    """SSE stream an inline passage rewrite (meta -> chunk* -> done)."""
    import asyncio
    import threading
    from fastapi.responses import StreamingResponse

    from src.novel.services.inline_rewriter import (
        stream_inline_rewrite_passage,
        validate_inline_rewrite_input,
    )
    from src.utils.api_keys import clear_thread_keys, set_thread_keys

    novel_data, chapter_text = _load_chapter_for_inline_rewrite(novel_id, chapter_num)

    try:
        validate_inline_rewrite_input(req.selected_text, req.mode, req.instruction)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    keys = extract_api_keys(request)
    genre = str(novel_data.get("genre") or "")
    style_name = str(novel_data.get("style_name") or "")
    ctx_chapter = (
        chapter_text if (not req.before_context and not req.after_context) else ""
    )

    async def _event_gen():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        stop_event = threading.Event()

        def _safe_enqueue(item: dict[str, Any] | None) -> None:
            if item is not None and stop_event.is_set():
                return
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                pass

        def _worker() -> None:
            if keys:
                set_thread_keys(keys)
            try:
                for ev in stream_inline_rewrite_passage(
                    req.selected_text,
                    mode=req.mode,
                    instruction=req.instruction,
                    before_context=req.before_context,
                    after_context=req.after_context,
                    chapter_text=ctx_chapter,
                    genre=genre,
                    style_name=style_name,
                ):
                    if stop_event.is_set():
                        break
                    _safe_enqueue(ev)
            except Exception as exc:
                _safe_enqueue(
                    {"event": "error", "data": {"error": str(exc), "message": str(exc)}}
                )
            finally:
                clear_thread_keys()
                _safe_enqueue(None)

        worker_task = asyncio.create_task(asyncio.to_thread(_worker))
        idle_ticks = 0
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        break
                    idle_ticks += 1
                    if idle_ticks >= 15:
                        yield ": keepalive\n\n"
                        idle_ticks = 0
                    continue
                idle_ticks = 0
                if item is None:
                    break
                ev_name = str(item.get("event") or "message")
                payload = json.dumps(item.get("data", {}), ensure_ascii=False)
                yield f"event: {ev_name}\ndata: {payload}\n\n"
        finally:
            stop_event.set()
            try:
                await asyncio.wait_for(asyncio.shield(worker_task), timeout=2.0)
            except (asyncio.TimeoutError, Exception):
                pass

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Novel Settings CRUD
# ---------------------------------------------------------------------------

_VALID_CHARACTER_STATUSES: frozenset[str] = frozenset(
    {"active", "retired", "deceased", "absent"}
)
_CHARACTER_STATUS_ALIASES: dict[str, str] = {
    "active": "active",
    "活跃": "active",
    "在场": "active",
    "存活": "active",
    "inactive": "retired",
    "retired": "retired",
    "不活跃": "retired",
    "退场": "retired",
    "隐退": "retired",
    "下线": "retired",
    "deceased": "deceased",
    "dead": "deceased",
    "死亡": "deceased",
    "已故": "deceased",
    "阵亡": "deceased",
    "absent": "absent",
    "missing": "absent",
    "缺席": "absent",
    "失踪": "absent",
    "暂离": "absent",
    "": "active",
}

_VALID_CHAPTER_MOODS: frozenset[str] = frozenset(
    {"蓄力", "小爽", "大爽", "过渡", "虐心", "反转", "日常"}
)
_CHAPTER_MOOD_ALIASES: dict[str, str] = {
    "蓄力": "蓄力",
    "铺垫": "蓄力",
    "小爽": "小爽",
    "小高潮": "小爽",
    "大爽": "大爽",
    "高潮": "大爽",
    "大高潮": "大爽",
    "爆发": "大爽",
    "过渡": "过渡",
    "虐心": "虐心",
    "低谷": "虐心",
    "反转": "反转",
    "转折": "反转",
    "日常": "日常",
    "平稳": "日常",
    "": "蓄力",
}

_VALID_CHAPTER_TYPES: frozenset[str] = frozenset(
    {"setup", "buildup", "climax", "resolution", "interlude"}
)


def _normalize_world_setting_payload(raw_ws: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize incoming ``world_setting`` partial update payload."""
    ws = dict(raw_ws)
    if "rules" in ws and ws["rules"] is not None and not isinstance(ws["rules"], list):
        raise HTTPException(422, "world_setting.rules must be a list")
    if "terms" in ws and ws["terms"] is not None and not isinstance(ws["terms"], dict):
        raise HTTPException(422, "world_setting.terms must be an object")

    if "power_system" in ws:
        ps = ws["power_system"]
        if ps is None:
            ws["power_system"] = None
        elif not isinstance(ps, dict):
            raise HTTPException(
                422, "world_setting.power_system must be an object or null"
            )
        else:
            raw_name = ps.get("name")
            if raw_name is not None and not isinstance(raw_name, str):
                raise HTTPException(
                    422, "world_setting.power_system.name must be a string"
                )
            raw_levels = ps.get("levels")
            if raw_levels is not None and not isinstance(raw_levels, list):
                raise HTTPException(
                    422, "world_setting.power_system.levels must be a list"
                )
            clean_name = (raw_name or "").strip()
            extra_non_empty = any(
                bool(v) for k, v in ps.items() if k not in ("name", "levels")
            )
            if not clean_name and not raw_levels and not extra_non_empty:
                ws["power_system"] = None
            else:
                if isinstance(raw_levels, list):
                    for idx, lvl in enumerate(raw_levels):
                        if not isinstance(lvl, dict):
                            raise HTTPException(
                                422,
                                f"world_setting.power_system.levels[{idx}] must be an object",
                            )
                normalized_ps = dict(ps)
                if raw_name is not None:
                    normalized_ps["name"] = clean_name
                ws["power_system"] = normalized_ps

    return ws


def _normalize_characters_payload(raw_chars: list[Any]) -> list[dict[str, Any]]:
    """Validate and normalize incoming ``characters`` list."""
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_chars):
        if not isinstance(item, dict):
            raise HTTPException(422, f"characters[{idx}] must be an object")
        char = dict(item)

        if "status" in char and char["status"] is not None:
            if not isinstance(char["status"], str):
                raise HTTPException(422, f"characters[{idx}].status must be a string")
            raw_status = char["status"].strip()
            mapped_status = _CHARACTER_STATUS_ALIASES.get(
                raw_status, _CHARACTER_STATUS_ALIASES.get(raw_status.lower())
            )
            if mapped_status is None:
                raise HTTPException(
                    422,
                    f"characters[{idx}].status invalid: {raw_status!r}; "
                    f"expected one of {sorted(_VALID_CHARACTER_STATUSES)}",
                )
            char["status"] = mapped_status

        if "age" in char and char["age"] is not None:
            if (
                isinstance(char["age"], bool)
                or not isinstance(char["age"], int)
                or char["age"] < 0
            ):
                raise HTTPException(
                    422, f"characters[{idx}].age must be a non-negative integer"
                )

        if "gender" in char and char["gender"] is not None:
            if not isinstance(char["gender"], str):
                raise HTTPException(422, f"characters[{idx}].gender must be a string")

        normalized.append(char)
    return normalized


def _normalize_outline_payload(raw_outline: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize incoming ``outline`` partial update payload."""
    outline = dict(raw_outline)
    if (
        "main_storyline" in outline
        and outline["main_storyline"] is not None
        and not isinstance(outline["main_storyline"], dict)
    ):
        raise HTTPException(422, "outline.main_storyline must be an object")

    if "chapters" in outline and outline["chapters"] is not None:
        if not isinstance(outline["chapters"], list):
            raise HTTPException(422, "outline.chapters must be a list")
        normalized_chapters: list[dict[str, Any]] = []
        for idx, item in enumerate(outline["chapters"]):
            if not isinstance(item, dict):
                raise HTTPException(422, f"outline.chapters[{idx}] must be an object")
            ch = dict(item)

            if "chapter_number" in ch and ch["chapter_number"] is not None:
                if (
                    isinstance(ch["chapter_number"], bool)
                    or not isinstance(ch["chapter_number"], int)
                    or ch["chapter_number"] < 1
                ):
                    raise HTTPException(
                        422,
                        f"outline.chapters[{idx}].chapter_number must be an integer >= 1",
                    )

            if "mood" in ch and ch["mood"] is not None:
                if not isinstance(ch["mood"], str):
                    raise HTTPException(
                        422, f"outline.chapters[{idx}].mood must be a string"
                    )
                raw_mood = ch["mood"].strip()
                mapped_mood = _CHAPTER_MOOD_ALIASES.get(raw_mood)
                if mapped_mood is None:
                    raise HTTPException(
                        422,
                        f"outline.chapters[{idx}].mood invalid: {raw_mood!r}; "
                        f"expected one of {sorted(_VALID_CHAPTER_MOODS)}",
                    )
                ch["mood"] = mapped_mood

            if "chapter_type" in ch and ch["chapter_type"] is not None:
                if (
                    not isinstance(ch["chapter_type"], str)
                    or ch["chapter_type"].strip() not in _VALID_CHAPTER_TYPES
                ):
                    raise HTTPException(
                        422,
                        f"outline.chapters[{idx}].chapter_type invalid: {ch['chapter_type']!r}; "
                        f"expected one of {sorted(_VALID_CHAPTER_TYPES)}",
                    )
                ch["chapter_type"] = ch["chapter_type"].strip()

            normalized_chapters.append(ch)
        outline["chapters"] = normalized_chapters

    return outline


@router.get("/{novel_id}/settings")
def get_novel_settings(novel_id: str):
    """Load all editable settings (full world_setting, characters, and full outline)."""
    validate_id(novel_id)
    data = _load_novel_json(novel_id)

    raw_ws = data.get("world_setting")
    world_setting = dict(raw_ws) if isinstance(raw_ws, dict) else {}
    characters = data.get("characters") or []
    raw_outline = data.get("outline")
    outline = dict(raw_outline) if isinstance(raw_outline, dict) else {}
    outline.setdefault("main_storyline", {})
    outline.setdefault("chapters", [])

    return {
        "world_setting": world_setting,
        "characters": characters,
        "outline": outline,
    }


@router.put("/{novel_id}/settings")
def save_novel_settings(novel_id: str, req: SettingsSaveRequest):
    """Save settings changes (world_setting, characters, outline).

    Validates and normalizes enum/nested fields (empty ``power_system`` → ``None``,
    legacy ``character.status`` and ``chapter.mood`` aliases → canonical model
    literals, HTTP 422 on malformed types).
    Top-level keys of ``world_setting`` and ``outline`` are merged with existing
    data so fields not edited by the Web form (e.g. ``outline.template``,
    ``outline.acts``, ``outline.volumes``, ``world_setting.factions``) are never lost.
    Creates a locked backup and writes atomically via FileManager.
    """
    _ensure_novel_exists(novel_id)

    normalized_ws = (
        _normalize_world_setting_payload(req.world_setting)
        if req.world_setting is not None
        else None
    )
    normalized_chars = (
        _normalize_characters_payload(req.characters)
        if req.characters is not None
        else None
    )
    normalized_outline = (
        _normalize_outline_payload(req.outline)
        if req.outline is not None
        else None
    )

    from datetime import datetime
    from src.novel.storage.file_manager import FileManager

    fm = FileManager(get_workspace())
    fm.save_backup(novel_id)

    updated_fields: list[str] = []

    def _merge_settings(data: dict[str, Any]) -> dict[str, Any]:
        if normalized_ws is not None:
            existing_ws = data.get("world_setting")
            base_ws = existing_ws if isinstance(existing_ws, dict) else {}
            data["world_setting"] = {**base_ws, **normalized_ws}
            updated_fields.append("world_setting")

        if normalized_chars is not None:
            data["characters"] = normalized_chars
            updated_fields.append("characters")

        if normalized_outline is not None:
            existing_outline = data.get("outline")
            base_outline = existing_outline if isinstance(existing_outline, dict) else {}
            data["outline"] = {**base_outline, **normalized_outline}
            updated_fields.append("outline")

        data["updated_at"] = datetime.now().isoformat()
        return data

    fm.update_novel_atomic(novel_id, _merge_settings)

    return {
        "saved": True,
        "updated_fields": updated_fields,
    }


# ---------------------------------------------------------------------------
# Setting Impact Analysis
# ---------------------------------------------------------------------------

@router.post("/{novel_id}/settings/analyze-impact")
def analyze_setting_impact(
    novel_id: str, req: SettingImpactRequest, request: Request
):
    """Analyze impact of setting changes on existing chapters."""
    validate_id(novel_id)
    _load_novel_json(novel_id)

    modified_field = (req.modified_field or req.setting_type or "").strip()
    valid_fields = ("world_setting", "characters", "outline")
    if modified_field not in valid_fields:
        raise HTTPException(
            400, f"modified_field must be one of {valid_fields}"
        )

    new_value_json = json.dumps(req.new_value, ensure_ascii=False, indent=2)

    from src.novel.pipeline import NovelPipeline

    with request_api_keys(request):
        pipe = NovelPipeline(workspace=get_workspace())
        try:
            impact = pipe.analyze_setting_impact(
                _project_path(novel_id), modified_field, new_value_json
            )
        except Exception as exc:
            raise HTTPException(500, f"Impact analysis failed: {exc}")

    if "error" in impact:
        raise HTTPException(500, impact["error"])

    return impact


@router.post("/{novel_id}/settings/rewrite-affected", status_code=201)
def rewrite_affected_chapters(
    novel_id: str, req: RewriteAffectedRequest, request: Request
):
    """Rewrite chapters affected by setting changes. Submits to task queue."""
    validate_id(novel_id)
    _load_novel_json(novel_id)

    if req.impact is not None:
        impact_payload = dict(req.impact)
    else:
        raw_flat = req.model_dump(exclude_none=True)
        raw_flat.pop("impact", None)
        impact_payload = raw_flat

    affected = impact_payload.get("affected_chapters") or []
    if not affected:
        raise HTTPException(400, "No affected chapters to rewrite")

    with request_api_keys(request) as keys:
        task_id = submit_to_queue(
            "novel_rewrite_affected",
            {
                "workspace": get_workspace(),
                "project_path": _project_path(novel_id),
                "impact": impact_payload,
            },
            keys=keys,
        )
    return {"task_id": task_id}
