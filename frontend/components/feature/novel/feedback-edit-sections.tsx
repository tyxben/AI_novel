"use client";

import { useState, useEffect, useRef, useCallback } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  useAnalyzeFeedback,
  useApplyFeedback,
  useEditNovel,
} from "@/lib/hooks";
import { subscribeTaskProgress } from "@/lib/use-task-stream";
import { formatSeverityLabel, formatTaskStatusLabel } from "@/lib/labels";
import { Panel } from "@/components/ui/panel";
import {
  Loader2,
  MessageSquare,
  Pencil,
  RefreshCw,
  Eye,
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
} from "lucide-react";
import {
  btnPrimary,
  btnSecondary,
  inputCls,
  labelCls,
} from "./shared-styles";
import { renderChangeDetails } from "./settings-editor-section";

interface FeedbackTaskState {
  kind: "analyze" | "apply";
  taskId: string;
  status: string;
  progress: number;
  progressMsg: string;
}

function parseOptionalChapterNumber(
  raw: string
): { ok: true; value: number | undefined } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: true, value: undefined };
  }
  if (!/^\d+$/.test(trimmed)) {
    return {
      ok: false,
      error: "章节号仅支持单个正整数（如 5），或留空对全书进行分析。",
    };
  }
  const num = Number.parseInt(trimmed, 10);
  if (!Number.isSafeInteger(num) || num < 1) {
    return { ok: false, error: "章节号必须是大于等于 1 的整数。" };
  }
  return { ok: true, value: num };
}

function parseTaskResultPayload(raw: unknown): any {
  if (raw == null) return null;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    try {
      return JSON.parse(trimmed);
    } catch {
      return { message: trimmed };
    }
  }
  if (typeof raw === "object") {
    return raw;
  }
  return null;
}

function cleanTaskError(raw?: string | null, fallback = "任务执行失败，请稍后重试。"): string {
  if (!raw || !raw.trim()) return fallback;
  const firstPart = raw.split("\n\nTraceback")[0].split("\nTraceback")[0].trim();
  return firstPart || fallback;
}

function formatApplyErrorItem(item: unknown): string {
  if (typeof item === "string") return item.trim();
  if (item && typeof item === "object") {
    const obj = item as Record<string, unknown>;
    const ch = obj.chapter ?? obj.chapter_number;
    const msg = obj.error ?? obj.message ?? obj.reason;
    if (ch != null && msg != null && String(msg).trim()) {
      return `第${ch}章：${String(msg).trim()}`;
    }
    if (msg != null && String(msg).trim()) {
      return String(msg).trim();
    }
    try {
      return JSON.stringify(obj);
    } catch {
      return "未知错误";
    }
  }
  return String(item ?? "").trim();
}

