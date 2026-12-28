"""Inline Passage AI Rewriter (Sync + SSE Streaming) for v4.9.

Supports 5 focused inline editing modes:
- ``deai``: 去 AI 味与活人语感
- ``expand``: 扩写画面与感官细节
- ``intensify``: 强化冲突与戏剧张力
- ``dialogue``: 化叙为戏（改为人物对白）
- ``custom``: 按自定义指令精修

When an LLM API key is configured (via ``config.yaml`` / ``config.local.yaml``
or thread-local ``X-Api-Keys``), streams or generates a tight rewrite preserving
character names and plot continuity. When no key is configured or the LLM call
fails, falls back cleanly to a deterministic Chinese prose polishing engine
(``generation_mode = "offline_rule"``) with a clear user notice.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterator

from src.llm.llm_client import create_llm_client
from src.utils.api_keys import get_api_key

log = logging.getLogger("novel.services.inline_rewriter")

_ORIG_CREATE_LLM_CLIENT = create_llm_client

INLINE_REWRITE_MODES: dict[str, str] = {
    "deai": "去 AI 味与活人语感",
    "expand": "扩写画面与感官细节",
    "intensify": "强化冲突与戏剧张力",
    "dialogue": "化叙为戏（改为人物对白）",
    "custom": "按自定义指令精修",
}

_MODE_GUIDANCE: dict[str, str] = {
    "deai": (
        "消除翻译腔、AI 否定排比腔（如「不是X，而是Y」「没有X，只有Y」「并未/未曾……反倒……」）、"
        "空洞总结句与连续电报体碎段；用自然、克制、有呼吸感的中文小说书面语重写，保留全部剧情信息。"
    ),
    "expand": (
        "在严格保持原有剧情事实与人物关系不变的前提下，补充具象的环境光影、动作细节、"
        "微表情与感官触觉描写，适度拉长篇幅，增强画面代入感。"
    ),
    "intensify": (
        "提升段落的对抗感、心理压迫与节奏张力：压缩松散铺垫，突出动作交锋、潜台词博弈"
        "与关键停顿，让冲突更具锋芒。"
    ),
    "dialogue": (
        "将原本偏概括或直白的叙述转化为鲜活的人物对白与穿插其间的短促动作描写，"
        "用对话推动信息披露与情绪碰撞，符合各自性格口吻。"
    ),
    "custom": "严格按照用户提供的自定义精修指令进行改写，同时保持剧情连贯与人设统一。",
}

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

OFFLINE_FALLBACK_NOTICE = (
    "当前未配置大模型 API Key，已启用本地规则引擎完成基础去 AI 味润色；"
    "在设置页配置 API Key 后可解锁深度 AI 改写。"
)
TRUNCATED_OUTPUT_NOTICE = (
    "改写输出触发最大长度上限（finish_reason=length），末尾可能已被截断，请检查或分段改写。"
)

_MIN_SELECTED_CHARS = 5
_MAX_SELECTED_CHARS = 4000
_MAX_INSTRUCTION_CHARS = 500
_CONTEXT_WINDOW_CHARS = 400
_STREAM_SLICE_CHARS = 24

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_CLOSE_RE = re.compile(r"</think>", re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(
    r"^\s*```(?:[a-zA-Z0-9_-]+)?\s*\n?(.*?)\n?\s*```\s*$",
    re.DOTALL,
)
_OUTPUT_PREFIX_RE = re.compile(
    r"^\s*(?:以下是)?(?:修改后|改写后|润色后|重写后|精修后|改写版本|修改版本|润色版本|改写结果|正文)"
    r"(?:的正文|的段落|内容|如下)?\s*[：:]\s*\n*",
)

# Offline de-AI deterministic rewrite patterns
_NOT_BUT_RE = re.compile(
    r"(?:并不是|不是|并非|不再是)([^，。！？；\n]{1,22})[，、；](?:而是|恰恰是|反倒是|反而是|却是)"
)
_NO_ONLY_RE = re.compile(
    r"(?:不再有|没有|没了|并无|毫无|未见|不见)([^，。！？；\n]{1,18})[，、；](?:只有|只剩|唯有|尽是|全是)"
)
_STIFF_NEG_RE = re.compile(r"并未|未曾|不曾")
_ASCII_PUNCT_BETWEEN_ZH_MAP: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<=[\u4e00-\u9fff]),(?=[\u4e00-\u9fff“「\"])"), "，"),
    (re.compile(r"(?<=[\u4e00-\u9fff])!(?=\s|$|[\u4e00-\u9fff”」\"])"), "！"),
    (re.compile(r"(?<=[\u4e00-\u9fff])\?(?=\s|$|[\u4e00-\u9fff”」\"])"), "？"),
    (re.compile(r"(?<=[\u4e00-\u9fff]);(?=[\u4e00-\u9fff])"), "；"),
    (re.compile(r"(?<=[\u4e00-\u9fff]):(?=[\u4e00-\u9fff“「\"])"), "："),
    (re.compile(r"\.{3,}"), "……"),
)


# ---------------------------------------------------------------------------
# Validation & Context Extraction
# ---------------------------------------------------------------------------


def validate_inline_rewrite_input(
    selected_text: str,
    mode: str,
    instruction: str = "",
) -> tuple[str, str, str]:
    """Validate inline rewrite request inputs.

    Returns ``(stripped_text, mode, stripped_instruction)`` or raises ``ValueError``.
    """
    if not isinstance(selected_text, str):
        raise ValueError("selected_text must be a string")
    if len(selected_text) > _MAX_SELECTED_CHARS + 200:
        raise ValueError(
            f"选中段落原始长度过长（最多支持 {_MAX_SELECTED_CHARS + 200} 个字符，当前 {len(selected_text)} 个）"
        )
    stripped = selected_text.strip()
    if len(stripped) < _MIN_SELECTED_CHARS:
        raise ValueError(
            f"选中段落过短（至少需要 {_MIN_SELECTED_CHARS} 个字符，当前 {len(stripped)} 个）"
        )
    if len(stripped) > _MAX_SELECTED_CHARS:
        raise ValueError(
            f"选中段落过长（最多支持 {_MAX_SELECTED_CHARS} 个字符，当前 {len(stripped)} 个）"
        )

    if mode not in INLINE_REWRITE_MODES:
        raise ValueError(
            f"不支持的改写模式: {mode!r}，可选模式: {', '.join(INLINE_REWRITE_MODES)}"
        )

    clean_instruction = (instruction or "").strip()
    if mode == "custom" and not clean_instruction:
        raise ValueError("自定义精修模式 (custom) 必须提供非空的改写指令 instruction")
    if len(clean_instruction) > _MAX_INSTRUCTION_CHARS:
        raise ValueError(
            f"改写指令过长（最多 {_MAX_INSTRUCTION_CHARS} 字，当前 {len(clean_instruction)} 字）"
        )

    return stripped, mode, clean_instruction


def _extract_surrounding_context(
    selected_text: str,
    chapter_text: str,
    before_context: str,
    after_context: str,
) -> tuple[str, str]:
    """Extract up to 400 chars before and after *selected_text* from *chapter_text*."""
    before = before_context or ""
    after = after_context or ""

    if chapter_text and (not before or not after):
        idx = chapter_text.find(selected_text)
        needle = selected_text
        if idx == -1:
            stripped = selected_text.strip()
            idx = chapter_text.find(stripped)
            needle = stripped
        if idx != -1:
            if not before:
                before = chapter_text[max(0, idx - _CONTEXT_WINDOW_CHARS) : idx]
            if not after:
                end_pos = idx + len(needle)
                after = chapter_text[end_pos : end_pos + _CONTEXT_WINDOW_CHARS]

    return before[-_CONTEXT_WINDOW_CHARS:], after[:_CONTEXT_WINDOW_CHARS]


# ---------------------------------------------------------------------------
# Prompt & Output Cleaning
# ---------------------------------------------------------------------------


def _build_messages(
    selected_text: str,
    *,
    mode: str,
    instruction: str,
    before_context: str,
    after_context: str,
    genre: str,
    style_name: str,
) -> list[dict[str, str]]:
    """Build tight system + user prompts for inline passage rewriting."""
    mode_label = INLINE_REWRITE_MODES[mode]
    mode_guide = _MODE_GUIDANCE[mode]

    system_prompt = (
        "你是资深中文小说文字编辑，专精行内段落精修。\n"
        "严格遵守以下规则：\n"
        "1. 只输出改写后的正文段落本身，严禁输出任何解释、开场白、尾注、Markdown 代码块标记或「修改后：」前缀。\n"
        "2. 除非原文或对白本身包含引号，否则不要给整段外层额外加引号。\n"
        "3. 严格保留全部人物姓名、专有名词与核心剧情事实，确保与前后文衔接自然无断层。\n"
        "4. 避免「不是A，而是B」「没有A，只有B」「并未/未曾……反倒……」等机械 AI 腔。"
    )

    user_lines: list[str] = [
        f"## 改写模式\n{mode_label}（{mode}）\n要求：{mode_guide}"
    ]
    if genre or style_name:
        meta_bits = []
        if genre:
            meta_bits.append(f"题材：{genre}")
        if style_name:
            meta_bits.append(f"文风：{style_name}")
        user_lines.append("## 作品基调\n" + " / ".join(meta_bits))
    if instruction:
        user_lines.append(f"## 附加精修指令\n{instruction}")
    if before_context:
        user_lines.append(f"## 上文衔接参考（仅作语境参考，勿重复输出）\n{before_context}")
    user_lines.append(f"## 待改写段落\n{selected_text}")
    if after_context:
        user_lines.append(f"## 下文衔接参考（仅作语境参考，勿重复输出）\n{after_context}")
    user_lines.append("请直接输出改写后的段落正文：")

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(user_lines)},
    ]


def _clean_llm_output(raw: str) -> str:
    """Strip accidental thinking tags, markdown fences, and commentary prefixes."""
    text = str(raw or "")
    text = _THINK_BLOCK_RE.sub("", text)
    if _THINK_CLOSE_RE.search(text):
        text = _THINK_CLOSE_RE.split(text)[-1]
    text = _UNCLOSED_THINK_RE.sub("", text).strip()

    fence_match = _CODE_FENCE_RE.match(text)
    if fence_match:
        text = fence_match.group(1).strip()
    else:
        # Handle dangling fence lines if model only emitted opening/closing ```
        text = re.sub(r"^\s*```[a-zA-Z0-9_-]*\s*\n?", "", text)
        text = re.sub(r"\n?\s*```\s*$", "", text).strip()

    text = _OUTPUT_PREFIX_RE.sub("", text).strip()
    return text


# ---------------------------------------------------------------------------
# Deterministic Offline Chinese Prose Polish
# ---------------------------------------------------------------------------


def _merge_telegraph_lines(text: str) -> str:
    """Merge consecutive ultra-short non-dialogue fragments into fluid paragraphs."""
    raw_lines = [ln.strip() for ln in re.split(r"\n+", text) if ln.strip()]
    if len(raw_lines) < 2:
        return text.strip()

    merged: list[str] = []
    short_buf: list[str] = []

    def _flush_buf() -> None:
        nonlocal short_buf
        if not short_buf:
            return
        if len(short_buf) >= 2:
            # Join short staccato sentences smoothly into one paragraph
            pieces: list[str] = []
            for idx, s in enumerate(short_buf):
                if idx < len(short_buf) - 1:
                    if s.endswith("。"):
                        pieces.append(s[:-1] + "，")
                    elif s.endswith(("！", "？", "；", "，", "……")):
                        pieces.append(s)
                    else:
                        pieces.append(s + "，")
                else:
                    pieces.append(s)
            merged.append("".join(pieces))
        else:
            merged.extend(short_buf)
        short_buf = []

    for line in raw_lines:
        is_dialogue = line.startswith(("“", '"', "「", "『"))
        if len(line) <= 22 and not is_dialogue:
            short_buf.append(line)
        else:
            _flush_buf()
            merged.append(line)

    _flush_buf()
    return "\n\n".join(merged)


def _offline_polish_passage(selected_text: str, mode: str) -> str:
    """Deterministic Chinese prose polish when no LLM API key is configured.

    Fixes AI negative-parallelism tics (``不是X，而是Y`` / ``没有X，只有Y``),
    cleans repetitive ``并未``/``未曾``/``不曾``, merges ultra-short telegraph
    fragments, and normalizes Chinese punctuation.
    """
    text = selected_text.strip()

    # 1. Fix AI negative-parallelism tics
    text = _NOT_BUT_RE.sub(lambda m: f"谈不上{m.group(1)}，分明是", text)
    text = _NO_ONLY_RE.sub(lambda m: f"{m.group(1)}全无，满是", text)

    # 2. Clean repetitive stiff literary negations (并未 / 未曾 / 不曾)
    neg_seen = 0

    def _replace_stiff_neg(match: re.Match[str]) -> str:
        nonlocal neg_seen
        neg_seen += 1
        word = match.group(0)
        if word == "不曾":
            return "从没"
        return "没"

    text = _STIFF_NEG_RE.sub(_replace_stiff_neg, text)

    # 3. Merge consecutive ultra-short fragmented telegraph lines
    text = _merge_telegraph_lines(text)

    # 4. Normalize Chinese punctuation & whitespace
    for pat, repl in _ASCII_PUNCT_BETWEEN_ZH_MAP:
        text = pat.sub(repl, text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip()


# ---------------------------------------------------------------------------
# LLM Resolution & Streaming Helpers
# ---------------------------------------------------------------------------


def _load_llm_config() -> dict[str, Any]:
    """Load LLM section from config.yaml / config.local.yaml if present."""
    try:
        from src.config_manager import load_config

        cfg = load_config()
        llm_cfg = cfg.get("llm")
        if isinstance(llm_cfg, dict):
            return dict(llm_cfg)
    except Exception as exc:
        log.debug("inline_rewriter: failed to load config.yaml: %s", exc)
    return {}


def _format_llm_error_reason(exc: Exception) -> str:
    """Format a concise single-line LLM failure reason for user-facing notices."""
    msg = re.sub(r"\s+", " ", str(exc or "").strip())
    if not msg:
        msg = exc.__class__.__name__
    return msg[:160]


def _resolve_llm_client_with_error(
    llm_client: Any | None = None,
) -> tuple[Any | None, str | None]:
    """Resolve an LLM client honoring config + thread-local X-Api-Keys.

    Returns ``(client, init_error_reason)``:
    - ``(None, None)`` when no API key / local provider is configured (true offline mode).
    - ``(None, reason)`` when a key/provider WAS configured but client creation failed.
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
    if (
        create_llm_client is _ORIG_CREATE_LLM_CLIENT
        and not has_any_key
        and provider != "ollama"
    ):
        return None, None

    call_cfg = dict(llm_cfg)
    call_cfg["allow_fallback"] = bool(has_any_key)

    try:
        return create_llm_client(call_cfg), None
    except Exception as exc:
        log.debug("inline_rewriter: LLM client unavailable (%s), using offline fallback", exc)
        if has_any_key or provider == "ollama":
            return None, _format_llm_error_reason(exc)
        return None, None


