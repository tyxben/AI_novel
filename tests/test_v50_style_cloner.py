"""Offline unit & FastAPI router tests for v5.0 Few-shot Style Cloner.

Covers:
1. ``extract_style_fingerprint`` accuracy (dialogue vs descriptive, POV detection,
   sensory density & 4-channel breakdown percentages, AI-tic detection, bounds).
2. ``extract_exemplar_paragraphs`` (multi-paragraph, short dialogue merging,
   single-block splitting -> always >= 2 valid exemplars).
3. ``analyze_sample_style`` offline rule mode & fake-LLM synthesis + fallback.
4. ``save_project_style_bible`` & ``reset_project_style_bible`` atomic persistence
   preserving unrelated ``novel.json`` fields.
5. FastAPI router tests mounting ``src.api.style_bible_routes.router`` directly:
   GET, POST analyze-sample (preview & apply_immediately), PUT (valid + 422),
   DELETE, 404 on missing novel, 400 on invalid ID, and ``X-Api-Keys`` isolation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.helpers import set_workspace
from src.api.style_bible_routes import router as style_bible_router
from src.novel.models.narrative_control import StyleBible
from src.novel.services.style_cloner import (
    MAX_SAMPLE_CHARS,
    MIN_SAMPLE_CHARS,
    OFFLINE_RULE_NOTICE,
    SAMPLE_PRESETS,
    analyze_sample_style,
    extract_exemplar_paragraphs,
    extract_style_fingerprint,
    get_project_style_bible,
    reset_project_style_bible,
    save_project_style_bible,
)
from src.utils.api_keys import clear_thread_keys, get_thread_keys


# ---------------------------------------------------------------------------
# Fixtures & Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_workspace(tmp_path: Path):
    set_workspace(str(tmp_path))
    clear_thread_keys()
    yield tmp_path
    clear_thread_keys()
    set_workspace("workspace")


@pytest.fixture()
def style_api_client() -> TestClient:
    app = FastAPI()
    app.include_router(style_bible_router)
    return TestClient(app)


@dataclass
class _FakeResp:
    content: str
    model: str = "fake-style-model"


class _FakeLLM:
    def __init__(self, reply: str, should_raise: Exception | None = None):
        self.reply = reply
        self.should_raise = should_raise
        self.calls: list[list[dict[str, str]]] = []

    def chat(self, messages, temperature=0.7, json_mode=False, max_tokens=None):
        self.calls.append(messages)
        if self.should_raise is not None:
            raise self.should_raise
        return _FakeResp(content=self.reply)


def _create_novel_project(
    workspace: Path,
    novel_id: str = "novel_v50_test",
    *,
    genre: str = "悬疑推理",
    style_name: str = "suspense.noir",
) -> Path:
    novel_dir = workspace / "novels" / novel_id
    novel_dir.mkdir(parents=True, exist_ok=True)
    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "港城夜雾",
        "genre": genre,
        "style_name": style_name,
        "status": "outline_ready",
        "outline": {
            "main_storyline": {"premise": "追查失踪账本"},
            "chapters": [{"chapter_number": 1, "title": "第1章 雨夜码头"}],
        },
        "characters": [
            {"name": "林砚", "role": "主角", "personality": "沉稳敏锐"},
            {"name": "老周", "role": "线人", "personality": "圆滑谨慎"},
        ],
        "world_setting": {
            "era": "1990年代",
            "location": "潮雾港城",
            "rules": ["港口夜晚实行宵禁"],
        },
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return novel_dir


# Distinct Chinese prose fixtures
_DIALOGUE_HEAVY_FIRST_PERSON = (
    "“别动！手举起来！”他冲我吼了一声！\n\n"
    "“冷静点，陈队。”我摊开双手，“账本不在我身上，你搜也没用！”\n\n"
    "“不在你身上在谁那儿？”他逼近两步，目光冷得发寒，“昨晚码头监控拍到你进过三号仓！”\n\n"
    "“我是去过，可我进去时门早就撬开了。”我往前迎了一步，“里面只剩一股焦糊味，还有半截湿透的麻绳。”\n\n"
    "“你少跟我绕弯子！”他猛地拍响铁桌，“明天太阳出来前，我要见到那份原件！”"
)

_LYRICAL_THIRD_PERSON = (
    "秋深时节，檐角悬着的铜铃在细雨里轻轻晃荡，发出清脆却孤单的叮当声，湿冷的雾气沿着青石阶一路漫进庭院，"
    "将石缝间滋生的青苔浸得发亮，空气里浮动着腐叶、泥土与远处灶膛飘来的柴火香气。\n\n"
    "沈知微站在回廊深处，望着院中那株老桂树在昏黄灯火下投出斑驳微光，冰凉的指尖轻轻抚过粗糙的朱漆木柱，"
    "听着雨点滴答落进蓄满落叶的陶缸，心底沉寂多年的往事随温热的茶香缓缓翻涌上来。\n\n"
    "廊外传来一阵沉闷的脚步声，她缓缓转过身，看见来人肩头濡湿、眉目隐在幽暗光影里，只低声问了一句，他便收起油纸伞立在檐下。"
)

_THIRD_PERSON_WITH_FIRST_PERSON_DIALOGUE = (
    "林砚推开沉重的铁门，他站在廊道阴影里打量着柜台后的掌柜，她正低头拨弄一枚冰凉的算盘珠子。\n\n"
    "“我今天必须拿到那份旧单据，我等不了明天，我也不打算再给他们留余地。”林砚压低声音说道，他把信封推到灯光底下。\n\n"
    "她抬起眼皮扫了他一眼，手指轻轻敲了敲昏黄的台面。“我劝你先看清楚印章再说话，我这里从不做亏本买卖。”他沉默片刻，终究没有再争辩。"
)

_AI_TIC_SAMPLE = (
    "这并不是一场普通的失踪案，而是早有预谋的清洗；老屋里没有哭喊，只有令人窒息的冷风。"
    "林砚并未急着推门，他未曾见过如此怪异的封条，也从未听说过这座码头曾留下如此清晰的血腥气味。"
    "柜台后并非空无一人，反而是堆满了潮湿发霉的旧卷宗；角落里没有灯光，只剩一缕微弱的灰影在墙面晃动。"
)


# ===========================================================================
# 1. Pure Quantitative Fingerprint Tests
# ===========================================================================


class TestExtractStyleFingerprint:
    def test_dialogue_heavy_vs_lyrical_descriptive_metrics(self):
        fp_dialog = extract_style_fingerprint(_DIALOGUE_HEAVY_FIRST_PERSON)
        fp_lyrical = extract_style_fingerprint(_LYRICAL_THIRD_PERSON)

        # Dialogue ratio clearly distinguishes dialogue-heavy vs descriptive prose
        assert fp_dialog["dialogue_ratio"] > 0.45
        assert fp_lyrical["dialogue_ratio"] < 0.05

        # Sentence length & cadence clearly separate short punchy vs lyrical long
        assert fp_dialog["avg_sentence_length"] < fp_lyrical["avg_sentence_length"]
        assert fp_dialog["exclamation_ratio"] > fp_lyrical["exclamation_ratio"]
        assert fp_lyrical["rhythm_label"] == "舒缓绵长"
        assert fp_dialog["rhythm_label"] == "短促凌厉"

        # Sensory density & 4-channel breakdown percentages sum cleanly to 100.0
        assert fp_lyrical["sensory_density"] > 20.0
        breakdown = fp_lyrical["sensory_breakdown"]
        assert set(breakdown.keys()) == {"视觉", "听觉", "嗅味觉", "触温觉"}
        for ch_stat in breakdown.values():
            assert ch_stat["count"] >= 1
            assert ch_stat["percentage"] > 0
        assert round(sum(v["percentage"] for v in breakdown.values()), 1) == 100.0

        # Structural counts
        assert fp_dialog["paragraph_count"] == 5
        assert fp_lyrical["paragraph_count"] == 3
        assert fp_dialog["sentence_count"] >= 8
        assert fp_dialog["avg_paragraph_sentences"] >= 1.0
        assert fp_dialog["sentence_length_std"] >= 0.0
        assert fp_dialog["char_count"] == len(_DIALOGUE_HEAVY_FIRST_PERSON.strip())

    def test_pov_detection_ignores_first_person_inside_dialogue(self):
        fp_first = extract_style_fingerprint(_DIALOGUE_HEAVY_FIRST_PERSON)
        fp_third = extract_style_fingerprint(_LYRICAL_THIRD_PERSON)
        fp_third_with_quoted_i = extract_style_fingerprint(
            _THIRD_PERSON_WITH_FIRST_PERSON_DIALOGUE
        )

        assert fp_first["pov_guess"] == "第一人称叙述"
        assert fp_third["pov_guess"] == "第三人称有限视角"
        assert fp_third_with_quoted_i["pov_guess"] == "第三人称有限视角"

    def test_mixed_cadence_detects_varied_rhythm(self):
        mixed_sample = (
            "门开了。\n"
            "走廊尽头那盏接触不良的白炽灯正嗡嗡作响，昏黄光线把墙壁上剥落的漆皮与潮湿水渍照得斑驳陆离，冷风贴着地面缓缓卷过。\n"
            "他停住。\n"
            "柜台后面堆满发黄的旧账本与锈迹斑斑的铁盒，空气里浮着一股陈年霉味和淡淡的铁锈气息，连呼吸都变得沉重起来。\n"
            "灯灭了。"
        )
        fp_mixed = extract_style_fingerprint(mixed_sample)
        assert fp_mixed["rhythm_label"] == "长短错落"
        assert fp_mixed["sentence_length_std"] >= 10.0

    def test_ai_tic_detection_counts_cliches(self):
        fp_tics = extract_style_fingerprint(_AI_TIC_SAMPLE)
        fp_clean = extract_style_fingerprint(_LYRICAL_THIRD_PERSON)

        # Sample contains: 并不是...而是, 没有...只有, 并未, 未曾, 并非...反而是, 没有...只剩 => >= 6
        assert fp_tics["ai_tic_count"] >= 6
        assert fp_clean["ai_tic_count"] == 0

    @pytest.mark.parametrize(
        "bad_input",
        [
            "",
            "   \n\t  ",
            "太短了。" * 10,  # 40 chars < 80
            "甲" * (MIN_SAMPLE_CHARS - 1),
            "乙" * (MAX_SAMPLE_CHARS + 1),
            None,
            12345,
        ],
    )
    def test_input_bounds_validation(self, bad_input: Any):
        with pytest.raises(ValueError):
            extract_style_fingerprint(bad_input)


# ===========================================================================
# 2. Exemplar Extraction Tests
# ===========================================================================


class TestExtractExemplarParagraphs:
    def test_merges_short_dialogue_lines_and_satisfies_min_count(self):
        exemplars = extract_exemplar_paragraphs(_DIALOGUE_HEAVY_FIRST_PERSON, max_count=3)
        assert 2 <= len(exemplars) <= 3
        assert all(len(p.strip()) >= 20 for p in exemplars)

    def test_splits_single_uninterrupted_paragraph_into_at_least_two(self):
        single_block = (
            "雨夜的港口笼罩在一层湿冷的白雾之中，货轮汽笛沉闷地响了两声。"
            "林砚收紧风衣领口，顺着锈迹斑斑的铁梯慢慢走下栈桥，脚底沾满冰凉的雨水。"
            "前方三号冷库的铁门虚掩着一条窄缝，昏黄灯光从缝里漏出来，映亮了地上一枚泛青的铜钥匙。"
            "他停住脚步侧耳倾听，仓库深处除了压缩机低沉的嗡嗡声外，隐约传来一声压抑的咳嗽。"
        )
        assert "\n" not in single_block
        exemplars = extract_exemplar_paragraphs(single_block, max_count=3)
        assert len(exemplars) >= 2
        assert all(len(p) > 0 for p in exemplars)


# ===========================================================================
# 3. Sample Style Analysis (Offline Rule & Fake LLM)
# ===========================================================================


class TestAnalyzeSampleStyle:
    def test_offline_rule_mode_produces_valid_style_bible(self):
        with patch(
            "src.novel.services.style_cloner._resolve_llm_client_with_error",
            return_value=(None, None),
        ):
            res = analyze_sample_style(
                _LYRICAL_THIRD_PERSON,
                genre="都市文学",
                style_name="literary.lyrical",
            )

        assert res["generation_mode"] == "offline_rule"
        assert res["notice"] == OFFLINE_RULE_NOTICE
        assert res["imitation_notes"]
        assert res["metrics"]["rhythm_label"] == "舒缓绵长"

        bible = StyleBible.model_validate(res["proposed_style_bible"])
        assert len(bible.exemplar_paragraphs) >= 2
        assert len(bible.voice_description) >= 5
        assert len(bible.anti_patterns) >= 2
        assert bible.register_style
        assert bible.dialogue_style

        # Quantitative targets should bracket actual metrics cleanly
        sl_lo, sl_hi = bible.quantitative_targets["avg_sentence_length"]
        assert sl_lo <= res["metrics"]["avg_sentence_length"] <= sl_hi
        dr_lo, dr_hi = bible.quantitative_targets["dialogue_ratio"]
        assert dr_lo <= res["metrics"]["dialogue_ratio"] <= dr_hi

    def test_all_curated_presets_analyze_cleanly_offline(self):
        assert len(SAMPLE_PRESETS) == 3
        with patch(
            "src.novel.services.style_cloner._resolve_llm_client_with_error",
            return_value=(None, None),
        ):
            for preset in SAMPLE_PRESETS:
                res = analyze_sample_style(
                    preset["sample_text"],
                    genre=preset["genre_hint"],
                )
                bible = StyleBible.model_validate(res["proposed_style_bible"])
                assert len(bible.exemplar_paragraphs) >= 2
                assert res["metrics"]["ai_tic_count"] == 0

    def test_fake_llm_synthesizes_fields_merged_with_exact_metrics(self):
        llm_payload = {
            "voice_description": "冷峻硬汉派第一人称悬疑语感，短句切镜凌厉，雨夜感官极具压迫感。",
            "narrative_pov": "第一人称硬汉贴身视角",
            "register_style": "干练克制的冷色调书面语，用铁锈、潮气与微光替代直白情绪播报。",
            "dialogue_style": "台词简短锋利带试探与反讽，忌冗长解释。",
            "anti_patterns": [
                "禁止使用「不是A而是B」排比句式",
                "禁止直白心理独白解释案情",
                "避免滥用感叹号",
            ],
            "imitation_notes": "保持第一人称冷静观察距离，每段控制在2-3句，多以湿冷与微光意象收束。",
        }
        fake_llm = _FakeLLM(
            reply=f"```json\n{json.dumps(llm_payload, ensure_ascii=False)}\n```"
        )

        res = analyze_sample_style(
            SAMPLE_PRESETS[0]["sample_text"],
            genre="悬疑推理",
            style_name="suspense.noir",
            llm_client=fake_llm,
        )

        assert res["generation_mode"] == "llm"
        assert res["notice"] == ""
        assert len(fake_llm.calls) == 1

        bible = StyleBible.model_validate(res["proposed_style_bible"])
        assert bible.voice_description == llm_payload["voice_description"]
        assert bible.narrative_pov == llm_payload["narrative_pov"]
        assert bible.register_style == llm_payload["register_style"]
        assert bible.dialogue_style == llm_payload["dialogue_style"]
        assert bible.anti_patterns == llm_payload["anti_patterns"]
        assert res["imitation_notes"] == llm_payload["imitation_notes"]
        # Exact quantitative targets & exemplars come from deterministic extractor
        assert len(bible.exemplar_paragraphs) >= 2
        assert "avg_sentence_length" in bible.quantitative_targets
        assert res["metrics"]["pov_guess"] == "第一人称叙述"

    def test_llm_error_falls_back_to_offline_fallback(self):
        broken_llm = _FakeLLM(reply="", should_raise=RuntimeError("API quota exceeded"))
        res = analyze_sample_style(
            SAMPLE_PRESETS[1]["sample_text"],
            genre="武侠",
            llm_client=broken_llm,
        )

        assert res["generation_mode"] == "offline_fallback"
        assert "API quota exceeded" in res["notice"]
        bible = StyleBible.model_validate(res["proposed_style_bible"])
        assert len(bible.exemplar_paragraphs) >= 2


# ===========================================================================
# 4. Atomic Persistence Tests
# ===========================================================================


class TestAtomicPersistence:
    def test_save_and_reset_preserve_other_novel_fields(self, tmp_path: Path):
        novel_id = "novel_atomic_1"
        novel_dir = _create_novel_project(tmp_path, novel_id)
        before = json.loads((novel_dir / "novel.json").read_text(encoding="utf-8"))

        with patch(
            "src.novel.services.style_cloner._resolve_llm_client_with_error",
            return_value=(None, None),
        ):
            analyzed = analyze_sample_style(SAMPLE_PRESETS[0]["sample_text"])

        saved = save_project_style_bible(
            str(tmp_path),
            novel_id,
            analyzed["proposed_style_bible"],
            cloned_from_sample=True,
            imitation_notes=analyzed["imitation_notes"],
            metrics=analyzed["metrics"],
        )

        after_save = json.loads((novel_dir / "novel.json").read_text(encoding="utf-8"))
        assert after_save["style_bible"] == saved["style_bible"]
        assert after_save["style_clone_meta"]["cloned_from_sample"] is True
        assert after_save["style_clone_meta"]["metrics"]["pov_guess"] == "第一人称叙述"
        # Unrelated novel.json fields remain intact
        assert after_save["outline"] == before["outline"]
        assert after_save["characters"] == before["characters"]
        assert after_save["world_setting"] == before["world_setting"]
        assert after_save["title"] == before["title"]

        # Read back via get_project_style_bible
        loaded = get_project_style_bible(str(tmp_path), novel_id)
        assert loaded["style_bible"]["voice_description"] == saved["style_bible"]["voice_description"]
        assert len(loaded["presets"]) == 3

        # Reset atomically
        reset_res = reset_project_style_bible(str(tmp_path), novel_id)
        assert reset_res["style_bible"] is None
        assert reset_res["style_clone_meta"] is None

        after_reset = json.loads((novel_dir / "novel.json").read_text(encoding="utf-8"))
        assert after_reset["style_bible"] is None
        assert "style_clone_meta" not in after_reset
        assert after_reset["outline"] == before["outline"]
        assert after_reset["characters"] == before["characters"]
        assert after_reset["world_setting"] == before["world_setting"]

    def test_missing_novel_raises_file_not_found(self, tmp_path: Path):
        with pytest.raises(FileNotFoundError):
            get_project_style_bible(str(tmp_path), "does_not_exist")
        with pytest.raises(FileNotFoundError):
            reset_project_style_bible(str(tmp_path), "does_not_exist")


# ===========================================================================
# 5. FastAPI Router Tests (mounting style_bible_routes.router directly)
# ===========================================================================


class TestStyleBibleRoutes:
    def test_get_returns_default_and_presets(
        self, tmp_path: Path, style_api_client: TestClient
    ):
        _create_novel_project(tmp_path, "novel_api_1")

        resp = style_api_client.get("/api/novels/novel_api_1/style-bible")
        assert resp.status_code == 200
        body = resp.json()
        assert body["novel_id"] == "novel_api_1"
        assert body["genre"] == "悬疑推理"
        assert body["style_name"] == "suspense.noir"
        assert body["style_bible"] is None
        assert body["style_clone_meta"] is None
        assert len(body["presets"]) == 3

    def test_post_analyze_preview_and_apply_immediately(
        self, tmp_path: Path, style_api_client: TestClient
    ):
        novel_dir = _create_novel_project(tmp_path, "novel_api_2")

        with patch(
            "src.novel.services.style_cloner._resolve_llm_client_with_error",
            return_value=(None, None),
        ):
            # 1) Preview only (apply_immediately=False)
            resp_preview = style_api_client.post(
                "/api/novels/novel_api_2/style-bible/analyze-sample",
                json={
                    "sample_text": SAMPLE_PRESETS[2]["sample_text"],
                    "apply_immediately": False,
                },
            )
            assert resp_preview.status_code == 200
            preview_body = resp_preview.json()
            assert preview_body["status"] == "ok"
            assert preview_body["applied"] is False
            assert preview_body["generation_mode"] == "offline_rule"
            assert StyleBible.model_validate(preview_body["proposed_style_bible"])

            # Verify novel.json was NOT modified in preview mode
            disk_after_preview = json.loads(
                (novel_dir / "novel.json").read_text(encoding="utf-8")
            )
            assert disk_after_preview.get("style_bible") is None

            # 2) Apply immediately (apply_immediately=True)
            resp_apply = style_api_client.post(
                "/api/novels/novel_api_2/style-bible/analyze-sample",
                json={
                    "sample_text": SAMPLE_PRESETS[0]["sample_text"],
                    "apply_immediately": True,
                },
            )
            assert resp_apply.status_code == 200
            apply_body = resp_apply.json()
            assert apply_body["applied"] is True

            disk_after_apply = json.loads(
                (novel_dir / "novel.json").read_text(encoding="utf-8")
            )
            assert disk_after_apply["style_bible"] is not None
            assert disk_after_apply["style_clone_meta"]["cloned_from_sample"] is True
            assert disk_after_apply["characters"][0]["name"] == "林砚"

    def test_post_analyze_short_sample_returns_400(
        self, tmp_path: Path, style_api_client: TestClient
    ):
        _create_novel_project(tmp_path, "novel_api_short")
        resp = style_api_client.post(
            "/api/novels/novel_api_short/style-bible/analyze-sample",
            json={"sample_text": "太短了，只有十几个字。"},
        )
        assert resp.status_code == 400

    def test_post_analyze_propagates_and_clears_x_api_keys(
        self, tmp_path: Path, style_api_client: TestClient
    ):
        _create_novel_project(tmp_path, "novel_api_keys")
        observed_keys: dict[str, str] = {}

        def _fake_analyze(sample_text: str, *, genre: str = "", style_name: str = ""):
            observed_keys.update(get_thread_keys())
            return {
                "metrics": extract_style_fingerprint(sample_text),
                "proposed_style_bible": StyleBible(
                    quantitative_targets={"avg_sentence_length": [10, 20]},
                    voice_description="测试密钥透传语感描述",
                    exemplar_paragraphs=extract_exemplar_paragraphs(sample_text),
                ).model_dump(),
                "imitation_notes": "测试",
                "generation_mode": "llm",
                "notice": "",
            }

        with patch(
            "src.api.style_bible_routes.analyze_sample_style",
            side_effect=_fake_analyze,
        ):
            resp = style_api_client.post(
                "/api/novels/novel_api_keys/style-bible/analyze-sample",
                headers={"X-Api-Keys": json.dumps({"DEEPSEEK_API_KEY": "sk-test-v50"})},
                json={"sample_text": SAMPLE_PRESETS[0]["sample_text"]},
            )

        assert resp.status_code == 200
        assert observed_keys.get("DEEPSEEK_API_KEY") == "sk-test-v50"
        assert get_thread_keys() == {}

    def test_put_valid_and_422_invalid_and_delete(
        self, tmp_path: Path, style_api_client: TestClient
    ):
        _create_novel_project(tmp_path, "novel_api_put")

        # Invalid schema: only 1 exemplar_paragraph + inverted target range -> 422
        resp_bad = style_api_client.put(
            "/api/novels/novel_api_put/style-bible",
            json={
                "style_bible": {
                    "quantitative_targets": {"avg_sentence_length": [30, 10]},
                    "voice_description": "短",
                    "exemplar_paragraphs": ["只有一段范例"],
                }
            },
        )
        assert resp_bad.status_code == 422

        # Valid StyleBible -> 200
        valid_bible = {
            "quantitative_targets": {
                "avg_sentence_length": [12.0, 22.0],
                "dialogue_ratio": [0.2, 0.45],
            },
            "voice_description": "冷峻克制的硬汉派悬疑叙事，注重雨夜质感与潜台词交锋。",
            "narrative_pov": "第一人称贴身视角",
            "register_style": "书面凝练，杜绝网络口水话",
            "dialogue_style": "短促锋利、点到为止",
            "exemplar_paragraphs": [
                "雨点敲在挡风玻璃上，像一把撒出去的碎铁钉。我把桑塔纳停在码头货仓外头，手背被绿光映得发青。",
                "老周靠在三号门边，手里转着一枚铜钥匙，声音沙哑得像砂纸磨过木头。“你迟到了七分钟。”",
            ],
            "anti_patterns": ["禁用不是A而是B排比"],
        }
        resp_ok = style_api_client.put(
            "/api/novels/novel_api_put/style-bible",
            json={
                "style_bible": valid_bible,
                "imitation_notes": "人工精修后保存",
                "cloned_from_sample": True,
            },
        )
        assert resp_ok.status_code == 200
        put_body = resp_ok.json()
        assert put_body["status"] == "ok"
        assert put_body["style_bible"]["voice_description"] == valid_bible["voice_description"]
        assert put_body["style_clone_meta"]["imitation_notes"] == "人工精修后保存"

        # GET reflects saved StyleBible
        resp_get = style_api_client.get("/api/novels/novel_api_put/style-bible")
        assert resp_get.status_code == 200
        assert resp_get.json()["style_bible"]["narrative_pov"] == "第一人称贴身视角"

        # DELETE resets cleanly
        resp_del = style_api_client.delete("/api/novels/novel_api_put/style-bible")
        assert resp_del.status_code == 200
        assert resp_del.json()["style_bible"] is None
        assert resp_del.json()["style_clone_meta"] is None

        resp_get_after = style_api_client.get("/api/novels/novel_api_put/style-bible")
        assert resp_get_after.status_code == 200
        assert resp_get_after.json()["style_bible"] is None

    def test_404_missing_novel_and_400_invalid_id(
        self, style_api_client: TestClient
    ):
        # 404 on missing novel
        assert style_api_client.get("/api/novels/missing_novel_404/style-bible").status_code == 404
        assert (
            style_api_client.post(
                "/api/novels/missing_novel_404/style-bible/analyze-sample",
                json={"sample_text": SAMPLE_PRESETS[0]["sample_text"]},
            ).status_code
            == 404
        )
        assert (
            style_api_client.put(
                "/api/novels/missing_novel_404/style-bible",
                json={"style_bible": {}},
            ).status_code
            == 404
        )
        assert style_api_client.delete("/api/novels/missing_novel_404/style-bible").status_code == 404

        # 400 on invalid ID (fails _SAFE_ID_RE)
        bad_id = "bad..id$!"
        assert style_api_client.get(f"/api/novels/{bad_id}/style-bible").status_code == 400
        assert (
            style_api_client.post(
                f"/api/novels/{bad_id}/style-bible/analyze-sample",
                json={"sample_text": SAMPLE_PRESETS[0]["sample_text"]},
            ).status_code
            == 400
        )
        assert (
            style_api_client.put(
                f"/api/novels/{bad_id}/style-bible",
                json={"style_bible": {}},
            ).status_code
            == 400
        )
        assert style_api_client.delete(f"/api/novels/{bad_id}/style-bible").status_code == 400
