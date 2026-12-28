"use client";

import { useState, use, useEffect, useRef } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowLeft,
  Play,
  Eye,
  Download,
  RefreshCw,
  Loader2,
  Presentation,
  Palette,
  Layers,
  ExternalLink,
  Edit3,
  Save,
  X,
  Trash2,
  Plus,
  Image as ImageIcon,
  Sparkles,
  ShieldCheck,
  ShieldAlert,
  CheckCircle2,
  AlertCircle,
} from "lucide-react";
import { PageHeader } from "@/components/layout/page-header";
import { Panel } from "@/components/ui/panel";
import { StatusBadge } from "@/components/ui/status-badge";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";
import { formatTaskStatusLabel } from "@/lib/labels";
import { usePPT, useTask, useContinuePPT, useRenderPPT, useExportPPT } from "@/lib/hooks";

/* ------------------------------------------------------------------ */
/*  Local types                                                       */
/* ------------------------------------------------------------------ */

type OutlineItem = {
  page_number?: number;
  slide_number?: number;
  title?: string;
  subtitle?: string;
  purpose?: string;
  layout?: string;
  needs_image?: boolean;
  bullets?: string[];
  key_points?: string[];
  bullet_points?: string[];
  image_strategy?: string;
};

type QualityReport = Record<string, unknown>;

type LayoutQcSlideIssue = {
  slideNumber: number;
  title?: string;
  score?: number;
  issues: string[];
  suggestions: string[];
};

type LayoutQcReport = {
  overallScore: number;
  passed: boolean;
  usedDecisionGate: boolean;
  summary: string;
  problemSlides: LayoutQcSlideIssue[];
  topLevelIssues: string[];
  topLevelSuggestions: string[];
};

function toStringList(val: unknown): string[] {
  if (!val) return [];
  if (typeof val === "string") return val.trim() ? [val.trim()] : [];
  if (Array.isArray(val)) {
    const out: string[] = [];
    for (const item of val) {
      if (typeof item === "string" && item.trim()) {
        out.push(item.trim());
      } else if (item && typeof item === "object") {
        const obj = item as Record<string, unknown>;
        const text = String(
          obj.message ?? obj.reason ?? obj.issue ?? obj.description ?? ""
        ).trim();
        if (text) out.push(text);
      }
    }
    return out;
  }
  return [];
}

function normalizeLayoutQcReport(raw: unknown): LayoutQcReport {
  const root = (raw && typeof raw === "object" ? raw : {}) as Record<
    string,
    unknown
  >;
  const data = (
    root.qc_report && typeof root.qc_report === "object"
      ? root.qc_report
      : root.report && typeof root.report === "object"
        ? root.report
        : root
  ) as Record<string, unknown>;

  const overallScore =
    typeof data.overall_score === "number"
      ? data.overall_score
      : typeof data.score === "number"
        ? data.score
        : 0;

  const usedDecisionGate = Boolean(
    data.used_d1_vision ??
      root.used_d1_vision ??
      data.used_decision_gate ??
      data.decision_gate_used ??
      data.visual_review_enabled ??
      data.d1_enabled ??
      root.used_decision_gate ??
      root.decision_gate_used ??
      (typeof data.reviewer_model === "string" &&
        data.reviewer_model.toLowerCase().includes("d1"))
  );

  const rawSlides = (data.slide_reports ??
    data.problem_slides ??
    data.page_reports ??
    data.slides ??
    []) as unknown[];

  const problemSlides: LayoutQcSlideIssue[] = [];
  if (Array.isArray(rawSlides)) {
    rawSlides.forEach((entry, idx) => {
      if (!entry || typeof entry !== "object") return;
      const s = entry as Record<string, unknown>;
      const visualObj =
        s.visual && typeof s.visual === "object"
          ? (s.visual as Record<string, unknown>)
          : null;
      const slideNumber = Number(
        s.slide_number ?? s.page_number ?? s.page ?? idx + 1
      );
      const issues = Array.from(
        new Set([
          ...toStringList(s.issues),
          ...toStringList(s.text_issues),
          ...toStringList(s.reason),
          ...toStringList(s.problems),
          ...toStringList(visualObj?.feedback),
        ])
      );
      const suggestions = Array.from(
        new Set([
          ...toStringList(s.suggestions),
          ...toStringList(s.suggestion),
          ...toStringList(s.fix),
          ...toStringList(s.rewrite_suggestion),
          ...toStringList(visualObj?.suggestions),
        ])
      );
      const slidePassed =
        typeof s.passed === "boolean" ? s.passed : issues.length === 0;
      if (issues.length > 0 || suggestions.length > 0 || !slidePassed) {
        problemSlides.push({
          slideNumber: Number.isFinite(slideNumber) ? slideNumber : idx + 1,
          title: typeof s.title === "string" ? s.title : undefined,
          score: typeof s.score === "number" ? s.score : undefined,
          issues:
            issues.length > 0
              ? issues
              : ["检测到页面排版密度或信息留白需要优化"],
          suggestions,
        });
      }
    });
  }

  const textQcObj =
    data.text_qc && typeof data.text_qc === "object"
      ? (data.text_qc as Record<string, unknown>)
      : null;

  const topLevelIssues = Array.from(
    new Set([
      ...toStringList(data.issues),
      ...toStringList(textQcObj?.issues),
    ])
  );
  const topLevelSuggestions = Array.from(
    new Set([
      ...toStringList(data.suggestions),
      ...toStringList(textQcObj?.suggestions),
    ])
  );

  const passed =
    typeof data.passed === "boolean"
      ? data.passed
      : problemSlides.length === 0 &&
        topLevelIssues.length === 0 &&
        overallScore >= 7.5;

  const summary =
    typeof data.summary === "string" && data.summary.trim()
      ? data.summary.trim()
      : passed
        ? "全部幻灯片通过排版留白与反 AI 空话审查，信息密度均衡。"
        : `检测到 ${Math.max(problemSlides.length, topLevelIssues.length)} 处排版或表达问题，建议按下方建议精简优化。`;

  return {
    overallScore,
    passed,
    usedDecisionGate,
    summary,
    problemSlides,
    topLevelIssues,
    topLevelSuggestions,
  };
}

