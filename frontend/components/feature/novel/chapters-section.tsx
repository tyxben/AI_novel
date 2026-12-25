"use client";

import { useState, useEffect, useMemo, useRef } from "react";
import {
  useChapter,
  useSaveChapter,
  useProofreadChapter,
  useApplyFixes,
  usePublishChapters,
  useUpdateChapterMetadata,
} from "@/lib/hooks";
import { Panel } from "@/components/ui/panel";
import { StatusBadge } from "@/components/ui/status-badge";
import {
  Loader2,
  Pencil,
  FileText,
  Save,
  Search,
  Check,
  CheckCircle2,
  Circle,
  Headphones,
  Clapperboard,
  ChevronLeft,
  ChevronRight,
  X,
  SlidersHorizontal,
  Sparkles,
} from "lucide-react";
import {
  btnPrimary,
  btnSecondary,
  inputCls,
  type StudioNavigateTarget,
} from "./shared-styles";

type FilterStatus = "all" | "published" | "draft";
type ReaderFontSize = "sm" | "md" | "lg";

const FONT_SIZE_CLASSES: Record<ReaderFontSize, string> = {
  sm: "text-sm leading-7",
  md: "text-[15.5px] leading-8",
  lg: "text-[17px] leading-9",
};

const ISSUE_TYPE_LABELS: Record<string, string> = {
  punctuation: "标点",
  grammar: "语法",
  typo: "错别字",
  word_choice: "用词",
  redundancy: "冗余",
};

// ─── Editable Chapter Title ───────────────────────────────────────────
export function EditableTitle({
  novelId,
  chapter,
  className = "text-sm font-medium",
}: {
  novelId: string;
  chapter: any;
  className?: string;
}) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(
    chapter.title || `第 ${chapter.chapter_number} 章`
  );
  const updateMut = useUpdateChapterMetadata(novelId);

  useEffect(() => {
    if (!editing) {
      setTitle(chapter.title || `第 ${chapter.chapter_number} 章`);
    }
  }, [chapter.title, chapter.chapter_number, editing]);

  const handleSave = () => {
    const trimmed = title.trim();
    if (
      trimmed &&
      trimmed !== (chapter.title || `第 ${chapter.chapter_number} 章`)
    ) {
      updateMut.mutate({ chapterNum: chapter.chapter_number, title: trimmed });
    }
    setEditing(false);
  };

  if (editing) {
    return (
      <input
        autoFocus
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        onBlur={handleSave}
        onKeyDown={(e) => {
          e.stopPropagation();
          if (e.key === "Enter") {
            e.preventDefault();
            handleSave();
          }
          if (e.key === "Escape") {
            setTitle(chapter.title || `第 ${chapter.chapter_number} 章`);
            setEditing(false);
          }
        }}
        onKeyUp={(e) => e.stopPropagation()}
        onClick={(e) => e.stopPropagation()}
        className={`w-full max-w-md border-b-2 border-accent bg-transparent text-ink outline-none ${className}`}
      />
    );
  }

  return (
    <span
      className={`inline-flex items-center gap-1.5 text-ink cursor-pointer hover:text-accent transition ${className}`}
      onClick={(e) => {
        e.stopPropagation();
        setEditing(true);
      }}
      title="点击编辑章节标题"
    >
      <span>{chapter.title || `第 ${chapter.chapter_number} 章`}</span>
      <Pencil className="h-3.5 w-3.5 shrink-0 text-slate-300" />
    </span>
  );
}

