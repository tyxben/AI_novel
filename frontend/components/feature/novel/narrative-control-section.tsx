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
  RefreshCw,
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
  long_tail_payoff: { bg: "bg-sky-100", text: "text-sky-700", label: "长线伏笔" },
};

function cleanNarrativeText(text?: string | null): string {
  if (!text) return "";
  const cleaned = text
    .replace(
      /^(?:Foreshadowing\s+(?:collected|planted|resolved|fulfilled|paid\s+off)|Debt\s+(?:created|resolved|fulfilled|collected)|Obligation\s+(?:created|resolved|fulfilled)|Auto[- ]?(?:reconciled|fulfilled|collected))\s*[:：]\s*/i,
      ""
    )
    .trim();
  return cleaned || text.trim();
}

function QueryErrorBanner({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
      <div className="flex items-start gap-2">
        <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
        <span>{message}</span>
      </div>
      <button
        type="button"
        onClick={onRetry}
        className="inline-flex items-center gap-1 rounded-lg border border-rose-300 bg-white px-2.5 py-1 text-xs font-semibold text-rose-700 transition hover:bg-rose-50"
      >
        <RefreshCw className="h-3 w-3" />
        重试
      </button>
    </div>
  );
}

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
  const [briefChapterInput, setBriefChapterInput] = useState("");
  const [briefInputError, setBriefInputError] = useState<string | null>(null);
  const [selectedBriefChapter, setSelectedBriefChapter] = useState<number | null>(null);
  const [reconcilingDebts, setReconcilingDebts] = useState(false);
  const [reconcileResult, setReconcileResult] = useState<ReconcileDebtsResponse | null>(null);
  const [reconcileError, setReconcileError] = useState<string | null>(null);
  const [fulfillError, setFulfillError] = useState<string | null>(null);
  const activeNovelIdRef = useRef(novelId);
  const briefInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    activeNovelIdRef.current = novelId;
    setReconcilingDebts(false);
    setReconcileResult(null);
    setReconcileError(null);
    setFulfillError(null);
    setSelectedBriefChapter(null);
    setBriefChapterInput("");
    setBriefInputError(null);
  }, [novelId]);

  const {
    data: overview,
    isLoading: overviewLoading,
    isError: overviewIsError,
    error: overviewError,
    refetch: refetchOverview,
  } = useNarrativeOverview(novelId);
  const {
    data: allDebtsData,
  } = useNarrativeDebts(novelId, "all");
  const {
    data: debts,
    isLoading: debtsLoading,
    isError: debtsIsError,
    error: debtsError,
    refetch: refetchDebts,
  } = useNarrativeDebts(novelId, debtFilter);
  const {
    data: arcs,
    isLoading: arcsLoading,
    isError: arcsIsError,
    error: arcsError,
    refetch: refetchArcs,
  } = useStoryArcs(novelId);
  const {
    data: graph,
    isLoading: graphLoading,
    isError: graphIsError,
    error: graphError,
    refetch: refetchGraph,
  } = useKnowledgeGraph(novelId);
  const {
    data: volumes,
    isLoading: volumesLoading,
    isError: volumesIsError,
    error: volumesError,
    refetch: refetchVolumes,
  } = useVolumesSummary(novelId);
  const {
    data: brief,
    isLoading: briefLoading,
    isError: briefIsError,
    error: briefError,
    refetch: refetchBrief,
  } = useChapterBrief(novelId, selectedBriefChapter);

  const allDebts: any[] = useMemo(() => {
    const list = allDebtsData?.debts ?? allDebtsData;
    return Array.isArray(list) ? list : [];
  }, [allDebtsData]);

  const handleBriefLookup = () => {
    const raw = (briefInputRef.current?.value ?? briefChapterInput).trim();
    if (!raw) {
      setBriefInputError("请输入要查询的章节号。");
      return;
    }
    const val = Number.parseInt(raw, 10);
    if (!/^\d+$/.test(raw) || !Number.isSafeInteger(val) || val < 1) {
      setBriefInputError("请输入大于等于 1 的有效整数章节号。");
      return;
    }
    setBriefInputError(null);
    if (selectedBriefChapter === val) {
      void refetchBrief();
    } else {
      setSelectedBriefChapter(val);
    }
  };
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
        ) : overviewIsError ? (
          <QueryErrorBanner
            message={
              overviewError instanceof Error
                ? `加载叙事概览失败：${overviewError.message}`
                : "加载叙事概览失败，请重试。"
            }
            onRetry={() => void refetchOverview()}
          />
        ) : overview ? (
          (() => {
            const debtsObj = overview.debts ?? {};
            const debtsPending = Number(debtsObj.pending ?? overview.pending_debts ?? 0);
            const debtsFulfilled = Number(debtsObj.fulfilled ?? 0);
            const debtsOverdue = Number(debtsObj.overdue ?? overview.overdue_debts ?? 0);
            const debtsAbandoned = Number(debtsObj.abandoned ?? 0);
            const debtsTotal = Number(
              debtsObj.total ??
                debtsPending + debtsFulfilled + debtsOverdue + debtsAbandoned
            );
            const fulfillmentRate =
              debtsTotal > 0 ? Math.round((debtsFulfilled / debtsTotal) * 100) : 0;

            const arcsObj = overview.arcs ?? {};
            const arcsTotal = Number(arcsObj.total ?? 0);
            const arcsActive = Number(arcsObj.active ?? overview.active_arcs ?? 0);
            const arcsCompleted = Number(arcsObj.completed ?? 0);
            const arcCompletion =
              overview.arc_completion != null
                ? Math.round(Number(overview.arc_completion))
                : arcsTotal > 0
                  ? Math.round((arcsCompleted / arcsTotal) * 100)
                  : null;

            const nodeCount = Number(
              overview.graph?.node_count ?? (Array.isArray(graph?.nodes) ? graph.nodes.length : 0)
            );
            const edgeCount = Number(
              overview.graph?.edge_count ??
                (Array.isArray(graph?.edges ?? graph?.relationships)
                  ? (graph?.edges ?? graph?.relationships).length
                  : 0)
            );

            return (
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-center">
                  <p className="text-2xl font-bold text-amber-700">{debtsPending}</p>
                  <p className="mt-1 text-xs font-semibold text-amber-600">待处理债务</p>
                  <p className="mt-1 text-[11px] text-amber-700/80">
                    总计 {debtsTotal} · 已兑现 {debtsFulfilled}
                  </p>
                </div>
                <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-center">
                  <p className="text-2xl font-bold text-rose-700">{debtsOverdue}</p>
                  <p className="mt-1 text-xs font-semibold text-rose-600">逾期债务</p>
                  <p className="mt-1 text-[11px] text-rose-700/80">
                    已核销率 {fulfillmentRate}%
                  </p>
                </div>
                <div className="rounded-xl border border-sky-200 bg-sky-50 p-3 text-center">
                  <p className="text-2xl font-bold text-sky-700">{arcsActive}</p>
                  <p className="mt-1 text-xs font-semibold text-sky-600">活跃故事弧线</p>
                  <p className="mt-1 text-[11px] text-sky-700/80">
                    已完成 {arcsCompleted} / 共 {arcsTotal}
                  </p>
                </div>
                {arcsTotal > 0 && arcCompletion !== null ? (
                  <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-center">
                    <p className="text-2xl font-bold text-emerald-700">{arcCompletion}%</p>
                    <p className="mt-1 text-xs font-semibold text-emerald-600">弧线完成度</p>
                    <p className="mt-1 text-[11px] text-emerald-700/80">
                      {nodeCount} 实体 · {edgeCount} 关系
                    </p>
                  </div>
                ) : (
                  <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-center">
                    <p className="text-lg font-bold leading-8 text-emerald-700">
                      {nodeCount} 实体 · {edgeCount} 关系
                    </p>
                    <p className="mt-1 text-xs font-semibold text-emerald-600">知识图谱规模</p>
                    <p className="mt-1 text-[11px] text-emerald-700/80">
                      {overview.current_chapter != null && overview.total_chapters
                        ? `进度 ${overview.current_chapter}/${overview.total_chapters} 章`
                        : `图谱总节点 ${nodeCount + edgeCount}`}
                    </p>
                  </div>
                )}
              </div>
            );
          })()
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
        ) : volumesIsError ? (
          <QueryErrorBanner
            message={
              volumesError instanceof Error
                ? `加载分卷收束进度失败：${volumesError.message}`
                : "加载分卷收束进度失败，请重试。"
            }
            onRetry={() => void refetchVolumes()}
          />
        ) : !volumes || volumes.length === 0 ? (
          <p className="py-4 text-center text-sm text-slate-400">暂无分卷数据</p>
        ) : (
          <div className="space-y-3">
            {volumes.map((vol: any, volIdx: number) => {
              const chaptersArr: number[] = Array.isArray(vol.chapters)
                ? vol.chapters
                    .map((c: unknown) => Number(c))
                    .filter((n: number) => Number.isFinite(n) && n > 0)
                : [];
              const startCh: number | null =
                typeof vol.start_chapter === "number" && vol.start_chapter > 0
                  ? vol.start_chapter
                  : chaptersArr.length > 0
                    ? Math.min(...chaptersArr)
                    : null;
              const endCh: number | null =
                typeof vol.end_chapter === "number" && vol.end_chapter > 0
                  ? vol.end_chapter
                  : chaptersArr.length > 0
                    ? Math.max(...chaptersArr)
                    : null;

              const chapterRangeLabel =
                startCh !== null && endCh !== null
                  ? startCh === endCh
                    ? `第 ${startCh} 章`
                    : `第 ${startCh}–${endCh} 章`
                  : chaptersArr.length > 0
                    ? `共 ${chaptersArr.length} 章`
                    : "章节范围待定";

              const rawTotal = Number(vol.debt_stats?.total ?? vol.debts_total ?? 0);
              const rawFulfilled = Number(vol.debt_stats?.fulfilled ?? vol.debts_fulfilled ?? 0);
              const rawPending = Number(vol.debt_stats?.pending ?? vol.debts_pending ?? 0);
              const rawAbandoned = Number(vol.debt_stats?.abandoned ?? 0);

              let debtsTotal = rawTotal;
              let debtsFulfilled = rawFulfilled;
              let debtsPending = rawPending;
              let debtsAbandoned = rawAbandoned;

              if (startCh !== null && endCh !== null && allDebts.length > 0) {
                const volDebts = allDebts.filter((d: any) => {
                  const ch = Number(d?.source_chapter);
                  return Number.isFinite(ch) && ch >= startCh && ch <= endCh;
                });
                const derivedTotal = volDebts.length;
                const derivedFulfilled = volDebts.filter(
                  (d: any) => d?.status === "fulfilled"
                ).length;
                const derivedAbandoned = volDebts.filter(
                  (d: any) => d?.status === "abandoned"
                ).length;
                const derivedPending = volDebts.filter(
                  (d: any) => d?.status !== "fulfilled" && d?.status !== "abandoned"
                ).length;

                const backendLooksIncomplete =
                  rawTotal === 0 ||
                  (rawFulfilled === 0 && derivedFulfilled > 0) ||
                  (rawAbandoned === 0 && derivedAbandoned > 0) ||
                  derivedTotal > rawTotal ||
                  rawFulfilled + rawPending + rawAbandoned < rawTotal;

                if (derivedTotal > 0 && backendLooksIncomplete) {
                  debtsTotal = derivedTotal;
                  debtsFulfilled = derivedFulfilled;
                  debtsAbandoned = derivedAbandoned;
                  debtsPending = derivedPending;
                }
              }

              const computedRate =
                debtsTotal > 0
                  ? Math.round((debtsFulfilled / debtsTotal) * 100)
                  : Math.round((Number(vol.settlement_rate) || 0) * 100);
              const rate = Math.min(100, Math.max(0, computedRate));
              const isComplete = rate >= 80;

              const milestones: any[] = Array.isArray(vol.narrative_milestones)
                ? vol.narrative_milestones
                : [];
              const completedMilestones = milestones.filter(
                (m: any) => m?.status === "completed"
              ).length;

              return (
                <div
                  key={`vol-${vol.volume_number ?? volIdx}-${volIdx}`}
                  className="rounded-xl border border-slate-200 p-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <span className="text-sm font-semibold text-ink">
                        第{vol.volume_number ?? volIdx + 1}卷: {vol.title || "未命名"}
                      </span>
                      <span className="ml-2 text-xs text-slate-400">
                        {chapterRangeLabel}
                      </span>
                    </div>
                    <span
                      className={`text-xs font-semibold ${
                        debtsTotal === 0
                          ? "text-slate-400"
                          : isComplete
                            ? "text-emerald-600"
                            : "text-amber-600"
                      }`}
                    >
                      {debtsTotal === 0 ? "暂无债务" : `${rate}% 收束`}
                    </span>
                  </div>
                  {/* Settlement progress bar */}
                  <div className="mt-2 h-2 rounded-full bg-slate-100">
                    <div
                      className={`h-2 rounded-full transition-all ${
                        isComplete ? "bg-emerald-500" : "bg-amber-400"
                      }`}
                      style={{ width: `${rate}%` }}
                    />
                  </div>
                  <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                    <div className="flex flex-wrap items-center gap-3">
                      <span>{debtsFulfilled} 已兑现</span>
                      <span>{debtsPending} 待处理</span>
                      {debtsAbandoned > 0 && <span>{debtsAbandoned} 已归档</span>}
                      <span>共 {debtsTotal} 债务</span>
                    </div>
                    {milestones.length > 0 && (
                      <span className="text-slate-400">
                        里程碑 {completedMilestones}/{milestones.length}
                      </span>
                    )}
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
                type="button"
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
        ) : debtsIsError ? (
          <QueryErrorBanner
            message={
              debtsError instanceof Error
                ? `加载叙事债务失败：${debtsError.message}`
                : "加载叙事债务失败，请重试。"
            }
            onRetry={() => void refetchDebts()}
          />
        ) : (debts?.debts ?? debts ?? []).length === 0 ? (
          <p className="py-6 text-center text-sm text-slate-400">暂无叙事债务</p>
        ) : (() => {
          const debtList = debts?.debts ?? debts ?? [];
          const maxDebtChapter = debtList.reduce(
            (max: number, item: any) => Math.max(max, Number(item?.source_chapter) || 0),
            0
          );
          return (
            <div className="overflow-hidden rounded-xl border border-slate-200">
              <div className="max-h-[320px] overflow-y-auto">
                <table className="w-full table-fixed border-collapse text-left text-xs">
                  <thead className="sticky top-0 z-10 bg-slate-50 text-[11px] uppercase tracking-wider text-slate-400 shadow-[inset_0_-1px_0_0_#e2e8f0]">
                    <tr>
                      <th className="w-12 px-3 py-2">状态</th>
                      <th className="w-20 px-3 py-2">类型</th>
                      <th className="w-16 px-3 py-2">来源</th>
                      <th className="px-3 py-2">描述</th>
                      <th className="w-20 px-3 py-2 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 bg-white">
                    {debtList.map((debt: any, idx: number) => {
                      const typeStyle =
                        DEBT_TYPE_STYLES[debt.debt_type ?? debt.type] ??
                        DEBT_TYPE_STYLES.long_tail;
                      const targetDebtId = debt.debt_id || debt.id;
                      const cleanDesc = cleanNarrativeText(debt.description);
                      const cleanNote = cleanNarrativeText(debt.fulfillment_note);
                      return (
                        <tr
                          key={targetDebtId ? `${targetDebtId}-${idx}` : `debt-${idx}`}
                          className="hover:bg-slate-50 transition-colors"
                        >
                          <td className="px-3 py-2">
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
                          <td className="px-3 py-2">
                            <span
                              className={`inline-flex rounded-full px-1.5 py-0.5 text-[10px] font-semibold whitespace-nowrap ${typeStyle.bg} ${typeStyle.text}`}
                            >
                              {typeStyle.label}
                            </span>
                          </td>
                          <td className="px-3 py-2 text-slate-500 whitespace-nowrap">
                            第{debt.source_chapter}章
                          </td>
                          <td className="px-3 py-2 text-slate-700 min-w-0">
                            <p className="truncate" title={cleanDesc}>
                              {cleanDesc}
                            </p>
                            {cleanNote && (
                              <p
                                className={`truncate text-[10px] mt-0.5 ${
                                  debt.status === "abandoned"
                                    ? "text-slate-500"
                                    : "text-emerald-600"
                                }`}
                                title={cleanNote}
                              >
                                {cleanNote}
                              </p>
                            )}
                          </td>
                          <td className="px-3 py-2 text-right">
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
                                  className="rounded px-2 py-1 text-[10px] font-semibold text-emerald-700 bg-emerald-50 hover:bg-emerald-100 transition disabled:opacity-50 whitespace-nowrap"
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
        ) : arcsIsError ? (
          <QueryErrorBanner
            message={
              arcsError instanceof Error
                ? `加载故事弧线失败：${arcsError.message}`
                : "加载故事弧线失败，请重试。"
            }
            onRetry={() => void refetchArcs()}
          />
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

          // Stride tick labels cleanly (max 12 evenly spaced ticks, always including minCh & maxCh)
          const maxTicks = 12;
          let rulerTicks: number[];
          if (totalRange <= maxTicks) {
            rulerTicks = Array.from({ length: totalRange }, (_, i) => minCh + i);
          } else {
            const step = (maxCh - minCh) / (maxTicks - 1);
            const tickSet = new Set<number>([minCh, maxCh]);
            for (let i = 1; i < maxTicks - 1; i++) {
              tickSet.add(Math.round(minCh + step * i));
            }
            rulerTicks = Array.from(tickSet).sort((a, b) => a - b);
          }

          return (
            <div>
              {/* Timeline visualization */}
              <div className="mt-2">
                {/* Chapter number ruler */}
                <div className="mb-2 flex items-center gap-2">
                  <div className="w-[130px] shrink-0 text-right text-[10px] font-medium text-slate-400">
                    章节
                  </div>
                  <div className="relative h-4 flex-1">
                    {rulerTicks.map((ch) => {
                      const isSingleChapter = maxCh === minCh;
                      const isFirst = !isSingleChapter && ch === minCh;
                      const isLast = !isSingleChapter && ch === maxCh;
                      const pct =
                        maxCh > minCh
                          ? ((ch - minCh) / (maxCh - minCh)) * 100
                          : 50;
                      const style: React.CSSProperties = isSingleChapter
                        ? { left: "50%" }
                        : isFirst
                          ? { left: "0%" }
                          : isLast
                            ? { right: "0%" }
                            : { left: `${pct}%` };
                      const centerCls =
                        isSingleChapter || (!isFirst && !isLast)
                          ? "-translate-x-1/2"
                          : "";
                      return (
                        <span
                          key={ch}
                          className={`absolute top-0 text-[10px] text-slate-400 tabular-nums whitespace-nowrap ${centerCls}`}
                          style={style}
                          title={`第 ${ch} 章`}
                        >
                          {ch}
                        </span>
                      );
                    })}
                  </div>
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
                    const rawLeft = ((startCh - minCh) / totalRange) * 100;
                    const leftPct = Math.min(99.5, Math.max(0, rawLeft));
                    const rawWidth = ((endCh - startCh + 1) / totalRange) * 100;
                    const widthPct = Math.min(
                      Math.max(rawWidth, 2),
                      Math.max(0.5, 100 - leftPct)
                    );
                    const color = timelinePhaseColors[phase] ?? "bg-slate-400";

                    return (
                      <div key={arc.id ?? idx} className="flex items-center gap-2">
                        <div className="w-[130px] truncate text-right text-xs text-slate-600 font-medium">
                          {arc.title ?? arc.name ?? `弧线${idx + 1}`}
                        </div>
                        <div className="relative flex-1 h-7 bg-slate-50 rounded overflow-hidden">
                          <div
                            className={`absolute h-7 rounded ${color} opacity-80 flex items-center justify-center`}
                            style={{
                              left: `${leftPct}%`,
                              width: `${widthPct}%`,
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
                    escalation: "加剧矛盾，抬高赌注",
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
        <div className="flex flex-wrap items-center gap-3">
          <input
            ref={briefInputRef}
            type="number"
            min={1}
            placeholder="输入章节号..."
            className={inputCls + " max-w-[180px]"}
            value={briefChapterInput}
            onChange={(e) => {
              setBriefChapterInput(e.target.value);
              if (briefInputError) setBriefInputError(null);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                handleBriefLookup();
              }
            }}
          />
          <button
            type="button"
            onClick={handleBriefLookup}
            className={btnSecondary}
          >
            <Search className="h-4 w-4" />
            查询
          </button>
        </div>
        {briefInputError && (
          <p className="mt-2 text-xs text-rose-600">{briefInputError}</p>
        )}

        {selectedBriefChapter !== null && (
          <div className="mt-4">
            {briefLoading ? (
              <div className="flex items-center justify-center rounded-xl border border-slate-200 bg-slate-50 py-6 text-xs text-slate-400">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                正在查询第 {selectedBriefChapter} 章纲要...
              </div>
            ) : briefIsError ? (
              <QueryErrorBanner
                message={
                  briefError instanceof Error
                    ? `查询第 ${selectedBriefChapter} 章纲要失败：${briefError.message}`
                    : `查询第 ${selectedBriefChapter} 章纲要失败，请重试。`
                }
                onRetry={() => void refetchBrief()}
              />
            ) : !brief ? (
              <p className="rounded-xl border border-dashed border-slate-200 bg-slate-50 py-5 text-center text-xs text-slate-400">
                未找到第 {selectedBriefChapter} 章的纲要信息
              </p>
            ) : (
              (() => {
                const nestedBrief =
                  brief.brief && typeof brief.brief === "object" ? brief.brief : {};
                const keyEvents: string[] = Array.isArray(brief.key_events)
                  ? brief.key_events
                  : Array.isArray(nestedBrief.key_events)
                    ? nestedBrief.key_events
                    : [];
                const debtsIntroduced: string[] = Array.isArray(brief.debts_introduced)
                  ? brief.debts_introduced
                  : Array.isArray(nestedBrief.foreshadowing_plant)
                    ? nestedBrief.foreshadowing_plant
                    : [];
                const debtsResolved: string[] = Array.isArray(brief.debts_resolved)
                  ? brief.debts_resolved
                  : Array.isArray(nestedBrief.foreshadowing_collect)
                    ? nestedBrief.foreshadowing_collect
                    : [];
                const mainConflict = nestedBrief.main_conflict || brief.main_conflict;
                const endHook = nestedBrief.end_hook || brief.end_hook;
                const hasAnyDetail = Boolean(
                  brief.title ||
                    brief.summary ||
                    mainConflict ||
                    endHook ||
                    keyEvents.length > 0 ||
                    debtsIntroduced.length > 0 ||
                    debtsResolved.length > 0
                );

                return (
                  <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm">
                    <h4 className="font-semibold text-ink">第{selectedBriefChapter}章纲要</h4>
                    {brief.title && (
                      <p className="mt-1 text-slate-600">标题: {brief.title}</p>
                    )}
                    {brief.summary && (
                      <p className="mt-2 text-slate-600">{brief.summary}</p>
                    )}
                    {mainConflict && (
                      <p className="mt-2 text-xs text-slate-600">
                        <span className="font-semibold text-slate-500">核心冲突: </span>
                        {String(mainConflict)}
                      </p>
                    )}
                    {keyEvents.length > 0 && (
                      <div className="mt-2">
                        <p className="text-xs font-semibold text-slate-500">关键事件:</p>
                        <ul className="mt-1 list-inside list-disc text-slate-600">
                          {keyEvents.map((ev: string, i: number) => (
                            <li key={i}>{cleanNarrativeText(String(ev))}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {debtsIntroduced.length > 0 && (
                      <div className="mt-2">
                        <p className="text-xs font-semibold text-slate-500">引入的债务 / 伏笔:</p>
                        <ul className="mt-1 list-inside list-disc text-slate-600">
                          {debtsIntroduced.map((d: string, i: number) => (
                            <li key={i}>{cleanNarrativeText(String(d))}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {debtsResolved.length > 0 && (
                      <div className="mt-2">
                        <p className="text-xs font-semibold text-slate-500">解决的债务 / 回收:</p>
                        <ul className="mt-1 list-inside list-disc text-slate-600">
                          {debtsResolved.map((d: string, i: number) => (
                            <li key={i}>{cleanNarrativeText(String(d))}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {endHook && (
                      <p className="mt-2 text-xs text-slate-600">
                        <span className="font-semibold text-slate-500">章末钩子: </span>
                        {String(endHook)}
                      </p>
                    )}
                    {!hasAnyDetail && (
                      <p className="mt-2 text-xs text-slate-400">本章暂无详细纲要字段</p>
                    )}
                  </div>
                );
              })()
            )}
          </div>
        )}
      </Panel>

      {/* D. Knowledge Graph Panel (collapsible) */}
      <Panel title="知识图谱">
        <button
          type="button"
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
            ) : graphIsError ? (
              <div className="mt-3">
                <QueryErrorBanner
                  message={
                    graphError instanceof Error
                      ? `加载知识图谱失败：${graphError.message}`
                      : "加载知识图谱失败，请重试。"
                  }
                  onRetry={() => void refetchGraph()}
                />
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
