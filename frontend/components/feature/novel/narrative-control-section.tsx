"use client";

import { useState, useEffect, useMemo, useRef } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, type ReconcileDebtsResponse } from "@/lib/api-client";
import {
  useNarrativeOverview,
  useNarrativeDebts,
  useStoryArcs,
  useKnowledgeGraph,
  useChapterBrief,
  useVolumesSummary,
} from "@/lib/hooks";
import { Panel } from "@/components/ui/panel";
import {
  Loader2,
  ChevronDown,
  ChevronUp,
  Search,
  Check,
  CheckCheck,
  CheckCircle2,
  AlertCircle,
  X,
} from "lucide-react";
import {
  btnSecondary,
  inputCls,
  tabActive,
  tabInactive,
} from "./shared-styles";

// ─── Narrative Control Section ─────────────────────────────────────────
export const DEBT_TYPE_STYLES: Record<string, { bg: string; text: string; label: string }> = {
  must_pay_next: { bg: "bg-rose-100", text: "text-rose-700", label: "下章必还" },
  pay_within_3: { bg: "bg-amber-100", text: "text-amber-700", label: "3章内还" },
  long_tail: { bg: "bg-sky-100", text: "text-sky-700", label: "长线伏笔" },
};

export const DEBT_STATUS_STYLES: Record<string, { bg: string; border: string }> = {
  pending: { bg: "bg-amber-50", border: "border-amber-200" },
  overdue: { bg: "bg-rose-50", border: "border-rose-200" },
  fulfilled: { bg: "bg-emerald-50", border: "border-emerald-200" },
  abandoned: { bg: "bg-slate-50", border: "border-slate-200" },
};

export const ARC_PHASE_STYLES: Record<string, { bg: string; text: string; label: string }> = {
  setup: { bg: "bg-sky-100", text: "text-sky-700", label: "铺垫" },
  escalation: { bg: "bg-amber-100", text: "text-amber-700", label: "升级" },
  climax: { bg: "bg-rose-100", text: "text-rose-700", label: "高潮" },
  resolution: { bg: "bg-emerald-100", text: "text-emerald-700", label: "收束" },
};

