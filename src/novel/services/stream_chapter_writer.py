"""Live Streaming Single-Chapter Writer Service (v5.0).

Orchestrates the Writers' Room single-chapter lifecycle with real-time token
streaming, stage progress updates, cancellation safety, and atomic commit:

    planning -> writing (live token chunks) -> line_editing -> reviewing -> committing

When no LLM API key is configured (and no ``llm_client`` is injected), runs a
graceful ``offline_preview`` flow that streams a structured Chinese outline
scaffold without modifying ``chapters/`` or ``novel.json`` on disk.
"""

from __future__ import annotations

import inspect
import logging
import queue
import re
import threading
from pathlib import Path
from typing import Any, Iterator

from src.llm import llm_client as _llm_client_mod
from src.llm.llm_client import LLMResponse, create_llm_client
from src.novel.agents.graph import (
    _merge_state,
    _route_after_triage,
    review_triage_node,
)
from src.novel.agents.runtime import ChapterRuntime
from src.novel.storage.file_manager import FileManager
from src.utils.api_keys import (
    clear_thread_keys,
    get_api_key,
    get_thread_keys,
    set_thread_keys,
)

log = logging.getLogger("novel.services.stream_chapter_writer")

_ORIG_CREATE_LLM_CLIENT = create_llm_client

_KNOWN_LLM_KEY_ENVS: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "SILICONFLOW_API_KEY",
    "OPENAI_API_KEY",
    "MOONSHOT_API_KEY",
    "KIMI_CODING_API_KEY",
    "MINIMAX_API_KEY",
    "ZHIPU_API_KEY",
)

_MIN_CHAPTER_NUMBER = 1
_MAX_CHAPTER_NUMBER = 10000
_MAX_GUIDANCE_CHARS = 1000
_STREAM_SLICE_CHARS = 28
_QUEUE_POLL_SECONDS = 0.05

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)
_THINK_CLOSE_RE = re.compile(r"</think>", re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)
_SECRET_REDACT_RE = re.compile(
    r"(?:sk-[a-zA-Z0-9_\-]{12,}|AIza[0-9A-Za-z_\-]{20,}|Bearer\s+[a-zA-Z0-9._\-]{12,})"
)

OFFLINE_PREVIEW_NOTICE = (
    "当前未配置大模型 API Key，以下为基于章纲与人物档案生成的离线预览骨架，"
    "未写入或覆盖正式章节文件；在设置页配置 API Key 后即可启用全流程 AI 流式撰稿与自动落盘。"
)
CANCELLED_MESSAGE = "已停止生成，未写入磁盘"


class _GenerationCancelled(BaseException):
    """Internal control-flow signal raised when cancel_event is triggered.

    Inherits from ``BaseException`` so inner node ``except Exception`` guards
    (such as ``writer_node``) do not swallow cancellation or log false errors
    while ``finally:`` cleanup blocks still execute normally.
    """


# ---------------------------------------------------------------------------
# Helpers: Validation, Sanitization, Think-Tag Stream Filter
# ---------------------------------------------------------------------------


def _is_cancelled(cancel_event: threading.Event | None) -> bool:
    return bool(cancel_event is not None and cancel_event.is_set())


def _safe_error_message(exc: Exception) -> str:
    """Return a concise, single-line error message with secrets stripped."""
    raw = str(exc or "").strip()
    if not raw:
        raw = exc.__class__.__name__
    single_line = re.sub(r"\s+", " ", raw)
    redacted = _SECRET_REDACT_RE.sub("[REDACTED]", single_line)
    return redacted[:240]


def _strip_think_tags(text: str) -> str:
    """Strip complete, orphan, or unclosed ``<think>...</think>`` blocks."""
    if not text or ("<think>" not in text.lower() and "</think>" not in text.lower()):
        return text
    cleaned = _THINK_BLOCK_RE.sub("", text)
    if _THINK_CLOSE_RE.search(cleaned):
        cleaned = _THINK_CLOSE_RE.split(cleaned)[-1]
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return cleaned.strip()


def _slice_text(text: str, chunk_size: int = _STREAM_SLICE_CHARS) -> Iterator[str]:
    """Yield smooth slices of *text* for SSE chunk streaming."""
    if not text:
        return
    for i in range(0, len(text), chunk_size):
        yield text[i : i + chunk_size]


class _ThinkStreamFilter:
    """Stateful real-time filter that strips ``<think>...</think>`` across chunks."""

    _OPEN_TAG = "<think>"
    _CLOSE_TAG = "</think>"
    _TAIL_GUARD = 8  # len("</think>")

    def __init__(self) -> None:
        self._in_think = False
        self._strip_leading_ws = False
        self._buf = ""

    def feed(self, piece: str) -> list[str]:
        if not piece:
            return []
        self._buf += piece
        emitted: list[str] = []

        while True:
            lower_buf = self._buf.lower()
            if self._in_think:
                end_idx = lower_buf.find(self._CLOSE_TAG)
                if end_idx == -1:
                    if len(self._buf) > self._TAIL_GUARD:
                        self._buf = self._buf[-self._TAIL_GUARD :]
                    break
                self._buf = self._buf[end_idx + len(self._CLOSE_TAG) :]
                self._in_think = False
                self._strip_leading_ws = True
            else:
                start_idx = lower_buf.find(self._OPEN_TAG)
                orphan_end = lower_buf.find(self._CLOSE_TAG)
                if orphan_end != -1 and (start_idx == -1 or orphan_end < start_idx):
                    self._buf = self._buf[orphan_end + len(self._CLOSE_TAG) :]
                    self._strip_leading_ws = True
                    continue
                if start_idx == -1:
                    if len(self._buf) > self._TAIL_GUARD:
                        out = self._buf[: -self._TAIL_GUARD]
                        self._buf = self._buf[-self._TAIL_GUARD :]
                        out = self._apply_ws_trim(out)
                        if out:
                            emitted.append(out)
                    break
                if start_idx > 0:
                    out = self._apply_ws_trim(self._buf[:start_idx])
                    if out:
                        emitted.append(out)
                self._buf = self._buf[start_idx + len(self._OPEN_TAG) :]
                self._in_think = True

        return emitted

    def flush(self) -> list[str]:
        if self._in_think or not self._buf:
            self._buf = ""
            return []
        out = self._apply_ws_trim(self._buf)
        self._buf = ""
        return [out] if out else []

    def _apply_ws_trim(self, text: str) -> str:
        if self._strip_leading_ws:
            trimmed = text.lstrip()
            if trimmed:
                self._strip_leading_ws = False
            return trimmed
        return text


