"use client";

import React, { useState, useEffect, useRef, useCallback } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  useAgentChat,
  useTask,
  useConversations,
  useConversationMessages,
  useCreateConversation,
  useDeleteConversation,
} from "@/lib/hooks";
import { Panel } from "@/components/ui/panel";
import {
  Loader2,
  ChevronDown,
  ChevronRight,
  MessageSquarePlus,
  X,
  Bot,
  Send,
  GitBranch,
  Copy,
} from "lucide-react";
import { btnPrimary, inputCls } from "./shared-styles";

// ─── Agent Chat ──────────────────────────────────────────────────────
export interface ToolStep {
  step?: number;
  thinking?: string;
  tool: string;
  args?: any;
  result?: any;
}

export interface ChatMessage {
  role: "user" | "agent";
  content: string;
  steps?: ToolStep[];
  model?: string;
}

export const TOOL_LABELS: Record<string, { label: string; icon: string }> = {
  read_chapter: { label: "读取章节", icon: "📖" },
  edit_setting: { label: "修改设定", icon: "✏️" },
  rewrite_chapter: { label: "重写章节", icon: "🔄" },
  resize_novel: { label: "调整章节数", icon: "📐" },
  publish_chapters: { label: "标记发布", icon: "📤" },
  proofread_chapter: { label: "校对章节", icon: "🔍" },
  get_novel_info: { label: "获取信息", icon: "ℹ️" },
  search_chapters: { label: "搜索内容", icon: "🔎" },
  reply_to_user: { label: "回复", icon: "💬" },
};

/* ── Lightweight Markdown renderer for agent replies ────────────── */

