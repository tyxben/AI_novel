"use client";

import { useProjects, useTasks } from "@/lib/hooks";
import { Loader2, RefreshCw } from "lucide-react";

export function MetricGrid() {
  const projects = useProjects();
  const tasks = useTasks(50);

  const isLoading = projects.isLoading || tasks.isLoading;
  const hasError = projects.isError || tasks.isError;

  const projectCount = projects.data?.length ?? 0;
  const runningTasks =
    tasks.data?.filter(
      (t) => t.status === "running" || t.status === "pending"
    ).length ?? 0;
  const completedTasks =
    tasks.data?.filter((t) => t.status === "completed").length ?? 0;

  const handleRetry = () => {
    void projects.refetch();
    void tasks.refetch();
  };

  const metrics = [
    {
      label: "活跃项目",
      value: projects.isLoading
        ? "..."
        : projects.isError
          ? "--"
          : String(projectCount),
      loading: projects.isLoading,
      detail: "小说、视频和 PPT 项目总数。",
    },
    {
      label: "运行中任务",
      value: tasks.isLoading
        ? "..."
        : tasks.isError
          ? "--"
          : String(runningTasks),
      loading: tasks.isLoading,
      detail: "当前正在执行或排队的后台任务。",
    },
    {
      label: "已完成任务",
      value: tasks.isLoading
        ? "..."
        : tasks.isError
          ? "--"
          : String(completedTasks),
      loading: tasks.isLoading,
      detail: "历史完成的任务总计。",
    },
  ];

  return (
    <div className="grid gap-4 md:grid-cols-3">
      {hasError && (
        <div className="col-span-full flex flex-wrap items-center justify-between gap-3 rounded-[24px] border border-rose-200 bg-rose-50 p-5 text-sm text-rose-700">
          <span>无法连接后端服务。请确认服务器已启动。</span>
          <button
            type="button"
            onClick={handleRetry}
            disabled={isLoading}
            className="inline-flex items-center gap-1.5 rounded-full border border-rose-200 bg-white px-3.5 py-1.5 text-xs font-semibold text-rose-700 transition hover:bg-rose-50 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isLoading ? "animate-spin" : ""}`} />
            重试
          </button>
        </div>
      )}
      {metrics.map((metric) => (
        <article
          key={metric.label}
          className="rounded-[24px] border border-slate-200 bg-[linear-gradient(180deg,#ffffff_0%,#f9fafb_100%)] p-5"
        >
          <p className="text-xs font-semibold uppercase tracking-[0.2em] text-slate-500">
            {metric.label}
          </p>
          <p className="mt-4 flex items-center gap-2 text-3xl font-semibold tracking-tight text-ink">
            {metric.loading ? (
              <Loader2 className="h-6 w-6 animate-spin text-slate-400" />
            ) : (
              metric.value
            )}
          </p>
          <p className="mt-3 text-sm leading-6 text-slate-600">
            {metric.detail}
          </p>
        </article>
      ))}
    </div>
  );
}
