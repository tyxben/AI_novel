"""Shared helpers for API routes."""

from __future__ import annotations

from contextlib import contextmanager
import os
import re

from fastapi import HTTPException, Request

# ---------------------------------------------------------------------------
# Workspace
# ---------------------------------------------------------------------------

_WORKSPACE = os.environ.get("API_WORKSPACE", "workspace")


def get_workspace() -> str:
    """Return the workspace root directory."""
    return _WORKSPACE


def set_workspace(path: str) -> None:
    """Override the workspace root (used in tests)."""
    global _WORKSPACE
    _WORKSPACE = path


# ---------------------------------------------------------------------------
# ID validation (prevent path traversal)
# ---------------------------------------------------------------------------

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_\-]+$")


def validate_id(value: str) -> str:
    """Validate that a project/novel ID is safe (no path traversal).

    Raises HTTPException 400 if invalid. Returns the value unchanged.
    """
    if not value or not _SAFE_ID_RE.match(value):
        raise HTTPException(400, f"Invalid ID: {value!r}")
    return value


# ---------------------------------------------------------------------------
# Task queue integration
# ---------------------------------------------------------------------------

# These are set at app startup by app.py
_task_db = None
_task_executor = None


def configure_task_queue(db, executor):
    """Called once at app startup to inject task queue dependencies."""
    global _task_db, _task_executor
    _task_db = db
    _task_executor = executor


def get_task_db():
    """Return configured TaskDB instance or raise 503."""
    if _task_db is None:
        raise HTTPException(503, "Task queue not initialized")
    return _task_db


ALLOWED_API_KEY_ENVS: frozenset[str] = frozenset({
    "KIMI_CODING_API_KEY",
    "MOONSHOT_API_KEY",
    "MINIMAX_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "SILICONFLOW_API_KEY",
    "DASHSCOPE_API_KEY",
    "ZHIPU_API_KEY",
    "TOGETHER_API_KEY",
    "KLING_API_KEY",
    "JIMENG_API_KEY",
    "SEEDANCE_API_KEY",
})


def extract_api_keys(request) -> dict:
    """Extract API keys from request headers (X-Api-Keys JSON header).

    The frontend stores keys in localStorage and sends them as a JSON-encoded
    header. The worker exposes them via a thread-local overlay
    (src.utils.api_keys) during execution — os.environ is never mutated.
    """
    raw = request.headers.get("x-api-keys", "")
    if not raw:
        return {}
    try:
        import json
        keys = json.loads(raw)
        if isinstance(keys, dict):
            return {
                k: v for k, v in keys.items()
                if k in ALLOWED_API_KEY_ENVS and v
            }
        return {}
    except Exception:
        return {}


@contextmanager
def request_api_keys(request: Request):
    """Context manager exposing ``X-Api-Keys`` on the current thread-local overlay.

    Always restores prior thread keys (or clears them) in ``finally:``.
    """
    from src.utils.api_keys import clear_thread_keys, get_thread_keys, set_thread_keys

    prev_keys = get_thread_keys()
    keys = extract_api_keys(request)
    if keys:
        set_thread_keys(keys)
    try:
        yield keys
    finally:
        if prev_keys:
            set_thread_keys(prev_keys)
        else:
            clear_thread_keys()


def submit_to_queue(task_type: str, params: dict, keys: dict | None = None) -> str:
    """Create a task record and submit it to the thread pool.

    Returns the task_id string.
    """
    from src.task_queue.models import TaskType
    from src.task_queue.workers import run_task

    if _task_db is None or _task_executor is None:
        raise HTTPException(503, "Task queue not initialized")

    # Inject API keys for the worker (stripped from DB persistence by workers.py)
    worker_params = dict(params)
    if keys:
        worker_params["_keys"] = keys

    tt = TaskType(task_type)
    # Persist params without keys
    task = _task_db.create_task(tt, params)
    _task_executor.submit(run_task, task.task_id, task.task_type, worker_params, _task_db)
    return task.task_id
