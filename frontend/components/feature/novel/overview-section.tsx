"use client";

import { useState, useEffect, useMemo } from "react";
import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import {
  useGenerateChapters,
  usePlanChapters,
  usePolishChapters,
  useExportNovel,
  useDeleteNovel,
  useTask,
  useResizeNovel,
} from "@/lib/hooks";
import { Panel } from "@/components/ui/panel";
import { StatusBadge } from "@/components/ui/status-badge";
import { formatStyleLabel, normalizeProgressPct } from "@/lib/labels";
import {
  Loader2,
  ChevronDown,
  ChevronRight,
  Play,
  Sparkles,
  Download,
  Trash2,
  Users,
  Globe,
  X,
  Scaling,
  ListChecks,
  BookOpen,
  ArrowRight,
  Headphones,
  Clapperboard,
  CheckCircle2,
  FileText,
  MessageSquare,
} from "lucide-react";
import {
  btnBase,
  btnPrimary,
  btnSecondary,
  btnDanger,
  inputCls,
  labelCls,
  type StudioNavigateTarget,
} from "./shared-styles";

// ─── Combined Overview Section ────────────────────────────────────────
export function OverviewSection({
  novel,
  id,
  onNavigate,
  onOpenAudioDrama,
  onOpenStoryboard,
}: {
  novel: any;
  id: string;
  onNavigate?: (target: StudioNavigateTarget) => void;
  onOpenAudioDrama?: (chapterNum: number, title?: string) => void;
  onOpenStoryboard?: (chapterNum: number, title?: string) => void;
}) {
  return (
    <div className="space-y-5">
      <ProjectOverview novel={novel} id={id} onNavigate={onNavigate} />
      <ActionButtons novel={novel} id={id} />
      <LatestChapterPreview
        chapters={novel.chapters ?? []}
        onNavigate={onNavigate}
        onOpenAudioDrama={onOpenAudioDrama}
        onOpenStoryboard={onOpenStoryboard}
      />
      <OutlineSection outline={novel.outline} />
      <CharactersSection characters={novel.characters ?? []} />
      <WorldSection worldSetting={novel.world_setting} />
    </div>
  );
}

