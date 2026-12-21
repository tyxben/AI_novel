"""一键完整 IP 交付资产包导出服务（ZIP 打包器）。

将单部小说的全链路多模态资产原子打包为标准化交付压缩包：
- ``01_novel/``: 完整小说正文（TXT + Markdown 双格式）
- ``02_asset_bible/``: 统一资产圣经 JSON + 可读摘要 Markdown + 受控剧照图库
- ``03_audio_drama/``: 各章多角色广播剧台本 JSON 与成品音频（按 RIFF 魔数自动区分 .wav / .mp3）
- ``04_storyboard_videos/``: 各章分镜表 JSON、竖屏漫剧成片 MP4 与 UTF-8 SRT 字幕
- ``05_ip_pitch_deck/``: 最新 IP 商业路演提案 PPTX（缺失且 ``auto_generate_ppt=True`` 时自动生成）
- ``MANIFEST.json``: 完整交付清单（含分节统计与每文件字节数）

安全保证：
- 所有归档源文件均严格校验位于 ``novel_dir`` 或 ``workspace/ppt`` 受控目录内，拒绝任何符号链接越权；
- 最终 ZIP 使用 ``NamedTemporaryFile`` + ``os.replace`` 原子写入，绝不产生半截损坏包。
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.novel.services.asset_bible import (
    IPAssetBible,
    list_novel_stills,
    load_or_init_asset_bible,
    resolve_safe_novel_asset_path,
)
from src.novel.services.epub_exporter import build_novel_epub
from src.ppt.novel_ip_deck import generate_novel_ip_deck

log = logging.getLogger("novel.ip_bundle_exporter")

_CHAPTER_FILE_RE = re.compile(r"^chapter_(\d+)\.(json|txt)$", re.IGNORECASE)
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def _sanitize_filename(name: str, fallback: str = "novel") -> str:
    cleaned = _UNSAFE_FILENAME_RE.sub("_", str(name or "").strip())
    cleaned = cleaned.replace("..", "_").strip(". _")
    return cleaned[:80] if cleaned else fallback


def _sanitize_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(raw_id or "").strip())
    return cleaned or "novel"


def _has_symlink_component(path: Path, stop_at: Path) -> bool:
    """检查从 path 向上到 stop_at（不含 stop_at）之间是否存在任何符号链接。"""
    cur = path
    stop_norm = stop_at.resolve()
    while True:
        if cur.is_symlink():
            return True
        if cur == stop_at:
            break
        try:
            if cur.resolve() == stop_norm:
                break
        except Exception:
            return True
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def _safe_file_within(path: Path, allowed_root: Path) -> Path | None:
    """严格校验源文件为常规文件、无符号链接越权且位于 allowed_root 内部。"""
    root_resolved = allowed_root.resolve()
    try:
        if path.is_symlink() or _has_symlink_component(path, allowed_root):
            return None
        resolved = path.resolve()
    except Exception:
        return None

    if not resolved.is_relative_to(root_resolved) or resolved == root_resolved:
        return None
    if not resolved.is_file():
        return None
    return resolved


def _collect_chapters(novel_root: Path, novel_data: dict[str, Any]) -> list[tuple[int, str, str]]:
    """收集 ``chapters/`` 下所有受控章节，返回排序后的 ``[(chapter_num, title, text), ...]``。"""
    chapters_dir = novel_root / "chapters"
    if not chapters_dir.is_dir():
        return []

    outline_titles: dict[int, str] = {}
    for ch in (novel_data.get("outline") or {}).get("chapters") or []:
        if isinstance(ch, dict) and ch.get("chapter_number") is not None:
            try:
                num = int(ch["chapter_number"])
                t = str(ch.get("title") or "").strip()
                if num >= 1 and t:
                    outline_titles[num] = t
            except (TypeError, ValueError):
                continue

    by_num: dict[int, dict[str, Path]] = {}
    for cand in sorted(chapters_dir.iterdir()):
        safe = _safe_file_within(cand, chapters_dir)
        if safe is None:
            continue
        m = _CHAPTER_FILE_RE.match(safe.name)
        if not m:
            continue
        ch_num = int(m.group(1))
        if ch_num < 1:
            continue
        ext = m.group(2).lower()
        by_num.setdefault(ch_num, {})[ext] = safe

    results: list[tuple[int, str, str]] = []
    for ch_num in sorted(by_num):
        files = by_num[ch_num]
        title = outline_titles.get(ch_num, f"第{ch_num}章")
        text = ""
        if "json" in files:
            try:
                data = json.loads(files["json"].read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    title = str(data.get("title") or title).strip() or title
                    text = str(
                        data.get("full_text") or data.get("text") or data.get("content") or ""
                    ).strip()
            except Exception as exc:
                log.warning("读取章节 JSON 失败 %s: %s", files["json"], exc)
        if not text and "txt" in files:
            try:
                text = files["txt"].read_text(encoding="utf-8").strip()
            except Exception as exc:
                log.warning("读取章节 TXT 失败 %s: %s", files["txt"], exc)
        if text:
            results.append((ch_num, title, text))

    return results


def _render_novel_manuscripts(
    novel_data: dict[str, Any],
    chapters: list[tuple[int, str, str]],
) -> tuple[str, str]:
    """构建完整小说纯文本（TXT）与 Markdown（MD）合集。"""
    title = str(novel_data.get("title") or novel_data.get("novel_id") or "未命名小说").strip()
    author = str(novel_data.get("author_name") or "").strip()
    genre = str(novel_data.get("genre") or "").strip()
    synopsis = str(novel_data.get("synopsis") or novel_data.get("theme") or "").strip()

    txt_lines: list[str] = [f"《{title}》"]
    md_lines: list[str] = [f"# {title}", ""]

    meta_parts: list[str] = []
    if author:
        meta_parts.append(f"作者：{author}")
    if genre:
        meta_parts.append(f"题材：{genre}")
    meta_parts.append(f"已收录章节：{len(chapters)} 章")

    txt_lines.append(" | ".join(meta_parts))
    md_lines.append("> " + " | ".join(meta_parts))
    md_lines.append("")

    if synopsis:
        txt_lines.extend(["", "【简介】", synopsis])
        md_lines.extend(["## 作品简介", "", synopsis, ""])

    for ch_num, ch_title, ch_text in chapters:
        heading = ch_title if ch_title.startswith(f"第{ch_num}章") else f"第{ch_num}章 {ch_title}"
        txt_lines.extend(["", "=" * 40, heading, "=" * 40, "", ch_text])
        md_lines.extend([f"## {heading}", "", ch_text, ""])

    return "\n".join(txt_lines).strip() + "\n", "\n".join(md_lines).strip() + "\n"


def _render_asset_bible_summary(
    novel_data: dict[str, Any],
    bible: IPAssetBible,
) -> str:
    """将统一 IP 资产圣经渲染为清晰可读的 Markdown 交付说明文档。"""
    title = str(novel_data.get("title") or bible.novel_id).strip()
    lines: list[str] = [
        f"# 《{title}》统一 IP 资产圣经摘要",
        "",
        f"- **项目 ID**：`{bible.novel_id}`",
        f"- **全局视觉画风**：{bible.visual_style}",
        f"- **目标画幅**：{bible.aspect_ratio}",
        f"- **全局旁白音色**：`{bible.narrator_voice}`",
        "",
        "## 一、核心角色档案（声音 + 视觉定妆）",
        "",
    ]

    if bible.characters:
        lines.append("| 角色 | 定位 | 性别 | 专属音色 | 默认情绪 | 视觉定妆锚点 | 锁定 |")
        lines.append("|------|------|------|----------|----------|--------------|------|")
        for ch in bible.characters:
            vp = (ch.appearance_prompt or "—").replace("|", "｜").replace("\n", " ")
            lines.append(
                f"| {ch.name} | {ch.role or '—'} | {ch.gender or '—'} | "
                f"`{ch.voice or '—'}` | {ch.default_emotion or 'calm'} | "
                f"{vp} | {'是' if ch.locked else '否'} |"
            )
    else:
        lines.append("（暂无角色资产记录）")

    lines.extend(["", "## 二、核心场景视觉锚点", ""])
    if bible.scenes:
        for sc in bible.scenes:
            lines.append(f"- **{sc.name}**（{sc.mood or '氛围未标'}）：{sc.visual_prompt or '—'}")
    else:
        lines.append("（暂无场景视觉锚点）")

    hs = bible.hero_stills
    lines.extend(
        [
            "",
            "## 三、路演 PPT 关键剧照槽位",
            "",
            f"- 封面主图（cover）：`{hs.cover_image or '未绑定'}`",
            f"- 主角定妆（protagonist）：`{hs.protagonist_image or '未绑定'}`",
            f"- 世界观场景（world）：`{hs.world_image or '未绑定'}`",
            f"- 样章高光（highlight）：`{hs.highlight_image or '未绑定'}`",
            "",
        ]
    )
    return "\n".join(lines)


def _find_latest_ip_deck_pptx(
    workspace_root: Path,
    novel_id: str,
    dir_id: str,
) -> Path | None:
    """在 ``workspace/ppt/`` 中查找匹配该小说的最新 IP 路演提案 PPTX 文件。"""
    ppt_root = workspace_root / "ppt"
    if not ppt_root.is_dir():
        return None

    safe_ids = {_sanitize_id(novel_id), _sanitize_id(dir_id)}
    target_ids = {novel_id, dir_id}
    candidates: list[tuple[float, Path]] = []

    for proj_dir in sorted(ppt_root.iterdir()):
        if proj_dir.is_symlink() or not proj_dir.is_dir():
            continue
        matched = any(proj_dir.name.startswith(f"ppt_ip_{sid}_") for sid in safe_ids)
        if not matched:
            slides_json = _safe_file_within(proj_dir / "slides.json", ppt_root)
            if slides_json is not None:
                try:
                    sdata = json.loads(slides_json.read_text(encoding="utf-8"))
                    if isinstance(sdata, dict) and str(sdata.get("novel_id") or "") in target_ids:
                        matched = True
                except Exception:
                    pass
        if not matched:
            continue

        pptx_file = _safe_file_within(proj_dir / "output.pptx", ppt_root)
        if pptx_file is None:
            for alt in sorted(proj_dir.glob("*.pptx")):
                safe_alt = _safe_file_within(alt, ppt_root)
                if safe_alt is not None:
                    pptx_file = safe_alt
                    break
        if pptx_file is not None:
            try:
                mtime = pptx_file.stat().st_mtime
            except OSError:
                mtime = 0.0
            candidates.append((mtime, pptx_file))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def build_ip_delivery_bundle(
    novel_dir: Path,
    workspace: Path,
    *,
    include_novel: bool = True,
    include_audio_drama: bool = True,
    include_storyboards: bool = True,
    include_ppt: bool = True,
    auto_generate_ppt: bool = True,
) -> tuple[Path, dict[str, Any]]:
    """将小说全链路多模态 IP 资产原子打包为 ZIP 文件，返回 ``(zip_path, manifest)``。"""
    novel_root = Path(novel_dir).resolve()
    workspace_root = Path(workspace).resolve()

    novel_json_path = _safe_file_within(novel_root / "novel.json", novel_root)
    if novel_json_path is None:
        raise FileNotFoundError(f"novel.json not found in: {novel_root}")

    novel_data = json.loads(novel_json_path.read_text(encoding="utf-8"))
    if not isinstance(novel_data, dict):
        raise ValueError(f"Invalid novel.json format in: {novel_root}")

    dir_id = _sanitize_id(novel_root.name)
    novel_id = str(novel_data.get("novel_id") or novel_data.get("id") or dir_id).strip() or dir_id
    title = str(novel_data.get("title") or novel_id).strip() or novel_id
    safe_title = _sanitize_filename(title, fallback=dir_id)

    exports_dir = novel_root / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    bundle_path = exports_dir / f"{dir_id}_ip_bundle.zip"

    files_manifest: list[dict[str, Any]] = []
    seen_arcnames: set[str] = set()
    section_counts: dict[str, int] = {
        "novel": 0,
        "asset_bible": 0,
        "audio_drama": 0,
        "storyboards": 0,
        "ppt": 0,
    }

    def _write_bytes(
        zf: zipfile.ZipFile,
        arcname: str,
        payload: bytes,
        section: str | None = None,
    ) -> None:
        if arcname in seen_arcnames:
            return
        zf.writestr(arcname, payload)
        seen_arcnames.add(arcname)
        if section is not None:
            files_manifest.append({"arcname": arcname, "size_bytes": len(payload)})
            section_counts[section] += 1

    def _write_file(
        zf: zipfile.ZipFile,
        src_path: Path,
        allowed_root: Path,
        arcname: str,
        section: str,
    ) -> bool:
        safe_src = _safe_file_within(src_path, allowed_root)
        if safe_src is None or arcname in seen_arcnames:
            return False
        zf.write(safe_src, arcname=arcname)
        seen_arcnames.add(arcname)
        files_manifest.append(
            {"arcname": arcname, "size_bytes": safe_src.stat().st_size}
        )
        section_counts[section] += 1
        return True

    tmp_zip: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=exports_dir,
            prefix=f".{dir_id}_ip_bundle_",
            suffix=".zip.tmp",
            delete=False,
        ) as tf:
            tmp_zip = Path(tf.name)

        with zipfile.ZipFile(tmp_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            # --------------------------------------------------------------
            # 01_novel/
            # --------------------------------------------------------------
            if include_novel:
                chapters = _collect_chapters(novel_root, novel_data)
                txt_content, md_content = _render_novel_manuscripts(novel_data, chapters)
                _write_bytes(
                    zf,
                    f"01_novel/{safe_title}.txt",
                    txt_content.encode("utf-8"),
                    section="novel",
                )
                _write_bytes(
                    zf,
                    f"01_novel/{safe_title}.md",
                    md_content.encode("utf-8"),
                    section="novel",
                )
                if chapters:
                    try:
                        epub_res = build_novel_epub(novel_root)
                        raw_epub = epub_res.get("epub_path")
                        if raw_epub:
                            _write_file(
                                zf,
                                Path(raw_epub),
                                novel_root,
                                f"01_novel/{safe_title}.epub",
                                section="novel",
                            )
                    except Exception as exc:
                        log.warning("自动打包 EPUB 电子书失败（非致命）: %s", exc)

            # --------------------------------------------------------------
            # 02_asset_bible/
            # --------------------------------------------------------------
            bible = load_or_init_asset_bible(novel_root, persist_if_new=False)
            _write_bytes(
                zf,
                "02_asset_bible/asset_bible.json",
                json.dumps(bible.model_dump(), ensure_ascii=False, indent=2).encode("utf-8"),
                section="asset_bible",
            )
            summary_md = _render_asset_bible_summary(novel_data, bible)
            _write_bytes(
                zf,
                "02_asset_bible/asset_summary.md",
                summary_md.encode("utf-8"),
                section="asset_bible",
            )

            # Export all validated stills under 02_asset_bible/stills/
            still_candidates: list[str] = [
                st["rel_path"]
                for st in list_novel_stills(novel_root, novel_id)
                if st.get("rel_path")
            ]
            for extra_rel in (
                bible.hero_stills.cover_image,
                bible.hero_stills.protagonist_image,
                bible.hero_stills.world_image,
                bible.hero_stills.highlight_image,
                *(c.reference_image for c in bible.characters),
                *(s.reference_image for s in bible.scenes),
            ):
                if extra_rel and extra_rel not in still_candidates:
                    still_candidates.append(extra_rel)

            used_still_names: set[str] = set()
            for rel_str in still_candidates:
                try:
                    resolved_still = resolve_safe_novel_asset_path(
                        rel_str, novel_root, must_exist=True
                    )
                except (ValueError, FileNotFoundError):
                    continue
                if resolved_still is None:
                    continue
                # Ensure no symlink escape along relative path as well
                raw_rel_path = novel_root / rel_str
                if _safe_file_within(raw_rel_path, novel_root) is None:
                    continue
                still_name = resolved_still.name
                if still_name in used_still_names:
                    parent_tag = _sanitize_filename(resolved_still.parent.name, fallback="img")
                    still_name = f"{parent_tag}_{still_name}"
                used_still_names.add(still_name)
                _write_file(
                    zf,
                    raw_rel_path,
                    novel_root,
                    f"02_asset_bible/stills/{still_name}",
                    section="asset_bible",
                )

            # --------------------------------------------------------------
            # 03_audio_drama/
            # --------------------------------------------------------------
            if include_audio_drama:
                drama_dir = novel_root / "audio_drama"
                if drama_dir.is_dir() and not drama_dir.is_symlink():
                    for cand in sorted(drama_dir.iterdir()):
                        safe_cand = _safe_file_within(cand, drama_dir)
                        if safe_cand is None:
                            continue
                        fname = safe_cand.name
                        if fname.endswith("_script.json") and fname.startswith("chapter_"):
                            _write_file(
                                zf,
                                cand,
                                drama_dir,
                                f"03_audio_drama/{fname}",
                                section="audio_drama",
                            )
                        elif (
                            fname.startswith("chapter_")
                            and safe_cand.suffix.lower() in (".mp3", ".wav")
                            and safe_cand.stat().st_size > 0
                        ):
                            with safe_cand.open("rb") as af:
                                head = af.read(4)
                            ext = ".wav" if head == b"RIFF" else ".mp3"
                            arc_name = f"03_audio_drama/{safe_cand.stem}{ext}"
                            _write_file(
                                zf,
                                cand,
                                drama_dir,
                                arc_name,
                                section="audio_drama",
                            )

            # --------------------------------------------------------------
            # 04_storyboard_videos/
            # --------------------------------------------------------------
            if include_storyboards:
                sb_dir = novel_root / "storyboards"
                if sb_dir.is_dir() and not sb_dir.is_symlink():
                    for cand in sorted(sb_dir.iterdir()):
                        safe_cand = _safe_file_within(cand, sb_dir)
                        if safe_cand is None:
                            continue
                        fname = safe_cand.name
                        suffix = safe_cand.suffix.lower()
                        if (
                            (fname.startswith("chapter_") and suffix == ".json")
                            or suffix in (".mp4", ".srt")
                        ):
                            _write_file(
                                zf,
                                cand,
                                sb_dir,
                                f"04_storyboard_videos/{fname}",
                                section="storyboards",
                            )

            # --------------------------------------------------------------
            # 05_ip_pitch_deck/
            # --------------------------------------------------------------
            if include_ppt:
                pptx_path = _find_latest_ip_deck_pptx(workspace_root, novel_id, dir_id)
                if pptx_path is None and auto_generate_ppt:
                    try:
                        deck_res = generate_novel_ip_deck(
                            novel_root,
                            output_workspace=workspace_root,
                            use_asset_bible_stills=True,
                        )
                        raw_pptx = deck_res.get("pptx_path")
                        if raw_pptx:
                            pptx_path = _safe_file_within(
                                Path(raw_pptx), workspace_root / "ppt"
                            )
                    except Exception as exc:
                        log.warning("自动生成 IP 路演提案 PPT 失败（非致命）: %s", exc)
                        pptx_path = None

                if pptx_path is not None:
                    _write_file(
                        zf,
                        pptx_path,
                        workspace_root / "ppt",
                        f"05_ip_pitch_deck/{safe_title}_ip_pitch_deck.pptx",
                        section="ppt",
                    )

            # --------------------------------------------------------------
            # MANIFEST.json
            # --------------------------------------------------------------
            manifest: dict[str, Any] = {
                "novel_id": novel_id,
                "title": title,
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "sections": {
                    "novel": {
                        "included": bool(include_novel),
                        "file_count": section_counts["novel"],
                    },
                    "asset_bible": {
                        "included": True,
                        "file_count": section_counts["asset_bible"],
                    },
                    "audio_drama": {
                        "included": bool(include_audio_drama),
                        "file_count": section_counts["audio_drama"],
                    },
                    "storyboards": {
                        "included": bool(include_storyboards),
                        "file_count": section_counts["storyboards"],
                    },
                    "ppt": {
                        "included": bool(include_ppt),
                        "file_count": section_counts["ppt"],
                    },
                },
                "files": list(files_manifest),
                "total_files": len(files_manifest),
                "total_bytes": sum(item["size_bytes"] for item in files_manifest),
            }
            _write_bytes(
                zf,
                "MANIFEST.json",
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                section=None,
            )

        os.replace(tmp_zip, bundle_path)
        tmp_zip = None
    finally:
        if tmp_zip is not None:
            tmp_zip.unlink(missing_ok=True)

    return bundle_path, manifest


__all__ = ["build_ip_delivery_bundle"]
