"""真机冒烟档（Phase B2）：1 章 create_novel + generate_chapters 最小闭环。

定位
----
- 三档离线规模测试（``test_scale.py``，ScriptedFakeLLM）证明不了真实 LLM
  通路的接线健康；本模块是最小成本的真机验证入口。
- 被 ``tests/conftest.py`` 的 ``--run-real`` 门默认 skip（``real_run``
  marker 在 ``_REAL_RUN_MARKERS`` 内）；不要在 CI 默认档跑。
- 需要 ``DEEPSEEK_API_KEY``（从环境变量或项目根 ``.env`` 读取，与
  ``scripts/verify_novel_fixes.py`` 同款加载方式）；无 key 时
  ``pytest.skip``，不算失败。

手动运行::

    .venv/bin/python -m pytest tests/novel/test_real_smoke.py -q --run-real -s
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from src.novel.config import NovelConfig
from src.novel.pipeline import NovelPipeline

pytestmark = [
    pytest.mark.real_run,
    pytest.mark.no_stub_pa_outline,  # 走真实 LLM，禁用 conftest autouse stub
]

_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv() -> None:
    """与 scripts/verify_novel_fixes.py 一致的手动 .env 加载。"""
    env_path = _ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip().strip("'\"")
            if k and k not in os.environ:
                os.environ[k] = v


@pytest.fixture(scope="module")
def real_workspace(tmp_path_factory):
    _load_dotenv()
    if not os.environ.get("DEEPSEEK_API_KEY"):
        pytest.skip("无 DEEPSEEK_API_KEY，跳过真机冒烟（环境变量或 .env 提供）")
    ws = tmp_path_factory.mktemp("real_smoke") / "workspace"
    ws.mkdir()
    return str(ws)


def test_real_one_chapter_smoke(real_workspace: str):
    """1 章最小闭环：create_novel → generate_chapters(1) → 章节落盘。

    断言刻意保持宽松（真机输出有自然波动）：
    - create_novel 产出 outline / characters / world_setting；
    - generate_chapters 生成第 1 章且无 errors；
    - 章节文件存在且 ≥ 500 字。
    """
    pipeline = NovelPipeline(config=NovelConfig(), workspace=real_workspace)

    created = pipeline.create_novel(
        genre="玄幻",
        theme="少年觉醒古老血脉，在门派中逆境成长",
        target_words=2_500,  # 2500/章 → 1 章
    )
    assert created["outline"], "create_novel 未产出大纲"
    assert created["characters"], "create_novel 未产出角色"
    assert created["world_setting"], "create_novel 未产出世界观"
    project_path = created["project_path"]
    novel_id = created["novel_id"]

    gen = pipeline.generate_chapters(
        project_path, start_chapter=1, end_chapter=1, silent=True,
    )
    assert gen["chapters_generated"] == [1], gen["errors"]
    assert not gen["errors"], gen["errors"]

    fm = pipeline._get_file_manager()
    text = fm.load_chapter_text(novel_id, 1) or ""
    assert len(text) >= 500, f"第1章正文过短: {len(text)} 字"

    print(f"\n[real-smoke] 第1章 {len(text)} 字, project={project_path}")
