"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useQueryClient } from "@tanstack/react-query";
import {
  api,
  API_BASE,
  getStoredApiKeysHeader,
  type ReconcileDebtsResponse,
} from "@/lib/api-client";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  BookOpen,
  CheckCheck,
  CheckCircle2,
  Cpu,
  FileCheck2,
  Flame,
  Info,
  Layers,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  TrendingUp,
  UserX,
  Wand2,
  X,
} from "lucide-react";

// ---------------------------------------------------------------------------
// Backend Contract Types (100% aligned with editorial_routes.py)
// ---------------------------------------------------------------------------

export interface VolumePacingPoint {
  chapter_number: number;
  title: string;
  word_count: number;
  dialogue_ratio: number;
  tension_score: number;
  hook_score: number;
  ai_tic_count: number;
  active_characters: string[];
}

export interface MissingCharacterAlert {
  name: string;
  role: string;
  first_chapter: number | null;
  last_chapter: number | null;
  appearances_count: number;
  absent_since_last: number;
  max_gap: number;
  severity: "high" | "medium" | "low" | string;
  message: string;
}

export interface ConsistencyAlert {
  type: string;
  severity: "high" | "medium" | "low" | string;
  chapter_number?: number;
  chapters?: number[];
  character?: string;
  death_chapter?: number;
  title: string;
  message: string;
  suggestion?: string;
}

export interface UnfulfilledDebtItem {
  id: string;
  description: string;
  source_chapter: number | null;
  status: string;
  urgency: "high" | "medium" | "low" | string;
  source: string;
}

export interface D1VolumeAuditInfo {
  used: boolean;
  latency_ms: number;
  scores: {
    pacing_engaging?: number;
    power_consistent?: number;
    character_coherent?: number;
    volume_quality?: number;
  };
  error?: string;
}

export interface VolumeHealthAuditReport {
  novel_id: string;
  title: string;
  chapter_range: {
    start: number;
    end: number | null;
  };
  chapters_audited: number;
  total_words: number;
  health_score: number;
  pacing_curve: VolumePacingPoint[];
  missing_characters: MissingCharacterAlert[];
  consistency_alerts: ConsistencyAlert[];
  unfulfilled_debts: UnfulfilledDebtItem[];
  d1_audit?: D1VolumeAuditInfo;
  recommendations: string[];
  audited_at: string;
}

interface VolumeAuditGetResponse {
  status: string;
  exists: boolean;
  report: VolumeHealthAuditReport | null;
}

interface VolumeAuditPostResponse {
  status: string;
  report: VolumeHealthAuditReport;
}

export type GoldenThreeDimensionKey =
  | "opening_hook"
  | "conflict_speed"
  | "protagonist_imprint"
  | "chapter_end_hook"
  | "prose_craft";

export type GoldenThreeDimensions = Record<GoldenThreeDimensionKey, number>;

export interface GoldenThreeIssue {
  dimension: GoldenThreeDimensionKey | string;
  severity: "high" | "medium" | "low" | string;
  message: string;
  suggestion: string;
}

export interface GoldenThreeChapterMetrics {
  chapter_number: number;
  title: string;
  word_count: number;
  overall_score: number;
  dimensions: GoldenThreeDimensions;
  issues: GoldenThreeIssue[];
  opening_excerpt: string;
  ending_excerpt: string;
}

export interface GoldenThreeDiagnosis {
  novel_id: string;
  chapters_analyzed: number[];
  overall_score: number;
  dimensions_avg: GoldenThreeDimensions;
  chapters: GoldenThreeChapterMetrics[];
  used_decision_gate: boolean;
  top_priorities: string[];
}

interface GoldenThreeGetResponse {
  status: string;
  diagnosis: GoldenThreeDiagnosis;
}

export interface GoldenThreeABVariant {
  id: "variant_a" | "variant_b" | string;
  label: string;
  style_summary: string;
  full_text: string;
  word_count: number;
  overall_score: number;
  score_delta: number;
  dimensions: GoldenThreeDimensions;
  dimension_deltas: GoldenThreeDimensions;
  issues: GoldenThreeIssue[];
}

export interface GoldenThreeABResult {
  novel_id: string;
  chapter_number: number;
  title: string;
  focus: string;
  generation_mode: "llm" | "offline_rule" | string;
  original: {
    full_text: string;
    word_count: number;
    overall_score: number;
    dimensions: GoldenThreeDimensions;
    issues: GoldenThreeIssue[];
  };
  variants: GoldenThreeABVariant[];
  recommended_variant: "variant_a" | "variant_b" | string;
}

interface GoldenThreeABPostResponse {
  status: string;
  result: GoldenThreeABResult;
}

interface GoldenThreeApplyPostResponse {
  status: string;
  applied: {
    status: string;
    chapter_number: number;
    word_count: number;
    backup_created: boolean;
    backup_path: string;
    new_metrics: GoldenThreeChapterMetrics;
  };
}

export interface EditorialStudioPanelProps {
  novelId: string;
  novelTitle?: string;
  totalChapters?: number;
}

type StudioSubTab = "volume_audit" | "golden_three";
type PolishFocusKey =
  | "opening_hook"
  | "conflict_speed"
  | "chapter_end_hook"
  | "prose_craft";

// ---------------------------------------------------------------------------
// Constants & Formatting Helpers
// ---------------------------------------------------------------------------

const DIMENSION_META: Array<{
  key: GoldenThreeDimensionKey;
  label: string;
  shortLabel: string;
}> = [
  { key: "opening_hook", label: "开篇钩子", shortLabel: "开篇钩子" },
  { key: "conflict_speed", label: "冲突前置", shortLabel: "冲突前置" },
  { key: "protagonist_imprint", label: "主角记忆点", shortLabel: "主角记忆点" },
  { key: "chapter_end_hook", label: "章末钩子", shortLabel: "章末钩子" },
  { key: "prose_craft", label: "文风反AI味", shortLabel: "文风反AI味" },
];

const DIMENSION_LABEL_MAP: Record<string, string> = {
  opening_hook: "开篇钩子",
  conflict_speed: "冲突前置",
  protagonist_imprint: "主角记忆点",
  chapter_end_hook: "章末钩子",
  prose_craft: "文风反AI味",
};

function normalizePriorityText(text: string): string {
  return text
    .replace(/开篇抓力/g, "开篇钩子")
    .replace(/冲突速度/g, "冲突前置")
    .replace(/章末留存钩/g, "章末钩子")
    .replace(/文字质感/g, "文风反AI味");
}

const POLISH_FOCUS_OPTIONS: Array<{ value: PolishFocusKey; label: string }> = [
  { value: "opening_hook", label: "开篇300字强钩子" },
  { value: "conflict_speed", label: "冲突前置提速" },
  { value: "chapter_end_hook", label: "章末悬念强化" },
  { value: "prose_craft", label: "去口语化与反AI味" },
];

const ALERT_TYPE_LABELS: Record<string, string> = {
  deceased_resurrection: "已故角色穿帮",
  flat_pacing_streak: "连续节奏平淡",
  ai_flavor_spike: "AI味突增",
  d1_pacing: "128K 节奏预警",
  d1_power_consistency: "128K 战力一致",
  d1_character_coherence: "128K 人物连贯",
  d1_volume_quality: "128K 综合评级",
};

const btnBase =
  "inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition cursor-pointer disabled:cursor-not-allowed disabled:opacity-50";
const btnPrimary = `${btnBase} bg-accent text-white hover:bg-accent/90`;
const btnSecondary = `${btnBase} border border-slate-200 bg-white text-ink hover:bg-shell`;
const inputCls =
  "w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-ink outline-none transition focus:border-accent focus:ring-1 focus:ring-accent/30";

async function extractErrorDetail(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string") return body.detail;
    if (Array.isArray(body?.detail)) {
      return body.detail
        .map((item: { msg?: string }) => item?.msg || JSON.stringify(item))
        .join("；");
    }
    if (body?.detail) return JSON.stringify(body.detail);
    if (typeof body?.message === "string") return body.message;
  } catch {
    // ignore json parse failure
  }
  return `请求失败 (HTTP ${res.status})`;
}

function isAbortError(err: unknown): boolean {
  return (
    err instanceof DOMException && err.name === "AbortError"
  ) || (
    typeof err === "object" &&
    err !== null &&
    "name" in err &&
    (err as { name?: string }).name === "AbortError"
  );
}

function scoreTone(score: number): {
  text: string;
  bg: string;
  bar: string;
  ring: string;
  border: string;
} {
  if (score >= 80) {
    return {
      text: "text-emerald-700",
      bg: "bg-emerald-50",
      bar: "bg-emerald-500",
      ring: "#059669",
      border: "border-emerald-200",
    };
  }
  if (score >= 60) {
    return {
      text: "text-amber-700",
      bg: "bg-amber-50",
      bar: "bg-amber-500",
      ring: "#d97706",
      border: "border-amber-200",
    };
  }
  return {
    text: "text-rose-700",
    bg: "bg-rose-50",
    bar: "bg-rose-500",
    ring: "#e11d48",
    border: "border-rose-200",
  };
}

function severityBadge(severity: string): { label: string; cls: string } {
  const s = (severity || "").toLowerCase();
  if (s === "high") {
    return {
      label: "高优",
      cls: "border-rose-200 bg-rose-50 text-rose-700",
    };
  }
  if (s === "medium") {
    return {
      label: "中优",
      cls: "border-amber-200 bg-amber-50 text-amber-700",
    };
  }
  return {
    label: "提示",
    cls: "border-slate-200 bg-slate-50 text-slate-600",
  };
}

function formatDelta(delta: number): string {
  if (delta > 0) return `+${delta.toFixed(1)}`;
  if (delta < 0) return delta.toFixed(1);
  return "0.0";
}

function deltaChipCls(delta: number): string {
  if (delta > 0.05) return "border-emerald-200 bg-emerald-50 text-emerald-700";
  if (delta < -0.05) return "border-rose-200 bg-rose-50 text-rose-700";
  return "border-slate-200 bg-slate-50 text-slate-600";
}

