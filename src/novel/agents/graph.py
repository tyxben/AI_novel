"""LangGraph 条件状态图构建 — Writers' Room 小说创作引擎。

真实条件状态图拓扑::

    chapter_planner (编剧室节拍规划)
      → writer (作家整章一气呵成初稿)
      → line_editor (文字编辑去口语化与书面提纯; budget_mode 跳过)
      → post_writer (确定性清洗 + 章内去重，位于审稿之前!)
      → reviewer (主编 10 项 checklist 审稿)
      → review_triage (分级路由节点：决定回流或定稿，保护写回隔离)
      ──[conditional_edges: _route_after_triage]──▶
         ├── "replan"    → chapter_planner (结构/衔接/严重重复 high，每章 ≤1 次，写回尚未跑、零记忆污染!)
         ├── "line_edit" → line_editor     (口语化/文风 high，每章 ≤1 次，不重写剧情!)
         └── "commit"    → state_writeback (定稿后唯一一次合并提取与写回) → END

设计保障：
1. ``state_writeback`` 严格处于条件边之后，任何被判废的初稿均零写回、零记忆库污染；
2. 若 replan 后 Writer 产出为空，``review_triage`` 自动恢复 ``best_draft_snapshot``（首轮可用稿件）并走 commit；
3. 运行时不可序列化句柄经由 LangGraph ``config={"configurable": {"runtime": ChapterRuntime}}`` 注入；
4. 无 LangGraph 时 ``_ChapterRunner`` 复用完全相同的 ``review_triage_node`` + ``_route_after_triage`` 语义。
"""

from __future__ import annotations

import inspect
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Optional

try:
    from langchain_core.runnables import RunnableConfig
except ImportError:  # pragma: no cover
    RunnableConfig = dict  # type: ignore[misc, assignment]

from src.novel.agents.state import NovelState
from src.novel.models.critique_result import triage_issues

log = logging.getLogger("novel")

# ---------------------------------------------------------------------------
# Lazy LangGraph import
# ---------------------------------------------------------------------------

_LANGGRAPH_AVAILABLE = False

try:
    from langgraph.graph import END, StateGraph

    _LANGGRAPH_AVAILABLE = True
except ImportError:
    log.debug("langgraph 未安装，将使用顺序条件执行 fallback")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _call_node(node_fn: Callable, state: dict, config: dict | None = None) -> dict:
    """兼容接收 ``(state)`` 与 ``(state, config)`` 两类签名的节点函数。"""
    try:
        sig = inspect.signature(node_fn)
        params = list(sig.parameters.values())
        accepts_config = len(params) >= 2 or any(
            p.kind == inspect.Parameter.VAR_POSITIONAL
            or p.kind == inspect.Parameter.VAR_KEYWORD
            for p in params
        )
    except (TypeError, ValueError):
        accepts_config = False

    if accepts_config:
        return node_fn(state, config)
    return node_fn(state)


def _merge_state(base: dict, update: dict) -> dict:
    """Merge node output into state, respecting Annotated[list, operator.add] fields."""
    additive_fields = {"decisions", "errors", "completed_nodes"}
    merged = dict(base)
    for key, value in (update or {}).items():
        if key in additive_fields and isinstance(value, list):
            existing = merged.get(key, [])
            if isinstance(existing, list):
                merged[key] = existing + value
            else:
                merged[key] = value
        else:
            merged[key] = value
    return merged


# ---------------------------------------------------------------------------
# Review triage node & conditional router
# ---------------------------------------------------------------------------


