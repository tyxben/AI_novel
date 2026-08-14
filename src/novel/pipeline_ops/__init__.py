"""pipeline_ops — NovelPipeline 纯函数/staticmethod 子包（Phase A1 重构）。

从 ``src/novel/pipeline.py`` 抽出的无状态辅助逻辑，按职责分模块：

- ``titles``         — 章节标题清洗/提取启发式
- ``checkpoint``     — checkpoint 读写 + state 列表去重/合并
- ``outline_ops``    — 大纲查询/占位补全/扩卷/resize
- ``chapter_record`` — 章节记录构建 + actual_summary 回填

``NovelPipeline`` 上的同名方法全部保留为 thin wrapper 委托到这里；
``src.novel.pipeline`` 顶层 re-export 标题族函数，外部 patch 路径不变。
"""
