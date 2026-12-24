# Agent 系统概览

本项目包含两套 LangGraph Multi-Agent 系统，分别用于视频制作和小说创作。

## 视频 Agent 系统 (src/agents/)

5 个专职 Agent 协作完成短视频制作：

| Agent | 模块 | 职责 |
|-------|------|------|
| Director | `director.py` | 任务分析、成本估算、流程调度 |
| ContentAnalyzer | `content_analyzer.py` | 题材分类、角色提取、风格推荐 |
| ArtDirector | `art_director.py` | 图片/视频生成 + GPT-4V/Gemini 质量评估 |
| VoiceDirector | `voice_director.py` | 情感分析 + TTS 参数调优 |
| Editor | `editor.py` | FFmpeg 视频合成、最终输出 |

**编排**: Director → ContentAnalyzer → ArtDirector → VoiceDirector → Editor

**关键文件**:
- `src/agents/graph.py` - LangGraph StateGraph 构建 + 断点续传
- `src/agents/state.py` - AgentState TypedDict
- `src/agents/utils.py` - 决策记录、JSON 提取
- `src/tools/` - Tool 层（SegmentTool, PromptGenTool, ImageGenTool, VideoGenTool, TTSTool, VideoAssembleTool, EvaluateQualityTool）

## 小说 Agent 系统 (src/novel/agents/)

**2026-04 架构重构 Phase 0-5 完工**：9 Agent 合并为 **5 个专职 Agent**。

| Agent | 模块 | 职责 | 替代 |
|-------|------|------|------|
| ProjectArchitect | `project_architect.py` | 项目骨架（synopsis / main_outline / characters / world / arcs / volume_breakdown），全部 propose/accept/regenerate 三段式 | NovelDirector / WorldBuilder / CharacterDesigner |
| VolumeDirector | `volume_director.py` | 单卷细纲 + 卷结算（propose_volume_outline + settle_volume + plan_volume_breakdown） | — |
| ChapterPlanner | `chapter_planner.py` | 单章 brief 组装（消费 LedgerStore snapshot），吸收 hook_generator + dynamic_outline | PlotPlanner |
| Writer | `writer.py` | 逐场景章节生成（2000-3000 字/章，单趟 one-shot 生成；writer_react 已删） | — |
| Reviewer | `reviewer.py` | 单入口审稿：LLM **二元 checklist**（P0-2，9 项是/否判定含跨章雷同项，fail→CritiqueIssue，兼容旧 issues 结构）+ consistency + style + brief_fulfillment 任务书兑现联合报告（**不打分只标问题**；P1-2 起 issue 带 `level` 分级 prose/chapter_structure/outline，处置动作由 pipeline 分级路由），吃 LedgerStore + StyleProfile + BriefValidator + 近 N 章 actual_summary 视野（`ScaleProfile.recent_window`，≤10 条 ×200 字） | ConsistencyChecker + StyleKeeper + QualityReviewer + ChapterCritic |

> FeedbackAnalyzer 逻辑下放到 `pipeline.apply_feedback` 直接 LLM 调用，不再作为独立 Agent。
> NovelDirector 仅保留 `plan_next_chapter` / `generate_volume_outline` / `generate_volume_milestones` 三个卷级工具方法。

**编排（2026-12 Writers' Room 条件图升级）**:
- 初始化：ProjectArchitect 多方法 propose/accept 链（MCP / CLI / agent_chat 各自驱动），默认文风按题材经 `default_style_for_genre(genre)` 推导（不再锁死爽文），`StyleBible` 扩展 `narrative_pov / register_style / dialogue_style` 并在 prompt 完整渲染
- 章节生成图（**真 LangGraph 条件状态图**，`src/novel/agents/graph.py`）：
  `chapter_planner → writer (整章一气呵成) → line_editor (专职去口语化/提纯书面质感，budget_mode 跳过) → post_writer (清洗+章内去重，位于审稿前) → reviewer (11项二元 checklist，含 prose_register / narrative_immersion) → review_triage`
  - **图内条件边 `_route_after_triage`（写回严格后置，零废稿污染）**：
    - `chapter_structure` + `high`（每章 ≤1 次）→ 回流 `chapter_planner`（带退稿清单重出节拍表，失败自动恢复 `best_draft_snapshot`）；
    - `prose_register / narrative_immersion / dialogue / trope_overuse / style_overuse` + `high`（每章 ≤1 次，非 budget_mode）→ 回流 `line_editor`（仅修文字不改剧情事实，含姓名漂移复检）；
    - 其余 → 进入 `state_writeback`（`ChapterCommitExtractor` 单次合并提取场记板 `ChapterHandoff` + 摘要 + 节拍指纹 + 账本增量 + 债务，并经 `ProjectUnitOfWork.commit_chapter` 一次原子落盘 `chapters/*.json` + `novel.json` + `graph.json`）→ `END`
  - 运行时不可序列化句柄（`ProjectUnitOfWork` / 缓存 `LLMClient` / 开关）通过 `ChapterRuntime` 经 LangGraph `config={"configurable": {"runtime": runtime}}` 注入