// ─── Knowledge Graph SVG Visualization ──────────────────────────────────
export function KnowledgeGraphVisualization({
  nodes,
  edges,
}: {
  nodes: any[];
  edges: any[];
}) {
  const [positions, setPositions] = useState<
    Record<string, { x: number; y: number }>
  >({});

  const nodeList = useMemo(() => {
    if (nodes.length) return nodes;
    const names = new Set<string>();
    for (const e of edges) {
      const s = e.source ?? e.from ?? "";
      const t = e.target ?? e.to ?? "";
      if (s) names.add(s);
      if (t) names.add(t);
    }
    return [...names].map((n) => ({ id: n, name: n }));
  }, [nodes, edges]);

  // Initialize positions in a circle then run force simulation
  useEffect(() => {
    if (nodeList.length === 0) return;

    const cx = 300,
      cy = 200,
      radius = Math.min(150, 30 + nodeList.length * 10);
    const pos: Record<string, { x: number; y: number }> = {};

    nodeList.forEach((node: any, i: number) => {
      const angle = (2 * Math.PI * i) / nodeList.length;
      const name = node.name ?? node.id ?? String(node);
      pos[name] = {
        x: cx + radius * Math.cos(angle),
        y: cy + radius * Math.sin(angle),
      };
    });

    // Run 50 iterations of simple force layout
    let current = { ...pos };
    const nodeNames = Object.keys(current);

    for (let iter = 0; iter < 50; iter++) {
      const forces: Record<string, { fx: number; fy: number }> = {};
      nodeNames.forEach((n) => (forces[n] = { fx: 0, fy: 0 }));

      // Repulsion between all nodes
      for (let i = 0; i < nodeNames.length; i++) {
        for (let j = i + 1; j < nodeNames.length; j++) {
          const a = nodeNames[i],
            b = nodeNames[j];
          const dx = current[a].x - current[b].x;
          const dy = current[a].y - current[b].y;
          const dist = Math.max(Math.sqrt(dx * dx + dy * dy), 1);
          const force = 5000 / (dist * dist);
          forces[a].fx += (dx / dist) * force;
          forces[a].fy += (dy / dist) * force;
          forces[b].fx -= (dx / dist) * force;
          forces[b].fy -= (dy / dist) * force;
        }
      }

      // Attraction along edges
      for (const edge of edges) {
        const src = edge.source ?? edge.from ?? "";
        const tgt = edge.target ?? edge.to ?? "";
        if (!current[src] || !current[tgt]) continue;
        const dx = current[tgt].x - current[src].x;
        const dy = current[tgt].y - current[src].y;
        const dist = Math.max(Math.sqrt(dx * dx + dy * dy), 1);
        const force = dist * 0.01;
        if (forces[src]) {
          forces[src].fx += (dx / dist) * force;
          forces[src].fy += (dy / dist) * force;
        }
        if (forces[tgt]) {
          forces[tgt].fx -= (dx / dist) * force;
          forces[tgt].fy -= (dy / dist) * force;
        }
      }

      // Center gravity
      nodeNames.forEach((n) => {
        forces[n].fx += (300 - current[n].x) * 0.01;
        forces[n].fy += (200 - current[n].y) * 0.01;
      });

      // Apply forces
      const next: Record<string, { x: number; y: number }> = {};
      nodeNames.forEach((n) => {
        next[n] = {
          x: Math.max(40, Math.min(560, current[n].x + forces[n].fx * 0.3)),
          y: Math.max(40, Math.min(360, current[n].y + forces[n].fy * 0.3)),
        };
      });
      current = next;
    }

    setPositions(current);
  }, [nodeList, edges]);

  const roleColors: Record<string, string> = {
    protagonist: "#6366f1",
    antagonist: "#ef4444",
    supporting: "#0ea5e9",
    mentor: "#f59e0b",
  };

  const edgeElements = edges.map((edge: any, i: number) => {
    const src = edge.source ?? edge.from ?? "";
    const tgt = edge.target ?? edge.to ?? "";
    const rel = edge.relation ?? edge.label ?? edge.type ?? "关联";
    const p1 = positions[src];
    const p2 = positions[tgt];
    if (!p1 || !p2) return null;
    const mx = (p1.x + p2.x) / 2;
    const my = (p1.y + p2.y) / 2;
    return (
      <g key={`edge-${i}`}>
        <line
          x1={p1.x}
          y1={p1.y}
          x2={p2.x}
          y2={p2.y}
          stroke="#cbd5e1"
          strokeWidth={1.5}
        />
        <text
          x={mx}
          y={my - 4}
          textAnchor="middle"
          className="text-[9px]"
          fill="#94a3b8"
        >
          {rel}
        </text>
      </g>
    );
  });

  const nodeElements = nodeList.map((node: any, i: number) => {
    const name = node.name ?? node.id ?? String(node);
    const role = node.role ?? "";
    const pos = positions[name];
    if (!pos) return null;
    const color = roleColors[role] ?? "#64748b";
    return (
      <g key={`node-${i}`}>
        <circle
          cx={pos.x}
          cy={pos.y}
          r={20}
          fill={color}
          opacity={0.15}
          stroke={color}
          strokeWidth={2}
        />
        <text
          x={pos.x}
          y={pos.y + 4}
          textAnchor="middle"
          className="text-xs font-semibold"
          fill={color}
        >
          {name}
        </text>
      </g>
    );
  });

  return (
    <div>
      <svg
        viewBox="0 0 600 400"
        className="w-full rounded-xl border border-slate-200 bg-white"
      >
        {edgeElements}
        {nodeElements}
      </svg>
      {/* Role legend */}
      <div className="mt-2 flex gap-4 justify-center">
        {Object.entries({
          protagonist: "主角",
          antagonist: "反派",
          supporting: "配角",
          mentor: "导师",
        }).map(([k, v]) => (
          <div key={k} className="flex items-center gap-1 text-xs text-slate-500">
            <div
              className="h-2.5 w-2.5 rounded-full border-2"
              style={{ borderColor: roleColors[k], backgroundColor: roleColors[k] + "26" }}
            />
            {v}
          </div>
        ))}
      </div>
    </div>
  );
}

