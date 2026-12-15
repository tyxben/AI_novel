"""离线全链路测试：d1-2B 原生视觉质检 + EvaluateQualityTool 集成 + 小说一键转漫剧分镜 + REST 路由。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from src.api import helpers as api_helpers
from src.api.storyboard_routes import router as storyboard_router
from src.novel.services.decision_gate import ChoiceDecision
from src.tools.evaluate_quality_tool import EvaluateQualityTool
from src.video.d1_vision_qc import (
    evaluate_frame_with_d1,
    route_shot_motion_with_d1,
)
from src.video.novel_to_storyboard import (
    ChapterStoryboard,
    build_character_anchors,
    generate_chapter_storyboard,
    load_storyboard,
    regenerate_shot_image,
    save_storyboard,
)


# ---------------------------------------------------------------------------
# Fakes & Fixtures
# ---------------------------------------------------------------------------


class FakeDecisionGate:
    """离线可编程 Fake DecisionGate，模拟 d1-2B 原生 evaluate(media=[img]) 与 choice()。"""

    def __init__(
        self,
        *,
        vision_answers: dict[str, dict[str, Any]] | None = None,
        latency_ms: float = 72.5,
        raise_on_choice: bool = False,
        raise_on_evaluate: bool = False,
    ) -> None:
        self.vision_answers = vision_answers or {
            "matches_prompt": {"noul": 0.92},
            "no_anatomy_defect": {"noul": 0.90},
            "no_garbled_text": {"noul": 0.95},
            "visual_appeal": {
                "score": 3,
                "probabilities": {"0": 0.02, "1": 0.05, "2": 0.23, "3": 0.70},
                "legend": {
                    "0": "粗糙崩坏",
                    "1": "普通可用",
                    "2": "构图精良",
                    "3": "电影级大片",
                },
            },
        }
        self.latency_ms = latency_ms
        self.raise_on_choice = raise_on_choice
        self.raise_on_evaluate = raise_on_evaluate
        self.evaluate_calls: list[dict[str, Any]] = []
        self.choice_calls: list[dict[str, Any]] = []

    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        media: Any = None,
    ) -> tuple[dict[str, dict[str, Any]], float]:
        self.evaluate_calls.append({
            "state": state,
            "questions": questions,
            "media": media,
        })
        if self.raise_on_evaluate:
            raise RuntimeError("simulated d1 inference failure")
        return dict(self.vision_answers), self.latency_ms

    def choice(
        self,
        context: str,
        question: str,
        options: Any,
    ) -> ChoiceDecision:
        self.choice_calls.append({
            "context": context,
            "question": question,
            "options": options,
        })
        if self.raise_on_choice:
            raise RuntimeError("simulated choice failure")
        is_action = any(
            kw in context
            for kw in ("挥剑", "劈砍", "爆炸", "追杀", "激战", "剑气", "崩塌", "雷霆")
        )
        best = "ai_video" if is_action else "static_ken_burns"
        return ChoiceDecision(
            best_index=1 if is_action else 0,
            best_option=best,
            probs={
                "static_ken_burns": 0.12 if is_action else 0.88,
                "ai_video": 0.88 if is_action else 0.12,
            },
            confidence=0.88,
            latency_ms=42.0,
        )


class FakeImageGenerator:
    """离线假生图器：生成纯色 RGB PIL 内存小图并记录调用 prompt。"""

    def __init__(self, color: tuple[int, int, int] = (40, 90, 160)) -> None:
        self.color = color
        self.prompts: list[str] = []

    def generate(self, prompt: str) -> Image.Image:
        self.prompts.append(prompt)
        return Image.new("RGB", (64, 96), color=self.color)


@pytest.fixture
def sample_png(tmp_path: Path) -> Path:
    """生成 RGBA 小图以顺带测试 RGB 自动转换。"""
    p = tmp_path / "frame.png"
    img = Image.new("RGBA", (48, 64), color=(120, 180, 220, 255))
    img.save(p, format="PNG")
    return p


@pytest.fixture
def sample_novel_dir(tmp_path: Path) -> Path:
    """创建包含 novel.json 与第 1 章文本/元数据的测试小说目录。"""
    novel_dir = tmp_path / "workspace" / "novels" / "novel_xianxia_01"
    (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)

    novel_data = {
        "novel_id": "novel_xianxia_01",
        "title": "霜剑问道",
        "genre": "国风仙侠",
        "characters": [
            {
                "name": "沈砚",
                "alias": ["砚公子"],
                "gender": "男",
                "age": 22,
                "occupation": "落魄剑修",
                "role": "主角",
                "appearance": {
                    "height": "180cm",
                    "build": "清瘦挺拔",
                    "hair": "墨色长发高束",
                    "eyes": "寒星般冷冽眼眸",
                    "clothing_style": "洗白玄青道袍",
                    "distinctive_features": ["左眉浅疤", "背负缺口古剑"],
                },
            },
            {
                "name": "林青鸾",
                "alias": ["青鸾"],
                "gender": "女",
                "age": 20,
                "occupation": "丹宗弟子",
                "role": "女主",
                "appearance": {
                    "height": "166cm",
                    "build": "纤细灵动",
                    "hair": "青丝垂肩配玉簪",
                    "eyes": "琥珀色杏眼",
                    "clothing_style": "月白流云广袖裙",
                    "distinctive_features": ["腰佩青铜药葫芦"],
                },
            },
            {
                "name": "幽冥老祖",
                "alias": [],
                "gender": "男",
                "age": 400,
                "occupation": "魔道巨擘",
                "role": "反派",
                "appearance": {
                    "height": "190cm",
                    "build": "枯瘦如柴",
                    "hair": "白发披散",
                    "eyes": "赤红瞳孔",
                    "clothing_style": "血纹黑袍",
                    "distinctive_features": ["枯骨权杖"],
                },
            },
        ],
        "outline": {
            "chapters": [
                {"chapter_number": 1, "title": "寒山试剑"},
            ]
        },
    }
    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    chapter_text = "\n\n".join([
        "暮雪覆盖寒山古道，山风卷起碎冰掠过断碑，整座宗门遗迹笼罩在苍青色残阳之中。",
        "沈砚独自立在石阶尽头，指尖缓缓摩挲着背后那柄布满缺口的旧剑，神色沉静如水。",
        "“砚公子，你当真要在今夜闯入剑冢？”林青鸾提着灯笼从梅林深处走来，眉间满是忧色。",
        "沈砚没有回头，只淡声道：“三年前师门血案的真相，就埋在这石门之后。”",
        "话音未落，地底骤然传来雷霆般的轰鸣，数十道赤红剑气破土而出，将石阶瞬间炸裂！",
        "三名黑衣死士凌空扑下，沈砚反手拔剑挥剑横扫，霜白剑光与刀锋在半空剧烈交锋、火星四溅。",
        "林青鸾迅速甩出数枚青色丹丸，药雾化作屏障挡住背后偷袭，两人背靠背在激战中杀出缺口。",
        "石门在崩塌声中缓缓裂开一道缝隙，一只苍白却戴着师父玉扳指的手，竟从黑暗里伸了出来！",
    ])
    (novel_dir / "chapters" / "chapter_001.txt").write_text(
        chapter_text, encoding="utf-8"
    )
    (novel_dir / "chapters" / "chapter_001.json").write_text(
        json.dumps(
            {
                "chapter_number": 1,
                "title": "寒山试剑",
                "full_text": chapter_text,
                "word_count": len(chapter_text),
                "handoff": {
                    "end_hook": "石门裂缝里伸出戴着师父玉扳指的苍白之手",
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return novel_dir


# ---------------------------------------------------------------------------
# 1. d1_vision_qc Tests
# ---------------------------------------------------------------------------


class TestD1VisionQC:
    def test_evaluate_frame_high_score_pass(self, sample_png: Path):
        gate = FakeDecisionGate()
        res = evaluate_frame_with_d1(
            sample_png,
            "国风仙侠，沈砚立于雪山古道，电影级光影",
            decision_gate=gate,
            pass_threshold=6.5,
        )

        assert res["backend"] == "d1_vision"
        assert res["passed"] is True
        assert res["score"] >= 8.5
        assert res["latency_ms"] == pytest.approx(72.5)
        assert "通过" in res["feedback"]
        assert set(res["details"].keys()) >= {
            "matches_prompt",
            "no_anatomy_defect",
            "no_garbled_text",
            "visual_appeal",
            "visual_appeal_norm",
        }

        # 确认单次前向并发 4 问且图片已转 RGB
        assert len(gate.evaluate_calls) == 1
        call = gate.evaluate_calls[0]
        assert set(call["questions"].keys()) == {
            "matches_prompt",
            "no_anatomy_defect",
            "no_garbled_text",
            "visual_appeal",
        }
        assert call["questions"]["visual_appeal"]["type"] == "score"
        assert call["questions"]["visual_appeal"]["criteria"] == [
            "粗糙崩坏",
            "普通可用",
            "构图精良",
            "电影级大片",
        ]
        assert len(call["media"]) == 1
        assert isinstance(call["media"][0], Image.Image)
        assert call["media"][0].mode == "RGB"

    def test_evaluate_frame_anatomy_defect_fails(self, sample_png: Path):
        bad_gate = FakeDecisionGate(
            vision_answers={
                "matches_prompt": {"noul": 0.72},
                "no_anatomy_defect": {"noul": 0.12},
                "no_garbled_text": {"noul": 0.85},
                "visual_appeal": {
                    "probabilities": {"0": 0.60, "1": 0.30, "2": 0.10, "3": 0.0},
                },
            }
        )
        res = evaluate_frame_with_d1(
            sample_png,
            "青年剑修特写",
            decision_gate=bad_gate,
            pass_threshold=6.5,
        )
        assert res["passed"] is False
        assert res["score"] < 6.5
        assert "人物五官或手部肢体存在崩坏风险" in res["feedback"]
        assert res["details"]["no_anatomy_defect"] == pytest.approx(0.12)

    def test_evaluate_frame_missing_image_raises(self, tmp_path: Path):
        gate = FakeDecisionGate()
        with pytest.raises(FileNotFoundError):
            evaluate_frame_with_d1(tmp_path / "missing.png", "prompt", decision_gate=gate)

    def test_evaluate_frame_no_gate_raises_clear_error(self, sample_png: Path):
        with patch("src.video.d1_vision_qc.load_default_decision_gate", return_value=None):
            with pytest.raises(RuntimeError, match="d1 DecisionGate 未启用"):
                evaluate_frame_with_d1(sample_png, "prompt", decision_gate=None)

    def test_route_shot_motion_with_d1_and_rule_fallback(self):
        gate = FakeDecisionGate()
        r_action = route_shot_motion_with_d1(
            "沈砚反手挥剑劈砍，剑气轰然炸裂！",
            "动态打斗镜头",
            decision_gate=gate,
        )
        assert r_action["asset_mode"] == "ai_video"
        assert r_action["source"] == "d1"
        assert r_action["confidence"] == pytest.approx(0.88)

        r_calm = route_shot_motion_with_d1(
            "暮雪静静飘落，二人相对无言。",
            "远景空镜，柔和光线",
            decision_gate=gate,
        )
        assert r_calm["asset_mode"] == "static_ken_burns"
        assert r_calm["source"] == "d1"

        # 无 gate 规则路由
        r_rule_action = route_shot_motion_with_d1(
            "敌人疯狂追杀，建筑在爆炸中崩塌！",
            "激烈追逐画面",
            decision_gate=None,
        )
        assert r_rule_action["asset_mode"] == "ai_video"
        assert r_rule_action["source"] == "rule"

        r_rule_calm = route_shot_motion_with_d1(
            "茶烟袅袅，她在窗边思索往事。",
            "室内暖光近景",
            decision_gate=None,
        )
        assert r_rule_calm["asset_mode"] == "static_ken_burns"
        assert r_rule_calm["source"] == "rule"

        # gate 抛异常时平滑回退 rule
        broken_gate = FakeDecisionGate(raise_on_choice=True)
        r_fallback = route_shot_motion_with_d1(
            "两人展开激战，挥剑对轰",
            "动作场景",
            decision_gate=broken_gate,
        )
        assert r_fallback["asset_mode"] == "ai_video"
        assert r_fallback["source"] == "rule"


# ---------------------------------------------------------------------------
# 2. EvaluateQualityTool Integration Tests
# ---------------------------------------------------------------------------


class TestEvaluateQualityToolD1:
    def test_provider_d1_uses_d1_vision(self, sample_png: Path):
        gate = FakeDecisionGate()
        cfg = {
            "agent": {
                "quality_check": {
                    "enabled": True,
                    "threshold": 6.5,
                    "vision_provider": "d1",
                }
            }
        }
        tool = EvaluateQualityTool(cfg, decision_gate=gate)
        res = tool.run(sample_png, "雪山剑修", "国风仙侠电影感，雪山剑修")

        assert res["passed"] is True
        assert res["score"] >= 8.5
        assert res["backend"] == "d1_vision"
        assert "composition" in res and "text_match" in res and "consistency" in res
        assert len(gate.evaluate_calls) == 1

    def test_provider_auto_falls_back_to_vision_llm_when_d1_unavailable(
        self, sample_png: Path
    ):
        cfg = {
            "agent": {
                "quality_check": {
                    "enabled": True,
                    "threshold": 6.0,
                    "vision_provider": "auto",
                }
            }
        }
        tool = EvaluateQualityTool(cfg)
        mock_llm = MagicMock()
        mock_llm.invoke.return_value = MagicMock(
            content='{"score": 8.2, "composition": 1.8, "clarity": 1.7, "text_match": 2.5, "color": 1.5, "consistency": 0.7, "feedback": "fallback ok"}'
        )

        with (
            patch("src.video.d1_vision_qc.load_default_decision_gate", return_value=None),
            patch.object(tool, "_get_vision_llm", return_value=mock_llm),
        ):
            res = tool.run(sample_png, "原文", "scene prompt")

        assert res["score"] == pytest.approx(8.2)
        assert res["passed"] is True
        assert res["feedback"] == "fallback ok"

    def test_provider_d1_error_falls_back_to_vision_llm(self, sample_png: Path):
        broken_gate = FakeDecisionGate(raise_on_evaluate=True)
        cfg = {
            "agent": {
                "quality_check": {
                    "enabled": True,
                    "threshold": 6.0,
                    "vision_provider": "d1",
                }
            }
        }
        tool = EvaluateQualityTool(cfg, decision_gate=broken_gate)
        mock_llm = MagicMock()
        mock_llm.invoke.return_value = MagicMock(
            content='{"score": 7.1, "feedback": "openai backup"}'
        )

        with patch.object(tool, "_get_vision_llm", return_value=mock_llm):
            res = tool.run(sample_png, "原文", "prompt")

        assert res["score"] == pytest.approx(7.1)
        assert res["passed"] is True
        assert res["feedback"] == "openai backup"


# ---------------------------------------------------------------------------
# 3. Novel -> Storyboard Engine Tests
# ---------------------------------------------------------------------------


class TestNovelToStoryboard:
    def test_build_character_anchors_filters_appearing_only(self, sample_novel_dir: Path):
        novel_data = json.loads(
            (sample_novel_dir / "novel.json").read_text(encoding="utf-8")
        )
        ch_text = (sample_novel_dir / "chapters" / "chapter_001.txt").read_text(
            encoding="utf-8"
        )
        anchors = build_character_anchors(novel_data, ch_text)
        names = [a.name for a in anchors]

        assert "沈砚" in names
        assert "林青鸾" in names
        # 幽冥老祖未在本章出场，不应污染定妆锚点
        assert "幽冥老祖" not in names

        shen = next(a for a in anchors if a.name == "沈砚")
        assert "洗白玄青道袍" in shen.appearance_prompt
        assert "缺口古剑" in shen.appearance_prompt
        assert "22岁" in shen.appearance_prompt

    def test_generate_storyboard_rule_mode_anchors_and_persistence(
        self, sample_novel_dir: Path
    ):
        gate = FakeDecisionGate()
        sb = generate_chapter_storyboard(
            sample_novel_dir,
            1,
            target_shots=6,
            style="国风仙侠电影感",
            decision_gate=gate,
            llm_client=None,
        )

        assert sb.novel_id == "novel_xianxia_01"
        assert sb.chapter_number == 1
        assert sb.title == "寒山试剑"
        assert sb.aspect_ratio == "9:16"
        assert len(sb.shots) == 6
        assert len(sb.character_anchors) == 2

        anchor_map = {a.name: a.appearance_prompt for a in sb.character_anchors}
        # 每个有角色出场的镜头，其 visual_prompt 必须自动注入定妆锚点
        shots_with_chars = [s for s in sb.shots if s.characters_in_shot]
        assert len(shots_with_chars) >= 2
        for shot in shots_with_chars:
            for c_name in shot.characters_in_shot:
                assert anchor_map[c_name] in shot.visual_prompt

        # 动静路由应同时存在 ai_video（打斗/炸裂）和 static_ken_burns（开篇/对话）
        modes = {s.asset_mode for s in sb.shots}
        assert "ai_video" in modes
        assert "static_ken_burns" in modes
        assert all(s.motion_reason for s in sb.shots)

        # 验证已落盘且可读回
        saved_path = sample_novel_dir / "storyboards" / "chapter_001.json"
        assert saved_path.exists()
        reloaded = load_storyboard(sample_novel_dir, 1)
        assert reloaded is not None
        assert reloaded.model_dump() == sb.model_dump()

    def test_generate_storyboard_llm_mode_enforces_anchors(self, sample_novel_dir: Path):
        fake_llm = MagicMock()
        fake_llm.chat.return_value = MagicMock(
            content=json.dumps(
                [
                    {
                        "narration": "沈砚立于雪中拔剑。",
                        "visual_prompt": "国风仙侠，雪夜古道，沈砚拔剑",
                        "camera": "特写",
                        "characters_in_shot": ["沈砚"],
                        "duration_sec": 4.0,
                    },
                    {
                        "narration": "剑气激荡，石阶炸裂！",
                        "visual_prompt": "赤红剑气轰鸣爆炸",
                        "camera": "低机位仰拍",
                        "characters_in_shot": [],
                        "duration_sec": 5.0,
                    },
                ],
                ensure_ascii=False,
            )
        )

        sb = generate_chapter_storyboard(
            sample_novel_dir,
            1,
            target_shots=4,
            llm_client=fake_llm,
        )
        assert len(sb.shots) == 2
        # 即使 LLM 输出的 visual_prompt 没写定妆词，引擎也必须自动补齐
        assert "洗白玄青道袍" in sb.shots[0].visual_prompt
        assert sb.shots[1].asset_mode == "ai_video"

    def test_regenerate_shot_image_saves_png_and_runs_d1_qc(
        self, sample_novel_dir: Path
    ):
        generate_chapter_storyboard(sample_novel_dir, 1, target_shots=4)
        fake_gen = FakeImageGenerator(color=(10, 120, 200))
        gate = FakeDecisionGate()

        updated_shot = regenerate_shot_image(
            sample_novel_dir,
            1,
            2,
            custom_prompt="自定义高清特写：沈砚雪中持剑凝视前方",
            image_gen=fake_gen,
            decision_gate=gate,
        )

        assert updated_shot.shot_id == 2
        assert updated_shot.visual_prompt == "自定义高清特写：沈砚雪中持剑凝视前方"
        assert fake_gen.prompts == ["自定义高清特写：沈砚雪中持剑凝视前方"]
        assert updated_shot.image_path is not None
        img_file = Path(updated_shot.image_path)
        assert img_file.exists()
        assert img_file.name == "chapter_001_shot_02.png"

        assert updated_shot.qc_score is not None and updated_shot.qc_score >= 8.5
        assert updated_shot.qc_passed is True
        assert "通过" in updated_shot.qc_feedback

        # 再次读盘确认持久化成功
        reloaded = load_storyboard(sample_novel_dir, 1)
        assert reloaded is not None
        s2 = next(s for s in reloaded.shots if s.shot_id == 2)
        assert s2.qc_score == updated_shot.qc_score
        assert s2.qc_passed is True
        assert s2.image_path == str(img_file)


# ---------------------------------------------------------------------------
# 4. Storyboard FastAPI Routes Contract Tests
# ---------------------------------------------------------------------------


@pytest.fixture
def storyboard_client(sample_novel_dir: Path):
    """独立挂载 storyboard_router 的 TestClient（不改动 app.py）。"""
    workspace_root = sample_novel_dir.parent.parent
    prev_ws = api_helpers.get_workspace()
    api_helpers.set_workspace(str(workspace_root))

    app = FastAPI()
    app.include_router(storyboard_router)
    client = TestClient(app)
    try:
        yield client, sample_novel_dir
    finally:
        api_helpers.set_workspace(prev_ws)


class TestStoryboardRoutes:
    def test_full_storyboard_rest_lifecycle(self, storyboard_client):
        client, novel_dir = storyboard_client
        nid = "novel_xianxia_01"

        # 1. GET 未生成前
        r0 = client.get(f"/api/novels/{nid}/chapters/1/storyboard")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["novel_id"] == nid
        assert d0["chapter_number"] == 1
        assert d0["exists"] is False
        assert d0["storyboard"] is None
        assert (
            d0["shot_image_base_url"]
            == f"/api/novels/{nid}/chapters/1/storyboard/shots"
        )

        # 2. POST generate（支持 JSON 参数）
        with patch(
            "src.api.storyboard_routes.load_default_decision_gate",
            return_value=FakeDecisionGate(),
        ):
            r_gen = client.post(
                f"/api/novels/{nid}/chapters/1/storyboard/generate",
                json={"target_shots": 5, "style": "水墨国风电影感", "use_decision_gate": True},
            )
        assert r_gen.status_code == 200
        gen_data = r_gen.json()
        assert gen_data["status"] == "ok"
        sb_dict = gen_data["storyboard"]
        assert len(sb_dict["shots"]) == 5
        assert sb_dict["style"] == "水墨国风电影感"

        # 3. GET 生成后 exists=True
        r1 = client.get(f"/api/novels/{nid}/chapters/1/storyboard")
        assert r1.status_code == 200
        assert r1.json()["exists"] is True
        assert len(r1.json()["storyboard"]["shots"]) == 5

        # 4. PUT 保存前端编辑后的分镜表
        sb_dict["shots"][0]["narration"] = "编辑后的开篇旁白：寒山残雪，风云欲来。"
        sb_dict["shots"][0]["asset_mode"] = "ai_video"
        r_put = client.put(
            f"/api/novels/{nid}/chapters/1/storyboard",
            json={"storyboard": sb_dict},
        )
        assert r_put.status_code == 200
        assert (
            r_put.json()["storyboard"]["shots"][0]["narration"]
            == "编辑后的开篇旁白：寒山残雪，风云欲来。"
        )
        assert r_put.json()["storyboard"]["shots"][0]["asset_mode"] == "ai_video"

        # 5. POST regenerate-image（注入 Fake 生图器 + Fake d1 gate）
        fake_gen = FakeImageGenerator(color=(180, 60, 40))
        fake_gate = FakeDecisionGate()
        with (
            patch("src.config_manager.load_config", return_value={"imagegen": {"backend": "siliconflow"}}),
            patch("src.imagegen.image_generator.create_image_generator", return_value=fake_gen),
            patch("src.api.storyboard_routes.load_default_decision_gate", return_value=fake_gate),
        ):
            r_img = client.post(
                f"/api/novels/{nid}/chapters/1/storyboard/shots/1/regenerate-image",
                json={"visual_prompt": "雪夜残阳下的寒山古道", "run_d1_qc": True},
            )
        assert r_img.status_code == 200
        shot_data = r_img.json()["shot"]
        assert shot_data["shot_id"] == 1
        assert shot_data["visual_prompt"] == "雪夜残阳下的寒山古道"
        assert shot_data["qc_passed"] is True
        assert shot_data["qc_score"] >= 8.5

        # 6. GET shot image 返回 PNG
        r_png = client.get(
            f"/api/novels/{nid}/chapters/1/storyboard/shots/1/image"
        )
        assert r_png.status_code == 200
        assert r_png.headers["content-type"].startswith("image/png")
        assert r_png.content[:8] == b"\x89PNG\r\n\x1a\n"

        # 未生成的 shot 返回 404
        r_png_missing = client.get(
            f"/api/novels/{nid}/chapters/1/storyboard/shots/99/image"
        )
        assert r_png_missing.status_code == 404

        # 7. POST render 导出脚本并提交 video_generate 任务
        with patch(
            "src.api.storyboard_routes.submit_to_queue",
            return_value="task_storyboard_123",
        ) as mock_submit:
            r_render = client.post(
                f"/api/novels/{nid}/chapters/1/storyboard/render",
                headers={"X-Api-Keys": json.dumps({"SILICONFLOW_API_KEY": "sk-test"})},
            )
        assert r_render.status_code == 200
        render_data = r_render.json()
        assert render_data["status"] == "queued"
        assert render_data["task_id"] == "task_storyboard_123"
        script_path = Path(render_data["script_path"])
        assert script_path.exists()
        assert script_path == novel_dir / "storyboards" / "chapter_001_script.txt"
        script_content = script_path.read_text(encoding="utf-8")
        assert "编辑后的开篇旁白：寒山残雪，风云欲来。" in script_content

        mock_submit.assert_called_once()
        task_type_arg, params_arg = mock_submit.call_args.args[:2]
        assert task_type_arg == "video_generate"
        assert params_arg["input_file"] == str(script_path)
        assert mock_submit.call_args.kwargs["keys"] == {"SILICONFLOW_API_KEY": "sk-test"}

    def test_generate_accepts_empty_post_body(self, storyboard_client):
        client, _ = storyboard_client
        with patch(
            "src.api.storyboard_routes.load_default_decision_gate",
            return_value=None,
        ):
            r = client.post("/api/novels/novel_xianxia_01/chapters/1/storyboard/generate")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"
        assert len(r.json()["storyboard"]["shots"]) == 8

    def test_regenerate_image_missing_api_key_returns_friendly_400(
        self, storyboard_client
    ):
        client, _ = storyboard_client
        with patch(
            "src.api.storyboard_routes.load_default_decision_gate",
            return_value=None,
        ):
            client.post("/api/novels/novel_xianxia_01/chapters/1/storyboard/generate")

        with (
            patch("src.config_manager.load_config", return_value={"imagegen": {"backend": "siliconflow"}}),
            patch(
                "src.imagegen.image_generator.create_image_generator",
                side_effect=RuntimeError("SiliconFlow 需要 API Key。请设置环境变量 SILICONFLOW_API_KEY。"),
            ),
        ):
            r = client.post(
                "/api/novels/novel_xianxia_01/chapters/1/storyboard/shots/1/regenerate-image",
                json={"run_d1_qc": False},
            )
        assert r.status_code == 400
        assert "API Key" in r.json()["detail"]

    def test_invalid_novel_or_chapter_returns_404(self, storyboard_client):
        client, _ = storyboard_client
        assert (
            client.get("/api/novels/nonexistent_novel/chapters/1/storyboard").status_code
            == 404
        )
        assert (
            client.post("/api/novels/novel_xianxia_01/chapters/99/storyboard/generate").status_code
            == 404
        )
        assert (
            client.post("/api/novels/novel_xianxia_01/chapters/1/storyboard/render").status_code
            == 404
        )
