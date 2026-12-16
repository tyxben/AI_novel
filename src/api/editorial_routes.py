"""Editorial REST API routes (Direction B / v3.4).

Exposes Volume-Level 128K Health Audit & Golden Three Chapters Polish Studio:
- GET  /api/novels/{novel_id}/editorial/volume-audit
- POST /api/novels/{novel_id}/editorial/volume-audit
- GET  /api/novels/{novel_id}/editorial/golden-three
- POST /api/novels/{novel_id}/editorial/golden-three/ab-rewrite
- POST /api/novels/{novel_id}/editorial/golden-three/apply
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from fastapi import APIRouter, Body, HTTPException, Query, Request
from pydantic import BaseModel, Field

from src.api.helpers import extract_api_keys, get_workspace, validate_id
from src.novel.services.golden_three_polish import (
    apply_golden_three_variant,
    diagnose_golden_three,
    generate_golden_three_ab_variants,
)
from src.novel.services.volume_health_audit import (
    load_cached_volume_audit,
    run_volume_health_audit,
)
from src.utils.api_keys import clear_thread_keys, get_thread_keys, set_thread_keys

log = logging.getLogger("api.editorial")

router = APIRouter(prefix="/api/novels", tags=["editorial"])


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class VolumeAuditRequest(BaseModel):
    start_chapter: int = Field(default=1, ge=1)
    end_chapter: Optional[int] = Field(default=None, ge=1)
    use_decision_gate: bool = True


class GoldenThreeABRequest(BaseModel):
    chapter_number: int = Field(..., ge=1, le=3)
    focus: str = Field(default="opening_hook", min_length=1, max_length=64)


class GoldenThreeApplyRequest(BaseModel):
    chapter_number: int = Field(..., ge=1, le=3)
    new_text: str = Field(..., min_length=20)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _novel_dir(novel_id: str) -> Path:
    validate_id(novel_id)
    base = (Path(get_workspace()) / "novels").resolve()
    novel_dir = (base / novel_id).resolve()
    if not novel_dir.is_relative_to(base) or novel_dir == base:
        raise HTTPException(400, f"Invalid novel_id: {novel_id!r}")
    if not (novel_dir / "novel.json").is_file():
        raise HTTPException(404, f"Novel not found: {novel_id}")
    return novel_dir


@contextmanager
def api_key_context(keys: dict[str, str] | None) -> Iterator[None]:
    """Temporarily apply request-scoped API keys to thread-local overlay."""
    if not keys:
        yield
        return
    prev = get_thread_keys()
    merged = {**prev, **keys}
    set_thread_keys(merged)
    try:
        yield
    finally:
        if prev:
            set_thread_keys(prev)
        else:
            clear_thread_keys()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/{novel_id}/editorial/volume-audit")
def get_volume_audit(novel_id: str):
    """读取缓存的卷级 128K 健康体检报告。"""
    novel_dir = _novel_dir(novel_id)
    report = load_cached_volume_audit(novel_dir)
    if report is None:
        return {"status": "ok", "exists": False, "report": None}
    return {"status": "ok", "exists": True, "report": report}


@router.post("/{novel_id}/editorial/volume-audit")
def post_volume_audit(
    novel_id: str,
    req: Optional[VolumeAuditRequest] = Body(default=None),
):
    """运行卷级 128K 健康体检并原子持久化结果。"""
    novel_dir = _novel_dir(novel_id)
    body = req or VolumeAuditRequest()
    if body.end_chapter is not None and body.end_chapter < body.start_chapter:
        raise HTTPException(400, "end_chapter 不能小于 start_chapter")

    try:
        report = run_volume_health_audit(
            novel_dir,
            start_chapter=body.start_chapter,
            end_chapter=body.end_chapter,
            use_decision_gate=body.use_decision_gate,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    return {"status": "ok", "report": report}


@router.get("/{novel_id}/editorial/golden-three")
def get_golden_three_diagnosis(
    novel_id: str,
    use_decision_gate: bool = Query(default=True),
):
    """执行黄金三章（第 1–3 章）五维留存诊断。"""
    novel_dir = _novel_dir(novel_id)
    try:
        diagnosis = diagnose_golden_three(
            novel_dir,
            use_decision_gate=use_decision_gate,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    return {"status": "ok", "diagnosis": diagnosis}


@router.post("/{novel_id}/editorial/golden-three/ab-rewrite")
def post_golden_three_ab_rewrite(
    novel_id: str,
    req: GoldenThreeABRequest,
    request: Request,
):
    """为黄金三章指定章节生成两版对比鲜明的 A/B 精修变体并返回同口径打分差值。"""
    novel_dir = _novel_dir(novel_id)
    keys = extract_api_keys(request)
    try:
        with api_key_context(keys):
            result = generate_golden_three_ab_variants(
                novel_dir,
                req.chapter_number,
                focus=req.focus,
            )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    return {"status": "ok", "result": result}


@router.post("/{novel_id}/editorial/golden-three/apply")
def post_golden_three_apply(
    novel_id: str,
    req: GoldenThreeApplyRequest,
):
    """将选中的黄金三章精修版本原子写回章节文件（自动创建 .bak.json 备份）。"""
    novel_dir = _novel_dir(novel_id)
    try:
        applied = apply_golden_three_variant(
            novel_dir,
            req.chapter_number,
            req.new_text,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    return {"status": "ok", "applied": applied}
