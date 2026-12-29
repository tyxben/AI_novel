"""v4.0 Cost & Efficiency Observability — Thread-Safe SQLite UsageTracker.

Records token usage, estimated USD/CNY cost, latency, and local System One
(``d1-2B``) interception savings across LLM calls, media generation, and
DecisionGate evaluations without ever blocking or failing caller workflows.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger("usage_tracker")

# ---------------------------------------------------------------------------
# Constants & Pricing Table
# ---------------------------------------------------------------------------

USD_TO_CNY: float = 7.25
D1_INTERCEPT_SAVED_USD: float = 0.015

CATEGORY_LABELS: dict[str, str] = {
    "llm": "大语言模型",
    "d1_gate": "本地 d1-2B 决策",
    "image": "AI 生图",
    "video": "AI 视频",
    "tts": "语音合成",
}

_FREE_PROVIDERS: frozenset[str] = frozenset({
    "ollama",
    "local_d1",
    "local",
    "system_one_local",
})

# Ordered from most specific substring to most general: (pattern, input_$/1M, output_$/1M)
_LLM_PRICING_RULES: tuple[tuple[str, float, float], ...] = (
    ("deepseek-reasoner", 0.55, 2.19),
    ("deepseek-r1", 0.55, 2.19),
    ("deepseek-chat", 0.27, 1.10),
    ("deepseek", 0.27, 1.10),
    ("gpt-4o-mini", 0.15, 0.60),
    ("gpt-4o", 2.50, 10.0),
    ("gemini-2.5-flash", 0.15, 0.60),
    ("gemini-2.0-flash", 0.15, 0.60),
    ("gemini-2.5-pro", 1.25, 10.0),
    ("gemini-1.5-pro", 1.25, 10.0),
    ("minimax", 0.30, 1.20),
    ("kimi", 0.60, 2.50),
    ("moonshot", 0.60, 2.50),
    ("glm", 0.35, 1.40),
)

_FALLBACK_LLM_RATE: tuple[float, float] = (0.40, 1.60)

# ---------------------------------------------------------------------------
# Storage Path & Thread-Safety State
# ---------------------------------------------------------------------------

_DB_LOCK = threading.Lock()
_CUSTOM_DB_PATH: Path | None = None
_INITIALIZED_DBS: set[str] = set()
_CTX_LOCAL = threading.local()

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    project_id TEXT NOT NULL DEFAULT 'global',
    category TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'general',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    units REAL NOT NULL DEFAULT 1.0,
    latency_ms REAL NOT NULL DEFAULT 0.0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    saved_usd REAL NOT NULL DEFAULT 0.0,
    d1_intercepted INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_usage_events_created_at
    ON usage_events (created_at);
CREATE INDEX IF NOT EXISTS idx_usage_events_project_id
    ON usage_events (project_id);
"""


def set_usage_db_path(path: Path | str | None) -> None:
    """Override the SQLite DB path (pass ``None`` to restore env/default resolution)."""
    global _CUSTOM_DB_PATH
    with _DB_LOCK:
        _CUSTOM_DB_PATH = Path(path) if path is not None else None
        _INITIALIZED_DBS.clear()


def get_usage_db_path() -> Path:
    """Return the active SQLite usage database path."""
    if _CUSTOM_DB_PATH is not None:
        return _CUSTOM_DB_PATH
    env_path = (os.environ.get("AI_NOVEL_USAGE_DB") or "").strip()
    if env_path:
        return Path(env_path)
    return Path.home() / ".novel-video" / "usage.db"


