"""Tests for v5.0 Multi-Volume Console service and FastAPI routes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import helpers as api_helpers
from src.api.volume_routes import router as volume_router
from src.novel.models.narrative_control import NarrativeMilestone
from src.novel.models.novel import ChapterOutline
from src.novel.services import volume_console as vc
from src.novel.services.volume_console import (
    get_volumes_console_data,
    plan_next_volume_for_novel,
    settle_volume_for_novel,
)
from src.novel.storage.file_manager import FileManager
from src.novel.storage.structured_db import StructuredDB

VALID_MOODS = {"蓄力", "小爽", "大爽", "过渡", "虐心", "反转", "日常"}


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


@dataclass
class _FakeResponse:
    content: str
    model: str = "fake-llm"


class _ScriptedFakeLLM:
    def __init__(self, payload: dict[str, Any] | Exception) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: list[dict],
        temperature: float = 0.7,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> _FakeResponse:
        self.calls.append(
            {
                "messages": messages,
                "temperature": temperature,
                "json_mode": json_mode,
                "max_tokens": max_tokens,
            }
        )
        if isinstance(self.payload, Exception):
            raise self.payload
        return _FakeResponse(content=json.dumps(self.payload, ensure_ascii=False))


@pytest.fixture()
def force_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee offline mode regardless of host env or config.local.yaml."""
    monkeypatch.setattr(vc, "get_api_key", lambda _name: None)
    monkeypatch.setattr(vc, "_load_llm_config", lambda: {})


def _make_chapter_outline(ch_num: int, title: str | None = None, mood: str = "蓄力") -> dict[str, Any]:
    return ChapterOutline(
        chapter_number=ch_num,
        title=title or f"风云第{ch_num}章",
        goal=f"推进第{ch_num}章剧情",
        key_events=[f"事件{ch_num}"],
        estimated_words=2500,
        chapter_type="buildup",
        mood=mood,  # type: ignore[arg-type]
    ).model_dump()


