"""Checkpoint 读写 + state 列表维护（原 ``NovelPipeline`` 的 checkpoint 相关方法）。

全部为显式传参的模块级函数；``NovelPipeline`` 上的同名方法保留为
thin wrapper 委托到这里。所有 state 变更保持原地修改语义。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger("novel")


def _dedupe_chapters_list(chapters: list) -> list:
    """Deduplicate ``state['chapters']`` by ``chapter_number``.

    Background: earlier runs could append regenerated chapter records on
    top of a stale list without upserting, leaving two or three entries
    per chapter number in a single checkpoint file. This helper is the
    single healing pass invoked on every checkpoint load and at the top
    of ``generate_chapters``, so any historical duplication self-heals
    automatically — it is idempotent and safe to run repeatedly.

    Rules:
    - Group entries by ``chapter_number``.
    - When a group has more than one entry, keep the one with the highest
      ``word_count`` (the most complete/most recently regenerated copy).
    - Sort the deduped result by ``chapter_number`` ascending.
    - Entries missing or with ``None`` ``chapter_number`` are preserved
      unchanged at the end of the list (defensive — do not drop weird
      data, just do not dedupe it).
    - The input list is not mutated.
    """
    if not isinstance(chapters, list) or not chapters:
        return list(chapters or [])

    with_num: dict[int, dict] = {}
    without_num: list = []

    for entry in chapters:
        if not isinstance(entry, dict):
            without_num.append(entry)
            continue
        ch_num = entry.get("chapter_number")
        if ch_num is None:
            without_num.append(entry)
            continue
        existing = with_num.get(ch_num)
        if existing is None:
            with_num[ch_num] = entry
            continue
        existing_wc = existing.get("word_count") or 0
        new_wc = entry.get("word_count") or 0
        if new_wc > existing_wc:
            with_num[ch_num] = entry

    deduped = sorted(
        with_num.values(),
        key=lambda c: c.get("chapter_number") or 0,
    )
    result = deduped + without_num

    before = len(chapters)
    after = len(result)
    if after < before:
        log.info("chapters 列表去重：%d → %d 条", before, after)
    return result


def _upsert_rewritten_chapter(
    existing_chapters: list,
    ch_num: int,
    new_text: str,
    new_title: str,
) -> list:
    """Upsert a freshly-rewritten chapter into ``state['chapters']``.

    Used by ``apply_feedback`` when a chapter is rewritten from reader
    feedback. Wipes all existing entries for ``ch_num`` (defensively
    handling stale duplicates), builds a canonical new entry with
    invalidated quality fields, and returns a new sorted list.

    If no pre-existing entry is found for ``ch_num`` (e.g. the chapter
    exists on disk but ``state['chapters']`` was cleared/corrupted),
    a fresh entry is still constructed so the rewrite lands in state.

    Quality fields are explicitly nulled because the old scores were
    computed against the old text — ``rule_checked=False`` marks the
    chapter as "needs re-scoring".

    This helper is pure: ``existing_chapters`` is not mutated.
    """
    # Preserve any carry-over fields from the first existing entry
    # (e.g. chapter_id, generated_at), but we'll overwrite all the
    # content/quality fields below.
    new_entry: dict | None = None
    for ch_data in existing_chapters or []:
        if isinstance(ch_data, dict) and ch_data.get("chapter_number") == ch_num:
            new_entry = dict(ch_data)
            break
    if new_entry is None:
        new_entry = {"chapter_number": ch_num, "status": "draft"}
        log.info("第%d章在 state.chapters 中无原记录，新建条目", ch_num)

    new_entry["full_text"] = new_text
    new_entry["word_count"] = len(new_text)
    new_entry["title"] = new_title
    new_entry["quality_score"] = None
    new_entry["quality_scores"] = None
    new_entry["retention_scores"] = None
    new_entry["rule_passed"] = True
    new_entry["rule_checked"] = False
    new_entry["scored_by_llm"] = False

    remaining = [
        ch
        for ch in (existing_chapters or [])
        if not (isinstance(ch, dict) and ch.get("chapter_number") == ch_num)
    ]
    result = remaining + [new_entry]
    result.sort(
        key=lambda c: (c.get("chapter_number") or 0)
        if isinstance(c, dict)
        else 0
    )
    return result


def save_checkpoint(ckpt_path: Path, state: dict) -> None:
    """Save pipeline state as checkpoint JSON (atomic write)."""
    ckpt_path.parent.mkdir(parents=True, exist_ok=True)

    # Filter out non-serializable fields
    serializable = {}
    # chapters_text carries every chapter's full text (O(total_words))
    # and is fully rebuildable from the on-disk .txt files — the
    # chapters_text init blocks in the generate flows repopulate it
    # from disk whenever it is missing/empty after _load_checkpoint.
    # Persisting it would rewrite the entire novel text on each
    # per-chapter checkpoint save (O(n^2) disk growth), so strip it
    # here just like chapters[*].full_text below.
    skip_keys = {"memory", "chapters_text"}
    for k, v in state.items():
        if k in skip_keys:
            continue
        try:
            json.dumps(v, ensure_ascii=False)
            serializable[k] = v
        except (TypeError, ValueError):
            log.debug("跳过不可序列化字段: %s", k)

    # Strip full_text from chapters before saving (content lives in .txt files)
    if "chapters" in serializable:
        serializable["chapters"] = [
            {k: v for k, v in ch.items() if k != "full_text"}
            for ch in serializable["chapters"]
        ]

    # Atomic write: temp file + rename to prevent corruption on crash
    fd, tmp_path = tempfile.mkstemp(
        dir=str(ckpt_path.parent), suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(serializable, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, str(ckpt_path))
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def load_checkpoint(ckpt_path: Path) -> dict | None:
    """Load checkpoint JSON. Returns None if not found."""
    if not ckpt_path.exists():
        return None
    with open(ckpt_path, encoding="utf-8") as f:
        data = json.load(f)
    # JSON round-trip converts int dict keys to strings; restore retry_counts & replan_counts
    for _int_key_dict in ("retry_counts", "replan_counts"):
        if _int_key_dict in data and isinstance(data[_int_key_dict], dict):
            restored: dict = {}
            for k, v in data[_int_key_dict].items():
                try:
                    restored[int(k)] = v
                except (TypeError, ValueError):
                    restored[k] = v
            data[_int_key_dict] = restored
    # Heal any historical duplication in the chapters list on every load.
    if "chapters" in data and isinstance(data["chapters"], list):
        data["chapters"] = _dedupe_chapters_list(data["chapters"])
    # Drop stale LLM provider/model whose API key is no longer available
    # in the current environment.  Without this, every LLM call first
    # tries the stale provider, fails, prints a warning, and falls back
    # to auto-detect — wasting time and polluting logs.
    _drop_stale_llm_provider(data)
    return data


def _drop_stale_llm_provider(state: dict) -> None:
    """If the checkpoint's LLM provider has no usable API key in env,
    strip ``provider`` / ``model`` / ``api_key`` so ``create_llm_client``
    falls back to current ``config.yaml`` and env-based auto-detection.

    Mutates ``state`` in place.
    """
    from src.llm.llm_client import _PROVIDER_KEY_ENV
    from src.utils.api_keys import get_api_key

    llm_cfg = state.get("config", {}).get("llm")
    if not isinstance(llm_cfg, dict):
        return
    provider = llm_cfg.get("provider")
    if not provider or provider == "auto":
        return
    env_key = _PROVIDER_KEY_ENV.get(provider)
    # Unknown providers (e.g. ollama) and explicit api_key entries are
    # left alone — only purge when we *know* the env-key is required
    # and missing.
    if env_key is None:
        return
    if llm_cfg.get("api_key"):
        return
    if get_api_key(env_key):
        return
    log.info(
        "Checkpoint provider %r has no %s in env; reverting to auto-detect.",
        provider,
        env_key,
    )
    for k in ("provider", "model", "api_key", "api_key_env", "base_url"):
        llm_cfg.pop(k, None)


def _refresh_state_from_novel(state: dict, novel_data: dict | None) -> dict:
    """Merge authoritative fields from novel.json into runtime state.

    Edit operations (via edit_service) write to novel.json only.
    The checkpoint may still contain stale data.  This method brings
    outline / characters / world_setting / style_name up-to-date so
    that generate_chapters() and apply_feedback() see the latest edits.

    Args:
        state: Runtime state loaded from checkpoint.json.
        novel_data: Dict loaded from novel.json (may be None).

    Returns:
        The *same* state dict, mutated in-place for convenience.
    """
    if not novel_data:
        return state

    for key in ("outline", "characters", "world_setting"):
        if key in novel_data:
            state[key] = novel_data[key]

    # Refresh main_storyline from outline
    if "outline" in novel_data and isinstance(novel_data["outline"], dict):
        if "main_storyline" in novel_data["outline"]:
            state["main_storyline"] = novel_data["outline"]["main_storyline"]

    # Refresh style_name
    if "style_name" in novel_data:
        state["style_name"] = novel_data["style_name"]

    # Refresh style_bible (Intervention D)
    if "style_bible" in novel_data:
        state["style_bible"] = novel_data["style_bible"]

    return state
