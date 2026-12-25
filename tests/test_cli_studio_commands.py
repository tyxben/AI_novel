"""Comprehensive offline unit tests for v3.1–v4.4 Creative Studio & Analytics CLI commands.

Covers:
- ``--help`` on root ``cli``, ``novel``, and every new studio subcommand
- Real lightweight execution for ``asset-bible``, ``epub``, ``bundle``, ``analytics``
- Mocked service execution + ``--json`` parsing + kwargs verification for
  ``portrait``, ``audio-drama``, ``storyboard``, ``auto-produce``, ``audit``,
  ``golden-three``, ``publish``
- Graceful non-zero exit on nonexistent project path or directory missing ``novel.json``
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from main import cli


# ---------------------------------------------------------------------------
# Fixtures & Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _create_studio_project(
    base_dir: Path,
    novel_id: str = "novel_studio_demo",
    *,
    num_chapters: int = 3,
) -> Path:
    """Create a realistic minimal novel project for offline studio tests."""
    novel_dir = base_dir / "novels" / novel_id
    chapters_dir = novel_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    novel_data = {
        "novel_id": novel_id,
        "title": "霜雪剑录",
        "genre": "仙侠",
        "theme": "废柴少年以剑破局",
        "synopsis": "少年林尘在寒渊之中拾得断剑，踏上逆天修途。",
        "target_words": 50000,
        "status": "writing",
        "current_chapter": num_chapters,
        "characters": [
            {
                "name": "林尘",
                "role": "主角",
                "gender": "男",
                "description": "黑衣清瘦少年，眉眼冷峻",
            },
            {
                "name": "苏婉",
                "role": "女主",
                "gender": "女",
                "description": "白衣剑修，气质清冷",
            },
        ],
        "world_setting": {
            "era": "上古仙域",
            "location": "寒渊宗",
            "rules": ["灵气稀薄", "剑道至上"],
        },
        "outline": {
            "volumes": [
                {"volume_number": 1, "start_chapter": 1, "end_chapter": 2},
                {"volume_number": 2, "start_chapter": 3, "end_chapter": 5},
            ],
            "chapters": [
                {
                    "chapter_number": i,
                    "title": f"寒渊试剑{i}",
                    "goal": f"第{i}章推进",
                }
                for i in range(1, num_chapters + 1)
            ],
        },
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    for i in range(1, num_chapters + 1):
        text = (
            f"第{i}章的风雪格外凛冽。林尘握紧手中残剑，目光如炬。\n\n"
            f"「这一剑，我等了三年。」林尘低声说道。\n\n"
            f"苏婉微微颔首：「寒渊之外，强敌环伺，你必须更快变强。」\n\n"
            f"剑光划破长夜，山谷间回荡着清越的剑鸣。"
        )
        ch_json = {
            "chapter_number": i,
            "title": f"寒渊试剑{i}",
            "full_text": text,
            "word_count": len(text),
            "status": "draft",
        }
        (chapters_dir / f"chapter_{i:03d}.json").write_text(
            json.dumps(ch_json, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (chapters_dir / f"chapter_{i:03d}.txt").write_text(text, encoding="utf-8")

    return novel_dir


# ---------------------------------------------------------------------------
# 1. Help & Discoverability
# ---------------------------------------------------------------------------


STUDIO_SUBCOMMANDS = (
    "asset-bible",
    "portrait",
    "audio-drama",
    "storyboard",
    "auto-produce",
    "audit",
    "golden-three",
    "epub",
    "publish",
    "bundle",
)


class TestStudioHelpDiscoverability:
    def test_root_cli_help_lists_analytics_and_novel(self, runner):
        res = runner.invoke(cli, ["--help"])
        assert res.exit_code == 0, res.output
        assert "novel" in res.output
        assert "analytics" in res.output
        assert "ppt" in res.output
        assert "serve" in res.output

    def test_novel_help_lists_all_studio_subcommands(self, runner):
        res = runner.invoke(cli, ["novel", "--help"])
        assert res.exit_code == 0, res.output
        for sub in STUDIO_SUBCOMMANDS:
            assert sub in res.output, f"Missing novel subcommand: {sub}"

    @pytest.mark.parametrize("subcmd", STUDIO_SUBCOMMANDS)
    def test_each_studio_subcommand_help(self, runner, subcmd):
        res = runner.invoke(cli, ["novel", subcmd, "--help"])
        assert res.exit_code == 0, f"{subcmd} --help failed: {res.output}"
        assert "--json" in res.output

    def test_analytics_help(self, runner):
        res = runner.invoke(cli, ["analytics", "--help"])
        assert res.exit_code == 0, res.output
        assert "--days" in res.output
        assert "--project-id" in res.output
        assert "--json" in res.output


# ---------------------------------------------------------------------------
# 2. Real Lightweight Execution: asset-bible, epub, bundle, analytics
# ---------------------------------------------------------------------------


class TestRealLightweightExecution:
    def test_asset_bible_show_and_json(self, runner, tmp_path):
        project = _create_studio_project(tmp_path)

        res_human = runner.invoke(cli, ["novel", "asset-bible", str(project)])
        assert res_human.exit_code == 0, res_human.output
        assert "林尘" in res_human.output

        res_json = runner.invoke(cli, ["novel", "asset-bible", str(project), "--json"])
        assert res_json.exit_code == 0, res_json.output
        data = json.loads(res_json.output)
        assert data["status"] == "ok"
        assert data["novel_id"] == "novel_studio_demo"
        assert data["synced"] is None
        names = [c["name"] for c in data["asset_bible"]["characters"]]
        assert "林尘" in names
        assert "苏婉" in names

    def test_asset_bible_sync_json(self, runner, tmp_path):
        project = _create_studio_project(tmp_path)

        res = runner.invoke(
            cli, ["novel", "asset-bible", str(project), "--sync", "--json"]
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert isinstance(data["synced"], dict)
        assert (project / "asset_bible.json").is_file()

    def test_epub_default_and_custom_output(self, runner, tmp_path):
        project = _create_studio_project(tmp_path)
        custom_out = tmp_path / "custom_out" / "book.epub"

        res = runner.invoke(
            cli,
            ["novel", "epub", str(project), "-o", str(custom_out), "--json"],
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert data["chapter_count"] == 3
        assert Path(data["epub_path"]) == custom_out.resolve()
        assert custom_out.is_file()

        with zipfile.ZipFile(custom_out, "r") as zf:
            names = zf.namelist()
            assert names[0] == "mimetype"
            assert "OEBPS/content.opf" in names

        # Human output path
        res_human = runner.invoke(cli, ["novel", "epub", str(project)])
        assert res_human.exit_code == 0, res_human.output
        assert "EPUB3" in res_human.output

    def test_bundle_real_zip_with_flags(self, runner, tmp_path):
        project = _create_studio_project(tmp_path)

        res = runner.invoke(
            cli,
            [
                "novel",
                "bundle",
                str(project),
                "--no-audio",
                "--no-storyboard",
                "--no-ppt",
                "--json",
            ],
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        bundle_path = Path(data["bundle_path"])
        assert bundle_path.is_file()
        assert data["size_bytes"] > 0

        sections = data["manifest"]["sections"]
        assert sections["novel"]["included"] is True
        assert sections["audio_drama"]["included"] is False
        assert sections["storyboards"]["included"] is False
        assert sections["ppt"]["included"] is False

        with zipfile.ZipFile(bundle_path, "r") as zf:
            assert "MANIFEST.json" in zf.namelist()

        # Also verify --no-epub excludes novel section and human rendering works
        res_human = runner.invoke(
            cli,
            [
                "novel",
                "bundle",
                str(project),
                "--no-epub",
                "--no-audio",
                "--no-storyboard",
                "--no-ppt",
            ],
        )
        assert res_human.exit_code == 0, res_human.output
        assert "IP 交付资产包" in res_human.output

    def test_analytics_real_tmp_usage_tracker(self, runner, tmp_path):
        from src.utils.usage_tracker import (
            record_d1_usage,
            record_llm_usage,
            set_usage_db_path,
        )

        db_path = tmp_path / "test_usage.db"
        set_usage_db_path(db_path)
        try:
            record_llm_usage(
                provider="deepseek",
                model="deepseek-chat",
                prompt_tokens=1000,
                completion_tokens=500,
                latency_ms=420.0,
                project_id="proj_alpha",
                stage="writer",
            )
            record_d1_usage(
                model="LiquidAI/d1-2B",
                latency_ms=85.0,
                intercepted=True,
                project_id="proj_alpha",
                stage="review",
            )

            res_json = runner.invoke(
                cli,
                ["analytics", "--days", "7", "--project-id", "proj_alpha", "--json"],
            )
            assert res_json.exit_code == 0, res_json.output
            data = json.loads(res_json.output)
            assert data["status"] == "ok"
            assert data["totals"]["total_calls"] == 2
            assert data["totals"]["llm_calls"] == 1
            assert data["totals"]["d1_intercepts"] == 1
            assert data["totals"]["total_tokens"] == 1500

            res_human = runner.invoke(cli, ["analytics", "--days", "30"])
            assert res_human.exit_code == 0, res_human.output
            assert "成本与 Token 用量统计" in res_human.output
            assert "deepseek" in res_human.output
        finally:
            set_usage_db_path(None)


# ---------------------------------------------------------------------------
# 3. Mocked Service Execution: portrait, audio-drama, storyboard,
#    auto-produce, audit, golden-three, publish
# ---------------------------------------------------------------------------


class TestMockedStudioCommands:
    @patch("src.novel.services.character_portrait.generate_character_portrait")
    def test_portrait_json_and_filtering(self, mock_gen, runner, tmp_path):
        project = _create_studio_project(tmp_path)
        mock_gen.return_value = {
            "status": "ok",
            "character_name": "林尘",
            "rel_path": "assets/portrait_linchen.png",
            "generation_mode": "offline_card",
        }

        res = runner.invoke(
            cli,
            [
                "novel",
                "portrait",
                str(project),
                "--characters",
                "林尘",
                "--style",
                "国风水墨",
                "--overwrite",
                "--json",
            ],
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert len(data["generated"]) == 1
        assert data["generated"][0]["character_name"] == "林尘"

        mock_gen.assert_called_once()
        call_args = mock_gen.call_args
        assert call_args.args[1] == "林尘"
        assert call_args.kwargs["style"] == "国风水墨"

    @patch("src.novel.services.character_portrait.generate_character_portrait")
    def test_portrait_skips_existing_without_overwrite(
        self, mock_gen, runner, tmp_path
    ):
        project = _create_studio_project(tmp_path)
        # Seed existing reference portrait in assets/ and asset_bible.json
        assets_dir = project / "assets"
        assets_dir.mkdir(exist_ok=True)
        (assets_dir / "linchen.png").write_bytes(b"\x89PNG\r\n\x1a\n")

        from src.novel.services.asset_bible import (
            load_or_init_asset_bible,
            save_asset_bible,
        )

        bible = load_or_init_asset_bible(project, persist_if_new=True)
        for ch in bible.characters:
            if ch.name == "林尘":
                ch.reference_image = "assets/linchen.png"
        save_asset_bible(project, bible)

        mock_gen.return_value = {
            "status": "ok",
            "character_name": "苏婉",
            "rel_path": "assets/portrait_suwan.png",
            "generation_mode": "offline_card",
        }

        res = runner.invoke(cli, ["novel", "portrait", str(project), "--json"])
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["skipped"] == ["林尘"]
        assert len(data["generated"]) == 1
        assert mock_gen.call_count == 1

    @patch("src.tts.audio_drama.render_audio_drama")
    def test_audio_drama_options_and_json(self, mock_render, runner, tmp_path):
        from src.novel.services.asset_bible import (
            load_or_init_asset_bible,
            save_asset_bible,
        )
        from src.tts.custom_voice_provider import CustomVoiceProviderConfig

        project = _create_studio_project(tmp_path)
        # Seed reference audio in Asset Bible and verify CLI attaches it to script lines
        ref_wav = project / "assets" / "voice_refs" / "linchen.wav"
        ref_wav.parent.mkdir(parents=True, exist_ok=True)
        ref_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
        bible = load_or_init_asset_bible(project, persist_if_new=True)
        for ch in bible.characters:
            if ch.name == "林尘":
                ch.reference_audio = "assets/voice_refs/linchen.wav"
                ch.reference_audio_text = "这一剑，我等了三年。"
        save_asset_bible(project, bible)

        mock_render.return_value = {
            "line_count": 4,
            "duration_sec": 12.5,
            "size_bytes": 48000,
        }
        fake_cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="openai_compat",
            base_url="http://127.0.0.1:8080/v1/tts",
        )

        with patch(
            "src.tts.custom_voice_provider.load_configured_custom_tts",
            return_value=fake_cfg,
        ):
            res = runner.invoke(
                cli,
                [
                    "novel",
                    "audio-drama",
                    str(project),
                    "--chapter",
                    "1",
                    "--no-bgm-ducking",
                    "--custom-tts-provider",
                    "fish_speech",
                    "--json",
                ],
            )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert data["chapter_number"] == 1
        assert data["bgm_ducking"] is False
        assert data["custom_tts_provider"] == "fish_speech"
        assert "林尘" in data["reference_audio_speakers"]
        assert data["duration_sec"] == 12.5

        mock_render.assert_called_once()
        assert mock_render.call_args.kwargs["bgm_ducking"] is False
        rendered_script = mock_render.call_args.args[0]
        linchen_lines = [ln for ln in rendered_script.lines if ln.speaker == "林尘"]
        assert linchen_lines
        assert all(ln.reference_audio == str(ref_wav.resolve()) for ln in linchen_lines)
        assert all(ln.reference_audio_text == "这一剑，我等了三年。" for ln in linchen_lines)

    @patch("src.tts.audio_drama.render_audio_drama")
    def test_audio_drama_unconfigured_custom_provider_warns_not_active(
        self, mock_render, runner, tmp_path
    ):
        project = _create_studio_project(tmp_path)
        mock_render.return_value = {
            "line_count": 4,
            "duration_sec": 8.0,
            "size_bytes": 24000,
        }

        with patch(
            "src.tts.custom_voice_provider.load_configured_custom_tts",
            return_value=None,
        ):
            res = runner.invoke(
                cli,
                [
                    "novel",
                    "audio-drama",
                    str(project),
                    "--chapter",
                    "1",
                    "--custom-tts-provider",
                    "fish_speech",
                    "--json",
                ],
            )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert data["custom_tts_provider"] is None
        assert "custom_tts_warning" in data
        assert "fish_speech" in data["custom_tts_warning"]
        assert mock_render.call_args.kwargs["tts_fn"] is None

        # Human mode should also show the warning clearly
        with patch(
            "src.tts.custom_voice_provider.load_configured_custom_tts",
            return_value=None,
        ):
            res_human = runner.invoke(
                cli,
                [
                    "novel",
                    "audio-drama",
                    str(project),
                    "--chapter",
                    "1",
                    "--custom-tts-provider",
                    "fish_speech",
                ],
            )
        assert res_human.exit_code == 0, res_human.output
        assert "fish_speech" in res_human.output
        assert "回退" in res_human.output

    def test_build_custom_tts_fn_falls_back_to_edge_tts_on_failure(self, tmp_path):
        from src.cli.novel_studio_commands import _build_custom_tts_fn
        from src.tts.audio_drama import DramaLine
        from src.tts.custom_voice_provider import CustomVoiceProviderConfig

        fake_cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="openai_compat",
            base_url="http://127.0.0.1:8880/v1/audio/speech",
        )
        edge_called: list[str] = []

        async def _fake_edge(ln, seg_path: Path):
            edge_called.append(ln.text)
            seg_path.write_bytes(b"ID3fallback")

        with (
            patch(
                "src.tts.custom_voice_provider.load_configured_custom_tts",
                return_value=fake_cfg,
            ),
            patch(
                "src.tts.custom_voice_provider.synthesize_with_custom_provider",
                return_value=False,
            ),
            patch(
                "src.tts.audio_drama._edge_tts_synthesize_line",
                side_effect=_fake_edge,
            ),
        ):
            tts_fn = _build_custom_tts_fn("cosyvoice")
            assert tts_fn is not None
            seg = tmp_path / "line_0.mp3"
            tts_fn(
                DramaLine(index=0, kind="dialogue", speaker="林尘", text="出剑！"),
                seg,
            )

        assert edge_called == ["出剑！"]
        assert seg.read_bytes() == b"ID3fallback"

    def test_audio_drama_invalid_custom_provider_fails(self, runner, tmp_path):
        project = _create_studio_project(tmp_path)
        res = runner.invoke(
            cli,
            [
                "novel",
                "audio-drama",
                str(project),
                "--chapter",
                "1",
                "--custom-tts-provider",
                "nonexistent_provider",
            ],
        )
        assert res.exit_code != 0

    @patch("src.video.storyboard_renderer.render_storyboard_to_video")
    @patch("src.video.novel_to_storyboard.generate_chapter_storyboard")
    def test_storyboard_plan_and_render(
        self, mock_gen_sb, mock_render_sb, runner, tmp_path
    ):
        project = _create_studio_project(tmp_path)
        fake_sb = MagicMock()
        fake_sb.model_dump.return_value = {
            "novel_id": "novel_studio_demo",
            "chapter_number": 1,
            "shots": [
                {
                    "shot_id": 1,
                    "shot_type": "close_up",
                    "camera_movement": "zoom_in",
                    "duration_sec": 4.0,
                    "narration_text": "剑光划破长夜",
                }
            ],
        }
        mock_gen_sb.return_value = fake_sb
        mock_render_sb.return_value = {
            "video_path": str(project / "storyboards" / "chapter_001.mp4"),
            "subtitle_path": str(project / "storyboards" / "chapter_001.srt"),
            "duration_sec": 4.0,
        }

        res = runner.invoke(
            cli,
            [
                "novel",
                "storyboard",
                str(project),
                "--chapter",
                "1",
                "--render",
                "--transition",
                "dissolve",
                "--transition-duration",
                "0.6",
                "--no-bgm-ducking",
                "--json",
            ],
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert data["shot_count"] == 1
        assert data["rendered"] is True
        assert data["render_result"]["duration_sec"] == 4.0

        mock_render_sb.assert_called_once()
        kw = mock_render_sb.call_args.kwargs
        assert kw["transition"] == "dissolve"
        assert kw["transition_duration"] == pytest.approx(0.6)
        assert kw["bgm_ducking"] is False

    @patch("src.video.novel_to_storyboard.generate_chapter_storyboard")
    def test_storyboard_human_table_displays_real_shot_fields(
        self, mock_gen_sb, runner, tmp_path
    ):
        project = _create_studio_project(tmp_path)
        fake_sb = MagicMock()
        fake_sb.model_dump.return_value = {
            "novel_id": "novel_studio_demo",
            "chapter_number": 1,
            "shots": [
                {
                    "shot_id": 1,
                    "asset_mode": "ai_video",
                    "camera": "低机位推镜",
                    "duration_sec": 4.5,
                    "narration": "霜剑破晓，雪落长街",
                    "visual_prompt": "雪夜拔剑",
                }
            ],
        }
        mock_gen_sb.return_value = fake_sb

        res = runner.invoke(
            cli,
            ["novel", "storyboard", str(project), "--chapter", "1"],
        )
        assert res.exit_code == 0, res.output
        assert "ai_video" in res.output
        assert "低机位推镜" in res.output
        assert "霜剑破晓" in res.output

    @patch("src.tts.audio_drama.render_audio_drama")
    def test_auto_produce_audio_only_attaches_reference_audio(
        self, mock_render, runner, tmp_path
    ):
        from src.novel.services.asset_bible import (
            load_or_init_asset_bible,
            save_asset_bible,
        )

        project = _create_studio_project(tmp_path)
        ref_wav = project / "assets" / "voice_refs" / "suwan.wav"
        ref_wav.parent.mkdir(parents=True, exist_ok=True)
        ref_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
        bible = load_or_init_asset_bible(project, persist_if_new=True)
        for ch in bible.characters:
            if ch.name == "苏婉":
                ch.reference_audio = "assets/voice_refs/suwan.wav"
                ch.reference_audio_text = "寒渊之外，强敌环伺。"
        save_asset_bible(project, bible)

        mock_render.return_value = {
            "line_count": 4,
            "duration_sec": 10.0,
            "size_bytes": 32000,
        }

        res = runner.invoke(
            cli,
            [
                "novel",
                "auto-produce",
                str(project),
                "--start",
                "1",
                "--end",
                "1",
                "--no-storyboard",
                "--json",
            ],
        )
        assert res.exit_code == 0, res.output
        mock_render.assert_called_once()
        script_arg = mock_render.call_args.args[0]
        suwan_lines = [ln for ln in script_arg.lines if ln.speaker == "苏婉"]
        assert suwan_lines
        assert all(ln.reference_audio == str(ref_wav.resolve()) for ln in suwan_lines)
        assert all(ln.reference_audio_text == "寒渊之外，强敌环伺。" for ln in suwan_lines)

    @patch("src.ppt.novel_ip_deck.generate_novel_ip_deck")
    @patch("src.video.storyboard_auto_producer.auto_produce_chapter_storyboard")
    def test_auto_produce_range_and_ppt(
        self, mock_auto_sb, mock_ppt, runner, tmp_path
    ):
        project = _create_studio_project(tmp_path)
        mock_auto_sb.side_effect = lambda novel_dir, ch, **kw: {
            "status": "ok",
            "video_path": str(novel_dir / "storyboards" / f"chapter_{ch:03d}.mp4"),
        }
        mock_ppt.return_value = {
            "status": "ok",
            "pptx_path": str(tmp_path / "ppt" / "deck.pptx"),
        }

        res = runner.invoke(
            cli,
            [
                "novel",
                "auto-produce",
                str(project),
                "--start",
                "1",
                "--end",
                "2",
                "--no-audio-drama",
                "--ppt",
                "--json",
            ],
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert data["chapters"] == [1, 2]
        assert len(data["results"]) == 2
        assert data["ppt"]["pptx_path"].endswith("deck.pptx")

        assert mock_auto_sb.call_count == 2
        assert mock_auto_sb.call_args_list[0].kwargs["use_audio_drama"] is False
        mock_ppt.assert_called_once()

    @patch("src.novel.services.volume_health_audit.run_volume_health_audit")
    def test_audit_resolves_volume_range(self, mock_audit, runner, tmp_path):
        project = _create_studio_project(tmp_path)
        mock_audit.return_value = {
            "novel_id": "novel_studio_demo",
            "chapters_audited": 2,
            "total_words": 5000,
            "health_score": 88.5,
            "consistency_alerts": [],
            "missing_characters": [],
            "unfulfilled_debts": [],
            "recommendations": ["本卷整体表现良好"],
        }

        res = runner.invoke(
            cli, ["novel", "audit", str(project), "--volume", "2", "--json"]
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert data["volume"] == 2
        assert data["report"]["health_score"] == 88.5

        mock_audit.assert_called_once()
        kw = mock_audit.call_args.kwargs
        assert kw["start_chapter"] == 3
        assert kw["end_chapter"] == 5

    @patch("src.novel.services.golden_three_polish.apply_golden_three_variant")
    @patch("src.novel.services.golden_three_polish.generate_golden_three_ab_variants")
    @patch("src.novel.services.golden_three_polish.diagnose_golden_three")
    def test_golden_three_with_apply(
        self, mock_diag, mock_ab, mock_apply, runner, tmp_path
    ):
        project = _create_studio_project(tmp_path)
        mock_diag.return_value = {"overall_score": 72.0, "chapters": []}
        mock_ab.return_value = {
            "original": {"overall_score": 72.0, "word_count": 120},
            "variants": [
                {
                    "variant_id": "A",
                    "overall_score": 78.0,
                    "score_delta": 6.0,
                    "word_count": 135,
                    "full_text": "精修变体 A 的完整正文内容，包含更强的开篇冲突与悬念钩子。",
                },
                {
                    "variant_id": "B",
                    "overall_score": 86.0,
                    "score_delta": 14.0,
                    "word_count": 145,
                    "full_text": "精修变体 B 的完整正文内容，一开篇即抛出致命危机与悬念反转。",
                },
            ],
            "recommended_variant": "B",
        }
        mock_apply.return_value = {
            "status": "ok",
            "chapter_number": 2,
            "backup_path": str(project / "chapters" / "chapter_002.bak.json"),
        }

        res = runner.invoke(
            cli,
            [
                "novel",
                "golden-three",
                str(project),
                "--chapter",
                "2",
                "--apply",
                "--json",
            ],
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert data["chapter_number"] == 2
        assert data["applied"]["chapter_number"] == 2

        mock_apply.assert_called_once()
        assert "精修变体 B" in mock_apply.call_args.args[2]

    def test_golden_three_invalid_chapter_rejected(self, runner, tmp_path):
        project = _create_studio_project(tmp_path)
        res = runner.invoke(
            cli, ["novel", "golden-three", str(project), "--chapter", "4"]
        )
        assert res.exit_code != 0

    @patch("src.novel.services.publishing_kit.render_promo_card_image")
    @patch("src.novel.services.publishing_kit.generate_publishing_packaging")
    @patch("src.novel.services.publishing_kit.run_compliance_check")
    def test_publish_multi_platform_and_no_promo_cards(
        self, mock_comp, mock_pkg, mock_card, runner, tmp_path
    ):
        project = _create_studio_project(tmp_path)
        mock_comp.return_value = {
            "passed": True,
            "compliance_score": 98,
            "total_chapters_scanned": 3,
            "high_count": 0,
            "medium_count": 0,
            "low_count": 1,
        }
        mock_pkg.side_effect = lambda novel_dir, platform="tomato": {
            "platform": platform,
            "title_candidates": [{"title": f"爆款标题-{platform}"}],
        }
        mock_card.side_effect = lambda novel_dir, platform="xiaohongshu": {
            "platform": platform,
            "rel_path": f"exports/promo_{platform}.png",
        }

        # With promo cards (default)
        res = runner.invoke(
            cli,
            [
                "novel",
                "publish",
                str(project),
                "--platforms",
                "tomato,qidian",
                "--json",
            ],
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "ok"
        assert data["platforms"] == ["tomato", "qidian"]
        assert "tomato" in data["packaging"]
        assert "qidian" in data["promo_cards"]
        assert mock_card.call_count == 2

        # With --no-promo-cards
        mock_card.reset_mock()
        res_no_card = runner.invoke(
            cli,
            [
                "novel",
                "publish",
                str(project),
                "--platforms",
                "xiaohongshu",
                "--no-promo-cards",
                "--json",
            ],
        )
        assert res_no_card.exit_code == 0, res_no_card.output
        data2 = json.loads(res_no_card.output)
        assert data2["promo_cards"] == {}
        mock_card.assert_not_called()

    def test_publish_invalid_platform_rejected(self, runner, tmp_path):
        project = _create_studio_project(tmp_path)
        res = runner.invoke(
            cli, ["novel", "publish", str(project), "--platforms", "unknown_plat"]
        )
        assert res.exit_code != 0


# ---------------------------------------------------------------------------
# 4. Graceful Error Handling on Missing / Invalid Project Path
# ---------------------------------------------------------------------------


class TestErrorHandling:
    @pytest.mark.parametrize(
        "args",
        [
            ["novel", "asset-bible", "{missing}"],
            ["novel", "portrait", "{missing}"],
            ["novel", "audio-drama", "{missing}", "--chapter", "1"],
            ["novel", "storyboard", "{missing}", "--chapter", "1"],
            ["novel", "auto-produce", "{missing}"],
            ["novel", "audit", "{missing}"],
            ["novel", "golden-three", "{missing}"],
            ["novel", "epub", "{missing}"],
            ["novel", "publish", "{missing}"],
            ["novel", "bundle", "{missing}"],
        ],
    )
    def test_nonexistent_project_path_fails_cleanly(self, runner, tmp_path, args):
        missing = str(tmp_path / "does_not_exist")
        cmd = [a.replace("{missing}", missing) for a in args]
        res = runner.invoke(cli, cmd)
        assert res.exit_code != 0

    def test_directory_without_novel_json_fails_cleanly(self, runner, tmp_path):
        empty_dir = tmp_path / "empty_project"
        empty_dir.mkdir()
        res = runner.invoke(cli, ["novel", "asset-bible", str(empty_dir)])
        assert res.exit_code != 0
        assert "novel.json" in res.output
