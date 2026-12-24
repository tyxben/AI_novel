"""Quality verification, critique, refine, reflexion, and health tools mixin."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger("novel.agent_chat")


class QualityToolsMixin:
    """Mixin providing verify, critique/review, refine, reflexion, and health tools."""

    workspace: str
    novel_id: str
    _project_path: str

    # H4: 健康度仪表盘只对 LLM 暴露顶层指标，避免下钻明细把 token 吃光
    _HEALTH_TOPLEVEL_KEYS = (
        "overall_health_score",
        "foreshadowing_collection_rate",
        "foreshadowing_total",
        "foreshadowing_collected",
        "foreshadowing_forgotten",
        "milestone_completion_rate",
        "milestone_total",
        "milestone_completed",
        "milestone_overdue",
        "character_coverage",
        "character_total",
        "character_active",
        "entity_consistency_score",
        "entity_conflict_count",
        "debt_health",
        "debt_total",
        "debt_overdue",
    )

    # ------------------------------------------------------------------
    # Self-Refine / Reflexion helpers
    # ------------------------------------------------------------------

    def _load_chapter_text(self, chapter_number: int) -> str | None:
        from src.novel.storage.file_manager import FileManager

        fm = FileManager(self.workspace)
        ch = fm.load_chapter(self.novel_id, chapter_number) or {}
        text = ch.get("full_text") or ""
        if not text:
            text = fm.load_chapter_text(self.novel_id, chapter_number) or ""
        return text or None

    def _llm_for_critic(self):
        """构造 critic/refine/reflexion 用的 LLM 客户端。"""
        from src.llm.llm_client import create_llm_client

        # 复用 novel.json 的 config，drop 掉 stale provider 用 auto-detect
        try:
            novel_json = Path(self._project_path) / "novel.json"
            if novel_json.exists():
                cfg = json.loads(novel_json.read_text("utf-8"))
                llm_cfg = (cfg.get("config", {}) or {}).get("llm", {}) or {}
            else:
                llm_cfg = {}
        except Exception:
            llm_cfg = {}
        return create_llm_client(llm_cfg)

    def _global_banned_phrases(self) -> list[str]:
        """读 ``NovelConfig.quality.ai_flavor_hard_ban``（**只取硬禁**）。

        软观察 watchlist 不参与 verifier，由 Reviewer 按场景判断。
        优先 ``config.yaml`` 用户配置；不可用时回退 schema 默认。
        """
        from src.novel.config import NovelConfig, load_novel_config

        try:
            cfg = load_novel_config(config_path="config.yaml")
        except Exception:
            cfg = NovelConfig()
        hard = list(cfg.quality.ai_flavor_hard_ban or [])
        if not hard:
            # 用户显式清空过 → 用 schema 默认，工具才有意义
            hard = list(NovelConfig().quality.ai_flavor_hard_ban)
        # 去重保留顺序
        seen: set[str] = set()
        result: list[str] = []
        for p in hard:
            if p and p not in seen:
                result.append(p)
                seen.add(p)
        return result

    def _global_watchlist(self) -> dict[str, int]:
        """读 ``NovelConfig.quality.ai_flavor_watchlist``。供 critic 用。"""
        from src.novel.config import NovelConfig, load_novel_config

        try:
            cfg = load_novel_config(config_path="config.yaml")
        except Exception:
            cfg = NovelConfig()
        wl = dict(cfg.quality.ai_flavor_watchlist or {})
        if not wl:
            wl = dict(NovelConfig().quality.ai_flavor_watchlist)
        return wl

    # ------------------------------------------------------------------
    # Quality tools
    # ------------------------------------------------------------------

    def _tool_verify_chapter(
        self,
        chapter_number: int,
        target_words: int | None = None,
        extra_banned: list | None = None,
    ) -> dict:
        from src.novel.services.chapter_verifier import ChapterVerifier

        text = self._load_chapter_text(chapter_number)
        if text is None:
            return {"error": f"章节 {chapter_number} 不存在或为空"}

        banned = list(self._global_banned_phrases())
        if extra_banned and isinstance(extra_banned, list):
            banned += [str(p) for p in extra_banned if p]

        # 查本章应兑现的债务和应回收的伏笔
        debts: list[dict] = []
        try:
            tracker = self._get_obligation_tracker()  # type: ignore[attr-defined]
            if tracker is not None:
                source = (
                    list(tracker._mem_store.values())
                    if tracker._mem_store is not None
                    else (tracker.db.query_debts() if tracker.db else [])
                )
                debts = [
                    d for d in source
                    if d.get("status") in ("pending", "overdue")
                    and (
                        d.get("source_chapter", 0) <= chapter_number
                    )
                ][:5]
        except Exception as exc:
            log.warning("verify_chapter: load debts failed: %s", exc)

        forsh: list[dict] = []
        try:
            graph = self._get_knowledge_graph()  # type: ignore[attr-defined]
            if graph is not None:
                forsh = [
                    f for f in graph.get_pending_foreshadowings(chapter_number)
                    if f.get("is_forgotten")
                ][:5]
        except Exception as exc:
            log.warning("verify_chapter: load foreshadowings failed: %s", exc)

        report = ChapterVerifier().verify(
            text,
            must_fulfill_debts=debts,
            must_collect_foreshadowings=forsh,
            banned_phrases=banned,
            target_words=target_words,
        )
        return {
            "chapter_number": chapter_number,
            "passed": report.passed,
            "word_count": report.word_count,
            "high_severity_count": report.high_severity_count,
            "failures": [
                {
                    "rule": f.rule,
                    "severity": f.severity,
                    "detail": f.detail[:300],
                }
                for f in report.failures[:20]
            ],
            "checked": {
                "debts": len(debts),
                "foreshadowings": len(forsh),
                "banned_phrases": len(banned),
                "target_words": target_words,
            },
        }

    def _tool_critique_chapter(self, chapter_number: int) -> dict:
        from src.novel.agents.reviewer import Reviewer
        from src.novel.storage.file_manager import FileManager

        text = self._load_chapter_text(chapter_number)
        if text is None:
            return {"error": f"章节 {chapter_number} 不存在或为空"}

        fm = FileManager(self.workspace)
        novel_data = fm.load_novel(self.novel_id) or {}
        outline_chs = (novel_data.get("outline") or {}).get("chapters") or []
        ch_outline = next(
            (c for c in outline_chs if c.get("chapter_number") == chapter_number),
            {},
        )
        prev_text = self._load_chapter_text(chapter_number - 1) or ""

        try:
            llm = self._llm_for_critic()
        except Exception as exc:
            return {"error": f"无可用 LLM: {exc}"}

        watchlist = self._global_watchlist()
        reviewer = Reviewer(llm, watchlist=watchlist or None)
        result = reviewer.review(
            text,
            chapter_number=chapter_number,
            chapter_title=ch_outline.get("title", ""),
            chapter_goal=ch_outline.get("goal", ""),
            previous_tail=prev_text[-500:] if prev_text else "",
        )
        return {
            "chapter_number": chapter_number,
            "need_rewrite": result.need_rewrite,
            "needs_refine": result.needs_refine,
            "high_severity_count": result.high_severity_count,
            "medium_severity_count": result.medium_severity_count,
            "strengths": result.strengths[:5],
            "issues": [
                {
                    "type": i.type,
                    "severity": i.severity,
                    "quote": i.quote,
                    "reason": i.reason,
                }
                for i in result.issues[:10]
            ],
            "specific_revisions": [
                {"target": r.target, "suggestion": r.suggestion}
                for r in result.specific_revisions[:8]
            ],
            "style_overuse_hits": result.style_overuse_hits[:15],
            "consistency_flags": [f.model_dump() for f in result.consistency_flags[:10]],
            "overall_assessment": result.overall_assessment[:500],
        }

    # Alias: new canonical name per Phase 2-β design
    def _tool_review_chapter(self, chapter_number: int) -> dict:
        return self._tool_critique_chapter(chapter_number)

    def _tool_refine_chapter(
        self,
        chapter_number: int,
        enable_critic: bool = True,
        **_legacy: Any,  # swallow deprecated max_verify_retries / max_refine_iters
    ) -> dict:
        """单轮审阅工具（Phase 0 档 4b：零自动重写）。

        出一份 ``RefineReport``（verifier + critic 结构化报告），**不改章节正文、
        不落盘**。作者读完报告若决定重写，显式调用 ``rewrite_chapter`` 工具。
        """
        from src.novel.agents.reviewer import Reviewer
        from src.novel.services.chapter_verifier import ChapterVerifier
        from src.novel.services.refine_loop import RefineConfig, run_refine_loop
        from src.novel.storage.file_manager import FileManager

        text = self._load_chapter_text(chapter_number)
        if text is None:
            return {"error": f"章节 {chapter_number} 不存在或为空"}

        fm = FileManager(self.workspace)
        novel_data = fm.load_novel(self.novel_id) or {}
        # 即使是单轮只读报告，发布章节我们也拒绝产生建议（保持既有契约）
        if chapter_number in set(novel_data.get("published_chapters") or []):
            return {
                "error": f"第{chapter_number}章已发布，不能 refine。请先取消发布。",
                "status": "refused",
            }

        outline_chs = (novel_data.get("outline") or {}).get("chapters") or []
        ch_outline = next(
            (c for c in outline_chs if c.get("chapter_number") == chapter_number),
            {},
        )
        prev_text = self._load_chapter_text(chapter_number - 1) or ""

        # critic 需要 LLM；verifier 不用。enable_critic=False 时允许缺失 LLM。
        llm = None
        if enable_critic:
            try:
                llm = self._llm_for_critic()
            except Exception as exc:
                return {"error": f"无可用 LLM: {exc}"}

        def _draft_fn() -> str:
            return text

        # Gather verify constraints (same as verify_chapter)
        banned = self._global_banned_phrases()
        debts: list[dict] = []
        try:
            tracker = self._get_obligation_tracker()  # type: ignore[attr-defined]
            if tracker is not None:
                source = (
                    list(tracker._mem_store.values())
                    if tracker._mem_store is not None
                    else (tracker.db.query_debts() if tracker.db else [])
                )
                debts = [
                    d for d in source
                    if d.get("status") in ("pending", "overdue")
                    and d.get("source_chapter", 0) <= chapter_number
                ][:3]
        except Exception:
            pass
        forsh: list[dict] = []
        try:
            graph = self._get_knowledge_graph()  # type: ignore[attr-defined]
            if graph is not None:
                forsh = [
                    f for f in graph.get_pending_foreshadowings(chapter_number)
                    if f.get("is_forgotten")
                ][:3]
        except Exception:
            pass

        watchlist = self._global_watchlist()
        critic = (
            Reviewer(llm, watchlist=watchlist or None)
            if (enable_critic and llm is not None)
            else None
        )
        config = RefineConfig(enable_critic=bool(enable_critic and critic is not None))

        trace = run_refine_loop(
            draft_fn=_draft_fn,
            verifier=ChapterVerifier(),
            critic=critic,
            must_fulfill_debts=debts,
            must_collect_foreshadowings=forsh,
            banned_phrases=banned,
            target_words=ch_outline.get("estimated_words"),
            prev_chapter_text=prev_text,
            chapter_number=chapter_number,
            chapter_title=ch_outline.get("title", ""),
            chapter_goal=ch_outline.get("goal", ""),
            config=config,
        )

        report = trace.report
        report_dict = report.model_dump() if report is not None else {}

        # 不落盘。保留几个高频字段便于调用者直接读取，不再有 refine_iterations
        # 概念（单轮固定，字段保留为 1 兼容老前端）。
        return {
            "chapter_number": chapter_number,
            "changed": False,
            "before_words": len(text),
            "after_words": len(text),
            "verify_passed": trace.verify_passed,
            "critic_passed": trace.critic_passed,
            "refine_iterations": 1,  # 兼容字段：单轮固定 1，不再代表重写次数
            "verify_attempts": len(trace.verify_attempts),
            "critique_attempts": len(trace.critique_attempts),
            "sanitize_actions": trace.sanitize_actions,
            "opening_duplicate_flagged": trace.opening_duplicate_flagged,
            "total_llm_calls": trace.total_llm_calls,
            "notes": trace.notes[-5:],
            "report": report_dict,
            "recommended_action": report_dict.get("recommended_action", "accept"),
        }

    def _tool_get_reflexion_log(
        self, start_chapter: int | None = None, end_chapter: int | None = None
    ) -> dict:
        from src.novel.services.reflexion_memory import ReflexionMemory

        memory = ReflexionMemory(self._project_path)
        all_entries = memory.get_all()

        if start_chapter is not None:
            try:
                start = int(start_chapter)
                all_entries = [e for e in all_entries if e.chapter_number >= start]
            except (TypeError, ValueError):
                pass
        if end_chapter is not None:
            try:
                end = int(end_chapter)
                all_entries = [e for e in all_entries if e.chapter_number <= end]
            except (TypeError, ValueError):
                pass

        return {
            "total": len(all_entries),
            "entries": [
                {
                    "chapter_number": e.chapter_number,
                    "chapter_type": e.chapter_type,
                    "what_worked": e.what_worked,
                    "what_failed": e.what_failed,
                    "lesson": e.lesson,
                    "next_action": e.next_action,
                    "user_edited": e.user_edited,
                    "created_at": e.created_at,
                }
                for e in all_entries[:50]
            ],
        }

    def _tool_get_health_dashboard(self) -> dict:
        from src.novel.pipeline import NovelPipeline

        pipe = NovelPipeline(workspace=self.workspace)
        try:
            report = pipe.get_health_report(self._project_path)
        except Exception as exc:
            return {"error": f"健康度计算失败: {exc}"}

        metrics = report.get("metrics", {}) or {}
        text = report.get("report", "") or ""

        # H4: 白名单顶层指标；其余下钻明细折叠
        top = {k: metrics[k] for k in self._HEALTH_TOPLEVEL_KEYS if k in metrics}
        details_truncated = any(k not in self._HEALTH_TOPLEVEL_KEYS for k in metrics)

        return {
            "overall_health_score": metrics.get("overall_health_score"),
            "metrics": top,
            "details_truncated": details_truncated,
            "report": text[:2000],
        }
