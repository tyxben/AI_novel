"use client";

import { useState, useEffect, useMemo, useRef, useCallback } from "react";
import {
  useChapter,
  useSaveChapter,
  useProofreadChapter,
  useApplyFixes,
  usePublishChapters,
  useUpdateChapterMetadata,
} from "@/lib/hooks";
import {
  streamInlineRewrite,
  type InlineRewriteMode,
  type InlineRewriteResult,
} from "@/lib/api-client";
import { Panel } from "@/components/ui/panel";
import { StatusBadge } from "@/components/ui/status-badge";
import { countChapterChars } from "@/lib/labels";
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
  Wand2,
  Undo2,
  RotateCw,
  Square,
  AlertCircle,
} from "lucide-react";
import {
  btnPrimary,
  btnCompactPrimary,
  btnCompactSecondary,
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

interface InlineSelection {
  text: string;
  startIdx: number;
  endIdx: number;
}

interface ParagraphRange {
  text: string;
  startIdx: number;
  endIdx: number;
}

interface DiffSegment {
  text: string;
  changed: boolean;
}

const INLINE_REWRITE_MODES: Array<{
  key: InlineRewriteMode;
  label: string;
}> = [
  { key: "deai", label: "去 AI 味" },
  { key: "expand", label: "扩写画面" },
  { key: "intensify", label: "加强冲突" },
  { key: "dialogue", label: "改为对话" },
  { key: "custom", label: "自定义" },
];

const INLINE_MODE_LABELS: Record<string, string> = {
  deai: "去 AI 味",
  expand: "扩写画面",
  intensify: "加强冲突",
  dialogue: "改为对话",
  custom: "自定义精修",
};

function extractParagraphsWithRanges(fullText: string): ParagraphRange[] {
  if (!fullText) return [];
  const results: ParagraphRange[] = [];
  const regex = /[^\n]+/g;
  let match: RegExpExecArray | null;
  while ((match = regex.exec(fullText)) !== null) {
    const raw = match[0];
    const trimmed = raw.trim();
    if (!trimmed) continue;
    const lead = raw.indexOf(trimmed);
    const startIdx = match.index + lead;
    results.push({
      text: trimmed,
      startIdx,
      endIdx: startIdx + trimmed.length,
    });
  }
  return results;
}

function escapeRegExp(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function findSelectionInText(
  fullText: string,
  selectedTrimmed: string,
  searchFrom = 0
): InlineSelection | null {
  if (!fullText || !selectedTrimmed) return null;

  // 1. Exact match starting from hint offset, then fallback to whole text
  let idx = fullText.indexOf(selectedTrimmed, Math.max(0, searchFrom));
  if (idx === -1 && searchFrom > 0) {
    idx = fullText.indexOf(selectedTrimmed);
  }
  if (idx !== -1) {
    return {
      text: fullText.slice(idx, idx + selectedTrimmed.length),
      startIdx: idx,
      endIdx: idx + selectedTrimmed.length,
    };
  }

  // 2. Flexible whitespace/newline match for cross-paragraph selections
  const parts = selectedTrimmed
    .split(/\n+/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (parts.length === 0) return null;

  const pattern = parts.map(escapeRegExp).join("\\s+");
  const re = new RegExp(pattern);

  if (searchFrom > 0) {
    const sliced = fullText.slice(searchFrom);
    const m = re.exec(sliced);
    if (m) {
      const startIdx = searchFrom + m.index;
      const endIdx = startIdx + m[0].length;
      return { text: fullText.slice(startIdx, endIdx), startIdx, endIdx };
    }
  }

  const mAll = re.exec(fullText);
  if (mAll) {
    const startIdx = mAll.index;
    const endIdx = startIdx + mAll[0].length;
    return { text: fullText.slice(startIdx, endIdx), startIdx, endIdx };
  }

  return null;
}

function getParagraphElementFromNode(node: Node | null): HTMLElement | null {
  let curr: Node | null = node;
  while (curr) {
    if (curr instanceof HTMLElement && curr.hasAttribute("data-para-idx")) {
      return curr;
    }
    curr = curr.parentNode;
  }
  return null;
}

function getParagraphIdxFromNode(node: Node | null): number | null {
  const el = getParagraphElementFromNode(node);
  if (!el) return null;
  const attr = el.getAttribute("data-para-idx");
  if (attr === null) return null;
  const parsed = Number.parseInt(attr, 10);
  return Number.isFinite(parsed) ? parsed : null;
}

function splitIntoDiffTokens(text: string): string[] {
  if (!text) return [];
  const tokens = text.match(/[^。！？；\n]+[。！？；\n]*|[。！？；\n]+/g);
  return tokens && tokens.length > 0 ? tokens : [text];
}

function computeSentenceDiff(
  original: string,
  rewritten: string
): { originalSegments: DiffSegment[]; rewrittenSegments: DiffSegment[] } {
  const a = splitIntoDiffTokens(original);
  const b = splitIntoDiffTokens(rewritten);
  const m = a.length;
  const n = b.length;

  if (m * n > 25000) {
    const differs = original !== rewritten;
    return {
      originalSegments: [{ text: original, changed: differs }],
      rewrittenSegments: [{ text: rewritten, changed: differs }],
    };
  }

  const dp: number[][] = Array.from({ length: m + 1 }, () =>
    new Array<number>(n + 1).fill(0)
  );
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      if (a[i] === b[j]) {
        dp[i][j] = dp[i + 1][j + 1] + 1;
      } else {
        dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
  }

  const originalSegments: DiffSegment[] = [];
  const rewrittenSegments: DiffSegment[] = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (a[i] === b[j]) {
      originalSegments.push({ text: a[i], changed: false });
      rewrittenSegments.push({ text: b[j], changed: false });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      originalSegments.push({ text: a[i], changed: true });
      i++;
    } else {
      rewrittenSegments.push({ text: b[j], changed: true });
      j++;
    }
  }
  while (i < m) {
    originalSegments.push({ text: a[i], changed: true });
    i++;
  }
  while (j < n) {
    rewrittenSegments.push({ text: b[j], changed: true });
    j++;
  }

  return { originalSegments, rewrittenSegments };
}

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
      role="button"
      tabIndex={0}
      aria-label="编辑章节标题"
      className={`inline-flex items-center gap-1.5 text-ink cursor-pointer hover:text-accent transition focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/40 rounded-md ${className}`}
      onClick={(e) => {
        e.stopPropagation();
        setEditing(true);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          e.stopPropagation();
          setEditing(true);
        }
      }}
      title="点击或按回车编辑章节标题"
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

  // Directory search & filter state
  const [searchQuery, setSearchQuery] = useState("");
  const [filterStatus, setFilterStatus] = useState<FilterStatus>("all");
  const [fontSize, setFontSize] = useState<ReaderFontSize>("md");
  const [isDirtyEdit, setIsDirtyEdit] = useState(false);
  const [isSavingEdit, setIsSavingEdit] = useState(false);
  const [pendingSwitchChapter, setPendingSwitchChapter] = useState<number | null>(null);
  const [loadedWordCounts, setLoadedWordCounts] = useState<Record<number, number>>({});
  const isDirtyEditRef = useRef(false);
  isDirtyEditRef.current = isDirtyEdit;
  const selectedChapterNumRef = useRef<number | null>(selectedChapterNum);
  selectedChapterNumRef.current = selectedChapterNum;
  const lastHandledJumpNonceRef = useRef<{
    chapterNum: number | null | undefined;
    nonce: number | undefined;
  }>(
    initialChapterNum != null &&
      chapters.some((ch) => ch.chapter_number === initialChapterNum)
      ? { chapterNum: initialChapterNum, nonce: initialChapterNonce }
      : { chapterNum: undefined, nonce: undefined }
  );

  // Reset pending switch when switching novels
  useEffect(() => {
    setPendingSwitchChapter(null);
  }, [novelId]);

  // Clear cached chapter char counts whenever novelId or server chapters array updates
  useEffect(() => {
    setLoadedWordCounts({});
  }, [novelId, chapters]);

  // Clear pending switch banner if draft is no longer dirty
  useEffect(() => {
    if (!isDirtyEdit) {
      setPendingSwitchChapter(null);
    }
  }, [isDirtyEdit]);

  // Sync external navigation jump requests (e.g. from OverviewSection), guarding dirty edits
  useEffect(() => {
    if (initialChapterNum == null) return;
    const prev = lastHandledJumpNonceRef.current;
    if (prev.chapterNum === initialChapterNum && prev.nonce === initialChapterNonce) {
      return;
    }
    // Validate target chapter exists BEFORE consuming the jump nonce
    if (!chapters.some((ch) => ch.chapter_number === initialChapterNum)) {
      return;
    }
    lastHandledJumpNonceRef.current = {
      chapterNum: initialChapterNum,
      nonce: initialChapterNonce,
    };

    if (isDirtyEditRef.current) {
      if (selectedChapterNumRef.current === initialChapterNum) {
        setPendingSwitchChapter(null);
      } else {
        setPendingSwitchChapter(initialChapterNum);
      }
    } else {
      setPendingSwitchChapter(null);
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

  const handleLoadedWordCount = useCallback((chNum: number, count: number) => {
    setLoadedWordCounts((prev) => {
      if (prev[chNum] === count) return prev;
      return { ...prev, [chNum]: count };
    });
  }, []);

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

  const handleRequestSelectChapter = useCallback(
    (nextChapterNum: number) => {
      if (isSavingEdit) return;
      if (nextChapterNum === selectedChapter?.chapter_number) {
        setPendingSwitchChapter(null);
        return;
      }
      if (isDirtyEdit) {
        setPendingSwitchChapter(nextChapterNum);
        return;
      }
      setPendingSwitchChapter(null);
      setSelectedChapterNum(nextChapterNum);
    },
    [isDirtyEdit, isSavingEdit, selectedChapter?.chapter_number]
  );

  const handleConfirmSwitchChapter = useCallback((nextChapterNum: number) => {
    setPendingSwitchChapter(null);
    setSelectedChapterNum(nextChapterNum);
  }, []);

  const handleCancelSwitchChapter = useCallback(() => {
    setPendingSwitchChapter(null);
  }, []);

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
                aria-label="关闭批量发布"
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
              title={pill.label}
              className={`truncate rounded-lg px-1 py-1 text-[11px] font-semibold transition ${
                filterStatus === pill.key
                  ? "bg-white text-accent shadow-sm"
                  : "text-slate-500 hover:text-ink"
              }`}
            >
              {pill.label}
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
                  disabled={isSavingEdit}
                  onClick={() => handleRequestSelectChapter(ch.chapter_number)}
                  className={`group flex w-full items-start gap-2.5 rounded-2xl border px-3 py-2.5 text-left transition disabled:cursor-not-allowed disabled:opacity-60 ${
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
                      <span className="tabular-nums">
                        {loadedWordCounts[ch.chapter_number] != null
                          ? `${loadedWordCounts[ch.chapter_number].toLocaleString()} 字`
                          : ch.word_count != null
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
          publishError={
            publishMut.isError
              ? ((publishMut.error as Error)?.message ?? "发布状态更新失败")
              : null
          }
          onOpenAudioDrama={onOpenAudioDrama}
          onOpenStoryboard={onOpenStoryboard}
          prevChapter={prevChapter}
          nextChapter={nextChapter}
          onSelectChapter={handleRequestSelectChapter}
          onDirtyChange={setIsDirtyEdit}
          onSavingChange={setIsSavingEdit}
          onLoadedWordCount={handleLoadedWordCount}
          pendingSwitchChapter={pendingSwitchChapter}
          onConfirmSwitch={handleConfirmSwitchChapter}
          onCancelSwitch={handleCancelSwitchChapter}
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
  publishError = null,
  onOpenAudioDrama,
  onOpenStoryboard,
  prevChapter,
  nextChapter,
  onSelectChapter,
  onDirtyChange,
  onSavingChange,
  onLoadedWordCount,
  pendingSwitchChapter = null,
  onConfirmSwitch,
  onCancelSwitch,
}: {
  novelId: string;
  chapterNum: number;
  chapterMeta?: any;
  totalChapters?: number;
  fontSize?: ReaderFontSize;
  onChangeFontSize?: (size: ReaderFontSize) => void;
  onTogglePublish?: () => void;
  isPublishing?: boolean;
  publishError?: string | null;
  onOpenAudioDrama?: (chapterNum: number, title?: string) => void;
  onOpenStoryboard?: (chapterNum: number, title?: string) => void;
  prevChapter?: any | null;
  nextChapter?: any | null;
  onSelectChapter?: (chapterNum: number) => void;
  onDirtyChange?: (dirty: boolean) => void;
  onSavingChange?: (saving: boolean) => void;
  onLoadedWordCount?: (chapterNum: number, count: number) => void;
  pendingSwitchChapter?: number | null;
  onConfirmSwitch?: (chapterNum: number) => void;
  onCancelSwitch?: () => void;
}) {
  const { data, isLoading, isError, error, refetch, isFetching } = useChapter(
    novelId,
    chapterNum
  );
  const saveMut = useSaveChapter(novelId);
  const proofreadMut = useProofreadChapter(novelId);
  const applyFixesMut = useApplyFixes(novelId);

  const [editing, setEditing] = useState(false);
  const [editText, setEditText] = useState("");
  const [issues, setIssues] = useState<any[]>([]);
  const [selectedIssues, setSelectedIssues] = useState<Set<number>>(new Set());
  const readerScrollRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  // Inline AI Selection Rewriter state
  const [selection, setSelection] = useState<InlineSelection | null>(null);
  const [showCustomInput, setShowCustomInput] = useState(false);
  const [customInstruction, setCustomInstruction] = useState("");
  const [rewriteStatus, setRewriteStatus] = useState<
    "idle" | "streaming" | "done" | "error"
  >("idle");
  const [rewriteMode, setRewriteMode] = useState<InlineRewriteMode | null>(null);
  const [rewriteModeLabel, setRewriteModeLabel] = useState("");
  const [rewriteInstruction, setRewriteInstruction] = useState("");
  const [rewriteGenMode, setRewriteGenMode] = useState<string>("");
  const [streamedText, setStreamedText] = useState("");
  const [rewriteResult, setRewriteResult] = useState<InlineRewriteResult | null>(
    null
  );
  const [rewriteError, setRewriteError] = useState<string | null>(null);
  const [rewriteTarget, setRewriteTarget] = useState<InlineSelection | null>(
    null
  );
  const [rewriteToast, setRewriteToast] = useState<string | null>(null);
  const [undoHistoryByChapter, setUndoHistoryByChapter] = useState<
    Record<number, string[]>
  >({});
  const rewriteAbortRef = useRef<AbortController | null>(null);
  const chapterNumRef = useRef<number>(chapterNum);
  const draftRevisionRef = useRef<number>(0);
  const navRequestIdRef = useRef<number>(0);

  const undoHistory = undoHistoryByChapter[chapterNum] ?? [];

  useEffect(() => {
    chapterNumRef.current = chapterNum;
  }, [chapterNum]);

  useEffect(() => {
    navRequestIdRef.current += 1;
  }, [chapterNum, pendingSwitchChapter]);

  useEffect(() => {
    onSavingChange?.(saveMut.isPending);
  }, [saveMut.isPending, onSavingChange]);

  useEffect(() => {
    return () => {
      onSavingChange?.(false);
    };
  }, [onSavingChange]);

  const clearChapterUndoHistory = useCallback((targetChapterNum: number) => {
    setUndoHistoryByChapter((prev) => {
      if (!(targetChapterNum in prev) || prev[targetChapterNum].length === 0) {
        return prev;
      }
      const next = { ...prev };
      delete next[targetChapterNum];
      return next;
    });
  }, []);

  // Abort in-flight SSE stream on unmount
  useEffect(() => {
    return () => {
      rewriteAbortRef.current?.abort();
    };
  }, []);

  // Reset undo history when switching novels
  useEffect(() => {
    setUndoHistoryByChapter({});
  }, [novelId]);

  // Reset per-chapter transient editor/proofread/rewrite state when switching chapters
  useEffect(() => {
    draftRevisionRef.current += 1;
    rewriteAbortRef.current?.abort();
    rewriteAbortRef.current = null;
    setEditing(false);
    setIssues([]);
    setSelectedIssues(new Set());
    setSelection(null);
    setShowCustomInput(false);
    setCustomInstruction("");
    setRewriteStatus("idle");
    setRewriteMode(null);
    setRewriteModeLabel("");
    setRewriteInstruction("");
    setRewriteGenMode("");
    setStreamedText("");
    setRewriteResult(null);
    setRewriteError(null);
    setRewriteTarget(null);
    setRewriteToast(null);
    saveMut.reset();
    proofreadMut.reset();
    applyFixesMut.reset();
    if (readerScrollRef.current) {
      readerScrollRef.current.scrollTop = 0;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterNum]);

  useEffect(() => {
    if (data?.text != null) {
      onLoadedWordCount?.(chapterNum, countChapterChars(data.text));
      if (!editing) {
        setEditText(data.text);
      }
    }
  }, [data?.text, editing, chapterNum, onLoadedWordCount]);

  const isDirtyEdit = Boolean(editing && data && editText !== data.text);

  useEffect(() => {
    onDirtyChange?.(isDirtyEdit);
  }, [isDirtyEdit, onDirtyChange]);

  useEffect(() => {
    return () => {
      onDirtyChange?.(false);
    };
  }, [onDirtyChange]);

  useEffect(() => {
    if (!isDirtyEdit) return;
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => {
      window.removeEventListener("beforeunload", handleBeforeUnload);
    };
  }, [isDirtyEdit]);

  const handleStartEdit = () => {
    draftRevisionRef.current += 1;
    setEditText(data?.text ?? "");
    setEditing(true);
  };

  const handleSave = () => {
    if (saveMut.isPending) return;
    const targetChapterNum = chapterNum;
    const submittedText = editText;
    const submittedRevision = draftRevisionRef.current;
    const submittedNavId = navRequestIdRef.current;
    saveMut.mutate(
      { chapterNum: targetChapterNum, text: submittedText },
      {
        onSuccess: () => {
          clearChapterUndoHistory(targetChapterNum);
          onLoadedWordCount?.(targetChapterNum, countChapterChars(submittedText));
          if (
            chapterNumRef.current === targetChapterNum &&
            draftRevisionRef.current === submittedRevision &&
            navRequestIdRef.current === submittedNavId
          ) {
            setEditing(false);
          }
        },
      }
    );
  };

  const handleSaveAndSwitch = async () => {
    if (pendingSwitchChapter == null || saveMut.isPending) return;
    const targetChapterNum = chapterNum;
    const nextChapterNum = pendingSwitchChapter;
    const submittedText = editText;
    const submittedRevision = draftRevisionRef.current;
    const submittedNavId = navRequestIdRef.current;
    try {
      await saveMut.mutateAsync({ chapterNum: targetChapterNum, text: submittedText });
      clearChapterUndoHistory(targetChapterNum);
      onLoadedWordCount?.(targetChapterNum, countChapterChars(submittedText));
      if (
        chapterNumRef.current === targetChapterNum &&
        draftRevisionRef.current === submittedRevision &&
        navRequestIdRef.current === submittedNavId
      ) {
        setEditing(false);
        onConfirmSwitch?.(nextChapterNum);
      }
    } catch {
      // Save error is displayed inline via saveMut.isError
    }
  };

  const handleDiscardAndSwitch = () => {
    if (pendingSwitchChapter == null || saveMut.isPending) return;
    const nextChapterNum = pendingSwitchChapter;
    draftRevisionRef.current += 1;
    navRequestIdRef.current += 1;
    setEditing(false);
    setEditText(data?.text ?? "");
    onConfirmSwitch?.(nextChapterNum);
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
    const targetChapterNum = chapterNum;
    const indices = Array.from(selectedIssues);
    applyFixesMut.mutate(
      {
        chapterNum: targetChapterNum,
        text: editing ? editText : data?.text ?? "",
        issues,
        selectedIndices: indices,
      },
      {
        onSuccess: (result) => {
          clearChapterUndoHistory(targetChapterNum);
          if (chapterNumRef.current !== targetChapterNum) return;
          if (result?.text) {
            draftRevisionRef.current += 1;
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
  const resolvedWordCount = editing
    ? countChapterChars(editText)
    : data?.text != null
      ? countChapterChars(data.text)
      : Number(chapterMeta?.word_count ?? 0);

  const paragraphItems = useMemo(
    () => extractParagraphsWithRanges(data?.text ?? ""),
    [data?.text]
  );

  const activeFullText = editing ? editText : data?.text ?? "";

  const handleArticleMouseUp = useCallback(() => {
    const fullText = data?.text ?? "";
    if (!fullText) return;
    const sel = window.getSelection();
    if (!sel) return;
    const raw = sel.toString();
    const trimmed = raw.trim();
    if (trimmed.length < 5) return;

    const anchorPara = getParagraphIdxFromNode(sel.anchorNode);
    const focusPara = getParagraphIdxFromNode(sel.focusNode);
    const paraCandidates = [anchorPara, focusPara].filter(
      (idx): idx is number => idx !== null
    );
    const minParaIdx =
      paraCandidates.length > 0 ? Math.min(...paraCandidates) : null;
    let searchFrom =
      minParaIdx !== null && paragraphItems[minParaIdx]
        ? paragraphItems[minParaIdx].startIdx
        : 0;

    const range = sel.rangeCount > 0 ? sel.getRangeAt(0) : null;
    if (
      range &&
      minParaIdx !== null &&
      paragraphItems[minParaIdx] &&
      getParagraphIdxFromNode(range.startContainer) === minParaIdx &&
      range.startContainer.nodeType === Node.TEXT_NODE
    ) {
      const paraEl = getParagraphElementFromNode(range.startContainer);
      if (paraEl) {
        const prefixRange = document.createRange();
        prefixRange.selectNodeContents(paraEl);
        prefixRange.setEnd(range.startContainer, range.startOffset);
        searchFrom += prefixRange.toString().length;
      } else {
        searchFrom += range.startOffset;
      }
    }

    const found = findSelectionInText(fullText, trimmed, searchFrom);
    if (found && found.text.trim().length >= 5) {
      setSelection(found);
      setRewriteToast(null);
    }
  }, [data?.text, paragraphItems]);

  const handleTextareaSelect = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    const start = el.selectionStart ?? 0;
    const end = el.selectionEnd ?? 0;
    if (end <= start) return;

    const raw = editText.slice(start, end);
    const trimmed = raw.trim();
    if (trimmed.length < 5) return;

    const lead = raw.indexOf(trimmed);
    const adjStart = start + Math.max(0, lead);
    const adjEnd = adjStart + trimmed.length;
    setSelection({
      text: editText.slice(adjStart, adjEnd),
      startIdx: adjStart,
      endIdx: adjEnd,
    });
    setRewriteToast(null);
  }, [editText]);

  const handleSelectFirstParagraph = useCallback(() => {
    const list = extractParagraphsWithRanges(activeFullText);
    if (list.length === 0) return;
    const target = list.find((p) => p.text.length >= 5) ?? list[0];
    setSelection({
      text: target.text,
      startIdx: target.startIdx,
      endIdx: target.endIdx,
    });
    setRewriteToast(null);
    if (editing && textareaRef.current) {
      textareaRef.current.focus();
      textareaRef.current.setSelectionRange(target.startIdx, target.endIdx);
    }
  }, [activeFullText, editing]);

  const handleCancelRewrite = useCallback(() => {
    rewriteAbortRef.current?.abort();
    rewriteAbortRef.current = null;
    setRewriteStatus("idle");
    setStreamedText("");
    setRewriteResult(null);
    setRewriteError(null);
  }, []);

  const triggerInlineRewrite = useCallback(
    async (
      mode: InlineRewriteMode,
      instruction?: string,
      explicitTarget?: InlineSelection | null
    ) => {
      const target = explicitTarget ?? selection;
      if (!target) return;
      if (target.text.length < 5 || target.text.length > 4000) {
        setRewriteTarget(target);
        setRewriteStatus("error");
        setRewriteError("选区长度需在 5 至 4000 字之间，请调整划选范围。");
        return;
      }
      const trimmedInstruction = (instruction ?? "").trim();
      if (mode === "custom" && !trimmedInstruction) {
        setShowCustomInput(true);
        return;
      }

      rewriteAbortRef.current?.abort();
      const controller = new AbortController();
      rewriteAbortRef.current = controller;

      const fullText = editing ? editText : data?.text ?? "";
      const beforeContext = fullText.slice(
        Math.max(0, target.startIdx - 300),
        target.startIdx
      );
      const afterContext = fullText.slice(
        target.endIdx,
        Math.min(fullText.length, target.endIdx + 300)
      );

      setRewriteTarget(target);
      setRewriteMode(mode);
      setRewriteModeLabel(INLINE_MODE_LABELS[mode] ?? mode);
      setRewriteInstruction(trimmedInstruction);
      setRewriteGenMode("");
      setStreamedText("");
      setRewriteResult(null);
      setRewriteError(null);
      setRewriteToast(null);
      setRewriteStatus("streaming");

      if (readerScrollRef.current) {
        readerScrollRef.current.scrollTo({ top: 0, behavior: "smooth" });
      }

      await streamInlineRewrite(
        novelId,
        chapterNum,
        {
          selected_text: target.text,
          mode,
          ...(mode === "custom" ? { instruction: trimmedInstruction } : {}),
          ...(beforeContext ? { before_context: beforeContext } : {}),
          ...(afterContext ? { after_context: afterContext } : {}),
        },
        {
          signal: controller.signal,
          onMeta: (meta) => {
            if (controller.signal.aborted) return;
            if (meta.mode_label) setRewriteModeLabel(meta.mode_label);
            if (meta.generation_mode) setRewriteGenMode(meta.generation_mode);
          },
          onChunk: (delta) => {
            if (controller.signal.aborted) return;
            setStreamedText((prev) => prev + delta);
          },
          onDone: (result) => {
            if (controller.signal.aborted) return;
            setRewriteResult(result);
            if (result.mode_label) setRewriteModeLabel(result.mode_label);
            if (result.generation_mode) setRewriteGenMode(result.generation_mode);
            setStreamedText(result.rewritten_text);
            setRewriteStatus("done");
          },
          onError: (msg) => {
            if (controller.signal.aborted) return;
            setRewriteError(msg);
            setRewriteStatus("error");
          },
        }
      );
    },
    [selection, editing, editText, data?.text, novelId, chapterNum]
  );

  const handleApplyInlineRewrite = useCallback(() => {
    if (
      !rewriteResult ||
      !rewriteTarget ||
      saveMut.isPending ||
      rewriteResult.truncated
    ) {
      return;
    }
    const baseText = editing ? editText : data?.text ?? "";
    if (!baseText) return;

    let startIdx = rewriteTarget.startIdx;
    let endIdx = rewriteTarget.endIdx;
    if (baseText.slice(startIdx, endIdx) !== rewriteTarget.text) {
      const firstIdx = baseText.indexOf(rewriteTarget.text);
      if (firstIdx === -1) {
        setRewriteError("未能定位原选区（正文可能已被修改），请重新划选后再试。");
        setRewriteStatus("error");
        return;
      }
      if (baseText.indexOf(rewriteTarget.text, firstIdx + 1) !== -1) {
        setRewriteError("正文已变更且存在多处相同片段，请重新划选");
        setRewriteStatus("error");
        return;
      }
      startIdx = firstIdx;
      endIdx = firstIdx + rewriteTarget.text.length;
    }

    const newText =
      baseText.slice(0, startIdx) +
      rewriteResult.rewritten_text +
      baseText.slice(endIdx);

    const targetChapterNum = chapterNum;
    const submittedRevision = draftRevisionRef.current;
    saveMut.mutate(
      { chapterNum: targetChapterNum, text: newText },
      {
        onSuccess: () => {
          setUndoHistoryByChapter((prev) => ({
            ...prev,
            [targetChapterNum]: [
              ...(prev[targetChapterNum] ?? []).slice(-9),
              baseText,
            ],
          }));
          if (
            chapterNumRef.current !== targetChapterNum ||
            draftRevisionRef.current !== submittedRevision
          ) {
            return;
          }
          draftRevisionRef.current += 1;
          setEditText(newText);
          setRewriteStatus("idle");
          setRewriteResult(null);
          setRewriteTarget(null);
          setStreamedText("");
          setSelection(null);
          setShowCustomInput(false);
          setCustomInstruction("");
          setRewriteToast(
            `已采纳「${rewriteResult.mode_label || rewriteModeLabel || "AI 精修"}」并保存，可随时点击顶部「撤销上次精修」还原。`
          );
        },
        onError: (err) => {
          if (chapterNumRef.current !== targetChapterNum) return;
          setRewriteError(
            `保存失败：${err instanceof Error ? err.message : "请重试"}`
          );
        },
      }
    );
  }, [
    rewriteResult,
    rewriteTarget,
    saveMut,
    editing,
    editText,
    data?.text,
    chapterNum,
    rewriteModeLabel,
  ]);

  const handleUndoInlineRewrite = useCallback(() => {
    if (undoHistory.length === 0 || saveMut.isPending || isDirtyEdit) return;
    const previousText = undoHistory[undoHistory.length - 1];
    const targetChapterNum = chapterNum;
    saveMut.mutate(
      { chapterNum: targetChapterNum, text: previousText },
      {
        onSuccess: () => {
          setUndoHistoryByChapter((prev) => {
            const list = prev[targetChapterNum] ?? [];
            return {
              ...prev,
              [targetChapterNum]: list.slice(0, -1),
            };
          });
          if (chapterNumRef.current !== targetChapterNum) return;
          draftRevisionRef.current += 1;
          setEditText(previousText);
          setSelection(null);
          setRewriteToast("已撤销上次局部精修并恢复原文。");
        },
      }
    );
  }, [undoHistory, saveMut, chapterNum, isDirtyEdit]);

  const diffPreview = useMemo(() => {
    if (rewriteStatus !== "done" || !rewriteResult) return null;
    const orig = rewriteResult.original_text || rewriteTarget?.text || "";
    const rew = rewriteResult.rewritten_text || "";
    return computeSentenceDiff(orig, rew);
  }, [rewriteStatus, rewriteResult, rewriteTarget]);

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
        <div className="mt-3.5 flex flex-wrap items-center gap-1.5">
          {!editing ? (
            <button
              type="button"
              className={btnCompactPrimary}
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
                className={btnCompactPrimary}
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
                className={btnCompactSecondary}
                disabled={saveMut.isPending}
                onClick={() => {
                  draftRevisionRef.current += 1;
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
            className={btnCompactSecondary}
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

          {undoHistory.length > 0 && (
            <button
              type="button"
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-amber-200 bg-amber-50/80 px-2.5 py-1.5 text-xs font-semibold text-amber-800 transition hover:bg-amber-100 disabled:cursor-not-allowed disabled:opacity-50"
              onClick={handleUndoInlineRewrite}
              disabled={saveMut.isPending || isDirtyEdit}
              title={
                isDirtyEdit
                  ? "请先保存或取消当前未保存正文修改后再撤销精修"
                  : `撤销上次精修（可撤销 ${undoHistory.length} 步）`
              }
            >
              {saveMut.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Undo2 className="h-3.5 w-3.5" />
              )}
              撤销上次精修
            </button>
          )}

          {onOpenAudioDrama && (
            <button
              type="button"
              title="打开本章多角色广播剧工坊"
              onClick={() => onOpenAudioDrama(chapterNum, resolvedTitle)}
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-emerald-200 bg-emerald-50/70 px-2.5 py-1.5 text-xs font-semibold text-emerald-700 transition hover:bg-emerald-100"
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
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-indigo-200 bg-indigo-50/70 px-2.5 py-1.5 text-xs font-semibold text-indigo-700 transition hover:bg-indigo-100"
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
              className={`ml-auto inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border px-2.5 py-1.5 text-xs font-semibold transition ${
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

        {/* Save / Proofread / Publish Feedback Banners */}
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
        {proofreadMut.isError && (
          <p className="mt-2.5 text-xs text-rose-600">
            AI 校对失败：{(proofreadMut.error as Error)?.message ?? "请稍后重试"}
          </p>
        )}
        {publishError && (
          <p className="mt-2.5 text-xs text-rose-600">
            发布状态更新失败：{publishError}
          </p>
        )}
        {rewriteToast && (
          <div className="mt-2.5 flex items-center justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-medium text-emerald-800">
            <span className="inline-flex items-center gap-1.5">
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
              {rewriteToast}
            </span>
            <button
              type="button"
              onClick={() => setRewriteToast(null)}
              className="text-emerald-600 hover:text-emerald-800"
              aria-label="关闭提示"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}
      </div>

      {/* Inline Unsaved Chapter-Switch Confirmation Bar */}
      {pendingSwitchChapter !== null && isDirtyEdit && (
        <div
          role="alert"
          className="mx-5 mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-950 md:mx-7"
        >
          <span className="inline-flex items-center gap-2 font-medium">
            <AlertCircle className="h-4 w-4 shrink-0 text-amber-600" />
            当前章节有未保存修改，确定切换到第 {pendingSwitchChapter} 章？
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              disabled={saveMut.isPending}
              onClick={() => void handleSaveAndSwitch()}
              className={btnCompactPrimary}
            >
              {saveMut.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
              保存并切换
            </button>
            <button
              type="button"
              disabled={saveMut.isPending}
              onClick={handleDiscardAndSwitch}
              className="inline-flex items-center gap-1 whitespace-nowrap rounded-xl border border-amber-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-amber-900 transition hover:bg-amber-100 disabled:opacity-50"
            >
              放弃修改并切换
            </button>
            <button
              type="button"
              disabled={saveMut.isPending}
              onClick={() => onCancelSwitch?.()}
              className={btnCompactSecondary}
            >
              取消
            </button>
          </div>
        </div>
      )}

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
              className={btnCompactPrimary}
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
        className={
          editing
            ? "flex-1 px-5 py-6 md:px-9"
            : "min-h-[52vh] max-h-[72vh] flex-1 overflow-y-auto px-5 py-6 md:px-9"
        }
      >
        {isLoading && (
          <div className="flex items-center justify-center py-20 text-sm text-slate-400">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            正在加载第 {chapterNum} 章正文...
          </div>
        )}

        {isError && (
          <div className="mx-auto flex max-w-[74ch] flex-wrap items-center justify-between gap-3 rounded-2xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700">
            <span>加载失败：{(error as Error)?.message ?? "未知错误"}</span>
            <button
              type="button"
              onClick={() => void refetch()}
              disabled={isFetching}
              className={btnCompactSecondary}
            >
              {isFetching ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RotateCw className="h-3.5 w-3.5" />
              )}
              重试
            </button>
          </div>
        )}

        {!isLoading && !isError && data?.text && (
          <div className="mx-auto max-w-[74ch] space-y-4">
            {/* Subtle Inline Rewrite Helper Bar */}
            <div className="flex items-center justify-between gap-3 rounded-2xl border border-slate-200/80 bg-shell/60 px-3.5 py-2 text-xs text-slate-600">
              <span className="min-w-0 leading-5">
                ✨ 鼠标划选任意段落，即可唤出 AI 局部精修（去 AI 味 / 扩写画面 / 加强冲突 / 改为对话）
              </span>
              <button
                type="button"
                onClick={handleSelectFirstParagraph}
                disabled={rewriteStatus === "streaming"}
                className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-xl border border-accent/25 bg-white px-2.5 py-1 text-xs font-semibold text-accent transition hover:bg-accent/5 disabled:opacity-50"
              >
                <Wand2 className="h-3 w-3" />
                精修当前首段
              </button>
            </div>

            {/* Active Selection AI Rewrite Action Bar */}
            {selection && (
              <div className="rounded-2xl border border-accent/25 bg-accent/[0.04] p-3.5 shadow-sm space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 min-w-0">
                    <span className="inline-flex items-center gap-1 rounded-full bg-accent/10 px-2.5 py-0.5 text-xs font-semibold text-accent">
                      <Sparkles className="h-3 w-3" />
                      AI 局部精修
                    </span>
                    <span className="rounded-full border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-semibold text-slate-600">
                      已选中 {selection.text.length} 字
                    </span>
                    {selection.text.length > 4000 && (
                      <span className="text-[11px] font-semibold text-rose-600">
                        （最多支持 4000 字，请缩小选区）
                      </span>
                    )}
                    <span className="hidden truncate text-xs text-slate-500 sm:inline max-w-[260px]">
                      「{selection.text.slice(0, 32)}
                      {selection.text.length > 32 ? "…" : ""}」
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      if (rewriteStatus !== "streaming") {
                        setSelection(null);
                        setShowCustomInput(false);
                      }
                    }}
                    disabled={rewriteStatus === "streaming"}
                    className="rounded-lg p-1 text-slate-400 transition hover:bg-white hover:text-slate-600 disabled:opacity-40"
                    aria-label="取消选中"
                    title="关闭局部精修条"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  {INLINE_REWRITE_MODES.map((m) => {
                    const isCustomToggle = m.key === "custom";
                    const isActive =
                      (isCustomToggle && showCustomInput) ||
                      (rewriteStatus === "streaming" && rewriteMode === m.key);
                    return (
                      <button
                        key={m.key}
                        type="button"
                        disabled={
                          rewriteStatus === "streaming" ||
                          selection.text.length > 4000
                        }
                        onClick={() => {
                          if (isCustomToggle) {
                            setShowCustomInput((prev) => !prev);
                          } else {
                            setShowCustomInput(false);
                            void triggerInlineRewrite(m.key);
                          }
                        }}
                        className={`inline-flex items-center gap-1 rounded-xl border px-3 py-1.5 text-xs font-semibold transition cursor-pointer disabled:cursor-not-allowed disabled:opacity-50 ${
                          isActive
                            ? "border-accent bg-accent text-white shadow-sm"
                            : "border-slate-200 bg-white text-ink hover:border-accent/40 hover:bg-shell"
                        }`}
                      >
                        {m.label}
                      </button>
                    );
                  })}
                </div>

                {showCustomInput && (
                  <form
                    className="flex flex-wrap items-center gap-2 pt-0.5"
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (customInstruction.trim()) {
                        void triggerInlineRewrite("custom", customInstruction);
                      }
                    }}
                  >
                    <input
                      type="text"
                      value={customInstruction}
                      onChange={(e) => setCustomInstruction(e.target.value)}
                      placeholder="输入自定义精修要求，如：改用冷峻克制的短句、突出压迫感..."
                      className="min-w-[220px] flex-1 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs text-ink outline-none transition focus:border-accent focus:ring-1 focus:ring-accent/30"
                      disabled={rewriteStatus === "streaming"}
                    />
                    <button
                      type="submit"
                      disabled={
                        rewriteStatus === "streaming" ||
                        !customInstruction.trim() ||
                        selection.text.length > 4000
                      }
                      className="inline-flex items-center gap-1 rounded-xl bg-accent px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-accent/90 disabled:opacity-50"
                    >
                      提交
                    </button>
                  </form>
                )}
              </div>
            )}

            {/* Inline AI Rewrite Streaming / Red-Green Diff Preview Card */}
            {rewriteStatus !== "idle" && (
              <div className="rounded-2xl border border-accent/25 bg-white p-4 shadow-sm space-y-3.5">
                {/* Card Header */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                  <div className="flex flex-wrap items-center gap-2">
                    {rewriteStatus === "streaming" ? (
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-accent/10 px-2.5 py-1 text-xs font-semibold text-accent">
                        <Sparkles className="h-3.5 w-3.5 animate-pulse" />
                        AI 实时精修中...
                      </span>
                    ) : rewriteStatus === "done" ? (
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-2.5 py-1 text-xs font-semibold text-emerald-700">
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        精修完成 · 对比预览
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-700">
                        <AlertCircle className="h-3.5 w-3.5" />
                        局部精修出错
                      </span>
                    )}

                    {rewriteModeLabel && (
                      <span className="rounded-lg border border-slate-200 bg-shell px-2 py-0.5 text-[11px] font-semibold text-slate-700">
                        {rewriteModeLabel}
                      </span>
                    )}

                    {rewriteGenMode && (
                      <span
                        className={`rounded-lg border px-2 py-0.5 text-[11px] font-semibold ${
                          rewriteGenMode === "llm"
                            ? "border-indigo-200 bg-indigo-50 text-indigo-700"
                            : "border-slate-200 bg-slate-50 text-slate-600"
                        }`}
                      >
                        {rewriteGenMode === "llm" ? "LLM 精修" : "本地规则润色"}
                      </span>
                    )}

                    {rewriteStatus === "done" && rewriteResult && (() => {
                      const delta =
                        rewriteResult.diff_stats?.delta_chars ??
                        rewriteResult.rewritten_text.length -
                          (rewriteResult.original_text?.length ?? 0);
                      const deltaLabel =
                        delta > 0 ? `+${delta} 字` : `${delta} 字`;
                      const deltaCls =
                        delta > 0
                          ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                          : delta < 0
                            ? "border-amber-200 bg-amber-50 text-amber-700"
                            : "border-slate-200 bg-slate-50 text-slate-600";
                      return (
                        <span
                          className={`rounded-lg border px-2 py-0.5 text-[11px] font-semibold ${deltaCls}`}
                        >
                          {deltaLabel}
                        </span>
                      );
                    })()}
                  </div>

                  {rewriteStatus === "streaming" ? (
                    <button
                      type="button"
                      onClick={handleCancelRewrite}
                      className="inline-flex items-center gap-1 rounded-xl border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-700 transition hover:bg-rose-100"
                    >
                      <Square className="h-3 w-3 fill-current" />
                      停止
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={handleCancelRewrite}
                      className="rounded-lg p-1 text-slate-400 transition hover:bg-shell hover:text-slate-600"
                      aria-label="关闭精修预览"
                    >
                      <X className="h-4 w-4" />
                    </button>
                  )}
                </div>

                {/* Streaming Live Output */}
                {rewriteStatus === "streaming" && (
                  <div className="rounded-xl border border-emerald-200/80 bg-emerald-50/40 p-3.5">
                    <p className="mb-1.5 text-[11px] font-semibold text-emerald-700">
                      实时生成精修稿
                    </p>
                    <p className="min-h-[60px] whitespace-pre-wrap text-sm leading-7 text-slate-800">
                      {streamedText || "正在构思改写方案，请稍候..."}
                      <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse rounded-sm bg-accent align-middle" />
                    </p>
                  </div>
                )}

                {/* Error State */}
                {rewriteStatus === "error" && (
                  <div className="space-y-3">
                    <div className="rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
                      {rewriteError || "局部精修失败，请重试。"}
                    </div>
                    <div className="flex items-center gap-2">
                      {rewriteMode && rewriteTarget && (
                        <button
                          type="button"
                          onClick={() =>
                            void triggerInlineRewrite(
                              rewriteMode,
                              rewriteInstruction,
                              rewriteTarget
                            )
                          }
                          className={btnCompactSecondary}
                        >
                          <RotateCw className="h-3.5 w-3.5" />
                          重试
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={handleCancelRewrite}
                        className={btnCompactSecondary}
                      >
                        取消
                      </button>
                    </div>
                  </div>
                )}

                {/* Completed Red / Green Diff Comparison */}
                {rewriteStatus === "done" && rewriteResult && diffPreview && (
                  <>
                    {rewriteResult.truncated && (
                      <div className="flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2.5 text-xs font-medium text-amber-900">
                        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                        <span>
                          本次生成触发最大长度截断，已禁止一键替换以防丢失正文，请缩小划选范围或重试
                        </span>
                      </div>
                    )}

                    {rewriteResult.notice && (
                      <div className="rounded-xl border border-amber-200 bg-amber-50/80 px-3 py-2 text-xs text-amber-800">
                        {rewriteResult.notice}
                      </div>
                    )}

                    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                      {/* Original (soft red) */}
                      <div className="rounded-xl border border-rose-200/90 bg-rose-50/60 p-3.5">
                        <div className="mb-2 flex items-center justify-between text-[11px] font-semibold text-rose-700">
                          <span>原文</span>
                          <span>
                            {(
                              rewriteResult.diff_stats?.original_chars ??
                              rewriteResult.original_text.length
                            ).toLocaleString()}{" "}
                            字
                          </span>
                        </div>
                        <div className="max-h-60 overflow-y-auto whitespace-pre-wrap text-sm leading-7 text-slate-700">
                          {diffPreview.originalSegments.map((seg, i) => (
                            <span
                              key={i}
                              className={
                                seg.changed
                                  ? "rounded bg-rose-200/75 px-0.5 text-rose-950 line-through decoration-rose-400/80"
                                  : undefined
                              }
                            >
                              {seg.text}
                            </span>
                          ))}
                        </div>
                      </div>

                      {/* Rewritten (soft green) */}
                      <div className="rounded-xl border border-emerald-200/90 bg-emerald-50/60 p-3.5">
                        <div className="mb-2 flex items-center justify-between text-[11px] font-semibold text-emerald-700">
                          <span>精修后</span>
                          <span>
                            {(
                              rewriteResult.diff_stats?.rewritten_chars ??
                              rewriteResult.rewritten_text.length
                            ).toLocaleString()}{" "}
                            字
                          </span>
                        </div>
                        <div className="max-h-60 overflow-y-auto whitespace-pre-wrap text-sm leading-7 text-slate-800">
                          {diffPreview.rewrittenSegments.map((seg, i) => (
                            <span
                              key={i}
                              className={
                                seg.changed
                                  ? "rounded bg-emerald-200/75 px-0.5 font-medium text-emerald-950"
                                  : undefined
                              }
                            >
                              {seg.text}
                            </span>
                          ))}
                        </div>
                      </div>
                    </div>

                    {rewriteError && (
                      <p className="text-xs text-rose-600">{rewriteError}</p>
                    )}

                    {/* Action Buttons */}
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <button
                        type="button"
                        onClick={handleApplyInlineRewrite}
                        disabled={saveMut.isPending || Boolean(rewriteResult.truncated)}
                        title={
                          rewriteResult.truncated
                            ? "本次生成触发最大长度截断，已禁止一键替换"
                            : undefined
                        }
                        className={btnCompactPrimary + " disabled:cursor-not-allowed"}
                      >
                        {saveMut.isPending ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Check className="h-3.5 w-3.5" />
                        )}
                        采纳并保存
                      </button>

                      {rewriteMode && rewriteTarget && (
                        <button
                          type="button"
                          onClick={() =>
                            void triggerInlineRewrite(
                              rewriteMode,
                              rewriteInstruction,
                              rewriteTarget
                            )
                          }
                          disabled={saveMut.isPending}
                          className={btnCompactSecondary}
                        >
                          <RotateCw className="h-3.5 w-3.5" />
                          换一版
                        </button>
                      )}

                      <button
                        type="button"
                        onClick={handleCancelRewrite}
                        disabled={saveMut.isPending}
                        className={btnCompactSecondary}
                      >
                        取消
                      </button>
                    </div>
                  </>
                )}
              </div>
            )}

            {editing ? (
              <div className="space-y-2">
                <div className="flex items-center justify-between text-xs text-slate-400">
                  <span>正在编辑第 {chapterNum} 章正文</span>
                  <span className="tabular-nums">
                    当前 {countChapterChars(editText).toLocaleString()} 字
                  </span>
                </div>
                <textarea
                  ref={textareaRef}
                  disabled={saveMut.isPending}
                  className={`h-[58vh] min-h-[360px] w-full resize-y rounded-2xl border border-slate-200 bg-shell/30 p-5 text-slate-800 outline-none transition focus:border-accent focus:bg-white disabled:cursor-not-allowed disabled:opacity-60 ${FONT_SIZE_CLASSES[fontSize]}`}
                  value={editText}
                  onChange={(e) => {
                    draftRevisionRef.current += 1;
                    setEditText(e.target.value);
                  }}
                  onSelect={handleTextareaSelect}
                  onMouseUp={handleTextareaSelect}
                />
              </div>
            ) : (
              <article onMouseUp={handleArticleMouseUp}>
                <div
                  className={`space-y-4 text-slate-800 ${FONT_SIZE_CLASSES[fontSize]}`}
                >
                  {paragraphItems.map((para, idx) => (
                    <p
                      key={idx}
                      data-para-idx={idx}
                      className="whitespace-pre-wrap"
                    >
                      {para.text}
                    </p>
                  ))}
                </div>
              </article>
            )}
          </div>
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
            disabled={!prevChapter || saveMut.isPending}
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
            disabled={!nextChapter || saveMut.isPending}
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
