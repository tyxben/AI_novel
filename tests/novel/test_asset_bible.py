"""Comprehensive tests for v3.3 Unified IP Asset Bible (IPAssetBible) & cross-workshop wiring."""

from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from src.api import helpers as api_helpers
from src.api.app import create_app
from src.api.asset_bible_routes import router as asset_bible_router
from src.api.audio_drama_routes import router as audio_drama_router
from src.api.ppt_routes import router as ppt_router
from src.api.storyboard_routes import router as storyboard_router
from src.novel.services.asset_bible import (
    IPAssetBible,
    SceneAssetEntry,
    assign_still_to_slot,
    get_global_voice_map,
    list_novel_stills,
    load_or_init_asset_bible,
    resolve_deck_hero_images,
    resolve_safe_novel_asset_path,
    save_asset_bible,
    sync_from_workshops,
    sync_voices_to_asset_bible,
    to_novel_rel_path,
)
from src.ppt.novel_ip_deck import generate_novel_ip_deck
from src.tts.audio_drama import DramaLine
from src.video.novel_to_storyboard import generate_chapter_storyboard


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_image(
    path: Path,
    size: tuple[int, int] = (540, 960),
    color: tuple[int, int, int] = (40, 90, 160),
    fmt: str = "PNG",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    img.save(path, format=fmt)
    img.close()
    return path


def _write_sine_wav(path: Path, duration_sec: float = 0.2, freq: float = 440.0) -> None:
    sample_rate = 24000
    n_frames = int(sample_rate * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            val = int(8000 * math.sin(2 * math.pi * freq * i / sample_rate))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))