function formatQcScore(score: number): string {
  return Number.isInteger(score) ? String(score) : score.toFixed(1);
}

type PPTProject = {
  id: string;
  name: string;
  status: string;
  source_type?: string | null;
  source?: string | null;
  novel_id?: string | null;
  theme?: string | null;
  audience?: string | null;
  outline?: OutlineItem[] | null;
  slides?: OutlineItem[] | null;
  quality_report?: QualityReport | null;
  output_html?: string;
  output_pptx?: string;
  pptx_url?: string | null;
  total_pages?: number;
  attached_stills?: Record<string, string>;
  visual_assets_count?: number;
  files?: { name: string; path: string; size: number }[];
};

/* ------------------------------------------------------------------ */
/*  Helpers                                                           */
/* ------------------------------------------------------------------ */

function formatTime(iso: string | null | undefined): string {
  if (!iso) return "--";
  try {
    return new Date(iso).toLocaleString("zh-CN");
  } catch {
    return iso;
  }
}

function getThemeLabel(theme?: string): string {
  const labels: Record<string, string> = {
    modern: "现代",
    classic: "经典",
    minimal: "简约",
    vibrant: "活力",
    business: "商务",
    creative: "创意",
    tech: "科技",
    education: "教育",
  };
  return labels[theme ?? ""] ?? theme ?? "默认";
}

const LAYOUT_OPTIONS = [
  "title_slide",
  "title_hero",
  "section_header",
  "content",
  "kpi_overview",
  "two_column",
  "two_column_cards",
  "three_columns",
  "image_full",
  "comparison",
  "timeline",
  "chart",
  "quote",
  "showcase_quote",
  "closing",
];

const THEME_OPTIONS = [
  { value: "modern", label: "现代" },
  { value: "classic", label: "经典" },
  { value: "minimal", label: "简约" },
  { value: "vibrant", label: "活力" },
  { value: "business", label: "商务" },
  { value: "creative", label: "创意" },
  { value: "tech", label: "科技" },
  { value: "education", label: "教育" },
];

/* ------------------------------------------------------------------ */
/*  Page component                                                    */
/* ------------------------------------------------------------------ */

