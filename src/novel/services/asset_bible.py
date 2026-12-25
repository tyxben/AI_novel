"""统一 IP 资产圣经（IPAssetBible）服务模块。

作为小说项目的跨工坊单一真相源（Single Source of Truth），统一管理：
1. 全局画风、画幅与旁白音色；
2. 角色配音音色、情绪基调、定妆视觉锚点与锁定状态；
3. 核心场景视觉锚点；
4. 面向路演提案 PPT 的 4 张关键剧照槽位（cover / protagonist / world / highlight）。

所有持久化写入均采用原子替换（NamedTemporaryFile + os.replace），
所有媒体路径均强制限制在 ``{novel_dir}/storyboards`` 与 ``{novel_dir}/assets`` 目录内。
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, Field

from src.tts.audio_drama import (
    DEFAULT_NARRATOR_VOICE,
    NARRATOR_SPEAKER,
    assign_voices,
)
from src.tts.custom_voice_provider import (
    ALLOWED_VOICE_REF_EXTENSIONS,
    resolve_safe_reference_audio_path,
)

log = logging.getLogger("novel.asset_bible")

ALLOWED_MEDIA_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})
MEDIA_TYPE_BY_EXT: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}

HERO_STILL_SLOTS: tuple[str, ...] = ("cover", "protagonist", "world", "highlight")
_SLOT_TO_FIELD: dict[str, str] = {
    "cover": "cover_image",
    "protagonist": "protagonist_image",
    "world": "world_image",
    "highlight": "highlight_image",
}

_SHOT_FILENAME_RE = re.compile(r"chapter_(\d+)_shot_(\d+)", re.IGNORECASE)
_CH_SHORT_FILENAME_RE = re.compile(r"ch(\d+)_shot(\d+)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Strict Path Security
# ---------------------------------------------------------------------------


def _allowed_media_roots(novel_dir: Path) -> tuple[Path, Path, Path]:
    novel_root = Path(novel_dir).resolve()
    sb_root = (novel_root / "storyboards").resolve()
    assets_root = (novel_root / "assets").resolve()
    return novel_root, sb_root, assets_root


def resolve_safe_novel_asset_path(
    raw_path: str | Path | None,
    novel_dir: Path,
    *,
    must_exist: bool = False,
    allow_audio: bool = False,
) -> Path | None:
    """安全校验并解析小说受控媒体路径（仅限 ``storyboards/`` 与 ``assets/``）。

    - 空值或空白字符串返回 ``None``；
    - 拒绝包含 ``..``、空字节、符号链接、受控目录外路径以及非白名单扩展名（抛出 ``ValueError``）；
    - 默认仅允许图片扩展名；当 ``allow_audio=True`` 时额外允许 ``assets/`` 目录内的受控参考音频格式；
    - 当 ``must_exist=True`` 且目标文件不存在时抛出 ``FileNotFoundError``。
    """
    if raw_path is None:
        return None
    raw_str = str(raw_path).strip()
    if not raw_str:
        return None
    if "\x00" in raw_str:
        raise ValueError(f"非法的资产路径（包含空字符）: {raw_path!r}")

    raw_p = Path(raw_str)
    if ".." in raw_p.parts:
        raise ValueError(f"资产路径不允许包含 '..' 穿越段: {raw_path!r}")

    novel_root, sb_root, assets_root = _allowed_media_roots(novel_dir)

    try:
        cand = raw_p.expanduser()
        cand_abs = cand if cand.is_absolute() else (novel_root / cand)
        if cand_abs.is_symlink():
            raise ValueError(f"资产路径不允许使用符号链接: {raw_path!r}")
        resolved = cand_abs.resolve()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"无法解析资产路径: {raw_path!r}") from exc

    in_sb = resolved.is_relative_to(sb_root) and resolved != sb_root
    in_assets = resolved.is_relative_to(assets_root) and resolved != assets_root
    if not (in_sb or in_assets):
        raise ValueError(
            f"资产路径越权，必须位于 storyboards/ 或 assets/ 目录内: {raw_path!r}"
        )

    suffix = resolved.suffix.lower()
    if suffix in ALLOWED_MEDIA_EXTENSIONS:
        pass
    elif allow_audio and suffix in ALLOWED_VOICE_REF_EXTENSIONS:
        if not in_assets:
            raise ValueError(
                f"音频资产路径越权，必须位于 assets/ 目录内: {raw_path!r}"
            )
    else:
        allowed_exts = (
            ALLOWED_MEDIA_EXTENSIONS | ALLOWED_VOICE_REF_EXTENSIONS
            if allow_audio
            else ALLOWED_MEDIA_EXTENSIONS
        )
        raise ValueError(
            f"不支持的媒体文件扩展名 {resolved.suffix!r}，仅允许: {', '.join(sorted(allowed_exts))}"
        )

    if must_exist and not resolved.is_file():
        raise FileNotFoundError(f"资产文件不存在: {raw_path!r}")

    return resolved


def to_novel_rel_path(path: Path, novel_dir: Path) -> str:
    """将已校验路径转换为相对 ``novel_dir`` 的 POSIX 相对路径（如 ``storyboards/ch001_shot01.png``）。"""
    resolved = resolve_safe_novel_asset_path(path, novel_dir, must_exist=False)
    if resolved is None:
        raise ValueError("路径不能为空")
    novel_root = Path(novel_dir).resolve()
    return resolved.relative_to(novel_root).as_posix()


# ---------------------------------------------------------------------------
# Pydantic Data Models
# ---------------------------------------------------------------------------


class CharacterAssetEntry(BaseModel):
    """角色跨工坊统一资产条目（声音 + 参考音频 + 定妆视觉 + 参考图）。"""

    name: str
    role: str = ""
    gender: str = ""
    voice: str = ""
    default_emotion: str = "calm"
    voice_notes: str = ""
    appearance_prompt: str = ""
    reference_image: str | None = None
    reference_audio: str | None = None
    reference_audio_text: str = ""
    locked: bool = True


class SceneAssetEntry(BaseModel):
    """核心场景视觉锚点条目。"""

    scene_id: str
    name: str
    visual_prompt: str = ""
    mood: str = ""
    reference_image: str | None = None


class HeroStillsConfig(BaseModel):
    """路演提案 PPT 关键剧照槽位配置。"""

    cover_image: str | None = None
    protagonist_image: str | None = None
    world_image: str | None = None
    highlight_image: str | None = None


class IPAssetBible(BaseModel):
    """统一 IP 资产圣经根模型。"""

    novel_id: str
    visual_style: str = "国风动漫电影级光影"
    aspect_ratio: str = "9:16"
    narrator_voice: str = DEFAULT_NARRATOR_VOICE
    characters: list[CharacterAssetEntry] = Field(default_factory=list)
    scenes: list[SceneAssetEntry] = Field(default_factory=list)
    hero_stills: HeroStillsConfig = Field(default_factory=HeroStillsConfig)
    updated_at: str = ""


# ---------------------------------------------------------------------------
# Persistence & Normalization Helpers
# ---------------------------------------------------------------------------


def asset_bible_path(novel_dir: Path) -> Path:
    return Path(novel_dir) / "asset_bible.json"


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


def _normalize_optional_image(
    raw_path: str | None,
    novel_dir: Path,
    *,
    strict: bool = True,
) -> str | None:
    if raw_path is None:
        return None
    if not str(raw_path).strip():
        return None
    try:
        resolved = resolve_safe_novel_asset_path(raw_path, novel_dir, must_exist=False)
        if resolved is None:
            return None
        return to_novel_rel_path(resolved, novel_dir)
    except ValueError:
        if strict:
            raise
        log.warning("忽略无效的历史资产图片路径: %r", raw_path)
        return None


def _normalize_optional_audio(
    raw_path: str | None,
    novel_dir: Path,
    *,
    strict: bool = True,
) -> str | None:
    if raw_path is None:
        return None
    if not str(raw_path).strip():
        return None
    try:
        resolved = resolve_safe_reference_audio_path(raw_path, novel_dir, must_exist=False)
        if resolved is None:
            return None
        novel_root = Path(novel_dir).resolve()
        return resolved.relative_to(novel_root).as_posix()
    except ValueError:
        if strict:
            raise
        log.warning("忽略无效的历史角色参考音频路径: %r", raw_path)
        return None


def _normalize_bible_paths(
    bible: IPAssetBible,
    novel_dir: Path,
    *,
    strict: bool = True,
) -> IPAssetBible:
    for ch in bible.characters:
        ch.reference_image = _normalize_optional_image(
            ch.reference_image, novel_dir, strict=strict
        )
        ch.reference_audio = _normalize_optional_audio(
            ch.reference_audio, novel_dir, strict=strict
        )
    for sc in bible.scenes:
        sc.reference_image = _normalize_optional_image(
            sc.reference_image, novel_dir, strict=strict
        )
    hs = bible.hero_stills
    hs.cover_image = _normalize_optional_image(hs.cover_image, novel_dir, strict=strict)
    hs.protagonist_image = _normalize_optional_image(
        hs.protagonist_image, novel_dir, strict=strict
    )
    hs.world_image = _normalize_optional_image(hs.world_image, novel_dir, strict=strict)
    hs.highlight_image = _normalize_optional_image(
        hs.highlight_image, novel_dir, strict=strict
    )
    return bible


def _default_visual_style_for_genre(genre: str) -> str:
    g = (genre or "").strip()
    if any(k in g for k in ("仙侠", "修仙", "玄幻", "奇幻", "洪荒")):
        return "国风仙侠电影级光影"
    if any(k in g for k in ("武侠", "古言", "历史", "权谋", "宫廷", "架空")):
        return "新中式古风动漫电影光影"
    if any(k in g for k in ("科幻", "赛博", "末世", "星际", "机甲")):
        return "赛博科幻电影级写实光影"
    if any(k in g for k in ("悬疑", "推理", "刑侦", "惊悚", "恐怖")):
        return "冷调悬疑电影级光影"
    if any(k in g for k in ("都市", "职场", "现代", "言情", "甜宠", "校园")):
        return "现代都市映画动漫光影"
    return "国风动漫电影级光影"


def _bootstrap_scenes_from_world(
    world_setting: dict[str, Any],
    genre: str,
    visual_style: str,
) -> list[SceneAssetEntry]:
    """从 novel.json 的 world_setting 提取最多 4 个核心场景锚点。"""
    if not isinstance(world_setting, dict):
        return []

    scenes: list[SceneAssetEntry] = []
    seen_names: set[str] = set()

    def _add_scene(name: str, desc: str, mood: str) -> None:
        clean_name = str(name or "").strip()
        if not clean_name or clean_name in seen_names or len(scenes) >= 4:
            return
        seen_names.add(clean_name)
        clean_desc = str(desc or "").strip()
        vp = f"{visual_style}，{clean_name}"
        if clean_desc and clean_desc != clean_name:
            vp = f"{vp}，{clean_desc[:120]}"
        scenes.append(
            SceneAssetEntry(
                scene_id=f"scene_{len(scenes) + 1:02d}",
                name=clean_name[:40],
                visual_prompt=vp,
                mood=mood,
            )
        )

    # 1. Explicit locations list
    locations = world_setting.get("locations")
    if isinstance(locations, list):
        for loc in locations:
            if len(scenes) >= 4:
                break
            if isinstance(loc, dict):
                _add_scene(
                    str(loc.get("name") or loc.get("title") or ""),
                    str(loc.get("description") or loc.get("atmosphere") or loc.get("features") or ""),
                    str(loc.get("mood") or "史诗氛围"),
                )
            elif isinstance(loc, str) and loc.strip():
                _add_scene(loc.strip(), "", "史诗氛围")

    # 2. Single location string
    loc_str = str(world_setting.get("location") or "").strip()
    if loc_str and len(scenes) < 4:
        # Split by Chinese punctuation if multiple locations listed
        parts = [p.strip() for p in re.split(r"[、，,；;及与]", loc_str) if len(p.strip()) >= 2]
        if parts:
            for p in parts[:2]:
                _add_scene(p, loc_str if len(parts) == 1 else "", "宏大定场")
        else:
            _add_scene(loc_str[:24], loc_str, "宏大定场")

    # 3. Factions / organizations as landmark headquarters
    factions = (
        world_setting.get("factions")
        or world_setting.get("organizations")
        or world_setting.get("forces")
    )
    if isinstance(factions, list):
        for fac in factions:
            if len(scenes) >= 4:
                break
            if isinstance(fac, dict):
                fname = str(fac.get("name") or fac.get("title") or "").strip()
                fdesc = str(fac.get("description") or fac.get("base") or fac.get("style") or "").strip()
                if fname:
                    _add_scene(fname, fdesc or f"{fname}核心驻地建筑与旗帜氛围", "权势张力")
            elif isinstance(fac, str) and fac.strip():
                _add_scene(fac.strip(), f"{fac.strip()}核心场景与势力氛围", "权势张力")
    elif isinstance(factions, dict):
        for fname, fdesc in factions.items():
            if len(scenes) >= 4:
                break
            _add_scene(str(fname), str(fdesc or ""), "权势张力")

    # 4. Era / macro background fallback
    era = str(world_setting.get("era") or world_setting.get("background") or "").strip()
    if era and len(scenes) < 4:
        _add_scene(f"{genre or '世界'}主舞台", era, "世界观全景")

    return scenes[:4]


def _overlay_audio_drama_scripts(
    bible: IPAssetBible,
    novel_dir: Path,
    *,
    chapter_number: int | None = None,
) -> int:
    """将已有广播剧台本中的定制配音覆盖/合并到资产圣经，返回变更条数。"""
    drama_dir = novel_dir / "audio_drama"
    if not drama_dir.is_dir():
        return 0

    if chapter_number is not None:
        script_files = [drama_dir / f"chapter_{chapter_number:03d}_script.json"]
        script_files = [p for p in script_files if p.is_file()]
    else:
        script_files = sorted(drama_dir.glob("chapter_*_script.json"))

    char_by_name = {c.name: c for c in bible.characters}
    voices_updated = 0

    for sf in script_files:
        try:
            data = json.loads(sf.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("读取广播剧台本跳过 %s: %s", sf, exc)
            continue
        if not isinstance(data, dict):
            continue

        for entry in data.get("cast") or []:
            if not isinstance(entry, dict):
                continue
            cname = str(entry.get("character") or "").strip()
            voice = str(entry.get("voice") or "").strip()
            if not cname or not voice:
                continue

            if cname == NARRATOR_SPEAKER:
                if bible.narrator_voice != voice:
                    bible.narrator_voice = voice
                    voices_updated += 1
                continue

            existing = char_by_name.get(cname)
            if existing is not None:
                if existing.voice != voice:
                    existing.voice = voice
                    voices_updated += 1
                role_hint = str(entry.get("role_hint") or "").strip()
                if role_hint and not existing.voice_notes:
                    existing.voice_notes = role_hint
            else:
                new_char = CharacterAssetEntry(
                    name=cname,
                    gender=str(entry.get("gender") or ""),
                    voice=voice,
                    voice_notes=str(entry.get("role_hint") or ""),
                    locked=True,
                )
                bible.characters.append(new_char)
                char_by_name[cname] = new_char
                voices_updated += 1

    return voices_updated


def _overlay_storyboards(
    bible: IPAssetBible,
    novel_dir: Path,
    *,
    chapter_number: int | None = None,
) -> int:
    """将已有分镜表中的画风与角色定妆视觉锚点同步到资产圣经，返回变更条数。"""
    sb_dir = novel_dir / "storyboards"
    if not sb_dir.is_dir():
        return 0

    if chapter_number is not None:
        sb_files = [sb_dir / f"chapter_{chapter_number:03d}.json"]
        sb_files = [p for p in sb_files if p.is_file()]
    else:
        sb_files = sorted(sb_dir.glob("chapter_*.json"))

    char_by_name = {c.name: c for c in bible.characters}
    visuals_updated = 0

    for sbf in sb_files:
        try:
            data = json.loads(sbf.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("读取分镜表跳过 %s: %s", sbf, exc)
            continue
        if not isinstance(data, dict):
            continue

        sb_style = str(data.get("style") or "").strip()
        if sb_style and sb_style != bible.visual_style:
            bible.visual_style = sb_style
            visuals_updated += 1

        sb_ar = str(data.get("aspect_ratio") or "").strip()
        if sb_ar:
            bible.aspect_ratio = sb_ar

        for anchor in data.get("character_anchors") or []:
            if not isinstance(anchor, dict):
                continue
            cname = str(anchor.get("name") or "").strip()
            prompt = str(anchor.get("appearance_prompt") or "").strip()
            if not cname or not prompt:
                continue

            ref_img = _normalize_optional_image(
                anchor.get("reference_image"), novel_dir, strict=False
            )
            existing = char_by_name.get(cname)
            if existing is not None:
                if existing.appearance_prompt != prompt:
                    existing.appearance_prompt = prompt
                    visuals_updated += 1
                if ref_img and not existing.reference_image:
                    existing.reference_image = ref_img
            else:
                new_char = CharacterAssetEntry(
                    name=cname,
                    role=str(anchor.get("role") or ""),
                    appearance_prompt=prompt,
                    reference_image=ref_img,
                    locked=True,
                )
                bible.characters.append(new_char)
                char_by_name[cname] = new_char
                visuals_updated += 1

    return visuals_updated


# ---------------------------------------------------------------------------
# Core Public API
# ---------------------------------------------------------------------------


def load_or_init_asset_bible(
    novel_dir: Path,
    *,
    persist_if_new: bool = False,
) -> IPAssetBible:
    """加载 ``asset_bible.json``；若不存在，则从 ``novel.json`` 及已有工坊产物自动冷启动。"""
    novel_path = Path(novel_dir)
    path = asset_bible_path(novel_path)

    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        bible = IPAssetBible.model_validate(data)
        _normalize_bible_paths(bible, novel_path, strict=False)
        return bible

    novel_json = novel_path / "novel.json"
    if not novel_json.is_file():
        raise FileNotFoundError(f"novel.json not found in: {novel_path}")

    novel_data = json.loads(novel_json.read_text(encoding="utf-8"))
    novel_id = str(novel_data.get("novel_id") or novel_data.get("id") or novel_path.name)
    genre = str(novel_data.get("genre") or "")
    visual_style = _default_visual_style_for_genre(genre)

    # Lazy import to avoid circular dependency between asset_bible and novel_to_storyboard
    from src.video.novel_to_storyboard import _format_appearance

    raw_characters = [
        c for c in (novel_data.get("characters") or []) if isinstance(c, dict) and c.get("name")
    ]
    cast_entries = assign_voices(raw_characters)
    cast_by_name = {c.character: c for c in cast_entries}
    narrator_entry = cast_by_name.get(NARRATOR_SPEAKER)
    narrator_voice = narrator_entry.voice if narrator_entry else DEFAULT_NARRATOR_VOICE

    char_assets: list[CharacterAssetEntry] = []
    seen_names: set[str] = set()
    for ch in raw_characters:
        name = str(ch.get("name") or "").strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        vc = cast_by_name.get(name)
        char_assets.append(
            CharacterAssetEntry(
                name=name,
                role=str(ch.get("role") or ch.get("occupation") or "").strip(),
                gender=str(ch.get("gender") or (vc.gender if vc else "")).strip(),
                voice=vc.voice if vc else "",
                default_emotion="calm",
                voice_notes=vc.role_hint if vc else "",
                appearance_prompt=_format_appearance(ch),
                reference_image=None,
                locked=True,
            )
        )

    world_setting = novel_data.get("world_setting") or {}
    scenes = _bootstrap_scenes_from_world(world_setting, genre, visual_style)

    bible = IPAssetBible(
        novel_id=novel_id,
        visual_style=visual_style,
        aspect_ratio="9:16",
        narrator_voice=narrator_voice,
        characters=char_assets,
        scenes=scenes,
        hero_stills=HeroStillsConfig(),
        updated_at="",
    )

    # Overlay any pre-existing customized cast / storyboard prompts from workshops
    _overlay_audio_drama_scripts(bible, novel_path)
    _overlay_storyboards(bible, novel_path)

    if persist_if_new:
        return save_asset_bible(novel_path, bible)
    return bible


def save_asset_bible(novel_dir: Path, bible: IPAssetBible) -> IPAssetBible:
    """严格校验所有受控图片路径并原子持久化 ``asset_bible.json``。"""
    novel_path = Path(novel_dir)
    _normalize_bible_paths(bible, novel_path, strict=True)
    bible.updated_at = datetime.now(timezone.utc).isoformat()
    _atomic_write_json(asset_bible_path(novel_path), bible.model_dump())
    return bible


def list_novel_stills(novel_dir: Path, novel_id: str) -> list[dict[str, Any]]:
    """扫描 ``storyboards/`` 与 ``assets/`` 下的合法图片剧照并关联分镜元数据。"""
    novel_path = Path(novel_dir)
    _, sb_root, assets_root = _allowed_media_roots(novel_path)

    # Build shot metadata index from storyboards/chapter_*.json
    meta_by_rel: dict[str, dict[str, Any]] = {}
    meta_by_name: dict[str, dict[str, Any]] = {}

    if sb_root.is_dir():
        for sbf in sorted(sb_root.glob("chapter_*.json")):
            try:
                data = json.loads(sbf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            ch_num = data.get("chapter_number")
            for shot in data.get("shots") or []:
                if not isinstance(shot, dict):
                    continue
                shot_id = shot.get("shot_id")
                narration = str(shot.get("narration") or "").strip()
                label = (
                    narration[:36] + ("…" if len(narration) > 36 else "")
                    if narration
                    else (f"第{ch_num}章 镜{shot_id}" if ch_num and shot_id else "")
                )
                entry = {
                    "chapter_number": ch_num,
                    "shot_id": shot_id,
                    "label": label,
                    "camera": str(shot.get("camera") or ""),
                    "qc_passed": shot.get("qc_passed"),
                    "qc_score": shot.get("qc_score"),
                    "characters_in_shot": list(shot.get("characters_in_shot") or []),
                }

                # Index by standard filename and stored image_path
                if ch_num is not None and shot_id is not None:
                    std_name = f"chapter_{int(ch_num):03d}_shot_{int(shot_id):02d}.png"
                    meta_by_name[std_name] = entry
                    meta_by_rel[f"storyboards/{std_name}"] = entry

                raw_img = shot.get("image_path")
                if raw_img:
                    try:
                        resolved = resolve_safe_novel_asset_path(
                            raw_img, novel_path, must_exist=False
                        )
                        if resolved is not None:
                            rel = to_novel_rel_path(resolved, novel_path)
                            meta_by_rel[rel] = entry
                            meta_by_name[resolved.name] = entry
                    except ValueError:
                        # Also check relative to storyboards dir for legacy bare filenames
                        try:
                            resolved = resolve_safe_novel_asset_path(
                                f"storyboards/{raw_img}", novel_path, must_exist=False
                            )
                            if resolved is not None:
                                rel = to_novel_rel_path(resolved, novel_path)
                                meta_by_rel[rel] = entry
                                meta_by_name[resolved.name] = entry
                        except ValueError:
                            pass

    stills: list[dict[str, Any]] = []
    seen_rels: set[str] = set()

    for source, root_dir in (("storyboard", sb_root), ("asset", assets_root)):
        if not root_dir.is_dir():
            continue
        for cand in sorted(root_dir.rglob("*")):
            if not cand.is_file():
                continue
            if cand.suffix.lower() not in ALLOWED_MEDIA_EXTENSIONS:
                continue
            try:
                resolved = resolve_safe_novel_asset_path(cand, novel_path, must_exist=True)
            except (ValueError, FileNotFoundError):
                continue
            if resolved is None:
                continue
            rel_path = to_novel_rel_path(resolved, novel_path)
            if rel_path in seen_rels:
                continue
            seen_rels.add(rel_path)

            meta = meta_by_rel.get(rel_path) or meta_by_name.get(resolved.name) or {}
            ch_num = meta.get("chapter_number")
            shot_id = meta.get("shot_id")
            if ch_num is None or shot_id is None:
                m = _SHOT_FILENAME_RE.search(resolved.stem) or _CH_SHORT_FILENAME_RE.search(
                    resolved.stem
                )
                if m:
                    ch_num = int(m.group(1))
                    shot_id = int(m.group(2))

            label = meta.get("label") or (
                f"第{ch_num}章 镜{shot_id}"
                if ch_num is not None and shot_id is not None
                else resolved.stem
            )
            stills.append(
                {
                    "rel_path": rel_path,
                    "filename": resolved.name,
                    "url": f"/api/novels/{novel_id}/asset-bible/media?path={quote(rel_path, safe='/')}",
                    "source": source,
                    "chapter_number": ch_num,
                    "shot_id": shot_id,
                    "label": label,
                    "camera": meta.get("camera") or "",
                    "qc_passed": meta.get("qc_passed"),
                    "qc_score": meta.get("qc_score"),
                    "characters_in_shot": meta.get("characters_in_shot") or [],
                    "size_bytes": resolved.stat().st_size,
                }
            )

    stills.sort(
        key=lambda item: (
            0 if item["source"] == "storyboard" else 1,
            item["chapter_number"] if item["chapter_number"] is not None else 999999,
            item["shot_id"] if item["shot_id"] is not None else 999999,
            item["rel_path"],
        )
    )
    return stills


def _rank_stills_for_auto_pick(stills: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按视觉质检优先（qc_passed=True > None > False）、高分、靠前章节排序。"""
    def _sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
        qc_p = item.get("qc_passed")
        qc_tier = 0 if qc_p is True else (1 if qc_p is None else 2)
        score = float(item.get("qc_score") or 0.0)
        src_tier = 0 if item.get("source") == "storyboard" else 1
        ch = item.get("chapter_number")
        sh = item.get("shot_id")
        return (
            qc_tier,
            -score,
            src_tier,
            ch if ch is not None else 999999,
            sh if sh is not None else 999999,
            item.get("rel_path") or "",
        )

    return sorted(stills, key=_sort_key)


