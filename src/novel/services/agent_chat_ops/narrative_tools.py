"""Narrative control, smart-editor, and knowledge-graph tools mixin."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger("novel.agent_chat")


class NarrativeToolsMixin:
    """Mixin providing narrative debts, arcs, graph, and smart-editor tools."""

    workspace: str
    novel_id: str
    _project_path: str
    _cached_structured_db: Any

    # H3: 单次批量编辑的 payload 体积上限（64 KB JSON），防止 LLM 误塞 MB 级数据
    _BATCH_EDIT_MAX_PAYLOAD_BYTES = 64 * 1024

    # ------------------------------------------------------------------
    # Narrative control helpers
    # ------------------------------------------------------------------

    def _get_obligation_tracker(self):
        """Load or create an ObligationTracker for the current novel.

        Uses the cached StructuredDB to avoid leaking SQLite connections.

        Returns ObligationTracker instance, or None if the database
        cannot be initialized.
        """
        try:
            from src.novel.services.obligation_tracker import ObligationTracker

            db = self._get_structured_db()
            if db is None:
                # Novel created before narrative features — use in-memory
                return ObligationTracker(db=None)
            return ObligationTracker(db=db)
        except Exception as exc:
            log.warning("Failed to load ObligationTracker: %s", exc)
            return None

    def _get_structured_db(self):
        """Load StructuredDB for the current novel, or None.

        Caches the instance on self to avoid creating (and leaking) a new
        SQLite connection on every call.
        """
        if self._cached_structured_db is not None:
            return self._cached_structured_db
        try:
            from src.novel.storage.structured_db import StructuredDB

            db_path = Path(self._project_path) / "memory.db"
            if not db_path.exists():
                return None
            self._cached_structured_db = StructuredDB(db_path)
            return self._cached_structured_db
        except Exception as exc:
            log.warning("Failed to load StructuredDB: %s", exc)
            return None

    def _get_outline(self) -> dict:
        """Load outline dict from novel.json."""
        try:
            novel_json = Path(self._project_path) / "novel.json"
            if novel_json.exists():
                data = json.loads(novel_json.read_text("utf-8"))
                return data.get("outline", {})
        except Exception as exc:
            log.warning("Failed to load outline: %s", exc)
        return {}

    def _get_knowledge_graph(self):
        """Load KnowledgeGraph for the current novel, or empty one."""
        try:
            from src.novel.storage.knowledge_graph import KnowledgeGraph

            graph_json = Path(self._project_path) / "graph.json"
            graph_pkl = Path(self._project_path) / "graph.pkl"
            if graph_json.exists():
                return KnowledgeGraph.load(str(graph_json))
            elif graph_pkl.exists():
                return KnowledgeGraph.load(str(graph_pkl))
            return KnowledgeGraph()
        except Exception as exc:
            log.warning("Failed to load KnowledgeGraph: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Narrative control tools
    # ------------------------------------------------------------------

    def _tool_get_narrative_debts(self, status: str = "all", chapter: int | None = None) -> dict:
        tracker = self._get_obligation_tracker()
        if tracker is None:
            return {"error": "叙事债务系统未初始化", "debts": []}

        # Get all debts — use query_debts on DB, or iterate mem store
        if tracker._mem_store is not None:
            all_debts = list(tracker._mem_store.values())
        elif tracker.db is not None:
            all_debts = tracker.db.query_debts()
        else:
            all_debts = []

        # Filter by status
        if status != "all":
            all_debts = [d for d in all_debts if d.get("status") == status]

        # Filter by chapter (source or target)
        if chapter is not None:
            filtered = []
            for d in all_debts:
                if d.get("source_chapter") == chapter:
                    filtered.append(d)
                elif d.get("target_chapter") == chapter:
                    filtered.append(d)
            all_debts = filtered

        stats = tracker.get_debt_statistics()

        # Truncate for LLM context — serialize-safe copy
        safe_debts = []
        for d in all_debts[:20]:
            safe_debts.append({
                "debt_id": d.get("debt_id", ""),
                "source_chapter": d.get("source_chapter"),
                "type": d.get("type", ""),
                "description": str(d.get("description", ""))[:200],
                "status": d.get("status", ""),
                "urgency_level": d.get("urgency_level", "normal"),
                "target_chapter": d.get("target_chapter"),
            })

        return {
            "total": len(all_debts),
            "statistics": stats,
            "debts": safe_debts,
        }

    def _tool_manage_debt(
        self,
        action: str,
        debt_id: str | None = None,
        chapter_number: int | None = None,
        description: str | None = None,
        source_chapter: int | None = None,
        debt_type: str | None = None,
    ) -> dict:
        tracker = self._get_obligation_tracker()
        if tracker is None:
            return {"error": "叙事债务系统未初始化"}

        if action == "fulfill":
            if not debt_id:
                return {"error": "fulfill 操作需要 debt_id"}
            # Resolve chapter number: explicit arg > novel current_chapter > 0
            ch_num = chapter_number
            if ch_num is None:
                try:
                    novel_json = Path(self._project_path) / "novel.json"
                    if novel_json.exists():
                        data = json.loads(novel_json.read_text("utf-8"))
                        ch_num = data.get("current_chapter", 0)
                except Exception:
                    ch_num = 0
            if ch_num is None:
                ch_num = 0
            tracker.mark_debt_fulfilled(debt_id, chapter_num=ch_num, note="Agent Chat 手动标记")
            return {"status": "fulfilled", "debt_id": debt_id, "chapter_num": ch_num}

        elif action == "add":
            if not description or source_chapter is None:
                return {"error": "add 操作需要 description 和 source_chapter"}
            import uuid
            new_id = f"debt_{source_chapter}_chat_{uuid.uuid4().hex[:8]}"
            tracker.add_debt(
                debt_id=new_id,
                source_chapter=source_chapter,
                debt_type=debt_type or "pay_within_3",
                description=description,
            )
            return {"status": "added", "debt_id": new_id, "description": description}

        elif action == "escalate":
            if not debt_id:
                return {"error": "escalate 操作需要 debt_id"}
            # Escalate by re-running escalation for a high chapter number
            # to trigger overdue detection
            escalated = tracker.escalate_debts(current_chapter=9999)
            return {"status": "escalated", "total_escalated": escalated}

        else:
            return {"error": f"未知操作: {action}，支持: fulfill/add/escalate"}

    def _tool_get_story_arcs(self, volume: int | None = None) -> dict:
        db = self._get_structured_db()

        arcs: list[dict] = []

        # Try DB first
        if db is not None:
            try:
                volume_id = str(volume) if volume is not None else None
                rows = db.query_story_units(volume_id=volume_id)
                for row in rows:
                    chapters_raw = row.get("chapters", "[]")
                    if isinstance(chapters_raw, str):
                        try:
                            chapters_list = json.loads(chapters_raw)
                        except (json.JSONDecodeError, TypeError):
                            chapters_list = []
                    else:
                        chapters_list = chapters_raw
                    arcs.append({
                        "arc_id": row.get("arc_id", ""),
                        "volume_id": row.get("volume_id", ""),
                        "name": row.get("name", ""),
                        "chapters": chapters_list,
                        "phase": row.get("phase", ""),
                        "status": row.get("status", ""),
                        "completion_rate": row.get("completion_rate", 0.0),
                        "hook": str(row.get("hook", ""))[:100],
                        "residual_question": str(row.get("residual_question", ""))[:100],
                    })
            except Exception as exc:
                log.warning("Failed to query story_units from DB: %s", exc)

        # Also try arcs.json file
        if not arcs:
            arcs_path = Path(self._project_path) / "arcs.json"
            if arcs_path.exists():
                try:
                    with open(arcs_path, encoding="utf-8") as f:
                        file_arcs = json.load(f)
                    if isinstance(file_arcs, list):
                        for arc in file_arcs:
                            if volume is not None:
                                vol_id = arc.get("volume_id")
                                if vol_id is not None and int(vol_id) != volume:
                                    continue
                            arcs.append({
                                "arc_id": arc.get("arc_id", ""),
                                "volume_id": arc.get("volume_id", ""),
                                "name": arc.get("name", ""),
                                "chapters": arc.get("chapters", []),
                                "phase": arc.get("phase", ""),
                                "status": arc.get("status", ""),
                                "completion_rate": arc.get("completion_rate", 0.0),
                                "hook": str(arc.get("hook", ""))[:100],
                                "residual_question": str(arc.get("residual_question", ""))[:100],
                            })
                except Exception as exc:
                    log.warning("Failed to load arcs.json: %s", exc)

        # Also check novel outline for story_units
        if not arcs:
            from src.novel.storage.file_manager import FileManager
            fm = FileManager(self.workspace)
            novel_data = fm.load_novel(self.novel_id)
            if novel_data:
                outline = novel_data.get("outline", {})
                story_units = outline.get("story_units", [])
                for su in story_units:
                    if volume is not None:
                        vol = su.get("volume_id")
                        if vol is not None and int(vol) != volume:
                            continue
                    arcs.append({
                        "arc_id": su.get("arc_id", ""),
                        "volume_id": su.get("volume_id", ""),
                        "name": su.get("name", ""),
                        "chapters": su.get("chapters", []),
                        "phase": su.get("phase", ""),
                        "status": su.get("status", "planning"),
                        "completion_rate": su.get("completion_rate", 0.0),
                        "hook": str(su.get("hook", ""))[:100],
                        "residual_question": str(su.get("residual_question", ""))[:100],
                    })

        return {
            "total": len(arcs),
            "arcs": arcs[:20],  # Limit for context
        }

    def _tool_get_chapter_brief(self, chapter_number: int) -> dict:
        from src.novel.storage.file_manager import FileManager
        fm = FileManager(self.workspace)
        novel_data = fm.load_novel(self.novel_id)
        if not novel_data:
            return {"error": "小说不存在"}

        outline = novel_data.get("outline", {})
        chapters_outline = outline.get("chapters", [])

        # Find chapter brief in outline
        chapter_brief = None
        chapter_outline = None
        for ch in chapters_outline:
            if ch.get("chapter_number") == chapter_number:
                chapter_outline = ch
                chapter_brief = ch.get("chapter_brief", {})
                break

        if chapter_outline is None:
            return {"error": f"章节 {chapter_number} 不在大纲中"}

        result: dict = {
            "chapter_number": chapter_number,
            "title": chapter_outline.get("title", ""),
            "chapter_brief": chapter_brief or {},
        }

        # If chapter text exists, try to validate
        ch_data = fm.load_chapter(self.novel_id, chapter_number)
        if ch_data and chapter_brief:
            text = ch_data.get("full_text", "")
            if not text:
                text = fm.load_chapter_text(self.novel_id, chapter_number) or ""
            if text:
                result["has_text"] = True
                result["word_count"] = len(text)
                # Simple check without LLM — just report brief items
                brief_items = []
                for key, val in chapter_brief.items():
                    if val:
                        brief_items.append({"item": key, "expected": str(val)[:200]})
                result["brief_items"] = brief_items
            else:
                result["has_text"] = False
        else:
            result["has_text"] = ch_data is not None

        return result

    def _tool_get_knowledge_graph(self, character: str | None = None) -> dict:
        kg = self._get_knowledge_graph()
        if kg is None:
            return {"error": "知识图谱未初始化", "nodes": [], "edges": []}

        if character:
            # Find the character node by name
            char_id = None
            for node_id, attrs in kg.graph.nodes(data=True):
                if attrs.get("name") == character or node_id == character:
                    char_id = node_id
                    break

            if char_id is None:
                return {
                    "error": f"未找到角色: {character}",
                    "nodes": [],
                    "edges": [],
                }

            # Get relationships for this character
            rels = kg.get_relationships(char_id)
            node_attrs = kg.get_node(char_id) or {}

            # Collect related nodes
            related_ids = set()
            for r in rels:
                related_ids.add(r.get("source", ""))
                related_ids.add(r.get("target", ""))
            related_ids.discard(char_id)

            nodes = [{"id": char_id, **node_attrs}]
            for rid in list(related_ids)[:20]:
                n = kg.get_node(rid)
                if n:
                    nodes.append({"id": rid, **n})

            edges = []
            for r in rels[:20]:
                edges.append({
                    "source": r.get("source", ""),
                    "target": r.get("target", ""),
                    "type": r.get("type", ""),
                    "intensity": r.get("intensity", 0),
                    "chapter": r.get("chapter", 0),
                })

            return {
                "character": character,
                "nodes": nodes,
                "edges": edges,
            }

        # Return full graph summary
        all_characters = kg.get_nodes_by_type("character")
        all_factions = kg.get_nodes_by_type("faction")
        all_locations = kg.get_nodes_by_type("location")

        # Collect all edges
        edges = []
        for u, v, _key, data in kg.graph.edges(data=True, keys=True):
            edges.append({
                "source": u,
                "target": v,
                "type": data.get("type", data.get("edge_type", "")),
                "chapter": data.get("chapter", 0),
            })

        return {
            "characters": [{"id": c["id"], "name": c.get("name", "")} for c in all_characters[:30]],
            "factions": [{"id": f["id"], "name": f.get("name", "")} for f in all_factions[:10]],
            "locations": [{"id": loc["id"], "name": loc.get("name", "")} for loc in all_locations[:10]],
            "total_edges": len(edges),
            "edges": edges[:30],
        }

    def _tool_get_narrative_overview(self) -> dict:
        overview: dict = {}

        # 1. Debt statistics
        tracker = self._get_obligation_tracker()
        if tracker is not None:
            stats = tracker.get_debt_statistics()
            overview["debt_statistics"] = stats
        else:
            overview["debt_statistics"] = {
                "pending_count": 0, "fulfilled_count": 0,
                "overdue_count": 0, "abandoned_count": 0,
            }

        # 2. Arc progress
        arcs_result = self._tool_get_story_arcs()
        arcs = arcs_result.get("arcs", [])
        if arcs:
            completed = sum(1 for a in arcs if a.get("status") == "completed")
            in_progress = sum(1 for a in arcs if a.get("status") in ("active", "in_progress"))
            planning = sum(1 for a in arcs if a.get("status") == "planning")
            overview["arc_progress"] = {
                "total": len(arcs),
                "completed": completed,
                "in_progress": in_progress,
                "planning": planning,
            }
        else:
            overview["arc_progress"] = {"total": 0, "completed": 0, "in_progress": 0, "planning": 0}

        # 3. Novel basic info
        from src.novel.storage.file_manager import FileManager
        fm = FileManager(self.workspace)
        novel_data = fm.load_novel(self.novel_id)
        if novel_data:
            outline = novel_data.get("outline", {})
            total_chapters = len(outline.get("chapters", []))
            current_chapter = novel_data.get("current_chapter", 0)
            overview["novel_progress"] = {
                "current_chapter": current_chapter,
                "total_chapters": total_chapters,
                "completion_pct": round(current_chapter / total_chapters * 100, 1) if total_chapters else 0,
            }
        else:
            overview["novel_progress"] = {"current_chapter": 0, "total_chapters": 0, "completion_pct": 0}

        # 4. Knowledge graph summary
        kg = self._get_knowledge_graph()
        if kg is not None:
            overview["knowledge_graph"] = {
                "total_nodes": kg.graph.number_of_nodes(),
                "total_edges": kg.graph.number_of_edges(),
                "characters": len(kg.get_nodes_by_type("character")),
            }
        else:
            overview["knowledge_graph"] = {"total_nodes": 0, "total_edges": 0, "characters": 0}

        return overview

    # NOTE: _tool_rebuild_narrative removed with NarrativeRebuildService
    # (architecture-rework-2026 Phase 0). See registry comment above.

    def _tool_get_volume_settlement(self, chapter_number: int = 1) -> dict:
        from src.novel.services.volume_settlement import VolumeSettlement

        db = self._get_structured_db()
        outline = self._get_outline()
        vs = VolumeSettlement(db=db, outline=outline)
        result = vs.get_settlement_brief(chapter_number)
        # Ensure JSON-serializable
        return json.loads(json.dumps(result, ensure_ascii=False, default=str))

    def _tool_get_arc_status(self) -> dict:
        from src.novel.services.volume_settlement import VolumeSettlement

        db = self._get_structured_db()
        outline = self._get_outline()
        vs = VolumeSettlement(db=db, outline=outline)
        arcs = vs._get_active_arcs()
        # Parse chapters JSON for display
        for arc in arcs:
            if isinstance(arc.get("chapters"), str):
                try:
                    arc["chapters"] = json.loads(arc["chapters"])
                except (json.JSONDecodeError, TypeError):
                    arc["chapters"] = []
        return {"total": len(arcs), "arcs": arcs[:20]}

    def _tool_plan_chapters(self, num_chapters: int = 4, start_chapter: int | None = None) -> dict:
        """Plan chapter outlines without generating text."""
        from src.novel.pipeline import NovelPipeline
        from src.novel.storage.file_manager import FileManager

        pipe = NovelPipeline(workspace=self.workspace)
        fm = FileManager(self.workspace)

        if start_chapter is None:
            completed = fm.list_chapters(self.novel_id)
            start_chapter = (max(completed) + 1) if completed else 1

        end_chapter = start_chapter + min(num_chapters, 10) - 1
        project_path = str(Path(self.workspace) / "novels" / self.novel_id)

        try:
            return pipe.plan_chapters(
                project_path=project_path,
                start_chapter=start_chapter,
                end_chapter=end_chapter,
            )
        except Exception as exc:
            return {"error": f"大纲规划失败: {exc}"}

    def _tool_rename_chapter(self, chapter_number: int, new_title: str) -> dict:
        """Rename a chapter's title without touching its content."""
        from src.novel.storage.file_manager import FileManager

        novel_dir = Path(self.workspace) / "novels" / self.novel_id
        json_path = novel_dir / "chapters" / f"chapter_{chapter_number:03d}.json"

        if not json_path.exists():
            return {"error": f"第{chapter_number}章不存在"}

        # Update title in chapter json
        data = json.loads(json_path.read_text(encoding="utf-8"))
        old_title = data.get("title", f"第{chapter_number}章")
        data["title"] = new_title
        json_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # Also update outline if it exists
        try:
            fm = FileManager(self.workspace)
            novel_data = fm.load_novel(self.novel_id) or {}
            outline = novel_data.get("outline", {})
            for ch in outline.get("chapters", []):
                if ch.get("chapter_number") == chapter_number:
                    ch["title"] = new_title
                    break
            fm.save_novel(self.novel_id, novel_data)
        except Exception:
            pass

        return {
            "success": True,
            "chapter_number": chapter_number,
            "old_title": old_title,
            "new_title": new_title,
        }

    # ------------------------------------------------------------------
    # Smart-editor extras (changelog / rollback / impact / batch)
    # ------------------------------------------------------------------

    def _tool_get_change_history(
        self, limit: int = 20, change_type: str | None = None
    ) -> dict:
        from src.novel.services.edit_service import NovelEditService

        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 20
        limit = max(1, min(limit, 100))

        svc = NovelEditService(workspace=self.workspace)
        entries = svc.get_history(
            project_path=self._project_path,
            limit=limit,
            change_type=change_type,
        )

        # Truncate large value blobs for LLM context
        safe = []
        for e in entries:
            safe.append({
                "change_id": e.get("change_id", ""),
                "timestamp": e.get("timestamp", ""),
                "change_type": e.get("change_type", ""),
                "entity_type": e.get("entity_type", ""),
                "entity_id": e.get("entity_id"),
                "instruction": (e.get("instruction") or "")[:200] if e.get("instruction") else None,
                "effective_from_chapter": e.get("effective_from_chapter"),
                "reverted_change_id": e.get("reverted_change_id"),
                "old_value_preview": str(e.get("old_value"))[:200] if e.get("old_value") is not None else None,
                "new_value_preview": str(e.get("new_value"))[:200] if e.get("new_value") is not None else None,
            })
        return {"total": len(safe), "changes": safe}

    def _tool_rollback_change(self, change_id: str, force: bool = False) -> dict:
        from src.novel.services.edit_service import NovelEditService

        if not change_id or not isinstance(change_id, str):
            return {"error": "change_id 必填"}

        svc = NovelEditService(workspace=self.workspace)
        result = svc.rollback(
            project_path=self._project_path,
            change_id=change_id,
            force=bool(force),
        )
        # H1: rollback 改了 novel.json 与 changelog；丢弃缓存的 SQLite 句柄
        # 防止后续工具读到陈旧的角色快照/债务状态
        if result.status == "success":
            self.close()  # type: ignore[attr-defined]
        return {
            "status": result.status,
            "rollback_change_id": result.change_id,
            "reverted_change_id": change_id,
            "entity_type": result.entity_type,
            "entity_id": result.entity_id,
            "error": result.error,
            "reasoning": result.reasoning,
        }

    def _tool_analyze_change_impact(
        self,
        change_type: str,
        entity_type: str,
        effective_from_chapter: int,
        entity_id: str | None = None,
        details: dict | None = None,
    ) -> dict:
        from src.novel.services.impact_analyzer import (
            ChangeRequest,
            ImpactAnalyzer,
        )
        from src.novel.storage.file_manager import FileManager

        try:
            effective_from_chapter = int(effective_from_chapter)
        except (TypeError, ValueError):
            return {"error": "effective_from_chapter 必须是 >=1 的整数"}
        if effective_from_chapter < 1:
            return {"error": "effective_from_chapter 必须 >=1"}

        fm = FileManager(self.workspace)
        novel_data = fm.load_novel(self.novel_id)
        if novel_data is None:
            return {"error": f"小说不存在: {self.novel_id}"}

        try:
            req = ChangeRequest(
                change_type=change_type,
                entity_type=entity_type,
                entity_id=entity_id,
                effective_from_chapter=effective_from_chapter,
                details=details or {},
            )
        except Exception as exc:
            return {"error": f"参数无效: {exc}"}

        result = ImpactAnalyzer().analyze(novel_data, req)
        return {
            "severity": result.severity,
            "summary": result.summary,
            "affected_chapters": result.affected_chapters[:30],
            "conflicts": result.conflicts[:20],
            "warnings": result.warnings[:20],
        }

    def _tool_batch_edit_settings(
        self,
        changes: list,
        dry_run: bool = False,
        stop_on_failure: bool = False,
    ) -> dict:
        from src.novel.services.edit_service import NovelEditService

        if not isinstance(changes, list) or not changes:
            return {"error": "changes 必须是非空列表"}
        # Cap to avoid runaway tool calls
        if len(changes) > 50:
            return {"error": f"changes 数量超过上限 50（实际 {len(changes)}）"}
        # H3: payload 体积上限
        try:
            payload_bytes = len(
                json.dumps(changes, ensure_ascii=False).encode("utf-8")
            )
        except (TypeError, ValueError) as exc:
            return {"error": f"changes 不是合法 JSON 结构: {exc}"}
        if payload_bytes > self._BATCH_EDIT_MAX_PAYLOAD_BYTES:
            return {
                "error": (
                    f"changes 体积 {payload_bytes} 字节超过上限 "
                    f"{self._BATCH_EDIT_MAX_PAYLOAD_BYTES}"
                )
            }

        svc = NovelEditService(workspace=self.workspace)
        results = svc.batch_edit(
            project_path=self._project_path,
            changes=changes,
            dry_run=bool(dry_run),
            stop_on_failure=bool(stop_on_failure),
        )

        # H2: summary 动态聚合所有出现过的状态，避免 EditResult 扩展新状态时漏报
        summary: dict[str, int] = {}
        items = []
        for r in results:
            summary[r.status] = summary.get(r.status, 0) + 1
            items.append({
                "change_id": r.change_id,
                "status": r.status,
                "change_type": r.change_type,
                "entity_type": r.entity_type,
                "entity_id": r.entity_id,
                "effective_from_chapter": r.effective_from_chapter,
                "error": r.error,
            })

        success_count = summary.get("success", 0)
        failed_count = summary.get("failed", 0)
        partial_failure = success_count > 0 and failed_count > 0

        # H1: 真实落盘且至少有一条成功 → 丢弃 SQLite 缓存
        if not dry_run and success_count > 0:
            self.close()  # type: ignore[attr-defined]

        return {
            "dry_run": bool(dry_run),
            "total": len(results),
            "summary": summary,
            "partial_failure": partial_failure,
            "results": items,
        }

    def _tool_get_foreshadowing_graph(
        self, current_chapter: int | None = None, threshold: int = 10
    ) -> dict:
        try:
            threshold = int(threshold)
        except (TypeError, ValueError):
            threshold = 10
        threshold = max(1, threshold)

        # Resolve current_chapter from novel.json if not given
        if current_chapter is None:
            try:
                novel_json = Path(self._project_path) / "novel.json"
                if novel_json.exists():
                    data = json.loads(novel_json.read_text("utf-8"))
                    current_chapter = int(data.get("current_chapter", 0) or 0)
            except Exception:
                current_chapter = 0
        try:
            current_chapter = int(current_chapter or 0)
        except (TypeError, ValueError):
            current_chapter = 0
        # H3: 拒绝负数章节，避免 is_forgotten 计算异常
        current_chapter = max(0, current_chapter)

        graph = self._get_knowledge_graph()
        if graph is None:
            return {"error": "知识图谱未初始化", "stats": {}, "pending": []}

        try:
            stats = graph.get_foreshadowing_stats()
        except Exception as exc:
            log.warning("get_foreshadowing_stats failed: %s", exc)
            stats = {}

        pending: list[dict] = []
        try:
            raw_pending = graph.get_pending_foreshadowings(current_chapter)
            for f in raw_pending[:30]:
                pending.append({
                    "foreshadowing_id": f.get("foreshadowing_id", ""),
                    "content": str(f.get("content", ""))[:200],
                    "planted_chapter": f.get("planted_chapter"),
                    "target_chapter": f.get("target_chapter"),
                    "chapters_since_plant": f.get("chapters_since_plant"),
                    "last_mentioned_chapter": f.get("last_mentioned_chapter"),
                    "is_forgotten": bool(f.get("is_forgotten")),
                })
        except Exception as exc:
            log.warning("get_pending_foreshadowings failed: %s", exc)

        forgotten_count = sum(1 for f in pending if f["is_forgotten"])
        return {
            "current_chapter": current_chapter,
            "threshold": threshold,
            "stats": stats,
            "forgotten_in_pending": forgotten_count,
            "pending": pending,
        }
