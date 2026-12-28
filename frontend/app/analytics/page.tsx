"use client";

import { useState, useEffect, useCallback, useRef, useMemo } from "react";
import Link from "next/link";
import {
  Activity,
  ArrowUpRight,
  BarChart3,
  Coins,
  Cpu,
  Gauge,
  Layers,
  Loader2,
  RefreshCw,
  Sparkles,
  Trash2,
  Zap,
} from "lucide-react";
import { PageHeader } from "@/components/layout/page-header";
import { Panel } from "@/components/ui/panel";
import { API_BASE } from "@/lib/api-client";
import { cn } from "@/lib/utils";

/* ------------------------------------------------------------------ */
/*  Constants & Types                                                 */
/* ------------------------------------------------------------------ */

const DAY_OPTIONS = [
  { value: 7, label: "近 7 天" },
  { value: 30, label: "近 30 天" },
  { value: 90, label: "近 90 天" },
] as const;

interface AnalyticsTotals {
  total_calls: number;
  llm_calls: number;
  image_calls: number;
  video_calls: number;
  tts_calls: number;
  d1_calls: number;
  d1_intercepts: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  total_cost_usd: number;
  total_cost_cny: number;
  total_saved_usd: number;
  total_saved_cny: number;
  net_savings_ratio: number;
  avg_llm_latency_ms: number;
  avg_d1_latency_ms: number;
}

interface ProjectCostRow {
  project_id: string;
  project_title: string;
  calls: number;
  total_tokens: number;
  cost_cny: number;
  saved_cny: number;
  d1_intercepts: number;
}

interface CategoryCostRow {
  category: string;
  label: string;
  calls: number;
  cost_cny: number;
  avg_latency_ms: number;
}

interface ModelCostRow {
  model: string;
  provider: string;
  calls: number;
  total_tokens: number;
  cost_cny: number;
}

interface DailyTrendRow {
  date: string;
  calls: number;
  cost_cny: number;
  saved_cny: number;
  d1_calls: number;
  total_tokens: number;
}

interface RecentEventRow {
  id: number;
  created_at: string;
  project_id: string;
  category: string;
  provider: string;
  model: string;
  stage: string;
  total_tokens: number;
  latency_ms: number;
  cost_cny: number;
  saved_cny: number;
  d1_intercepted: boolean;
}

interface AnalyticsSummaryResponse {
  status: string;
  days: number;
  usd_to_cny: number;
  totals: AnalyticsTotals;
  by_project: ProjectCostRow[];
  by_category: CategoryCostRow[];
  by_model: ModelCostRow[];
  daily_trend: DailyTrendRow[];
  recent_events: RecentEventRow[];
}

/* ------------------------------------------------------------------ */
/*  Helpers                                                           */
/* ------------------------------------------------------------------ */

function safeNum(val: unknown, fallback = 0): number {
  return typeof val === "number" && Number.isFinite(val) ? val : fallback;
}

function formatCny(val: number, decimals = 2): string {
  const n = safeNum(val, 0);
  if (n > 0 && n < 0.01 && decimals === 2) {
    return n.toFixed(4);
  }
  return n.toFixed(decimals);
}

function formatUsd(val: number): string {
  const n = safeNum(val, 0);
  if (n > 0 && n < 0.01) return n.toFixed(4);
  return n.toFixed(2);
}

function formatShortDate(dateStr: string): string {
  if (!dateStr) return "";
  const parts = dateStr.split("-");
  if (parts.length === 3) {
    return `${parts[1]}-${parts[2]}`;
  }
  return dateStr.slice(-5);
}

function isTestRecord(provider?: string | null, model?: string | null): boolean {
  const p = (provider ?? "").trim().toLowerCase();
  const m = (model ?? "").trim().toLowerCase();
  return p === "test" || p === "fake" || m.startsWith("test") || m.startsWith("fake-");
}

function isAbortError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === "AbortError") ||
    (typeof err === "object" &&
      err !== null &&
      "name" in err &&
      (err as { name?: string }).name === "AbortError")
  );
}