- 反馈重写：`pipeline.apply_feedback` → `Writer.rewrite_chapter()`

**关键文件**:
- `src/novel/agents/graph.py` - LangGraph 图构建 + sequential fallback
- `src/novel/agents/state.py` - NovelState TypedDict（**B2 已补全 pipeline 注入 key**：`chapters_text` / `novel_data` / `continuity_brief` / `current_chapter_brief` / `volume_progress` / `scale_profile` / `obligation_tracker` / `brief_validator` / `debt_extractor` —— langgraph 对未声明 key 静默丢弃，新增 state 写入必须先声明，回归测试 `tests/novel/test_state_keys.py`）
- `src/novel/services/tool_facade.py` - **NovelToolFacade**：MCP / CLI / agent_chat 三层共享的唯一业务入口（Phase 4）
- `src/novel/services/ledger_store.py` - **LedgerStore** facade：统一包装 ObligationTracker + ForeshadowingService + CharacterArcTracker + MilestoneTracker + EntityService
- `src/novel/services/brief_assembler.py` - BriefAssembler（继承 ContinuityService shim，逐步替代）
- `src/novel/services/prev_tail_summarizer.py` - **PrevTailSummarizer**（C3 真修，commit `15095b3`）：上章末 500 字 → ≤200 字结构化摘要 + 15-char verbatim 后校验。pipeline 所有 Writer 通道（generate / polish / apply_feedback / rewrite_affected）共用；ChapterPlanner 内部 wrapper 委托
- `src/novel/pipeline_ops/` - 从 `pipeline.py` 拆出的 9 个领域子模块（`pipeline.py` 3,710→513 行，仅保留薄编排门面与顶层 re-export，`patch("src.novel.pipeline.*")` 路径 100% 兼容）：`titles.py`（标题清洗/提取）、`checkpoint.py`（checkpoint 读写与去重/合并）、`outline_ops.py`（大纲查询/补全/扩卷/resize）、`chapter_record.py`（章节记录 + actual_summary 回填）、`project_ops.py`（立项/规划/续写/导出/状态与健康报告）、`generation_context.py`（内存/账本/上下文装配）、`generation_runner.py`（章节生成主循环/退稿重排/章后处理与桥段登记）、`revision_ops.py`（润色/反馈重写/校对/手工保存）、`setting_ops.py`（设定影响分析/保存/受影响章节重写）
- `src/novel/services/agent_chat_ops/` - 从 `agent_chat.py` 拆出的 5 个工具子模块（`agent_chat.py` 2,391→501 行，仅保留主循环与 `AgentToolExecutor` Mixin 组装，全部 re-export 与工具名 100% 兼容）：`schemas.py`（42 个工具 schema 与路由提示）、`chapter_tools.py`、`narrative_tools.py`、`quality_tools.py`、`proposal_tools.py`
- `src/novel/services/scale_profile.py` - **ScaleProfile**（Phase A3）：规模自适应阈值集，按章节数/目标字数分 short（≤15章或≤3万字）/ medium（≤100章或≤30万字）/ long 三档，收敛管线中散布的硬编码窗口/频率阈值；`to_state()` 可序列化进 checkpoint
- `src/novel/quality/` - **Phase 5** 质量评估（7 维度 + LLM-as-judge + A/B pairwise）
- `src/novel/services/debt_extractor.py` - **DebtExtractor**（narrative-control 已接线）：`state_writeback_node` 章后调用 `extract_from_chapter()` 登记进 ObligationTracker（幂等：按 `source_chapter`+描述去重，同章重写/续跑不重复；异常降级非阻塞 warning；LLM 不可用时自动退规则提取）。下游 `debt_summary` 注入 Writer / escalate / 伏笔回收兑现由此获得真实数据
- `src/novel/services/beat_registry.py` - **BeatRegistry**（P1-1 桥段登记库，打"重复性高、桥段单一"）：章后 `_record_chapter_beats`（pipeline `_postprocess_generated_chapter`）LLM 抽取 1-3 个事件类型级 beat 标签 + 场景类型（规则关键词表降级），幂等登记（同章替换），持久化 `novel.json.beat_registry`（旧项目缺字段视为空库）；`_assemble_chapter_context` 组装负面清单（近 N 章硬性禁止 + 全书频次 ≥K 软性警告，N/K 走 `ScaleProfile.beat_forbid_window`/`beat_overuse_threshold`）注入 `state["beat_constraints"]` → ChapterPlanner 进规划 prompt + `ChapterBrief.forbidden_beats/overused_beats` → Writer 场景 prompt 显式禁止指令（与 `_ANTI_REPETITION` 并列）。测试 `tests/novel/test_beat_registry.py`（含 fake LLM 3 章闭环）
- `src/novel/tools/` - ChapterDigest / BriefValidator / StyleAnalysisTool / writer_postprocess（BM25Retriever / CharacterTool / WorldSettingTool / ConsistencyTool / QualityCheckTool / ForeshadowingTool / react_writer_tools 已删；StyleAnalysisTool 仍在，`pipeline.py` polish_chapters 在用；**BriefValidator 已接线** `reviewer_node`：任务书兑现缺口以 `brief_fulfillment` issue 并入 CritiqueResult，只标问题不重写，LLM 不可用/任务书为空时跳过）。接线回归测试 `tests/novel/test_narrative_control_wiring.py`
- 规划文档 `specs/architecture-rework-2026/`（AUDIT / DESIGN / PHASE4 / PHASE5 / README）