def review_triage_node(state: dict, config: Optional[RunnableConfig] = None) -> dict[str, Any]:
    """审稿后分级决策节点（位于 state_writeback 之前，保障写回隔离）。

    路由优先级：
    1. 若 replan 后 Writer 未产出有效文本，自动恢复 ``best_draft_snapshot`` 并走 ``commit``；
    2. ``chapter_structure`` + ``severity=high`` 且本章 ``replan_count < max_replan`` → ``replan``；
    3. ``prose`` (口语化/对话/套话) + ``severity=high`` 且 ``line_edit_count < max_line_edit``
       且非 ``budget_mode`` 且启用了精修 → ``line_edit``；
    4. 其余情况 → ``commit``（放行进入 ``state_writeback``）。
    """
    runtime = (config or {}).get("configurable", {}).get("runtime") if isinstance(config, dict) else None
    max_replan = int(getattr(runtime, "max_replan", 1) if runtime is not None else 1)
    max_line_edit = int(getattr(runtime, "max_line_edit", 1) if runtime is not None else 1)
    enable_line_edit = bool(getattr(runtime, "enable_line_edit", True) if runtime is not None else True)

    ch_num = int(state.get("current_chapter") or 1)
    current_text = state.get("current_chapter_text") or ""
    quality = state.get("current_chapter_quality") or {}
    best_snapshot = state.get("best_draft_snapshot")

    # 兜底恢复：若 replan 轮 Writer 未产文本，恢复首轮可用快照并补记首轮 outline 级问题再提交
    if not current_text and isinstance(best_snapshot, dict) and best_snapshot.get("text"):
        log.warning("第%d章 replan 未产出有效文本，图内自动恢复首轮稿件快照", ch_num)
        outline_issues_update: list[dict] = [
            it for it in (state.get("outline_level_issues") or [])
            if not (isinstance(it, dict) and it.get("chapter_number") == ch_num)
        ]
        snap_quality = best_snapshot.get("quality")
        snap_issues = snap_quality.get("issues") if isinstance(snap_quality, dict) else None
        if snap_issues:
            snap_buckets = triage_issues(snap_issues)
            cur_vol = state.get("current_volume")
            for e in snap_buckets["outline"]:
                outline_issues_update.append({
                    "chapter_number": ch_num,
                    "volume": cur_vol,
                    "type": e["type"],
                    "severity": e["severity"],
                    "reason": e["reason"][:200],
                })
        return {
            "current_chapter_text": best_snapshot["text"],
            "current_chapter_quality": snap_quality,
            "current_scenes": best_snapshot.get("scenes"),
            "current_chapter_brief": best_snapshot.get("brief"),
            "current_beat_sheet": best_snapshot.get("beat_sheet"),
            "outline_level_issues": outline_issues_update,
            "review_route": "commit",
            "replan_feedback": [],
            "line_edit_feedback": [],
            "decisions": [{
                "agent": "GraphRouter",
                "step": "replan_rollback",
                "decision": f"第{ch_num}章 replan 无有效正文，已恢复首轮稿件定稿",
                "reason": "保障 replan 绝不劣于首轮结果",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }],
            "completed_nodes": ["review_triage"],
        }

    # 无文本且无快照，直接走 commit 结束
    if not current_text:
        return {
            "review_route": "commit",
            "completed_nodes": ["review_triage"],
        }

    issues = quality.get("issues") if isinstance(quality, dict) else None
    if not issues:
        return {
            "review_route": "commit",
            "replan_feedback": [],
            "line_edit_feedback": [],
            "completed_nodes": ["review_triage"],
        }

    buckets = triage_issues(issues)

    # 读取并复制 replan_counts，避免原地修改引发状态竞态
    replan_counts = dict(state.get("replan_counts") or {})
    used_replan = int(replan_counts.get(ch_num, replan_counts.get(str(ch_num), 0)) or 0)
    used_line_edit = int(state.get("line_edit_count") or 0)
    budget_mode = bool(state.get("budget_mode", False))
    can_replan = used_replan < max_replan
    can_line_edit = (used_line_edit < max_line_edit) and enable_line_edit and (not budget_mode)

    # --- System One（真·Jev）结构化审稿路由 Choice ---
    # 仅消费 ~150 tokens 的结构化 issue 列表，在无 high 硬触发但累计多条 medium 问题时
    # 做出智能仲裁（升级 line_edit 或 replan），避免机械放行带病稿件。
    jev_triage_data: dict[str, Any] | None = None
    decision_gate = getattr(runtime, "decision_gate", None) if runtime is not None else None
    if (
        decision_gate is not None
        and hasattr(decision_gate, "route_review_triage")
        and (can_replan or can_line_edit)
    ):
        try:
            jev_choice = decision_gate.route_review_triage(
                issues,
                can_replan=can_replan,
                can_line_edit=can_line_edit,
            )
            jev_route_key = jev_choice.best_option.split("：", 1)[0].split(":", 1)[0].strip().lower()
            jev_triage_data = {
                "recommended_route": jev_route_key,
                "confidence": round(jev_choice.confidence, 4),
                "latency_ms": round(jev_choice.latency_ms, 1),
            }
            # 若规则层无 high 触发，但存在 ≥2 条 medium 级问题且 Jev 高置信建议返工，则采纳智能路由
            if not buckets["replan_triggers"] and not buckets.get("line_edit_triggers"):
                med_issues = [
                    i for i in issues
                    if isinstance(i, dict) and str(i.get("severity") or "").lower() == "medium"
                ]
                if len(med_issues) >= 2:
                    if jev_route_key == "replan" and can_replan and jev_choice.confidence >= 0.80:
                        buckets["replan_triggers"] = [
                            {"type": str(i.get("type") or "logic"), "reason": str(i.get("reason") or "")}
                            for i in med_issues[:6]
                        ]
                        log.info(
                            "第%d章 System One 审稿路由仲裁升级 replan（%d条medium问题, conf=%.2f, %.0fms）",
                            ch_num, len(med_issues), jev_choice.confidence, jev_choice.latency_ms,
                        )
                    elif jev_route_key == "line_edit" and can_line_edit and jev_choice.confidence >= 0.75:
                        buckets["line_edit_triggers"] = [
                            {"type": str(i.get("type") or "prose_register"), "reason": str(i.get("reason") or "")}
                            for i in med_issues[:6]
                        ]
                        log.info(
                            "第%d章 System One 审稿路由仲裁升级 line_edit（%d条medium问题, conf=%.2f, %.0fms）",
                            ch_num, len(med_issues), jev_choice.confidence, jev_choice.latency_ms,
                        )
        except Exception as exc:
            log.warning("第%d章 System One 审稿路由异常，回退确定性路由: %s", ch_num, exc)

    # --- 分支 1：结构/连续性/跨章重复 high → 图内回流 chapter_planner ---
    if buckets["replan_triggers"] and can_replan:
        replan_counts.pop(str(ch_num), None)
        replan_counts[ch_num] = used_replan + 1
        feedback_list = [f"[{t['type']}] {t['reason']}" for t in buckets["replan_triggers"][:8]]
        snapshot = best_snapshot or {
            "text": current_text,
            "quality": quality,
            "scenes": state.get("current_scenes"),
            "brief": state.get("current_chapter_brief"),
            "beat_sheet": state.get("current_beat_sheet"),
        }
        log.info(
            "第%d章图内触发 replan（%d 个 high 级结构/连续性/重复问题回流 ChapterPlanner，尚未落库）",
            ch_num, len(buckets["replan_triggers"]),
        )
        return {
            "review_route": "replan",
            "replan_counts": replan_counts,
            "replan_feedback": feedback_list,
            "line_edit_feedback": [],
            "best_draft_snapshot": snapshot,
            "current_chapter_text": None,
            "current_chapter_quality": None,
            "decisions": [{
                "agent": "GraphRouter",
                "step": "review_triage",
                "decision": f"第{ch_num}章触发图内 replan（{len(feedback_list)} 项结构问题回流规划层）",
                "reason": f"replan_triggers={[t['type'] for t in buckets['replan_triggers']]}",
                "data": {
                    "route": "replan",
                    "replan_triggered": True,
                    "replan_exhausted": False,
                    "replan_triggers": [
                        {"type": t["type"], "reason": t["reason"][:80]}
                        for t in buckets["replan_triggers"]
                    ],
                    "prose": len(buckets["prose"]),
                    "chapter_structure": len(buckets["chapter_structure"]),
                    "outline": len(buckets["outline"]),
                    "jev_triage": jev_triage_data,
                },
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }],
            "completed_nodes": ["review_triage"],
        }

    # --- 分支 2：口语化/书面质感/对话 high → 图内回流 line_editor（不改剧情） ---
    if (
        buckets.get("line_edit_triggers")
        and used_line_edit < max_line_edit
        and enable_line_edit
        and not budget_mode
    ):
        edit_feedback = [
            f"[{t['type']}] {t['reason']}" for t in buckets["line_edit_triggers"][:6]
        ]
        log.info(
            "第%d章图内触发 LineEditor 定向精修（%d 个 high 级口语化/文风问题）",
            ch_num, len(edit_feedback),
        )
        return {
            "review_route": "line_edit",
            "line_edit_feedback": edit_feedback,
            "replan_feedback": [],
            "decisions": [{
                "agent": "GraphRouter",
                "step": "review_triage",
                "decision": f"第{ch_num}章触发图内 LineEditor 定向文风精修（{len(edit_feedback)} 项）",
                "reason": f"line_edit_triggers={[t['type'] for t in buckets['line_edit_triggers']]}",
                "data": {
                    "route": "line_edit",
                    "replan_triggered": False,
                    "replan_exhausted": False,
                    "prose": len(buckets["prose"]),
                    "chapter_structure": len(buckets["chapter_structure"]),
                    "outline": len(buckets["outline"]),
                    "jev_triage": jev_triage_data,
                },
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }],
            "completed_nodes": ["review_triage"],
        }

    # --- 分支 3：定稿放行 → state_writeback（按章覆盖并去重本章内重复的 outline 级卷级待办） ---
    outline_issues_update: list[dict] = [
        it for it in (state.get("outline_level_issues") or [])
        if not (isinstance(it, dict) and it.get("chapter_number") == ch_num)
    ]
    if buckets["outline"]:
        cur_vol = state.get("current_volume")
        seen_ch_sigs: set[tuple[str, str]] = set()
        for e in buckets["outline"]:
            sig = (str(e["type"]), str(e["reason"])[:60])
            if sig in seen_ch_sigs:
                continue
            seen_ch_sigs.add(sig)
            outline_issues_update.append({
                "chapter_number": ch_num,
                "volume": cur_vol,
                "type": e["type"],
                "severity": e["severity"],
                "reason": e["reason"][:200],
            })

    return {
        "review_route": "commit",
        "replan_feedback": [],
        "line_edit_feedback": [],
        "outline_level_issues": outline_issues_update,
        "decisions": [{
            "agent": "GraphRouter",
            "step": "review_triage",
            "decision": (
                f"第{ch_num}章定稿提交: prose={len(buckets['prose'])} "
                f"structure={len(buckets['chapter_structure'])} "
                f"outline={len(buckets['outline'])}"
            ),
            "reason": "审稿放行或达重试上限，进入唯一写回",
            "data": {
                "route": "commit",
                "replan_triggered": False,
                "replan_exhausted": bool(buckets["replan_triggers"] and used_replan >= max_replan),
                "prose": len(buckets["prose"]),
                "chapter_structure": len(buckets["chapter_structure"]),
                "outline": len(buckets["outline"]),
                "jev_triage": jev_triage_data,
            },
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }],
        "completed_nodes": ["review_triage"],
    }


