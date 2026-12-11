"""ChapterRuntime — LangGraph ``configurable`` 运行时依赖注入容器。

所有不可序列化的会话级资源（``ProjectUnitOfWork``、``NovelMemory``、
``LedgerStore``、按阶段缓存的 ``LLMClient``、执行开关）均收拢于此，
通过 ``graph.invoke(state, config={"configurable": {"runtime": runtime}})``
传入节点，彻底消除将活句柄塞入 ``NovelState`` 的反模式与全局单例串库风险。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from src.llm import llm_client as _llm_client_mod
from src.llm.llm_client import LLMClient
from src.novel.llm_utils import get_stage_llm_config
from src.novel.storage.unit_of_work import ProjectUnitOfWork

log = logging.getLogger("novel.runtime")


@dataclass
class ChapterRuntime:
    """单次章节生成图运行的不可序列化运行时容器。"""

    uow: ProjectUnitOfWork | None = None
    enable_line_edit: bool = True
    max_replan: int = 1
    max_line_edit: int = 1
    obligation_tracker: Any | None = None
    brief_validator: Any | None = None
    debt_extractor: Any | None = None
    _llm_cache: dict[str, LLMClient] = field(default_factory=dict, repr=False)

    @property
    def memory(self) -> Any | None:
        return self.uow.memory if self.uow is not None else None

    @property
    def ledger(self) -> Any | None:
        return self.uow.ledger if self.uow is not None else None

    def get_llm(self, stage: str, state: dict[str, Any]) -> LLMClient:
        """按阶段懒创建并缓存 LLMClient，避免单章内重复初始化客户端。"""
        # line_editing 复用 scene_writing 的模型配置（除非用户在 config 中单独指定）
        effective_stage = stage
        cfg = get_stage_llm_config(state, stage)
        if stage == "line_editing" and not cfg:
            effective_stage = "scene_writing"
            cfg = get_stage_llm_config(state, "scene_writing")

        cache_key = f"{effective_stage}:{sorted((cfg or {}).items())}"
        if cache_key not in self._llm_cache:
            # 通过模块属性动态调用，确保测试 monkeypatch src.llm.llm_client.create_llm_client 生效
            self._llm_cache[cache_key] = _llm_client_mod.create_llm_client(cfg)
        return self._llm_cache[cache_key]


__all__ = ["ChapterRuntime"]
