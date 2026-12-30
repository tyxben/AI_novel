"""SSE Streaming Single-Chapter Generation Endpoint (v5.0)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.api.helpers import extract_api_keys, get_workspace, validate_id
from src.novel.services import stream_chapter_writer as _stream_writer_mod
from src.novel.services.stream_chapter_writer import stream_generate_chapter
from src.utils.api_keys import clear_thread_keys, get_thread_keys, set_thread_keys

log = logging.getLogger("api.stream_chapter")

router = APIRouter(prefix="/api/novels", tags=["novels"])

_ORIG_STREAM_GENERATE_CHAPTER = stream_generate_chapter
_SECRET_REDACT_RE = re.compile(
    r"(?:sk-[a-zA-Z0-9_\-]{12,}|AIza[0-9A-Za-z_\-]{20,}|Bearer\s+[a-zA-Z0-9._\-]{12,})"
)


class StreamGenerateChapterRequest(BaseModel):
    """Request payload for live streaming single-chapter generation."""

    chapter_number: Optional[int] = Field(None, ge=1, le=10000)
    budget_mode: bool = False
    guidance: str = Field("", max_length=1000)


def _safe_error_message(exc: Exception) -> str:
    raw = str(exc or "").strip() or exc.__class__.__name__
    single_line = re.sub(r"\s+", " ", raw)
    return _SECRET_REDACT_RE.sub("[REDACTED]", single_line)[:240]


def _resolve_generator_fn():
    if stream_generate_chapter is not _ORIG_STREAM_GENERATE_CHAPTER:
        return stream_generate_chapter
    return _stream_writer_mod.stream_generate_chapter


@router.post("/{novel_id}/chapters/generate/stream")
async def stream_generate_chapter_endpoint(
    novel_id: str,
    request: Request,
    req: StreamGenerateChapterRequest = Body(
        default_factory=StreamGenerateChapterRequest
    ),
):
    """Stream single-chapter Writers' Room generation over Server-Sent Events.

    Emits structured SSE frames across ``meta``, ``stage``, ``chunk``,
    ``draft_replace``, ``done``, ``cancelled``, and ``error`` events.
    """
    validate_id(novel_id)

    workspace = get_workspace()
    novel_dir = Path(workspace) / "novels" / novel_id
    if not novel_dir.is_dir() or not (novel_dir / "novel.json").is_file():
        raise HTTPException(404, f"Novel not found: {novel_id}")

    keys = extract_api_keys(request)
    project_path = str(novel_dir)
    gen_fn = _resolve_generator_fn()

    async def _event_gen():
        loop = asyncio.get_running_loop()
        event_queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        cancel_event = threading.Event()

        def _safe_enqueue(item: tuple[str, dict[str, Any]] | None) -> None:
            if item is not None and cancel_event.is_set() and item[0] != "cancelled":
                return
            try:
                loop.call_soon_threadsafe(event_queue.put_nowait, item)
            except RuntimeError:
                pass

        def _worker() -> None:
            prev_keys = get_thread_keys()
            if keys:
                set_thread_keys(keys)
            try:
                for event_name, payload in gen_fn(
                    project_path,
                    chapter_number=req.chapter_number,
                    budget_mode=req.budget_mode,
                    guidance=req.guidance,
                    cancel_event=cancel_event,
                    workspace=workspace,
                ):
                    if cancel_event.is_set() and event_name != "cancelled":
                        break
                    _safe_enqueue((str(event_name), payload))
            except Exception as exc:
                log.warning(
                    "stream_generate_chapter_endpoint worker error (novel=%s): %s",
                    novel_id,
                    exc,
                )
                safe_msg = _safe_error_message(exc)
                _safe_enqueue(("error", {"error": safe_msg, "message": safe_msg}))
            finally:
                if prev_keys:
                    set_thread_keys(prev_keys)
                else:
                    clear_thread_keys()
                _safe_enqueue(None)

        worker_task = asyncio.create_task(asyncio.to_thread(_worker))
        idle_ticks = 0
        try:
            while True:
                try:
                    item = await asyncio.wait_for(event_queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        cancel_event.set()
                        break
                    idle_ticks += 1
                    if idle_ticks >= 30:  # ~15s keepalive
                        yield ": keepalive\n\n"
                        idle_ticks = 0
                    continue

                idle_ticks = 0
                if item is None:
                    break

                ev_name, data_obj = item
                payload_str = json.dumps(data_obj, ensure_ascii=False)
                yield f"event: {ev_name}\ndata: {payload_str}\n\n"
        finally:
            cancel_event.set()
            try:
                await asyncio.wait_for(asyncio.shield(worker_task), timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                pass

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


__all__ = ["StreamGenerateChapterRequest", "router"]