def _seed_multivolume_novel(
    workspace: Path, novel_id: str = "novel_multi"
) -> tuple[FileManager, Path]:
    fm = FileManager(str(workspace))
    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "青萍剑影",
        "genre": "武侠",
        "theme": "少年重整青萍山庄，追查灭门真相",
        "target_words": 50000,
        "total_chapters": 10,
        "target_chapters": 10,
        "current_chapter": 5,
        "status": "writing",
        "published_chapters": [1, 2],
        "custom_preserved_marker": {"keep_me": True, "version": 5},
        "characters": [{"name": "沈青崖", "role": "protagonist"}],
        "world_setting": {"era": "江湖乱世"},
        "outline": {
            "template": "cyclic_upgrade",
            "main_storyline": {
                "protagonist_goal": "重建青萍山庄",
                "core_conflict": "黑衣盟幕后追杀",
            },
            "volumes": [
                {
                    "volume_number": 1,
                    "title": "青萍重整录",
                    "core_conflict": "山庄残局与外敌试探",
                    "resolution": "稳住山庄根基并查出内鬼",
                    "volume_goal": "夺回庄主印信并清剿内奸",
                    "chapters": [1, 2, 3, 4, 5],
                    "narrative_milestones": [
                        {
                            "milestone_id": "v1_m1",
                            "description": "沈青崖接任代理庄主稳住人心",
                            "target_chapter_range": [1, 3],
                            "verification_type": "auto_keyword",
                            "verification_criteria": ["庄主"],
                            "priority": "critical",
                            "status": "completed",
                            "completed_at_chapter": 2,
                        },
                        {
                            "milestone_id": "v1_m2",
                            "description": "查明三长老与黑衣盟勾结证据",
                            "target_chapter_range": [3, 5],
                            "verification_type": "auto_keyword",
                            "verification_criteria": ["黑衣盟"],
                            "priority": "critical",
                            "status": "overdue",
                        },
                        {
                            "milestone_id": "v1_m3",
                            "description": "追回失窃的青萍剑谱残页",
                            "target_chapter_range": [4, 5],
                            "verification_type": "auto_keyword",
                            "verification_criteria": ["剑谱"],
                            "priority": "high",
                            "status": "pending",
                        },
                        {
                            "milestone_id": "v1_m4",
                            "description": "修缮山庄西厢房演武场",
                            "target_chapter_range": [2, 5],
                            "verification_type": "auto_keyword",
                            "verification_criteria": ["演武场"],
                            "priority": "normal",
                            "status": "pending",
                        },
                    ],
                },
                {
                    "volume_number": 2,
                    "title": "洛阳暗涌",
                    "core_conflict": "洛阳武林大会暗流汹涌",
                    "resolution": "揭穿黑衣盟在朝堂的靠山",
                    "volume_goal": "打入洛阳核心情报网",
                    "chapters": [6, 7, 8, 9, 10],
                    "narrative_milestones": [],
                },
            ],
            "chapters": [_make_chapter_outline(i) for i in range(1, 11)],
        },
    }
    fm.save_novel(novel_id, novel_data)

    # Write chapters 1..5 on disk (Volume 1 fully written; Volume 2 unwritten)
    for ch_num in range(1, 6):
        body = f"第{ch_num}章正文内容。" + ("剑气纵横青萍山。" * (100 + ch_num * 10))
        fm.save_chapter(
            novel_id,
            ch_num,
            {
                "chapter_number": ch_num,
                "title": f"青萍风云{ch_num}",
                "actual_summary": f"第{ch_num}章推进了青萍山庄的暗查。",
                "full_text": body,
            },
        )

    # Seed memory.db with debts across all 4 statuses in Volume 1
    novel_dir = workspace / "novels" / novel_id
    db = StructuredDB(novel_dir / "memory.db")
    try:
        db.insert_debt(
            debt_id="d_fulfilled",
            source_chapter=1,
            type="must_pay_next",
            description="兑现对老管家的承诺",
            status="fulfilled",
            urgency_level="normal",
        )
        db.insert_debt(
            debt_id="d_overdue",
            source_chapter=2,
            type="must_pay_next",
            description="黑衣盟密探逃往洛阳尚未追回",
            status="overdue",
            urgency_level="critical",
        )
        db.insert_debt(
            debt_id="d_pending",
            source_chapter=4,
            type="pay_within_3",
            description="师妹留下的玉佩来历未解",
            status="pending",
            urgency_level="high",
        )
        db.insert_debt(
            debt_id="d_abandoned",
            source_chapter=3,
            type="long_tail_payoff",
            description="无关路人支线已废弃",
            status="abandoned",
            urgency_level="normal",
        )
    finally:
        db.close()

    return fm, novel_dir


def _seed_legacy_novel(workspace: Path, novel_id: str = "novel_legacy") -> FileManager:
    fm = FileManager(str(workspace))
    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "孤舟夜行",
        "genre": "悬疑",
        "theme": "古镇迷雾中的连环失踪案",
        "target_words": 20000,
        "total_chapters": 4,
        "current_chapter": 2,
        "status": "writing",
        "outline": {
            "template": "four_act",
            "main_storyline": {
                "core_conflict": "古镇每逢雾夜必有人失踪",
                "protagonist_goal": "揭开旧渡口真相",
            },
            "volumes": [],
            "chapters": [_make_chapter_outline(i, mood="反转") for i in range(1, 5)],
        },
    }
    fm.save_novel(novel_id, novel_data)
    for ch_num in (1, 2):
        fm.save_chapter(
            novel_id,
            ch_num,
            {
                "chapter_number": ch_num,
                "title": f"雾夜第{ch_num}章",
                "full_text": "浓雾锁住了旧渡口。" * 80,
            },
        )
    return fm


