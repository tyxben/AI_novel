"use client";

import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useTasks } from "@/lib/hooks";
import { Panel } from "@/components/ui/panel";
import type { TaskDetail } from "@/lib/types";
import { Loader2 } from "lucide-react";

// ─── Active Task Panel (Sidebar) ──────────────────────────────────────
export function ActiveTaskPanel({ novelId }: { novelId: string }) {
  const qc = useQueryClient();
  const { data: tasks } = useTasks(20);
  const prevRunningRef = useRef<Set<string>>(new Set());

  // Invalidate chapter/novel caches when any novel task transitions to completed
  useEffect(() => {
    if (!tasks) return;
    const myTasks = tasks.filter(
      (t: TaskDetail) =>
        t.task_type.startsWith("novel_") &&
        (t.params?.project_path?.includes(novelId) ||
          t.params?.novel_id === novelId)
    );
    const currentRunning = new Set(
      myTasks
        .filter((t: TaskDetail) => t.status === "running" || t.status === "pending")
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

  const novelTasks = tasks?.filter(
    (t: TaskDetail) =>
      t.task_type.startsWith("novel_") &&
      (t.status === "running" || t.status === "pending") &&
      (t.params?.project_path?.includes(novelId) ||
        t.params?.novel_id === novelId)
  );

  const recentTasks = tasks
    ?.filter(
      (t: TaskDetail) =>
        t.task_type.startsWith("novel_") &&
        (t.params?.project_path?.includes(novelId) ||
          t.params?.novel_id === novelId)
    )
    ?.slice(0, 5);

  const taskTypeLabels: Record<string, string> = {
    novel_create: "创建项目",
    novel_plan_chapters: "规划大纲",
    novel_generate: "生成章节",
    novel_polish: "精修润色",
    novel_feedback: "反馈重写",
    novel_edit: "AI 编辑",
    novel_agent_chat: "Agent 对话",
    // NOTE: novel_narrative_rebuild removed (architecture-rework-2026 Phase 0).
    novel_resize: "调整章节数",
    novel_rewrite_affected: "设定影响重写",
  };

  const statusLabel = (s: string) =>
    s === "completed" ? "完成" : s === "failed" ? "失败" : s === "cancelled" ? "已取消" : s;
  const statusColor = (s: string) =>
    s === "completed" ? "text-emerald-600" : s === "failed" ? "text-rose-600" : "text-slate-500";

  // Hide entire panel when no active tasks AND no recent tasks
  if ((!novelTasks || novelTasks.length === 0) && (!recentTasks || recentTasks.length === 0)) return null;

  return (
    <Panel title="任务进度">
      <div className="space-y-3">
        {novelTasks && novelTasks.length > 0 && novelTasks.map((task: TaskDetail) => (
          <div
            key={task.task_id}
            className="rounded-[20px] border border-emerald-100 bg-emerald-50 p-3"
          >
            <div className="flex items-center gap-2">
              <Loader2 className="h-4 w-4 animate-spin text-emerald-600" />
              <p className="text-sm font-semibold text-emerald-800">
                {taskTypeLabels[task.task_type] ?? task.task_type}
              </p>
            </div>
            <p className="mt-1 text-xs text-emerald-700">
              {task.progress_msg || "处理中..."}
            </p>
            <div className="mt-2 h-1.5 rounded-full bg-emerald-200">
              <div
                className="h-1.5 rounded-full bg-emerald-500 transition-all"
                style={{
                  width: `${Math.round(task.progress * 100)}%`,
                }}
              />
            </div>
            <p className="mt-1 text-right text-xs text-emerald-600">
              {Math.round(task.progress * 100)}%
            </p>
          </div>
        ))}

        {/* Recent task history (collapsed) */}
        {recentTasks && recentTasks.length > 0 && (
          <details className="mt-2">
            <summary className="cursor-pointer text-xs font-medium text-slate-500 hover:text-slate-700">
              最近任务 ({recentTasks.length})
            </summary>
            <div className="mt-2 space-y-1.5">
              {recentTasks.map((t: TaskDetail) => (
                <div key={t.task_id} className="flex items-center justify-between rounded-lg bg-shell px-2.5 py-1.5 text-xs">
                  <span className="text-slate-700">{taskTypeLabels[t.task_type] ?? t.task_type}</span>
                  <span className={statusColor(t.status)}>{statusLabel(t.status)}</span>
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
