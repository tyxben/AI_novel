"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";
import {
  AlertCircle,
  BookOpen,
  CheckCircle2,
  ChevronRight,
  Clock,
  Compass,
  Flag,
  Layers,
  Loader2,
  PenLine,
  Plus,
  RefreshCw,
  Scale,
  Sparkles,
  X,
} from "lucide-react";
import {
  btnCompactPrimary,
  btnCompactSecondary,
  btnPrimary,
  btnSecondary,
  inputCls,
  labelCls,
} from "./shared-styles";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type VolumeStatus = "planning" | "writing" | "completed" | "settled";

interface VolumeMilestone {
  milestone_id: string;
  description: string;
  priority: "critical" | "high" | "normal" | string;
  status: "pending" | "completed" | "overdue" | "abandoned" | string;
  target_chapter_range: [number, number] | number[];
  completed_at_chapter?: number | null;
  inherited_from_volume?: number | null;
}

interface VolumeDebtStats {
  total: number;
  fulfilled: number;
  pending: number;
  overdue: number;
  abandoned: number;
  settlement_rate: number;
}

interface VolumeSettlementReport {
  volume_number: number;
  written_chapters: number;
  planned_chapters: number;
  total_words: number;
  milestones_total?: number;
  milestones_completed: number;
  milestones_overdue: number;
  milestones_inherited: number;
  inherited_milestones?: VolumeMilestone[];
  debts_total: number;
  debts_fulfilled: number;
  debts_pending: number;
  debts_overdue: number;
  debts_abandoned?: number;
  settlement_rate: number;
  open_debts_to_carry: string[];
  volume_hook: string;
  settled_at: string;
}

interface VolumeChapterItem {
  chapter_number: number;
  title: string;
  goal: string;
  mood: string;
  written: boolean;
  word_count: number;
  published: boolean;
}

interface VolumeItem {
  volume_number: number;
  title: string;
  core_conflict: string;
  resolution: string;
  volume_goal: string;
  status: VolumeStatus | string;
  start_chapter: number;
  end_chapter: number;
  planned_chapters: number;
  written_chapters: number;
  progress_pct: number;
  total_words: number;
  milestones: VolumeMilestone[];
  milestones_completed: number;
  milestones_total: number;
  debt_stats: VolumeDebtStats;
  settlement_report: VolumeSettlementReport | null;
  chapters: VolumeChapterItem[];
}

interface RecommendedNextVolume {
  next_volume_number: number;
  start_chapter: number;
  suggested_chapters: number;
  suggested_title: string;
}

interface VolumesConsoleResponse {
  novel_id: string;
  title: string;
  genre: string;
  total_volumes: number;
  total_planned_chapters: number;
  total_written_chapters: number;
  volumes: VolumeItem[];
  recommended_next_volume: RecommendedNextVolume;
}

interface SettleVolumeResponse {
  status: string;
  volume_number: number;
  report: VolumeSettlementReport;
}

interface PlanNextVolumeResponse {
  status: string;
  volume: {
    volume_number: number;
    title: string;
  };
  chapters_added: number;
  generation_mode: string;
  notice?: string;
}

// ---------------------------------------------------------------------------
// Style Maps & Helpers
// ---------------------------------------------------------------------------

const VOLUME_STATUS_META: Record<
  string,
  { label: string; dot: string; pill: string }
> = {
  planning: {
    label: "规划中",
    dot: "bg-slate-400",
    pill: "bg-slate-100 text-slate-600 ring-slate-200/80",
  },
  writing: {
    label: "连载中",
    dot: "bg-amber-500",
    pill: "bg-amber-50 text-amber-700 ring-amber-200/80",
  },
  completed: {
    label: "已完成",
    dot: "bg-sky-500",
    pill: "bg-sky-50 text-sky-700 ring-sky-200/80",
  },
  settled: {
    label: "已结算",
    dot: "bg-emerald-500",
    pill: "bg-emerald-50 text-emerald-700 ring-emerald-200/80",
  },
};

const MILESTONE_STATUS_META: Record<string, { label: string; cls: string }> = {
  completed: {
    label: "已完成",
    cls: "bg-emerald-50 text-emerald-700 border-emerald-200",
  },
  pending: {
    label: "进行中",
    cls: "bg-amber-50 text-amber-700 border-amber-200",
  },
  overdue: {
    label: "已逾期",
    cls: "bg-rose-50 text-rose-700 border-rose-200",
  },
  abandoned: {
    label: "已放弃",
    cls: "bg-slate-100 text-slate-500 border-slate-200",
  },
};

const MILESTONE_PRIORITY_META: Record<string, { label: string; cls: string }> = {
  critical: { label: "关键", cls: "bg-rose-100 text-rose-700" },
  high: { label: "重要", cls: "bg-amber-100 text-amber-700" },
  normal: { label: "常规", cls: "bg-slate-100 text-slate-600" },
};

const MOOD_BADGE_STYLES: Record<string, string> = {
  蓄力: "bg-slate-100 text-slate-600",
  小爽: "bg-amber-50 text-amber-700",
  大爽: "bg-rose-50 text-rose-700",
  过渡: "bg-sky-50 text-sky-700",
  虐心: "bg-violet-50 text-violet-700",
  反转: "bg-indigo-50 text-indigo-700",
  日常: "bg-emerald-50 text-emerald-700",
};

function isAbortError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === "AbortError") ||
    (typeof err === "object" &&
      err !== null &&
      "name" in err &&
      (err as { name?: string }).name === "AbortError")
  );
}

