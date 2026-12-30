"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useQueryClient } from "@tanstack/react-query";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";
import {
  AlertCircle,
  ArrowDown,
  BookOpen,
  CheckCircle2,
  Clock,
  ExternalLink,
  Loader2,
  SkipForward,
  Sparkles,
  Square,
  Wand2,
  X,
} from "lucide-react";
import { btnDanger, btnPrimary, btnSecondary, inputCls } from "./shared-styles";

type StageKey =
  | "planning"
  | "writing"
  | "line_editing"
  | "reviewing"
  | "committing";

type StageStatus = "idle" | "running" | "done" | "skipped" | "error";

type PanelRunStatus = "idle" | "streaming" | "done" | "cancelled" | "error";

interface StageState {
  key: StageKey;
  label: string;
  status: StageStatus;
  summary?: string;
  message?: string;
  wordCount?: number;
  issuesCount?: number;
  route?: string;
}

interface MetaInfo {
  novel_id: string;
  chapter_number: number;
  title: string;
  budget_mode: boolean;
  has_llm: boolean;
  generation_mode: string;
}

interface DonePayload {
  status: string;
  novel_id: string;
  chapter_number: number;
  title: string;
  text: string;
  word_count: number;
  committed: boolean;
  generation_mode: string;
  quality?: {
    issues_count?: number;
    overall_assessment?: string;
    strengths?: string[];
  } | null;
  notice?: string;
}

const STAGE_ORDER: Array<{ key: StageKey; label: string }> = [
  { key: "planning", label: "节拍规划" },
  { key: "writing", label: "正文执笔" },
  { key: "line_editing", label: "文学精修" },
  { key: "reviewing", label: "主编审稿" },
  { key: "committing", label: "原子落盘" },
];

function createInitialStages(): Record<StageKey, StageState> {
  return {
    planning: { key: "planning", label: "节拍规划", status: "idle" },
    writing: { key: "writing", label: "正文执笔", status: "idle" },
    line_editing: { key: "line_editing", label: "文学精修", status: "idle" },
    reviewing: { key: "reviewing", label: "主编审稿", status: "idle" },
    committing: { key: "committing", label: "原子落盘", status: "idle" },
  };
}

function isStageKey(val: unknown): val is StageKey {
  return (
    val === "planning" ||
    val === "writing" ||
    val === "line_editing" ||
    val === "reviewing" ||
    val === "committing"
  );
}

function formatElapsed(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mm = String(Math.floor(safe / 60)).padStart(2, "0");
  const ss = String(safe % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

function isAbortLikeError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === "AbortError") ||
    (typeof err === "object" &&
      err !== null &&
      "name" in err &&
      (err as { name?: string }).name === "AbortError")
  );
}

