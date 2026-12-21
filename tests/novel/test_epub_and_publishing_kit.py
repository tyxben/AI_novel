"""v4.2 Publication-Grade EPUB3 Exporter & Platform Publishing / Compliance Toolkit Tests."""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.api import helpers as api_helpers
from src.api.app import app as main_app
from src.novel.services.asset_bible import load_or_init_asset_bible, save_asset_bible
from src.novel.services.epub_exporter import build_novel_epub
from src.novel.services.ip_bundle_exporter import build_ip_delivery_bundle
from src.novel.services.publishing_kit import (
    PLATFORM_LABELS,
    VALID_PROMO_STYLES,
    generate_publishing_packaging,
    render_promo_card_image,
    run_compliance_check,
)
from src.utils.api_keys import get_api_key


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


def _create_sample_novel(
    workspace: Path,
    novel_id: str = "novel_pub_01",
    *,
    with_chapters: bool = True,
    with_special_xml_chars: bool = True,
) -> Path:
    novel_dir = workspace / "novels" / novel_id
    chapters_dir = novel_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "霜刃破晓 & 孤剑行" if with_special_xml_chars else "霜刃破晓",
        "genre": "仙侠",
        "theme": "寒门剑修破除仙盟灵脉垄断，以孤剑重塑天道秩序。",
        "synopsis": "少年林尘携残缺霜剑闯入玄霜城，在暴雨长街与仙盟执事展开生死对决。",
        "author_name": "墨风",
        "tags": ["仙侠", "剑道", "高燃"],
        "protagonist_names": ["林尘"],
        "world_setting": {
            "era": "灵脉枯竭的末法前夜",
            "location": "玄霜城、听雨楼",
            "factions": [
                {"name": "霜剑阁", "description": "隐于北岭雪原的剑修遗脉"},
                {"name": "九霄仙盟", "description": "掌控九州灵脉配额的庞然大物"},
            ],
        },
        "characters": [
            {
                "name": "林尘",
                "gender": "男",
                "age": 22,
                "role": "主角",
                "occupation": "霜剑阁弟子",
                "background": "自幼习剑，守卫霜剑阁最后一条灵脉 <北岭雪脉> & 残剑。",
                "appearance": {"hair": "玄黑高马尾", "weapon": "断霜长剑"},
            },
            {
                "name": "沈璃",
                "gender": "女",
                "age": 20,
                "role": "女主",
                "occupation": "听雨楼情报掌柜",
                "personality": {"traits": ["冷静", "果决"], "speech_style": "简练犀利"},
            },
        ],
        "outline": {
            "main_storyline": {
                "protagonist": "林尘",
                "core_conflict": "寒门剑修对抗仙盟铁律",
                "stakes": "败则霜剑阁百年传承除名",
            },
            "chapters": [
                {"chapter_number": 1, "title": "暴雨入玄霜"},
                {"chapter_number": 2, "title": "听雨楼密约"},
                {"chapter_number": 3, "title": "断云谷劫舟"},
            ],
        },
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if with_chapters:
        ch1_text = (
            "暴雨倾盆而下，玄霜城青石长街寒雾翻涌。\n\n"
            "林尘握紧腰间断霜长剑，缓步踏上听雨楼石阶，剑鞘刻着 <霜刃> & \"破晓\" 二字。\n\n"
            "沈璃推开朱漆木窗，冷声道：“九霄仙盟今晚在此设伏，你明知是杀局，为何还要只身前来？”\n\n"
            "林尘抬头望向屋檐雷光，淡然道：“地契在他们手里，我若不来，霜剑阁明日便会封山！”"
        )
        (chapters_dir / "chapter_001.json").write_text(
            json.dumps(
                {"chapter_number": 1, "title": "暴雨入玄霜", "full_text": ch1_text},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        ch2_text = (
            "烛火在案几上轻轻摇曳，听雨楼内一片寂静。\n\n"
            "沈璃将一枚青铜密印推到林尘面前，低声道：“三更时分，仙盟押运灵石的飞舟会经过断云谷。”\n\n"
            "林尘收起密印，指尖抚过剑锋，眼中寒光一闪：“那就请他们把欠下的账，今夜一并还清。”"
        )
        (chapters_dir / "chapter_002.json").write_text(
            json.dumps(
                {"chapter_number": 2, "title": "听雨楼密约", "full_text": ch2_text},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    return novel_dir


def _seed_cover_still(novel_dir: Path, color: tuple[int, int, int] = (210, 65, 35)) -> Path:
    stills_dir = novel_dir / "assets"
    stills_dir.mkdir(parents=True, exist_ok=True)
    cover_file = stills_dir / "hero_cover.png"
    Image.new("RGB", (900, 1200), color=color).save(cover_file, format="PNG")
    bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    bible.hero_stills.cover_image = "assets/hero_cover.png"
    save_asset_bible(novel_dir, bible)
    return cover_file


@pytest.fixture()
def workspace_env(tmp_path: Path):
    prev_ws = api_helpers.get_workspace()
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    api_helpers.set_workspace(str(ws))
    try:
        yield ws
    finally:
        api_helpers.set_workspace(prev_ws)


# ---------------------------------------------------------------------------
# 1. Pure-Python EPUB 3.0 Spec Verification
# ---------------------------------------------------------------------------


def test_epub3_spec_compliance_and_xml_escaping(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, "novel_epub_spec", with_special_xml_chars=True)

    res = build_novel_epub(novel_dir, author="墨风居士", include_characters=True)
    epub_path = Path(res["epub_path"])
    assert epub_path.is_file()
    assert res["filename"] == "novel_epub_spec.epub"
    assert res["display_filename"].endswith(".epub")
    assert res["size_bytes"] > 1000
    assert res["chapter_count"] == 2
    assert res["total_words"] > 80
    assert res["has_cover_image"] is False
    assert res["included_characters"] is True

    with zipfile.ZipFile(epub_path, "r") as zf:
        names = zf.namelist()

        # 1) mimetype MUST be the very first entry, uncompressed, exact bytes
        assert names[0] == "mimetype"
        mt_info = zf.getinfo("mimetype")
        assert mt_info.compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"

        # 2) All required EPUB3 + EPUB2 NCX files exist
        required = {
            "META-INF/container.xml",
            "OEBPS/content.opf",
            "OEBPS/styles.css",
            "OEBPS/nav.xhtml",
            "OEBPS/toc.ncx",
            "OEBPS/images/cover.jpg",
            "OEBPS/cover.xhtml",
            "OEBPS/title_page.xhtml",
            "OEBPS/characters.xhtml",
            "OEBPS/ch_001.xhtml",
            "OEBPS/ch_002.xhtml",
        }
        assert required.issubset(set(names))

        # 3) All XML / XHTML entries parse strictly via ElementTree
        xml_entries = [
            "META-INF/container.xml",
            "OEBPS/content.opf",
            "OEBPS/nav.xhtml",
            "OEBPS/toc.ncx",
            "OEBPS/cover.xhtml",
            "OEBPS/title_page.xhtml",
            "OEBPS/characters.xhtml",
            "OEBPS/ch_001.xhtml",
            "OEBPS/ch_002.xhtml",
        ]
        parsed: dict[str, ET.Element] = {}
        for entry in xml_entries:
            parsed[entry] = ET.fromstring(zf.read(entry).decode("utf-8"))

        # Check OPF version="3.0" & key metadata/properties
        opf_root = parsed["OEBPS/content.opf"]
        assert opf_root.attrib.get("version") == "3.0"
        opf_text = zf.read("OEBPS/content.opf").decode("utf-8")
        assert "zh-CN" in opf_text
        assert 'properties="cover-image"' in opf_text
        assert 'properties="nav"' in opf_text
        assert 'name="cover" content="cover-image"' in opf_text
        assert 'toc="ncx"' in opf_text
        assert "墨风居士" in opf_text

        # Check escaped book title, character archive, and chapter prose (<>& escaped)
        title_xhtml = zf.read("OEBPS/title_page.xhtml").decode("utf-8")
        assert "霜刃破晓 &amp; 孤剑行" in title_xhtml
        assert "墨风居士" in title_xhtml

        chars_xhtml = zf.read("OEBPS/characters.xhtml").decode("utf-8")
        assert "林尘" in chars_xhtml
        assert "沈璃" in chars_xhtml
        assert "&lt;北岭雪脉&gt; &amp; 残剑" in chars_xhtml

        ch1_xhtml = zf.read("OEBPS/ch_001.xhtml").decode("utf-8")
        assert "暴雨入玄霜" in ch1_xhtml
        assert "&lt;霜刃&gt; &amp;" in ch1_xhtml

        # Verify cover.jpg is a valid 1200x1600 JPEG
        with Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as cover_img:
            assert cover_img.format == "JPEG"
            assert cover_img.size == (1200, 1600)


def test_epub3_embeds_custom_asset_bible_cover_and_optional_characters(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, "novel_epub_cover", with_special_xml_chars=False)
    _seed_cover_still(novel_dir, color=(215, 55, 35))

    res = build_novel_epub(novel_dir, include_characters=False)
    assert res["has_cover_image"] is True
    assert res["included_characters"] is False

    with zipfile.ZipFile(res["epub_path"], "r") as zf:
        names = set(zf.namelist())
        assert "OEBPS/characters.xhtml" not in names
        with Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as img:
            assert img.size == (1200, 1600)
            # Upper region (outside bottom gradient scrim) should reflect warm crimson hero still
            r, g, b = img.getpixel((600, 300))
            assert r > 170 and r > g + 80 and r > b + 80


def test_epub3_error_cases(tmp_path: Path):
    ws = tmp_path / "workspace"
    missing_dir = ws / "novels" / "does_not_exist"
    missing_dir.mkdir(parents=True, exist_ok=True)
    with pytest.raises(FileNotFoundError):
        build_novel_epub(missing_dir)

    empty_novel = _create_sample_novel(ws, "novel_empty_ch", with_chapters=False)
    with pytest.raises(ValueError):
        build_novel_epub(empty_novel)


# ---------------------------------------------------------------------------
# 2. IP Delivery Bundle EPUB Integration
# ---------------------------------------------------------------------------


def test_ip_delivery_bundle_includes_epub3(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, "novel_bundle_epub", with_special_xml_chars=False)

    bundle_path, manifest = build_ip_delivery_bundle(
        novel_dir,
        ws,
        include_novel=True,
        include_audio_drama=False,
        include_storyboards=False,
        include_ppt=False,
        auto_generate_ppt=False,
    )
    assert bundle_path.is_file()
    assert manifest["sections"]["novel"]["file_count"] == 3  # .txt + .md + .epub

    with zipfile.ZipFile(bundle_path, "r") as zf:
        epub_entries = [n for n in zf.namelist() if n.startswith("01_novel/") and n.endswith(".epub")]
        assert epub_entries == ["01_novel/霜刃破晓.epub"]
        epub_bytes = zf.read(epub_entries[0])

    # Confirm the embedded EPUB itself is spec-compliant
    with zipfile.ZipFile(io.BytesIO(epub_bytes), "r") as ezf:
        assert ezf.namelist()[0] == "mimetype"
        assert ezf.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert ezf.read("mimetype") == b"application/epub+zip"


# ---------------------------------------------------------------------------
# 3. Compliance Check Toolkit
# ---------------------------------------------------------------------------


def test_compliance_check_clean_and_flagged_prose(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, "novel_comp_01", with_special_xml_chars=False)

    # Normal xianxia prose (contains 剑, 杀局, 封山, etc.) must pass cleanly with zero false positives
    clean_report = run_compliance_check(novel_dir)
    assert clean_report["novel_id"] == "novel_comp_01"
    assert clean_report["passed"] is True
    assert clean_report["compliance_score"] == 100.0
    assert clean_report["total_chapters_scanned"] == 2
    assert clean_report["high_count"] == 0
    assert clean_report["medium_count"] == 0
    assert clean_report["low_count"] == 0
    assert clean_report["findings"] == []

    # Add chapter 3 with built-in high + medium + low + custom forbidden word
    ch3_text = (
        "黑衣人在暗巷中发出威胁，竟宣称要加微信联系，还提及一夜情与血肉横飞的旧事，"
        "并在纸条末尾写下禁用暗语黑莲教主。"
    )
    (novel_dir / "chapters" / "chapter_003.json").write_text(
        json.dumps({"chapter_number": 3, "title": "暗巷风波", "full_text": ch3_text}, ensure_ascii=False),
        encoding="utf-8",
    )

    report = run_compliance_check(novel_dir, custom_words=["黑莲教主"])
    assert report["passed"] is False
    assert report["total_chapters_scanned"] == 3
    assert report["high_count"] == 2  # 加微信 + 黑莲教主
    assert report["medium_count"] == 1  # 血肉横飞
    assert report["low_count"] == 1  # 一夜情
    expected_score = round(100.0 - 2 * 12.0 - 1 * 4.0 - 1 * 1.5, 1)
    assert report["compliance_score"] == expected_score
    assert report["category_counts"]["违禁广告引流"] == 1
    assert report["category_counts"]["自定义禁用词"] == 1
    assert report["category_counts"]["血腥暴力"] == 1
    assert report["category_counts"]["低俗擦边"] == 1
    assert all(f["snippet"] and f["suggestion"] for f in report["findings"])

    # Scanning only chapters [1, 2] stays clean
    subset_report = run_compliance_check(novel_dir, chapters=[1, 2], custom_words=["黑莲教主"])
    assert subset_report["passed"] is True
    assert subset_report["total_chapters_scanned"] == 2


# ---------------------------------------------------------------------------
# 4. Platform Publishing Packaging (Offline + Fake LLM)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform", list(PLATFORM_LABELS.keys()))
def test_publishing_packaging_all_platforms_offline(tmp_path: Path, platform: str):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, f"novel_pkg_{platform}", with_special_xml_chars=False)

    with patch("src.novel.services.publishing_kit._has_configured_cloud_llm_key", return_value=False):
        pkg = generate_publishing_packaging(novel_dir, platform=platform)

    assert pkg["novel_id"] == f"novel_pkg_{platform}"
    assert pkg["platform"] == platform
    assert pkg["platform_label"] == PLATFORM_LABELS[platform]
    assert pkg["generation_mode"] == "offline_rule"
    assert len(pkg["title_candidates"]) == 3
    assert len(pkg["blurbs"]) == 2
    assert pkg["blurbs"][0]["style"] == "短爆款吸睛版"
    assert pkg["blurbs"][1]["style"] == "深度质感推荐版"
    assert len(pkg["chapter_title_upgrades"]) == 2
    assert len(pkg["promo_posts"]) >= 2

    # Verify genuinely tailored Chinese copy referencing actual book details
    combined = json.dumps(pkg, ensure_ascii=False)
    assert "霜刃破晓" in combined
    assert "林尘" in combined
    assert "暴雨入玄霜" in combined


def test_publishing_packaging_fake_llm_and_invalid_platform(tmp_path: Path):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, "novel_pkg_llm", with_special_xml_chars=False)

    class _FakeLLM:
        def chat(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
            payload = {
                "title_candidates": [
                    {"title": "霜刃破晓：开局孤剑斩仙盟", "hook_angle": "强冲突直给", "score_hint": "S级"},
                    {"title": "寒门剑修林尘的逆天改命", "hook_angle": "逆袭人设", "score_hint": "A+级"},
                    {"title": "暴雨玄霜夜，一剑压九州", "hook_angle": "画面感钩子", "score_hint": "A级"},
                ],
                "blurbs": [
                    {"style": "短爆款吸睛版", "content": "林尘持霜剑破玄霜城，一剑掀翻九霄仙盟！"},
                    {"style": "深度质感推荐版", "content": "灵脉枯竭之夜，寒门剑修以残剑问天道。"},
                ],
                "chapter_title_upgrades": [
                    {"chapter_number": 1, "original_title": "暴雨入玄霜", "suggested_titles": ["暴雨玄霜，孤剑闯死局", "开局设伏！林尘踏雨入玄霜"]},
                ],
                "promo_posts": [
                    {
                        "platform": "番茄推文",
                        "headline": "《霜刃破晓》前三章杀疯了",
                        "body": "林尘开局硬刚九霄仙盟，节奏太炸裂！",
                        "hashtags": ["#霜刃破晓", "#仙侠高燃"],
                    }
                ],
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

    pkg = generate_publishing_packaging(novel_dir, platform="tomato", llm_client=_FakeLLM())
    assert pkg["generation_mode"] == "llm"
    assert pkg["title_candidates"][0]["title"] == "霜刃破晓：开局孤剑斩仙盟"

    with pytest.raises(ValueError):
        generate_publishing_packaging(novel_dir, platform="unknown_platform")


# ---------------------------------------------------------------------------
# 5. 1080x1440 Promo Card PNG Rendering
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("style", list(VALID_PROMO_STYLES))
def test_render_promo_card_without_and_with_hero_still(tmp_path: Path, style: str):
    ws = tmp_path / "workspace"
    novel_dir = _create_sample_novel(ws, f"novel_card_{style}", with_special_xml_chars=False)

    # Without hero still (gradient backdrop)
    card_grad = render_promo_card_image(
        novel_dir,
        platform="xiaohongshu",
        headline="熬夜追平的仙侠黑马",
        quote="地契在他们手里，我若不来，霜剑阁明日便会封山！",
        style=style,
    )
    assert card_grad["width"] == 1080
    assert card_grad["height"] == 1440
    assert card_grad["used_hero_still"] is False
    assert card_grad["style"] == style
    assert card_grad["url"] == f"/api/novels/novel_card_{style}/publish/promo-card/{card_grad['filename']}"
    out_file = novel_dir / card_grad["rel_path"]
    assert out_file.is_file()
    with Image.open(out_file) as im:
        assert im.format == "PNG"
        assert im.size == (1080, 1440)

    # With Asset Bible hero still
    _seed_cover_still(novel_dir, color=(40, 185, 195))
    card_still = render_promo_card_image(novel_dir, platform="xiaohongshu", style=style)
    assert card_still["used_hero_still"] is True
    with Image.open(novel_dir / card_still["rel_path"]) as im2:
        assert im2.format == "PNG"
        assert im2.size == (1080, 1440)
        r, g, b = im2.getpixel((540, 260))
        assert g > 120 and b > 120

    with pytest.raises(ValueError):
        render_promo_card_image(novel_dir, style="neon_invalid")


# ---------------------------------------------------------------------------
# 6. Full FastAPI TestClient Lifecycle, Router Mount & Security Checks
# ---------------------------------------------------------------------------


def test_publishing_api_lifecycle_and_security(workspace_env: Path):
    ws = workspace_env
    novel_id = "novel_api_pub_01"
    novel_dir = _create_sample_novel(ws, novel_id, with_special_xml_chars=False)

    # Verify router is mounted directly on main FastAPI app (src.api.app.app)
    mounted_paths = set(main_app.openapi()["paths"].keys())
    assert "/api/novels/{novel_id}/publish/epub" in mounted_paths
    assert "/api/novels/{novel_id}/publish/epub/download" in mounted_paths
    assert "/api/novels/{novel_id}/publish/compliance-check" in mounted_paths
    assert "/api/novels/{novel_id}/publish/packaging" in mounted_paths
    assert "/api/novels/{novel_id}/publish/promo-card" in mounted_paths
    assert "/api/novels/{novel_id}/publish/promo-card/{filename}" in mounted_paths

    client = TestClient(main_app)

    # 1) EPUB download returns 404 before build
    resp_404 = client.get(f"/api/novels/{novel_id}/publish/epub/download")
    assert resp_404.status_code == 404

    # 2) Build EPUB & confirm ZERO host filesystem path leakage
    resp_epub = client.post(
        f"/api/novels/{novel_id}/publish/epub",
        json={"author": "墨风", "include_characters": True},
    )
    assert resp_epub.status_code == 200
    epub_body = resp_epub.json()
    assert epub_body["status"] == "ok"
    assert epub_body["download_url"] == f"/api/novels/{novel_id}/publish/epub/download"
    assert "epub_path" not in epub_body
    assert str(ws) not in json.dumps(epub_body, ensure_ascii=False)
    assert epub_body["chapter_count"] == 2

    # 3) Download EPUB
    resp_dl = client.get(epub_body["download_url"])
    assert resp_dl.status_code == 200
    assert resp_dl.headers["content-type"] == "application/epub+zip"
    with zipfile.ZipFile(io.BytesIO(resp_dl.content), "r") as zf:
        assert zf.namelist()[0] == "mimetype"
        assert zf.read("mimetype") == b"application/epub+zip"

    # 4) Compliance check
    resp_comp = client.post(
        f"/api/novels/{novel_id}/publish/compliance-check",
        json={"custom_words": ["断霜长剑"]},
    )
    assert resp_comp.status_code == 200
    comp_report = resp_comp.json()["report"]
    assert comp_report["passed"] is False
    assert comp_report["high_count"] == 1
    assert comp_report["findings"][0]["category"] == "自定义禁用词"

    # 5) Packaging + X-Api-Keys forwarding cleanly via thread-local overlay (no os.environ leak)
    observed_key: list[str | None] = []
    orig_generate = generate_publishing_packaging

    def _spy_packaging(nd: Path, *, platform: str = "tomato", llm_client: Any = None):
        observed_key.append(get_api_key("DEEPSEEK_API_KEY"))
        with patch("src.novel.services.publishing_kit._has_configured_cloud_llm_key", return_value=False):
            return orig_generate(nd, platform=platform, llm_client=llm_client)

    prev_env_key = os.environ.get("DEEPSEEK_API_KEY")
    with patch("src.api.publishing_routes.generate_publishing_packaging", side_effect=_spy_packaging):
        resp_pkg = client.post(
            f"/api/novels/{novel_id}/publish/packaging",
            json={"platform": "qidian"},
            headers={"X-Api-Keys": json.dumps({"DEEPSEEK_API_KEY": "sk-test-thread-only"})},
        )
    assert resp_pkg.status_code == 200
    assert resp_pkg.json()["packaging"]["platform"] == "qidian"
    assert observed_key == ["sk-test-thread-only"]
    assert os.environ.get("DEEPSEEK_API_KEY") == prev_env_key

    # 6) Promo card render & serve
    resp_card = client.post(
        f"/api/novels/{novel_id}/publish/promo-card",
        json={"platform": "xiaohongshu", "style": "jade_mist", "headline": "高燃仙侠新书"},
    )
    assert resp_card.status_code == 200
    card = resp_card.json()["card"]
    assert card["width"] == 1080 and card["height"] == 1440

    resp_img = client.get(card["url"])
    assert resp_img.status_code == 200
    assert resp_img.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(resp_img.content)) as im:
        assert im.size == (1080, 1440)

    # 7) Security: Path traversal & bad extension rejections -> HTTP 400
    assert client.post("/api/novels/bad..id/publish/epub").status_code == 400
    assert client.get("/api/novels/bad..id/publish/epub/download").status_code == 400
    assert client.post("/api/novels/bad..id/publish/compliance-check").status_code == 400
    assert client.post("/api/novels/bad..id/publish/packaging").status_code == 400
    assert client.post("/api/novels/bad..id/publish/promo-card").status_code == 400
    assert client.get(f"/api/novels/{novel_id}/publish/promo-card/..secret.png").status_code == 400
    assert client.get(f"/api/novels/{novel_id}/publish/promo-card/evil.txt").status_code == 400
    assert client.get(f"/api/novels/{novel_id}/publish/promo-card/..%5Cnovel.json").status_code == 400
    assert client.get(f"/api/novels/{novel_id}/publish/promo-card/..%2Fnovel.json").status_code in (400, 404)
    assert client.get(f"/api/novels/{novel_id}/publish/promo-card/missing_card.png").status_code == 404

    # Direct handler check for slash traversal payload
    from fastapi import HTTPException
    from src.api.publishing_routes import get_promo_card_image

    with pytest.raises(HTTPException) as exc_info:
        get_promo_card_image(novel_id, "../novel.json")
    assert exc_info.value.status_code == 400

    # Symlink escape inside exports/ rejected with 400
    secret_png = ws / "outside_secret.png"
    Image.new("RGB", (64, 64), color=(255, 0, 0)).save(secret_png, format="PNG")
    (novel_dir / "exports" / "symlink_escape.png").symlink_to(secret_png)
    assert client.get(f"/api/novels/{novel_id}/publish/promo-card/symlink_escape.png").status_code == 400
