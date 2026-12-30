"""Main FastAPI application — unified REST API for the Next.js frontend.

Mounts all route modules and includes the task queue server routes.
Serves on port 8000. Run with: python -m src.api.app
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

# Load .env file for API keys
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.task_queue.db import TaskDB
from src.task_queue.routes import register_task_routes
from src.task_queue.workers import run_task
from src.api.helpers import configure_task_queue

MAX_WORKERS = int(os.environ.get("TASK_QUEUE_WORKERS", "3"))


# ---------------------------------------------------------------------------
# Task queue shared instances
# ---------------------------------------------------------------------------

db = TaskDB()
executor = ThreadPoolExecutor(max_workers=MAX_WORKERS)


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    from src.api.helpers import _task_db
    # Only set defaults if not already configured (e.g. by tests)
    if _task_db is None:
        configure_task_queue(db, executor)
    yield
    executor.shutdown(wait=False)


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def create_app() -> FastAPI:
    """Build and return the FastAPI application."""
    app = FastAPI(
        title="AI Creative Workshop API",
        description="Unified REST API for novel, video, and PPT creation",
        version="1.0.0",
        lifespan=lifespan,
    )

    # ---- CORS (allow Next.js dev server) ----
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ---- Shared task queue routes (single source of truth in src/task_queue/routes.py) ----
    from src.api import helpers as _h

    register_task_routes(
        app,
        get_db=lambda: _h._task_db,
        get_executor=lambda: _h._task_executor,
        get_runner=lambda: run_task,
    )

    # ---- Include domain routers ----
    from src.api.novel_routes import router as novel_router
    from src.api.asset_bible_routes import router as asset_bible_router
    from src.api.audio_drama_routes import router as audio_drama_router
    from src.api.storyboard_routes import router as storyboard_router
    from src.api.video_routes import router as video_router
    from src.api.ppt_routes import router as ppt_router
    from src.api.project_routes import router as project_router
    from src.api.settings_routes import router as settings_router
    from src.api.prompts_routes import router as prompts_router
    from src.api.narrative_routes import router as narrative_router
    from src.api.editorial_routes import router as editorial_router
    from src.api.analytics_routes import router as analytics_router
    from src.api.publishing_routes import router as publishing_router
    from src.api.stream_chapter_routes import router as stream_chapter_router
    from src.api.style_bible_routes import router as style_bible_router
    from src.api.volume_routes import router as volume_router

    app.include_router(novel_router)
    app.include_router(asset_bible_router)
    app.include_router(audio_drama_router)
    app.include_router(storyboard_router)
    app.include_router(video_router)
    app.include_router(ppt_router)
    app.include_router(project_router)
    app.include_router(settings_router)
    app.include_router(prompts_router)
    app.include_router(narrative_router)
    app.include_router(editorial_router)
    app.include_router(analytics_router)
    app.include_router(publishing_router)
    app.include_router(stream_chapter_router)
    app.include_router(style_bible_router)
    app.include_router(volume_router)

    return app


# ---------------------------------------------------------------------------
# Singleton app instance
# ---------------------------------------------------------------------------

app = create_app()


# ---------------------------------------------------------------------------
# Entry point: python -m src.api.app
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("API_HOST", "127.0.0.1")
    port = int(os.environ.get("API_PORT", "8000"))
    uvicorn.run(app, host=host, port=port, log_level="info")