def _connect() -> sqlite3.Connection:
    db_path = get_usage_db_path()
    db_key = str(db_path.resolve()) if db_path.is_absolute() else str(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if db_key not in _INITIALIZED_DBS or not db_path.exists():
        conn.executescript(_SCHEMA_SQL)
        conn.commit()
        _INITIALIZED_DBS.add(db_key)
    return conn


# ---------------------------------------------------------------------------
# Thread-Local Usage Context
# ---------------------------------------------------------------------------


def get_usage_context() -> tuple[str, str]:
    """Return the current thread's ``(project_id, stage)`` context."""
    project_id = getattr(_CTX_LOCAL, "project_id", None) or "global"
    stage = getattr(_CTX_LOCAL, "stage", None) or "general"
    return str(project_id), str(stage)


@contextmanager
def usage_context(
    project_id: str | None = None,
    stage: str | None = None,
) -> Iterator[tuple[str, str]]:
    """Temporarily bind ``project_id`` and/or ``stage`` for usage attribution."""
    prev_project = getattr(_CTX_LOCAL, "project_id", None)
    prev_stage = getattr(_CTX_LOCAL, "stage", None)
    if project_id is not None:
        _CTX_LOCAL.project_id = str(project_id)
    if stage is not None:
        _CTX_LOCAL.stage = str(stage)
    try:
        yield get_usage_context()
    finally:
        _CTX_LOCAL.project_id = prev_project
        _CTX_LOCAL.stage = prev_stage


# ---------------------------------------------------------------------------
# Pricing Estimation
# ---------------------------------------------------------------------------


def estimate_llm_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    provider: str = "",
) -> float:
    """Estimate USD cost for an LLM call using approximate per-1M-token rates."""
    prov = (provider or "").strip().lower()
    mdl = (model or "").strip().lower()

    if prov in _FREE_PROVIDERS:
        return 0.0
    if mdl.startswith(("ollama/", "local/", "local_d1/")) or "d1-2b" in mdl or "clef-flash" in mdl:
        return 0.0

    p_toks = max(0, int(prompt_tokens or 0))
    c_toks = max(0, int(completion_tokens or 0))
    if p_toks == 0 and c_toks == 0:
        return 0.0

    in_rate, out_rate = _FALLBACK_LLM_RATE
    matched = False
    for pattern, r_in, r_out in _LLM_PRICING_RULES:
        if pattern in mdl:
            in_rate, out_rate = r_in, r_out
            matched = True
            break

    if not matched:
        if "gemini" in mdl and "flash" in mdl:
            in_rate, out_rate = 0.15, 0.60
        elif "gemini" in mdl and "pro" in mdl:
            in_rate, out_rate = 1.25, 10.0
        elif prov == "deepseek":
            in_rate, out_rate = 0.27, 1.10
        elif prov == "minimax":
            in_rate, out_rate = 0.30, 1.20
        elif prov in {"kimi", "kimi_coding", "moonshot"}:
            in_rate, out_rate = 0.60, 2.50
        elif prov in {"zhipu", "glm"}:
            in_rate, out_rate = 0.35, 1.40
        elif prov == "gemini":
            in_rate, out_rate = 0.15, 0.60

    return (p_toks * in_rate + c_toks * out_rate) / 1_000_000.0


# ---------------------------------------------------------------------------
# Non-Blocking Event Recorders
# ---------------------------------------------------------------------------


