"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Presentation,
  Sparkles,
  Download,
  ExternalLink,
  X,
  Loader2,
  AlertCircle,
  CheckCircle2,
  ShieldCheck,
  ShieldAlert,
  Users,
  Palette,
  Layers,
  ListChecks,
  Image as ImageIcon,
} from "lucide-react";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";
import { useBodyScrollLock, useTopModalEscape } from "@/lib/modal-stack";

export interface IpDeckDrawerProps {
  novelId: string;
  novelTitle?: string;
  open: boolean;
  onClose: () => void;
}

export interface IpDeckTextIssue {
  rule?: string;
  severity?: string;
  message?: string;
  reason?: string;
  issue?: string;
  description?: string;
}

export interface IpDeckSlideVisualQc {
  score?: number;
  passed?: boolean;
  feedback?: string;
  suggestions?: string[];
}

export interface IpDeckSlideReport {
  slide_number: number;
  title?: string;
  score?: number;
  passed?: boolean;
  issues?: Array<string | IpDeckTextIssue>;
  text_issues?: Array<string | IpDeckTextIssue>;
  suggestions?: string[];
  visual?: IpDeckSlideVisualQc | null;
}

export interface IpDeckQcReport {
  overall_score: number;
  passed: boolean;
  summary: string;
  slide_reports?: IpDeckSlideReport[];
}

export interface IpDeckSlideItem {
  slide_number: number;
  title: string;
  subtitle?: string;
  bullets?: string[];
  bullet_points?: string[];
  layout?: string;
}

export interface IpDeckResponse {
  status: string;
  project_id: string;
  title: string;
  slide_count: number;
  pptx_url: string;
  qc_report?: IpDeckQcReport;
  slides?: IpDeckSlideItem[];
  attached_stills?: Record<string, string>;
  visual_assets_count?: number;
}

const AUDIENCE_OPTIONS = [
  {
    value: "影视制片方 / 出版编辑",
    label: "影视制片方 / 出版编辑",
    hint: "突出故事张力、角色群像、剧集/出版改编潜力",
  },
  {
    value: "网文平台责编",
    label: "网文平台责编",
    hint: "聚焦开篇钩子、爽点节奏、长线连载与留存数据",
  },
  {
    value: "投资与漫剧合作方",
    label: "投资与漫剧合作方",
    hint: "强调商业变现路径、短剧/漫剧/广播剧衍生矩阵",
  },
] as const;

const THEME_OPTIONS = [
  {
    value: "modern",
    label: "modern 现代简洁",
    swatch: "from-slate-800 via-teal-600 to-emerald-400",
  },
  {
    value: "business",
    label: "business 商务深蓝",
    swatch: "from-slate-900 via-blue-800 to-sky-500",
  },
  {
    value: "creative",
    label: "creative 创意活力",
    swatch: "from-orange-500 via-rose-500 to-amber-400",
  },
  {
    value: "tech",
    label: "tech 科技暗色",
    swatch: "from-zinc-950 via-indigo-900 to-cyan-500",
  },
] as const;

async function extractErrorDetail(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string") return body.detail;
    if (body?.detail) return JSON.stringify(body.detail);
    if (typeof body?.message === "string") return body.message;
  } catch {
    // ignore parse failure
  }
  return `请求失败 (HTTP ${res.status})`;
}

function resolveDownloadUrl(url: string): string {
  if (!url) return "";
  return /^https?:\/\//i.test(url) ? url : `${API_BASE}${url}`;
}

function formatScore(score: number): string {
  return Number.isInteger(score) ? String(score) : score.toFixed(1);
}

