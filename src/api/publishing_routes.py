"""Publication-Grade EPUB3 & Platform Publishing / Compliance REST API routes (v4.2).

Endpoints:
- POST /api/novels/{novel_id}/publish/epub
- GET  /api/novels/{novel_id}/publish/epub/download
- POST /api/novels/{novel_id}/publish/compliance-check
- POST /api/novels/{novel_id}/publish/packaging
- POST /api/novels/{novel_id}/publish/promo-card
- GET  /api/novels/{novel_id}/publish/promo-card/{filename}
"""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Literal, Optional

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from src.api.helpers import extract_api_keys, get_workspace, validate_id
from src.novel.services.epub_exporter import build_novel_epub
from src.novel.services.publishing_kit import (
    generate_publishing_packaging,
    render_promo_card_image,
    run_compliance_check,
)
from src.utils.api_keys import clear_thread_keys, get_thread_keys, set_thread_keys

log = logging.getLogger("api.publishing")

router = APIRouter(prefix="/api/novels", tags=["publishing"])

_SAFE_PNG_NAME_RE = re.compile(r"^[a-zA-Z0-9_\-]+\.png$")


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class EpubExportRequest(BaseModel):
    author: str = Field(default="", max_length=120)
    include_characters: bool = True


class ComplianceCheckRequest(BaseModel):
    chapters: Optional[list[int]] = Field(default=None)
    custom_words: Optional[list[str]] = Field(default=None)


class PackagingRequest(BaseModel):
    platform: Literal["tomato", "qidian", "jinjiang", "xiaohongshu"] = "tomato"


class PromoCardRequest(BaseModel):
    platform: str = Field(default="xiaohongshu", min_length=1, max_length=40)
    headline: Optional[str] = Field(default=None, max_length=160)
    quote: Optional[str] = Field(default=None, max_length=300)
    style: Literal["ink_gold", "crimson_noir", "jade_mist"] = "ink_gold"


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


@router.post("/{novel_id}/publish/epub")
def post_export_epub(
    novel_id: str,
    req: Optional[EpubExportRequest] = Body(default=None),
):
    """生成出版级 EPUB 3.0 电子书并返回下载链接与统计元数据（绝不泄露宿主机路径）。"""
    novel_dir = _novel_dir(novel_id)
    body = req or EpubExportRequest()

    try:
        raw_result = build_novel_epub(
            novel_dir,
            author=body.author,
            include_characters=body.include_characters,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        log.exception("生成 EPUB 失败 novel=%s", novel_id)
        raise HTTPException(500, f"生成 EPUB 失败: {exc}") from exc

    safe_result = {k: v for k, v in raw_result.items() if k != "epub_path"}
    return {
        "status": "ok",
        "download_url": f"/api/novels/{novel_id}/publish/epub/download",
        **safe_result,
    }


@router.get("/{novel_id}/publish/epub/download")
def download_epub(novel_id: str):
    """下载已生成的 EPUB 3.0 电子书文件。"""
    novel_dir = _novel_dir(novel_id)
    exports_dir = (novel_dir / "exports").resolve()
    cand = exports_dir / f"{novel_id}.epub"
    if cand.is_symlink():
        raise HTTPException(400, "Invalid EPUB path")
    resolved = cand.resolve()
    if not resolved.is_relative_to(exports_dir) or resolved == exports_dir:
        raise HTTPException(400, "Invalid EPUB path")
    if not resolved.is_file():
        raise HTTPException(404, f"EPUB not generated yet for novel: {novel_id}")

    return FileResponse(
        path=str(resolved),
        media_type="application/epub+zip",
        filename=resolved.name,
    )


@router.post("/{novel_id}/publish/compliance-check")
def post_compliance_check(
    novel_id: str,
    req: Optional[ComplianceCheckRequest] = Body(default=None),
):
    """对指定章节或全书执行网文合规敏感词体检。"""
    novel_dir = _novel_dir(novel_id)
    body = req or ComplianceCheckRequest()

    try:
        report = run_compliance_check(
            novel_dir,
            chapters=body.chapters,
            custom_words=body.custom_words,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    return {"status": "ok", "report": report}


@router.post("/{novel_id}/publish/packaging")
def post_publishing_packaging(
    novel_id: str,
    request: Request,
    req: Optional[PackagingRequest] = Body(default=None),
):
    """生成指定平台的爆款书名、双版简介、前三章标题升级与推文文案。"""
    novel_dir = _novel_dir(novel_id)
    body = req or PackagingRequest()
    keys = extract_api_keys(request)

    try:
        with api_key_context(keys):
            packaging = generate_publishing_packaging(
                novel_dir,
                platform=body.platform,
            )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    return {"status": "ok", "packaging": packaging}


@router.post("/{novel_id}/publish/promo-card")
def post_render_promo_card(
    novel_id: str,
    req: Optional[PromoCardRequest] = Body(default=None),
):
    """生成 1080x1440 (3:4) 宣发海报 PNG 并返回静态预览 URL。"""
    novel_dir = _novel_dir(novel_id)
    body = req or PromoCardRequest()

    try:
        card = render_promo_card_image(
            novel_dir,
            platform=body.platform,
            headline=body.headline,
            quote=body.quote,
            style=body.style,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        log.exception("渲染宣发海报失败 novel=%s", novel_id)
        raise HTTPException(500, f"渲染宣发海报失败: {exc}") from exc

    return {"status": "ok", "card": card}


@router.get("/{novel_id}/publish/promo-card/{filename}")
def get_promo_card_image(novel_id: str, filename: str):
    """严格校验文件名与受控目录后返回已生成的 PNG 宣发海报。"""
    novel_dir = _novel_dir(novel_id)
    if not filename or not _SAFE_PNG_NAME_RE.match(filename):
        raise HTTPException(400, f"Invalid promo card filename: {filename!r}")

    exports_dir = (novel_dir / "exports").resolve()
    cand = exports_dir / filename
    if cand.is_symlink():
        raise HTTPException(400, "Invalid promo card path")
    resolved = cand.resolve()
    if not resolved.is_relative_to(exports_dir) or resolved == exports_dir:
        raise HTTPException(400, "Invalid promo card path")
    if not resolved.is_file():
        raise HTTPException(404, f"Promo card not found: {filename}")

    return FileResponse(
        path=str(resolved),
        media_type="image/png",
        filename=resolved.name,
    )
