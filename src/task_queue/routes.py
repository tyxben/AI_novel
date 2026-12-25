"""Shared FastAPI task queue routes — used by both ``src/api/app.py`` and ``src/task_queue/server.py``.

消除两套入口复制粘贴 50 行任务 CRUD 端点的历史重复。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .models import TaskStatus, TaskType
from .workers import run_task

_SSE_POLL_INTERVAL = 0.35
_SSE_HEARTBEAT_INTERVAL = 15.0
_TERMINAL_STATUS_VALUES = frozenset(
    {
        TaskStatus.completed.value,
        TaskStatus.failed.value,
        TaskStatus.cancelled.value,
    }
)


def _is_terminal_status(status: Any) -> bool:
    val = status.value if hasattr(status, "value") else str(status)
    return val in _TERMINAL_STATUS_VALUES


def _serialize_task_payload(task: Any) -> str:
    try:
        data = task.model_dump(mode="json")
    except TypeError:
        data = task.model_dump()
    return json.dumps(data, ensure_ascii=False, default=str)


class SubmitRequest(BaseModel):
    task_type: TaskType
    params: dict = {}


def register_task_routes(
    app: FastAPI,
    *,
    get_db: Callable[[], Any],
    get_executor: Callable[[], Any],
    get_runner: Callable[[], Any] | None = None,
) -> None:
    """Register unified task queue CRUD + health endpoints on *app*."""

    @app.post("/api/tasks", status_code=201, tags=["tasks"])
    def submit_task(req: SubmitRequest):
        db = get_db()
        executor = get_executor()
        runner = get_runner() if get_runner is not None else run_task
        # Strip _keys from persisted params — only pass to worker in memory
        persist_params = {k: v for k, v in req.params.items() if k != "_keys"}
        task = db.create_task(req.task_type, persist_params)
        executor.submit(runner, task.task_id, task.task_type, dict(req.params), db)
        return {"task_id": task.task_id}

    @app.get("/api/tasks", tags=["tasks"])
    def list_tasks(limit: int = 50):
        db = get_db()
        limit = max(1, min(limit, 200))
        tasks = db.list_tasks(limit=limit)
        return [t.model_dump() for t in tasks]

    @app.get("/api/tasks/{task_id}", tags=["tasks"])
    def get_task(task_id: str):
        db = get_db()
        task = db.get_task(task_id)
        if not task:
            raise HTTPException(404, "Task not found")
        return task.model_dump()

    @app.get("/api/tasks/{task_id}/stream", tags=["tasks"])
    async def stream_task_progress(task_id: str, request: Request):
        db = get_db()
        initial_task = db.get_task(task_id)
        if not initial_task:
            raise HTTPException(404, "Task not found")

        async def event_generator():
            initial_payload = _serialize_task_payload(initial_task)
            if _is_terminal_status(initial_task.status):
                yield f"event: done\ndata: {initial_payload}\n\n"
                return

            yield f"event: progress\ndata: {initial_payload}\n\n"
            last_sig = (
                initial_task.status,
                initial_task.progress,
                initial_task.progress_msg,
                initial_task.error,
                initial_task.result is not None,
            )
            last_emit_at = time.monotonic()

            while True:
                await asyncio.sleep(_SSE_POLL_INTERVAL)
                if await request.is_disconnected():
                    break

                cur = db.get_task(task_id)
                if cur is None:
                    yield 'event: error\ndata: {"error": "Task deleted"}\n\n'
                    break

                sig = (
                    cur.status,
                    cur.progress,
                    cur.progress_msg,
                    cur.error,
                    cur.result is not None,
                )
                now = time.monotonic()
                if sig != last_sig:
                    last_sig = sig
                    last_emit_at = now
                    cur_payload = _serialize_task_payload(cur)
                    if _is_terminal_status(cur.status):
                        yield f"event: done\ndata: {cur_payload}\n\n"
                        break
                    yield f"event: progress\ndata: {cur_payload}\n\n"
                elif now - last_emit_at >= _SSE_HEARTBEAT_INTERVAL:
                    last_emit_at = now
                    yield ": keepalive\n\n"

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/tasks/{task_id}/cancel", tags=["tasks"])
    def cancel_task(task_id: str):
        db = get_db()
        task = db.get_task(task_id)
        if not task:
            raise HTTPException(404, "Task not found")
        if task.status in (TaskStatus.completed, TaskStatus.failed, TaskStatus.cancelled):
            return {"msg": "Task already finished"}
        db.update_status(task_id, TaskStatus.cancelled)
        return {"msg": "Cancelled"}

    @app.delete("/api/tasks/{task_id}", status_code=204, tags=["tasks"])
    def delete_task(task_id: str):
        db = get_db()
        if not db.delete_task(task_id):
            raise HTTPException(404, "Task not found")

    @app.get("/api/health", tags=["system"])
    def health():
        return {"status": "ok"}


__all__ = ["SubmitRequest", "register_task_routes"]
