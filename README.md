# 🎬 AI 创意工坊

> AI 驱动的一站式中文内容创作平台 — **AI 长篇小说创作** + **短视频自动制作** + **AI PPT 生成**，支持 Next.js Web UI / CLI / MCP 三种使用方式。

[![Python](https://img.shields.io/badge/Python-3.10+-blue)](https://python.org)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)
[![Version](https://img.shields.io/badge/version-v5.0-orange)](https://github.com/tyxben/AI_novel/releases)
[![Arch](https://img.shields.io/badge/arch-Writers'%20Room%20%2B%20System%20One%20(Jev)-blue)](specs/architecture-rework-2026/)

---

## 功能亮点

### AI 长篇小说（核心模块，v3.0 Writers' Room + System One 引擎）

> v3.0 全面升级：**真 LangGraph 条件状态图（Writers' Room）** + **System One 本地小模型副主编（Micro-Slice Jev）** + **自然活人语感与反 AI 味全链路精修** + **原子事务提交**。

**Writers' Room 条件图编排（`src/novel/agents/graph.py`）**
- **5+2 专职流水线** — `ProjectArchitect`（立项骨架三段式）/ `VolumeDirector`（单卷细纲与卷结算）/ `ChapterPlanner`（单章节拍表与写前防雷同）/ `Writer`（整章一气呵成生成）/ `LineEditor`（专职去口语化与反 AI 味文学精修）/ `Reviewer`（11 项二元 checklist 联合审稿）/ `StateWriteback`（单次合并提取场记板与账本增量，`ProjectUnitOfWork` 单点原子提交）
- **图内条件路由（零废稿污染）** — `ReviewTriage` 按问题级别自动分流：`chapter_structure` 高危问题回流 `ChapterPlanner` 重排节拍表（失败自动恢复 `best_draft_snapshot`）；文风/AI 味/对话高危问题回流 `LineEditor` 定向修文字不改剧情；终审通过后才统一落盘

**System One 原生决策引擎（真·Jev 范式 · `LiquidAI/d1-2B`）** `NEW`
- **非自回归单次前向多问并发（Zero Output Tokens）** — 告别通用生成模型套 A/B 选择题，原生接入 **`LiquidAI/d1-2B`**（1.92B，3.6GB，128K 上下文，原生支持中文与图像/视频）或标准 **`/v1/systemone`** 接口（Ollama 0.35+ `clef-flash` / TypeSafe Jev API）。一次前向传播并行输出全部 `noul` / `choice` / `score` / `text` 校准概率，短上下文 **60–90ms**，3,500 字整章 10 问并发仅 **~1.4s**（Apple Silicon MPS `float16`）：
  1. **写前桥段查重**（`ChapterPlanner`）— 75ms 拦截连续重复套路
  2. **0.1ms AI 味嗅探 + 原生双问精修门控**（`LineEditor`）— 确定性拦截 AI 否定排比腔与硬禁套话 + 原生口语/电报体定位
  3. **整章 1 次前向并发预检**（`Reviewer`）— 一次吞入整章与角色档案，输出 `【System One 预审重点核查区】` 辅助大模型终审
  4. **中等缺陷联合升级路由**（`ReviewTriage`）— 存在多个中等隐患时由原生 `Choice` 判定 `replan / line_edit / commit`
  5. **语义里程碑与角色状态核验**（`MilestoneTracker` + `inspect_character_state`）— 100% 抗中文否定陷阱，一次前向同时判定死亡/立场/伤势并零生成抽取核心地点；并预置广播剧台词说话人+情绪、Agent Chat 意图路由原语
- **双原生后端 + Web UI 一键自检** — 支持本机 `LocalD1DecisionBackend`（自动发现 `~/.cache/decision_models/d1-2B`）及标准 `SystemOneHTTPBackend`（`/v1/systemone`）；在 Web UI「设置 → System One 原生决策模型」中一键探测硬件、扫描模型、跑 4 项自检并切换「质量优先 / 极速跳过」策略

**自然活人语感 & 反 AI 味精修** `NEW`
- **双极防线** — 既杜绝口语水文，也整治 AI 常见的"极简否定排比 + 连续五字冷硬金句体"（`不是A，而是B` / `没有A，只有B` / `并未/未曾/不曾` 高频套话）
- **0.1ms 确定性嗅探器** — `detect_ai_minimalist_tics` 实时定位 AI 句式堆砌段落并送入 `LineEditor` 定向润色，同时平衡全题材风格预设的句长与生活气息

**长篇一致性与叙事控制**
- **Phase 4 三段式工具层** — `propose / accept / regenerate` 覆盖 9 类实体，MCP / CLI / `agent_chat` 三层共享 `NovelToolFacade`
- **账本与防复读双引擎** — `LedgerStore`（伏笔/叙事债务/角色状态/里程碑）+ `BeatRegistry`（桥段频次登记与负面清单）+ `PrevTailSummarizer`（物理切断 Writer 直读上章原文，防跨章 verbatim 复读）+ `ScaleProfile`（短/中/长篇阈值自适应）
- **Phase 5 质量评估 & 测试基线** — 7 维度质量仪表盘（伏笔兑现率硬门禁 >= 60%）+ 双向 A/B 去偏；CI 基线 **4,879+ pytest 全绿 + Next.js 前端全量编译通过**

### 写作内核与长篇连载三大升级（v5.0） `NEW`
- **章节实时流式伴写工坊（`stream_chapter_writer.py` + `stream_chapter_routes.py` + `live-chapter-writer-panel.tsx`）** — `POST /api/novels/{id}/chapters/generate/stream` 实时推送 Writers' Room 5 阶段轨迹（`节拍规划 → 正文执笔 → 文学精修 → 主编审稿 → 原子落盘`）与逐字 SSE 流式吐字（原生流式过滤 `<think>` 推理块、支持省钱模式与特别指令），中途一键停止绝不写坏磁盘，离线无 Key 自动进入零破坏流式预览
- **样章文风克隆引擎（`style_cloner.py` + `style_bible_routes.py` + `style-cloner-panel.tsx`）** — 贴入 1–3 段标杆样章（内置 3 套精选风格示例）即可 0ms 提取 5 维量化文风指纹（平均句长、对白占比、感官 4 通道分布、段落节奏、叙事视角与 AI 味嗅探），融合 LLM/离线规则生成可编辑 `StyleBible` 并原子写入项目，下一章立即生效于 `Writer` 与 `LineEditor`
- **多卷长篇连载控制台（`volume_console.py` + `volume_routes.py` + `volume-console-section.tsx`）** — 将 `VolumeDirector` 与 `VolumeSettlement` 完整前端化：可视化分卷切换（兼容旧单卷自动合成）、里程碑与伏笔收束进度、一键卷末结算复盘（留存卷末钩子与待继承伏笔）、以及一键规划并开启下一卷细纲（自动顺延章号、继承未结里程碑与债务并原子扩展全书规模）

### 前端工作台全站视觉与交互精修（v4.11 / v4.11.1）
- **全屏抽屉 Portal、共享模态栈 & 创作总览自适应布局（`app-shell.tsx` + `modal-stack.ts` + 4 个工坊抽屉 + `novel/[id]/page.tsx` + `overview-section.tsx`）** — 全部 4 个侧边抽屉升级 `createPortal(..., document.body)` 与引用计数滚动锁/顶层 `Escape` 栈，补全广播剧/分镜脏修改保护与 IP PPT 生成中关闭确认；修复「创作总览」完成度（含超额进度 `>1.0`）与无任务时右栏 340px 空白，后台静默刷新失败不再卸载已打开草稿
- **并发防丢、Pydantic 契约对齐与核心核销精度（`settings-editor-section.tsx` + `chapters-section.tsx` + `outline_ops.py` + `debt_reconciler.py` + `ppt_routes.py` + `custom_voice_provider.py`）** — 设定集改为按脏分区局部提交、保存中保留新输入、远程更新需确认覆盖、列表框失焦拆词不吃逗号回车并全量对齐后端 Pydantic 枚举；统一前后端字数口径并锁定保存切换态防丢字；修复 `resize_novel` 原子扩缩容、补齐沙箱 `GET /api/ppt/{id}/preview`、加固叙事债同分句/疑问/条件/误以为拦截与长线伏笔保护、服务端托管自定义 TTS `api_key_origin` 与 `api_key_env` 白名单
- **编剧对话、反馈改稿、叙事控制与效能看板闭环（`agent-chat-section.tsx` + `feedback-edit-sections.tsx` + `narrative-control-section.tsx` + `analytics/page.tsx` + `usage_tracker.py`）** — Agent Chat 按会话与请求代际隔离、去除重复当前句入模；Feedback 接入 `subscribeTaskProgress` 并细化分章失败回报；分卷统计纳入已兑现债务、500 章弧线条封顶不溢出；`/analytics` 服务端 `exclude_test` 保证 KPI/趋势图与列表 100% 一致并识别 `d1_gate`；`/prompts` 恢复 `universal` 过滤、`/settings` 补齐 Moonshot/Zhipu 管理、`/video/[id]` 适配导演成片字段

### 双引擎深度审计与安全/稳定性全面加固（v4.10）
- **数据安全与防丢防线（`novel_routes.py` + `file_manager.py` + `unit_of_work.py` + `settings/page.tsx`）** — 修复 Web 设定页保存误删 `outline.template/acts/volumes` 与 `world_setting.factions`（改为完整回传 + 顶层合并 + `FileManager.update_novel_atomic` 并发锁原子落盘）；修复 React 19 StrictMode 下 `/settings` 初次挂载清空 `localStorage` API Key 的 P0 缺陷；新增章节编辑态切章与关闭页面未保存保护
- **凭据与路径安全沙箱（`settings_routes.py` + `custom_voice_provider.py` + `audio_drama_routes.py` + `audio_drama.py`）** — 自定义克隆 TTS 绑定 `api_key_origin`，更换 `base_url` 自动清空旧密钥并拒绝跨源携带鉴权头，强制 50 MB 体积上限与音频魔数校验；广播剧 `reference_audio` 严格限制于当前小说项目目录内，杜绝越权读取本机文件；Gemini 验 key 改走 `x-goog-api-key` 请求头
- **任务取消、I2V 预算熔断与叙事债高精度核销（`task_queue/` + `storyboard_renderer.py` + `debt_reconciler.py` + `inline_rewriter.py` + `generation_runner.py`）** — 排队任务 `claim_pending_task` 原子抢占 + 取消 Future + 终态不可覆盖，渲染回调透传 `TaskCancelled`；I2V 去除运行异常隐式二次重提，提交前预占配额/预算并逐镜即时落盘缓存键；词法核销收紧同分句共现、过滤未来态计划词与角色名误触发，自动核销绝不误删 `long_tail_payoff`；划词精修流式中断或超长截断自动拦截采纳，全站补齐「兑现债务 / 影响分析 / 重写受影响章节 / 生成规划」前后端 422 契约对齐

### 划词 AI 局部流式精修 & 叙事债自动核销闭环（v4.9）
- **双栏编辑器「划词 AI 伴写」（`inline_rewriter.py` + `POST .../inline-rewrite/stream` + `chapters-section.tsx`）** — 阅读与编辑双模式选中任意段落（或一键选中首段）即可唤出 5 模式精修条（去 AI 味 / 扩写画面 / 加强冲突 / 改为对话 / 自定义指令），SSE 实时逐字吐字预览 + LCS 行内红绿 Diff 对比 + 一键「采纳并保存」与按章撤销栈（无 API Key 时自动走本地去 AI 味规则润色）
- **叙事债自动核销引擎（`debt_reconciler.py` + `state_writeback.py` + `POST .../narrative/reconcile-debts`）** — 写完每章自动执行三步核销（重复债归一化去重 + 可选 `d1-2B` 零 Token 并发核验 + 中文完结信号词法核销与短期 `must_pay_next` 跨 5 章自然归档，绝不误删 `long_tail_payoff` 长线伏笔），并在「主编体检」「叙事控制」提供一键智能核销入口

### 小说创作者工作台重构 & 实测视觉/体检质量打磨（v4.8）
- **5 阶段单行工作台 + 双栏沉浸读写器（`novel/[id]/page.tsx` + `chapters-section.tsx` + `overview-section.tsx`）** — 将顶部 14 个平铺按钮重构为 `创作总览 / 正文读写 / 资产圣经 / 主编体检 / 发布宣发` 5 大阶段主导航与轻量二级切换；「正文读写」升级为左目录（搜索/筛选/批量发布）+ 右沉浸式中文阅读/编辑双栏画布（字号切换、本章一键广播剧/漫剧/校对）；总览升级书本英雄卡与快捷动线，全球侧边栏支持一键折叠释放写作宽屏画布
- **实测视觉与 128K 体检精准修复（`publishing_kit.py` + `character_portrait.py` + `storyboard_renderer.py` + `volume_health_audit.py`）** — 自动识别并跳过离线占位定妆卡避免推文封面标题叠字、渲染前剥离中文字体不支持的 emoji 消灭 `□` 豆腐块、新增中文避头尾标点换行与内部提示词清洗消灭分镜卡孤立标点/prompt 外露、校准 128K 体检分类扣分封顶与债务归一化去重

### 漫剧高潮镜头真动态 I2V 图生视频引擎 & 成本熔断（v4.7）
- **SiliconFlow Wan2.1 I2V 适配器 & 全 5 引擎 `/analytics` 记账（`src/videogen/siliconflow_backend.py` + `base_backend.py`）** — 新增高性价比 `Wan-AI/Wan2.1-I2V-14B-720P` 图生视频后端（复用 `SILICONFLOW_API_KEY`，无首帧自动切 T2V）；全 5 个视频后端（SiliconFlow / 可灵 / 即梦 / MiniMax / Sora）自动记入 `/analytics`（`category="video"`），视频下载强制 SSRF 校验、200 MB 流式上限与原子落盘
- **单镜 I2V 缓存（`$0` 复用）+ 镜头数/预算硬熔断（`storyboard_renderer.py` + `storyboard_auto_producer.py`）** — 按 `visual_prompt + 首帧哈希 + 引擎 + 时长` 持久化单镜动态片段（`storyboards/chapter_XXX_shot_YY_i2v.mp4`），重渲染调整字幕/BGM/转场零重复花钱；默认单章最多新生成 3 个高潮镜头（支持自定义 `max_ai_video_shots` 与 `max_ai_video_budget_usd`），超限自动降级免费 Ken Burns 运镜
- **全端透传与分镜抽屉实时成本预估（API / Worker / MCP / CLI / `storyboard-studio-drawer.tsx`）** — 分镜抽屉启用 AI 动态视频时自动展开引擎选择、单章上限、缓存复用与实时花费预估，单镜显示「已缓存 I2V 片段（$0 复用）」徽章

### Web 端克隆音色交互 & SSE 实时任务流（v4.6）
- **资产圣经参考音频上传 / 在线试听 / 清除（`asset_bible_routes.py` + `asset-bible-panel.tsx`）** — 角色卡支持直接上传 `.wav/.mp3/.m4a/.ogg/.flac`（≤10 MB，严格隔离于 `assets/voice_refs/`）、内置 `<audio>` 实时试听、编辑参考台词并一键清除，免命令行配置零样本音色克隆
- **设置页自定义克隆 TTS 引擎可视化配置 & 一键试音（`settings_routes.py` + `settings/page.tsx`）** — 支持网页可视化配置 `openai_compat` / `fish_speech` / `cosyvoice` 及单价，内置 `POST /api/settings/test-custom-tts`（含 SSRF 拦截与真实试音延迟/体积探测），保存设置自动保护掩码密钥不被覆盖
- **全工作台任务进度 SSE 实时流（`GET /api/tasks/{task_id}/stream` + `frontend/lib/use-task-stream.ts`）** — 小说写作、批量有声剧、漫剧全自动出片与视频渲染全面升级 `EventSource` 毫秒级推送（断线自动平滑回退轮询）

### MCP & CLI 全链路工坊打通 & 后端核心模块化收口（v4.5）
- **42 个全链路 MCP 工具（`mcp_server.py` 1,260→125 行 + `src/mcp_tools/` 6 模块）** — 新增 12 个 v3.1–v4.4 创意工坊与成本统计 MCP 工具（`novel_asset_bible_get/sync`、`novel_generate_portraits`、`novel_audio_drama_build`、`novel_storyboard_build`、`novel_auto_produce`、`novel_editorial_audit`、`novel_golden_three_polish`、`novel_export_epub`、`novel_publishing_kit`、`novel_export_ip_bundle`、`analytics_usage_summary`），Claude Code / Cursor / Antigravity 可一句话驱动从立项到成片、EPUB、宣发图和交付包的完整流水线
- **22 个 `novel` CLI 子命令 + `analytics`（`main.py` 1,635→87 行 + `src/cli/` 7 模块）** — 补齐 `novel asset-bible / portrait / audio-drama / storyboard / auto-produce / audit / golden-three / epub / publish / bundle` 与顶层 `analytics` 命令，全部支持 `--json` 机器可读输出与 Rich 终端表格
- **全仓巨型入口全面模块化** — 后端 `src/novel/pipeline.py`（3,710→513 行，`src/novel/pipeline_ops/` 9 模块）与 `src/novel/services/agent_chat.py`（2,391→501 行，`src/novel/services/agent_chat_ops/` 5 模块）连同 `mcp_server.py` / `main.py` / 前端 `novel/[id]/page.tsx` 全部完成零破坏性拆解

### 音画成片质量升级 & 工程架构瘦身（v4.4）
- **自定义音色克隆 / 外部 TTS 引擎（`src/tts/custom_voice_provider.py`）** — 支持 OpenAI 兼容 `/v1/audio/speech`、Fish Speech `/v1/tts` 与 CosyVoice 零样本参考音频克隆（资产圣经角色支持绑定 `reference_audio` 参考样音，严格 SSRF 与路径白名单隔离，异常自动平滑回退 Edge TTS，费用实时记入 `/analytics`）
- **漫剧影院级 `xfade` 转场 & 人声 BGM 自动闪避（`storyboard_renderer.py` + `audio_drama.py`）** — 支持电影淡入淡出 / 平滑横推 / 溶解 / 推进转场并自动同步校准 SRT 字幕时间轴；内置 FFmpeg `sidechaincompress` 人声触发 BGM 自动闪避混音（旧版 FFmpeg 自动降级 `amix`）
- **前端巨型页面模块化瘦身 + 三路严格 CI 门禁** — 将 4,674 行 `/novel/[id]` 单体页面拆分为 8 个清晰模块并接入 `next/dynamic` 按需懒加载（主文件减至 320 行、页面自身包体缩减 88%）；全仓 Ruff 0 告警严格必过 + 4,994 Pytest + 5 条离线 Playwright 浏览器冒烟门禁全绿

### 出版级 EPUB3 电子书 & 平台宣发/合规预检套件（v4.2） `NEW`
- **零重依赖标准 EPUB3 生成器（`src/novel/services/epub_exporter.py`）** — 纯 Python 生成严格符合 EPUB 3.0 规范（兼容 EPUB2 `toc.ncx`）的电子书，自动嵌入「资产圣经」封面原画、书名页、人物志与全本目录，支持微信读书 / Apple Books / Kindle 直接试读，并同步打入 `.zip` IP 交付包
- **合规预检 & 4 大平台爆款宣发工坊（`src/novel/services/publishing_kit.py` + `src/api/publishing_routes.py`）** — 小说工作台全宽「发布宣发」Tab 一站集成：5 类网文敏感词 + 自定义词合规预检、番茄 / 起点 / 晋江 / 小红书 4 平台书名/简介/钩子章名/推文文案一键包装，以及融合资产圣经原画的 **1080×1440 (3:4) 高清推文封面卡** 直出下载

### 视觉一致性上限突破：角色定妆照 & 真·参考图图生图（v4.1） `NEW`
- **角色定妆照一键生成（`src/novel/services/character_portrait.py`）** — 在「资产圣经」角色卡点击「一键生成定妆照」，自动走 `d1-2B` 视觉质检（防崩脸/多手/乱码，不通过自动修正重绘；无生图 Key 自动降级 768×1024 电影感立绘定妆卡），通过后自动锁定为角色 `reference_image` 并同步入剧照池
- **真·参考图图生图跨镜不换脸（`src/imagegen/` + `novel_to_storyboard.py` + `storyboard_auto_producer.py`）** — `ImageGenerator.generate_with_reference()` 支持 SiliconFlow / 阿里云万相携带 base64 角色参考图生图（模型不支持 I2I 时自动平滑回退文生图）；漫剧逐镜重绘与全自动出片自动解析出场角色定妆图注入并标注「参考图一致」溯源徽章，全部生图开销自动计入 `/analytics` 效能看板

### 产品化与开箱即用（v4.0） `NEW`
- **一键启动 & Docker Compose 编排（`start.sh` + `docker-compose.yml`）** — 本地执行 `./start.sh` 单命令自动识别 `.venv`/Node 并拉起前后端（`Ctrl+C` 干净回收全部子进程）；容器部署执行 `cp .env.example .env && docker compose up -d` 即刻就绪
- **3 步首次使用引导向导（`/` 创作台首页）** — 引导完成「配置大模型 API Key → 探测硬件并一键启用/自检本地 `LiquidAI/d1-2B` → 选用精选模板开启第一部小说」，支持随时收起与重开
- **成本与 `d1-2B` 省钱效能仪表盘（`/analytics` · `src/utils/usage_tracker.py`）** — 线程安全 SQLite 账本自动统计每次 LLM Token 费用、多模态花费与本地 `d1-2B` 拦截省钱额及毫秒级提速对比，前端纯 SVG 趋势图按天/按项目/按模型实时透视

### 无人值守全自动出片、整卷批产 & IP 资产包一键交付（v3.4） `NEW`
- **漫剧整章一键全自动出片（`src/video/storyboard_auto_producer.py`）** — 通过任务队列（`TaskType.storyboard_auto_produce`）无人值守完成「全镜出图 → `d1-2B` 视觉质检不通过自动修正提示词重绘（最多 2 次，离线自动降级电影感分镜卡）→ 自动回填资产圣经剧照槽 → 自动挂接多角色情绪配音 → 直出 9:16 H.264/AAC MP4 + 竖屏 SRT」
- **整卷多角色广播剧批量生成 & 完整 IP 交付包 `.zip` 导出（`src/novel/services/ip_bundle_exporter.py`）** — 支持按章段/全书后台批产有声广播剧（`TaskType.audio_drama_batch`，断点跳过已合成章）；并一键将小说全本 `.txt/.md`、资产圣经与剧照、广播剧合集、漫剧 MP4/SRT、带原画 10 页路演 `.pptx` 与 `MANIFEST.json` 打包为标准 `.zip` 下载

### 主编体检台：128K 整卷全局体检 & 黄金三章 A/B 精修（v3.4） `NEW`
- **128K 整卷全局体检仪（`src/novel/services/volume_health_audit.py`）** — 结合确定性指标与本地 `LiquidAI/d1-2B`（128K 上下文）单次前向审查整卷，前端全宽渲染纯 SVG **情绪张力 & 章末钩子双折线图**、配角掉线预警（连续缺席 ≥4 章）、亡者复活/平淡连章/AI 味尖峰告警与未兑现伏笔债务清单
- **黄金三章精修台（`src/novel/services/golden_three_polish.py`）** — 围绕开篇钩子、冲突前置、主角记忆点、章末留存钩、文风反 AI 味五维诊断第 1–3 章，支持一键生成 **版本 A（强冲突快节奏）** vs **版本 B（高沉浸悬念）** 并排评分对比，采纳写回前自动生成 `.bak.json` 原稿备份

### 统一「IP 资产圣经（Asset Bible）」跨工坊联动 `NEW`
- **项目级统一资产中心（`src/novel/services/asset_bible.py` + `src/api/asset_bible_routes.py`）** — 在小说工作台「资产圣经」Tab 中一次性锁定全书**全局视觉定调、角色配音音色、跨镜外貌定妆提示词、核心场景锚点**与 **4 个 IP 路演原画槽位**（原子落盘 `asset_bible.json`，严格路径白名单隔离），支持与广播剧/分镜双向一键同步
- **三工坊自动继承与原画反哺** — 广播剧第 1–N 章自动继承全局音色表并支持音色独立回写；漫剧分镜自动复用锁定角色定妆提示词、画风与场景锚点；IP 路演 `.pptx` 自动按比例无变形裁切嵌入精选剧照（P1 封面 / P4 世界观 / P5 主角卡 / P8 精彩试读）

### 多角色有声书 / 广播剧工坊 `NEW`
- **小说章节一键转广播剧（`src/tts/audio_drama.py`）** — 自动将章节切分为旁白与对白句，调用 `LiquidAI/d1-2B` 并发标注每句的**说话人归属 + 6 种情绪语气**（暴怒/嘲讽/恐惧/悲伤/兴奋/平静；离线时平滑降级中文规则）
- **多音色自动配音 & FFmpeg 混音** — 按角色画像自动分配 8 组微软中文神经音色（`edge-tts`）与情绪语速/音调韵律，支持前端可视化微调台本与配音表，换人自动插静音并支持 BGM 混音导出 MP3

### 小说 → 推文漫剧一键联动 & 有声漫剧直出成片 `NEW`
- **所见即所得有声漫剧闭环（`src/video/novel_to_storyboard.py` + `src/video/storyboard_renderer.py`）** — 直接从 `novel.json` 抽取本章出场角色外貌生成**跨镜定妆锚点**，生成可编辑 9:16 分镜表；渲染时直接复用分镜图（无图自动生成电影风暗色分镜卡）+ `static_ken_burns`/`ai_video` 动静路由 + **多角色情绪配音** + 自动时间轴 SRT 字幕，一键合成 H.264/AAC 竖屏 MP4 并在前端抽屉内置 `<video>` 试看与下载
- **本地 `d1-2B` 免费视觉质检 + 动静成本路由（`src/video/d1_vision_qc.py`）** — 利用 `LiquidAI/d1-2B`（`LFM3-VL-2B` 原生视觉能力）单次前向审查分镜图的人物崩坏/图文一致/乱码文字/构图质感，替代昂贵的云端 Vision API；并按镜头动态自动决策免费 `static_ken_burns` 还是 `ai_video`

### 短视频制作
- **三种生成模式** — 经典流水线 / Agent 智能质控 / AI 导演（灵感一键出片）
- **AI 导演模式** — 输入一句灵感，AI 自动生成脚本 → 分镜 → 画面 → 配音 → 成片
- **多 LLM 后端** — 支持 Gemini / DeepSeek / SiliconFlow / OpenAI / Kimi / Kimi Coding / MiniMax / 智谱 / Ollama 9 个 Provider，支持分阶段快慢模型分层配置
- **多图片生成后端** — SiliconFlow（免费）/ 阿里云万相 / Together.ai / 本地 Stable Diffusion
- **AI 视频片段生成** — 可灵 Kling / 即梦 Seedance / MiniMax 海螺 / OpenAI Sora
- **Agent 智能模式** — LangGraph 5 Agent 编排（导演/内容分析/美术总监/配音导演/剪辑师），自动质量评估与重试
- **省钱模式** — 规则替代 LLM，跳过质量检查，成本降低约 40%

### AI PPT 生成 & 小说 IP 路演 Deck `NEW`
- **9 阶段演示文稿管线（`src/ppt/`）** — 支持从主题或长文档出发，自动完成文档分析 → 内容提取与扩充 → 演示策略与叙事设计 → 可编辑大纲 → 逐页内容创作 → 视觉编排与 AI 配图 → HTML 实时预览 → `.pptx` 导出与质量检查
- **小说一键生成 IP 路演提案 PPT（`src/ppt/novel_ip_deck.py`）** — 直接读取 `novel.json` 与样章正文，1 秒内零额外 LLM 成本生成 10 页影视/出版商业提案 `.pptx`（4 套商业配色主题，与 `/ppt` 工作台无缝打通）
- **`d1-2B` 视觉排版质检 & 反 AI 空话精修（`src/ppt/d1_layout_qc.py`）** — 0.1ms 检测中文 PPT 高频 AI 废话与单页字数/要点溢出，并支持用本地 `LiquidAI/d1-2B` 直看幻灯片截图审查文字溢出、留白失衡与层级清晰度
- **独立 Web 工作台** — 在小说页「📊 IP 提案 PPT」抽屉与 `/ppt` 详情页支持一键生成、质检、HTML 预览与 `.pptx` 下载

### 平台能力
- **Web UI** — Next.js + FastAPI 创作平台（小说工作台 + 编剧室监控抽屉 / 视频工作台 / PPT 工作台 / Prompt 管理 / 任务中心 / 设置中心）
- **CLI 命令行** — Click 驱动的完整 CLI，适合批量处理和脚本集成
- **MCP Server** — FastMCP 协议，可被 Claude Code 等 AI 助手直接调用
- **免费 TTS 配音** — 微软 edge-tts 高质量语音合成 + SRT 字幕自动生成
- **H.265 编码 & Ken Burns 特效** — 图片自动缩放平移，体积减半画质不变
- **断点续传 & 原子落盘** — 任务中断可续跑，章节正文与图谱状态单点原子提交
- **桌面应用打包** — 支持 PyInstaller 打包为独立可执行文件

---

## 三种视频制作模式

| 对比项 | 经典模式 | Agent 模式 | 导演模式 |
|--------|---------|-----------|---------|
| **输入** | 小说文本文件 | 小说文本文件 | 一句灵感/主题 |
| **流程** | 固定 5 阶段流水线 | 5 Agent 智能编排 | AI 自动编剧 + 制片 |
| **质量控制** | 无 | GPT-4V/Gemini 评分 + 自动重试 | AI 自动决策 |
| **适用场景** | 快速量产 | 精品内容 | 零素材创作 |
| **CLI** | `python main.py run novel.txt` | `--mode agent` | `python main.py create-video "灵感"` |

## 两种画面模式

本项目支持两种画面生成模式，按需选择：

| 对比项 | 静态图 + Ken Burns | AI 视频片段 |
|--------|-------------------|------------|
| **画面效果** | 图片缩放/平移动画 | AI 生成的真实动态视频 |
| **费用** | 免费（仅需图片生成） | 付费（视频 API 按次计费） |
| **生成速度** | 快（秒级合成） | 较慢（每段需等待 1-3 分钟） |
| **适用场景** | 日常量产、低成本起步 | 精品内容、高质量要求 |
| **配置方式** | 默认模式，无需额外配置 | 在 `config.yaml` 中启用 `videogen` 段 |
| **画面一致性** | 高（基于同一张图片） | 中等（AI 生成有随机性） |

两种模式可在配置文件中一键切换。未配置 `videogen` 时默认使用免费的静态图模式。

---

## AI 导演模式

v0.9.0 新增，从一句灵感出发，AI 自动完成编剧 + 制片全流程：

```bash
# CLI
python main.py create-video "一个程序员在深夜发现自己写的AI开始有了自我意识"

# Web UI — 打开 http://localhost:3000 切换到「导演模式」Tab 输入灵感即可
```

**流程**: 灵感 → IdeaPlanner(概念) → ScriptPlanner(分段脚本) → AssetStrategy(素材策略) → 图片/视频生成 → TTS → 合成

---

## Agent 智能模式

基于 LangGraph 的多 Agent 编排系统，在经典流水线基础上增加智能决策层：

### 5 个专职 Agent

| Agent | 职责 | 关键能力 |
|-------|------|---------|
| **Director** 导演 | 任务分析与成本估算 | 纯逻辑，无 LLM 调用 |
| **ContentAnalyzer** 内容分析 | 题材分类、角色提取、风格推荐 | 武侠→水墨、都市→写实、玄幻→动漫 |
| **ArtDirector** 美术总监 | 图片生成 + 质量闭环 | GPT-4V/Gemini Vision 评分，不达标自动重试 |
| **VoiceDirector** 配音导演 | 情感分析 + TTS 调参 | 紧张→语速+10%，悲伤→语速-15% |
| **Editor** 剪辑师 | FFmpeg 视频合成 | 收集所有资产，输出最终视频 |

### 使用方式

```bash
# CLI
python main.py run input/novel.txt --mode agent
python main.py run input/novel.txt --mode agent --budget-mode
python main.py run input/novel.txt --mode agent --quality-threshold 7.0

# Web UI
# 在 Web UI 中选择"Agent模式（智能质控）"即可
```

### 省钱模式 vs 标准模式

| 对比项 | 标准模式 | 省钱模式 |
|--------|---------|---------|
| 题材分类 | LLM 智能分析 | 正则关键词匹配 |
| 角色提取 | LLM 提取 | 正则模式匹配 |
| 图片质量检查 | GPT-4V/Gemini Vision | 跳过 |
| 情感分析 | LLM 分析 | 正则规则 |
| 成本（10段） | ~¥1.0 | ~¥0.6 |

---

## AI 长篇小说创作

> 这是项目投入最多的核心模块。目标是让 AI 全自动写出**结构完整、主线不散、风格统一**的 10-100 万字长篇小说。
>
> 已实测：50 万字 / 200 章 / 6 卷的玄幻长篇，当前产出 14 万字 / 32 章持续推进中。

### 解决的核心难题

AI 写长篇小说面临的最大挑战不是"写不出来"，而是写到中后期会**主线散漫、角色失忆、风格漂移、伏笔丢失**。本模块通过多层控制系统解决这些问题：

| 问题 | 解决方案 | 模块 |
|------|---------|------|
| 主线散漫，写到后面忘了核心冲突 | 卷级里程碑 + 逾期强制推进 | MilestoneTracker + 强制约束注入 |
| 角色前后矛盾（死人复活、性格突变） | 向量语义一致性检查 + 角色状态快照 | Reviewer (consistency) + LedgerStore |
| 风格忽高忽低，越写越像 AI | 量化风格对标 + 项目专属风格圣经 | Reviewer (style) + StyleBible |
| 伏笔埋了不收，承诺了不兑现 | 叙事债务追踪 + 伏笔兑现率硬门禁 | LedgerStore + Phase 5 foreshadow_payoff |
| 大纲越写越旧，引用过时章节 | 陈旧大纲检测 + VolumeDirector 重新规划 | _is_stale_outline |
| 卷末收不住，线索悬空 | 卷末收束模式 + 里程碑继承 | VolumeDirector.settle_volume |
| 章与章之间断裂跳跃 | 连续性摘要 + 首场景衔接硬约束 | BriefAssembler + PrevTailSummarizer |

### 核心 Agent 与图节点（v3.0 Writers' Room）

| 角色 / 节点 | 职责 | 关键能力 |
|-------------|------|---------|
| **ProjectArchitect** 项目架构师 | 骨架 propose/accept/regenerate | synopsis / main_outline / characters / world / arcs / volume_breakdown 全三段式；按题材自动推导默认风格 |
| **VolumeDirector** 分卷导演 | 单卷细纲 + 卷结算 | 单卷 N 章细纲 propose/accept；卷末 `settle_volume` 收束 + 逾期里程碑跨卷继承 |
| **ChapterPlanner** 章节规划 | 单章节拍表 + 写前查重 | 消费 LedgerStore 与 BeatRegistry 负面清单，可选 System One 写前桥段查重，生成节拍表与场景任务书 |
| **Writer** 写手 | 整章正文生成 | 2000-4000 字/章，单趟整章一气呵成；自然活人语感约束 + 上章场记板/摘要注入（不直读上章原文） |
| **LineEditor** 文学精修 | 去口语化与反 AI 味精修 | 结合 System One 段级雷达坐标与 0.1ms AI 句式嗅探器，定向精修问题段落，不改剧情事实（`budget_mode` 自动跳过） |
| **Reviewer** 单入口审稿 | 11 项二元 checklist 联合审稿 | 消费 System One 预审重点核查区 + BriefValidator 任务书兑现，按 `prose / chapter_structure / outline` 分级标问题，不打分 |
| **ReviewTriage + StateWriteback** | 条件路由 + 原子提交 | 高危结构问题回流 Planner（≤1 次），高危文风问题回流 LineEditor（≤1 次），终审后由 `ChapterCommitExtractor` + `ProjectUnitOfWork` 一次原子落盘 |

### 创作流程（Writers' Room 条件状态图）

```
输入(题材/主题/字数)
  ↓
┌─────────── 立项阶段（ProjectArchitect）──────────────┐
│ propose synopsis / main_outline / characters /       │
│         world / arcs / volume_breakdown → accept     │
│ StyleBibleGenerator → 项目专属风格圣经                │
└──────────────────────────────────────────────────────┘
  ↓
┌─────────── 逐章条件状态图（LangGraph StateGraph）────┐
│                                                      │
│  写前聚合：BriefAssembler + PrevTailSummarizer        │
│          + LedgerStore + BeatRegistry + ScaleProfile │
│              ↓                                       │
│  ChapterPlanner (+ System One 写前桥段查重)           │
│              ↓                                       │
│  Writer（整章一气呵成，严格遵循自然活人语感）          │
│              ↓                                       │
│  LineEditor (+ System One 段级文风/AI味雷达定位)      │
│              ↓                                       │
│  PostWriter（文本清洗 + 姓氏漂移修正 + 章内去重）      │
│              ↓                                       │
│  Reviewer（11 项二元 checklist + System One 预检重点）│
│              ↓                                       │
│  ReviewTriage（条件边路由 + Jev 中等缺陷升级判定）     │
│   ├─ 结构高危 (≤1次) ──→ 回流 ChapterPlanner          │
│   ├─ 文风高危 (≤1次) ──→ 回流 LineEditor              │
│   └─ 通过 / 达上限  ──→ StateWriteback                │
│                            ↓                         │
│     ChapterCommitExtractor + ProjectUnitOfWork       │
│     （场记板 + 摘要 + 节拍指纹 + 债务 + 里程碑原子落盘）│
│                                                      │
│  [卷末] VolumeDirector.settle_volume → 收束 + 继承    │
│  [新卷] VolumeDirector.propose_volume_outline         │
└──────────────────────────────────────────────────────┘
  ↓
完整小说(10-100万字，支持导出 TXT/Markdown/EPUB)
```

### 叙事控制系统（v1.3 沿用）

**卷进度预算** — 确保每卷的核心事件按时完成：

```
进入新卷 → LLM 自动生成 3-5 个里程碑
    ↓
每章生成后 → 关键词/LLM 验证里程碑是否完成
    ↓
进度健康度: on_track / behind_schedule / critical
    ↓ critical
强制约束注入 ChapterPlanner + Writer → 必须推进逾期里程碑
    ↓
卷末收束 → 未完成的 critical 里程碑自动继承到下一卷
```

**风格圣经 (StyleBible)** — 防止风格漂移：

| 组成 | 说明 |
|------|------|
| quantitative_targets | 句长/对话比/感官密度/感叹号比的 [min, max] 区间 |
| voice_description | 50 字的目标语音描述 |
| exemplar_paragraphs | 2-5 段理想范文 |
| anti_patterns | 禁用的 AI 味表达列表 |
| volume_overrides | 可选的分卷风格微调 |

新项目由 LLM 生成，旧项目从已有章节纯文本分析自动迁移。Reviewer 把 StyleBible 作为风格维度的对比锚点。

### 叙事状态管理

每章生成前，**BriefAssembler** 自动聚合以下来源生成写前约束（`ContinuityService` 保留为兼容 shim）：

| 数据源 | 注入内容 |
|--------|---------|
| 上章钩子 | 必须承接的悬念、约定、行动 |
| 叙事债务 (LedgerStore) | 未了结线索 + 紧急度 |
| 角色状态 (LedgerStore) | 各角色当前位置、状态、目标 |
| 故事弧线 (StoryUnit) | 当前弧线阶段和剩余章数 |
| 卷进度预算 (MilestoneTracker) | 里程碑完成度 + 健康状态 |
| 风格圣经 (StyleBible) | 量化风格目标 + 分卷覆盖 |
| 章节任务书 (chapter_brief) | 本章主冲突、兑现、伏笔 |

每章生成后，自动提取角色快照、索引章节摘要到向量库、检查里程碑完成度，形成闭环。

### 省 Token 策略

长篇小说 LLM 调用量大，系统在多处优化成本：

| 策略 | 节省方式 |
|------|---------|
| 向量一致性检查（每章） | Chroma 语义检索 + 规则矛盾检测，零 LLM；BM25 作为 fallback |
| Reviewer 单入口 | quality + consistency + style 合并为一次审稿调用 |
| 章节摘要压缩 | ChapterDigest 规则压缩 ~500 字后再送 LLM |
| 里程碑验证 | 优先关键词匹配（免费），仅 fallback 到 LLM |
| 超长篇分卷大纲 | 只生成当前卷详细大纲，后续卷按需扩展 |
| refine_loop 单轮 | 作者审阅后决定是否 refine，不再无限重写 |

### 使用方式

**Web UI（推荐）：**

```bash
cd frontend && npm run dev    # Next.js 前端 (port 3000)
python -m src.api.app         # FastAPI 后端 (port 8000)
# 打开 http://localhost:3000 → 切换到「AI 小说」Tab
# 1. 填写主题/灵感 → 点击「创建项目」
# 2. 选择已创建的项目 → 点击「继续写作」
# 3. 在右侧查看大纲/角色/世界观/章节内容
# 4. 可应用读者反馈、导出 TXT、一键发布到七猫
```

**CLI 方式（传统一键模式）：**

```bash
# 创建小说项目 + 生成前10章
python main.py novel write --genre 玄幻 --theme "穿越者统一修仙界" --target-words 100000

# 继续生成（断点续传）
python main.py novel resume workspace/novels/novel_xxx

# 查看项目状态
python main.py novel status workspace/novels/novel_xxx

# 导出为 TXT
python main.py novel export workspace/novels/novel_xxx
```

**CLI 方式（Phase 4 三段式，propose / accept / regenerate）：**

```bash
# 1. 立项 propose（产出草案不落盘）
python main.py novel propose project-setup "穿越者统一修仙界"

# 2. 骨架逐段 propose + accept
python main.py novel propose synopsis workspace/novels/novel_xxx
python main.py novel propose main-outline workspace/novels/novel_xxx
python main.py novel propose characters workspace/novels/novel_xxx
python main.py novel propose world-setting workspace/novels/novel_xxx
python main.py novel propose story-arcs workspace/novels/novel_xxx
python main.py novel propose volume-breakdown workspace/novels/novel_xxx

# 3. 不满意时 regenerate（带 hints）
python main.py novel regenerate workspace/novels/novel_xxx \
  --section synopsis --hints "主角换成女性，弱化修仙比重"

# 4. 单卷细纲 / 章节 brief
python main.py novel propose volume-outline workspace/novels/novel_xxx --volume 1
python main.py novel propose chapter-brief workspace/novels/novel_xxx --chapter 5

# 5. 跳过审阅直接落盘（自动化场景）
python main.py novel propose synopsis workspace/novels/novel_xxx --auto-accept
```

**Python API：**

```python
from src.novel.pipeline import NovelPipeline

pipe = NovelPipeline(workspace='workspace')

# 1. 创建项目（生成大纲 + 世界观 + 角色 + 风格圣经）
result = pipe.create_novel(
    genre='玄幻',
    theme='穿越者统一修仙界，地盘越大能力越强',
    target_words=500000,  # 50万字长篇
)

# 2. 生成章节（支持分批，自动断点续传）
pipe.generate_chapters(
    f"workspace/novels/{result['novel_id']}",
    start_chapter=1,
    end_chapter=30,     # 先写30章
    budget_mode=True,   # 省钱模式：跳过中间章节的 LLM 打分
)

# 3. 应用读者反馈（可选）
pipe.apply_feedback(
    project_path=f"workspace/novels/{result['novel_id']}",
    feedback_text="第5章主角性格突然变了，不符合前面的设定",
    chapter_number=5,
    dry_run=True,  # 先分析不修改
)

# 4. 查看进度
pipe.get_status(f"workspace/novels/{result['novel_id']}")
```

**MCP Server（AI 助手调用）：**

```bash
# 启动 MCP Server
python mcp_server.py

# Claude Code / AI IDE 可直接调用：
# ---- Phase 4 三段式 ----
#   novel_propose_project_setup / novel_propose_synopsis / novel_propose_main_outline
#   novel_propose_characters / novel_propose_world_setting / novel_propose_story_arcs
#   novel_propose_volume_breakdown / novel_propose_volume_outline / novel_propose_chapter_brief
#   novel_accept_proposal / novel_regenerate_section
# ---- 传统工具（保留） ----
#   novel_create（deprecated，建议用三段式组合替代）
#   novel_generate_chapters / novel_get_status / novel_list_projects
#   novel_read_chapter / novel_apply_feedback / novel_export
# ---- smart-editor ----
#   novel_edit_setting / novel_analyze_change_impact / novel_get_change_history
```

### 风格预设

支持多种小说风格预设，每种预设包含 system prompt、量化约束和 few-shot 示例：

| 风格 | 预设名 | 适用题材 |
|------|--------|---------|
| 玄幻爽文 | `webnovel.xuanhuan` | 玄幻、修仙 |
| 都市爽文 | `webnovel.shuangwen` | 都市、系统流 |
| 古典武侠 | `wuxia.classical` | 武侠 |
| 现代仙侠 | `wuxia.modern` | 仙侠 |
| 现实主义 | `literary.realism` | 群像、悬疑、科幻 |
| 校园轻小说 | `light_novel.campus` | 轻小说 |

### Phase 5 质量评估

7 维度仪表盘，替代旧的"LLM 打个总分"模式。每章约 3 次 judge LLM call（D1 / D5 单独 + D2 + D6 + D7 合并），全量 5 体裁 x 3 章单次成本 ~$0.03。

| # | 维度 | 方法 | 尺度 | CI 门禁 |
|---|------|------|------|---------|
| D1 | 叙事流畅度 | LLM-as-judge | 1-5 | 软观测 |
| D2 | 角色一致性 | 规则 + LLM | 1-5 + conflict_count | 软观测 |
| D3 | **伏笔兑现率** | 纯规则（LedgerStore） | 百分比 | **硬门禁 >= 60%** |
| D4 | **AI 味指数** | 纯规则（StyleProfile + 正则） | 0-100 | 软观测 |
| D5 | 情节推进度 | LLM-as-judge | 1-5 | 软观测 |
| D6 | 对话自然度 | 规则 + LLM | 1-5 | 软观测 |
| D7 | 章节勾连 | 规则 + LLM | 1-5 | 软观测 |

**关键脚本：**

```bash
# 7 维度全量回归（5 体裁 x 3 章，Gemini free tier 覆盖）
python scripts/quality_regression.py --chapters 3

# 指定体裁 / judge 模型
python scripts/quality_regression.py --genres xuanhuan,suspense --judge-model deepseek

# Phase N vs N+1 成对比较（必须双向跑）
python scripts/quality_ab_phase3_vs_phase4.py

# 双向一致性 de-bias — gpt-4o-mini position bias 实测 76.5%，单向结果不可信
python scripts/quality_ab_debias.py
```

**A/B 双向强制：** 2026-04-21 Phase 3 vs Phase 4 首次 A/B 对比实测 gpt-4o-mini 有强 position bias（正向 run 60% P3 / 反向 run 93% P4）。所有 Phase N vs N+1 对比**必须跑双向** + 只报告双向一致的决策。

基线报告路径：`workspace/quality_baselines/phaseN/` + `workspace/quality_reports/`。

### 项目文件结构

```
workspace/novels/novel_xxx/
├── novel.json          # 项目元数据（大纲/角色/世界观/里程碑/风格圣经）
├── checkpoint.json     # 运行时状态（断点续传）
├── chapters/
│   ├── chapter_001.txt  # 章节正文
│   ├── chapter_001.json # 章节元数据（摘要/质量分/角色）
│   └── ...
├── memory/             # NovelMemory（SQLite + Chroma 向量库）
└── exports/            # 导出文件（TXT/EPUB）
```

---

## 快速开始

### 一键启动（推荐）

```bash
git clone https://github.com/tyxben/AI_novel.git
cd AI_novel
cp .env.example .env            # 按需填入任意大模型 API Key（或在首页引导向导中填写）

# 方式一：本地一键同时启动后端 (:8000) + 前端 (:3000)
./start.sh                      # 生产构建模式：./start.sh --prod

# 方式二：Docker Compose 一键编排部署
docker compose up -d            # 访问 http://localhost:3000
```

### 环境要求

- **Python 3.10+**
- **FFmpeg** — 视频合成必需

```bash
# macOS
brew install ffmpeg

# Ubuntu / Debian
sudo apt install ffmpeg

# Windows (scoop)
scoop install ffmpeg
```

### 安装

```bash
git clone https://github.com/tyxben/AI_novel.git
cd AI_novel

# 推荐：Web UI + 云端生图 + Gemini LLM（免费组合）
pip install -e '.[web,cloud-image,gemini]'
```

<details>
<summary>更多安装选项</summary>

```bash
pip install -e .                # 基础依赖（CLI + TTS）
pip install -e '.[gpu]'        # + 本地 Stable Diffusion（需 GPU）
pip install -e '.[llm]'        # + OpenAI / DeepSeek
pip install -e '.[gemini]'     # + Google Gemini
pip install -e '.[ollama]'     # + Ollama 本地 LLM
pip install -e '.[cloud-image]' # + 云端生图（SiliconFlow / 阿里云）
pip install -e '.[cloud-video]' # + AI 视频生成（可灵 / 即梦 / MiniMax）
pip install -e '.[agent]'     # + LangGraph Agent 智能模式
pip install -e '.[agent-gemini]' # + Agent + Gemini LLM
pip install -e '.[web]'        # + FastAPI Web 后端
pip install -e '.[all]'        # 全部安装
```

</details>

### 启动 Web UI

```bash
# 终端 1：启动 FastAPI 后端
python -m src.api.app         # http://localhost:8000

# 终端 2：启动 Next.js 前端
cd frontend && npm install && npm run dev   # http://localhost:3000
```

打开浏览器访问 `http://localhost:3000` 即可使用。

### CLI 方式

```bash
# 全流程：小说 → 短视频
python main.py run input/novel.txt

# 断点续传
python main.py run input/novel.txt --resume

# 自定义配置
python main.py run input/novel.txt --config my_config.yaml

# 仅文本分段（预览效果）
python main.py segment input/novel.txt

# 查看处理进度
python main.py status workspace/novel/

# Agent 智能模式
python main.py run input/novel.txt --mode agent

# Agent + 省钱模式
python main.py run input/novel.txt --mode agent --budget-mode

# 查看决策日志
python main.py status workspace/novel/ --decisions
```

---

## 配置说明

全局配置文件为 `config.yaml`，可通过 `--config` 参数指定自定义配置文件。

### LLM 配置

```yaml
llm:
  provider: auto  # auto | gemini | deepseek | siliconflow | openai | kimi | kimi_coding | minimax | zhipu | ollama
  # model: deepseek-chat  # 各后端有各自默认模型
```

- `auto` 模式按优先级自动检测：`GEMINI_API_KEY` → `DEEPSEEK_API_KEY` → `SILICONFLOW_API_KEY` → `OPENAI_API_KEY` → `MOONSHOT_API_KEY` → `KIMI_CODING_API_KEY` → `MINIMAX_API_KEY` → `ZHIPU_API_KEY` → Ollama 本地服务。
- 显式指定某个 `provider`（非 `auto`）时，若缺少对应 API Key 会直接报错，不再静默漂移到其他模型。
- 敏感 Key 推荐在 Web UI「设置中心」填写，会自动写入已 gitignore 的 `config.local.yaml`。

### System One 原生决策模型配置（可选，强烈推荐）

在 Web UI **设置 → System One 原生决策模型** 中可直接一键探测本机环境、选用 `~/.cache/decision_models/d1-2B` 或 Ollama `/v1/systemone`（如 `clef-flash`）、执行 4 项内置自检并保存；也可在 `config.local.yaml` 中手动配置：

```yaml
novel:
  decision_gate:
    enabled: true
    backend: local_d1              # local_d1（本机 LiquidAI/d1-2B）| system_one_http（/v1/systemone 协议）
    model: LiquidAI/d1-2B          # 自动识别 ~/.cache/decision_models/d1-2B（3.6GB，需 transformers>=5.19）
    device: auto                   # auto | mps | cuda | cpu（Apple Silicon 自动启用 fp16）
    pass_threshold: 0.75
    fail_threshold: 0.40
    allow_fast_skip_review: false  # 默认质量优先：仅标红雷达重点，不跳过终审
```

### 图片生成配置

```yaml
imagegen:
  backend: siliconflow  # siliconflow | dashscope | together | diffusers
  model: black-forest-labs/FLUX.1-schnell
  width: 1024
  height: 1792  # 竖屏 9:16
```

| 后端 | 费用 | 速度 | 模型 | 需要 |
|------|------|------|------|------|
| **siliconflow** | 免费 | ~4s/张 | FLUX.1-schnell | `SILICONFLOW_API_KEY` |
| **dashscope** | 新用户 100 张免费 | ~5s/张 | 万相 wan2.6-t2i | `DASHSCOPE_API_KEY` |
| **together** | 需绑卡 | ~3s/张 | FLUX.1-schnell | `TOGETHER_API_KEY` |
| **diffusers** | 免费（本地） | ~30s/张 | Counterfeit-V2.5 等 | GPU + torch |

### 视频生成配置（可选）

不配置此项则使用默认的静态图 + Ken Burns 模式。启用 AI 视频片段需取消注释并填写：

```yaml
videogen:
  backend: kling        # kling | seedance | minimax | sora
  duration: 5           # 视频时长（秒）
  aspect_ratio: "9:16"  # 竖屏
  mode: std             # std | pro（仅 kling）
  use_image_as_first_frame: true  # 用生成的图片作为视频首帧
  poll_interval: 10     # 轮询间隔（秒）
  poll_timeout: 300     # 轮询超时（秒）
```

详细的视频生成 API 对比见 `docs/videogen-research.md`

### 环境变量（API Key）

根据使用的服务设置对应环境变量：

```bash
# ---- LLM（至少设一个）----
export GEMINI_API_KEY=xxx         # Google Gemini（免费）
export DEEPSEEK_API_KEY=xxx       # DeepSeek
export SILICONFLOW_API_KEY=xxx    # 硅基流动
export OPENAI_API_KEY=xxx         # OpenAI GPT
export MOONSHOT_API_KEY=xxx       # Kimi (Moonshot)
export KIMI_CODING_API_KEY=xxx    # Kimi Coding
export MINIMAX_API_KEY=xxx        # MiniMax
export ZHIPU_API_KEY=xxx          # 智谱 GLM

# ---- 图片生成（至少设一个）----
export SILICONFLOW_API_KEY=xxx    # 硅基流动（免费）
export DASHSCOPE_API_KEY=xxx      # 阿里云百炼万相
export TOGETHER_API_KEY=xxx       # Together.ai

# ---- AI 视频生成（可选）----
export KLING_API_KEY=xxx          # 可灵 Kling
export SEEDANCE_API_KEY=xxx       # 即梦 Seedance（火山方舟）
export MINIMAX_API_KEY=xxx        # MiniMax 海螺
export OPENAI_API_KEY=xxx         # OpenAI Sora（与 LLM 共用）
```

也支持在项目根目录创建 `.env` 文件配置环境变量。

---

## 项目架构

### 目录结构

```
AI_novel/
├── main.py                  # CLI 入口（Click）
├── frontend/                # Next.js Web UI（port 3000）
├── src/api/app.py           # FastAPI 后端（port 8000）
├── mcp_server.py            # MCP Server（FastMCP，供 AI 助手调用）
├── config.yaml              # 全局配置
├── pyproject.toml           # 项目元数据 & 依赖
├── src/
│   ├── pipeline.py          # 经典流水线调度器
│   ├── agent_pipeline.py    # Agent 模式流水线
│   ├── director_pipeline.py # AI 导演模式流水线
│   ├── config_manager.py    # YAML 配置加载/验证
│   ├── checkpoint.py        # 断点续传（JSON）
│   ├── logger.py            # Rich 日志
│   ├── agents/              # 视频 Agent 智能编排（LangGraph）
│   │   ├── graph.py         #   状态图构建 + 断点续传
│   │   ├── director.py      #   导演 Agent
│   │   ├── content_analyzer.py  # 内容分析 Agent
│   │   ├── art_director.py      # 美术总监 Agent
│   │   ├── voice_director.py    # 配音导演 Agent
│   │   └── editor.py       #   剪辑师 Agent
│   ├── tools/               # Tool 层（封装执行模块）
│   ├── scriptplan/          # AI 导演脚本规划
│   │   ├── idea_planner.py  #   灵感 → 概念
│   │   ├── script_planner.py    # 概念 → 分段脚本
│   │   ├── asset_strategy.py    # 素材策略决策
│   │   └── models.py       #   Pydantic 数据模型
│   ├── task_queue/          # 后台任务队列
│   │   ├── server.py        #   FastAPI 任务服务
│   │   ├── client.py        #   客户端接口
│   │   ├── workers.py       #   任务 Worker
│   │   └── db.py            #   SQLite 持久化
│   ├── llm/                 # LLM 统一抽象层
│   │   ├── llm_client.py    #   ABC + 工厂 + 自动检测
│   │   ├── openai_backend.py    # OpenAI / DeepSeek
│   │   ├── gemini_backend.py    # Google Gemini
│   │   └── ollama_backend.py    # Ollama 本地
│   ├── segmenter/           # 文本分段（simple 规则 / LLM 智能）
│   ├── promptgen/           # 小说文本 → 图片/视频 Prompt
│   ├── imagegen/            # 图片生成
│   │   ├── image_generator.py       # ABC + 工厂
│   │   ├── siliconflow_backend.py   # 硅基流动 FLUX
│   │   ├── dashscope_backend.py     # 阿里云万相
│   │   ├── together_backend.py      # Together.ai
│   │   └── diffusers_backend.py     # 本地 Stable Diffusion
│   ├── videogen/            # AI 视频片段生成
│   │   ├── video_generator.py   # ABC + 工厂
│   │   ├── base_backend.py      # 公共轮询逻辑
│   │   ├── kling_backend.py     # 可灵
│   │   ├── seedance_backend.py  # 即梦
│   │   ├── minimax_backend.py   # MiniMax 海螺
│   │   └── sora_backend.py     # OpenAI Sora
│   ├── tts/                 # edge-tts 配音 + SRT 字幕
│   ├── video/               # FFmpeg 视频合成 + Ken Burns 特效
│   ├── ppt/                 # AI PPT 9 阶段生成管线（分析/大纲/内容/排版/HTML预览/PPTX导出）
│   ├── utils/               # 工具函数（FFmpeg 检测、线程级 API Key 隔离等）
│   └── novel/               # AI 长篇小说创作模块（v3.0 Writers' Room + System One）
│       ├── pipeline.py      #   小说创作流水线
│       ├── pipeline_ops/    #   纯函数子包（标题/checkpoint/大纲/章节记录）
│       ├── config.py        #   小说模块与 DecisionGate 配置
│       ├── agents/          #   Writers' Room 条件图（graph / runtime / project_architect / volume_director / chapter_planner / writer / line_editor / reviewer / state_writeback）
│       ├── services/        #   decision_gate (System One Jev) / tool_facade / ledger_store / brief_assembler / prev_tail_summarizer / beat_registry / scale_profile / chapter_commit_extractor / style_bible_generator
│       ├── quality/         #   Phase 5 7 维质量评估（dimensions / judge / ab_compare / report）
│       ├── models/          #   Pydantic 数据模型（含 ChapterHandoff / ChapterBeatSheet）
│       ├── storage/         #   存储层（ProjectUnitOfWork 原子提交 + SQLite + NetworkX + Chroma）
│       ├── tools/           #   ChapterDigest / BriefValidator / StyleAnalysisTool / writer_postprocess
│       └── templates/       #   风格预设 / 节奏模板 / AI 味黑名单
├── scripts/                 # 实用脚本（批量生成、七猫发布等）
├── input/                   # 输入小说文本
├── presets/                 # 风格预设（YAML）
├── workspace/               # 工作目录（自动生成）
└── output/                  # 输出视频（自动生成）
```

### 流水线阶段

```
┌─────────────────────────────────────────────────────────────────┐
│                       Pipeline 流水线                           │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  Stage 1: 文本分段                                              │
│  小说文本 → 按节奏切分为多个段落                                  │
│       ↓                                                         │
│  Stage 2: Prompt 生成                                           │
│  每段文本 → LLM 生成图片/视频描述 Prompt                         │
│       ↓                                                         │
│  Stage 3: 图片生成                                              │
│  Prompt → AI 生成竖屏插画（1024x1792）                           │
│       ↓                                                         │
│  Stage 3.5: AI 视频生成 [可选]                                   │
│  图片 + Prompt → AI 生成动态视频片段                              │
│       ↓                                                         │
│  Stage 4: TTS 配音                                              │
│  段落文本 → edge-tts 语音 + SRT 字幕                             │
│       ↓                                                         │
│  Stage 5: 视频合成                                              │
│  图片/视频 + 音频 + 字幕 → FFmpeg 合成最终 MP4                    │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

每个阶段完成后自动保存检查点，支持断点续传。

---

## 技术栈

| 类别 | 技术 |
|------|------|
| 语言 | Python 3.10+ |
| CLI | Click |
| Web UI | Next.js (frontend) + FastAPI (backend) |
| MCP | FastMCP（streamable-http + stdio） |
| 任务队列 | FastAPI + SQLite |
| TTS | edge-tts（微软免费语音合成） |
| LLM | OpenAI / DeepSeek / Google Gemini / SiliconFlow / Kimi / Kimi Coding / MiniMax / 智谱 GLM / Ollama |
| 原生决策模型 | System One (Jev 范式) — `LiquidAI/d1-2B`（单次前向多问并发，MPS/CUDA/CPU）或 `/v1/systemone`（Ollama `clef-flash` / Jev API） |
| 图片生成 | SiliconFlow / 阿里云万相 / Together.ai / Diffusers (本地 SD) |
| 视频生成 | 可灵 Kling / 即梦 Seedance / MiniMax 海螺 / OpenAI Sora |
| PPT 生成 | python-pptx + Jinja2 HTML 渲染预览 + AI 配图 |
| 智能编排 | LangGraph — 视频 5 Agent + 小说 Writers' Room 条件图引擎 + NovelToolFacade 三段式工具层 |
| 视频合成 | FFmpeg（H.265 编码、Ken Burns 特效、字幕烧录） |
| 日志 | Rich |
| 配置 | PyYAML |
| 打包 | PyInstaller |

---

## 零成本方案

不花一分钱跑通完整流水线：

1. **LLM** — Gemini 免费（1000 次/天），或使用 `segmenter.method: simple` 跳过 LLM
2. **图片** — SiliconFlow 免费注册即可使用
3. **TTS** — edge-tts 完全免费
4. **视频合成** — FFmpeg 开源免费
5. **视频模式** — 默认静态图 + Ken Burns，无需付费视频 API

---

## 开发指南

### 添加新的视频生成后端

项目采用 **抽象基类 + 工厂函数** 的插件化架构，添加新后端只需三步：

1. 在 `src/videogen/` 下创建 `xxx_backend.py`，继承 `BaseVideoBackend`：

```python
from src.videogen.base_backend import BaseVideoBackend
from src.videogen.video_generator import VideoResult

class XxxBackend(BaseVideoBackend):
    def _submit_task(self, prompt: str, image_path=None) -> str:
        """提交生成任务，返回 task_id"""
        ...

    def _poll_task(self, task_id: str) -> dict:
        """查询任务状态"""
        ...

    def _download_video(self, result: dict, output_path) -> Path:
        """下载视频到本地"""
        ...
```

2. 在 `src/videogen/video_generator.py` 的工厂函数中注册新后端：

```python
elif backend == "xxx":
    from src.videogen.xxx_backend import XxxBackend
    return XxxBackend(config)
```

3. 在 `config.yaml` 中添加对应配置项。

### 添加新的图片生成后端

同理，在 `src/imagegen/` 下创建后端文件，继承 `ImageGenerator` 基类，实现 `generate(prompt) -> PIL.Image` 方法，然后在工厂函数中注册。

### 依赖安装选项

| 选项 | 说明 | 典型场景 |
|------|------|---------|
| `pip install -e .` | 基础依赖（CLI + TTS） | 最小安装 |
| `.[web]` | + FastAPI Web 后端 | Web API 服务 |
| `.[gemini]` | + Google Gemini | 免费 LLM |
| `.[llm]` | + OpenAI SDK | OpenAI / DeepSeek |
| `.[ollama]` | + Ollama 客户端 | 本地 LLM |
| `.[cloud-image]` | + httpx | 云端生图 |
| `.[cloud-video]` | + httpx | AI 视频生成 |
| `.[agent]` | + LangGraph | Agent 智能模式 |
| `.[agent-gemini]` | + LangChain Gemini | Agent + Gemini LLM |
| `.[gpu]` | + torch + diffusers | 本地 Stable Diffusion |
| `.[build]` | + PyInstaller | 桌面应用打包 |
| `.[all]` | 全部安装 | 开发环境 |

---

## 更新计划

**已完成（v3.2 / v3.1 / v3.0 — 2026-12）：**
- [x] **所见即所得有声漫剧成片闭环** — `src/video/storyboard_renderer.py` 直接消费分镜图 + 动静路由 + 多角色情绪配音 + SRT 字幕合成 9:16 H.264/AAC MP4，前端分镜台内置 `<video>` 试看与 MP4/SRT 下载
- [x] **PPT 工坊 `d1-2B` 视觉排版质检 + 小说 IP 路演提案 Deck** — `src/ppt/d1_layout_qc.py` 反 AI 空话/溢出与原生多模态视觉审查 + `src/ppt/novel_ip_deck.py` 一键出 10 页商业提案 `.pptx` + 小说页「📊 IP 提案 PPT」抽屉与 `/ppt/[id]` 质检面板
- [x] **多角色广播剧工坊 + `d1-2B` 小说深度接线** — `src/tts/audio_drama.py` 多角色台本解析/音色分配/情绪韵律/FFmpeg 混音 + 小说工作台「🎧 广播剧」抽屉；`agent_chat` 百毫秒意图路由 + `state_writeback` 角色生死/立场/伤势交叉核验
- [x] **小说 → 推文漫剧一键联动 + `d1-2B` 免费视觉质检** — `src/video/novel_to_storyboard.py` 跨镜角色定妆锚点与交互式分镜台 + `src/video/d1_vision_qc.py` 原生多模态免费画质审查与动静成本路由 + 小说工作台「🎬 漫剧分镜」抽屉
- [x] **自然活人语感与反 AI 味精修** — 整治 AI 极简否定排比与五字冷硬金句体，内置 0.1ms `detect_ai_minimalist_tics` 嗅探器并重平衡体裁预设
- [x] **System One 原生决策引擎（真·Jev 范式 · `LiquidAI/d1-2B`）** — 非自回归单次前向多问并发（零输出 token，60–90ms 短判定 / 1.4s 整章 10 问并发）+ 标准 `/v1/systemone` HTTP 协议 + Apple Silicon MPS `fp16` 加速 + Web UI 硬件探测/4 项一键自检 + 编剧室雷达徽章
- [x] **Writers' Room 条件图引擎** — 真 LangGraph 条件路由（`LineEditor` 专职文学精修、`ReviewTriage` 自动回炉、零废稿污染）+ `ProjectUnitOfWork` 原子提交 + `ChapterHandoff` 场记板 + `BeatRegistry` 桥段查重
- [x] **多模型与长篇稳定性加固** — 接入 MiniMax / Kimi Coding / 智谱 / SiliconFlow，快慢模型分层配置，修复长寿角色年龄与卷结算边界缺陷，CI 4,879+ 测试全绿
- [x] **AI PPT 9 阶段生成工作台** — 文档分析、可编辑大纲、HTML 预览与 `.pptx` 导出
- [x] **Writer 跨章 verbatim 复读修复（P0 + C3）** — 切断 Writer 直读上章原文，全通道经 `PrevTailSummarizer` 结构化摘要
- [x] **架构重构 Phase 0-5** — 5 Agent 核心体系 + `NovelToolFacade` 三段式工具层（MCP/CLI/agent_chat）+ 7 维质量评估与双向 A/B 去偏
- [x] **短视频 & AI 导演 & Web UI** — 经典/Agent/AI 导演三模式 + 可灵/即梦/MiniMax/Sora 动态视频 + Next.js/FastAPI 一站式创作平台 + FastMCP Server

**计划中：**
- [ ] **短剧剧本 / 深度自媒体长文 / 播客逐字稿模式** — 横向复用 Writers' Room 反 AI 味底座与多角色音频/漫剧引擎
- [ ] **互动式文字冒险 / 视觉小说（AVG）导出** — 将小说世界观、角色状态与知识图谱一键导出为可玩的分支互动剧
- [ ] **Web UI 三段式立项适配** — 在 Web 端补齐与 MCP/CLI 对齐的 `propose / accept / regenerate` 交互体验

---

## License

[MIT](LICENSE)
