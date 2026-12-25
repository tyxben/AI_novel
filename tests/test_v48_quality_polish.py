"""Regression tests for v4.8 live-artifact output quality polish:

1. Offline character portrait PNG metadata (`ai_novel_card_type=offline_portrait`),
   legacy offline-card detection, hero-still exclusion, bottom scrim opacity by y=635,
   Pillow emoji sanitization (preserving social-media packaging emojis), and kinsoku wrapping.
2. Storyboard offline card Chinese kinsoku line wrapping & `_clean_card_scene_text`
   prompt-boilerplate stripping.
3. Volume Health Audit per-category capped scoring (eliminating uncapped double deduction
   on AI flavor spikes while keeping deceased resurrection heavy) and normalized debt dedup.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from src.novel.services.asset_bible import (
    CharacterAssetEntry,
    load_or_init_asset_bible,
    save_asset_bible,
)
from src.novel.services.character_portrait import (
    _render_offline_portrait_card,
    generate_character_portrait,
)
from src.novel.services.publishing_kit import (
    _NO_LINE_END_PUNCT as PUB_NO_LINE_END_PUNCT,
)
from src.novel.services.publishing_kit import (
    _NO_LINE_START_PUNCT as PUB_NO_LINE_START_PUNCT,
)
from src.novel.services.publishing_kit import (
    _PROMO_PALETTES,
    _find_promo_hero_still,
    _is_offline_placeholder_card,
    _load_cjk_font as pub_load_font,
    _sanitize_pillow_text,
    _wrap_text_lines as pub_wrap_text_lines,
    generate_publishing_packaging,
    render_promo_card_image,
)
from src.novel.services.volume_health_audit import (
    _aggregate_unfulfilled_debts,
    run_volume_health_audit,
)
from src.video.novel_to_storyboard import StoryboardShot
from src.video.storyboard_renderer import (
    _NO_LINE_START_PUNCT as SB_NO_LINE_START_PUNCT,
    _clean_card_scene_text,
    _load_cjk_font as sb_load_font,
    _render_placeholder_card,
    _wrap_srt_text,
    _wrap_text_lines as sb_wrap_text_lines,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_novel_dir(tmp_path: Path, novel_id: str = "novel_v48_demo") -> Path:
    novel_dir = tmp_path / "novels" / novel_id
    (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)
    novel_data = {
        "novel_id": novel_id,
        "title": "青萍旧账",
        "genre": "仙侠权谋",
        "theme": "寒门账房以旧契破仙盟垄断",
        "synopsis": "沈砚执残缺算盘查封三垣票号，以一纸旧契撬动九州灵脉。",
        "author_name": "墨笔",
        "tags": ["仙侠", "权谋", "智斗"],
        "characters": [
            {
                "name": "沈砚",
                "role": "主角",
                "status": "alive",
                "appearance": {"hair": "旧青玉簪束发", "clothing_style": "青灰窄袖道袍"},
            },
            {
                "name": "苏晚照",
                "role": "女主",
                "status": "alive",
            },
        ],
        "outline": {"chapters": [{"chapter_number": 1, "title": "查封法旨"}]},
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    ch1 = (
        "辰初，钟声未歇，查封法旨已悬上青萍宗山门。\n\n"
        "沈砚推开账房木门，冷声道：“三垣票号的本息清单少算了三成复利，谁准你们封山？”"
    )
    (novel_dir / "chapters" / "chapter_001.json").write_text(
        json.dumps({"chapter_number": 1, "title": "查封法旨", "full_text": ch1}, ensure_ascii=False),
        encoding="utf-8",
    )
    return novel_dir


def _write_chapter(novel_dir: Path, num: int, title: str, text: str) -> None:
    ch_dir = novel_dir / "chapters"
    ch_dir.mkdir(parents=True, exist_ok=True)
    (ch_dir / f"chapter_{num:03d}.txt").write_text(text, encoding="utf-8")
    (ch_dir / f"chapter_{num:03d}.json").write_text(
        json.dumps({"chapter_number": num, "title": title, "full_text": text}, ensure_ascii=False),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# 1. Portrait Metadata, Offline Detection, Promo Card Scrim & Emoji Hygiene
# ---------------------------------------------------------------------------


def test_offline_portrait_png_metadata_and_promo_hero_skip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for env_name in ("SILICONFLOW_API_KEY", "DASHSCOPE_API_KEY", "TOGETHER_API_KEY"):
        monkeypatch.delenv(env_name, raising=False)

    novel_dir = _make_novel_dir(tmp_path, "novel_v48_portrait")
    with patch("src.config_manager.load_config", return_value={"imagegen": {"backend": "siliconflow"}}):
        res = generate_character_portrait(
            novel_dir,
            "沈砚",
            use_decision_gate=False,
            allow_offline_card=True,
        )

    assert res["generation_mode"] == "offline_card"
    portrait_path = novel_dir / res["rel_path"]
    assert portrait_path.is_file()

    # 1) PNG metadata chunk must survive _atomic_copy_as_png
    with Image.open(portrait_path) as im:
        assert im.info.get("ai_novel_card_type") == "offline_portrait"
    assert _is_offline_placeholder_card(portrait_path) is True

    # 2) Legacy offline portrait card (same pixels, stripped of PNG metadata) is STILL detected
    legacy_path = novel_dir / "assets" / "portrait_char_legacy01.png"
    with Image.open(portrait_path) as im:
        im.convert("RGB").save(legacy_path, format="PNG")
    with Image.open(legacy_path) as leg_im:
        assert "ai_novel_card_type" not in leg_im.info
    assert _is_offline_placeholder_card(legacy_path) is True

    # 3) Real AI-generated artwork (even 768x1024 named portrait_*.png) must NEVER false-positive
    real_ai_path = tmp_path / "portrait_char_realai01.png"
    Image.new("RGB", (768, 1024), color=(140, 88, 62)).save(real_ai_path, format="PNG")
    assert _is_offline_placeholder_card(real_ai_path) is False

    # 4) When only offline portrait cards exist in novel_dir/assets, _find_promo_hero_still skips them
    assert _find_promo_hero_still(novel_dir) is None
    card = render_promo_card_image(novel_dir, platform="xiaohongshu", style="ink_gold")
    assert card["used_hero_still"] is False
    assert (novel_dir / card["rel_path"]).is_file()


def test_promo_card_real_hero_still_scrim_fully_opaque_by_y635(tmp_path: Path) -> None:
    novel_dir = _make_novel_dir(tmp_path, "novel_v48_scrim")
    still_path = novel_dir / "assets" / "hero_real_art.png"
    still_path.parent.mkdir(parents=True, exist_ok=True)
    # Bright vivid crimson hero art makes any bleed-through immediately measurable
    Image.new("RGB", (900, 1200), color=(235, 35, 35)).save(still_path, format="PNG")

    bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
    bible.hero_stills.cover_image = "assets/hero_real_art.png"
    save_asset_bible(novel_dir, bible)

    card = render_promo_card_image(novel_dir, platform="xiaohongshu", style="ink_gold")
    assert card["used_hero_still"] is True

    scrim_rgb = _PROMO_PALETTES["ink_gold"]["scrim_rgb"]
    with Image.open(novel_dir / card["rel_path"]) as im:
        # Upper art region remains vivid red
        top_px = im.getpixel((540, 240))
        assert top_px[0] > 180 and top_px[1] < 80

        # By y=635 and y=650 (strictly above cur_y=665 title block), scrim must be 100% opaque scrim_rgb
        for check_y in (635, 650):
            px = im.getpixel((540, check_y))
            assert px == scrim_rgb, f"Expected full scrim {scrim_rgb} at y={check_y}, got {px}"


def test_sanitize_pillow_text_strips_emojis_while_packaging_keeps_them(tmp_path: Path) -> None:
    raw = "🔥✨熬夜追平《青萍旧账》📖！第1章高能反杀😭👇\ufe0f\u200d ⏳☀️— “绝境翻盘”"
    cleaned = _sanitize_pillow_text(raw)
    assert "🔥" not in cleaned
    assert "✨" not in cleaned
    assert "📖" not in cleaned
    assert "😭" not in cleaned
    assert "👇" not in cleaned
    assert "⏳" not in cleaned
    assert "☀" not in cleaned
    assert "\ufe0f" not in cleaned
    assert "\u200d" not in cleaned
    assert "熬夜追平《青萍旧账》！第1章高能反杀" in cleaned
    assert "“绝境翻盘”" in cleaned
    assert "  " not in cleaned

    # Social-media packaging copy MUST still keep its expressive emojis
    novel_dir = _make_novel_dir(tmp_path, "novel_v48_emoji")
    with patch("src.novel.services.publishing_kit._has_configured_cloud_llm_key", return_value=False):
        pkg = generate_publishing_packaging(novel_dir, platform="xiaohongshu")
    combined_posts = json.dumps(pkg["promo_posts"], ensure_ascii=False)
    assert "🔥" in combined_posts or "✨" in combined_posts or "📖" in combined_posts

    # Promo card rendering with emoji-laden inputs succeeds cleanly
    card = render_promo_card_image(
        novel_dir,
        platform="xiaohongshu",
        headline="🔥熬夜炫完《青萍旧账》！开局直接封神✨",
        quote="📖“三垣票号的查封法旨，今夜由我亲手撕碎！”🔥",
        style="crimson_noir",
    )
    assert (novel_dir / card["rel_path"]).is_file()


def test_promo_card_chinese_kinsoku_wrapping() -> None:
    canvas = Image.new("RGBA", (1080, 1440), (11, 15, 28, 255))
    draw = ImageDraw.Draw(canvas)
    font = pub_load_font(36)
    sample = (
        "“青萍宗外门账房？”顾长庚展开债权清单，冷声道：“你拦的是三垣票号法旨，"
        "十二时辰之内若拿不出真凭实据，全宗灵脉即刻封存！”"
    )
    for max_w in range(240, 860, 29):
        lines = pub_wrap_text_lines(draw, sample, font, max_width=max_w, max_lines=6)
        assert lines
        for idx, line in enumerate(lines):
            if idx > 0:
                assert line[0] not in PUB_NO_LINE_START_PUNCT, (
                    f"Orphan leading punct {line[0]!r} at width={max_w}: {lines}"
                )
            if idx < len(lines) - 1:
                assert line[-1] not in PUB_NO_LINE_END_PUNCT, (
                    f"Dangling opening punct {line[-1]!r} at width={max_w}: {lines}"
                )


# ---------------------------------------------------------------------------
# 2. Storyboard Card Chinese Kinsoku & Scene Text Cleaning
# ---------------------------------------------------------------------------


def test_storyboard_kinsoku_wrapping_no_orphan_leading_punctuation() -> None:
    canvas = Image.new("RGB", (720, 1280), (12, 18, 38))
    draw = ImageDraw.Draw(canvas)
    font = sb_load_font(28)
    samples = [
        "辰初，钟声未歇，查封法旨已悬上青萍宗山门。沈砚没有松手，掌心旧茧被磨得发疼！",
        "“你以为我怕你开门？”姜无咎站在库门投下的阴影里，声音温和得像在问一件早已议定的小事。",
        "（秘卷残页）上面只剩三行朱砂批注：第一条、账清则人清；第二条、债未结不可封山！",
    ]
    for text in samples:
        for max_w in range(200, 620, 19):
            lines = sb_wrap_text_lines(draw, text, font, max_width=max_w, max_lines=8)
            assert lines
            for idx, line in enumerate(lines):
                if idx > 0:
                    assert line[0] not in SB_NO_LINE_START_PUNCT, (
                        f"Storyboard line started with forbidden punct {line[0]!r} at w={max_w}: {lines}"
                    )

    # Also verify SRT wrapper avoids orphan leading punctuation
    for line_len in (10, 12, 14, 15, 16):
        srt = _wrap_srt_text(samples[0], line_len=line_len, max_lines=4)
        srt_lines = srt.splitlines()
        for idx, sl in enumerate(srt_lines):
            if idx > 0 and sl:
                assert sl[0] not in SB_NO_LINE_START_PUNCT, (
                    f"SRT line started with forbidden punct {sl[0]!r}: {srt_lines}"
                )


def test_clean_card_scene_text_strips_prompt_boilerplate_and_renders(tmp_path: Path) -> None:
    raw_vp = (
        "国风仙侠电影感，特写，细腻光影层次，竖屏9:16构图，"
        "画面表现：“青萍宗外门账房？”顾长庚展开债权清单，“你拦的是三垣票号法旨。”，"
        "角色定妆：顾长庚（男性，37岁，身高183cm，体型修长，发型黑发以旧铜簪束起）"
    )
    cleaned = _clean_card_scene_text(raw_vp, narration="备用旁白")
    assert "角色定妆" not in cleaned
    assert "竖屏9:16构图" not in cleaned
    assert "细腻光影层次" not in cleaned
    assert "国风仙侠电影感" not in cleaned
    assert "画面表现" not in cleaned
    assert "顾长庚展开债权清单" in cleaned

    # Opening-shot boilerplate without character anchor
    opening_vp = "国风仙侠电影感，远景横移，开篇定场氛围，电影级光影与景深，画面表现：辰初，钟声未歇，查封法旨已悬上青萍宗山门。"
    cleaned_open = _clean_card_scene_text(opening_vp, narration="")
    assert cleaned_open == "辰初，钟声未歇，查封法旨已悬上青萍宗山门。"

    # Pure boilerplate falls back cleanly to narration
    boilerplate_only = "国风仙侠电影感，特写，竖屏9:16构图，电影级光影与景深，角色定妆：沈砚（黑发青袍）"
    assert _clean_card_scene_text(boilerplate_only, narration="沈砚抬手按住剑柄。") == "沈砚抬手按住剑柄。"

    # End-to-end card rendering still outputs valid RGB PNG
    shot = StoryboardShot(
        shot_id=2,
        narration="“青萍宗外门账房？”顾长庚展开债权清单，“你拦的是三垣票号法旨。”",
        visual_prompt=raw_vp,
        camera="特写",
        characters_in_shot=["顾长庚"],
        asset_mode="static_ken_burns",
    )
    out_png = tmp_path / "shot_clean.png"
    _render_placeholder_card(shot, out_png, resolution=(720, 1280))
    assert out_png.is_file()
    with Image.open(out_png) as im:
        assert im.size == (720, 1280)


# ---------------------------------------------------------------------------
# 3. Volume Health Audit Calibrated Scoring & Debt Deduplication
# ---------------------------------------------------------------------------


def test_volume_health_audit_ai_spike_cap_vs_deceased_resurrection(tmp_path: Path) -> None:
    strong_action = (
        "“把账簿交出来，否则今晚让你血溅山门！”刀锋破空劈落，冷光映在沈砚骤然收缩的瞳孔里。"
        "他反手拔剑格挡，铁器交击炸开一串火星，顺势逼退刺客！苏晚照纵身跃下屋檐，厉声喝道："
        "“三垣票号的伏兵已经包围山谷！”就在此时，暗巷深处突然传来急促警报——究竟是谁泄了密？"
    )
    # 5+ AI minimalist tics combined with strong action & cliffhanger hook
    ai_spiky_action = (
        strong_action
        + "\n\n这不是偶然，而是设局。\n"
        + "没有退路，只有死战。\n"
        + "并非巧合，反倒是蓄谋。\n"
        + "他不后退，只拔剑。\n"
        + "未见援军，却有杀意。"
    )

    # 1) 15-chapter novel with 6 ai_flavor_spike chapters, NO resurrections
    good_dir = tmp_path / "novel_six_ai_spikes"
    good_dir.mkdir()
    (good_dir / "novel.json").write_text(
        json.dumps(
            {
                "novel_id": "novel_six_ai_spikes",
                "title": "青萍旧账",
                "characters": [
                    {"name": "沈砚", "role": "protagonist", "status": "alive"},
                    {"name": "苏晚照", "role": "supporting", "status": "alive"},
                    {"name": "赵虎", "role": "villain", "status": "deceased", "death_chapter": 2},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    spike_chapters = {1, 2, 5, 7, 10, 12}
    for ch_num in range(1, 16):
        body = ai_spiky_action if ch_num in spike_chapters else strong_action
        _write_chapter(good_dir, ch_num, f"第{ch_num}章风波", body)

    report_good = run_volume_health_audit(good_dir, use_decision_gate=False)
    ai_alerts = [a for a in report_good["consistency_alerts"] if a["type"] == "ai_flavor_spike"]
    assert len(ai_alerts) == 6
    # Must NOT collapse to ~26.0 via uncapped -42 + -12 double deduction!
    assert report_good["health_score"] >= 70.0, (
        f"Expected calibrated score >= 70.0 for 15-ch book with 6 AI spikes only, got {report_good['health_score']}"
    )

    # 2) Same book with 2 deceased resurrections MUST still drop heavily (-28.0)
    res_dir = tmp_path / "novel_with_resurrection"
    res_dir.mkdir()
    (res_dir / "novel.json").write_text(
        (good_dir / "novel.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    for ch_num in range(1, 16):
        body = ai_spiky_action if ch_num in spike_chapters else strong_action
        if ch_num in (6, 9):
            body += "\n\n赵虎冷笑着大步走入大殿，拔刀指着沈砚喝道：“今日便让你血债血偿！”"
        _write_chapter(res_dir, ch_num, f"第{ch_num}章风波", body)

    report_res = run_volume_health_audit(res_dir, use_decision_gate=False)
    res_alerts = [a for a in report_res["consistency_alerts"] if a["type"] == "deceased_resurrection"]
    assert len(res_alerts) == 2
    assert report_good["health_score"] - report_res["health_score"] == pytest.approx(28.0, abs=0.5)


def test_volume_health_audit_debt_semantic_dedup_and_missing_cap(tmp_path: Path) -> None:
    novel_dir = tmp_path / "novel_dedup"
    novel_dir.mkdir()
    novel_data = {
        "novel_id": "novel_dedup",
        "title": "去重测试",
        "characters": [
            {"name": "沈砚", "role": "protagonist", "status": "alive"},
            {"name": "配角甲", "role": "supporting", "status": "alive"},
            {"name": "配角乙", "role": "supporting", "status": "alive"},
            {"name": "配角丙", "role": "supporting", "status": "alive"},
            {"name": "配角丁", "role": "supporting", "status": "alive"},
            {"name": "配角戊", "role": "supporting", "status": "alive"},
        ],
        "narrative_debts": [
            {
                "id": "d1",
                "description": "沈砚必须在十二时辰内完成举证，否则查封法旨生效。",
                "source_chapter": 1,
                "status": "open",
                "urgency": "high",
            },
            {
                "id": "d2",
                "description": "沈砚必须在十二时辰内完成举证, 否则查封法旨生效!",
                "source_chapter": 1,
                "status": "open",
                "urgency": "high",
            },
        ],
        "outline_level_issues": [
            {
                "id": "oi1",
                "description": "[debt] 应兑现的叙事债务未体现：沈砚必须在十二时辰内完成举证，否则查封法旨生效。",
                "chapter_number": 3,
                "status": "open",
                "urgency": "high",
            },
            {
                "id": "oi2",
                "description": "查明幕后真凶与灵脉密印的下落",
                "chapter_number": 4,
                "status": "open",
                "urgency": "medium",
            },
        ],
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False),
        encoding="utf-8",
    )

    debts = _aggregate_unfulfilled_debts(novel_dir, novel_data)
    assert len(debts) == 2

    # Verify missing_characters deduction is capped at -14.0 even with 5 absent characters
    action = (
        "沈砚拔剑反杀，冷笑道：“谁敢挡路？”话音未落，黑影破窗而入，寒光直逼咽喉——究竟是谁？！"
    )
    for ch_num in range(1, 6):
        _write_chapter(novel_dir, ch_num, f"第{ch_num}章", action)
    report = run_volume_health_audit(novel_dir, use_decision_gate=False)
    assert len(report["missing_characters"]) == 5
    # Base 92.0 - missing_cap(14.0) - debts(3.5+1.0=4.5) = 73.5 (no tension/hook/alert deductions)
    assert report["health_score"] >= 70.0


def test_offline_portrait_direct_helper_writes_metadata(tmp_path: Path) -> None:
    char = CharacterAssetEntry(
        name="顾长庚",
        role="执事",
        appearance_prompt="青灰窄袖道袍，铜簪束发",
    )
    out = tmp_path / "portrait_direct.png"
    _render_offline_portrait_card(char, "国风仙侠", out)
    with Image.open(out) as im:
        assert im.info.get("ai_novel_card_type") == "offline_portrait"
    assert _is_offline_placeholder_card(out) is True
