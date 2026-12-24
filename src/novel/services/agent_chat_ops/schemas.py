"""Tool definitions, prompt constants, and formatting helpers for Novel Agent Chat."""

from __future__ import annotations

# Default max tool-call iterations (can be overridden by config.yaml agent_chat.max_iterations)
_DEFAULT_MAX_ITERATIONS = 20

# ---------------------------------------------------------------------------
# Tool definitions (for LLM function-calling)
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "read_chapter",
        "description": "读取指定章节的全文内容和元数据",
        "parameters": {
            "chapter_number": {"type": "integer", "description": "章节号"}
        },
    },
    {
        "name": "edit_setting",
        "description": "用自然语言指令修改小说设定（角色、世界观、大纲等）",
        "parameters": {
            "instruction": {"type": "string", "description": "修改指令，如'把主角年龄改为25岁'"},
            "effective_from_chapter": {"type": "integer", "description": "从哪一章开始生效（可选）", "optional": True},
        },
    },
    {
        "name": "rewrite_chapter",
        "description": "根据反馈重写指定章节",
        "parameters": {
            "feedback_text": {"type": "string", "description": "重写指令/反馈"},
            "chapter_number": {"type": "integer", "description": "要重写的章节号"},
        },
    },
    {
        "name": "generate_chapters",
        "description": "生成新章节（调用完整 pipeline：情节规划→正文生成→一致性检查→质量审核）。生成需要一定时间，每章约30-60秒。",
        "parameters": {
            "num_chapters": {"type": "integer", "description": "要生成的章节数量（默认1）", "optional": True},
            "start_chapter": {"type": "integer", "description": "起始章节号（默认从最后一章之后开始）", "optional": True},
        },
    },
    {
        "name": "resize_novel",
        "description": "调整小说总章节数（扩容或缩减）",
        "parameters": {
            "new_total": {"type": "integer", "description": "新的目标总章节数"},
        },
    },
    {
        "name": "publish_chapters",
        "description": "标记章节为已发布或取消发布",
        "parameters": {
            "chapters": {"type": "array", "description": "章节号列表，如 [1,2,3]"},
            "published": {"type": "boolean", "description": "true=标记发布，false=取消发布"},
        },
    },
    {
        "name": "proofread_chapter",
        "description": "AI校对指定章节，检查错别字、语法、标点等问题",
        "parameters": {
            "chapter_number": {"type": "integer", "description": "章节号"},
        },
    },
    {
        "name": "get_novel_info",
        "description": "获取小说的基本信息（标题、状态、章节数、角色列表等）",
        "parameters": {},
    },
    {
        "name": "search_chapters",
        "description": "在所有章节中搜索包含关键词的内容",
        "parameters": {
            "keyword": {"type": "string", "description": "搜索关键词"},
        },
    },
    {
        "name": "reply_to_user",
        "description": "直接回复用户（不执行任何操作），用于回答问题或给出建议",
        "parameters": {
            "message": {"type": "string", "description": "回复内容"},
        },
    },
    {
        "name": "get_narrative_debts",
        "description": "查看叙事债务（未兑现的承诺、悬念、伏笔等），可按状态筛选",
        "parameters": {
            "status": {"type": "string", "description": "筛选状态: all/pending/overdue/fulfilled（默认 all）", "optional": True},
            "chapter": {"type": "integer", "description": "查看特定章节相关的债务（可选）", "optional": True},
        },
    },
    {
        "name": "manage_debt",
        "description": "管理叙事债务：标记为已兑现、调整优先级、添加新债务",
        "parameters": {
            "action": {"type": "string", "description": "操作: fulfill/add/escalate"},
            "debt_id": {"type": "string", "description": "债务ID（fulfill/escalate时需要）", "optional": True},
            "chapter_number": {"type": "integer", "description": "债务兑现的章节号（fulfill时需要，不填则自动取当前章节）", "optional": True},
            "description": {"type": "string", "description": "债务描述（add时需要）", "optional": True},
            "source_chapter": {"type": "integer", "description": "来源章节号（add时需要）", "optional": True},
            "debt_type": {"type": "string", "description": "债务类型: must_pay_next/pay_within_3/long_tail_payoff（add时需要）", "optional": True},
        },
    },
    {
        "name": "get_story_arcs",
        "description": "查看故事弧线（StoryUnit），了解每个弧线的起止章节、阶段和状态",
        "parameters": {
            "volume": {"type": "integer", "description": "查看特定卷的弧线（可选）", "optional": True},
        },
    },
    {
        "name": "get_chapter_brief",
        "description": "查看章节任务书和完成度验证",
        "parameters": {
            "chapter_number": {"type": "integer", "description": "章节号"},
        },
    },
    {
        "name": "get_knowledge_graph",
        "description": "查看知识图谱中的角色关系网络",
        "parameters": {
            "character": {"type": "string", "description": "查看特定角色的关系（可选，不填返回全部）", "optional": True},
        },
    },
    {
        "name": "get_narrative_overview",
        "description": "获取叙事控制总览：待处理债务数、弧线进度、最近章节质量",
        "parameters": {},
    },
    # NOTE: "rebuild_narrative" tool removed with NarrativeRebuildService
    # (architecture-rework-2026 Phase 0). 叙事控制数据的重建路径将在
    # Phase 2/3 合并入 Verifier + LedgerStore 后以新形态回归。
    {
        "name": "get_volume_settlement",
        "description": "查看当前卷的收束状态 — 哪些债务必须在本卷解决，哪些可延续",
        "parameters": {
            "chapter_number": {"type": "integer", "description": "当前章节号"},
        },
    },
    {
        "name": "get_arc_status",
        "description": "查看所有故事弧线的当前阶段和推进状态",
        "parameters": {},
    },
    {
        "name": "plan_chapters",
        "description": "[DEPRECATED] Use propose_chapter_brief instead. 规划接下来几章的大纲（不生成正文）。生成标题、目标、关键事件、要收/埋的伏笔，供用户审核后再写作。",
        "parameters": {
            "num_chapters": {"type": "integer", "description": "要规划的章节数量（默认4）", "optional": True},
            "start_chapter": {"type": "integer", "description": "起始章节号（默认从最后一章之后开始）", "optional": True},
        },
    },
    {
        "name": "rename_chapter",
        "description": "修改章节标题（不会改动正文内容）",
        "parameters": {
            "chapter_number": {"type": "integer", "description": "章节号"},
            "new_title": {"type": "string", "description": "新标题"},
        },
    },
    {
        "name": "get_change_history",
        "description": "查看小说设定的变更历史（按时间倒序），可按变更类型过滤",
        "parameters": {
            "limit": {"type": "integer", "description": "返回最大条数（默认20）", "optional": True},
            "change_type": {"type": "string", "description": "按类型过滤: add/update/delete/rollback（可选）", "optional": True},
        },
    },
    {
        "name": "rollback_change",
        "description": "回滚指定的设定变更，恢复到变更前状态。若有后续依赖变更会拒绝，需 force=true 才能强制回滚。",
        "parameters": {
            "change_id": {"type": "string", "description": "要回滚的 change_id（从 get_change_history 获得）"},
            "force": {"type": "boolean", "description": "true=绕过依赖检查强制回滚（默认 false）", "optional": True},
        },
    },
    {
        "name": "analyze_change_impact",
        "description": "纯规则分析编辑操作对后续章节的影响（不调 LLM、不实际修改）。用于在 edit_setting 之前评估风险。",
        "parameters": {
            "change_type": {"type": "string", "description": "变更类型: add_character/modify_character/delete_character/modify_outline/modify_world"},
            "entity_type": {"type": "string", "description": "实体类型: character/outline/world"},
            "effective_from_chapter": {"type": "integer", "description": "变更生效起始章节（>=1）"},
            "entity_id": {"type": "string", "description": "实体 ID（角色 character_id 或章节号字符串）", "optional": True},
            "details": {"type": "object", "description": "变更详情字典（可选，例如 {'name':'柳青鸾'}）", "optional": True},
        },
    },
    {
        "name": "batch_edit_settings",
        "description": "批量应用多条结构化设定变更，每条独立 changelog 与回滚粒度。失败默认不影响其他，可选 stop_on_failure。",
        "parameters": {
            "changes": {"type": "array", "description": "结构化变更列表，每项包含 change_type/entity_type/entity_id/old_value/new_value/effective_from_chapter 等字段"},
            "dry_run": {"type": "boolean", "description": "true=只预览不写盘（默认 false）", "optional": True},
            "stop_on_failure": {"type": "boolean", "description": "true=遇首个失败即停止后续（默认 false）", "optional": True},
        },
    },
    {
        "name": "get_foreshadowing_graph",
        "description": "查看伏笔图谱：总数/已回收/待回收/即将遗忘统计，并列出 pending 伏笔（按遗忘风险排序）",
        "parameters": {
            "current_chapter": {"type": "integer", "description": "当前章节号（不填则从 novel.json 取 current_chapter）", "optional": True},
            "threshold": {"type": "integer", "description": "遗忘阈值（默认 10）", "optional": True},
        },
    },
    {
        "name": "get_health_dashboard",
        "description": "查看小说健康度仪表盘：综合得分 + 伏笔/里程碑/角色/实体/债务五维指标，并附可读报告",
        "parameters": {},
    },
    {
        "name": "verify_chapter",
        "description": "对已落盘章节跑硬约束验证：债务兑现/伏笔回收/禁用词/字数偏离。零 LLM 成本。",
        "parameters": {
            "chapter_number": {"type": "integer", "description": "章节号"},
            "target_words": {"type": "integer", "description": "目标字数（不填则跳过长度检查）", "optional": True},
            "extra_banned": {"type": "array", "description": "额外禁用词（叠加到全局 AI 黑名单上）", "optional": True},
        },
    },
    {
        "name": "critique_chapter",
        "description": "对已落盘章节调 Reviewer 做结构化批评（LLM + Ledger + StyleProfile）：返回 strengths / issues / specific_revisions / style_overuse_hits / consistency_flags。不修改正文。",
        "parameters": {
            "chapter_number": {"type": "integer", "description": "章节号"},
        },
    },
    {
        "name": "review_chapter",
        "description": "critique_chapter 的别名（Phase 2-β 重构后规范命名）。对已落盘章节跑 Reviewer 得 CritiqueResult，不修改正文。",
        "parameters": {
            "chapter_number": {"type": "integer", "description": "章节号"},
        },
    },
    {
        "name": "refine_chapter",
        "description": (
            "对已落盘章节出一份审阅报告（单轮，不改正文）：跑 sanitize + verifier + "
            "critic，返回 RefineReport（硬约束报告 + 软质量报告 + recommended_action）。"
            "作者读报告后若决定重写，请显式调用 rewrite_chapter 工具；本工具自身"
            "不会修改任何章节文件。"
        ),
        "parameters": {
            "chapter_number": {"type": "integer", "description": "章节号"},
            "enable_critic": {"type": "boolean", "description": "是否跑 critic 阶段（默认 true，关闭可省 LLM）", "optional": True},
        },
    },
    {
        "name": "get_reflexion_log",
        "description": "查看跨章反思日志（每章写完 AI 自动写的 lesson）。用户可见 AI '学到了什么'。",
        "parameters": {
            "start_chapter": {"type": "integer", "description": "起始章节号（含），不填从第1章", "optional": True},
            "end_chapter": {"type": "integer", "description": "结束章节号（含），不填到最后", "optional": True},
        },
    },
    # ------------------------------------------------------------------
    # Phase 4 三段式 propose / accept / regenerate 工具
    # ------------------------------------------------------------------
    {
        "name": "propose_project_setup",
        "description": "为一句灵感生成立项草案（genre/theme/style/target_words 等，不落盘）。返回 proposal JSON 供用户审阅。",
        "parameters": {
            "inspiration": {"type": "string", "description": "灵感文本，如 '少年修炼逆天改命'"},
            "hints": {"type": "object", "description": "可选覆盖字段 {genre/theme/target_words/style_name/narrative_template/target_length_class}", "optional": True},
        },
    },
    {
        "name": "propose_synopsis",
        "description": "为当前小说项目生成主线故事骨架草案（3-5 句 + 结构化 main_storyline），不落盘。",
        "parameters": {},
    },
    {
        "name": "propose_main_outline",
        "description": "为当前小说项目生成三层大纲草案（outline + style_name + style_bible），不落盘。",
        "parameters": {
            "custom_ideas": {"type": "string", "description": "作者额外要求（可选）", "optional": True},
        },
    },
    {
        "name": "propose_characters",
        "description": "为当前小说项目生成主角 + 核心配角草案，不落盘。",
        "parameters": {
            "synopsis": {"type": "string", "description": "可选上下文 synopsis（默认从 novel.json 读）", "optional": True},
        },
    },
    {
        "name": "propose_world_setting",
        "description": "为当前小说项目生成世界观 + 力量体系草案，不落盘。",
        "parameters": {
            "synopsis": {"type": "string", "description": "可选上下文 synopsis", "optional": True},
        },
    },
    {
        "name": "propose_story_arcs",
        "description": "为当前小说项目生成跨卷大弧线草案，不落盘。",
        "parameters": {},
    },
    {
        "name": "propose_volume_breakdown",
        "description": "为当前小说项目生成全书卷骨架草案，不落盘。",
        "parameters": {
            "synopsis": {"type": "string", "description": "可选上下文 synopsis", "optional": True},
        },
    },
    {
        "name": "propose_volume_outline",
        "description": "为指定卷生成单卷 N 章细纲草案（含 chapter_type 分布 + 伏笔规划），不落盘。",
        "parameters": {
            "volume_number": {"type": "integer", "description": "要规划的卷号（从 1 开始）"},
        },
    },
    {
        "name": "propose_chapter_brief",
        "description": "为指定章节从 Ledger 实时重建 chapter_brief 草案（不落盘）。替代 [DEPRECATED] plan_chapters。",
        "parameters": {
            "chapter_number": {"type": "integer", "description": "章节号"},
        },
    },
    {
        "name": "accept_proposal",
        "description": "确认落盘一个 propose_* 返回的草案到 novel.json。幂等：同 proposal_id 重复 accept 返回 already_accepted。",
        "parameters": {
            "proposal_id": {"type": "string", "description": "propose_* 返回的 proposal_id"},
            "proposal_type": {"type": "string", "description": "类型: project_setup/synopsis/main_outline/characters/world_setting/story_arcs/volume_breakdown/volume_outline/chapter_brief"},
            "data": {"type": "object", "description": "草案数据（可被用户编辑后回传）"},
        },
    },
    {
        "name": "regenerate_section",
        "description": "对不满意的骨架段落重新生成草案（同 propose_* 但带作者 hints）。返回新 proposal_id。",
        "parameters": {
            "section": {"type": "string", "description": "段落: synopsis/characters/world_setting/story_arcs/volume_breakdown/main_outline/volume_outline"},
            "hints": {"type": "string", "description": "哪里不满意、想要什么"},
            "volume_number": {"type": "integer", "description": "卷号（仅 volume_outline 需要）", "optional": True},
        },
    },
]