export function NarrativeControlSection({ novelId }: { novelId: string }) {
  const queryClient = useQueryClient();
  const [debtFilter, setDebtFilter] = useState("all");
  const [graphOpen, setGraphOpen] = useState(false);
  const [selectedBriefChapter, setSelectedBriefChapter] = useState<number | null>(null);
  const [reconcilingDebts, setReconcilingDebts] = useState(false);
  const [reconcileResult, setReconcileResult] = useState<ReconcileDebtsResponse | null>(null);
  const [reconcileError, setReconcileError] = useState<string | null>(null);
  const [fulfillError, setFulfillError] = useState<string | null>(null);
  const activeNovelIdRef = useRef(novelId);

  useEffect(() => {
    activeNovelIdRef.current = novelId;
    setReconcilingDebts(false);
    setReconcileResult(null);
    setReconcileError(null);
    setFulfillError(null);
  }, [novelId]);

  const { data: overview, isLoading: overviewLoading } = useNarrativeOverview(novelId);
  const { data: debts, isLoading: debtsLoading } = useNarrativeDebts(novelId, debtFilter);
  const { data: arcs, isLoading: arcsLoading } = useStoryArcs(novelId);
  const { data: graph, isLoading: graphLoading } = useKnowledgeGraph(novelId);
  const { data: volumes, isLoading: volumesLoading } = useVolumesSummary(novelId);
  const { data: brief } = useChapterBrief(novelId, selectedBriefChapter);
  const fulfillDebt = useMutation({
    mutationFn: ({
      debtId,
      chapterNumber,
      note,
    }: {
      debtId: string;
      chapterNumber: number;
      note?: string;
    }) => api.fulfillDebt(novelId, debtId, chapterNumber, note),
    onMutate: () => {
      setFulfillError(null);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["narrative-debts", novelId] });
      queryClient.invalidateQueries({ queryKey: ["narrative-overview", novelId] });
      queryClient.invalidateQueries({ queryKey: ["volumes-summary", novelId] });
    },
    onError: (err) => {
      setFulfillError(
        err instanceof Error ? err.message : "兑现债务失败，请稍后重试。"
      );
    },
  });
  // NOTE: rebuild-narrative feature removed (architecture-rework-2026 Phase 0).

  const handleReconcileDebts = async () => {
    const targetNovelId = novelId;
    setReconcilingDebts(true);
    setReconcileError(null);
    try {
      const res = await api.reconcileNovelDebts(targetNovelId, false);
      queryClient.invalidateQueries({ queryKey: ["narrative-debts", targetNovelId] });
      queryClient.invalidateQueries({ queryKey: ["narrative-overview", targetNovelId] });
      queryClient.invalidateQueries({ queryKey: ["volumes-summary", targetNovelId] });
      queryClient.invalidateQueries({ queryKey: ["novel", targetNovelId] });
      if (activeNovelIdRef.current !== targetNovelId) return;
      setReconcileResult(res);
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
  };

  const debtFilterTabs = [
    { key: "all", label: "全部" },
    { key: "pending", label: "待处理" },
    { key: "overdue", label: "逾期" },
    { key: "fulfilled", label: "已兑现" },
    { key: "abandoned", label: "已归档" },
  ];

  return (
    <div className="space-y-5">
      {/* A. Overview Panel */}
      <Panel title="叙事概览">
        {overviewLoading ? (
          <div className="flex items-center justify-center py-8 text-slate-400">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            加载中...
          </div>
        ) : overview ? (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-center">
              <p className="text-2xl font-bold text-amber-700">{overview.pending_debts ?? 0}</p>
              <p className="mt-1 text-xs font-semibold text-amber-600">待处理债务</p>
            </div>
            <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-center">
              <p className="text-2xl font-bold text-rose-700">{overview.overdue_debts ?? 0}</p>
              <p className="mt-1 text-xs font-semibold text-rose-600">逾期债务</p>
            </div>
            <div className="rounded-xl border border-sky-200 bg-sky-50 p-3 text-center">
              <p className="text-2xl font-bold text-sky-700">{overview.active_arcs ?? 0}</p>
              <p className="mt-1 text-xs font-semibold text-sky-600">活跃弧线</p>
            </div>
            <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-center">
              <p className="text-2xl font-bold text-emerald-700">
                {overview.arc_completion != null ? `${Math.round(overview.arc_completion)}%` : "-"}
              </p>
              <p className="mt-1 text-xs font-semibold text-emerald-600">弧线完成度</p>
            </div>
          </div>
        ) : (
          <p className="py-4 text-center text-sm text-slate-400">暂无叙事数据</p>
        )}
        {/* NOTE: "从已有章节重建叙事数据" 按钮移除（architecture-rework-2026
            Phase 0）— NarrativeRebuildService 已删除，Phase 2/3 合并入
            Verifier + LedgerStore 后再重新提供入口。 */}
      </Panel>

      {/* A2. Volume Settlement Panel */}
      <Panel title="分卷收束">
        {volumesLoading ? (
          <div className="flex items-center justify-center py-6 text-slate-400">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载中...
          </div>
        ) : !volumes || volumes.length === 0 ? (
          <p className="py-4 text-center text-sm text-slate-400">暂无分卷数据</p>
        ) : (
          <div className="space-y-3">
            {volumes.map((vol: any) => {
              const rate = Math.round((vol.settlement_rate ?? 0) * 100);
              const isComplete = rate >= 80;
              return (
                <div key={vol.volume_number} className="rounded-xl border border-slate-200 p-3">
                  <div className="flex items-center justify-between">
                    <div>
                      <span className="text-sm font-semibold text-ink">
                        第{vol.volume_number}卷: {vol.title || "未命名"}
                      </span>
                      <span className="ml-2 text-xs text-slate-400">
                        第{vol.start_chapter}-{vol.end_chapter}章
                      </span>
                    </div>
                    <span className={`text-xs font-semibold ${isComplete ? "text-emerald-600" : "text-amber-600"}`}>
                      {rate}% 收束
                    </span>
                  </div>
                  {/* Settlement progress bar */}
                  <div className="mt-2 h-2 rounded-full bg-slate-100">
                    <div
                      className={`h-2 rounded-full transition-all ${isComplete ? "bg-emerald-500" : "bg-amber-400"}`}
                      style={{ width: `${rate}%` }}
                    />
                  </div>
                  <div className="mt-1 flex justify-between text-[10px] text-slate-400">
                    <span>{vol.debts_fulfilled ?? 0} 已兑现</span>
                    <span>{vol.debts_pending ?? 0} 待处理</span>
                    <span>共 {vol.debts_total ?? 0} 债务</span>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </Panel>

      {/* B. Debts Panel */}
      <Panel title="叙事债务">
        {/* Filter tabs & Reconcile action */}
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap gap-2">
            {debtFilterTabs.map((tab) => (
              <button
                key={tab.key}
                onClick={() => setDebtFilter(tab.key)}
                className={debtFilter === tab.key ? tabActive : tabInactive}
              >
                {tab.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={() => void handleReconcileDebts()}
            disabled={reconcilingDebts}
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-ink transition hover:bg-shell cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
          >
            {reconcilingDebts ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
            ) : (
              <CheckCheck className="h-3.5 w-3.5 text-emerald-600" />
            )}
            {reconcilingDebts ? "正在核销..." : "一键智能核销"}
          </button>
        </div>

        {reconcileResult && (
          <div className="mb-4 flex items-start justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 text-xs font-medium text-emerald-800">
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
          <div className="mb-4 flex items-start justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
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

        {fulfillError && (
          <div className="mb-4 flex items-start justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
            <div className="flex items-start gap-2">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{fulfillError}</span>
            </div>
            <button
              type="button"
              onClick={() => setFulfillError(null)}
              className="text-rose-500 hover:text-rose-700"
              aria-label="关闭兑现错误提示"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {debtsLoading ? (
          <div className="flex items-center justify-center py-8 text-slate-400">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            加载中...
          </div>
        ) : (debts?.debts ?? debts ?? []).length === 0 ? (
          <p className="py-6 text-center text-sm text-slate-400">暂无叙事债务</p>
        ) : (() => {
          const debtList = debts?.debts ?? debts ?? [];
          const maxDebtChapter = debtList.reduce(
            (max: number, item: any) => Math.max(max, Number(item?.source_chapter) || 0),
            0
          );
          return (
            <div className="rounded-xl border border-slate-200">
              {/* Fixed header */}
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 text-[11px] uppercase tracking-wider text-slate-400">
                  <tr>
                    <th className="px-3 py-2 w-8">状态</th>
                    <th className="px-3 py-2 w-16">类型</th>
                    <th className="px-3 py-2 w-14">来源</th>
                    <th className="px-3 py-2">描述</th>
                    <th className="px-3 py-2 w-14">操作</th>
                  </tr>
                </thead>
              </table>
              {/* Scrollable body */}
              <div className="max-h-[280px] overflow-y-auto">
                <table className="w-full text-left text-xs">
                  <tbody className="divide-y divide-slate-100">
                    {debtList.map((debt: any, idx: number) => {
                      const typeStyle = DEBT_TYPE_STYLES[debt.debt_type] ?? DEBT_TYPE_STYLES.long_tail;
                      const targetDebtId = debt.debt_id || debt.id;
                      return (
                        <tr key={targetDebtId ?? idx} className="hover:bg-slate-50 transition-colors">
                          <td className="px-3 py-1.5 w-8">
                            <span
                              className={`inline-block h-2 w-2 rounded-full ${
                                debt.status === "fulfilled"
                                  ? "bg-emerald-500"
                                  : debt.status === "overdue"
                                    ? "bg-rose-500"
                                    : debt.status === "abandoned"
                                      ? "bg-slate-300"
                                      : "bg-amber-400"
                              }`}
                              title={
                                debt.status === "fulfilled"
                                  ? "已兑现"
                                  : debt.status === "overdue"
                                    ? "已逾期"
                                    : debt.status === "abandoned"
                                      ? "已归档"
                                      : "待处理"
                              }
                            />
                          </td>
                          <td className="px-3 py-1.5 w-16">
                            <span className={`inline-flex rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${typeStyle.bg} ${typeStyle.text}`}>
                              {typeStyle.label}
                            </span>
                          </td>
                          <td className="px-3 py-1.5 w-14 text-slate-500">第{debt.source_chapter}章</td>
                          <td className="px-3 py-1.5 text-slate-700 max-w-0">
                            <p className="truncate" title={debt.description}>{debt.description}</p>
                            {debt.fulfillment_note && (
                              <p
                                className={`truncate text-[10px] mt-0.5 ${
                                  debt.status === "abandoned"
                                    ? "text-slate-500"
                                    : "text-emerald-600"
                                }`}
                                title={debt.fulfillment_note}
                              >
                                {debt.fulfillment_note}
                              </p>
                            )}
                          </td>
                          <td className="px-3 py-1.5 w-14">
                            {debt.status !== "fulfilled" &&
                              debt.status !== "abandoned" &&
                              targetDebtId && (
                              <button
                                type="button"
                                onClick={() => {
                                  if (!targetDebtId) return;
                                  const chapterNumber = Math.max(
                                    1,
                                    Number(overview?.current_chapter) || 0,
                                    Number(debt.source_chapter) || 0,
                                    maxDebtChapter
                                  );
                                  fulfillDebt.mutate({
                                    debtId: String(targetDebtId),
                                    chapterNumber,
                                  });
                                }}
                                disabled={fulfillDebt.isPending}
                                className="rounded px-2 py-1 text-[10px] font-semibold text-emerald-700 bg-emerald-50 hover:bg-emerald-100 transition disabled:opacity-50"
                              >
                                <Check className="mr-0.5 inline h-2.5 w-2.5" />兑现
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <div className="bg-slate-50 px-3 py-1.5 text-[10px] text-slate-400 text-right border-t border-slate-100">
                共 {debtList.length} 条
              </div>
            </div>
          );
        })()}
      </Panel>

      {/* C. Story Arcs Panel */}
      <Panel title="故事弧线">
        {arcsLoading ? (
          <div className="flex items-center justify-center py-8 text-slate-400">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            加载中...
          </div>
        ) : (arcs?.arcs ?? arcs ?? []).length === 0 ? (
          <p className="py-6 text-center text-sm text-slate-400">暂无故事弧线</p>
        ) : (() => {
          const arcList: any[] = arcs?.arcs ?? arcs ?? [];
          const timelinePhaseColors: Record<string, string> = {
            setup: "bg-sky-400",
            escalation: "bg-amber-400",
            climax: "bg-rose-500",
            resolution: "bg-emerald-500",
          };

          // Compute chapter range across all arcs
          const allChapterNums = arcList.flatMap((arc: any) => {
            const chs = arc.chapters ?? [];
            if (chs.length) return chs;
            const s = arc.start_chapter ?? 1;
            const e = arc.end_chapter ?? s;
            return Array.from({ length: e - s + 1 }, (_, i) => s + i);
          });
          const minCh = allChapterNums.length ? Math.min(...allChapterNums) : 1;
          const maxCh = allChapterNums.length ? Math.max(...allChapterNums) : 1;
          const totalRange = Math.max(maxCh - minCh + 1, 1);

          return (
            <div>
              {/* Timeline visualization */}
              <div className="mt-2">
                {/* Chapter number ruler */}
                <div className="flex items-end mb-2 pl-[140px]">
                  {Array.from({ length: totalRange }, (_, i) => minCh + i).map((ch) => (
                    <div
                      key={ch}
                      className="text-[10px] text-slate-400 text-center"
                      style={{ width: `${100 / totalRange}%` }}
                    >
                      {ch}
                    </div>
                  ))}
                </div>

                {/* Arc bars */}
                <div className="space-y-2">
                  {arcList.map((arc: any, idx: number) => {
                    const chapters = arc.chapters ?? [];
                    const startCh = chapters.length
                      ? Math.min(...chapters)
                      : (arc.start_chapter ?? 1);
                    const endCh = chapters.length
                      ? Math.max(...chapters)
                      : (arc.end_chapter ?? startCh);
                    const phase = arc.current_phase ?? arc.phase ?? "setup";
                    const leftPct = ((startCh - minCh) / totalRange) * 100;
                    const widthPct = ((endCh - startCh + 1) / totalRange) * 100;
                    const color = timelinePhaseColors[phase] ?? "bg-slate-400";

                    return (
                      <div key={arc.id ?? idx} className="flex items-center gap-2">
                        <div className="w-[130px] truncate text-right text-xs text-slate-600 font-medium">
                          {arc.title ?? arc.name ?? `弧线${idx + 1}`}
                        </div>
                        <div className="relative flex-1 h-7 bg-slate-50 rounded">
                          <div
                            className={`absolute h-7 rounded ${color} opacity-80 flex items-center justify-center`}
                            style={{
                              left: `${leftPct}%`,
                              width: `${Math.max(widthPct, 3)}%`,
                            }}
                            title={`${arc.title ?? arc.name ?? ""}: 第${startCh}-${endCh}章 (${phase})`}
                          >
                            <span className="text-[10px] text-white font-semibold truncate px-1">
                              {arc.hook ?? arc.description ?? ""}
                            </span>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>

                {/* Phase legend */}
                <div className="mt-3 flex gap-4 justify-center">
                  {Object.entries({
                    setup: "铺垫",
                    escalation: "升级",
                    climax: "高潮",
                    resolution: "收束",
                  }).map(([k, v]) => (
                    <div key={k} className="flex items-center gap-1 text-xs text-slate-500">
                      <div className={`h-2.5 w-2.5 rounded-sm ${timelinePhaseColors[k]}`} />
                      {v}
                    </div>
                  ))}
                </div>
              </div>

              {/* Detail cards (below timeline) */}
              <div className="mt-6 space-y-4">
                {(() => {
                  const phaseGuidance: Record<string, string> = {
                    setup: "建立情境，引入冲突种子",
                    escalation: "加剧矛盾，提高stakes",
                    climax: "主要冲突爆发，转折点",
                    resolution: "解决冲突，揭示后果",
                  };
                  return arcList.map((arc: any, idx: number) => {
                    const phaseStyle =
                      ARC_PHASE_STYLES[arc.current_phase ?? arc.phase] ??
                      ARC_PHASE_STYLES.setup;
                    const phaseKey = arc.current_phase ?? arc.phase ?? "setup";
                    const chapters = arc.chapters ?? [];
                    const startCh = chapters.length
                      ? Math.min(...chapters)
                      : (arc.start_chapter ?? 1);
                    const endCh = chapters.length
                      ? Math.max(...chapters)
                      : (arc.end_chapter ?? startCh);
                    const currentCh = arc.current_chapter ?? startCh;
                    const totalSpan = Math.max(endCh - startCh, 1);
                    const progress = Math.min(
                      Math.round(((currentCh - startCh) / totalSpan) * 100),
                      100
                    );
                    return (
                      <div
                        key={arc.id ?? `detail-${idx}`}
                        className="rounded-xl border border-slate-200 bg-white p-4"
                      >
                        <div className="flex items-center justify-between">
                          <h4 className="text-sm font-semibold text-ink">
                            {arc.title ?? arc.name ?? `弧线 ${idx + 1}`}
                          </h4>
                          <div className="text-right">
                            <span
                              className={`inline-flex rounded-full px-2 py-0.5 text-xs font-semibold ${phaseStyle.bg} ${phaseStyle.text}`}
                            >
                              {phaseStyle.label}
                            </span>
                            {phaseGuidance[phaseKey] && (
                              <p className="mt-0.5 text-[10px] text-slate-400">
                                {phaseGuidance[phaseKey]}
                              </p>
                            )}
                          </div>
                        </div>
                        {(arc.description ?? arc.hook) && (
                          <p className="mt-1 text-xs text-slate-500">
                            {arc.description ?? arc.hook}
                          </p>
                        )}
                        <div className="mt-3 flex items-center gap-3 text-xs text-slate-500">
                          <span>
                            第{startCh}章 - 第{endCh}章
                          </span>
                          <span
                            className={`font-semibold ${
                              arc.status === "completed"
                                ? "text-emerald-600"
                                : arc.status === "active"
                                  ? "text-sky-600"
                                  : "text-slate-500"
                            }`}
                          >
                            {arc.status === "completed"
                              ? "已完结"
                              : arc.status === "active"
                                ? "进行中"
                                : (arc.status ?? "计划中")}
                          </span>
                        </div>
                        <div className="mt-2 h-2 rounded-full bg-slate-100">
                          <div
                            className={`h-2 rounded-full transition-all ${
                              arc.status === "completed"
                                ? "bg-emerald-500"
                                : "bg-accent"
                            }`}
                            style={{
                              width: `${arc.status === "completed" ? 100 : progress}%`,
                            }}
                          />
                        </div>
                        <p className="mt-1 text-right text-xs text-slate-400">
                          {arc.status === "completed" ? "100" : progress}%
                        </p>
                      </div>
                    );
                  });
                })()}
              </div>
            </div>
          );
        })()}
      </Panel>

      {/* Chapter Brief Lookup */}
      <Panel title="章节纲要查询">
        <div className="flex items-center gap-3">
          <input
            type="number"
            min={1}
            placeholder="输入章节号..."
            className={inputCls + " max-w-[180px]"}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                const val = parseInt((e.target as HTMLInputElement).value);
                if (!isNaN(val) && val > 0) setSelectedBriefChapter(val);
              }
            }}
          />
          <button
            onClick={() => {
              const input = document.querySelector<HTMLInputElement>(
                'input[type="number"][placeholder="输入章节号..."]'
              );
              if (input) {
                const val = parseInt(input.value);
                if (!isNaN(val) && val > 0) setSelectedBriefChapter(val);
              }
            }}
            className={btnSecondary}
          >
            <Search className="h-4 w-4" />
            查询
          </button>
        </div>
        {selectedBriefChapter !== null && brief && (
          <div className="mt-4 rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm">
            <h4 className="font-semibold text-ink">第{selectedBriefChapter}章纲要</h4>
            {brief.title && <p className="mt-1 text-slate-600">标题: {brief.title}</p>}
            {brief.summary && <p className="mt-2 text-slate-600">{brief.summary}</p>}
            {brief.key_events && (
              <div className="mt-2">
                <p className="text-xs font-semibold text-slate-500">关键事件:</p>
                <ul className="mt-1 list-inside list-disc text-slate-600">
                  {(Array.isArray(brief.key_events) ? brief.key_events : []).map((ev: string, i: number) => (
                    <li key={i}>{ev}</li>
                  ))}
                </ul>
              </div>
            )}
            {brief.debts_introduced && brief.debts_introduced.length > 0 && (
              <div className="mt-2">
                <p className="text-xs font-semibold text-slate-500">引入的债务:</p>
                <ul className="mt-1 list-inside list-disc text-slate-600">
                  {brief.debts_introduced.map((d: string, i: number) => (
                    <li key={i}>{d}</li>
                  ))}
                </ul>
              </div>
            )}
            {brief.debts_resolved && brief.debts_resolved.length > 0 && (
              <div className="mt-2">
                <p className="text-xs font-semibold text-slate-500">解决的债务:</p>
                <ul className="mt-1 list-inside list-disc text-slate-600">
                  {brief.debts_resolved.map((d: string, i: number) => (
                    <li key={i}>{d}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}
      </Panel>

      {/* D. Knowledge Graph Panel (collapsible) */}
      <Panel title="知识图谱" className={graphOpen ? "" : ""}>
        <button
          onClick={() => setGraphOpen(!graphOpen)}
          className="flex w-full items-center justify-between rounded-xl px-1 py-1 text-sm font-semibold text-slate-600 transition hover:text-ink"
        >
          <span>{graphOpen ? "收起" : "展开"} 角色关系图</span>
          {graphOpen ? (
            <ChevronUp className="h-4 w-4" />
          ) : (
            <ChevronDown className="h-4 w-4" />
          )}
        </button>

        {graphOpen && (
          <>
            {graphLoading ? (
              <div className="flex items-center justify-center py-8 text-slate-400">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                加载中...
              </div>
            ) : (() => {
              const graphNodes = graph?.nodes ?? [];
              const graphEdges = graph?.edges ?? graph?.relationships ?? [];
              if (graphNodes.length === 0 && graphEdges.length === 0) {
                return (
                  <p className="py-6 text-center text-sm text-slate-400">
                    暂无知识图谱数据
                  </p>
                );
              }
              return (
                <div className="mt-3">
                  <KnowledgeGraphVisualization
                    nodes={graphNodes}
                    edges={graphEdges}
                  />
                </div>
              );
            })()}
          </>
        )}
      </Panel>
    </div>
  );
}
