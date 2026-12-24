"""pipeline_ops — NovelPipeline 领域模块化子包。

从 ``src/novel/pipeline.py`` 抽出的全部业务逻辑，按职责拆分为 9 个模块：

- ``titles``             — 章节标题清洗/提取启发式
- ``checkpoint``         — checkpoint 读写 + state 列表去重/合并
- ``outline_ops``        — 大纲查询/占位补全/扩卷/resize
- ``chapter_record``     — 章节记录构建 + actual_summary 回填
- ``project_ops``        — 立项 / 大纲规划 / 续跑 / 导出 / 状态 / 健康度报告
- ``generation_context`` — Memory / 连续性摘要 / 前章摘要 / 生成态准备与单章装配
- ``generation_runner``  — 章节生成主循环 / 审稿分级处置 / 章后落盘与桥段登记
- ``revision_ops``       — 章节精修 / 读者反馈重写 / AI 校对 / 人工编辑保存
- ``setting_ops``        — 设定影响分析 / 设定保存备份 / 受影响章节传播重写

``NovelPipeline`` 上的同名方法全部保留为 thin wrapper 委托到这里；
``src.novel.pipeline`` 顶层继续 re-export 标题族函数与可 patch 符号，外部
import / ``unittest.mock.patch`` 路径 100% 保持不变。
"""
