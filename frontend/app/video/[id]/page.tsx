"use client";

import { use, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowLeft,
  Play,
  Eye,
  Download,
  RefreshCw,
  CheckCircle2,
  Circle,
  Loader2,
  XCircle,
  Film,
  Clock,
  Monitor,
  FileText,
  Copy,
  Check,
  ExternalLink,
} from "lucide-react";
import { PageHeader } from "@/components/layout/page-header";
import { Panel } from "@/components/ui/panel";
import { StatusBadge } from "@/components/ui/status-badge";
import { API_BASE } from "@/lib/api-client";
import { useCreateVideo, useTask } from "@/lib/hooks";
import type { TaskDetail } from "@/lib/types";

/* ------------------------------------------------------------------ */
/*  Local types                                                       */
/* ------------------------------------------------------------------ */

type ParsedResult = {
  output?: string;
  output_path?: string;
  final_video?: string;
  video_path?: string;
  video_url?: string;
  download_url?: string;
  segments?: Array<{
    text?: string;
    voiceover?: string;
    prompt?: string;
    visual?: string;
    image_path?: string;
    asset_path?: string;
  }>;
  concept?: {
    title?: string;
    visual_style?: string;
  };
};

/* ------------------------------------------------------------------ */
/*  Constants                                                         */
/* ------------------------------------------------------------------ */

const PIPELINE_STAGES = [
  { key: "segment", label: "分段", range: [0, 0.2] },
  { key: "prompt", label: "Prompt 生成", range: [0.2, 0.4] },
  { key: "image", label: "图片/视频生成", range: [0.4, 0.6] },
  { key: "tts", label: "配音合成", range: [0.6, 0.8] },
  { key: "video", label: "视频合成", range: [0.8, 1.0] },
];

/* ------------------------------------------------------------------ */
/*  Helpers                                                           */
/* ------------------------------------------------------------------ */

function getStageStatus(
  progress: number,
  taskStatus: string,
  stageRange: number[]
): "pending" | "running" | "completed" | "failed" {
  if (taskStatus === "completed") return "completed";
  if (taskStatus === "failed") {
    if (progress >= stageRange[1]) return "completed";
    if (progress >= stageRange[0]) return "failed";
    return "pending";
  }
  if (
    taskStatus === "pending" ||
    taskStatus === "queued" ||
    taskStatus === "cancelled"
  ) {
    if (progress >= stageRange[1]) return "completed";
    return "pending";
  }
  if (progress >= stageRange[1]) return "completed";
  if (taskStatus === "running" && progress >= stageRange[0]) return "running";
  return "pending";
}

