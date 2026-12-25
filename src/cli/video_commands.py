"""Video production & director CLI commands."""

from __future__ import annotations

from pathlib import Path

import click
from rich.table import Table

from src.logger import console, log


@click.command()
@click.argument("input_file", type=click.Path(exists=True))
@click.option("--config", "-c", type=click.Path(), default=None, help="配置文件路径")
@click.option("--output", "-o", type=click.Path(), default=None, help="输出目录")
@click.option("--workspace", "-w", type=click.Path(), default=None, help="工作目录")
@click.option("--resume", "-r", is_flag=True, help="断点续传")
@click.option(
    "--mode",
    type=click.Choice(["classic", "agent"]),
    default="classic",
    help="运行模式: classic(传统) | agent(智能Agent)",
)
@click.option("--budget-mode", is_flag=True, help="省钱模式（仅Agent模式有效）")
@click.option(
    "--quality-threshold",
    type=float,
    default=None,
    help="图片质量阈值 0-10（仅Agent模式有效）",
)
def run(
    input_file: str,
    config: str | None,
    output: str | None,
    workspace: str | None,
    resume: bool,
    mode: str,
    budget_mode: bool,
    quality_threshold: float | None,
):
    """全流程: 小说 → 短视频"""
    try:
        if mode == "agent":
            from src.agent_pipeline import AgentPipeline

            pipe = AgentPipeline(
                input_file=Path(input_file),
                config_path=Path(config) if config else None,
                output_dir=Path(output) if output else None,
                workspace=Path(workspace) if workspace else None,
                resume=resume,
                budget_mode=budget_mode,
                quality_threshold=quality_threshold,
            )
        else:
            from src.pipeline import Pipeline

            pipe = Pipeline(
                input_file=Path(input_file),
                config_path=Path(config) if config else None,
                output_dir=Path(output) if output else None,
                workspace=Path(workspace) if workspace else None,
                resume=resume,
            )

        result = pipe.run()
        console.print(f"\n[bold green]视频生成完成: {result}[/]")
    except Exception as e:
        log.error("处理失败: %s", e)
        raise click.Abort()


@click.command()
@click.argument("input_file", type=click.Path(exists=True))
@click.option("--config", "-c", type=click.Path(), default=None, help="配置文件路径")
@click.option(
    "--method",
    "-m",
    type=click.Choice(["simple", "llm"]),
    default=None,
    help="分段方法",
)
def segment(input_file: str, config: str | None, method: str | None):
    """仅执行文本分段"""
    from src.config_manager import load_config
    from src.segmenter.text_segmenter import create_segmenter

    cfg = load_config(Path(config) if config else None)
    if method:
        cfg["segmenter"]["method"] = method

    text = Path(input_file).read_text(encoding="utf-8")
    segmenter = create_segmenter(cfg["segmenter"])
    segments = segmenter.segment(text)

    for i, seg in enumerate(segments):
        console.print(f"\n[bold cyan]--- 段 {i + 1} ---[/]")
        console.print(seg["text"])

    console.print(f"\n[bold green]共 {len(segments)} 段[/]")


@click.command()
@click.argument("workspace_dir", type=click.Path(exists=True))
@click.option("--decisions", is_flag=True, help="显示 Agent 决策日志")
def status(workspace_dir: str, decisions: bool):
    """查看项目处理进度"""
    from src.checkpoint import Checkpoint

    ckpt = Checkpoint(Path(workspace_dir))
    data = ckpt.data

    table = Table(title="项目进度")
    table.add_column("阶段", style="cyan")
    table.add_column("状态", style="green")

    stage_names = {
        "segment": "文本分段",
        "prompt": "Prompt 生成",
        "image": "图片生成",
        "tts": "语音合成",
        "video": "视频合成",
    }

    for key, name in stage_names.items():
        info = data.get("stages", {}).get(key, {})
        done = info.get("done", False)
        status_str = "[green]完成[/]" if done else "[yellow]待处理[/]"
        table.add_row(name, status_str)

    seg_count = len(data.get("segments", []))
    table.add_row("总段数", str(seg_count))

    console.print(table)

    if decisions:
        _show_decisions(Path(workspace_dir))