// ─── Chapters Section (Split-Pane Reader & Editor Studio) ─────────────
export function ChaptersSection({
  chapters,
  novelId,
  initialChapterNum,
  initialChapterNonce,
  onOpenAudioDrama,
  onOpenStoryboard,
  onNavigate,
}: {
  chapters: any[];
  novelId: string;
  initialChapterNum?: number | null;
  initialChapterNonce?: number;
  onOpenAudioDrama?: (chapterNum: number, title?: string) => void;
  onOpenStoryboard?: (chapterNum: number, title?: string) => void;
  onNavigate?: (target: StudioNavigateTarget) => void;
}) {
  const publishMut = usePublishChapters(novelId);

  // Selected chapter — auto-selects initialChapterNum or first chapter
  const [selectedChapterNum, setSelectedChapterNum] = useState<number | null>(() => {
    if (
      initialChapterNum != null &&
      chapters.some((ch) => ch.chapter_number === initialChapterNum)
    ) {
      return initialChapterNum;
    }
    return chapters[0]?.chapter_number ?? null;
  });

  // Sync external navigation jump requests (e.g. from OverviewSection)
  useEffect(() => {
    if (
      initialChapterNum != null &&
      chapters.some((ch) => ch.chapter_number === initialChapterNum)
    ) {
      setSelectedChapterNum(initialChapterNum);
    }
  }, [initialChapterNum, initialChapterNonce, chapters]);

  // Ensure a valid chapter is always selected when chapters list updates
  useEffect(() => {
    if (chapters.length === 0) {
      setSelectedChapterNum(null);
      return;
    }
    setSelectedChapterNum((prev) => {
      if (prev != null && chapters.some((ch) => ch.chapter_number === prev)) {
        return prev;
      }
      return chapters[0].chapter_number;
    });
  }, [chapters]);

  // Directory search & filter state
  const [searchQuery, setSearchQuery] = useState("");
  const [filterStatus, setFilterStatus] = useState<FilterStatus>("all");
  const [fontSize, setFontSize] = useState<ReaderFontSize>("md");

  // Collapsible batch publish controls
  const [showBatchPublish, setShowBatchPublish] = useState(false);
  const [batchUpTo, setBatchUpTo] = useState<number | "">(1);

  const publishedCount = useMemo(
    () => chapters.filter((ch) => ch.published).length,
    [chapters]
  );

  const draftCount = chapters.length - publishedCount;

  const filteredChapters = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return chapters.filter((ch) => {
      if (filterStatus === "published" && !ch.published) return false;
      if (filterStatus === "draft" && ch.published) return false;
      if (!q) return true;
      const numStr = String(ch.chapter_number);
      const padded = numStr.padStart(3, "0");
      const title = String(ch.title || "").toLowerCase();
      return (
        numStr.includes(q) ||
        padded.includes(q) ||
        `第${numStr}章`.includes(q) ||
        title.includes(q)
      );
    });
  }, [chapters, filterStatus, searchQuery]);

  const selectedIndex = useMemo(
    () => chapters.findIndex((ch) => ch.chapter_number === selectedChapterNum),
    [chapters, selectedChapterNum]
  );

  const selectedChapter =
    selectedIndex >= 0 ? chapters[selectedIndex] : chapters[0] ?? null;
  const prevChapter = selectedIndex > 0 ? chapters[selectedIndex - 1] : null;
  const nextChapter =
    selectedIndex >= 0 && selectedIndex < chapters.length - 1
      ? chapters[selectedIndex + 1]
      : null;

  const handleTogglePublish = (ch: any) => {
    publishMut.mutate({
      chapters: [ch.chapter_number],
      published: !ch.published,
    });
  };

  const handleBatchPublish = () => {
    if (!batchUpTo) return;
    const nums = chapters
      .filter((ch) => ch.chapter_number <= Number(batchUpTo) && !ch.published)
      .map((ch) => ch.chapter_number);
    if (nums.length === 0) {
      setShowBatchPublish(false);
      return;
    }
    publishMut.mutate({ chapters: nums, published: true });
    setShowBatchPublish(false);
  };

  if (!chapters || chapters.length === 0) {
    return (
      <Panel title="正文读写">
        <div className="flex flex-col items-center py-12 text-slate-500">
          <FileText className="mb-3 h-9 w-9 text-slate-300" />
          <p className="text-sm font-medium text-ink">暂无已生成的章节</p>
          <p className="mt-1 text-xs text-slate-400">
            回到「创作总览」规划大纲或直接生成章节，即可在此沉浸式阅读与精修。
          </p>
          {onNavigate && (
            <button
              type="button"
              onClick={() => onNavigate({ stage: "overview" })}
              className={btnPrimary + " mt-4"}
            >
              前往创作总览生成章节
            </button>
          )}
        </div>
      </Panel>
    );
  }

  return (
    <div className="grid grid-cols-1 gap-5 lg:grid-cols-[270px_minmax(0,1fr)]">
      {/* Left Pane: Chapter Directory */}
      <aside className="flex flex-col rounded-[24px] border border-slate-200/80 bg-white p-4 shadow-sm">
        <div className="flex items-center justify-between gap-2 pb-3">
          <div>
            <h2 className="text-sm font-semibold text-ink">章节目录</h2>
            <p className="mt-0.5 text-[11px] text-slate-400">
              共 {chapters.length} 章 · 已发布 {publishedCount}
            </p>
          </div>
          <button
            type="button"
            onClick={() => {
              setBatchUpTo(chapters.length);
              setShowBatchPublish((prev) => !prev);
            }}
            className="inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 transition hover:bg-shell hover:text-ink"
          >
            <SlidersHorizontal className="h-3 w-3" />
            批量发布
          </button>
        </div>

        {/* Collapsible Batch Publish Drawer */}
        {showBatchPublish && (
          <div className="mb-3 rounded-2xl border border-slate-200/80 bg-shell/80 p-3 space-y-2.5">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-ink">批量标记已发布</span>
              <button
                type="button"
                onClick={() => setShowBatchPublish(false)}
                className="text-slate-400 hover:text-slate-600"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div className="flex items-center gap-1.5 text-xs text-slate-600">
              <span>前</span>
              <input
                type="number"
                min={1}
                max={chapters.length}
                className={inputCls + " w-16 py-1 text-center text-xs"}
                value={batchUpTo}
                onChange={(e) =>
                  setBatchUpTo(e.target.value ? Number(e.target.value) : "")
                }
              />
              <span>章设为已发布</span>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className="inline-flex flex-1 items-center justify-center gap-1 rounded-xl bg-accent px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-accent/90 disabled:opacity-50"
                onClick={handleBatchPublish}
                disabled={publishMut.isPending || !batchUpTo}
              >
                {publishMut.isPending ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Check className="h-3 w-3" />
                )}
                确认
              </button>
              <button
                type="button"
                className="rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-shell"
                onClick={() => setShowBatchPublish(false)}
              >
                取消
              </button>
            </div>
            {publishMut.isError && (
              <p className="text-[11px] text-rose-600">
                {(publishMut.error as Error)?.message ?? "操作失败"}
              </p>
            )}
          </div>
        )}

        {/* Search Input */}
        <div className="relative mb-2.5">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="搜索章号或标题..."
            className="w-full rounded-xl border border-slate-200 bg-shell/50 py-2 pl-8 pr-7 text-xs text-ink outline-none transition focus:border-accent focus:bg-white"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => setSearchQuery("")}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600"
              aria-label="清空搜索"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        {/* Filter Pills */}
        <div className="mb-3 grid grid-cols-3 gap-1 rounded-xl bg-shell/80 p-1 text-xs">
          {(
            [
              { key: "all", label: `全部 (${chapters.length})` },
              { key: "published", label: `已发布 (${publishedCount})` },
              { key: "draft", label: `草稿 (${draftCount})` },
            ] as const
          ).map((pill) => (
            <button
              key={pill.key}
              type="button"
              onClick={() => setFilterStatus(pill.key)}
              className={`rounded-lg py-1 text-[11px] font-semibold transition ${
                filterStatus === pill.key
                  ? "bg-white text-accent shadow-sm"
                  : "text-slate-500 hover:text-ink"
              }`}
            >
              {pill.label.split(" ")[0]}
            </button>
          ))}
        </div>

        {/* Scrollable Chapter List */}
        <div className="max-h-[72vh] space-y-1 overflow-y-auto pr-1">
          {filteredChapters.length === 0 ? (
            <div className="py-10 text-center text-xs text-slate-400">
              没有匹配的章节
            </div>
          ) : (
            filteredChapters.map((ch) => {
              const isSelected =
                selectedChapter?.chapter_number === ch.chapter_number;
              return (
                <button
                  key={ch.chapter_number}
                  type="button"
                  onClick={() => setSelectedChapterNum(ch.chapter_number)}
                  className={`group flex w-full items-start gap-2.5 rounded-2xl border px-3 py-2.5 text-left transition ${
                    isSelected
                      ? "bg-accent/10 border-accent/30 text-accent"
                      : "border-transparent hover:bg-shell text-ink"
                  }`}
                >
                  <span
                    className={`mt-0.5 shrink-0 font-mono text-[11px] font-semibold ${
                      isSelected ? "text-accent" : "text-slate-400"
                    }`}
                  >
                    #{String(ch.chapter_number).padStart(3, "0")}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p
                      className={`truncate text-sm font-medium ${
                        isSelected ? "text-accent" : "text-ink"
                      }`}
                    >
                      {ch.title || `第 ${ch.chapter_number} 章`}
                    </p>
                    <div className="mt-1 flex items-center justify-between gap-2 text-[11px] text-slate-400">
                      <span>
                        {ch.word_count != null
                          ? `${Number(ch.word_count).toLocaleString()} 字`
                          : "待统计"}
                      </span>
                      <span
                        className="inline-flex items-center gap-1"
                        title={ch.published ? "已发布" : "草稿"}
                      >
                        <span
                          className={`h-2 w-2 rounded-full ${
                            ch.published ? "bg-emerald-500" : "bg-slate-300"
                          }`}
                        />
                        <span className="text-[10px]">
                          {ch.published ? "已发布" : "草稿"}
                        </span>
                      </span>
                    </div>
                  </div>
                </button>
              );
            })
          )}
        </div>
      </aside>

      {/* Right Pane: Immersive Reader & Inline Editor */}
      {selectedChapter && (
        <ChapterEditor
          novelId={novelId}
          chapterNum={selectedChapter.chapter_number}
          chapterMeta={selectedChapter}
          totalChapters={chapters.length}
          fontSize={fontSize}
          onChangeFontSize={setFontSize}
          onTogglePublish={() => handleTogglePublish(selectedChapter)}
          isPublishing={publishMut.isPending}
          onOpenAudioDrama={onOpenAudioDrama}
          onOpenStoryboard={onOpenStoryboard}
          prevChapter={prevChapter}
          nextChapter={nextChapter}
          onSelectChapter={(num) => setSelectedChapterNum(num)}
        />
      )}
    </div>
  );
}