function collectTextMessages(val: unknown): string[] {
  if (!val) return [];
  if (typeof val === "string") {
    const trimmed = val.trim();
    return trimmed ? [trimmed] : [];
  }
  if (Array.isArray(val)) {
    const out: string[] = [];
    for (const item of val) {
      if (typeof item === "string") {
        const trimmed = item.trim();
        if (trimmed) out.push(trimmed);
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

function extractSlideHints(slideQc?: IpDeckSlideReport): string[] {
  if (!slideQc) return [];
  const rawList = [
    ...collectTextMessages(slideQc.issues),
    ...collectTextMessages(slideQc.text_issues),
    ...collectTextMessages(slideQc.visual?.feedback),
    ...collectTextMessages(slideQc.suggestions),
    ...collectTextMessages(slideQc.visual?.suggestions),
  ];
  return Array.from(new Set(rawList));
}

export function IpDeckDrawer({
  novelId,
  novelTitle,
  open,
  onClose,
}: IpDeckDrawerProps) {
  const [mounted, setMounted] = useState(false);
  const [audience, setAudience] = useState<string>(AUDIENCE_OPTIONS[0].value);
  const [theme, setTheme] = useState<string>(THEME_OPTIONS[0].value);
  const [useAssetBibleStills, setUseAssetBibleStills] = useState<boolean>(true);
  const [generating, setGenerating] = useState(false);
  const [confirmCloseWhileGenerating, setConfirmCloseWhileGenerating] = useState(false);
  const [result, setResult] = useState<IpDeckResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const onCloseRef = useRef(onClose);
  const generatingRef = useRef(generating);

  useEffect(() => {
    setMounted(true);
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    generatingRef.current = generating;
    if (!generating) {
      setConfirmCloseWhileGenerating(false);
    }
  }, [generating]);

  const handleRequestClose = useCallback(() => {
    if (generatingRef.current) {
      setConfirmCloseWhileGenerating(true);
      return;
    }
    setConfirmCloseWhileGenerating(false);
    onCloseRef.current();
  }, []);

  const handleConfirmClose = useCallback(() => {
    setConfirmCloseWhileGenerating(false);
    onCloseRef.current();
  }, []);

  useBodyScrollLock(open);
  useTopModalEscape(open, handleRequestClose);

  // AbortController cleanup on close
  useEffect(() => {
    if (!open) {
      abortRef.current?.abort();
      abortRef.current = null;
      setGenerating(false);
      setConfirmCloseWhileGenerating(false);
      return;
    }
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [open]);

  // Reset state on novel change and abort on unmount
  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setGenerating(false);
    setConfirmCloseWhileGenerating(false);
    setResult(null);
    setError(null);
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [novelId]);

  const slideReportMap = useMemo(() => {
    const map = new Map<number, IpDeckSlideReport>();
    const reports = result?.qc_report?.slide_reports ?? [];
    for (const r of reports) {
      if (typeof r.slide_number === "number") {
        map.set(r.slide_number, r);
      }
    }
    return map;
  }, [result]);

  const handleGenerate = async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setGenerating(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/ppt/from-novel`, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({
          novel_id: novelId,
          audience,
          theme,
          use_asset_bible_stills: useAssetBibleStills,
        }),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as IpDeckResponse;
      if (!controller.signal.aborted && abortRef.current === controller) {
        setResult(json);
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (abortRef.current === controller) {
        setError(e instanceof Error ? e.message : "生成 IP 路演提案 PPT 失败");
      }
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setGenerating(false);
      }
    }
  };

  if (!open || !mounted || typeof document === "undefined") return null;

  const qc = result?.qc_report;
  const qcPassed = qc ? Boolean(qc.passed) : false;
  const slides = result?.slides ?? [];

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/30 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label="小说 IP 路演提案 PPT"
      onClick={handleRequestClose}
    >
      <div
        className="flex h-full w-full max-w-3xl flex-col bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Drawer Header */}
        <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-accent/10 text-accent">
              <Presentation className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <h2 className="truncate text-base font-semibold text-ink">
                📊 小说 IP 路演提案 PPT
              </h2>
              <p className="truncate text-xs text-slate-500">
                {novelTitle ? `《${novelTitle}》` : `项目 ${novelId}`} · 1 秒级直出 10 页标准商业路演{" "}
                <code className="rounded bg-shell px-1 py-0.5 text-[11px]">.pptx</code>
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={handleRequestClose}
            className="rounded-lg border border-slate-200 p-1.5 text-slate-500 transition hover:bg-shell hover:text-ink"
            title="关闭"
            aria-label="关闭 IP 路演提案抽屉"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Inline Close Confirmation While Generating */}
        {confirmCloseWhileGenerating && generating && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-200 bg-amber-50 px-6 py-2.5 text-xs text-amber-900"
          >
            <div className="flex items-center gap-2 font-medium">
              <AlertCircle className="h-4 w-4 shrink-0 text-amber-700" />
              <span>路演 PPT 正在生成中，关闭后后台仍将继续生成，确认关闭？</span>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleConfirmClose}
                className="rounded-lg border border-amber-300 bg-white px-3 py-1 text-xs font-semibold text-amber-900 transition hover:bg-amber-100/70"
              >
                确认关闭
              </button>
              <button
                type="button"
                onClick={() => setConfirmCloseWhileGenerating(false)}
                className="rounded-lg bg-amber-600 px-3 py-1 text-xs font-semibold text-white transition hover:bg-amber-700"
              >
                继续等待
              </button>
            </div>
          </div>
        )}

        {/* Sticky Config Section */}
        <div className="border-b border-slate-200 bg-paper/50 px-6 py-4 space-y-3.5">
          {/* Audience Selection */}
          <div>
            <div className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold text-ink">
              <Users className="h-3.5 w-3.5 text-accent" />
              <span>面向受众</span>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              {AUDIENCE_OPTIONS.map((opt) => {
                const selected = audience === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    disabled={generating}
                    onClick={() => setAudience(opt.value)}
                    className={`rounded-xl border px-3 py-2 text-left transition disabled:opacity-50 ${
                      selected
                        ? "border-accent bg-accent/10 ring-1 ring-accent/30"
                        : "border-slate-200 bg-white hover:bg-shell/60"
                    }`}
                  >
                    <p
                      className={`text-xs font-semibold ${
                        selected ? "text-accent" : "text-ink"
                      }`}
                    >
                      {opt.label}
                    </p>
                    <p className="mt-0.5 line-clamp-2 text-[11px] leading-snug text-slate-500">
                      {opt.hint}
                    </p>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Theme Selection + Generate Action */}
          <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
            <div className="flex-1">
              <div className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold text-ink">
                <Palette className="h-3.5 w-3.5 text-accent" />
                <span>配色主题</span>
              </div>
              <div className="grid grid-cols-2 gap-2">
                {THEME_OPTIONS.map((t) => {
                  const selected = theme === t.value;
                  return (
                    <button
                      key={t.value}
                      type="button"
                      disabled={generating}
                      onClick={() => setTheme(t.value)}
                      className={`flex items-center gap-2 rounded-xl border px-2.5 py-2 text-left text-xs font-medium transition disabled:opacity-50 ${
                        selected
                          ? "border-accent bg-accent/10 text-accent ring-1 ring-accent/30"
                          : "border-slate-200 bg-white text-ink hover:bg-shell/60"
                      }`}
                    >
                      <span
                        className={`h-3.5 w-3.5 shrink-0 rounded-full bg-gradient-to-tr ${t.swatch} ring-1 ring-black/10`}
                      />
                      <span className="truncate">{t.label}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            <button
              type="button"
              onClick={handleGenerate}
              disabled={generating}
              className="inline-flex shrink-0 items-center justify-center gap-2 rounded-xl bg-accent px-5 py-2.5 text-xs font-semibold text-white shadow-sm transition hover:bg-accent/90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {generating ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Sparkles className="h-4 w-4" />
              )}
              {generating ? "正在生成路演 PPT..." : "一键生成 IP 路演提案 PPT"}
            </button>
          </div>

          {/* Asset Bible Stills Toggle */}
          <div className="rounded-xl border border-slate-200/80 bg-white/80 px-3 py-2">
            <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-ink select-none">
              <input
                type="checkbox"
                checked={useAssetBibleStills}
                onChange={(e) => setUseAssetBibleStills(e.target.checked)}
                disabled={generating}
                className="h-3.5 w-3.5 rounded border-slate-300 accent-accent"
              />
              <ImageIcon className="h-3.5 w-3.5 text-accent" />
              <span className="font-medium">
                自动挂载资产圣经精选剧照（封面 / 世界观 / 主角卡带原画）
              </span>
            </label>
          </div>
        </div>

        {/* Scrollable Body */}
        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5 text-sm">
          {/* Error Banner */}
          {error && (
            <div className="flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <div className="flex-1 leading-relaxed">{error}</div>
            </div>
          )}

          {/* Generating State */}
          {generating && !result && (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-paper/40 py-16 text-center">
              <Loader2 className="mb-3 h-7 w-7 animate-spin text-accent" />
              <p className="text-sm font-semibold text-ink">
                正在提炼小说核心卖点并编排 10 页路演 PPT...
              </p>
              <p className="mt-1 text-xs text-slate-500">
                自动提取故事大纲、角色档案、世界观与商业改编亮点，同步执行排版质检
              </p>
            </div>
          )}

          {/* Empty Guide State */}
          {!generating && !result && (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-paper/40 px-6 py-12 text-center">
              <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-accent/10 text-accent">
                <Presentation className="h-6 w-6" />
              </div>
              <h3 className="text-sm font-semibold text-ink">
                将小说资产一键打包为商业级 IP 路演提案 PPT
              </h3>
              <p className="mt-1.5 max-w-md text-xs leading-relaxed text-slate-500">
                选择目标受众与视觉配色后点击「一键生成 IP 路演提案 PPT」，系统将在 1 秒级直出包含核心卖点、人物矩阵、世界观设定与商业改编路径的 10 页 .pptx 路演稿，并附带排版质检评估。
              </p>
              <div className="mt-5 grid w-full max-w-md grid-cols-2 gap-2 text-left text-[11px] text-slate-600">
                <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                  <span className="font-semibold text-ink">01-03 故事钩子</span>
                  <p className="mt-0.5 text-slate-500">一句话定位、核心冲突与市场对标</p>
                </div>
                <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                  <span className="font-semibold text-ink">04-06 人物与世界</span>
                  <p className="mt-0.5 text-slate-500">主角成长弧光、配角群像与设定锚点</p>
                </div>
                <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                  <span className="font-semibold text-ink">07-08 剧情高光</span>
                  <p className="mt-0.5 text-slate-500">卷级主线脉络与名场面拆解</p>
                </div>
                <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                  <span className="font-semibold text-ink">09-10 商业蓝图</span>
                  <p className="mt-0.5 text-slate-500">短剧/漫剧/有声剧联动与合作排期</p>
                </div>
              </div>
            </div>
          )}

          {/* Generated Result */}
          {result && (
            <>
              {/* Top Achievement Summary Card */}
              <section className="rounded-2xl border border-accent/25 bg-gradient-to-br from-paper/80 via-white to-shell/60 p-5 shadow-sm">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        路演提案已生成
                      </span>
                      <span className="inline-flex items-center gap-1 rounded-full bg-shell px-2.5 py-0.5 text-[11px] font-semibold text-ink">
                        <Layers className="h-3 w-3 text-accent" />
                        共 {result.slide_count} 页
                      </span>
                      {(result.visual_assets_count ?? 0) > 0 && (
                        <span className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2.5 py-0.5 text-[11px] font-semibold text-indigo-700 ring-1 ring-indigo-200">
                          <ImageIcon className="h-3.5 w-3.5" />
                          已嵌入 {result.visual_assets_count} 张精选原画
                        </span>
                      )}
                      {qc && (
                        <span
                          className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ring-1 ${
                            qcPassed
                              ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                              : "bg-amber-50 text-amber-800 ring-amber-200"
                          }`}
                        >
                          {qcPassed ? (
                            <ShieldCheck className="h-3.5 w-3.5" />
                          ) : (
                            <ShieldAlert className="h-3.5 w-3.5" />
                          )}
                          排版质检 {formatScore(qc.overall_score)}/10 ·{" "}
                          {qcPassed ? "通过" : "建议优化"}
                        </span>
                      )}
                    </div>

                    <h3 className="mt-2.5 text-base font-semibold text-ink">
                      {result.title}
                    </h3>

                    {qc?.summary && (
                      <p className="mt-1.5 text-xs leading-relaxed text-slate-600">
                        {qc.summary}
                      </p>
                    )}
                  </div>
                </div>

                <div className="mt-4 flex flex-wrap items-center gap-2.5">
                  <a
                    href={resolveDownloadUrl(result.pptx_url)}
                    download={`${result.title || result.project_id}.pptx`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1.5 rounded-xl bg-accent px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-accent/90"
                  >
                    <Download className="h-3.5 w-3.5" />
                    下载 .pptx
                  </a>
                  <Link
                    href={`/ppt/${encodeURIComponent(result.project_id)}`}
                    onClick={onClose}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-4 py-2 text-xs font-semibold text-ink transition hover:bg-shell"
                  >
                    去 PPT 工作台查看
                    <ExternalLink className="h-3.5 w-3.5 text-accent" />
                  </Link>
                </div>
              </section>

              {/* Slides Outline Preview List */}
              {slides.length > 0 && (
                <section className="space-y-3">
                  <div className="flex items-center justify-between px-1">
                    <div className="flex items-center gap-2">
                      <ListChecks className="h-4 w-4 text-accent" />
                      <h3 className="text-sm font-semibold text-ink">
                        幻灯片大纲预览 ({slides.length} 页)
                      </h3>
                    </div>
                    <span className="text-[11px] text-slate-400">
                      如需深度精修排版，可点击上方进入 PPT 工作台
                    </span>
                  </div>

                  <div className="space-y-2.5">
                    {slides.map((slide, idx) => {
                      const pageNum = slide.slide_number ?? idx + 1;
                      const bullets = slide.bullets ?? slide.bullet_points ?? [];
                      const slideQc = slideReportMap.get(pageNum);
                      const slideIssues = extractSlideHints(slideQc);
                      const hasIssues = slideIssues.length > 0;
                      const slidePassed =
                        typeof slideQc?.passed === "boolean"
                          ? slideQc.passed
                          : !hasIssues && (slideQc?.score ?? 0) >= 7.5;

                      return (
                        <article
                          key={`${pageNum}-${idx}`}
                          className={`rounded-2xl border bg-white p-4 transition ${
                            hasIssues
                              ? "border-amber-200/90 shadow-sm"
                              : "border-slate-200 hover:border-slate-300"
                          }`}
                        >
                          <div className="flex items-start justify-between gap-3">
                            <div className="flex min-w-0 items-start gap-3">
                              <span className="mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-ink font-mono text-[11px] font-semibold text-white">
                                {String(pageNum).padStart(2, "0")}
                              </span>
                              <div className="min-w-0">
                                <h4 className="text-sm font-semibold text-ink">
                                  {slide.title}
                                </h4>
                                {slide.subtitle && (
                                  <p className="mt-0.5 text-xs text-slate-500">
                                    {slide.subtitle}
                                  </p>
                                )}
                              </div>
                            </div>

                            {slideQc && typeof slideQc.score === "number" && (
                              <span
                                className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ring-1 ${
                                  slidePassed
                                    ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                                    : "bg-amber-50 text-amber-800 ring-amber-200"
                                }`}
                              >
                                {formatScore(slideQc.score)}/10
                              </span>
                            )}
                          </div>

                          {bullets.length > 0 && (
                            <ul className="mt-3 space-y-1.5 pl-9">
                              {bullets.map((b, bIdx) => (
                                <li
                                  key={bIdx}
                                  className="relative text-xs leading-relaxed text-slate-600 before:absolute before:-left-3 before:top-2 before:h-1 before:w-1 before:rounded-full before:bg-accent/70"
                                >
                                  {b}
                                </li>
                              ))}
                            </ul>
                          )}

                          {hasIssues && (
                            <div className="mt-3 ml-9 rounded-xl border border-amber-200/80 bg-amber-50/80 px-3 py-2 text-xs text-amber-900">
                              <div className="flex items-center gap-1.5 font-semibold">
                                <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-amber-700" />
                                <span>本页排版改进提示</span>
                              </div>
                              <ul className="mt-1 space-y-1 pl-5 list-disc text-[11px] leading-relaxed text-amber-900/90">
                                {slideIssues.map((issue, iIdx) => (
                                  <li key={iIdx}>{issue}</li>
                                ))}
                              </ul>
                            </div>
                          )}
                        </article>
                      );
                    })}
                  </div>
                </section>
              )}
            </>
          )}
        </div>
      </div>
    </div>,
    document.body
  );
}
