"use client";

import { useState } from "react";
import {
  useAnalyzeFeedback,
  useApplyFeedback,
  useEditNovel,
} from "@/lib/hooks";
import { Panel } from "@/components/ui/panel";
import {
  Loader2,
  MessageSquare,
  Pencil,
  RefreshCw,
  Eye,
} from "lucide-react";
import {
  btnPrimary,
  btnSecondary,
  inputCls,
  labelCls,
} from "./shared-styles";
import { renderChangeDetails } from "./settings-editor-section";

// ─── Feedback Section ─────────────────────────────────────────────────
export function FeedbackSection({ novelId, totalChapters }: { novelId: string; totalChapters: number }) {
  const [feedbackText, setFeedbackText] = useState("");
  const [chapterInput, setChapterInput] = useState("1");
  const analyzeMut = useAnalyzeFeedback(novelId);
  const applyMut = useApplyFeedback(novelId);
  const [analysisResult, setAnalysisResult] = useState<any>(null);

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
            onChange={(e) => setFeedbackText(e.target.value)}
            rows={3}
          />
        </div>

        <div>
          <label className={labelCls}>
            相关章节（支持: 单章 8，范围 8-12，多章 3,7,15）
          </label>
          <input
            type="text"
            className={inputCls + " max-w-xs"}
            placeholder="例如: 5 或 3-8 或 1,5,10"
            value={chapterInput}
            onChange={(e) => setChapterInput(e.target.value)}
          />
        </div>

        <div className="flex gap-3">
          <button
            className={btnSecondary}
            onClick={() => {
              analyzeMut.mutate(
                {
                  feedback_text: feedbackText,
                  chapter_input: chapterInput,
                  dry_run: true,
                },
                {
                  onSuccess: (data) => setAnalysisResult(data),
                }
              );
            }}
            disabled={!feedbackText.trim() || analyzeMut.isPending}
          >
            {analyzeMut.isPending ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Eye className="h-4 w-4" />
            )}
            分析影响
          </button>
          <button
            className={btnPrimary}
            onClick={() =>
              applyMut.mutate({
                feedback_text: feedbackText,
                chapter_input: chapterInput,
                dry_run: false,
              })
            }
            disabled={!feedbackText.trim() || applyMut.isPending}
          >
            {applyMut.isPending ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <RefreshCw className="h-4 w-4" />
            )}
            应用反馈
          </button>
        </div>

        {/* Analysis results */}
        {analysisResult && (
          <div className="rounded-[20px] border border-blue-200 bg-blue-50 p-4">
            <p className="mb-2 text-sm font-semibold text-blue-900">分析结果</p>
            {analysisResult.analysis && (
              <div className="space-y-2 text-sm">
                <div className="flex items-center gap-3">
                  <span className="text-xs font-semibold text-blue-700">问题类型:</span>
                  <span className="text-blue-900">{analysisResult.analysis.feedback_type ?? "未知"}</span>
                </div>
                <div className="flex items-center gap-3">
                  <span className="text-xs font-semibold text-blue-700">严重程度:</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                      analysisResult.analysis.severity === "high"
                        ? "bg-rose-100 text-rose-700"
                        : analysisResult.analysis.severity === "medium"
                          ? "bg-amber-100 text-amber-700"
                          : "bg-emerald-100 text-emerald-700"
                    }`}
                  >
                    {analysisResult.analysis.severity ?? "?"}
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
                            <p className="text-xs text-blue-700">{instr}</p>
                          </div>
                        ))}
                    </div>
                  )}
              </div>
            )}
          </div>
        )}

        {/* Apply feedback results */}
        {applyMut.isSuccess && (applyMut.data as any)?.rewritten_chapters && (
          <div className="rounded-[20px] border border-emerald-200 bg-emerald-50 p-4">
            <p className="mb-2 text-sm font-semibold text-emerald-900">重写完成</p>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-emerald-200 text-left text-emerald-700">
                    <th className="py-1.5 pr-4">章节</th>
                    <th className="py-1.5 pr-4">原字数</th>
                    <th className="py-1.5 pr-4">新字数</th>
                    <th className="py-1.5">类型</th>
                  </tr>
                </thead>
                <tbody className="text-emerald-900">
                  {((applyMut.data as any).rewritten_chapters ?? []).map((rw: any) => (
                    <tr key={rw.chapter_number} className="border-b border-emerald-100">
                      <td className="py-1.5 pr-4">第{rw.chapter_number}章</td>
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
          </div>
        )}

        {/* Error messages */}
        {(analyzeMut.isError || applyMut.isError) && (
          <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
            {(analyzeMut.error as Error)?.message ??
              (applyMut.error as Error)?.message ??
              "操作失败"}
          </div>
        )}
        {analyzeMut.isSuccess && !analysisResult && (
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
            分析任务已提交，请在任务中心查看进度。
          </div>
        )}
        {applyMut.isSuccess && !(applyMut.data as any)?.rewritten_chapters && (
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
            反馈应用任务已提交，请在任务中心查看进度。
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
