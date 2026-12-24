"""Chapter & novel core operation tools mixin for AgentToolExecutor."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class ChapterToolsMixin:
    """Mixin providing chapter read/write/generate/publish/search tools."""

    workspace: str
    novel_id: str
    _project_path: str

    def _tool_read_chapter(self, chapter_number: int) -> dict:
        from src.novel.storage.file_manager import FileManager
        fm = FileManager(self.workspace)
        ch = fm.load_chapter(self.novel_id, chapter_number)
        if not ch:
            return {"error": f"章节 {chapter_number} 不存在"}
        text = ch.get("full_text", "")
        if not text:
            text = fm.load_chapter_text(self.novel_id, chapter_number) or ""
        return {
            "chapter_number": chapter_number,
            "title": ch.get("title", ""),
            "word_count": ch.get("word_count", 0),
            "text": text[:3000],  # Limit for context
            "text_truncated": len(text) > 3000,
        }

    def _tool_edit_setting(self, instruction: str, effective_from_chapter: int | None = None) -> dict:
        from src.novel.services.edit_service import NovelEditService
        svc = NovelEditService(workspace=self.workspace)
        result = svc.edit(
            project_path=self._project_path,
            instruction=instruction,
            effective_from_chapter=effective_from_chapter,
        )
        return {
            "status": result.status,
            "change_type": result.change_type,
            "entity_type": result.entity_type,
            "old_value": str(result.old_value)[:500] if result.old_value else None,
            "new_value": str(result.new_value)[:500] if result.new_value else None,
            "reasoning": result.reasoning,
        }

    def _tool_rewrite_chapter(self, feedback_text: str, chapter_number: int) -> dict:
        # Guard: refuse to rewrite published chapters
        from src.novel.storage.file_manager import FileManager
        fm = FileManager(self.workspace)
        novel_data = fm.load_novel(self.novel_id)
        if novel_data:
            published = set(novel_data.get("published_chapters", []))
            if chapter_number in published:
                return {
                    "error": f"第{chapter_number}章已发布，不能自动重写。"
                    "如需修改已发布章节，请先取消发布（publish_chapters），或手动编辑。",
                    "status": "refused",
                    "reason": "chapter_published",
                }

        from src.novel.pipeline import NovelPipeline
        pipe = NovelPipeline(workspace=self.workspace)
        result = pipe.apply_feedback(
            project_path=self._project_path,
            feedback_text=feedback_text,
            chapter_number=chapter_number,
            dry_run=False,
        )
        analysis = result.get("analysis", {})
        return {
            "status": "completed",
            "chapters_rewritten": result.get("rewritten_chapters", []),
            "feedback_type": analysis.get("feedback_type", ""),
        }

    def _tool_generate_chapters(self, num_chapters: int = 1, start_chapter: int | None = None) -> dict:
        """Generate new chapters using the full pipeline."""
        from src.novel.pipeline import NovelPipeline
        from src.novel.storage.file_manager import FileManager

        # Cap num_chapters to prevent very long runs
        num_chapters = max(1, min(num_chapters, 10))

        pipe = NovelPipeline(workspace=self.workspace)
        fm = FileManager(self.workspace)

        # Auto-detect start chapter
        if start_chapter is None:
            completed = fm.list_chapters(self.novel_id)
            start_chapter = (max(completed) + 1) if completed else 1

        end_chapter = start_chapter + num_chapters - 1

        try:
            result = pipe.generate_chapters(
                project_path=self._project_path,
                start_chapter=start_chapter,
                end_chapter=end_chapter,
                silent=True,
            )

            generated = result.get("chapters_generated", [])
            errors = result.get("errors", [])

            summary: dict[str, Any] = {
                "success": True,
                "chapters_generated": generated,
                "total_generated": len(generated),
                "start_chapter": start_chapter,
                "end_chapter": end_chapter,
            }

            if errors:
                summary["warnings"] = [e.get("message", str(e)) if isinstance(e, dict) else str(e) for e in errors[:3]]

            # Include brief quality info if available
            debt_stats = result.get("debt_statistics")
            if debt_stats:
                summary["debt_statistics"] = debt_stats

            return summary
        except Exception as exc:
            return {
                "success": False,
                "error": f"章节生成失败: {exc}",
                "start_chapter": start_chapter,
                "end_chapter": end_chapter,
            }

    def _tool_resize_novel(self, new_total: int) -> dict:
        from src.novel.pipeline import NovelPipeline
        pipe = NovelPipeline(workspace=self.workspace)
        return pipe.resize_novel(self._project_path, new_total)

    def _tool_publish_chapters(self, chapters: list, published: bool = True) -> dict:
        from src.novel.storage.file_manager import FileManager
        fm = FileManager(self.workspace)
        data = fm.load_novel(self.novel_id)
        if not data:
            return {"error": f"小说不存在: {self.novel_id}"}
        pub_set = set(data.get("published_chapters", []))
        for ch in chapters:
            if published:
                pub_set.add(ch)
            else:
                pub_set.discard(ch)
        data["published_chapters"] = sorted(pub_set)
        fm.save_novel(self.novel_id, data)
        return {"published_chapters": data["published_chapters"]}

    def _tool_proofread_chapter(self, chapter_number: int) -> dict:
        from src.novel.pipeline import NovelPipeline
        pipe = NovelPipeline(workspace=self.workspace)
        result = pipe.proofread_chapter(self._project_path, chapter_number)
        # proofread_chapter returns list[dict] directly, not a dict with "issues" key
        issues = result if isinstance(result, list) else result.get("issues", [])
        return {
            "chapter_number": chapter_number,
            "total_issues": len(issues),
            "issues": issues[:10],  # Limit
        }

    def _tool_get_novel_info(self) -> dict:
        from src.novel.storage.file_manager import FileManager
        fm = FileManager(self.workspace)
        data = fm.load_novel(self.novel_id)
        if not data:
            return {"error": f"小说不存在: {self.novel_id}"}
        outline = data.get("outline", {})
        chapters = outline.get("chapters", [])
        characters = data.get("characters", [])
        return {
            "title": data.get("title", ""),
            "genre": data.get("genre", ""),
            "status": data.get("status", ""),
            "total_chapters": len(chapters),
            "current_chapter": data.get("current_chapter", 0),
            "target_words": data.get("target_words", 0),
            "published_chapters": data.get("published_chapters", []),
            "characters": [{"name": c.get("name"), "role": c.get("role")} for c in characters[:15]],
            "synopsis": data.get("synopsis", "")[:500],
        }

    def _tool_search_chapters(self, keyword: str) -> dict:
        results = []
        chapters_dir = Path(self.workspace) / "novels" / self.novel_id / "chapters"
        if chapters_dir.exists():
            for p in sorted(chapters_dir.glob("chapter_*.json")):
                try:
                    ch = json.loads(p.read_text(encoding="utf-8"))
                    text = ch.get("full_text", "")
                    if not text:
                        txt_path = p.with_suffix(".txt")
                        if txt_path.exists():
                            text = txt_path.read_text(encoding="utf-8")
                    if keyword in text:
                        # Find context around keyword
                        idx = text.index(keyword)
                        start = max(0, idx - 50)
                        end = min(len(text), idx + len(keyword) + 50)
                        num = int(p.stem.split("_")[1])
                        results.append({
                            "chapter_number": num,
                            "title": ch.get("title", ""),
                            "context": f"...{text[start:end]}...",
                        })
                except Exception:
                    continue
        return {"keyword": keyword, "matches": results[:20]}

    def _tool_reply_to_user(self, message: str) -> dict:
        return {"reply": message}