def _resolve_workspace_and_novel_id(
    project_path: str,
    workspace: str | None = None,
) -> tuple[str, str]:
    """Infer ``(workspace_root, novel_id)`` from ``project_path``."""
    proj = Path(project_path)
    novel_id = proj.name
    if not novel_id:
        raise FileNotFoundError(f"无效的小说项目路径: {project_path}")

    if workspace:
        return workspace, novel_id

    if proj.parent.name == "novels":
        parent_root = proj.parent.parent
        resolved_ws = str(parent_root) if str(parent_root) else "."
        return resolved_ws, novel_id

    return "workspace", novel_id


def _load_llm_config() -> dict[str, Any]:
    """Load LLM section from config.yaml / config.local.yaml if present."""
    try:
        from src.config_manager import load_config

        cfg = load_config()
        llm_cfg = cfg.get("llm")
        if isinstance(llm_cfg, dict):
            return dict(llm_cfg)
    except Exception as exc:
        log.debug("stream_chapter_writer: failed to load config.yaml: %s", exc)
    return {}


def _resolve_llm_client_with_error(
    llm_client: Any | None = None,
) -> tuple[Any | None, str | None]:
    """Resolve an LLM client honoring config + thread-local X-Api-Keys.

    Returns ``(client, init_error_reason)``:
    - ``(None, None)`` when no API key is configured (graceful offline mode).
    - ``(None, reason)`` when a key/provider was configured but client creation failed.
    - ``(client, None)`` on success.
    """
    if llm_client is not None:
        return llm_client, None

    llm_cfg = _load_llm_config()
    has_any_key = bool(llm_cfg.get("api_key")) or any(
        get_api_key(k) for k in _KNOWN_LLM_KEY_ENVS
    )
    provider = llm_cfg.get("provider", "auto")

    # Avoid unnecessary localhost Ollama HTTP probe when completely offline
    factory_fn = _llm_client_mod.create_llm_client
    if (
        factory_fn is _ORIG_CREATE_LLM_CLIENT
        and not has_any_key
        and provider != "ollama"
    ):
        return None, None

    call_cfg = dict(llm_cfg)
    call_cfg["allow_fallback"] = bool(has_any_key)

    try:
        return factory_fn(call_cfg), None
    except Exception as exc:
        log.debug(
            "stream_chapter_writer: LLM unavailable (%s), entering offline preview",
            exc,
        )
        if has_any_key or provider == "ollama":
            return None, _safe_error_message(exc)
        return None, None


# ---------------------------------------------------------------------------
# Streaming LLM Proxy & Runtime Wrapper
# ---------------------------------------------------------------------------


def _find_openai_stream_target(
    inner: Any,
) -> tuple[Any | None, dict[str, Any] | None]:
    """Detect whether *inner* exposes an OpenAI-compatible ``chat.completions.create``."""
    # Case 1: OpenAIBackend (has _get_client and _build_chat_kwargs)
    get_client_fn = getattr(inner, "_get_client", None)
    build_kwargs_fn = getattr(inner, "_build_chat_kwargs", None)
    if callable(get_client_fn) and callable(build_kwargs_fn):
        try:
            raw_client = get_client_fn()
            if (
                raw_client is not None
                and hasattr(raw_client, "chat")
                and hasattr(raw_client.chat, "completions")
                and callable(getattr(raw_client.chat.completions, "create", None))
            ):
                return raw_client, {"builder": build_kwargs_fn}
        except Exception as exc:
            log.debug("Failed to access OpenAIBackend raw client: %s", exc)

    # Case 2: Generic wrapper exposing raw_client / client / _client
    for attr in ("raw_client", "client", "_client"):
        candidate = getattr(inner, attr, None)
        if (
            candidate is not None
            and hasattr(candidate, "chat")
            and hasattr(candidate.chat, "completions")
            and callable(getattr(candidate.chat.completions, "create", None))
        ):
            model = (
                getattr(inner, "_model", None)
                or getattr(inner, "model", None)
                or "gpt-4o-mini"
            )
            return candidate, {"model": model}

    return None, None


