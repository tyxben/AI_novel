"""Modular tool mixins and schemas for ``src.novel.services.agent_chat``."""

from src.novel.services.agent_chat_ops.chapter_tools import ChapterToolsMixin
from src.novel.services.agent_chat_ops.narrative_tools import NarrativeToolsMixin
from src.novel.services.agent_chat_ops.proposal_tools import ProposalToolsMixin
from src.novel.services.agent_chat_ops.quality_tools import QualityToolsMixin
from src.novel.services.agent_chat_ops.schemas import (
    TOOLS,
    _DEFAULT_MAX_ITERATIONS,
    _INTENT_ROUTING_HINTS,
    _TOOL_LABELS,
    _build_system_prompt,
    _tools_description,
)

__all__ = [
    "TOOLS",
    "_DEFAULT_MAX_ITERATIONS",
    "_INTENT_ROUTING_HINTS",
    "_TOOL_LABELS",
    "_build_system_prompt",
    "_tools_description",
    "ChapterToolsMixin",
    "NarrativeToolsMixin",
    "QualityToolsMixin",
    "ProposalToolsMixin",
]
