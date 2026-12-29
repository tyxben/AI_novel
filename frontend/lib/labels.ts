/**
 * Centralized Chinese UI labels, formatting helpers, and shared matching utilities.
 * Keeps copy consistent across Novel Studio, Task Center, Projects, PPT, and Drawers.
 */

export const STYLE_LABELS: Record<string, string> = {
  "webnovel.shuangwen": "爽文快节奏",
  "webnovel.system": "系统流网文",
  "webnovel.urban": "都市现实风",
  "webnovel.mystery": "悬疑推理风",
  "wuxia.modern": "新派武侠风",
  "wuxia.classical": "古典武侠风",
  "xianxia.classical": "古典仙侠风",
  "suspense.noir": "暗黑悬疑风",
  "scifi.hard": "硬核科幻风",
  "scifi.cyberpunk": "赛博朋克风",
  "literary.lyrical": "细腻文学风",
  "literary.realistic": "现实主义文学",
  "lightnovel.comedy": "轻松吐槽风",
  "romance.sweet": "甜宠言情风",
  "historical.epic": "历史权谋风",
  "horror.folk": "民俗惊悚风",
};

export function formatStyleLabel(style?: string | null): string {
  const raw = (style ?? "").trim();
  if (!raw) return "默认风格";
  if (STYLE_LABELS[raw]) return STYLE_LABELS[raw];
  const lower = raw.toLowerCase();
  if (STYLE_LABELS[lower]) return STYLE_LABELS[lower];
  // If already contains Chinese characters, keep as-is
  if (/[\u4e00-\u9fff]/.test(raw)) return raw;
  // Friendly fallback for unknown dot-separated preset ids
  const suffix = raw.split(".").pop() || raw;
  const fallbackMap: Record<string, string> = {
    shuangwen: "爽文节奏",
    modern: "现代质感",
    classical: "古典雅韵",
    noir: "暗黑悬疑",
    epic: "史诗宏大",
    lyrical: "抒情细腻",
    humorous: "轻松幽默",
    realistic: "现实写实",
  };
  return fallbackMap[suffix.toLowerCase()] ?? raw;
}

export const TASK_TYPE_LABELS: Record<string, string> = {
  novel_create: "创建小说",
  novel_generate: "生成章节",
  novel_plan: "规划章节大纲",
  novel_plan_chapters: "规划章节大纲",
  novel_polish: "润色章节",
  novel_feedback: "读者反馈改稿",
  novel_edit: "AI 指令编辑",
  novel_agent_chat: "编剧助手对话",
  novel_resize: "调整小说规模",
  novel_rewrite_affected: "重写受影响章节",
  audio_drama_batch: "批量广播剧合成",
  storyboard_render: "漫剧视频渲染",
  storyboard_auto_produce: "漫剧全自动出片",
  director_generate: "AI 导演成片",
  video_generate: "视频生成",
  ppt_generate: "PPT 生成",
  ppt_outline: "PPT 大纲生成",
  ppt_continue: "PPT 续写渲染",
  ppt_render_html: "PPT HTML 预览",
  ppt_export: "PPT 导出",
};

export function formatTaskTypeLabel(taskType?: string | null): string {
  const raw = (taskType ?? "").trim();
  if (!raw) return "后台任务";
  return TASK_TYPE_LABELS[raw] ?? raw;
}

export const TASK_STATUS_LABELS: Record<string, string> = {
  pending: "等待中",
  queued: "排队中",
  running: "进行中",
  in_progress: "进行中",
  completed: "已完成",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
  draft: "草稿",
  initialized: "已初始化",
  outline_ready: "大纲就绪",
  planning: "规划中",
  writing: "创作中",
  generating: "生成中",
  published: "已发布",
};

export function formatTaskStatusLabel(status?: string | null): string {
  const raw = (status ?? "").trim();
  if (!raw) return "未知状态";
  return TASK_STATUS_LABELS[raw] ?? TASK_STATUS_LABELS[raw.toLowerCase()] ?? raw;
}

export const SEVERITY_LABELS: Record<string, string> = {
  critical: "严重",
  high: "高",
  medium: "中",
  low: "低",
  info: "提示",
};

