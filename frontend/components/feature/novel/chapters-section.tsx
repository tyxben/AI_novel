"use client";

import { useState, useEffect } from "react";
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
  ChevronDown,
  ChevronRight,
  Pencil,
  FileText,
  Save,
  Search,
  Check,
  CheckCircle2,
  Circle,
  Headphones,
  Clapperboard,
} from "lucide-react";
import { btnPrimary, btnSecondary, inputCls } from "./shared-styles";

// ─── Editable Chapter Title ───────────────────────────────────────────
export function EditableTitle({ novelId, chapter }: { novelId: string; chapter: any }) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(chapter.title || `第 ${chapter.chapter_number} 章`);
  const updateMut = useUpdateChapterMetadata(novelId);

  // Sync if external data changes
  useEffect(() => {
    if (!editing) {
      setTitle(chapter.title || `第 ${chapter.chapter_number} 章`);
    }
  }, [chapter.title, chapter.chapter_number, editing]);

  const handleSave = () => {
    const trimmed = title.trim();
    if (trimmed && trimmed !== (chapter.title || `第 ${chapter.chapter_number} 章`)) {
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
          if (e.key === "Enter") { e.preventDefault(); handleSave(); }
          if (e.key === "Escape") { setTitle(chapter.title || `第 ${chapter.chapter_number} 章`); setEditing(false); }
        }}
        onKeyUp={(e) => e.stopPropagation()}
        onClick={(e) => e.stopPropagation()}
        className="flex-1 border-b border-accent bg-transparent text-sm font-medium text-ink outline-none"
      />
    );
  }

  return (
    <span
      className="flex-1 font-medium text-ink cursor-pointer hover:text-accent transition"
      onClick={(e) => { e.stopPropagation(); setEditing(true); }}
      title="点击编辑标题"
    >
      {chapter.title || `第 ${chapter.chapter_number} 章`}
    </span>
  );
}

