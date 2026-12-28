"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { Plus, FileStack, Presentation, RefreshCw } from "lucide-react";
import { PageHeader } from "@/components/layout/page-header";
import { Panel } from "@/components/ui/panel";
import { usePPTs } from "@/lib/hooks";
import { formatTaskStatusLabel } from "@/lib/labels";

/* ------------------------------------------------------------------ */
/*  Helpers                                                           */
/* ------------------------------------------------------------------ */

function isRawPptId(name: string | undefined, id: string): boolean {
  const trimmed = (name ?? "").trim();
  if (!trimmed) return true;
  if (trimmed === id && /^(ppt|deck|ip_deck)[_-]/i.test(trimmed)) return true;
  return /^(ppt|deck)[_-]\d{6,}/i.test(trimmed);
}

function getStatusPillTone(status?: string): string {
  switch (status) {
    case "completed":
      return "bg-slate-900 text-white";
    case "outline_ready":
      return "bg-amber-50 text-amber-700";
    case "running":
    case "in_progress":
    case "generating":
      return "bg-emerald-50 text-emerald-700";
    case "failed":
    case "error":
      return "bg-rose-50 text-rose-700";
    default:
      return "bg-slate-100 text-slate-600";
  }
}

function formatShortId(id: string): string {
  if (id.length <= 20) return id;
  return `${id.slice(0, 12)}…${id.slice(-6)}`;
}

function formatTime(iso: string | null | undefined): string {
  if (!iso) return "--";
  try {
    const d = new Date(iso);
    const now = new Date();
    const diff = now.getTime() - d.getTime();
    if (diff < 60_000) return "刚刚";
    if (diff < 3600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
    if (diff < 86400_000) return `${Math.floor(diff / 3600_000)} 小时前`;
    return d.toLocaleDateString("zh-CN");
  } catch {
    return iso;
  }
}

/* ------------------------------------------------------------------ */
/*  Page component                                                    */
/* ------------------------------------------------------------------ */

export default function PptPage() {
  const router = useRouter();
  const { data: projects, isLoading, error, refetch } = usePPTs();

  return (
    <>
      <PageHeader
        eyebrow="PPT"
        title="PPT 工作台"
        description="管理 PPT 项目，从主题或文档生成幻灯片大纲、预览和导出。"
        action={
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => refetch()}
              className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2.5 text-sm font-medium text-slate-700 transition hover:bg-shell"
            >
              <RefreshCw className="h-4 w-4" />
              刷新
            </button>
            <Link
              href="/ppt/create"
              className="inline-flex items-center gap-2 rounded-full bg-ink px-5 py-2.5 text-sm font-semibold text-white transition hover:bg-ink/90"
            >
              <Plus className="h-4 w-4" />
              新建 PPT
            </Link>
          </div>
        }
      />

      <div className="space-y-5 px-6 py-6 md:px-8">
        {isLoading && !projects && (
          <Panel title="加载中">
            <div className="flex items-center gap-3 py-8 text-sm text-slate-500">
              <RefreshCw className="h-4 w-4 animate-spin" />
              正在获取 PPT 项目...
            </div>
          </Panel>
        )}

        {error && (
          <Panel title="连接失败">
            <div className="rounded-[20px] bg-rose-50 p-4 text-sm text-rose-700">
              <p className="font-medium">无法连接到后端服务</p>
              <p className="mt-1 text-rose-600">
                {error instanceof Error ? error.message : "未知错误"}
              </p>
              <p className="mt-2 text-xs text-rose-500">
                请确认后端服务已启动（./start.sh 或 python -m src.api.app）
              </p>
              <button
                type="button"
                onClick={() => refetch()}
                className="mt-3 inline-flex items-center gap-1.5 rounded-full border border-rose-200 bg-white px-3.5 py-1.5 text-xs font-medium text-rose-700 transition hover:bg-rose-50"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                重试
              </button>
            </div>
          </Panel>
        )}

        {!isLoading && !error && projects && projects.length === 0 && (
          <Panel title="暂无 PPT 项目">
            <div className="py-8 text-center">
              <FileStack className="mx-auto h-12 w-12 text-slate-300" />
              <p className="mt-4 text-sm text-slate-500">
                还没有 PPT 项目，点击右上角「新建 PPT」开始创作
              </p>
              <Link
                href="/ppt/create"
                className="mt-4 inline-flex items-center gap-2 rounded-full bg-accent px-5 py-2.5 text-sm font-semibold text-white transition hover:bg-accent/90"
              >
                <Plus className="h-4 w-4" />
                新建 PPT
              </Link>
            </div>
          </Panel>
        )}

        {projects && projects.length > 0 && (
          <div className="space-y-3">
            {projects.map((project) => {
              const displayName = isRawPptId(project.name, project.id)
                ? "未命名演示文稿"
                : project.name;
              const rawStatus = String(project.status ?? "");
              const normalizedStatus =
                !rawStatus || rawStatus === "unknown"
                  ? "draft"
                  : rawStatus;
              const statusLabel = formatTaskStatusLabel(normalizedStatus);
              const totalPages = (project as { total_pages?: number }).total_pages;

              return (
                <button
                  key={project.id}
                  type="button"
                  onClick={() => router.push(`/ppt/${project.id}`)}
                  className="block w-full rounded-[22px] border border-slate-200 bg-white p-4 text-left transition hover:border-accent/30 hover:bg-shell"
                >
                  <div className="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
                    <div className="min-w-0 max-w-2xl">
                      <div className="flex flex-wrap items-center gap-2.5">
                        <Presentation className="h-4 w-4 shrink-0 text-accent" />
                        <p className="truncate text-base font-semibold text-ink">
                          {displayName}
                        </p>
                        <span
                          className={`inline-flex rounded-full px-2.5 py-0.5 text-xs font-semibold ${getStatusPillTone(normalizedStatus)}`}
                        >
                          {statusLabel}
                        </span>
                      </div>
                      <p className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-slate-400">
                        <span className="font-mono" title={project.id}>
                          ID: {formatShortId(project.id)}
                        </span>
                        <span>·</span>
                        <span>更新于 {formatTime(project.updatedAt)}</span>
                        {typeof totalPages === "number" && totalPages > 0 && (
                          <>
                            <span>·</span>
                            <span>{totalPages} 页</span>
                          </>
                        )}
                      </p>
                      {project.summary && (
                        <p className="mt-1.5 text-xs text-slate-500">
                          {project.summary}
                        </p>
                      )}
                    </div>
                    <div className="min-w-48">
                      <div className="mb-2 flex items-center justify-between text-xs font-medium text-slate-500">
                        <span>进度</span>
                        <span>{Math.round(project.progress * 100)}%</span>
                      </div>
                      <div className="h-2 rounded-full bg-slate-100">
                        <div
                          className="h-2 rounded-full bg-accent transition-all"
                          style={{
                            width: `${Math.round(project.progress * 100)}%`,
                          }}
                        />
                      </div>
                      <p className="mt-2 text-xs text-slate-500">
                        更新于：{formatTime(project.updatedAt)}
                      </p>
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </>
  );
}