async function parseApiError(res: Response): Promise<string> {
  let detail = res.statusText || `HTTP ${res.status}`;
  try {
    const body = await res.json();
    if (typeof body?.detail === "string" && body.detail.trim()) {
      detail = body.detail;
    } else if (typeof body?.message === "string" && body.message.trim()) {
      detail = body.message;
    }
  } catch {
    // ignore parse failure
  }
  return detail;
}

function formatVolumePillLabel(vol: VolumeItem): string {
  const cleanTitle = (vol.title || "").trim();
  if (!cleanTitle) return `第 ${vol.volume_number} 卷`;
  if (/^第\s*[0-9一二三四五六七八九十百]+\s*卷/.test(cleanTitle)) {
    return cleanTitle;
  }
  return `第 ${vol.volume_number} 卷 · ${cleanTitle}`;
}

function formatTimestamp(iso?: string | null): string {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString("zh-CN", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function VolumeConsoleSection({
  novelId,
  onOpenChapter,
  onStartLiveWrite,
}: {
  novelId: string;
  onOpenChapter?: (chapterNum: number) => void;
  onStartLiveWrite?: (chapterNum: number) => void;
}) {
  const queryClient = useQueryClient();

  const [data, setData] = useState<VolumesConsoleResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [selectedVolNum, setSelectedVolNum] = useState<number | null>(null);
  const [chapterFilter, setChapterFilter] = useState<"all" | "written" | "unwritten">("all");

  // Inline settlement state
  const [settleOpen, setSettleOpen] = useState(false);
  const [settleHook, setSettleHook] = useState("");
  const [settling, setSettling] = useState(false);

  // Inline next-volume builder state
  const [builderOpen, setBuilderOpen] = useState(false);
  const [nextTitle, setNextTitle] = useState("");
  const [nextConflict, setNextConflict] = useState("");
  const [nextGoal, setNextGoal] = useState("");
  const [nextNumChapters, setNextNumChapters] = useState<number>(15);
  const [planningNext, setPlanningNext] = useState(false);

  // Transient feedback banners
  const [banner, setBanner] = useState<{
    tone: "success" | "info" | "error";
    text: string;
  } | null>(null);

  const fetchControllerRef = useRef<AbortController | null>(null);
  const actionControllerRef = useRef<AbortController | null>(null);
  const initializedChaptersRef = useRef<boolean>(false);

  const fetchConsoleData = useCallback(
    async (opts?: { silent?: boolean; selectVol?: number }) => {
      if (!novelId) return;
      fetchControllerRef.current?.abort();
      const controller = new AbortController();
      fetchControllerRef.current = controller;

      if (opts?.silent) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setError(null);

      try {
        const res = await fetch(
          `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/volumes`,
          {
            method: "GET",
            headers: {
              ...getStoredApiKeysHeader(),
            },
            cache: "no-store",
            signal: controller.signal,
          }
        );
        if (!res.ok) {
          throw new Error(await parseApiError(res));
        }
        const json = (await res.json()) as VolumesConsoleResponse;
        if (controller.signal.aborted) return;

        setData(json);

        if (opts?.selectVol != null) {
          setSelectedVolNum(opts.selectVol);
        } else {
          setSelectedVolNum((prev) => {
            const exists =
              prev != null &&
              json.volumes.some((v) => v.volume_number === prev);
            if (exists) return prev;
            const active =
              json.volumes.find((v) => v.status === "writing") ??
              json.volumes[json.volumes.length - 1] ??
              null;
            return active ? active.volume_number : null;
          });
        }

        if (!initializedChaptersRef.current && json.recommended_next_volume) {
          setNextNumChapters(
            Math.max(
              5,
              Math.min(40, json.recommended_next_volume.suggested_chapters || 15)
            )
          );
          initializedChaptersRef.current = true;
        }
      } catch (err) {
        if (controller.signal.aborted || isAbortError(err)) return;
        setError(
          err instanceof Error ? err.message : "加载多卷控制台数据失败，请重试。"
        );
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [novelId]
  );

  // Initial load & cleanup on unmount / novelId change
  useEffect(() => {
    initializedChaptersRef.current = false;
    setSelectedVolNum(null);
    setSettleOpen(false);
    setBuilderOpen(false);
    setBanner(null);
    void fetchConsoleData();
    return () => {
      fetchControllerRef.current?.abort();
      actionControllerRef.current?.abort();
    };
  }, [novelId, fetchConsoleData]);

  // Listen to global novel update broadcasts
  useEffect(() => {
    const handleNovelUpdated = (event: Event) => {
      const detail = (event as CustomEvent<{ novelId?: string }>).detail;
      if (!detail || detail.novelId !== novelId) return;
      void fetchConsoleData({ silent: true });
    };
    window.addEventListener("ai-novel:novel-updated", handleNovelUpdated);
    return () => {
      window.removeEventListener("ai-novel:novel-updated", handleNovelUpdated);
    };
  }, [novelId, fetchConsoleData]);

  const volumes = data?.volumes ?? [];
  const selectedVolume = useMemo<VolumeItem | null>(() => {
    if (!volumes.length) return null;
    if (selectedVolNum != null) {
      const found = volumes.find((v) => v.volume_number === selectedVolNum);
      if (found) return found;
    }
    return volumes[volumes.length - 1] ?? null;
  }, [volumes, selectedVolNum]);

  const nextUnwrittenChapter = useMemo<VolumeChapterItem | null>(() => {
    if (!selectedVolume) return null;
    return selectedVolume.chapters.find((ch) => !ch.written) ?? null;
  }, [selectedVolume]);

  const filteredChapters = useMemo(() => {
    if (!selectedVolume) return [];
    if (chapterFilter === "written") {
      return selectedVolume.chapters.filter((ch) => ch.written);
    }
    if (chapterFilter === "unwritten") {
      return selectedVolume.chapters.filter((ch) => !ch.written);
    }
    return selectedVolume.chapters;
  }, [selectedVolume, chapterFilter]);

  // Preview of items that will inherit from latest volume into next volume
  const latestVolume = volumes.length > 0 ? volumes[volumes.length - 1] : null;
  const inheritedPreview = useMemo(() => {
    if (!latestVolume) {
      return { milestones: [] as string[], debts: [] as string[] };
    }
    const ms = latestVolume.milestones
      .filter(
        (m) =>
          (m.status === "pending" || m.status === "overdue") &&
          (m.priority === "critical" || m.priority === "high")
      )
      .map((m) => m.description)
      .filter(Boolean);

    const debts = latestVolume.settlement_report?.open_debts_to_carry ?? [];
    return { milestones: ms, debts };
  }, [latestVolume]);

  const notifyNovelUpdated = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["novel", novelId] });
    void queryClient.invalidateQueries({ queryKey: ["novel-settings", novelId] });
    window.dispatchEvent(
      new CustomEvent("ai-novel:novel-updated", { detail: { novelId } })
    );
  }, [novelId, queryClient]);

  const handleOpenSettle = () => {
    if (!selectedVolume) return;
    setSettleHook(selectedVolume.settlement_report?.volume_hook ?? "");
    setSettleOpen((prev) => !prev);
    setBanner(null);
  };

  const handleConfirmSettle = async () => {
    if (!selectedVolume || settling) return;
    actionControllerRef.current?.abort();
    const controller = new AbortController();
    actionControllerRef.current = controller;

    setSettling(true);
    setBanner(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/volumes/${selectedVolume.volume_number}/settle`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({ volume_hook: settleHook.trim() }),
          cache: "no-store",
          signal: controller.signal,
        }
      );
      if (!res.ok) {
        throw new Error(await parseApiError(res));
      }
      const result = (await res.json()) as SettleVolumeResponse;
      if (controller.signal.aborted) return;

      setSettleOpen(false);
      setBanner({
        tone: "success",
        text: `第 ${result.volume_number} 卷已完成卷末结算复盘（核销率 ${Math.round(
          (result.report.settlement_rate || 0) * 100
        )}%，待继承里程碑 ${result.report.milestones_inherited} 项）。`,
      });
      notifyNovelUpdated();
      await fetchConsoleData({
        silent: true,
        selectVol: result.volume_number,
      });
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      setBanner({
        tone: "error",
        text: err instanceof Error ? err.message : "卷末结算失败，请重试。",
      });
    } finally {
      if (!controller.signal.aborted) {
        setSettling(false);
      }
    }
  };

  const handleToggleBuilder = () => {
    if (!builderOpen && data?.recommended_next_volume) {
      setNextNumChapters(
        Math.max(
          5,
          Math.min(40, data.recommended_next_volume.suggested_chapters || 15)
        )
      );
    }
    setBuilderOpen((prev) => !prev);
    setBanner(null);
  };

  const handlePlanNextVolume = async () => {
    if (planningNext) return;
    const clampedCount = Math.max(5, Math.min(40, Math.round(nextNumChapters || 15)));
    actionControllerRef.current?.abort();
    const controller = new AbortController();
    actionControllerRef.current = controller;

    setPlanningNext(true);
    setBanner(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/volumes/plan-next`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            title: nextTitle.trim(),
            core_conflict: nextConflict.trim(),
            volume_goal: nextGoal.trim(),
            num_chapters: clampedCount,
          }),
          cache: "no-store",
          signal: controller.signal,
        }
      );
      if (!res.ok) {
        throw new Error(await parseApiError(res));
      }
      const result = (await res.json()) as PlanNextVolumeResponse;
      if (controller.signal.aborted) return;

      const modeLabel =
        result.generation_mode === "llm"
          ? "AI 导演规划"
          : result.generation_mode === "offline_fallback"
            ? "离线回退引擎"
            : "离线规则引擎";

      setBuilderOpen(false);
      setNextTitle("");
      setNextConflict("");
      setNextGoal("");
      setBanner({
        tone: result.generation_mode === "llm" ? "success" : "info",
        text: `已开启第 ${result.volume.volume_number} 卷「${result.volume.title}」，新增 ${result.chapters_added} 章大纲（${modeLabel}）。${
          result.notice ? ` ${result.notice}` : ""
        }`,
      });
      notifyNovelUpdated();
      await fetchConsoleData({
        silent: true,
        selectVol: result.volume.volume_number,
      });
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      setBanner({
        tone: "error",
        text: err instanceof Error ? err.message : "规划下一卷失败，请重试。",
      });
    } finally {
      if (!controller.signal.aborted) {
        setPlanningNext(false);
      }
    }
  };

  // -------------------------------------------------------------------------
  // Render states
  // -------------------------------------------------------------------------

  if (loading && !data) {
    return (
      <div className="flex items-center justify-center rounded-[24px] border border-slate-200/80 bg-white py-16 text-sm text-slate-500">
        <Loader2 className="mr-2 h-4 w-4 animate-spin text-accent" />
        正在加载多卷控制台...
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-[24px] border border-rose-200 bg-rose-50 px-5 py-4 text-sm text-rose-700">
        <div className="flex items-center gap-2">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
        <button
          type="button"
          onClick={() => void fetchConsoleData()}
          className={btnCompactSecondary}
        >
          <RefreshCw className="h-3.5 w-3.5" />
          重新加载
        </button>
      </div>
    );
  }

  const recommended = data?.recommended_next_volume;
  const previewStartCh = recommended?.start_chapter ?? 1;
  const clampedBuilderCount = Math.max(
    5,
    Math.min(40, Number.isFinite(nextNumChapters) ? Math.round(nextNumChapters) : 15)
  );
  const previewEndCh = previewStartCh + clampedBuilderCount - 1;

  const statusMeta =
    VOLUME_STATUS_META[selectedVolume?.status ?? "planning"] ??
    VOLUME_STATUS_META.planning;
  const debtRatePct = Math.round(
    (selectedVolume?.debt_stats.settlement_rate ?? 0) * 100
  );

  return (
    <div className="space-y-5">
      {/* Top Bar: Volume Selector + Action */}
      <section className="rounded-[24px] border border-slate-200/80 bg-white p-5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-accent/10 text-accent">
              <Layers className="h-4 w-4" />
            </div>
            <div>
              <h3 className="text-base font-semibold text-ink">多卷创作控制台</h3>
              <p className="text-xs text-slate-500 tabular-nums">
                共 {data?.total_volumes ?? 0} 卷 · 已写{" "}
                {data?.total_written_chapters ?? 0} /{" "}
                {data?.total_planned_chapters ?? 0} 章
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void fetchConsoleData({ silent: true })}
              disabled={refreshing}
              className={btnCompactSecondary}
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`}
              />
              刷新
            </button>
            <button
              type="button"
              onClick={handleToggleBuilder}
              className={btnCompactPrimary}
            >
              <Plus className="h-3.5 w-3.5" />
              开启下一卷
            </button>
          </div>
        </div>

        {/* Horizontal Volume Pills */}
        <div className="mt-4 flex items-center gap-2 overflow-x-auto pb-1">
          {volumes.map((vol) => {
            const isActive =
              selectedVolume?.volume_number === vol.volume_number;
            const meta =
              VOLUME_STATUS_META[vol.status] ?? VOLUME_STATUS_META.planning;
            return (
              <button
                key={vol.volume_number}
                type="button"
                onClick={() => {
                  setSelectedVolNum(vol.volume_number);
                  setSettleOpen(false);
                  setChapterFilter("all");
                }}
                className={`inline-flex shrink-0 items-center gap-2 rounded-xl border px-3.5 py-2 text-xs font-semibold transition whitespace-nowrap cursor-pointer ${
                  isActive
                    ? "border-accent bg-accent text-white shadow-sm"
                    : "border-slate-200 bg-shell/50 text-slate-700 hover:border-slate-300 hover:bg-white"
                }`}
              >
                <span
                  className={`h-2 w-2 rounded-full ${
                    isActive ? "bg-white" : meta.dot
                  }`}
                />
                <span>{formatVolumePillLabel(vol)}</span>
                <span
                  className={`rounded-full px-2 py-0.5 text-[11px] tabular-nums ${
                    isActive
                      ? "bg-white/20 text-white"
                      : "bg-white text-slate-500 ring-1 ring-slate-200/80"
                  }`}
                >
                  {vol.written_chapters}/{vol.planned_chapters}
                </span>
              </button>
            );
          })}

          {volumes.length === 0 && (
            <div className="rounded-xl border border-dashed border-slate-200 bg-shell/40 px-4 py-2 text-xs text-slate-500">
              当前尚未划分分卷，点击右上角「开启下一卷」快速规划首卷大纲。
            </div>
          )}
        </div>
      </section>

      {/* Feedback Banner */}
      {banner && (
        <div
          className={`flex items-start justify-between gap-3 rounded-2xl border px-4 py-3 text-xs leading-5 ${
            banner.tone === "error"
              ? "border-rose-200 bg-rose-50 text-rose-700"
              : banner.tone === "success"
                ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                : "border-sky-200 bg-sky-50 text-sky-800"
          }`}
        >
          <div className="flex items-start gap-2">
            {banner.tone === "error" ? (
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            ) : (
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
            )}
            <span>{banner.text}</span>
          </div>
          <button
            type="button"
            onClick={() => setBanner(null)}
            className="shrink-0 rounded-lg p-1 opacity-70 hover:opacity-100"
            aria-label="关闭提示"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Inline Next-Volume Builder Panel */}
      {builderOpen && (
        <section className="rounded-[24px] border border-accent/30 bg-gradient-to-br from-white via-white to-accent/[0.03] p-5 shadow-sm">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-accent" />
              <h4 className="text-base font-semibold text-ink">
                规划并开启第 {recommended?.next_volume_number ?? volumes.length + 1}{" "}
                卷
              </h4>
            </div>
            <button
              type="button"
              onClick={() => setBuilderOpen(false)}
              className="rounded-lg p-1 text-slate-400 transition hover:bg-slate-100 hover:text-slate-600"
              aria-label="收起新卷规划面板"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div className="mt-4 grid gap-4 md:grid-cols-2">
            <div>
              <label className={labelCls}>卷标题（可选）</label>
              <input
                type="text"
                value={nextTitle}
                onChange={(e) => setNextTitle(e.target.value)}
                placeholder={
                  recommended?.suggested_title
                    ? `留空默认「${recommended.suggested_title}」`
                    : "如：第二卷 · 暗涌京华"
                }
                className={inputCls}
              />
            </div>

            <div>
              <label className={labelCls}>规划章数（5–40 章）</label>
              <div className="flex items-center gap-2">
                <input
                  type="number"
                  min={5}
                  max={40}
                  value={nextNumChapters}
                  onChange={(e) => {
                    const val = Number(e.target.value);
                    setNextNumChapters(Number.isFinite(val) ? val : 15);
                  }}
                  className={inputCls + " max-w-[110px] tabular-nums"}
                />
                <div className="flex flex-wrap items-center gap-1.5">
                  {[10, 15, 20, 30].map((preset) => (
                    <button
                      key={preset}
                      type="button"
                      onClick={() => setNextNumChapters(preset)}
                      className={`rounded-lg border px-2.5 py-1.5 text-xs font-semibold tabular-nums whitespace-nowrap transition ${
                        clampedBuilderCount === preset
                          ? "border-accent bg-accent/10 text-accent"
                          : "border-slate-200 bg-white text-slate-600 hover:bg-shell"
                      }`}
                    >
                      {preset} 章
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <div className="md:col-span-2">
              <label className={labelCls}>本卷核心矛盾（可选）</label>
              <textarea
                rows={2}
                value={nextConflict}
                onChange={(e) => setNextConflict(e.target.value)}
                placeholder="描述本卷主要对抗势力、主角面临的新困境或谜团升级..."
                className={inputCls}
              />
            </div>

            <div className="md:col-span-2">
              <label className={labelCls}>本卷核心目标（可选）</label>
              <input
                type="text"
                value={nextGoal}
                onChange={(e) => setNextGoal(e.target.value)}
                placeholder="一句话概括本卷收束时要达成的阶段胜利或格局转折"
                className={inputCls}
              />
            </div>
          </div>

          {/* Range & Inheritance Preview */}
          <div className="mt-4 rounded-2xl border border-slate-200/80 bg-shell/60 p-3.5 text-xs text-slate-600">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
              <span className="font-semibold text-ink tabular-nums">
                章节区间：第 {previewStartCh}–{previewEndCh} 章（共{" "}
                {clampedBuilderCount} 章，预计增加{" "}
                {(clampedBuilderCount * 2500).toLocaleString()} 字目标）
              </span>
              {latestVolume && (
                <span className="text-slate-500">
                  承接自第 {latestVolume.volume_number} 卷
                </span>
              )}
            </div>

            {(inheritedPreview.milestones.length > 0 ||
              inheritedPreview.debts.length > 0) && (
              <div className="mt-2.5 space-y-1.5 border-t border-slate-200/70 pt-2.5">
                {inheritedPreview.milestones.length > 0 && (
                  <p className="text-slate-600">
                    <span className="font-semibold text-amber-700">
                      自动继承关键/重要里程碑（{inheritedPreview.milestones.length}
                      ）：
                    </span>
                    {inheritedPreview.milestones.slice(0, 3).join("；")}
                  </p>
                )}
                {inheritedPreview.debts.length > 0 && (
                  <p className="text-slate-600">
                    <span className="font-semibold text-sky-700">
                      自动带入上卷未结债务（{inheritedPreview.debts.length}）：
                    </span>
                    {inheritedPreview.debts.slice(0, 3).join("；")}
                  </p>
                )}
              </div>
            )}
          </div>

          <div className="mt-4 flex flex-wrap items-center justify-end gap-2">
            <button
              type="button"
              onClick={() => setBuilderOpen(false)}
              disabled={planningNext}
              className={btnSecondary}
            >
              取消
            </button>
            <button
              type="button"
              onClick={() => void handlePlanNextVolume()}
              disabled={planningNext}
              className={btnPrimary}
            >
              {planningNext ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  正在生成新卷大纲...
                </>
              ) : (
                <>
                  <Sparkles className="h-4 w-4" />
                  生成并开启第{" "}
                  {recommended?.next_volume_number ?? volumes.length + 1} 卷
                </>
              )}
            </button>
          </div>
        </section>
      )}

      {/* Selected Volume Detail Workspace */}
      {selectedVolume && (
        <>
          {/* Volume Hero Card */}
          <section className="rounded-[24px] border border-slate-200/80 bg-gradient-to-br from-white via-white to-shell/70 p-6 shadow-sm">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="min-w-0 flex-1 space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded-full bg-accent/10 px-2.5 py-0.5 text-xs font-semibold text-accent whitespace-nowrap tabular-nums">
                    第 {selectedVolume.volume_number} 卷
                  </span>
                  <span
                    className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold ring-1 whitespace-nowrap ${statusMeta.pill}`}
                  >
                    <span className={`h-1.5 w-1.5 rounded-full ${statusMeta.dot}`} />
                    {statusMeta.label}
                  </span>
                  <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-600 whitespace-nowrap tabular-nums">
                    第 {selectedVolume.start_chapter}–{selectedVolume.end_chapter} 章
                  </span>
                </div>

                <h4 className="text-xl font-bold text-ink">
                  {selectedVolume.title}
                </h4>

                {selectedVolume.core_conflict && (
                  <p className="text-sm leading-6 text-slate-600">
                    <span className="font-semibold text-ink">核心矛盾：</span>
                    {selectedVolume.core_conflict}
                  </p>
                )}
                {(() => {
                  const goalText =
                    selectedVolume.resolution ||
                    (selectedVolume.volume_goal !== selectedVolume.core_conflict
                      ? selectedVolume.volume_goal
                      : "");
                  if (!goalText) return null;
                  return (
                    <p className="text-sm leading-6 text-slate-600">
                      <span className="font-semibold text-ink">收束目标：</span>
                      {goalText}
                    </p>
                  );
                })()}
              </div>

              {/* Hero Actions */}
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={handleOpenSettle}
                  className={btnSecondary + " whitespace-nowrap"}
                >
                  <Scale className="h-4 w-4 text-accent" />
                  {selectedVolume.settlement_report
                    ? "重新结算复盘"
                    : "卷末结算复盘"}
                </button>

                {nextUnwrittenChapter ? (
                  <button
                    type="button"
                    onClick={() =>
                      onStartLiveWrite?.(nextUnwrittenChapter.chapter_number)
                    }
                    disabled={!onStartLiveWrite}
                    className={btnPrimary + " whitespace-nowrap"}
                  >
                    <PenLine className="h-4 w-4" />
                    流式续写第 {nextUnwrittenChapter.chapter_number} 章
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={handleToggleBuilder}
                    className={btnPrimary + " whitespace-nowrap"}
                  >
                    <Plus className="h-4 w-4" />
                    本卷已写满 · 开启下一卷
                  </button>
                )}
              </div>
            </div>

            {/* KPI Row */}
            <div className="mt-5 grid grid-cols-2 gap-3 md:grid-cols-4">
              <div className="rounded-2xl border border-slate-100 bg-white/90 px-4 py-3">
                <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
                  本卷章节
                </p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-ink whitespace-nowrap">
                  {selectedVolume.written_chapters} /{" "}
                  {selectedVolume.planned_chapters} 章
                </p>
              </div>
              <div className="rounded-2xl border border-slate-100 bg-white/90 px-4 py-3">
                <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
                  完成进度
                </p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-ink whitespace-nowrap">
                  {selectedVolume.progress_pct}%
                </p>
              </div>
              <div className="rounded-2xl border border-slate-100 bg-white/90 px-4 py-3">
                <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
                  本卷字数
                </p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-ink whitespace-nowrap">
                  {selectedVolume.total_words.toLocaleString()} 字
                </p>
              </div>
              <div className="rounded-2xl border border-slate-100 bg-white/90 px-4 py-3">
                <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
                  叙事里程碑
                </p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-ink whitespace-nowrap">
                  {selectedVolume.milestones_completed} /{" "}
                  {selectedVolume.milestones_total}
                </p>
              </div>
            </div>

            {/* Progress Bar */}
            <div className="mt-4 h-2 overflow-hidden rounded-full bg-slate-100">
              <div
                className="h-full rounded-full bg-accent transition-all duration-300"
                style={{ width: `${selectedVolume.progress_pct}%` }}
              />
            </div>

            {/* Inline Volume Settlement Form */}
            {settleOpen && (
              <div className="mt-4 rounded-2xl border border-accent/25 bg-white p-4 shadow-sm">
                <div className="flex items-center justify-between gap-2">
                  <p className="text-sm font-semibold text-ink">
                    第 {selectedVolume.volume_number} 卷末结算确认
                  </p>
                  <button
                    type="button"
                    onClick={() => setSettleOpen(false)}
                    className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                    aria-label="关闭结算表单"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
                <p className="mt-1 text-xs text-slate-500">
                  将汇总本卷字数、债务核销率，并将未完成的关键/重要里程碑与待处理债务标记为可继承至下一卷。
                </p>
                <div className="mt-3">
                  <label className={labelCls}>卷末收束钩子（可选，留空自动提取）</label>
                  <input
                    type="text"
                    value={settleHook}
                    onChange={(e) => setSettleHook(e.target.value)}
                    placeholder="如：青萍山庄覆灭前夜，一枚刻着旧皇族徽记的玉玦浮出水面..."
                    className={inputCls}
                  />
                </div>
                <div className="mt-3 flex flex-wrap items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setSettleOpen(false)}
                    disabled={settling}
                    className={btnCompactSecondary}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleConfirmSettle()}
                    disabled={settling}
                    className={btnCompactPrimary}
                  >
                    {settling ? (
                      <>
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        结算中...
                      </>
                    ) : (
                      <>
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        确认执行卷末结算
                      </>
                    )}
                  </button>
                </div>
              </div>
            )}
          </section>

          {/* Milestones & Per-Volume Debt Panel */}
          <div className="grid gap-5 lg:grid-cols-3">
            {/* Milestones Panel (2 cols) */}
            <section className="rounded-[24px] border border-slate-200/80 bg-white p-5 lg:col-span-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Flag className="h-4 w-4 text-accent" />
                  <h4 className="text-base font-semibold text-ink">
                    卷级叙事里程碑
                  </h4>
                </div>
                <span className="text-xs font-medium text-slate-500 tabular-nums">
                  已完成 {selectedVolume.milestones_completed} /{" "}
                  {selectedVolume.milestones_total}
                </span>
              </div>

              {selectedVolume.milestones.length > 0 ? (
                <ul className="mt-4 space-y-2.5">
                  {selectedVolume.milestones.map((m) => {
                    const st =
                      MILESTONE_STATUS_META[m.status] ??
                      MILESTONE_STATUS_META.pending;
                    const prio =
                      MILESTONE_PRIORITY_META[m.priority] ??
                      MILESTONE_PRIORITY_META.normal;
                    const rangeText =
                      Array.isArray(m.target_chapter_range) &&
                      m.target_chapter_range.length >= 2
                        ? `第 ${m.target_chapter_range[0]}–${m.target_chapter_range[1]} 章`
                        : "";
                    return (
                      <li
                        key={m.milestone_id}
                        className="rounded-2xl border border-slate-100 bg-shell/40 px-4 py-3"
                      >
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <p className="min-w-0 flex-1 text-sm font-medium leading-6 text-ink">
                            {m.description || "未命名里程碑"}
                          </p>
                          <div className="flex flex-wrap items-center gap-1.5">
                            {m.inherited_from_volume != null && (
                              <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] font-semibold text-indigo-700 whitespace-nowrap">
                                继承自第 {m.inherited_from_volume} 卷
                              </span>
                            )}
                            <span
                              className={`rounded-full px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap ${prio.cls}`}
                            >
                              {prio.label}
                            </span>
                            <span
                              className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap ${st.cls}`}
                            >
                              {st.label}
                            </span>
                          </div>
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-center gap-3 text-xs text-slate-500 tabular-nums">
                          {rangeText && <span>目标区间：{rangeText}</span>}
                          {m.completed_at_chapter != null && (
                            <span className="text-emerald-700">
                              兑现于第 {m.completed_at_chapter} 章
                            </span>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <div className="mt-4 rounded-2xl border border-dashed border-slate-200 bg-shell/30 px-4 py-8 text-center text-xs text-slate-500">
                  本卷暂无显式叙事里程碑；新规划的分卷将自动生成阶段里程碑并继承上卷关键目标。
                </div>
              )}
            </section>

            {/* Debt Settlement Summary Card (1 col) */}
            <section className="rounded-[24px] border border-slate-200/80 bg-white p-5">
              <div className="flex items-center gap-2">
                <Compass className="h-4 w-4 text-accent" />
                <h4 className="text-base font-semibold text-ink">
                  本卷债务核销
                </h4>
              </div>

              <div className="mt-4 flex items-baseline justify-between">
                <span className="text-xs text-slate-500">债务核销率</span>
                <span className="text-2xl font-bold tabular-nums text-ink">
                  {debtRatePct}%
                </span>
              </div>
              <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-100">
                <div
                  className="h-full rounded-full bg-emerald-500 transition-all duration-300"
                  style={{ width: `${debtRatePct}%` }}
                />
              </div>

              <div className="mt-4 grid grid-cols-2 gap-2.5">
                <div className="rounded-xl bg-emerald-50/70 px-3 py-2.5">
                  <p className="text-[11px] font-medium text-emerald-700">
                    已兑现
                  </p>
                  <p className="mt-0.5 text-base font-semibold tabular-nums text-emerald-900">
                    {selectedVolume.debt_stats.fulfilled}
                  </p>
                </div>
                <div className="rounded-xl bg-amber-50/70 px-3 py-2.5">
                  <p className="text-[11px] font-medium text-amber-700">
                    待处理
                  </p>
                  <p className="mt-0.5 text-base font-semibold tabular-nums text-amber-900">
                    {selectedVolume.debt_stats.pending}
                  </p>
                </div>
                <div className="rounded-xl bg-rose-50/70 px-3 py-2.5">
                  <p className="text-[11px] font-medium text-rose-700">
                    已逾期
                  </p>
                  <p className="mt-0.5 text-base font-semibold tabular-nums text-rose-900">
                    {selectedVolume.debt_stats.overdue}
                  </p>
                </div>
                <div className="rounded-xl bg-slate-100/80 px-3 py-2.5">
                  <p className="text-[11px] font-medium text-slate-600">
                    本卷总计
                  </p>
                  <p className="mt-0.5 text-base font-semibold tabular-nums text-ink">
                    {selectedVolume.debt_stats.total}
                  </p>
                </div>
              </div>
            </section>
          </div>

          {/* Saved Settlement Report Card */}
          {selectedVolume.settlement_report && (
            <section className="rounded-[24px] border border-emerald-200/80 bg-gradient-to-br from-emerald-50/50 via-white to-white p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                  <h4 className="text-base font-semibold text-ink">
                    第 {selectedVolume.volume_number} 卷 · 结算复盘报告
                  </h4>
                </div>
                {selectedVolume.settlement_report.settled_at && (
                  <span className="inline-flex items-center gap-1 text-xs text-slate-500 tabular-nums">
                    <Clock className="h-3.5 w-3.5" />
                    {formatTimestamp(selectedVolume.settlement_report.settled_at)}
                  </span>
                )}
              </div>

              {selectedVolume.settlement_report.volume_hook && (
                <div className="mt-3 rounded-2xl border border-emerald-200/70 bg-white px-4 py-3">
                  <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-emerald-700">
                    卷末收束钩子
                  </p>
                  <p className="mt-1 text-sm leading-6 text-ink">
                    {selectedVolume.settlement_report.volume_hook}
                  </p>
                </div>
              )}

              <div className="mt-3 grid gap-3 sm:grid-cols-3">
                <div className="rounded-xl border border-slate-100 bg-white px-3.5 py-2.5 text-xs">
                  <span className="text-slate-500">里程碑结算</span>
                  <p className="mt-1 font-semibold tabular-nums text-ink">
                    完成 {Number(selectedVolume.settlement_report.milestones_completed ?? 0)} ·
                    逾期 {Number(selectedVolume.settlement_report.milestones_overdue ?? 0)} ·
                    继承下卷 {Number(selectedVolume.settlement_report.milestones_inherited ?? 0)}
                  </p>
                </div>
                <div className="rounded-xl border border-slate-100 bg-white px-3.5 py-2.5 text-xs">
                  <span className="text-slate-500">债务核销</span>
                  <p className="mt-1 font-semibold tabular-nums text-ink">
                    {Number(selectedVolume.settlement_report.debts_fulfilled ?? 0)} /{" "}
                    {Number(selectedVolume.settlement_report.debts_total ?? 0)}（
                    {Math.round(
                      Number(selectedVolume.settlement_report.settlement_rate ?? 0) *
                        100
                    )}
                    %）
                  </p>
                </div>
                <div className="rounded-xl border border-slate-100 bg-white px-3.5 py-2.5 text-xs">
                  <span className="text-slate-500">卷产出统计</span>
                  <p className="mt-1 whitespace-nowrap font-semibold tabular-nums text-ink">
                    {Number(
                      selectedVolume.settlement_report.written_chapters ??
                        selectedVolume.written_chapters ??
                        0
                    )}
                    /
                    {Number(
                      selectedVolume.settlement_report.planned_chapters ??
                        selectedVolume.planned_chapters ??
                        0
                    )}{" "}
                    章 ·{" "}
                    {Number(
                      selectedVolume.settlement_report.total_words ??
                        selectedVolume.total_words ??
                        0
                    ).toLocaleString()}{" "}
                    字
                  </p>
                </div>
              </div>

              {(selectedVolume.settlement_report.open_debts_to_carry?.length ??
                0) > 0 && (
                <div className="mt-3 rounded-2xl border border-amber-200/70 bg-amber-50/40 px-4 py-3">
                  <p className="text-xs font-semibold text-amber-800">
                    带入下一卷的未了结债务（
                    {selectedVolume.settlement_report.open_debts_to_carry.length}
                    ）
                  </p>
                  <ul className="mt-1.5 list-disc space-y-1 pl-4 text-xs leading-5 text-slate-700">
                    {selectedVolume.settlement_report.open_debts_to_carry.map(
                      (debt, idx) => (
                        <li key={idx}>{debt}</li>
                      )
                    )}
                  </ul>
                </div>
              )}
            </section>
          )}

          {/* Interactive Volume Chapter Grid */}
          <section className="rounded-[24px] border border-slate-200/80 bg-white p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h4 className="text-base font-semibold text-ink">
                  本卷章节矩阵
                </h4>
                <p className="mt-0.5 text-xs text-slate-500 tabular-nums">
                  共 {selectedVolume.chapters.length} 章 · 点击直接进入正文读写或流式撰写
                </p>
              </div>

              <div className="inline-flex items-center rounded-xl border border-slate-200 bg-shell/60 p-1">
                {(
                  [
                    { key: "all", label: "全部" },
                    { key: "written", label: "已写" },
                    { key: "unwritten", label: "待写" },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => setChapterFilter(item.key)}
                    className={`rounded-lg px-2.5 py-1 text-xs font-semibold whitespace-nowrap transition ${
                      chapterFilter === item.key
                        ? "bg-white text-accent shadow-sm"
                        : "text-slate-500 hover:text-ink"
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>

            {filteredChapters.length > 0 ? (
              <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
                {filteredChapters.map((ch) => {
                  const moodCls =
                    MOOD_BADGE_STYLES[ch.mood] ?? "bg-slate-100 text-slate-600";
                  const paddedNum = String(ch.chapter_number).padStart(3, "0");
                  return (
                    <div
                      key={ch.chapter_number}
                      className={`group flex flex-col justify-between rounded-2xl border p-3.5 transition ${
                        ch.written
                          ? "border-slate-200/90 bg-white hover:border-accent/40 hover:shadow-sm"
                          : "border-dashed border-slate-200 bg-shell/30 hover:border-accent/40 hover:bg-white"
                      }`}
                    >
                      <div>
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5">
                            <span className="font-mono text-xs font-bold tabular-nums text-slate-400">
                              #{paddedNum}
                            </span>
                            <span
                              className={`rounded-full px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap ${moodCls}`}
                            >
                              {ch.mood || "蓄力"}
                            </span>
                          </div>

                          <div className="flex items-center gap-1.5">
                            {ch.published && (
                              <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[10px] font-semibold text-indigo-700 whitespace-nowrap">
                                已发布
                              </span>
                            )}
                            <span
                              className={`rounded-full px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap tabular-nums ${
                                ch.written
                                  ? "bg-emerald-50 text-emerald-700"
                                  : "bg-slate-100 text-slate-500"
                              }`}
                            >
                              {ch.written
                                ? `${ch.word_count.toLocaleString()} 字`
                                : "待写"}
                            </span>
                          </div>
                        </div>

                        <p className="mt-2 truncate text-sm font-semibold text-ink">
                          {ch.title}
                        </p>
                        {ch.goal && (
                          <p className="mt-1 line-clamp-2 text-xs leading-5 text-slate-500">
                            {ch.goal}
                          </p>
                        )}
                      </div>

                      <div className="mt-3 flex items-center justify-end gap-2 border-t border-slate-100 pt-2.5">
                        {ch.written ? (
                          <button
                            type="button"
                            onClick={() => onOpenChapter?.(ch.chapter_number)}
                            disabled={!onOpenChapter}
                            className={btnCompactSecondary}
                          >
                            <BookOpen className="h-3.5 w-3.5 text-accent" />
                            正文读写
                            <ChevronRight className="h-3 w-3" />
                          </button>
                        ) : (
                          <>
                            {onOpenChapter && (
                              <button
                                type="button"
                                onClick={() => onOpenChapter(ch.chapter_number)}
                                className={btnCompactSecondary}
                              >
                                查看大纲
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() =>
                                onStartLiveWrite?.(ch.chapter_number)
                              }
                              disabled={!onStartLiveWrite}
                              className={btnCompactPrimary}
                            >
                              <PenLine className="h-3.5 w-3.5" />
                              流式撰写
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="mt-4 rounded-2xl border border-dashed border-slate-200 bg-shell/30 px-4 py-8 text-center text-xs text-slate-500">
                当前筛选条件下暂无章节。
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