# ---------------------------------------------------------------------------
# 1. get_volumes_console_data tests
# ---------------------------------------------------------------------------


def test_get_volumes_console_data_multivolume_and_debts(tmp_path: Path) -> None:
    fm, _ = _seed_multivolume_novel(tmp_path)
    data = get_volumes_console_data(fm, "novel_multi", str(tmp_path))

    assert data["novel_id"] == "novel_multi"
    assert data["title"] == "青萍剑影"
    assert data["genre"] == "武侠"
    assert data["total_volumes"] == 2
    assert data["total_planned_chapters"] == 10
    assert data["total_written_chapters"] == 5

    vol1, vol2 = data["volumes"]
    assert vol1["volume_number"] == 1
    assert vol1["title"] == "青萍重整录"
    assert vol1["status"] == "completed"
    assert vol1["start_chapter"] == 1
    assert vol1["end_chapter"] == 5
    assert vol1["planned_chapters"] == 5
    assert vol1["written_chapters"] == 5
    assert vol1["progress_pct"] == 100
    assert vol1["total_words"] > 4000
    assert vol1["milestones_total"] == 4
    assert vol1["milestones_completed"] == 1
    assert vol1["settlement_report"] is None

    # Debt stats reflect all 4 statuses accurately
    ds = vol1["debt_stats"]
    assert ds["total"] == 4
    assert ds["fulfilled"] == 1
    assert ds["pending"] == 1
    assert ds["overdue"] == 1
    assert ds["abandoned"] == 1
    assert ds["settlement_rate"] == pytest.approx(0.25)

    # Published & written chapter flags
    assert vol1["chapters"][0]["written"] is True
    assert vol1["chapters"][0]["published"] is True
    assert vol1["chapters"][2]["published"] is False

    # Volume 2 is still planning
    assert vol2["volume_number"] == 2
    assert vol2["status"] == "planning"
    assert vol2["written_chapters"] == 0
    assert vol2["progress_pct"] == 0
    assert vol2["chapters"][0]["written"] is False

    # Recommended next volume
    rec = data["recommended_next_volume"]
    assert rec["next_volume_number"] == 3
    assert rec["start_chapter"] == 11
    assert 5 <= rec["suggested_chapters"] <= 40
    assert rec["suggested_title"]


def test_get_volumes_console_data_legacy_synthesizes_volume_one(tmp_path: Path) -> None:
    fm = _seed_legacy_novel(tmp_path)
    data = get_volumes_console_data(fm, "novel_legacy", str(tmp_path))

    assert data["total_volumes"] == 1
    assert data["total_planned_chapters"] == 4
    assert data["total_written_chapters"] == 2

    vol1 = data["volumes"][0]
    assert vol1["volume_number"] == 1
    assert vol1["title"] == "孤舟夜行 · 第一卷"
    assert vol1["start_chapter"] == 1
    assert vol1["end_chapter"] == 4
    assert vol1["planned_chapters"] == 4
    assert vol1["written_chapters"] == 2
    assert vol1["progress_pct"] == 50
    assert vol1["status"] == "writing"
    assert vol1["total_words"] > 1000
    assert vol1["debt_stats"]["total"] == 0

    rec = data["recommended_next_volume"]
    assert rec["next_volume_number"] == 2
    assert rec["start_chapter"] == 5


def test_get_volumes_console_data_missing_novel_raises(tmp_path: Path) -> None:
    fm = FileManager(str(tmp_path))
    with pytest.raises(FileNotFoundError):
        get_volumes_console_data(fm, "nonexistent_novel", str(tmp_path))


# ---------------------------------------------------------------------------
# 2. settle_volume_for_novel tests
# ---------------------------------------------------------------------------