def _show_decisions(workspace: Path) -> None:
    """显示 Agent 决策日志摘要。"""
    from collections import defaultdict

    from src.agents.utils import load_decisions_from_file

    decisions_file = workspace / "agent_decisions.json"
    decisions = load_decisions_from_file(decisions_file)

    if not decisions:
        console.print("\n[yellow]未找到决策日志（agent_decisions.json 不存在或为空）[/]")
        return

    by_agent: dict[str, list] = defaultdict(list)
    for d in decisions:
        by_agent[d.get("agent", "unknown")].append(d)

    dec_table = Table(title="Agent 决策日志")
    dec_table.add_column("Agent", style="cyan")
    dec_table.add_column("步骤", style="white")
    dec_table.add_column("决策", style="green")
    dec_table.add_column("原因", style="dim")

    for agent, decs in by_agent.items():
        for i, d in enumerate(decs):
            dec_table.add_row(
                agent if i == 0 else "",
                d.get("step", ""),
                d.get("decision", ""),
                d.get("reason", ""),
            )

    console.print()
    console.print(dec_table)

    summary_table = Table(title="决策统计")
    summary_table.add_column("Agent", style="cyan")
    summary_table.add_column("决策数", style="white")
    for agent, decs in by_agent.items():
        summary_table.add_row(agent, str(len(decs)))
    summary_table.add_row("[bold]总计[/]", f"[bold]{len(decisions)}[/]")
    console.print(summary_table)

    all_scores = []
    for d in decisions:
        data = d.get("data") or {}
        if "score" in data:
            try:
                all_scores.append(float(data["score"]))
            except (ValueError, TypeError):
                pass
    if all_scores:
        q_table = Table(title="质量评分摘要")
        q_table.add_column("指标", style="cyan")
        q_table.add_column("值", style="white")
        q_table.add_row("平均分", f"{sum(all_scores) / len(all_scores):.2f}")
        q_table.add_row("最低分", f"{min(all_scores):.2f}")
        q_table.add_row("最高分", f"{max(all_scores):.2f}")
        q_table.add_row("评分数", str(len(all_scores)))
        console.print(q_table)

    retry_decisions = [
        d
        for d in decisions
        if "retry" in d.get("decision", "").lower()
        or "重试" in d.get("decision", "")
    ]
    if retry_decisions:
        r_table = Table(title="重试统计")
        r_table.add_column("Agent", style="cyan")
        r_table.add_column("重试次数", style="yellow")
        retry_by_agent: dict[str, int] = defaultdict(int)
        for d in retry_decisions:
            retry_by_agent[d.get("agent", "unknown")] += 1
        for agent, count in retry_by_agent.items():
            r_table.add_row(agent, str(count))
        r_table.add_row("[bold]总计[/]", f"[bold]{len(retry_decisions)}[/]")
        console.print(r_table)


@click.command("create-video")
@click.argument("inspiration")
@click.option("--duration", "-d", default=45, help="目标视频时长(秒)")
@click.option(
    "--budget",
    "-b",
    default="low",
    type=click.Choice(["free", "low", "medium", "high"]),
    help="预算档位",
)
@click.option("--config", "-c", "config_path", default=None, help="配置文件路径")
@click.option("--workspace", "-w", default=None, help="工作目录")
def create_video(inspiration, duration, budget, config_path, workspace):
    """从灵感一键生成短视频。

    INSPIRATION: 视频灵感/创意描述

    示例:
        python main.py create-video "凌晨三点外卖员接到一单送往废弃医院的外卖"
        python main.py create-video "一个人发现自己的影子会独立行动" -d 60 -b medium
    """
    from rich.console import Console
    from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn

    from src.director_pipeline import DirectorPipeline

    local_console = Console()
    local_console.print("\n[bold blue]🎬 AI短视频导演[/bold blue]")
    local_console.print(f"灵感: {inspiration}")
    local_console.print(f"时长: {duration}s | 预算: {budget}\n")

    pipeline = DirectorPipeline(
        config_path=config_path,
        workspace=workspace,
    )

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        console=local_console,
    ) as progress:
        task = progress.add_task("初始化...", total=100)

        def on_progress(pct: float, desc: str):
            progress.update(task, completed=int(pct * 100), description=desc)

        try:
            result = pipeline.run(
                inspiration=inspiration,
                target_duration=duration,
                budget=budget,
                progress_callback=on_progress,
            )

            local_console.print("\n[bold green]✅ 视频生成完成！[/bold green]")
            local_console.print(f"标题: {result['script'].get('title', '未命名')}")
            local_console.print(f"时长: {result['duration']:.1f}s")
            local_console.print(f"段数: {len(result['segments'])}")
            local_console.print(f"路径: {result['video_path']}")
            local_console.print(f"工作目录: {result['run_dir']}")

        except Exception as exc:
            local_console.print(f"\n[bold red]❌ 生成失败: {exc}[/bold red]")
            raise click.Abort()


def register_video_commands(cli_group: click.Group) -> None:
    """Register video commands on the root Click CLI group."""
    cli_group.add_command(run)
    cli_group.add_command(segment)
    cli_group.add_command(status)
    cli_group.add_command(create_video)