def _route_after_triage(state: dict) -> str:
    route = state.get("review_route") or "commit"
    if route in ("replan", "line_edit", "commit"):
        return route
    return "commit"


# ---------------------------------------------------------------------------
# Node registry (lazy imports to avoid circular deps)
# ---------------------------------------------------------------------------


def _get_node_functions() -> dict[str, Callable]:
    """延迟导入全部章节图节点函数。"""
    from src.novel.agents.chapter_planner import chapter_planner_node
    from src.novel.agents.line_editor import line_editor_node
    from src.novel.agents.post_writer import post_writer_node
    from src.novel.agents.reviewer import reviewer_node
    from src.novel.agents.state_writeback import state_writeback_node
    from src.novel.agents.writer import writer_node

    return {
        "chapter_planner": chapter_planner_node,
        "writer": writer_node,
        "line_editor": line_editor_node,
        "post_writer": post_writer_node,
        "reviewer": reviewer_node,
        "review_triage": review_triage_node,
        "state_writeback": state_writeback_node,
    }


# ---------------------------------------------------------------------------
# Build chapter graph
# ---------------------------------------------------------------------------


def build_chapter_graph() -> Any:
    """Build the per-chapter Writers' Room conditional StateGraph.

    拓扑::

        chapter_planner → writer → line_editor → post_writer → reviewer → review_triage
          ──▶ replan    → chapter_planner
          ──▶ line_edit → line_editor
          ──▶ commit    → state_writeback → END
    """
    nodes = _get_node_functions()

    # 兼容测试 monkeypatch _get_node_functions 只返回旧 5 节点字典的情况
    from src.novel.agents.line_editor import line_editor_node as _default_line_editor

    chapter_planner_fn = nodes["chapter_planner"]
    writer_fn = nodes["writer"]
    line_editor_fn = nodes.get("line_editor", _default_line_editor)
    post_writer_fn = nodes.get("post_writer")
    reviewer_fn = nodes["reviewer"]
    triage_fn = nodes.get("review_triage", review_triage_node)
    writeback_fn = nodes.get("state_writeback")

    if _LANGGRAPH_AVAILABLE:
        graph = StateGraph(NovelState)
        graph.add_node("chapter_planner", chapter_planner_fn)
        graph.add_node("writer", writer_fn)
        graph.add_node("line_editor", line_editor_fn)
        if post_writer_fn is not None:
            graph.add_node("post_writer", post_writer_fn)
        graph.add_node("reviewer", reviewer_fn)
        graph.add_node("review_triage", triage_fn)
        if writeback_fn is not None:
            graph.add_node("state_writeback", writeback_fn)

        graph.set_entry_point("chapter_planner")
        graph.add_edge("chapter_planner", "writer")
        graph.add_edge("writer", "line_editor")
        if post_writer_fn is not None:
            graph.add_edge("line_editor", "post_writer")
            graph.add_edge("post_writer", "reviewer")
        else:
            graph.add_edge("line_editor", "reviewer")
        graph.add_edge("reviewer", "review_triage")

        commit_target = "state_writeback" if writeback_fn is not None else END
        graph.add_conditional_edges(
            "review_triage",
            _route_after_triage,
            {
                "replan": "chapter_planner",
                "line_edit": "line_editor",
                "commit": commit_target,
            },
        )
        if writeback_fn is not None:
            graph.add_edge("state_writeback", END)

        return graph.compile()

    # Fallback: 条件状态机执行器（与 LangGraph 拓扑和异常语义完全一致）
    fallback_nodes = {
        "chapter_planner": chapter_planner_fn,
        "writer": writer_fn,
        "line_editor": line_editor_fn,
        "reviewer": reviewer_fn,
        "review_triage": triage_fn,
    }
    if post_writer_fn is not None:
        fallback_nodes["post_writer"] = post_writer_fn
    if writeback_fn is not None:
        fallback_nodes["state_writeback"] = writeback_fn

    return _ChapterRunner(nodes=fallback_nodes)