function resolveHttpMediaUrl(candidate?: string | null): string | null {
  const raw = (candidate ?? "").trim();
  if (!raw) return null;
  if (/^https?:\/\//i.test(raw)) return raw;
  if (raw.startsWith("/api/")) return `${API_BASE}${raw}`;
  return null;
}

function getStageIcon(status: string) {
  switch (status) {
    case "completed":
      return <CheckCircle2 className="h-5 w-5 text-emerald-600" />;
    case "running":
      return <Loader2 className="h-5 w-5 animate-spin text-accent" />;
    case "failed":
      return <XCircle className="h-5 w-5 text-rose-500" />;
    default:
      return <Circle className="h-5 w-5 text-slate-300" />;
  }
}

function formatTime(iso: string | null | undefined): string {
  if (!iso) return "--";
  try {
    return new Date(iso).toLocaleString("zh-CN");
  } catch {
    return iso;
  }
}

function getMode(task: TaskDetail): string {
  if (task.task_type === "director_generate") return "AI 导演模式";
  if (task.params?.run_mode === "agent") return "Agent 模式";
  return "经典模式";
}

function getTitle(task: TaskDetail): string {
  if (task.params?.inspiration) return String(task.params.inspiration);
  if (task.params?.input_file) {
    return String(task.params.input_file).split("/").pop() ?? "视频项目";
  }
  return "视频项目";
}

function parseResult(result: string | undefined): ParsedResult | null {
  if (!result) return null;
  try {
    return JSON.parse(result);
  } catch {
    return null;
  }
}

/* ------------------------------------------------------------------ */
/*  Page component                                                    */
/* ------------------------------------------------------------------ */

export default function VideoDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const router = useRouter();
  const { data: task, isLoading, isError, error, refetch } = useTask(id);
  const createVideoMut = useCreateVideo();
  const [copiedOutput, setCopiedOutput] = useState(false);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) {
        clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
    };
  }, []);

  if (isLoading && !task) {
    return (
      <>
        <PageHeader
          eyebrow="视频项目"
          title="加载中..."
          description="正在获取项目信息"
        />
        <div className="flex items-center gap-3 px-6 py-12 text-sm text-slate-500">
          <RefreshCw className="h-4 w-4 animate-spin" />
          加载中...
        </div>
      </>
    );
  }

  if (isError || !task) {
    return (
      <>
        <PageHeader
          eyebrow="视频项目"
          title="加载失败"
          description={
            error instanceof Error ? error.message : "未知错误"
          }
          action={
            <Link
              href="/video"
              className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2.5 text-sm font-medium text-slate-700"
            >
              <ArrowLeft className="h-4 w-4" />
              返回列表
            </Link>
          }
        />
      </>
    );
  }

  const parsed = parseResult(task.result);
  const outputPath =
    parsed?.final_video ??
    parsed?.video_path ??
    parsed?.output ??
    parsed?.output_path;
  const mediaUrl =
    resolveHttpMediaUrl(parsed?.video_url) ??
    resolveHttpMediaUrl(parsed?.download_url) ??
    resolveHttpMediaUrl(parsed?.final_video) ??
    resolveHttpMediaUrl(parsed?.video_path) ??
    resolveHttpMediaUrl(outputPath);

  const handleCopyOutputPath = async () => {
    if (!outputPath) return;
    try {
      await navigator.clipboard.writeText(outputPath);
      setCopiedOutput(true);
      if (copyTimerRef.current) {
        clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = setTimeout(() => {
        setCopiedOutput(false);
        copyTimerRef.current = null;
      }, 1800);
    } catch {
      // ignore clipboard errors
    }
  };

  const handleTriggerGenerate = async () => {
    const p = task.params ?? {};
    if (p.inspiration || p.input_file) {
      try {
        const res = await createVideoMut.mutateAsync(p);
        if (res?.task_id) {
          router.push(`/video/${encodeURIComponent(res.task_id)}`);
          return;
        }
        router.push("/tasks");
      } catch {
        // surfaced via createVideoMut.error
      }
      return;
    }
    router.push("/video/create");
  };

  return (
    <>
      <PageHeader
        eyebrow="视频项目"
        title={getTitle(task)}
        description={`${getMode(task)} | 创建于 ${formatTime(task.created_at)}`}
        action={
          <Link
            href="/video"
            className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2.5 text-sm font-medium text-slate-700 transition hover:bg-shell"
          >
            <ArrowLeft className="h-4 w-4" />
            返回列表
          </Link>
        }
      />

      <div className="grid gap-5 px-6 py-6 md:px-8 xl:grid-cols-[minmax(0,1.45fr)_360px]">
        {/* ---- Left Column ---- */}
        <div className="space-y-5">
          {/* Status + Actions */}
          <Panel title="项目状态">
            <div className="flex flex-wrap items-center gap-3">
              <StatusBadge status={task.status} />
              <span className="text-sm text-slate-500">
                {task.progress_msg || `进度 ${Math.round(task.progress * 100)}%`}
              </span>
            </div>
            <div className="mt-4 h-2.5 rounded-full bg-slate-100">
              <div
                className="h-2.5 rounded-full bg-accent transition-all"
                style={{
                  width: `${Math.round(task.progress * 100)}%`,
                }}
              />
            </div>
            {task.status === "completed" && (
              <div className="mt-4 flex flex-wrap gap-3">
                {mediaUrl ? (
                  <>
                    <a
                      href={mediaUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-2 rounded-full bg-accent px-4 py-2 text-sm font-semibold text-white transition hover:bg-accent/90"
                    >
                      <Eye className="h-4 w-4" />
                      预览
                    </a>
                    <a
                      href={mediaUrl}
                      download
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 transition hover:bg-shell"
                    >
                      <Download className="h-4 w-4" />
                      导出
                    </a>
                  </>
                ) : (
                  <>
                    <button
                      type="button"
                      disabled
                      title={
                        outputPath
                          ? "成品视频保存在本地磁盘，暂无在线播放链接，请复制下方输出路径本地打开"
                          : "视频成片尚未生成，完成后可预览"
                      }
                      className="inline-flex cursor-not-allowed items-center gap-2 rounded-full bg-slate-200 px-4 py-2 text-sm font-semibold text-slate-500"
                    >
                      <Eye className="h-4 w-4" />
                      预览（仅本地文件）
                    </button>
                    {outputPath ? (
                      <button
                        type="button"
                        onClick={handleCopyOutputPath}
                        className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 transition hover:bg-shell"
                      >
                        {copiedOutput ? (
                          <Check className="h-4 w-4 text-emerald-600" />
                        ) : (
                          <Copy className="h-4 w-4" />
                        )}
                        {copiedOutput ? "已复制本地路径" : "复制输出路径"}
                      </button>
                    ) : (
                      <button
                        type="button"
                        disabled
                        title="成片文件路径不可用"
                        className="inline-flex cursor-not-allowed items-center gap-2 rounded-full border border-slate-200 bg-slate-50 px-4 py-2 text-sm font-medium text-slate-400"
                      >
                        <Download className="h-4 w-4" />
                        导出
                      </button>
                    )}
                  </>
                )}
              </div>
            )}
            {task.status === "pending" && (
              <div className="mt-4 flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  disabled
                  title="任务已进入后台队列，Worker 就绪后将自动开始生成"
                  className="inline-flex cursor-not-allowed items-center gap-2 rounded-full bg-slate-200 px-4 py-2 text-sm font-semibold text-slate-500"
                >
                  <Play className="h-4 w-4" />
                  已排队等待生成
                </button>
                <button
                  type="button"
                  onClick={() => refetch()}
                  className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 transition hover:bg-shell"
                >
                  <RefreshCw className="h-4 w-4" />
                  刷新状态
                </button>
                <Link
                  href="/tasks"
                  className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 transition hover:bg-shell"
                >
                  <ExternalLink className="h-3.5 w-3.5" />
                  查看任务中心
                </Link>
              </div>
            )}
            {(task.status === "failed" || task.status === "cancelled") && (
              <div className="mt-4 flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  onClick={handleTriggerGenerate}
                  disabled={createVideoMut.isPending}
                  className="inline-flex items-center gap-2 rounded-full bg-ink px-4 py-2 text-sm font-semibold text-white transition hover:bg-ink/90 disabled:opacity-50"
                >
                  {createVideoMut.isPending ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Play className="h-4 w-4" />
                  )}
                  重新生成视频
                </button>
                {createVideoMut.isError && (
                  <span className="text-xs text-rose-600">
                    {(createVideoMut.error as Error)?.message ?? "提交生成任务失败"}
                  </span>
                )}
              </div>
            )}
          </Panel>

          {/* Pipeline Stages */}
          <Panel title="流水线阶段">
            <div className="space-y-1">
              {PIPELINE_STAGES.map((stage, idx) => {
                const status = getStageStatus(
                  task.progress,
                  task.status,
                  stage.range
                );
                return (
                  <div
                    key={stage.key}
                    className="flex items-center gap-3 rounded-[16px] px-3 py-2.5 transition hover:bg-shell"
                  >
                    {getStageIcon(status)}
                    <div className="flex-1">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-medium text-slate-400">
                          {idx + 1}
                        </span>
                        <span className="text-sm font-medium text-ink">
                          {stage.label}
                        </span>
                      </div>
                    </div>
                    <span className="text-xs text-slate-400">
                      {status === "completed"
                        ? "已完成"
                        : status === "running"
                        ? "进行中"
                        : status === "failed"
                        ? "失败"
                        : "等待中"}
                    </span>
                  </div>
                );
              })}
            </div>
          </Panel>

          {/* Segments (if available in result) */}
          {parsed?.segments && parsed.segments.length > 0 && (
            <Panel
              title="分段内容"
              description={`共 ${parsed.segments.length} 个片段`}
            >
              <div className="space-y-3">
                {parsed.segments.map((seg, idx) => {
                  const narrationText = seg.text || seg.voiceover;
                  const visualText = seg.prompt || seg.visual;
                  return (
                    <div
                      key={idx}
                      className="rounded-[16px] border border-slate-100 p-3"
                    >
                      <div className="flex items-start gap-2">
                        <span className="mt-0.5 inline-flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full bg-accent/10 text-xs font-medium text-accent">
                          {idx + 1}
                        </span>
                        <div className="min-w-0 flex-1">
                          {narrationText && (
                            <p className="text-sm leading-6 text-slate-700">
                              {narrationText}
                            </p>
                          )}
                          {visualText && (
                            <p className="mt-1 text-xs leading-5 text-slate-400">
                              {seg.prompt ? `Prompt: ${seg.prompt}` : `画面描述: ${seg.visual}`}
                            </p>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            </Panel>
          )}

          {/* Output path */}
          {outputPath && (
            <Panel title="输出文件">
              <div className="rounded-[16px] bg-shell p-3">
                <p className="break-all text-sm font-mono text-slate-600">
                  {outputPath}
                </p>
              </div>
            </Panel>
          )}

          {/* Error display */}
          {task.error && (
            <Panel title="错误信息">
              <div className="rounded-[16px] bg-rose-50 p-4">
                <pre className="whitespace-pre-wrap text-xs leading-5 text-rose-700">
                  {task.error}
                </pre>
              </div>
            </Panel>
          )}
        </div>

        {/* ---- Right Column ---- */}
        <div className="space-y-5">
          {/* Active task progress */}
          {(task.status === "running" || task.status === "pending") && (
            <Panel title="实时进度">
              <div className="space-y-3">
                <div className="flex items-center gap-2">
                  <Loader2 className="h-4 w-4 animate-spin text-accent" />
                  <span className="text-sm font-medium text-ink">
                    {task.progress_msg || "处理中..."}
                  </span>
                </div>
                <div className="h-2 rounded-full bg-slate-100">
                  <div
                    className="h-2 rounded-full bg-accent transition-all"
                    style={{
                      width: `${Math.round(task.progress * 100)}%`,
                    }}
                  />
                </div>
                <p className="text-xs text-slate-500">
                  {Math.round(task.progress * 100)}% 完成
                </p>
              </div>
            </Panel>
          )}

          {/* Project info */}
          <Panel title="项目信息">
            <div className="space-y-3">
              <div className="flex items-center gap-3 rounded-[16px] bg-shell p-3">
                <Film className="h-4 w-4 text-accent" />
                <div>
                  <p className="text-xs text-slate-500">模式</p>
                  <p className="text-sm font-medium text-ink">
                    {getMode(task)}
                  </p>
                </div>
              </div>

              {task.params?.input_file && (
                <div className="flex items-center gap-3 rounded-[16px] bg-shell p-3">
                  <FileText className="h-4 w-4 text-accent" />
                  <div className="min-w-0">
                    <p className="text-xs text-slate-500">输入文件</p>
                    <p className="truncate text-sm font-medium text-ink">
                      {String(task.params.input_file)}
                    </p>
                  </div>
                </div>
              )}

              {task.params?.target_duration && (
                <div className="flex items-center gap-3 rounded-[16px] bg-shell p-3">
                  <Clock className="h-4 w-4 text-accent" />
                  <div>
                    <p className="text-xs text-slate-500">目标时长</p>
                    <p className="text-sm font-medium text-ink">
                      {task.params.target_duration} 秒
                    </p>
                  </div>
                </div>
              )}

              {task.params?.budget && (
                <div className="flex items-center gap-3 rounded-[16px] bg-shell p-3">
                  <Monitor className="h-4 w-4 text-accent" />
                  <div>
                    <p className="text-xs text-slate-500">预算</p>
                    <p className="text-sm font-medium text-ink">
                      {task.params.budget === "low"
                        ? "低"
                        : task.params.budget === "medium"
                        ? "中"
                        : "高"}
                    </p>
                  </div>
                </div>
              )}

              <div className="space-y-2 pt-2 text-xs text-slate-500">
                <p>创建时间：{formatTime(task.created_at)}</p>
                {task.started_at && (
                  <p>开始时间：{formatTime(task.started_at)}</p>
                )}
                {task.finished_at && (
                  <p>完成时间：{formatTime(task.finished_at)}</p>
                )}
              </div>
            </div>
          </Panel>

          {/* Director concept (if available) */}
          {parsed?.concept && (
            <Panel title="导演方案">
              <div className="space-y-2 text-sm">
                {parsed.concept.title && (
                  <div>
                    <p className="text-xs text-slate-500">标题</p>
                    <p className="font-medium text-ink">
                      {parsed.concept.title}
                    </p>
                  </div>
                )}
                {parsed.concept.visual_style && (
                  <div>
                    <p className="text-xs text-slate-500">视觉风格</p>
                    <p className="text-slate-700">
                      {parsed.concept.visual_style}
                    </p>
                  </div>
                )}
              </div>
            </Panel>
          )}
        </div>
      </div>
    </>
  );
}
