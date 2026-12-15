"""Tests for d1-2B PPT layout QC, Novel IP pitch deck generation, and PPT routes."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Sequence

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation

from src.api import helpers as api_helpers
from src.api import ppt_routes
from src.ppt.d1_layout_qc import (
    detect_ppt_ai_jargon_and_overflow,
    evaluate_slide_visual_with_d1,
    run_ppt_layout_qc,
)
from src.ppt.models import (
    ColorScheme,
    FontSpec,
    LayoutType,
    SlideContent,
    SlideDesign,
    SlideSpec,
)
from src.ppt.novel_ip_deck import generate_novel_ip_deck
from src.ppt.quality_checker import QualityChecker


# ---------------------------------------------------------------------------
# Fixtures & Fakes
# ---------------------------------------------------------------------------


class FakeDecisionGate:
    """Fake LiquidAI/d1-2B gate capturing visual evaluate() calls."""

    def __init__(self, answers: dict[str, dict[str, Any]], latency_ms: float = 42.5) -> None:
        self.answers = answers
        self.latency_ms = latency_ms
        self.calls: list[dict[str, Any]] = []

    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        media: Sequence[Any] | None = None,
    ) -> tuple[dict[str, dict[str, Any]], float]:
        self.calls.append({"state": state, "questions": questions, "media": media})
        return self.answers, self.latency_ms


def _make_sample_novel_dir(workspace: Path, novel_id: str = "novel_demo_ip") -> Path:
    novel_dir = workspace / "novels" / novel_id
    chapters_dir = novel_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    novel_data = {
        "novel_id": novel_id,
        "title": "仙界破产清算人",
        "genre": "仙侠",
        "theme": "现代破产律师穿越成濒危小宗门外门账房，用尽职调查、资产重组与做空功德券掀翻仙门金融霸权。",
        "synopsis": "青萍宗背负三大仙门发行的三百年天价飞升贷，面临封山清算。账房沈砚凭借审计与破产法程序反将一军，联手底层散修重组仙界信用秩序。",
        "target_words": 80000,
        "target_audience": "20-35岁强设定网文读者与古装爽剧观众",
        "author_name": "墨渊工作室",
        "tags": ["仙侠权谋", "金融反杀", "高概念", "群像"],
        "style_name": "webnovel.guofeng",
        "style_bible": {
            "narrative_pov": "第三人称限知视角",
            "register_style": "冷峻克制、金句密布的古风律政质感",
        },
        "current_chapter": 3,
        "protagonist_names": ["沈砚"],
        "world_setting": {
            "era": "架空古代修仙世界，灵石、灵脉与飞升名额高度金融化与证券化",
            "location": "中州东部青萍山脉及三大仙门掌控的仙城票号网络",
            "power_system": {
                "name": "灵阶九境",
                "levels": [
                    {"rank": 1, "name": "引灵境"},
                    {"rank": 2, "name": "筑基境"},
                    {"rank": 3, "name": "金丹境"},
                    {"rank": 4, "name": "元婴境"},
                ],
            },
            "factions": [
                {"name": "青萍宗"},
                {"name": "天衡仙门"},
                {"name": "三垣票号"},
            ],
        },
        "characters": [
            {
                "name": "沈砚",
                "role": "主角",
                "occupation": "青萍宗破产清算执事兼审计账房",
                "appearance": {
                    "clothing_style": "洗得发白的青灰窄袖长袍，袖藏算筹与朱砂印",
                    "eyes": "沉静锐利",
                },
                "personality": {
                    "traits": ["冷静理性", "守底线", "擅长程序博弈"],
                    "core_belief": "账目可见之处，权力皆可受审",
                },
                "motivation": "拆解飞升贷骗局，保住青萍宗弟子与灵田",
                "character_arc": "从只求合法止损的局外律师蜕变为重塑规则的破产管理人",
            },
            {
                "name": "陆明渊",
                "role": "反派",
                "occupation": "三垣票号首席清盘使",
                "personality": "笑面虎、精于跨宗门交叉违约收割",
            },
            {
                "name": "苏挽月",
                "role": "核心盟友",
                "occupation": "破产丹师",
                "personality": "外冷内热、掌握功德券底层假账证据",
            },
            {
                "name": "萧铁衣",
                "role": "护法剑修",
                "occupation": "青萍宗落魄剑修",
                "personality": "沉默重义、负责破阵护法与危机兜底",
            },
        ],
        "outline": {
            "main_storyline": {
                "protagonist": "沈砚",
                "protagonist_goal": "通过尽职调查与债权重组保住青萍宗并瓦解飞升贷庞氏骗局",
                "core_conflict": "低阶灵根账房以程序规则对抗元婴老祖与三大仙门暴力机器",
                "stakes": "失败则青萍宗封山、三百小宗门沦为偿债苦役",
                "character_arc": "从旁观清算律师成长为为弱者重建谈判秩序的破产管理人",
                "theme_statement": "终结掠夺的不是更强拳头，而是让账目公开与规则落地",
            },
            "volumes": [
                {
                    "volume_number": 1,
                    "title": "青萍重整录",
                    "core_conflict": "三垣票号携法旨封山，沈砚以执行异议争取喘息并揭露重复计息",
                    "chapters": [1, 2, 3, 4, 5, 6],
                    "narrative_milestones": [
                        {"description": "沈砚取得临时执行中止，保住青萍宗护山大阵"},
                    ],
                },
                {
                    "volume_number": 2,
                    "title": "天道清算案",
                    "core_conflict": "联合三百小宗门组建债权人委员会，公开听证拆穿飞升台骗局",
                    "chapters": [7, 8, 9, 10, 11, 12],
                    "narrative_milestones": [
                        {"description": "公开听证冻结三大仙门虚假功德准备金"},
                    ],
                },
            ],
            "chapters": [
                {
                    "chapter_number": 1,
                    "title": "查封令下",
                    "chapter_summary": "三垣票号上门查封青萍宗，沈砚当场找出法旨程序瑕疵逼停封山。",
                },
                {
                    "chapter_number": 2,
                    "title": "三百年复利账",
                    "chapter_summary": "沈砚拆穿自动续贷与资产高估陷阱，迫使债主坐回谈判桌。",
                },
            ],
        },
    }

    (novel_dir / "novel.json").write_text(
        json.dumps(novel_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    ch1_text = (
        "第一章 查封令下\n\n"
        "山门前的青铜钟刚响第三声，三垣票号的朱红封条已经贴上了青萍宗账房的门槛。"
        "沈砚没有拔剑，只是把那卷三百年前签下的飞升贷契约摊在石案上，指尖点在利息复算栏："
        "“贵号少算了一枚主审印，今日这山门，封不得。”\n"
    )
    (chapters_dir / "chapter_001.txt").write_text(ch1_text, encoding="utf-8")
    (chapters_dir / "chapter_001.json").write_text(
        json.dumps(
            {
                "chapter_number": 1,
                "title": "查封令下",
                "word_count": 2680,
                "actual_summary": "沈砚当场以程序瑕疵逼退三垣票号查封队。",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (chapters_dir / "chapter_002.json").write_text(
        json.dumps(
            {
                "chapter_number": 2,
                "title": "三百年复利账",
                "word_count": 2540,
                "actual_summary": "沈砚连夜审计出重复计息漏洞。",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return novel_dir


def _make_slide_image(path: Path, color: tuple[int, int, int] = (240, 245, 255)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (640, 360), color=color)
    img.save(path)
    return path


# ---------------------------------------------------------------------------
# 1. Deterministic Anti-AI-Jargon & Overflow Tests
# ---------------------------------------------------------------------------


def test_detect_ppt_ai_jargon_and_overflow_clean_slides():
    clean_slides = [
        {
            "slide_number": 1,
            "title": "《仙界破产清算人》",
            "subtitle": "仙侠原创 IP 路演提案",
            "bullets": [],
            "body_text": "规划 8 万字 · 已完稿 3 章",
        },
        {
            "slide_number": 2,
            "title": "核心卖点与商业定位",
            "bullets": [
                "高概念反差：破产法审计撞上修仙宗门债务危机",
                "真实完稿进度：已完成 3 章共 5220 字，支持即刻试读",
                "强剧集节奏：两卷主线均含明确反转与高潮节点",
            ],
        },
    ]

    report = detect_ppt_ai_jargon_and_overflow(clean_slides)
    assert report["score"] == 10.0
    assert report["passed"] is True
    assert report["total_slides"] == 2
    assert report["flagged_slides"] == []
    assert report["issues"] == []
    assert "通过" in report["summary"]


def test_detect_ppt_ai_jargon_and_overflow_flags_all_four_rules():
    bad_slides = [
        {
            "slide_number": 1,
            "title": "这是一条明显超过二十四个汉字限制的超长演示文稿主标题用于触发截断预警",
            "bullets": [
                "通过全面赋能与深度赋能，打造闭环并形成核心抓手，实现生态矩阵的价值跃升与协同增效。",
                "持续迭代多维度立体服务体系，让用户全方位立体化体验我们的高密度长段落文字测试内容。",
                "第三条要点继续堆砌大量冗长文字说明，故意将整页正文和要点的总字数推高到远超一百八十字。",
                "第四条要点补充更多业务背景与重复描述，验证单页文字密度超标时能稳定触发溢出告警。",
                "第五条要点列出过多细节。",
                "第六条要点列出过多细节。",
                "第七条要点超出六条限制。",
            ],
        }
    ]

    report = detect_ppt_ai_jargon_and_overflow(bad_slides)
    assert report["passed"] is False
    assert report["score"] < 5.0
    assert len(report["flagged_slides"]) == 1

    issue_types = {it["type"] for it in report["issues"]}
    assert "title_too_long" in issue_types
    assert "text_overflow" in issue_types
    assert "too_many_bullets" in issue_types
    assert "ai_jargon_overuse" in issue_types

    flagged = report["flagged_slides"][0]
    assert len(flagged["jargon_hits"]) >= 4
    assert "全面赋能" in flagged["jargon_hits"]
    assert "打造闭环" in flagged["jargon_hits"]


# ---------------------------------------------------------------------------
# 2. Native d1-2B Visual Layout QC Tests
# ---------------------------------------------------------------------------


def test_evaluate_slide_visual_with_d1_high_score_pass(tmp_path: Path):
    img_path = _make_slide_image(tmp_path / "slide_1.png")
    fake_gate = FakeDecisionGate(
        answers={
            "no_text_overflow": {"noul": 0.96},
            "balanced_whitespace": {"noul": 0.90},
            "clear_hierarchy": {"noul": 0.92},
            "design_quality": {
                "score": 3,
                "probabilities": {"0": 0.0, "1": 0.05, "2": 0.25, "3": 0.70},
                "legend": {"0": "排版混乱", "1": "基础可用", "2": "专业美观", "3": "发布会级精品"},
            },
        },
        latency_ms=68.4,
    )

    res = evaluate_slide_visual_with_d1(
        img_path,
        slide_title="高概念定位与核心卖点",
        decision_gate=fake_gate,
    )

    assert res["passed"] is True
    assert res["score"] >= 9.0
    assert res["backend"] == "d1_vision"
    assert res["latency_ms"] == 68.4
    assert res["suggestions"] == []
    assert "通过" in res["feedback"]

    # Verify single forward pass contract
    assert len(fake_gate.calls) == 1
    call = fake_gate.calls[0]
    assert set(call["questions"].keys()) == {
        "no_text_overflow",
        "balanced_whitespace",
        "clear_hierarchy",
        "design_quality",
    }
    assert call["questions"]["design_quality"]["type"] == "score"
    assert call["media"] is not None and len(call["media"]) == 1
    assert call["media"][0].mode == "RGB"


def test_evaluate_slide_visual_with_d1_overflow_blocked(tmp_path: Path):
    img_path = _make_slide_image(tmp_path / "slide_bad.png", color=(255, 220, 220))
    fake_gate = FakeDecisionGate(
        answers={
            "no_text_overflow": {"noul": 0.12},
            "balanced_whitespace": {"noul": 0.18},
            "clear_hierarchy": {"noul": 0.30},
            "design_quality": {"score": 0},
        },
        latency_ms=55.0,
    )

    res = evaluate_slide_visual_with_d1(
        img_path,
        slide_title="拥挤溢出页",
        decision_gate=fake_gate,
    )

    assert res["passed"] is False
    assert res["score"] < 3.0
    assert res["backend"] == "d1_vision"
    assert len(res["suggestions"]) >= 3
    assert "未达标" in res["feedback"]


def test_run_ppt_layout_qc_and_quality_checker_delegation(tmp_path: Path):
    img1 = _make_slide_image(tmp_path / "s1.png")
    fake_gate = FakeDecisionGate(
        answers={
            "no_text_overflow": {"noul": 0.92},
            "balanced_whitespace": {"noul": 0.88},
            "clear_hierarchy": {"noul": 0.90},
            "design_quality": {"score": 2},
        },
        latency_ms=49.0,
    )

    slides = [
        {"slide_number": 1, "title": "项目定位", "bullets": ["高概念强冲突仙侠故事", "首卷已完成 12 章"]},
    ]
    report = run_ppt_layout_qc(slides, slide_images=[img1], decision_gate=fake_gate)
    assert report["used_d1_vision"] is True
    assert report["used_decision_gate"] is True
    assert report["passed"] is True
    assert report["overall_score"] >= 8.0
    assert len(report["visual_qc"]) == 1
    assert len(report["slide_reports"]) == 1
    assert isinstance(report["slide_reports"][0]["issues"], list)
    assert isinstance(report["slide_reports"][0]["suggestions"], list)

    # 验证异常页聚合扁平 issues / suggestions
    bad_report = run_ppt_layout_qc(
        [
            {
                "slide_number": 1,
                "title": "这是一条明显超过二十四个汉字限制的超长演示文稿主标题用于触发扁平建议聚合",
                "bullets": ["全面赋能打造闭环核心抓手协同增效"],
            }
        ],
        decision_gate=None,
    )
    assert bad_report["used_decision_gate"] is False
    sr0 = bad_report["slide_reports"][0]
    assert len(sr0["issues"]) >= 2
    assert all(isinstance(x, str) for x in sr0["issues"])
    assert len(sr0["suggestions"]) >= 2
    assert all(isinstance(x, str) for x in sr0["suggestions"])

    # QualityChecker backward compatibility + new helper method
    colors = ColorScheme(
        primary="#1E293B", secondary="#475569", accent="#2563EB", text="#1E293B"
    )
    spec = SlideSpec(
        page_number=1,
        content=SlideContent(
            title="核心亮点",
            bullet_points=["具体数据支撑产品真实转化率提升", "场景落地覆盖三大核心客群"],
        ),
        design=SlideDesign(
            layout=LayoutType.BULLET_WITH_ICONS,
            colors=colors,
            title_font=FontSpec(size=28, bold=True, color="#1E293B"),
            body_font=FontSpec(size=18, color="#1E293B"),
            note_font=FontSpec(size=12, color="#64748B"),
        ),
    )
    checker = QualityChecker()
    legacy_report = checker.check([spec])
    assert legacy_report.total_pages == 1
    assert legacy_report.score >= 8.0

    d1_report = checker.check_with_d1_layout([spec], slide_images=[img1], decision_gate=fake_gate)
    assert d1_report["used_d1_vision"] is True
    assert d1_report["passed"] is True


# ---------------------------------------------------------------------------
# 3. Novel IP Pitch Deck Generation Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("theme", ["modern", "business", "creative", "tech"])
def test_generate_novel_ip_deck_creates_valid_pptx(tmp_path: Path, theme: str):
    novel_dir = _make_sample_novel_dir(tmp_path, novel_id="novel_ip_01")

    res = generate_novel_ip_deck(
        novel_dir,
        output_workspace=tmp_path,
        audience="头部剧集制片方",
        theme=theme,
    )

    project_id = res["project_id"]
    assert project_id.startswith("ppt_ip_novel_ip_01_")
    assert res["novel_id"] == "novel_ip_01"
    assert res["theme"] == theme
    assert res["audience"] == "头部剧集制片方"
    assert res["slide_count"] == 10
    assert len(res["slides"]) == 10
    assert res["pptx_url"] == f"/api/ppt/{project_id}/download"

    # Layout QC must pass cleanly with zero AI jargon / overflow
    qc = res["qc_report"]
    assert qc["passed"] is True
    assert qc["overall_score"] >= 9.0
    assert qc["text_qc"]["issues"] == []

    # Real PPTX file can be opened and read by python-pptx
    pptx_path = Path(res["pptx_path"])
    assert pptx_path.is_file()
    prs = Presentation(str(pptx_path))
    assert len(prs.slides) == 10

    all_slide_text = "\n".join(
        shape.text
        for slide in prs.slides
        for shape in slide.shapes
        if shape.has_text_frame
    )
    assert "仙界破产清算人" in all_slide_text
    assert "沈砚" in all_slide_text
    assert "青萍重整录" in all_slide_text
    assert "多角色广播剧" in all_slide_text

    # Workspace artifacts compatible with existing PPT endpoints
    project_dir = tmp_path / "ppt" / project_id
    assert (project_dir / "slides.json").is_file()
    assert (project_dir / "checkpoint.json").is_file()


# ---------------------------------------------------------------------------
# 4. PPT API Routes Full Lifecycle Tests
# ---------------------------------------------------------------------------


def test_ppt_routes_full_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _make_sample_novel_dir(tmp_path, novel_id="novel_api_01")

    prev_ws = api_helpers.get_workspace()
    api_helpers.set_workspace(str(tmp_path))

    app = FastAPI()
    app.include_router(ppt_routes.router)
    client = TestClient(app)

    try:
        # 1. Invalid novel_id (path traversal blocked) & missing novel
        r_bad = client.post("/api/ppt/from-novel", json={"novel_id": "../secret"})
        assert r_bad.status_code == 400

        r_missing = client.post("/api/ppt/from-novel", json={"novel_id": "nonexistent_novel"})
        assert r_missing.status_code == 404

        # 2. POST /api/ppt/from-novel -> creates 10-slide IP pitch deck
        r_create = client.post(
            "/api/ppt/from-novel",
            json={
                "novel_id": "novel_api_01",
                "audience": "影视制片方 / 出版编辑",
                "theme": "business",
            },
        )
        assert r_create.status_code == 201
        created = r_create.json()
        assert created["status"] == "ok"
        project_id = created["project_id"]
        assert created["slide_count"] == 10
        assert created["theme"] == "business"
        assert created["pptx_url"] == f"/api/ppt/{project_id}/download"
        assert created["qc_report"]["passed"] is True

        # 3. GET /api/ppt -> lists the new project as completed
        r_list = client.get("/api/ppt")
        assert r_list.status_code == 200
        items = r_list.json()
        matched = [p for p in items if p["id"] == project_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "completed"
        assert matched[0]["progress"] == 1.0
        assert matched[0]["updatedAt"]
        assert matched[0]["total_pages"] == 10
        assert matched[0]["output_pptx"].endswith("output.pptx")

        # 4. GET /api/ppt/{id} -> opens project details cleanly
        r_detail = client.get(f"/api/ppt/{project_id}")
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert detail["id"] == project_id
        assert detail["status"] == "completed"
        assert detail["total_pages"] == 10
        assert detail["source_type"] == "novel_ip_deck"
        assert len(detail["outline"]) == 10
        assert "bullet_points" in detail["outline"][0]
        assert "purpose" in detail["outline"][0]
        assert len(detail["slides"]) == 10
        assert detail["pptx_url"] == f"/api/ppt/{project_id}/download"

        # 5. POST /api/ppt/{id}/layout-qc (text-only when no screenshots exist)
        r_qc = client.post(f"/api/ppt/{project_id}/layout-qc", json={"use_decision_gate": False})
        assert r_qc.status_code == 200
        qc_data = r_qc.json()
        assert qc_data["status"] == "ok"
        assert qc_data["project_id"] == project_id
        assert qc_data["passed"] is True
        assert qc_data["total_slides"] == 10
        assert qc_data["used_d1_vision"] is False
        assert qc_data["used_decision_gate"] is False

        # 5b. POST /api/ppt/{id}/layout-qc with rendered screenshot + fake d1-2B gate
        _make_slide_image(tmp_path / "ppt" / project_id / "screenshots" / "slide_01.png")
        fake_gate = FakeDecisionGate(
            answers={
                "no_text_overflow": {"noul": 0.94},
                "balanced_whitespace": {"noul": 0.90},
                "clear_hierarchy": {"noul": 0.88},
                "design_quality": {"score": 3},
            },
            latency_ms=51.2,
        )
        monkeypatch.setattr(ppt_routes, "_get_optional_decision_gate", lambda: fake_gate)
        r_qc_vis = client.post(f"/api/ppt/{project_id}/layout-qc", json={"use_decision_gate": True})
        assert r_qc_vis.status_code == 200
        qc_vis = r_qc_vis.json()
        assert qc_vis["status"] == "ok"
        assert qc_vis["used_d1_vision"] is True
        assert qc_vis["passed"] is True
        assert len(qc_vis["visual_qc"]) == 1

        # 6. GET /api/ppt/{id}/download -> returns valid .pptx binary
        r_dl = client.get(f"/api/ppt/{project_id}/download")
        assert r_dl.status_code == 200
        assert (
            r_dl.headers["content-type"]
            == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        )
        downloaded_prs = Presentation(io.BytesIO(r_dl.content))
        assert len(downloaded_prs.slides) == 10

        # 7. Download missing project -> 404
        r_dl_404 = client.get("/api/ppt/nonexistent_ppt_id/download")
        assert r_dl_404.status_code == 404
    finally:
        api_helpers.set_workspace(prev_ws)


def test_novel_ip_deck_formats_dict_character_arc_cleanly(tmp_path: Path):
    """Dict-shaped character_arc must render as clean Chinese text, never raw Python dict repr."""
    novel_dir = _make_sample_novel_dir(tmp_path, novel_id="novel_arc_dict")
    novel_json = novel_dir / "novel.json"
    data = json.loads(novel_json.read_text(encoding="utf-8"))
    data["characters"][0]["character_arc"] = {
        "initial_state": "青萍宗没落后的年轻账房",
        "turning_points": [{"chapter": 3, "event": "揭开仙界坏账黑幕"}],
        "final_state": "执掌三界清算权的新秩序缔造者",
    }
    novel_json.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    deck = generate_novel_ip_deck(
        novel_dir,
        output_workspace=tmp_path,
    )
    slide5 = deck["slides"][4]
    arc_bullets = [b for b in slide5["bullets"] if b.startswith("成长弧光：")]
    assert len(arc_bullets) == 1
    assert "{" not in arc_bullets[0]
    assert "initial_state" not in arc_bullets[0]
    assert "青萍宗" in arc_bullets[0]
    assert "清算权" in arc_bullets[0]