def test_settle_volume_persists_report_and_preserves_novel_fields(tmp_path: Path) -> None:
    fm, _ = _seed_multivolume_novel(tmp_path)
    res = settle_volume_for_novel(
        fm,
        "novel_multi",
        1,
        str(tmp_path),
        volume_hook="青萍剑谱暗纹指向洛阳旧皇族。",
    )

    assert res["status"] == "ok"
    assert res["volume_number"] == 1
    report = res["report"]

    assert report["written_chapters"] == 5
    assert report["planned_chapters"] == 5
    assert report["total_words"] > 4000
    assert report["milestones_completed"] == 1
    # v1_m2 is overdue, v1_m3/v1_m4 are pending with target_end=5 <= max_written=5 -> overdue
    assert report["milestones_overdue"] >= 1
    # Uncompleted critical (v1_m2) + high (v1_m3) marked for inheritance (normal v1_m4 excluded)
    assert report["milestones_inherited"] == 2
    inherited_descs = [m["description"] for m in report["inherited_milestones"]]
    assert "查明三长老与黑衣盟勾结证据" in inherited_descs
    assert "追回失窃的青萍剑谱残页" in inherited_descs
    assert all(m["inherited_from_volume"] == 1 for m in report["inherited_milestones"])

    # Debt metrics & open debts to carry (overdue critical sorted first!)
    assert report["debts_total"] == 4
    assert report["debts_fulfilled"] == 1
    assert report["debts_pending"] == 1
    assert report["debts_overdue"] == 1
    assert report["settlement_rate"] == pytest.approx(0.25)
    assert report["open_debts_to_carry"][0] == "黑衣盟密探逃往洛阳尚未追回"
    assert "师妹留下的玉佩来历未解" in report["open_debts_to_carry"]
    assert report["volume_hook"] == "青萍剑谱暗纹指向洛阳旧皇族。"
    assert report["settled_at"]

    # Verify atomic persistence & preservation of unrelated novel.json fields
    saved = fm.load_novel("novel_multi")
    assert saved is not None
    assert saved["custom_preserved_marker"] == {"keep_me": True, "version": 5}
    assert saved["published_chapters"] == [1, 2]
    assert saved["characters"] == [{"name": "沈青崖", "role": "protagonist"}]
    assert saved["volume_settlements"]["1"]["volume_hook"] == "青萍剑谱暗纹指向洛阳旧皇族。"
    assert saved["outline"]["volumes"][0]["status"] == "settled"

    # Console read reflects settled status and saved settlement report
    console = get_volumes_console_data(fm, "novel_multi", str(tmp_path))
    assert console["volumes"][0]["status"] == "settled"
    assert console["volumes"][0]["settlement_report"] is not None


def test_settle_legacy_synthesized_volume_and_invalid_volume(tmp_path: Path) -> None:
    fm = _seed_legacy_novel(tmp_path)
    res = settle_volume_for_novel(fm, "novel_legacy", 1, str(tmp_path))
    assert res["status"] == "ok"
    assert res["report"]["volume_hook"]  # auto-derived

    saved = fm.load_novel("novel_legacy")
    assert saved is not None
    assert len(saved["outline"]["volumes"]) == 1
    assert saved["outline"]["volumes"][0]["status"] == "settled"

    with pytest.raises(ValueError):
        settle_volume_for_novel(fm, "novel_legacy", 99, str(tmp_path))


# ---------------------------------------------------------------------------
# 3. plan_next_volume_for_novel offline mode tests
# ---------------------------------------------------------------------------