def sync_from_workshops(
    novel_dir: Path,
    *,
    chapter_number: int | None = None,
    auto_fill_stills: bool = True,
    sync_visuals: bool = True,
) -> tuple[IPAssetBible, dict[str, int]]:
    """从广播剧台本与漫剧分镜表反向同步音色、定妆视觉，并可选自动填充空 PPT 剧照槽位。"""
    novel_path = Path(novel_dir)
    bible = load_or_init_asset_bible(novel_path, persist_if_new=False)

    voices_updated = _overlay_audio_drama_scripts(
        bible, novel_path, chapter_number=chapter_number
    )
    visuals_updated = (
        _overlay_storyboards(bible, novel_path, chapter_number=chapter_number)
        if sync_visuals
        else 0
    )

    stills_filled = 0
    if auto_fill_stills:
        all_stills = list_novel_stills(novel_path, bible.novel_id)
        ranked = _rank_stills_for_auto_pick(all_stills)
        used_rels: set[str] = {
            v
            for v in (
                bible.hero_stills.cover_image,
                bible.hero_stills.protagonist_image,
                bible.hero_stills.world_image,
                bible.hero_stills.highlight_image,
            )
            if v
        }
        protagonist_name = bible.characters[0].name if bible.characters else ""

        for slot in HERO_STILL_SLOTS:
            field_name = _SLOT_TO_FIELD[slot]
            if getattr(bible.hero_stills, field_name):
                continue

            chosen: dict[str, Any] | None = None
            if slot == "protagonist" and protagonist_name:
                for st in ranked:
                    if st["rel_path"] not in used_rels and protagonist_name in (
                        st.get("characters_in_shot") or []
                    ):
                        chosen = st
                        break
            if chosen is None:
                for st in ranked:
                    if st["rel_path"] not in used_rels:
                        chosen = st
                        break

            if chosen is not None:
                setattr(bible.hero_stills, field_name, chosen["rel_path"])
                used_rels.add(chosen["rel_path"])
                stills_filled += 1

    save_asset_bible(novel_path, bible)
    return bible, {
        "voices_updated": voices_updated,
        "visuals_updated": visuals_updated,
        "stills_filled": stills_filled,
    }


