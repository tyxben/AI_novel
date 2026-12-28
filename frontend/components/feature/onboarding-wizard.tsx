"use client";

import { useState, useEffect, useCallback, useRef } from "react";
import Link from "next/link";
import {
  ArrowRight,
  BookOpenText,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Cpu,
  ExternalLink,
  Key,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Wand2,
  XCircle,
  Zap,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";

/* ------------------------------------------------------------------ */
/*  Constants                                                         */
/* ------------------------------------------------------------------ */

const SETTINGS_STORAGE_KEY = "ai-novel-settings";
const DISMISSED_STORAGE_KEY = "ai-novel-onboarding-dismissed";

const ENV_KEYS = [
  "GEMINI_API_KEY",
  "DEEPSEEK_API_KEY",
  "OPENAI_API_KEY",
  "SILICONFLOW_API_KEY",
  "DASHSCOPE_API_KEY",
  "MOONSHOT_API_KEY",
  "ZHIPU_API_KEY",
  "MINIMAX_API_KEY",
  "KIMI_CODING_API_KEY",
] as const;

type ProviderOption = {
  id: string;
  label: string;
  envKey: (typeof ENV_KEYS)[number];
  placeholder: string;
  hint: string;
};

const QUICK_PROVIDERS: ProviderOption[] = [
  {
    id: "deepseek",
    label: "DeepSeek",
    envKey: "DEEPSEEK_API_KEY",
    placeholder: "sk-...",
    hint: "高性价比中文长文主力模型",
  },
  {
    id: "minimax",
    label: "MiniMax",
    envKey: "MINIMAX_API_KEY",
    placeholder: "sk-cp-...",
    hint: "MiniMax M4 / M3.1-Flash",
  },
  {
    id: "kimi_coding",
    label: "Kimi Coding",
    envKey: "KIMI_CODING_API_KEY",
    placeholder: "sk-kimi-...",
    hint: "Kimi Code 长上下文创作",
  },
  {
    id: "gemini",
    label: "Gemini",
    envKey: "GEMINI_API_KEY",
    placeholder: "AIza...",
    hint: "Google Gemini 多模态与推理",
  },
  {
    id: "openai",
    label: "OpenAI",
    envKey: "OPENAI_API_KEY",
    placeholder: "sk-...",
    hint: "GPT 系列通用模型",
  },
  {
    id: "siliconflow",
    label: "SiliconFlow",
    envKey: "SILICONFLOW_API_KEY",
    placeholder: "sk-...",
    hint: "开源模型与多模态生图",
  },
  {
    id: "moonshot",
    label: "Moonshot (Kimi)",
    envKey: "MOONSHOT_API_KEY",
    placeholder: "sk-...",
    hint: "月之暗面长文本创作模型",
  },
  {
    id: "zhipu",
    label: "智谱 GLM",
    envKey: "ZHIPU_API_KEY",
    placeholder: "your-key...",
    hint: "智谱清言 GLM 系列大模型",
  },
];

/* ------------------------------------------------------------------ */
/*  Types                                                             */
/* ------------------------------------------------------------------ */

interface D1ProbeSummary {
  backend: string;
  model: string;
  local_model_ready: boolean;
  device_label: string;
  ram_gb: number | null;
  recommended_backend: string;
}

interface StarterTemplate {
  id: string;
  title: string;
  genre: string;
  style: string;
  theme: string;
  target_words: number;
  tag: string;
}

interface OnboardingStatusResponse {
  status: string;
  step1_llm_ready: boolean;
  configured_providers: string[];
  step2_d1_ready: boolean;
  d1_enabled: boolean;
  d1_probe: D1ProbeSummary;
  step3_has_projects: boolean;
  projects: {
    novel_count: number;
    video_count: number;
    ppt_count: number;
    total_projects: number;
  };
  all_ready: boolean;
  recommended_step: number;
  starter_templates: StarterTemplate[];
}

interface D1SelfTestState {
  status: "idle" | "running" | "ok" | "warning" | "error";
  passed?: number;
  total?: number;
  avgLatencyMs?: number;
  message?: string;
}

/* ------------------------------------------------------------------ */
/*  Helpers                                                           */
/* ------------------------------------------------------------------ */

function readLocalSettings(): Record<string, string> {
  if (typeof window === "undefined") return {};
  try {
    const raw = localStorage.getItem(SETTINGS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

async function extractHttpError(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string" && body.detail.trim()) {
      return body.detail.trim();
    }
    if (Array.isArray(body?.detail) && body.detail.length > 0) {
      const msgs = body.detail
        .map((item: unknown) => {
          if (typeof item === "string") return item;
          if (item && typeof item === "object") {
            const rec = item as Record<string, unknown>;
            const loc = Array.isArray(rec.loc) ? rec.loc.join(".") : "";
            const msg = typeof rec.msg === "string" ? rec.msg : JSON.stringify(rec);
            return loc ? `${loc}: ${msg}` : msg;
          }
          return "";
        })
        .filter(Boolean);
      if (msgs.length > 0) return msgs.join("；");
    }
    if (body?.detail) return JSON.stringify(body.detail);
    if (typeof body?.message === "string" && body.message.trim()) {
      return body.message.trim();
    }
  } catch {
    // ignore non-json responses
  }
  return `HTTP ${res.status}`;
}

function clampStep(step: number | undefined): 1 | 2 | 3 {
  if (step === 2) return 2;
  if (step === 3) return 3;
  return 1;
}

function buildCreateHref(tpl: StarterTemplate): string {
  const params = new URLSearchParams({
    type: "novel",
    genre: tpl.genre,
    theme: tpl.theme,
    style: tpl.style,
    target_words: String(tpl.target_words),
    template_id: tpl.id,
  });
  return `/create?${params.toString()}`;
}

/* ------------------------------------------------------------------ */
/*  Component                                                         */
/* ------------------------------------------------------------------ */

export function OnboardingWizard() {
  const [statusData, setStatusData] = useState<OnboardingStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [fetchError, setFetchError] = useState<string | null>(null);

  const [dismissed, setDismissed] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [activeStep, setActiveStep] = useState<1 | 2 | 3>(1);

  // Step 1 state
  const [selectedProviderId, setSelectedProviderId] = useState<string>(QUICK_PROVIDERS[0].id);
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [keySaveFeedback, setKeySaveFeedback] = useState<{
    type: "idle" | "saving" | "ok" | "error";
    text?: string;
  }>({ type: "idle" });

  // Step 2 state
  const [d1Enabling, setD1Enabling] = useState(false);
  const [d1EnableFeedback, setD1EnableFeedback] = useState<{
    type: "idle" | "ok" | "error";
    text?: string;
  }>({ type: "idle" });
  const [d1Test, setD1Test] = useState<D1SelfTestState>({ status: "idle" });

  const mountedRef = useRef(true);
  const initializedRef = useRef(false);
  const statusAbortRef = useRef<AbortController | null>(null);
  const enableAbortRef = useRef<AbortController | null>(null);
  const testAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      statusAbortRef.current?.abort();
      enableAbortRef.current?.abort();
      testAbortRef.current?.abort();
    };
  }, []);

  const fetchStatus = useCallback(async (opts?: { isInitial?: boolean }) => {
    statusAbortRef.current?.abort();
    const controller = new AbortController();
    statusAbortRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 8000);

    setLoading(true);
    setFetchError(null);

    try {
      const headers: Record<string, string> = {
        ...getStoredApiKeysHeader(),
      };

      const res = await fetch(`${API_BASE}/api/onboarding/status`, {
        method: "GET",
        headers,
        cache: "no-store",
        signal: controller.signal,
      });

      if (!res.ok) {
        throw new Error(await extractHttpError(res));
      }

      const data: OnboardingStatusResponse = await res.json();
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        statusAbortRef.current !== controller
      ) {
        return;
      }

      setStatusData(data);

      if (opts?.isInitial && !initializedRef.current) {
        initializedRef.current = true;
        let storedDismissed = false;
        try {
          const val = localStorage.getItem(DISMISSED_STORAGE_KEY);
          storedDismissed = val === "1" || val === "true";
        } catch {
          storedDismissed = false;
        }
        setDismissed(storedDismissed);
        setActiveStep(clampStep(data.recommended_step));
        setExpanded(!storedDismissed && !data.all_ready);
      }
    } catch (e) {
      if (!mountedRef.current || statusAbortRef.current !== controller) return;
      if (e instanceof DOMException && e.name === "AbortError") {
        if (timedOut) {
          setFetchError("检测引导状态超时（8s），请确认后端服务已启动。");
        }
        return;
      }
      setFetchError(
        e instanceof Error ? e.message : "无法获取引导状态，请检查后端连接。"
      );
    } finally {
      window.clearTimeout(timeoutId);
      if (statusAbortRef.current === controller) {
        statusAbortRef.current = null;
        if (mountedRef.current && (!controller.signal.aborted || timedOut)) {
          setLoading(false);
        }
      }
    }
  }, []);

  useEffect(() => {
    fetchStatus({ isInitial: true });
  }, [fetchStatus]);

  // Sync existing stored key preview when switching provider in Step 1
  const selectedProvider =
    QUICK_PROVIDERS.find((p) => p.id === selectedProviderId) ?? QUICK_PROVIDERS[0];

  useEffect(() => {
    const saved = readLocalSettings();
    const existing = saved[selectedProvider.envKey];
    setApiKeyInput(typeof existing === "string" ? existing : "");
    setKeySaveFeedback({ type: "idle" });
  }, [selectedProvider.envKey]);

  const handleCollapse = () => {
    setExpanded(false);
    setDismissed(true);
    try {
      localStorage.setItem(DISMISSED_STORAGE_KEY, "1");
    } catch {
      // ignore storage quota errors
    }
  };

  const handleOpenWizard = () => {
    setExpanded(true);
    if (statusData) {
      setActiveStep(clampStep(statusData.recommended_step));
    }
  };

  const handleSaveQuickKey = async () => {
    const trimmed = apiKeyInput.trim();
    if (!trimmed) {
      setKeySaveFeedback({ type: "error", text: "请先粘贴有效的 API Key。" });
      return;
    }

    if (selectedProvider.id === "gemini" && !trimmed.startsWith("AIza")) {
      setKeySaveFeedback({
        type: "error",
        text: "Gemini API Key 通常以 AIza 开头，请检查后重试。",
      });
      return;
    }

    setKeySaveFeedback({ type: "saving", text: "正在保存并检测大模型就绪状态..." });
    try {
      const existing = readLocalSettings();
      const updated: Record<string, string> = {
        ...existing,
        [selectedProvider.envKey]: trimmed,
      };
      localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(updated));
      await fetchStatus();
      if (!mountedRef.current) return;
      setKeySaveFeedback({
        type: "ok",
        text: `已保存 ${selectedProvider.label} 密钥到浏览器本地配置，并完成状态刷新。`,
      });
    } catch (e) {
      if (!mountedRef.current) return;
      setKeySaveFeedback({
        type: "error",
        text: e instanceof Error ? `保存失败：${e.message}` : "保存密钥失败",
      });
    }
  };

  const handleEnableLocalD1 = async () => {
    enableAbortRef.current?.abort();
    const controller = new AbortController();
    enableAbortRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 10000);

    setD1Enabling(true);
    setD1EnableFeedback({ type: "idle" });

    try {
      const targetModel = statusData?.d1_probe?.model || "LiquidAI/d1-2B";
      const res = await fetch(`${API_BASE}/api/settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          novel: {
            decision_gate: {
              enabled: true,
              backend: "local_d1",
              model: targetModel,
            },
          },
        }),
        signal: controller.signal,
      });

      if (!res.ok) {
        throw new Error(await extractHttpError(res));
      }

      if (controller.signal.aborted || !mountedRef.current) return;
      setD1EnableFeedback({
        type: "ok",
        text: `已一键启用本地 ${targetModel} 决策引擎并写入配置。`,
      });
      await fetchStatus();
    } catch (e) {
      if (!mountedRef.current) return;
      if (e instanceof DOMException && e.name === "AbortError") {
        if (timedOut) {
          setD1EnableFeedback({
            type: "error",
            text: "保存配置超时（10s），请确认后端服务正常运行。",
          });
        }
        return;
      }
      setD1EnableFeedback({
        type: "error",
        text: e instanceof Error ? `启用失败：${e.message}` : "启用失败，请稍后重试。",
      });
    } finally {
      window.clearTimeout(timeoutId);
      if (enableAbortRef.current === controller) {
        enableAbortRef.current = null;
      }
      if (mountedRef.current) {
        setD1Enabling(false);
      }
    }
  };

  const handleRunD1SelfTest = async () => {
    testAbortRef.current?.abort();
    const controller = new AbortController();
    testAbortRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 120_000);

    setD1Test({ status: "running", message: "正在加载本地 d1-2B 并运行 4 题快速自检（首次加载可能需要 15-60 秒）..." });

    try {
      const targetModel = statusData?.d1_probe?.model || "LiquidAI/d1-2B";
      const targetBackend =
        statusData?.d1_probe?.backend === "system_one_http"
          ? "system_one_http"
          : "local_d1";

      const res = await fetch(`${API_BASE}/api/settings/decision-gate/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          backend: targetBackend,
          model: targetModel,
        }),
        signal: controller.signal,
      });

      if (!res.ok) {
        throw new Error(await extractHttpError(res));
      }

      const data = await res.json();
      if (controller.signal.aborted || !mountedRef.current) return;

      const passed =
        typeof data?.passed_cases === "number"
          ? data.passed_cases
          : typeof data?.passed === "number"
            ? data.passed
            : undefined;
      const total =
        typeof data?.total_cases === "number"
          ? data.total_cases
          : typeof data?.total === "number"
            ? data.total
            : undefined;
      const avgLatency =
        typeof data?.avg_latency_ms === "number" && Number.isFinite(data.avg_latency_ms)
          ? Math.round(data.avg_latency_ms)
          : undefined;

      const resultStatus: D1SelfTestState["status"] =
        data?.status === "error"
          ? "error"
          : data?.status === "warning"
            ? "warning"
            : "ok";

      setD1Test({
        status: resultStatus,
        passed,
        total,
        avgLatencyMs: avgLatency,
        message:
          typeof data?.message === "string" && data.message.trim()
            ? data.message.trim()
            : resultStatus === "ok"
              ? "自检通过，d1-2B 决策引擎工作正常。"
              : "自检完成，请查看详情。",
      });
    } catch (e) {
      if (!mountedRef.current) return;
      if (e instanceof DOMException && (e.name === "AbortError" || e.name === "TimeoutError")) {
        if (timedOut || e.name === "TimeoutError") {
          setD1Test({
            status: "error",
            message: "自检等待超时（120s），首次加载本地权重较慢，请稍后重试或前往设置页查看。",
          });
        }
        return;
      }
      setD1Test({
        status: "error",
        message: e instanceof Error ? `自检失败：${e.message}` : "自检失败",
      });
    } finally {
      window.clearTimeout(timeoutId);
      if (testAbortRef.current === controller) {
        testAbortRef.current = null;
      }
    }
  };

  /* ---------------------------------------------------------------- */
  /*  Derived summary text for collapsed bar                          */
  /* ---------------------------------------------------------------- */

  const llmSummary = statusData?.step1_llm_ready
    ? `大模型已就绪${statusData.configured_providers.length > 0 ? `（${statusData.configured_providers.slice(0, 2).join(" / ")}）` : ""}`
    : "大模型 Key 待配置";

  const d1Summary = statusData?.step2_d1_ready
    ? "d1-2B 决策引擎已启用"
    : statusData?.d1_probe?.local_model_ready
      ? "本地 d1-2B 已就绪（待启用）"
      : "d1-2B 决策引擎未启用";

  const projectCount = statusData?.projects?.total_projects ?? 0;
  const projectSummary =
    projectCount > 0 ? `已有 ${projectCount} 个项目` : "尚未创建首个项目";

  const completedStepsCount =
    (statusData?.step1_llm_ready ? 1 : 0) +
    (statusData?.step2_d1_ready ? 1 : 0) +
    (statusData?.step3_has_projects ? 1 : 0);

  /* ---------------------------------------------------------------- */
  /*  Loading skeleton (first paint / StrictMode re-mount safety)     */
  /* ---------------------------------------------------------------- */

  if (!statusData && !fetchError) {
    return (
      <div className="flex items-center justify-between gap-3 rounded-[20px] border border-slate-200 bg-white px-5 py-3.5">
        <div className="flex items-center gap-2.5 text-sm text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin text-accent" />
          <span>正在检测创作环境、本地 d1-2B 引擎与项目就绪状态...</span>
        </div>
      </div>
    );
  }

  /* ---------------------------------------------------------------- */
  /*  Error fallback banner (when initial load failed)                */
  /* ---------------------------------------------------------------- */

  if (fetchError && !statusData) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-[20px] border border-amber-200 bg-amber-50/70 px-5 py-3.5">
        <div className="flex items-center gap-2.5 text-sm text-amber-800">
          <Sparkles className="h-4 w-4 shrink-0 text-amber-600" />
          <span>新手引导状态暂时无法获取：{fetchError}</span>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => fetchStatus({ isInitial: true })}
            className="inline-flex items-center gap-1.5 rounded-full border border-amber-300 bg-white px-3 py-1.5 text-xs font-medium text-amber-900 transition hover:bg-amber-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            重新检测
          </button>
          <Link
            href="/settings"
            className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-shell"
          >
            前往设置
          </Link>
        </div>
      </div>
    );
  }

  /* ---------------------------------------------------------------- */
  /*  Compact 1-Line Collapsed Status Bar                             */
  /* ---------------------------------------------------------------- */

  if (!expanded) {
    const allReady = Boolean(statusData?.all_ready);
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-[20px] border border-slate-200 bg-white px-5 py-3 transition hover:border-slate-300">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-sm">
          <span
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold",
              allReady
                ? "bg-emerald-50 text-emerald-700"
                : "bg-accent/10 text-accent"
            )}
          >
            {allReady ? (
              <CheckCircle2 className="h-3.5 w-3.5" />
            ) : (
              <Sparkles className="h-3.5 w-3.5" />
            )}
            {allReady ? "创作环境已就绪" : `环境配置 ${completedStepsCount}/3`}
          </span>

          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600 sm:text-sm">
            <span
              className={cn(
                "font-medium",
                statusData?.step1_llm_ready ? "text-ink" : "text-amber-700"
              )}
            >
              {llmSummary}
            </span>
            <span className="text-slate-300">·</span>
            <span
              className={cn(
                "font-medium",
                statusData?.step2_d1_ready ? "text-emerald-700" : "text-slate-600"
              )}
            >
              {d1Summary}
            </span>
            <span className="text-slate-300">·</span>
            <span className="text-slate-600">{projectSummary}</span>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => fetchStatus()}
            disabled={loading}
            title="刷新就绪状态"
            aria-label="刷新就绪状态"
            className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 transition hover:bg-shell disabled:opacity-50"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            <span className="sr-only">刷新</span>
          </button>
          <button
            type="button"
            onClick={handleOpenWizard}
            className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-shell px-3.5 py-1.5 text-xs font-semibold text-ink transition hover:border-accent/40 hover:text-accent"
          >
            <span>打开新手引导向导</span>
            <ChevronDown className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    );
  }

  /* ---------------------------------------------------------------- */
  /*  Expanded 3-Step Interactive Wizard                              */
  /* ---------------------------------------------------------------- */

  const steps: Array<{
    num: 1 | 2 | 3;
    title: string;
    subtitle: string;
    done: boolean;
  }> = [
    {
      num: 1,
      title: "配置大模型 Key",
      subtitle: statusData?.step1_llm_ready
        ? `已检测到 ${statusData.configured_providers.length} 个服务商`
        : "至少配置 1 个创作大模型",
      done: Boolean(statusData?.step1_llm_ready),
    },
    {
      num: 2,
      title: "启用本地 d1-2B",
      subtitle: statusData?.step2_d1_ready
        ? "本地决策拦截省钱已开启"
        : "毫秒级路由与防撞梗引擎",
      done: Boolean(statusData?.step2_d1_ready),
    },
    {
      num: 3,
      title: "选模板开第一本书",
      subtitle: statusData?.step3_has_projects
        ? `已有 ${projectCount} 个创作项目`
        : "挑选高人气开书模板",
      done: Boolean(statusData?.step3_has_projects),
    },
  ];

  const templates = statusData?.starter_templates ?? [];
  const d1Probe = statusData?.d1_probe;

  return (
    <section className="rounded-[24px] border border-slate-200 bg-white p-5 shadow-sm md:p-6">
      {/* Header row */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center gap-1.5 rounded-full bg-accent/10 px-2.5 py-0.5 text-xs font-semibold text-accent">
              <Sparkles className="h-3.5 w-3.5" />
              快速上手引导
            </span>
            <span className="text-xs font-medium text-slate-500">
              已完成 {completedStepsCount} / 3 步
            </span>
          </div>
          <h3 className="mt-2 text-lg font-semibold text-ink">
            3 分钟完成 AI 创作工坊初始化
          </h3>
          <p className="mt-1 text-sm text-slate-600">
            按顺序配置大模型密钥、开启本地 LiquidAI/d1-2B 决策引擎，然后选用模板直接开书。
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => fetchStatus()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:bg-shell disabled:opacity-50"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            刷新检测
          </button>
          <button
            type="button"
            onClick={handleCollapse}
            className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:bg-shell hover:text-ink"
          >
            收起引导
            <ChevronUp className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Stepper Bar */}
      <div className="mt-5 grid gap-2.5 md:grid-cols-3">
        {steps.map((s) => {
          const isActive = activeStep === s.num;
          return (
            <button
              key={s.num}
              type="button"
              onClick={() => setActiveStep(s.num)}
              className={cn(
                "flex items-start gap-3 rounded-[18px] border p-3.5 text-left transition",
                isActive
                  ? "border-accent bg-accent/5 ring-1 ring-accent/20"
                  : "border-slate-200 bg-shell/40 hover:border-slate-300 hover:bg-shell"
              )}
            >
              <span
                className={cn(
                  "mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold",
                  s.done
                    ? "bg-emerald-500 text-white"
                    : isActive
                      ? "bg-accent text-white"
                      : "bg-slate-200 text-slate-600"
                )}
              >
                {s.done ? <CheckCircle2 className="h-4 w-4" /> : s.num}
              </span>
              <div className="min-w-0">
                <p className="text-sm font-semibold text-ink">
                  {s.num}. {s.title}
                </p>
                <p className="mt-0.5 truncate text-xs text-slate-500">
                  {s.subtitle}
                </p>
              </div>
            </button>
          );
        })}
      </div>

      {/* Step Content Body */}
      <div className="mt-5 rounded-[20px] border border-slate-100 bg-shell/60 p-4 md:p-5">
        {/* ======================== STEP 1 ======================== */}
        {activeStep === 1 && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Key className="h-4 w-4 text-accent" />
                <h4 className="text-sm font-semibold text-ink">
                  步骤 1：配置至少一个大模型 API Key
                </h4>
              </div>
              <Link
                href="/settings"
                className="inline-flex items-center gap-1 text-xs font-semibold text-accent hover:underline"
              >
                前往完整系统设置
                <ExternalLink className="h-3 w-3" />
              </Link>
            </div>

            {statusData?.configured_providers &&
            statusData.configured_providers.length > 0 ? (
              <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-emerald-200 bg-emerald-50/70 px-3.5 py-2.5 text-xs text-emerald-800">
                <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                <span className="font-medium">已检测到可用模型服务商：</span>
                {statusData.configured_providers.map((p) => (
                  <span
                    key={p}
                    className="rounded-full bg-white px-2.5 py-0.5 font-semibold text-emerald-700 ring-1 ring-emerald-200"
                  >
                    {p}
                  </span>
                ))}
              </div>
            ) : (
              <p className="text-xs leading-5 text-slate-600">
                未检测到已配置的大模型 Key。你可以在下方快速粘贴一个常用服务商的密钥（保存在浏览器本地{" "}
                <code className="rounded bg-white px-1.5 py-0.5 text-[11px] text-slate-700">
                  localStorage
                </code>
                ，通过请求头安全传递给后端）。
              </p>
            )}

            {/* Provider selector pills */}
            <div className="flex flex-wrap gap-2">
              {QUICK_PROVIDERS.map((provider) => {
                const active = provider.id === selectedProvider.id;
                return (
                  <button
                    key={provider.id}
                    type="button"
                    onClick={() => setSelectedProviderId(provider.id)}
                    className={cn(
                      "rounded-full border px-3 py-1.5 text-xs font-medium transition",
                      active
                        ? "border-ink bg-ink text-white"
                        : "border-slate-200 bg-white text-slate-700 hover:border-slate-300"
                    )}
                  >
                    {provider.label}
                  </button>
                );
              })}
            </div>

            {/* Key input row */}
            <div className="flex flex-col gap-2.5 sm:flex-row">
              <div className="relative flex-1">
                <input
                  type={showKey ? "text" : "password"}
                  value={apiKeyInput}
                  onChange={(e) => setApiKeyInput(e.target.value)}
                  placeholder={`粘贴 ${selectedProvider.label} Key (${selectedProvider.placeholder})`}
                  className="w-full rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 pr-16 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                />
                <button
                  type="button"
                  onClick={() => setShowKey((prev) => !prev)}
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 rounded px-2 py-1 text-xs text-slate-400 hover:text-slate-600"
                >
                  {showKey ? "隐藏" : "显示"}
                </button>
              </div>
              <button
                type="button"
                onClick={handleSaveQuickKey}
                disabled={keySaveFeedback.type === "saving" || !apiKeyInput.trim()}
                className="inline-flex shrink-0 items-center justify-center gap-1.5 rounded-xl bg-accent px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-accent/90 disabled:opacity-50"
              >
                {keySaveFeedback.type === "saving" ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Key className="h-4 w-4" />
                )}
                保存并检测
              </button>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
              <span>
                环境变量键名：<code className="font-mono text-slate-700">{selectedProvider.envKey}</code> ·{" "}
                {selectedProvider.hint}
              </span>
              <button
                type="button"
                onClick={() => setActiveStep(2)}
                className="inline-flex items-center gap-1 font-semibold text-ink hover:text-accent"
              >
                下一步：启用本地 d1-2B
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>

            {keySaveFeedback.text && (
              <p
                className={cn(
                  "text-xs font-medium",
                  keySaveFeedback.type === "ok"
                    ? "text-emerald-700"
                    : keySaveFeedback.type === "error"
                      ? "text-rose-600"
                      : "text-slate-600"
                )}
              >
                {keySaveFeedback.text}
              </p>
            )}
          </div>
        )}

        {/* ======================== STEP 2 ======================== */}
        {activeStep === 2 && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Cpu className="h-4 w-4 text-accent" />
                <h4 className="text-sm font-semibold text-ink">
                  步骤 2：启用本地 LiquidAI/d1-2B 决策引擎
                </h4>
              </div>
              <Link
                href="/settings"
                className="inline-flex items-center gap-1 text-xs font-semibold text-accent hover:underline"
              >
                高级决策引擎配置
                <ExternalLink className="h-3 w-3" />
              </Link>
            </div>

            {/* Hardware probe summary card */}
            <div className="rounded-2xl border border-slate-200 bg-white p-4">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="font-semibold text-ink">本机硬件与权重探测</span>
                {d1Probe?.device_label && (
                  <span className="rounded-full bg-shell px-2.5 py-0.5 font-medium text-slate-700">
                    {d1Probe.device_label}
                  </span>
                )}
                {typeof d1Probe?.ram_gb === "number" && (
                  <span className="rounded-full bg-shell px-2.5 py-0.5 font-medium text-slate-700">
                    内存 {d1Probe.ram_gb} GB
                  </span>
                )}
                <span
                  className={cn(
                    "rounded-full px-2.5 py-0.5 font-semibold",
                    d1Probe?.local_model_ready
                      ? "bg-emerald-50 text-emerald-700"
                      : "bg-amber-50 text-amber-700"
                  )}
                >
                  {d1Probe?.local_model_ready
                    ? "本地权重已就绪"
                    : "本地权重未缓存（首次运行自动拉取）"}
                </span>
                {statusData?.d1_enabled && (
                  <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 font-semibold text-emerald-800">
                    当前已启用
                  </span>
                )}
              </div>

              <p className="mt-2.5 text-xs leading-5 text-slate-600">
                模型：<code className="font-mono text-ink">{d1Probe?.model || "LiquidAI/d1-2B"}</code> · 推荐后端：
                <code className="ml-1 font-mono text-ink">{d1Probe?.recommended_backend || "local_d1"}</code>
                。启用后，防撞梗判定、审稿预路由与状态核对将优先走本地毫秒级推理，显著节省大模型 Token 费用。
              </p>

              <div className="mt-3.5 flex flex-wrap items-center gap-2.5">
                <button
                  type="button"
                  onClick={handleEnableLocalD1}
                  disabled={d1Enabling}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-ink px-4 py-2 text-xs font-semibold text-white transition hover:bg-ink/90 disabled:opacity-50"
                >
                  {d1Enabling ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Zap className="h-3.5 w-3.5 text-emerald-400" />
                  )}
                  {statusData?.d1_enabled ? "重新应用本地 d1-2B 配置" : "一键启用本地 d1-2B"}
                </button>

                <button
                  type="button"
                  onClick={handleRunD1SelfTest}
                  disabled={d1Test.status === "running"}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-4 py-2 text-xs font-semibold text-ink transition hover:bg-shell disabled:opacity-50"
                >
                  {d1Test.status === "running" ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
                  ) : (
                    <ShieldCheck className="h-3.5 w-3.5 text-accent" />
                  )}
                  运行 4 题快速自检
                </button>
              </div>

              {d1EnableFeedback.text && (
                <p
                  className={cn(
                    "mt-3 text-xs font-medium",
                    d1EnableFeedback.type === "ok" ? "text-emerald-700" : "text-rose-600"
                  )}
                >
                  {d1EnableFeedback.text}
                </p>
              )}

              {d1Test.status !== "idle" && (
                <div
                  className={cn(
                    "mt-3 rounded-xl border px-3.5 py-2.5 text-xs",
                    d1Test.status === "ok"
                      ? "border-emerald-200 bg-emerald-50/70 text-emerald-800"
                      : d1Test.status === "warning"
                        ? "border-amber-200 bg-amber-50/70 text-amber-800"
                        : d1Test.status === "error"
                          ? "border-rose-200 bg-rose-50/70 text-rose-700"
                          : "border-slate-200 bg-slate-50 text-slate-600"
                  )}
                >
                  <div className="flex flex-wrap items-center gap-2 font-semibold">
                    {d1Test.status === "running" && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                    {d1Test.status === "ok" && <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />}
                    {d1Test.status === "error" && <XCircle className="h-3.5 w-3.5 text-rose-600" />}
                    <span>
                      {d1Test.status === "running"
                        ? "自检进行中..."
                        : typeof d1Test.passed === "number" && typeof d1Test.total === "number"
                          ? `自检结果：通过 ${d1Test.passed} / ${d1Test.total} 题`
                          : "自检结果"}
                    </span>
                    {typeof d1Test.avgLatencyMs === "number" && (
                      <span className="rounded-full bg-white px-2 py-0.5 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                        平均耗时 {d1Test.avgLatencyMs} ms
                      </span>
                    )}
                  </div>
                  {d1Test.message && (
                    <p className="mt-1 leading-5 opacity-90">{d1Test.message}</p>
                  )}
                </div>
              )}
            </div>

            <div className="flex items-center justify-between text-xs">
              <button
                type="button"
                onClick={() => setActiveStep(1)}
                className="font-medium text-slate-500 hover:text-ink"
              >
                ← 返回步骤 1
              </button>
              <button
                type="button"
                onClick={() => setActiveStep(3)}
                className="inline-flex items-center gap-1 font-semibold text-ink hover:text-accent"
              >
                下一步：选模板开第一本书
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        )}

        {/* ======================== STEP 3 ======================== */}
        {activeStep === 3 && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Wand2 className="h-4 w-4 text-accent" />
                <h4 className="text-sm font-semibold text-ink">
                  步骤 3：挑选精选模板，开启你的第一部作品
                </h4>
              </div>
              <Link
                href="/create"
                className="inline-flex items-center gap-1 text-xs font-semibold text-accent hover:underline"
              >
                自由定制全部参数
                <ArrowRight className="h-3 w-3" />
              </Link>
            </div>

            {templates.length > 0 ? (
              <div className="grid gap-3 md:grid-cols-3">
                {templates.map((tpl) => (
                  <div
                    key={tpl.id}
                    className="flex flex-col justify-between rounded-[20px] border border-slate-200 bg-white p-4 transition hover:border-accent/40"
                  >
                    <div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded-full bg-accent/10 px-2.5 py-0.5 text-[11px] font-semibold text-accent">
                          {tpl.genre}
                        </span>
                        <span className="rounded-full bg-shell px-2.5 py-0.5 text-[11px] font-medium text-slate-600">
                          {tpl.tag}
                        </span>
                      </div>
                      <h5 className="mt-3 text-base font-semibold text-ink">
                        {tpl.title}
                      </h5>
                      <p className="mt-1.5 text-xs leading-5 text-slate-600">
                        {tpl.theme}
                      </p>
                      <p className="mt-2 text-[11px] text-slate-400">
                        目标规模：{(tpl.target_words / 10000).toFixed(0)} 万字 · 文风 {tpl.style}
                      </p>
                    </div>

                    <Link
                      href={buildCreateHref(tpl)}
                      className="mt-4 inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-ink px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-accent"
                    >
                      <BookOpenText className="h-3.5 w-3.5" />
                      用此模板创建小说
                    </Link>
                  </div>
                ))}
              </div>
            ) : (
              <div className="rounded-2xl border border-slate-200 bg-white p-4 text-sm text-slate-600">
                暂无预置模板，你可以直接前往{" "}
                <Link href="/create" className="font-semibold text-accent hover:underline">
                  新建创作页面
                </Link>{" "}
                创建小说、视频或 PPT 项目。
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs">
              <button
                type="button"
                onClick={() => setActiveStep(2)}
                className="font-medium text-slate-500 hover:text-ink"
              >
                ← 返回步骤 2
              </button>
              <button
                type="button"
                onClick={handleCollapse}
                className="inline-flex items-center gap-1.5 rounded-full bg-emerald-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-emerald-700"
              >
                <CheckCircle2 className="h-3.5 w-3.5" />
                完成并收起引导
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