def test_plan_next_volume_offline_mode_inheritance_and_bounds(
    tmp_path: Path, force_offline: None
) -> None:
    fm, _ = _seed_multivolume_novel(tmp_path)
    # Settle Volume 1 first so inheritance propagates to Volume 2, and add a critical milestone to Vol 2
    settle_volume_for_novel(fm, "novel_multi", 1, str(tmp_path), volume_hook="密信指向塞北")

    res = plan_next_volume_for_novel(
        fm,
        "novel_multi",
        str(tmp_path),
        title="塞北烽烟",
        core_conflict="塞北铁骑南下与暗盟合谋",
        volume_goal="击破黑衣盟塞北总坛",
        num_chapters=12,
    )

    assert res["status"] == "ok"
    assert res["generation_mode"] == "offline_rule"
    assert res["notice"]
    assert res["chapters_added"] == 12

    new_vol = res["volume"]
    assert new_vol["volume_number"] == 3
    assert new_vol["title"] == "塞北烽烟"
    assert new_vol["start_chapter"] == 11
    assert new_vol["end_chapter"] == 22
    assert new_vol["chapters"] == list(range(11, 23))
    assert sum(new_vol["chapter_type_dist"].values()) == 12

    # Inherited milestones from Volume 2 (which received Volume 1's inherited milestones) + starter milestones
    milestones = new_vol["narrative_milestones"]
    assert len(milestones) >= 3
    for m in milestones:
        NarrativeMilestone(**m)
    assert any(m.get("inherited_from_volume") == 2 for m in milestones)

    # Verify atomic persistence & schema validity of appended chapters
    saved = fm.load_novel("novel_multi")
    assert saved is not None
    assert len(saved["outline"]["volumes"]) == 3
    assert saved["total_chapters"] == 22
    assert saved["target_chapters"] == 22
    assert saved["target_words"] == 50000 + 12 * 2500

    new_chapters = [
        ch for ch in saved["outline"]["chapters"] if 11 <= ch["chapter_number"] <= 22
    ]
    assert len(new_chapters) == 12
    for ch in new_chapters:
        co = ChapterOutline(**ch)
        assert co.mood in VALID_MOODS

    # Validate num_chapters bounds
    with pytest.raises(ValueError):
        plan_next_volume_for_novel(fm, "novel_multi", str(tmp_path), num_chapters=2)
    with pytest.raises(ValueError):
        plan_next_volume_for_novel(fm, "novel_multi", str(tmp_path), num_chapters=61)


def test_plan_next_volume_on_legacy_novel_materializes_volume_one(
    tmp_path: Path, force_offline: None
) -> None:
    fm = _seed_legacy_novel(tmp_path)
    res = plan_next_volume_for_novel(
        fm, "novel_legacy", str(tmp_path), title="暗渡真相", num_chapters=6
    )
    assert res["volume"]["volume_number"] == 2
    assert res["volume"]["chapters"] == [5, 6, 7, 8, 9, 10]

    saved = fm.load_novel("novel_legacy")
    assert saved is not None
    assert [v["volume_number"] for v in saved["outline"]["volumes"]] == [1, 2]


# ---------------------------------------------------------------------------
# 4. plan_next_volume_for_novel with Fake LLM (VolumeDirector integration)
# ---------------------------------------------------------------------------


