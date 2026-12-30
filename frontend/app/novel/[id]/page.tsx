"use client";

import { useState, use, useCallback, useEffect, useMemo, useRef } from "react";
import Link from "next/link";
import dynamic from "next/dynamic";
import { useQueryClient } from "@tanstack/react-query";
import { useNovel, useTasks } from "@/lib/hooks";
import { subscribeTaskProgress } from "@/lib/use-task-stream";
import { formatStyleLabel, matchNovelTask } from "@/lib/labels";
import type { TaskDetail } from "@/lib/types";
import { PageHeader } from "@/components/layout/page-header";
import { OverviewSection } from "@/components/feature/novel/overview-section";
import { ActiveTaskPanel } from "@/components/feature/novel/active-task-panel";
import {
  tabActive,
  tabInactive,
  subTabActive,
  subTabInactive,
  btnCls,
  btnPrimary,
  btnSecondary,
  inputCls,
  type NovelStageKey,
  type OverviewSubTab,
  type ChaptersSubTab,
  type AssetsSubTab,
  type EditorialSubTab,
  type PublishSubTab,
  type StudioNavigateTarget,
  type DrawerChapterTarget,
} from "@/components/feature/novel/shared-styles";
import {
  Loader2,
  Sparkles,
  MessageSquare,
  Pencil,
  BookOpenText,
  FileText,
  Settings2,
  Bot,
  Send,
  GitBranch,
  Headphones,
  Clapperboard,
  Presentation,
  Palette,
  Activity,
  Film,
  ArrowUpRight,
  RotateCw,
  ArrowLeft,
  AlertTriangle,
  Layers,
  Wand2,
  Feather,
} from "lucide-react";

function TabLoadingFallback() {
  return (
    <div className="flex items-center justify-center rounded-[20px] border border-slate-100 bg-white py-16 text-sm text-slate-400">
      <Loader2 className="mr-2 h-4 w-4 animate-spin" />
      加载模块中...
    </div>
  );
}