def _resolve_llm_client(llm_client: Any | None = None) -> Any | None:
    """Resolve an LLM client honoring config + thread-local X-Api-Keys.

    Never raises when no key is configured or provider initialization fails.
    """
    client, _err = _resolve_llm_client_with_error(llm_client)
    return client


def _slice_text(text: str, chunk_size: int = _STREAM_SLICE_CHARS) -> Iterator[str]:
    """Yield smooth slices of *text* for reliable SSE chunk streaming."""
    if not text:
        return
    for i in range(0, len(text), chunk_size):
        yield text[i : i + chunk_size]


def _build_done_payload(
    *,
    mode: str,
    original_text: str,
    rewritten_text: str,
    generation_mode: str,
    notice: str,
    finish_reason: str | None = None,
) -> dict[str, Any]:
    truncated = bool(finish_reason == "length")
    return {
        "status": "ok",
        "mode": mode,
        "mode_label": INLINE_REWRITE_MODES[mode],
        "original_text": original_text,
        "rewritten_text": rewritten_text,
        "generation_mode": generation_mode,
        "finish_reason": finish_reason,
        "truncated": truncated,
        "diff_stats": {
            "original_chars": len(original_text),
            "rewritten_chars": len(rewritten_text),
            "delta_chars": len(rewritten_text) - len(original_text),
        },
        "notice": notice,
    }