export default function PptDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const router = useRouter();
  const { data: project, isLoading, error, refetch } = usePPT(id);

  // Outline editing state
  const [isEditing, setIsEditing] = useState(false);
  const [editedOutline, setEditedOutline] = useState<OutlineItem[]>([]);
  const [generateImages, setGenerateImages] = useState(true);
  const [selectedTheme, setSelectedTheme] = useState("modern");

  // Task tracking
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const { data: activeTask } = useTask(activeTaskId);

  // Layout QC state (System One + d1-2B)
  const [qcLoading, setQcLoading] = useState(false);
  const [layoutQcReport, setLayoutQcReport] = useState<LayoutQcReport | null>(
    null
  );
  const [layoutQcError, setLayoutQcError] = useState<string | null>(null);
  const [qcPanelOpen, setQcPanelOpen] = useState(false);
  const qcAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    qcAbortRef.current?.abort();
    qcAbortRef.current = null;
    setLayoutQcReport(null);
    setLayoutQcError(null);
    setQcPanelOpen(false);
    setQcLoading(false);
    return () => {
      qcAbortRef.current?.abort();
      qcAbortRef.current = null;
    };
  }, [id]);

  // Mutations
  const continueMutation = useContinuePPT(id);
  const renderMutation = useRenderPPT(id);
  const exportMutation = useExportPPT(id);

  const startEditing = () => {
    if (project?.outline) {
      setEditedOutline(JSON.parse(JSON.stringify(project.outline)));
    }
    setIsEditing(true);
  };

  const cancelEditing = () => {
    setIsEditing(false);
    setEditedOutline([]);
  };

  const updateOutlineItem = (
    index: number,
    field: keyof OutlineItem,
    value: any
  ) => {
    setEditedOutline((prev) => {
      const updated = [...prev];
      updated[index] = { ...updated[index], [field]: value };
      return updated;
    });
  };

  const deleteOutlineItem = (index: number) => {
    setEditedOutline((prev) => {
      const updated = prev.filter((_, i) => i !== index);
      // Re-number pages
      return updated.map((item, i) => ({ ...item, page_number: i + 1 }));
    });
  };

  const addOutlineItem = () => {
    setEditedOutline((prev) => [
      ...prev,
      {
        page_number: prev.length + 1,
        title: "新页面",
        purpose: "",
        layout: "content",
        needs_image: false,
        bullet_points: [],
      },
    ]);
  };

  const handleContinueGenerate = async () => {
    try {
      const outlineToUse = isEditing ? editedOutline : project?.outline ?? [];
      const result = await continueMutation.mutateAsync({
        edited_outline: { slides: outlineToUse },
        generate_images: generateImages,
        theme: selectedTheme,
      });
      setActiveTaskId(result.task_id);
      setIsEditing(false);
    } catch {
      // Error handled by React Query
    }
  };

  const handleRender = async () => {
    try {
      const result = await renderMutation.mutateAsync({ theme: selectedTheme });
      setActiveTaskId(result.task_id);
    } catch {
      // Error handled by React Query
    }
  };

  const handleExport = async () => {
    try {
      const result = await exportMutation.mutateAsync();
      setActiveTaskId(result.task_id);
    } catch {
      // Error handled by React Query
    }
  };

  const handleRunLayoutQc = async () => {
    qcAbortRef.current?.abort();
    const controller = new AbortController();
    qcAbortRef.current = controller;

    setQcLoading(true);
    setLayoutQcError(null);
    setQcPanelOpen(true);
    try {
      const res = await fetch(
        `${API_BASE}/api/ppt/${encodeURIComponent(id)}/layout-qc`,
        {
          method: "POST",
          signal: controller.signal,
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({ use_decision_gate: true }),
        }
      );
      if (!res.ok) {
        let msg = `质检请求失败 (HTTP ${res.status})`;
        try {
          const errBody = await res.json();
          if (typeof errBody?.detail === "string") msg = errBody.detail;
          else if (typeof errBody?.message === "string") msg = errBody.message;
        } catch {
          // ignore
        }
        throw new Error(msg);
      }
      const json = await res.json();
      if (!controller.signal.aborted && qcAbortRef.current === controller) {
        setLayoutQcReport(normalizeLayoutQcReport(json));
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (qcAbortRef.current === controller) {
        setLayoutQcError(
          e instanceof Error ? e.message : "执行 d1-2B 排版质检失败"
        );
      }
    } finally {
      if (qcAbortRef.current === controller) {
        qcAbortRef.current = null;
        setQcLoading(false);
      }
    }
  };

  if (isLoading && !project) {
    return (
      <>
        <PageHeader
          eyebrow="PPT 项目"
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

  if (error || !project) {
    return (
      <>
        <PageHeader
          eyebrow="PPT 项目"
          title="加载失败"
          description={
            error instanceof Error ? error.message : "未知错误"
          }
          action={
            <Link
              href="/ppt"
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

  const ppt = project as PPTProject;
  const outline = ppt.outline;
  const displaySlides: OutlineItem[] =
    Array.isArray(ppt.outline) && ppt.outline.length > 0
      ? ppt.outline
      : Array.isArray(ppt.slides) && ppt.slides.length > 0
        ? ppt.slides
        : [];
  const totalPages =
    ppt.total_pages ?? ppt.slides?.length ?? ppt.outline?.length ?? 0;
  const qualityReport = ppt.quality_report;
  const normalizedQualityReport = qualityReport
    ? normalizeLayoutQcReport(qualityReport)
    : null;
  const hasEditableOutline = Array.isArray(outline) && outline.length > 0;
  const hasDisplaySlides = displaySlides.length > 0;
  const isOutlineReady = ppt.status === "outline_ready";
  const isCompleted = ppt.status === "completed";
  const isIpDeck =
    ppt.source_type === "novel_ip_deck" ||
    ppt.source === "novel_ip_deck" ||
    Boolean(ppt.novel_id);
  const hasHtml = !!ppt.output_html;
  const htmlPreviewUrl = ppt.output_html
    ? /^https?:\/\//i.test(ppt.output_html)
      ? ppt.output_html
      : ppt.output_html.startsWith("/api/")
        ? `${API_BASE}${ppt.output_html}`
        : `${API_BASE}/api/ppt/${encodeURIComponent(id)}/preview`
    : `${API_BASE}/api/ppt/${encodeURIComponent(id)}/preview`;
  const hasPptx = Boolean(ppt.pptx_url || ppt.output_pptx);
  const rawPptxUrl =
    ppt.pptx_url || `/api/ppt/${encodeURIComponent(id)}/download`;
  const downloadPptxUrl = /^https?:\/\//i.test(rawPptxUrl)
    ? rawPptxUrl
    : `${API_BASE}${rawPptxUrl}`;
  const localizedStatus = formatTaskStatusLabel(
    ppt.status === "unknown" ? "draft" : ppt.status
  );
  const headerDescription = [
    `状态: ${localizedStatus}`,
    totalPages > 0 ? `${totalPages} 页` : null,
    (ppt.visual_assets_count ?? 0) > 0
      ? `已嵌入 ${ppt.visual_assets_count} 张原画剧照`
      : null,
  ]
    .filter(Boolean)
    .join(" | ");

  // Active task status
  const isTaskRunning =
    activeTask?.status === "pending" || activeTask?.status === "running";
  const isTaskCompleted = activeTask?.status === "completed";
  const isTaskFailed = activeTask?.status === "failed";

  return (
    <>
      <PageHeader
        eyebrow="PPT 项目"
        title={ppt.name}
        description={headerDescription}
        action={
          <div className="flex flex-wrap items-center gap-3">
            {hasPptx && (
              <a
                href={downloadPptxUrl}
                download={`${ppt.name || id}.pptx`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-2 rounded-full bg-emerald-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-emerald-700"
              >
                <Download className="h-4 w-4" />
                下载 .pptx
              </a>
            )}
            <button
              type="button"
              onClick={handleRunLayoutQc}
              disabled={qcLoading}
              className="inline-flex items-center gap-2 rounded-full bg-accent px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-accent/90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {qcLoading ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Sparkles className="h-4 w-4" />
              )}
              {qcLoading ? "正在质检..." : "✨ d1-2B 排版质检"}
            </button>
            <button
              type="button"
              onClick={() => refetch()}
              className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2.5 text-sm font-medium text-slate-700 transition hover:bg-shell"
            >
              <RefreshCw className="h-4 w-4" />
              刷新
            </button>
            <Link
              href="/ppt"
              className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2.5 text-sm font-medium text-slate-700 transition hover:bg-shell"
            >
              <ArrowLeft className="h-4 w-4" />
              返回列表
            </Link>
          </div>
        }
      />

      {/* System One Layout & Anti-Fluff QC Report Card */}
      {qcPanelOpen && (
        <div className="px-6 pt-6 md:px-8">
          <div className="rounded-[22px] border border-slate-200 bg-white p-5 shadow-sm">
            <div className="flex items-start justify-between gap-4 border-b border-slate-100 pb-3.5">
              <div className="flex min-w-0 items-center gap-2.5">
                <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-accent/10 text-accent">
                  {layoutQcReport && !layoutQcReport.passed ? (
                    <ShieldAlert className="h-4 w-4 text-amber-600" />
                  ) : (
                    <ShieldCheck className="h-4 w-4" />
                  )}
                </span>
                <div className="min-w-0">
                  <h2 className="text-base font-semibold text-ink">
                    System One 排版与反 AI 空话质检报告
                  </h2>
                  <p className="text-xs text-slate-500">
                    检查每页信息溢出、字数超标、AI 空话堆砌与留白失衡
                  </p>
                </div>
              </div>

              <button
                type="button"
                onClick={() => setQcPanelOpen(false)}
                className="rounded-lg border border-slate-200 p-1.5 text-slate-500 transition hover:bg-shell hover:text-ink"
                title="关闭质检报告"
                aria-label="关闭质检报告"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {qcLoading && (
              <div className="flex items-center gap-3 py-6 text-sm text-slate-500">
                <Loader2 className="h-4 w-4 animate-spin text-accent" />
                <span>正在调用 System One 规则引擎与 d1-2B 视觉门控审查排版质量...</span>
              </div>
            )}

            {!qcLoading && layoutQcError && (
              <div className="mt-4 flex items-start gap-2.5 rounded-[16px] border border-rose-200 bg-rose-50 p-4 text-xs text-rose-700">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <div className="flex-1 leading-relaxed">{layoutQcError}</div>
              </div>
            )}

            {!qcLoading && layoutQcReport && (
              <div className="mt-4 space-y-4">
                {/* Score + d1-2B Badge + Summary */}
                <div className="flex flex-wrap items-center justify-between gap-4 rounded-[16px] bg-shell/70 p-4">
                  <div className="flex flex-wrap items-center gap-4">
                    <div className="flex items-baseline gap-1">
                      <span
                        className={`text-3xl font-bold tracking-tight ${
                          layoutQcReport.passed
                            ? "text-emerald-700"
                            : layoutQcReport.overallScore >= 6
                              ? "text-amber-700"
                              : "text-rose-700"
                        }`}
                      >
                        {formatQcScore(layoutQcReport.overallScore)}
                      </span>
                      <span className="text-sm font-medium text-slate-400">
                        / 10
                      </span>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-semibold ring-1 ${
                          layoutQcReport.passed
                            ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                            : "bg-amber-50 text-amber-800 ring-amber-200"
                        }`}
                      >
                        {layoutQcReport.passed ? (
                          <CheckCircle2 className="h-3.5 w-3.5" />
                        ) : (
                          <ShieldAlert className="h-3.5 w-3.5" />
                        )}
                        {layoutQcReport.passed ? "质检通过" : "存在待优化页面"}
                      </span>

                      <span
                        className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-semibold ring-1 ${
                          layoutQcReport.usedDecisionGate
                            ? "bg-accent/10 text-accent ring-accent/25"
                            : "bg-slate-100 text-slate-600 ring-slate-200"
                        }`}
                      >
                        <Sparkles className="h-3.5 w-3.5" />
                        {layoutQcReport.usedDecisionGate
                          ? "d1-2B 视觉审查已启用"
                          : "规则引擎快速审查"}
                      </span>
                    </div>
                  </div>
                </div>

                <p className="text-sm leading-relaxed text-slate-700">
                  {layoutQcReport.summary}
                </p>

                {/* All Passed Green Callout */}
                {layoutQcReport.problemSlides.length === 0 &&
                layoutQcReport.topLevelIssues.length === 0 ? (
                  <div className="flex items-center gap-2.5 rounded-[16px] border border-emerald-200 bg-emerald-50/80 px-4 py-3 text-sm font-medium text-emerald-800">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                    <span>
                      全部页面均通过排版溢出、字数密度与反 AI 空话质检，可直接用于演示交付。
                    </span>
                  </div>
                ) : (
                  <div className="space-y-3">
                    {/* Slide-by-slide problem list */}
                    {layoutQcReport.problemSlides.length > 0 && (
                      <div className="space-y-2.5">
                        <p className="text-xs font-semibold text-slate-500">
                          问题页明细 ({layoutQcReport.problemSlides.length} 页)
                        </p>
                        {layoutQcReport.problemSlides.map((item, idx) => (
                          <div
                            key={`${item.slideNumber}-${idx}`}
                            className="rounded-[16px] border border-amber-200/80 bg-amber-50/40 p-3.5"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-2">
                                <span className="inline-flex rounded-lg bg-ink px-2 py-0.5 font-mono text-xs font-semibold text-white">
                                  第 {item.slideNumber} 页
                                </span>
                                {item.title && (
                                  <span className="text-sm font-semibold text-ink">
                                    {item.title}
                                  </span>
                                )}
                              </div>
                              {typeof item.score === "number" && (
                                <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-semibold text-amber-800">
                                  {formatQcScore(item.score)}/10
                                </span>
                              )}
                            </div>

                            {item.issues.length > 0 && (
                              <div className="mt-2">
                                <p className="text-[11px] font-semibold text-amber-900">
                                  问题原因
                                </p>
                                <ul className="mt-1 list-disc space-y-1 pl-4 text-xs leading-relaxed text-amber-950/90">
                                  {item.issues.map((reason, rIdx) => (
                                    <li key={rIdx}>{reason}</li>
                                  ))}
                                </ul>
                              </div>
                            )}

                            {item.suggestions.length > 0 && (
                              <div className="mt-2 rounded-xl bg-white/80 px-3 py-2">
                                <p className="text-[11px] font-semibold text-accent">
                                  精简与优化建议
                                </p>
                                <ul className="mt-1 list-disc space-y-1 pl-4 text-xs leading-relaxed text-slate-700">
                                  {item.suggestions.map((sug, sIdx) => (
                                    <li key={sIdx}>{sug}</li>
                                  ))}
                                </ul>
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}

                    {/* Top-level fallback issues/suggestions if no slide_reports */}
                    {layoutQcReport.problemSlides.length === 0 &&
                      layoutQcReport.topLevelIssues.length > 0 && (
                        <div className="rounded-[16px] border border-amber-200/80 bg-amber-50/40 p-3.5 text-xs text-amber-950">
                          <p className="font-semibold text-amber-900">
                            检测到以下排版问题
                          </p>
                          <ul className="mt-1.5 list-disc space-y-1 pl-4 leading-relaxed">
                            {layoutQcReport.topLevelIssues.map((iss, idx) => (
                              <li key={idx}>{iss}</li>
                            ))}
                          </ul>
                          {layoutQcReport.topLevelSuggestions.length > 0 && (
                            <div className="mt-2.5 rounded-xl bg-white/80 px-3 py-2 text-slate-700">
                              <p className="font-semibold text-accent">
                                精简建议
                              </p>
                              <ul className="mt-1 list-disc space-y-1 pl-4 leading-relaxed">
                                {layoutQcReport.topLevelSuggestions.map(
                                  (sug, idx) => (
                                    <li key={idx}>{sug}</li>
                                  )
                                )}
                              </ul>
                            </div>
                          )}
                        </div>
                      )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      <div className="grid gap-5 px-6 py-6 md:px-8 xl:grid-cols-[minmax(0,1.45fr)_360px]">
        {/* ---- Left Column ---- */}
        <div className="space-y-5">
          {/* Status + Actions */}
          <Panel title="项目状态">
            <div className="flex flex-wrap items-center gap-3">
              <StatusBadge status={ppt.status} />
              <span className="text-sm text-slate-500">
                {ppt.status === "outline_ready"
                  ? "大纲已就绪，可编辑后生成完整 PPT"
                  : ppt.status === "completed"
                    ? "生成完成"
                    : localizedStatus}
              </span>
              {(ppt.visual_assets_count ?? 0) > 0 && (
                <span className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-3 py-1 text-xs font-semibold text-indigo-700 ring-1 ring-indigo-200">
                  <ImageIcon className="h-3.5 w-3.5" />
                  已嵌入 {ppt.visual_assets_count} 张原画剧照
                </span>
              )}
            </div>

            {/* Action buttons */}
            <div className="mt-4 flex flex-wrap gap-3">
              {isOutlineReady && !isEditing && (
                <>
                  <button
                    type="button"
                    onClick={startEditing}
                    className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 transition hover:bg-shell"
                  >
                    <Edit3 className="h-4 w-4" />
                    编辑大纲
                  </button>
                  <button
                    type="button"
                    onClick={handleContinueGenerate}
                    disabled={continueMutation.isPending}
                    className="inline-flex items-center gap-2 rounded-full bg-ink px-4 py-2 text-sm font-semibold text-white transition hover:bg-ink/90 disabled:opacity-50"
                  >
                    {continueMutation.isPending ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Play className="h-4 w-4" />
                    )}
                    直接生成 PPT
                  </button>
                </>
              )}

              {isCompleted && (
                <>
                  {hasPptx && (
                    <a
                      href={downloadPptxUrl}
                      download={`${ppt.name || id}.pptx`}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-2 rounded-full bg-emerald-600 px-4 py-2 text-sm font-semibold text-white shadow-sm transition hover:bg-emerald-700"
                    >
                      <Download className="h-4 w-4" />
                      下载 .pptx
                    </a>
                  )}
                  {!hasHtml && !(isIpDeck && hasPptx) && (
                    <button
                      type="button"
                      onClick={handleRender}
                      disabled={renderMutation.isPending}
                      className="inline-flex items-center gap-2 rounded-full bg-accent px-4 py-2 text-sm font-semibold text-white transition hover:bg-accent/90 disabled:opacity-50"
                    >
                      {renderMutation.isPending ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Eye className="h-4 w-4" />
                      )}
                      渲染预览
                    </button>
                  )}
                  {hasHtml && !hasPptx && (
                    <button
                      type="button"
                      onClick={handleExport}
                      disabled={exportMutation.isPending}
                      className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 transition hover:bg-shell disabled:opacity-50"
                    >
                      {exportMutation.isPending ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Download className="h-4 w-4" />
                      )}
                      导出 PPTX
                    </button>
                  )}
                  {hasEditableOutline && !isEditing && (
                    <button
                      type="button"
                      onClick={startEditing}
                      className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 transition hover:bg-shell"
                    >
                      <Edit3 className="h-4 w-4" />
                      编辑大纲
                    </button>
                  )}
                </>
              )}
            </div>
          </Panel>

          {/* Active task progress */}
          {isTaskRunning && activeTask && (
            <Panel title="任务进度">
              <div className="space-y-3">
                <div className="flex items-center gap-2">
                  <Loader2 className="h-4 w-4 animate-spin text-accent" />
                  <span className="text-sm font-medium text-ink">
                    {activeTask.progress_msg || "处理中..."}
                  </span>
                </div>
                <div className="h-2 rounded-full bg-slate-100">
                  <div
                    className="h-2 rounded-full bg-accent transition-all"
                    style={{
                      width: `${Math.round(activeTask.progress * 100)}%`,
                    }}
                  />
                </div>
                <p className="text-xs text-slate-500">
                  {Math.round(activeTask.progress * 100)}% 完成
                </p>
              </div>
            </Panel>
          )}

          {isTaskCompleted && (
            <Panel title="任务完成">
              <div className="flex items-center gap-2 text-sm text-emerald-600">
                <span>任务已完成，点击刷新查看最新结果。</span>
                <button
                  type="button"
                  onClick={() => {
                    setActiveTaskId(null);
                    refetch();
                  }}
                  className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-3 py-1 text-xs font-medium text-emerald-700 hover:bg-emerald-100"
                >
                  <RefreshCw className="h-3 w-3" />
                  刷新
                </button>
              </div>
            </Panel>
          )}

          {isTaskFailed && activeTask && (
            <Panel title="任务失败">
              <div className="rounded-[16px] bg-rose-50 p-4">
                <pre className="whitespace-pre-wrap text-xs leading-5 text-rose-700">
                  {activeTask.error || "未知错误"}
                </pre>
              </div>
            </Panel>
          )}

          {/* Outline editor */}
          {isEditing && (
            <Panel
              title="编辑大纲"
              description="编辑后点击「确认并生成 PPT」"
            >
              <div className="space-y-4">
                {/* Generation options */}
                <div className="flex flex-wrap items-center gap-4 rounded-[16px] bg-shell p-4">
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-500">
                      主题风格
                    </label>
                    <select
                      value={selectedTheme}
                      onChange={(e) => setSelectedTheme(e.target.value)}
                      className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm"
                    >
                      {THEME_OPTIONS.map((t) => (
                        <option key={t.value} value={t.value}>
                          {t.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={generateImages}
                      onChange={(e) => setGenerateImages(e.target.checked)}
                      className="rounded accent-accent"
                    />
                    <ImageIcon className="h-4 w-4 text-slate-400" />
                    生成 AI 配图
                  </label>
                </div>

                {/* Slide items */}
                <div className="space-y-3">
                  {editedOutline.map((item, idx) => (
                    <div
                      key={idx}
                      className="rounded-[16px] border border-slate-200 p-4"
                    >
                      <div className="mb-3 flex items-center justify-between">
                        <span className="inline-flex h-6 w-6 items-center justify-center rounded-full bg-accent/10 text-xs font-semibold text-accent">
                          {item.page_number ?? idx + 1}
                        </span>
                        <button
                          type="button"
                          onClick={() => deleteOutlineItem(idx)}
                          title={`删除第 ${item.page_number ?? idx + 1} 页`}
                          aria-label={`删除第 ${item.page_number ?? idx + 1} 页`}
                          className="rounded-full p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-500"
                        >
                          <Trash2 className="h-4 w-4" />
                        </button>
                      </div>
                      <div className="grid gap-3 md:grid-cols-2">
                        <div>
                          <label className="mb-1 block text-xs font-medium text-slate-500">
                            标题
                          </label>
                          <input
                            type="text"
                            value={item.title ?? ""}
                            onChange={(e) =>
                              updateOutlineItem(idx, "title", e.target.value)
                            }
                            className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm"
                          />
                        </div>
                        <div>
                          <label className="mb-1 block text-xs font-medium text-slate-500">
                            布局
                          </label>
                          <select
                            value={item.layout ?? "content"}
                            onChange={(e) =>
                              updateOutlineItem(idx, "layout", e.target.value)
                            }
                            className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm"
                          >
                            {LAYOUT_OPTIONS.map((l) => (
                              <option key={l} value={l}>
                                {l}
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>
                      <div className="mt-3">
                        <label className="mb-1 block text-xs font-medium text-slate-500">
                          用途 / 说明
                        </label>
                        <input
                          type="text"
                          value={item.purpose ?? ""}
                          onChange={(e) =>
                            updateOutlineItem(idx, "purpose", e.target.value)
                          }
                          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm"
                        />
                      </div>
                      <div className="mt-2">
                        <label className="flex items-center gap-2 text-xs text-slate-500">
                          <input
                            type="checkbox"
                            checked={item.needs_image ?? false}
                            onChange={(e) =>
                              updateOutlineItem(
                                idx,
                                "needs_image",
                                e.target.checked
                              )
                            }
                            className="rounded accent-accent"
                          />
                          需要配图
                        </label>
                      </div>
                    </div>
                  ))}
                </div>

                {/* Add / confirm buttons */}
                <div className="flex flex-wrap gap-3">
                  <button
                    type="button"
                    onClick={addOutlineItem}
                    className="inline-flex items-center gap-2 rounded-full border border-dashed border-slate-300 px-4 py-2 text-sm font-medium text-slate-600 transition hover:bg-shell"
                  >
                    <Plus className="h-4 w-4" />
                    新增一页
                  </button>
                  <div className="flex-1" />
                  <button
                    type="button"
                    onClick={cancelEditing}
                    className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 transition hover:bg-shell"
                  >
                    <X className="h-4 w-4" />
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={handleContinueGenerate}
                    disabled={continueMutation.isPending}
                    className="inline-flex items-center gap-2 rounded-full bg-ink px-5 py-2 text-sm font-semibold text-white transition hover:bg-ink/90 disabled:opacity-50"
                  >
                    {continueMutation.isPending ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Save className="h-4 w-4" />
                    )}
                    确认并生成 PPT
                  </button>
                </div>
              </div>
            </Panel>
          )}

          {/* Outline display (when not editing) */}
          {!isEditing && hasDisplaySlides && (
            <Panel
              title="大纲结构"
              description={`共 ${displaySlides.length} 页幻灯片`}
            >
              <div className="space-y-2.5">
                {displaySlides.map((item: OutlineItem, idx: number) => {
                  const bullets =
                    item.bullets ?? item.key_points ?? item.bullet_points ?? [];
                  return (
                    <div
                      key={idx}
                      className="flex items-start gap-3 rounded-[16px] border border-slate-100 p-3.5 transition hover:bg-shell/50"
                    >
                      <span className="mt-0.5 inline-flex h-6 w-6 flex-shrink-0 items-center justify-center rounded-full bg-accent/10 text-xs font-semibold text-accent">
                        {item.page_number ?? item.slide_number ?? idx + 1}
                      </span>
                      <div className="min-w-0 flex-1">
                        <p className="text-sm font-medium text-ink">
                          {item.title ?? `第 ${idx + 1} 页`}
                        </p>
                        {item.subtitle && (
                          <p className="mt-0.5 text-xs font-medium text-slate-600">
                            {item.subtitle}
                          </p>
                        )}
                        {item.purpose && item.purpose !== item.subtitle && (
                          <p className="mt-0.5 text-xs text-slate-500">
                            {item.purpose}
                          </p>
                        )}
                        {Array.isArray(bullets) && bullets.length > 0 && (
                          <ul className="mt-2 list-disc space-y-1 pl-4 text-xs leading-relaxed text-slate-600">
                            {bullets.map((b, bIdx) => (
                              <li key={bIdx}>{b}</li>
                            ))}
                          </ul>
                        )}
                        <div className="mt-1.5 flex items-center gap-2">
                          {item.layout && (
                            <span className="inline-flex rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-500">
                              {item.layout}
                            </span>
                          )}
                          {item.needs_image && (
                            <span className="inline-flex rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-600">
                              需要图片
                            </span>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            </Panel>
          )}

          {/* HTML Preview link */}
          {hasHtml && (
            <Panel title="HTML 预览">
              <div className="rounded-[16px] bg-shell p-4">
                <div className="flex items-center justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-ink">
                      预览文件已生成
                    </p>
                    <p className="mt-1 break-all font-mono text-xs text-slate-500">
                      {ppt.output_html}
                    </p>
                  </div>
                  <a
                    href={htmlPreviewUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex shrink-0 items-center gap-2 rounded-full bg-accent px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-accent/90"
                  >
                    <ExternalLink className="h-3 w-3" />
                    打开预览
                  </a>
                </div>
              </div>
            </Panel>
          )}

          {/* Quality Report */}
          {normalizedQualityReport &&
            (normalizedQualityReport.overallScore > 0 ||
              normalizedQualityReport.problemSlides.length > 0 ||
              normalizedQualityReport.topLevelIssues.length > 0) && (
              <Panel title="质量报告">
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center gap-3">
                    <span className="text-sm text-slate-500">总分</span>
                    <span className="text-2xl font-semibold text-ink">
                      {formatQcScore(normalizedQualityReport.overallScore)}
                    </span>
                    <span className="text-sm text-slate-400">/ 10</span>
                    <span
                      className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold ring-1 ${
                        normalizedQualityReport.passed
                          ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                          : "bg-amber-50 text-amber-800 ring-amber-200"
                      }`}
                    >
                      {normalizedQualityReport.passed ? "通过" : "建议优化"}
                    </span>
                  </div>

                  {normalizedQualityReport.summary && (
                    <p className="text-xs leading-relaxed text-slate-600">
                      {normalizedQualityReport.summary}
                    </p>
                  )}

                  {normalizedQualityReport.problemSlides.length > 0 && (
                    <div className="space-y-2">
                      <p className="text-xs font-medium text-slate-500">
                        问题页明细 ({normalizedQualityReport.problemSlides.length} 页)
                      </p>
                      {normalizedQualityReport.problemSlides.map((slide, idx) => (
                        <div
                          key={`${slide.slideNumber}-${idx}`}
                          className="rounded-xl border border-amber-200/80 bg-amber-50/40 p-3 text-xs"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold text-ink">
                              第 {slide.slideNumber} 页
                              {slide.title ? ` · ${slide.title}` : ""}
                            </span>
                            {typeof slide.score === "number" && (
                              <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-800">
                                {formatQcScore(slide.score)}/10
                              </span>
                            )}
                          </div>
                          {slide.issues.length > 0 && (
                            <ul className="mt-1.5 list-disc space-y-1 pl-4 text-amber-950/90">
                              {slide.issues.map((iss, iIdx) => (
                                <li key={iIdx}>{iss}</li>
                              ))}
                            </ul>
                          )}
                          {slide.suggestions.length > 0 && (
                            <ul className="mt-1.5 list-disc space-y-1 pl-4 text-slate-700">
                              {slide.suggestions.map((sug, sIdx) => (
                                <li key={sIdx}>{sug}</li>
                              ))}
                            </ul>
                          )}
                        </div>
                      ))}
                    </div>
                  )}

                  {normalizedQualityReport.problemSlides.length === 0 &&
                    normalizedQualityReport.topLevelIssues.length > 0 && (
                      <div>
                        <p className="mb-2 text-xs font-medium text-slate-500">
                          问题
                        </p>
                        <ul className="space-y-1">
                          {normalizedQualityReport.topLevelIssues.map(
                            (issue: string, idx: number) => (
                              <li
                                key={idx}
                                className="text-sm leading-6 text-slate-600"
                              >
                                - {issue}
                              </li>
                            )
                          )}
                        </ul>
                      </div>
                    )}

                  {normalizedQualityReport.problemSlides.length === 0 &&
                    normalizedQualityReport.topLevelSuggestions.length > 0 && (
                      <div>
                        <p className="mb-2 text-xs font-medium text-slate-500">
                          改进建议
                        </p>
                        <ul className="space-y-1">
                          {normalizedQualityReport.topLevelSuggestions.map(
                            (s: string, idx: number) => (
                              <li
                                key={idx}
                                className="text-sm leading-6 text-slate-600"
                              >
                                - {s}
                              </li>
                            )
                          )}
                        </ul>
                      </div>
                    )}
                </div>
              </Panel>
            )}

          {/* Output files */}
          {hasPptx && (
            <Panel title="输出文件">
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-[16px] bg-shell p-3">
                <p className="min-w-0 flex-1 break-all font-mono text-sm text-slate-600">
                  {ppt.output_pptx || downloadPptxUrl}
                </p>
                <a
                  href={downloadPptxUrl}
                  download={`${ppt.name || id}.pptx`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-emerald-600 px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-emerald-700"
                >
                  <Download className="h-3.5 w-3.5" />
                  下载 .pptx
                </a>
              </div>
            </Panel>
          )}

          {/* Mutation errors */}
          {continueMutation.error && (
            <Panel title="错误信息">
              <div className="rounded-[16px] bg-rose-50 p-4">
                <pre className="whitespace-pre-wrap text-xs leading-5 text-rose-700">
                  {continueMutation.error instanceof Error
                    ? continueMutation.error.message
                    : "生成失败"}
                </pre>
              </div>
            </Panel>
          )}
          {renderMutation.error && (
            <Panel title="渲染错误">
              <div className="rounded-[16px] bg-rose-50 p-4">
                <pre className="whitespace-pre-wrap text-xs leading-5 text-rose-700">
                  {renderMutation.error instanceof Error
                    ? renderMutation.error.message
                    : "渲染失败"}
                </pre>
              </div>
            </Panel>
          )}
          {exportMutation.error && (
            <Panel title="导出错误">
              <div className="rounded-[16px] bg-rose-50 p-4">
                <pre className="whitespace-pre-wrap text-xs leading-5 text-rose-700">
                  {exportMutation.error instanceof Error
                    ? exportMutation.error.message
                    : "导出失败"}
                </pre>
              </div>
            </Panel>
          )}
        </div>

        {/* ---- Right Column ---- */}
        <div className="space-y-5">
          {/* Project info */}
          <Panel title="项目信息">
            <div className="space-y-3">
              <div className="flex items-center gap-3 rounded-[16px] bg-shell p-3">
                <Presentation className="h-4 w-4 text-accent" />
                <div>
                  <p className="text-xs text-slate-500">项目 ID</p>
                  <p className="break-all font-mono text-xs font-medium text-ink">
                    {ppt.id}
                  </p>
                </div>
              </div>

              {totalPages > 0 && (
                <div className="flex items-center gap-3 rounded-[16px] bg-shell p-3">
                  <Layers className="h-4 w-4 text-accent" />
                  <div>
                    <p className="text-xs text-slate-500">页数</p>
                    <p className="text-sm font-medium text-ink">
                      {totalPages} 页
                    </p>
                  </div>
                </div>
              )}
            </div>
          </Panel>

          {/* Project files */}
          {ppt.files && ppt.files.length > 0 && (
            <Panel title="项目文件">
              <div className="space-y-1">
                {ppt.files.map((file, idx) => (
                  <div
                    key={idx}
                    className="flex items-center justify-between rounded-lg p-2 text-xs hover:bg-shell"
                  >
                    <span className="truncate font-mono text-slate-600">
                      {file.path}
                    </span>
                    <span className="ml-2 whitespace-nowrap text-slate-400">
                      {file.size > 1024 * 1024
                        ? `${(file.size / 1024 / 1024).toFixed(1)} MB`
                        : file.size > 1024
                          ? `${(file.size / 1024).toFixed(1)} KB`
                          : `${file.size} B`}
                    </span>
                  </div>
                ))}
              </div>
            </Panel>
          )}
        </div>
      </div>
    </>
  );
}