def assign_still_to_slot(
    novel_dir: Path,
    rel_path: str,
    target: str,
    *,
    character_name: str | None = None,
) -> IPAssetBible:
    """将受控剧照绑定到 PPT 关键槽位或角色参考图（``rel_path=""`` 表示清空）。"""
    novel_path = Path(novel_dir)
    if target not in (*HERO_STILL_SLOTS, "character"):
        raise ValueError(f"不支持的剧照绑定目标: {target!r}")

    bible = load_or_init_asset_bible(novel_path, persist_if_new=False)
    cleaned = str(rel_path or "").strip()

    norm_rel: str | None = None
    if cleaned:
        try:
            resolved = resolve_safe_novel_asset_path(cleaned, novel_path, must_exist=True)
        except FileNotFoundError as exc:
            raise ValueError(str(exc)) from exc
        if resolved is None:
            raise ValueError(f"无效的剧照路径: {rel_path!r}")
        norm_rel = to_novel_rel_path(resolved, novel_path)

    if target in _SLOT_TO_FIELD:
        setattr(bible.hero_stills, _SLOT_TO_FIELD[target], norm_rel)
    else:
        cname = str(character_name or "").strip()
        if not cname:
            raise ValueError("绑定到角色参考图时必须提供 character_name")
        matched = next((c for c in bible.characters if c.name == cname), None)
        if matched is None:
            raise ValueError(f"资产圣经中未找到角色: {cname!r}")
        matched.reference_image = norm_rel

    return save_asset_bible(novel_path, bible)


