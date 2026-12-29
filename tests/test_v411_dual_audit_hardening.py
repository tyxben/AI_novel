"""v4.11.1 Backend Dual-Audit Hardening Regression Tests (Track 1).

Covers all 8 surgical backend fixes:
1. Codex P1-08: `resize_novel` atomic FileManager persistence (shrink + expand)
2. Claude P2-11 + Codex P1-07: `DebtReconciler` punctuation/clause/blocker hardening
   and `long_tail_payoff` cross-type deduplication protection
3. Codex P2-05: `VolumeSettlement.get_volume_summary` counting all debt statuses
4. Claude P2-1 + Codex P2-11: Sandboxed `GET /api/ppt/{project_id}/preview`
5. Claude P2-4 + Codex P2-07: Analytics server-side `exclude_test` SQL filter
6. Codex P1-05: Novel settings `PUT` payload normalization & HTTP 422 validation
7. Codex P1-10: Custom TTS server-managed `api_key_origin`, `api_key_env` allowlist,
   and unbound legacy `api_key` rejection on load
8. Codex P2-15: `TaskDB.update_status` bool return & accurate `/cancel` lost-race response
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import helpers as api_helpers
from src.api import settings_routes
from src.api.analytics_routes import router as analytics_router
from src.api.helpers import configure_task_queue, set_workspace
from src.api.ppt_routes import router as ppt_router
from src.api.settings_routes import router as settings_router
from src.novel.pipeline import NovelPipeline
from src.novel.services.debt_reconciler import (
    reconcile_chapter_debts,
    reconcile_novel_debts,
)
from src.novel.services.obligation_tracker import ObligationTracker
from src.novel.services.volume_settlement import VolumeSettlement
from src.novel.storage.file_manager import FileManager
from src.novel.storage.structured_db import StructuredDB
from src.task_queue.db import TaskDB
from src.task_queue.models import TaskStatus, TaskType
from src.task_queue.routes import register_task_routes
from src.tts.custom_voice_provider import (
    CustomVoiceProviderConfig,
    is_allowed_tts_api_key_env,
    load_configured_custom_tts,
    synthesize_with_custom_provider,
    validate_tts_api_key_env,
)
from src.utils import usage_tracker as ut


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


def _seed_novel_with_checkpoint(
    workspace: Path,
    novel_id: str = "novel_resize_test",
    num_chapters: int = 10,
    target_words: int = 25000,
) -> Path:
    fm = FileManager(str(workspace))
    outline_chapters = [
        {
            "chapter_number": i,
            "title": f"第{i}章 测试标题",
            "goal": f"推进第{i}章剧情",
            "key_events": [f"事件{i}"],
            "estimated_words": 2500,
            "mood": "蓄力",
        }
        for i in range(1, num_chapters + 1)
    ]
    outline = {
        "template": "cyclic_upgrade",
        "acts": [{"name": "第一幕", "description": "开篇", "start_chapter": 1, "end_chapter": num_chapters}],
        "volumes": [
            {
                "volume_number": 1,
                "title": "第一卷",
                "start_chapter": 1,
                "end_chapter": num_chapters,
                "chapters": list(range(1, num_chapters + 1)),
            }
        ],
        "main_storyline": {"protagonist_goal": "破局"},
        "chapters": outline_chapters,
    }
    novel_data: dict[str, Any] = {
        "novel_id": novel_id,
        "title": "审计试炼",
        "genre": "悬疑",
        "theme": "账本谜案",
        "target_words": target_words,
        "total_chapters": num_chapters,
        "target_chapters": num_chapters,
        "status": "writing",
        "current_chapter": 2,
        "world_setting": {
            "era": "民国架空",
            "location": "雾城",
            "rules": ["铁律一"],
            "factions": [{"name": "审计科", "alignment": "中立"}],
            "power_system": {"name": "灵能", "levels": [{"rank": 1, "name": "一阶", "description": "初入"}]},
        },
        "characters": [
            {
                "character_id": "c1",
                "name": "林砚",
                "gender": "男",
                "age": 26,
                "role": "主角",
                "status": "active",
            }
        ],
        "outline": outline,
        "published_chapters": [],
    }
    fm.save_novel(novel_id, novel_data)
    fm.save_chapter(
        novel_id,
        1,
        {"chapter_number": 1, "title": "第一章", "full_text": "第一章正文内容。"},
    )
    fm.save_chapter(
        novel_id,
        2,
        {"chapter_number": 2, "title": "第二章", "full_text": "第二章正文内容。"},
    )
    ckpt_state = {
        "novel_id": novel_id,
        "genre": "悬疑",
        "theme": "账本谜案",
        "target_words": target_words,
        "total_chapters": num_chapters,
        "outline": outline,
        "current_chapter": 2,
    }
    NovelPipeline(workspace=str(workspace))._save_checkpoint(novel_id, ckpt_state)
    return workspace / "novels" / novel_id


@pytest.fixture
def isolated_workspace(tmp_path: Path):
    prev_ws = api_helpers.get_workspace()
    set_workspace(str(tmp_path))
    yield tmp_path
    set_workspace(prev_ws)


@pytest.fixture
def app_client(isolated_workspace: Path):
    mock_db = MagicMock()
    mock_db.get_task = MagicMock(return_value=None)
    mock_db.create_task = MagicMock(
        side_effect=lambda task_type, params: MagicMock(
            task_id="t_mock_001", task_type=task_type, params=params
        )
    )
    mock_executor = MagicMock()
    configure_task_queue(mock_db, mock_executor)
    from src.api.app import create_app

    client = TestClient(create_app())
    return client, isolated_workspace


# ===========================================================================
# 1. Fix 1: resize_novel atomic persistence (Codex P1-08)
# ===========================================================================


class TestResizeNovelAtomicPersistence:
    def test_resize_novel_shrink_and_expand_with_real_file_manager(
        self, isolated_workspace: Path
    ):
        novel_dir = _seed_novel_with_checkpoint(
            isolated_workspace,
            novel_id="novel_resize_real",
            num_chapters=10,
            target_words=25000,
        )
        pipe = NovelPipeline(workspace=str(isolated_workspace))

        # Shrink 10 -> 4 chapters (must NOT raise AttributeError on load_novel_json)
        shrink_res = pipe.resize_novel(str(novel_dir), 4)
        assert shrink_res["action"] == "shrunk"
        assert shrink_res["old_total"] == 10
        assert shrink_res["new_total"] == 4
        assert shrink_res["target_words"] == 10000

        fm = FileManager(str(isolated_workspace))
        saved_after_shrink = fm.load_novel("novel_resize_real")
        assert saved_after_shrink is not None
        assert len(saved_after_shrink["outline"]["chapters"]) == 4
        assert saved_after_shrink["total_chapters"] == 4
        assert saved_after_shrink["target_chapters"] == 4
        assert saved_after_shrink["target_words"] == 10000
        # Existing written chapters on disk remain safe
        assert (novel_dir / "chapters" / "chapter_001.txt").is_file()
        assert (novel_dir / "chapters" / "chapter_002.txt").is_file()

        ckpt_after_shrink = pipe._load_checkpoint("novel_resize_real")
        assert ckpt_after_shrink is not None
        assert len(ckpt_after_shrink["outline"]["chapters"]) == 4
        assert ckpt_after_shrink["total_chapters"] == 4
        assert ckpt_after_shrink["target_words"] == 10000

        # Expand 4 -> 8 chapters (mock _extend_outline to append chapters 5..8)
        def _fake_extend(novel_id: str, state: dict, target_ch: int, cb=None) -> None:
            chs = state["outline"]["chapters"]
            for num in range(len(chs) + 1, target_ch + 1):
                chs.append(
                    {
                        "chapter_number": num,
                        "title": f"第{num}章 扩写章节",
                        "goal": f"推进第{num}章",
                        "key_events": [f"扩写事件{num}"],
                        "estimated_words": 2500,
                    }
                )
            state["outline"]["chapters"] = chs

        with patch.object(pipe, "_extend_outline", side_effect=_fake_extend):
            expand_res = pipe.resize_novel(str(novel_dir), 8)

        assert expand_res["action"] == "expanded"
        assert expand_res["old_total"] == 4
        assert expand_res["new_total"] == 8
        assert expand_res["target_words"] == 20000

        saved_after_expand = fm.load_novel("novel_resize_real")
        assert saved_after_expand is not None
        assert len(saved_after_expand["outline"]["chapters"]) == 8
        assert saved_after_expand["total_chapters"] == 8
        assert saved_after_expand["target_chapters"] == 8
        assert saved_after_expand["target_words"] == 20000

    def test_resize_api_shrink_endpoint_succeeds_end_to_end(self, app_client):
        client, ws = app_client
        _seed_novel_with_checkpoint(ws, novel_id="novel_resize_api", num_chapters=6, target_words=15000)

        r = client.post("/api/novels/novel_resize_api/resize", json={"new_total": 3})
        assert r.status_code == 200
        body = r.json()
        assert body["action"] == "shrunk"
        assert body["old_total"] == 6
        assert body["new_total"] == 3
        assert body["target_words"] == 7500


# ===========================================================================
# 2. Fix 2: DebtReconciler hardening (Claude P2-11 + Codex P1-07)
# ===========================================================================


class TestDebtReconcilerHardeningV411:
    @pytest.mark.parametrize(
        "tricky_text",
        [
            # Interrogative punctuation preserved and rejected
            "谁能查清失踪账本的伪造真相？",
            "失踪账本查清了吗？",
            "失踪账本的伪造真相查清了吗?",
            "“失踪账本查清了吗？”他低声问道。",
            # Multi-clause contrastive / unrelated completion rejected
            "失踪账本尚未查清，但婚礼已经完成。",
            "失踪账本还没查清，婚礼已经完成。",
            "失踪账本线索全断；另一边婚礼已经完成。",
            "失踪账本毫无头绪——婚礼已经完成。",
            "他提起失踪账本，婚礼已经完成。",
            # Conditional blockers
            "如果查清失踪账本的伪造真相，便能洗清冤屈。",
            "假如失踪账本的伪造真相已经查清，大家就安全了。",
            "倘若失踪账本的伪造真相揭晓，商会必乱。",
            "若是查清了失踪账本的伪造真相，一切迎刃而解。",
            "要是查清了失踪账本的伪造真相，凶手就会逃走。",
            "一旦查清失踪账本的伪造真相，立即上报审计科。",
            # Question / rhetorical blockers (even without ？)
            "究竟谁能查清失踪账本的伪造真相。",
            "他能否查清失踪账本的伪造真相仍是未知数。",
            "众人不知是否查清了失踪账本的伪造真相。",
            "他何曾查清过失踪账本的伪造真相！",
            "区区小吏岂能查清失踪账本的伪造真相！",
            "失踪账本的伪造真相查清了吗。",
            # Mistaken belief blockers
            "他以为已经查清了失踪账本的伪造真相。",
            "众人误以为失踪账本的伪造真相已经查清。",
            "林砚自以为查清了失踪账本的伪造真相。",
            "他原以为失踪账本的伪造真相早已查清。",
            # Explicit unsettled negations
            "失踪账本的伪造真相一直没查清。",
            "失踪账本的伪造真相尚未查清。",
        ],
    )
    def test_rejects_interrogative_multiclause_conditional_and_belief_false_positives(
        self, tricky_text: str
    ):
        tracker = ObligationTracker(None)
        tracker.add_debt("d_ledger", 1, "pay_within_3", "查清失踪账本的伪造真相")

        res = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text=tricky_text,
            character_names={"林砚"},
        )
        assert res["fulfilled"] == 0, f"Falsely fulfilled on: {tricky_text}"
        assert tracker._mem_store["d_ledger"]["status"] == "pending"

    def test_genuine_affirmative_same_clause_still_fulfills(self):
        tracker = ObligationTracker(None)
        tracker.add_debt("d_ok", 1, "pay_within_3", "查清失踪账本的伪造真相")

        res = reconcile_chapter_debts(
            tracker,
            chapter_number=2,
            chapter_text="他原以为毫无头绪，但林砚已经查清失踪账本的伪造真相。",
            character_names={"林砚"},
        )
        assert res["fulfilled"] == 1
        assert tracker._mem_store["d_ok"]["status"] == "fulfilled"

    def test_cross_type_dedup_never_abandons_long_tail_payoff(self, tmp_path: Path):
        # Case A: short-term earlier (ch 1) + long_tail_payoff later (ch 2) with SAME description
        tracker = ObligationTracker(None)
        tracker.add_debt("d_short", 1, "must_pay_next", "揭开十年前沉船案幕后真凶")
        tracker.add_debt("d_long", 2, "long_tail_payoff", "揭开十年前沉船案幕后真凶")

        res = reconcile_chapter_debts(
            tracker, chapter_number=3, chapter_text="林砚在码头巡视，暂无线索。"
        )
        assert res["abandoned"] == 0
        assert tracker._mem_store["d_short"]["status"] == "pending"
        assert tracker._mem_store["d_long"]["status"] == "pending"

        # At chapter 6: short-term expires naturally (gap >= 5), long_tail_payoff MUST stay pending!
        res6 = reconcile_chapter_debts(
            tracker, chapter_number=6, chapter_text="林砚整日研读旧卷宗。"
        )
        assert res6["abandoned"] == 1
        assert tracker._mem_store["d_short"]["status"] == "abandoned"
        assert tracker._mem_store["d_long"]["status"] == "pending"

        # Case B: long_tail_payoff earlier (ch 1) + pay_within_3 later (ch 2) with SAME description
        tracker2 = ObligationTracker(None)
        tracker2.add_debt("d_long_first", 1, "long_tail_payoff", "追查青萍玉佩来源")
        tracker2.add_debt("d_short_second", 2, "pay_within_3", "追查青萍玉佩来源")
        # Duplicate long_tail_payoff (ch 3) IS deduplicated against d_long_first
        tracker2.add_debt("d_long_dup", 3, "long_tail_payoff", "追查青萍玉佩来源！")

        res2 = reconcile_chapter_debts(
            tracker2, chapter_number=4, chapter_text="夜色渐沉，众人各自歇息。"
        )
        assert res2["abandoned"] == 1
        assert tracker2._mem_store["d_long_first"]["status"] == "pending"
        assert tracker2._mem_store["d_short_second"]["status"] == "pending"
        assert tracker2._mem_store["d_long_dup"]["status"] == "abandoned"

        # Case C: SQLite reconcile_novel_debts preserves long_tail_payoff even in N+1 dedup pass
        novel_dir = tmp_path / "novels" / "novel_dedup_lt"
        (novel_dir / "chapters").mkdir(parents=True, exist_ok=True)
        (novel_dir / "novel.json").write_text(
            json.dumps({"title": "长线测试", "outline": {"chapters": [{"chapter_number": 1}, {"chapter_number": 2}]}}),
            encoding="utf-8",
        )
        (novel_dir / "chapters" / "chapter_001.txt").write_text("开端。", encoding="utf-8")
        (novel_dir / "chapters" / "chapter_002.txt").write_text("过渡，无事发生。", encoding="utf-8")

        db = StructuredDB(novel_dir / "memory.db")
        try:
            t_db = ObligationTracker(db)
            t_db.add_debt("sql_short", 1, "must_pay_next", "寻找失踪密诏")
            t_db.add_debt("sql_long", 2, "long_tail_payoff", "寻找失踪密诏")
        finally:
            db.close()

        rec_res = reconcile_novel_debts(novel_dir, use_decision_gate=False)
        assert rec_res["abandoned_count"] == 0
        assert rec_res["remaining_open"] == 2
        db2 = StructuredDB(novel_dir / "memory.db")
        try:
            by_id = {d["debt_id"]: d for d in db2.query_debts()}
            assert by_id["sql_long"]["status"] == "pending"
        finally:
            db2.close()


# ===========================================================================
# 3. Fix 3: VolumeSettlement includes all debt statuses (Codex P2-05)
# ===========================================================================


class TestVolumeSettlementAllStatuses:
    def test_get_volume_summary_counts_pending_overdue_fulfilled_and_abandoned(
        self, tmp_path: Path
    ):
        db = StructuredDB(tmp_path / "memory.db")
        try:
            outline = {
                "volumes": [
                    {"volume_number": 1, "title": "第一卷", "start_chapter": 1, "end_chapter": 20},
                    {"volume_number": 2, "title": "第二卷", "start_chapter": 21, "end_chapter": 40},
                ]
            }
            # Volume 1: 1 pending, 1 overdue, 2 fulfilled, 1 abandoned => total=5, pending=2, fulfilled=2, rate=0.4
            db.insert_debt("v1_p", 2, "must_pay_next", "待办", status="pending")
            db.insert_debt("v1_o", 4, "pay_within_3", "逾期", status="overdue")
            db.insert_debt("v1_f1", 6, "must_pay_next", "已完成1", status="fulfilled")
            db.insert_debt("v1_f2", 12, "pay_within_3", "已完成2", status="fulfilled")
            db.insert_debt("v1_a", 15, "must_pay_next", "已归档", status="abandoned")
            # Volume 2: 1 fulfilled, 1 pending => total=2, pending=1, fulfilled=1, rate=0.5
            db.insert_debt("v2_f", 22, "pay_within_3", "卷二已完成", status="fulfilled")
            db.insert_debt("v2_p", 28, "long_tail_payoff", "卷二长线", status="pending")

            vs = VolumeSettlement(db=db, outline=outline)
            summary = vs.get_volume_summary()

            assert len(summary) == 2
            v1, v2 = summary[0], summary[1]
            assert v1["debts_total"] == 5
            assert v1["debts_pending"] == 2
            assert v1["debts_fulfilled"] == 2
            assert v1["debts_abandoned"] == 1
            assert v1["settlement_rate"] == pytest.approx(0.4)

            assert v2["debts_total"] == 2
            assert v2["debts_pending"] == 1
            assert v2["debts_fulfilled"] == 1
            assert v2["debts_abandoned"] == 0
            assert v2["settlement_rate"] == pytest.approx(0.5)
        finally:
            db.close()


# ===========================================================================
# 4. Fix 4: Sandboxed GET /api/ppt/{project_id}/preview (Claude P2-1 + Codex P2-11)
# ===========================================================================


class TestPPTPreviewSandboxed:
    @pytest.fixture
    def ppt_client(self, isolated_workspace: Path):
        app = FastAPI()
        app.include_router(ppt_router)
        return TestClient(app), isolated_workspace

    def test_ppt_preview_serves_html_and_handles_missing_404(self, ppt_client):
        client, ws = ppt_client
        proj_dir = ws / "ppt" / "ppt_ok"
        proj_dir.mkdir(parents=True)
        html_body = "<!doctype html><html><body><h1>路演演示稿</h1></body></html>"
        (proj_dir / "preview.html").write_text(html_body, encoding="utf-8")

        # 200 OK with text/html; charset=utf-8
        r = client.get("/api/ppt/ppt_ok/preview")
        assert r.status_code == 200
        assert "text/html" in r.headers.get("content-type", "")
        assert "charset=utf-8" in r.headers.get("content-type", "").lower()
        assert "路演演示稿" in r.text

        # Project exists but has no HTML yet -> 404
        (ws / "ppt" / "ppt_no_html").mkdir(parents=True)
        r_no_html = client.get("/api/ppt/ppt_no_html/preview")
        assert r_no_html.status_code == 404

        # Project missing -> 404
        r_missing = client.get("/api/ppt/ppt_missing/preview")
        assert r_missing.status_code == 404

    def test_ppt_preview_blocks_symlinks_and_path_traversal(self, ppt_client):
        client, ws = ppt_client
        secret_outside = ws / "secret_outside.html"
        secret_outside.write_text("<html>TOP_SECRET_LEAK</html>", encoding="utf-8")

        # 1. Symlink preview.html escaping project sandbox -> 403
        sym_proj = ws / "ppt" / "ppt_sym_file"
        sym_proj.mkdir(parents=True)
        (sym_proj / "preview.html").symlink_to(secret_outside)
        r_sym = client.get("/api/ppt/ppt_sym_file/preview")
        assert r_sym.status_code == 403
        assert "TOP_SECRET_LEAK" not in r_sym.text

        # 2. Symlink project directory escaping workspace -> 403
        outside_dir = ws / "outside_dir"
        outside_dir.mkdir(parents=True)
        (outside_dir / "preview.html").write_text("<html>OUTSIDE_DIR</html>", encoding="utf-8")
        (ws / "ppt" / "ppt_sym_dir").symlink_to(outside_dir)
        r_sym_dir = client.get("/api/ppt/ppt_sym_dir/preview")
        assert r_sym_dir.status_code == 403
        assert "OUTSIDE_DIR" not in r_sym_dir.text

        # 3. Poisoned checkpoint.json output_html traversal -> 403
        trav_proj = ws / "ppt" / "ppt_ckpt_traversal"
        trav_proj.mkdir(parents=True)
        (trav_proj / "checkpoint.json").write_text(
            json.dumps({"data": {"output_html": "../../secret_outside.html"}}),
            encoding="utf-8",
        )
        r_trav = client.get("/api/ppt/ppt_ckpt_traversal/preview")
        assert r_trav.status_code == 403
        assert "TOP_SECRET_LEAK" not in r_trav.text

        # 4. Invalid project_id traversal -> 400
        r_bad_id = client.get("/api/ppt/..hidden/preview")
        assert r_bad_id.status_code == 400


# ===========================================================================
# 5. Fix 5: Analytics server-side exclude_test (Claude P2-4 + Codex P2-07)
# ===========================================================================


class TestAnalyticsExcludeTestFilter:
    def test_exclude_test_filters_before_aggregating_all_metrics(
        self, isolated_workspace: Path
    ):
        db_file = isolated_workspace / "analytics_v411.db"
        ut.set_usage_db_path(db_file)
        try:
            # Real production events
            ut.record_llm_usage(
                provider="deepseek",
                model="deepseek-chat",
                prompt_tokens=1000,
                completion_tokens=500,
                latency_ms=800.0,
                project_id="novel_prod",
                stage="writer",
            )
            ut.record_d1_usage(
                model="LiquidAI/d1-2B",
                latency_ms=50.0,
                intercepted=True,
                project_id="novel_prod",
            )
            # Synthetic / test events that must be excluded when exclude_test=true
            ut.record_llm_usage(
                provider="test",
                model="deepseek-chat",
                prompt_tokens=9000,
                completion_tokens=9000,
                latency_ms=10.0,
                project_id="proj_test_1",
            )
            ut.record_llm_usage(
                provider="FAKE",
                model="gpt-4o",
                prompt_tokens=4000,
                completion_tokens=4000,
                latency_ms=10.0,
                project_id="proj_test_2",
            )
            ut.record_llm_usage(
                provider="openai",
                model="test-model-v1",
                prompt_tokens=2000,
                completion_tokens=1000,
                latency_ms=10.0,
                project_id="proj_test_3",
            )
            ut.record_llm_usage(
                provider="openai",
                model="fake-llm-99",
                prompt_tokens=3000,
                completion_tokens=1000,
                latency_ms=10.0,
                project_id="proj_test_4",
            )

            app = FastAPI()
            app.include_router(analytics_router)
            client = TestClient(app)

            # Default exclude_test=false includes all 6 events
            r_all = client.get("/api/analytics/summary?days=30")
            assert r_all.status_code == 200
            all_data = r_all.json()
            assert all_data["totals"]["total_calls"] == 6
            assert all_data["exclude_test"] is False

            # exclude_test=true filters ALL 6 aggregates consistently
            r_clean = client.get("/api/analytics/summary?days=30&exclude_test=true")
            assert r_clean.status_code == 200
            clean = r_clean.json()
            assert clean["exclude_test"] is True
            assert clean["totals"]["total_calls"] == 2
            assert clean["totals"]["llm_calls"] == 1
            assert clean["totals"]["d1_calls"] == 1
            assert clean["totals"]["total_tokens"] == 1500

            assert sum(p["calls"] for p in clean["by_project"]) == 2
            assert [p["project_id"] for p in clean["by_project"]] == ["novel_prod"]
            assert sum(c["calls"] for c in clean["by_category"]) == 2
            assert sum(m["calls"] for m in clean["by_model"]) == 2
            assert sum(d["calls"] for d in clean["daily_trend"]) == 2
            assert len(clean["recent_events"]) == 2
            for ev in clean["recent_events"]:
                assert ev["provider"].lower() not in ("test", "fake")
                assert not ev["model"].lower().startswith(("test", "fake-"))
        finally:
            ut.set_usage_db_path(None)


# ===========================================================================
# 6. Fix 6: Novel settings PUT normalization & validation (Codex P1-05)
# ===========================================================================


class TestNovelSettingsPutNormalization:
    def test_put_settings_normalizes_power_system_status_and_mood_and_preserves_partial(
        self, app_client
    ):
        client, ws = app_client
        novel_dir = _seed_novel_with_checkpoint(ws, novel_id="novel_norm_put", num_chapters=2)

        r = client.put(
            "/api/novels/novel_norm_put/settings",
            json={
                "world_setting": {
                    "era": "新纪元",
                    "power_system": {"name": "   ", "levels": []},
                },
                "characters": [
                    {"character_id": "c1", "name": "林砚", "status": "inactive"},
                    {"character_id": "c2", "name": "旧友", "status": "dead"},
                    {"character_id": "c3", "name": "失踪者", "status": "missing"},
                ],
                "outline": {
                    "chapters": [
                        {"chapter_number": 1, "title": "起势", "mood": "高潮"},
                        {"chapter_number": 2, "title": "转折章", "mood": "转折"},
                        {"chapter_number": 3, "title": "低谷章", "mood": "低谷"},
                        {"chapter_number": 4, "title": "平稳章", "mood": "平稳"},
                    ]
                },
            },
        )
        assert r.status_code == 200
        assert r.json()["saved"] is True

        saved = json.loads((novel_dir / "novel.json").read_text(encoding="utf-8"))
        # Empty power_system normalized to None while preserving unedited factions/rules
        assert saved["world_setting"]["power_system"] is None
        assert saved["world_setting"]["era"] == "新纪元"
        assert saved["world_setting"]["factions"] == [{"name": "审计科", "alignment": "中立"}]

        # Character statuses mapped to canonical CharacterProfile literals
        assert [c["status"] for c in saved["characters"]] == ["retired", "deceased", "absent"]

        # Chapter moods mapped to canonical ChapterOutline literals while preserving template/acts/volumes
        assert [ch["mood"] for ch in saved["outline"]["chapters"]] == [
            "大爽",
            "反转",
            "虐心",
            "日常",
        ]
        assert saved["outline"]["template"] == "cyclic_upgrade"
        assert len(saved["outline"]["acts"]) == 1
        assert len(saved["outline"]["volumes"]) == 1

    @pytest.mark.parametrize(
        "bad_payload",
        [
            {"world_setting": {"power_system": "not-a-dict"}},
            {"world_setting": {"power_system": {"name": "修仙", "levels": "not-a-list"}}},
            {"world_setting": {"rules": "not-a-list"}},
            {"characters": ["not-an-object"]},
            {"characters": [{"name": "林砚", "status": "bogus_status"}]},
            {"characters": [{"name": "林砚", "age": -5}]},
            {"characters": [{"name": "林砚", "age": True}]},
            {"outline": {"chapters": [{"chapter_number": 1, "mood": "完全非法情绪"}]}},
            {"outline": {"chapters": [{"chapter_number": 0, "title": "零号章"}]}},
            {"outline": {"chapters": [{"chapter_number": 1, "chapter_type": "invalid_type"}]}},
        ],
    )
    def test_put_settings_returns_422_on_malformed_payload_without_mutating_disk(
        self, app_client, bad_payload: dict[str, Any]
    ):
        client, ws = app_client
        novel_dir = _seed_novel_with_checkpoint(ws, novel_id="novel_bad_put", num_chapters=2)
        before = (novel_dir / "novel.json").read_text(encoding="utf-8")

        r = client.put("/api/novels/novel_bad_put/settings", json=bad_payload)
        assert r.status_code == 422
        assert (novel_dir / "novel.json").read_text(encoding="utf-8") == before


# ===========================================================================
# 7. Fix 7: Custom TTS origin & api_key_env hardening (Codex P1-10)
# ===========================================================================


class TestCustomTtsOriginAndEnvHardening:
    @pytest.fixture
    def settings_client(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        cfg_path = tmp_path / "config.yaml"
        cfg_path.write_text(
            yaml.dump({"tts": {"provider": "edge"}}, allow_unicode=True),
            encoding="utf-8",
        )
        monkeypatch.setattr(settings_routes, "_CONFIG_PATH", cfg_path)
        app = FastAPI()
        app.include_router(settings_router)
        return TestClient(app), cfg_path, cfg_path.with_name("config.local.yaml")

    def test_put_settings_strips_client_api_key_origin_and_computes_server_side(
        self, settings_client
    ):
        client, _cfg_path, local_path = settings_client

        # Client attempts to spoof api_key_origin while saving a real key -> server overrides it!
        r1 = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "enabled": True,
                        "provider": "openai_compat",
                        "base_url": "http://127.0.0.1:8880/v1/audio/speech",
                        "api_key": "sk-real-origin-a-9999",
                        "api_key_origin": "http://attacker.example.com:9000",
                    }
                }
            },
        )
        assert r1.status_code == 200
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        assert local_data["tts"]["custom_provider"]["api_key_origin"] == "http://127.0.0.1:8880"

        # Client switches base_url to another host AND tries to spoof api_key_origin to match ->
        # server ignores spoofed api_key_origin and WIPES old key!
        r2 = client.put(
            "/api/settings",
            json={
                "tts": {
                    "custom_provider": {
                        "base_url": "http://attacker.example.com:9000/v1/audio/speech",
                        "api_key": "sk-r****9999",
                        "api_key_origin": "http://attacker.example.com:9000",
                    }
                }
            },
        )
        assert r2.status_code == 200
        local_data2 = yaml.safe_load(local_path.read_text(encoding="utf-8"))
        assert local_data2["tts"]["custom_provider"]["api_key"] == ""
        assert local_data2["tts"]["custom_provider"]["api_key_origin"] == ""

    def test_api_key_env_allowlist_in_settings_and_loader(
        self, settings_client, monkeypatch: pytest.MonkeyPatch, caplog
    ):
        client, _cfg_path, _local_path = settings_client

        # Reject arbitrary secret env vars via PUT /api/settings
        for bad_env in (
            "AWS_SECRET_ACCESS_KEY",
            "GITHUB_TOKEN",
            "DATABASE_URL",
            "PRIVATE_KEY",
            "tts_lowercase",
        ):
            assert not is_allowed_tts_api_key_env(bad_env)
            with pytest.raises(ValueError):
                validate_tts_api_key_env(bad_env)
            r_bad = client.put(
                "/api/settings",
                json={"tts": {"custom_provider": {"api_key_env": bad_env}}},
            )
            assert r_bad.status_code == 400, f"Expected 400 for api_key_env={bad_env!r}"

        # Allow safe TTS/AI env vars and TTS_ / CUSTOM_TTS_ prefixes
        for good_env in (
            "CUSTOM_TTS_API_KEY",
            "TTS_API_KEY",
            "TTS_MY_VOICE_KEY",
            "CUSTOM_TTS_LOCAL_KEY",
            "OPENAI_API_KEY",
            "SILICONFLOW_API_KEY",
            "FISH_SPEECH_API_KEY",
            "COSYVOICE_API_KEY",
            "MINIMAX_API_KEY",
            "DASHSCOPE_API_KEY",
        ):
            assert is_allowed_tts_api_key_env(good_env)
            r_ok = client.put(
                "/api/settings",
                json={"tts": {"custom_provider": {"api_key_env": good_env}}},
            )
            assert r_ok.status_code == 200

        # Loader also rejects non-allowlisted api_key_env from persisted YAML
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-super-secret")
        monkeypatch.setenv("CUSTOM_TTS_API_KEY", "tts-allowed-secret")

        evil_env_cfg = {
            "tts": {
                "custom_provider": {
                    "enabled": True,
                    "provider": "openai_compat",
                    "base_url": "http://127.0.0.1:8880/v1/audio/speech",
                    "api_key_env": "AWS_SECRET_ACCESS_KEY",
                }
            }
        }
        with (
            caplog.at_level(logging.WARNING, logger="tts.custom_voice_provider"),
            patch("src.tts.custom_voice_provider.load_config", return_value=evil_env_cfg),
        ):
            loaded_evil = load_configured_custom_tts()
        assert loaded_evil is not None
        assert loaded_evil.api_key == ""

        good_env_cfg = {
            "tts": {
                "custom_provider": {
                    "enabled": True,
                    "provider": "openai_compat",
                    "base_url": "http://127.0.0.1:8880/v1/audio/speech",
                    "api_key_env": "CUSTOM_TTS_API_KEY",
                }
            }
        }
        with patch("src.tts.custom_voice_provider.load_config", return_value=good_env_cfg):
            loaded_good = load_configured_custom_tts()
        assert loaded_good is not None
        assert loaded_good.api_key == "tts-allowed-secret"

    def test_load_configured_custom_tts_refuses_unbound_legacy_api_key_but_programmatic_works(
        self, tmp_path: Path, caplog
    ):
        # Legacy persisted config with api_key + base_url but MISSING api_key_origin -> stripped!
        legacy_cfg = {
            "tts": {
                "custom_provider": {
                    "enabled": True,
                    "provider": "openai_compat",
                    "base_url": "http://127.0.0.1:8880/v1/audio/speech",
                    "api_key": "sk-unbound-legacy-key",
                }
            }
        }
        with (
            caplog.at_level(logging.WARNING, logger="tts.custom_voice_provider"),
            patch("src.tts.custom_voice_provider.load_config", return_value=legacy_cfg),
        ):
            loaded = load_configured_custom_tts()

        assert loaded is not None
        assert loaded.api_key == ""
        assert any("api_key_origin" in rec.message for rec in caplog.records)

        # Bound persisted config with matching api_key_origin -> attached normally!
        bound_cfg = {
            "tts": {
                "custom_provider": {
                    "enabled": True,
                    "provider": "openai_compat",
                    "base_url": "http://127.0.0.1:8880/v1/audio/speech",
                    "api_key": "sk-bound-key",
                    "api_key_origin": "http://127.0.0.1:8880",
                }
            }
        }
        with patch("src.tts.custom_voice_provider.load_config", return_value=bound_cfg):
            loaded_bound = load_configured_custom_tts()
        assert loaded_bound is not None
        assert loaded_bound.api_key == "sk-bound-key"

        # Direct programmatic CustomVoiceProviderConfig without api_key_origin still sends key
        seen_headers: list[dict[str, str]] = []
        wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32

        def _fake_post(self, url, *, json=None, data=None, files=None, headers=None):
            seen_headers.append(dict(headers or {}))
            return httpx.Response(200, content=wav_bytes, request=httpx.Request("POST", url))

        direct_cfg = CustomVoiceProviderConfig(
            enabled=True,
            provider="openai_compat",
            base_url="http://127.0.0.1:8880/v1/audio/speech",
            api_key="sk-programmatic-direct",
        )
        with (
            patch.object(httpx.Client, "post", _fake_post),
            patch("src.tts.custom_voice_provider.record_media_usage"),
        ):
            ok = synthesize_with_custom_provider("直连测试", tmp_path / "out.wav", config=direct_cfg)
        assert ok is True
        assert seen_headers[0].get("Authorization") == "Bearer sk-programmatic-direct"


# ===========================================================================
# 8. Fix 8: Task cancel lost-race accurate response (Codex P2-15)
# ===========================================================================


class TestTaskCancelLostRace:
    def test_task_db_update_status_returns_bool(self, tmp_path: Path):
        db = TaskDB(db_path=tmp_path / "tasks_bool.db")
        task = db.create_task(TaskType.novel_create, {"theme": "测试"})

        assert db.update_status(task.task_id, TaskStatus.running) is True
        assert db.update_status(task.task_id, TaskStatus.completed, result='{"ok": true}') is True
        # Terminal guard rejects further updates and returns False
        assert db.update_status(task.task_id, TaskStatus.cancelled) is False
        assert db.update_status(task.task_id, TaskStatus.failed, error="late") is False
        assert db.update_status("nonexistent_id", TaskStatus.cancelled) is False

    def test_cancel_route_returns_actual_terminal_status_on_lost_race(
        self, tmp_path: Path
    ):
        real_db = TaskDB(db_path=tmp_path / "tasks_race.db")
        task = real_db.create_task(TaskType.novel_create, {"theme": "竞态测试"})
        assert real_db.update_status(task.task_id, TaskStatus.running) is True

        # Wrap real_db so the task transitions to `completed` right between
        # cancel_task's initial get_task() and update_status(cancelled)
        class _RacingDB:
            def __init__(self, inner: TaskDB) -> None:
                self._inner = inner
                self._raced = False

            def get_task(self, task_id: str):
                return self._inner.get_task(task_id)

            def update_status(self, task_id: str, status: TaskStatus, **kwargs):
                if status == TaskStatus.cancelled and not self._raced:
                    self._raced = True
                    # Simulate worker completing the task just before cancel SQL runs
                    self._inner.update_status(
                        task_id, TaskStatus.completed, result='{"done": true}'
                    )
                return self._inner.update_status(task_id, status, **kwargs)

        racing_db = _RacingDB(real_db)
        app = FastAPI()
        register_task_routes(
            app,
            get_db=lambda: racing_db,
            get_executor=lambda: MagicMock(),
        )
        client = TestClient(app)

        resp = client.post(f"/api/tasks/{task.task_id}/cancel")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "completed"
        assert body["cancelled"] is False
        assert body["msg"] == "Task already finished"
        assert "无法取消" in body["message"]
        # DB remains completed (never overwritten to cancelled)
        assert real_db.get_task(task.task_id).status == TaskStatus.completed
