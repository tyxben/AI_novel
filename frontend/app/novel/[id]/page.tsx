"use client";

import { useState, use, useCallback, useEffect, useMemo, useRef } from "react";
import dynamic from "next/dynamic";
import { useQueryClient } from "@tanstack/react-query";
import { useNovel, useTasks } from "@/lib/hooks";
import { subscribeTaskProgress } from "@/lib/use-task-stream";
import type { TaskDetail } from "@/lib/types";
import { PageHeader } from "@/components/layout/page-header";
import { OverviewSection } from "@/components/feature/novel/overview-section";
import { ActiveTaskPanel } from "@/components/feature/novel/active-task-panel";
import {
  tabActive,
  tabInactive,
  type NovelTabKey,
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
} from "lucide-react";

function TabLoadingFallback() {
  return (
    <div className="flex items-center justify-center rounded-[20px] border border-slate-100 bg-white py-16 text-sm text-slate-400">
      <Loader2 className="mr-2 h-4 w-4 animate-spin" />
      加载模块中...
    </div>
  );
}

// ─── Lazy-loaded non-initial tabs ─────────────────────────────────────
const ChaptersSection = dynamic(() => import("@/components/feature/novel/chapters-section").then((m) => m.ChaptersSection), { ssr: false, loading: () => <TabLoadingFallback /> });
const SettingsEditorSection = dynamic(() => import("@/components/feature/novel/settings-editor-section").then((m) => m.SettingsEditorSection), { ssr: false, loading: () => <TabLoadingFallback /> });
const FeedbackSection = dynamic(() => import("@/components/feature/novel/feedback-edit-sections").then((m) => m.FeedbackSection), { ssr: false, loading: () => <TabLoadingFallback /> });
const EditSection = dynamic(() => import("@/components/feature/novel/feedback-edit-sections").then((m) => m.EditSection), { ssr: false, loading: () => <TabLoadingFallback /> });
const AgentChatSection = dynamic(() => import("@/components/feature/novel/agent-chat-section").then((m) => m.AgentChatSection), { ssr: false, loading: () => <TabLoadingFallback /> });
const NarrativeControlSection = dynamic(() => import("@/components/feature/novel/narrative-control-section").then((m) => m.NarrativeControlSection), { ssr: false, loading: () => <TabLoadingFallback /> });
const AssetBiblePanel = dynamic(() => import("@/components/feature/asset-bible-panel").then((m) => m.AssetBiblePanel), { ssr: false, loading: () => <TabLoadingFallback /> });
const EditorialStudioPanel = dynamic(() => import("@/components/feature/editorial-studio-panel").then((m) => m.EditorialStudioPanel), { ssr: false, loading: () => <TabLoadingFallback /> });
const PublishingStudioPanel = dynamic(() => import("@/components/feature/publishing-studio-panel").then((m) => m.PublishingStudioPanel), { ssr: false, loading: () => <TabLoadingFallback /> });

// ─── Lazy-loaded drawers ──────────────────────────────────────────────
const WritersRoomDrawer = dynamic(() => import("@/components/feature/writers-room-drawer").then((m) => m.WritersRoomDrawer), { ssr: false });
const AudioDramaDrawer = dynamic(() => import("@/components/feature/audio-drama-drawer").then((m) => m.AudioDramaDrawer), { ssr: false });
const StoryboardStudioDrawer = dynamic(() => import("@/components/feature/storyboard-studio-drawer").then((m) => m.StoryboardStudioDrawer), { ssr: false });
const IpDeckDrawer = dynamic(() => import("@/components/feature/ip-deck-drawer").then((m) => m.IpDeckDrawer), { ssr: false });

const TABS: ReadonlyArray<{ key: NovelTabKey; label: string; icon: typeof BookOpenText }> = [
  { key: "overview", label: "总览", icon: BookOpenText },
  { key: "chapters", label: "章节", icon: FileText },
  { key: "settings", label: "设定", icon: Settings2 },
  { key: "assets", label: "资产圣经", icon: Palette },
  { key: "editorial", label: "主编体检", icon: Activity },
  { key: "publish", label: "发布宣发", icon: Send },
  { key: "feedback", label: "反馈", icon: MessageSquare },
  { key: "edit", label: "AI编辑", icon: Pencil },
  { key: "agent", label: "Agent 对话", icon: Bot },
  { key: "narrative", label: "叙事控制", icon: GitBranch },
];