// ─── Feedback Section ─────────────────────────────────────────────────
export function FeedbackSection({ novelId, totalChapters }: { novelId: string; totalChapters: number }) {
  const qc = useQueryClient();
  const [feedbackText, setFeedbackText] = useState("");
  const [chapterInput, setChapterInput] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);
  const [activeTask, setActiveTask] = useState<FeedbackTaskState | null>(null);
  const [analysisResult, setAnalysisResult] = useState<any>(null);
  const [applyResult, setApplyResult] = useState<any>(null);
  const [taskError, setTaskError] = useState<string | null>(null);

  const analyzeMut = useAnalyzeFeedback(novelId);
  const applyMut = useApplyFeedback(novelId);

  const mountedRef = useRef(true);
  const unsubscribeRef = useRef<(() => void) | null>(null);

  const stopTracking = useCallback(() => {
    if (unsubscribeRef.current) {
      unsubscribeRef.current();
      unsubscribeRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopTracking();
    };
  }, [stopTracking]);

  useEffect(() => {
    stopTracking();
    setActiveTask(null);
    setAnalysisResult(null);
    setApplyResult(null);
    setTaskError(null);
    setValidationError(null);
  }, [novelId, stopTracking]);

  const startTrackingTask = useCallback(
    (kind: "analyze" | "apply", taskId: string) => {
      stopTracking();
      setTaskError(null);
      setActiveTask({
        kind,
        taskId,
        status: "pending",
        progress: 0,
        progressMsg: kind === "analyze" ? "正在排队分析反馈影响..." : "正在排队应用反馈并重写章节...",
      });

      unsubscribeRef.current = subscribeTaskProgress(taskId, {
        onUpdate: (task) => {
          if (!mountedRef.current) return;
          setActiveTask({
            kind,
            taskId,
            status: task.status,
            progress: typeof task.progress === "number" ? task.progress : 0,
            progressMsg: task.progress_msg || "",
          });
        },
        onDone: (finalTask) => {
          unsubscribeRef.current = null;
          if (!mountedRef.current) return;
          setActiveTask(null);
          qc.invalidateQueries({ queryKey: ["tasks"] });

          if (finalTask.status === "completed") {
            const parsed = parseTaskResultPayload(finalTask.result);
            if (kind === "analyze") {
              setAnalysisResult(parsed);
            } else {
              setApplyResult(parsed ?? { rewritten_chapters: [] });
              qc.invalidateQueries({ queryKey: ["novel", novelId] });
              qc.invalidateQueries({ queryKey: ["chapter", novelId] });
              qc.removeQueries({ queryKey: ["chapter", novelId] });
            }
          } else if (finalTask.status === "cancelled") {
            setTaskError(
              kind === "analyze" ? "反馈影响分析任务已取消。" : "反馈应用重写任务已取消。"
            );
          } else {
            setTaskError(
              cleanTaskError(
                finalTask.error,
                kind === "analyze"
                  ? "反馈分析失败，请稍后重试。"
                  : "反馈应用失败，请稍后重试。"
              )
            );
          }
        },
        onError: (err) => {
          unsubscribeRef.current = null;
          if (!mountedRef.current) return;
          setActiveTask(null);
          setTaskError(
            err.message || "任务进度监听中断，请前往任务中心查看执行结果。"
          );
        },
      });
    },
    [novelId, qc, stopTracking]
  );

  const buildValidatedPayload = (): {
    feedback_text: string;
    chapter_number?: number;
  } | null => {
    const trimmedFeedback = feedbackText.trim();
    if (!trimmedFeedback) {
      setValidationError("请先输入读者反馈内容。");
      return null;
    }
    const parsedChapter = parseOptionalChapterNumber(chapterInput);
    if (!parsedChapter.ok) {
      setValidationError(parsedChapter.error);
      return null;
    }
    setValidationError(null);
    return {
      feedback_text: trimmedFeedback,
      ...(parsedChapter.value !== undefined
        ? { chapter_number: parsedChapter.value }
        : {}),
    };
  };

  const handleAnalyze = () => {
    const payload = buildValidatedPayload();
    if (!payload) return;
    setTaskError(null);
    setAnalysisResult(null);

    analyzeMut.mutate(payload, {
      onSuccess: (data) => {
        if (data && typeof data.task_id === "string" && data.task_id) {
          startTrackingTask("analyze", data.task_id);
        } else if (data && "analysis" in (data as Record<string, unknown>)) {
          setAnalysisResult(data);
        } else {
          setTaskError("分析任务已提交，但未返回有效的任务 ID。");
        }
      },
      onError: (err) => {
        setTaskError(
          cleanTaskError((err as Error)?.message, "提交反馈分析失败，请稍后重试。")
        );
      },
    });
  };

  const handleApply = () => {
    const payload = buildValidatedPayload();
    if (!payload) return;
    setTaskError(null);
    setApplyResult(null);

    applyMut.mutate(payload, {
      onSuccess: (data) => {
        if (data && typeof data.task_id === "string" && data.task_id) {
          startTrackingTask("apply", data.task_id);
        } else if (
          data &&
          ("rewritten_chapters" in (data as Record<string, unknown>) ||
            "errors" in (data as Record<string, unknown>))
        ) {
          setApplyResult(data);
          qc.invalidateQueries({ queryKey: ["novel", novelId] });
          qc.invalidateQueries({ queryKey: ["chapter", novelId] });
        } else {
          setTaskError("应用任务已提交，但未返回有效的任务 ID。");
        }
      },
      onError: (err) => {
        setTaskError(
          cleanTaskError((err as Error)?.message, "提交反馈应用失败，请稍后重试。")
        );
      },
    });
  };

  const isAnalyzing = analyzeMut.isPending || activeTask?.kind === "analyze";
  const isApplying = applyMut.isPending || activeTask?.kind === "apply";
  const isBusy = isAnalyzing || isApplying;
  const progressPct = activeTask
    ? Math.min(100, Math.max(0, Math.round(activeTask.progress * 100)))
    : 0;

  return (
    <Panel title="读者反馈" description="输入反馈内容，分析影响范围或直接应用到指定章节。">
      <div className="space-y-4">
        <div className="flex items-center gap-2 text-accent">
          <MessageSquare className="h-5 w-5" />
          <span className="text-sm font-semibold">反馈重写</span>
        </div>

        <div>
          <label className={labelCls}>反馈内容</label>
          <textarea
            className={inputCls + " min-h-[80px] resize-y"}
            placeholder="例如：第5章主角性格变化太突兀，跟前面的铺垫不一致..."
            value={feedbackText}
            onChange={(e) => {
              setFeedbackText(e.target.value);
              if (validationError) setValidationError(null);
            }}
            rows={3}
            disabled={isBusy}
          />
        </div>

        <div>
          <label className={labelCls}>
            目标章节（可选，留空表示全局分析
            {totalChapters > 0 ? `，共 ${totalChapters} 章` : ""}）
          </label>
          <input
            type="text"
            inputMode="numeric"
            className={inputCls + " max-w-xs"}
            placeholder="输入单个章节号如 5，或留空"
            value={chapterInput}
            onChange={(e) => {
              setChapterInput(e.target.value);
              if (validationError) setValidationError(null);
            }}
            disabled={isBusy}
          />
          {validationError && (
            <p className="mt-1.5 text-xs text-rose-600">{validationError}</p>
          )}
        </div>

        <div className="flex flex-wrap gap-3">
          <button
            type="button"
            className={btnSecondary}
            onClick={handleAnalyze}
            disabled={!feedbackText.trim() || isBusy}
          >
            {isAnalyzing ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Eye className="h-4 w-4" />
            )}
            分析影响
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={handleApply}
            disabled={!feedbackText.trim() || isBusy}
          >
            {isApplying ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <RefreshCw className="h-4 w-4" />
            )}
            应用反馈
          </button>
        </div>

        {/* Live async task progress banner */}
        {activeTask && (
          <div className="rounded-2xl border border-indigo-200 bg-indigo-50/70 p-4 text-xs text-indigo-900">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 font-semibold">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-indigo-600" />
                <span>
                  {activeTask.kind === "analyze"
                    ? "正在分析反馈影响"
                    : "正在应用反馈并重写章节"}
                </span>
                <span className="rounded-full bg-white px-2 py-0.5 text-[11px] font-medium text-indigo-700 ring-1 ring-indigo-200">
                  {formatTaskStatusLabel(activeTask.status)}
                </span>
              </div>
              <span className="font-mono font-semibold text-indigo-700">
                {progressPct}%
              </span>
            </div>
            <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-indigo-100">
              <div
                className="h-full rounded-full bg-indigo-600 transition-all duration-300"
                style={{ width: `${Math.max(4, progressPct)}%` }}
              />
            </div>
            {activeTask.progressMsg && (
              <p className="mt-1.5 text-indigo-700">{activeTask.progressMsg}</p>
            )}
          </div>
        )}

        {/* Analysis results */}
        {analysisResult && (
          <div className="rounded-[20px] border border-blue-200 bg-blue-50 p-4">
            <p className="mb-2 text-sm font-semibold text-blue-900">分析结果</p>
            {analysisResult.analysis ? (
              <div className="space-y-2 text-sm">
                <div className="flex items-center gap-3">
                  <span className="text-xs font-semibold text-blue-700">问题类型:</span>
                  <span className="text-blue-900">{analysisResult.analysis.feedback_type ?? "未知"}</span>
                </div>
                <div className="flex items-center gap-3">
                  <span className="text-xs font-semibold text-blue-700">严重程度:</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                      analysisResult.analysis.severity === "high" ||
                      analysisResult.analysis.severity === "critical"
                        ? "bg-rose-100 text-rose-700"
                        : analysisResult.analysis.severity === "medium"
                          ? "bg-amber-100 text-amber-700"
                          : "bg-emerald-100 text-emerald-700"
                    }`}
                  >
                    {formatSeverityLabel(analysisResult.analysis.severity)}
                  </span>
                </div>
                {analysisResult.analysis.summary && (
                  <div>
                    <span className="text-xs font-semibold text-blue-700">诊断摘要:</span>
                    <p className="mt-0.5 text-blue-900">{analysisResult.analysis.summary}</p>
                  </div>
                )}
                {analysisResult.analysis.target_chapters?.length > 0 && (
                  <div>
                    <span className="text-xs font-semibold text-blue-700">直接影响:</span>
                    <span className="ml-1 text-blue-900">
                      第{analysisResult.analysis.target_chapters.join("、")}章
                    </span>
                  </div>
                )}
                {analysisResult.analysis.propagation_chapters?.length > 0 && (
                  <div>
                    <span className="text-xs font-semibold text-blue-700">传播影响:</span>
                    <span className="ml-1 text-blue-900">
                      第{analysisResult.analysis.propagation_chapters.join("、")}章
                    </span>
                  </div>
                )}

                {/* Rewrite instructions per chapter */}
                {analysisResult.analysis.rewrite_instructions &&
                  Object.keys(analysisResult.analysis.rewrite_instructions).length > 0 && (
                    <div className="mt-2 rounded-xl border border-blue-200 bg-white p-3">
                      <p className="mb-1 text-xs font-semibold text-blue-700">修改方案:</p>
                      {Object.entries(analysisResult.analysis.rewrite_instructions)
                        .sort(([a], [b]) => Number(a) - Number(b))
                        .map(([chNum, instr]: [string, any]) => (
                          <div key={chNum} className="mt-1 border-t border-blue-100 pt-1">
                            <p className="text-xs font-semibold text-blue-800">第{chNum}章:</p>
                            <p className="text-xs text-blue-700">{String(instr)}</p>
                          </div>
                        ))}
                    </div>
                  )}
              </div>
            ) : (
              <p className="text-xs text-blue-800">
                {analysisResult.message || "分析已完成，未检测到需要重写的章节影响。"}
              </p>
            )}
          </div>
        )}

        {/* Apply feedback results */}
        {applyResult && (() => {
          const rewrittenChapters: any[] = Array.isArray(applyResult.rewritten_chapters)
            ? applyResult.rewritten_chapters
            : [];
          const errorItems: string[] = Array.isArray(applyResult.errors)
            ? applyResult.errors.map(formatApplyErrorItem).filter(Boolean)
            : [];
          const hasRewritten = rewrittenChapters.length > 0;
          const hasErrors = errorItems.length > 0;
          const outcome: "success" | "partial" | "failed" = hasErrors
            ? hasRewritten
              ? "partial"
              : "failed"
            : "success";

          const containerCls =
            outcome === "failed"
              ? "rounded-[20px] border border-rose-200 bg-rose-50 p-4"
              : outcome === "partial"
                ? "rounded-[20px] border border-amber-300 bg-amber-50 p-4"
                : "rounded-[20px] border border-emerald-200 bg-emerald-50 p-4";
          const titleCls =
            outcome === "failed"
              ? "text-rose-900"
              : outcome === "partial"
                ? "text-amber-950"
                : "text-emerald-900";

          return (
            <div className={containerCls}>
              <div className={`mb-2 flex items-center gap-2 text-sm font-semibold ${titleCls}`}>
                {outcome === "failed" ? (
                  <AlertCircle className="h-4 w-4 text-rose-600" />
                ) : outcome === "partial" ? (
                  <AlertTriangle className="h-4 w-4 text-amber-600" />
                ) : (
                  <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                )}
                <span>
                  {outcome === "failed"
                    ? "改写失败"
                    : outcome === "partial"
                      ? `部分章节改写失败（成功 ${rewrittenChapters.length} 章，失败 ${errorItems.length} 项）`
                      : hasRewritten
                        ? `全部成功（已改写 ${rewrittenChapters.length} 章）`
                        : "反馈应用完成"}
                </span>
              </div>

              {hasRewritten ? (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr
                        className={`border-b text-left ${
                          outcome === "partial"
                            ? "border-amber-200 text-amber-800"
                            : "border-emerald-200 text-emerald-700"
                        }`}
                      >
                        <th className="py-1.5 pr-4">章节</th>
                        <th className="py-1.5 pr-4">原字数</th>
                        <th className="py-1.5 pr-4">新字数</th>
                        <th className="py-1.5">类型</th>
                      </tr>
                    </thead>
                    <tbody
                      className={
                        outcome === "partial" ? "text-amber-950" : "text-emerald-900"
                      }
                    >
                      {rewrittenChapters.map((rw: any, idx: number) => (
                        <tr
                          key={`${rw.chapter_number ?? idx}-${idx}`}
                          className={
                            outcome === "partial"
                              ? "border-b border-amber-100"
                              : "border-b border-emerald-100"
                          }
                        >
                          <td className="py-1.5 pr-4">
                            第{rw.chapter_number}章{rw.title ? ` · ${rw.title}` : ""}
                          </td>
                          <td className="py-1.5 pr-4">{rw.original_chars}字</td>
                          <td className="py-1.5 pr-4">{rw.new_chars}字</td>
                          <td className="py-1.5">
                            {rw.is_propagation ? "传播修改" : "直接修改"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : !hasErrors ? (
                <p className="text-xs text-emerald-800">
                  任务已完成，本次未修改任何章节内容。
                </p>
              ) : null}

              {hasErrors && (
                <div
                  className={`mt-2.5 rounded-xl border p-3 text-xs ${
                    outcome === "failed"
                      ? "border-rose-200 bg-white/80 text-rose-800"
                      : "border-amber-200 bg-white/80 text-amber-900"
                  }`}
                >
                  <p className="mb-1 font-semibold">失败章节详情：</p>
                  <ul className="list-disc space-y-1 pl-4">
                    {errorItems.map((errMsg, idx) => (
                      <li key={idx} className="break-words">
                        {errMsg}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {Array.isArray(applyResult.skipped_published) &&
                applyResult.skipped_published.length > 0 && (
                  <p className="mt-2 text-xs text-amber-700">
                    已跳过已发布章节：第{applyResult.skipped_published.join("、")}章（如需修改请先取消发布）。
                  </p>
                )}
            </div>
          );
        })()}

        {/* Error banner */}
        {taskError && (
          <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{taskError}</span>
          </div>
        )}
      </div>
    </Panel>
  );
}

// ─── Edit Section ─────────────────────────────────────────────────────
export function EditSection({ novelId }: { novelId: string }) {
  const [instruction, setInstruction] = useState("");
  const [effectiveFrom, setEffectiveFrom] = useState<number | "">(1);
  const editMut = useEditNovel(novelId);
  const [editResult, setEditResult] = useState<any>(null);

  const ENTITY_LABELS: Record<string, string> = {
    character: "角色",
    outline: "大纲",
    world_setting: "世界观",
  };
  const CHANGE_LABELS: Record<string, string> = {
    add: "新增",
    update: "修改",
    delete: "删除",
  };

  return (
    <Panel title="AI 编辑" description="用自然语言指令修改小说设定或内容。">
      <div className="space-y-4">
        <div className="flex items-center gap-2 text-accent">
          <Pencil className="h-5 w-5" />
          <span className="text-sm font-semibold">智能编辑</span>
        </div>

        <div>
          <label className={labelCls}>编辑指令</label>
          <textarea
            className={inputCls + " min-h-[80px] resize-y"}
            placeholder="例如：把主角的武器从剑改成枪，从第3章开始生效..."
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
            rows={3}
          />
        </div>

        <div>
          <label className={labelCls}>生效起始章节</label>
          <input
            type="number"
            min={1}
            className={inputCls + " max-w-[120px]"}
            value={effectiveFrom}
            onChange={(e) =>
              setEffectiveFrom(e.target.value ? Number(e.target.value) : "")
            }
          />
        </div>

        <button
          type="button"
          className={btnPrimary}
          onClick={() =>
            editMut.mutate(
              {
                instruction,
                effective_from_chapter: effectiveFrom || undefined,
              },
              {
                onSuccess: (data) => setEditResult(data),
              }
            )
          }
          disabled={!instruction.trim() || editMut.isPending}
        >
          {editMut.isPending ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Pencil className="h-4 w-4" />
          )}
          执行编辑
        </button>

        {/* Edit result display */}
        {editResult && (
          <div className="rounded-[20px] border border-blue-200 bg-blue-50 p-4">
            <p className="mb-2 text-sm font-semibold text-blue-900">
              {editResult.status === "failed" ? "编辑失败" : "编辑完成"}
            </p>
            {editResult.status !== "failed" && (
              <div className="space-y-1 text-sm text-blue-900">
                <p>
                  <span className="font-semibold text-blue-700">操作: </span>
                  {CHANGE_LABELS[editResult.change_type] ?? editResult.change_type}
                  {ENTITY_LABELS[editResult.entity_type] ?? editResult.entity_type}
                </p>
                {editResult.entity_id && (
                  <p>
                    <span className="font-semibold text-blue-700">对象: </span>
                    {editResult.entity_id}
                  </p>
                )}
                {editResult.effective_from_chapter != null && (
                  <p>
                    <span className="font-semibold text-blue-700">生效章节: </span>
                    第 {editResult.effective_from_chapter} 章起
                  </p>
                )}
                {editResult.reasoning && (
                  <p>
                    <span className="font-semibold text-blue-700">说明: </span>
                    {editResult.reasoning}
                  </p>
                )}

                {/* Change details */}
                {editResult.old_value && editResult.new_value && (
                  <div className="mt-2 rounded-xl border border-blue-200 bg-white p-3">
                    <p className="mb-1 text-xs font-semibold text-blue-700">变更详情:</p>
                    <div className="space-y-0.5">
                      {renderChangeDetails(editResult.old_value, editResult.new_value)}
                    </div>
                  </div>
                )}
                {!editResult.old_value && editResult.new_value && (
                  <div className="mt-2 rounded-xl border border-blue-200 bg-white p-3">
                    <p className="mb-1 text-xs font-semibold text-blue-700">新增内容:</p>
                    <div className="space-y-0.5">
                      {Object.entries(editResult.new_value)
                        .filter(([_, v]) => v)
                        .map(([k, v]) => (
                          <p key={k} className="text-xs">
                            <code className="rounded bg-slate-100 px-1">{k}</code>:{" "}
                            {String(v).slice(0, 60)}
                          </p>
                        ))}
                    </div>
                  </div>
                )}
              </div>
            )}
            {editResult.status === "failed" && (
              <p className="text-sm text-rose-700">{editResult.error || "未知错误"}</p>
            )}
          </div>
        )}

        {editMut.isError && (
          <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
            {(editMut.error as Error)?.message ?? "编辑失败"}
          </div>
        )}
      </div>
    </Panel>
  );
}
