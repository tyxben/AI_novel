"use client";

import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useTasks } from "@/lib/hooks";
import {
  formatTaskStatusLabel,
  formatTaskTypeLabel,
  matchNovelTask,
  normalizeProgressPct,
} from "@/lib/labels";
import { Panel } from "@/components/ui/panel";
import type { TaskDetail } from "@/lib/types";
import { Loader2 } from "lucide-react";

const ACTIVE_STATUSES = new Set(["running", "pending", "queued"]);

// ─── Active Task Panel (Sidebar) ──────────────────────────────────────
export function ActiveTaskPanel({ novelId }: { novelId: string }) {
  const qc = useQueryClient();
  const { data: tasks } = useTasks(20);
  const prevRunningRef = useRef<Set<string>>(new Set());

  // Invalidate chapter/novel caches when any task belonging to this novel completes
  useEffect(() => {
    if (!tasks) return;
    const myTasks = tasks.filter((t: TaskDetail) => matchNovelTask(t, novelId));
    const currentRunning = new Set(
      myTasks
        .filter((t: TaskDetail) => ACTIVE_STATUSES.has(t.status))
        .map((t: TaskDetail) => t.task_id)
    );
    const justCompleted = myTasks.filter(
      (t: TaskDetail) =>
        t.status === "completed" && prevRunningRef.current.has(t.task_id)
    );
    if (justCompleted.length > 0) {
      qc.invalidateQueries({ queryKey: ["novel", novelId] });
      qc.removeQueries({ queryKey: ["chapter", novelId] });
      qc.invalidateQueries({ queryKey: ["novel-settings", novelId] });
    }
    prevRunningRef.current = currentRunning;
  }, [tasks, novelId, qc]);

  const myTasks = tasks?.filter((t: TaskDetail) => matchNovelTask(t, novelId)) ?? [];

  const novelTasks = myTasks.filter((t: TaskDetail) =>
    ACTIVE_STATUSES.has(t.status)
  );

  const recentTasks = myTasks.slice(0, 5);

  const statusColor = (s: string) =>
    s === "completed"
      ? "text-emerald-600"
      : s === "failed"
        ? "text-rose-600"
        : ACTIVE_STATUSES.has(s)
          ? "text-sky-600"
          : "text-slate-500";

  // Hide entire panel when no active tasks AND no recent tasks
  if (novelTasks.length === 0 && recentTasks.length === 0) return null;

  return (
    <Panel title="任务进度">
      <div className="space-y-3">
        {novelTasks.length > 0 &&
          novelTasks.map((task: TaskDetail) => {
            const pct = normalizeProgressPct(task.progress);
            return (
              <div
                key={task.task_id}
                className="rounded-[20px] border border-emerald-100 bg-emerald-50 p-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    <Loader2 className="h-4 w-4 shrink-0 animate-spin text-emerald-600" />
                    <p className="truncate text-sm font-semibold text-emerald-800">
                      {formatTaskTypeLabel(task.task_type)}
                    </p>
                  </div>
                  <span className="shrink-0 rounded-full bg-white/80 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
                    {formatTaskStatusLabel(task.status)}
                  </span>
                </div>
                <p className="mt-1 text-xs text-emerald-700">
                  {task.progress_msg || "处理中..."}
                </p>
                <div className="mt-2 h-1.5 rounded-full bg-emerald-200">
                  <div
                    className="h-1.5 rounded-full bg-emerald-500 transition-all"
                    style={{ width: `${pct}%` }}
                  />
                </div>
                <p className="mt-1 text-right text-xs tabular-nums text-emerald-600">
                  {pct}%
                </p>
              </div>
            );
          })}

        {/* Recent task history (collapsed) */}
        {recentTasks.length > 0 && (
          <details className="mt-2">
            <summary className="cursor-pointer text-xs font-medium text-slate-500 hover:text-slate-700">
              最近任务 ({recentTasks.length})
            </summary>
            <div className="mt-2 space-y-1.5">
              {recentTasks.map((t: TaskDetail) => (
                <div
                  key={t.task_id}
                  className="flex items-center justify-between gap-2 rounded-lg bg-shell px-2.5 py-1.5 text-xs"
                >
                  <span className="truncate text-slate-700">
                    {formatTaskTypeLabel(t.task_type)}
                  </span>
                  <span className={`shrink-0 whitespace-nowrap ${statusColor(t.status)}`}>
                    {formatTaskStatusLabel(t.status)}
                  </span>
                </div>
              ))}
            </div>
          </details>
        )}
      </div>
    </Panel>
  );
}

// ─── Quick Stats (Sidebar) ────────────────────────────────────────────
export function QuickStats({ novel }: { novel: any }) {
  const totalWords =
    novel.chapters?.reduce(
      (sum: number, ch: any) => sum + (ch.word_count ?? 0),
      0
    ) ?? 0;

  return (
    <Panel title="快速统计">
      <div className="space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold uppercase tracking-[0.15em] text-slate-500">
            总章节
          </span>
          <span className="font-semibold text-ink">
            {novel.chapters?.length ?? 0}
          </span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold uppercase tracking-[0.15em] text-slate-500">
            已生成字数
          </span>
          <span className="font-semibold text-ink">
            {totalWords > 10000
              ? `${(totalWords / 10000).toFixed(1)} 万`
              : `${totalWords} 字`}
          </span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold uppercase tracking-[0.15em] text-slate-500">
            目标字数
          </span>
          <span className="font-semibold text-ink">
            {((novel.target_words ?? 0) / 10000).toFixed(0)} 万字
          </span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold uppercase tracking-[0.15em] text-slate-500">
            创建时间
          </span>
          <span className="text-xs text-slate-600">
            {novel.created_at
              ? new Date(novel.created_at).toLocaleDateString("zh-CN")
              : "-"}
          </span>
        </div>
      </div>
    </Panel>
  );
}