def get_character_reference_audio_map(novel_dir: Path) -> dict[str, tuple[Path, str]]:
    """返回资产圣经中已校验且磁盘存在的角色参考音频映射 ``{角色名: (abs_path, ref_text)}``。"""
    novel_path = Path(novel_dir)
    if not asset_bible_path(novel_path).is_file():
        return {}
    try:
        bible = load_or_init_asset_bible(novel_path, persist_if_new=False)
    except Exception as exc:
        log.warning("加载资产圣经角色参考音频失败 %s: %s", novel_path, exc)
        return {}

    ref_map: dict[str, tuple[Path, str]] = {}
    for ch in bible.characters:
        cname = ch.name.strip()
        if not cname or not ch.reference_audio:
            continue
        try:
            abs_p = resolve_safe_reference_audio_path(
                ch.reference_audio, novel_path, must_exist=True
            )
        except (ValueError, FileNotFoundError):
            continue
        if abs_p is not None:
            ref_map[cname] = (abs_p, ch.reference_audio_text or "")
    return ref_map


def get_global_voice_map(novel_dir: Path) -> dict[str, str]:
    """返回资产圣经中登记的全局音色映射；若尚未建立 ``asset_bible.json`` 则返回空字典。"""
    novel_path = Path(novel_dir)
    if not asset_bible_path(novel_path).is_file():
        return {}
    try:
        bible = load_or_init_asset_bible(novel_path, persist_if_new=False)
    except Exception as exc:
        log.warning("加载资产圣经音色映射失败 %s: %s", novel_path, exc)
        return {}

    voice_map: dict[str, str] = {}
    if bible.narrator_voice.strip():
        voice_map[NARRATOR_SPEAKER] = bible.narrator_voice.strip()
    for ch in bible.characters:
        if ch.name.strip() and ch.voice.strip():
            voice_map[ch.name.strip()] = ch.voice.strip()
    return voice_map