// ─── Chapters Section ─────────────────────────────────────────────────
export function ChaptersSection({
  chapters,
  novelId,
  onOpenAudioDrama,
  onOpenStoryboard,
}: {
  chapters: any[];
  novelId: string;
  onOpenAudioDrama?: (chapterNum: number, title?: string) => void;
  onOpenStoryboard?: (chapterNum: number, title?: string) => void;
}) {
  const [expandedChapter, setExpandedChapter] = useState<number | null>(null);
  const publishMut = usePublishChapters(novelId);

  // Batch publish controls
  const [showBatchPublish, setShowBatchPublish] = useState(false);
  const [batchUpTo, setBatchUpTo] = useState<number | "">(1);

  const publishedCount = chapters.filter((ch) => ch.published).length;

  const handleTogglePublish = (ch: any, e: React.MouseEvent) => {
    e.stopPropagation();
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
    if (nums.length === 0) return;
    publishMut.mutate({ chapters: nums, published: true });
    setShowBatchPublish(false);
  };

  if (!chapters || chapters.length === 0) {
    return (
      <Panel title="章节列表">
        <div className="flex flex-col items-center py-8 text-slate-500">
          <FileText className="mb-2 h-8 w-8 text-slate-300" />
          <p className="text-sm">暂无章节，点击&quot;规划大纲&quot;先预览大纲再写作，或&quot;直接生成&quot;立即开始</p>
        </div>
      </Panel>
    );
  }

  return (
    <Panel title="章节列表" description={`共 ${chapters.length} 章 / 已发布 ${publishedCount} 章 -- 点击展开阅读和编辑`}>
      {/* Batch publish toolbar */}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {!showBatchPublish ? (
          <button
            className={btnSecondary}
            onClick={() => {
              setBatchUpTo(chapters.length);
              setShowBatchPublish(true);
            }}
          >
            <CheckCircle2 className="h-3.5 w-3.5" />
            批量发布
          </button>
        ) : (
          <div className="flex items-center gap-2">
            <span className="text-xs text-slate-500">标记前</span>
            <input
              type="number"
              min={1}
              max={chapters.length}
              className={inputCls + " w-20"}
              value={batchUpTo}
              onChange={(e) =>
                setBatchUpTo(e.target.value ? Number(e.target.value) : "")
              }
            />
            <span className="text-xs text-slate-500">章为已发布</span>
            <button
              className={btnPrimary}
              onClick={handleBatchPublish}
              disabled={publishMut.isPending || !batchUpTo}
            >
              {publishMut.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Check className="h-3.5 w-3.5" />
              )}
              确认
            </button>
            <button
              className={btnSecondary}
              onClick={() => setShowBatchPublish(false)}
            >
              取消
            </button>
          </div>
        )}
        {publishMut.isError && (
          <span className="text-xs text-rose-600">
            {(publishMut.error as Error)?.message ?? "操作失败"}
          </span>
        )}
      </div>

      <div className="max-h-[700px] space-y-1 overflow-y-auto">
        {chapters.map((ch) => (
          <div key={ch.chapter_number}>
            <div className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-sm transition hover:bg-shell">
              <button
                type="button"
                onClick={() =>
                  setExpandedChapter(
                    expandedChapter === ch.chapter_number
                      ? null
                      : ch.chapter_number
                  )
                }
                className="flex min-w-0 flex-1 items-center gap-3 text-left"
              >
                {expandedChapter === ch.chapter_number ? (
                  <ChevronDown className="h-4 w-4 shrink-0 text-slate-400" />
                ) : (
                  <ChevronRight className="h-4 w-4 shrink-0 text-slate-400" />
                )}
                <span className="min-w-[3rem] font-mono text-xs text-slate-400">
                  {String(ch.chapter_number).padStart(3, "0")}
                </span>
                <EditableTitle novelId={novelId} chapter={ch} />
                {ch.word_count != null && (
                  <span className="shrink-0 text-xs text-slate-400">
                    {ch.word_count} 字
                  </span>
                )}
                {ch.status && <StatusBadge status={ch.status} />}
              </button>
              {onOpenAudioDrama && (
                <button
                  type="button"
                  title="打开本章多角色广播剧工坊"
                  onClick={() => onOpenAudioDrama(ch.chapter_number, ch.title)}
                  className="ml-1 flex shrink-0 items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-700 transition hover:bg-emerald-100"
                >
                  <Headphones className="h-3 w-3" />
                  广播剧
                </button>
              )}
              {onOpenStoryboard && (
                <button
                  type="button"
                  title="打开本章推文漫剧分镜台"
                  onClick={() => onOpenStoryboard(ch.chapter_number, ch.title)}
                  className="flex shrink-0 items-center gap-1 rounded-full bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700 transition hover:bg-indigo-100"
                >
                  <Clapperboard className="h-3 w-3" />
                  漫剧分镜
                </button>
              )}
              {/* Publish toggle */}
              <button
                type="button"
                title={ch.published ? "已发布 (点击取消)" : "未发布 (点击发布)"}
                onClick={(e) => handleTogglePublish(ch, e)}
                className={`ml-1 flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium transition ${
                  ch.published
                    ? "bg-emerald-50 text-emerald-700 hover:bg-emerald-100"
                    : "bg-slate-100 text-slate-400 hover:bg-slate-200 hover:text-slate-600"
                }`}
              >
                {ch.published ? (
                  <CheckCircle2 className="h-3.5 w-3.5" />
                ) : (
                  <Circle className="h-3.5 w-3.5" />
                )}
                {ch.published ? "已发布" : "未发布"}
              </button>
            </div>
            {expandedChapter === ch.chapter_number && (
              <ChapterEditor
                novelId={novelId}
                chapterNum={ch.chapter_number}
              />
            )}
          </div>
        ))}
      </div>
    </Panel>
  );
}