export function renderInline(text: string): React.ReactNode[] {
  // Bold **text** → <strong>, then inline code `code` → <code>
  const parts: React.ReactNode[] = [];
  // Split on **…** first
  const boldParts = text.split(/\*\*(.*?)\*\*/);
  boldParts.forEach((segment, bi) => {
    if (bi % 2 === 1) {
      // Bold segment — still process inline code inside it
      parts.push(<strong key={`b${bi}`}>{segment}</strong>);
    } else {
      // Normal segment — process inline code
      const codeParts = segment.split(/`([^`]+)`/);
      codeParts.forEach((cp, ci) => {
        if (ci % 2 === 1) {
          parts.push(
            <code key={`b${bi}c${ci}`} className="rounded bg-slate-200/70 px-1 py-0.5 text-xs font-mono">
              {cp}
            </code>
          );
        } else if (cp) {
          parts.push(<span key={`b${bi}t${ci}`}>{cp}</span>);
        }
      });
    }
  });
  return parts;
}

export function renderMarkdown(text: string): React.ReactNode[] {
  const lines = text.split("\n");
  const nodes: React.ReactNode[] = [];
  let inCodeBlock = false;
  let codeLines: string[] = [];
  let codeBlockKey = 0;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    // Fenced code block toggle
    if (line.trimStart().startsWith("```")) {
      if (inCodeBlock) {
        // Close code block
        nodes.push(
          <pre key={`code-${codeBlockKey}`} className="my-2 rounded-lg bg-slate-800 p-3 text-xs text-slate-100 overflow-x-auto font-mono">
            {codeLines.join("\n")}
          </pre>
        );
        codeLines = [];
        inCodeBlock = false;
      } else {
        inCodeBlock = true;
        codeBlockKey = i;
      }
      continue;
    }

    if (inCodeBlock) {
      codeLines.push(line);
      continue;
    }

    // Headers
    if (line.startsWith("#### ")) {
      nodes.push(<h5 key={i} className="font-semibold text-sm mt-3 mb-1 text-ink">{renderInline(line.slice(5))}</h5>);
    } else if (line.startsWith("### ")) {
      nodes.push(<h4 key={i} className="font-semibold text-sm mt-3 mb-1 text-ink">{renderInline(line.slice(4))}</h4>);
    } else if (line.startsWith("## ")) {
      nodes.push(<h3 key={i} className="font-semibold text-base mt-4 mb-1.5 text-ink">{renderInline(line.slice(3))}</h3>);
    } else if (line.startsWith("# ")) {
      nodes.push(<h2 key={i} className="font-bold text-lg mt-4 mb-2 text-ink">{renderInline(line.slice(2))}</h2>);
    }
    // Horizontal rule
    else if (/^---+$/.test(line.trim())) {
      nodes.push(<hr key={i} className="my-3 border-slate-200" />);
    }
    // Unordered list
    else if (line.match(/^\s*[-*]\s/)) {
      const indent = line.match(/^(\s*)/)?.[1]?.length ?? 0;
      const content = line.replace(/^\s*[-*]\s/, "");
      nodes.push(
        <li key={i} className="list-disc text-ink" style={{ marginLeft: `${Math.max(1, indent / 2 + 1)}rem` }}>
          {renderInline(content)}
        </li>
      );
    }
    // Ordered list
    else if (line.match(/^\s*\d+\.\s/)) {
      const indent = line.match(/^(\s*)/)?.[1]?.length ?? 0;
      const content = line.replace(/^\s*\d+\.\s/, "");
      nodes.push(
        <li key={i} className="list-decimal text-ink" style={{ marginLeft: `${Math.max(1, indent / 2 + 1)}rem` }}>
          {renderInline(content)}
        </li>
      );
    }
    // Blockquote
    else if (line.startsWith("> ")) {
      nodes.push(
        <blockquote key={i} className="border-l-2 border-slate-300 pl-3 text-slate-600 italic my-1">
          {renderInline(line.slice(2))}
        </blockquote>
      );
    }
    // Empty line
    else if (!line.trim()) {
      nodes.push(<div key={i} className="h-2" />);
    }
    // Normal paragraph
    else {
      nodes.push(<p key={i} className="text-ink">{renderInline(line)}</p>);
    }
  }

  // If code block was never closed, render remaining lines
  if (inCodeBlock && codeLines.length > 0) {
    nodes.push(
      <pre key={`code-${codeBlockKey}`} className="my-2 rounded-lg bg-slate-800 p-3 text-xs text-slate-100 overflow-x-auto font-mono">
        {codeLines.join("\n")}
      </pre>
    );
  }

  return nodes;
}

export function formatToolResult(result: any): string {
  if (!result) return "";
  if (typeof result === "string") return result;
  if (result.error) return `❌ ${result.error}`;
  // Compact key summaries
  const lines: string[] = [];
  for (const [k, v] of Object.entries(result)) {
    if (k === "text" && typeof v === "string") {
      lines.push(`${k}: ${(v as string).slice(0, 120)}${(v as string).length > 120 ? "..." : ""}`);
    } else if (typeof v === "string" && (v as string).length > 200) {
      lines.push(`${k}: ${(v as string).slice(0, 200)}...`);
    } else if (Array.isArray(v)) {
      lines.push(`${k}: [${(v as any[]).length} items]`);
    } else if (typeof v === "object" && v !== null) {
      lines.push(`${k}: ${JSON.stringify(v).slice(0, 150)}`);
    } else {
      lines.push(`${k}: ${v}`);
    }
  }
  return lines.join("\n");
}

