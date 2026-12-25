import { api } from "./api-client";
import type { TaskDetail } from "./types";

export interface TaskStreamCallbacks {
  onUpdate: (task: TaskDetail) => void;
  onDone?: (task: TaskDetail) => void;
  onError?: (err: Error) => void;
  pollIntervalMs?: number;
}

const TERMINAL_STATUSES = new Set<string>([
  "completed",
  "failed",
  "cancelled",
]);

const DEFAULT_POLL_INTERVAL_MS = 2000;
const MAX_CONSECUTIVE_POLL_ERRORS = 3;

function isTerminalStatus(status?: string): boolean {
  return typeof status === "string" && TERMINAL_STATUSES.has(status);
}

function parseTaskPayload(raw: string): TaskDetail | null {
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object" && "status" in parsed) {
      return parsed as TaskDetail;
    }
    return null;
  } catch {
    return null;
  }
}

/**
 * Subscribe to real-time task progress via Server-Sent Events (EventSource),
 * with seamless automatic fallback to interval polling via `api.getTask`
 * whenever EventSource is unavailable or encounters a connection error before
 * the task reaches a terminal state.
 *
 * Returns an idempotent `unsubscribe()` cleanup function.
 */
export function subscribeTaskProgress(
  taskId: string,
  callbacks: TaskStreamCallbacks
): () => void {
  const intervalMs = Math.max(
    500,
    callbacks.pollIntervalMs ?? DEFAULT_POLL_INTERVAL_MS
  );

  let closed = false;
  let finished = false;
  let pollingStarted = false;
  let eventSource: EventSource | null = null;
  let pollTimer: ReturnType<typeof setTimeout> | null = null;
  let consecutivePollErrors = 0;

  const clearPollTimer = () => {
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  };

  const closeEventSource = () => {
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
  };

  const finishWithTask = (task: TaskDetail) => {
    if (closed || finished) return;
    finished = true;
    closeEventSource();
    clearPollTimer();
    callbacks.onUpdate(task);
    callbacks.onDone?.(task);
  };

  const startPolling = (initialDelayMs = 0) => {
    if (closed || finished || pollingStarted) return;
    pollingStarted = true;
    closeEventSource();

    const pollOnce = async () => {
      if (closed || finished) return;
      try {
        const task = await api.getTask(taskId);
        if (closed || finished) return;
        consecutivePollErrors = 0;

        if (isTerminalStatus(task.status)) {
          finishWithTask(task);
          return;
        }

        callbacks.onUpdate(task);
        pollTimer = setTimeout(pollOnce, intervalMs);
      } catch (err) {
        if (closed || finished) return;
        consecutivePollErrors += 1;
        if (consecutivePollErrors >= MAX_CONSECUTIVE_POLL_ERRORS) {
          finished = true;
          clearPollTimer();
          callbacks.onError?.(
            err instanceof Error ? err : new Error(String(err))
          );
          return;
        }
        pollTimer = setTimeout(pollOnce, intervalMs * 2);
      }
    };

    if (initialDelayMs <= 0) {
      void pollOnce();
    } else {
      pollTimer = setTimeout(pollOnce, initialDelayMs);
    }
  };

  const unsubscribe = () => {
    if (closed) return;
    closed = true;
    closeEventSource();
    clearPollTimer();
  };

  if (typeof EventSource === "undefined") {
    startPolling(0);
    return unsubscribe;
  }

  try {
    const streamUrl = api.getTaskStreamUrl(taskId);
    const es = new EventSource(streamUrl);
    eventSource = es;

    const handleProgress = (evt: Event) => {
      if (closed || finished) return;
      const msgEvt = evt as MessageEvent<string>;
      if (typeof msgEvt.data !== "string") return;
      const task = parseTaskPayload(msgEvt.data);
      if (!task) return;

      if (isTerminalStatus(task.status)) {
        finishWithTask(task);
      } else {
        callbacks.onUpdate(task);
      }
    };

    const handleDone = (evt: Event) => {
      if (closed || finished) return;
      const msgEvt = evt as MessageEvent<string>;
      if (typeof msgEvt.data === "string") {
        const task = parseTaskPayload(msgEvt.data);
        if (task) {
          finishWithTask(task);
          return;
        }
      }
      // If done event lacked a parseable payload, do a single poll to retrieve final state
      startPolling(0);
    };

    const handleError = (_evt: Event) => {
      if (closed || finished) return;
      // Close SSE cleanly and seamlessly fall back to polling until terminal state
      closeEventSource();
      startPolling(0);
    };

    es.addEventListener("progress", handleProgress);
    es.addEventListener("done", handleDone);
    es.addEventListener("error", handleError);
  } catch {
    startPolling(0);
  }

  return unsubscribe;
}
