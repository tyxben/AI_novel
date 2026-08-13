"""线程本地 API key 覆盖层。

任务队列 worker（src/task_queue/workers.py）收到前端经 X-Api-Keys 头传来的
用户 key 后，不再写入进程级 os.environ（MAX_WORKERS>1 时并发任务会互相覆盖 /
串号），而是写入当前线程的 thread-local 存储。各后端读取 key 时优先查覆盖层，
未设置时回落到 os.environ，行为与原来一致。

限制：覆盖层只在使用它的线程内可见。若流水线内部另起线程（如 PPT 并行生图），
子线程读不到覆盖层，会回落到 os.environ / config 中的 key。
"""

from __future__ import annotations

import os
import threading

_local = threading.local()


def set_thread_keys(keys: dict[str, str]) -> None:
    """为当前线程设置 API key 覆盖（任务执行期间有效）。"""
    _local.keys = dict(keys)


def clear_thread_keys() -> None:
    """清除当前线程的 API key 覆盖（任务结束必须调用，线程池会复用线程）。"""
    _local.keys = None


def get_thread_keys() -> dict[str, str]:
    """返回当前线程的 API key 覆盖（无覆盖时返回空 dict）。"""
    keys = getattr(_local, "keys", None)
    return dict(keys) if keys else {}


def get_api_key(name: str, default: str | None = None) -> str | None:
    """读取 API key：优先线程本地覆盖层，其次 os.environ。"""
    keys = getattr(_local, "keys", None)
    if keys:
        val = keys.get(name)
        if val:
            return val
    return os.environ.get(name, default)