# ---------------------------------------------------------------------------
# Conditional fallback runner (语义与 LangGraph 完全对齐)
# ---------------------------------------------------------------------------


class _ChapterRunner:
    """Fallback conditional runner when LangGraph is not installed."""

    _MAX_STEPS = 20

    def __init__(self, nodes: dict[str, Callable]) -> None:
        self.nodes = nodes

    def invoke(self, state: dict, config: dict | None = None) -> dict:
        current_state = dict(state)
        node = "chapter_planner"
        steps = 0

        while node != "__end__" and steps < self._MAX_STEPS:
            steps += 1
            if node not in self.nodes:
                break
            current_state = self._run_node(node, current_state, config)

            if node == "chapter_planner":
                node = "writer"
            elif node == "writer":
                if "line_editor" in self.nodes:
                    node = "line_editor"
                elif "post_writer" in self.nodes:
                    node = "post_writer"
                else:
                    node = "reviewer"
            elif node == "line_editor":
                node = "post_writer" if "post_writer" in self.nodes else "reviewer"
            elif node == "post_writer":
                node = "reviewer"
            elif node == "reviewer":
                if "review_triage" in self.nodes:
                    node = "review_triage"
                elif "state_writeback" in self.nodes:
                    node = "state_writeback"
                else:
                    node = "__end__"
            elif node == "review_triage":
                route = _route_after_triage(current_state)
                if route == "replan":
                    node = "chapter_planner"
                elif route == "line_edit" and "line_editor" in self.nodes:
                    node = "line_editor"
                else:
                    node = "state_writeback" if "state_writeback" in self.nodes else "__end__"
            elif node == "state_writeback":
                node = "__end__"
            else:
                node = "__end__"

        return current_state

    def _run_node(self, name: str, state: dict, config: dict | None) -> dict:
        node_fn = self.nodes[name]
        result = _call_node(node_fn, state, config)
        if "completed_nodes" not in result:
            result = dict(result)
            result["completed_nodes"] = [name]
        return _merge_state(state, result)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def is_langgraph_available() -> bool:
    """Check if LangGraph is installed."""
    return _LANGGRAPH_AVAILABLE