// ─── Refined Book Hero Card ───────────────────────────────────────────
export function ProjectOverview({
  novel,
  id: _id,
  onNavigate,
}: {
  novel: any;
  id: string;
  onNavigate?: (target: StudioNavigateTarget) => void;
}) {
  const chapters: any[] = novel.chapters ?? [];
  const totalWordCount = useMemo(
    () =>
      chapters.reduce(
        (sum: number, ch: any) => sum + (Number(ch.word_count) || 0),
        0
      ),
    [chapters]
  );
  const publishedCount = useMemo(
    () => chapters.filter((ch: any) => ch.published).length,
    [chapters]
  );
  const latestChapter =
    chapters.length > 0 ? chapters[chapters.length - 1] : null;
  const progress = normalizeProgressPct(
    novel.progress,
    novel.current_chapter,
    novel.total_chapters
  );

  return (
    <section className="rounded-[24px] border border-slate-200/80 bg-gradient-to-br from-white via-white to-shell/70 p-6 shadow-sm">
      {/* Header Row */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={novel.status} />
            {novel.genre && (
              <span className="rounded-full bg-accent/10 px-2.5 py-0.5 text-xs font-semibold text-accent">
                {novel.genre}
              </span>
            )}
            <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-600">
              {formatStyleLabel(novel.style_name)}
            </span>
          </div>
          <p className="text-sm leading-6 text-slate-600">
            <span className="font-semibold text-ink">题材核心：</span>
            {novel.theme || "尚未填写主题简介"}
          </p>
        </div>

        {onNavigate && (
          <button
            type="button"
            onClick={() =>
              onNavigate({
                stage: "chapters",
                chapterNum: latestChapter?.chapter_number,
              })
            }
            className={btnPrimary + " shrink-0"}
          >
            <BookOpen className="h-4 w-4" />
            {chapters.length > 0 ? "继续阅读 / 进入正文读写" : "进入正文读写"}
            <ArrowRight className="h-4 w-4" />
          </button>
        )}
      </div>

      {/* KPI Metrics Grid */}
      <div className="mt-5 grid grid-cols-2 gap-3 md:grid-cols-4">
        <div className="rounded-2xl border border-slate-100 bg-white/90 px-4 py-3">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            章节进度
          </p>
          <p className="mt-1 whitespace-nowrap text-lg font-semibold tabular-nums text-ink">
            {novel.current_chapter ?? 0} / {novel.total_chapters ?? 0}
          </p>
        </div>
        <div className="rounded-2xl border border-slate-100 bg-white/90 px-4 py-3">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            累计字数
          </p>
          <p className="mt-1 whitespace-nowrap text-lg font-semibold tabular-nums text-ink">
            {totalWordCount > 0 ? `${totalWordCount.toLocaleString()} 字` : "0 字"}
          </p>
        </div>
        <div className="rounded-2xl border border-slate-100 bg-white/90 px-4 py-3">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            完成度
          </p>
          <p className="mt-1 whitespace-nowrap text-lg font-semibold tabular-nums text-ink">
            {progress}%
          </p>
        </div>
        <div className="rounded-2xl border border-slate-100 bg-white/90 px-4 py-3">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            已发布章节
          </p>
          <p className="mt-1 whitespace-nowrap text-lg font-semibold tabular-nums text-ink">
            {publishedCount} 章
          </p>
        </div>
      </div>

      {/* Progress Bar */}
      <div className="mt-4">
        <div className="h-2 overflow-hidden rounded-full bg-slate-100">
          <div
            className="h-full rounded-full bg-accent transition-all duration-300"
            style={{ width: `${progress}%` }}
          />
        </div>
      </div>

      {/* Quick Next-Step Shortcuts */}
      {onNavigate && (
        <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-4">
          <span className="text-xs font-medium text-slate-400">快捷工作流：</span>
          <button
            type="button"
            onClick={() =>
              onNavigate({
                stage: "chapters",
                chaptersSubTab: "live",
                liveWriteChapterNum:
                  chapters.reduce(
                    (m: number, c: any) =>
                      Math.max(m, Number(c?.chapter_number) || 0),
                    0
                  ) + 1,
              })
            }
            className="inline-flex items-center gap-1 rounded-xl border border-accent/30 bg-accent/5 px-3 py-1.5 text-xs font-semibold text-accent transition hover:bg-accent/10"
          >
            <Sparkles className="h-3.5 w-3.5" />
            流式伴写下一章
          </button>
          <button
            type="button"
            onClick={() =>
              onNavigate({ stage: "overview", overviewSubTab: "volumes" })
            }
            className="inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-accent/40 hover:text-accent"
          >
            <ListChecks className="h-3.5 w-3.5 text-emerald-600" />
            多卷长篇控制台
          </button>
          <button
            type="button"
            onClick={() =>
              onNavigate({ stage: "assets", assetsSubTab: "style" })
            }
            className="inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-accent/40 hover:text-accent"
          >
            <FileText className="h-3.5 w-3.5 text-violet-500" />
            样章文风克隆
          </button>
          {chapters.length > 0 && (
            <>
              <button
                type="button"
                onClick={() =>
                  onNavigate({ stage: "editorial", editorialSubTab: "studio" })
                }
                className="inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-accent/40 hover:text-accent"
              >
                <Sparkles className="h-3.5 w-3.5 text-amber-500" />
                去精修黄金三章
              </button>
              <button
                type="button"
                onClick={() =>
                  onNavigate({ stage: "editorial", editorialSubTab: "feedback" })
                }
                className="inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-accent/40 hover:text-accent"
              >
                <MessageSquare className="h-3.5 w-3.5 text-sky-500" />
                去反馈改稿
              </button>
              <button
                type="button"
                onClick={() =>
                  onNavigate({ stage: "assets", assetsSubTab: "settings" })
                }
                className="inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-accent/40 hover:text-accent"
              >
                <Users className="h-3.5 w-3.5 text-indigo-500" />
                管理角色与设定
              </button>
            </>
          )}
        </div>
      )}
    </section>
  );
}

// ─── Clean Action Hub ─────────────────────────────────────────────────
export function ActionButtons({ novel, id }: { novel: any; id: string }) {
  const router = useRouter();
  const qc = useQueryClient();
  const genMut = useGenerateChapters(id);
  const planMut = usePlanChapters(id);
  const polishMut = usePolishChapters(id);
  const exportMut = useExportNovel(id);
  const deleteMut = useDeleteNovel();
  const resizeMut = useResizeNovel(id);
  const [confirmDelete, setConfirmDelete] = useState(false);

  // Resize controls
  const [showResizeForm, setShowResizeForm] = useState(false);
  const [newTotal, setNewTotal] = useState<number | "">(novel.total_chapters ?? 0);

  // Generation controls (obsolete reactMode removed)
  const [showGenOptions, setShowGenOptions] = useState(false);
  const [batchSize, setBatchSize] = useState(5);
  const [targetTotal, setTargetTotal] = useState<number | "">("");
  const [genStartCh, setGenStartCh] = useState<number | "">("");
  const [genEndCh, setGenEndCh] = useState<number | "">("");
  const [silentMode, setSilentMode] = useState(false);

  // Plan → review → write flow
  const [planTaskId, setPlanTaskId] = useState<string | null>(null);
  const [plannedOutlines, setPlannedOutlines] = useState<any[] | null>(null);
  const [planContext, setPlanContext] = useState<any>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [planCancelledNotice, setPlanCancelledNotice] = useState<string | null>(null);
  const { data: planTaskData } = useTask(planTaskId);

  useEffect(() => {
    if (!planTaskData || !planTaskId) return;
    if (planTaskData.status === "completed") {
      try {
        const raw = planTaskData.result;
        const parsed = typeof raw === "string" ? JSON.parse(raw) : raw;
        if (parsed?.planned_chapters && Array.isArray(parsed.planned_chapters)) {
          setPlannedOutlines(parsed.planned_chapters);
          setPlanContext(parsed.context ?? null);
        }
      } catch (e) {
        console.error("Plan result parse failed:", e);
        setPlanError("大纲结果解析失败，请重试");
      }
      setPlanTaskId(null);
      planMut.reset();
      qc.invalidateQueries({ queryKey: ["novel", id] });
    } else if (planTaskData.status === "failed") {
      setPlanError(planTaskData.error || "大纲规划失败，未知错误");
      setPlanTaskId(null);
      planMut.reset();
    } else if (planTaskData.status === "cancelled") {
      setPlanCancelledNotice("大纲规划任务已取消。");
      setPlanTaskId(null);
      planMut.reset();
    }
  }, [planTaskData, planTaskId, planMut, qc, id]);

  // Polish controls
  const [showPolishOptions, setShowPolishOptions] = useState(false);
  const [polishStartCh, setPolishStartCh] = useState<number | "">("");
  const [polishEndCh, setPolishEndCh] = useState<number | "">("");

  const buildGenParams = () => {
    const params: any = {
      batch_size: batchSize,
      silent: silentMode,
      react_mode: false,
    };
    if (targetTotal) params.target_total = Number(targetTotal);
    if (genStartCh) params.start_chapter = Number(genStartCh);
    if (genEndCh) params.end_chapter = Number(genEndCh);
    return params;
  };

  const handleGenerate = () => {
    genMut.mutate(buildGenParams());
  };

  const handlePlan = () => {
    setPlanError(null);
    setPlanCancelledNotice(null);
    const params: any = {};
    if (batchSize) params.num_chapters = batchSize;
    if (genStartCh) params.start_chapter = Number(genStartCh);
    if (genEndCh) params.end_chapter = Number(genEndCh);
    planMut.mutate(params, {
      onSuccess: (data) => {
        setPlanTaskId(data.task_id);
      },
    });
  };

  const handlePolish = () => {
    const params: any = {};
    if (polishStartCh) params.start_chapter = Number(polishStartCh);
    if (polishEndCh) params.end_chapter = Number(polishEndCh);
    polishMut.mutate(params);
  };

  const isPlanPolling =
    !!planTaskId &&
    (!planTaskData ||
      planTaskData.status === "pending" ||
      planTaskData.status === "running");

  return (
    <Panel title="创作操作台">
      <div className="space-y-4">
        {/* Grouped Actions: Creation vs Project Management */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              className={btnPrimary}
              onClick={() => {
                if (showGenOptions) handlePlan();
                else setShowGenOptions(true);
              }}
              disabled={planMut.isPending || isPlanPolling}
            >
              {planMut.isPending || isPlanPolling ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <ListChecks className="h-4 w-4" />
              )}
              规划大纲
            </button>
            <button
              type="button"
              className={btnSecondary}
              onClick={() => {
                if (showGenOptions) handleGenerate();
                else setShowGenOptions(true);
              }}
              disabled={genMut.isPending}
            >
              {genMut.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Play className="h-4 w-4" />
              )}
              直接生成
            </button>
            <button
              type="button"
              className={btnSecondary}
              onClick={() => {
                if (showPolishOptions) handlePolish();
                else setShowPolishOptions(true);
              }}
              disabled={polishMut.isPending}
            >
              {polishMut.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Sparkles className="h-4 w-4" />
              )}
              润色章节
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className={btnSecondary}
              onClick={() => setShowResizeForm(!showResizeForm)}
              disabled={resizeMut.isPending}
            >
              {resizeMut.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Scaling className="h-4 w-4" />
              )}
              调整规模
            </button>
            <button
              type="button"
              className={btnSecondary}
              onClick={() => exportMut.mutate()}
              disabled={exportMut.isPending}
            >
              {exportMut.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Download className="h-4 w-4" />
              )}
              导出 TXT
            </button>
            {confirmDelete ? (
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className={btnDanger}
                  disabled={deleteMut.isPending}
                  onClick={async () => {
                    try {
                      await deleteMut.mutateAsync(id);
                      router.push("/novel");
                    } catch {
                      // Error is surfaced inline via deleteMut.isError
                    }
                  }}
                >
                  {deleteMut.isPending ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Trash2 className="h-4 w-4" />
                  )}
                  {deleteMut.isPending ? "删除中..." : "确认删除"}
                </button>
                <button
                  type="button"
                  className={btnSecondary}
                  disabled={deleteMut.isPending}
                  onClick={() => setConfirmDelete(false)}
                >
                  取消
                </button>
              </div>
            ) : (
              <button
                type="button"
                className={btnDanger}
                disabled={deleteMut.isPending}
                onClick={() => setConfirmDelete(true)}
              >
                <Trash2 className="h-4 w-4" />
                删除项目
              </button>
            )}
          </div>
        </div>

        {/* Generation options panel */}
        {showGenOptions && (
          <div className="rounded-[20px] border border-slate-100 bg-shell p-4">
            <div className="mb-3 flex items-center justify-between">
              <p className="text-sm font-semibold text-ink">章节生成参数</p>
              <button
                type="button"
                onClick={() => setShowGenOptions(false)}
                aria-label="关闭章节生成参数"
                className="text-slate-400 hover:text-slate-600"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              <div>
                <label className={labelCls}>批次大小</label>
                <input
                  type="number"
                  min={1}
                  max={100}
                  className={inputCls}
                  value={batchSize}
                  onChange={(e) => setBatchSize(Number(e.target.value) || 5)}
                />
              </div>
              <div>
                <label className={labelCls}>目标总章数</label>
                <input
                  type="number"
                  min={1}
                  className={inputCls}
                  placeholder="自动"
                  value={targetTotal}
                  onChange={(e) =>
                    setTargetTotal(e.target.value ? Number(e.target.value) : "")
                  }
                />
              </div>
              <div>
                <label className={labelCls}>起始章节</label>
                <input
                  type="number"
                  min={1}
                  className={inputCls}
                  placeholder="自动"
                  value={genStartCh}
                  onChange={(e) =>
                    setGenStartCh(e.target.value ? Number(e.target.value) : "")
                  }
                />
              </div>
              <div>
                <label className={labelCls}>结束章节</label>
                <input
                  type="number"
                  min={1}
                  className={inputCls}
                  placeholder="自动"
                  value={genEndCh}
                  onChange={(e) =>
                    setGenEndCh(e.target.value ? Number(e.target.value) : "")
                  }
                />
              </div>
            </div>
            <label className="mt-3 flex items-center gap-2 text-sm text-slate-600">
              <input
                type="checkbox"
                checked={silentMode}
                onChange={(e) => setSilentMode(e.target.checked)}
                className="accent-accent"
              />
              静默模式（跳过质量检查，加速生成）
            </label>
            <div className="mt-3 flex gap-2">
              <button
                type="button"
                className={btnPrimary}
                onClick={handlePlan}
                disabled={planMut.isPending || isPlanPolling}
              >
                {planMut.isPending || isPlanPolling ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <ListChecks className="h-4 w-4" />
                )}
                规划大纲
              </button>
              <button
                type="button"
                className={btnSecondary}
                onClick={handleGenerate}
                disabled={genMut.isPending}
              >
                {genMut.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Play className="h-4 w-4" />
                )}
                直接生成（跳过规划）
              </button>
            </div>
          </div>
        )}

        {/* Plan task polling status */}
        {isPlanPolling && (
          <div className="flex items-center gap-2 rounded-xl border border-sky-200 bg-sky-50 p-3 text-xs text-sky-700">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            正在规划大纲，请稍候...
            {planTaskData?.progress_msg && (
              <span className="text-slate-500">
                ({planTaskData.progress_msg})
              </span>
            )}
          </div>
        )}

        {/* Plan task failed or cancelled */}
        {planError && (
          <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
            {planError}
          </div>
        )}
        {planCancelledNotice && (
          <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
            {planCancelledNotice}
          </div>
        )}

        {/* Outline review panel */}
        {plannedOutlines && (
          <div className="space-y-3 rounded-[20px] border border-indigo-200 bg-indigo-50/30 p-4">
            <div className="flex items-center justify-between">
              <h4 className="flex items-center gap-2 text-sm font-semibold text-ink">
                <ListChecks className="h-4 w-4 text-indigo-600" />
                大纲规划结果
              </h4>
              <span className="text-xs text-slate-500">
                {plannedOutlines.length} 章
              </span>
            </div>
            {planContext && (
              <div className="flex gap-3 text-xs text-slate-500">
                {planContext.overdue_debts != null && (
                  <span>逾期债务: {planContext.overdue_debts}</span>
                )}
                {planContext.active_arcs != null && (
                  <span>活跃弧线: {planContext.active_arcs}</span>
                )}
                {planContext.total_planned != null && (
                  <span>规划章数: {planContext.total_planned}</span>
                )}
              </div>
            )}
            <div className="max-h-[480px] space-y-2 overflow-y-auto pr-1">
              {plannedOutlines.map((ch) => (
                <div
                  key={ch.chapter_number}
                  className="space-y-1 rounded-xl border border-slate-200 bg-white p-3"
                >
                  <div className="text-sm font-medium text-ink">
                    第{ch.chapter_number}章：{ch.title}
                  </div>
                  {ch.goal && (
                    <div className="text-sm text-slate-600">{ch.goal}</div>
                  )}
                  {ch.key_events?.length > 0 && (
                    <div className="text-xs text-slate-500">
                      关键事件：{ch.key_events.join("、")}
                    </div>
                  )}
                  {ch.mood && (
                    <div className="text-xs text-slate-500">
                      情绪基调：{ch.mood}
                    </div>
                  )}
                  {ch.chapter_brief && (
                    <div className="mt-1 space-y-0.5 border-t border-slate-100 pt-1 text-xs text-slate-400">
                      {ch.chapter_brief.main_conflict && (
                        <div>主冲突：{ch.chapter_brief.main_conflict}</div>
                      )}
                      {ch.chapter_brief.foreshadowing_collect?.length > 0 && (
                        <div>
                          收束伏笔：
                          {ch.chapter_brief.foreshadowing_collect.join("、")}
                        </div>
                      )}
                      {ch.chapter_brief.foreshadowing_plant?.length > 0 && (
                        <div>
                          埋设伏笔：
                          {ch.chapter_brief.foreshadowing_plant.join("、")}
                        </div>
                      )}
                    </div>
                  )}
                  {ch.revision_reason && (
                    <div className="mt-1 text-xs italic text-amber-600">
                      修订原因：{ch.revision_reason}
                    </div>
                  )}
                </div>
              ))}
            </div>
            <div className="flex gap-2 border-t border-slate-200 pt-2">
              <button
                type="button"
                className={btnPrimary}
                onClick={() => {
                  const start = plannedOutlines[0].chapter_number;
                  const end =
                    plannedOutlines[plannedOutlines.length - 1].chapter_number;
                  genMut.mutate({
                    start_chapter: start,
                    end_chapter: end,
                    silent: silentMode,
                    react_mode: false,
                  });
                  setPlannedOutlines(null);
                  setPlanContext(null);
                }}
                disabled={genMut.isPending}
              >
                {genMut.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Play className="h-4 w-4" />
                )}
                确认写作
              </button>
              <button
                type="button"
                className={btnSecondary}
                onClick={() => {
                  setPlannedOutlines(null);
                  setPlanContext(null);
                }}
              >
                取消
              </button>
            </div>
          </div>
        )}

        {/* Polish options panel */}
        {showPolishOptions && (
          <div className="rounded-[20px] border border-slate-100 bg-shell p-4">
            <div className="mb-3 flex items-center justify-between">
              <p className="text-sm font-semibold text-ink">润色参数</p>
              <button
                type="button"
                onClick={() => setShowPolishOptions(false)}
                aria-label="关闭润色参数"
                className="text-slate-400 hover:text-slate-600"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className={labelCls}>起始章节</label>
                <input
                  type="number"
                  min={1}
                  className={inputCls}
                  placeholder="第1章"
                  value={polishStartCh}
                  onChange={(e) =>
                    setPolishStartCh(
                      e.target.value ? Number(e.target.value) : ""
                    )
                  }
                />
              </div>
              <div>
                <label className={labelCls}>结束章节</label>
                <input
                  type="number"
                  min={1}
                  className={inputCls}
                  placeholder="最后一章"
                  value={polishEndCh}
                  onChange={(e) =>
                    setPolishEndCh(e.target.value ? Number(e.target.value) : "")
                  }
                />
              </div>
            </div>
            <button
              type="button"
              className={btnPrimary + " mt-3"}
              onClick={handlePolish}
              disabled={polishMut.isPending}
            >
              {polishMut.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Sparkles className="h-4 w-4" />
              )}
              开始润色
            </button>
          </div>
        )}

        {/* Resize panel */}
        {showResizeForm && (
          <div className="rounded-[20px] border border-slate-100 bg-shell p-4">
            <div className="mb-3 flex items-center justify-between">
              <p className="text-sm font-semibold text-ink">调整章节规模</p>
              <button
                type="button"
                onClick={() => setShowResizeForm(false)}
                aria-label="关闭调整规模表单"
                className="text-slate-400 hover:text-slate-600"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className={labelCls}>当前总章数</label>
                <input
                  type="number"
                  className={inputCls + " bg-slate-50"}
                  value={novel.total_chapters ?? 0}
                  disabled
                />
              </div>
              <div>
                <label className={labelCls}>新目标章数</label>
                <input
                  type="number"
                  min={1}
                  className={inputCls}
                  value={newTotal}
                  onChange={(e) =>
                    setNewTotal(e.target.value ? Number(e.target.value) : "")
                  }
                />
              </div>
            </div>
            <p className="mt-2 text-xs text-slate-500">
              扩容需要 LLM 生成新大纲，缩减立即生效。
            </p>
            <button
              type="button"
              className={btnPrimary + " mt-3"}
              onClick={() => {
                if (newTotal && newTotal !== novel.total_chapters) {
                  resizeMut.mutate(Number(newTotal), {
                    onSuccess: () => setShowResizeForm(false),
                  });
                }
              }}
              disabled={
                resizeMut.isPending ||
                !newTotal ||
                newTotal === novel.total_chapters
              }
            >
              {resizeMut.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Scaling className="h-4 w-4" />
              )}
              确认调整
            </button>
            {resizeMut.isError && (
              <div className="mt-2 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
                {(resizeMut.error as Error)?.message ?? "调整失败"}
              </div>
            )}
          </div>
        )}

        {/* Error/success messages */}
        {(genMut.isError ||
          planMut.isError ||
          polishMut.isError ||
          exportMut.isError ||
          deleteMut.isError) && (
          <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
            {(deleteMut.error as Error)?.message ??
              (genMut.error as Error)?.message ??
              (planMut.error as Error)?.message ??
              (polishMut.error as Error)?.message ??
              (exportMut.error as Error)?.message ??
              "操作失败"}
          </div>
        )}
        {resizeMut.isSuccess && (
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
            {(resizeMut.data as any)?.action === "expanding"
              ? "扩容任务已提交，请在右侧任务面板查看进度。"
              : `章节数已从 ${(resizeMut.data as any)?.old_total ?? "?"} 调整为 ${(resizeMut.data as any)?.new_total ?? "?"}`}
          </div>
        )}
        {genMut.isSuccess && (
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
            章节生成任务已提交，请在右侧任务面板查看进度。
          </div>
        )}
        {planMut.isSuccess &&
          !plannedOutlines &&
          !isPlanPolling &&
          !!planTaskId && (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
              大纲规划任务已提交，请稍候...
            </div>
          )}
        {polishMut.isSuccess && (
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
            润色任务已提交，请在右侧任务面板查看进度。
          </div>
        )}
        {exportMut.isSuccess && (
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
            <p className="font-medium">TXT 导出成功</p>
            {(exportMut.data as any)?.path && (
              <p className="mt-1 break-all font-mono text-[11px] text-emerald-800/90">
                保存路径：{(exportMut.data as any).path}
              </p>
            )}
          </div>
        )}
      </div>
    </Panel>
  );
}

