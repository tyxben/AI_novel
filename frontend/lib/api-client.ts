import type {
  NovelCreateParams,
  NovelProject,
  ProjectSummary,
  TaskDetail,
} from "./types";

export interface Conversation {
  session_id: string;
  novel_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface ToolStep {
  step?: number;
  thinking?: string;
  tool: string;
  args?: any;
  result?: any;
}

export interface ChatMessageData {
  message_id: string;
  session_id: string;
  role: "user" | "agent";
  content: string;
  steps?: ToolStep[];
  model?: string;
  created_at: string;
}

export type CustomTtsProvider = "openai_compat" | "fish_speech" | "cosyvoice";

export interface CustomTtsConfig {
  enabled?: boolean;
  provider?: CustomTtsProvider;
  base_url?: string;
  api_key?: string;
  model?: string;
  default_voice?: string;
  timeout?: number;
  cost_per_100_chars_usd?: number;
}

export interface CustomTtsTestPayload {
  provider: CustomTtsProvider;
  base_url: string;
  api_key?: string;
  model?: string;
  default_voice?: string;
  timeout?: number;
}

export interface CustomTtsTestResponse {
  valid: boolean;
  provider: string;
  latency_ms: number;
  audio_bytes: number;
  message: string;
}

export interface CharacterReferenceAudioUploadResponse {
  status: string;
  character_name: string;
  reference_audio: string;
  reference_audio_text?: string;
  audio_url?: string;
  size_bytes?: number;
  asset_bible?: any;
  stills?: any[];
  stats?: any;
}

export interface CharacterReferenceAudioDeleteResponse {
  status: string;
  character_name: string;
  asset_bible?: any;
  stills?: any[];
  stats?: any;
}

export type InlineRewriteMode =
  | "deai"
  | "expand"
  | "intensify"
  | "dialogue"
  | "custom";

export interface InlineRewriteRequest {
  selected_text: string;
  mode: InlineRewriteMode;
  instruction?: string;
  before_context?: string;
  after_context?: string;
}

export interface InlineRewriteDiffStats {
  original_chars: number;
  rewritten_chars: number;
  delta_chars: number;
}

export interface InlineRewriteMetaEvent {
  mode: InlineRewriteMode | string;
  mode_label: string;
  generation_mode: "llm" | "offline_rule" | string;
}

export interface InlineRewriteResult {
  status: string;
  mode: InlineRewriteMode | string;
  mode_label: string;
  original_text: string;
  rewritten_text: string;
  generation_mode: "llm" | "offline_rule" | string;
  diff_stats: InlineRewriteDiffStats;
  notice?: string;
  truncated?: boolean;
  finish_reason?: string | null;
}

export interface StreamInlineRewriteCallbacks {
  onMeta?: (meta: InlineRewriteMetaEvent) => void;
  onChunk: (delta: string) => void;
  onDone: (result: InlineRewriteResult) => void;
  onError: (message: string) => void;
  signal?: AbortSignal;
}

export interface ReconcileDebtItem {
  debt_id: string;
  action: string;
  chapter: number;
  note: string;
}

export interface ReconcileDebtsResponse {
  status: string;
  novel_id: string;
  chapters_scanned: number;
  total_before: number;
  fulfilled_count: number;
  abandoned_count: number;
  remaining_open: number;
  mode: "d1" | "rule" | string;
  reconciled_items: ReconcileDebtItem[];
}

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = "ApiError";
  }
}

function getStoredApiKeys(): string {
  if (typeof window === "undefined") return "";
  try {
    const raw = localStorage.getItem("ai-novel-settings");
    if (!raw) return "";
    const settings = JSON.parse(raw);
    const keys: Record<string, string> = {};
    const envKeys = [
      "GEMINI_API_KEY",
      "DEEPSEEK_API_KEY",
      "OPENAI_API_KEY",
      "SILICONFLOW_API_KEY",
      "DASHSCOPE_API_KEY",
      "MOONSHOT_API_KEY",
      "MINIMAX_API_KEY",
      "KIMI_CODING_API_KEY",
      "ZHIPU_API_KEY",
      "KLING_API_KEY",
      "JIMENG_API_KEY",
      "SEEDANCE_API_KEY",
      "TOGETHER_API_KEY",
    ];
    for (const envKey of envKeys) {
      const val = settings?.[envKey];
      if (val) keys[envKey] = val;
    }
    return Object.keys(keys).length > 0 ? JSON.stringify(keys) : "";
  } catch {
    return "";
  }
}