# ---------------------------------------------------------------------------
# Public API: Sync + Streaming
# ---------------------------------------------------------------------------


def inline_rewrite_passage(
    selected_text: str,
    *,
    mode: str = "deai",
    instruction: str = "",
    before_context: str = "",
    after_context: str = "",
    chapter_text: str = "",
    genre: str = "",
    style_name: str = "",
    llm_client: Any | None = None,
) -> dict[str, Any]:
    """Synchronously rewrite a selected novel passage.

    Raises ``ValueError`` on invalid input (length out of bounds, invalid mode,
    or missing ``instruction`` for ``custom`` mode).
    """
    _stripped, valid_mode, clean_instruction = validate_inline_rewrite_input(
        selected_text, mode, instruction
    )
    before, after = _extract_surrounding_context(
        selected_text, chapter_text, before_context, after_context
    )

    client, init_error = _resolve_llm_client_with_error(llm_client)
    rewritten = ""
    generation_mode = "offline_rule"
    notice = OFFLINE_FALLBACK_NOTICE
    finish_reason: str | None = None
    llm_error: str | None = init_error

    if client is not None:
        messages = _build_messages(
            selected_text,
            mode=valid_mode,
            instruction=clean_instruction,
            before_context=before,
            after_context=after,
            genre=genre,
            style_name=style_name,
        )
        max_tokens = min(4096, max(512, len(selected_text) * 3))
        try:
            resp = client.chat(
                messages,
                temperature=0.65 if valid_mode != "deai" else 0.5,
                max_tokens=max_tokens,
            )
            finish_reason = getattr(resp, "finish_reason", None)
            content = resp.content if hasattr(resp, "content") else str(resp)
            cleaned = _clean_llm_output(content)
            if cleaned:
                rewritten = cleaned
                generation_mode = "llm"
                notice = (
                    TRUNCATED_OUTPUT_NOTICE if finish_reason == "length" else ""
                )
            else:
                llm_error = "模型返回空内容"
        except Exception as exc:
            llm_error = _format_llm_error_reason(exc)
            log.warning(
                "inline_rewrite_passage: LLM call failed, falling back to offline rule: %s",
                exc,
            )

    if not rewritten:
        rewritten = _offline_polish_passage(selected_text, valid_mode)
        finish_reason = None
        if llm_error:
            generation_mode = "offline_fallback"
            notice = f"大模型调用失败（{llm_error}），已降级本地规则润色"
        else:
            generation_mode = "offline_rule"
            notice = OFFLINE_FALLBACK_NOTICE

    return _build_done_payload(
        mode=valid_mode,
        original_text=selected_text,
        rewritten_text=rewritten,
        generation_mode=generation_mode,
        notice=notice,
        finish_reason=finish_reason,
    )


