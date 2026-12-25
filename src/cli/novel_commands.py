"""Novel writing, management, and editing CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

import click
from rich.table import Table

from src.logger import console, log


@click.group()
def novel():
    """AI 长篇小说写作"""
    pass


@novel.command("write")
# Phase 0 架构重构：零默认体裁。立项必须显式选体裁，不给 fallback。
@click.option("--genre", required=True, help="题材（玄幻/都市/武侠/悬疑等），必填")
@click.option("--theme", required=True, help="主题（如：商战复仇、修仙逆袭）")
@click.option("--target-words", type=int, default=100000, help="目标字数")
@click.option("--style", default="", help="风格预设名称")
@click.option("--template", default="", help="大纲模板名称")
@click.option("--silent", is_flag=True, help="静默模式（不暂停审核）")
@click.option("--workspace", "-w", type=click.Path(), default=None, help="工作目录")
def write_novel(
    genre: str,
    theme: str,
    target_words: int,
    style: str,
    template: str,
    silent: bool,
    workspace: str | None,
):
    """创建并生成小说"""
    try:
        from src.novel.pipeline import NovelPipeline

        pipe = NovelPipeline(workspace=workspace)

        console.print("\n[bold cyan]创建小说项目...[/]")
        console.print(f"  题材: {genre}")
        console.print(f"  主题: {theme}")
        console.print(f"  目标字数: {target_words:,}")

        result = pipe.create_novel(
            genre=genre,
            theme=theme,
            target_words=target_words,
            style=style,
            template=template,
        )

        project_path = result["workspace"]
        total = result.get("total_chapters", 0)

        console.print(f"\n[green]项目创建成功: {project_path}[/]")
        console.print(f"  总章节数: {total}")
        console.print(f"  角色数: {len(result.get('characters', []))}")

        if result.get("errors"):
            for err in result["errors"]:
                console.print(f"  [yellow]警告: {err.get('message', '')}[/]")

        if total > 0:
            console.print("\n[bold cyan]开始生成章节...[/]")
            gen_result = pipe.generate_chapters(project_path, silent=silent)
            console.print(
                f"\n[bold green]生成完成: {gen_result['total_generated']} 章[/]"
            )
    except Exception as e:
        log.error("小说创建失败: %s", e)
        raise click.Abort()


@novel.command("resume")
@click.argument("project_path", type=click.Path(exists=True))
def resume_novel(project_path: str):
    """恢复小说创作"""
    try:
        from src.novel.pipeline import NovelPipeline

        pipe = NovelPipeline(workspace=str(Path(project_path).parent.parent))
        result = pipe.resume_novel(project_path)

        console.print(
            f"\n[bold green]恢复生成完成: {result.get('total_generated', 0)} 章[/]"
        )
        if result.get("errors"):
            for err in result["errors"]:
                console.print(f"  [yellow]警告: {err.get('message', '')}[/]")
    except Exception as e:
        log.error("恢复失败: %s", e)
        raise click.Abort()


@novel.command("export")
@click.argument("project_path", type=click.Path(exists=True))
@click.option("--output", "-o", default=None, help="输出文件路径")
def export_novel(project_path: str, output: str | None):
    """导出小说为文本文件"""
    try:
        from src.novel.pipeline import NovelPipeline

        pipe = NovelPipeline(workspace=str(Path(project_path).parent.parent))
        result = pipe.export_novel(project_path, output)

        console.print(f"\n[bold green]导出完成: {result}[/]")
    except Exception as e:
        log.error("导出失败: %s", e)
        raise click.Abort()


@novel.command("status")
@click.argument("project_path", type=click.Path(exists=True))
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    help="显示详细信息（角色列表、世界观摘要、最近决策）",
)
def novel_status(project_path: str, verbose: bool):
    """查看小说项目状态"""
    try:
        from src.novel.pipeline import NovelPipeline

        pipe = NovelPipeline(workspace=str(Path(project_path).parent.parent))
        info = pipe.get_status(project_path)

        table = Table(title="小说项目状态")
        table.add_column("项目", style="cyan")
        table.add_column("值", style="green")

        table.add_row("小说 ID", info.get("novel_id", ""))
        table.add_row("标题", info.get("title", ""))
        table.add_row("状态", info.get("status", ""))
        table.add_row("当前章节", str(info.get("current_chapter", 0)))
        table.add_row("总章节数", str(info.get("total_chapters", 0)))
        table.add_row("已生成字数", f"{info.get('total_words', 0):,}")
        table.add_row("目标字数", f"{info.get('target_words', 0):,}")

        if "characters_count" in info:
            table.add_row("角色数", str(info["characters_count"]))
        if "has_world_setting" in info:
            table.add_row(
                "世界观", "已创建" if info["has_world_setting"] else "未创建"
            )
        if "errors_count" in info:
            table.add_row("错误数", str(info["errors_count"]))

        total_ch = info.get("total_chapters", 0)
        current_ch = info.get("current_chapter", 0)
        if total_ch > 0:
            pct = current_ch / total_ch * 100
            table.add_row("完成度", f"{pct:.1f}%")

        console.print(table)

        if verbose:
            novel_json = Path(project_path) / "novel.json"
            if novel_json.exists():
                with open(novel_json, encoding="utf-8") as f:
                    novel_data = json.load(f)

                characters = novel_data.get("characters", [])
                if characters:
                    ch_table = Table(title="角色列表")
                    ch_table.add_column("名字", style="cyan")
                    ch_table.add_column("角色", style="green")
                    ch_table.add_column("描述", style="dim")
                    for ch in characters[:10]:
                        name = ch.get("name", "?")
                        role = ch.get("role", ch.get("occupation", "?"))
                        desc = ch.get("description", ch.get("background", ""))
                        ch_table.add_row(name, str(role), str(desc)[:50])
                    console.print(ch_table)

                ws = novel_data.get("world_setting")
                if ws and isinstance(ws, dict):
                    ws_table = Table(title="世界观摘要")
                    ws_table.add_column("项目", style="cyan")
                    ws_table.add_column("值", style="green")
                    ws_table.add_row("时代", ws.get("era", "?"))
                    ws_table.add_row("地域", ws.get("location", "?"))
                    rules = ws.get("rules", [])
                    if rules:
                        ws_table.add_row("规则", "; ".join(str(r) for r in rules[:3]))
                    console.print(ws_table)

            ckpt_path = Path(project_path) / "checkpoint.json"
            if ckpt_path.exists():
                with open(ckpt_path, encoding="utf-8") as f:
                    ckpt = json.load(f)
                decisions = ckpt.get("decisions", [])
                if decisions:
                    dec_table = Table(title="最近决策")
                    dec_table.add_column("Agent", style="cyan")
                    dec_table.add_column("步骤", style="white")
                    dec_table.add_column("决策", style="green")
                    for d in decisions[-5:]:
                        dec_table.add_row(
                            d.get("agent", "?"),
                            d.get("step", "?"),
                            d.get("decision", "?"),
                        )
                    console.print(dec_table)
    except Exception as e:
        log.error("状态查询失败: %s", e)
        raise click.Abort()


@novel.command("list")
@click.option("--workspace", "-w", type=click.Path(), default=None, help="工作目录")
def list_novels(workspace: str | None):
    """列出所有小说项目"""
    try:
        ws = Path(workspace) if workspace else Path("workspace")
        novels_dir = ws / "novels"
        if not novels_dir.exists():
            console.print("[yellow]没有找到任何小说项目[/]")
            return

        projects: list[dict] = []
        for d in novels_dir.iterdir():
            if not d.is_dir():
                continue
            novel_json = d / "novel.json"
            if not novel_json.exists():
                continue
            try:
                with open(novel_json, encoding="utf-8") as f:
                    data = json.load(f)
                outline = data.get("outline", {})
                total_chapters = (
                    len(outline.get("chapters", []))
                    if isinstance(outline, dict)
                    else 0
                )
                projects.append(
                    {
                        "novel_id": data.get("novel_id", d.name),
                        "title": data.get("title", ""),
                        "status": data.get("status", "unknown"),
                        "current_chapter": data.get("current_chapter", 0),
                        "total_chapters": total_chapters,
                        "updated_at": data.get("updated_at", ""),
                        "target_words": data.get("target_words", 0),
                        "path": str(d),
                    }
                )
            except (json.JSONDecodeError, OSError):
                continue

        projects.sort(key=lambda p: p.get("updated_at", ""), reverse=True)

        if not projects:
            console.print("[yellow]没有找到任何小说项目[/]")
            return

        table = Table(title="小说项目列表")
        table.add_column("ID", style="cyan", no_wrap=True)
        table.add_column("标题", style="white")
        table.add_column("状态", style="green")
        table.add_column("进度", style="yellow")
        table.add_column("目标字数", style="dim")
        table.add_column("路径", style="dim")

        for p in projects:
            progress = f"{p['current_chapter']}/{p['total_chapters']}"
            table.add_row(
                p["novel_id"],
                p["title"][:30],
                p["status"],
                progress,
                f"{p['target_words']:,}",
                p["path"],
            )

        console.print(table)
        console.print(f"\n共 {len(projects)} 个项目")
    except Exception as e:
        log.error("列表查询失败: %s", e)
        raise click.Abort()


@novel.command("health")
@click.argument("project_path", type=click.Path(exists=True))
def novel_health(project_path: str):
    """显示小说项目健康度报告"""
    try:
        from src.novel.pipeline import NovelPipeline

        pipe = NovelPipeline(workspace=str(Path(project_path).parent.parent))
        result = pipe.get_health_report(project_path)

        report = result.get("report", "")
        if report:
            print(report)
        else:
            console.print("[yellow]健康度报告不可用[/]")
    except Exception as e:
        log.error("健康度报告失败: %s", e)
        raise click.Abort()


def _edit_result_field(result, key: str, default=None):
    """Safely read a field from an EditResult (dataclass) or dict-like result."""
    if result is None:
        return default
    if isinstance(result, dict):
        return result.get(key, default)
    return getattr(result, key, default)


@novel.command("edit")
@click.argument("project_path", type=click.Path(exists=True))
@click.option("--instruction", "-i", required=True, help="自然语言编辑指令")
@click.option(
    "--effective-from",
    "-e",
    type=int,
    default=None,
    help="从第几章起生效（可选）",
)
@click.option("--dry-run", "-n", is_flag=True, help="预览模式，不实际修改")
def novel_edit(
    project_path: str,
    instruction: str,
    effective_from: int | None,
    dry_run: bool,
):
    """编辑小说设定（角色/世界观/大纲）"""
    try:
        from src.novel.services.edit_service import NovelEditService

        workspace = str(Path(project_path).parent.parent)
        svc = NovelEditService(workspace=workspace)
        result = svc.edit(
            project_path=project_path,
            instruction=instruction,
            effective_from_chapter=effective_from,
            dry_run=dry_run,
        )

        status = _edit_result_field(result, "status", "")
        change_id = _edit_result_field(result, "change_id", "")
        change_type = _edit_result_field(result, "change_type", "")
        entity_type = _edit_result_field(result, "entity_type", "")
        entity_id = _edit_result_field(result, "entity_id")
        effective_from_chapter = _edit_result_field(
            result, "effective_from_chapter"
        )
        reasoning = _edit_result_field(result, "reasoning", "")
        error = _edit_result_field(result, "error")
        impact_report = _edit_result_field(result, "impact_report")

        if status == "failed":
            console.print("\n[bold red]❌ 编辑失败[/]")
            if error:
                console.print(f"  错误: {error}")
            if change_id:
                console.print(f"  变更 ID: {change_id}")
            raise click.Abort()

        if status == "preview" or dry_run:
            console.print("\n[bold yellow]🔍 PREVIEW (dry-run)[/]")
        else:
            console.print("\n[bold green]✅ 编辑成功[/]")

        table = Table(title="编辑结果")
        table.add_column("项目", style="cyan")
        table.add_column("值", style="green")

        table.add_row("变更 ID", str(change_id))
        table.add_row("状态", str(status))
        table.add_row("变更类型", str(change_type))
        table.add_row("实体类型", str(entity_type))
        if entity_id:
            table.add_row("实体 ID", str(entity_id))
        if effective_from_chapter is not None:
            table.add_row("生效章节", f"第 {effective_from_chapter} 章起")
        if reasoning:
            table.add_row("推理", str(reasoning)[:120])

        console.print(table)

        if impact_report:
            imp_table = Table(title="影响分析")
            imp_table.add_column("项目", style="cyan")
            imp_table.add_column("值", style="yellow")
            if isinstance(impact_report, dict):
                affected = impact_report.get("affected_chapters", [])
                if affected:
                    imp_table.add_row(
                        "受影响章节",
                        ", ".join(str(c) for c in affected[:20]),
                    )
                summary = impact_report.get("summary")
                if summary:
                    imp_table.add_row("摘要", str(summary)[:200])
                severity = impact_report.get("severity")
                if severity:
                    imp_table.add_row("风险等级", str(severity))
                conflicts = impact_report.get("conflicts", [])
                if conflicts:
                    imp_table.add_row(
                        "冲突",
                        "; ".join(str(c) for c in conflicts[:5]),
                    )
                warnings = impact_report.get("warnings", [])
                if warnings:
                    imp_table.add_row(
                        "警告",
                        "; ".join(str(w) for w in warnings[:5]),
                    )
            else:
                imp_table.add_row("详情", str(impact_report)[:200])
            console.print(imp_table)
    except click.Abort:
        raise
    except Exception as e:
        log.error("编辑失败: %s", e)
        raise click.Abort()


@novel.command("history")
@click.argument("project_path", type=click.Path(exists=True))
@click.option("--limit", "-n", type=int, default=20, help="返回条数上限（默认 20）")
@click.option(
    "--change-type",
    "-t",
    default=None,
    help="按变更类型过滤（如 add_character）",
)
def novel_history(project_path: str, limit: int, change_type: str | None):
    """查询小说项目变更历史"""
    try:
        from src.novel.services.edit_service import NovelEditService

        workspace = str(Path(project_path).parent.parent)
        svc = NovelEditService(workspace=workspace)
        entries = svc.get_history(
            project_path=project_path, limit=limit, change_type=change_type
        )

        if not entries:
            console.print("[yellow]该项目暂无变更历史[/]")
            return

        table = Table(title="变更历史")
        table.add_column("时间", style="cyan", no_wrap=True)
        table.add_column("类型", style="green")
        table.add_column("实体", style="yellow")
        table.add_column("描述", style="white")
        table.add_column("作者", style="dim")

        for e in entries:
            ts = str(e.get("timestamp", ""))[:19]
            ctype = str(e.get("change_type", ""))
            etype = str(e.get("entity_type", ""))
            desc = e.get("description") or e.get("instruction") or ""
            author = str(e.get("author", ""))
            table.add_row(ts, ctype, etype, str(desc)[:60], author)

        console.print(table)
        console.print(f"\n共 {len(entries)} 条记录")
    except Exception as e:
        log.error("历史查询失败: %s", e)
        raise click.Abort()


@novel.command("rollback")
@click.argument("project_path", type=click.Path(exists=True))
@click.argument("change_id")
@click.option("--force", "-f", is_flag=True, help="忽略后续依赖变更强制回滚")
def novel_rollback(project_path: str, change_id: str, force: bool):
    """回滚指定变更 ID 的编辑操作"""
    try:
        from src.novel.services.edit_service import NovelEditService

        workspace = str(Path(project_path).parent.parent)
        svc = NovelEditService(workspace=workspace)
        result = svc.rollback(
            project_path=project_path,
            change_id=change_id,
            force=force,
        )

        status = _edit_result_field(result, "status", "")
        new_change_id = _edit_result_field(result, "change_id", "")
        entity_type = _edit_result_field(result, "entity_type", "")
        entity_id = _edit_result_field(result, "entity_id")
        error = _edit_result_field(result, "error")

        if status == "failed":
            console.print("\n[bold red]❌ 回滚失败[/]")
            if error:
                console.print(f"  错误: {error}")
            raise click.Abort()

        console.print("\n[bold green]✅ 回滚成功[/]")
        table = Table(title="回滚结果")
        table.add_column("项目", style="cyan")
        table.add_column("值", style="green")
        table.add_row("新变更 ID", str(new_change_id))
        table.add_row("被回滚的 ID", change_id)
        table.add_row("实体类型", str(entity_type))
        if entity_id:
            table.add_row("实体 ID", str(entity_id))
        console.print(table)
    except click.Abort:
        raise
    except Exception as e:
        log.error("回滚失败: %s", e)
        raise click.Abort()


def register_novel_commands(cli_group: click.Group) -> None:
    """Register the novel command group on the root Click CLI group."""
    cli_group.add_command(novel)