export function getStoredApiKeysHeader(): Record<string, string> {
  const apiKeys = getStoredApiKeys();
  return apiKeys ? { "X-Api-Keys": apiKeys } : {};
}

function formatErrorDetail(errBody: any, fallback: string): string {
  if (typeof errBody?.detail === "string" && errBody.detail.trim()) {
    return errBody.detail;
  }
  if (Array.isArray(errBody?.detail) && errBody.detail.length > 0) {
    return errBody.detail
      .map((item: any) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object") {
          return item.msg || JSON.stringify(item);
        }
        return String(item);
      })
      .join("；");
  }
  if (errBody?.detail != null) {
    return JSON.stringify(errBody.detail);
  }
  if (typeof errBody?.message === "string" && errBody.message.trim()) {
    return errBody.message;
  }
  if (typeof errBody?.error === "string" && errBody.error.trim()) {
    return errBody.error;
  }
  return fallback;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const apiKeys = getStoredApiKeys();
  const extraHeaders: Record<string, string> = {};
  if (apiKeys) extraHeaders["x-api-keys"] = apiKeys;

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...extraHeaders,
        ...(init?.headers ?? {}),
      },
      cache: "no-store",
    });
  } catch (err) {
    if (isAbortLikeError(err)) throw err;
    throw new ApiError(
      0,
      "无法连接到后端服务，请确认服务器已启动。"
    );
  }

  if (!response.ok) {
    let detail = response.statusText || `HTTP ${response.status}`;
    try {
      const errBody = await response.json();
      detail = formatErrorDetail(errBody, detail);
    } catch {
      // ignore parse errors
    }
    throw new ApiError(response.status, `API ${response.status}: ${detail}`);
  }

  // 204 No Content
  if (response.status === 204) {
    return undefined as unknown as T;
  }

  return response.json() as Promise<T>;
}

async function requestFormData<T>(
  path: string,
  formData: FormData,
  init?: Omit<RequestInit, "body">
): Promise<T> {
  const apiKeys = getStoredApiKeys();
  const extraHeaders: Record<string, string> = {};
  if (apiKeys) extraHeaders["x-api-keys"] = apiKeys;

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method: "POST",
      ...init,
      headers: {
        ...extraHeaders,
        ...(init?.headers ?? {}),
      },
      body: formData,
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "无法连接到后端服务，请确认服务器已启动。");
  }

  if (!response.ok) {
    let detail = response.statusText || `HTTP ${response.status}`;
    try {
      const errBody = await response.json();
      detail = formatErrorDetail(errBody, detail);
    } catch {
      // ignore parse errors
    }
    throw new ApiError(response.status, `API ${response.status}: ${detail}`);
  }

  return response.json() as Promise<T>;
}

export function getTaskStreamUrl(taskId: string): string {
  return `${API_BASE}/api/tasks/${encodeURIComponent(taskId)}/stream`;
}

export function uploadCharacterReferenceAudio(
  novelId: string,
  characterName: string,
  file: File,
  referenceAudioText?: string
): Promise<CharacterReferenceAudioUploadResponse> {
  const formData = new FormData();
  formData.append("file", file);
  if (referenceAudioText !== undefined) {
    formData.append("reference_audio_text", referenceAudioText);
  }
  return requestFormData<CharacterReferenceAudioUploadResponse>(
    `/api/novels/${encodeURIComponent(novelId)}/asset-bible/characters/${encodeURIComponent(characterName)}/reference-audio`,
    formData
  );
}

