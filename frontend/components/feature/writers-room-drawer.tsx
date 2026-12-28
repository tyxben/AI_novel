"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { BookOpen, AlertTriangle, Sparkles, RefreshCw, X, Loader2 } from "lucide-react";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";
import { formatSeverityLabel, formatStyleLabel } from "@/lib/labels";

const ISSUE_TYPE_LABELS: Record<string, string> = {
  outline: "大纲级冲突",
  outline_conflict: "大纲级冲突",
  continuity: "连贯性问题",
  consistency: "设定一致性",
  character: "人物设定",
  timeline: "时间线",
  foreshadowing: "伏笔线索",
  pacing: "节奏结构",
  chapter_structure: "章节结构",
  prose: "文风语域",
  prose_register: "书面质感",
  narrative_immersion: "叙事沉浸",
  dialogue: "对话质感",
  trope_overuse: "桥段重复",
  style_overuse: "套话高频",
  brief_fulfillment: "任务书兑现",
  world_consistency: "世界观设定",
};

const DIMENSION_LABELS: Record<string, string> = {
  prose_register: "书面质感",
  narrative_immersion: "叙事沉浸",
  dialogue: "对话鲜活",
  pacing: "节奏推进",
  character_consistency: "人物一致",
  character: "人物塑造",
  world_consistency: "世界观一致",
  consistency: "设定一致",
  continuity: "跨章衔接",
  chapter_structure: "章节结构",
  hook: "章末钩子",
  trope_overuse: "桥段去重",
  style_overuse: "高频套话",
  brief_fulfillment: "大纲兑现",
  repetition: "重复表达",
  ai_flavor: "AI 腔调",
  foreshadowing: "伏笔回收",
  tension: "戏剧张力",
  emotion: "情绪感染",
};

const ROUTE_LABELS: Record<string, string> = {
  pass: "直接通过",
  accept: "通过落盘",
  writeback: "通过落盘",
  state_writeback: "通过落盘",
  line_editor: "精修润色",
  polish: "精修润色",
  prose_polish: "精修润色",
  chapter_planner: "重排节拍",
  replan: "重排节拍",
  restructure: "重构章节",
  rewrite: "退回重写",
  review: "深度审稿",
  deep_review: "深度审稿",
};

function formatIssueTypeLabel(type?: string): string {
  const raw = (type ?? "").trim();
  if (!raw) return "大纲事项";
  return ISSUE_TYPE_LABELS[raw] ?? ISSUE_TYPE_LABELS[raw.toLowerCase()] ?? raw;
}

function formatDimensionLabel(dim?: string): string {
  const raw = (dim ?? "").trim();
  if (!raw) return "综合维度";
  return DIMENSION_LABELS[raw] ?? DIMENSION_LABELS[raw.toLowerCase()] ?? raw;
}

function formatRouteLabel(route?: string): string {
  const raw = (route ?? "").trim();
  if (!raw) return "自动路由";
  return ROUTE_LABELS[raw] ?? ROUTE_LABELS[raw.toLowerCase()] ?? raw;
}

interface HandoffItem {
  chapter_number?: number;
  end_time?: string;
  end_location?: string;
  unresolved_moment?: string;
  chapter_summary?: string;
  beat_signature?: {
    beats?: string[];
    scene_type?: string;
  };
}

interface OutlineIssueItem {
  chapter_number?: number;
  type?: string;
  severity?: string;
  reason?: string;
}

interface DecisionItem {
  agent?: string;
  step?: string;
  decision?: string;
  reason?: string;
  data?: {
    flagged_spans?: Array<{ paras?: string; axis?: string; prob_yes?: number }>;
    uncertain_dimensions?: string[];
    failed_dimensions?: string[];
    passed_count?: number;
    total_latency_ms?: number;
    latency_ms?: number;
    prob_yes?: number;
    zone?: string;
    jev_triage?: {
      recommended_route?: string;
      confidence?: number;
      latency_ms?: number;
    } | null;
  };
}

interface WritersRoomTelemetry {
  novel_id: string;
  title: string;
  style_name: string;
  style_bible?: {
    narrative_pov?: string;
    register_style?: string;
    dialogue_style?: string;
    voice_description?: string;
  };
  chapter_handoffs: Record<string, HandoffItem>;
  outline_level_issues: OutlineIssueItem[];
  replan_counts: Record<string, number>;
  recent_decisions: DecisionItem[];
}