// ─── Latest Chapter Preview Card ──────────────────────────────────────
function LatestChapterPreview({
  chapters,
  onNavigate,
  onOpenAudioDrama,
  onOpenStoryboard,
}: {
  chapters: any[];
  onNavigate?: (target: StudioNavigateTarget) => void;
  onOpenAudioDrama?: (chapterNum: number, title?: string) => void;
  onOpenStoryboard?: (chapterNum: number, title?: string) => void;
}) {
  if (!chapters || chapters.length === 0) return null;

  const latest = chapters[chapters.length - 1];
  const recentChapters = chapters.slice(-3);

  return (
    <Panel title="最新章节速览" description="快速跳转至正文读写或直接衍生本章音画内容">
      <div className="space-y-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-100 bg-shell/60 p-4">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-full bg-accent/10 px-2.5 py-0.5 font-mono text-xs font-semibold text-accent">
                第 {latest.chapter_number} 章
              </span>
              {latest.word_count != null && (
                <span className="text-xs text-slate-500">
                  {Number(latest.word_count).toLocaleString()} 字
                </span>
              )}
              {latest.published && (
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
                  <CheckCircle2 className="h-3 w-3" />
                  已发布
                </span>
              )}
            </div>
            <p className="mt-1.5 truncate text-base font-semibold text-ink">
              {latest.title || `第 ${latest.chapter_number} 章`}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {onNavigate && (
              <button
                type="button"
                onClick={() =>
                  onNavigate({
                    stage: "chapters",
                    chapterNum: latest.chapter_number,
                  })
                }
                className={btnBase + " bg-accent px-3.5 py-2 text-xs text-white hover:bg-accent/90 whitespace-nowrap"}
              >
                <FileText className="h-3.5 w-3.5" />
                阅读第 {latest.chapter_number} 章
              </button>
            )}
            {onOpenAudioDrama && (
              <button
                type="button"
                onClick={() =>
                  onOpenAudioDrama(latest.chapter_number, latest.title)
                }
                className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-200 bg-emerald-50/70 px-3 py-2 text-xs font-semibold text-emerald-700 transition hover:bg-emerald-100"
              >
                <Headphones className="h-3.5 w-3.5" />
                广播剧
              </button>
            )}
            {onOpenStoryboard && (
              <button
                type="button"
                onClick={() =>
                  onOpenStoryboard(latest.chapter_number, latest.title)
                }
                className="inline-flex items-center gap-1.5 rounded-xl border border-indigo-200 bg-indigo-50/70 px-3 py-2 text-xs font-semibold text-indigo-700 transition hover:bg-indigo-100"
              >
                <Clapperboard className="h-3.5 w-3.5" />
                漫剧分镜
              </button>
            )}
          </div>
        </div>

        {/* Quick chapter jump strip for recent chapters */}
        {recentChapters.length > 1 && onNavigate && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-slate-400">近期章节：</span>
            {recentChapters.map((ch) => (
              <button
                key={ch.chapter_number}
                type="button"
                onClick={() =>
                  onNavigate({
                    stage: "chapters",
                    chapterNum: ch.chapter_number,
                  })
                }
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-700 transition hover:border-accent/40 hover:text-accent"
              >
                <span className="font-mono text-[11px] text-slate-400">
                  #{String(ch.chapter_number).padStart(3, "0")}
                </span>
                <span className="max-w-[140px] truncate">
                  {ch.title || `第 ${ch.chapter_number} 章`}
                </span>
              </button>
            ))}
          </div>
        )}
      </div>
    </Panel>
  );
}