// ─── Chapter Reader & Inline Editor Pane ──────────────────────────────
export function ChapterEditor({
  novelId,
  chapterNum,
  chapterMeta,
  totalChapters,
  fontSize = "md",
  onChangeFontSize,
  onTogglePublish,
  isPublishing = false,
  onOpenAudioDrama,
  onOpenStoryboard,
  prevChapter,
  nextChapter,
  onSelectChapter,
}: {
  novelId: string;
  chapterNum: number;
  chapterMeta?: any;
  totalChapters?: number;
  fontSize?: ReaderFontSize;
  onChangeFontSize?: (size: ReaderFontSize) => void;
  onTogglePublish?: () => void;
  isPublishing?: boolean;
  onOpenAudioDrama?: (chapterNum: number, title?: string) => void;
  onOpenStoryboard?: (chapterNum: number, title?: string) => void;
  prevChapter?: any | null;
  nextChapter?: any | null;
  onSelectChapter?: (chapterNum: number) => void;
}) {
  const { data, isLoading, isError, error } = useChapter(novelId, chapterNum);
  const saveMut = useSaveChapter(novelId);
  const proofreadMut = useProofreadChapter(novelId);
  const applyFixesMut = useApplyFixes(novelId);

  const [editing, setEditing] = useState(false);
  const [editText, setEditText] = useState("");
  const [issues, setIssues] = useState<any[]>([]);
  const [selectedIssues, setSelectedIssues] = useState<Set<number>>(new Set());
  const readerScrollRef = useRef<HTMLDivElement | null>(null);

  // Reset per-chapter transient editor/proofread state when switching chapters
  useEffect(() => {
    setEditing(false);
    setIssues([]);
    setSelectedIssues(new Set());
    saveMut.reset();
    proofreadMut.reset();
    applyFixesMut.reset();
    if (readerScrollRef.current) {
      readerScrollRef.current.scrollTop = 0;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterNum]);

  useEffect(() => {
    if (data?.text && !editing) {
      setEditText(data.text);
    }
  }, [data?.text, editing]);

  const handleStartEdit = () => {
    setEditText(data?.text ?? "");
    setEditing(true);
  };

  const handleSave = () => {
    saveMut.mutate(
      { chapterNum, text: editText },
      {
        onSuccess: () => {
          setEditing(false);
        },
      }
    );
  };

  const handleProofread = () => {
    proofreadMut.mutate(chapterNum, {
      onSuccess: (result) => {
        setIssues(result?.issues ?? []);
        setSelectedIssues(
          new Set((result?.issues ?? []).map((_: any, i: number) => i))
        );
      },
    });
  };

  const handleApplyFixes = () => {
    const indices = Array.from(selectedIssues);
    applyFixesMut.mutate(
      {
        chapterNum,
        text: editing ? editText : data?.text ?? "",
        issues,
        selectedIndices: indices,
      },
      {
        onSuccess: (result) => {
          if (result?.text) {
            setEditText(result.text);
            setEditing(true);
          }
          setIssues([]);
          setSelectedIssues(new Set());
        },
      }
    );
  };

  const toggleIssue = (idx: number) => {
    setSelectedIssues((prev) => {
      const next = new Set(prev);
      if (next.has(idx)) next.delete(idx);
      else next.add(idx);
      return next;
    });
  };

  const resolvedTitle = chapterMeta?.title || `第 ${chapterNum} 章`;
  const resolvedWordCount =
    (editing ? editText.replace(/\s+/g, "").length : null) ??
    chapterMeta?.word_count ??
    (data?.text ? data.text.replace(/\s+/g, "").length : 0);

  const paragraphs = useMemo(() => {
    if (!data?.text) return [];
    return data.text
      .split(/\n+/)
      .map((line: string) => line.trim())
      .filter(Boolean);
  }, [data?.text]);

  return (
    <section className="flex min-w-0 flex-col rounded-[24px] border border-slate-200/80 bg-white shadow-sm">
      {/* Studio Reader Header */}
      <div className="border-b border-slate-100 px-5 py-4 md:px-7">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center rounded-full bg-accent/10 px-2.5 py-0.5 text-xs font-semibold text-accent">
                第 {chapterNum} 章 · {Number(resolvedWordCount).toLocaleString()} 字
              </span>
              {chapterMeta?.status && <StatusBadge status={chapterMeta.status} />}
              {chapterMeta?.published && (
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700">
                  <CheckCircle2 className="h-3 w-3" />
                  已发布
                </span>
              )}
            </div>
            <div>
              {chapterMeta ? (
                <EditableTitle
                  novelId={novelId}
                  chapter={chapterMeta}
                  className="text-lg font-semibold tracking-tight"
                />
              ) : (
                <h3 className="text-lg font-semibold text-ink">{resolvedTitle}</h3>
              )}
            </div>
          </div>

          {/* Font-size toggle */}
          {onChangeFontSize && (
            <div
              className="inline-flex items-center rounded-xl border border-slate-200 bg-shell/70 p-0.5 text-xs"
              role="group"
              aria-label="阅读字号"
            >
              {(
                [
                  { key: "sm", label: "小" },
                  { key: "md", label: "中" },
                  { key: "lg", label: "大" },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => onChangeFontSize(opt.key)}
                  className={`rounded-lg px-2.5 py-1 font-semibold transition ${
                    fontSize === opt.key
                      ? "bg-white text-accent shadow-sm"
                      : "text-slate-500 hover:text-ink"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Direct Action Toolbar for THIS chapter */}
        <div className="mt-3.5 flex flex-wrap items-center gap-2">
          {!editing ? (
            <button
              type="button"
              className={btnPrimary + " py-2 px-3.5 text-xs"}
              onClick={handleStartEdit}
              disabled={!data?.text}
            >
              <Pencil className="h-3.5 w-3.5" />
              编辑正文
            </button>
          ) : (
            <>
              <button
                type="button"
                className={btnPrimary + " py-2 px-3.5 text-xs"}
                onClick={handleSave}
                disabled={saveMut.isPending}
              >
                {saveMut.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Save className="h-3.5 w-3.5" />
                )}
                保存修改
              </button>
              <button
                type="button"
                className={btnSecondary + " py-2 px-3.5 text-xs"}
                onClick={() => {
                  setEditing(false);
                  setEditText(data?.text ?? "");
                }}
              >
                取消
              </button>
            </>
          )}

          <button
            type="button"
            className={btnSecondary + " py-2 px-3.5 text-xs"}
            onClick={handleProofread}
            disabled={proofreadMut.isPending || !data?.text}
          >
            {proofreadMut.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Sparkles className="h-3.5 w-3.5 text-amber-600" />
            )}
            AI 校对
          </button>

          {onOpenAudioDrama && (
            <button
              type="button"
              title="打开本章多角色广播剧工坊"
              onClick={() => onOpenAudioDrama(chapterNum, resolvedTitle)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-200 bg-emerald-50/70 px-3 py-2 text-xs font-semibold text-emerald-700 transition hover:bg-emerald-100"
            >
              <Headphones className="h-3.5 w-3.5" />
              广播剧
            </button>
          )}

          {onOpenStoryboard && (
            <button
              type="button"
              title="打开本章推文漫剧分镜台"
              onClick={() => onOpenStoryboard(chapterNum, resolvedTitle)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-indigo-200 bg-indigo-50/70 px-3 py-2 text-xs font-semibold text-indigo-700 transition hover:bg-indigo-100"
            >
              <Clapperboard className="h-3.5 w-3.5" />
              漫剧分镜
            </button>
          )}

          {onTogglePublish && chapterMeta && (
            <button
              type="button"
              disabled={isPublishing}
              onClick={onTogglePublish}
              className={`ml-auto inline-flex items-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-semibold transition ${
                chapterMeta.published
                  ? "border-slate-200 bg-white text-slate-600 hover:bg-shell"
                  : "border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100"
              }`}
            >
              {chapterMeta.published ? (
                <>
                  <Circle className="h-3.5 w-3.5" />
                  取消发布
                </>
              ) : (
                <>
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  标记已发布
                </>
              )}
            </button>
          )}
        </div>

        {/* Save / Proofread Feedback Banners */}
        {saveMut.isSuccess && (
          <p className="mt-2.5 text-xs text-emerald-600">
            已保存修改（{(saveMut.data as any)?.char_count} 字，原{" "}
            {(saveMut.data as any)?.old_char_count} 字）
          </p>
        )}
        {saveMut.isError && (
          <p className="mt-2.5 text-xs text-rose-600">
            保存失败：{(saveMut.error as Error)?.message}
          </p>
        )}
        {proofreadMut.isSuccess && issues.length === 0 && (
          <p className="mt-2.5 text-xs text-emerald-600">
            AI 校对完成，未发现明显错漏问题。
          </p>
        )}
      </div>

      {/* Inline AI Proofreading Panel */}
      {issues.length > 0 && (
        <div className="mx-5 mt-4 rounded-2xl border border-amber-200 bg-amber-50/90 p-4 md:mx-7">
          <div className="mb-2 flex items-center justify-between">
            <p className="text-sm font-semibold text-amber-900">
              AI 校对发现 {issues.length} 处建议修正
            </p>
            <div className="flex items-center gap-3">
              <button
                type="button"
                className="text-xs font-semibold text-amber-700 hover:underline"
                onClick={() =>
                  setSelectedIssues(new Set(issues.map((_: any, i: number) => i)))
                }
              >
                全选
              </button>
              <button
                type="button"
                className="text-xs font-semibold text-amber-700 hover:underline"
                onClick={() => setSelectedIssues(new Set())}
              >
                全不选
              </button>
              <button
                type="button"
                onClick={() => {
                  setIssues([]);
                  setSelectedIssues(new Set());
                }}
                className="text-amber-600 hover:text-amber-800"
                aria-label="关闭校对结果"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>
          <div className="max-h-[220px] space-y-1.5 overflow-y-auto pr-1">
            {issues.map((issue: any, idx: number) => (
              <label
                key={idx}
                className="flex cursor-pointer items-start gap-2 rounded-xl p-2 text-xs transition hover:bg-amber-100/80"
              >
                <input
                  type="checkbox"
                  className="mt-0.5 accent-accent"
                  checked={selectedIssues.has(idx)}
                  onChange={() => toggleIssue(idx)}
                />
                <div className="flex-1 leading-5">
                  <span className="rounded bg-amber-200/90 px-1.5 py-0.5 text-[11px] font-semibold text-amber-900">
                    {ISSUE_TYPE_LABELS[issue.issue_type] ?? issue.issue_type}
                  </span>{" "}
                  <span className="text-amber-950">
                    「{(issue.original ?? "").slice(0, 36)}」 → 「
                    {(issue.correction ?? "").slice(0, 36)}」
                  </span>
                  {issue.explanation && (
                    <span className="ml-1 text-amber-700">
                      — {issue.explanation.slice(0, 60)}
                    </span>
                  )}
                </div>
              </label>
            ))}
          </div>
          <div className="mt-3 flex items-center gap-3">
            <button
              type="button"
              className={btnPrimary + " py-2 px-3.5 text-xs"}
              onClick={handleApplyFixes}
              disabled={selectedIssues.size === 0 || applyFixesMut.isPending}
            >
              {applyFixesMut.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Check className="h-3.5 w-3.5" />
              )}
              一键应用选中的 {selectedIssues.size} 条修正
            </button>
            {applyFixesMut.isError && (
              <p className="text-xs text-rose-600">
                修正失败：{(applyFixesMut.error as Error)?.message}
              </p>
            )}
          </div>
        </div>
      )}

      {/* Main Content Area: Immersive Chinese Reader or Inline Editor */}
      <div
        ref={readerScrollRef}
        className="min-h-[52vh] max-h-[72vh] flex-1 overflow-y-auto px-5 py-6 md:px-9"
      >
        {isLoading && (
          <div className="flex items-center justify-center py-20 text-sm text-slate-400">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            正在加载第 {chapterNum} 章正文...
          </div>
        )}

        {isError && (
          <div className="mx-auto max-w-[74ch] rounded-2xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700">
            加载失败：{(error as Error)?.message ?? "未知错误"}
          </div>
        )}

        {!isLoading && !isError && data?.text && (
          <>
            {editing ? (
              <div className="mx-auto max-w-[74ch] space-y-2">
                <div className="flex items-center justify-between text-xs text-slate-400">
                  <span>正在编辑第 {chapterNum} 章正文</span>
                  <span>当前 {editText.replace(/\s+/g, "").length.toLocaleString()} 字</span>
                </div>
                <textarea
                  className={`min-h-[54vh] w-full resize-y rounded-2xl border border-slate-200 bg-shell/30 p-5 text-slate-800 outline-none transition focus:border-accent focus:bg-white ${FONT_SIZE_CLASSES[fontSize]}`}
                  value={editText}
                  onChange={(e) => setEditText(e.target.value)}
                />
              </div>
            ) : (
              <article className="mx-auto max-w-[74ch]">
                <div className={`space-y-4 text-slate-800 ${FONT_SIZE_CLASSES[fontSize]}`}>
                  {paragraphs.map((para: string, idx: number) => (
                    <p key={idx} className="whitespace-pre-wrap">
                      {para}
                    </p>
                  ))}
                </div>
              </article>
            )}
          </>
        )}

        {!isLoading && !isError && !data?.text && (
          <div className="py-20 text-center text-sm text-slate-400">
            该章节暂无正文内容
          </div>
        )}
      </div>

      {/* Bottom Prev / Next Chapter Navigation */}
      {onSelectChapter && (
        <div className="flex items-center justify-between gap-3 border-t border-slate-100 px-5 py-3.5 md:px-7">
          <button
            type="button"
            disabled={!prevChapter}
            onClick={() => prevChapter && onSelectChapter(prevChapter.chapter_number)}
            className="inline-flex max-w-[42%] items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-ink transition hover:bg-shell disabled:cursor-not-allowed disabled:opacity-40"
          >
            <ChevronLeft className="h-4 w-4 shrink-0" />
            <span className="truncate">
              上一章
              {prevChapter?.title ? ` · ${prevChapter.title}` : ""}
            </span>
          </button>

          {totalChapters != null && totalChapters > 0 && (
            <span className="text-xs font-medium text-slate-400">
              第 {chapterNum} 章 / 共 {totalChapters} 章
            </span>
          )}

          <button
            type="button"
            disabled={!nextChapter}
            onClick={() => nextChapter && onSelectChapter(nextChapter.chapter_number)}
            className="inline-flex max-w-[42%] items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-ink transition hover:bg-shell disabled:cursor-not-allowed disabled:opacity-40"
          >
            <span className="truncate">
              下一章
              {nextChapter?.title ? ` · ${nextChapter.title}` : ""}
            </span>
            <ChevronRight className="h-4 w-4 shrink-0" />
          </button>
        </div>
      )}
    </section>
  );
}
