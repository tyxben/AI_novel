"""MCP Server for AI Novel/Video/PPT/Studio pipelines — FastMCP (streamable-http + stdio)."""

from __future__ import annotations

import logging
from pathlib import Path

from fastmcp import FastMCP

from src.mcp_tools import register_all_tools

log = logging.getLogger("novel.mcp")

mcp = FastMCP("AI Creative Workshop")

# ---------------------------------------------------------------------------
# Lazy singletons & workspace configuration
# ---------------------------------------------------------------------------

# Optional test injection hook; production calls create a fresh NovelPipeline
# per invocation so concurrent requests never share mutable memory handles.
_pipeline_instance = None
_facade_instance = None
_ppt_pipeline_instance = None
_DEFAULT_WORKSPACE = "workspace"


def _get_pipeline():
    """Return a fresh NovelPipeline (or injected test instance)."""
    if _pipeline_instance is not None:
        return _pipeline_instance
    from src.novel.pipeline import NovelPipeline

    return NovelPipeline(workspace=_DEFAULT_WORKSPACE)


def _get_facade():
    """Return a lazily-initialised ``NovelToolFacade`` singleton.

    The facade encapsulates the propose / accept / regenerate business
    logic shared across MCP, CLI and agent_chat surfaces (Phase 4).
    """
    global _facade_instance
    if _facade_instance is None:
        from src.novel.services.tool_facade import NovelToolFacade

        _facade_instance = NovelToolFacade(workspace=_DEFAULT_WORKSPACE)
    return _facade_instance


def _get_ppt_pipeline():
    """Return a lazily-initialized PPTPipeline singleton."""
    global _ppt_pipeline_instance
    if _ppt_pipeline_instance is None:
        from src.ppt.pipeline import PPTPipeline

        _ppt_pipeline_instance = PPTPipeline(workspace=_DEFAULT_WORKSPACE)
    return _ppt_pipeline_instance


# ---------------------------------------------------------------------------
# Security & workspace path helpers
# ---------------------------------------------------------------------------


def _validate_project_path(project_path: str) -> Path:
    """Validate project_path is within workspace, prevent path traversal."""
    ws = Path(_DEFAULT_WORKSPACE).resolve()
    proj = Path(project_path).resolve()
    try:
        proj.relative_to(ws)
    except ValueError:
        raise ValueError(f"路径不在工作空间内: {project_path}")
    return proj


def _infer_workspace(project_path: str) -> str:
    """Infer workspace root from a project path like 'workspace/novels/novel_xxx'.

    Looks for a 'novels' component; its parent is the workspace.
    Falls back to _DEFAULT_WORKSPACE.
    """
    parts = project_path.replace("\\", "/").split("/")
    if "novels" in parts:
        # Use the LAST 'novels' segment — the path itself is the authoritative
        # marker of where the workspace ends, and user home dirs may contain
        # earlier 'novels' components (e.g. /Users/alice/novels/...).
        idx = len(parts) - 1 - parts[::-1].index("novels")
        ws = "/".join(parts[:idx])
        return ws if ws else _DEFAULT_WORKSPACE
    return _DEFAULT_WORKSPACE


# ---------------------------------------------------------------------------
# Register all modular MCP tools & bind them as module attributes
# ---------------------------------------------------------------------------

_REGISTERED_TOOLS = register_all_tools(mcp, globals())


# ---------------------------------------------------------------------------
# Entry point — supports both stdio, sse, and streamable-http
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import os as _os
    import sys

    _host = _os.environ.get("MCP_HOST", "127.0.0.1")

    transport = "stdio"
    for arg in sys.argv[1:]:
        if arg in ("--http", "--streamable-http", "http"):
            transport = "streamable-http"
            break
        if arg in ("--sse", "sse"):
            transport = "sse"
            break

    if transport == "streamable-http":
        mcp.run(transport="streamable-http", host=_host, port=8000)
    elif transport == "sse":
        mcp.run(transport="sse", host=_host, port=8000)
    else:
        mcp.run(transport="stdio")