// ─── Chapter Editor (replaces ChapterReader) ──────────────────────────
export function ChapterEditor({
  novelId,
  chapterNum,
}: {
  novelId: string;
  chapterNum: number;
}) {
  const { data, isLoading, isError, error } = useChapter(novelId, chapterNum);
  const saveMut = useSaveChapter(novelId);
  const proofreadMut = useProofreadChapter(novelId);
  const applyFixesMut = useApplyFixes(novelId);

  const [editing, setEditing] = useState(false);
  const [editText, setEditText] = useState("");
  const [issues, setIssues] = useState<any[]>([]);
  const [selectedIssues, setSelectedIssues] = useState<Set<number>>(new Set());

  // Initialize edit text when data loads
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
        setSelectedIssues(new Set((result?.issues ?? []).map((_: any, i: number) => i)));
      },
    });
  };

  const handleApplyFixes = () => {
    const indices = Array.from(selectedIssues);
    applyFixesMut.mutate(
      {
        chapterNum,
        text: editing ? editText : (data?.text ?? ""),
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

  const ISSUE_TYPE_LABELS: Record<string, string> = {
    punctuation: "标点",
    grammar: "语法",
    typo: "错别字",
    word_choice: "用词",
    redundancy: "冗余",
  };

  return (
    <div className="mx-3 mb-2 space-y-3 rounded-[20px] border border-slate-100 bg-shell p-4">
      {isLoading && (
        <div className="flex items-center gap-2 text-sm text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          加载章节内容...
        </div>
      )}
      {isError && (
        <p className="text-xs text-rose-600">
          加载失败：{(error as Error)?.message ?? "未知错误"}
        </p>
      )}

      {data?.text && (
        <>
          {/* Action buttons */}
          <div className="flex flex-wrap gap-2">
            {!editing ? (
              <button className={btnSecondary} onClick={handleStartEdit}>
                <Pencil className="h-3.5 w-3.5" />
                编辑
              </button>
            ) : (
              <>
                <button
                  className={btnPrimary}
                  onClick={handleSave}
                  disabled={saveMut.isPending}
                >
                  {saveMut.isPending ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Save className="h-3.5 w-3.5" />
                  )}
                  保存
                </button>
                <button
                  className={btnSecondary}
                  onClick={() => {
                    setEditing(false);
                    setEditText(data.text);
                  }}
                >
                  取消
                </button>
              </>
            )}
            <button
              className={btnSecondary}
              onClick={handleProofread}
              disabled={proofreadMut.isPending}
            >
              {proofreadMut.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Search className="h-3.5 w-3.5" />
              )}
              AI 校对
            </button>
          </div>

          {/* Text area (editable or read-only) */}
          {editing ? (
            <textarea
              className="max-h-[500px] min-h-[300px] w-full resize-y rounded-xl border border-slate-200 bg-white p-3 text-sm leading-7 text-slate-700 outline-none focus:border-accent"
              value={editText}
              onChange={(e) => setEditText(e.target.value)}
            />
          ) : (
            <div className="max-h-[400px] overflow-y-auto whitespace-pre-wrap text-sm leading-7 text-slate-700">
              {data.text}
            </div>
          )}

          {/* Save status */}
          {saveMut.isSuccess && (
            <p className="text-xs text-emerald-600">
              已保存（{(saveMut.data as any)?.char_count}字，原{(saveMut.data as any)?.old_char_count}字）
            </p>
          )}
          {saveMut.isError && (
            <p className="text-xs text-rose-600">
              保存失败：{(saveMut.error as Error)?.message}
            </p>
          )}

          {/* Proofread issues */}
          {issues.length > 0 && (
            <div className="rounded-xl border border-amber-200 bg-amber-50 p-3">
              <div className="mb-2 flex items-center justify-between">
                <p className="text-sm font-semibold text-amber-800">
                  发现 {issues.length} 个问题
                </p>
                <div className="flex gap-2">
                  <button
                    className="text-xs font-semibold text-amber-700 hover:underline"
                    onClick={() =>
                      setSelectedIssues(new Set(issues.map((_: any, i: number) => i)))
                    }
                  >
                    全选
                  </button>
                  <button
                    className="text-xs font-semibold text-amber-700 hover:underline"
                    onClick={() => setSelectedIssues(new Set())}
                  >
                    全不选
                  </button>
                </div>
              </div>
              <div className="max-h-[250px] space-y-1.5 overflow-y-auto">
                {issues.map((issue: any, idx: number) => (
                  <label
                    key={idx}
                    className="flex cursor-pointer items-start gap-2 rounded-lg p-1.5 text-xs hover:bg-amber-100"
                  >
                    <input
                      type="checkbox"
                      className="mt-0.5 accent-accent"
                      checked={selectedIssues.has(idx)}
                      onChange={() => toggleIssue(idx)}
                    />
                    <div className="flex-1">
                      <span className="rounded bg-amber-200 px-1 py-0.5 text-xs font-medium text-amber-800">
                        {ISSUE_TYPE_LABELS[issue.issue_type] ?? issue.issue_type}
                      </span>{" "}
                      <span className="text-amber-900">
                        「{(issue.original ?? "").slice(0, 30)}」 →
                        「{(issue.correction ?? "").slice(0, 30)}」
                      </span>
                      {issue.explanation && (
                        <span className="ml-1 text-amber-700">
                          -- {issue.explanation.slice(0, 50)}
                        </span>
                      )}
                    </div>
                  </label>
                ))}
              </div>
              <button
                className={btnPrimary + " mt-2"}
                onClick={handleApplyFixes}
                disabled={selectedIssues.size === 0 || applyFixesMut.isPending}
              >
                {applyFixesMut.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Check className="h-3.5 w-3.5" />
                )}
                应用选中的 {selectedIssues.size} 条修正
              </button>
              {applyFixesMut.isError && (
                <p className="mt-1 text-xs text-rose-600">
                  修正失败：{(applyFixesMut.error as Error)?.message}
                </p>
              )}
            </div>
          )}
          {proofreadMut.isSuccess && issues.length === 0 && (
            <p className="text-xs text-emerald-600">AI 校对完成，未发现问题</p>
          )}
        </>
      )}
    </div>
  );
}