def _insert_event(
    *,
    category: str,
    provider: str,
    model: str,
    stage: str | None,
    project_id: str | None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int = 0,
    units: float = 1.0,
    latency_ms: float = 0.0,
    cost_usd: float = 0.0,
    saved_usd: float = 0.0,
    d1_intercepted: int = 0,
    meta: dict[str, Any] | None = None,
) -> None:
    ctx_project, ctx_stage = get_usage_context()
    eff_project = (project_id or "").strip() or ctx_project
    eff_stage = (stage or "").strip() or ctx_stage
    now_iso = datetime.now(timezone.utc).isoformat()
    meta_str = "{}"
    if meta:
        try:
            meta_str = json.dumps(meta, ensure_ascii=False, default=str)
        except Exception:
            meta_str = "{}"

    try:
        with _DB_LOCK:
            conn = _connect()
            try:
                conn.execute(
                    """
                    INSERT INTO usage_events (
                        created_at, project_id, category, provider, model, stage,
                        prompt_tokens, completion_tokens, total_tokens,
                        units, latency_ms, cost_usd, saved_usd, d1_intercepted, meta_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        now_iso,
                        eff_project,
                        str(category),
                        str(provider or ""),
                        str(model or ""),
                        eff_stage,
                        int(prompt_tokens or 0),
                        int(completion_tokens or 0),
                        int(total_tokens or 0),
                        float(units),
                        float(latency_ms or 0.0),
                        float(cost_usd or 0.0),
                        float(saved_usd or 0.0),
                        1 if d1_intercepted else 0,
                        meta_str,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as exc:
        log.debug("UsageTracker write skipped due to DB error: %s", exc)


def record_llm_usage(
    *,
    provider: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int | None = None,
    latency_ms: float = 0.0,
    project_id: str | None = None,
    stage: str | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Record an LLM invocation (non-blocking; never raises)."""
    try:
        p_toks = max(0, int(prompt_tokens or 0))
        c_toks = max(0, int(completion_tokens or 0))
        t_toks = (p_toks + c_toks) if total_tokens is None else max(0, int(total_tokens or 0))
        cost_usd = estimate_llm_cost_usd(model, p_toks, c_toks, provider=provider)
        _insert_event(
            category="llm",
            provider=provider,
            model=model,
            stage=stage,
            project_id=project_id,
            prompt_tokens=p_toks,
            completion_tokens=c_toks,
            total_tokens=t_toks,
            units=1.0,
            latency_ms=latency_ms,
            cost_usd=cost_usd,
            saved_usd=0.0,
            d1_intercepted=0,
            meta=meta,
        )
    except Exception as exc:
        log.debug("record_llm_usage failed: %s", exc)


def record_media_usage(
    *,
    category: str,
    provider: str,
    model: str = "",
    units: float = 1.0,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
    project_id: str | None = None,
    stage: str | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Record an image / video / TTS generation call (non-blocking; never raises)."""
    try:
        _insert_event(
            category=category,
            provider=provider,
            model=model,
            stage=stage,
            project_id=project_id,
            units=units,
            latency_ms=latency_ms,
            cost_usd=max(0.0, float(cost_usd or 0.0)),
            saved_usd=0.0,
            d1_intercepted=0,
            meta=meta,
        )
    except Exception as exc:
        log.debug("record_media_usage failed: %s", exc)


def record_d1_usage(
    *,
    model: str,
    latency_ms: float = 0.0,
    intercepted: bool = False,
    saved_usd: float | None = None,
    stage: str | None = None,
    project_id: str | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Record a local System One (d1-2B) evaluation or cloud-call interception."""
    try:
        if intercepted:
            eff_saved = D1_INTERCEPT_SAVED_USD if saved_usd is None else max(0.0, float(saved_usd))
        else:
            eff_saved = 0.0 if saved_usd is None else max(0.0, float(saved_usd))
        _insert_event(
            category="d1_gate",
            provider="local_d1",
            model=model,
            stage=stage or ("d1_intercept" if intercepted else "system_one_eval"),
            project_id=project_id,
            units=1.0,
            latency_ms=latency_ms,
            cost_usd=0.0,
            saved_usd=eff_saved,
            d1_intercepted=1 if intercepted else 0,
            meta=meta,
        )
    except Exception as exc:
        log.debug("record_d1_usage failed: %s", exc)


# ---------------------------------------------------------------------------
# Query & Clear
# ---------------------------------------------------------------------------


def _resolve_project_title(project_id: str, workspace: Path | None, cache: dict[str, str]) -> str:
    if project_id in cache:
        return cache[project_id]

    if project_id == "global":
        cache[project_id] = "全局 / 未归属"
        return cache[project_id]

    title = project_id
    if workspace is not None:
        novel_json = workspace / "novels" / project_id / "novel.json"
        if novel_json.is_file():
            try:
                data = json.loads(novel_json.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("title"):
                    title = str(data["title"])
            except Exception:
                pass
        else:
            concept_json = workspace / "videos" / project_id / "concept.json"
            if concept_json.is_file():
                try:
                    data = json.loads(concept_json.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and data.get("title"):
                        title = str(data["title"])
                except Exception:
                    pass

    cache[project_id] = title
    return title


def get_analytics_summary(
    *,
    days: int = 30,
    project_id: str | None = None,
    workspace: Path | None = None,
    exclude_test: bool = False,
) -> dict[str, Any]:
    """Aggregate usage metrics, costs, d1 savings, trends, and recent events.

    When *exclude_test* is ``True``, synthetic/test rows (``provider`` in
    ``('test', 'fake')`` or ``model`` matching ``test%`` / ``fake-%``) are
    excluded in SQL before computing every aggregate metric so totals,
    daily trends, breakdowns, and recent events stay consistent.
    """
    cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))).isoformat()
    ws_path = Path(workspace) if workspace is not None else None

    where_clauses: list[str] = ["created_at >= ?"]
    params: list[Any] = [cutoff_iso]
    if project_id:
        where_clauses.append("project_id = ?")
        params.append(project_id)
    if exclude_test:
        where_clauses.append(
            "NOT ("
            "LOWER(COALESCE(provider, '')) IN ('test', 'fake') "
            "OR LOWER(COALESCE(model, '')) LIKE 'test%' "
            "OR LOWER(COALESCE(model, '')) LIKE 'fake-%'"
            ")"
        )
    where_sql = " AND ".join(where_clauses)

    rows: list[sqlite3.Row] = []
    with _DB_LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM usage_events WHERE {where_sql} ORDER BY id ASC",
                params,
            ).fetchall()
        finally:
            conn.close()

    total_calls = len(rows)
    llm_calls = 0
    image_calls = 0
    video_calls = 0
    tts_calls = 0
    d1_calls = 0
    d1_intercepts = 0
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    total_cost_usd = 0.0
    total_saved_usd = 0.0
    llm_latency_sum = 0.0
    d1_latency_sum = 0.0

    proj_acc: dict[str, dict[str, Any]] = {}
    cat_acc: dict[str, dict[str, Any]] = {}
    model_acc: dict[tuple[str, str, str], dict[str, Any]] = {}
    daily_acc: dict[str, dict[str, Any]] = {}
    title_cache: dict[str, str] = {}

    for row in rows:
        cat = str(row["category"])
        pid = str(row["project_id"])
        prov = str(row["provider"])
        mdl = str(row["model"])
        p_tok = int(row["prompt_tokens"] or 0)
        c_tok = int(row["completion_tokens"] or 0)
        t_tok = int(row["total_tokens"] or 0)
        lat = float(row["latency_ms"] or 0.0)
        cost = float(row["cost_usd"] or 0.0)
        saved = float(row["saved_usd"] or 0.0)
        intercepted = int(row["d1_intercepted"] or 0)
        created_at = str(row["created_at"])
        day_key = created_at[:10]

        if cat == "llm":
            llm_calls += 1
            llm_latency_sum += lat
        elif cat == "image":
            image_calls += 1
        elif cat == "video":
            video_calls += 1
        elif cat == "tts":
            tts_calls += 1
        elif cat == "d1_gate":
            d1_calls += 1
            d1_latency_sum += lat

        d1_intercepts += intercepted
        prompt_tokens += p_tok
        completion_tokens += c_tok
        total_tokens += t_tok
        total_cost_usd += cost
        total_saved_usd += saved

        # by_project
        p_entry = proj_acc.setdefault(
            pid,
            {
                "project_id": pid,
                "project_title": _resolve_project_title(pid, ws_path, title_cache),
                "calls": 0,
                "llm_calls": 0,
                "d1_calls": 0,
                "d1_intercepts": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "saved_usd": 0.0,
            },
        )
        p_entry["calls"] += 1
        if cat == "llm":
            p_entry["llm_calls"] += 1
        elif cat == "d1_gate":
            p_entry["d1_calls"] += 1
        p_entry["d1_intercepts"] += intercepted
        p_entry["total_tokens"] += t_tok
        p_entry["cost_usd"] += cost
        p_entry["saved_usd"] += saved

        # by_category
        c_entry = cat_acc.setdefault(
            cat,
            {
                "category": cat,
                "label": CATEGORY_LABELS.get(cat, cat),
                "calls": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "saved_usd": 0.0,
                "_lat_sum": 0.0,
            },
        )
        c_entry["calls"] += 1
        c_entry["total_tokens"] += t_tok
        c_entry["cost_usd"] += cost
        c_entry["saved_usd"] += saved
        c_entry["_lat_sum"] += lat

        # by_model
        m_key = (prov, mdl, cat)
        m_entry = model_acc.setdefault(
            m_key,
            {
                "provider": prov,
                "model": mdl,
                "category": cat,
                "calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "saved_usd": 0.0,
                "_lat_sum": 0.0,
            },
        )
        m_entry["calls"] += 1
        m_entry["prompt_tokens"] += p_tok
        m_entry["completion_tokens"] += c_tok
        m_entry["total_tokens"] += t_tok
        m_entry["cost_usd"] += cost
        m_entry["saved_usd"] += saved
        m_entry["_lat_sum"] += lat

        # daily_trend
        d_entry = daily_acc.setdefault(
            day_key,
            {
                "date": day_key,
                "calls": 0,
                "llm_calls": 0,
                "d1_calls": 0,
                "d1_intercepts": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "saved_usd": 0.0,
            },
        )
        d_entry["calls"] += 1
        if cat == "llm":
            d_entry["llm_calls"] += 1
        elif cat == "d1_gate":
            d_entry["d1_calls"] += 1
        d_entry["d1_intercepts"] += intercepted
        d_entry["total_tokens"] += t_tok
        d_entry["cost_usd"] += cost
        d_entry["saved_usd"] += saved

    denom = total_cost_usd + total_saved_usd
    net_savings_ratio = (total_saved_usd / denom) if denom > 0 else 0.0

    totals = {
        "total_calls": total_calls,
        "llm_calls": llm_calls,
        "image_calls": image_calls,
        "video_calls": video_calls,
        "tts_calls": tts_calls,
        "d1_calls": d1_calls,
        "d1_intercepts": d1_intercepts,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost_usd, 6),
        "total_cost_cny": round(total_cost_usd * USD_TO_CNY, 4),
        "total_saved_usd": round(total_saved_usd, 6),
        "total_saved_cny": round(total_saved_usd * USD_TO_CNY, 4),
        "net_savings_ratio": round(net_savings_ratio, 4),
        "avg_llm_latency_ms": round(llm_latency_sum / llm_calls, 1) if llm_calls else 0.0,
        "avg_d1_latency_ms": round(d1_latency_sum / d1_calls, 1) if d1_calls else 0.0,
    }

    by_project = []
    for entry in proj_acc.values():
        c_usd = entry["cost_usd"]
        s_usd = entry["saved_usd"]
        by_project.append({
            **entry,
            "cost_usd": round(c_usd, 6),
            "cost_cny": round(c_usd * USD_TO_CNY, 4),
            "saved_usd": round(s_usd, 6),
            "saved_cny": round(s_usd * USD_TO_CNY, 4),
        })
    by_project.sort(key=lambda x: (-x["cost_usd"], -x["calls"], x["project_id"]))

    by_category = []
    for entry in cat_acc.values():
        calls = entry["calls"]
        c_usd = entry["cost_usd"]
        s_usd = entry["saved_usd"]
        lat_sum = entry.pop("_lat_sum")
        by_category.append({
            **entry,
            "cost_usd": round(c_usd, 6),
            "cost_cny": round(c_usd * USD_TO_CNY, 4),
            "saved_usd": round(s_usd, 6),
            "saved_cny": round(s_usd * USD_TO_CNY, 4),
            "avg_latency_ms": round(lat_sum / calls, 1) if calls else 0.0,
        })
    by_category.sort(key=lambda x: (-x["cost_usd"], -x["calls"]))

    by_model = []
    for entry in model_acc.values():
        calls = entry["calls"]
        c_usd = entry["cost_usd"]
        s_usd = entry["saved_usd"]
        lat_sum = entry.pop("_lat_sum")
        by_model.append({
            **entry,
            "cost_usd": round(c_usd, 6),
            "cost_cny": round(c_usd * USD_TO_CNY, 4),
            "saved_usd": round(s_usd, 6),
            "saved_cny": round(s_usd * USD_TO_CNY, 4),
            "avg_latency_ms": round(lat_sum / calls, 1) if calls else 0.0,
        })
    by_model.sort(key=lambda x: (-x["cost_usd"], -x["calls"], x["model"]))

    daily_trend = []
    for day_key in sorted(daily_acc.keys()):
        entry = daily_acc[day_key]
        c_usd = entry["cost_usd"]
        s_usd = entry["saved_usd"]
        daily_trend.append({
            **entry,
            "cost_usd": round(c_usd, 6),
            "cost_cny": round(c_usd * USD_TO_CNY, 4),
            "saved_usd": round(s_usd, 6),
            "saved_cny": round(s_usd * USD_TO_CNY, 4),
        })

    recent_events: list[dict[str, Any]] = []
    for row in reversed(rows[-30:]):
        cat = str(row["category"])
        pid = str(row["project_id"])
        c_usd = float(row["cost_usd"] or 0.0)
        s_usd = float(row["saved_usd"] or 0.0)
        try:
            meta_obj = json.loads(row["meta_json"] or "{}")
            if not isinstance(meta_obj, dict):
                meta_obj = {}
        except Exception:
            meta_obj = {}
        recent_events.append({
            "id": int(row["id"]),
            "created_at": str(row["created_at"]),
            "project_id": pid,
            "project_title": _resolve_project_title(pid, ws_path, title_cache),
            "category": cat,
            "category_label": CATEGORY_LABELS.get(cat, cat),
            "provider": str(row["provider"]),
            "model": str(row["model"]),
            "stage": str(row["stage"]),
            "prompt_tokens": int(row["prompt_tokens"] or 0),
            "completion_tokens": int(row["completion_tokens"] or 0),
            "total_tokens": int(row["total_tokens"] or 0),
            "units": float(row["units"] or 1.0),
            "latency_ms": round(float(row["latency_ms"] or 0.0), 1),
            "cost_usd": round(c_usd, 6),
            "cost_cny": round(c_usd * USD_TO_CNY, 4),
            "saved_usd": round(s_usd, 6),
            "saved_cny": round(s_usd * USD_TO_CNY, 4),
            "d1_intercepted": bool(row["d1_intercepted"]),
            "meta": meta_obj,
        })

    return {
        "days": int(days),
        "project_id": project_id,
        "exclude_test": bool(exclude_test),
        "usd_to_cny": USD_TO_CNY,
        "totals": totals,
        "by_project": by_project,
        "by_category": by_category,
        "by_model": by_model,
        "daily_trend": daily_trend,
        "recent_events": recent_events,
    }


def clear_usage_events() -> int:
    """Delete all recorded usage events and return the number of rows deleted."""
    with _DB_LOCK:
        conn = _connect()
        try:
            cur = conn.execute("DELETE FROM usage_events")
            conn.commit()
            return int(cur.rowcount or 0)
        finally:
            conn.close()


__all__ = [
    "CATEGORY_LABELS",
    "D1_INTERCEPT_SAVED_USD",
    "USD_TO_CNY",
    "clear_usage_events",
    "estimate_llm_cost_usd",
    "get_analytics_summary",
    "get_usage_context",
    "get_usage_db_path",
    "record_d1_usage",
    "record_llm_usage",
    "record_media_usage",
    "set_usage_db_path",
    "usage_context",
]
