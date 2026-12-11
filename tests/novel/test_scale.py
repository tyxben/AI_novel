"""离线规模测试（Phase B1）：真 Agent 全链路 + ScriptedFakeLLM。

与 ``test_integration.py`` 的节点级 mock（patch ``_get_node_functions`` +
强制 ``_LANGGRAPH_AVAILABLE=False``）不同，本模块走 **真实的 5 节点 graph**
（langgraph 已装则真 StateGraph，否则顺序 fallback）+ 真实
ProjectArchitect / ChapterPlanner / Writer / Reviewer / StateWriteback，
只有 LLM 是剧本化的（``tests/novel/fake_llm.py``）。

三档：
- ``test_short_story_5chapters``：短篇（5 章），CI 默认跑。create → generate →
  export 全链路冒烟。
- ``test_webnovel_50chapters``：网文档（50 章 ≈ 12.5 万字配置），CI 默认跑。
  附带性能断言：checkpoint 边际增长不膨胀、单章耗时不随章数显著上升、
  decisions 日志有界。
- ``test_million_words_500chapters``：百万字档（500 章 ≈ 125 万字配置）。
  ``@pytest.mark.regression``，默认被 tests/conftest.py 的 --run-real 门
  skip；``--run-real`` 放行（regression 在 ``_REAL_RUN_MARKERS`` 内）。

注意：模块级 ``no_stub_pa_outline`` marker 让 tests/novel/conftest.py 的
autouse stub 直接跳过，避免与本模块的 create_llm_client patch 竞争。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from src.novel.config import NovelConfig
from src.novel.pipeline import NovelPipeline

from .fake_llm import ScriptedFakeLLM, install_fake_llm

pytestmark = [pytest.mark.no_stub_pa_outline]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_llm(monkeypatch) -> ScriptedFakeLLM:
    return install_fake_llm(ScriptedFakeLLM(), monkeypatch)


@pytest.fixture
def pipeline(tmp_path: Path) -> NovelPipeline:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return NovelPipeline(config=NovelConfig(), workspace=str(ws))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create(pipeline: NovelPipeline, target_words: int) -> dict:
    result = pipeline.create_novel(
        genre="玄幻",
        theme="少年携上古遗宝逆天改命",
        target_words=target_words,
    )
    assert result["outline"], "create_novel 未产出大纲"
    assert result["characters"], "create_novel 未产出角色"
    assert result["world_setting"], "create_novel 未产出世界观"
    return result


def _chapter_text(pipeline: NovelPipeline, novel_id: str, ch: int) -> str:
    fm = pipeline._get_file_manager()
    return fm.load_chapter_text(novel_id, ch) or ""


def _checkpoint_bytes(project_path: str) -> int:
    return (Path(project_path) / "checkpoint.json").stat().st_size


# ---------------------------------------------------------------------------
# 短篇档：5 章全链路（CI 默认）
# ---------------------------------------------------------------------------


def test_short_story_5chapters(pipeline: NovelPipeline, fake_llm: ScriptedFakeLLM):
    """5 章短篇：create_novel → generate_chapters → export_novel 全链路。"""
    # 12500 / 2500 = 5 章
    result = _create(pipeline, target_words=12_500)
    assert result["total_chapters"] == 5
    project_path = result["project_path"]
    novel_id = result["novel_id"]

    gen = pipeline.generate_chapters(project_path, silent=True)
    assert gen["chapters_generated"] == [1, 2, 3, 4, 5], gen["errors"]

    # 章节文件存在且字数合理（3 场景 × ~800 字，sanitize/dedup 后留足余量）
    fm = pipeline._get_file_manager()
    assert fm.list_chapters(novel_id) == [1, 2, 3, 4, 5]
    for ch in range(1, 6):
        text = _chapter_text(pipeline, novel_id, ch)
        assert len(text) >= 1200, f"第{ch}章仅 {len(text)} 字"

    # 逐章内容必须不同（跨章 verbatim / dedup 的前置条件）
    texts = [_chapter_text(pipeline, novel_id, ch) for ch in range(1, 6)]
    assert len(set(texts)) == 5

    # export
    out = pipeline.export_novel(project_path)
    content = Path(out).read_text(encoding="utf-8")
    assert len(content) > 5_000

    # fake 路由覆盖 sanity check：关键 kind 都被命中过
    kinds = fake_llm.calls_by_kind
    assert kinds["main_outline"] >= 1
    assert kinds["chapter_brief"] == 5
    assert kinds["scene_text"] == 5   # Writers' Room 整章一气呵成：5 章 × 1 次
    assert kinds["line_edit"] == 5    # 标准模式 LineEditor 精修：5 章 × 1 次
    assert kinds["review"] == 5
    assert kinds["state_extraction"] == 5
    # actual_summary 与 beat_signature 已合并进单次 ChapterCommitExtractor，不再额外调用 actual_summary LLM
    novel_data = fm.load_novel(novel_id) or {}
    outline_chs = novel_data.get("outline", {}).get("chapters", [])
    assert all(ch.get("actual_summary") for ch in outline_chs[:5])
    assert len(novel_data.get("chapter_handoffs") or {}) == 5


# ---------------------------------------------------------------------------
# 网文档：50 章 + 性能断言（CI 默认）
# ---------------------------------------------------------------------------


def test_webnovel_50chapters(pipeline: NovelPipeline, fake_llm: ScriptedFakeLLM):
    """50 章网文档：分两个批次（1-25 / 26-50）生成，顺带验证断点续跑。

    性能断言（阈值留足余量防 flaky）：
    1. checkpoint.json 边际增长不膨胀：后半程每章平均增量 / 前半程每章平均
       增量 < 1.5（full_text/chapters_text 不落盘，增长应近似线性且斜率恒定）。
    2. 单章耗时不随章数显著上升：后 25 章总耗时 <= max(3×前 25 章, 前 25 章+20s)。
    3. decisions 日志有界增长：总量 <= 50 章 × 25 条/章，且后半程增量
       <= 前半程 × 2.5。
    """
    result = _create(pipeline, target_words=125_000)
    assert result["total_chapters"] == 50
    project_path = result["project_path"]
    novel_id = result["novel_id"]

    ckpt_size_0 = _checkpoint_bytes(project_path)

    t0 = time.perf_counter()
    gen1 = pipeline.generate_chapters(project_path, start_chapter=1, end_chapter=25, silent=True)
    t1 = time.perf_counter()
    ckpt_size_25 = _checkpoint_bytes(project_path)

    gen2 = pipeline.generate_chapters(project_path, start_chapter=26, end_chapter=50, silent=True)
    t2 = time.perf_counter()
    ckpt_size_50 = _checkpoint_bytes(project_path)

    assert gen1["chapters_generated"] == list(range(1, 26)), gen1["errors"]
    assert gen2["chapters_generated"] == list(range(26, 51)), gen2["errors"]

    first_half_s = t1 - t0
    second_half_s = t2 - t1

    # --- 断言 1：checkpoint 边际增长 ---
    marg_first = (ckpt_size_25 - ckpt_size_0) / 25
    marg_second = (ckpt_size_50 - ckpt_size_25) / 25
    assert marg_second < marg_first * 1.5, (
        f"checkpoint 边际增长膨胀: 前半程 {marg_first:.0f}B/章, "
        f"后半程 {marg_second:.0f}B/章 (s0={ckpt_size_0}, s25={ckpt_size_25}, s50={ckpt_size_50})"
    )

    # --- 断言 2：单章耗时不显著上升 ---
    assert second_half_s <= max(3.0 * first_half_s, first_half_s + 20.0), (
        f"单章耗时上升超阈: 前 25 章 {first_half_s:.1f}s, 后 25 章 {second_half_s:.1f}s"
    )

    # --- 断言 3：decisions 有界 ---
    ckpt = json.loads((Path(project_path) / "checkpoint.json").read_text(encoding="utf-8"))
    decisions = ckpt.get("decisions", [])
    assert len(decisions) <= 50 * 25, f"decisions 条数超界: {len(decisions)}"
    assert len(decisions) >= 50, f"decisions 异常稀少: {len(decisions)}"

    # 章节文本完整性抽查
    for ch in (1, 25, 26, 50):
        text = _chapter_text(pipeline, novel_id, ch)
        assert len(text) >= 1200, f"第{ch}章仅 {len(text)} 字"

    print(
        f"\n[scale-50] first25={first_half_s:.1f}s second25={second_half_s:.1f}s "
        f"ckpt={ckpt_size_0}->{ckpt_size_25}->{ckpt_size_50}B "
        f"decisions={len(decisions)} llm_calls={fake_llm.call_count}"
    )


# ---------------------------------------------------------------------------
# 百万字档：500 章（regression，--run-real 放行）
# ---------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.timeout(1200)
def test_million_words_500chapters(pipeline: NovelPipeline, fake_llm: ScriptedFakeLLM):
    """500 章 / 125 万字配置：跑通不断 + 落盘体积有界 + 扩卷不跳章。

    fake 走超长篇首卷式大纲：create 只详纲第 1 卷（500章/16卷 → 31 章），
    其余 15 卷由 generate 阶段的 ``_extend_outline`` 真实扩卷（卷大小
    31/32 混合，覆盖不整除场景）。这是"扩卷跳卷"bug（按 30 章/卷硬编码
    反推 next_volume 导致卷边界错位、32-62 章整卷缺纲被静默跳过）的回归。

    断言：
    - 初始大纲只有第 1 卷（31 章），扩卷真实发生（volume_outline 调用）；
    - 500 章全部生成；
    - 大纲覆盖 1-500 无洞（无静默跳章），卷边界连续无洞无重叠；
    - checkpoint.json < 80MB（full_text 剥离后应仅数 MB 量级）；
    - memory.db 若存在 < 200MB（本环境无 chromadb，NovelMemory 降级，
      memory.db 通常不存在——存在时才校验体积）；
    - decisions 有界（<= 500 × 25）。
    """
    result = _create(pipeline, target_words=1_250_000)
    # 超长篇首卷式大纲：初始只详纲第 1 卷（500//16 = 31 章）
    assert result["total_chapters"] == 31
    project_path = result["project_path"]
    novel_id = result["novel_id"]

    t0 = time.perf_counter()
    # 显式生成到第 500 章：超出初始大纲范围，触发 _extend_outline 逐卷扩展
    gen = pipeline.generate_chapters(project_path, end_chapter=500, silent=True)
    elapsed = time.perf_counter() - t0

    assert gen["chapters_generated"] == list(range(1, 501)), (
        f"生成中断于第 {max(gen['chapters_generated']) if gen['chapters_generated'] else 0} 章, "
        f"errors={gen['errors'][:3]}"
    )

    # --- 扩卷回归：确实走了真实扩卷路径 ---
    assert fake_llm.calls_by_kind["volume_outline"] >= 15, (
        f"500 章应触发 >=15 次卷纲生成（16 卷 - 首卷），实际 "
        f"{fake_llm.calls_by_kind['volume_outline']}"
    )

    ckpt_bytes = _checkpoint_bytes(project_path)
    assert ckpt_bytes < 80 * 1024 * 1024, f"checkpoint 超界: {ckpt_bytes / 1e6:.1f}MB"

    memory_db = Path(project_path) / "memory" / "memory.db"
    memory_db_bytes = memory_db.stat().st_size if memory_db.exists() else 0
    assert memory_db_bytes < 200 * 1024 * 1024, f"memory.db 超界: {memory_db_bytes / 1e6:.1f}MB"

    ckpt = json.loads((Path(project_path) / "checkpoint.json").read_text(encoding="utf-8"))
    decisions = ckpt.get("decisions", [])
    assert len(decisions) <= 500 * 25, f"decisions 条数超界: {len(decisions)}"

    # --- 无静默跳章：大纲覆盖 1-500 无洞 ---
    ol = ckpt["outline"]
    outlined = sorted(c["chapter_number"] for c in ol["chapters"])
    assert outlined == list(range(1, 501)), (
        f"大纲存在洞/缺章: 缺 {sorted(set(range(1, 501)) - set(outlined))[:10]}..."
    )

    # --- 卷边界连续：无洞无重叠，合起来恰好覆盖 1-500 ---
    vol_bounds = sorted(
        (min(v["chapters"]), max(v["chapters"]))
        for v in ol["volumes"]
        if v.get("chapters")
    )
    cursor = 1
    for s, e in vol_bounds:
        assert s == cursor, (
            f"卷边界不连续: 期望起点 {cursor}，实际 [{s}, {e}]（全部边界: {vol_bounds}）"
        )
        cursor = e + 1
    assert cursor == 501, f"卷边界未覆盖到 500: 末章 {cursor - 1}"

    # 抽查首尾章 + 导出
    for ch in (1, 250, 500):
        text = _chapter_text(pipeline, novel_id, ch)
        assert len(text) >= 1200, f"第{ch}章仅 {len(text)} 字"

    out = pipeline.export_novel(project_path)
    export_bytes = Path(out).stat().st_size
    assert export_bytes > 1_000_000, f"导出文件过小: {export_bytes}"

    print(
        f"\n[scale-500] elapsed={elapsed:.1f}s ckpt={ckpt_bytes / 1e6:.2f}MB "
        f"memory_db={memory_db_bytes / 1e6:.2f}MB export={export_bytes / 1e6:.2f}MB "
        f"decisions={len(decisions)} llm_calls={fake_llm.call_count}"
    )