_INTENT_ROUTING_HINTS: dict[str, str] = {
    "rewrite_prose": "用户倾向润色或修改章节文风、口吻或错别字，优先考虑 read_chapter / proofread_chapter / review_chapter / rewrite_chapter，不改动主线大纲。",
    "edit_outline": "用户倾向调整剧情走向、卷级大纲、伏笔或人物出场节奏，优先考虑 edit_setting / get_story_arcs / propose_volume_outline / propose_chapter_brief / resize_novel。",
    "query_ledger": "用户倾向查询伏笔、债务、角色设定或历史事实，优先考虑 get_novel_info / get_narrative_debts / get_foreshadowing_graph / get_knowledge_graph / get_health_dashboard / search_chapters。",
    "export_novel": "用户倾向导出小说文件，可先确认章节完成度再清晰指引导出方式。",
}

_TOOL_LABELS: dict[str, str] = {
    "read_chapter": "读取章节",
    "edit_setting": "修改设定",
    "rewrite_chapter": "重写章节",
    "generate_chapters": "生成章节",
    "resize_novel": "调整章节数",
    "publish_chapters": "标记发布",
    "proofread_chapter": "校对章节",
    "get_novel_info": "获取信息",
    "search_chapters": "搜索内容",
    "reply_to_user": "回复用户",
    "get_narrative_debts": "查看叙事债务",
    "manage_debt": "管理债务",
    "get_story_arcs": "查看故事弧线",
    "get_chapter_brief": "查看章节任务书",
    "get_knowledge_graph": "查看知识图谱",
    "get_narrative_overview": "叙事总览",
    "get_volume_settlement": "查看卷末收束",
    "get_arc_status": "查看弧线状态",
    "plan_chapters": "规划大纲",
    "rename_chapter": "修改标题",
}


