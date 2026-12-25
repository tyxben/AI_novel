"""MCP tool registry package for AI Creative Workshop.

Each submodule defines standalone tool functions that dynamically resolve
workspace configuration and pipeline/facade helpers from ``mcp_server`` so
test patches on ``mcp_server.*`` remain 100% effective.
"""

from __future__ import annotations

from typing import Any

from src.mcp_tools import (
    novel_core,
    novel_propose,
    novel_studio,
    ppt_tools,
    video_tools,
)

TOOL_MODULES = (
    novel_core,
    novel_propose,
    novel_studio,
    ppt_tools,
    video_tools,
)


def register_all_tools(
    mcp: Any,
    target_namespace: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Register all MCP tools across all submodules on ``mcp``.

    Args:
        mcp: FastMCP instance.
        target_namespace: Optional module globals dict (e.g. ``mcp_server``'s
            ``globals()``) into which each tool function is bound by name for
            backward-compatible direct Python imports/calls.

    Returns:
        Mapping of tool name to registered callable.
    """
    registered: dict[str, Any] = {}
    for mod in TOOL_MODULES:
        mod_tools = mod.register_tools(mcp)
        registered.update(mod_tools)
        if target_namespace is not None:
            target_namespace.update(mod_tools)
    return registered


__all__ = ["TOOL_MODULES", "register_all_tools"]