export function deleteCharacterReferenceAudio(
  novelId: string,
  characterName: string
): Promise<CharacterReferenceAudioDeleteResponse> {
  return request<CharacterReferenceAudioDeleteResponse>(
    `/api/novels/${encodeURIComponent(novelId)}/asset-bible/characters/${encodeURIComponent(characterName)}/reference-audio`,
    { method: "DELETE" }
  );
}

export function testCustomTts(
  payload: CustomTtsTestPayload
): Promise<CustomTtsTestResponse> {
  return request<CustomTtsTestResponse>("/api/settings/test-custom-tts", {
    method: "POST",
    body: JSON.stringify(payload),
  });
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

export async function streamInlineRewrite(
  novelId: string,
  chapterNum: number,
  body: InlineRewriteRequest,
  callbacks: StreamInlineRewriteCallbacks
): Promise<void> {
  const { onMeta, onChunk, onDone, onError, signal } = callbacks;
  const encodedId = encodeURIComponent(novelId);
  const streamUrl = `${API_BASE}/api/novels/${encodedId}/chapters/${chapterNum}/inline-rewrite/stream`;

  const runSyncFallback = async () => {
    if (signal?.aborted) return;
    try {
      const result = await api.inlineRewriteChapter(novelId, chapterNum, body, {
        signal,
      });
      if (signal?.aborted) return;
      onMeta?.({
        mode: result.mode,
        mode_label: result.mode_label,
        generation_mode: result.generation_mode,
      });
      if (result.rewritten_text) {
        onChunk(result.rewritten_text);
      }
      onDone(result);
    } catch (err) {
      if (signal?.aborted || isAbortLikeError(err)) return;
      onError(err instanceof Error ? err.message : "局部精修失败，请重试。");
    }
  };

  let response: Response;
  try {
    response = await fetch(streamUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        ...getStoredApiKeysHeader(),
      },
      body: JSON.stringify(body),
      cache: "no-store",
      signal,
    });
  } catch (err) {
    if (signal?.aborted || isAbortLikeError(err)) return;
    onError("无法连接到后端服务，请确认服务器已启动。");
    return;
  }

  if (!response.ok) {
    if (response.status === 404 || response.status === 405 || response.status === 501) {
      await runSyncFallback();
      return;
    }
    let detail = response.statusText || `HTTP ${response.status}`;
    try {
      const errBody = await response.json();
      if (typeof errBody?.detail === "string") detail = errBody.detail;
      else if (Array.isArray(errBody?.detail)) {
        detail = errBody.detail
          .map((item: { msg?: string }) => item?.msg || JSON.stringify(item))
          .join("；");
      } else if (errBody?.detail) {
        detail = JSON.stringify(errBody.detail);
      } else if (typeof errBody?.error === "string") {
        detail = errBody.error;
      } else if (typeof errBody?.message === "string") {
        detail = errBody.message;
      }
    } catch {
      // ignore parse failure
    }
    onError(`API ${response.status}: ${detail}`);
    return;
  }

  const contentType = (response.headers.get("content-type") ?? "").toLowerCase();
  if (contentType.includes("application/json")) {
    try {
      const payload = await response.json();
      if (signal?.aborted) return;
      if (payload?.error) {
        onError(String(payload.error));
        return;
      }
      if (typeof payload?.rewritten_text === "string") {
        onMeta?.({
          mode: payload.mode ?? body.mode,
          mode_label: payload.mode_label ?? "",
          generation_mode: payload.generation_mode ?? "offline_rule",
        });
        onChunk(payload.rewritten_text);
        onDone(payload as InlineRewriteResult);
        return;
      }
      onError("服务器返回的精修数据格式无效。");
    } catch (err) {
      if (signal?.aborted || isAbortLikeError(err)) return;
      onError(err instanceof Error ? err.message : "解析精修响应失败。");
    }
    return;
  }

  if (!response.body) {
    await runSyncFallback();
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  const streamState: {
    doneReceived: boolean;
    errorReceived: boolean;
  } = {
    doneReceived: false,
    errorReceived: false,
  };

  const dispatchFrame = (rawFrame: string) => {
    const trimmedFrame = rawFrame.trim();
    if (!trimmedFrame) return;

    let eventType = "message";
    const dataLines: string[] = [];

    for (const line of trimmedFrame.split("\n")) {
      if (!line || line.startsWith(":")) continue;
      if (line.startsWith("event:")) {
        eventType = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        const val = line.slice(5);
        dataLines.push(val.startsWith(" ") ? val.slice(1) : val);
      }
    }

    if (dataLines.length === 0) return;
    const rawData = dataLines.join("\n").trim();
    if (!rawData || rawData === "[DONE]") return;

    let parsed: any;
    try {
      parsed = JSON.parse(rawData);
    } catch {
      if (eventType === "chunk") {
        onChunk(rawData);
      } else if (eventType === "error") {
        streamState.errorReceived = true;
        onError(rawData);
      }
      return;
    }

    if (eventType === "meta") {
      const meta: InlineRewriteMetaEvent = {
        mode: parsed?.mode ?? body.mode,
        mode_label: parsed?.mode_label ?? "",
        generation_mode: parsed?.generation_mode ?? "llm",
      };
      onMeta?.(meta);
    } else if (eventType === "chunk") {
      const delta = typeof parsed?.delta === "string" ? parsed.delta : "";
      if (delta) {
        onChunk(delta);
      }
    } else if (eventType === "done") {
      if (typeof parsed?.rewritten_text === "string") {
        streamState.doneReceived = true;
        onDone(parsed as InlineRewriteResult);
      } else {
        streamState.errorReceived = true;
        onError("流式输出意外中断（未收到完成信号），请点击重试");
      }
    } else if (eventType === "error") {
      streamState.errorReceived = true;
      const errMsg = parsed?.error ?? parsed?.message ?? parsed?.detail;
      onError(
        typeof errMsg === "string" && errMsg.trim()
          ? errMsg
          : errMsg != null
            ? String(errMsg)
            : "局部精修失败，请重试。"
      );
    } else if (typeof parsed?.delta === "string") {
      onChunk(parsed.delta);
    } else if (typeof parsed?.rewritten_text === "string") {
      streamState.doneReceived = true;
      onDone(parsed as InlineRewriteResult);
    }
  };

  let streamFinished = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (signal?.aborted) return;
      if (done) {
        streamFinished = true;
        break;
      }

      buffer = (buffer + decoder.decode(value, { stream: true })).replace(
        /\r\n/g,
        "\n"
      );
      const frames = buffer.split("\n\n");
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        dispatchFrame(frame);
        if (streamState.doneReceived || streamState.errorReceived) break;
      }
      if (streamState.doneReceived || streamState.errorReceived) break;
    }

    // Flush trailing decoder bytes and any residual SSE frame
    if (!streamState.doneReceived && !streamState.errorReceived) {
      buffer = (buffer + decoder.decode()).replace(/\r\n?/g, "\n");
      if (buffer.trim()) {
        for (const frame of buffer.split("\n\n")) {
          dispatchFrame(frame);
          if (streamState.doneReceived || streamState.errorReceived) break;
        }
      }
    }
  } catch (err) {
    if (signal?.aborted || isAbortLikeError(err)) return;
    onError(err instanceof Error ? err.message : "流式连接中断，请重试。");
    return;
  } finally {
    if (!streamFinished) {
      void reader.cancel().catch(() => {});
    }
    try {
      reader.releaseLock();
    } catch {
      // ignore lock release errors
    }
  }

  if (signal?.aborted || streamState.doneReceived || streamState.errorReceived) return;

  // Never synthesize a fake "ok" result when the SSE stream ends without a valid `event: done` frame
  onError("流式输出意外中断（未收到完成信号），请点击重试");
}