function formatEventTime(iso: string): string {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.replace("T", " ").slice(0, 19);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${mi}:${ss}`;
}

function categoryBadgeClass(category: string): string {
  switch (category) {
    case "d1":
    case "decision_gate":
      return "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200";
    case "llm":
      return "bg-indigo-50 text-indigo-700 ring-1 ring-indigo-200";
    case "image":
      return "bg-amber-50 text-amber-700 ring-1 ring-amber-200";
    case "video":
      return "bg-purple-50 text-purple-700 ring-1 ring-purple-200";
    case "tts":
      return "bg-sky-50 text-sky-700 ring-1 ring-sky-200";
    default:
      return "bg-slate-100 text-slate-700 ring-1 ring-slate-200";
  }
}

function categoryLabelText(category: string): string {
  switch (category) {
    case "llm":
      return "LLM";
    case "d1":
    case "decision_gate":
      return "d1-2B";
    case "image":
      return "生图";
    case "video":
      return "视频";
    case "tts":
      return "配音";
    default:
      return category || "其他";
  }
}

async function extractHttpError(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string" && body.detail.trim()) {
      return body.detail.trim();
    }
    if (Array.isArray(body?.detail) && body.detail.length > 0) {
      const msgs = body.detail
        .map((item: unknown) => {
          if (typeof item === "string") return item;
          if (item && typeof item === "object") {
            const rec = item as Record<string, unknown>;
            const loc = Array.isArray(rec.loc) ? rec.loc.join(".") : "";
            const msg = typeof rec.msg === "string" ? rec.msg : JSON.stringify(rec);
            return loc ? `${loc}: ${msg}` : msg;
          }
          return "";
        })
        .filter(Boolean);
      if (msgs.length > 0) return msgs.join("；");
    }
    if (body?.detail) return JSON.stringify(body.detail);
    if (typeof body?.message === "string" && body.message.trim()) {
      return body.message.trim();
    }
  } catch {
    // ignore json parse errors
  }
  return `HTTP ${res.status}`;
}

/* ------------------------------------------------------------------ */
/*  Sub-Component: Pure SVG Daily Cost vs Saved Trend Chart           */
/* ------------------------------------------------------------------ */

function DailyTrendChart({ data }: { data: DailyTrendRow[] }) {
  const [activeIndex, setActiveIndex] = useState<number | null>(null);

  useEffect(() => {
    setActiveIndex(null);
  }, [data]);

  const width = 760;
  const height = 240;
  const padLeft = 56;
  const padRight = 28;
  const padTop = 18;
  const padBottom = 44;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const maxValue = useMemo(() => {
    if (data.length === 0) return 1;
    let peak = 0;
    for (const row of data) {
      peak = Math.max(peak, safeNum(row.cost_cny, 0), safeNum(row.saved_cny, 0));
    }
    return peak > 0 ? peak * 1.15 : 1;
  }, [data]);

  const xTickIndices = useMemo(() => {
    const n = data.length;
    if (n === 0) return new Set<number>();
    if (n <= 7) {
      return new Set<number>(Array.from({ length: n }, (_, i) => i));
    }
    const targetTicks = 7;
    const step = (n - 1) / (targetTicks - 1);
    const set = new Set<number>([0, n - 1]);
    for (let i = 1; i < targetTicks - 1; i++) {
      set.add(Math.round(i * step));
    }
    return set;
  }, [data.length]);

  if (data.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center rounded-[20px] border border-dashed border-slate-200 bg-shell/40 px-6 py-12 text-center">
        <BarChart3 className="h-8 w-8 text-slate-300" />
        <p className="mt-3 text-sm font-semibold text-ink">暂无每日花费与省钱趋势数据</p>
        <p className="mt-1 max-w-md text-xs leading-5 text-slate-500">
          开始生成小说章节、视频分镜或运行 d1-2B 决策引擎后，这里将实时呈现每日花费与本地拦截省钱对比。
        </p>
      </div>
    );
  }

  const slotW = plotW / data.length;
  const barGap = Math.min(4, Math.max(1, slotW * 0.08));
  const groupPad = Math.max(2, slotW * 0.22);
  const barW = Math.max(2, Math.min(20, (slotW - groupPad - barGap) / 2));

  const gridTicks = [0, 0.25, 0.5, 0.75, 1];

  const selectedRow =
    activeIndex !== null && activeIndex >= 0 && activeIndex < data.length
      ? data[activeIndex]
      : data[data.length - 1];

  return (
    <div className="space-y-3">
      {/* Legend + Interactive Day Detail Strip */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-100 bg-shell/60 px-4 py-2.5 text-xs">
        <div className="flex flex-wrap items-center gap-4">
          <span className="inline-flex items-center gap-1.5 font-medium text-slate-700">
            <span className="h-2.5 w-2.5 rounded-sm bg-indigo-600" />
            估算花费（¥）
          </span>
          <span className="inline-flex items-center gap-1.5 font-medium text-emerald-700">
            <span className="h-2.5 w-2.5 rounded-sm bg-emerald-500" />
            d1-2B 拦截省钱（¥）
          </span>
        </div>

        {selectedRow && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-slate-600">
            <span className="font-semibold text-ink">{selectedRow.date}</span>
            <span>
              花费 <strong className="text-indigo-700">¥{formatCny(selectedRow.cost_cny)}</strong>
            </span>
            <span>
              省钱 <strong className="text-emerald-700">¥{formatCny(selectedRow.saved_cny)}</strong>
            </span>
            <span>调用 {safeNum(selectedRow.calls).toLocaleString()} 次</span>
            <span>d1 {safeNum(selectedRow.d1_calls).toLocaleString()} 次</span>
            <span>{safeNum(selectedRow.total_tokens).toLocaleString()} Tokens</span>
          </div>
        )}
      </div>

      {/* Pure SVG Chart */}
      <div className="w-full overflow-x-auto">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="h-auto w-full min-w-[520px]"
          role="img"
          aria-label="每日花费与 d1-2B 拦截省钱趋势图"
        >
          {/* Horizontal gridlines & Y-axis labels */}
          {gridTicks.map((ratio) => {
            const y = padTop + plotH * (1 - ratio);
            const tickVal = maxValue * ratio;
            return (
              <g key={ratio}>
                <line
                  x1={padLeft}
                  y1={y}
                  x2={width - padRight}
                  y2={y}
                  stroke="#e2e8f0"
                  strokeDasharray={ratio === 0 ? undefined : "3 3"}
                  strokeWidth={1}
                />
                <text
                  x={padLeft - 8}
                  y={y + 4}
                  textAnchor="end"
                  fontSize="10"
                  fill="#64748b"
                >
                  ¥{tickVal < 1 ? tickVal.toFixed(2) : tickVal.toFixed(1)}
                </text>
              </g>
            );
          })}

          {/* Grouped daily bars */}
          {data.map((row, idx) => {
            const cost = Math.max(0, safeNum(row.cost_cny, 0));
            const saved = Math.max(0, safeNum(row.saved_cny, 0));

            const costH = Math.max(cost > 0 ? 2 : 0, (cost / maxValue) * plotH);
            const savedH = Math.max(saved > 0 ? 2 : 0, (saved / maxValue) * plotH);

            const slotX = padLeft + idx * slotW;
            const groupW = barW * 2 + barGap;
            const groupStartX = slotX + (slotW - groupW) / 2;
            const costX = groupStartX;
            const savedX = groupStartX + barW + barGap;

            const costY = padTop + plotH - costH;
            const savedY = padTop + plotH - savedH;

            const isSelected = activeIndex === idx;
            const showXLabel = xTickIndices.has(idx);
            const centerX = slotX + slotW / 2;

            return (
              <g
                key={`${row.date || "day"}-${idx}`}
                className="cursor-pointer"
                onMouseEnter={() => setActiveIndex(idx)}
                onClick={() => setActiveIndex(idx)}
              >
                {/* Invisible hover hit area + highlight backdrop */}
                <rect
                  x={slotX}
                  y={padTop}
                  width={slotW}
                  height={plotH}
                  fill={isSelected ? "#f1f5f9" : "transparent"}
                  rx={4}
                />

                {/* Cost bar */}
                <rect
                  x={costX}
                  y={costY}
                  width={barW}
                  height={costH}
                  rx={Math.min(3, barW / 2)}
                  fill={isSelected ? "#4338ca" : "#4f46e5"}
                />

                {/* Saved bar */}
                <rect
                  x={savedX}
                  y={savedY}
                  width={barW}
                  height={savedH}
                  rx={Math.min(3, barW / 2)}
                  fill={isSelected ? "#059669" : "#10b981"}
                />

                {/* X-axis tick & MM-DD date label */}
                {showXLabel && (
                  <>
                    <line
                      x1={centerX}
                      y1={padTop + plotH}
                      x2={centerX}
                      y2={padTop + plotH + 5}
                      stroke="#cbd5e1"
                      strokeWidth={1}
                    />
                    <text
                      x={centerX}
                      y={padTop + plotH + 22}
                      textAnchor="middle"
                      fontSize="11"
                      fill={isSelected ? "#0f172a" : "#64748b"}
                      fontWeight={isSelected ? "600" : "400"}
                    >
                      {formatShortDate(row.date)}
                    </text>
                  </>
                )}
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/*  Main Page                                                         */
/* ------------------------------------------------------------------ */

export default function AnalyticsPage() {
  const [days, setDays] = useState<number>(30);
  const [projectId, setProjectId] = useState<string>("");
  const [summary, setSummary] = useState<AnalyticsSummaryResponse | null>(null);
  const [knownProjects, setKnownProjects] = useState<Array<{ id: string; title: string }>>([]);

  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [hideTestRecords, setHideTestRecords] = useState<boolean>(true);
  const userToggledHideTestRef = useRef<boolean>(false);

  // Two-step inline clear confirmation state (no window.confirm)
  const [confirmClear, setConfirmClear] = useState<boolean>(false);
  const [clearing, setClearing] = useState<boolean>(false);
  const [clearFeedback, setClearFeedback] = useState<{
    type: "idle" | "ok" | "error";
    text?: string;
  }>({ type: "idle" });

  const mountedRef = useRef(true);
  const fetchAbortRef = useRef<AbortController | null>(null);
  const clearAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      fetchAbortRef.current?.abort();
      clearAbortRef.current?.abort();
    };
  }, []);

  const fetchSummary = useCallback(async (targetDays: number, targetProjectId: string) => {
    fetchAbortRef.current?.abort();
    const controller = new AbortController();
    fetchAbortRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 10_000);

    setLoading(true);
    setError(null);

    try {
      const qs = new URLSearchParams({ days: String(targetDays) });
      if (targetProjectId) {
        qs.set("project_id", targetProjectId);
      }

      const res = await fetch(`${API_BASE}/api/analytics/summary?${qs.toString()}`, {
        method: "GET",
        cache: "no-store",
        signal: controller.signal,
      });

      if (!res.ok) {
        throw new Error(await extractHttpError(res));
      }

      const data: AnalyticsSummaryResponse = await res.json();
      if (controller.signal.aborted || !mountedRef.current) return;

      setSummary(data);

      // Keep dropdown options populated even when filtering to a single project
      if (Array.isArray(data.by_project) && data.by_project.length > 0) {
        setKnownProjects((prev) => {
          const map = new Map<string, string>();
          if (!targetProjectId) {
            for (const p of data.by_project) {
              if (p.project_id) {
                map.set(p.project_id, p.project_title || p.project_id);
              }
            }
          } else {
            for (const item of prev) {
              map.set(item.id, item.title);
            }
            for (const p of data.by_project) {
              if (p.project_id) {
                map.set(p.project_id, p.project_title || p.project_id);
              }
            }
          }
          return Array.from(map.entries()).map(([id, title]) => ({ id, title }));
        });
      } else if (!targetProjectId) {
        setKnownProjects([]);
      }
    } catch (e) {
      if (!mountedRef.current) return;
      if (isAbortError(e)) {
        if (timedOut) {
          setError("加载效能统计超时（10s），请确认后端服务正常运行。");
        }
        return;
      }
      setError(
        e instanceof Error ? e.message : "加载成本与效能数据失败，请检查后端连接。"
      );
    } finally {
      window.clearTimeout(timeoutId);
      const isCurrentRequest = fetchAbortRef.current === controller;
      if (isCurrentRequest) {
        fetchAbortRef.current = null;
        if (mountedRef.current) {
          setLoading(false);
        }
      }
    }
  }, []);

  useEffect(() => {
    fetchSummary(days, projectId);
  }, [days, projectId, fetchSummary]);

  const handleClearEvents = async () => {
    clearAbortRef.current?.abort();
    const controller = new AbortController();
    clearAbortRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 10_000);

    setClearing(true);
    setClearFeedback({ type: "idle" });

    try {
      const res = await fetch(`${API_BASE}/api/analytics/events`, {
        method: "DELETE",
        signal: controller.signal,
      });
      if (!res.ok) {
        throw new Error(await extractHttpError(res));
      }
      const data = await res.json();
      if (controller.signal.aborted || !mountedRef.current) return;

      const deletedCount = safeNum(data?.deleted, 0);
      setConfirmClear(false);
      setProjectId("");
      setKnownProjects([]);
      setClearFeedback({
        type: "ok",
        text: `已清空 ${deletedCount} 条统计事件记录。`,
      });
      await fetchSummary(days, "");
    } catch (e) {
      if (!mountedRef.current) return;
      if (isAbortError(e)) {
        if (timedOut) {
          setClearFeedback({ type: "error", text: "清空请求超时，请稍后重试。" });
        }
        return;
      }
      setClearFeedback({
        type: "error",
        text: e instanceof Error ? `清空失败：${e.message}` : "清空统计记录失败",
      });
    } finally {
      window.clearTimeout(timeoutId);
      if (clearAbortRef.current === controller) {
        clearAbortRef.current = null;
      }
      if (mountedRef.current) {
        setClearing(false);
      }
    }
  };

  /* ---------------------------------------------------------------- */
  /*  Derived metrics (strictly NaN-safe)                             */
  /* ---------------------------------------------------------------- */

  const totals: AnalyticsTotals = summary?.totals ?? {
    total_calls: 0,
    llm_calls: 0,
    image_calls: 0,
    video_calls: 0,
    tts_calls: 0,
    d1_calls: 0,
    d1_intercepts: 0,
    prompt_tokens: 0,
    completion_tokens: 0,
    total_tokens: 0,
    total_cost_usd: 0,
    total_cost_cny: 0,
    total_saved_usd: 0,
    total_saved_cny: 0,
    net_savings_ratio: 0,
    avg_llm_latency_ms: 0,
    avg_d1_latency_ms: 0,
  };

  const byProject = summary?.by_project ?? [];
  const byCategory = summary?.by_category ?? [];
  const byModel = summary?.by_model ?? [];
  const dailyTrend = summary?.daily_trend ?? [];
  const recentEvents = summary?.recent_events ?? [];

  const testModelCount = useMemo(
    () => byModel.filter((m) => isTestRecord(m.provider, m.model)).length,
    [byModel]
  );
  const testEventCount = useMemo(
    () => recentEvents.filter((ev) => isTestRecord(ev.provider, ev.model)).length,
    [recentEvents]
  );
  const hasAnyTestRows = testModelCount > 0 || testEventCount > 0;
  const hasAnyRealRows = useMemo(
    () =>
      byModel.some((m) => !isTestRecord(m.provider, m.model)) ||
      recentEvents.some((ev) => !isTestRecord(ev.provider, ev.model)),
    [byModel, recentEvents]
  );

  // Default to hiding test records when real non-test records exist; if only test records exist, show them by default
  useEffect(() => {
    if (!summary || userToggledHideTestRef.current) return;
    setHideTestRecords(hasAnyRealRows);
  }, [summary, hasAnyRealRows]);

  const visibleModels = useMemo(
    () =>
      hideTestRecords
        ? byModel.filter((m) => !isTestRecord(m.provider, m.model))
        : byModel,
    [byModel, hideTestRecords]
  );

  const visibleEvents = useMemo(
    () =>
      hideTestRecords
        ? recentEvents.filter((ev) => !isTestRecord(ev.provider, ev.model))
        : recentEvents,
    [recentEvents, hideTestRecords]
  );

  const maxModelCost = useMemo(
    () => Math.max(0.0001, ...visibleModels.map((m) => safeNum(m.cost_cny, 0))),
    [visibleModels]
  );

  const maxCategoryCalls = useMemo(
    () => Math.max(1, ...byCategory.map((c) => safeNum(c.calls, 0))),
    [byCategory]
  );

  const avgD1LatencyMs = safeNum(totals.avg_d1_latency_ms);
  const avgLlmLatencyMs = safeNum(totals.avg_llm_latency_ms);
  const speedupRatio =
    avgD1LatencyMs > 0 && avgLlmLatencyMs > 0
      ? avgLlmLatencyMs / avgD1LatencyMs
      : null;

  const llmCalls = safeNum(totals.llm_calls);
  const d1Calls = safeNum(totals.d1_calls);
  const imageCalls = safeNum(totals.image_calls);
  const videoCalls = safeNum(totals.video_calls);
  const ttsCalls = safeNum(totals.tts_calls);
  const totalCalls = safeNum(totals.total_calls);
  const otherCalls = Math.max(
    0,
    totalCalls - (llmCalls + d1Calls + imageCalls + videoCalls + ttsCalls)
  );

  const savingsPct = Math.round(Math.min(1, Math.max(0, safeNum(totals.net_savings_ratio))) * 100);

  return (
    <>
      <PageHeader
        eyebrow="效能可观测"
        title="成本与效能仪表盘"
        description="追踪每本书的 LLM Token、多模态花费，以及本地 LiquidAI/d1-2B 决策引擎实时拦截省下的大模型开销。"
        action={
          <Link
            href="/settings"
            className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2.5 text-xs font-semibold text-ink transition hover:bg-shell"
          >
            <Cpu className="h-4 w-4 text-accent" />
            配置 d1-2B 与模型
          </Link>
        }
      />

      <div className="space-y-6 px-6 py-6 md:px-8">
        {/* ==================== Filter Toolbar ==================== */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-[22px] border border-slate-200 bg-white px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            {/* Time range pills */}
            <div className="inline-flex items-center rounded-full bg-shell p-1">
              {DAY_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => setDays(opt.value)}
                  className={cn(
                    "rounded-full px-3.5 py-1.5 text-xs font-semibold transition",
                    days === opt.value
                      ? "bg-ink text-white shadow-sm"
                      : "text-slate-600 hover:text-ink"
                  )}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            {/* Project filter dropdown */}
            <select
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
              aria-label="按项目筛选"
              className="rounded-full border border-slate-200 bg-white px-3.5 py-1.5 text-xs font-medium text-ink outline-none transition focus:border-accent"
            >
              <option value="">全部项目</option>
              {knownProjects.map((p, idx) => (
                <option key={`${p.id}-${idx}`} value={p.id}>
                  {p.title}
                </option>
              ))}
            </select>

            {hasAnyTestRows && (
              <button
                type="button"
                role="switch"
                aria-checked={hideTestRecords}
                onClick={() => {
                  userToggledHideTestRef.current = true;
                  setHideTestRecords((prev) => !prev);
                }}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium transition",
                  hideTestRecords
                    ? "border-indigo-200 bg-indigo-50 text-indigo-700"
                    : "border-slate-200 bg-white text-slate-600 hover:bg-shell"
                )}
              >
                <span
                  className={cn(
                    "h-2 w-2 rounded-full",
                    hideTestRecords ? "bg-indigo-600" : "bg-slate-300"
                  )}
                />
                隐藏测试记录
              </button>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => fetchSummary(days, projectId)}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-3.5 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-shell disabled:opacity-50"
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
              刷新
            </button>

            {!confirmClear ? (
              <button
                type="button"
                onClick={() => {
                  setConfirmClear(true);
                  setClearFeedback({ type: "idle" });
                }}
                className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-3.5 py-1.5 text-xs font-medium text-slate-500 transition hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600"
              >
                <Trash2 className="h-3.5 w-3.5" />
                清空统计记录
              </button>
            ) : (
              <div className="inline-flex items-center gap-1.5 rounded-full border border-rose-200 bg-rose-50 px-3 py-1 text-xs">
                <span className="font-medium text-rose-700">确认清空全部？</span>
                <button
                  type="button"
                  onClick={handleClearEvents}
                  disabled={clearing}
                  className="inline-flex items-center gap-1 rounded-full bg-rose-600 px-2.5 py-0.5 font-semibold text-white transition hover:bg-rose-700 disabled:opacity-50"
                >
                  {clearing && <Loader2 className="h-3 w-3 animate-spin" />}
                  确认清空
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmClear(false)}
                  disabled={clearing}
                  className="rounded-full px-2 py-0.5 font-medium text-slate-600 hover:text-ink"
                >
                  取消
                </button>
              </div>
            )}
          </div>
        </div>

        {/* Inline clear feedback or fetch error */}
        {clearFeedback.text && (
          <div
            className={cn(
              "rounded-[18px] border px-4 py-3 text-xs font-medium",
              clearFeedback.type === "ok"
                ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                : "border-rose-200 bg-rose-50 text-rose-700"
            )}
          >
            {clearFeedback.text}
          </div>
        )}

        {error && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-[20px] border border-rose-200 bg-rose-50 px-5 py-4 text-sm text-rose-700">
            <span>无法加载统计数据：{error}</span>
            <button
              type="button"
              onClick={() => fetchSummary(days, projectId)}
              className="inline-flex items-center gap-1.5 rounded-full border border-rose-300 bg-white px-3 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              重试
            </button>
          </div>
        )}

        {/* ==================== 4 KPI Cards ==================== */}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {/* KPI 1: Total Cost */}
          <article className="rounded-[24px] border border-slate-200 bg-[linear-gradient(180deg,#ffffff_0%,#f9fafb_100%)] p-5">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold uppercase tracking-[0.16em] text-slate-500">
                累计估算花费
              </p>
              <Coins className="h-4 w-4 text-indigo-500" />
            </div>
            <p className="mt-3 text-3xl font-semibold tracking-tight text-ink">
              {loading && !summary ? (
                <Loader2 className="h-6 w-6 animate-spin text-slate-400" />
              ) : (
                `¥${formatCny(totals.total_cost_cny)}`
              )}
            </p>
            <p className="mt-2.5 text-xs text-slate-500">
              ${formatUsd(totals.total_cost_usd)} USD ·{" "}
              {safeNum(totals.total_tokens).toLocaleString()} Tokens
            </p>
          </article>

          {/* KPI 2: d1-2B Savings */}
          <article className="rounded-[24px] border border-emerald-200/80 bg-[linear-gradient(180deg,#ffffff_0%,#ecfdf5_100%)] p-5">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold uppercase tracking-[0.16em] text-emerald-700">
                d1-2B 拦截省钱
              </p>
              <Zap className="h-4 w-4 text-emerald-600" />
            </div>
            <p className="mt-3 text-3xl font-semibold tracking-tight text-emerald-700">
              {loading && !summary ? (
                <Loader2 className="h-6 w-6 animate-spin text-emerald-400" />
              ) : (
                `¥${formatCny(totals.total_saved_cny)}`
              )}
            </p>
            <p className="mt-2.5 text-xs text-emerald-800/80">
              成功拦截 {safeNum(totals.d1_intercepts).toLocaleString()} 次 · 省钱率 {savingsPct}%
            </p>
          </article>

          {/* KPI 3: Latency Comparison */}
          <article className="rounded-[24px] border border-slate-200 bg-[linear-gradient(180deg,#ffffff_0%,#f9fafb_100%)] p-5">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold uppercase tracking-[0.16em] text-slate-500">
                毫秒级速度对比
              </p>
              <Gauge className="h-4 w-4 text-accent" />
            </div>
            <div className="mt-3 flex items-baseline gap-2">
              <p className="text-2xl font-semibold tracking-tight text-ink">
                {loading && !summary ? (
                  <Loader2 className="h-6 w-6 animate-spin text-slate-400" />
                ) : avgD1LatencyMs > 0 ? (
                  `d1 ${Math.round(avgD1LatencyMs).toLocaleString()} ms`
                ) : (
                  "d1 —"
                )}
              </p>
              {speedupRatio !== null && speedupRatio >= 1.2 && (
                <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-700">
                  提速 {speedupRatio.toFixed(1)}x
                </span>
              )}
            </div>
            <p className="mt-2.5 text-xs text-slate-500">
              {avgLlmLatencyMs > 0
                ? `vs 大模型均值 ${Math.round(avgLlmLatencyMs).toLocaleString()} ms`
                : "vs 大模型均值 暂无采样"}
            </p>
          </article>

          {/* KPI 4: Total Calls */}
          <article className="rounded-[24px] border border-slate-200 bg-[linear-gradient(180deg,#ffffff_0%,#f9fafb_100%)] p-5">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold uppercase tracking-[0.16em] text-slate-500">
                总调用次数
              </p>
              <Activity className="h-4 w-4 text-slate-500" />
            </div>
            <p className="mt-3 text-3xl font-semibold tracking-tight text-ink">
              {loading && !summary ? (
                <Loader2 className="h-6 w-6 animate-spin text-slate-400" />
              ) : (
                totalCalls.toLocaleString()
              )}
            </p>
            <div className="mt-2.5 flex flex-wrap gap-1.5 text-[11px]">
              <span className="rounded-full bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700">
                LLM {llmCalls}
              </span>
              <span className="rounded-full bg-emerald-50 px-2 py-0.5 font-medium text-emerald-700">
                d1 {d1Calls}
              </span>
              {imageCalls > 0 && (
                <span className="rounded-full bg-amber-50 px-2 py-0.5 font-medium text-amber-700">
                  图 {imageCalls}
                </span>
              )}
              {videoCalls > 0 && (
                <span className="rounded-full bg-purple-50 px-2 py-0.5 font-medium text-purple-700">
                  视 {videoCalls}
                </span>
              )}
              {ttsCalls > 0 && (
                <span className="rounded-full bg-sky-50 px-2 py-0.5 font-medium text-sky-700">
                  音 {ttsCalls}
                </span>
              )}
              {otherCalls > 0 && (
                <span className="rounded-full bg-slate-100 px-2 py-0.5 font-medium text-slate-700">
                  其他 {otherCalls}
                </span>
              )}
            </div>
          </article>
        </div>

        {/* ==================== Daily Trend Chart ==================== */}
        <Panel
          title="每日花费 vs d1-2B 省钱趋势图"
          description={`统计范围：近 ${days} 天${projectId ? "（已按选定项目过滤）" : "（全部项目）"} · 悬停或点击柱体查看当日明细。`}
        >
          <DailyTrendChart data={dailyTrend} />
        </Panel>

        {/* ==================== Two-Column Breakdown ==================== */}
        <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-2">
          {/* Left: By Project */}
          <Panel
            title="按项目花费与省钱排行"
            description="按实际花费从高到低排列，小说项目可直接点击进入工作台。"
          >
            {byProject.length === 0 ? (
              <div className="rounded-2xl border border-dashed border-slate-200 bg-shell/40 px-4 py-10 text-center text-xs text-slate-500">
                当前时间范围内暂无项目级花费记录。
              </div>
            ) : (
              <div className="space-y-2.5">
                {byProject.map((p, idx) => {
                  const isNovel = p.project_id.startsWith("novel_");
                  return (
                    <div
                      key={`${p.project_id || p.project_title || "unassigned"}-${idx}`}
                      className="flex flex-wrap items-center justify-between gap-3 rounded-[18px] border border-slate-100 bg-shell/40 px-4 py-3 transition hover:border-slate-200 hover:bg-shell/70"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          {isNovel ? (
                            <Link
                              href={`/novel/${p.project_id}`}
                              className="inline-flex items-center gap-1 truncate text-sm font-semibold text-ink hover:text-accent"
                            >
                              <span className="truncate">{p.project_title || p.project_id}</span>
                              <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-accent" />
                            </Link>
                          ) : (
                            <span className="truncate text-sm font-semibold text-ink">
                              {p.project_title || p.project_id || "未归属项目"}
                            </span>
                          )}
                        </div>
                        <p className="mt-1 text-xs text-slate-500">
                          {safeNum(p.calls).toLocaleString()} 次调用 ·{" "}
                          {safeNum(p.total_tokens).toLocaleString()} Tokens
                          {safeNum(p.d1_intercepts) > 0
                            ? ` · d1 拦截 ${safeNum(p.d1_intercepts)} 次`
                            : ""}
                        </p>
                      </div>

                      <div className="text-right">
                        <p className="text-sm font-semibold text-ink">
                          ¥{formatCny(p.cost_cny)}
                        </p>
                        {safeNum(p.saved_cny) > 0 && (
                          <p className="mt-0.5 text-xs font-medium text-emerald-700">
                            省 ¥{formatCny(p.saved_cny)}
                          </p>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </Panel>

          {/* Right: By Model & By Category */}
          <Panel
            title="按模型与能力分布"
            description="各模型调用成本占比及按能力分类的平均响应耗时。"
          >
            <div className="space-y-5">
              {/* By Model */}
              <div>
                <div className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">
                  <Sparkles className="h-3.5 w-3.5 text-accent" />
                  模型花费分布
                </div>

                {visibleModels.length === 0 ? (
                  <p className="rounded-xl border border-dashed border-slate-200 bg-shell/40 px-4 py-6 text-center text-xs text-slate-500">
                    {byModel.length > 0 && hideTestRecords
                      ? "测试模型记录已隐藏，可点击上方「隐藏测试记录」切换查看。"
                      : "暂无模型调用数据。"}
                  </p>
                ) : (
                  <div className="space-y-3">
                    {visibleModels.map((m, idx) => {
                      const pct = Math.min(
                        100,
                        Math.max(4, (safeNum(m.cost_cny) / maxModelCost) * 100)
                      );
                      const isTest = isTestRecord(m.provider, m.model);
                      const displayModel = m.model?.trim() || "默认模型";
                      return (
                        <div
                          key={`${m.provider || "unknown"}-${m.model || "default"}-${idx}`}
                          className="space-y-1"
                        >
                          <div className="flex items-center justify-between gap-2 text-xs">
                            <div className="min-w-0 truncate flex items-center gap-1.5">
                              <span className="font-semibold text-ink truncate">
                                {displayModel}
                              </span>
                              {m.provider && (
                                <span className="text-slate-400 shrink-0">{m.provider}</span>
                              )}
                              {isTest && (
                                <span className="inline-flex shrink-0 rounded-full bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-500 ring-1 ring-slate-200">
                                  测试数据
                                </span>
                              )}
                            </div>
                            <div className="shrink-0 font-medium text-slate-700">
                              ¥{formatCny(m.cost_cny)} · {safeNum(m.calls)} 次
                            </div>
                          </div>
                          <div className="h-2 overflow-hidden rounded-full bg-slate-100">
                            <div
                              className="h-full rounded-full bg-indigo-500 transition-all"
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <p className="text-[11px] text-slate-400">
                            {safeNum(m.total_tokens).toLocaleString()} Tokens
                          </p>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              {/* By Category */}
              <div className="border-t border-slate-100 pt-4">
                <div className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">
                  <Layers className="h-3.5 w-3.5 text-accent" />
                  能力分类与平均耗时
                </div>

                {byCategory.length === 0 ? (
                  <p className="rounded-xl border border-dashed border-slate-200 bg-shell/40 px-4 py-6 text-center text-xs text-slate-500">
                    暂无能力分类数据。
                  </p>
                ) : (
                  <div className="space-y-2.5">
                    {byCategory.map((c, idx) => {
                      const pct = Math.min(
                        100,
                        Math.max(5, (safeNum(c.calls) / maxCategoryCalls) * 100)
                      );
                      const isD1 = c.category === "d1" || c.category === "decision_gate";
                      const catLatency = safeNum(c.avg_latency_ms);
                      return (
                        <div key={`${c.category || "other"}-${idx}`} className="space-y-1">
                          <div className="flex items-center justify-between gap-2 text-xs">
                            <div className="flex items-center gap-2">
                              <span
                                className={cn(
                                  "rounded-full px-2 py-0.5 text-[11px] font-semibold",
                                  categoryBadgeClass(c.category)
                                )}
                              >
                                {c.label || categoryLabelText(c.category)}
                              </span>
                              <span className="text-slate-500">
                                {safeNum(c.calls).toLocaleString()} 次
                              </span>
                            </div>
                            <div className="flex items-center gap-2.5 text-slate-700">
                              <span className="font-semibold">¥{formatCny(c.cost_cny)}</span>
                              <span className="text-[11px] text-slate-400">
                                {catLatency > 0
                                  ? `均值 ${Math.round(catLatency).toLocaleString()} ms`
                                  : "暂无采样"}
                              </span>
                            </div>
                          </div>
                          <div className="h-1.5 overflow-hidden rounded-full bg-slate-100">
                            <div
                              className={cn(
                                "h-full rounded-full transition-all",
                                isD1 ? "bg-emerald-500" : "bg-slate-600"
                              )}
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          </Panel>
        </div>

        {/* ==================== Recent Events Table ==================== */}
        <Panel
          title="近期调用明细"
          description="实时记录每次模型推理、多模态生成与 d1-2B 拦截事件的耗时与费用。"
        >
          {visibleEvents.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-slate-200 bg-shell/40 px-4 py-10 text-center text-xs text-slate-500">
              {recentEvents.length > 0 && hideTestRecords
                ? "近期均为测试记录且已隐藏，可点击上方「隐藏测试记录」切换查看。"
                : "暂无调用事件记录。"}
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[720px] border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-200 text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-500">
                    <th className="py-2.5 pr-3">时间</th>
                    <th className="px-3 py-2.5">分类</th>
                    <th className="px-3 py-2.5">模型 / 阶段</th>
                    <th className="px-3 py-2.5 text-right">Tokens</th>
                    <th className="px-3 py-2.5 text-right">耗时</th>
                    <th className="px-3 py-2.5 text-right">花费</th>
                    <th className="py-2.5 pl-3 text-right">d1 节能</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {visibleEvents.map((ev, idx) => {
                    const isTest = isTestRecord(ev.provider, ev.model);
                    return (
                      <tr
                        key={`${ev.id ?? "ev"}-${ev.created_at || ""}-${idx}`}
                        className="transition hover:bg-shell/50"
                      >
                        <td className="whitespace-nowrap py-2.5 pr-3 font-mono text-[11px] text-slate-500">
                          {formatEventTime(ev.created_at)}
                        </td>
                        <td className="whitespace-nowrap px-3 py-2.5">
                          <span
                            className={cn(
                              "inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold",
                              categoryBadgeClass(ev.category)
                            )}
                          >
                            {categoryLabelText(ev.category)}
                          </span>
                        </td>
                        <td className="px-3 py-2.5">
                          <div className="flex flex-wrap items-center gap-1.5 font-medium text-ink">
                            <span>{ev.model?.trim() || "默认模型"}</span>
                            {ev.provider ? (
                              <span className="text-[11px] font-normal text-slate-400">
                                ({ev.provider})
                              </span>
                            ) : null}
                            {isTest && (
                              <span className="inline-flex rounded-full bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-500 ring-1 ring-slate-200">
                                测试数据
                              </span>
                            )}
                          </div>
                          <div className="mt-0.5 text-[11px] text-slate-500">
                            {ev.stage || "default"}
                            {ev.project_id ? ` · ${ev.project_id}` : ""}
                          </div>
                        </td>
                        <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono text-slate-700">
                          {safeNum(ev.total_tokens).toLocaleString()}
                        </td>
                        <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono text-slate-700">
                          {safeNum(ev.latency_ms) > 0
                            ? `${Math.round(safeNum(ev.latency_ms)).toLocaleString()} ms`
                            : "—"}
                        </td>
                        <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono font-medium text-ink">
                          ¥{formatCny(ev.cost_cny, 4)}
                        </td>
                        <td className="whitespace-nowrap py-2.5 pl-3 text-right">
                          {ev.d1_intercepted ? (
                            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                              <Zap className="h-3 w-3" />
                              d1 拦截省钱
                              {safeNum(ev.saved_cny) > 0
                                ? ` ¥${formatCny(ev.saved_cny, 4)}`
                                : ""}
                            </span>
                          ) : (
                            <span className="text-slate-300">—</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
      </div>
    </>
  );
}