class _StreamingLLMProxy:
    """Transparent LLMClient wrapper that streams prose deltas into a queue.

    Priority order for ``.chat(messages, ...)`` when ``json_mode`` is False:
    1. OpenAI-compatible ``raw_client.chat.completions.create(..., stream=True)``
       with real-time ``<think>...</think>`` filtering.
    2. Backend's ``inner.chat_stream(...)`` iterator with real-time ``<think>`` filtering.
    3. Fallback to ``inner.chat(...)`` followed by smooth chunk slicing.
    """

    def __init__(
        self,
        inner: Any,
        chunk_queue: "queue.Queue[tuple[str, Any]]",
        *,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self._inner = inner
        self._queue = chunk_queue
        self._cancel_event = cancel_event

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _check_cancel(self) -> None:
        if _is_cancelled(self._cancel_event):
            raise _GenerationCancelled()

    def _emit_delta(self, delta: str) -> None:
        if delta:
            self._queue.put(("chunk", delta))

    def chat(
        self,
        messages: list[dict],
        temperature: float = 0.7,
        json_mode: bool = False,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        self._check_cancel()

        # Never stream structured JSON calls onto the live prose canvas
        if json_mode:
            return self._call_inner_chat(
                messages,
                temperature=temperature,
                json_mode=True,
                max_tokens=max_tokens,
                **kwargs,
            )

        # Path 1: OpenAI-compatible raw_client.chat.completions.create(stream=True)
        raw_client, meta = _find_openai_stream_target(self._inner)
        if raw_client is not None and meta is not None:
            return self._stream_via_openai_client(
                raw_client,
                meta,
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )

        # Path 2: Native chat_stream(...) method on inner client
        chat_stream_fn = getattr(self._inner, "chat_stream", None)
        if callable(chat_stream_fn):
            return self._stream_via_chat_stream(
                chat_stream_fn,
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )

        # Path 3: Fallback to blocking .chat(...) + smooth chunk slicing
        resp = self._call_inner_chat(
            messages,
            temperature=temperature,
            json_mode=False,
            max_tokens=max_tokens,
            **kwargs,
        )
        self._check_cancel()

        raw_content = resp.content if hasattr(resp, "content") else str(resp or "")
        cleaned = _strip_think_tags(raw_content)
        for piece in _slice_text(cleaned):
            self._check_cancel()
            self._emit_delta(piece)

        if hasattr(resp, "content"):
            return LLMResponse(
                content=cleaned,
                model=getattr(resp, "model", "streaming"),
                usage=getattr(resp, "usage", None),
                finish_reason=getattr(resp, "finish_reason", None),
            )
        return LLMResponse(content=cleaned, model="streaming", finish_reason="stop")

    def _call_inner_chat(
        self,
        messages: list[dict],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: int | None,
        **kwargs: Any,
    ) -> Any:
        call_kwargs: dict[str, Any] = {
            "temperature": temperature,
            "json_mode": json_mode,
            "max_tokens": max_tokens,
        }
        call_kwargs.update(kwargs)
        try:
            sig = inspect.signature(self._inner.chat)
            accepts_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            )
            if not accepts_var_kw:
                call_kwargs = {
                    k: v for k, v in call_kwargs.items() if k in sig.parameters
                }
        except (TypeError, ValueError):
            pass
        return self._inner.chat(messages, **call_kwargs)

    def _stream_via_openai_client(
        self,
        raw_client: Any,
        meta: dict[str, Any],
        messages: list[dict],
        *,
        temperature: float,
        max_tokens: int | None,
    ) -> LLMResponse:
        builder = meta.get("builder")
        if callable(builder):
            req_kwargs = builder(
                messages,
                temperature=temperature,
                json_mode=False,
                max_tokens=max_tokens,
                stream=True,
            )
        else:
            req_kwargs = {
                "model": meta.get("model") or "gpt-4o-mini",
                "messages": messages,
                "temperature": temperature,
                "stream": True,
            }
            if max_tokens is not None:
                req_kwargs["max_tokens"] = max_tokens

        stream = raw_client.chat.completions.create(**req_kwargs)
        think_filter = _ThinkStreamFilter()
        collected: list[str] = []
        finish_reason: str | None = None
        model_name: str = str(req_kwargs.get("model") or "streaming")

        try:
            for chunk in stream:
                self._check_cancel()
                chunk_model = getattr(chunk, "model", None)
                if chunk_model:
                    model_name = str(chunk_model)
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                choice0 = choices[0]
                fr = getattr(choice0, "finish_reason", None)
                if fr:
                    finish_reason = str(fr)
                delta_obj = getattr(choice0, "delta", None)
                piece = getattr(delta_obj, "content", None) or ""
                if not piece:
                    continue
                for clean_piece in think_filter.feed(str(piece)):
                    self._check_cancel()
                    collected.append(clean_piece)
                    self._emit_delta(clean_piece)

            for tail in think_filter.flush():
                self._check_cancel()
                collected.append(tail)
                self._emit_delta(tail)
        finally:
            close_fn = getattr(stream, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

        return LLMResponse(
            content="".join(collected),
            model=model_name,
            usage=None,
            finish_reason=finish_reason or "stop",
        )

    def _stream_via_chat_stream(
        self,
        chat_stream_fn: Any,
        messages: list[dict],
        *,
        temperature: float,
        max_tokens: int | None,
    ) -> LLMResponse:
        call_kwargs: dict[str, Any] = {
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        try:
            sig = inspect.signature(chat_stream_fn)
            accepts_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            )
            if not accepts_var_kw:
                call_kwargs = {
                    k: v for k, v in call_kwargs.items() if k in sig.parameters
                }
        except (TypeError, ValueError):
            pass

        think_filter = _ThinkStreamFilter()
        collected: list[str] = []
        finish_reason: str | None = None

        stream_iter = chat_stream_fn(messages, **call_kwargs)
        try:
            for piece in stream_iter:
                self._check_cancel()
                if not piece:
                    continue
                piece_fr = getattr(piece, "finish_reason", None)
                if piece_fr:
                    finish_reason = str(piece_fr)
                if isinstance(piece, str):
                    text_piece = piece
                elif hasattr(piece, "content"):
                    text_piece = str(piece.content or "")
                elif hasattr(piece, "delta"):
                    text_piece = str(piece.delta or "")
                else:
                    text_piece = str(piece)
                if not text_piece:
                    continue
                for clean_piece in think_filter.feed(text_piece):
                    self._check_cancel()
                    collected.append(clean_piece)
                    self._emit_delta(clean_piece)

            for tail in think_filter.flush():
                self._check_cancel()
                collected.append(tail)
                self._emit_delta(tail)
        finally:
            close_fn = getattr(stream_iter, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

        if finish_reason is None:
            finish_reason = getattr(self._inner, "last_finish_reason", None) or "stop"
        model_name = (
            getattr(self._inner, "_model", None)
            or getattr(self._inner, "model", None)
            or "streaming"
        )
        return LLMResponse(
            content="".join(collected),
            model=str(model_name),
            usage=None,
            finish_reason=finish_reason,
        )


class _StreamingChapterRuntime(ChapterRuntime):
    """ChapterRuntime subclass routing stage LLMs and live-streaming writer calls."""

    def __init__(
        self,
        base_runtime: ChapterRuntime | None,
        *,
        injected_llm: Any | None = None,
        fallback_llm: Any | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        super().__init__(
            uow=getattr(base_runtime, "uow", None),
            enable_line_edit=bool(getattr(base_runtime, "enable_line_edit", True)),
            max_replan=int(getattr(base_runtime, "max_replan", 1)),
            max_line_edit=int(getattr(base_runtime, "max_line_edit", 1)),
            obligation_tracker=getattr(base_runtime, "obligation_tracker", None),
            brief_validator=getattr(base_runtime, "brief_validator", None),
            debt_extractor=getattr(base_runtime, "debt_extractor", None),
            decision_gate=getattr(base_runtime, "decision_gate", None),
        )
        self._injected_llm = injected_llm
        self._fallback_llm = fallback_llm
        self._cancel_event = cancel_event
        self.stream_queue: queue.Queue[tuple[str, Any]] | None = None

    def get_llm(self, stage: str, state: dict[str, Any]) -> Any:
        if self._injected_llm is not None:
            base = self._injected_llm
        else:
            try:
                base = super().get_llm(stage, state)
            except Exception:
                if self._fallback_llm is not None:
                    base = self._fallback_llm
                else:
                    raise

        if stage == "scene_writing" and self.stream_queue is not None:
            return _StreamingLLMProxy(
                base,
                self.stream_queue,
                cancel_event=self._cancel_event,
            )
        return base


# ---------------------------------------------------------------------------
# Offline Preview Draft Builder
# ---------------------------------------------------------------------------


def _find_chapter_outline(
    novel_data: dict[str, Any], chapter_number: int
) -> dict[str, Any] | None:
    outline = novel_data.get("outline")
    if isinstance(outline, dict):
        for ch in outline.get("chapters") or []:
            if isinstance(ch, dict) and ch.get("chapter_number") == chapter_number:
                return ch
    return None


def _build_offline_preview_draft(
    novel_data: dict[str, Any],
    chapter_number: int,
    ch_title: str,
    ch_outline: dict[str, Any] | None,
    guidance: str,
) -> str:
    """Build a structured Chinese preview scaffold draft when no LLM key is set."""
    novel_title = str(novel_data.get("title") or novel_data.get("novel_id") or "未命名作品")
    genre = str(novel_data.get("genre") or "长篇小说")
    goal = str((ch_outline or {}).get("goal") or "承接前文局势，推动核心冲突向前演进").strip()
    mood = str((ch_outline or {}).get("mood") or "蓄力推进").strip()
    summary = str((ch_outline or {}).get("chapter_summary") or "").strip()
    key_events = [
        str(ev).strip()
        for ev in ((ch_outline or {}).get("key_events") or [])
        if str(ev).strip()
    ]
    ch_brief = (ch_outline or {}).get("chapter_brief")
    if not isinstance(ch_brief, dict):
        ch_brief = {}

    involved_names = [
        str(n).strip()
        for n in ((ch_outline or {}).get("involved_characters") or [])
        if str(n).strip()
    ]
    characters = novel_data.get("characters") or []
    char_lines: list[str] = []
    for c in characters:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        name = str(c["name"]).strip()
        if involved_names and name not in involved_names:
            continue
        role = str(c.get("role") or c.get("occupation") or "主要角色").strip()
        char_lines.append(f"・{name}（{role}）")
        if len(char_lines) >= 6:
            break
    if not char_lines:
        for c in characters[:4]:
            if isinstance(c, dict) and c.get("name"):
                role = str(c.get("role") or c.get("occupation") or "角色").strip()
                char_lines.append(f"・{c['name']}（{role}）")

    lines: list[str] = [
        f"【离线创作预览骨架 · {novel_title}（{genre}）】",
        f"第{chapter_number}章「{ch_title}」｜情绪基调：{mood}",
        "",
        f"一、核心目标\n{goal}",
    ]

    if guidance:
        lines.append(f"二、作者本章创作提示\n{guidance}")

    if char_lines:
        lines.append("三、预期出场人物\n" + "\n".join(char_lines))

    if key_events:
        beats = "\n".join(f"{idx}. {ev}" for idx, ev in enumerate(key_events, 1))
        lines.append(f"四、章纲节拍脉络\n{beats}")
    elif summary:
        lines.append(f"四、剧情梗概\n{summary}")
    else:
        lines.append(
            "四、推荐三段式推进结构\n"
            "1. 开篇承接上章尾声，迅速落定当前场景与人物处境；\n"
            "2. 中段围绕核心矛盾展开试探与交锋，制造阶段性局势翻转；\n"
            "3. 尾声在情绪余韵中抛出下一章悬念钩子。"
        )

    main_conflict = str(ch_brief.get("main_conflict") or "").strip()
    payoff = str(ch_brief.get("payoff") or "").strip()
    end_hook = str(ch_brief.get("end_hook_type") or "").strip()
    brief_bits: list[str] = []
    if main_conflict:
        brief_bits.append(f"核心冲突：{main_conflict}")
    if payoff:
        brief_bits.append(f"爽点/回报：{payoff}")
    if end_hook:
        brief_bits.append(f"章末钩子类型：{end_hook}")
    if brief_bits:
        lines.append("五、任务书要点\n" + "\n".join(f"・{b}" for b in brief_bits))

    lines.append(
        "—— 以上内容为离线预览草稿（未写入磁盘）。在「设置」页配置大模型 API Key 后，"
        "点击「开始流式撰写」即可实时观看 AI 编剧室执笔、文学精修、主编审稿与自动落盘。"
    )
    return "\n\n".join(lines)


def _synthesize_state_from_novel(
    novel_id: str,
    workspace: str,
    novel_data: dict[str, Any],
) -> dict[str, Any]:
    """Construct an in-memory checkpoint-compatible state when checkpoint.json is absent."""
    outline = novel_data.get("outline") or {}
    outline_chapters = outline.get("chapters") if isinstance(outline, dict) else []
    total_chapters = max(
        len(outline_chapters or []),
        int(novel_data.get("total_chapters") or 0),
        1,
    )
    return {
        "novel_id": novel_id,
        "workspace": workspace,
        "genre": novel_data.get("genre") or "",
        "theme": novel_data.get("theme") or "",
        "target_words": int(novel_data.get("target_words") or 50000),
        "style_name": novel_data.get("style_name") or "",
        "template": novel_data.get("template") or "cyclic_upgrade",
        "config": dict(novel_data.get("config") or {}),
        "outline": dict(outline) if isinstance(outline, dict) else {},
        "world_setting": novel_data.get("world_setting") or {},
        "characters": list(novel_data.get("characters") or []),
        "main_storyline": (
            novel_data.get("main_storyline")
            or (outline.get("main_storyline") if isinstance(outline, dict) else {})
            or {}
        ),
        "chapters": list(novel_data.get("chapters") or []),
        "story_arcs": list(novel_data.get("story_arcs") or []),
        "style_bible": novel_data.get("style_bible"),
        "current_chapter": int(novel_data.get("current_chapter") or 0),
        "total_chapters": total_chapters,
        "silent_mode": True,
        "decisions": [],
        "errors": [],
        "completed_nodes": [],
    }


def _summarize_quality(quality: Any) -> dict[str, Any] | None:
    if not isinstance(quality, dict):
        return None
    issues = quality.get("issues")
    issue_list = issues if isinstance(issues, list) else []
    return {
        "issues_count": len(issue_list),
        "overall_assessment": str(quality.get("overall_assessment") or "")[:300],
        "strengths": [str(s) for s in (quality.get("strengths") or [])[:4] if s],
    }


def _inject_guidance_into_state(
    state: dict[str, Any],
    ch_outline: dict[str, Any],
    guidance: str,
) -> dict[str, Any]:
    """Attach optional author guidance so both ChapterPlanner and Writer honor it."""
    if not guidance:
        return ch_outline

    state["author_guidance"] = guidance
    updated_outline = dict(ch_outline)
    existing_goal = str(updated_outline.get("goal") or "").strip()
    if guidance not in existing_goal:
        updated_outline["goal"] = (
            f"{existing_goal}\n【作者本章提示】{guidance}"
            if existing_goal
            else guidance
        )
    state["current_chapter_outline"] = updated_outline

    existing_fb = str(state.get("feedback_prompt") or "").strip()
    if guidance not in existing_fb:
        state["feedback_prompt"] = (
            f"{existing_fb}\n【作者本章创作提示】{guidance}".strip()
            if existing_fb
            else f"【作者本章创作提示】{guidance}"
        )

    existing_cb = str(state.get("continuity_brief") or "").strip()
    if guidance not in existing_cb:
        state["continuity_brief"] = (
            f"{existing_cb}\n\n【作者本章创作提示】\n{guidance}"
            if existing_cb
            else f"【作者本章创作提示】\n{guidance}"
        )

    return updated_outline


# ---------------------------------------------------------------------------
# Public Generator API
# ---------------------------------------------------------------------------


def stream_generate_chapter(
    project_path: str,
    *,
    chapter_number: int | None = None,
    budget_mode: bool = False,
    guidance: str = "",
    cancel_event: threading.Event | None = None,
    workspace: str | None = None,
    llm_client: Any | None = None,
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Stream single-chapter Writers' Room generation as ``(event_name, data)`` pairs.

    Raises ``FileNotFoundError`` eagerly if the novel project does not exist,
    or ``ValueError`` if ``chapter_number`` is outside ``[1, 10000]``.
    """
    resolved_ws, novel_id = _resolve_workspace_and_novel_id(project_path, workspace)
    novel_dir = Path(resolved_ws) / "novels" / novel_id
    if not (novel_dir / "novel.json").is_file():
        raise FileNotFoundError(f"找不到小说项目: {project_path}")

    fm = FileManager(resolved_ws)
    novel_data = fm.load_novel(novel_id)
    if novel_data is None:
        raise FileNotFoundError(f"无法读取小说项目数据: {project_path}")

    # Resolve target chapter number
    if chapter_number is None:
        existing_chapters = fm.list_chapters(novel_id)
        max_existing = max(existing_chapters) if existing_chapters else 0
        target_ch = max(1, max_existing + 1)
    else:
        if isinstance(chapter_number, bool) or not isinstance(chapter_number, int):
            raise ValueError("chapter_number 必须为整数")
        if not (_MIN_CHAPTER_NUMBER <= chapter_number <= _MAX_CHAPTER_NUMBER):
            raise ValueError(
                f"chapter_number 必须在 {_MIN_CHAPTER_NUMBER}..{_MAX_CHAPTER_NUMBER} 之间，"
                f"当前为 {chapter_number}"
            )
        target_ch = chapter_number

    clean_guidance = (guidance or "").strip()[:_MAX_GUIDANCE_CHARS]
    initial_outline = _find_chapter_outline(novel_data, target_ch)
    initial_title = (
        str((initial_outline or {}).get("title") or "").strip() or f"第{target_ch}章"
    )

    return _stream_generate_chapter_impl(
        project_path=str(novel_dir),
        resolved_ws=resolved_ws,
        novel_id=novel_id,
        novel_data=novel_data,
        chapter_number=target_ch,
        initial_title=initial_title,
        initial_outline=initial_outline,
        budget_mode=bool(budget_mode),
        guidance=clean_guidance,
        cancel_event=cancel_event,
        llm_client=llm_client,
    )


def _stream_generate_chapter_impl(
    *,
    project_path: str,
    resolved_ws: str,
    novel_id: str,
    novel_data: dict[str, Any],
    chapter_number: int,
    initial_title: str,
    initial_outline: dict[str, Any] | None,
    budget_mode: bool,
    guidance: str,
    cancel_event: threading.Event | None,
    llm_client: Any | None,
) -> Iterator[tuple[str, dict[str, Any]]]:
    resolved_llm, init_error = _resolve_llm_client_with_error(llm_client)
    has_llm = resolved_llm is not None
    generation_mode = "llm" if has_llm else "offline_preview"
    ch_title = initial_title

    yield (
        "meta",
        {
            "novel_id": novel_id,
            "chapter_number": chapter_number,
            "title": ch_title,
            "budget_mode": budget_mode,
            "has_llm": has_llm,
            "generation_mode": generation_mode,
        },
    )

    if _is_cancelled(cancel_event):
        yield (
            "cancelled",
            {
                "message": CANCELLED_MESSAGE,
                "chapter_number": chapter_number,
                "committed": False,
            },
        )
        return

    # ------------------------------------------------------------------
    # Graceful Offline Preview Mode (no API key, ZERO disk mutations)
    # ------------------------------------------------------------------
    if not has_llm:
        yield (
            "stage",
            {
                "stage": "planning",
                "label": "节拍规划",
                "status": "running",
                "message": "正在读取章纲与人物档案，生成离线预览骨架...",
            },
        )
        if _is_cancelled(cancel_event):
            yield (
                "cancelled",
                {
                    "message": CANCELLED_MESSAGE,
                    "chapter_number": chapter_number,
                    "committed": False,
                },
            )
            return

        preview_text = _build_offline_preview_draft(
            novel_data=novel_data,
            chapter_number=chapter_number,
            ch_title=ch_title,
            ch_outline=initial_outline,
            guidance=guidance,
        )
        yield (
            "stage",
            {
                "stage": "planning",
                "label": "节拍规划",
                "status": "done",
                "summary": f"已加载第{chapter_number}章大纲与人物骨架（离线预览）",
                "message": f"已加载第{chapter_number}章大纲与人物骨架（离线预览）",
            },
        )

        yield (
            "stage",
            {
                "stage": "writing",
                "label": "正文执笔",
                "status": "running",
                "message": "离线预览模式：正在流式展示本章创作骨架...",
            },
        )
        for piece in _slice_text(preview_text):
            if _is_cancelled(cancel_event):
                yield (
                    "cancelled",
                    {
                        "message": CANCELLED_MESSAGE,
                        "chapter_number": chapter_number,
                        "committed": False,
                    },
                )
                return
            yield ("chunk", {"delta": piece, "stage": "writing"})

        yield (
            "stage",
            {
                "stage": "writing",
                "label": "正文执笔",
                "status": "done",
                "word_count": len(preview_text),
                "message": f"离线预览草稿生成完成（{len(preview_text)} 字）",
            },
        )
        yield (
            "stage",
            {
                "stage": "line_editing",
                "label": "文学精修",
                "status": "skipped",
                "message": "离线预览模式已跳过",
            },
        )
        yield (
            "stage",
            {
                "stage": "reviewing",
                "label": "主编审稿",
                "status": "skipped",
                "message": "离线预览模式已跳过",
            },
        )
        yield (
            "stage",
            {
                "stage": "committing",
                "label": "原子落盘",
                "status": "skipped",
                "message": "离线预览模式不写入磁盘",
            },
        )

        notice = (
            f"大模型初始化失败（{init_error}），已切换为离线预览骨架，未写入磁盘。"
            if init_error
            else OFFLINE_PREVIEW_NOTICE
        )
        yield (
            "done",
            {
                "status": "ok",
                "novel_id": novel_id,
                "chapter_number": chapter_number,
                "title": ch_title,
                "text": preview_text,
                "word_count": len(preview_text),
                "committed": False,
                "generation_mode": "offline_preview",
                "quality": None,
                "notice": notice,
            },
        )
        return

    # ------------------------------------------------------------------
    # Real LLM Mode (Full 5-Stage Writers' Room Lifecycle)
    # ------------------------------------------------------------------
    from src.novel.agents.chapter_planner import chapter_planner_node
    from src.novel.agents.line_editor import line_editor_node
    from src.novel.agents.post_writer import post_writer_node
    from src.novel.agents.reviewer import reviewer_node
    from src.novel.agents.state_writeback import state_writeback_node
    from src.novel.agents.writer import writer_node
    from src.novel.pipeline import NovelPipeline

    pipeline = NovelPipeline(workspace=resolved_ws)
    ctx: dict[str, Any] | None = None
    uow: Any | None = None

    try:
        # --------------------------------------------------------------
        # Stage 1: Planning
        # --------------------------------------------------------------
        yield (
            "stage",
            {
                "stage": "planning",
                "label": "节拍规划",
                "status": "running",
                "message": "编剧室正在准备上下文并规划本章因果节拍...",
            },
        )

        if _is_cancelled(cancel_event):
            yield (
                "cancelled",
                {
                    "message": CANCELLED_MESSAGE,
                    "chapter_number": chapter_number,
                    "committed": False,
                },
            )
            return

        # Support projects that have novel.json without checkpoint.json yet
        if pipeline._load_checkpoint(novel_id) is None:
            synthetic_state = _synthesize_state_from_novel(
                novel_id, resolved_ws, novel_data
            )
            pipeline._load_checkpoint = lambda _nid, _s=synthetic_state: _s  # type: ignore[method-assign]

        # If chapter_number exceeds existing outline while using injected llm_client,
        # avoid failing on global env-less _extend_outline by ensuring an entry exists in memory.
        ctx = pipeline._prepare_generation_state(
            project_path,
            chapter_number,
            chapter_number,
            True,  # silent
            budget_mode,
            None,  # progress_callback
        )
        uow = ctx.get("uow")
        state = ctx["state"]
        base_runtime: ChapterRuntime | None = ctx.get("runtime")

        # Build streaming-capable runtime
        stream_runtime = _StreamingChapterRuntime(
            base_runtime,
            injected_llm=llm_client,
            fallback_llm=resolved_llm,
            cancel_event=cancel_event,
        )
        # When llm_client is explicitly injected, keep unit/offline runs deterministic
        # and wire Narrative Control helpers with the injected client if absent.
        if llm_client is not None:
            dg_cfg = (state.get("config") or {}).get("decision_gate")
            if not (isinstance(dg_cfg, dict) and dg_cfg.get("enabled")):
                stream_runtime.decision_gate = None
            if stream_runtime.debt_extractor is None:
                try:
                    from src.novel.services.debt_extractor import DebtExtractor

                    stream_runtime.debt_extractor = DebtExtractor(llm_client)
                    ctx["debt_extractor"] = stream_runtime.debt_extractor
                except Exception:
                    pass
            if stream_runtime.brief_validator is None:
                try:
                    from src.novel.tools.brief_validator import BriefValidator

                    stream_runtime.brief_validator = BriefValidator(llm_client)
                    ctx["brief_validator"] = stream_runtime.brief_validator
                except Exception:
                    pass

        ctx["runtime"] = stream_runtime
        invoke_config: dict[str, Any] = {"configurable": {"runtime": stream_runtime}}

        if _is_cancelled(cancel_event):
            yield (
                "cancelled",
                {
                    "message": CANCELLED_MESSAGE,
                    "chapter_number": chapter_number,
                    "committed": False,
                },
            )
            return

        ch_outline = pipeline._assemble_chapter_context(ctx, chapter_number, None)
        if ch_outline is None:
            # Synthesize minimal in-memory chapter outline if outline lacks this chapter
            ch_outline = {
                "chapter_number": chapter_number,
                "title": ch_title,
                "goal": guidance or f"推进第{chapter_number}章核心剧情发展",
                "key_events": [],
                "involved_characters": [
                    c.get("name", "")
                    for c in (state.get("characters") or [])[:4]
                    if isinstance(c, dict) and c.get("name")
                ],
                "estimated_words": 2500,
                "mood": "蓄力",
            }
            state["current_chapter"] = chapter_number
            state["current_chapter_outline"] = ch_outline
            state["novel_id"] = novel_id
            state["workspace"] = resolved_ws

        ch_outline = _inject_guidance_into_state(state, ch_outline, guidance)
        resolved_title = str(ch_outline.get("title") or "").strip()
        if resolved_title:
            ch_title = resolved_title

        if _is_cancelled(cancel_event):
            yield (
                "cancelled",
                {
                    "message": CANCELLED_MESSAGE,
                    "chapter_number": chapter_number,
                    "committed": False,
                },
            )
            return

        plan_update = chapter_planner_node(state, config=invoke_config)
        state = _merge_state(state, plan_update)
        ctx["state"] = state

        if _is_cancelled(cancel_event):
            yield (
                "cancelled",
                {
                    "message": CANCELLED_MESSAGE,
                    "chapter_number": chapter_number,
                    "committed": False,
                },
            )
            return

        scenes = state.get("current_scenes") or []
        beat_sheet = state.get("current_beat_sheet")
        beat_count = (
            len(beat_sheet.get("beats") or [])
            if isinstance(beat_sheet, dict)
            else len(scenes)
        )
        plan_summary = (
            f"已完成 {beat_count} 个因果节拍规划"
            if beat_count > 0
            else f"已完成第{chapter_number}章节拍规划"
        )
        yield (
            "stage",
            {
                "stage": "planning",
                "label": "节拍规划",
                "status": "done",
                "summary": plan_summary,
                "message": plan_summary,
            },
        )

        # --------------------------------------------------------------
        # Helper for live-streaming writer_node execution
        # --------------------------------------------------------------
        def _run_writing_stream() -> Iterator[tuple[str, dict[str, Any]]]:
            nonlocal state
            yield (
                "stage",
                {
                    "stage": "writing",
                    "label": "正文执笔",
                    "status": "running",
                    "message": "作家正在一气呵成撰写本章...",
                },
            )

            chunk_q: queue.Queue[tuple[str, Any]] = queue.Queue()
            stream_runtime.stream_queue = chunk_q
            parent_keys = get_thread_keys()

            def _writer_worker() -> None:
                if parent_keys:
                    set_thread_keys(parent_keys)
                try:
                    res = writer_node(state, config=invoke_config)
                    chunk_q.put(("done", res))
                except _GenerationCancelled:
                    chunk_q.put(("cancelled", None))
                except Exception as exc:
                    chunk_q.put(("error", exc))
                finally:
                    if parent_keys:
                        clear_thread_keys()

            worker = threading.Thread(
                target=_writer_worker,
                name=f"stream-writer-ch{chapter_number}",
                daemon=True,
            )
            worker.start()

            writer_update: dict[str, Any] | None = None
            worker_error: Exception | None = None
            cancelled = False

            try:
                while True:
                    if _is_cancelled(cancel_event):
                        cancelled = True
                        break
                    try:
                        kind, payload = chunk_q.get(timeout=_QUEUE_POLL_SECONDS)
                    except queue.Empty:
                        if not worker.is_alive():
                            # Drain any last queued items before stopping
                            try:
                                kind, payload = chunk_q.get_nowait()
                            except queue.Empty:
                                break
                        else:
                            continue

                    if kind == "chunk":
                        if _is_cancelled(cancel_event):
                            cancelled = True
                            break
                        yield ("chunk", {"delta": str(payload), "stage": "writing"})
                    elif kind == "done":
                        writer_update = payload if isinstance(payload, dict) else {}
                        break
                    elif kind == "cancelled":
                        cancelled = True
                        break
                    elif kind == "error":
                        worker_error = (
                            payload
                            if isinstance(payload, Exception)
                            else RuntimeError(str(payload))
                        )
                        break
            finally:
                stream_runtime.stream_queue = None
                worker.join(timeout=2.0)

            if cancelled or _is_cancelled(cancel_event):
                raise _GenerationCancelled()

            if worker_error is not None:
                raise worker_error

            if writer_update is not None:
                state = _merge_state(state, writer_update)
                ctx["state"] = state

            draft_text = str(state.get("current_chapter_text") or "")
            if not draft_text.strip():
                err_items = state.get("errors") or []
                last_msg = (
                    str(err_items[-1].get("message") or "")
                    if err_items and isinstance(err_items[-1], dict)
                    else ""
                )
                raise RuntimeError(last_msg or f"第{chapter_number}章正文生成为空")

            yield (
                "stage",
                {
                    "stage": "writing",
                    "label": "正文执笔",
                    "status": "done",
                    "word_count": len(draft_text),
                    "message": f"初稿撰写完成（{len(draft_text)} 字）",
                },
            )

        # --------------------------------------------------------------
        # Helper for line_editor_node execution
        # --------------------------------------------------------------
        def _run_line_editing(
            *, running_msg: str = "文字编辑正在去口语化与提纯书面质感..."
        ) -> Iterator[tuple[str, dict[str, Any]]]:
            nonlocal state
            if budget_mode:
                yield (
                    "stage",
                    {
                        "stage": "line_editing",
                        "label": "文学精修",
                        "status": "skipped",
                        "message": "省钱模式已跳过",
                    },
                )
                return

            yield (
                "stage",
                {
                    "stage": "line_editing",
                    "label": "文学精修",
                    "status": "running",
                    "message": running_msg,
                },
            )
            if _is_cancelled(cancel_event):
                raise _GenerationCancelled()

            before_text = str(state.get("current_chapter_text") or "")
            edit_update = line_editor_node(state, config=invoke_config)
            state = _merge_state(state, edit_update)
            ctx["state"] = state

            if _is_cancelled(cancel_event):
                raise _GenerationCancelled()

            polished_text = str(state.get("current_chapter_text") or "")
            changed = bool(polished_text and polished_text != before_text)
            if changed:
                yield (
                    "draft_replace",
                    {
                        "text": polished_text,
                        "stage": "line_editing",
                        "word_count": len(polished_text),
                    },
                )

            yield (
                "stage",
                {
                    "stage": "line_editing",
                    "label": "文学精修",
                    "status": "done",
                    "word_count": len(polished_text),
                    "changed": changed,
                    "message": (
                        f"文学精修已润色正文（{len(polished_text)} 字）"
                        if changed
                        else f"文风达标，保留初稿（{len(polished_text)} 字）"
                    ),
                },
            )

        # --------------------------------------------------------------
        # Stage 2: Writing (real-time token stream)
        # --------------------------------------------------------------
        yield from _run_writing_stream()

        # --------------------------------------------------------------
        # Stage 3: Line Editing
        # --------------------------------------------------------------
        yield from _run_line_editing()

        # --------------------------------------------------------------
        # Stage 4: Reviewing (+ optional bounded replan / line_edit loop)
        # --------------------------------------------------------------
        max_triage_loops = 2
        final_route = "commit"
        for loop_idx in range(max_triage_loops + 1):
            if _is_cancelled(cancel_event):
                raise _GenerationCancelled()

            yield (
                "stage",
                {
                    "stage": "reviewing",
                    "label": "主编审稿",
                    "status": "running",
                    "message": (
                        "正在执行正文清洗与主编 11 项质量审稿..."
                        if loop_idx == 0
                        else "返工修改完成，正在进行复审..."
                    ),
                },
            )

            before_pw = str(state.get("current_chapter_text") or "")
            pw_update = post_writer_node(state)
            state = _merge_state(state, pw_update)
            ctx["state"] = state
            after_pw = str(state.get("current_chapter_text") or "")
            if after_pw and after_pw != before_pw:
                yield (
                    "draft_replace",
                    {
                        "text": after_pw,
                        "stage": "reviewing",
                        "word_count": len(after_pw),
                    },
                )

            if _is_cancelled(cancel_event):
                raise _GenerationCancelled()

            rev_update = reviewer_node(state, config=invoke_config)
            state = _merge_state(state, rev_update)
            ctx["state"] = state

            if _is_cancelled(cancel_event):
                raise _GenerationCancelled()

            triage_update = review_triage_node(state, config=invoke_config)
            state = _merge_state(state, triage_update)
            ctx["state"] = state

            final_route = _route_after_triage(state)
            if final_route == "commit" or loop_idx >= max_triage_loops:
                break

            if final_route == "line_edit" and not budget_mode:
                yield from _run_line_editing(
                    running_msg="主编审稿触发定向文风精修，正在打磨正文..."
                )
            elif final_route == "replan":
                if _is_cancelled(cancel_event):
                    raise _GenerationCancelled()
                yield (
                    "stage",
                    {
                        "stage": "planning",
                        "label": "节拍规划",
                        "status": "running",
                        "message": "主编审稿发现结构问题，正在重排本章节拍...",
                    },
                )
                replan_update = chapter_planner_node(state, config=invoke_config)
                state = _merge_state(state, replan_update)
                ctx["state"] = state
                if _is_cancelled(cancel_event):
                    raise _GenerationCancelled()
                yield (
                    "stage",
                    {
                        "stage": "planning",
                        "label": "节拍规划",
                        "status": "done",
                        "summary": "已按审稿意见重排节拍，重新执笔",
                        "message": "已按审稿意见重排节拍，重新执笔",
                    },
                )
                # Clear canvas before streaming the replanned draft
                yield (
                    "draft_replace",
                    {"text": "", "stage": "writing", "word_count": 0},
                )
                yield from _run_writing_stream()
                yield from _run_line_editing()
            else:
                break

        quality = state.get("current_chapter_quality") or {}
        issues_list = quality.get("issues") if isinstance(quality, dict) else []
        issues_count = len(issues_list) if isinstance(issues_list, list) else 0
        yield (
            "stage",
            {
                "stage": "reviewing",
                "label": "主编审稿",
                "status": "done",
                "issues_count": issues_count,
                "route": final_route,
                "message": (
                    f"审稿通过（附 {issues_count} 项参考意见）"
                    if issues_count > 0
                    else "审稿通过，质量达标"
                ),
            },
        )

        # --------------------------------------------------------------
        # Stage 5: Atomic Commit (final cancel gate before ANY disk write)
        # --------------------------------------------------------------
        if _is_cancelled(cancel_event):
            raise _GenerationCancelled()

        yield (
            "stage",
            {
                "stage": "committing",
                "label": "原子落盘",
                "status": "running",
                "message": "正在提取场记板与账本增量并原子写入磁盘...",
            },
        )

        wb_update = state_writeback_node(state, config=invoke_config)
        state = _merge_state(state, wb_update)
        ctx["state"] = state

        if _is_cancelled(cancel_event):
            raise _GenerationCancelled()

        pipeline._postprocess_generated_chapter(ctx, chapter_number, ch_outline)

        # Extract canonical committed chapter record & title
        final_text = str(state.get("current_chapter_text") or "")
        final_title = ch_title
        for ch_rec in reversed(state.get("chapters") or []):
            if (
                isinstance(ch_rec, dict)
                and ch_rec.get("chapter_number") == chapter_number
            ):
                if ch_rec.get("title"):
                    final_title = str(ch_rec["title"])
                if ch_rec.get("full_text"):
                    final_text = str(ch_rec["full_text"])
                break

        yield (
            "stage",
            {
                "stage": "committing",
                "label": "原子落盘",
                "status": "done",
                "message": f"第{chapter_number}章「{final_title}」已原子写入磁盘",
            },
        )

        yield (
            "done",
            {
                "status": "ok",
                "novel_id": novel_id,
                "chapter_number": chapter_number,
                "title": final_title,
                "text": final_text,
                "word_count": len(final_text),
                "committed": True,
                "generation_mode": "llm",
                "quality": _summarize_quality(quality),
                "notice": "",
            },
        )

    except _GenerationCancelled:
        yield (
            "cancelled",
            {
                "message": CANCELLED_MESSAGE,
                "chapter_number": chapter_number,
                "committed": False,
            },
        )
    except Exception as exc:
        log.warning(
            "stream_generate_chapter failed (novel=%s ch=%d): %s",
            novel_id,
            chapter_number,
            exc,
        )
        safe_msg = _safe_error_message(exc)
        yield ("error", {"error": safe_msg, "message": safe_msg})
    finally:
        if uow is not None:
            try:
                uow.close()
            except Exception:
                pass
            pipeline.memory = None
        else:
            pipeline._close_memory()


__all__ = [
    "CANCELLED_MESSAGE",
    "OFFLINE_PREVIEW_NOTICE",
    "stream_generate_chapter",
]