export default function NovelDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const [writersRoomOpen, setWritersRoomOpen] = useState(false);
  const [audioDramaTarget, setAudioDramaTarget] = useState<DrawerChapterTarget | null>(null);
  const [storyboardTarget, setStoryboardTarget] = useState<DrawerChapterTarget | null>(null);
  const [ipDeckOpen, setIpDeckOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<NovelTabKey>("overview");
  const [visitedTabs, setVisitedTabs] = useState<Set<NovelTabKey>>(
    () => new Set<NovelTabKey>(["overview"])
  );

  const handleSelectTab = useCallback((tab: NovelTabKey) => {
    setActiveTab(tab);
    setVisitedTabs((prev) => {
      if (prev.has(tab)) return prev;
      const next = new Set(prev);
      next.add(tab);
      return next;
    });
  }, []);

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
    handleSelectTab("chapters");
  }, [handleSelectTab]);

  const { data: novel, isLoading, isError, error } = useNovel(id);
  const qc = useQueryClient();
  const { data: tasks } = useTasks(20);
  const taskStreamsRef = useRef<Map<string, () => void>>(new Map());

  const activeTaskIds = useMemo(() => {
    if (!tasks) return [];
    return tasks
      .filter((t: TaskDetail) => {
        if (t.status !== "pending" && t.status !== "running") return false;
        const projectPath = String(t.params?.project_path || "").replace(/[\\/]+$/, "");
        const matchesPath =
          Boolean(projectPath) &&
          (projectPath === id ||
            projectPath.endsWith(`/${id}`) ||
            projectPath.endsWith(`\\${id}`));
        return (
          matchesPath ||
          t.params?.novel_id === id ||
          t.params?.project_id === id
        );
      })
      .map((t) => t.task_id)
      .sort();
  }, [tasks, id]);

  const activeTaskIdsKey = activeTaskIds.join(",");

  // Real-time SSE streaming for active tasks in this novel workspace
  // (with automatic polling fallback inside subscribeTaskProgress)
  useEffect(() => {
    const activeSet = new Set(activeTaskIds);
    const streams = taskStreamsRef.current;

    // Unsubscribe tasks that are no longer active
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
        },
        onError: () => {
          streams.delete(taskId);
        },
      });
      streams.set(taskId, unsub);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTaskIdsKey, id, qc]);

  // Clean up all task SSE subscriptions when switching novels or unmounting
  useEffect(() => {
    const streams = taskStreamsRef.current;
    return () => {
      for (const unsub of streams.values()) {
        unsub();
      }
      streams.clear();
    };
  }, [id]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24 text-slate-500">
        <Loader2 className="mr-2 h-5 w-5 animate-spin" />
        加载项目...
      </div>
    );
  }

  if (isError) {
    return (
      <>
        <PageHeader
          eyebrow="小说项目"
          title="加载失败"
          description={(error as Error)?.message ?? "未知错误"}
        />
        <div className="px-6 py-6 md:px-8">
          <div className="rounded-[20px] border border-rose-200 bg-rose-50 p-5 text-sm text-rose-700">
            无法加载项目数据。请确认后端服务正在运行，且项目 ID 正确。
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

  const isFullWidthTab =
    activeTab === "agent" ||
    activeTab === "assets" ||
    activeTab === "editorial" ||
    activeTab === "publish";

  return (
    <>
      <PageHeader
        eyebrow="小说项目"
        title={novel.title || `项目 ${id}`}
        description={`${novel.genre} / ${novel.style_name || "默认风格"} / 目标 ${((novel.target_words ?? 0) / 10000).toFixed(0)} 万字`}
      />

      {/* Tab navigation */}
      <div className="flex flex-wrap gap-2 px-6 pb-2 pt-2 md:px-8 overflow-x-auto">
        {TABS.map((tab) => (
          <button
            key={tab.key}
            onClick={() => handleSelectTab(tab.key)}
            className={activeTab === tab.key ? tabActive : tabInactive}
          >
            <tab.icon className="mr-1.5 inline h-4 w-4" />
            {tab.label}
          </button>
        ))}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {(novel.chapters?.length ?? 0) > 0 && (
            <>
              <button
                type="button"
                onClick={() => {
                  const latest = novel.chapters![novel.chapters!.length - 1];
                  setAudioDramaTarget({ chapterNum: latest.chapter_number, title: latest.title });
                }}
                className={tabInactive + " border border-slate-200 bg-white"}
              >
                <Headphones className="mr-1.5 inline h-4 w-4 text-emerald-600" />
                广播剧
              </button>
              <button
                type="button"
                onClick={() => {
                  const latest = novel.chapters![novel.chapters!.length - 1];
                  setStoryboardTarget({ chapterNum: latest.chapter_number, title: latest.title });
                }}
                className={tabInactive + " border border-slate-200 bg-white"}
              >
                <Clapperboard className="mr-1.5 inline h-4 w-4 text-indigo-600" />
                漫剧分镜
              </button>
            </>
          )}
          <button
            type="button"
            onClick={() => setIpDeckOpen(true)}
            className={tabInactive + " border border-slate-200 bg-white"}
          >
            <Presentation className="mr-1.5 inline h-4 w-4 text-amber-600" />
            IP 提案 PPT
          </button>
          <button
            type="button"
            onClick={() => setWritersRoomOpen(true)}
            className={tabInactive + " border border-slate-200 bg-white"}
          >
            <Sparkles className="mr-1.5 inline h-4 w-4 text-accent" />
            编剧室
          </button>
        </div>
      </div>

      {/* Drawers — dynamically loaded and mounted only when opened */}
      {writersRoomOpen && (
        <WritersRoomDrawer novelId={id} open={writersRoomOpen} onClose={handleCloseWritersRoom} />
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
        <IpDeckDrawer novelId={id} novelTitle={novel.title} open={ipDeckOpen} onClose={handleCloseIpDeck} />
      )}

      <div
        className={`grid gap-5 px-6 py-4 md:px-8 overflow-hidden ${
          isFullWidthTab ? "" : "xl:grid-cols-[minmax(0,1.45fr)_360px]"
        }`}
      >
        {/* Left column — lazy-mount on first visit, then CSS toggle preserves state */}
        <div className="min-w-0 space-y-5">
          <div style={{ display: activeTab === "overview" ? "block" : "none" }}>
            <OverviewSection novel={novel} id={id} />
          </div>
          {visitedTabs.has("chapters") && (
            <div style={{ display: activeTab === "chapters" ? "block" : "none" }}>
              <ChaptersSection
                chapters={novel.chapters ?? []}
                novelId={id}
                onOpenAudioDrama={handleOpenAudioDrama}
                onOpenStoryboard={handleOpenStoryboard}
              />
            </div>
          )}
          {visitedTabs.has("settings") && (
            <div style={{ display: activeTab === "settings" ? "block" : "none" }}>
              <SettingsEditorSection novelId={id} />
            </div>
          )}
          {activeTab === "assets" && (
            <AssetBiblePanel
              novelId={id}
              novelTitle={novel.title}
              onGoToChapters={handleGoToChapters}
            />
          )}
          {activeTab === "editorial" && (
            <EditorialStudioPanel
              novelId={id}
              novelTitle={novel.title}
              totalChapters={novel.chapters?.length ?? 0}
            />
          )}
          {activeTab === "publish" && (
            <PublishingStudioPanel novelId={id} novelTitle={novel.title} />
          )}
          {visitedTabs.has("feedback") && (
            <div style={{ display: activeTab === "feedback" ? "block" : "none" }}>
              <FeedbackSection novelId={id} totalChapters={novel.total_chapters ?? 0} />
            </div>
          )}
          {visitedTabs.has("edit") && (
            <div style={{ display: activeTab === "edit" ? "block" : "none" }}>
              <EditSection novelId={id} />
            </div>
          )}
          {visitedTabs.has("agent") && (
            <div style={{ display: activeTab === "agent" ? "block" : "none" }} className="overflow-hidden">
              <AgentChatSection novelId={id} />
            </div>
          )}
          {visitedTabs.has("narrative") && (
            <div style={{ display: activeTab === "narrative" ? "block" : "none" }}>
              <NarrativeControlSection novelId={id} />
            </div>
          )}
        </div>

        {/* Right column — hidden on agent, assets, editorial & publish tabs to give full width */}
        {!isFullWidthTab && (
          <div className="space-y-5">
            <ActiveTaskPanel novelId={id} />
          </div>
        )}
      </div>
    </>
  );
}