export function formatSeverityLabel(severity?: string | null): string {
  const raw = (severity ?? "").trim().toLowerCase();
  if (!raw) return "一般";
  return SEVERITY_LABELS[raw] ?? severity ?? "一般";
}

/**
 * Exact path-segment match so `novel_1` never accidentally matches `novel_10`.
 */
export function matchNovelTask(task: any, novelId: string): boolean {
  if (!task || !novelId) return false;
  const params = task.params;
  if (!params || typeof params !== "object") return false;
  if (params.novel_id === novelId) return true;
  if (typeof params.project_path === "string" && params.project_path.length > 0) {
    const normalized = params.project_path.replace(/\\/g, "/").replace(/\/+$/, "");
    const lastSeg = normalized.split("/").pop();
    if (lastSeg === novelId) return true;
  }
  return false;
}

/**
 * Extract the real novel_id / project_id from a task record for safe routing.
 */
export function extractProjectIdFromTask(task: any): string | null {
  if (!task) return null;
  const params = task.params ?? {};
  if (typeof params.novel_id === "string" && params.novel_id.trim()) {
    return params.novel_id.trim();
  }
  if (typeof params.project_id === "string" && params.project_id.trim()) {
    return params.project_id.trim();
  }
  if (typeof params.ppt_id === "string" && params.ppt_id.trim()) {
    return params.ppt_id.trim();
  }
  if (typeof params.project_path === "string" && params.project_path.trim()) {
    const normalized = params.project_path.replace(/\\/g, "/").replace(/\/+$/, "");
    const lastSeg = normalized.split("/").pop();
    if (lastSeg) return lastSeg;
  }
  // Check parsed task result as fallback (e.g. novel_create returns project_path/novel_id)
  if (task.result) {
    try {
      const res =
        typeof task.result === "string" ? JSON.parse(task.result) : task.result;
      if (typeof res?.novel_id === "string" && res.novel_id.trim()) {
        return res.novel_id.trim();
      }
      if (typeof res?.project_id === "string" && res.project_id.trim()) {
        return res.project_id.trim();
      }
      if (typeof res?.project_path === "string" && res.project_path.trim()) {
        const normalized = res.project_path.replace(/\\/g, "/").replace(/\/+$/, "");
        const lastSeg = normalized.split("/").pop();
        if (lastSeg) return lastSeg;
      }
    } catch {
      // ignore non-json result
    }
  }
  return null;
}

/**
 * Normalize backend novel.progress (0..1+ fraction such as chapters_written / total_chapters,
 * or legacy 0..100 integer percentage) into an integer percentage 0..100.
 */
export function normalizeProgressPct(
  progress?: number | null,
  currentChapter?: number | null,
  totalChapters?: number | null
): number {
  const num = Number(progress);
  const cur = Number(currentChapter);
  const tot = Number(totalChapters);
  const hasValidTotal = Number.isFinite(tot) && tot > 0;
  const hasChapterRatio =
    hasValidTotal && Number.isFinite(cur) && cur > 0;

  if (Number.isFinite(num) && num > 0) {
    // Backend novel.progress is a fraction (chapters_written / total_chapters), which can
    // exceed 1.0 when written chapters exceed planned total (e.g. 6/5 = 1.2).
    if (
      hasChapterRatio &&
      ((num > 1 && num <= 2.5) || (num <= 10 && cur > tot))
    ) {
      return Math.min(100, Math.max(0, Math.round((cur / tot) * 100)));
    }
    const isAlreadyPercent =
      num > 10 && (!hasValidTotal || (Number.isFinite(cur) && cur <= tot));
    const pct = isAlreadyPercent ? num : num * 100;
    return Math.min(100, Math.max(0, Math.round(pct)));
  }
  if (hasChapterRatio) {
    return Math.min(100, Math.max(0, Math.round((cur / tot) * 100)));
  }
  return 0;
}

/**
 * Character count matching backend FileManager's Python `len(full_text)`
 * (Unicode code points, without stripping whitespace).
 */
export function countChapterChars(text?: string | null): number {
  if (!text) return 0;
  return Array.from(text).length;
}
