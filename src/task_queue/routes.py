"""Shared FastAPI task queue routes — used by both ``src/api/app.py`` and ``src/task_queue/server.py``.

消除两套入口复制粘贴 50 行任务 CRUD 端点的历史重复。
"""

from __future__ import annotations

from typing import Any, Callable

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .models import TaskStatus, TaskType
from .workers import run_task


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