export const api = {
  // Health
  health: () => request<{ status: string }>("/api/health"),

  // Projects (unified view)
  getProjects: () => request<ProjectSummary[]>("/api/projects"),

  // Tasks
  getTasks: (limit?: number) =>
    request<TaskDetail[]>(`/api/tasks?limit=${limit ?? 50}`),
  getTask: (id: string) => request<TaskDetail>(`/api/tasks/${id}`),
  getTaskStreamUrl,
  cancelTask: (id: string) =>
    request<any>(`/api/tasks/${id}/cancel`, { method: "POST" }),
  deleteTask: (id: string) =>
    request<void>(`/api/tasks/${id}`, { method: "DELETE" }),

  // Asset Bible - Character Reference Audio
  uploadCharacterReferenceAudio,
  deleteCharacterReferenceAudio,

  // Novels
  listNovels: () => request<ProjectSummary[]>("/api/novels"),
  getNovel: (id: string) => request<NovelProject>(`/api/novels/${id}`),
  createNovel: (params: NovelCreateParams) =>
    request<{ task_id: string }>("/api/novels", {
      method: "POST",
      body: JSON.stringify(params),
    }),
  generateChapters: (id: string, params?: any) =>
    request<{ task_id: string }>(`/api/novels/${id}/generate`, {
      method: "POST",
      body: JSON.stringify(params ?? {}),
    }),
  planChapters: (id: string, params?: any) =>
    request<{ task_id: string }>(`/api/novels/${id}/plan-chapters`, {
      method: "POST",
      body: JSON.stringify(params ?? {}),
    }),
  polishChapters: (id: string, params?: any) =>
    request<{ task_id: string }>(`/api/novels/${id}/polish`, {
      method: "POST",
      body: JSON.stringify(params ?? {}),
    }),
  analyzeFeedback: (id: string, params: any) =>
    request<{ task_id: string }>(`/api/novels/${id}/feedback/analyze`, {
      method: "POST",
      body: JSON.stringify(params),
    }),
  applyFeedback: (id: string, params: any) =>
    request<{ task_id: string }>(`/api/novels/${id}/feedback/apply`, {
      method: "POST",
      body: JSON.stringify(params),
    }),
  editNovel: (id: string, params: any) =>
    request<any>(`/api/novels/${id}/edit`, {
      method: "POST",
      body: JSON.stringify(params),
    }),
  getChapter: (id: string, chNum: number) =>
    request<{ text: string }>(`/api/novels/${id}/chapters/${chNum}`),
  saveChapter: (id: string, chNum: number, text: string) =>
    request<{ char_count: number; old_char_count: number }>(
      `/api/novels/${id}/chapters/${chNum}`,
      { method: "PUT", body: JSON.stringify({ text }) }
    ),
  updateChapterMetadata: (id: string, chapterNum: number, data: { title?: string }) =>
    request<{ success: boolean }>(`/api/novels/${id}/chapters/${chapterNum}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    }),
  proofreadChapter: (id: string, chNum: number) =>
    request<{ issues: any[] }>(`/api/novels/${id}/chapters/${chNum}/proofread`, {
      method: "POST",
    }),
  applyFixes: (id: string, chNum: number, text: string, issues: any[], selectedIndices: number[]) =>
    request<{ text: string; failures: string[] }>(
      `/api/novels/${id}/chapters/${chNum}/apply-fixes`,
      {
        method: "POST",
        body: JSON.stringify({ text, issues, selected_indices: selectedIndices }),
      }
    ),
  inlineRewriteChapter: (
    novelId: string,
    chapterNum: number,
    body: InlineRewriteRequest,
    init?: Pick<RequestInit, "signal">
  ) =>
    request<InlineRewriteResult>(
      `/api/novels/${encodeURIComponent(novelId)}/chapters/${chapterNum}/inline-rewrite`,
      {
        method: "POST",
        body: JSON.stringify(body),
        signal: init?.signal,
      }
    ),
  getNovelSettings: (id: string) => request<any>(`/api/novels/${id}/settings`),
  saveNovelSettings: (id: string, settings: any) =>
    request<any>(`/api/novels/${id}/settings`, {
      method: "PUT",
      body: JSON.stringify(settings),
    }),
  analyzeSettingImpact: (id: string, params: any) =>
    request<any>(`/api/novels/${id}/settings/analyze-impact`, {
      method: "POST",
      body: JSON.stringify(params),
    }),
  rewriteAffected: (id: string, payload: any) =>
    request<{ task_id: string }>(`/api/novels/${id}/settings/rewrite-affected`, {
      method: "POST",
      body: JSON.stringify(
        payload && typeof payload === "object" && "impact" in payload
          ? payload
          : { impact: payload }
      ),
    }),
  getPolishDiff: (id: string, chNum: number) =>
    request<any>(`/api/novels/${id}/chapters/${chNum}/polish-diff`),
  resizeNovel: (id: string, newTotal: number) =>
    request<any>(`/api/novels/${id}/resize`, {
      method: "POST",
      body: JSON.stringify({ new_total: newTotal }),
    }),
  publishChapters: (id: string, chapters: number[], published: boolean) =>
    request<{ published_chapters: number[] }>(
      `/api/novels/${id}/chapters/publish`,
      {
        method: "POST",
        body: JSON.stringify({ chapters, published }),
      }
    ),
  agentChat: (id: string, message: string, contextChapters?: number[], history?: Array<{role: string; content: string}>, sessionId?: string) =>
    request<{ task_id: string; session_id?: string }>(`/api/novels/${id}/agent-chat`, {
      method: "POST",
      body: JSON.stringify({ message, context_chapters: contextChapters, history, session_id: sessionId }),
    }),
  exportNovel: (id: string) => request<any>(`/api/novels/${id}/export`),
  deleteNovel: (id: string) =>
    request<void>(`/api/novels/${id}`, { method: "DELETE" }),

  // Conversations
  getConversations: (novelId: string) =>
    request<Conversation[]>(`/api/novels/${novelId}/conversations`),
  createConversation: (novelId: string, title?: string) =>
    request<Conversation>(`/api/novels/${novelId}/conversations`, {
      method: "POST",
      body: JSON.stringify({ title: title || "新对话" }),
    }),
  getConversationMessages: (novelId: string, sessionId: string) =>
    request<ChatMessageData[]>(`/api/novels/${novelId}/conversations/${sessionId}/messages`),
  deleteConversation: (novelId: string, sessionId: string) =>
    request<void>(`/api/novels/${novelId}/conversations/${sessionId}`, {
      method: "DELETE",
    }),

  // NOTE: rebuildNarrative removed with NarrativeRebuildService
  // (architecture-rework-2026 Phase 0).

  // Narrative Control
  getNarrativeOverview: (id: string) => request<any>(`/api/novels/${id}/narrative/overview`),
  getNarrativeDebts: (id: string, status?: string) => {
    const q = status && status !== "all" ? `?status=${status}` : "";
    return request<any>(`/api/novels/${id}/narrative/debts${q}`);
  },
  addNarrativeDebt: (id: string, data: { description: string; source_chapter: number; debt_type: string }) =>
    request<any>(`/api/novels/${id}/narrative/debts`, { method: "POST", body: JSON.stringify(data) }),
  fulfillDebt: (
    novelId: string,
    debtId: string,
    chapterNumber: number = 1,
    note?: string
  ) =>
    request<any>(
      `/api/novels/${encodeURIComponent(novelId)}/narrative/debts/${encodeURIComponent(debtId)}/fulfill`,
      {
        method: "POST",
        body: JSON.stringify({
          chapter_number: Math.max(1, Number(chapterNumber) || 1),
          ...(note ? { note } : {}),
        }),
      }
    ),
  reconcileNovelDebts: (novelId: string, useDecisionGate = false) =>
    request<ReconcileDebtsResponse>(
      `/api/novels/${encodeURIComponent(novelId)}/narrative/reconcile-debts`,
      {
        method: "POST",
        body: JSON.stringify({ use_decision_gate: useDecisionGate }),
      }
    ),
  getStoryArcs: (id: string) => request<any>(`/api/novels/${id}/narrative/arcs`),
  getChapterBrief: (id: string, chNum: number) => request<any>(`/api/novels/${id}/narrative/briefs/${chNum}`),
  getKnowledgeGraph: (id: string) => request<any>(`/api/novels/${id}/narrative/graph`),
  getVolumesSummary: (id: string) => request<any[]>(`/api/novels/${id}/narrative/volumes`),
  getSettlementBrief: (id: string, chapter: number) =>
    request<any>(`/api/novels/${id}/narrative/settlement?chapter=${chapter}`),

  // Videos
  listVideos: () => request<ProjectSummary[]>("/api/videos"),
  getVideo: (id: string) => request<any>(`/api/videos/${id}`),
  createVideo: (params: any) =>
    request<{ task_id: string }>("/api/videos", {
      method: "POST",
      body: JSON.stringify(params),
    }),

  // PPT
  listPPT: () => request<ProjectSummary[]>("/api/ppt"),
  getPPT: (id: string) => request<any>(`/api/ppt/${id}`),
  createPPT: (params: any) =>
    request<{ task_id: string }>("/api/ppt", {
      method: "POST",
      body: JSON.stringify(params),
    }),
  continuePPT: (id: string, params: any) =>
    request<{ task_id: string }>(`/api/ppt/${id}/generate`, {
      method: "POST",
      body: JSON.stringify(params),
    }),
  renderPPT: (id: string, params?: any) =>
    request<{ task_id: string }>(`/api/ppt/${id}/render`, {
      method: "POST",
      body: JSON.stringify(params ?? {}),
    }),
  exportPPT: (id: string) =>
    request<{ task_id: string }>(`/api/ppt/${id}/export`, {
      method: "POST",
    }),

  // Settings
  getSettings: () => request<any>("/api/settings"),
  updateSettings: (params: any) =>
    request<any>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(params),
    }),
  testKey: (params: any) =>
    request<any>("/api/settings/test-key", {
      method: "POST",
      body: JSON.stringify(params),
    }),
  testCustomTts,

  // Prompts
  listBlocks: (params?: { agent?: string; block_type?: string; active_only?: boolean }) => {
    const qs = new URLSearchParams();
    if (params?.agent) qs.set("agent", params.agent);
    if (params?.block_type) qs.set("block_type", params.block_type);
    if (params?.active_only !== undefined) qs.set("active_only", String(params.active_only));
    const q = qs.toString();
    return request<any[]>(`/api/prompts/blocks${q ? "?" + q : ""}`);
  },
  getBlock: (baseId: string) => request<any>(`/api/prompts/blocks/${baseId}`),
  getBlockVersions: (baseId: string) => request<any[]>(`/api/prompts/blocks/${baseId}/versions`),
  createBlock: (data: { base_id: string; block_type: string; content: string; agent?: string; genre?: string; scene_type?: string }) =>
    request<any>("/api/prompts/blocks", { method: "POST", body: JSON.stringify(data) }),
  updateBlock: (baseId: string, content: string) =>
    request<any>(`/api/prompts/blocks/${baseId}`, { method: "PUT", body: JSON.stringify({ content }) }),
  rollbackBlock: (baseId: string, version: number) =>
    request<any>(`/api/prompts/blocks/${baseId}/rollback`, { method: "POST", body: JSON.stringify({ version }) }),
  listTemplates: (agentName?: string) => {
    const q = agentName ? `?agent_name=${agentName}` : "";
    return request<any[]>(`/api/prompts/templates${q}`);
  },
  getTemplate: (templateId: string) => request<any>(`/api/prompts/templates/${templateId}`),
  createTemplate: (data: { template_id: string; agent_name: string; block_refs: string[]; scenario?: string; genre?: string }) =>
    request<any>("/api/prompts/templates", { method: "POST", body: JSON.stringify(data) }),
  buildPrompt: (data: { agent_name: string; scenario?: string; genre?: string; context?: any }) =>
    request<{ prompt: string; length: number }>("/api/prompts/build", { method: "POST", body: JSON.stringify(data) }),
  getBlockStats: (baseId: string) => request<any>(`/api/prompts/stats/${baseId}`),
  seedPrompts: () => request<{ blocks_count: number; templates_count: number }>("/api/prompts/seed", { method: "POST" }),
};
