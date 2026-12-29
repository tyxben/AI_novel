"""PPT workspace REST endpoints."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from src.api.helpers import validate_id, get_workspace, submit_to_queue, extract_api_keys
from src.ppt.d1_layout_qc import run_ppt_layout_qc
from src.ppt.novel_ip_deck import generate_novel_ip_deck

log = logging.getLogger("api.ppt")

router = APIRouter(prefix="/api/ppt", tags=["ppt"])


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class PPTCreateRequest(BaseModel):
    """Create PPT — submits an outline task (V2 stage 1)."""
    topic: Optional[str] = None
    document_text: Optional[str] = None
    audience: str = "business"
    scenario: str = "quarterly_review"
    theme: str = "modern"
    target_pages: Optional[int] = None


class PPTContinueRequest(BaseModel):
    """Continue from outline (V2 stage 2)."""
    edited_outline: dict
    generate_images: bool = True
    theme: str = "modern"


class PPTRenderRequest(BaseModel):
    """Render HTML preview."""
    theme: str = "modern"


class PPTExportRequest(BaseModel):
    """Export to PPTX."""
    html_path: str
    extract_text: bool = True


class PPTFromNovelRequest(BaseModel):
    """One-click generate IP pitch deck PPT from a novel project."""
    novel_id: str
    audience: str = "影视制片方 / 出版编辑"
    theme: str = "modern"
    use_asset_bible_stills: bool = True


class PPTLayoutQCRequest(BaseModel):
    """Run deterministic + optional d1-2B visual layout QC on a PPT project."""
    use_decision_gate: bool = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ppt_dir() -> Path:
    return Path(get_workspace()) / "ppt"


def _has_symlink_in_path(path: Path, stop_at: Path) -> bool:
    """Return True if *path* or any parent up to (not including) *stop_at* is a symlink."""
    cur = path
    while True:
        if cur.is_symlink():
            return True
        if cur == stop_at or cur == cur.parent:
            break
        cur = cur.parent
    return False


def _resolve_sandboxed_html_path(project_id: str) -> Path:
    """Safely locate and validate the HTML preview file inside ``workspace/ppt/{project_id}``.

    Enforces strict workspace/project sandboxing:
    - rejects symlinks and path traversal (``..``, outside ``project_dir``) with HTTP 403
    - returns HTTP 404 when the project or generated HTML preview does not exist
    """
    validate_id(project_id)
    ppt_root = _ppt_dir().resolve()
    project_dir = _ppt_dir() / project_id
    if project_dir.is_symlink():
        raise HTTPException(403, "PPT project path cannot be a symlink")
    resolved_project_dir = project_dir.resolve()
    if (
        not resolved_project_dir.is_relative_to(ppt_root)
        or resolved_project_dir == ppt_root
    ):
        raise HTTPException(403, "PPT project path escapes workspace sandbox")
    if not resolved_project_dir.is_dir():
        raise HTTPException(404, f"PPT project not found: {project_id}")

    def _validate_candidate(cand: Path) -> Path:
        if ".." in cand.parts or "\x00" in str(cand):
            raise HTTPException(403, "HTML preview path traversal is not allowed")
        full_cand = cand if cand.is_absolute() else (project_dir / cand)
        if full_cand.is_symlink() or _has_symlink_in_path(full_cand, project_dir):
            raise HTTPException(403, "HTML preview symlink is not allowed")
        resolved = full_cand.resolve()
        if (
            not resolved.is_relative_to(resolved_project_dir)
            or not resolved.is_relative_to(ppt_root)
        ):
            raise HTTPException(403, "HTML preview path escapes project sandbox")
        if resolved.suffix.lower() not in (".html", ".htm"):
            raise HTTPException(403, "Preview file must be an HTML document")
        if not resolved.is_file():
            raise HTTPException(404, f"HTML preview not found for project: {project_id}")
        return resolved

    # 1. Respect explicit output_html recorded in checkpoint.json (validated strictly!)
    ckpt_file = project_dir / "checkpoint.json"
    if ckpt_file.is_file() and not ckpt_file.is_symlink():
        try:
            ckpt = json.loads(ckpt_file.read_text(encoding="utf-8"))
            data = ckpt.get("data", ckpt) if isinstance(ckpt, dict) else {}
            recorded_html = data.get("output_html") if isinstance(data, dict) else None
            if isinstance(recorded_html, str) and recorded_html.strip():
                return _validate_candidate(Path(recorded_html.strip()))
        except HTTPException:
            raise
        except Exception:
            pass

    # 2. Discover HTML inside project_dir (top-level preferred, then output/, then recursive)
    preferred_names = ("preview.html", "index.html", "output.html")
    for name in preferred_names:
        cand = project_dir / name
        if cand.exists() or cand.is_symlink():
            return _validate_candidate(cand)

    for cand in sorted(project_dir.glob("*.html")):
        return _validate_candidate(cand)

    out_dir = project_dir / "output"
    if out_dir.is_symlink():
        raise HTTPException(403, "HTML preview directory symlink is not allowed")
    if out_dir.is_dir():
        for cand in sorted(out_dir.glob("*.html")):
            return _validate_candidate(cand)

    for cand in sorted(project_dir.rglob("*.html")):
        return _validate_candidate(cand)

    raise HTTPException(404, f"HTML preview not found for project: {project_id}")


def _find_pptx_file(project_dir: Path) -> Path | None:
    """Find the primary .pptx file inside a PPT project directory."""
    preferred = project_dir / "output.pptx"
    if preferred.is_file():
        return preferred
    for f in sorted(project_dir.glob("*.pptx")):
        if f.is_file():
            return f
    out_dir = project_dir / "output"
    if out_dir.is_dir():
        for f in sorted(out_dir.glob("*.pptx")):
            if f.is_file():
                return f
    for f in sorted(project_dir.rglob("*.pptx")):
        if f.is_file():
            return f
    return None


def _load_project_slides(project_dir: Path) -> list[dict[str, Any]]:
    """Load structured slide list from slides.json or checkpoint files."""
    slides_file = project_dir / "slides.json"
    if slides_file.is_file():
        try:
            raw = json.loads(slides_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [s for s in raw if isinstance(s, dict)]
            if isinstance(raw, dict) and isinstance(raw.get("slides"), list):
                return [s for s in raw["slides"] if isinstance(s, dict)]
        except Exception:
            pass

    for ckpt_path in (
        project_dir / "checkpoint.json",
        project_dir / "checkpoints" / "latest.json",
    ):
        if not ckpt_path.is_file():
            continue
        try:
            ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
            data = ckpt.get("data", ckpt) if isinstance(ckpt, dict) else {}
            stages = data.get("stages", {}) if isinstance(data, dict) else {}
            outline_data = (
                stages.get("outline", {}).get("data")
                if isinstance(stages.get("outline"), dict)
                else None
            )
            if isinstance(outline_data, list) and outline_data:
                return [s for s in outline_data if isinstance(s, dict)]
            if isinstance(data.get("slides"), list) and data["slides"]:
                return [s for s in data["slides"] if isinstance(s, dict)]
            outline_obj = data.get("outline")
            if isinstance(outline_obj, dict) and isinstance(outline_obj.get("slides"), list):
                return [s for s in outline_obj["slides"] if isinstance(s, dict)]
        except Exception:
            continue

    return []


def _find_slide_images(project_dir: Path) -> list[Path]:
    """Discover rendered slide screenshot images if present in project_dir."""
    exts = {".png", ".jpg", ".jpeg", ".webp"}
    for sub in ("screenshots", "rendered", "slides"):
        sub_dir = project_dir / sub
        if sub_dir.is_dir():
            imgs = sorted(
                (p for p in sub_dir.iterdir() if p.is_file() and p.suffix.lower() in exts),
                key=lambda p: p.name,
            )
            if imgs:
                return imgs
    return []


def _get_optional_decision_gate() -> Any | None:
    """使用权威配置加载器按需构建 DecisionGate（严格尊重 enabled=false）。"""
    try:
        from src.novel.services.decision_gate import load_configured_decision_gate

        return load_configured_decision_gate()
    except Exception:
        return None


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(json.dumps(payload, ensure_ascii=False, indent=2))
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _status_to_progress(status: str) -> float:
    if status == "completed":
        return 1.0
    if status == "outline_ready":
        return 0.5
    return 0.0


def _iso_mtime(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
    except Exception:
        return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("", status_code=201)
def create_ppt(req: PPTCreateRequest, request: Request):
    """Create PPT: submit outline generation task. Returns task_id."""
    if not req.topic and not req.document_text:
        raise HTTPException(400, "Either 'topic' or 'document_text' is required")

    keys = extract_api_keys(request)
    task_id = submit_to_queue("ppt_outline", {
        "workspace": get_workspace(),
        "topic": req.topic,
        "document_text": req.document_text,
        "audience": req.audience,
        "scenario": req.scenario,
        "theme": req.theme,
        "target_pages": req.target_pages,
    }, keys=keys)
    return {"task_id": task_id}


@router.post("/from-novel", status_code=201)
def create_ppt_from_novel(req: PPTFromNovelRequest):
    """One-click generate a 10-slide IP pitch deck PPT from an existing novel project."""
    validate_id(req.novel_id)
    workspace = Path(get_workspace())
    novel_dir = workspace / "novels" / req.novel_id
    if not novel_dir.is_dir() or not (novel_dir / "novel.json").is_file():
        raise HTTPException(404, f"Novel project not found: {req.novel_id}")

    try:
        result = generate_novel_ip_deck(
            novel_dir,
            output_workspace=workspace,
            audience=req.audience,
            theme=req.theme,
            use_asset_bible_stills=req.use_asset_bible_stills,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:
        log.exception("Failed to generate IP pitch deck for novel %s", req.novel_id)
        raise HTTPException(500, f"Failed to generate IP pitch deck: {exc}") from exc

    return {"status": "ok", **result}


@router.get("")
def list_ppt():
    """List PPT projects from workspace/ppt/."""
    ppt_dir = _ppt_dir()
    if not ppt_dir.exists():
        return []

    projects = []
    for d in sorted(ppt_dir.iterdir()):
        if not d.is_dir():
            continue

        info: dict[str, Any] = {
            "id": d.name,
            "name": d.name,
            "status": "unknown",
            "updatedAt": _iso_mtime(d),
        }

        # Load checkpoint for metadata
        ckpt_file = d / "checkpoint.json"
        if ckpt_file.exists():
            try:
                ckpt = json.loads(ckpt_file.read_text(encoding="utf-8"))
                data = ckpt.get("data", ckpt)
                stages = data.get("stages", {})

                if ckpt.get("timestamp"):
                    info["updatedAt"] = str(ckpt["timestamp"])

                # Determine status from stages
                if stages.get("design"):
                    info["status"] = "completed"
                elif stages.get("outline"):
                    info["status"] = "outline_ready"
                else:
                    info["status"] = "in_progress"

                # Extract title from outline
                outline_data = stages.get("outline", {}).get("data", [])
                if outline_data and isinstance(outline_data, list) and len(outline_data) > 0:
                    first_page = outline_data[0]
                    if isinstance(first_page, dict):
                        info["name"] = first_page.get("title", d.name)

                info["total_pages"] = len(outline_data) if isinstance(outline_data, list) else 0

            except Exception:
                pass

        # Check for slides.json metadata (e.g. IP pitch decks)
        slides_file = d / "slides.json"
        if slides_file.is_file():
            try:
                slides_meta = json.loads(slides_file.read_text(encoding="utf-8"))
                if isinstance(slides_meta, dict):
                    if slides_meta.get("title"):
                        info["name"] = slides_meta["title"]
                    if slides_meta.get("slide_count"):
                        info["total_pages"] = slides_meta["slide_count"]
                    if slides_meta.get("novel_id"):
                        info["novel_id"] = slides_meta["novel_id"]
                    if slides_meta.get("theme"):
                        info["theme"] = slides_meta["theme"]
                    if slides_meta.get("created_at") and not ckpt_file.exists():
                        info["updatedAt"] = str(slides_meta["created_at"])
            except Exception:
                pass

        # Check for output file
        pptx_file = _find_pptx_file(d)
        if pptx_file is not None:
            info["status"] = "completed"
            info["output_pptx"] = str(pptx_file)
            info["pptx_url"] = f"/api/ppt/{d.name}/download"
        for f in d.glob("*.html"):
            info["status"] = "completed"
            info["output_html"] = str(f)
            break

        info["progress"] = _status_to_progress(str(info["status"]))
        projects.append(info)

    return projects


@router.get("/{project_id}")
def get_ppt(project_id: str):
    """Get PPT project details."""
    validate_id(project_id)
    project_dir = _ppt_dir() / project_id
    if not project_dir.exists():
        raise HTTPException(404, f"PPT project not found: {project_id}")

    info: dict[str, Any] = {
        "id": project_id,
        "name": project_id,
        "status": "unknown",
        "source_type": "standard",
        "total_pages": 0,
        "outline": None,
        "slides": [],
        "pptx_url": None,
        "quality_report": None,
        "attached_stills": {},
        "visual_assets_count": 0,
        "files": [],
    }

    # List files
    for f in sorted(project_dir.rglob("*")):
        if f.is_file():
            info["files"].append({
                "name": f.name,
                "path": str(f.relative_to(project_dir)),
                "size": f.stat().st_size,
            })

    # Load checkpoint
    ckpt_file = project_dir / "checkpoint.json"
    if ckpt_file.exists():
        try:
            ckpt = json.loads(ckpt_file.read_text(encoding="utf-8"))
            data = ckpt.get("data", ckpt)
            stages = data.get("stages", {})

            info["outline"] = stages.get("outline", {}).get("data")
            info["quality_report"] = data.get("quality_report")
            if isinstance(data.get("attached_stills"), dict):
                info["attached_stills"] = data["attached_stills"]
            if data.get("visual_assets_count") is not None:
                info["visual_assets_count"] = int(data["visual_assets_count"])
            if data.get("source_type") or data.get("source"):
                info["source_type"] = str(data.get("source_type") or data.get("source"))

            if isinstance(info["outline"], list):
                info["total_pages"] = len(info["outline"])

            if stages.get("design"):
                info["status"] = "completed"
            elif stages.get("outline"):
                info["status"] = "outline_ready"
        except Exception:
            pass

    # Load slides.json metadata if available
    slides_file = project_dir / "slides.json"
    if slides_file.is_file():
        try:
            slides_meta = json.loads(slides_file.read_text(encoding="utf-8"))
            if isinstance(slides_meta, dict):
                if slides_meta.get("title"):
                    info["name"] = slides_meta["title"]
                if isinstance(slides_meta.get("slides"), list):
                    info["slides"] = slides_meta["slides"]
                    info["total_pages"] = len(slides_meta["slides"])
                elif slides_meta.get("slide_count"):
                    info["total_pages"] = int(slides_meta["slide_count"])
                if slides_meta.get("source_type"):
                    info["source_type"] = str(slides_meta["source_type"])
                elif slides_meta.get("novel_id") and info["source_type"] == "standard":
                    info["source_type"] = "novel_ip_deck"
                if slides_meta.get("qc_report") and not info["quality_report"]:
                    info["quality_report"] = slides_meta["qc_report"]
                if slides_meta.get("novel_id"):
                    info["novel_id"] = slides_meta["novel_id"]
                if slides_meta.get("theme"):
                    info["theme"] = slides_meta["theme"]
                if slides_meta.get("audience"):
                    info["audience"] = slides_meta["audience"]
                if isinstance(slides_meta.get("attached_stills"), dict):
                    info["attached_stills"] = slides_meta["attached_stills"]
                if slides_meta.get("visual_assets_count") is not None:
                    info["visual_assets_count"] = int(slides_meta["visual_assets_count"])
        except Exception:
            pass

    # Check for outputs
    pptx_file = _find_pptx_file(project_dir)
    if pptx_file is not None:
        info["output_pptx"] = str(pptx_file)
        info["pptx_url"] = f"/api/ppt/{project_id}/download"
        if info["status"] == "unknown":
            info["status"] = "completed"
    for f in project_dir.glob("*.html"):
        info["output_html"] = str(f)
        info["preview_url"] = f"/api/ppt/{project_id}/preview"
        break

    return info


@router.get("/{project_id}/preview")
def preview_ppt_html(project_id: str):
    """Serve the sandboxed rendered HTML preview for a PPT project."""
    html_path = _resolve_sandboxed_html_path(project_id)
    return FileResponse(
        path=str(html_path),
        media_type="text/html; charset=utf-8",
    )


@router.get("/{project_id}/download")
def download_pptx(project_id: str):
    """Download the rendered .pptx file for a PPT project."""
    validate_id(project_id)
    project_dir = _ppt_dir() / project_id
    if not project_dir.exists():
        raise HTTPException(404, f"PPT project not found: {project_id}")

    pptx_file = _find_pptx_file(project_dir)
    if pptx_file is None:
        raise HTTPException(404, f"PPTX file not found for project: {project_id}")

    return FileResponse(
        path=str(pptx_file),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        filename=f"{project_id}.pptx",
    )


@router.post("/{project_id}/layout-qc")
def layout_qc_ppt(project_id: str, req: Optional[PPTLayoutQCRequest] = None):
    """Run deterministic anti-AI-jargon/overflow check + optional d1-2B visual QC."""
    validate_id(project_id)
    project_dir = _ppt_dir() / project_id
    if not project_dir.exists():
        raise HTTPException(404, f"PPT project not found: {project_id}")

    slides = _load_project_slides(project_dir)
    if not slides:
        raise HTTPException(400, f"No slide data found for PPT project: {project_id}")

    use_gate = True if req is None else bool(req.use_decision_gate)
    slide_images = _find_slide_images(project_dir)
    decision_gate = _get_optional_decision_gate() if (use_gate and slide_images) else None

    qc_report = run_ppt_layout_qc(
        slides,
        slide_images=slide_images or None,
        decision_gate=decision_gate,
    )

    # Best-effort atomically persist latest qc_report back into slides.json
    slides_file = project_dir / "slides.json"
    if slides_file.is_file():
        try:
            raw = json.loads(slides_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw["qc_report"] = qc_report
                _atomic_write_json(slides_file, raw)
        except Exception:
            pass

    return {"status": "ok", "project_id": project_id, **qc_report}


@router.post("/{project_id}/generate", status_code=201)
def continue_from_outline(project_id: str, req: PPTContinueRequest, request: Request):
    """Continue PPT generation from edited outline. Submits to task queue."""
    validate_id(project_id)
    keys = extract_api_keys(request)
    project_dir = _ppt_dir() / project_id
    if not project_dir.exists():
        raise HTTPException(404, f"PPT project not found: {project_id}")

    task_id = submit_to_queue("ppt_continue", {
        "workspace": get_workspace(),
        "project_id": project_id,
        "edited_outline": req.edited_outline,
        "generate_images": req.generate_images,
        "theme": req.theme,
    }, keys=keys)
    return {"task_id": task_id}


@router.post("/{project_id}/render", status_code=201)
def render_html(project_id: str, req: PPTRenderRequest, request: Request):
    """Render HTML preview. Submits to task queue."""
    validate_id(project_id)
    keys = extract_api_keys(request)
    project_dir = _ppt_dir() / project_id
    if not project_dir.exists():
        raise HTTPException(404, f"PPT project not found: {project_id}")

    task_id = submit_to_queue("ppt_render_html", {
        "workspace": get_workspace(),
        "project_id": project_id,
        "theme": req.theme,
    }, keys=keys)
    return {"task_id": task_id}


@router.post("/{project_id}/export", status_code=201)
def export_pptx(project_id: str, request: Request):
    """Export PPT as PPTX. Submits to task queue."""
    validate_id(project_id)
    keys = extract_api_keys(request)
    project_dir = _ppt_dir() / project_id
    if not project_dir.exists():
        raise HTTPException(404, f"PPT project not found: {project_id}")

    # Find the HTML file
    html_files = list(project_dir.glob("*.html"))
    if not html_files:
        raise HTTPException(400, "No HTML preview found. Render first.")

    task_id = submit_to_queue("ppt_export", {
        "workspace": get_workspace(),
        "project_id": project_id,
        "html_path": str(html_files[0]),
    }, keys=keys)
    return {"task_id": task_id}