// ─── Outline Section ──────────────────────────────────────────────────
export function OutlineSection({ outline }: { outline: any }) {
  const [expanded, setExpanded] = useState(false);
  const [expandedChapters, setExpandedChapters] = useState<Set<number>>(
    new Set()
  );

  if (!outline) {
    return (
      <Panel title="大纲" description="项目创建后会生成大纲。">
        <p className="text-sm text-slate-500">暂无大纲数据</p>
      </Panel>
    );
  }

  const toggleChapter = (idx: number) => {
    setExpandedChapters((prev) => {
      const next = new Set(prev);
      if (next.has(idx)) next.delete(idx);
      else next.add(idx);
      return next;
    });
  };

  const renderChapterDetail = (ch: any, j: number) => {
    const isOpen = expandedChapters.has(j);
    return (
      <div key={j} className="border-b border-slate-50 last:border-0">
        <button
          type="button"
          onClick={() => toggleChapter(j)}
          className="flex w-full items-center gap-2 py-2 text-left text-sm hover:bg-shell/50"
        >
          {isOpen ? (
            <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-slate-400" />
          )}
          <span className="font-mono text-xs text-slate-400">
            {String(ch.chapter_number ?? j + 1).padStart(2, "0")}
          </span>
          <span className="flex-1 text-ink">
            {ch.title || `第 ${ch.chapter_number ?? j + 1} 章`}
          </span>
          {ch.mood && (
            <span className="rounded-full bg-amber-50 px-2 py-0.5 text-xs text-amber-700">
              {ch.mood}
            </span>
          )}
        </button>
        {isOpen && (
          <div className="ml-8 space-y-2 pb-3 text-sm">
            {ch.goal && (
              <div>
                <span className="text-xs font-semibold text-slate-500">
                  目标:{" "}
                </span>
                <span className="text-slate-700">{ch.goal}</span>
              </div>
            )}
            {ch.chapter_summary && (
              <div>
                <span className="text-xs font-semibold text-slate-500">
                  摘要:{" "}
                </span>
                <span className="text-slate-700">{ch.chapter_summary}</span>
              </div>
            )}
            {ch.key_events && ch.key_events.length > 0 && (
              <div>
                <span className="text-xs font-semibold text-slate-500">
                  关键事件:
                </span>
                <ul className="ml-4 mt-1 list-disc text-slate-700">
                  {ch.key_events.map((evt: string, k: number) => (
                    <li key={k} className="text-xs">
                      {evt}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {ch.involved_characters && ch.involved_characters.length > 0 && (
              <div>
                <span className="text-xs font-semibold text-slate-500">
                  涉及角色:{" "}
                </span>
                <span className="text-xs text-slate-700">
                  {ch.involved_characters.join(", ")}
                </span>
              </div>
            )}
          </div>
        )}
      </div>
    );
  };

  const renderOutline = () => {
    if (typeof outline === "string") {
      return (
        <pre className="whitespace-pre-wrap text-sm leading-7 text-slate-700">
          {outline}
        </pre>
      );
    }

    if (outline.acts && Array.isArray(outline.acts)) {
      return (
        <div className="space-y-4">
          {outline.acts.map((act: any, i: number) => (
            <div key={i} className="rounded-[20px] border border-slate-100 p-4">
              <p className="text-sm font-semibold text-ink">
                {act.title || `第 ${i + 1} 幕`}
              </p>
              {act.description && (
                <p className="mt-1 text-sm text-slate-600">{act.description}</p>
              )}
              {act.chapters && Array.isArray(act.chapters) && (
                <div className="mt-2">
                  {act.chapters.map(renderChapterDetail)}
                </div>
              )}
            </div>
          ))}
        </div>
      );
    }

    if (outline.volumes && Array.isArray(outline.volumes)) {
      return (
        <div className="space-y-4">
          {outline.volumes.map((vol: any, i: number) => (
            <div key={i} className="rounded-[20px] border border-slate-100 p-4">
              <p className="text-sm font-semibold text-ink">
                {vol.title || `第 ${i + 1} 卷`}
              </p>
              {vol.description && (
                <p className="mt-1 text-sm text-slate-600">{vol.description}</p>
              )}
              {vol.chapters && Array.isArray(vol.chapters) && (
                <div className="mt-2">
                  {vol.chapters.map(renderChapterDetail)}
                </div>
              )}
            </div>
          ))}
        </div>
      );
    }

    if (outline.chapters && Array.isArray(outline.chapters)) {
      return (
        <div className="space-y-4">
          {outline.main_storyline && (
            <div className="rounded-[20px] border border-accent/20 bg-accent/5 p-4">
              <p className="text-sm font-semibold text-accent">主线设定</p>
              <div className="mt-2 space-y-1 text-sm text-slate-700">
                {outline.main_storyline.protagonist_goal && (
                  <p>
                    <span className="font-semibold text-slate-500">目标: </span>
                    {outline.main_storyline.protagonist_goal}
                  </p>
                )}
                {outline.main_storyline.core_conflict && (
                  <p>
                    <span className="font-semibold text-slate-500">
                      核心冲突:{" "}
                    </span>
                    {outline.main_storyline.core_conflict}
                  </p>
                )}
                {outline.main_storyline.stakes && (
                  <p>
                    <span className="font-semibold text-slate-500">赌注: </span>
                    {outline.main_storyline.stakes}
                  </p>
                )}
              </div>
            </div>
          )}
          <div>{outline.chapters.map(renderChapterDetail)}</div>
        </div>
      );
    }

    return (
      <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded-[20px] bg-shell p-4 text-xs text-slate-600">
        {JSON.stringify(outline, null, 2)}
      </pre>
    );
  };

  return (
    <Panel title="大纲">
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        className="flex w-full items-center gap-2 text-sm font-semibold text-accent"
      >
        {expanded ? (
          <ChevronDown className="h-4 w-4" />
        ) : (
          <ChevronRight className="h-4 w-4" />
        )}
        {expanded ? "收起大纲" : "展开大纲"}
      </button>
      {expanded && <div className="mt-4">{renderOutline()}</div>}
    </Panel>
  );
}

// ─── Characters Section ───────────────────────────────────────────────
export function CharactersSection({ characters }: { characters: any[] }) {
  const [expanded, setExpanded] = useState(false);

  if (!characters || characters.length === 0) {
    return null;
  }

  return (
    <Panel title="角色设定">
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        className="flex w-full items-center gap-2 text-sm font-semibold text-accent"
      >
        {expanded ? (
          <ChevronDown className="h-4 w-4" />
        ) : (
          <ChevronRight className="h-4 w-4" />
        )}
        <Users className="h-4 w-4" />
        {expanded ? "收起" : `查看 ${characters.length} 个角色`}
      </button>
      {expanded && (
        <div className="mt-4 grid gap-3 md:grid-cols-2">
          {characters.map((char, i) => (
            <div
              key={char.character_id ?? i}
              className="rounded-[20px] border border-slate-100 p-4"
            >
              <div className="flex items-center gap-2">
                <p className="font-semibold text-ink">{char.name}</p>
                {char.role && (
                  <span className="rounded-full bg-accent/10 px-2 py-0.5 text-xs font-medium text-accent">
                    {char.role}
                  </span>
                )}
                {char.gender && (
                  <span className="text-xs text-slate-400">{char.gender}</span>
                )}
                {char.age && (
                  <span className="text-xs text-slate-400">{char.age}岁</span>
                )}
              </div>
              {char.occupation && (
                <p className="mt-1 text-xs text-slate-500">
                  职业: {char.occupation}
                </p>
              )}
              {char.description && (
                <p className="mt-2 text-sm leading-6 text-slate-600">
                  {char.description}
                </p>
              )}

              {char.appearance && typeof char.appearance === "object" && (
                <div className="mt-2">
                  <p className="text-xs font-semibold text-slate-500">外貌</p>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {char.appearance.height && (
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600">
                        {char.appearance.height}
                      </span>
                    )}
                    {char.appearance.build && (
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600">
                        {char.appearance.build}
                      </span>
                    )}
                    {char.appearance.hair && (
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600">
                        {char.appearance.hair}
                      </span>
                    )}
                    {char.appearance.eyes && (
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600">
                        {char.appearance.eyes}
                      </span>
                    )}
                    {char.appearance.clothing_style && (
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600">
                        {char.appearance.clothing_style}
                      </span>
                    )}
                    {char.appearance.distinctive_features?.map(
                      (f: string, k: number) => (
                        <span
                          key={k}
                          className="rounded bg-amber-50 px-1.5 py-0.5 text-xs text-amber-700"
                        >
                          {f}
                        </span>
                      )
                    )}
                  </div>
                </div>
              )}

              {char.personality && typeof char.personality === "object" && (
                <div className="mt-2">
                  <p className="text-xs font-semibold text-slate-500">性格</p>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {char.personality.traits?.map((t: string, k: number) => (
                      <span
                        key={k}
                        className="rounded bg-blue-50 px-1.5 py-0.5 text-xs text-blue-700"
                      >
                        {t}
                      </span>
                    ))}
                  </div>
                  {char.personality.motivation && (
                    <p className="mt-1 text-xs text-slate-500">
                      动机: {char.personality.motivation}
                    </p>
                  )}
                  {char.personality.flaw && (
                    <p className="mt-1 text-xs text-slate-500">
                      缺点: {char.personality.flaw}
                    </p>
                  )}
                  {char.personality.speech_style && (
                    <p className="mt-1 text-xs text-slate-500">
                      说话风格: {char.personality.speech_style}
                    </p>
                  )}
                </div>
              )}

              {char.character_arc && typeof char.character_arc === "object" && (
                <div className="mt-2">
                  <p className="text-xs font-semibold text-slate-500">
                    角色弧线
                  </p>
                  <div className="mt-1 flex items-center gap-1 text-xs text-slate-600">
                    <span className="rounded bg-slate-100 px-1.5 py-0.5">
                      {char.character_arc.initial_state || "?"}
                    </span>
                    <span className="text-slate-400">→</span>
                    <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-700">
                      {char.character_arc.final_state || "?"}
                    </span>
                  </div>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
}

// ─── World Setting Section ────────────────────────────────────────────
export function WorldSection({ worldSetting }: { worldSetting: any }) {
  const [expanded, setExpanded] = useState(false);

  if (!worldSetting) {
    return null;
  }

  const ws = typeof worldSetting === "string" ? null : worldSetting;

  return (
    <Panel title="世界观设定">
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        className="flex w-full items-center gap-2 text-sm font-semibold text-accent"
      >
        {expanded ? (
          <ChevronDown className="h-4 w-4" />
        ) : (
          <ChevronRight className="h-4 w-4" />
        )}
        <Globe className="h-4 w-4" />
        {expanded ? "收起" : "查看世界观"}
      </button>
      {expanded && (
        <div className="mt-4 space-y-4">
          {typeof worldSetting === "string" ? (
            <pre className="whitespace-pre-wrap text-sm leading-7 text-slate-700">
              {worldSetting}
            </pre>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-3 text-sm">
                {ws?.era && (
                  <div>
                    <span className="text-xs font-semibold text-slate-500">
                      时代
                    </span>
                    <p className="text-ink">{ws.era}</p>
                  </div>
                )}
                {ws?.location && (
                  <div>
                    <span className="text-xs font-semibold text-slate-500">
                      地点
                    </span>
                    <p className="text-ink">{ws.location}</p>
                  </div>
                )}
              </div>

              {ws?.power_system && (
                <div className="rounded-[16px] border border-slate-100 p-3">
                  <p className="text-sm font-semibold text-ink">
                    力量体系: {ws.power_system.name}
                  </p>
                  {ws.power_system.levels &&
                    ws.power_system.levels.length > 0 && (
                      <div className="mt-2 space-y-1">
                        {ws.power_system.levels.map((level: any, i: number) => (
                          <div key={i} className="flex items-start gap-2 text-xs">
                            <span className="min-w-[1.5rem] rounded bg-accent/10 px-1.5 py-0.5 text-center font-mono text-accent">
                              {level.rank ?? i + 1}
                            </span>
                            <span className="font-medium text-ink">
                              {level.name}
                            </span>
                            {level.description &&
                              level.description !== level.name && (
                                <span className="text-slate-500">
                                  - {level.description}
                                </span>
                              )}
                            {level.typical_abilities &&
                              level.typical_abilities.length > 0 && (
                                <span className="text-slate-400">
                                  ({level.typical_abilities.join(", ")})
                                </span>
                              )}
                          </div>
                        ))}
                      </div>
                    )}
                </div>
              )}

              {ws?.factions && ws.factions.length > 0 && (
                <div className="rounded-[16px] border border-slate-100 p-3">
                  <p className="text-sm font-semibold text-ink">势力</p>
                  <div className="mt-2 space-y-1">
                    {ws.factions.map((faction: any, i: number) => (
                      <div key={i} className="text-xs">
                        <span className="font-medium text-ink">
                          {faction.name || faction}
                        </span>
                        {faction.description && (
                          <span className="ml-1 text-slate-500">
                            - {faction.description}
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {ws?.rules && ws.rules.length > 0 && (
                <div className="rounded-[16px] border border-slate-100 p-3">
                  <p className="text-sm font-semibold text-ink">世界规则</p>
                  <ul className="mt-2 list-disc space-y-1 pl-4">
                    {ws.rules.map((rule: string, i: number) => (
                      <li key={i} className="text-xs text-slate-700">
                        {rule}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {ws?.terms && Object.keys(ws.terms).length > 0 && (
                <div className="rounded-[16px] border border-slate-100 p-3">
                  <p className="text-sm font-semibold text-ink">专有名词</p>
                  <div className="mt-2 grid grid-cols-2 gap-1">
                    {Object.entries(ws.terms).map(([term, desc]: [string, any]) => (
                      <div key={term} className="text-xs">
                        <span className="font-medium text-ink">{term}</span>
                        {desc && (
                          <span className="ml-1 text-slate-500">: {desc}</span>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </Panel>
  );
}