def _create_sample_novel(workspace: Path, novel_id: str = "novel_bible_01") -> Path:
    novel_dir = workspace / "novels" / novel_id
    chapters_dir = novel_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "青萍剑录",
        "genre": "仙侠",
        "theme": "小宗门账房执剑破局，以律法与剑道重塑修仙界秩序。",
        "synopsis": "青萍宗背负三百年灵脉债务，账房沈砚在玄霜阁与三大仙门周旋，揭穿飞升台黑幕。",
        "target_words": 120000,
        "target_audience": "20-35岁古风仙侠读者与影视观众",
        "author_name": "墨渊",
        "tags": ["仙侠", "权谋", "反杀"],
        "current_chapter": 1,
        "protagonist_names": ["沈砚"],
        "world_setting": {
            "era": "灵脉证券化的修仙盛世",
            "location": "青萍山门、玄霜阁",
            "factions": [
                {"name": "青萍宗", "description": "隐于东麓云海中的破落小宗门"},
                {"name": "三垣票号", "description": "掌控仙城灵石汇兑的巨无霸金融机构"},
            ],
            "power_system": {
                "name": "九霄灵阶",
                "levels": [{"name": "引灵"}, {"name": "筑基"}, {"name": "金丹"}],
            },
        },
        "characters": [
            {
                "name": "沈砚",
                "gender": "男",
                "age": 24,
                "role": "主角",
                "occupation": "青萍宗账房执事",
                "appearance": {
                    "hair": "墨黑束发",
                    "clothing_style": "青灰窄袖长袍",
                    "weapon": "算筹与青霜短剑",
                },
                "personality": {"traits": ["冷静", "果决"]},
                "motivation": "保住青萍宗护山灵脉",
            },
            {
                "name": "苏清禾",
                "gender": "女",
                "age": 21,
                "role": "女主",
                "occupation": "炼丹师",
                "appearance": {"clothing_style": "月白素裙，腰悬玉葫芦"},
                "personality": "温婉聪慧",
            },
            {
                "name": "赵虎",
                "gender": "男",
                "age": 48,
                "role": "反派长老",
                "occupation": "三垣票号清盘使",
                "appearance": "玄铁重甲，眉心赤疤",
                "personality": "阴狠老辣",
            },
        ],
        "outline": {
            "main_storyline": {
                "protagonist": "沈砚",
                "protagonist_goal": "拆穿飞升贷骗局保住宗门",
                "core_conflict": "底层账房对抗三大仙门",
                "stakes": "失败则青萍宗封山",
            },
            "volumes": [
                {
                    "volume_number": 1,
                    "title": "青萍重整",
                    "core_conflict": "玄霜阁对质揭穿复利陷阱",
                    "chapters": [1, 2, 3],
                }
            ],
            "chapters": [
                {
                    "chapter_number": 1,
                    "title": "玄霜阁封山令",
                    "chapter_summary": "赵虎率众上门查封玄霜阁，沈砚拔剑挡下法旨。",
                }
            ],
        },
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    ch1_text = (
        "暮色沉沉，青萍宗山门外的玄霜阁灯火通明。\n"
        "赵虎手持朱红封条，怒喝道：“沈砚！今日必须查封玄霜阁！”\n"
        "沈砚按住腰间剑柄，神色冷峻，淡然道：“贵号账目有假，这山门封不得。”\n"
        "苏清禾快步奔入庭院，低声道：“师兄，我找到了三垣票号的底账！”\n"
        "刹那间剑气纵横，青色剑芒劈开暴雨，整座玄霜阁的檐角铜铃齐鸣。"
    )
    (chapters_dir / "chapter_001.json").write_text(
        json.dumps(
            {
                "chapter_number": 1,
                "title": "玄霜阁封山令",
                "full_text": ch1_text,
                "word_count": len(ch1_text),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return novel_dir


@pytest.fixture
def workspace_client(tmp_path: Path):
    prev_ws = api_helpers.get_workspace()
    api_helpers.set_workspace(str(tmp_path))

    novel_id = "novel_bible_01"
    novel_dir = _create_sample_novel(tmp_path, novel_id=novel_id)

    test_app = FastAPI()
    test_app.include_router(asset_bible_router)
    test_app.include_router(audio_drama_router)
    test_app.include_router(storyboard_router)
    test_app.include_router(ppt_router)
    client = TestClient(test_app)

    yield client, tmp_path, novel_dir, novel_id
    api_helpers.set_workspace(prev_ws)


# ---------------------------------------------------------------------------
# 1. Bootstrap, Atomic Save, Reload & App Router Mount
# ---------------------------------------------------------------------------


def test_bootstrap_atomic_save_and_reload(tmp_path: Path):
    novel_dir = _create_sample_novel(tmp_path, novel_id="novel_boot")

    # No asset_bible.json initially -> get_global_voice_map returns empty dict for backward compat
    assert get_global_voice_map(novel_dir) == {}

    bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    assert bible.novel_id == "novel_boot"
    assert "仙侠" in bible.visual_style
    assert bible.aspect_ratio == "9:16"
    assert bible.narrator_voice == "zh-CN-YunxiNeural"
    assert len(bible.characters) == 3
    assert [c.name for c in bible.characters] == ["沈砚", "苏清禾", "赵虎"]

    # Check voice differentiation + appearance prompt extraction
    by_name = {c.name: c for c in bible.characters}
    assert by_name["苏清禾"].voice.startswith("zh-CN-Xiao")
    assert by_name["赵虎"].voice == "zh-CN-YunyangNeural"
    assert "青灰窄袖长袍" in by_name["沈砚"].appearance_prompt
    assert by_name["沈砚"].locked is True

    # World setting scenes bootstrapped (up to 4)
    assert 1 <= len(bible.scenes) <= 4
    scene_names = {s.name for s in bible.scenes}
    assert any("玄霜阁" in n or "青萍" in n for n in scene_names)

    # Not persisted yet
    assert not (novel_dir / "asset_bible.json").exists()

    # Save atomically with a valid storyboard reference image
    img = _make_image(novel_dir / "storyboards" / "chapter_001_shot_01.png")
    bible.characters[0].reference_image = str(img)  # abs path should normalize to POSIX rel
    bible.hero_stills.cover_image = "storyboards/chapter_001_shot_01.png"
    saved = save_asset_bible(novel_dir, bible)
    assert saved.updated_at
    assert saved.characters[0].reference_image == "storyboards/chapter_001_shot_01.png"
    assert (novel_dir / "asset_bible.json").is_file()

    # Reload from disk
    reloaded = load_or_init_asset_bible(novel_dir)
    assert reloaded.updated_at == saved.updated_at
    assert reloaded.characters[0].reference_image == "storyboards/chapter_001_shot_01.png"
    assert reloaded.hero_stills.cover_image == "storyboards/chapter_001_shot_01.png"

    # Now global voice map is populated
    gmap = get_global_voice_map(novel_dir)
    assert gmap["旁白"] == "zh-CN-YunxiNeural"
    assert gmap["沈砚"] == by_name["沈砚"].voice


def test_asset_bible_router_mounted_on_main_app():
    app = create_app()
    paths = set(app.openapi()["paths"].keys())
    assert "/api/novels/{novel_id}/asset-bible" in paths
    assert "/api/novels/{novel_id}/asset-bible/sync-from-workshops" in paths
    assert "/api/novels/{novel_id}/asset-bible/assign-still" in paths
    assert "/api/novels/{novel_id}/asset-bible/media" in paths


# ---------------------------------------------------------------------------
# 2. Strict Path Security (Traversal, Symlink Escape, Bad Extension)
# ---------------------------------------------------------------------------


def test_path_security_service_and_routes(workspace_client):
    client, tmp_path, novel_dir, novel_id = workspace_client

    # Create valid images in storyboards/ and assets/, plus a secret outside
    valid_png = _make_image(novel_dir / "storyboards" / "chapter_001_shot_01.png")
    valid_webp = _make_image(novel_dir / "assets" / "hero_bg.webp", fmt="WEBP")
    secret_png = _make_image(tmp_path / "outside_secret.png")
    bad_ext = novel_dir / "storyboards" / "script.txt"
    bad_ext.write_text("not an image", encoding="utf-8")

    # Symlink inside storyboards pointing outside
    escape_link = novel_dir / "storyboards" / "evil_link.png"
    escape_link.symlink_to(secret_png)

    # Valid paths resolve cleanly
    assert resolve_safe_novel_asset_path(
        "storyboards/chapter_001_shot_01.png", novel_dir, must_exist=True
    ) == valid_png.resolve()
    assert to_novel_rel_path(valid_png, novel_dir) == "storyboards/chapter_001_shot_01.png"
    assert to_novel_rel_path(valid_webp, novel_dir) == "assets/hero_bg.webp"
    assert resolve_safe_novel_asset_path("", novel_dir) is None
    assert resolve_safe_novel_asset_path(None, novel_dir) is None

    # Service-level rejections
    bad_paths = [
        "../outside_secret.png",
        "storyboards/../../outside_secret.png",
        str(secret_png),
        "novel.json",
        "chapters/chapter_001.png",
        "storyboards/script.txt",
        "storyboards/evil_link.png",
    ]
    for bp in bad_paths:
        with pytest.raises(ValueError):
            resolve_safe_novel_asset_path(bp, novel_dir)

    # save_asset_bible rejects traversal & bad extension
    bible = load_or_init_asset_bible(novel_dir)
    bible.hero_stills.cover_image = "../outside_secret.png"
    with pytest.raises(ValueError):
        save_asset_bible(novel_dir, bible)

    bible.hero_stills.cover_image = "storyboards/script.txt"
    with pytest.raises(ValueError):
        save_asset_bible(novel_dir, bible)

    # PUT /asset-bible rejects traversal & bad extension with HTTP 400
    r_put_bad = client.put(
        f"/api/novels/{novel_id}/asset-bible",
        json={
            "asset_bible": {
                "novel_id": novel_id,
                "hero_stills": {"cover_image": "../../etc/passwd.png"},
            }
        },
    )
    assert r_put_bad.status_code == 400

    r_put_ext = client.put(
        f"/api/novels/{novel_id}/asset-bible",
        json={
            "novel_id": novel_id,
            "hero_stills": {"cover_image": "storyboards/script.txt"},
        },
    )
    assert r_put_ext.status_code == 400

    # POST /assign-still rejects traversal, bad extension, and missing file with HTTP 400
    for bad_rel in ("../outside_secret.png", "storyboards/script.txt", "storyboards/evil_link.png", "storyboards/missing.png"):
        r_as = client.post(
            f"/api/novels/{novel_id}/asset-bible/assign-still",
            json={"rel_path": bad_rel, "target": "cover"},
        )
        assert r_as.status_code == 400, f"Expected 400 for {bad_rel}, got {r_as.status_code}"

    # GET /media rejects traversal/symlink/bad ext with 400, missing valid path with 404, serves valid PNG/WEBP
    for bad_rel in ("../outside_secret.png", "storyboards/evil_link.png", "storyboards/script.txt", "novel.json"):
        r_m = client.get(
            f"/api/novels/{novel_id}/asset-bible/media",
            params={"path": bad_rel},
        )
        assert r_m.status_code == 400, f"Expected 400 for {bad_rel}"

    r_m404 = client.get(
        f"/api/novels/{novel_id}/asset-bible/media",
        params={"path": "storyboards/nonexistent_shot.png"},
    )
    assert r_m404.status_code == 404

    r_ok_png = client.get(
        f"/api/novels/{novel_id}/asset-bible/media",
        params={"path": "storyboards/chapter_001_shot_01.png"},
    )
    assert r_ok_png.status_code == 200
    assert r_ok_png.headers["content-type"] == "image/png"

    r_ok_webp = client.get(
        f"/api/novels/{novel_id}/asset-bible/media",
        params={"path": "assets/hero_bg.webp"},
    )
    assert r_ok_webp.status_code == 200
    assert r_ok_webp.headers["content-type"] == "image/webp"


# ---------------------------------------------------------------------------
# 3. sync-from-workshops & assign-still Endpoints
# ---------------------------------------------------------------------------


def test_sync_from_workshops_and_assign_still(workspace_client):
    client, _tmp_path, novel_dir, novel_id = workspace_client

    # Seed workshop artifacts: audio drama script + storyboard JSON + 4 rendered stills
    drama_dir = novel_dir / "audio_drama"
    drama_dir.mkdir(parents=True, exist_ok=True)
    (drama_dir / "chapter_001_script.json").write_text(
        json.dumps(
            {
                "novel_id": novel_id,
                "chapter_number": 1,
                "title": "玄霜阁封山令",
                "cast": [
                    {"character": "旁白", "gender": "male", "voice": "zh-CN-YunyangNeural", "role_hint": "沉厚旁白"},
                    {"character": "沈砚", "gender": "male", "voice": "zh-CN-YunxiaNeural", "role_hint": "少年账房"},
                ],
                "lines": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    sb_dir = novel_dir / "storyboards"
    sb_dir.mkdir(parents=True, exist_ok=True)
    for i in range(1, 5):
        _make_image(sb_dir / f"chapter_001_shot_{i:02d}.png", color=(20 * i, 60, 120))

    (sb_dir / "chapter_001.json").write_text(
        json.dumps(
            {
                "novel_id": novel_id,
                "chapter_number": 1,
                "title": "玄霜阁封山令",
                "style": "水墨丹青武侠映画",
                "aspect_ratio": "9:16",
                "character_anchors": [
                    {
                        "name": "沈砚",
                        "role": "主角",
                        "appearance_prompt": "墨黑束发，青灰长袍，袖藏青霜短剑与朱砂印",
                    }
                ],
                "shots": [
                    {
                        "shot_id": 1,
                        "narration": "暴雨倾盆的青萍山门全景",
                        "visual_prompt": "远景",
                        "camera": "远景横移",
                        "characters_in_shot": [],
                        "image_path": str(sb_dir / "chapter_001_shot_01.png"),
                        "qc_passed": True,
                        "qc_score": 9.2,
                    },
                    {
                        "shot_id": 2,
                        "narration": "沈砚按剑立于玄霜阁前",
                        "visual_prompt": "特写",
                        "camera": "人物特写",
                        "characters_in_shot": ["沈砚"],
                        "image_path": str(sb_dir / "chapter_001_shot_02.png"),
                        "qc_passed": True,
                        "qc_score": 9.5,
                    },
                    {
                        "shot_id": 3,
                        "narration": "玄霜阁飞檐与护山大阵",
                        "visual_prompt": "中景",
                        "camera": "中景推进",
                        "characters_in_shot": [],
                        "image_path": str(sb_dir / "chapter_001_shot_03.png"),
                        "qc_passed": True,
                        "qc_score": 8.9,
                    },
                    {
                        "shot_id": 4,
                        "narration": "青色剑芒劈开暴雨",
                        "visual_prompt": "仰拍",
                        "camera": "低机位仰拍",
                        "characters_in_shot": ["沈砚", "赵虎"],
                        "image_path": str(sb_dir / "chapter_001_shot_04.png"),
                        "qc_passed": True,
                        "qc_score": 9.0,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # First persist initial default bible so sync diffs are measurable
    r_get = client.get(f"/api/novels/{novel_id}/asset-bible")
    assert r_get.status_code == 200
    assert r_get.json()["stats"]["still_count"] == 4

    # Reset to default voices/style then test sync-from-workshops endpoint
    r_put = client.put(
        f"/api/novels/{novel_id}/asset-bible",
        json={
            "asset_bible": {
                "novel_id": novel_id,
                "visual_style": "旧风格",
                "narrator_voice": "zh-CN-YunxiNeural",
                "characters": [
                    {
                        "name": "沈砚",
                        "role": "主角",
                        "voice": "zh-CN-YunjianNeural",
                        "appearance_prompt": "旧外貌描述",
                        "locked": True,
                    }
                ],
                "scenes": [],
                "hero_stills": {},
            }
        },
    )
    assert r_put.status_code == 200

    r_sync = client.post(
        f"/api/novels/{novel_id}/asset-bible/sync-from-workshops",
        json={"auto_fill_stills": True},
    )
    assert r_sync.status_code == 200
    body = r_sync.json()
    assert body["status"] == "ok"
    assert body["synced"]["voices_updated"] >= 2
    assert body["synced"]["visuals_updated"] >= 2
    assert body["synced"]["stills_filled"] == 4

    ab = body["asset_bible"]
    assert ab["narrator_voice"] == "zh-CN-YunyangNeural"
    assert ab["visual_style"] == "水墨丹青武侠映画"
    shen = next(c for c in ab["characters"] if c["name"] == "沈砚")
    assert shen["voice"] == "zh-CN-YunxiaNeural"
    assert "青霜短剑" in shen["appearance_prompt"]

    hs = ab["hero_stills"]
    filled_vals = [hs["cover_image"], hs["protagonist_image"], hs["world_image"], hs["highlight_image"]]
    assert all(v is not None for v in filled_vals)
    assert len(set(filled_vals)) == 4
    assert body["stats"]["ppt_slots_filled"] == 4

    # Assign specific still to character reference_image, then clear cover slot
    r_char = client.post(
        f"/api/novels/{novel_id}/asset-bible/assign-still",
        json={
            "rel_path": "storyboards/chapter_001_shot_02.png",
            "target": "character",
            "character_name": "沈砚",
        },
    )
    assert r_char.status_code == 200
    shen2 = next(c for c in r_char.json()["asset_bible"]["characters"] if c["name"] == "沈砚")
    assert shen2["reference_image"] == "storyboards/chapter_001_shot_02.png"

    r_clear = client.post(
        f"/api/novels/{novel_id}/asset-bible/assign-still",
        json={"rel_path": "", "target": "cover"},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["asset_bible"]["hero_stills"]["cover_image"] is None
    assert r_clear.json()["stats"]["ppt_slots_filled"] == 3


# ---------------------------------------------------------------------------
# 4. Audio Drama Workshop Inheritance & Sync-Back
# ---------------------------------------------------------------------------


def test_audio_drama_inherits_and_syncs_back_asset_bible(workspace_client):
    client, _tmp_path, novel_dir, novel_id = workspace_client

    # Before asset_bible.json exists: voice count is 0, not inherited
    r_status0 = client.get(f"/api/novels/{novel_id}/chapters/1/audio-drama")
    assert r_status0.status_code == 200
    assert r_status0.json()["asset_bible_voice_count"] == 0

    # Save asset_bible with custom global voices
    bible = load_or_init_asset_bible(novel_dir)
    bible.narrator_voice = "zh-CN-YunyangNeural"
    for c in bible.characters:
        if c.name == "沈砚":
            c.voice = "zh-CN-YunxiaNeural"
        elif c.name == "苏清禾":
            c.voice = "zh-CN-shaanxi-XiaoniNeural"
    save_asset_bible(novel_dir, bible)

    r_status1 = client.get(f"/api/novels/{novel_id}/chapters/1/audio-drama")
    assert r_status1.status_code == 200
    assert r_status1.json()["asset_bible_voice_count"] == 4  # 旁白 + 3 characters

    # Generate script without custom_cast -> inherits global voices automatically
    r_script = client.post(
        f"/api/novels/{novel_id}/chapters/1/audio-drama/script",
        json={"use_decision_gate": False},
    )
    assert r_script.status_code == 200
    data = r_script.json()
    assert data["inherited_from_asset_bible"] is True
    cast_map = {c["character"]: c["voice"] for c in data["script"]["cast"]}
    assert cast_map["旁白"] == "zh-CN-YunyangNeural"
    assert cast_map["沈砚"] == "zh-CN-YunxiaNeural"
    assert cast_map["苏清禾"] == "zh-CN-shaanxi-XiaoniNeural"

    # Render with edited voice + sync_to_asset_bible=True writes voice back to asset_bible.json
    def _fake_render_audio_drama(script, out_mp3, **kwargs):
        out_mp3.parent.mkdir(parents=True, exist_ok=True)
        _write_sine_wav(out_mp3, duration_sec=0.2)
        return {
            "line_count": len(script.lines),
            "duration_sec": 1.2,
            "size_bytes": out_mp3.stat().st_size,
        }

    with patch("src.api.audio_drama_routes.render_audio_drama", side_effect=_fake_render_audio_drama):
        r_render = client.post(
            f"/api/novels/{novel_id}/chapters/1/audio-drama/render",
            json={
                "custom_cast": {"沈砚": "zh-CN-YunjianNeural", "旁白": "zh-CN-YunxiNeural"},
                "sync_to_asset_bible": True,
            },
        )
    assert r_render.status_code == 200
    assert r_render.json()["synced_to_asset_bible"] is True

    reloaded = load_or_init_asset_bible(novel_dir)
    assert reloaded.narrator_voice == "zh-CN-YunxiNeural"
    shen = next(c for c in reloaded.characters if c.name == "沈砚")
    assert shen.voice == "zh-CN-YunjianNeural"


# ---------------------------------------------------------------------------
# 5. Storyboard Workshop Visual Style, Locked Character & Scene Anchor Inheritance
# ---------------------------------------------------------------------------


def test_storyboard_inherits_locked_anchors_style_and_scenes(workspace_client):
    client, _tmp_path, novel_dir, novel_id = workspace_client

    # Before asset_bible.json exists
    r_sb0 = client.get(f"/api/novels/{novel_id}/chapters/1/storyboard")
    assert r_sb0.status_code == 200
    assert r_sb0.json()["asset_bible_linked"] is False

    # Prepare asset_bible with locked character prompt, reference image, custom style, and matching scene
    ref_img = _make_image(novel_dir / "assets" / "shenyan_ref.png")
    bible = load_or_init_asset_bible(novel_dir)
    bible.visual_style = "敦煌岩彩暗金电影质感"
    for c in bible.characters:
        if c.name == "沈砚":
            c.appearance_prompt = "银纹玄青道袍，右眼角淡泪痣，手持青铜算盘与古剑"
            c.reference_image = to_novel_rel_path(ref_img, novel_dir)
            c.locked = True
    bible.scenes = [
        SceneAssetEntry(
            scene_id="scene_01",
            name="玄霜阁",
            visual_prompt="悬崖古木飞檐阁楼，暴雨青瓦反光与暖黄灯笼",
            mood="冷峻肃杀",
        )
    ]
    save_asset_bible(novel_dir, bible)

    r_sb1 = client.get(f"/api/novels/{novel_id}/chapters/1/storyboard")
    assert r_sb1.status_code == 200
    assert r_sb1.json()["asset_bible_linked"] is True

    # Generate storyboard without explicit style -> inherits visual_style, locked appearance, reference_image & scene anchor
    sb = generate_chapter_storyboard(novel_dir, 1, target_shots=5)
    assert sb.style == "敦煌岩彩暗金电影质感"

    shen_anchor = next(a for a in sb.character_anchors if a.name == "沈砚")
    assert shen_anchor.appearance_prompt == "银纹玄青道袍，右眼角淡泪痣，手持青铜算盘与古剑"
    assert shen_anchor.reference_image == "assets/shenyan_ref.png"

    # Shots containing 沈砚 include locked prompt
    shen_shots = [s for s in sb.shots if "沈砚" in s.characters_in_shot]
    assert shen_shots
    assert all("银纹玄青道袍" in s.visual_prompt for s in shen_shots)

    # Matching scene anchor woven into shots mentioning 玄霜阁
    assert any("悬崖古木飞檐阁楼" in s.visual_prompt for s in sb.shots)

    # Explicit style argument overrides bible.visual_style
    sb_override = generate_chapter_storyboard(novel_dir, 1, target_shots=4, style="赛博朋克霓虹")
    assert sb_override.style == "赛博朋克霓虹"


# ---------------------------------------------------------------------------
# 6. Novel IP Pitch Deck Real Picture Embedding & Zero Path Leakage
# ---------------------------------------------------------------------------


def test_novel_ip_deck_embeds_four_hero_stills_with_zero_path_leakage(workspace_client):
    client, tmp_path, novel_dir, novel_id = workspace_client

    # Create 4 stills of varying aspect ratios (9:16, 1:1, 16:9, 3:4) to verify ImageOps.fit works cleanly
    _make_image(novel_dir / "storyboards" / "chapter_001_shot_01.png", size=(540, 960), color=(30, 50, 120))
    _make_image(novel_dir / "storyboards" / "chapter_001_shot_02.png", size=(600, 600), color=(140, 40, 60))
    _make_image(novel_dir / "assets" / "world_concept.png", size=(960, 540), color=(40, 130, 90))
    _make_image(novel_dir / "storyboards" / "chapter_001_shot_04.png", size=(600, 800), color=(180, 120, 30))

    bible = load_or_init_asset_bible(novel_dir)
    bible.hero_stills.cover_image = "storyboards/chapter_001_shot_01.png"
    bible.hero_stills.protagonist_image = "storyboards/chapter_001_shot_02.png"
    bible.hero_stills.world_image = "assets/world_concept.png"
    bible.hero_stills.highlight_image = "storyboards/chapter_001_shot_04.png"
    save_asset_bible(novel_dir, bible)

    # Generate via REST POST /api/ppt/from-novel
    r_ppt = client.post(
        "/api/ppt/from-novel",
        json={
            "novel_id": novel_id,
            "audience": "头部影视制片方",
            "theme": "modern",
            "use_asset_bible_stills": True,
        },
    )
    assert r_ppt.status_code == 201
    created = r_ppt.json()
    project_id = created["project_id"]

    assert created["visual_assets_count"] == 4
    assert created["attached_stills"] == {
        "cover": "storyboards/chapter_001_shot_01.png",
        "world": "assets/world_concept.png",
        "protagonist": "storyboards/chapter_001_shot_02.png",
        "highlight": "storyboards/chapter_001_shot_04.png",
    }
    assert created["qc_report"]["passed"] is True

    # Verify zero filesystem path leakage in API slides & slides.json
    tmp_root_str = str(tmp_path)
    for sl in created["slides"]:
        assert "_image_path" not in sl
        assert tmp_root_str not in json.dumps(sl, ensure_ascii=False)

    slides_json_path = tmp_path / "ppt" / project_id / "slides.json"
    slides_json_raw = slides_json_path.read_text(encoding="utf-8")
    assert "_image_path" not in slides_json_raw
    assert tmp_root_str not in slides_json_raw

    # Verify GET /api/ppt/{project_id} exposes attached_stills & visual_assets_count
    r_detail = client.get(f"/api/ppt/{project_id}")
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert detail["visual_assets_count"] == 4
    assert detail["attached_stills"]["cover"] == "storyboards/chapter_001_shot_01.png"

    # Open generated .pptx and verify real MSO_SHAPE_TYPE.PICTURE shapes on P1, P4, P5, P8
    pptx_path = tmp_path / "ppt" / project_id / "output.pptx"
    prs = Presentation(str(pptx_path))
    assert len(prs.slides) == 10

    pic_slides = [
        idx + 1
        for idx, slide in enumerate(prs.slides)
        if any(sh.shape_type == MSO_SHAPE_TYPE.PICTURE for sh in slide.shapes)
    ]
    assert pic_slides == [1, 4, 5, 8]

    # When use_asset_bible_stills=False -> 0 embedded pictures
    deck_no_img = generate_novel_ip_deck(
        novel_dir,
        output_workspace=tmp_path,
        use_asset_bible_stills=False,
    )
    assert deck_no_img["visual_assets_count"] == 0
    assert deck_no_img["attached_stills"] == {}
    prs_no_img = Presentation(deck_no_img["pptx_path"])
    assert not any(
        sh.shape_type == MSO_SHAPE_TYPE.PICTURE
        for slide in prs_no_img.slides
        for sh in slide.shapes
    )


def test_resolve_deck_hero_images_protagonist_fallback_and_autopick(tmp_path: Path):
    novel_dir = _create_sample_novel(tmp_path, novel_id="novel_autopick")
    _make_image(novel_dir / "assets" / "protag_ref.png")
    _make_image(novel_dir / "storyboards" / "chapter_001_shot_01.png")
    _make_image(novel_dir / "storyboards" / "chapter_001_shot_02.png")
    _make_image(novel_dir / "storyboards" / "chapter_001_shot_03.png")

    # Set only first character reference_image, leave hero_stills empty
    bible = load_or_init_asset_bible(novel_dir)
    bible.characters[0].reference_image = "assets/protag_ref.png"
    save_asset_bible(novel_dir, bible)

    resolved = resolve_deck_hero_images(novel_dir, auto_pick_if_empty=True)
    assert resolved["protagonist"][1] == "assets/protag_ref.png"
    assert set(resolved.keys()) == {"cover", "protagonist", "world", "highlight"}
    # All 4 slots picked distinct stills
    rel_paths = [rel for _, rel in resolved.values()]
    assert len(set(rel_paths)) == 4