export function ToolStepCard({ step, defaultOpen }: { step: ToolStep; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const info = TOOL_LABELS[step.tool] ?? { label: step.tool, icon: "🔧" };
  const hasError = step.result?.error;
  const isReply = step.tool === "reply_to_user";

  if (isReply) return null; // reply content shown in main bubble

  return (
    <div className={`rounded-lg border text-xs overflow-hidden ${hasError ? "border-rose-200 bg-rose-50/50" : "border-slate-200 bg-white"}`}>
      <button
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-slate-50/50 transition rounded-lg"
      >
        <span>{info.icon}</span>
        <span className="font-semibold text-ink">{info.label}</span>
        {step.args && !isReply && (
          <span className="text-slate-400 truncate flex-1">
            {Object.entries(step.args).map(([k, v]) =>
              typeof v === "string" ? `${k}="${(v as string).slice(0, 30)}"` : `${k}=${JSON.stringify(v)}`
            ).join(" ")}
          </span>
        )}
        {hasError && <span className="text-rose-500 text-[10px]">失败</span>}
        {!hasError && !isReply && <span className="text-emerald-500 text-[10px]">✓</span>}
        <ChevronDown className={`h-3 w-3 text-slate-400 transition ${open ? "rotate-180" : ""}`} />
      </button>
      {open && (
        <div className="border-t border-slate-100 px-3 py-2 space-y-1.5">
          {step.thinking && (
            <div className="text-slate-500 italic">
              <span className="text-slate-400">思考: </span>{step.thinking}
            </div>
          )}
          {step.result && (
            <pre className="whitespace-pre-wrap text-[11px] text-slate-600 max-h-48 overflow-y-auto bg-slate-50 rounded p-2">
              {formatToolResult(step.result)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

export function AgentChatSection({ novelId }: { novelId: string }) {
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [optimisticMessages, setOptimisticMessages] = useState<ChatMessage[]>([]);
  const [inputMessage, setInputMessage] = useState("");
  const [contextChapters, setContextChapters] = useState("");
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const scrollRef = useRef<HTMLDivElement>(null);
  const qc = useQueryClient();

  const { data: conversations, isLoading: convsLoading } = useConversations(novelId);
  const { data: serverMessages, refetch: refetchMessages } = useConversationMessages(novelId, activeSessionId);
  const createConv = useCreateConversation(novelId);
  const deleteConv = useDeleteConversation(novelId);
  const agentChatMut = useAgentChat(novelId);
  const { data: taskData } = useTask(activeTaskId);

  // Merge server messages with optimistic messages
  const displayMessages: ChatMessage[] = (() => {
    const base: ChatMessage[] = (serverMessages ?? []).map((m) => ({
      role: m.role,
      content: m.content,
      steps: m.steps,
      model: m.model,
    }));
    // Append optimistic messages not yet in server response
    const serverCount = base.length;
    const optimisticNew = optimisticMessages.slice(
      Math.max(0, serverCount)
    );
    // Always include error messages — they're never persisted to server
    const errorMsgs = optimisticMessages.filter(
      (m) => m.role === "agent" && m.content.startsWith("[错误]")
    );
    const combined = [...base, ...optimisticNew];
    for (const err of errorMsgs) {
      if (!combined.includes(err)) combined.push(err);
    }
    return combined;
  })();

  // Auto-select latest conversation on load
  useEffect(() => {
    if (!activeSessionId && conversations && conversations.length > 0) {
      setActiveSessionId(conversations[0].session_id);
    }
  }, [conversations, activeSessionId]);

  // Auto-scroll to bottom when messages change
  const scrollToBottom = useCallback(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, []);

  useEffect(() => {
    scrollToBottom();
  }, [displayMessages.length, scrollToBottom]);

  // Clear optimistic messages when switching sessions
  useEffect(() => {
    setOptimisticMessages([]);
    setActiveTaskId(null);
  }, [activeSessionId]);

  // Poll task completion
  useEffect(() => {
    if (!taskData || !activeTaskId) return;
    if (taskData.status === "completed") {
      // Refetch server messages to get the stored agent reply
      refetchMessages();
      setOptimisticMessages([]);
      setActiveTaskId(null);
      // Invalidate caches — agent may have modified chapters, settings, etc.
      qc.invalidateQueries({ queryKey: ["novel", novelId] });
      // Remove stale chapter cache so re-opening a chapter fetches fresh data
      // (invalidate alone only refetches active queries; unmounted chapters stay stale)
      qc.removeQueries({ queryKey: ["chapter", novelId] });
      qc.invalidateQueries({ queryKey: ["novel-settings", novelId] });
      qc.invalidateQueries({ queryKey: ["tasks"] });
      qc.invalidateQueries({ queryKey: ["conversations", novelId] });
    } else if (taskData.status === "failed") {
      const rawErr = taskData.error || "Agent 处理失败，请稍后重试。";
      // Truncate traceback — only show the meaningful first line
      const shortErr = rawErr.split("\n\nTraceback")[0].split("\nTraceback")[0].trim();
      setOptimisticMessages((prev) => [
        ...prev,
        { role: "agent", content: `[错误] ${shortErr}` },
      ]);
      setActiveTaskId(null);
    }
  }, [taskData, activeTaskId, novelId, qc, refetchMessages]);

  const handleNewConversation = async () => {
    try {
      const conv = await createConv.mutateAsync(undefined);
      setActiveSessionId(conv.session_id);
      setOptimisticMessages([]);
      setActiveTaskId(null);
    } catch {
      // ignore
    }
  };

  const handleDeleteConversation = async (sessionId: string) => {
    try {
      await deleteConv.mutateAsync(sessionId);
      if (activeSessionId === sessionId) {
        setActiveSessionId(null);
        setOptimisticMessages([]);
        setActiveTaskId(null);
      }
    } catch {
      // ignore
    }
  };

  const handleSelectConversation = (sessionId: string) => {
    if (sessionId === activeSessionId) return;
    setActiveSessionId(sessionId);
  };

  const handleSend = () => {
    const msg = inputMessage.trim();
    if (!msg || agentChatMut.isPending || activeTaskId) return;

    const chapters = contextChapters
      .split(/[,，\s]+/)
      .map((s) => parseInt(s.trim(), 10))
      .filter((n) => !isNaN(n) && n > 0);

    // Optimistically add user message
    setOptimisticMessages((prev) => [...prev, { role: "user", content: msg }]);
    setInputMessage("");

    // Build conversation history for multi-turn context
    const allMsgs = [...displayMessages, { role: "user" as const, content: msg }];
    const history = allMsgs.map((m) => ({
      role: m.role === "agent" ? "assistant" : "user",
      content: m.content,
    }));

    agentChatMut.mutate(
      {
        message: msg,
        contextChapters: chapters.length > 0 ? chapters : undefined,
        history: history.length > 0 ? history : undefined,
        sessionId: activeSessionId ?? undefined,
      },
      {
        onSuccess: (data) => {
          setActiveTaskId(data.task_id);
          // If backend created a new session, track it
          if (data.session_id && !activeSessionId) {
            setActiveSessionId(data.session_id);
            qc.invalidateQueries({ queryKey: ["conversations", novelId] });
          }
        },
        onError: (err) => {
          setOptimisticMessages((prev) => [
            ...prev,
            {
              role: "agent",
              content: `[错误] ${(err as Error)?.message ?? "发送失败"}`,
            },
          ]);
        },
      }
    );
  };

  const isWorking = agentChatMut.isPending || !!activeTaskId;

  const formatDate = (dateStr: string) => {
    try {
      const d = new Date(dateStr);
      const now = new Date();
      const diffMs = now.getTime() - d.getTime();
      const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24));
      if (diffDays === 0) return "今天";
      if (diffDays === 1) return "昨天";
      if (diffDays < 7) return `${diffDays}天前`;
      return `${d.getMonth() + 1}/${d.getDate()}`;
    } catch {
      return "";
    }
  };

  return (
    <Panel title="Agent 对话" description="与 AI Agent 对话，讨论你的小说。" className="overflow-hidden">
      <div className="flex overflow-hidden" style={{ height: "min(65vh, 600px)" }}>
        {/* Left sidebar — conversation list */}
        <div
          className={`shrink-0 border-r border-slate-200 transition-all overflow-hidden ${
            sidebarOpen ? "w-[200px]" : "w-0 border-r-0"
          }`}
        >
          <div className="flex flex-col h-full w-[200px]">
            {/* New conversation button */}
            <button
              onClick={handleNewConversation}
              disabled={createConv.isPending}
              className="m-2 flex items-center justify-center gap-1.5 rounded-xl border border-dashed border-slate-300 px-3 py-2 text-xs font-semibold text-slate-600 transition hover:border-accent hover:text-accent disabled:opacity-50"
            >
              {createConv.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <MessageSquarePlus className="h-3.5 w-3.5" />
              )}
              新对话
            </button>

            {/* Conversation list */}
            <div className="flex-1 overflow-y-auto">
              {convsLoading ? (
                <div className="flex items-center justify-center py-6 text-slate-400">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                </div>
              ) : !conversations || conversations.length === 0 ? (
                <p className="px-3 py-4 text-center text-xs text-slate-400">
                  暂无对话
                </p>
              ) : (
                <div className="space-y-0.5 px-1.5">
                  {conversations.map((conv) => (
                    <div
                      key={conv.session_id}
                      className={`group relative flex items-center rounded-lg px-2.5 py-2 text-xs cursor-pointer transition ${
                        activeSessionId === conv.session_id
                          ? "bg-accent/10 text-accent font-semibold"
                          : "text-slate-600 hover:bg-slate-50"
                      }`}
                      onClick={() => handleSelectConversation(conv.session_id)}
                    >
                      <div className="flex-1 min-w-0">
                        <p className="truncate">{conv.title || "新对话"}</p>
                        <p className="mt-0.5 text-[10px] text-slate-400">
                          {formatDate(conv.updated_at || conv.created_at)}
                          {conv.message_count > 0 && ` / ${conv.message_count}条`}
                        </p>
                      </div>
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          handleDeleteConversation(conv.session_id);
                        }}
                        className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-0.5 text-slate-300 opacity-0 transition hover:bg-rose-50 hover:text-rose-500 group-hover:opacity-100"
                        title="删除对话"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Right main area */}
        <div className="flex flex-1 flex-col min-w-0 min-h-0">
          {/* Toggle sidebar button */}
          <div className="shrink-0 flex items-center gap-2 border-b border-slate-100 px-2 py-1">
            <button
              onClick={() => setSidebarOpen(!sidebarOpen)}
              className="rounded p-1 text-slate-400 transition hover:bg-slate-100 hover:text-slate-600"
              title={sidebarOpen ? "收起会话列表" : "展开会话列表"}
            >
              {sidebarOpen ? (
                <ChevronRight className="h-3.5 w-3.5 rotate-180" />
              ) : (
                <ChevronRight className="h-3.5 w-3.5" />
              )}
            </button>
            <span className="text-xs text-slate-400 truncate">
              {activeSessionId
                ? conversations?.find((c) => c.session_id === activeSessionId)?.title || "当前对话"
                : "选择或创建对话"}
            </span>
          </div>

          {/* Chat messages */}
          <div
            ref={scrollRef}
            className="flex-1 min-h-0 overflow-y-auto space-y-3 px-3 py-2"
          >
            {displayMessages.length === 0 && !isWorking && (
              <div className="flex flex-col items-center justify-center py-16 text-slate-400">
                <Bot className="mb-3 h-10 w-10" />
                <p className="text-sm">向 Agent 提问关于你的小说的任何问题</p>
                <p className="mt-1 text-xs text-slate-400">
                  例如：分析第3章的角色动机、检查前5章的伏笔一致性...
                </p>
              </div>
            )}

            {displayMessages.map((msg, idx) =>
              msg.role === "user" ? (
                <div key={idx} className="flex justify-end">
                  <div className="group relative max-w-[80%]">
                    <div className="rounded-2xl rounded-br-md bg-accent px-4 py-2.5 text-sm text-white select-text break-words">
                      <p className="whitespace-pre-wrap">{msg.content}</p>
                    </div>
                    <button
                      onClick={() => navigator.clipboard.writeText(msg.content)}
                      className="absolute -left-8 top-1 rounded p-1 text-slate-300 opacity-0 transition hover:bg-slate-100 hover:text-slate-600 group-hover:opacity-100"
                      title="复制"
                    >
                      <Copy className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              ) : (
                <div key={idx} className="flex justify-start">
                  <div className="max-w-[90%] space-y-2">
                    {msg.steps && msg.steps.length > 0 && (
                      <div className="space-y-1.5">
                        {msg.steps.map((step, si) => (
                          <ToolStepCard key={si} step={step} defaultOpen={si === msg.steps!.length - 1} />
                        ))}
                      </div>
                    )}
                    <div className="group relative">
                      <div className="rounded-2xl rounded-bl-md border border-slate-200 bg-slate-50 px-4 py-2.5 text-sm text-ink select-text break-words">
                        <div className="prose-sm max-w-none leading-relaxed space-y-0.5 break-words">
                          {renderMarkdown(msg.content)}
                        </div>
                        <div className="mt-1.5 flex items-center gap-2">
                          {msg.steps && msg.steps.length > 0 && (
                            <span className="inline-flex items-center gap-1 rounded-full bg-accent/10 px-2 py-0.5 text-[10px] font-medium text-accent">
                              <GitBranch className="h-2.5 w-2.5" />
                              {msg.steps.filter(s => s.tool !== "reply_to_user").length} 步操作
                            </span>
                          )}
                          {msg.model && (
                            <span className="text-[10px] text-slate-400">
                              model: {msg.model}
                            </span>
                          )}
                        </div>
                      </div>
                      <button
                        onClick={() => navigator.clipboard.writeText(msg.content)}
                        className="absolute -right-8 top-1 rounded p-1 text-slate-300 opacity-0 transition hover:bg-slate-100 hover:text-slate-600 group-hover:opacity-100"
                        title="复制"
                      >
                        <Copy className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                </div>
              )
            )}

            {/* Thinking indicator */}
            {isWorking && (
              <div className="flex justify-start">
                <div className="flex items-center gap-2 rounded-2xl rounded-bl-md border border-slate-200 bg-slate-50 px-4 py-2.5 text-sm text-slate-500">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>
                    Agent 思考中
                    {taskData?.progress != null &&
                      taskData.progress > 0 &&
                      ` (${Math.round(taskData.progress * 100)}%)`}
                    {taskData?.progress_msg && ` — ${taskData.progress_msg}`}
                    ...
                  </span>
                </div>
              </div>
            )}
          </div>

          {/* Divider */}
          <div className="shrink-0 border-t border-slate-200" />

          {/* Input area */}
          <div className="shrink-0 space-y-2 px-3 pt-3 pb-1">
            <div className="flex items-end gap-2">
              <div className="flex-1 space-y-2">
                <textarea
                  className={inputCls + " min-h-[48px] max-h-[120px] resize-none"}
                  placeholder="输入消息..."
                  value={inputMessage}
                  onChange={(e) => setInputMessage(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      handleSend();
                    }
                  }}
                  rows={1}
                  disabled={isWorking}
                />
              </div>
              <button
                className={btnPrimary + " shrink-0 px-3"}
                onClick={handleSend}
                disabled={!inputMessage.trim() || isWorking}
                title="发送"
              >
                {isWorking ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Send className="h-4 w-4" />
                )}
              </button>
            </div>

            {/* Context chapters input */}
            <div className="flex items-center gap-2">
              <label className="text-[10px] font-semibold uppercase tracking-[0.15em] text-slate-400 whitespace-nowrap">
                参考章节
              </label>
              <input
                type="text"
                className={inputCls + " max-w-[220px] !py-1.5 text-xs"}
                placeholder="如 1,3,5 (可选)"
                value={contextChapters}
                onChange={(e) => setContextChapters(e.target.value)}
                disabled={isWorking}
              />
            </div>
          </div>
        </div>
      </div>
    </Panel>
  );
}