def sync_voices_to_asset_bible(
    novel_dir: Path,
    cast_map: dict[str, str],
) -> IPAssetBible:
    """将单章广播剧配音表写回资产圣经并原子保存。"""
    novel_path = Path(novel_dir)
    bible = load_or_init_asset_bible(novel_path, persist_if_new=False)
    char_by_name = {c.name: c for c in bible.characters}

    for raw_name, raw_voice in (cast_map or {}).items():
        name = str(raw_name or "").strip()
        voice = str(raw_voice or "").strip()
        if not name or not voice:
            continue
        if name == NARRATOR_SPEAKER:
            bible.narrator_voice = voice
            continue
        existing = char_by_name.get(name)
        if existing is not None:
            existing.voice = voice
        else:
            entry = CharacterAssetEntry(name=name, voice=voice, locked=True)
            bible.characters.append(entry)
            char_by_name[name] = entry

    return save_asset_bible(novel_path, bible)


def resolve_deck_hero_images(
    novel_dir: Path,
    *,
    auto_pick_if_empty: bool = True,
) -> dict[str, tuple[Path, str]]:
    """解析路演提案 PPT 的 4 个关键视觉槽位（cover / protagonist / world / highlight）。

    返回 ``{slot: (abs_path, rel_path)}``，仅包含磁盘真实存在且通过安全校验的图片。
    """
    novel_path = Path(novel_dir)
    bible: IPAssetBible | None = None
    if asset_bible_path(novel_path).is_file():
        try:
            bible = load_or_init_asset_bible(novel_path, persist_if_new=False)
        except Exception as exc:
            log.warning("解析 PPT 剧照时加载资产圣经失败: %s", exc)

    resolved_slots: dict[str, tuple[Path, str]] = {}
    used_rels: set[str] = set()

    def _try_bind(slot: str, raw_img: str | None) -> bool:
        if not raw_img:
            return False
        try:
            abs_p = resolve_safe_novel_asset_path(raw_img, novel_path, must_exist=True)
        except (ValueError, FileNotFoundError):
            return False
        if abs_p is None:
            return False
        rel_p = to_novel_rel_path(abs_p, novel_path)
        resolved_slots[slot] = (abs_p, rel_p)
        used_rels.add(rel_p)
        return True

    if bible is not None:
        _try_bind("cover", bible.hero_stills.cover_image)
        if not _try_bind("protagonist", bible.hero_stills.protagonist_image):
            # Fallback to first character's reference_image if set and exists
            if bible.characters:
                _try_bind("protagonist", bible.characters[0].reference_image)
        _try_bind("world", bible.hero_stills.world_image)
        _try_bind("highlight", bible.hero_stills.highlight_image)

    if auto_pick_if_empty and len(resolved_slots) < len(HERO_STILL_SLOTS):
        novel_id = bible.novel_id if bible is not None else novel_path.name
        stills = list_novel_stills(novel_path, novel_id)
        ranked = _rank_stills_for_auto_pick(stills)
        protagonist_name = (
            bible.characters[0].name if (bible is not None and bible.characters) else ""
        )

        for slot in HERO_STILL_SLOTS:
            if slot in resolved_slots:
                continue

            chosen: dict[str, Any] | None = None
            if slot == "protagonist" and protagonist_name:
                for st in ranked:
                    if st["rel_path"] not in used_rels and protagonist_name in (
                        st.get("characters_in_shot") or []
                    ):
                        chosen = st
                        break
            if chosen is None:
                for st in ranked:
                    if st["rel_path"] not in used_rels:
                        chosen = st
                        break

            if chosen is not None:
                _try_bind(slot, chosen["rel_path"])

    return resolved_slots