def test_plan_next_volume_with_fake_llm_uses_volume_director(tmp_path: Path) -> None:
    fm, _ = _seed_multivolume_novel(tmp_path)
    settle_volume_for_novel(fm, "novel_multi", 1, str(tmp_path), volume_hook="玉佩藏着旧盟誓")

    fake_payload = {
        "volume_goal": "在江南暗市揭开黑衣盟资金链真相",
        "chapter_type_dist": {
            "setup": 1,
            "buildup": 2,
            "climax": 1,
            "resolution": 1,
            "interlude": 0,
        },
        "foreshadowing_plan": {
            "to_plant": [
                {
                    "description": "江南盐帮暗中为黑衣盟运送兵器",
                    "planted_chapter": 11,
                    "target_chapter": 15,
                }
            ],
            "to_collect_from_previous": [
                {"description": "追回青萍剑谱残页", "target_chapter": 12}
            ],
        },
        "chapters": [
            {
                "chapter_number": 11,
                "title": "烟雨入姑苏",
                "goal": "潜入江南暗市打探情报",
                "key_events": ["暗市接头", "发现黑衣盟标记"],
                "estimated_words": 2500,
                "chapter_type": "setup",
                "mood": "蓄力",
            },
            {
                "chapter_number": 12,
                "title": "残页重现",
                "goal": "竞拍青萍剑谱残页",
                "key_events": ["拍卖场博弈"],
                "estimated_words": 2500,
                "chapter_type": "buildup",
                "mood": "小爽",
            },
            {
                "chapter_number": 13,
                "title": "盐船夜火",
                "goal": "夜探盐帮货船",
                "key_events": ["揭露私运兵器"],
                "estimated_words": 2500,
                "chapter_type": "buildup",
                "mood": "反转",
            },
            {
                "chapter_number": 14,
                "title": "断桥截杀",
                "goal": "正面迎战黑衣盟江南分舵主",
                "key_events": ["剑斩分舵主"],
                "estimated_words": 3000,
                "chapter_type": "climax",
                "mood": "大爽",
            },
            {
                "chapter_number": 15,
                "title": "北望京华",
                "goal": "清点账册锁定幕后主使",
                "key_events": ["锁定京城权贵"],
                "estimated_words": 2500,
                "chapter_type": "resolution",
                "mood": "过渡",
            },
        ],
    }
    fake_llm = _ScriptedFakeLLM(fake_payload)

    res = plan_next_volume_for_novel(
        fm,
        "novel_multi",
        str(tmp_path),
        title="江南暗市",
        core_conflict="追查黑衣盟江南资金链",
        num_chapters=5,
        llm_client=fake_llm,
    )

    assert res["status"] == "ok"
    assert res["generation_mode"] == "llm"
    assert res["notice"] == ""
    assert res["chapters_added"] == 5
    assert len(fake_llm.calls) == 1
    assert res["volume"]["volume_goal"] == "在江南暗市揭开黑衣盟资金链真相"

    saved = fm.load_novel("novel_multi")
    assert saved is not None
    ch11 = next(c for c in saved["outline"]["chapters"] if c["chapter_number"] == 11)
    assert ch11["title"] == "烟雨入姑苏"
    assert ch11["mood"] == "蓄力"


def test_plan_next_volume_llm_failure_falls_back_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Speed up VolumeDirector retry backoff in tests
    monkeypatch.setattr("src.novel.agents.volume_director.time.sleep", lambda _s: None)
    fm, _ = _seed_multivolume_novel(tmp_path)
    broken_llm = _ScriptedFakeLLM(RuntimeError("upstream timeout"))

    res = plan_next_volume_for_novel(
        fm,
        "novel_multi",
        str(tmp_path),
        title="容错卷",
        num_chapters=4,
        llm_client=broken_llm,
    )

    assert res["status"] == "ok"
    assert res["generation_mode"] == "offline_fallback"
    assert res["notice"]
    assert res["chapters_added"] == 4


# ---------------------------------------------------------------------------
# 5. FastAPI router tests
# ---------------------------------------------------------------------------


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, force_offline: None):
    _seed_multivolume_novel(tmp_path, novel_id="novel_api")
    prev_ws = api_helpers.get_workspace()
    api_helpers.set_workspace(str(tmp_path))
    app = FastAPI()
    app.include_router(volume_router)
    try:
        yield TestClient(app)
    finally:
        api_helpers.set_workspace(prev_ws)