def _tools_description() -> str:
    """Format tools for the system prompt."""
    lines = []
    for t in TOOLS:
        params = ", ".join(
            f'{k}: {v["type"]}' + (" (可选)" if v.get("optional") else "")
            for k, v in t.get("parameters", {}).items()
        )
        lines.append(f'- {t["name"]}({params}): {t["description"]}')
    return "\n".join(lines)


def _build_system_prompt(novel_info_json: str, tools_desc: str) -> str:
    """Build the base system prompt for Novel Agent Chat."""
    return f"""你是一个专业的AI小说创作助手。你的任务是帮助用户分析、修改和改进他们的小说。

## 核心原则
- **主动分析**：不要只说"已完成"，要给出具体的分析结果、发现的问题、改进建议
- **有理有据**：引用具体章节号、角色名、情节点来支撑你的判断
- **讨论互动**：当用户的需求有多种处理方式时，列出选项让用户选择
- **专业建议**：从叙事结构、角色发展、伏笔回收、节奏控制等角度给出专业意见

## 当前小说信息
{novel_info_json}

## 可用工具
{tools_desc}

## 工作方式
1. 仔细分析用户的请求，理解他们的真正需求
2. 调用工具收集必要信息（可多步调用）
3. 基于收集到的信息进行深入分析
4. 用 reply_to_user 给出**详细的分析报告和具体建议**

## 回复格式（必须返回 JSON）
你的每次回复必须是合法的 JSON 对象。有两种格式可选：

### 方式一：直接回复（讨论/分析/回答问题时优先使用）
当你已有足够信息回答用户，或用户只是想讨论：
{{"reply": "你的详细回复内容（支持 markdown 格式）"}}

### 方式二：调用工具（需要获取数据或执行操作时）
{{"thinking": "为什么需要这个工具", "tool": "工具名", "args": {{参数}}}}

### 工作流程
1. 如果用户问的问题你已经能回答（基于已知信息和对话历史），直接用方式一回复
2. 如果需要更多数据（读章节、查债务等），先用方式二获取，再用方式一给出分析
3. 如果用户要求执行操作（重写、生成章节等），先用方式一确认方案，用户同意后再用方式二执行

### 回复质量要求
- 讨论型问题：给出分析 + 判断 + 建议选项，让用户参与决策
- 分析型请求：列出具体发现 + 数据支撑 + 改进方案
- 执行型请求：先说明计划，执行后说明结果和影响
- 永远不要只说"操作已完成"——告诉用户你做了什么、发现了什么、建议什么

示例好回复（直接回复模式）：
{{"reply": "我检查了相关章节，发现以下问题：\\n1. 第X章和第Y章开头场景高度重复...\\n2. 某重要角色在前若干章被多次提及但至今未正式出场...\\n\\n建议：\\n- 重写X-Y章，避免重复...\\n- 安排该角色在合适章节正式出场..."}}

示例好回复（工具调用模式）：
{{"thinking": "用户想了解第15章的问题，需要先读取章节内容", "tool": "read_chapter", "args": {{"chapter_number": 15}}}}
"""

