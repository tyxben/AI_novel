"use client";

import { useState } from "react";
import { useTasks, useCancelTask, useDeleteTask } from "@/lib/hooks";
import {
  extractProjectIdFromTask,
  formatTaskTypeLabel,
} from "@/lib/labels";
import { StatusBadge } from "@/components/ui/status-badge";
import {
  Loader2,
  ListX,
  XCircle,
  Trash2,
  RefreshCw,
  ChevronDown,
  ChevronUp,
} from "lucide-react";
import type { TaskDetail } from "@/lib/types";

function taskKindFromType(taskType: string): string {
  if (taskType.startsWith("novel_") || taskType.startsWith("audio_drama_")) {
    return "小说";
  }
  if (
    taskType.startsWith("video_") ||
    taskType.startsWith("director_") ||
    taskType.startsWith("storyboard_")
  ) {
    return "视频";
  }
  if (taskType.startsWith("ppt_")) return "PPT";
  return "其他";
}

function formatTime(dateStr?: string | null): string {
  if (!dateStr) return "-";
  try {
    const d = new Date(dateStr);
    const now = new Date();
    const diff = now.getTime() - d.getTime();
    if (diff < 60_000) return "刚刚";
    if (diff < 3600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
    if (diff < 86400_000) return `${Math.floor(diff / 3600_000)} 小时前`;
    return d.toLocaleDateString("zh-CN");
  } catch {
    return dateStr;
  }
}

function extractTaskContext(task: TaskDetail): string | null {
  const p = (task.params ?? {}) as Record<string, unknown>;
  const parts: string[] = [];

  const title =
    (typeof p.novel_title === "string" && p.novel_title.trim()) ||
    (typeof p.title === "string" && p.title.trim()) ||
    (typeof p.topic === "string" && p.topic.trim()) ||
    (typeof p.inspiration === "string" && p.inspiration.trim()) ||
    (typeof p.genre === "string" && typeof p.theme === "string"
      ? `${p.genre} · ${p.theme}`.trim()
      : "");

  if (title) {
    parts.push(title.length > 42 ? `${title.slice(0, 42)}…` : title);
  } else {
    const projectId = extractProjectIdFromTask(task);
    if (projectId) {
      parts.push(`项目 ${projectId}`);
    }
  }

  const chNum = p.chapter_number ?? p.chapter;
  const startCh = p.start_chapter;
  const endCh = p.end_chapter;
  const chapters = p.chapters;
  if (typeof startCh === "number" && typeof endCh === "number") {
    parts.push(
      startCh === endCh ? `第 ${startCh} 章` : `第 ${startCh}-${endCh} 章`
    );
  } else if (typeof chNum === "number" && Number.isFinite(chNum)) {
    parts.push(`第 ${chNum} 章`);
  } else if (Array.isArray(chapters) && chapters.length > 0) {
    parts.push(
      chapters.length === 1
        ? `第 ${chapters[0]} 章`
        : `共 ${chapters.length} 章 (${chapters[0]}..${chapters[chapters.length - 1]})`
    );
  }

  return parts.length > 0 ? parts.join(" · ") : null;
}

function summarizeTaskError(raw: string): { summary: string; hasMore: boolean } {
  const trimmed = raw.trim();
  const lines = trimmed
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);

  let headline = lines[0] ?? trimmed;
  if (headline.startsWith("Traceback") && lines.length > 1) {
    headline = lines[lines.length - 1];
  }

  // Extract concise message from embedded Python dict / JSON error payloads
  const dictMsgMatch = headline.match(
    /['"](?:message|msg|detail|error)['"]\s*:\s*['"]([^'"]{4,160})['"]/
  );
  if (dictMsgMatch && (headline.includes("{'") || headline.includes('{"'))) {
    const prefix = headline.split(/\{['"]/)[0]?.trim();
    const extracted = dictMsgMatch[1].trim();
    headline = prefix ? `${prefix} ${extracted}` : extracted;
  }

  const maxLen = 120;
  const truncated =
    headline.length > maxLen ? `${headline.slice(0, maxLen).trim()}…` : headline;
  const hasMore = lines.length > 1 || trimmed.length > maxLen || truncated !== trimmed;

  return { summary: truncated, hasMore };
}

export function TaskList({
  limit,
  filterKind,
}: {
  limit?: number;
  filterKind?: string;
} = {}) {
  const { data: tasks, isLoading, isError, error, refetch } = useTasks(limit);
  const cancelMut = useCancelTask();
  const deleteMut = useDeleteTask();
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [expandedErrors, setExpandedErrors] = useState<Record<string, boolean>>({});

  const toggleErrorExpand = (taskId: string) => {
    setExpandedErrors((prev) => ({ ...prev, [taskId]: !prev[taskId] }));
  };

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-12 text-slate-500">
        <Loader2 className="mr-2 h-5 w-5 animate-spin" />
        加载中...
      </div>
    );
  }

  if (isError) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-[20px] border border-rose-200 bg-rose-50 p-5 text-sm text-rose-700">
        <span>加载失败：{(error as Error)?.message ?? "未知错误"}</span>
        <button
          type="button"
          onClick={() => refetch()}
          className="inline-flex items-center gap-1.5 rounded-full border border-rose-200 bg-white px-3.5 py-1.5 text-xs font-semibold text-rose-700 transition hover:bg-rose-50"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          重试
        </button>
      </div>
    );
  }

  if (!tasks || tasks.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-12 text-slate-500">
        <ListX className="mb-3 h-10 w-10 text-slate-300" />
        <p className="text-sm">暂无任务</p>
      </div>
    );
  }

  let filtered = tasks;
  if (filterKind) {
    filtered = tasks.filter((t) => {
      const kind = taskKindFromType(t.task_type);
      return kind === filterKind;
    });
  }

  if (filtered.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-12 text-slate-500">
        <ListX className="mb-3 h-10 w-10 text-slate-300" />
        <p className="text-sm">当前「{filterKind}」分类下暂无任务</p>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {cancelMut.isError && (
        <div className="rounded-[16px] border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-700">
          取消任务失败：{(cancelMut.error as Error)?.message ?? "未知错误"}
        </div>
      )}
      {deleteMut.isError && (
        <div className="rounded-[16px] border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-700">
          删除任务失败：{(deleteMut.error as Error)?.message ?? "未知错误"}
        </div>
      )}

      {filtered.map((task: TaskDetail) => {
        const contextLabel = extractTaskContext(task);
        const errorInfo = task.error ? summarizeTaskError(task.error) : null;
        const errorExpanded = Boolean(expandedErrors[task.task_id]);

        return (
          <article
            key={task.task_id}
            className="rounded-[22px] border border-slate-200 bg-white p-4"
          >
            <div className="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2.5">
                  <p className="font-semibold text-ink">
                    {formatTaskTypeLabel(task.task_type)}
                  </p>
                  <StatusBadge status={task.status} />
                  {contextLabel && (
                    <span className="max-w-full truncate rounded-full bg-shell px-2.5 py-0.5 text-xs font-medium text-slate-600">
                      {contextLabel}
                    </span>
                  )}
                </div>
                <p className="mt-1 text-sm text-slate-600">
                  {taskKindFromType(task.task_type)}
                  {task.progress_msg ? ` - ${task.progress_msg}` : ""}
                </p>
                {/* Progress bar */}
                {(task.status === "running" || task.status === "pending") && (
                  <div className="mt-2 h-1.5 w-full max-w-xs rounded-full bg-slate-100">
                    <div
                      className="h-1.5 rounded-full bg-accent transition-all"
                      style={{ width: `${Math.round(task.progress * 100)}%` }}
                    />
                  </div>
                )}
                {errorInfo && (
                  <div className="mt-2 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="max-w-xl text-xs text-rose-600">
                        {errorInfo.summary}
                      </p>
                      {errorInfo.hasMore && (
                        <button
                          type="button"
                          onClick={() => toggleErrorExpand(task.task_id)}
                          className="inline-flex items-center gap-0.5 text-[11px] font-medium text-rose-500 underline-offset-2 hover:text-rose-700 hover:underline"
                        >
                          {errorExpanded ? (
                            <>
                              收起详情
                              <ChevronUp className="h-3 w-3" />
                            </>
                          ) : (
                            <>
                              查看详情
                              <ChevronDown className="h-3 w-3" />
                            </>
                          )}
                        </button>
                      )}
                    </div>
                    {errorExpanded && task.error && (
                      <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-xl border border-rose-100 bg-rose-50/60 p-2.5 font-mono text-[11px] leading-relaxed text-rose-700">
                        {task.error}
                      </pre>
                    )}
                  </div>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <p className="text-xs text-slate-500">
                  {formatTime(task.created_at)}
                </p>
                {/* Cancel button for running/pending */}
                {(task.status === "running" || task.status === "pending") && (
                  <button
                    type="button"
                    onClick={() => cancelMut.mutate(task.task_id)}
                    disabled={cancelMut.isPending}
                    className="rounded-xl border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs font-medium text-amber-700 transition hover:bg-amber-100 disabled:opacity-50"
                    title="取消任务"
                    aria-label="取消任务"
                  >
                    <XCircle className="h-3.5 w-3.5" />
                  </button>
                )}
                {/* Delete button for completed/failed/cancelled */}
                {(task.status === "completed" ||
                  task.status === "failed" ||
                  task.status === "cancelled") && (
                  <>
                    {confirmDelete === task.task_id ? (
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          disabled={deleteMut.isPending}
                          onClick={() => {
                            deleteMut.mutate(task.task_id);
                            setConfirmDelete(null);
                          }}
                          className="rounded-lg bg-rose-600 px-2 py-1 text-xs font-medium text-white disabled:opacity-50"
                        >
                          确认
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDelete(null)}
                          className="rounded-lg border border-slate-200 px-2 py-1 text-xs font-medium text-slate-600"
                        >
                          取消
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDelete(task.task_id)}
                        className="rounded-xl border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-xs font-medium text-rose-700 transition hover:bg-rose-100"
                        title="删除任务"
                        aria-label="删除任务"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </>
                )}
              </div>
            </div>
          </article>
        );
      })}
    </div>
  );
}
