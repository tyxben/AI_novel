"""ProjectUnitOfWork — 单小说项目的唯一存储事务边界。

解决三大历史存储顽疾：
1. 双 NovelMemory 实例互踩导致 graph.json 静默丢失；
2. 单章后处理反复 load_novel / save_novel 6~7 次且无事务边界；
3. SQLite 连接泄漏与跨请求共享 pipeline.self.memory 并发串库。

使用方式::

    with ProjectUnitOfWork(workspace, novel_id) as uow:
        novel_data = uow.load_novel()
        ledger = uow.ledger
        ...
        uow.commit_chapter(...)
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from src.novel.storage.file_manager import FileManager, _get_novel_lock
from src.novel.storage.novel_memory import NovelMemory

log = logging.getLogger("novel.storage.uow")


class ProjectUnitOfWork:
    """单项目会话级工作单元：统一管理 FileManager / NovelMemory / LedgerStore 生命周期。"""

    def __init__(
        self,
        workspace: str,
        novel_id: str,
        *,
        enable_memory: bool = True,
    ) -> None:
        self.workspace = workspace
        self.novel_id = novel_id
        self.project_dir = Path(workspace) / "novels" / novel_id
        self.fm = FileManager(workspace)
        self._enable_memory = enable_memory
        self._memory: NovelMemory | None = None
        self._ledger: Any | None = None
        self._novel_cache: dict[str, Any] | None = None
        self._closed = False

    # ------------------------------------------------------------------
    # Context manager
    # ------------------------------------------------------------------

    def open(self) -> "ProjectUnitOfWork":
        """公开幂等初始化入口（替代外部直接调用私有 ``_init_memory``）。"""
        if self._enable_memory and not self._closed:
            self._init_memory()
        return self

    def __enter__(self) -> "ProjectUnitOfWork":
        return self.open()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _init_memory(self) -> None:
        if self._memory is not None:
            return
        try:
            self._memory = NovelMemory(self.novel_id, self.workspace)
        except Exception as exc:
            log.warning("ProjectUnitOfWork: NovelMemory 初始化降级 (%s): %s", self.novel_id, exc)
            self._memory = None

    @property
    def memory(self) -> NovelMemory | None:
        if self._enable_memory and self._memory is None and not self._closed:
            self._init_memory()
        return self._memory

    @property
    def structured_db(self) -> Any | None:
        mem = self.memory
        return getattr(mem, "structured_db", None) if mem is not None else None

    @property
    def knowledge_graph(self) -> Any | None:
        mem = self.memory
        return getattr(mem, "knowledge_graph", None) if mem is not None else None

    @property
    def vector_store(self) -> Any | None:
        mem = self.memory
        return getattr(mem, "vector_store", None) if mem is not None else None

    @property
    def ledger(self) -> Any:
        """延迟构建唯一 LedgerStore，与本 UoW 共享同一套 DB/KG/Vector 句柄。"""
        if self._ledger is None:
            from src.novel.services.ledger_store import LedgerStore

            self._ledger = LedgerStore(
                project_path=str(self.project_dir),
                db=self.structured_db,
                kg=self.knowledge_graph,
                vector_store=self.vector_store,
                novel_data=self.load_novel(),
            )
        return self._ledger

    # ------------------------------------------------------------------
    # Reads (with per-UoW novel.json view)
    # ------------------------------------------------------------------

    def load_novel(self, *, refresh: bool = False) -> dict[str, Any]:
        if self._novel_cache is None or refresh:
            self._novel_cache = self.fm.load_novel(self.novel_id) or {}
        return self._novel_cache

    def load_chapter_text(self, chapter_number: int) -> str:
        return self.fm.load_chapter_text(self.novel_id, chapter_number) or ""

    def list_chapters(self) -> list[int]:
        return self.fm.list_chapters(self.novel_id)

    def get_latest_handoff(self, before_chapter: int) -> dict[str, Any] | None:
        """读取紧邻前章（before_chapter - 1）的持久化 ChapterHandoff。"""
        if before_chapter <= 1:
            return None
        novel_data = self.load_novel()
        handoffs = novel_data.get("chapter_handoffs")
        if isinstance(handoffs, dict):
            prev_key = str(before_chapter - 1)
            entry = handoffs.get(prev_key) or handoffs.get(before_chapter - 1)
            if isinstance(entry, dict):
                return entry
        return None

    def get_recent_beat_signatures(self, before_chapter: int, window: int = 8) -> list[dict[str, Any]]:
        """获取近 N 章的节拍指纹列表（供 BeatPlanner 事前差异化规划）。"""
        novel_data = self.load_novel()
        handoffs = novel_data.get("chapter_handoffs")
        if not isinstance(handoffs, dict):
            return []
        rows: list[tuple[int, dict[str, Any]]] = []
        for raw_k, entry in handoffs.items():
            try:
                num = int(raw_k)
            except (TypeError, ValueError):
                continue
            if num < before_chapter and isinstance(entry, dict):
                sig = entry.get("beat_signature") or {}
                if sig or entry.get("chapter_summary"):
                    rows.append((
                        num,
                        {
                            "chapter_number": num,
                            "setting_type": sig.get("setting_type", ""),
                            "conflict_type": sig.get("conflict_type", ""),
                            "resolution_mode": sig.get("resolution_mode", ""),
                            "beats": sig.get("beats", []),
                            "summary": entry.get("chapter_summary", "")[:80],
                        },
                    ))
        rows.sort(key=lambda r: r[0])
        return [r[1] for r in rows[-window:]]

    # ------------------------------------------------------------------
    # Single atomic chapter commit
    # ------------------------------------------------------------------

    def commit_chapter(
        self,
        *,
        chapter_number: int,
        chapter_record: dict[str, Any],
        handoff: dict[str, Any] | None = None,
        actual_summary: str = "",
        characters: list[dict[str, Any]] | None = None,
        world_setting: dict[str, Any] | None = None,
        beat_registry_data: dict[str, Any] | None = None,
        character_arc_states: dict[str, Any] | None = None,
        outline_volumes: list[dict[str, Any]] | None = None,
        outline_issues: list[dict[str, Any]] | None = None,
        status: str = "generating",
    ) -> dict[str, Any]:
        """定稿后唯一一次原子提交：写章节文件 + 合并更新一次 novel.json + 保存唯一图谱。

        彻底取代原先单章内 6~7 次零散 load_novel/save_novel 与双 NovelMemory 覆盖写。
        """
        # 1. 保存章节文件（JSON + TXT，FileManager 内部原子替换并加锁）
        self.fm.save_chapter(self.novel_id, chapter_number, chapter_record)

        # 2. 在进程级 per-novel 锁 + 文件锁内一次性 read-modify-write 原子落盘 novel.json
        with _get_novel_lock(self.novel_id):
            with self.fm._novel_lock(self.novel_id):
                novel_data = self.load_novel(refresh=True)
                novel_data["current_chapter"] = max(
                    int(novel_data.get("current_chapter") or 0),
                    chapter_number,
                )
                novel_data["status"] = status

                if characters is not None:
                    novel_data["characters"] = characters
                if world_setting is not None:
                    novel_data["world_setting"] = world_setting
                if beat_registry_data is not None:
                    novel_data["beat_registry"] = beat_registry_data
                if character_arc_states is not None:
                    novel_data["character_arc_states"] = character_arc_states

                if handoff is not None:
                    handoffs = novel_data.setdefault("chapter_handoffs", {})
                    if not isinstance(handoffs, dict):
                        handoffs = {}
                        novel_data["chapter_handoffs"] = handoffs
                    handoffs[str(chapter_number)] = handoff

                # 回填 outline.chapters 的 actual_summary 与 outline.volumes
                outline = novel_data.setdefault("outline", {})
                if isinstance(outline, dict):
                    if actual_summary:
                        for ch in outline.get("chapters") or []:
                            if isinstance(ch, dict) and ch.get("chapter_number") == chapter_number:
                                ch["actual_summary"] = actual_summary
                                break
                    if outline_volumes is not None:
                        outline["volumes"] = outline_volumes

                if outline_issues is not None:
                    existing_issues = novel_data.get("outline_level_issues")
                    if not isinstance(existing_issues, list):
                        existing_issues = []
                    # 幂等替换：先剔除同 chapter_number 的旧记录，避免同章重写重复追加
                    filtered = [
                        it for it in existing_issues
                        if not (isinstance(it, dict) and it.get("chapter_number") == chapter_number)
                    ]
                    filtered.extend(outline_issues)
                    novel_data["outline_level_issues"] = filtered

                self.fm.save_novel(self.novel_id, novel_data)
                self._novel_cache = novel_data

        # 3. 同步持久化唯一知识图谱到标准路径 graph.json（杜绝路径分裂与覆盖丢失）
        if self._memory is not None:
            try:
                self._memory.save()
            except Exception as exc:
                log.warning("ProjectUnitOfWork: 保存记忆图谱失败 (ch%d): %s", chapter_number, exc)

        # 刷新 LedgerStore 对 novel_data 的引用
        if self._ledger is not None:
            self._ledger.novel_data = novel_data

        return novel_data

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._memory is not None:
            try:
                self._memory.close()
            except Exception as exc:
                log.debug("ProjectUnitOfWork: 关闭 NovelMemory 异常: %s", exc)
            self._memory = None
        self._ledger = None


__all__ = ["ProjectUnitOfWork"]