def stream_inline_rewrite_passage(
    selected_text: str,
    *,
    mode: str = "deai",
    instruction: str = "",
    before_context: str = "",
    after_context: str = "",
    chapter_text: str = "",
    genre: str = "",
    style_name: str = "",
    llm_client: Any | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream inline passage rewrite events (``meta``, ``chunk``, ``done``, ``error``).

    Validates input eagerly before yielding any events.
    """
    _stripped, valid_mode, clean_instruction = validate_inline_rewrite_input(
        selected_text, mode, instruction
    )
    before, after = _extract_surrounding_context(
        selected_text, chapter_text, before_context, after_context
    )

    client, init_error = _resolve_llm_client_with_error(llm_client)

    yield {
        "event": "meta",
        "data": {
            "mode": valid_mode,
            "mode_label": INLINE_REWRITE_MODES[valid_mode],
            "original_chars": len(selected_text),
            "generation_mode": (
                "llm"
                if client is not None
                else ("offline_fallback" if init_error else "offline_rule")
            ),
        },
    }

    rewritten = ""
    generation_mode = "offline_rule"
    notice = OFFLINE_FALLBACK_NOTICE
    finish_reason: str | None = None
    llm_error: str | None = init_error
    emitted_any = False

    if client is not None:
        messages = _build_messages(
            selected_text,
            mode=valid_mode,
            instruction=clean_instruction,
            before_context=before,
            after_context=after,
            genre=genre,
            style_name=style_name,
        )
        max_tokens = min(4096, max(512, len(selected_text) * 3))
        temperature = 0.65 if valid_mode != "deai" else 0.5

        if hasattr(client, "chat_stream") and callable(client.chat_stream):
            parts: list[str] = []
            try:
                for piece in client.chat_stream(
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                ):
                    if not piece:
                        continue
                    piece_finish = getattr(piece, "finish_reason", None)
                    if piece_finish:
                        finish_reason = piece_finish
                    if isinstance(piece, str):
                        piece_str = piece
                    elif hasattr(piece, "content"):
                        piece_str = str(piece.content or "")
                    elif hasattr(piece, "delta"):
                        piece_str = str(piece.delta or "")
                    else:
                        piece_str = str(piece)
                    if not piece_str:
                        continue
                    parts.append(piece_str)
                    emitted_any = True
                    yield {"event": "chunk", "data": {"delta": piece_str}}
                if finish_reason is None:
                    finish_reason = getattr(client, "last_finish_reason", None)
                cleaned = _clean_llm_output("".join(parts))
                if cleaned:
                    rewritten = cleaned
                    generation_mode = "llm"
                    notice = (
                        TRUNCATED_OUTPUT_NOTICE if finish_reason == "length" else ""
                    )
                else:
                    llm_error = "模型返回空内容"
            except Exception as exc:
                llm_error = _format_llm_error_reason(exc)
                log.warning(
                    "stream_inline_rewrite_passage: chat_stream failed, falling back: %s",
                    exc,
                )
        else:
            try:
                resp = client.chat(
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                finish_reason = getattr(resp, "finish_reason", None)
                content = resp.content if hasattr(resp, "content") else str(resp)
                cleaned = _clean_llm_output(content)
                if cleaned:
                    rewritten = cleaned
                    generation_mode = "llm"
                    notice = (
                        TRUNCATED_OUTPUT_NOTICE if finish_reason == "length" else ""
                    )
                    for sl in _slice_text(rewritten):
                        emitted_any = True
                        yield {"event": "chunk", "data": {"delta": sl}}
                else:
                    llm_error = "模型返回空内容"
            except Exception as exc:
                llm_error = _format_llm_error_reason(exc)
                log.warning(
                    "stream_inline_rewrite_passage: chat failed, falling back: %s",
                    exc,
                )

    if not rewritten:
        rewritten = _offline_polish_passage(selected_text, valid_mode)
        finish_reason = None
        if llm_error:
            generation_mode = "offline_fallback"
            notice = f"大模型调用失败（{llm_error}），已降级本地规则润色"
        else:
            generation_mode = "offline_rule"
            notice = OFFLINE_FALLBACK_NOTICE
        if not emitted_any:
            for sl in _slice_text(rewritten):
                yield {"event": "chunk", "data": {"delta": sl}}

    yield {
        "event": "done",
        "data": _build_done_payload(
            mode=valid_mode,
            original_text=selected_text,
            rewritten_text=rewritten,
            generation_mode=generation_mode,
            notice=notice,
            finish_reason=finish_reason,
        ),
    }
