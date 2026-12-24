"""Novel Agent Chat — tool-calling agent that autonomously executes novel operations.

Works like Claude Code: the user sends a natural language message, the agent
interprets it, decides which tools to call, executes them, and returns results.
Supports multi-step reasoning with a tool loop.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable

from src.novel.services.agent_chat_ops import (
    TOOLS,
    ChapterToolsMixin,
    NarrativeToolsMixin,
    ProposalToolsMixin,
    QualityToolsMixin,
    _DEFAULT_MAX_ITERATIONS,
    _INTENT_ROUTING_HINTS,
    _TOOL_LABELS,
    _build_system_prompt,
    _tools_description,
)

log = logging.getLogger("novel.agent_chat")

__all__ = [
    "TOOLS",
    "_DEFAULT_MAX_ITERATIONS",
    "_INTENT_ROUTING_HINTS",
    "_tools_description",
    "AgentToolExecutor",
    "run_agent_chat",
]


# ---------------------------------------------------------------------------
# Tool execution
# ---------------------------------------------------------------------------


class AgentToolExecutor(
    ChapterToolsMixin,
    NarrativeToolsMixin,
    QualityToolsMixin,
    ProposalToolsMixin,
):
    """Executes tool calls against the novel pipeline."""

    def __init__(self, workspace: str, novel_id: str):
        self.workspace = workspace
        self.novel_id = novel_id
        self._project_path = str(Path(workspace) / "novels" / novel_id)
        self._cached_structured_db: Any = None

    def execute(self, tool_name: str, args: dict) -> dict:
        """Execute a tool and return the result dict.

        Retries once on transient errors (network, API failures).
        """
        method = getattr(self, f"_tool_{tool_name}", None)
        if not method:
            return {"error": f"Unknown tool: {tool_name}"}

        last_err = None
        for attempt in range(2):  # 1 retry
            try:
                return method(**args)
            except Exception as e:
                last_err = e
                err_msg = str(e).lower()
                is_transient = any(
                    k in err_msg
                    for k in (
                        "connection",
                        "timeout",
                        "rate",
                        "503",
                        "502",
                        "429",
                        "network",
                        "reset",
                        "refused",
                    )
                )
                if attempt == 0 and is_transient:
                    import time

                    log.warning("Tool %s transient error, retrying: %s", tool_name, e)
                    time.sleep(2)
                    continue
                log.exception("Tool %s failed", tool_name)
                return {"error": str(e)}
        log.exception("Tool %s failed after retry", tool_name)
        return {"error": str(last_err)}

    def close(self) -> None:
        """Release cached resources (e.g. SQLite connections)."""
        if self._cached_structured_db is not None:
            try:
                self._cached_structured_db.close()
            except Exception:
                pass
            self._cached_structured_db = None


# ---------------------------------------------------------------------------
# Agent loop
# ---------------------------------------------------------------------------


def _extract_working_memory(messages: list[dict], user_query: str) -> str:
    """Extract brief working memory from conversation context.

    Summarises the current user goal and recent tool interactions so the
    agent keeps context across turns.
    """
    recent_tools: list[str] = []
    for msg in messages[-6:]:
        content = msg.get("content", "")
        if "工具结果" in content or "tool" in content.lower():
            recent_tools.append(content[:200])

    memory_parts = [f"当前用户目标：{user_query[:200]}"]
    if recent_tools:
        memory_parts.append(f"最近工具调用：{'; '.join(recent_tools[-3:])}")

    return "\n".join(memory_parts)


def _resolve_agent_chat_decision_gate(workspace: str) -> Any | None:
    """使用权威配置加载器按需构建 DecisionGate；未启用或失败时静默返回 None。"""
    try:
        from src.novel.services.decision_gate import load_configured_decision_gate

        return load_configured_decision_gate()
    except Exception as exc:
        log.debug("AgentChat 未启用或加载 DecisionGate 失败（静默跳过）: %s", exc)
        return None


def _detect_user_intent(message: str, decision_gate: Any | None) -> dict[str, Any] | None:
    """调用 System One (d1-2B) 进行百毫秒用户意图分类，异常时静默跳过。"""
    if (
        decision_gate is None
        or not hasattr(decision_gate, "classify_user_intent")
        or not (message or "").strip()
    ):
        return None
    try:
        decision = decision_gate.classify_user_intent(message)
        if isinstance(decision, dict):
            best_option = str(decision.get("best_option") or decision.get("intent") or "")
            confidence = float(decision.get("confidence", 0.0))
            latency_ms = float(decision.get("latency_ms", 0.0))
        else:
            best_option = str(getattr(decision, "best_option", "") or "")
            confidence = float(getattr(decision, "confidence", 0.0))
            latency_ms = float(getattr(decision, "latency_ms", 0.0))

        intent_key = best_option.split("：", 1)[0].split(":", 1)[0].strip().lower()
        if not intent_key:
            return None

        result = {
            "intent": intent_key,
            "confidence": round(confidence, 4),
            "latency_ms": round(latency_ms, 1),
            "best_option": best_option,
        }
        log.info(
            "AgentChat System One 意图路由: intent=%s conf=%.2f (%.0fms)",
            intent_key,
            confidence,
            latency_ms,
        )
        return result
    except Exception as exc:
        log.warning("AgentChat classify_user_intent 失败（已忽略）: %s", exc)
        return None


def run_agent_chat(
    workspace: str,
    novel_id: str,
    message: str,
    context_chapters: list[int] | None = None,
    history: list[dict] | None = None,
    progress_callback: Callable[[float, str], None] | None = None,
    session_id: str = "",
    db: Any = None,
    decision_gate: Any = None,
) -> dict:
    """Run the agent chat loop.

    1. Build system prompt with tool descriptions and novel context
    2. Send user message to LLM
    3. If LLM wants to call a tool, execute it and feed result back
    4. Repeat until LLM gives a final reply or max iterations reached

    Args:
        history: Previous conversation turns as [{"role": "user"|"assistant", "content": "..."}].
                 Used for multi-turn conversations.
        session_id: Conversation session ID for auto-restoring history from DB.
        db: StructuredDB instance for loading persisted conversation messages.
    """
    from src.llm.llm_client import create_llm_client

    # ------------------------------------------------------------------
    # Auto-restore conversation history from DB
    # ------------------------------------------------------------------
    if session_id and db and len(history or []) < 3:
        try:
            db_messages = db.get_conversation_messages(session_id)
            # Convert DB messages to history format, keep last 20
            db_history: list[dict] = []
            for msg in db_messages[-20:]:
                db_history.append({
                    "role": msg.get("role", "user"),
                    "content": msg.get("content", ""),
                })
            # Merge: DB history + explicit history (dedup by content)
            seen: set[tuple[str, int]] = set()
            merged: list[dict] = []
            for h in db_history + (history or []):
                # Normalize role: DB uses "agent", API uses "assistant"
                role = h.get("role", "")
                if role == "agent":
                    role = "assistant"
                content = h.get("content", "")
                key = (role, hash(content))
                if key not in seen:
                    seen.add(key)
                    merged.append({"role": role, "content": content})
            history = merged[-20:]  # Keep last 20

            # Avoid duplicating the current user message: novel_routes.py
            # saves it to DB before calling us, so the DB history already
            # contains it.  Remove the trailing user message if it matches
            # the current request so the message list below can add it cleanly.
            if history and history[-1].get("role") == "user":
                last_content = history[-1].get("content", "")
                if last_content == message or last_content == message.strip():
                    history = history[:-1]
        except Exception:
            pass  # Fallback to explicit history

    llm = create_llm_client({})
    executor = AgentToolExecutor(workspace, novel_id)
    try:
        return _run_agent_chat_inner(
            executor,
            llm,
            workspace,
            novel_id,
            message,
            context_chapters,
            history,
            progress_callback,
            decision_gate=decision_gate,
        )
    finally:
        executor.close()


def _run_agent_chat_inner(
    executor: AgentToolExecutor,
    llm: Any,
    workspace: str,
    novel_id: str,
    message: str,
    context_chapters: list[int] | None,
    history: list[dict] | None,
    progress_callback: Callable[[float, str], None] | None,
    decision_gate: Any = None,
) -> dict:
    """Inner implementation of run_agent_chat (separated for cleanup)."""
    # System One (d1-2B) 百毫秒意图预路由（未启用或异常时静默跳过）
    active_gate = (
        decision_gate
        if decision_gate is not None
        else _resolve_agent_chat_decision_gate(workspace)
    )
    detected_intent = _detect_user_intent(message, active_gate)

    # Get basic novel info for context
    novel_info = executor.execute("get_novel_info", {})

    system_prompt = _build_system_prompt(
        json.dumps(novel_info, ensure_ascii=False, indent=2),
        _tools_description(),
    )

    # Inject System One intent routing hint when confidence >= 0.70
    if detected_intent and detected_intent.get("confidence", 0.0) >= 0.70:
        intent_key = detected_intent["intent"]
        routing_hint = _INTENT_ROUTING_HINTS.get(
            intent_key,
            f"请紧扣「{intent_key}」方向，首轮优先调用最直接相关的工具。",
        )
        system_prompt += (
            f"\n\n【System One 路由聚焦（意图={intent_key}，"
            f"置信度={detected_intent['confidence']:.0%}）】\n{routing_hint}\n"
        )

    # Add working memory if we have conversation history
    if history and len(history) > 2:
        working_mem = _extract_working_memory(
            [{"role": h.get("role", "user"), "content": h.get("content", "")} for h in history],
            message,
        )
        system_prompt += f"\n\n【工作记忆 — 当前会话上下文】\n{working_mem}\n"

    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
    ]

    # Inject previous conversation history for multi-turn support
    if history:
        for turn in history[-10:]:  # Keep last 10 turns to control context size
            role = turn.get("role", "user")
            content = turn.get("content", "")
            if role == "agent" or role == "assistant":
                messages.append({"role": "assistant", "content": content})
            else:
                messages.append({"role": "user", "content": content})

    # Add current user message
    messages.append({"role": "user", "content": message})

    # Add context chapters if provided
    if context_chapters:
        for ch_num in context_chapters[:3]:
            ch_data = executor.execute("read_chapter", {"chapter_number": ch_num})
            if "error" not in ch_data:
                messages.append({
                    "role": "user",
                    "content": f"[参考章节 {ch_num}]: {ch_data.get('text', '')[:1500]}",
                })

    conversation_log: list[dict] = []
    final_reply = ""

    # Read max_iterations from config (fallback to default)
    max_iterations = _DEFAULT_MAX_ITERATIONS
    try:
        import yaml

        config_path = Path(workspace).parent / "config.yaml"
        if not config_path.exists():
            config_path = Path("config.yaml")
        if config_path.exists():
            with open(config_path) as f:
                cfg = yaml.safe_load(f) or {}
            max_iterations = cfg.get("agent_chat", {}).get("max_iterations", _DEFAULT_MAX_ITERATIONS)
    except Exception:
        pass

    for i in range(max_iterations):
        if progress_callback:
            progress_callback(
                0.1 + (i / max_iterations) * 0.8,
                f"Agent 思考中... (步骤 {i + 1})",
            )

        # Smart truncation: warn Agent when approaching step limit
        if i >= max_iterations - 2 and not final_reply:
            remaining = max_iterations - i
            messages.append({
                "role": "user",
                "content": f"[系统提示：你只剩{remaining}步就达到步骤上限。请立即用 {{\"reply\": \"...\"}} 给出你目前的分析和结论，不要再调用工具。如果分析尚未完成，先总结已有发现，告诉用户可以继续追问。]",
            })

        response = llm.chat(
            messages=messages,
            temperature=0.3,
            json_mode=True,
            max_tokens=4096,
        )

        # Parse agent response
        try:
            agent_action = json.loads(response.content)
        except json.JSONDecodeError:
            # Non-JSON response — treat as direct reply (natural conversation)
            final_reply = response.content
            break

        # Direct reply — Agent chose to respond without tools
        direct_reply = agent_action.get("reply")
        if direct_reply and not agent_action.get("tool"):
            final_reply = direct_reply
            conversation_log.append({
                "step": i + 1,
                "thinking": agent_action.get("thinking", ""),
                "tool": "direct_reply",
                "args": {},
                "result": {"reply": direct_reply},
            })
            break

        thinking = agent_action.get("thinking", "")
        tool_name = agent_action.get("tool", "")
        tool_args = agent_action.get("args", {})

        if not tool_name:
            # Fallback: no tool and no reply field — treat raw content as reply
            final_reply = response.content
            break

        log.info("Agent step %d: %s(%s)", i + 1, tool_name, tool_args)

        # Execute tool
        if progress_callback:
            tool_label = _TOOL_LABELS.get(tool_name, tool_name)
            progress_callback(
                0.1 + (i / max_iterations) * 0.8,
                f"执行: {tool_label}...",
            )

        tool_result = executor.execute(tool_name, tool_args)

        # Log the step
        step = {
            "step": i + 1,
            "thinking": thinking,
            "tool": tool_name,
            "args": tool_args,
            "result": tool_result,
        }
        conversation_log.append(step)

        # Check if this is the final reply
        if tool_name == "reply_to_user":
            final_reply = tool_result.get("reply", "")
            break

        # Feed tool result back to LLM
        messages.append({"role": "assistant", "content": response.content})
        messages.append({
            "role": "user",
            "content": f"[工具结果] {tool_name}: {json.dumps(tool_result, ensure_ascii=False)[:4000]}",
        })

    if not final_reply and conversation_log:
        # Agent reached max iterations without calling reply_to_user.
        # Synthesize a reply from the last tool results instead of a generic message.
        last_steps = conversation_log[-3:]
        summary_parts = []
        has_errors = False
        for s in last_steps:
            tool = s.get("tool", "")
            result = s.get("result", {})
            if isinstance(result, dict):
                if result.get("error"):
                    has_errors = True
                    summary_parts.append(f"- {tool}: 失败 — {result['error'][:200]}")
                elif tool == "read_chapter":
                    summary_parts.append(
                        f"- 已读取第{result.get('chapter_number', '?')}章 ({result.get('word_count', '?')}字)"
                    )
                elif tool == "rewrite_chapter":
                    chs = result.get("chapters_rewritten", [])
                    summary_parts.append(f"- 已重写章节: {chs}" if chs else "- 重写完成")
                elif tool == "generate_chapters":
                    chs = result.get("chapters_generated", [])
                    summary_parts.append(f"- 已生成章节: {chs}" if chs else "- 生成完成")
                elif tool == "edit_setting":
                    summary_parts.append(
                        f"- 已修改设定: {result.get('change_type', '?')} ({result.get('entity_type', '?')})"
                    )
                elif tool == "get_narrative_debts":
                    stats = result.get("statistics", {})
                    summary_parts.append(
                        f"- 叙事债务: {stats.get('pending_count', 0)}个待处理, {stats.get('overdue_count', 0)}个逾期"
                    )
                else:
                    summary_parts.append(f"- {tool}: 已执行")
        if summary_parts:
            header = "执行了以下操作但未完成完整分析（达到步骤上限）：\n"
            footer = (
                "\n\n如有失败操作，可能是网络波动，请再试一次。"
                if has_errors
                else "\n\n请再发一条消息让我继续分析。"
            )
            final_reply = header + "\n".join(summary_parts) + footer
        else:
            final_reply = "操作未完成，请再试一次或换个方式描述你的需求。"

    result_payload: dict[str, Any] = {
        "reply": final_reply,
        "steps": conversation_log,
        "total_steps": len(conversation_log),
        "model": getattr(llm, "model", "unknown"),
    }
    if detected_intent is not None:
        result_payload["detected_intent"] = detected_intent
    return result_payload