**分层测试**:
- CI 默认档（无需 API key）：`tests/novel/test_scale.py` 短篇 5 章 + 网文 50 章两档（真 Agent 全链路 + `tests/novel/fake_llm.py` 的 ScriptedFakeLLM），连同 `tests/novel/test_state_keys.py` 的 NovelState key 保留回归一起跑。
- regression 档（离线但慢）：`test_scale.py::test_million_words_500chapters`（500 章 ≈ 125 万字配置，本地约 47s），被 `tests/conftest.py` 的 `--run-real` 门默认 skip，加 `--run-real` 放行。
- real_run 真机档：`tests/novel/test_real_smoke.py`（1 章 create + generate 最小闭环，需 `DEEPSEEK_API_KEY`，无 key 自动 skip），同样需 `--run-real` 放行；不要进 CI。
- 真机手工档入口（脚本，非 pytest）：`scripts/verify_novel_fixes.py`（fix 回归检查 + 多章真机跑）、`scripts/quality_regression.py`（质量回归）。

## AI 导演系统 (src/scriptplan/)

从灵感出发自动生成短视频的规划系统：

| 模块 | 职责 |
|------|------|
| `idea_planner.py` | 灵感 → 概念（主题/情绪/风格/受众） |
| `script_planner.py` | 概念 → 分段脚本（镜头/画面/旁白） |
| `asset_strategy.py` | 素材策略（静态图 vs AI 视频） |
| `models.py` | Pydantic 数据模型 |

入口: `src/director_pipeline.py`

## 共同特性

- LangGraph 依赖：仅小说侧（`src/novel/agents/graph.py`）为可选，未安装时自动 fallback 为顺序执行；视频侧（`src/agents/graph.py` + `src/agent_pipeline.py`）硬依赖，langgraph 缺失直接报错
- API key 注入：通过 `src/utils/api_keys.py` 线程本地覆盖层（任务 worker 经 `X-Api-Keys` 头注入，不写进程级 `os.environ`，多用户并发安全）；敏感配置写 `config.local.yaml`（`src/config_manager.py` + `src/api/settings_routes.py`，已 gitignore）
- 省钱模式 (`--budget-mode`): 规则替代 LLM，降低成本约 40%
- 断点续传: 中断后从上次进度继续
- 决策日志: 全流程审计追踪
