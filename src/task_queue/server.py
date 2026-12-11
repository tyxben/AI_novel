"""Task queue server — runs as independent process."""
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .db import TaskDB
from .routes import SubmitRequest, register_task_routes
from .workers import run_task

MAX_WORKERS = int(os.environ.get("TASK_QUEUE_WORKERS", "3"))

db = TaskDB()
executor = ThreadPoolExecutor(max_workers=MAX_WORKERS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    executor.shutdown(wait=False)


app = FastAPI(title="Task Queue Server", lifespan=lifespan)

# Shared task CRUD + health routes (single source of truth)
register_task_routes(
    app,
    get_db=lambda: db,
    get_executor=lambda: executor,
    get_runner=lambda: run_task,
)


# Entry point: python -m src.task_queue.server
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8632, log_level="info")