// ─── Lazy-loaded non-initial views ────────────────────────────────────
const ChaptersSection = dynamic(
  () => import("@/components/feature/novel/chapters-section").then((m) => m.ChaptersSection),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const SettingsEditorSection = dynamic(
  () => import("@/components/feature/novel/settings-editor-section").then((m) => m.SettingsEditorSection),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const FeedbackSection = dynamic(
  () => import("@/components/feature/novel/feedback-edit-sections").then((m) => m.FeedbackSection),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const EditSection = dynamic(
  () => import("@/components/feature/novel/feedback-edit-sections").then((m) => m.EditSection),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const AgentChatSection = dynamic(
  () => import("@/components/feature/novel/agent-chat-section").then((m) => m.AgentChatSection),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const NarrativeControlSection = dynamic(
  () => import("@/components/feature/novel/narrative-control-section").then((m) => m.NarrativeControlSection),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const AssetBiblePanel = dynamic(
  () => import("@/components/feature/asset-bible-panel").then((m) => m.AssetBiblePanel),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const EditorialStudioPanel = dynamic(
  () => import("@/components/feature/editorial-studio-panel").then((m) => m.EditorialStudioPanel),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const PublishingStudioPanel = dynamic(
  () => import("@/components/feature/publishing-studio-panel").then((m) => m.PublishingStudioPanel),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const LiveChapterWriterPanel = dynamic(
  () => import("@/components/feature/novel/live-chapter-writer-panel").then((m) => m.LiveChapterWriterPanel),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const StyleClonerPanel = dynamic(
  () => import("@/components/feature/novel/style-cloner-panel").then((m) => m.StyleClonerPanel),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);
const VolumeConsoleSection = dynamic(
  () => import("@/components/feature/novel/volume-console-section").then((m) => m.VolumeConsoleSection),
  { ssr: false, loading: () => <TabLoadingFallback /> }
);

// ─── Lazy-loaded drawers ──────────────────────────────────────────────
const WritersRoomDrawer = dynamic(
  () => import("@/components/feature/writers-room-drawer").then((m) => m.WritersRoomDrawer),
  { ssr: false }
);
const AudioDramaDrawer = dynamic(
  () => import("@/components/feature/audio-drama-drawer").then((m) => m.AudioDramaDrawer),
  { ssr: false }
);
const StoryboardStudioDrawer = dynamic(
  () => import("@/components/feature/storyboard-studio-drawer").then((m) => m.StoryboardStudioDrawer),
  { ssr: false }
);
const IpDeckDrawer = dynamic(
  () => import("@/components/feature/ip-deck-drawer").then((m) => m.IpDeckDrawer),
  { ssr: false }
);

// ─── 5 Primary Creator Studio Stages ──────────────────────────────────
const STAGES: ReadonlyArray<{
  key: NovelStageKey;
  label: string;
  icon: typeof BookOpenText;
}> = [
  { key: "overview", label: "创作总览", icon: BookOpenText },
  { key: "chapters", label: "正文读写", icon: FileText },
  { key: "assets", label: "资产圣经", icon: Palette },
  { key: "editorial", label: "主编体检", icon: Activity },
  { key: "publish", label: "发布宣发", icon: Send },
];

const OVERVIEW_SUBTABS: ReadonlyArray<{
  key: OverviewSubTab;
  label: string;
  icon: typeof BookOpenText;
}> = [
  { key: "overview", label: "项目总览", icon: BookOpenText },
  { key: "volumes", label: "多卷控制台", icon: Layers },
];

const CHAPTERS_SUBTABS: ReadonlyArray<{
  key: ChaptersSubTab;
  label: string;
  icon: typeof FileText;
}> = [
  { key: "reader", label: "章节阅读与编辑", icon: FileText },
  { key: "live", label: "流式伴写工坊", icon: Feather },
];

const ASSETS_SUBTABS: ReadonlyArray<{
  key: AssetsSubTab;
  label: string;
  icon: typeof Palette;
}> = [
  { key: "bible", label: "IP 资产圣经", icon: Palette },
  { key: "settings", label: "角色与世界观设定", icon: Settings2 },
  { key: "narrative", label: "叙事控制与伏笔", icon: GitBranch },
  { key: "style", label: "样章文风克隆", icon: Wand2 },
];

const EDITORIAL_SUBTABS: ReadonlyArray<{
  key: EditorialSubTab;
  label: string;
  icon: typeof Activity;
}> = [
  { key: "studio", label: "128K 体检 & 黄金三章", icon: Activity },
  { key: "agent", label: "Agent 智能对话", icon: Bot },
  { key: "feedback", label: "读者反馈改稿", icon: MessageSquare },
  { key: "edit", label: "AI 精准编辑", icon: Pencil },
];

const PUBLISH_SUBTABS: ReadonlyArray<{
  key: PublishSubTab;
  label: string;
  icon: typeof Send;
}> = [
  { key: "publishing", label: "EPUB3 & 平台宣发", icon: Send },
  { key: "media", label: "音画衍生 & 路演工坊", icon: Film },
];

export default function NovelDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);

  // Drawers
  const [writersRoomOpen, setWritersRoomOpen] = useState(false);
  const [audioDramaTarget, setAudioDramaTarget] = useState<DrawerChapterTarget | null>(null);
  const [storyboardTarget, setStoryboardTarget] = useState<DrawerChapterTarget | null>(null);
  const [ipDeckOpen, setIpDeckOpen] = useState(false);

  // 5-Stage navigation + per-stage secondary sub-tabs
  const [activeStage, setActiveStage] = useState<NovelStageKey>("overview");
  const [overviewSubTab, setOverviewSubTab] = useState<OverviewSubTab>("overview");
  const [chaptersSubTab, setChaptersSubTab] = useState<ChaptersSubTab>("reader");
  const [liveWriteChapterNum, setLiveWriteChapterNum] = useState<number | null>(null);
  const [assetsSubTab, setAssetsSubTab] = useState<AssetsSubTab>("bible");
  const [editorialSubTab, setEditorialSubTab] = useState<EditorialSubTab>("studio");
  const [publishSubTab, setPublishSubTab] = useState<PublishSubTab>("publishing");

  // External chapter focus request (e.g. clicking "阅读第 N 章" from Overview)
  const [requestedChapter, setRequestedChapter] = useState<{
    chapterNum: number;
    nonce: number;
  } | null>(null);

  // Selected chapter for Media & Pitch Studio launcher (defaults to Chapter 1 / first chapter)
  const [mediaChapterNum, setMediaChapterNum] = useState<number | null>(null);

  // Track lazy-mounted persistent panels so state is preserved on tab switches
  const [visitedPanels, setVisitedPanels] = useState<Set<string>>(
    () => new Set<string>(["overview"])
  );

  const markVisited = useCallback((panelKey: string) => {
    setVisitedPanels((prev) => {
      if (prev.has(panelKey)) return prev;
      const next = new Set(prev);
      next.add(panelKey);
      return next;
    });
  }, []);

  // Ensure the active stage and its active sub-panel are always marked visited
  // so AssetBiblePanel, EditorialStudioPanel, PublishingStudioPanel, etc. stay mounted once visited.
  useEffect(() => {
    setVisitedPanels((prev) => {
      const keysToAdd: string[] = [activeStage];
      if (activeStage === "overview") keysToAdd.push(`overview:${overviewSubTab}`);
      if (activeStage === "chapters") keysToAdd.push(`chapters:${chaptersSubTab}`);
      if (activeStage === "assets") keysToAdd.push(`assets:${assetsSubTab}`);
      if (activeStage === "editorial") keysToAdd.push(`editorial:${editorialSubTab}`);
      if (activeStage === "publish") keysToAdd.push(`publish:${publishSubTab}`);
      if (keysToAdd.every((k) => prev.has(k))) return prev;
      const next = new Set(prev);
      for (const k of keysToAdd) next.add(k);
      return next;
    });
  }, [activeStage, overviewSubTab, chaptersSubTab, assetsSubTab, editorialSubTab, publishSubTab]);

  const handleSelectStage = useCallback(
    (stage: NovelStageKey) => {
      setActiveStage(stage);
      markVisited(stage);
    },
    [markVisited]
  );

  const handleSelectOverviewSubTab = useCallback(
    (sub: OverviewSubTab) => {
      setOverviewSubTab(sub);
      markVisited(`overview:${sub}`);
    },
    [markVisited]
  );

  const handleSelectChaptersSubTab = useCallback(
    (sub: ChaptersSubTab) => {
      setChaptersSubTab(sub);
      markVisited(`chapters:${sub}`);
    },
    [markVisited]
  );

  const handleSelectAssetsSubTab = useCallback(
    (sub: AssetsSubTab) => {
      setAssetsSubTab(sub);
      markVisited(`assets:${sub}`);
    },
    [markVisited]
  );

  const handleSelectEditorialSubTab = useCallback(
    (sub: EditorialSubTab) => {
      setEditorialSubTab(sub);
      markVisited(`editorial:${sub}`);
    },
    [markVisited]
  );

  const handleSelectPublishSubTab = useCallback(
    (sub: PublishSubTab) => {
      setPublishSubTab(sub);
      markVisited(`publish:${sub}`);
    },
    [markVisited]
  );

  const handleNavigate = useCallback(
    (target: StudioNavigateTarget) => {
      setActiveStage(target.stage);
      markVisited(target.stage);
      if (target.chapterNum != null) {
        setRequestedChapter((prev) => ({
          chapterNum: target.chapterNum!,
          nonce: (prev?.nonce ?? 0) + 1,
        }));
      }
      if (target.overviewSubTab) {
        setOverviewSubTab(target.overviewSubTab);
        markVisited(`overview:${target.overviewSubTab}`);
      }
      if (target.chaptersSubTab) {
        setChaptersSubTab(target.chaptersSubTab);
        markVisited(`chapters:${target.chaptersSubTab}`);
      }
      if (target.liveWriteChapterNum != null) {
        setLiveWriteChapterNum(target.liveWriteChapterNum);
      }
      if (target.assetsSubTab) {
        setAssetsSubTab(target.assetsSubTab);
        markVisited(`assets:${target.assetsSubTab}`);
      }
      if (target.editorialSubTab) {
        setEditorialSubTab(target.editorialSubTab);
        markVisited(`editorial:${target.editorialSubTab}`);
      }
      if (target.publishSubTab) {
        setPublishSubTab(target.publishSubTab);
        markVisited(`publish:${target.publishSubTab}`);
      }
    },
    [markVisited]
  );

  const handleCloseWritersRoom = useCallback(() => setWritersRoomOpen(false), []);
  const handleCloseAudioDrama = useCallback(() => setAudioDramaTarget(null), []);
  const handleCloseStoryboard = useCallback(() => setStoryboardTarget(null), []);
  const handleCloseIpDeck = useCallback(() => setIpDeckOpen(false), []);
  const handleOpenAudioDrama = useCallback((chapterNum: number, title?: string) => {
    setAudioDramaTarget({ chapterNum, title });
  }, []);
  const handleOpenStoryboard = useCallback((chapterNum: number, title?: string) => {
    setStoryboardTarget({ chapterNum, title });
  }, []);
  const handleGoToChapters = useCallback(() => {
    handleSelectStage("chapters");
  }, [handleSelectStage]);

  const { data: novel, isLoading, isError, error, refetch, isFetching } = useNovel(id);
  const qc = useQueryClient();
  const { data: tasks } = useTasks(20);
  const taskStreamsRef = useRef<Map<string, () => void>>(new Map());

  const chapters = useMemo(() => novel?.chapters ?? [], [novel?.chapters]);

  // Default Media Studio chapter selector to the FIRST chapter (Chapter 1)
  useEffect(() => {
    if (chapters.length === 0) {
      setMediaChapterNum(null);
      return;
    }
    setMediaChapterNum((prev) => {
      if (prev != null && chapters.some((c: any) => c.chapter_number === prev)) {
        return prev;
      }
      return chapters[0].chapter_number;
    });
  }, [chapters]);

  const selectedMediaChapter = useMemo(() => {
    if (chapters.length === 0) return null;
    return (
      chapters.find((c: any) => c.chapter_number === mediaChapterNum) ?? chapters[0]
    );
  }, [chapters, mediaChapterNum]);

  const novelMatchedTasks = useMemo(() => {
    if (!tasks) return [];
    return tasks.filter((t: TaskDetail) => matchNovelTask(t, id));
  }, [tasks, id]);

  const hasNovelTasks = novelMatchedTasks.length > 0;

  const activeTaskIds = useMemo(() => {
    return novelMatchedTasks
      .filter((t: TaskDetail) => {
        const status = String(t.status);
        return (
          status === "pending" || status === "running" || status === "queued"
        );
      })
      .map((t) => t.task_id)
      .sort();
  }, [novelMatchedTasks]);

  const activeTaskIdsKey = activeTaskIds.join(",");

  // Real-time SSE streaming for active tasks in this novel workspace
  useEffect(() => {
    const activeSet = new Set(activeTaskIds);
    const streams = taskStreamsRef.current;

    for (const [taskId, unsub] of streams.entries()) {
      if (!activeSet.has(taskId)) {
        unsub();
        streams.delete(taskId);
      }
    }

    const patchTaskCaches = (updated: TaskDetail) => {
      qc.setQueryData<TaskDetail>(["task", updated.task_id], updated);
      qc.setQueriesData<TaskDetail[]>({ queryKey: ["tasks"] }, (prev) => {
        if (!Array.isArray(prev)) return prev;
        let found = false;
        const next = prev.map((item) => {
          if (item.task_id === updated.task_id) {
            found = true;
            return { ...item, ...updated };
          }
          return item;
        });
        return found ? next : [updated, ...prev];
      });
    };

    for (const taskId of activeTaskIds) {
      if (streams.has(taskId)) continue;
      const unsub = subscribeTaskProgress(taskId, {
        pollIntervalMs: 2000,
        onUpdate: (updatedTask) => {
          patchTaskCaches(updatedTask);
        },
        onDone: (finalTask) => {
          patchTaskCaches(finalTask);
          streams.delete(taskId);
          qc.invalidateQueries({ queryKey: ["tasks"] });
          qc.invalidateQueries({ queryKey: ["novel", id] });
          qc.removeQueries({ queryKey: ["chapter", id] });
          qc.invalidateQueries({ queryKey: ["novel-settings", id] });
          // Invalidate narrative control queries (both actual hook keys & canonical aliases)
          qc.invalidateQueries({ queryKey: ["narrative-overview", id] });
          qc.invalidateQueries({ queryKey: ["narrative-debts", id] });
          qc.invalidateQueries({ queryKey: ["volumes-summary", id] });
          qc.invalidateQueries({ queryKey: ["narrative-volumes", id] });
          qc.invalidateQueries({ queryKey: ["story-arcs", id] });
          qc.invalidateQueries({ queryKey: ["narrative-arcs", id] });
          qc.invalidateQueries({ queryKey: ["knowledge-graph", id] });
          qc.invalidateQueries({ queryKey: ["narrative-graph", id] });
          qc.invalidateQueries({ queryKey: ["chapter-brief", id] });

          if (finalTask.status === "completed" && typeof window !== "undefined") {
            window.dispatchEvent(
              new CustomEvent("ai-novel:novel-updated", { detail: { novelId: id } })
            );
          }
        },
        onError: () => {
          streams.delete(taskId);
        },
      });
      streams.set(taskId, unsub);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTaskIdsKey, id, qc]);

  useEffect(() => {
    const streams = taskStreamsRef.current;
    return () => {
      for (const unsub of streams.values()) {
        unsub();
      }
      streams.clear();
    };
  }, [id]);

  if (isLoading && !novel) {
    return (
      <div className="flex items-center justify-center py-24 text-slate-500">
        <Loader2 className="mr-2 h-5 w-5 animate-spin" />
        加载项目...
      </div>
    );
  }

  if (isError && !novel) {
    return (
      <>
        <PageHeader
          eyebrow="小说项目"
          title="加载失败"
          description={(error as Error)?.message ?? "未知错误"}
        />
        <div className="px-6 py-6 md:px-8">
          <div className="space-y-4 rounded-[20px] border border-rose-200 bg-rose-50 p-5 text-sm text-rose-700">
            <p>无法加载项目数据。请确认后端服务正在运行，且项目 ID 正确。</p>
            <div className="flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                onClick={() => void refetch()}
                disabled={isFetching}
                className={btnPrimary}
              >
                {isFetching ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <RotateCw className="h-4 w-4" />
                )}
                重试
              </button>
              <Link href="/novel" className={btnSecondary}>
                <ArrowLeft className="h-4 w-4" />
                返回小说列表
              </Link>
            </div>
          </div>
        </div>
      </>
    );
  }

  if (!novel) {
    return (
      <div className="flex items-center justify-center py-24 text-slate-500">
        项目不存在
      </div>
    );
  }

  const showRightTaskRail = activeStage === "overview" && hasNovelTasks;

  return (
    <>
      <PageHeader
        eyebrow="小说创作工坊"
        title={novel.title || `项目 ${id}`}
        description={`${novel.genre} / ${formatStyleLabel(novel.style_name)} / 目标 ${((novel.target_words ?? 0) / 10000).toFixed(0)} 万字`}
      />

      {/* 5-Stage Single-Row Studio Navigation Bar */}
      <div className="flex items-center justify-between gap-3 border-b border-slate-100 px-6 py-2.5 md:px-8">
        <div
          role="tablist"
          aria-label="小说创作阶段"
          className="flex items-center gap-1.5 overflow-x-auto"
        >
          {STAGES.map((stage) => {
            const Icon = stage.icon;
            const active = activeStage === stage.key;
            return (
              <button
                key={stage.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => handleSelectStage(stage.key)}
                className={active ? tabActive : tabInactive}
              >
                <Icon className="mr-1.5 h-4 w-4 shrink-0" />
                {stage.label}
              </button>
            );
          })}
        </div>

        <button
          type="button"
          onClick={() => setWritersRoomOpen(true)}
          className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-accent/25 bg-accent/5 px-3.5 py-2 text-sm font-semibold text-accent transition hover:bg-accent/10 cursor-pointer whitespace-nowrap"
        >
          <Sparkles className="h-4 w-4" />
          编剧室
        </button>
      </div>

      {/* Drawers — dynamically loaded and mounted only when opened */}
      {writersRoomOpen && (
        <WritersRoomDrawer
          novelId={id}
          open={writersRoomOpen}
          onClose={handleCloseWritersRoom}
        />
      )}
      {audioDramaTarget !== null && (
        <AudioDramaDrawer
          key={`audio-${id}-${audioDramaTarget.chapterNum}`}
          novelId={id}
          chapterNum={audioDramaTarget.chapterNum}
          chapterTitle={audioDramaTarget.title}
          open={true}
          onClose={handleCloseAudioDrama}
        />
      )}
      {storyboardTarget !== null && (
        <StoryboardStudioDrawer
          key={`sb-${id}-${storyboardTarget.chapterNum}`}
          novelId={id}
          chapterNum={storyboardTarget.chapterNum}
          chapterTitle={storyboardTarget.title}
          open={true}
          onClose={handleCloseStoryboard}
        />
      )}
      {ipDeckOpen && (
        <IpDeckDrawer
          novelId={id}
          novelTitle={novel.title}
          open={ipDeckOpen}
          onClose={handleCloseIpDeck}
        />
      )}

      {/* Non-destructive warning banner when background refetch fails while cached novel exists */}
      {isError && novel && (
        <div className="px-6 pt-4 md:px-8">
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-950"
          >
            <span className="inline-flex items-center gap-2 font-medium">
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" />
              <span>
                后台刷新项目数据失败，当前未保存内容已保留
                {(error as Error)?.message ? `（${(error as Error).message}）` : ""}
              </span>
            </span>
            <button
              type="button"
              onClick={() => void refetch()}
              disabled={isFetching}
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-amber-300 bg-white px-3 py-1.5 text-xs font-semibold text-amber-900 transition hover:bg-amber-100 disabled:opacity-50"
            >
              {isFetching ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RotateCw className="h-3.5 w-3.5" />
              )}
              重试
            </button>
          </div>
        </div>
      )}

      {/* Main Workspace Area */}
      <div
        className={`grid gap-5 px-6 py-5 md:px-8 ${
          showRightTaskRail ? "xl:grid-cols-[minmax(0,1.45fr)_340px]" : ""
        }`}
      >
        <div className="min-w-0 space-y-5">
          {/* Show active background task panel inline on full-width stages when tasks are running */}
          {!showRightTaskRail && activeTaskIds.length > 0 && (
            <ActiveTaskPanel novelId={id} />
          )}

          {/* Stage 1: 创作总览 + 多卷控制台 */}
          <div
            style={{ display: activeStage === "overview" ? "block" : "none" }}
            className="space-y-4"
          >
            <div
              role="tablist"
              aria-label="创作总览子模块"
              className="inline-flex flex-wrap items-center gap-1 rounded-2xl border border-slate-200/70 bg-shell/80 p-1"
            >
              {OVERVIEW_SUBTABS.map((sub) => {
                const Icon = sub.icon;
                const active = overviewSubTab === sub.key;
                return (
                  <button
                    key={sub.key}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    onClick={() => handleSelectOverviewSubTab(sub.key)}
                    className={active ? subTabActive : subTabInactive}
                  >
                    <Icon className="h-3.5 w-3.5" />
                    {sub.label}
                  </button>
                );
              })}
            </div>

            <div style={{ display: overviewSubTab === "overview" ? "block" : "none" }}>
              <OverviewSection
                novel={novel}
                id={id}
                onNavigate={handleNavigate}
                onOpenAudioDrama={handleOpenAudioDrama}
                onOpenStoryboard={handleOpenStoryboard}
              />
            </div>

            {visitedPanels.has("overview:volumes") && (
              <div style={{ display: overviewSubTab === "volumes" ? "block" : "none" }}>
                <VolumeConsoleSection
                  novelId={id}
                  onOpenChapter={(chapterNum) =>
                    handleNavigate({
                      stage: "chapters",
                      chaptersSubTab: "reader",
                      chapterNum,
                    })
                  }
                  onStartLiveWrite={(chapterNum) =>
                    handleNavigate({
                      stage: "chapters",
                      chaptersSubTab: "live",
                      liveWriteChapterNum: chapterNum,
                    })
                  }
                />
              </div>
            )}
          </div>

          {/* Stage 2: 正文读写 (Split-Pane Reader/Editor + Live Streaming Writer) */}
          {visitedPanels.has("chapters") && (
            <div
              style={{ display: activeStage === "chapters" ? "block" : "none" }}
              className="space-y-4"
            >
              <div
                role="tablist"
                aria-label="正文读写子模块"
                className="inline-flex flex-wrap items-center gap-1 rounded-2xl border border-slate-200/70 bg-shell/80 p-1"
              >
                {CHAPTERS_SUBTABS.map((sub) => {
                  const Icon = sub.icon;
                  const active = chaptersSubTab === sub.key;
                  return (
                    <button
                      key={sub.key}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      onClick={() => handleSelectChaptersSubTab(sub.key)}
                      className={active ? subTabActive : subTabInactive}
                    >
                      <Icon className="h-3.5 w-3.5" />
                      {sub.label}
                    </button>
                  );
                })}
              </div>

              {visitedPanels.has("chapters:reader") && (
                <div style={{ display: chaptersSubTab === "reader" ? "block" : "none" }}>
                  <ChaptersSection
                    chapters={chapters}
                    novelId={id}
                    initialChapterNum={requestedChapter?.chapterNum ?? null}
                    initialChapterNonce={requestedChapter?.nonce ?? 0}
                    onOpenAudioDrama={handleOpenAudioDrama}
                    onOpenStoryboard={handleOpenStoryboard}
                    onNavigate={handleNavigate}
                  />
                </div>
              )}

              {visitedPanels.has("chapters:live") && (
                <div style={{ display: chaptersSubTab === "live" ? "block" : "none" }}>
                  <LiveChapterWriterPanel
                    novelId={id}
                    nextChapterNum={
                      liveWriteChapterNum ??
                      Math.max(
                        1,
                        chapters.reduce(
                          (m: number, c: any) =>
                            Math.max(m, Number(c?.chapter_number) || 0),
                          0
                        ) + 1
                      )
                    }
                    totalChapters={novel.total_chapters ?? Math.max(chapters.length, 1)}
                    onChapterGenerated={(chapterNum) =>
                      handleNavigate({
                        stage: "chapters",
                        chaptersSubTab: "reader",
                        chapterNum,
                      })
                    }
                  />
                </div>
              )}
            </div>
          )}

          {/* Stage 3: 资产圣经 (Defaults directly to IP 资产圣经, kept mounted once visited) */}
          {visitedPanels.has("assets") && (
            <div
              style={{ display: activeStage === "assets" ? "block" : "none" }}
              className="space-y-4"
            >
              <div
                role="tablist"
                aria-label="资产圣经子模块"
                className="inline-flex flex-wrap items-center gap-1 rounded-2xl border border-slate-200/70 bg-shell/80 p-1"
              >
                {ASSETS_SUBTABS.map((sub) => {
                  const Icon = sub.icon;
                  const active = assetsSubTab === sub.key;
                  return (
                    <button
                      key={sub.key}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      onClick={() => handleSelectAssetsSubTab(sub.key)}
                      className={active ? subTabActive : subTabInactive}
                    >
                      <Icon className="h-3.5 w-3.5" />
                      {sub.label}
                    </button>
                  );
                })}
              </div>

              {visitedPanels.has("assets:bible") && (
                <div style={{ display: assetsSubTab === "bible" ? "block" : "none" }}>
                  <AssetBiblePanel
                    novelId={id}
                    novelTitle={novel.title}
                    onGoToChapters={handleGoToChapters}
                  />
                </div>
              )}
              {visitedPanels.has("assets:settings") && (
                <div style={{ display: assetsSubTab === "settings" ? "block" : "none" }}>
                  <SettingsEditorSection novelId={id} />
                </div>
              )}
              {visitedPanels.has("assets:narrative") && (
                <div style={{ display: assetsSubTab === "narrative" ? "block" : "none" }}>
                  <NarrativeControlSection novelId={id} />
                </div>
              )}
              {visitedPanels.has("assets:style") && (
                <div style={{ display: assetsSubTab === "style" ? "block" : "none" }}>
                  <StyleClonerPanel
                    novelId={id}
                    genre={novel.genre}
                    styleName={novel.style_name}
                  />
                </div>
              )}
            </div>
          )}

          {/* Stage 4: 主编体检 (Defaults directly to 128K 体检 & 黄金三章, kept mounted once visited) */}
          {visitedPanels.has("editorial") && (
            <div
              style={{ display: activeStage === "editorial" ? "block" : "none" }}
              className="space-y-4"
            >
              <div
                role="tablist"
                aria-label="主编体检子模块"
                className="inline-flex flex-wrap items-center gap-1 rounded-2xl border border-slate-200/70 bg-shell/80 p-1"
              >
                {EDITORIAL_SUBTABS.map((sub) => {
                  const Icon = sub.icon;
                  const active = editorialSubTab === sub.key;
                  return (
                    <button
                      key={sub.key}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      onClick={() => handleSelectEditorialSubTab(sub.key)}
                      className={active ? subTabActive : subTabInactive}
                    >
                      <Icon className="h-3.5 w-3.5" />
                      {sub.label}
                    </button>
                  );
                })}
              </div>

              {visitedPanels.has("editorial:studio") && (
                <div style={{ display: editorialSubTab === "studio" ? "block" : "none" }}>
                  <EditorialStudioPanel
                    novelId={id}
                    novelTitle={novel.title}
                    totalChapters={chapters.length}
                  />
                </div>
              )}
              {visitedPanels.has("editorial:agent") && (
                <div
                  style={{ display: editorialSubTab === "agent" ? "block" : "none" }}
                  className="overflow-hidden"
                >
                  <AgentChatSection novelId={id} />
                </div>
              )}
              {visitedPanels.has("editorial:feedback") && (
                <div style={{ display: editorialSubTab === "feedback" ? "block" : "none" }}>
                  <FeedbackSection
                    novelId={id}
                    totalChapters={novel.total_chapters ?? 0}
                  />
                </div>
              )}
              {visitedPanels.has("editorial:edit") && (
                <div style={{ display: editorialSubTab === "edit" ? "block" : "none" }}>
                  <EditSection novelId={id} />
                </div>
              )}
            </div>
          )}

          {/* Stage 5: 发布宣发 (Defaults directly to EPUB3 & 平台宣发, kept mounted once visited) */}
          {visitedPanels.has("publish") && (
            <div
              style={{ display: activeStage === "publish" ? "block" : "none" }}
              className="space-y-4"
            >
              <div
                role="tablist"
                aria-label="发布宣发子模块"
                className="inline-flex flex-wrap items-center gap-1 rounded-2xl border border-slate-200/70 bg-shell/80 p-1"
              >
                {PUBLISH_SUBTABS.map((sub) => {
                  const Icon = sub.icon;
                  const active = publishSubTab === sub.key;
                  return (
                    <button
                      key={sub.key}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      onClick={() => handleSelectPublishSubTab(sub.key)}
                      className={active ? subTabActive : subTabInactive}
                    >
                      <Icon className="h-3.5 w-3.5" />
                      {sub.label}
                    </button>
                  );
                })}
              </div>

              {visitedPanels.has("publish:publishing") && (
                <div style={{ display: publishSubTab === "publishing" ? "block" : "none" }}>
                  <PublishingStudioPanel novelId={id} novelTitle={novel.title} />
                </div>
              )}

              {visitedPanels.has("publish:media") && (
                <div
                  style={{ display: publishSubTab === "media" ? "block" : "none" }}
                  className="space-y-5"
                >
                  {/* Chapter Selector Bar (defaults to Chapter 1) */}
                  <div className="flex flex-col gap-3 rounded-[22px] border border-slate-200/80 bg-white p-5 sm:flex-row sm:items-center sm:justify-between">
                    <div>
                      <h3 className="text-base font-semibold text-ink">
                        音画衍生 & 路演工坊
                      </h3>
                      <p className="mt-0.5 text-xs text-slate-500">
                        选择目标章节一键启动多角色广播剧或漫剧分镜，或为整书生成 10 页 IP 路演提案 PPT。
                      </p>
                    </div>
                    <div className="flex items-center gap-2.5 sm:min-w-[280px]">
                      <label
                        htmlFor="media-chapter-select"
                        className="shrink-0 text-xs font-semibold text-slate-500"
                      >
                        目标章节
                      </label>
                      {chapters.length > 0 ? (
                        <select
                          id="media-chapter-select"
                          value={selectedMediaChapter?.chapter_number ?? chapters[0].chapter_number}
                          onChange={(e) => setMediaChapterNum(Number(e.target.value))}
                          className={inputCls + " py-2"}
                        >
                          {chapters.map((ch: any) => (
                            <option key={ch.chapter_number} value={ch.chapter_number}>
                              第 {ch.chapter_number} 章 · {ch.title || `第 ${ch.chapter_number} 章`}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <span className="text-xs text-slate-400">暂无已生成章节</span>
                      )}
                    </div>
                  </div>

                  {/* 3-Card Studio Launcher */}
                  <div className="grid gap-4 md:grid-cols-3">
                    {/* Card 1: Audio Drama */}
                    <div className="flex flex-col justify-between rounded-[22px] border border-emerald-200/70 bg-gradient-to-br from-white to-emerald-50/40 p-5 shadow-sm">
                      <div>
                        <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-emerald-100/80 text-emerald-700">
                          <Headphones className="h-5 w-5" />
                        </div>
                        <h4 className="mt-4 text-base font-semibold text-ink">
                          多角色广播剧
                        </h4>
                        <p className="mt-1.5 text-sm leading-6 text-slate-600">
                          自动拆解旁白与角色对白、绑定音色并批量合成有声广播剧成片。
                        </p>
                        {selectedMediaChapter && (
                          <p className="mt-3 rounded-xl bg-white/80 px-3 py-1.5 text-xs text-emerald-700 ring-1 ring-emerald-200/70">
                            当前选中：第 {selectedMediaChapter.chapter_number} 章《
                            {selectedMediaChapter.title || `第 ${selectedMediaChapter.chapter_number} 章`}》
                          </p>
                        )}
                      </div>
                      <button
                        type="button"
                        disabled={!selectedMediaChapter}
                        onClick={() => {
                          if (!selectedMediaChapter) return;
                          handleOpenAudioDrama(
                            selectedMediaChapter.chapter_number,
                            selectedMediaChapter.title
                          );
                        }}
                        className={btnCls + " mt-5 w-full justify-center bg-emerald-600 text-white hover:bg-emerald-700"}
                      >
                        <Headphones className="h-4 w-4" />
                        启动广播剧工坊
                        <ArrowUpRight className="h-4 w-4" />
                      </button>
                    </div>

                    {/* Card 2: Storyboard Studio */}
                    <div className="flex flex-col justify-between rounded-[22px] border border-indigo-200/70 bg-gradient-to-br from-white to-indigo-50/40 p-5 shadow-sm">
                      <div>
                        <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-indigo-100/80 text-indigo-700">
                          <Clapperboard className="h-5 w-5" />
                        </div>
                        <h4 className="mt-4 text-base font-semibold text-ink">
                          推文漫剧分镜
                        </h4>
                        <p className="mt-1.5 text-sm leading-6 text-slate-600">
                          继承 IP 资产圣经角色视觉锚点，生成分镜脚本、出图提示词与推文短视频素材。
                        </p>
                        {selectedMediaChapter && (
                          <p className="mt-3 rounded-xl bg-white/80 px-3 py-1.5 text-xs text-indigo-700 ring-1 ring-indigo-200/70">
                            当前选中：第 {selectedMediaChapter.chapter_number} 章《
                            {selectedMediaChapter.title || `第 ${selectedMediaChapter.chapter_number} 章`}》
                          </p>
                        )}
                      </div>
                      <button
                        type="button"
                        disabled={!selectedMediaChapter}
                        onClick={() => {
                          if (!selectedMediaChapter) return;
                          handleOpenStoryboard(
                            selectedMediaChapter.chapter_number,
                            selectedMediaChapter.title
                          );
                        }}
                        className={btnCls + " mt-5 w-full justify-center bg-indigo-600 text-white hover:bg-indigo-700"}
                      >
                        <Clapperboard className="h-4 w-4" />
                        启动漫剧分镜台
                        <ArrowUpRight className="h-4 w-4" />
                      </button>
                    </div>

                    {/* Card 3: IP Pitch Deck PPT */}
                    <div className="flex flex-col justify-between rounded-[22px] border border-amber-200/70 bg-gradient-to-br from-white to-amber-50/40 p-5 shadow-sm">
                      <div>
                        <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-amber-100/80 text-amber-700">
                          <Presentation className="h-5 w-5" />
                        </div>
                        <h4 className="mt-4 text-base font-semibold text-ink">
                          10 页 IP 路演提案 PPT
                        </h4>
                        <p className="mt-1.5 text-sm leading-6 text-slate-600">
                          面向平台主编与影视改编方，一键生成世界观、核心卖点与商业化路演 PPTX。
                        </p>
                        <p className="mt-3 rounded-xl bg-white/80 px-3 py-1.5 text-xs text-amber-700 ring-1 ring-amber-200/70">
                          作用范围：全书《{novel.title || id}》
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => setIpDeckOpen(true)}
                        className={btnCls + " mt-5 w-full justify-center bg-amber-600 text-white hover:bg-amber-700"}
                      >
                        <Presentation className="h-4 w-4" />
                        生成 IP 路演 PPT
                        <ArrowUpRight className="h-4 w-4" />
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Right column — task queue rail on Overview */}
        {showRightTaskRail && (
          <div className="space-y-5">
            <ActiveTaskPanel novelId={id} />
          </div>
        )}
      </div>
    </>
  );
}
