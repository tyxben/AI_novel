"""AI 小说推文自动化 - CLI 入口

薄装配层：将各领域命令组从 ``src/cli/`` 挂接到根 ``cli``，保持全部历史命令、
选项与测试 patch 路径（如 ``main._make_facade``）100% 向后兼容。
"""

from __future__ import annotations

import click

from src.cli.novel_commands import (
    _edit_result_field,
    novel,
    register_novel_commands,
)
from src.cli.novel_propose_commands import (
    _envelope_is_failed,
    _load_proposal_file,
    _novel_workspace_from_project,
    novel_propose_grp,
    register_propose_commands,
)
from src.cli.novel_studio_commands import (
    analytics_cmd,
    register_analytics_command,
    register_studio_commands,
)
from src.cli.ppt_commands import ppt, register_ppt_commands
from src.cli.server_commands import register_server_commands, serve
from src.cli.video_commands import (
    _show_decisions,
    create_video,
    register_video_commands,
    run,
    segment,
    status,
)


def _make_facade(workspace: str):
    """Import-and-instantiate helper for ``NovelToolFacade``.

    Kept on ``main`` so tests can ``patch("main._make_facade", ...)`` cleanly.
    """
    from src.novel.services.tool_facade import NovelToolFacade

    return NovelToolFacade(workspace=workspace)


@click.group()
def cli():
    """AI 小说推文自动化工具 - 小说一键转短视频"""
    pass


# Assemble all subcommand groups and top-level commands
register_video_commands(cli)
register_propose_commands(novel)
register_studio_commands(novel)
register_novel_commands(cli)
register_ppt_commands(cli)
register_server_commands(cli)
register_analytics_command(cli)


__all__ = [
    "_edit_result_field",
    "_envelope_is_failed",
    "_load_proposal_file",
    "_make_facade",
    "_novel_workspace_from_project",
    "_show_decisions",
    "analytics_cmd",
    "cli",
    "create_video",
    "novel",
    "novel_propose_grp",
    "ppt",
    "run",
    "segment",
    "serve",
    "status",
]


if __name__ == "__main__":
    cli()