export function LiveChapterWriterPanel({
  novelId,
  nextChapterNum,
  totalChapters,
  onChapterGenerated,
  onClose,
}: {
  novelId: string;
  nextChapterNum: number;
  totalChapters: number;
  onChapterGenerated?: (chapterNum: number) => void;
  onClose?: () => void;
}) {
  const queryClient = useQueryClient();

  const safeDefaultChapter = Math.max(1, Number(nextChapterNum) || 1);
  const [targetChapter, setTargetChapter] = useState<number>(safeDefaultChapter);
  const [chapterManuallyEdited, setChapterManuallyEdited] = useState(false);
  const [guidance, setGuidance] = useState("");
  const [budgetMode, setBudgetMode] = useState(false);

  const [runStatus, setRunStatus] = useState<PanelRunStatus>("idle");
  const [stages, setStages] = useState<Record<StageKey, StageState>>(
    createInitialStages
  );
  const [meta, setMeta] = useState<MetaInfo | null>(null);
  const [draftText, setDraftText] = useState("");
  const [lineEditedBadge, setLineEditedBadge] = useState(false);
  const [doneResult, setDoneResult] = useState<DonePayload | null>(null);
  const [cancelledMessage, setCancelledMessage] = useState("");
  const [errorMessage, setErrorMessage] = useState("");
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [showScrollBottom, setShowScrollBottom] = useState(false);

  const abortControllerRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const canvasRef = useRef<HTMLDivElement | null>(null);
  const userScrolledUpRef = useRef(false);
  const startTimeRef = useRef<number | null>(null);

  // Sync default chapter number when nextChapterNum updates while idle
  useEffect(() => {
    if (runStatus === "idle" && !chapterManuallyEdited) {
      setTargetChapter(Math.max(1, Number(nextChapterNum) || 1));
    }
  }, [nextChapterNum, runStatus, chapterManuallyEdited]);

  // Abort active stream cleanly on unmount
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortControllerRef.current?.abort();
      abortControllerRef.current = null;
    };
  }, []);

  // Elapsed timer ticking every second while streaming
  useEffect(() => {
    if (runStatus !== "streaming") return;
    if (startTimeRef.current === null) {
      startTimeRef.current = Date.now();
    }
    const timer = window.setInterval(() => {
      if (startTimeRef.current !== null) {
        setElapsedSeconds(
          Math.floor((Date.now() - startTimeRef.current) / 1000)
        );
      }
    }, 500);
    return () => window.clearInterval(timer);
  }, [runStatus]);

  // Auto-scroll prose canvas unless user manually scrolled up
  useEffect(() => {
    const el = canvasRef.current;
    if (!el) return;
    if (!userScrolledUpRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [draftText, runStatus]);

  const charCount = useMemo(() => Array.from(draftText).length, [draftText]);

  const activeStage = useMemo(() => {
    for (const item of STAGE_ORDER) {
      if (stages[item.key].status === "running") {
        return stages[item.key];
      }
    }
    return null;
  }, [stages]);

  const handleCanvasScroll = useCallback(() => {
    const el = canvasRef.current;
    if (!el) return;
    const distanceToBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const scrolledUp = distanceToBottom > 48;
    userScrolledUpRef.current = scrolledUp;
    setShowScrollBottom(scrolledUp);
  }, []);

  const scrollToBottom = useCallback(() => {
    const el = canvasRef.current;
    if (!el) return;
    userScrolledUpRef.current = false;
    setShowScrollBottom(false);
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, []);

  const handleStop = useCallback(() => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    if (!mountedRef.current) return;
    setRunStatus("cancelled");
    setCancelledMessage("已停止生成，未写入磁盘");
    setStages((prev) => {
      const next = { ...prev };
      for (const { key } of STAGE_ORDER) {
        if (next[key].status === "running") {
          next[key] = { ...next[key], status: "idle", message: "已停止" };
        }
      }
      return next;
    });
  }, []);

  const handleStart = useCallback(async () => {
    if (runStatus === "streaming") return;

    const clampedChapter = Math.min(
      10000,
      Math.max(1, Math.floor(Number(targetChapter) || safeDefaultChapter))
    );
    setTargetChapter(clampedChapter);

    // Reset state for new generation run
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    userScrolledUpRef.current = false;
    setShowScrollBottom(false);
    startTimeRef.current = Date.now();
    setElapsedSeconds(0);
    setRunStatus("streaming");
    setStages(createInitialStages());
    setMeta(null);
    setDraftText("");
    setLineEditedBadge(false);
    setDoneResult(null);
    setCancelledMessage("");
    setErrorMessage("");

    const encodedId = encodeURIComponent(novelId);
    const url = `${API_BASE}/api/novels/${encodedId}/chapters/generate/stream`;

    let response: Response;
    try {
      response = await fetch(url, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({
          chapter_number: clampedChapter,
          budget_mode: budgetMode,
          guidance: guidance.trim(),
        }),
        cache: "no-store",
        signal: controller.signal,
      });
    } catch (err) {
      if (!mountedRef.current) return;
      if (controller.signal.aborted || isAbortLikeError(err)) return;
      setRunStatus("error");
      setErrorMessage("无法连接到后端流式服务，请确认服务器已启动。");
      return;
    }

    if (!response.ok) {
      let detail = response.statusText || `HTTP ${response.status}`;
      try {
        const errBody = await response.json();
        if (typeof errBody?.detail === "string" && errBody.detail.trim()) {
          detail = errBody.detail;
        } else if (Array.isArray(errBody?.detail) && errBody.detail.length > 0) {
          detail = errBody.detail
            .map((d: { msg?: string }) => d?.msg || JSON.stringify(d))
            .join("；");
        } else if (typeof errBody?.error === "string" && errBody.error.trim()) {
          detail = errBody.error;
        } else if (typeof errBody?.message === "string" && errBody.message.trim()) {
          detail = errBody.message;
        }
      } catch {
        // ignore JSON parse failure on error body
      }
      if (!mountedRef.current) return;
      setRunStatus("error");
      setErrorMessage(`请求失败 (${response.status})：${detail}`);
      return;
    }

    if (!response.body) {
      if (!mountedRef.current) return;
      setRunStatus("error");
      setErrorMessage("浏览器未收到可读的流式响应体。");
      return;
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    const streamFlags = {
      terminalReceived: false,
    };

    const handleFrame = (rawFrame: string) => {
      if (!mountedRef.current) return;
      const trimmed = rawFrame.trim();
      if (!trimmed) return;

      let eventType = "message";
      const dataLines: string[] = [];

      for (const line of trimmed.split("\n")) {
        if (!line || line.startsWith(":")) continue;
        if (line.startsWith("event:")) {
          eventType = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          const value = line.slice(5);
          dataLines.push(value.startsWith(" ") ? value.slice(1) : value);
        }
      }

      if (dataLines.length === 0) return;
      const rawData = dataLines.join("\n").trim();
      if (!rawData || rawData === "[DONE]") return;

      let parsed: Record<string, any>;
      try {
        parsed = JSON.parse(rawData);
      } catch {
        if (eventType === "chunk") {
          setDraftText((prev) => prev + rawData);
        } else if (eventType === "error") {
          streamFlags.terminalReceived = true;
          setRunStatus("error");
          setErrorMessage(rawData);
        }
        return;
      }

      if (eventType === "meta") {
        setMeta({
          novel_id: String(parsed.novel_id ?? novelId),
          chapter_number: Number(parsed.chapter_number ?? clampedChapter),
          title: String(parsed.title ?? `第${clampedChapter}章`),
          budget_mode: Boolean(parsed.budget_mode),
          has_llm: Boolean(parsed.has_llm),
          generation_mode: String(parsed.generation_mode ?? "llm"),
        });
      } else if (eventType === "stage") {
        const stageKey = parsed.stage;
        if (!isStageKey(stageKey)) return;
        const rawStatus = String(parsed.status ?? "running");
        const normalizedStatus: StageStatus =
          rawStatus === "running" ||
          rawStatus === "done" ||
          rawStatus === "skipped" ||
          rawStatus === "error"
            ? rawStatus
            : "running";

        setStages((prev) => ({
          ...prev,
          [stageKey]: {
            ...prev[stageKey],
            label: String(parsed.label || prev[stageKey].label),
            status: normalizedStatus,
            summary:
              typeof parsed.summary === "string"
                ? parsed.summary
                : prev[stageKey].summary,
            message:
              typeof parsed.message === "string"
                ? parsed.message
                : prev[stageKey].message,
            wordCount:
              typeof parsed.word_count === "number"
                ? parsed.word_count
                : prev[stageKey].wordCount,
            issuesCount:
              typeof parsed.issues_count === "number"
                ? parsed.issues_count
                : prev[stageKey].issuesCount,
            route:
              typeof parsed.route === "string"
                ? parsed.route
                : prev[stageKey].route,
          },
        }));
      } else if (eventType === "chunk") {
        const delta = typeof parsed.delta === "string" ? parsed.delta : "";
        if (delta) {
          setDraftText((prev) => prev + delta);
        }
      } else if (eventType === "draft_replace") {
        const replaced = typeof parsed.text === "string" ? parsed.text : "";
        setDraftText(replaced);
        if (parsed.stage === "line_editing") {
          setLineEditedBadge(true);
        }
      } else if (eventType === "done") {
        streamFlags.terminalReceived = true;
        const finalPayload: DonePayload = {
          status: String(parsed.status ?? "ok"),
          novel_id: String(parsed.novel_id ?? novelId),
          chapter_number: Number(parsed.chapter_number ?? clampedChapter),
          title: String(parsed.title ?? meta?.title ?? `第${clampedChapter}章`),
          text: typeof parsed.text === "string" ? parsed.text : "",
          word_count: Number(parsed.word_count ?? 0),
          committed: Boolean(parsed.committed),
          generation_mode: String(parsed.generation_mode ?? "llm"),
          quality:
            parsed.quality && typeof parsed.quality === "object"
              ? parsed.quality
              : null,
          notice: typeof parsed.notice === "string" ? parsed.notice : "",
        };

        if (finalPayload.text) {
          setDraftText(finalPayload.text);
        }
        setDoneResult(finalPayload);
        setRunStatus("done");
        if (startTimeRef.current !== null) {
          setElapsedSeconds(
            Math.floor((Date.now() - startTimeRef.current) / 1000)
          );
        }

        if (finalPayload.committed) {
          void queryClient.invalidateQueries({ queryKey: ["novel", novelId] });
          void queryClient.invalidateQueries({ queryKey: ["chapter", novelId] });
          if (typeof window !== "undefined") {
            window.dispatchEvent(
              new CustomEvent("ai-novel:novel-updated", {
                detail: { novelId },
              })
            );
          }
        }
      } else if (eventType === "cancelled") {
        streamFlags.terminalReceived = true;
        setRunStatus("cancelled");
        setCancelledMessage(
          typeof parsed.message === "string" && parsed.message.trim()
            ? parsed.message
            : "已停止生成，未写入磁盘"
        );
      } else if (eventType === "error") {
        streamFlags.terminalReceived = true;
        const errText =
          (typeof parsed.error === "string" && parsed.error.trim()) ||
          (typeof parsed.message === "string" && parsed.message.trim()) ||
          "章节流式生成失败，请重试。";
        setRunStatus("error");
        setErrorMessage(errText);
        setStages((prev) => {
          const next = { ...prev };
          for (const { key } of STAGE_ORDER) {
            if (next[key].status === "running") {
              next[key] = { ...next[key], status: "error", message: errText };
            }
          }
          return next;
        });
      }
    };

    let readerEnded = false;
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (controller.signal.aborted || !mountedRef.current) return;
        if (done) {
          readerEnded = true;
          break;
        }
        buffer = (buffer + decoder.decode(value, { stream: true })).replace(
          /\r\n/g,
          "\n"
        );
        const frames = buffer.split("\n\n");
        buffer = frames.pop() ?? "";
        for (const frame of frames) {
          handleFrame(frame);
          if (streamFlags.terminalReceived) break;
        }
        if (streamFlags.terminalReceived) break;
      }

      if (!streamFlags.terminalReceived && mountedRef.current) {
        buffer = (buffer + decoder.decode()).replace(/\r\n?/g, "\n");
        if (buffer.trim()) {
          for (const frame of buffer.split("\n\n")) {
            handleFrame(frame);
            if (streamFlags.terminalReceived) break;
          }
        }
      }
    } catch (err) {
      if (!mountedRef.current) return;
      if (controller.signal.aborted || isAbortLikeError(err)) return;
      setRunStatus("error");
      setErrorMessage(
        err instanceof Error ? err.message : "流式连接意外中断，请重试。"
      );
      return;
    } finally {
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
      if (!readerEnded) {
        void reader.cancel().catch(() => {});
      }
      try {
        reader.releaseLock();
      } catch {
        // ignore lock release errors
      }
    }

    if (
      !streamFlags.terminalReceived &&
      !controller.signal.aborted &&
      mountedRef.current
    ) {
      setRunStatus("error");
      setErrorMessage("流式输出意外中断（未收到完成信号），请点击重试。");
    }
  }, [
    budgetMode,
    guidance,
    meta?.title,
    novelId,
    queryClient,
    runStatus,
    safeDefaultChapter,
    targetChapter,
  ]);

  const isStreaming = runStatus === "streaming";
  const displayChapterNum =
    doneResult?.chapter_number ?? meta?.chapter_number ?? targetChapter;
  const displayTitle =
    doneResult?.title ?? meta?.title ?? `第 ${displayChapterNum} 章`;

  return (
    <section
      aria-label="实时流式章节撰稿室"
      className="rounded-[22px] border border-slate-200/90 bg-white p-5 shadow-panel sm:p-6"
    >
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
        <div className="flex items-start gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl bg-accent/10 text-accent">
            <Sparkles className="h-5 w-5" />
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-base font-bold tracking-tight text-ink">
                实时流式撰稿室
              </h3>
              <span className="inline-flex items-center rounded-full bg-shell px-2.5 py-0.5 text-xs font-semibold text-slate-600 tabular-nums">
                第 {displayChapterNum} 章
                {totalChapters > 0 ? ` / 共 ${totalChapters} 章` : ""}
              </span>
              {meta?.generation_mode === "offline_preview" && (
                <span className="inline-flex items-center rounded-full border border-amber-200 bg-amber-50 px-2.5 py-0.5 text-xs font-semibold text-amber-800">
                  离线预览模式
                </span>
              )}
            </div>
            <p className="mt-0.5 text-xs text-slate-500">
              全程实时呈现编剧室节拍规划、正文逐字执笔、文学精修、主编审稿与原子落盘
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {(isStreaming || elapsedSeconds > 0) && (
            <div
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-shell/70 px-3 py-1.5 text-xs font-semibold text-slate-600 tabular-nums"
              title="本次生成耗时"
            >
              <Clock className="h-3.5 w-3.5 text-accent" />
              <span>{formatElapsed(elapsedSeconds)}</span>
            </div>
          )}
          {onClose && (
            <button
              type="button"
              onClick={() => {
                if (isStreaming) handleStop();
                onClose();
              }}
              aria-label="关闭实时流式撰稿室"
              className="inline-flex h-8 w-8 items-center justify-center rounded-xl border border-slate-200 bg-white text-slate-500 transition hover:bg-shell hover:text-ink"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
      </div>

      {/* Controls bar */}
      <div className="mt-4 grid grid-cols-1 gap-3 lg:grid-cols-[120px_1fr_auto_auto] lg:items-end">
        <div>
          <label
            htmlFor="live-writer-chapter-num"
            className="mb-1 block text-xs font-semibold text-slate-600"
          >
            目标章节
          </label>
          <input
            id="live-writer-chapter-num"
            type="number"
            min={1}
            max={10000}
            disabled={isStreaming}
            value={targetChapter}
            onChange={(e) => {
              const val = Number(e.target.value);
              setChapterManuallyEdited(true);
              if (Number.isFinite(val)) {
                setTargetChapter(Math.max(1, Math.min(10000, Math.floor(val))));
              }
            }}
            className={`${inputCls} tabular-nums`}
          />
        </div>

        <div>
          <label
            htmlFor="live-writer-guidance"
            className="mb-1 block text-xs font-semibold text-slate-600"
          >
            本章创作提示（可选）
          </label>
          <input
            id="live-writer-guidance"
            type="text"
            maxLength={1000}
            disabled={isStreaming}
            value={guidance}
            onChange={(e) => setGuidance(e.target.value)}
            placeholder="例如：强化对峙时的潜台词博弈，章尾引出暗桩身份悬念"
            className={inputCls}
          />
        </div>

        <button
          type="button"
          role="switch"
          aria-checked={budgetMode}
          disabled={isStreaming}
          onClick={() => setBudgetMode((v) => !v)}
          className={`inline-flex h-[42px] items-center gap-2.5 rounded-xl border px-3.5 text-xs font-semibold transition disabled:opacity-50 ${
            budgetMode
              ? "border-accent/40 bg-accent/10 text-accent"
              : "border-slate-200 bg-white text-slate-600 hover:bg-shell"
          }`}
        >
          <span
            className={`relative inline-flex h-4 w-7 shrink-0 items-center rounded-full transition-colors ${
              budgetMode ? "bg-accent" : "bg-slate-300"
            }`}
          >
            <span
              className={`inline-block h-3 w-3 transform rounded-full bg-white shadow transition-transform ${
                budgetMode ? "translate-x-3.5" : "translate-x-0.5"
              }`}
            />
          </span>
          <span className="whitespace-nowrap">省钱模式（跳过文学精修）</span>
        </button>

        {isStreaming ? (
          <button
            type="button"
            onClick={handleStop}
            className={`${btnDanger} h-[42px] justify-center whitespace-nowrap`}
          >
            <Square className="h-3.5 w-3.5 fill-current" />
            <span>停止生成</span>
          </button>
        ) : (
          <button
            type="button"
            onClick={() => {
              void handleStart();
            }}
            className={`${btnPrimary} h-[42px] justify-center whitespace-nowrap`}
          >
            <Sparkles className="h-4 w-4" />
            <span>开始流式撰写</span>
          </button>
        )}
      </div>

      {/* 5-Stage Horizontal Live Stepper */}
      <div className="mt-5 grid grid-cols-2 gap-2.5 sm:grid-cols-5">
        {STAGE_ORDER.map(({ key }, idx) => {
          const st = stages[key];
          const isRunning = st.status === "running";
          const isDone = st.status === "done";
          const isSkipped = st.status === "skipped";
          const isErr = st.status === "error";

          const cardTone = isRunning
            ? "border-accent/50 bg-accent/5 ring-1 ring-accent/20"
            : isDone
              ? "border-emerald-200/90 bg-emerald-50/50"
              : isSkipped
                ? "border-slate-200/80 bg-shell/60"
                : isErr
                  ? "border-rose-200 bg-rose-50/70"
                  : "border-slate-200/70 bg-white";

          const chipText = (() => {
            if (isRunning) return st.message || "进行中...";
            if (isSkipped) return st.message || "已跳过";
            if (isErr) return st.message || "执行失败";
            if (isDone) {
              if (key === "writing" && typeof st.wordCount === "number") {
                return `初稿 ${st.wordCount} 字`;
              }
              if (key === "reviewing" && typeof st.issuesCount === "number") {
                return st.issuesCount > 0
                  ? `${st.issuesCount} 项意见`
                  : "审稿通过";
              }
              return st.summary || st.message || "已完成";
            }
            return "等待执行";
          })();

          return (
            <div
              key={key}
              className={`flex flex-col justify-between rounded-2xl border px-3 py-2.5 transition ${cardTone}`}
            >
              <div className="flex items-center justify-between gap-1.5">
                <div className="flex min-w-0 items-center gap-1.5">
                  {isRunning ? (
                    <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-accent" />
                  ) : isDone ? (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                  ) : isSkipped ? (
                    <SkipForward className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                  ) : isErr ? (
                    <AlertCircle className="h-3.5 w-3.5 shrink-0 text-rose-600" />
                  ) : (
                    <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-slate-100 text-[10px] font-bold text-slate-500 tabular-nums">
                      {idx + 1}
                    </span>
                  )}
                  <span
                    className={`truncate text-xs font-bold ${
                      isRunning
                        ? "text-accent"
                        : isDone
                          ? "text-emerald-900"
                          : isErr
                            ? "text-rose-800"
                            : "text-ink"
                    }`}
                  >
                    {st.label}
                  </span>
                </div>
              </div>
              <p
                className="mt-1.5 line-clamp-1 text-[11px] text-slate-500 tabular-nums"
                title={chipText}
              >
                {chipText}
              </p>
            </div>
          );
        })}
      </div>

      {/* Live Streaming Prose Canvas */}
      <div className="relative mt-4 overflow-hidden rounded-[20px] border border-slate-200/90 bg-paper/45">
        {/* Canvas toolbar */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200/80 bg-white/80 px-4 py-2.5 backdrop-blur-sm">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span
              className={`h-2 w-2 shrink-0 rounded-full ${
                isStreaming
                  ? "animate-pulse bg-accent"
                  : runStatus === "done"
                    ? "bg-emerald-500"
                    : runStatus === "error"
                      ? "bg-rose-500"
                      : "bg-slate-300"
              }`}
            />
            <span className="truncate text-xs font-bold text-ink">
              {displayTitle}
            </span>
            {activeStage && (
              <span className="hidden rounded-full bg-accent/10 px-2 py-0.5 text-[11px] font-medium text-accent sm:inline-flex">
                {activeStage.label}中
              </span>
            )}
            {lineEditedBadge && (
              <span className="inline-flex items-center gap-1 rounded-full border border-teal-200 bg-teal-50 px-2.5 py-0.5 text-[11px] font-semibold text-teal-800">
                <Wand2 className="h-3 w-3" />
                文学精修已润色正文
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 text-xs text-slate-500 tabular-nums">
            <span>
              实时字数：<strong className="text-ink">{charCount}</strong> 字
            </span>
          </div>
        </div>

        {/* Scrollable prose area */}
        <div
          ref={canvasRef}
          onScroll={handleCanvasScroll}
          className="min-h-[260px] max-h-[56vh] overflow-y-auto px-5 py-5 sm:px-7"
          style={{
            fontFamily:
              '"Songti SC", "Noto Serif SC", "STSong", Georgia, serif',
          }}
        >
          {draftText ? (
            <div className="whitespace-pre-wrap text-[15px] leading-8 tracking-[0.01em] text-ink">
              {draftText}
              {isStreaming && (
                <span
                  aria-hidden="true"
                  className="ml-0.5 inline-block h-[18px] w-[2px] animate-pulse bg-accent align-middle"
                />
              )}
            </div>
          ) : isStreaming ? (
            <div className="flex min-h-[210px] flex-col items-center justify-center gap-2.5 text-center text-slate-500">
              <Loader2 className="h-6 w-6 animate-spin text-accent" />
              <p className="text-sm font-medium text-ink">
                {activeStage?.message || "正在初始化编剧室并规划本章节拍..."}
              </p>
              <p className="text-xs text-slate-400">
                节拍规划完成后正文将在此处实时逐字流式呈现
              </p>
            </div>
          ) : (
            <div className="flex min-h-[210px] flex-col items-center justify-center gap-2 text-center text-slate-400">
              <BookOpen className="h-7 w-7 text-slate-300" />
              <p className="text-sm font-medium text-slate-500">
                准备撰写第 {targetChapter} 章
              </p>
              <p className="max-w-md text-xs leading-relaxed text-slate-400">
                可输入一句本章创作提示引导剧情走向，点击「开始流式撰写」实时观看
                Writers&apos; Room 逐字成稿与自动精修。
              </p>
            </div>
          )}
        </div>

        {/* Scroll-to-bottom helper when user manually scrolled up during streaming */}
        {showScrollBottom && draftText && (
          <button
            type="button"
            onClick={scrollToBottom}
            className="absolute bottom-3 right-4 inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white/95 px-3 py-1.5 text-xs font-semibold text-ink shadow-md transition hover:bg-shell"
          >
            <ArrowDown className="h-3.5 w-3.5 text-accent" />
            <span>回到底部</span>
          </button>
        )}
      </div>

      {/* Committed Success Banner */}
      {runStatus === "done" && doneResult?.committed && (
        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-emerald-200 bg-emerald-50/80 px-4 py-3.5">
          <div className="flex min-w-0 items-start gap-2.5">
            <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600" />
            <div className="min-w-0">
              <p className="text-sm font-bold text-emerald-950">
                第 {doneResult.chapter_number} 章「{doneResult.title}」已生成并原子落盘
                <span className="ml-2 text-xs font-semibold text-emerald-700 tabular-nums">
                  （{doneResult.word_count || charCount} 字）
                </span>
              </p>
              {doneResult.quality?.overall_assessment && (
                <p className="mt-0.5 text-xs text-emerald-800">
                  主编评语：{doneResult.quality.overall_assessment}
                </p>
              )}
            </div>
          </div>

          <button
            type="button"
            onClick={() => onChapterGenerated?.(doneResult.chapter_number)}
            className={`${btnPrimary} shrink-0 whitespace-nowrap`}
          >
            <BookOpen className="h-4 w-4" />
            <span>在阅读器中打开第 {doneResult.chapter_number} 章</span>
          </button>
        </div>
      )}

      {/* Offline Preview Notice Banner */}
      {runStatus === "done" && doneResult && !doneResult.committed && (
        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-200 bg-amber-50/90 px-4 py-3.5 text-amber-900">
          <div className="flex min-w-0 items-start gap-2.5">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-amber-600" />
            <div className="min-w-0 text-xs leading-relaxed">
              <p className="font-bold text-amber-950">
                当前为离线预览模式（未写入正式章节文件）
              </p>
              <p className="mt-0.5 text-amber-800">
                {doneResult.notice ||
                  "未配置大模型 API Key，以上内容仅作创作骨架预览。配置 Key 后即可解锁全流程 AI 流式成稿与自动落盘。"}
              </p>
            </div>
          </div>

          <Link
            href="/settings"
            className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-amber-300 bg-white px-3.5 py-2 text-xs font-semibold text-amber-900 transition hover:bg-amber-100/60"
          >
            <span>前往配置 API Key</span>
            <ExternalLink className="h-3.5 w-3.5" />
          </Link>
        </div>
      )}

      {/* Cancelled Banner */}
      {runStatus === "cancelled" && (
        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-shell/80 px-4 py-3">
          <div className="flex items-center gap-2 text-xs font-semibold text-slate-700">
            <Square className="h-3.5 w-3.5 text-slate-500" />
            <span>{cancelledMessage || "已停止生成，未写入磁盘"}</span>
          </div>
          <button
            type="button"
            onClick={() => {
              void handleStart();
            }}
            className={`${btnSecondary} py-1.5 text-xs`}
          >
            重新开始
          </button>
        </div>
      )}

      {/* Error Banner */}
      {runStatus === "error" && (
        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-rose-200 bg-rose-50/90 px-4 py-3.5">
          <div className="flex min-w-0 items-start gap-2.5 text-rose-800">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-600" />
            <div className="min-w-0 text-xs leading-relaxed">
              <p className="font-bold text-rose-950">流式撰稿失败</p>
              <p className="mt-0.5 break-words text-rose-700">{errorMessage}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => {
              void handleStart();
            }}
            className={`${btnSecondary} shrink-0 py-1.5 text-xs`}
          >
            重试
          </button>
        </div>
      )}
    </section>
  );
}