def test_volume_routes_full_flow_and_error_codes(api_client: TestClient) -> None:
    # 1. GET /volumes
    r_get = api_client.get("/api/novels/novel_api/volumes")
    assert r_get.status_code == 200
    body = r_get.json()
    assert body["novel_id"] == "novel_api"
    assert body["total_volumes"] == 2
    assert body["volumes"][0]["debt_stats"]["total"] == 4

    # 2. POST /volumes/1/settle
    r_settle = api_client.post(
        "/api/novels/novel_api/volumes/1/settle",
        json={"volume_hook": "古玉浮现旧朝秘辛"},
    )
    assert r_settle.status_code == 200
    settle_body = r_settle.json()
    assert settle_body["status"] == "ok"
    assert settle_body["volume_number"] == 1
    assert settle_body["report"]["volume_hook"] == "古玉浮现旧朝秘辛"

    # 3. POST /volumes/plan-next
    r_plan = api_client.post(
        "/api/novels/novel_api/volumes/plan-next",
        json={
            "title": "京华谜局",
            "core_conflict": "深入京城查明幕后真凶",
            "volume_goal": "粉碎宫变阴谋",
            "num_chapters": 8,
        },
    )
    assert r_plan.status_code == 200
    plan_body = r_plan.json()
    assert plan_body["status"] == "ok"
    assert plan_body["chapters_added"] == 8
    assert plan_body["volume"]["volume_number"] == 3
    assert plan_body["volume"]["chapters"] == list(range(11, 19))

    # 4. 404 on missing novel
    assert api_client.get("/api/novels/missing_novel/volumes").status_code == 404
    assert (
        api_client.post("/api/novels/missing_novel/volumes/1/settle", json={}).status_code
        == 404
    )
    assert (
        api_client.post("/api/novels/missing_novel/volumes/plan-next", json={}).status_code
        == 404
    )

    # 5. 400 on invalid novel ID
    assert api_client.get("/api/novels/bad.id!/volumes").status_code == 400
    assert (
        api_client.post("/api/novels/bad.id!/volumes/1/settle", json={}).status_code
        == 400
    )
    assert (
        api_client.post("/api/novels/bad.id!/volumes/plan-next", json={}).status_code
        == 400
    )

    # 6. 400 on invalid volume number or out-of-range num_chapters
    assert (
        api_client.post("/api/novels/novel_api/volumes/99/settle", json={}).status_code
        == 400
    )
    assert (
        api_client.post("/api/novels/novel_api/volumes/0/settle", json={}).status_code
        == 400
    )
    assert (
        api_client.post(
            "/api/novels/novel_api/volumes/plan-next", json={"num_chapters": 2}
        ).status_code
        == 400
    )
    assert (
        api_client.post(
            "/api/novels/novel_api/volumes/plan-next", json={"num_chapters": 61}
        ).status_code
        == 400
    )


def test_legacy_partial_settlement_report_normalized(tmp_path: Path) -> None:
    """Legacy volume_settlements missing total_words/debts_total must normalize cleanly."""
    workspace = str(tmp_path)
    fm = FileManager(workspace)
    novel_id = "novel_legacy_settle"
    fm.save_novel(
        novel_id,
        {
            "novel_id": novel_id,
            "title": "旧卷测试",
            "genre": "仙侠",
            "status": "writing",
            "outline": {
                "volumes": [
                    {
                        "volume_number": 1,
                        "title": "第一卷",
                        "chapters": [1, 2],
                    }
                ],
                "chapters": [
                    {"chapter_number": 1, "title": "一", "goal": "g1", "mood": "蓄力"},
                    {"chapter_number": 2, "title": "二", "goal": "g2", "mood": "小爽"},
                ],
            },
            "volume_settlements": {
                "1": {
                    "volume_number": 1,
                    "milestones_completed": 2,
                    "completion_rate": 0.8,
                }
            },
        },
    )
    fm.save_chapter(
        novel_id,
        1,
        {"chapter_number": 1, "title": "一", "full_text": "正文测试内容" * 100},
    )
    data = get_volumes_console_data(fm, novel_id, workspace)
    report = data["volumes"][0]["settlement_report"]
    assert report is not None
    assert report["total_words"] == 600
    assert report["written_chapters"] == 1
    assert report["planned_chapters"] == 2
    assert report["debts_total"] == 0
    assert report["debts_fulfilled"] == 0
    assert report["open_debts_to_carry"] == []
    assert report["settlement_rate"] == 0.8
