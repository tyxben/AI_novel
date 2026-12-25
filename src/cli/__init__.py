"""Modular CLI command groups for AI_novel."""

from __future__ import annotations

from src.cli.novel_commands import novel, register_novel_commands
from src.cli.novel_propose_commands import register_propose_commands
from src.cli.novel_studio_commands import (
    register_analytics_command,
    register_studio_commands,
)
from src.cli.ppt_commands import ppt, register_ppt_commands
from src.cli.server_commands import register_server_commands
from src.cli.video_commands import register_video_commands

__all__ = [
    "novel",
    "ppt",
    "register_analytics_command",
    "register_novel_commands",
    "register_ppt_commands",
    "register_propose_commands",
    "register_server_commands",
    "register_studio_commands",
    "register_video_commands",
]