export function WritersRoomDrawer({
  novelId,
  open,
  onClose,
}: {
  novelId: string;
  open: boolean;
  onClose: () => void;
}) {
  const [mounted, setMounted] = useState(false);
  const [data, setData] = useState<WritersRoomTelemetry | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    setMounted(true);
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  const loadTelemetry = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      const safeId = encodeURIComponent(novelId);
      const res = await fetch(`${API_BASE}/api/novels/${safeId}/writers-room`, {
        signal: controller.signal,
        headers: {
          ...getStoredApiKeysHeader(),
        },
        cache: "no-store",
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = await res.json();
      if (!controller.signal.aborted) {
        setData(json);
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (!controller.signal.aborted) {
        setError(e instanceof Error ? e.message : "加载编剧室数据失败");
      }
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [novelId]);

  useEffect(() => {
    if (!open) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCloseRef.current();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  useEffect(() => {
    if (!open) {
      abortRef.current?.abort();
      setLoading(false);
      return;
    }
    loadTelemetry();
    return () => {
      abortRef.current?.abort();
    };
  }, [open, loadTelemetry]);

  if (!open || !mounted || typeof document === "undefined") return null;

  const handoffKeys = Object.keys(data?.chapter_handoffs ?? {}).sort(
    (a, b) => Number(a) - Number(b)
  );
  const hasStyleBible = Boolean(
    data?.style_bible?.narrative_pov ||
      data?.style_bible?.register_style ||
      data?.style_bible?.dialogue_style ||
      data?.style_bible?.voice_description
  );
  const replanEntries = Object.entries(data?.replan_counts ?? {}).filter(
    ([, count]) => Number(count) > 0
  );

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/30 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label="Writers' Room 编剧室状态"
      onClick={onClose}
    >
      <div
        className="flex h-full w-full max-w-xl flex-col bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-accent" />
            <h2 className="text-base font-semibold text-ink">
              Writers&apos; Room 编剧室状态
            </h2>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={loadTelemetry}
              disabled={loading}
              className="rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:bg-slate-50 disabled:opacity-50"
              title="刷新"
              aria-label="刷新编剧室状态"
            >
              <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:bg-slate-50"
              title="关闭"
              aria-label="关闭编剧室抽屉"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto px-5 py-4 text-sm">
          {error && (
            <div className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
              {error}
            </div>
          )}

          {loading && !data && (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-slate-50/60 py-16 text-slate-500">
              <Loader2 className="mb-2.5 h-6 w-6 animate-spin text-accent" />
              <p className="text-xs">正在加载编剧室场记板与审稿轨迹...</p>
            </div>
          )}

          {data && (
            <>
              {/* StyleBible */}
              <section className="rounded-2xl border border-slate-200 p-4">
                <div className="mb-2 flex items-center justify-between">
                  <span className="font-medium text-ink">文风圣经 (StyleBible)</span>
                  <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs text-slate-600">
                    {data.style_name ? formatStyleLabel(data.style_name) : "自动推导"}
                  </span>
                </div>
                <div className="space-y-1.5 text-xs text-slate-600">
                  {data.style_bible?.narrative_pov && (
                    <p><strong>视角：</strong>{data.style_bible.narrative_pov}</p>
                  )}
                  {data.style_bible?.register_style && (
                    <p><strong>语域：</strong>{data.style_bible.register_style}</p>
                  )}
                  {data.style_bible?.dialogue_style && (
                    <p><strong>对话：</strong>{data.style_bible.dialogue_style}</p>
                  )}
                  {!hasStyleBible && (
                    <p className="text-slate-400">暂无 StyleBible 详情</p>
                  )}
                </div>
              </section>

              {/* Chapter Handoffs */}
              <section className="rounded-2xl border border-slate-200 p-4">
                <div className="mb-2 flex items-center justify-between">
                  <span className="flex items-center gap-1.5 font-medium text-ink">
                    <BookOpen className="h-4 w-4 text-accent" />
                    跨章场记板 ({handoffKeys.length} 章)
                  </span>
                  {replanEntries.length > 0 && (
                    <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] text-indigo-700">
                      触发重规划：{replanEntries.map(([ch, c]) => `Ch${ch}×${c}`).join(" ")}
                    </span>
                  )}
                </div>
                {handoffKeys.length === 0 ? (
                  <p className="text-xs text-slate-400">尚未生成场记板记录</p>
                ) : (
                  <div className="space-y-2.5">
                    {handoffKeys.slice(-8).map((k) => {
                      const h = data.chapter_handoffs[k];
                      return (
                        <div key={k} className="rounded-xl bg-slate-50 p-3 text-xs">
                          <div className="flex items-center justify-between font-medium text-ink">
                            <span>第 {k} 章定格</span>
                            <span className="text-slate-500">
                              {[h.end_time, h.end_location].filter(Boolean).join(" · ") || "—"}
                            </span>
                          </div>
                          {h.unresolved_moment && (
                            <p className="mt-1 text-slate-600">钩子：{h.unresolved_moment}</p>
                          )}
                          {h.beat_signature?.beats && h.beat_signature.beats.length > 0 && (
                            <div className="mt-1.5 flex flex-wrap gap-1">
                              {h.beat_signature.beats.map((b, i) => (
                                <span
                                  key={i}
                                  className="rounded bg-white px-1.5 py-0.5 text-[11px] text-slate-600 ring-1 ring-slate-200"
                                >
                                  {b}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>

              {/* Outline Level Issues */}
              <section className="rounded-2xl border border-slate-200 p-4">
                <div className="mb-2 flex items-center gap-1.5 font-medium text-ink">
                  <AlertTriangle className="h-4 w-4 text-amber-500" />
                  卷级大纲待办 ({data.outline_level_issues.length})
                </div>
                {data.outline_level_issues.length === 0 ? (
                  <p className="text-xs text-slate-400">暂无大纲级设定矛盾</p>
                ) : (
                  <ul className="space-y-1.5 text-xs text-slate-600">
                    {data.outline_level_issues.slice(-10).map((it, idx) => (
                      <li key={idx} className="rounded-lg bg-amber-50/60 px-2.5 py-1.5">
                        <span className="font-medium text-amber-800">
                          第{it.chapter_number ?? "?"}章 · {formatIssueTypeLabel(it.type)}（
                          {formatSeverityLabel(it.severity)}）
                        </span>{" "}
                        {it.reason}
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              {/* Recent Engine Decisions + System One Radar Badges */}
              <section className="rounded-2xl border border-slate-200 p-4">
                <div className="mb-2 flex items-center justify-between">
                  <span className="font-medium text-ink">
                    近期精修、审稿回流与 System One 雷达 ({data.recent_decisions.length})
                  </span>
                </div>
                {data.recent_decisions.length === 0 ? (
                  <p className="text-xs text-slate-400">暂无记录</p>
                ) : (
                  <div className="space-y-2 text-xs text-slate-600">
                    {data.recent_decisions.slice(-12).reverse().map((d, idx) => {
                      const isGate = Boolean(
                        d.step?.startsWith("decision_gate") || d.data?.jev_triage
                      );
                      const spans = d.data?.flagged_spans ?? [];
                      const failedDims = d.data?.failed_dimensions ?? [];
                      const uncDims = d.data?.uncertain_dimensions ?? [];
                      const jevTriage = d.data?.jev_triage;
                      const latencyMs =
                        d.data?.total_latency_ms ?? d.data?.latency_ms ?? jevTriage?.latency_ms;
                      return (
                        <div
                          key={idx}
                          className={`rounded-xl px-2.5 py-2 ${
                            isGate
                              ? "border border-indigo-100 bg-indigo-50/40"
                              : "bg-slate-50"
                          }`}
                        >
                          <div className="flex items-start justify-between gap-2">
                            <div>
                              <span className="font-medium text-ink">
                                [{d.agent || d.step}]
                              </span>{" "}
                              {d.decision}
                            </div>
                            {typeof latencyMs === "number" && (
                              <span className="shrink-0 rounded bg-white px-1.5 py-0.5 text-[10px] text-slate-500 ring-1 ring-slate-200">
                                {Math.round(latencyMs)}ms
                              </span>
                            )}
                          </div>
                          {(spans.length > 0 ||
                            failedDims.length > 0 ||
                            uncDims.length > 0 ||
                            jevTriage?.recommended_route) && (
                            <div className="mt-1.5 flex flex-wrap gap-1">
                              {spans.map((sp, i) => (
                                <span
                                  key={`sp-${i}`}
                                  className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-800"
                                >
                                  第{sp.paras}段 · {formatDimensionLabel(sp.axis)}
                                </span>
                              ))}
                              {failedDims.map((dim) => (
                                <span
                                  key={`f-${dim}`}
                                  className="rounded bg-rose-100 px-1.5 py-0.5 text-[10px] font-medium text-rose-700"
                                >
                                  高风险：{formatDimensionLabel(dim)}
                                </span>
                              ))}
                              {uncDims.map((dim) => (
                                <span
                                  key={`u-${dim}`}
                                  className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-700 ring-1 ring-amber-200"
                                >
                                  重点深查：{formatDimensionLabel(dim)}
                                </span>
                              ))}
                              {jevTriage?.recommended_route && (
                                <span className="rounded bg-indigo-100 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700">
                                  智能路由：{formatRouteLabel(jevTriage.recommended_route)} (
                                  {Math.round((jevTriage.confidence ?? 0) * 100)}%)
                                </span>
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>
            </>
          )}
        </div>
      </div>
    </div>,
    document.body
  );
}
