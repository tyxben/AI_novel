"""Comprehensive offline unit tests for v3.1-v4.4 MCP studio & analytics tools.

Covers:
- Registration & module-level attribute exposure of all 42 tools (30 legacy/core/propose/ppt/video + 12 studio/analytics)
- Path traversal rejection across all path-taking studio tools
- Real lightweight services (Asset Bible get/sync, EPUB3 export, IP bundle ZIP export, SQLite usage analytics)
- Mocked LLM/TTS/image/video services (portraits, audio drama, storyboard, auto-produce, editorial audit, golden-three polish, publishing kit)
- Clean JSON-serializable ``{"error": ...}`` handling with zero unhandled exceptions
"""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_mcp_state():
    """Reset mcp_server globals between tests."""
    import mcp_server

    original_ws = mcp_server._DEFAULT_WORKSPACE
    mcp_server._pipeline_instance = None
    mcp_server._facade_instance = None
    mcp_server._ppt_pipeline_instance = None
    yield
    mcp_server._DEFAULT_WORKSPACE = original_ws
    mcp_server._pipeline_instance = None
    mcp_server._facade_instance = None
    mcp_server._ppt_pipeline_instance = None


@pytest.fixture
def studio_project(tmp_path: Path) -> tuple[Path, Path]:
    """Create a realistic novel project inside a temp workspace."""
    import mcp_server

    ws = tmp_path / "workspace"
    novel_dir = ws / "novels" / "novel_studio_001"
    chapters_dir = novel_dir / "chapters"
    chapters_dir.mkdir(parents=True)

    novel_data = {
        "novel_id": "novel_studio_001",
        "title": "霜刃破天",
        "genre": "玄幻",
        "theme": "寒门少年持断剑逆袭仙门",
        "author_name": "测试作家",
        "synopsis": "少年林尘在宗门覆灭之夜拾得古剑，步步揭开三界阴谋。",
        "status": "generating",
        "current_chapter": 2,
        "characters": [
            {
                "name": "林尘",
                "gender": "男",
                "age": 18,
                "role": "主角",
                "appearance": "黑衣劲装，眉目冷峻，腰悬断剑",
                "personality": "沉稳果断",
            },
            {
                "name": "苏清月",
                "gender": "女",
                "age": 19,
                "role": "女主",
                "appearance": "白衣胜雪，手持青玉笛",
                "personality": "外冷内热",
            },
        ],
        "world_setting": {
            "era": "上古修仙纪元",
            "location": "沧澜大陆",
            "power_system": "炼气、筑基、金丹、元婴",
        },
        "outline": {
            "volumes": [
                {"volume_number": 1, "title": "第一卷 断剑初鸣", "start_chapter": 1, "end_chapter": 2},
                {"volume_number": 2, "title": "第二卷 苍穹问道", "start_chapter": 3, "end_chapter": 5},
            ],
            "chapters": [
                {"chapter_number": 1, "title": "雨夜拾剑"},
                {"chapter_number": 2, "title": "青云试炼"},
            ],
        },
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    ch1_text = (
        "暴雨倾盆而下，林尘握紧手中的断剑，眼神冷冽如霜。\n"
        "“谁在外面？”林尘低喝一声，脚步悄然退后半步。\n"
        "阴影里走出一道白衣身影，苏清月轻声道：“是我，宗门大殿出事了。”\n"
        "远处忽然传来一阵震耳欲聋的钟鸣，整座山谷瞬间火光冲天！"
    )
    ch2_text = (
        "青云台上人声鼎沸，长老高声宣布试炼开始。\n"
        "林尘迈步登台，沉声道：“今日之战，我绝不退让。”\n"
        "苏清月在台下微微颔首，眼神中满是关切。"
    )

    for num, title, text in (
        (1, "雨夜拾剑", ch1_text),
        (2, "青云试炼", ch2_text),
    ):
        (chapters_dir / f"chapter_{num:03d}.json").write_text(
            json.dumps(
                {
                    "chapter_number": num,
                    "title": title,
                    "full_text": text,
                    "word_count": len(text),
                    "status": "draft",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        (chapters_dir / f"chapter_{num:03d}.txt").write_text(text, encoding="utf-8")

    mcp_server._DEFAULT_WORKSPACE = str(ws)
    return ws, novel_dir


# ---------------------------------------------------------------------------
# Registration & Exposure
# ---------------------------------------------------------------------------

EXPECTED_STUDIO_TOOLS = {
    "novel_asset_bible_get",
    "novel_asset_bible_sync",
    "novel_generate_portraits",
    "novel_audio_drama_build",
    "novel_storyboard_build",
    "novel_auto_produce",
    "novel_editorial_audit",
    "novel_golden_three_polish",
    "novel_export_epub",
    "novel_publishing_kit",
    "novel_export_ip_bundle",
    "analytics_usage_summary",
}


class TestStudioToolRegistration:
    def test_all_42_tools_registered_and_exposed(self):
        import mcp_server

        async def _list():
            return await mcp_server.mcp.list_tools()

        tools = asyncio.run(_list())
        names = {t.name for t in tools}

        assert len(tools) == 42
        missing = EXPECTED_STUDIO_TOOLS - names
        assert not missing, f"Missing studio tools: {missing}"

        for name in names:
            fn = getattr(mcp_server, name, None)
            assert callable(fn), f"mcp_server.{name} must be callable"
            assert (fn.__doc__ or "").strip(), f"mcp_server.{name} must have a docstring"


# ---------------------------------------------------------------------------
# Path Traversal Protection
# ---------------------------------------------------------------------------


class TestStudioPathTraversalRejected:
    @pytest.mark.parametrize(
        "tool_name,extra_args",
        [
            ("novel_asset_bible_get", {}),
            ("novel_asset_bible_sync", {}),
            ("novel_generate_portraits", {}),
            ("novel_audio_drama_build", {"chapter_number": 1}),
            ("novel_storyboard_build", {"chapter_number": 1}),
            ("novel_auto_produce", {"start_chapter": 1, "end_chapter": 1}),
            ("novel_editorial_audit", {"volume_number": 1}),
            ("novel_golden_three_polish", {"chapter_number": 1}),
            ("novel_export_epub", {}),
            ("novel_publishing_kit", {}),
            ("novel_export_ip_bundle", {}),
        ],
    )
    def test_outside_workspace_rejected(self, studio_project, tool_name, extra_args):
        import mcp_server

        fn = getattr(mcp_server, tool_name)
        res = fn("/etc/passwd", **extra_args)
        assert isinstance(res, dict)
        assert "error" in res
        assert "工作空间" in res["error"]

    def test_export_epub_rejects_outside_output_path(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_export_epub(
            str(novel_dir),
            output_path="/tmp/evil_escape.epub",
        )
        assert "error" in res
        assert "工作空间" in res["error"]


# ---------------------------------------------------------------------------
# 1 & 2. Asset Bible Get & Sync (Real Lightweight Services)
# ---------------------------------------------------------------------------


class TestAssetBibleTools:
    def test_asset_bible_get_cold_start(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_asset_bible_get(str(novel_dir))

        assert res["status"] == "ok"
        assert res["novel_id"] == "novel_studio_001"
        assert "asset_bible" in res
        char_names = {c["name"] for c in res["asset_bible"]["characters"]}
        assert {"林尘", "苏清月"} <= char_names
        assert isinstance(res["stats"], dict)
        # Cold-start with persist_if_new=False should not write disk
        assert not (novel_dir / "asset_bible.json").exists()

    def test_asset_bible_sync_persists_bible(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_asset_bible_sync(str(novel_dir))

        assert res["status"] == "ok"
        assert res["novel_id"] == "novel_studio_001"
        assert isinstance(res["synced"], dict)
        assert (novel_dir / "asset_bible.json").is_file()

    def test_asset_bible_get_missing_project_returns_error(self, studio_project):
        import mcp_server

        ws, _ = studio_project
        res = mcp_server.novel_asset_bible_get(str(ws / "novels" / "does_not_exist"))
        assert "error" in res


# ---------------------------------------------------------------------------
# 3. Character Portraits
# ---------------------------------------------------------------------------


class TestGeneratePortraits:
    def test_generate_selected_characters(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        fake_res = {
            "status": "ok",
            "character_name": "林尘",
            "rel_path": "assets/portraits/linchen.png",
            "used_offline_card": True,
        }

        with patch(
            "src.novel.services.character_portrait.generate_character_portrait",
            return_value=fake_res,
        ) as mock_gen:
            res = mcp_server.novel_generate_portraits(
                str(novel_dir),
                character_names="林尘",
                style="chinese_ink",
            )

        assert res["status"] == "ok"
        assert len(res["generated"]) == 1
        assert res["generated"][0]["character_name"] == "林尘"
        assert res["skipped"] == []
        mock_gen.assert_called_once_with(
            novel_dir.resolve(),
            "林尘",
            style="chinese_ink",
        )

    def test_generate_all_and_skip_existing_when_no_overwrite(self, studio_project):
        import mcp_server
        from src.novel.services.asset_bible import (
            load_or_init_asset_bible,
            save_asset_bible,
        )

        _, novel_dir = studio_project
        portrait_file = novel_dir / "assets" / "portraits" / "linchen.png"
        portrait_file.parent.mkdir(parents=True, exist_ok=True)
        portrait_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")

        bible = load_or_init_asset_bible(novel_dir, persist_if_new=True)
        for ch in bible.characters:
            if ch.name == "林尘":
                ch.reference_image = "assets/portraits/linchen.png"
        save_asset_bible(novel_dir, bible)

        with patch(
            "src.novel.services.character_portrait.generate_character_portrait",
            return_value={"status": "ok", "character_name": "苏清月"},
        ) as mock_gen:
            res = mcp_server.novel_generate_portraits(
                str(novel_dir),
                overwrite=False,
            )

        assert res["status"] == "ok"
        assert res["skipped"] == ["林尘"]
        assert len(res["generated"]) == 1
        mock_gen.assert_called_once()
        assert mock_gen.call_args.args[1] == "苏清月"

    def test_generate_portrait_error_captured(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        with patch(
            "src.novel.services.character_portrait.generate_character_portrait",
            side_effect=RuntimeError("image backend down"),
        ):
            res = mcp_server.novel_generate_portraits(
                str(novel_dir), character_names="林尘"
            )

        assert "error" in res
        assert "image backend down" in res["error"]


# ---------------------------------------------------------------------------
# 4. Audio Drama Build
# ---------------------------------------------------------------------------


class TestAudioDramaBuild:
    def test_audio_drama_build_with_asset_bible_voices_and_ref_audio(
        self, studio_project
    ):
        import mcp_server
        from src.novel.services.asset_bible import (
            load_or_init_asset_bible,
            save_asset_bible,
        )

        _, novel_dir = studio_project
        ref_wav = novel_dir / "assets" / "voices" / "linchen.wav"
        ref_wav.parent.mkdir(parents=True, exist_ok=True)
        ref_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")

        bible = load_or_init_asset_bible(novel_dir, persist_if_new=True)
        for ch in bible.characters:
            if ch.name == "林尘":
                ch.voice = "zh-CN-YunjianNeural"
                ch.reference_audio = "assets/voices/linchen.wav"
                ch.reference_audio_text = "测试参考音"
        save_asset_bible(novel_dir, bible)

        captured: dict = {}

        def _fake_render(script, output_mp3, **kwargs):
            captured["script"] = script
            captured["kwargs"] = kwargs
            output_mp3.parent.mkdir(parents=True, exist_ok=True)
            output_mp3.write_bytes(b"ID3fakeaudio")
            return {
                "line_count": len(script.lines),
                "duration_sec": 12.5,
                "size_bytes": 12,
            }

        with patch(
            "src.tts.audio_drama.render_audio_drama",
            side_effect=_fake_render,
        ):
            res = mcp_server.novel_audio_drama_build(
                str(novel_dir),
                chapter_number=1,
                bgm_ducking=False,
            )

        assert res["status"] == "ok"
        assert res["chapter_number"] == 1
        assert res["bgm_ducking"] is False
        assert res["duration_sec"] == 12.5
        assert "林尘" in res["reference_audio_speakers"]
        assert Path(res["script_path"]).is_file()
        assert captured["kwargs"]["bgm_ducking"] is False
        # Verify reference_audio attached to 林尘's dialogue lines
        linchen_lines = [
            ln for ln in captured["script"].lines if ln.speaker == "林尘"
        ]
        assert linchen_lines
        assert all(ln.reference_audio for ln in linchen_lines)

    def test_audio_drama_rejects_invalid_custom_provider(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_audio_drama_build(
            str(novel_dir),
            chapter_number=1,
            custom_tts_provider="nonexistent_provider",
        )
        assert "error" in res
        assert "不支持" in res["error"]

    def test_audio_drama_docstring_and_unconfigured_custom_provider_warning(
        self, studio_project
    ):
        import mcp_server

        doc = mcp_server.novel_audio_drama_build.__doc__ or ""
        assert "gpt_sovits" not in doc
        for slug in ("openai_compat", "fish_speech", "cosyvoice"):
            assert slug in doc

        _, novel_dir = studio_project

        def _fake_render(script, output_mp3, **kwargs):
            output_mp3.parent.mkdir(parents=True, exist_ok=True)
            output_mp3.write_bytes(b"ID3fake")
            return {"line_count": len(script.lines), "duration_sec": 3.0, "size_bytes": 7}

        with (
            patch(
                "src.tts.custom_voice_provider.load_configured_custom_tts",
                return_value=None,
            ),
            patch("src.tts.audio_drama.render_audio_drama", side_effect=_fake_render),
        ):
            res = mcp_server.novel_audio_drama_build(
                str(novel_dir),
                chapter_number=1,
                custom_tts_provider="fish_speech",
            )

        assert res["status"] == "ok"
        assert res["custom_tts_provider"] == "default"
        assert "custom_tts_warning" in res
        assert "fish_speech" in res["custom_tts_warning"]

    def test_audio_drama_custom_provider_failure_falls_back_directly_to_edge_tts(
        self, studio_project, tmp_path: Path
    ):
        import mcp_server
        from src.tts.custom_voice_provider import CustomVoiceProviderConfig

        _, novel_dir = studio_project
        fake_cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="openai_compat",
            base_url="http://127.0.0.1:8880/v1/audio/speech",
        )
        edge_calls: list[str] = []

        async def _fake_edge(line, seg_path: Path):
            edge_calls.append(line.text)
            seg_path.write_bytes(b"ID3edgefallback")

        def _fake_render(script, output_mp3, *, tts_fn=None, **kwargs):
            assert tts_fn is not None
            seg = tmp_path / "seg_000.mp3"
            tts_fn(script.lines[0], seg)
            assert seg.read_bytes() == b"ID3edgefallback"
            output_mp3.parent.mkdir(parents=True, exist_ok=True)
            output_mp3.write_bytes(b"ID3out")
            return {"line_count": len(script.lines), "duration_sec": 2.0, "size_bytes": 6}

        with (
            patch(
                "src.tts.custom_voice_provider.load_configured_custom_tts",
                return_value=fake_cfg,
            ),
            patch(
                "src.tts.custom_voice_provider.synthesize_with_custom_provider",
                return_value=False,
            ) as mock_custom,
            patch(
                "src.tts.audio_drama._edge_tts_synthesize_line",
                side_effect=_fake_edge,
            ),
            patch(
                "src.tts.audio_drama._default_tts_synthesize",
                side_effect=AssertionError("Must not retry custom TTS via _default_tts_synthesize"),
            ),
            patch("src.tts.audio_drama.render_audio_drama", side_effect=_fake_render),
        ):
            res = mcp_server.novel_audio_drama_build(
                str(novel_dir),
                chapter_number=1,
                custom_tts_provider="cosyvoice",
            )

        assert res["status"] == "ok"
        assert res["custom_tts_provider"] == "cosyvoice"
        assert "custom_tts_warning" not in res
        # Called exactly ONCE (no redundant retry via _default_tts_synthesize)
        mock_custom.assert_called_once()
        assert len(edge_calls) == 1


# ---------------------------------------------------------------------------
# 5. Storyboard Build
# ---------------------------------------------------------------------------


class TestStoryboardBuild:
    def _fake_storyboard(self):
        shot = SimpleNamespace(shot_id=1, narration="林尘拔剑")
        sb = MagicMock()
        sb.novel_id = "novel_studio_001"
        sb.shots = [shot]
        sb.model_dump.return_value = {
            "novel_id": "novel_studio_001",
            "chapter_number": 1,
            "shots": [{"shot_id": 1, "narration": "林尘拔剑"}],
        }
        return sb

    def test_storyboard_plan_only(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        with patch(
            "src.video.novel_to_storyboard.generate_chapter_storyboard",
            return_value=self._fake_storyboard(),
        ) as mock_plan:
            res = mcp_server.novel_storyboard_build(
                str(novel_dir), chapter_number=1, render_video=False
            )

        assert res["status"] == "ok"
        assert res["shot_count"] == 1
        assert res["rendered"] is False
        mock_plan.assert_called_once()

    def test_storyboard_plan_and_render(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        render_out = {
            "video_path": str(novel_dir / "storyboards" / "chapter_001.mp4"),
            "subtitle_path": str(novel_dir / "storyboards" / "chapter_001.srt"),
            "duration_sec": 24.0,
        }
        with (
            patch(
                "src.video.novel_to_storyboard.generate_chapter_storyboard",
                return_value=self._fake_storyboard(),
            ),
            patch(
                "src.video.storyboard_renderer.render_storyboard_to_video",
                return_value=render_out,
            ) as mock_render,
        ):
            res = mcp_server.novel_storyboard_build(
                str(novel_dir),
                chapter_number=1,
                render_video=True,
                transition="dissolve",
                transition_duration=0.6,
                bgm_ducking=False,
            )

        assert res["status"] == "ok"
        assert res["rendered"] is True
        assert res["render"]["duration_sec"] == 24.0
        _, kwargs = mock_render.call_args
        assert kwargs["transition"] == "dissolve"
        assert kwargs["transition_duration"] == 0.6
        assert kwargs["bgm_ducking"] is False

    def test_storyboard_invalid_transition(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_storyboard_build(
            str(novel_dir), chapter_number=1, transition="invalid_fx"
        )
        assert "error" in res


# ---------------------------------------------------------------------------
# 6. Auto-Produce
# ---------------------------------------------------------------------------


class TestAutoProduce:
    def test_auto_produce_chapters_and_ppt(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        with (
            patch(
                "src.video.storyboard_auto_producer.auto_produce_chapter_storyboard",
                side_effect=[
                    {"status": "ok", "video_path": "ch1.mp4"},
                    {"status": "ok", "video_path": "ch2.mp4"},
                ],
            ) as mock_auto,
            patch(
                "src.ppt.novel_ip_deck.generate_novel_ip_deck",
                return_value={"status": "ok", "pptx_path": "deck.pptx"},
            ) as mock_ppt,
        ):
            res = mcp_server.novel_auto_produce(
                str(novel_dir),
                start_chapter=1,
                end_chapter=2,
                include_audio_drama=True,
                include_storyboard=True,
                include_ppt=True,
            )

        assert res["status"] == "ok"
        assert len(res["chapters"]) == 2
        assert res["ppt"]["pptx_path"] == "deck.pptx"
        assert res["errors"] == []
        assert mock_auto.call_count == 2
        mock_ppt.assert_called_once()

    def test_auto_produce_audio_only(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        with patch(
            "src.api.audio_drama_routes.batch_render_audio_drama",
            return_value={
                "status": "ok",
                "completed_chapters": [1],
                "failed_chapters": [],
            },
        ) as mock_batch:
            res = mcp_server.novel_auto_produce(
                str(novel_dir),
                start_chapter=1,
                end_chapter=1,
                include_audio_drama=True,
                include_storyboard=False,
                include_ppt=False,
            )

        assert res["status"] == "ok"
        mock_batch.assert_called_once()

    def test_auto_produce_invalid_range(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_auto_produce(
            str(novel_dir), start_chapter=3, end_chapter=1
        )
        assert "error" in res


# ---------------------------------------------------------------------------
# 7 & 8. Editorial Audit & Golden Three Polish
# ---------------------------------------------------------------------------


class TestEditorialTools:
    def test_editorial_audit_volume_range_resolution(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        fake_report = {"health_score": 86, "alerts": []}

        with patch(
            "src.novel.services.volume_health_audit.run_volume_health_audit",
            return_value=fake_report,
        ) as mock_audit:
            res = mcp_server.novel_editorial_audit(str(novel_dir), volume_number=2)

        assert res["status"] == "ok"
        assert res["volume_number"] == 2
        assert res["start_chapter"] == 3
        assert res["end_chapter"] == 5
        assert res["report"]["health_score"] == 86
        _, kwargs = mock_audit.call_args
        assert kwargs["start_chapter"] == 3
        assert kwargs["end_chapter"] == 5

    def test_editorial_audit_unknown_volume_returns_error(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_editorial_audit(str(novel_dir), volume_number=9)
        assert "error" in res

    def test_golden_three_polish_preview_and_apply(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        fake_ab = {
            "novel_id": "novel_studio_001",
            "chapter_number": 1,
            "recommended_variant": "variant_b",
            "variants": [
                {"id": "variant_a", "overall_score": 81.0, "full_text": "版本A精修正文" * 10},
                {"id": "variant_b", "overall_score": 88.5, "full_text": "版本B悬念精修正文" * 10},
            ],
        }
        fake_applied = {"chapter_number": 1, "backup_path": "chapter_001.bak.json"}

        with (
            patch(
                "src.novel.services.golden_three_polish.generate_golden_three_ab_variants",
                return_value=fake_ab,
            ),
            patch(
                "src.novel.services.golden_three_polish.apply_golden_three_variant",
                return_value=fake_applied,
            ) as mock_apply,
        ):
            preview = mcp_server.novel_golden_three_polish(
                str(novel_dir), chapter_number=1, apply=False
            )
            assert preview["status"] == "ok"
            assert preview["applied"] is None
            mock_apply.assert_not_called()

            applied = mcp_server.novel_golden_three_polish(
                str(novel_dir), chapter_number=1, apply=True
            )
            assert applied["status"] == "ok"
            assert applied["applied"] == fake_applied
            mock_apply.assert_called_once_with(
                novel_dir.resolve(),
                1,
                "版本B悬念精修正文" * 10,
            )

    def test_golden_three_rejects_chapter_outside_1_to_3(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_golden_three_polish(str(novel_dir), chapter_number=4)
        assert "error" in res


# ---------------------------------------------------------------------------
# 9, 10, 11. EPUB3 Export, Publishing Kit & IP Delivery Bundle
# ---------------------------------------------------------------------------


class TestPublishingTools:
    def test_export_epub_real_default_and_custom_path(self, studio_project):
        import mcp_server

        ws, novel_dir = studio_project
        res = mcp_server.novel_export_epub(str(novel_dir))

        assert res["status"] == "ok"
        assert res["chapter_count"] == 2
        epub_file = Path(res["epub_path"])
        assert epub_file.is_file()
        with zipfile.ZipFile(epub_file) as zf:
            names = zf.namelist()
            assert names[0] == "mimetype"
            assert zf.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
            assert "OEBPS/content.opf" in names

        custom_out = ws / "custom_exports" / "my_book.epub"
        res2 = mcp_server.novel_export_epub(str(novel_dir), output_path=str(custom_out))
        assert res2["status"] == "ok"
        assert Path(res2["epub_path"]) == custom_out.resolve()
        assert custom_out.is_file()

        # Directory output_path resolves to <dir>/<filename>.epub and reports real file size
        dir_out = ws / "epub_dir"
        dir_out.mkdir(parents=True, exist_ok=True)
        res_dir = mcp_server.novel_export_epub(str(novel_dir), output_path=str(dir_out))
        assert res_dir["status"] == "ok"
        resolved_epub = Path(res_dir["epub_path"])
        assert resolved_epub.parent == dir_out.resolve()
        assert resolved_epub.suffix == ".epub"
        assert resolved_epub.is_file()
        assert res_dir["filename"].endswith(".epub")
        assert res_dir["size_bytes"] == resolved_epub.stat().st_size

        # Reject overwriting non-.epub files such as novel.json
        novel_json_path = novel_dir / "novel.json"
        original_json = novel_json_path.read_text(encoding="utf-8")
        res_bad = mcp_server.novel_export_epub(
            str(novel_dir), output_path=str(novel_json_path)
        )
        assert "error" in res_bad
        assert ".epub" in res_bad["error"]
        assert novel_json_path.read_text(encoding="utf-8") == original_json

    def test_publishing_kit_multi_platform(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        with (
            patch(
                "src.novel.services.publishing_kit.run_compliance_check",
                return_value={"passed": True, "hits": []},
            ),
            patch(
                "src.novel.services.publishing_kit.generate_publishing_packaging",
                side_effect=lambda _d, platform="tomato": {
                    "platform": platform,
                    "titles": [f"{platform}爆款书名"],
                },
            ),
            patch(
                "src.novel.services.publishing_kit.render_promo_card_image",
                side_effect=lambda _d, platform="xiaohongshu": {
                    "platform": platform,
                    "filename": f"promo_{platform}.png",
                },
            ) as mock_card,
        ):
            res = mcp_server.novel_publishing_kit(
                str(novel_dir),
                platforms="tomato,qidian",
                generate_promo_cards=True,
            )

        assert res["status"] == "ok"
        assert res["platforms"] == ["tomato", "qidian"]
        assert res["compliance"]["passed"] is True
        assert set(res["packaging"].keys()) == {"tomato", "qidian"}
        assert set(res["promo_cards"].keys()) == {"tomato", "qidian"}
        assert mock_card.call_count == 2

    def test_publishing_kit_invalid_platform(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_publishing_kit(str(novel_dir), platforms="unknown_site")
        assert "error" in res

    def test_export_ip_bundle_real_zip(self, studio_project):
        import mcp_server

        _, novel_dir = studio_project
        res = mcp_server.novel_export_ip_bundle(
            str(novel_dir),
            include_epub=True,
            include_audio=False,
            include_storyboard=False,
            include_ppt=False,
        )

        assert res["status"] == "ok"
        assert res["novel_id"] == "novel_studio_001"
        bundle_path = Path(res["bundle_path"])
        assert bundle_path.is_file()
        assert res["size_bytes"] > 0

        with zipfile.ZipFile(bundle_path) as zf:
            names = set(zf.namelist())
            assert "MANIFEST.json" in names
            assert "02_asset_bible/asset_bible.json" in names
            assert any(n.startswith("01_novel/") and n.endswith(".epub") for n in names)


# ---------------------------------------------------------------------------
# 12. Usage & Cost Analytics (Real SQLite Tracker)
# ---------------------------------------------------------------------------


class TestAnalyticsUsageSummary:
    def test_analytics_usage_summary_real_db(self, studio_project, tmp_path: Path):
        import mcp_server
        from src.utils.usage_tracker import (
            get_usage_db_path,
            record_d1_usage,
            record_llm_usage,
            record_media_usage,
            set_usage_db_path,
        )

        prev_db = get_usage_db_path()
        test_db = tmp_path / "usage_test.db"
        set_usage_db_path(test_db)
        try:
            record_llm_usage(
                provider="deepseek",
                model="deepseek-chat",
                prompt_tokens=1000,
                completion_tokens=500,
                latency_ms=420.0,
                project_id="novel_studio_001",
                stage="writer",
            )
            record_media_usage(
                category="tts",
                provider="edge_tts",
                model="zh-CN-YunxiNeural",
                units=120.0,
                cost_usd=0.0,
                project_id="novel_studio_001",
                stage="audio_drama",
            )
            record_d1_usage(
                model="LiquidAI/d1-2B",
                latency_ms=80.0,
                intercepted=True,
                project_id="novel_studio_001",
                stage="dialogue_attribution",
            )

            res = mcp_server.analytics_usage_summary(
                days=30, project_id="novel_studio_001"
            )
            assert res["status"] == "ok"
            assert res["days"] == 30
            assert res["totals"]["total_tokens"] == 1500
            assert res["totals"]["tts_calls"] == 1
            assert res["totals"]["d1_calls"] == 1
            assert res["totals"]["d1_intercepts"] == 1
        finally:
            set_usage_db_path(prev_db)

    def test_analytics_invalid_days_returns_error(self):
        import mcp_server

        res = mcp_server.analytics_usage_summary(days=0)
        assert "error" in res