function formatIsoTime(iso?: string): string {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

function formatChapterRef(alert: ConsistencyAlert): string {
  if (Array.isArray(alert.chapters) && alert.chapters.length > 1) {
    const first = alert.chapters[0];
    const last = alert.chapters[alert.chapters.length - 1];
    return `第 ${first}–${last} 章`;
  }
  if (typeof alert.chapter_number === "number") {
    return `第 ${alert.chapter_number} 章`;
  }
  if (Array.isArray(alert.chapters) && alert.chapters.length === 1) {
    return `第 ${alert.chapters[0]} 章`;
  }
  return "全卷";
}

function extractBackupFilename(backupPath: string | undefined, chapterNum: number): string {
  const fallback = `chapter_${String(chapterNum).padStart(3, "0")}.bak.json`;
  if (!backupPath) return fallback;
  const parts = backupPath.split(/[/\\]/);
  const last = parts[parts.length - 1];
  return last || fallback;
}

// ---------------------------------------------------------------------------
// Subcomponent: Score Ring
// ---------------------------------------------------------------------------

function ScoreRing({ score, size = 56 }: { score: number; size?: number }) {
  const clamped = Math.max(0, Math.min(100, Number.isFinite(score) ? score : 0));
  const strokeWidth = 5;
  const radius = (size - strokeWidth) / 2;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference - (clamped / 100) * circumference;
  const tone = scoreTone(clamped);

  return (
    <div
      className="relative inline-flex shrink-0 items-center justify-center"
      style={{ width: size, height: size }}
    >
      <svg width={size} height={size} className="-rotate-90">
        <circle
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          stroke="#e2e8f0"
          strokeWidth={strokeWidth}
        />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          stroke={tone.ring}
          strokeWidth={strokeWidth}
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={offset}
        />
      </svg>
      <span className={`absolute text-sm font-bold ${tone.text}`}>
        {clamped.toFixed(0)}
      </span>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Subcomponent: Interactive Pure-SVG Pacing & Hook Dual-Line Chart
// ---------------------------------------------------------------------------

function PacingDualLineChart({
  points,
  selectedChapter,
  onSelectChapter,
}: {
  points: VolumePacingPoint[];
  selectedChapter: number | null;
  onSelectChapter: (chapterNumber: number) => void;
}) {
  const width = 760;
  const height = 240;
  const padL = 44;
  const padR = 24;
  const padT = 18;
  const padB = 34;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const gridTicks = [0, 25, 50, 75, 100];

  const coords = useMemo(() => {
    const n = points.length;
    return points.map((pt, idx) => {
      const x = n <= 1 ? padL + plotW / 2 : padL + (idx / (n - 1)) * plotW;
      const tension = Math.max(0, Math.min(100, Number(pt.tension_score) || 0));
      const hook = Math.max(0, Math.min(100, Number(pt.hook_score) || 0));
      const yTension = padT + plotH - (tension / 100) * plotH;
      const yHook = padT + plotH - (hook / 100) * plotH;
      return {
        point: pt,
        x,
        yTension,
        yHook,
      };
    });
  }, [points, padL, padT, plotW, plotH]);

  const activeItem = useMemo(() => {
    if (coords.length === 0) return null;
    if (selectedChapter !== null) {
      const found = coords.find((c) => c.point.chapter_number === selectedChapter);
      if (found) return found;
    }
    return coords[0];
  }, [coords, selectedChapter]);

  if (coords.length === 0) {
    return (
      <div className="rounded-[20px] border border-slate-200 bg-white p-6 text-center text-sm text-slate-500">
        当前范围内暂无章节曲线数据。
      </div>
    );
  }

  const tensionLinePoints = coords
    .map((c) => `${c.x.toFixed(1)},${c.yTension.toFixed(1)}`)
    .join(" ");
  const hookLinePoints = coords
    .map((c) => `${c.x.toFixed(1)},${c.yHook.toFixed(1)}`)
    .join(" ");

  const baselineY = (padT + plotH).toFixed(1);
  const tensionAreaPoints =
    coords.length >= 2
      ? `${coords[0].x.toFixed(1)},${baselineY} ${tensionLinePoints} ${coords[coords.length - 1].x.toFixed(1)},${baselineY}`
      : "";
  const hookAreaPoints =
    coords.length >= 2
      ? `${coords[0].x.toFixed(1)},${baselineY} ${hookLinePoints} ${coords[coords.length - 1].x.toFixed(1)},${baselineY}`
      : "";

  const xLabelStep = Math.max(1, Math.ceil(coords.length / 12));

  return (
    <div className="rounded-[20px] border border-slate-200 bg-white p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="flex items-center gap-2 text-base font-semibold text-ink">
            <TrendingUp className="h-4 w-4 text-accent" />
            情绪张力 &amp; 章末钩子双折线图
          </h3>
          <p className="mt-0.5 text-xs text-slate-500">
            点击或悬停任意章节节点查看单章字数、对话占比、AI 味与出场角色详情
          </p>
        </div>
        <div className="flex items-center gap-4 text-xs font-medium text-slate-600">
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full bg-indigo-600" />
            情绪张力分
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full bg-emerald-600" />
            章末钩子分
          </span>
        </div>
      </div>

      <div className="w-full overflow-x-auto">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="h-auto w-full min-w-[560px] select-none"
          role="img"
          aria-label="情绪张力与章末钩子双折线图"
        >
          <defs>
            <linearGradient id="editorialTensionFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#4f46e5" stopOpacity="0.20" />
              <stop offset="100%" stopColor="#4f46e5" stopOpacity="0.01" />
            </linearGradient>
            <linearGradient id="editorialHookFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#059669" stopOpacity="0.16" />
              <stop offset="100%" stopColor="#059669" stopOpacity="0.01" />
            </linearGradient>
          </defs>

          {/* Horizontal Gridlines & Y-Axis Labels */}
          {gridTicks.map((tick) => {
            const y = padT + plotH - (tick / 100) * plotH;
            return (
              <g key={tick}>
                <line
                  x1={padL}
                  y1={y}
                  x2={width - padR}
                  y2={y}
                  stroke={tick === 0 ? "#cbd5e1" : "#e2e8f0"}
                  strokeDasharray={tick === 0 ? undefined : "3 4"}
                  strokeWidth={1}
                />
                <text
                  x={padL - 8}
                  y={y + 3.5}
                  textAnchor="end"
                  fontSize="10"
                  fill="#64748b"
                >
                  {tick}
                </text>
              </g>
            );
          })}

          {/* Shaded Area Fills (when >= 2 chapters) */}
          {coords.length >= 2 && (
            <>
              <polygon points={tensionAreaPoints} fill="url(#editorialTensionFill)" />
              <polygon points={hookAreaPoints} fill="url(#editorialHookFill)" />
              <polyline
                fill="none"
                stroke="#4f46e5"
                strokeWidth={2.25}
                strokeLinecap="round"
                strokeLinejoin="round"
                points={tensionLinePoints}
              />
              <polyline
                fill="none"
                stroke="#059669"
                strokeWidth={2.25}
                strokeLinecap="round"
                strokeLinejoin="round"
                points={hookLinePoints}
              />
            </>
          )}

          {/* Active Chapter Guide Line */}
          {activeItem && (
            <line
              x1={activeItem.x}
              y1={padT}
              x2={activeItem.x}
              y2={padT + plotH}
              stroke="#94a3b8"
              strokeDasharray="3 3"
              strokeWidth={1.2}
            />
          )}

          {/* Interactive Chapter Nodes & X-Axis Labels */}
          {coords.map((item, idx) => {
            const isSelected =
              activeItem?.point.chapter_number === item.point.chapter_number;
            const showLabel =
              idx === 0 ||
              idx === coords.length - 1 ||
              idx % xLabelStep === 0 ||
              isSelected;
            const hitWidth =
              coords.length <= 1
                ? 48
                : Math.max(14, Math.min(44, plotW / coords.length));

            return (
              <g
                key={item.point.chapter_number}
                className="cursor-pointer"
                onClick={() => onSelectChapter(item.point.chapter_number)}
                onMouseEnter={() => onSelectChapter(item.point.chapter_number)}
              >
                {/* Invisible hit area for effortless clicking/hovering */}
                <rect
                  x={item.x - hitWidth / 2}
                  y={padT}
                  width={hitWidth}
                  height={plotH + 22}
                  fill="transparent"
                />

                {/* Tension dot */}
                {isSelected && (
                  <circle
                    cx={item.x}
                    cy={item.yTension}
                    r={8}
                    fill="#4f46e5"
                    fillOpacity={0.16}
                  />
                )}
                <circle
                  cx={item.x}
                  cy={item.yTension}
                  r={isSelected ? 4.8 : 3.4}
                  fill="#4f46e5"
                  stroke="#ffffff"
                  strokeWidth={1.6}
                />

                {/* Hook dot */}
                {isSelected && (
                  <circle
                    cx={item.x}
                    cy={item.yHook}
                    r={8}
                    fill="#059669"
                    fillOpacity={0.16}
                  />
                )}
                <circle
                  cx={item.x}
                  cy={item.yHook}
                  r={isSelected ? 4.8 : 3.4}
                  fill="#059669"
                  stroke="#ffffff"
                  strokeWidth={1.6}
                />

                {/* X-axis tick label */}
                {showLabel && (
                  <text
                    x={item.x}
                    y={height - 10}
                    textAnchor="middle"
                    fontSize="10"
                    fontWeight={isSelected ? 700 : 500}
                    fill={isSelected ? "#0f172a" : "#64748b"}
                  >
                    第{item.point.chapter_number}章
                  </text>
                )}
              </g>
            );
          })}
        </svg>
      </div>

      {/* Inline Selected-Chapter Detail Strip */}
      {activeItem && (
        <div className="mt-4 rounded-2xl border border-slate-200 bg-shell/70 px-4 py-3">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
            <span className="font-semibold text-ink">
              第 {activeItem.point.chapter_number} 章 · {activeItem.point.title}
            </span>
            <span className="text-slate-500">
              字数{" "}
              <strong className="text-ink">
                {activeItem.point.word_count.toLocaleString()}
              </strong>
            </span>
            <span className="text-indigo-700">
              张力分{" "}
              <strong>{activeItem.point.tension_score.toFixed(1)}</strong>
            </span>
            <span className="text-emerald-700">
              钩子分{" "}
              <strong>{activeItem.point.hook_score.toFixed(1)}</strong>
            </span>
            <span className="text-slate-600">
              对话占比{" "}
              <strong className="text-ink">
                {Math.round((activeItem.point.dialogue_ratio ?? 0) * 100)}%
              </strong>
            </span>
            <span
              className={
                activeItem.point.ai_tic_count >= 5
                  ? "text-rose-700"
                  : activeItem.point.ai_tic_count > 0
                    ? "text-amber-700"
                    : "text-emerald-700"
              }
            >
              AI味计数 <strong>{activeItem.point.ai_tic_count}</strong>
            </span>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs">
            <span className="text-slate-500">出场角色：</span>
            {activeItem.point.active_characters &&
            activeItem.point.active_characters.length > 0 ? (
              activeItem.point.active_characters.map((name) => (
                <span
                  key={name}
                  className="rounded-lg border border-slate-200 bg-white px-2 py-0.5 font-medium text-ink"
                >
                  {name}
                </span>
              ))
            ) : (
              <span className="text-slate-400">未匹配到档案角色</span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main Component: EditorialStudioPanel
// ---------------------------------------------------------------------------

export function EditorialStudioPanel({
  novelId,
  novelTitle,
  totalChapters = 0,
}: EditorialStudioPanelProps) {
  const queryClient = useQueryClient();

  const [subTab, setSubTab] = useState<StudioSubTab>("volume_audit");

  // --- Local d1-2B availability (probed ONLY from /api/settings, never overwritten by historical reports) ---
  const [d1Available, setD1Available] = useState<boolean>(false);
  const [d1StatusChecked, setD1StatusChecked] = useState<boolean>(false);

  // --- Sub-tab 1: Volume Health Audit State ---
  const [startChapter, setStartChapter] = useState<string>("1");
  const [endChapter, setEndChapter] = useState<string>("");
  const [auditUserD1Preference, setAuditUserD1Preference] = useState<boolean | null>(null);
  const auditUseDecisionGate = auditUserD1Preference ?? d1Available;
  const [auditLoading, setAuditLoading] = useState<boolean>(false);
  const [auditRunning, setAuditRunning] = useState<boolean>(false);
  const [auditExists, setAuditExists] = useState<boolean>(false);
  const [auditReport, setAuditReport] = useState<VolumeHealthAuditReport | null>(null);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [auditStaleNotice, setAuditStaleNotice] = useState<boolean>(false);
  const [selectedCurveChapter, setSelectedCurveChapter] = useState<number | null>(null);
  const [reconcilingDebts, setReconcilingDebts] = useState<boolean>(false);
  const [reconcileResult, setReconcileResult] = useState<ReconcileDebtsResponse | null>(null);
  const [reconcileError, setReconcileError] = useState<string | null>(null);

  // --- Sub-tab 2: Golden Three Polish Studio State ---
  const [goldenUserD1Preference, setGoldenUserD1Preference] = useState<boolean | null>(null);
  const goldenUseDecisionGate = goldenUserD1Preference ?? d1Available;
  const goldenUseDecisionGateRef = useRef<boolean>(goldenUseDecisionGate);
  goldenUseDecisionGateRef.current = goldenUseDecisionGate;
  const auditExistsRef = useRef<boolean>(auditExists);
  auditExistsRef.current = auditExists;
  const [goldenLoading, setGoldenLoading] = useState<boolean>(false);
  const [goldenDiagnosis, setGoldenDiagnosis] = useState<GoldenThreeDiagnosis | null>(null);
  const [goldenError, setGoldenError] = useState<string | null>(null);
  const [selectedGoldenChapter, setSelectedGoldenChapter] = useState<number>(1);

  // --- A/B Comparison Lab State ---
  const [abChapter, setAbChapter] = useState<number>(1);
  const [abFocus, setAbFocus] = useState<PolishFocusKey>("opening_hook");
  const [abGenerating, setAbGenerating] = useState<boolean>(false);
  const [abResult, setAbResult] = useState<GoldenThreeABResult | null>(null);
  const [abError, setAbError] = useState<string | null>(null);
  const [showOriginalCompare, setShowOriginalCompare] = useState<boolean>(false);
  const [applyingVariantId, setApplyingVariantId] = useState<string | null>(null);
  const [applyNotice, setApplyNotice] = useState<string | null>(null);

  // AbortController refs for unmount / novelId switch cleanup
  const activeNovelIdRef = useRef<string>(novelId);
  const d1ProbeAbortRef = useRef<AbortController | null>(null);
  const auditGetAbortRef = useRef<AbortController | null>(null);
  const auditPostAbortRef = useRef<AbortController | null>(null);
  const goldenGetAbortRef = useRef<AbortController | null>(null);
  const abPostAbortRef = useRef<AbortController | null>(null);
  const applyPostAbortRef = useRef<AbortController | null>(null);

  const abortAllRequests = useCallback(() => {
    d1ProbeAbortRef.current?.abort();
    auditGetAbortRef.current?.abort();
    auditPostAbortRef.current?.abort();
    goldenGetAbortRef.current?.abort();
    abPostAbortRef.current?.abort();
    applyPostAbortRef.current?.abort();
  }, []);

  // Probe actual d1-2B configuration status from /api/settings so checkboxes never contradict reality
  useEffect(() => {
    d1ProbeAbortRef.current?.abort();
    const controller = new AbortController();
    d1ProbeAbortRef.current = controller;

    fetch(`${API_BASE}/api/settings`, {
      signal: controller.signal,
      cache: "no-store",
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (controller.signal.aborted) return;
        const enabled = Boolean(data?.config?.novel?.decision_gate?.enabled);
        setD1Available(enabled);
        setD1StatusChecked(true);
      })
      .catch((err) => {
        if (isAbortError(err)) return;
        setD1Available(false);
        setD1StatusChecked(true);
      });

    return () => {
      controller.abort();
    };
  }, []);

  // Reset state & abort in-flight requests when novelId changes or on unmount
  useEffect(() => {
    activeNovelIdRef.current = novelId;
    setAuditReport(null);
    setAuditExists(false);
    setAuditError(null);
    setAuditStaleNotice(false);
    setSelectedCurveChapter(null);
    setReconcilingDebts(false);
    setReconcileResult(null);
    setReconcileError(null);
    setGoldenDiagnosis(null);
    setGoldenError(null);
    setSelectedGoldenChapter(1);
    setAbChapter(1);
    setAbResult(null);
    setAbError(null);
    setApplyNotice(null);
    setShowOriginalCompare(false);

    return () => {
      abortAllRequests();
    };
  }, [novelId, abortAllRequests]);

  // Auto-load cached Volume Health Audit on mount / novelId change
  const fetchCachedAudit = useCallback(async () => {
    auditGetAbortRef.current?.abort();
    const controller = new AbortController();
    auditGetAbortRef.current = controller;

    setAuditLoading(true);
    setAuditError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/editorial/volume-audit`,
        { signal: controller.signal }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const data: VolumeAuditGetResponse = await res.json();
      setAuditExists(Boolean(data.exists && data.report));
      setAuditReport(data.report ?? null);
      if (data.report?.pacing_curve?.length) {
        setSelectedCurveChapter(data.report.pacing_curve[0].chapter_number);
      } else {
        setSelectedCurveChapter(null);
      }
    } catch (err) {
      if (isAbortError(err)) return;
      setAuditError(err instanceof Error ? err.message : "加载整卷体检报告失败");
    } finally {
      if (!controller.signal.aborted) {
        setAuditLoading(false);
      }
    }
  }, [novelId]);

  useEffect(() => {
    void fetchCachedAudit();
  }, [fetchCachedAudit]);

  // Run Volume Health Audit (POST)
  const handleRunVolumeAudit = useCallback(async () => {
    const parsedStart = Number.parseInt(startChapter, 10);
    const validStart = Number.isFinite(parsedStart) && parsedStart >= 1 ? parsedStart : 1;
    const trimmedEnd = endChapter.trim();
    const parsedEnd = trimmedEnd ? Number.parseInt(trimmedEnd, 10) : null;

    if (parsedEnd !== null) {
      if (!Number.isFinite(parsedEnd) || parsedEnd < 1) {
        setAuditError("结束章必须为大于等于 1 的整数，或留空表示全卷。");
        return;
      }
      if (parsedEnd < validStart) {
        setAuditError("结束章不能小于起始章。");
        return;
      }
    }

    auditPostAbortRef.current?.abort();
    const controller = new AbortController();
    auditPostAbortRef.current = controller;

    setAuditRunning(true);
    setAuditError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/editorial/volume-audit`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            start_chapter: validStart,
            end_chapter: parsedEnd,
            use_decision_gate: auditUseDecisionGate,
          }),
          signal: controller.signal,
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const data: VolumeAuditPostResponse = await res.json();
      setAuditReport(data.report);
      setAuditExists(true);
      setAuditStaleNotice(false);
      if (data.report?.pacing_curve?.length) {
        setSelectedCurveChapter(data.report.pacing_curve[0].chapter_number);
      } else {
        setSelectedCurveChapter(null);
      }
    } catch (err) {
      if (isAbortError(err)) return;
      setAuditError(err instanceof Error ? err.message : "运行整卷全局体检失败");
    } finally {
      if (!controller.signal.aborted) {
        setAuditRunning(false);
      }
    }
  }, [novelId, startChapter, endChapter, auditUseDecisionGate]);

  // Load Golden Three Diagnosis (GET)
  const fetchGoldenThree = useCallback(
    async (useGate: boolean) => {
      goldenGetAbortRef.current?.abort();
      const controller = new AbortController();
      goldenGetAbortRef.current = controller;

      setGoldenLoading(true);
      setGoldenError(null);
      try {
        const res = await fetch(
          `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/editorial/golden-three?use_decision_gate=${useGate ? "true" : "false"}`,
          { signal: controller.signal }
        );
        if (!res.ok) {
          throw new Error(await extractErrorDetail(res));
        }
        const data: GoldenThreeGetResponse = await res.json();
        setGoldenDiagnosis(data.diagnosis);
        const availableNums = data.diagnosis.chapters.map((c) => c.chapter_number);
        if (availableNums.length > 0) {
          setSelectedGoldenChapter((prev) =>
            availableNums.includes(prev) ? prev : availableNums[0]
          );
          setAbChapter((prev) =>
            availableNums.includes(prev) ? prev : availableNums[0]
          );
        }
      } catch (err) {
        if (isAbortError(err)) return;
        setGoldenError(err instanceof Error ? err.message : "加载黄金三章诊断失败");
      } finally {
        if (!controller.signal.aborted) {
          setGoldenLoading(false);
        }
      }
    },
    [novelId]
  );

  useEffect(() => {
    void fetchGoldenThree(goldenUseDecisionGate);
  }, [fetchGoldenThree, goldenUseDecisionGate]);

  // Listen to background novel task completions to refresh editorial audit & golden-three data
  useEffect(() => {
    const handleNovelUpdated = (e: Event) => {
      const detail = (e as CustomEvent<{ novelId?: string }>).detail;
      if (!detail || detail.novelId !== novelId) return;
      if (auditExistsRef.current) {
        setAuditStaleNotice(true);
      }
      void fetchCachedAudit();
      void fetchGoldenThree(goldenUseDecisionGateRef.current);
    };
    window.addEventListener("ai-novel:novel-updated", handleNovelUpdated);
    return () => {
      window.removeEventListener("ai-novel:novel-updated", handleNovelUpdated);
    };
  }, [novelId, fetchCachedAudit, fetchGoldenThree]);

  // Generate A/B Variants (POST)
  const handleGenerateAB = useCallback(async () => {
    abPostAbortRef.current?.abort();
    const controller = new AbortController();
    abPostAbortRef.current = controller;

    setAbGenerating(true);
    setAbError(null);
    setApplyNotice(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/editorial/golden-three/ab-rewrite`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            chapter_number: abChapter,
            focus: abFocus,
          }),
          signal: controller.signal,
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const data: GoldenThreeABPostResponse = await res.json();
      setAbResult(data.result);
    } catch (err) {
      if (isAbortError(err)) return;
      setAbError(err instanceof Error ? err.message : "生成 A/B 精修版本失败");
    } finally {
      if (!controller.signal.aborted) {
        setAbGenerating(false);
      }
    }
  }, [novelId, abChapter, abFocus]);

  // Apply Selected Variant (POST)
  const handleApplyVariant = useCallback(
    async (variant: GoldenThreeABVariant) => {
      if (!abResult) return;

      applyPostAbortRef.current?.abort();
      const controller = new AbortController();
      applyPostAbortRef.current = controller;

      setApplyingVariantId(variant.id);
      setAbError(null);
      setApplyNotice(null);
      try {
        const res = await fetch(
          `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/editorial/golden-three/apply`,
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              ...getStoredApiKeysHeader(),
            },
            body: JSON.stringify({
              chapter_number: abResult.chapter_number,
              new_text: variant.full_text,
            }),
            signal: controller.signal,
          }
        );
        if (!res.ok) {
          throw new Error(await extractErrorDetail(res));
        }
        const data: GoldenThreeApplyPostResponse = await res.json();
        const bakName = extractBackupFilename(
          data.applied.backup_path,
          data.applied.chapter_number
        );
        setApplyNotice(
          `已写入第 ${data.applied.chapter_number} 章（${data.applied.word_count.toLocaleString()} 字）并自动备份原稿 ${bakName}`
        );
        // Refresh Golden Three diagnosis & invalidate novel/chapter caches
        void fetchGoldenThree(goldenUseDecisionGate);
        queryClient.invalidateQueries({ queryKey: ["novel", novelId] });
        queryClient.invalidateQueries({
          queryKey: ["chapter", novelId, data.applied.chapter_number],
        });
      } catch (err) {
        if (isAbortError(err)) return;
        setAbError(err instanceof Error ? err.message : "写回精修版本失败");
      } finally {
        if (!controller.signal.aborted) {
          setApplyingVariantId(null);
        }
      }
    },
    [abResult, novelId, fetchGoldenThree, goldenUseDecisionGate, queryClient]
  );

  // Reconcile Fulfilled / Stale Debts (POST)
  const handleReconcileDebts = useCallback(async () => {
    const targetNovelId = novelId;
    setReconcilingDebts(true);
    setReconcileError(null);
    try {
      const res = await api.reconcileNovelDebts(targetNovelId, false);

      // Invalidate narrative & volume audit queries across tabs
      queryClient.invalidateQueries({ queryKey: ["narrative-debts", targetNovelId] });
      queryClient.invalidateQueries({ queryKey: ["narrative-overview", targetNovelId] });
      queryClient.invalidateQueries({ queryKey: ["volumes-summary", targetNovelId] });
      queryClient.invalidateQueries({ queryKey: ["novel", targetNovelId] });

      if (activeNovelIdRef.current !== targetNovelId) return;

      setReconcileResult(res);

      // Immediately reflect reconciled debts in current volume audit card & KPI
      const reconciledIds = new Set(
        (res.reconciled_items ?? []).map((item) => item.debt_id)
      );
      if (reconciledIds.size > 0) {
        setAuditReport((prev) =>
          prev
            ? {
                ...prev,
                unfulfilled_debts: prev.unfulfilled_debts.filter(
                  (debt) => !reconciledIds.has(debt.id)
                ),
              }
            : prev
        );
      }
    } catch (err) {
      if (activeNovelIdRef.current !== targetNovelId) return;
      setReconcileError(
        err instanceof Error ? err.message : "智能核销债务失败，请稍后重试。"
      );
    } finally {
      if (activeNovelIdRef.current === targetNovelId) {
        setReconcilingDebts(false);
      }
    }
  }, [novelId, queryClient]);

  // Derived active golden chapter
  const activeGoldenChapterObj = useMemo(() => {
    if (!goldenDiagnosis?.chapters?.length) return null;
    return (
      goldenDiagnosis.chapters.find(
        (c) => c.chapter_number === selectedGoldenChapter
      ) ?? goldenDiagnosis.chapters[0]
    );
  }, [goldenDiagnosis, selectedGoldenChapter]);

  const highAlertCount = useMemo(
    () =>
      (auditReport?.consistency_alerts ?? []).filter(
        (a) => (a.severity || "").toLowerCase() === "high"
      ).length,
    [auditReport]
  );

  const highDebtCount = useMemo(
    () =>
      (auditReport?.unfulfilled_debts ?? []).filter(
        (d) => (d.urgency || "").toLowerCase() === "high"
      ).length,
    [auditReport]
  );

  return (
    <div className="space-y-5">
      {/* Top Studio Header & Segmented Sub-Tab Switcher */}
      <div className="rounded-[20px] border border-slate-200 bg-white p-5">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1.5 rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-xs font-semibold text-indigo-700">
                <Activity className="h-3.5 w-3.5" />
                主编质控工作台
              </span>
              {totalChapters > 0 && (
                <span className="text-xs text-slate-500">
                  {novelTitle ? `《${novelTitle}》 · ` : ""}
                  已写 {totalChapters} 章
                </span>
              )}
            </div>
            <h2 className="mt-1.5 text-lg font-bold text-ink">
              整卷 128K 全局体检 &amp; 黄金三章精修台
            </h2>
            <p className="mt-0.5 text-xs text-slate-500">
              从整卷节奏曲线、配角掉线、设定穿帮到黄金三章五维留存诊断与 A/B 精修落盘的一站式主编审稿工作流
            </p>
          </div>

          {/* Segmented Sub-Tab Switcher */}
          <div className="inline-flex shrink-0 rounded-2xl border border-slate-200 bg-shell p-1">
            <button
              type="button"
              onClick={() => setSubTab("volume_audit")}
              className={`inline-flex items-center gap-2 whitespace-nowrap rounded-xl px-4 py-2 text-sm font-semibold transition cursor-pointer ${
                subTab === "volume_audit"
                  ? "bg-white text-ink shadow-sm"
                  : "text-slate-500 hover:text-ink"
              }`}
            >
              <Activity className="h-4 w-4 shrink-0 text-accent" />
              整卷全局体检（128K）
            </button>
            <button
              type="button"
              onClick={() => setSubTab("golden_three")}
              className={`inline-flex items-center gap-2 whitespace-nowrap rounded-xl px-4 py-2 text-sm font-semibold transition cursor-pointer ${
                subTab === "golden_three"
                  ? "bg-white text-ink shadow-sm"
                  : "text-slate-500 hover:text-ink"
              }`}
            >
              <Sparkles className="h-4 w-4 shrink-0 text-amber-500" />
              黄金三章精修台
            </button>
          </div>
        </div>
      </div>

      {/* ================================================================= */}
      {/* SUB-TAB 1: 整卷全局体检（128K）                                     */}
      {/* ================================================================= */}
      {subTab === "volume_audit" && (
        <div className="space-y-5">
          {/* Control Bar */}
          <div className="rounded-[20px] border border-slate-200 bg-white p-5">
            <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
              <div className="grid grid-cols-2 gap-3 sm:flex sm:flex-wrap sm:items-end">
                <div className="w-full sm:w-28">
                  <label className="mb-1 block text-xs font-semibold uppercase tracking-[0.12em] text-slate-500">
                    起始章
                  </label>
                  <input
                    type="number"
                    min={1}
                    className={inputCls}
                    value={startChapter}
                    onChange={(e) => setStartChapter(e.target.value)}
                    placeholder="1"
                  />
                </div>
                <div className="w-full sm:w-36">
                  <label className="mb-1 block text-xs font-semibold uppercase tracking-[0.12em] text-slate-500">
                    结束章
                  </label>
                  <input
                    type="number"
                    min={1}
                    className={inputCls}
                    value={endChapter}
                    onChange={(e) => setEndChapter(e.target.value)}
                    placeholder="留空 = 全部"
                  />
                </div>
                <div className="col-span-2 flex flex-wrap items-center gap-2 sm:col-span-1">
                  <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-slate-200 bg-shell/60 px-3.5 py-2 text-sm text-ink">
                    <input
                      type="checkbox"
                      checked={auditUseDecisionGate}
                      onChange={(e) => setAuditUserD1Preference(e.target.checked)}
                      className="h-4 w-4 accent-accent"
                    />
                    <span className="whitespace-nowrap">启用本地 d1-2B 128K 全卷审查</span>
                  </label>
                  {d1StatusChecked && !d1Available && (
                    <Link
                      href="/settings"
                      className="inline-flex items-center whitespace-nowrap text-xs font-semibold text-accent underline-offset-2 hover:underline"
                    >
                      前往设置开启 d1-2B
                    </Link>
                  )}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {auditReport?.audited_at && (
                  <span className="text-xs text-slate-400">
                    上次体检：{formatIsoTime(auditReport.audited_at)}
                  </span>
                )}
                <button
                  type="button"
                  onClick={handleRunVolumeAudit}
                  disabled={auditRunning}
                  className={btnPrimary}
                >
                  {auditRunning ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Activity className="h-4 w-4" />
                  )}
                  {auditRunning ? "正在全卷体检..." : "运行整卷全局体检"}
                </button>
              </div>
            </div>

            {auditStaleNotice && auditReport && (
              <div
                role="status"
                className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900"
              >
                <div className="flex items-center gap-2 font-medium">
                  <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" />
                  <span>检测到小说章节有新更新，当前缓存的整卷体检报告可能已过期。</span>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void handleRunVolumeAudit()}
                    disabled={auditRunning}
                    className="rounded-lg bg-amber-600 px-3 py-1 text-xs font-semibold text-white transition hover:bg-amber-700 disabled:opacity-50"
                  >
                    {auditRunning ? "体检中..." : "立即重新体检"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setAuditStaleNotice(false)}
                    className="rounded-lg p-1 text-amber-700 hover:bg-amber-100"
                    aria-label="关闭提醒"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            )}

            {auditError && (
              <div className="mt-4 flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-sm text-rose-700">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>{auditError}</span>
              </div>
            )}
          </div>

          {/* Initial Loading State */}
          {auditLoading && !auditReport && (
            <div className="flex items-center justify-center rounded-[20px] border border-slate-200 bg-white py-16 text-sm text-slate-500">
              <Loader2 className="mr-2 h-5 w-5 animate-spin text-accent" />
              正在读取整卷健康体检缓存...
            </div>
          )}

          {/* Empty State (No Cached Report Yet) */}
          {!auditLoading && !auditReport && !auditExists && (
            <div className="rounded-[20px] border border-dashed border-slate-300 bg-white p-10 text-center">
              <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-indigo-50 text-accent">
                <Activity className="h-6 w-6" />
              </div>
              <h3 className="mt-3 text-base font-semibold text-ink">
                尚未生成整卷健康体检报告
              </h3>
              <p className="mx-auto mt-1.5 max-w-lg text-sm text-slate-500">
                一键扫描全卷章节的情绪张力、章末钩子、配角连续掉线情况、设定穿帮、AI 味波动与未兑现伏笔债务，并支持可选的本地 d1-2B 128K 长上下文复核。
              </p>
              <button
                type="button"
                onClick={handleRunVolumeAudit}
                disabled={auditRunning}
                className={`${btnPrimary} mt-5`}
              >
                {auditRunning ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Activity className="h-4 w-4" />
                )}
                立即运行整卷全局体检
              </button>
            </div>
          )}

          {/* Report Dashboard */}
          {auditReport && (
            <div className="space-y-5">
              {/* 1. KPI Summary Row */}
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
                {/* KPI 1: Health Score */}
                <div className="col-span-2 flex items-center gap-2.5 rounded-[20px] border border-slate-200 bg-white p-4 sm:col-span-1">
                  <ScoreRing score={auditReport.health_score} size={46} />
                  <div className="min-w-0">
                    <p className="whitespace-nowrap text-xs font-semibold text-slate-500">
                      整卷健康分
                    </p>
                    <p className="mt-0.5 whitespace-nowrap text-base font-bold text-ink">
                      {auditReport.health_score.toFixed(1)}
                      <span className="ml-0.5 text-[11px] font-normal text-slate-400">
                        / 100
                      </span>
                    </p>
                    <p className="whitespace-nowrap text-[11px] text-slate-400">
                      {auditReport.total_words.toLocaleString()} 字
                    </p>
                  </div>
                </div>

                {/* KPI 2: Chapters Audited */}
                <div className="rounded-[20px] border border-slate-200 bg-white p-4">
                  <p className="text-xs font-semibold text-slate-500">
                    已检章节数
                  </p>
                  <p className="mt-2 text-2xl font-bold text-ink">
                    {auditReport.pacing_curve.length}
                  </p>
                  <p className="mt-1 text-xs text-slate-400">
                    {auditReport.pacing_curve.length > 0
                      ? `第 ${auditReport.chapter_range.start}–${auditReport.chapter_range.end ?? auditReport.pacing_curve[auditReport.pacing_curve.length - 1].chapter_number} 章`
                      : "暂无已写章节"}
                  </p>
                </div>

                {/* KPI 3: Missing Characters */}
                <div className="rounded-[20px] border border-slate-200 bg-white p-4">
                  <p className="text-xs font-semibold text-slate-500">
                    配角掉线预警
                  </p>
                  <p
                    className={`mt-2 text-2xl font-bold ${
                      auditReport.missing_characters.length > 0
                        ? "text-amber-600"
                        : "text-emerald-600"
                    }`}
                  >
                    {auditReport.missing_characters.length}
                  </p>
                  <p className="mt-1 text-xs text-slate-400">
                    {auditReport.missing_characters.length > 0
                      ? "连续缺席 >= 4 章"
                      : "配角出场均衡"}
                  </p>
                </div>

                {/* KPI 4: Consistency & Pacing Alerts */}
                <div className="rounded-[20px] border border-slate-200 bg-white p-4">
                  <p className="text-xs font-semibold text-slate-500">
                    设定/节奏告警
                  </p>
                  <p
                    className={`mt-2 text-2xl font-bold ${
                      highAlertCount > 0
                        ? "text-rose-600"
                        : auditReport.consistency_alerts.length > 0
                          ? "text-amber-600"
                          : "text-emerald-600"
                    }`}
                  >
                    {auditReport.consistency_alerts.length}
                  </p>
                  <p className="mt-1 text-xs text-slate-400">
                    {highAlertCount > 0
                      ? `含 ${highAlertCount} 条高危告警`
                      : "无高危穿帮"}
                  </p>
                </div>

                {/* KPI 5: Unfulfilled Debts */}
                <div className="rounded-[20px] border border-slate-200 bg-white p-4">
                  <p className="text-xs font-semibold text-slate-500">
                    未兑现伏笔债务
                  </p>
                  <p
                    className={`mt-2 text-2xl font-bold ${
                      highDebtCount > 0
                        ? "text-rose-600"
                        : auditReport.unfulfilled_debts.length > 0
                          ? "text-indigo-600"
                          : "text-emerald-600"
                    }`}
                  >
                    {auditReport.unfulfilled_debts.length}
                  </p>
                  <p className="mt-1 text-xs text-slate-400">
                    {highDebtCount > 0
                      ? `高优先待回收 ${highDebtCount} 条`
                      : "叙事债务可控"}
                  </p>
                </div>
              </div>

              {/* d1-2B 128K Audit Strip */}
              {auditReport.d1_audit?.used ? (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-[20px] border border-indigo-200 bg-indigo-50/50 px-5 py-3.5">
                  <div className="inline-flex items-center gap-2 rounded-full border border-indigo-200 bg-white px-3 py-1 text-xs font-semibold text-indigo-700">
                    <Cpu className="h-3.5 w-3.5" />
                    d1-2B 128K 已审查 ·{" "}
                    {Math.round(auditReport.d1_audit.latency_ms ?? 0)}ms
                  </div>
                  <div className="flex flex-wrap items-center gap-2.5 text-xs">
                    <span className="rounded-xl border border-indigo-100 bg-white px-3 py-1.5 text-slate-600">
                      节奏张弛{" "}
                      <strong className="text-ink">
                        {Math.round(
                          (auditReport.d1_audit.scores?.pacing_engaging ?? 0) * 100
                        )}
                        %
                      </strong>
                    </span>
                    <span className="rounded-xl border border-indigo-100 bg-white px-3 py-1.5 text-slate-600">
                      战力一致{" "}
                      <strong className="text-ink">
                        {Math.round(
                          (auditReport.d1_audit.scores?.power_consistent ?? 0) * 100
                        )}
                        %
                      </strong>
                    </span>
                    <span className="rounded-xl border border-indigo-100 bg-white px-3 py-1.5 text-slate-600">
                      人物连贯{" "}
                      <strong className="text-ink">
                        {Math.round(
                          (auditReport.d1_audit.scores?.character_coherent ?? 0) *
                            100
                        )}
                        %
                      </strong>
                    </span>
                    <span className="rounded-xl border border-indigo-100 bg-white px-3 py-1.5 text-slate-600">
                      综合评级{" "}
                      <strong className="text-indigo-700">
                        {(auditReport.d1_audit.scores?.volume_quality ?? 0).toFixed(
                          2
                        )}{" "}
                        / 4.0
                      </strong>
                    </span>
                  </div>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-[20px] border border-slate-200 bg-shell/60 px-5 py-3 text-xs text-slate-600">
                  <span className="inline-flex items-center gap-2 font-medium text-ink">
                    <Cpu className="h-3.5 w-3.5 text-slate-500" />
                    规则引擎快速体检模式
                  </span>
                  <div className="flex flex-wrap items-center gap-2.5 text-slate-500">
                    <span>
                      在「设置 → System One 决策模型」启用并保存本地 d1-2B 后，即可叠加 128K 全卷语义深度审查
                    </span>
                    <Link
                      href="/settings"
                      className="whitespace-nowrap font-semibold text-accent underline-offset-2 hover:underline"
                    >
                      前往设置开启 d1-2B
                    </Link>
                  </div>
                </div>
              )}

              {/* 2. Interactive Pure-SVG Dual-Line Chart */}
              <PacingDualLineChart
                points={auditReport.pacing_curve}
                selectedChapter={selectedCurveChapter}
                onSelectChapter={setSelectedCurveChapter}
              />

              {/* 3. Two-Column Diagnostic Grid */}
              <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
                {/* Left: Missing Characters */}
                <div className="rounded-[20px] border border-slate-200 bg-white p-5">
                  <div className="mb-3 flex items-center justify-between">
                    <h3 className="flex items-center gap-2 text-base font-semibold text-ink">
                      <UserX className="h-4 w-4 text-amber-600" />
                      配角掉线预警
                    </h3>
                    <span className="rounded-full bg-shell px-2.5 py-0.5 text-xs font-semibold text-slate-600">
                      {auditReport.missing_characters.length} 位
                    </span>
                  </div>

                  {auditReport.missing_characters.length === 0 ? (
                    <div className="flex items-center gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-4 text-sm text-emerald-800">
                      <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                      <span>全卷核心配角出场均衡，无明显掉线角色</span>
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {auditReport.missing_characters.map((mc) => {
                        const sev = severityBadge(mc.severity);
                        return (
                          <div
                            key={`${mc.name}-${mc.last_chapter ?? "none"}`}
                            className="rounded-xl border border-slate-200 bg-shell/50 p-3.5"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-sm font-semibold text-ink">
                                  {mc.name}
                                </span>
                                <span className="rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600">
                                  {mc.role}
                                </span>
                                <span
                                  className={`rounded-md border px-2 py-0.5 text-[11px] font-semibold ${sev.cls}`}
                                >
                                  {sev.label}
                                </span>
                              </div>
                              <div className="flex items-center gap-3 text-xs text-slate-500">
                                <span>
                                  末次出场：
                                  <strong className="text-ink">
                                    {mc.last_chapter !== null
                                      ? `第 ${mc.last_chapter} 章`
                                      : "从未出场"}
                                  </strong>
                                </span>
                                <span className="font-semibold text-amber-700">
                                  连续缺席 {mc.absent_since_last} 章
                                </span>
                              </div>
                            </div>
                            <p className="mt-1.5 text-xs leading-relaxed text-slate-600">
                              {mc.message}
                            </p>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Right: Consistency & Pacing Alerts */}
                <div className="rounded-[20px] border border-slate-200 bg-white p-5">
                  <div className="mb-3 flex items-center justify-between">
                    <h3 className="flex items-center gap-2 text-base font-semibold text-ink">
                      <ShieldAlert className="h-4 w-4 text-rose-600" />
                      设定矛盾与节奏告警
                    </h3>
                    <span className="rounded-full bg-shell px-2.5 py-0.5 text-xs font-semibold text-slate-600">
                      {auditReport.consistency_alerts.length} 条
                    </span>
                  </div>

                  {auditReport.consistency_alerts.length === 0 ? (
                    <div className="flex items-center gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-4 text-sm text-emerald-800">
                      <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                      <span>未检测到设定穿帮、连续平淡段或 AI 味异常突增</span>
                    </div>
                  ) : (
                    <div className="max-h-[420px] space-y-2.5 overflow-y-auto pr-1">
                      {auditReport.consistency_alerts.map((alert, idx) => {
                        const sev = severityBadge(alert.severity);
                        const catLabel =
                          ALERT_TYPE_LABELS[alert.type] ?? alert.type;
                        return (
                          <div
                            key={`${alert.type}-${alert.chapter_number ?? idx}-${idx}`}
                            className="rounded-xl border border-slate-200 bg-shell/50 p-3.5"
                          >
                            <div className="flex flex-wrap items-center gap-2">
                              <span
                                className={`rounded-md border px-2 py-0.5 text-[11px] font-semibold ${sev.cls}`}
                              >
                                {sev.label}
                              </span>
                              <span className="rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600">
                                {catLabel}
                              </span>
                              <span className="text-[11px] font-medium text-indigo-700">
                                {formatChapterRef(alert)}
                              </span>
                            </div>
                            <p className="mt-1.5 text-sm font-semibold text-ink">
                              {alert.title}
                            </p>
                            <p className="mt-1 text-xs leading-relaxed text-slate-600">
                              {alert.message}
                            </p>
                            {alert.suggestion && (
                              <p className="mt-2 rounded-lg border border-slate-200/80 bg-white px-2.5 py-1.5 text-xs text-slate-600">
                                <strong className="text-ink">修订建议：</strong>
                                {alert.suggestion}
                              </p>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>

              {/* 4. Unfulfilled Debts & Actionable Recommendations */}
              <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
                {/* Unfulfilled Debts */}
                <div className="rounded-[20px] border border-slate-200 bg-white p-5">
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <h3 className="flex items-center gap-2 text-base font-semibold text-ink">
                      <Layers className="h-4 w-4 text-indigo-600" />
                      未兑现伏笔与叙事债务
                    </h3>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => void handleReconcileDebts()}
                        disabled={reconcilingDebts}
                        className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-semibold text-ink transition hover:bg-shell cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        {reconcilingDebts ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
                        ) : (
                          <CheckCheck className="h-3.5 w-3.5 text-emerald-600" />
                        )}
                        {reconcilingDebts ? "正在核销..." : "一键智能核销"}
                      </button>
                      <span className="rounded-full bg-shell px-2.5 py-0.5 text-xs font-semibold text-slate-600">
                        {auditReport.unfulfilled_debts.length} 条
                      </span>
                    </div>
                  </div>

                  {reconcileResult && (
                    <div className="mb-3 flex items-start justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 text-xs font-medium text-emerald-800">
                      <div className="flex items-start gap-2">
                        <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600" />
                        <span>
                          已核销 {reconcileResult.fulfilled_count} 条已兑现债务 · 归档{" "}
                          {reconcileResult.abandoned_count} 条重复/过期债 · 剩余{" "}
                          {reconcileResult.remaining_open} 条有效待办
                        </span>
                      </div>
                      <button
                        type="button"
                        onClick={() => setReconcileResult(null)}
                        className="text-emerald-600 hover:text-emerald-800"
                        aria-label="关闭核销提示"
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  )}

                  {reconcileError && (
                    <div className="mb-3 flex items-start justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
                      <div className="flex items-start gap-2">
                        <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                        <span>{reconcileError}</span>
                      </div>
                      <button
                        type="button"
                        onClick={() => setReconcileError(null)}
                        className="text-rose-500 hover:text-rose-700"
                        aria-label="关闭错误提示"
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  )}

                  {auditReport.unfulfilled_debts.length === 0 ? (
                    <div className="flex items-center gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-4 text-sm text-emerald-800">
                      <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                      <span>当前无待回收伏笔或悬而未决的叙事债务</span>
                    </div>
                  ) : (
                    <div className="max-h-[340px] space-y-2.5 overflow-y-auto pr-1">
                      {auditReport.unfulfilled_debts.map((debt) => {
                        const sev = severityBadge(debt.urgency);
                        return (
                          <div
                            key={`${debt.id}-${debt.source_chapter ?? "x"}`}
                            className="rounded-xl border border-slate-200 bg-shell/50 p-3.5"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-2">
                                <span
                                  className={`rounded-md border px-2 py-0.5 text-[11px] font-semibold ${sev.cls}`}
                                >
                                  {sev.label}
                                </span>
                                {debt.source_chapter !== null && (
                                  <span className="text-xs font-medium text-indigo-700">
                                    埋设于第 {debt.source_chapter} 章
                                  </span>
                                )}
                              </div>
                              <span className="text-[11px] text-slate-400">
                                {debt.status} · {debt.source}
                              </span>
                            </div>
                            <p className="mt-1.5 text-xs leading-relaxed text-ink">
                              {debt.description}
                            </p>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Actionable Recommendations */}
                <div className="rounded-[20px] border border-slate-200 bg-white p-5">
                  <div className="mb-3 flex items-center justify-between">
                    <h3 className="flex items-center gap-2 text-base font-semibold text-ink">
                      <FileCheck2 className="h-4 w-4 text-accent" />
                      主编可执行修订建议
                    </h3>
                    <span className="rounded-full bg-shell px-2.5 py-0.5 text-xs font-semibold text-slate-600">
                      {auditReport.recommendations.length} 项
                    </span>
                  </div>
                  <div className="space-y-2.5">
                    {auditReport.recommendations.map((rec, idx) => (
                      <div
                        key={idx}
                        className="flex items-start gap-3 rounded-xl border border-slate-200 bg-shell/50 p-3.5 text-sm leading-relaxed text-ink"
                      >
                        <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-accent/10 text-xs font-bold text-accent">
                          {idx + 1}
                        </span>
                        <span>{rec}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {/* ================================================================= */}
      {/* SUB-TAB 2: 黄金三章精修台                                          */}
      {/* ================================================================= */}
      {subTab === "golden_three" && (
        <div className="space-y-5">
          {/* Top Bar */}
          <div className="rounded-[20px] border border-slate-200 bg-white p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-3">
                <h3 className="flex items-center gap-2 text-base font-semibold text-ink">
                  <Flame className="h-4 w-4 text-amber-500" />
                  黄金三章留存诊断（第 1–3 章）
                </h3>
                {goldenDiagnosis?.used_decision_gate && (
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-xs font-semibold text-indigo-700">
                    <Cpu className="h-3 w-3" />
                    d1-2B 文风已校准
                  </span>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-3">
                <label className="flex cursor-pointer items-center gap-2 whitespace-nowrap rounded-xl border border-slate-200 bg-shell/60 px-3 py-1.5 text-xs font-medium text-ink">
                  <input
                    type="checkbox"
                    checked={goldenUseDecisionGate}
                    onChange={(e) => setGoldenUserD1Preference(e.target.checked)}
                    className="h-3.5 w-3.5 accent-accent"
                  />
                  启用 d1-2B 文风校准
                </label>
                {d1StatusChecked && !d1Available && (
                  <Link
                    href="/settings"
                    className="whitespace-nowrap text-xs font-semibold text-accent underline-offset-2 hover:underline"
                  >
                    前往设置开启 d1-2B
                  </Link>
                )}
                <button
                  type="button"
                  onClick={() => void fetchGoldenThree(goldenUseDecisionGate)}
                  disabled={goldenLoading}
                  className={btnSecondary}
                >
                  {goldenLoading ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <RefreshCw className="h-4 w-4" />
                  )}
                  刷新诊断
                </button>
              </div>
            </div>

            {goldenError && (
              <div className="mt-4 flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-sm text-rose-700">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>{goldenError}</span>
              </div>
            )}
          </div>

          {/* Loading State */}
          {goldenLoading && !goldenDiagnosis && (
            <div className="flex items-center justify-center rounded-[20px] border border-slate-200 bg-white py-16 text-sm text-slate-500">
              <Loader2 className="mr-2 h-5 w-5 animate-spin text-accent" />
              正在执行黄金三章五维留存诊断...
            </div>
          )}

          {goldenDiagnosis && (
            <>
              {/* Overview Bar */}
              <div className="rounded-[20px] border border-slate-200 bg-white p-5 space-y-4">
                <div className="space-y-4">
                  {/* Overall Score Strip */}
                  <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-200 bg-shell/60 px-4 py-3.5">
                    <div className="flex items-center gap-4">
                      <ScoreRing score={goldenDiagnosis.overall_score} size={58} />
                      <div className="min-w-0">
                        <p className="whitespace-nowrap text-xs font-semibold text-slate-500">
                          黄金三章综合分
                        </p>
                        <p className="mt-0.5 whitespace-nowrap text-2xl font-bold tabular-nums text-ink">
                          {goldenDiagnosis.overall_score.toFixed(1)}
                          <span className="ml-1 text-xs font-normal text-slate-400">
                            / 100
                          </span>
                        </p>
                      </div>
                    </div>
                    <p className="whitespace-nowrap rounded-full border border-slate-200/80 bg-white px-3 py-1 text-xs font-medium text-slate-600">
                      {goldenDiagnosis.chapters_analyzed.length > 0
                        ? `已分析第 ${goldenDiagnosis.chapters_analyzed.join("、")} 章`
                        : "暂无前三章正文"}
                    </p>
                  </div>

                  {/* 5-Dimension Average Bars */}
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
                    {DIMENSION_META.map((dim) => {
                      const val = goldenDiagnosis.dimensions_avg?.[dim.key] ?? 0;
                      const tone = scoreTone(val);
                      return (
                        <div
                          key={dim.key}
                          className="rounded-xl border border-slate-200 bg-white p-3"
                        >
                          <div className="flex items-center justify-between gap-2 text-xs">
                            <span className="whitespace-nowrap font-semibold text-slate-600">
                              {dim.label}
                            </span>
                            <span className={`whitespace-nowrap font-bold tabular-nums ${tone.text}`}>
                              {val.toFixed(1)}
                            </span>
                          </div>
                          <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-100">
                            <div
                              className={`h-full rounded-full transition-all ${tone.bar}`}
                              style={{
                                width: `${Math.max(0, Math.min(100, val))}%`,
                              }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Top Priorities Action Strip */}
                {goldenDiagnosis.top_priorities?.length > 0 && (
                  <div className="rounded-2xl border border-amber-200/80 bg-amber-50/60 px-4 py-3">
                    <p className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold text-amber-800">
                      <AlertTriangle className="h-3.5 w-3.5" />
                      主编优先精修建议
                    </p>
                    <ul className="space-y-1 text-xs text-amber-900">
                      {goldenDiagnosis.top_priorities.map((item, idx) => (
                        <li key={idx} className="flex items-start gap-2">
                          <span className="mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500" />
                          <span>{normalizePriorityText(item)}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>

              {/* Chapter Selector Cards (Ch 1 / Ch 2 / Ch 3) */}
              {goldenDiagnosis.chapters.length === 0 ? (
                <div className="rounded-[20px] border border-dashed border-slate-300 bg-white p-8 text-center text-sm text-slate-500">
                  尚未生成第 1–3 章正文，请先在“总览”或“章节”页创作前三章后再来精修。
                </div>
              ) : (
                <>
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                    {[1, 2, 3].map((chNum) => {
                      const chData = goldenDiagnosis.chapters.find(
                        (c) => c.chapter_number === chNum
                      );
                      if (!chData) {
                        return (
                          <div
                            key={chNum}
                            className="rounded-[20px] border border-dashed border-slate-200 bg-shell/40 p-4 text-slate-400"
                          >
                            <p className="text-xs font-semibold">
                              第 {chNum} 章
                            </p>
                            <p className="mt-2 text-sm">尚未生成正文</p>
                          </div>
                        );
                      }

                      const isSelected =
                        activeGoldenChapterObj?.chapter_number === chNum;
                      const tone = scoreTone(chData.overall_score);

                      return (
                        <button
                          key={chNum}
                          type="button"
                          onClick={() => {
                            setSelectedGoldenChapter(chNum);
                            setAbChapter(chNum);
                          }}
                          className={`w-full rounded-[20px] border p-4 text-left transition cursor-pointer ${
                            isSelected
                              ? "border-accent bg-indigo-50/40 ring-2 ring-accent/20"
                              : "border-slate-200 bg-white hover:border-slate-300 hover:bg-shell/40"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-semibold uppercase tracking-[0.12em] text-slate-500">
                              第 {chData.chapter_number} 章
                            </span>
                            <span
                              className={`rounded-full border px-2.5 py-0.5 text-xs font-bold ${tone.border} ${tone.bg} ${tone.text}`}
                            >
                              {chData.overall_score.toFixed(1)} 分
                            </span>
                          </div>
                          <p className="mt-1.5 truncate text-sm font-semibold text-ink">
                            {chData.title}
                          </p>
                          <div className="mt-2.5 flex items-center justify-between text-xs text-slate-500">
                            <span>{chData.word_count.toLocaleString()} 字</span>
                            <span
                              className={
                                chData.issues.length > 0
                                  ? "font-medium text-amber-700"
                                  : "font-medium text-emerald-700"
                              }
                            >
                              {chData.issues.length > 0
                                ? `${chData.issues.length} 项待精修`
                                : "五维达标"}
                            </span>
                          </div>
                        </button>
                      );
                    })}
                  </div>

                  {/* Active Chapter Detailed Breakdown */}
                  {activeGoldenChapterObj && (
                    <div className="rounded-[20px] border border-slate-200 bg-white p-5 space-y-5">
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                        <div>
                          <h4 className="text-base font-semibold text-ink">
                            第 {activeGoldenChapterObj.chapter_number} 章 ·{" "}
                            {activeGoldenChapterObj.title}
                          </h4>
                          <p className="text-xs text-slate-500">
                            当前字数{" "}
                            {activeGoldenChapterObj.word_count.toLocaleString()}{" "}
                            字 · 综合得分{" "}
                            {activeGoldenChapterObj.overall_score.toFixed(1)} / 100
                          </p>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setAbChapter(activeGoldenChapterObj.chapter_number)
                          }
                          className={btnSecondary}
                        >
                          <Wand2 className="h-4 w-4 text-accent" />
                          载入下方 A/B 精修台
                        </button>
                      </div>

                      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
                        {/* Left: 5-Dimension Breakdown */}
                        <div className="space-y-3">
                          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">
                            五维留存拆解
                          </p>
                          {DIMENSION_META.map((dim) => {
                            const score =
                              activeGoldenChapterObj.dimensions?.[dim.key] ?? 0;
                            const tone = scoreTone(score);
                            return (
                              <div key={dim.key} className="space-y-1">
                                <div className="flex items-center justify-between text-xs">
                                  <span className="font-medium text-ink">
                                    {dim.label}
                                  </span>
                                  <span className={`font-bold ${tone.text}`}>
                                    {score.toFixed(1)} / 100
                                  </span>
                                </div>
                                <div className="h-2.5 overflow-hidden rounded-full bg-slate-100">
                                  <div
                                    className={`h-full rounded-full transition-all ${tone.bar}`}
                                    style={{
                                      width: `${Math.max(0, Math.min(100, score))}%`,
                                    }}
                                  />
                                </div>
                              </div>
                            );
                          })}
                        </div>

                        {/* Right: Detected Issues */}
                        <div className="space-y-2.5">
                          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">
                            诊断问题与改写指引
                          </p>
                          {activeGoldenChapterObj.issues.length === 0 ? (
                            <div className="flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50/70 p-4 text-sm text-emerald-800">
                              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                              <span>
                                本章五维表现扎实，可直接通过下方 A/B 实验探索更强爆点写法。
                              </span>
                            </div>
                          ) : (
                            activeGoldenChapterObj.issues.map((issue, idx) => {
                              const sev = severityBadge(issue.severity);
                              return (
                                <div
                                  key={`${issue.dimension}-${idx}`}
                                  className="rounded-xl border border-slate-200 bg-shell/50 p-3"
                                >
                                  <div className="flex items-center gap-2">
                                    <span
                                      className={`rounded-md border px-2 py-0.5 text-[11px] font-semibold ${sev.cls}`}
                                    >
                                      {sev.label}
                                    </span>
                                    <span className="text-xs font-semibold text-ink">
                                      {DIMENSION_LABEL_MAP[issue.dimension] ??
                                        issue.dimension}
                                    </span>
                                  </div>
                                  <p className="mt-1.5 text-xs text-slate-700">
                                    {issue.message}
                                  </p>
                                  <p className="mt-1 text-xs text-slate-500">
                                    <strong className="text-ink">建议：</strong>
                                    {issue.suggestion}
                                  </p>
                                </div>
                              );
                            })
                          )}
                        </div>
                      </div>

                      {/* Opening & Ending Excerpts */}
                      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                        <div className="rounded-2xl border border-slate-200 bg-shell/50 p-4">
                          <p className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold text-slate-600">
                            <BookOpen className="h-3.5 w-3.5 text-accent" />
                            开篇前 280 字摘录
                          </p>
                          <p className="whitespace-pre-wrap text-xs leading-6 text-slate-700">
                            {activeGoldenChapterObj.opening_excerpt || "暂无开篇摘录"}
                          </p>
                        </div>
                        <div className="rounded-2xl border border-slate-200 bg-shell/50 p-4">
                          <p className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold text-slate-600">
                            <BookOpen className="h-3.5 w-3.5 text-emerald-600" />
                            章末 280 字摘录
                          </p>
                          <p className="whitespace-pre-wrap text-xs leading-6 text-slate-700">
                            {activeGoldenChapterObj.ending_excerpt || "暂无章末摘录"}
                          </p>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* A/B 双版本改写对比实验室 */}
                  <div className="rounded-[20px] border border-slate-200 bg-white p-5 space-y-5">
                    <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
                      <div>
                        <h3 className="flex items-center gap-2 text-base font-semibold text-ink">
                          <Wand2 className="h-4 w-4 text-accent" />
                          A/B 双版本改写对比实验室
                        </h3>
                        <p className="mt-0.5 text-xs text-slate-500">
                          同步生成「强冲突快节奏版」与「高沉浸悬念版」两版可直接替换的完整章节稿，按同口径五维打分并展示涨跌差值
                        </p>
                      </div>

                      <div className="flex flex-wrap items-end gap-3">
                        <div className="w-32">
                          <label className="mb-1 block text-xs font-semibold uppercase tracking-[0.12em] text-slate-500">
                            目标章节
                          </label>
                          <select
                            className={inputCls}
                            value={abChapter}
                            onChange={(e) =>
                              setAbChapter(Number(e.target.value) || 1)
                            }
                          >
                            {goldenDiagnosis.chapters.map((ch) => (
                              <option
                                key={ch.chapter_number}
                                value={ch.chapter_number}
                              >
                                第 {ch.chapter_number} 章
                              </option>
                            ))}
                          </select>
                        </div>

                        <div className="w-52">
                          <label className="mb-1 block text-xs font-semibold uppercase tracking-[0.12em] text-slate-500">
                            精修重点
                          </label>
                          <select
                            className={inputCls}
                            value={abFocus}
                            onChange={(e) =>
                              setAbFocus(e.target.value as PolishFocusKey)
                            }
                          >
                            {POLISH_FOCUS_OPTIONS.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        </div>

                        <button
                          type="button"
                          onClick={handleGenerateAB}
                          disabled={abGenerating}
                          className={btnPrimary}
                        >
                          {abGenerating ? (
                            <Loader2 className="h-4 w-4 animate-spin" />
                          ) : (
                            <Sparkles className="h-4 w-4" />
                          )}
                          {abGenerating
                            ? "正在生成双版本..."
                            : "生成 A/B 双版本对比"}
                        </button>
                      </div>
                    </div>

                    {abError && (
                      <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-sm text-rose-700">
                        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                        <span>{abError}</span>
                      </div>
                    )}

                    {applyNotice && (
                      <div className="flex items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm font-medium text-emerald-800">
                        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
                        <span>{applyNotice}</span>
                      </div>
                    )}

                    {abResult && (
                      <div className="space-y-4">
                        {/* Result Meta Strip */}
                        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-shell/60 px-4 py-3 text-xs">
                          <div className="flex flex-wrap items-center gap-2.5">
                            <span className="font-semibold text-ink">
                              第 {abResult.chapter_number} 章《{abResult.title}》
                            </span>
                            <span
                              className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 font-semibold ${
                                abResult.generation_mode === "llm"
                                  ? "border-indigo-200 bg-indigo-50 text-indigo-700"
                                  : "border-slate-300 bg-white text-slate-600"
                              }`}
                            >
                              {abResult.generation_mode === "llm" ? (
                                <>
                                  <Sparkles className="h-3 w-3" />
                                  大模型深度精修
                                </>
                              ) : (
                                <>
                                  <Info className="h-3 w-3" />
                                  离线规则精修模式
                                </>
                              )}
                            </span>
                            <span className="text-slate-500">
                              原稿基线：
                              <strong className="text-ink">
                                {abResult.original.overall_score.toFixed(1)} 分
                              </strong>{" "}
                              · {abResult.original.word_count.toLocaleString()} 字
                            </span>
                          </div>

                          <button
                            type="button"
                            onClick={() =>
                              setShowOriginalCompare((prev) => !prev)
                            }
                            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1 font-semibold text-slate-700 transition hover:bg-shell cursor-pointer"
                          >
                            <BookOpen className="h-3.5 w-3.5" />
                            {showOriginalCompare ? "收起原稿对照" : "展开原稿对照"}
                          </button>
                        </div>

                        {/* Optional Original Text Comparison Box */}
                        {showOriginalCompare && (
                          <div className="rounded-2xl border border-slate-200 bg-slate-50/70 p-4">
                            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                              <span className="text-xs font-semibold text-slate-700">
                                原稿全文对照（{abResult.original.word_count.toLocaleString()} 字 · 综合 {abResult.original.overall_score.toFixed(1)} 分）
                              </span>
                              <div className="flex flex-wrap gap-1.5">
                                {DIMENSION_META.map((dim) => (
                                  <span
                                    key={dim.key}
                                    className="rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-600"
                                  >
                                    {dim.shortLabel}{" "}
                                    {(
                                      abResult.original.dimensions?.[dim.key] ?? 0
                                    ).toFixed(1)}
                                  </span>
                                ))}
                              </div>
                            </div>
                            <div className="max-h-64 overflow-y-auto whitespace-pre-wrap rounded-xl border border-slate-200 bg-white p-3.5 text-sm leading-7 text-slate-700">
                              {abResult.original.full_text}
                            </div>
                          </div>
                        )}

                        {/* Side-by-Side A/B Cards */}
                        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                          {abResult.variants.map((variant, idx) => {
                            const isRecommended =
                              variant.id === abResult.recommended_variant;
                            const isVariantA =
                              variant.id === "variant_a" || idx === 0;
                            const isApplyingThis =
                              applyingVariantId === variant.id;
                            const isApplyingAny = applyingVariantId !== null;

                            return (
                              <div
                                key={variant.id}
                                className={`flex flex-col rounded-[20px] border p-5 ${
                                  isRecommended
                                    ? "border-emerald-300 bg-emerald-50/20"
                                    : "border-slate-200 bg-white"
                                }`}
                              >
                                {/* Card Header */}
                                <div className="flex flex-wrap items-start justify-between gap-2">
                                  <div>
                                    <div className="flex flex-wrap items-center gap-2">
                                      <span
                                        className={`rounded-lg px-2 py-0.5 text-xs font-bold ${
                                          isVariantA
                                            ? "bg-indigo-100 text-indigo-700"
                                            : "bg-slate-800 text-white"
                                        }`}
                                      >
                                        {isVariantA ? "版本 A" : "版本 B"}
                                      </span>
                                      <h4 className="text-sm font-bold text-ink">
                                        {variant.label}
                                      </h4>
                                      {isRecommended && (
                                        <span className="rounded-full border border-emerald-200 bg-emerald-100 px-2.5 py-0.5 text-[11px] font-bold text-emerald-800">
                                          推荐
                                        </span>
                                      )}
                                    </div>
                                    <p className="mt-1.5 text-xs leading-relaxed text-slate-600">
                                      {variant.style_summary}
                                    </p>
                                  </div>

                                  <div className="text-right">
                                    <div className="flex items-center justify-end gap-1.5">
                                      <span className="text-xl font-bold text-ink">
                                        {variant.overall_score.toFixed(1)}
                                      </span>
                                      <span
                                        className={`rounded-full border px-2 py-0.5 text-xs font-bold ${deltaChipCls(variant.score_delta)}`}
                                      >
                                        {formatDelta(variant.score_delta)} 分
                                      </span>
                                    </div>
                                    <p className="mt-0.5 text-[11px] text-slate-400">
                                      {variant.word_count.toLocaleString()} 字
                                    </p>
                                  </div>
                                </div>

                                {/* 5-Dimension Delta Chips */}
                                <div className="mt-3 flex flex-wrap gap-1.5">
                                  {DIMENSION_META.map((dim) => {
                                    const dimScore =
                                      variant.dimensions?.[dim.key] ?? 0;
                                    const dimDelta =
                                      variant.dimension_deltas?.[dim.key] ?? 0;
                                    return (
                                      <span
                                        key={dim.key}
                                        className={`rounded-lg border px-2 py-1 text-[11px] font-medium ${deltaChipCls(dimDelta)}`}
                                      >
                                        {dim.shortLabel} {dimScore.toFixed(1)} (
                                        {formatDelta(dimDelta)})
                                      </span>
                                    );
                                  })}
                                </div>

                                {/* Scrollable Preview */}
                                <div className="mt-3.5 max-h-80 flex-1 overflow-y-auto whitespace-pre-wrap rounded-xl border border-slate-200 bg-shell/50 p-3.5 text-sm leading-7 text-ink">
                                  {variant.full_text}
                                </div>

                                {/* Apply Action Button */}
                                <div className="mt-4 flex items-center justify-between gap-3 border-t border-slate-100 pt-3">
                                  <span className="text-xs text-slate-400">
                                    采纳后自动生成 .bak.json 原稿备份
                                  </span>
                                  <button
                                    type="button"
                                    onClick={() => void handleApplyVariant(variant)}
                                    disabled={isApplyingAny}
                                    className={`${
                                      isRecommended ? btnPrimary : btnSecondary
                                    } shrink-0 whitespace-nowrap`}
                                  >
                                    {isApplyingThis ? (
                                      <Loader2 className="h-4 w-4 animate-spin" />
                                    ) : (
                                      <CheckCircle2 className="h-4 w-4" />
                                    )}
                                    {isApplyingThis
                                      ? "正在写回章节..."
                                      : "采纳此版本写回章节"}
                                  </button>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    )}
                  </div>
                </>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