def compute_asset_bible_stats(
    bible: IPAssetBible,
    stills: list[dict[str, Any]],
) -> dict[str, int]:
    """计算资产圣经摘要统计字段，供前端顶部 KPI 卡片展示。"""
    hs = bible.hero_stills
    ppt_slots_filled = sum(
        1
        for img in (
            hs.cover_image,
            hs.protagonist_image,
            hs.world_image,
            hs.highlight_image,
        )
        if img
    )
    return {
        "character_count": len(bible.characters),
        "voice_assigned_count": sum(1 for c in bible.characters if c.voice.strip()),
        "visual_locked_count": sum(
            1 for c in bible.characters if c.locked and c.appearance_prompt.strip()
        ),
        "still_count": len(stills),
        "ppt_slots_filled": ppt_slots_filled,
    }


__all__ = [
    "ALLOWED_MEDIA_EXTENSIONS",
    "HERO_STILL_SLOTS",
    "MEDIA_TYPE_BY_EXT",
    "CharacterAssetEntry",
    "HeroStillsConfig",
    "IPAssetBible",
    "SceneAssetEntry",
    "asset_bible_path",
    "assign_still_to_slot",
    "compute_asset_bible_stats",
    "get_character_reference_audio_map",
    "get_global_voice_map",
    "list_novel_stills",
    "load_or_init_asset_bible",
    "resolve_deck_hero_images",
    "resolve_safe_novel_asset_path",
    "save_asset_bible",
    "sync_from_workshops",
    "sync_voices_to_asset_bible",
    "to_novel_rel_path",
]
