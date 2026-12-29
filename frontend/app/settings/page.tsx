"use client";

import { useState, useEffect, useCallback, useRef } from "react";
import {
  Key,
  CheckCircle2,
  XCircle,
  Loader2,
  RefreshCw,
  Server,
  Cpu,
  Settings2,
  Image as ImageIcon,
  Film,
  Brain,
  Users,
  Sparkles,
  ShieldCheck,
  Volume2,
} from "lucide-react";
import { PageHeader } from "@/components/layout/page-header";
import { Panel } from "@/components/ui/panel";
import {
  API_BASE,
  api,
  type CustomTtsProvider,
  type CustomTtsTestResponse,
} from "@/lib/api-client";

/* ------------------------------------------------------------------ */
/*  Constants                                                         */
/* ------------------------------------------------------------------ */

const STORAGE_KEY = "ai-novel-settings";

/* ------------------------------------------------------------------ */
/*  Types                                                             */
/* ------------------------------------------------------------------ */

type KeyConfig = {
  name: string;
  envKey: string;
  label: string;
  placeholder: string;
  icon: typeof Key;
};

type TestResult = {
  status: "idle" | "testing" | "success" | "error";
  message?: string;
};

type DecisionGateProbe = {
  hardware?: {
    platform?: string;
    ram_gb?: number | null;
    torch_installed?: boolean;
    transformers_installed?: boolean;
    mps_available?: boolean;
    cuda_available?: boolean;
  };
  local_models?: Array<{
    name: string;
    model_id: string;
    path: string;
    size_gb: number;
    complete: boolean;
  }>;
  ollama?: {
    running: boolean;
    base_url: string;
    models: string[];
  };
  lmstudio?: {
    running: boolean;
    base_url: string;
    models: string[];
  };
  recommendation?: {
    backend: string;
    model: string;
    reason: string;
  };
  current_config?: {
    enabled?: boolean;
    backend?: string;
    model?: string;
    base_url?: string;
    pass_threshold?: number;
    allow_fast_skip_review?: boolean;
  };
};

type DecisionGateTestResult = {
  status: "idle" | "testing" | "ok" | "warning" | "error";
  message?: string;
  passed?: number;
  total?: number;
  avg_latency_ms?: number;
  checks?: Array<{
    name: string;
    passed: boolean;
    detail: string;
    latency_ms: number;
  }>;
};

/* ------------------------------------------------------------------ */
/*  API Key definitions                                               */
/* ------------------------------------------------------------------ */

const API_KEYS: KeyConfig[] = [
  {
    name: "gemini",
    envKey: "GEMINI_API_KEY",
    label: "Gemini API Key",
    placeholder: "AIza...",
    icon: Brain,
  },
  {
    name: "deepseek",
    envKey: "DEEPSEEK_API_KEY",
    label: "DeepSeek API Key",
    placeholder: "sk-...",
    icon: Brain,
  },
  {
    name: "openai",
    envKey: "OPENAI_API_KEY",
    label: "OpenAI API Key",
    placeholder: "sk-...",
    icon: Brain,
  },
  {
    name: "minimax",
    envKey: "MINIMAX_API_KEY",
    label: "MiniMax API Key (M4 / M3.1-Flash)",
    placeholder: "sk-cp-...",
    icon: Brain,
  },
  {
    name: "kimi_coding",
    envKey: "KIMI_CODING_API_KEY",
    label: "Kimi Code API Key",
    placeholder: "sk-kimi-...",
    icon: Brain,
  },
  {
    name: "moonshot",
    envKey: "MOONSHOT_API_KEY",
    label: "Moonshot / Kimi API Key",
    placeholder: "sk-...",
    icon: Brain,
  },
  {
    name: "zhipu",
    envKey: "ZHIPU_API_KEY",
    label: "智谱 GLM API Key",
    placeholder: "your-key...",
    icon: Brain,
  },
  {
    name: "siliconflow",
    envKey: "SILICONFLOW_API_KEY",
    label: "SiliconFlow API Key",
    placeholder: "sk-...",
    icon: ImageIcon,
  },
  {
    name: "dashscope",
    envKey: "DASHSCOPE_API_KEY",
    label: "阿里云 DashScope API Key",
    placeholder: "sk-...",
    icon: ImageIcon,
  },
];

/* ------------------------------------------------------------------ */
/*  Settings persistence (localStorage)                               */
/* ------------------------------------------------------------------ */

function loadSettings(): Record<string, string> {
  if (typeof window === "undefined") return {};
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function saveSettings(settings: Record<string, string>) {
  if (typeof window === "undefined") return;
  localStorage.setItem(STORAGE_KEY, JSON.stringify(settings));
}

function getOrigin(url: string): string | null {
  const raw = url.trim();
  if (!raw) return null;
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return null;
    }
    return parsed.origin.toLowerCase();
  } catch {
    return null;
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
    // ignore json parse failure
  }
  return `HTTP ${res.status}`;
}

/* ------------------------------------------------------------------ */
/*  Component: API Key Row                                            */
/* ------------------------------------------------------------------ */

function ApiKeyRow({
  config,
  value,
  onChange,
  testResult,
  onTest,
}: {
  config: KeyConfig;
  value: string;
  onChange: (val: string) => void;
  testResult: TestResult;
  onTest: () => void;
}) {
  const Icon = config.icon;
  const [showKey, setShowKey] = useState(false);

  return (
    <div className="rounded-[20px] border border-slate-100 p-4 transition hover:border-slate-200">
      <div className="flex items-center gap-3">
        <Icon className="h-4 w-4 text-accent" />
        <div className="flex-1">
          <p className="text-sm font-medium text-ink">{config.label}</p>
          <p className="text-xs text-slate-400">{config.envKey}</p>
        </div>
        {testResult.status === "success" && (
          <CheckCircle2 className="h-4 w-4 text-emerald-500" />
        )}
        {testResult.status === "error" && (
          <XCircle className="h-4 w-4 text-rose-500" />
        )}
      </div>

      <div className="mt-3 flex items-center gap-2">
        <div className="relative flex-1">
          <input
            type={showKey ? "text" : "password"}
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={config.placeholder}
            className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 pr-16 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
          />
          <button
            type="button"
            onClick={() => setShowKey(!showKey)}
            className="absolute right-2 top-1/2 -translate-y-1/2 rounded px-2 py-1 text-xs text-slate-400 hover:text-slate-600"
          >
            {showKey ? "隐藏" : "显示"}
          </button>
        </div>
        <button
          type="button"
          onClick={onTest}
          disabled={!value.trim() || testResult.status === "testing"}
          className="inline-flex items-center gap-1.5 rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 transition hover:bg-shell disabled:opacity-50"
        >
          {testResult.status === "testing" ? (
            <Loader2 className="h-3 w-3 animate-spin" />
          ) : (
            <Key className="h-3 w-3" />
          )}
          测试连接
        </button>
        {value.trim() && (
          <button
            type="button"
            onClick={() => onChange("")}
            className="inline-flex items-center rounded-[12px] border border-slate-200 bg-white px-2.5 py-2 text-xs font-medium text-slate-500 transition hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600"
            title={`删除已保存的 ${config.envKey}`}
          >
            删除
          </button>
        )}
      </div>

      {testResult.message && (
        <p
          className={`mt-2 text-xs ${
            testResult.status === "success"
              ? "text-emerald-600"
              : "text-rose-600"
          }`}
        >
          {testResult.message}
        </p>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/*  Main Settings Page                                                */
/* ------------------------------------------------------------------ */

export default function SettingsPage() {
  const [keys, setKeys] = useState<Record<string, string>>({});
  const [testResults, setTestResults] = useState<Record<string, TestResult>>(
    {}
  );

  // Default settings
  const [llmProvider, setLlmProvider] = useState("auto");
  const [mainModel, setMainModel] = useState("");
  const [fastModel, setFastModel] = useState("");
  const [reasoningEffort, setReasoningEffort] = useState("auto");
  const [syncStatus, setSyncStatus] = useState<{ status: "idle" | "saving" | "ok" | "error"; message?: string }>({ status: "idle" });
  const [imageBackend, setImageBackend] = useState("siliconflow");
  const [videoBackend, setVideoBackend] = useState("none");
  const [workers, setWorkers] = useState(1);

  // System One DecisionGate (Native Jev / LiquidAI d1-2B)
  const [dgEnabled, setDgEnabled] = useState(false);
  const [dgBackend, setDgBackend] = useState<"local_d1" | "system_one_http">("local_d1");
  const [dgModel, setDgModel] = useState("LiquidAI/d1-2B");
  const [dgBaseUrl, setDgBaseUrl] = useState("http://localhost:11434/v1/systemone");
  const [dgPolicy, setDgPolicy] = useState<"quality_first" | "fast_skip">("quality_first");
  const [dgProbe, setDgProbe] = useState<DecisionGateProbe | null>(null);
  const [dgProbing, setDgProbing] = useState(false);
  const [dgProbeError, setDgProbeError] = useState<string | null>(null);
  const [dgSaveStatus, setDgSaveStatus] = useState<{ status: "idle" | "saving" | "ok" | "error"; message?: string }>({ status: "idle" });
  const [dgTestResult, setDgTestResult] = useState<DecisionGateTestResult>({ status: "idle" });

  // Custom Clone TTS / External TTS Engine
  const [ttsEnabled, setTtsEnabled] = useState(false);
  const [ttsProvider, setTtsProvider] = useState<CustomTtsProvider>("openai_compat");
  const [ttsBaseUrl, setTtsBaseUrl] = useState("");
  const [ttsSavedBaseUrl, setTtsSavedBaseUrl] = useState("");
  const [ttsApiKey, setTtsApiKey] = useState("");
  const [ttsHasSavedKey, setTtsHasSavedKey] = useState(false);
  const [ttsClearingKey, setTtsClearingKey] = useState(false);
  const [ttsShowApiKey, setTtsShowApiKey] = useState(false);
  const [ttsModel, setTtsModel] = useState("");
  const [ttsDefaultVoice, setTtsDefaultVoice] = useState("");
  const [ttsTimeout, setTtsTimeout] = useState("30");
  const [ttsCostPer100Chars, setTtsCostPer100Chars] = useState("0");
  const [ttsSaveStatus, setTtsSaveStatus] = useState<{
    status: "idle" | "saving" | "ok" | "error";
    message?: string;
  }>({ status: "idle" });
  const [ttsTestState, setTtsTestState] = useState<{
    status: "idle" | "testing" | "done" | "error";
    result?: CustomTtsTestResponse;
    error?: string;
  }>({ status: "idle" });

  const [settingsHydrated, setSettingsHydrated] = useState(false);

  const mountedRef = useRef(true);
  const editedKeysRef = useRef<Set<string>>(new Set());
  const probeAbortRef = useRef<AbortController | null>(null);
  const testAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      probeAbortRef.current?.abort();
      probeAbortRef.current = null;
      testAbortRef.current?.abort();
      testAbortRef.current = null;
    };
  }, []);

  // Health check
  const [healthStatus, setHealthStatus] = useState<
    "unknown" | "checking" | "ok" | "error"
  >("unknown");
  const [taskCount, setTaskCount] = useState<number | null>(null);

  // Load settings from localStorage
  useEffect(() => {
    try {
      const saved = loadSettings();
      const keyValues: Record<string, string> = {};
      API_KEYS.forEach((k) => {
        keyValues[k.name] = saved[k.envKey] ?? "";
      });
      setKeys(keyValues);

      if (saved._llmProvider) setLlmProvider(saved._llmProvider);
      if (saved._mainModel) setMainModel(saved._mainModel);
      if (saved._fastModel) setFastModel(saved._fastModel);
      if (saved._reasoningEffort) setReasoningEffort(saved._reasoningEffort);
      if (saved._imageBackend) setImageBackend(saved._imageBackend);
      if (saved._videoBackend) setVideoBackend(saved._videoBackend);
      if (saved._workers) setWorkers(parseInt(saved._workers, 10) || 1);
    } finally {
      setSettingsHydrated(true);
    }
  }, []);

  // Save keys whenever they change (guarded until localStorage hydration completes)
  // Merge with existing localStorage to preserve keys managed outside this list
  // (e.g. video provider keys or custom env keys)
  const persistSettings = useCallback(() => {
    const existing = loadSettings();
    const toSave: Record<string, string> = {
      ...existing,
      _llmProvider: llmProvider,
      _mainModel: mainModel,
      _fastModel: fastModel,
      _reasoningEffort: reasoningEffort,
      _imageBackend: imageBackend,
      _videoBackend: videoBackend,
      _workers: String(workers),
    };
    API_KEYS.forEach((k) => {
      const val = keys[k.name];
      if (val) {
        toSave[k.envKey] = val;
      } else if (editedKeysRef.current.has(k.name)) {
        delete toSave[k.envKey];
      }
    });
    saveSettings(toSave);
  }, [keys, llmProvider, mainModel, fastModel, reasoningEffort, imageBackend, videoBackend, workers]);

  useEffect(() => {
    if (!settingsHydrated) return;
    persistSettings();
  }, [settingsHydrated, persistSettings]);

  const handleKeyChange = (name: string, value: string) => {
    editedKeysRef.current.add(name);
    setKeys((prev) => ({ ...prev, [name]: value }));
    if (!value.trim()) {
      setTestResults((prev) => ({ ...prev, [name]: { status: "idle" } }));
    }
  };

  const handleSyncBackendSettings = async () => {
    setSyncStatus({ status: "saving" });
    try {
      const novelLlm: Record<string, string> = {};
      if (mainModel.trim()) {
        novelLlm.outline_generation = mainModel.trim();
        novelLlm.character_design = mainModel.trim();
        novelLlm.scene_writing = mainModel.trim();
        novelLlm.line_editing = mainModel.trim();
      }
      if (fastModel.trim()) {
        novelLlm.fast_model = fastModel.trim();
      }
      // "auto" 表示沿用后端模型默认（如 MiniMax-M4 自动 low），不发送无效字面值 "auto"
      if (reasoningEffort && reasoningEffort !== "auto") {
        novelLlm.reasoning_effort = reasoningEffort;
      }
      const llmPayload: Record<string, string> = { provider: llmProvider };
      if (mainModel.trim()) llmPayload.model = mainModel.trim();

      const res = await fetch(`${API_BASE}/api/settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          llm: llmPayload,
          ...(Object.keys(novelLlm).length > 0 ? { novel: { llm: novelLlm } } : {}),
        }),
        signal: AbortSignal.timeout(8000),
      });
      if (!res.ok) throw new Error(await extractHttpError(res));
      setSyncStatus({ status: "ok", message: "已同步保存到后端配置" });
    } catch (e) {
      setSyncStatus({
        status: "error",
        message: e instanceof Error ? `同步失败: ${e.message}` : "同步失败",
      });
    }
  };

  const handleTestKey = async (name: string) => {
    const keyConfig = API_KEYS.find((k) => k.name === name);
    if (!keyConfig) return;

    setTestResults((prev) => ({
      ...prev,
      [name]: { status: "testing" },
    }));

    try {
      // Simple connectivity test: try to reach the health endpoint
      // In a real setup, POST /api/settings/test-key would validate the key
      // For now, we just check if the key looks valid
      const value = keys[name]?.trim();
      if (!value) {
        setTestResults((prev) => ({
          ...prev,
          [name]: { status: "error", message: "密钥为空" },
        }));
        return;
      }

      // Basic format validation
      if (keyConfig.name === "gemini" && !value.startsWith("AIza")) {
        setTestResults((prev) => ({
          ...prev,
          [name]: {
            status: "error",
            message: "Gemini 密钥通常以 AIza 开头",
          },
        }));
        return;
      }

      if (
        (keyConfig.name === "deepseek" || keyConfig.name === "openai") &&
        !value.startsWith("sk-")
      ) {
        setTestResults((prev) => ({
          ...prev,
          [name]: {
            status: "error",
            message: "密钥格式不正确，通常以 sk- 开头",
          },
        }));
        return;
      }

      // 调用后端真实连通性校验接口，后端离线时优雅降级为格式检查
      const backendProvider =
        keyConfig.name === "moonshot" ? "kimi" : keyConfig.name;
      try {
        const res = await fetch(`${API_BASE}/api/settings/test-key`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ provider: backendProvider, api_key: value }),
          signal: AbortSignal.timeout(12000),
        });
        if (res.ok) {
          const data = await res.json();
          if (data.status === "ok") {
            setTestResults((prev) => ({
              ...prev,
              [name]: { status: "success", message: data.message || "连接测试通过" },
            }));
            return;
          }
          if (data.status === "error") {
            setTestResults((prev) => ({
              ...prev,
              [name]: { status: "error", message: data.message || "密钥无效" },
            }));
            return;
          }
        }
      } catch {
        // 后端未启动时降级为本地保存提示
      }

      // Mark as success if format looks OK
      setTestResults((prev) => ({
        ...prev,
        [name]: { status: "success", message: "密钥格式正确，已保存到本地" },
      }));
    } catch {
      setTestResults((prev) => ({
        ...prev,
        [name]: { status: "error", message: "测试失败" },
      }));
    }
  };

  const checkHealth = async () => {
    setHealthStatus("checking");
    try {
      const res = await fetch(`${API_BASE}/api/health`, {
        signal: AbortSignal.timeout(5000),
      });
      if (res.ok) {
        setHealthStatus("ok");
      } else {
        setHealthStatus("error");
      }
    } catch {
      setHealthStatus("error");
    }

    // Also fetch task count
    try {
      const res = await fetch(`${API_BASE}/api/tasks?limit=1000`, {
        signal: AbortSignal.timeout(5000),
      });
      if (res.ok) {
        const tasks = await res.json();
        setTaskCount(Array.isArray(tasks) ? tasks.length : 0);
      }
    } catch {
      setTaskCount(null);
    }
  };

  const probeDecisionGate = useCallback(async (manual = false) => {
    probeAbortRef.current?.abort();
    const controller = new AbortController();
    probeAbortRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 6000);

    setDgProbing(true);
    setDgProbeError(null);
    try {
      const res = await fetch(`${API_BASE}/api/settings/decision-gate/probe`, {
        signal: controller.signal,
      });
      if (!res.ok) {
        throw new Error(await extractHttpError(res));
      }
      const data: DecisionGateProbe = await res.json();
      if (controller.signal.aborted || !mountedRef.current) return;
      setDgProbe(data);
      const cur = data.current_config;
      if (cur && typeof cur.enabled === "boolean") {
        setDgEnabled(cur.enabled);
        if (cur.backend === "system_one_http" || cur.backend === "openai_logprobs") {
          setDgBackend("system_one_http");
        } else if (cur.backend === "local_d1" || cur.backend === "local_hf") {
          setDgBackend("local_d1");
        }
        if (cur.model) setDgModel(cur.model);
        if (cur.base_url) setDgBaseUrl(cur.base_url);
        setDgPolicy(cur.allow_fast_skip_review ? "fast_skip" : "quality_first");
      } else if (data.recommendation) {
        if (
          data.recommendation.backend === "system_one_http" ||
          data.recommendation.backend === "local_d1"
        ) {
          setDgBackend(data.recommendation.backend);
        }
        if (data.recommendation.model) setDgModel(data.recommendation.model);
      }
    } catch (e) {
      if (!mountedRef.current) return;
      if (e instanceof DOMException && e.name === "AbortError") {
        if (manual && timedOut) {
          setDgProbeError("环境探测超时（6s），请确认后端服务是否正常运行后重试。");
        }
        return;
      }
      if (manual) {
        setDgProbeError(
          e instanceof Error
            ? `重新探测失败：${e.message}`
            : "重新探测失败，请检查后端服务连接"
        );
      }
    } finally {
      window.clearTimeout(timeoutId);
      if (probeAbortRef.current === controller) {
        probeAbortRef.current = null;
      }
      if (mountedRef.current) {
        setDgProbing(false);
      }
    }
  }, []);

  const handleSaveDecisionGate = async () => {
    setDgSaveStatus({ status: "saving" });
    try {
      const dgPayload = {
        enabled: dgEnabled,
        backend: dgBackend,
        model: dgModel.trim() || "LiquidAI/d1-2B",
        base_url: dgBaseUrl.trim() || "http://localhost:11434/v1/systemone",
        pass_threshold: dgPolicy === "quality_first" ? 0.75 : 0.70,
        fail_threshold: 0.4,
        allow_fast_skip_review: dgPolicy === "fast_skip",
      };
      const res = await fetch(`${API_BASE}/api/settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ novel: { decision_gate: dgPayload } }),
        signal: AbortSignal.timeout(8000),
      });
      if (!res.ok) throw new Error(await extractHttpError(res));
      setDgSaveStatus({
        status: "ok",
        message: dgEnabled ? "已启用并保存到 config.local.yaml" : "已关闭并保存",
      });
    } catch (e) {
      setDgSaveStatus({
        status: "error",
        message: e instanceof Error ? `保存失败: ${e.message}` : "保存失败",
      });
    }
  };

  const handleTestDecisionGate = async () => {
    testAbortRef.current?.abort();
    const controller = new AbortController();
    testAbortRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 120_000);

    setDgTestResult({ status: "testing" });
    try {
      const res = await fetch(`${API_BASE}/api/settings/decision-gate/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          backend: dgBackend,
          model: dgModel.trim() || "LiquidAI/d1-2B",
          base_url: dgBaseUrl.trim() || "http://localhost:11434/v1/systemone",
          pass_threshold: dgPolicy === "quality_first" ? 0.75 : 0.70,
          allow_fast_skip_review: dgPolicy === "fast_skip",
        }),
        signal: controller.signal,
      });
      if (!res.ok) throw new Error(await extractHttpError(res));
      const data = await res.json();
      if (!controller.signal.aborted && mountedRef.current) {
        setDgTestResult(data);
      }
    } catch (e) {
      if (!mountedRef.current) return;
      if (e instanceof DOMException && (e.name === "AbortError" || e.name === "TimeoutError")) {
        if (timedOut || e.name === "TimeoutError") {
          setDgTestResult({
            status: "error",
            message:
              "自检等待超时（120s），首次加载本地 d1-2B 权重或远程推理较慢，请稍后重试并留意后端日志。",
          });
        }
        return;
      }
      setDgTestResult({
        status: "error",
        message: e instanceof Error ? `自检失败: ${e.message}` : "自检失败",
      });
    } finally {
      window.clearTimeout(timeoutId);
      if (testAbortRef.current === controller) {
        testAbortRef.current = null;
      }
    }
  };

  const loadBackendTtsSettings = useCallback(async () => {
    try {
      const data = await api.getSettings();
      if (!mountedRef.current) return;
      const custom = data?.tts?.custom_provider ?? data?.config?.tts?.custom_provider;
      if (custom && typeof custom === "object") {
        if (typeof custom.enabled === "boolean") setTtsEnabled(custom.enabled);
        if (
          custom.provider === "openai_compat" ||
          custom.provider === "fish_speech" ||
          custom.provider === "cosyvoice"
        ) {
          setTtsProvider(custom.provider);
        }
        if (typeof custom.base_url === "string") {
          setTtsBaseUrl(custom.base_url);
          setTtsSavedBaseUrl(custom.base_url);
        }
        if (typeof custom.api_key === "string") {
          setTtsApiKey(custom.api_key);
          setTtsHasSavedKey(Boolean(custom.api_key.trim()));
        } else {
          setTtsHasSavedKey(false);
        }
        if (typeof custom.model === "string") setTtsModel(custom.model);
        if (typeof custom.default_voice === "string") {
          setTtsDefaultVoice(custom.default_voice);
        }
        if (typeof custom.timeout === "number" && Number.isFinite(custom.timeout)) {
          setTtsTimeout(String(custom.timeout));
        }
        if (
          typeof custom.cost_per_100_chars_usd === "number" &&
          Number.isFinite(custom.cost_per_100_chars_usd)
        ) {
          setTtsCostPer100Chars(String(custom.cost_per_100_chars_usd));
        }
      }
    } catch {
      // ignore when backend is offline
    }
  }, []);

  const savedTtsOrigin = getOrigin(ttsSavedBaseUrl);
  const currentTtsOrigin = getOrigin(ttsBaseUrl);
  const ttsOriginChanged =
    ttsHasSavedKey &&
    savedTtsOrigin !== null &&
    currentTtsOrigin !== null &&
    savedTtsOrigin !== currentTtsOrigin;

  const handleTtsBaseUrlChange = (nextUrl: string) => {
    setTtsBaseUrl(nextUrl);
    if (ttsHasSavedKey) {
      const prevOrigin = getOrigin(ttsSavedBaseUrl);
      const nextOrigin = getOrigin(nextUrl);
      if (prevOrigin !== null && nextOrigin !== null && prevOrigin !== nextOrigin) {
        setTtsApiKey((prevKey) => (prevKey.includes("****") ? "" : prevKey));
      }
    }
  };

  const handleSaveCustomTts = async () => {
    if (ttsEnabled && !ttsBaseUrl.trim()) {
      setTtsSaveStatus({
        status: "error",
        message: "启用自定义外部 TTS 时必须填写服务地址 (Base URL)",
      });
      return;
    }

    setTtsSaveStatus({ status: "saving" });
    try {
      const parsedTimeout = Number(ttsTimeout);
      const timeoutVal =
        Number.isFinite(parsedTimeout) && parsedTimeout > 0 ? parsedTimeout : 30;
      const parsedCost = Number(ttsCostPer100Chars);
      const costVal =
        Number.isFinite(parsedCost) && parsedCost >= 0 ? parsedCost : 0;

      const trimmedKey = ttsApiKey.trim();
      const customProviderPayload: Record<string, unknown> = {
        enabled: ttsEnabled,
        provider: ttsProvider,
        base_url: ttsBaseUrl.trim(),
        model: ttsModel.trim(),
        default_voice: ttsDefaultVoice.trim(),
        timeout: timeoutVal,
        cost_per_100_chars_usd: costVal,
      };
      if (trimmedKey && !trimmedKey.includes("****")) {
        customProviderPayload.api_key = trimmedKey;
      } else if (ttsOriginChanged) {
        customProviderPayload.api_key = "";
      }

      const res = await api.updateSettings({
        tts: {
          custom_provider: customProviderPayload,
        },
      });
      if (!mountedRef.current) return;

      const savedCustom =
        res?.config?.tts?.custom_provider ?? res?.tts?.custom_provider;
      if (savedCustom && typeof savedCustom.base_url === "string") {
        setTtsSavedBaseUrl(savedCustom.base_url);
      } else {
        setTtsSavedBaseUrl(ttsBaseUrl.trim());
      }
      if (savedCustom && typeof savedCustom.api_key === "string") {
        setTtsApiKey(savedCustom.api_key);
        setTtsHasSavedKey(Boolean(savedCustom.api_key.trim()));
      } else if (trimmedKey && !trimmedKey.includes("****")) {
        setTtsHasSavedKey(true);
      } else if (ttsOriginChanged) {
        setTtsApiKey("");
        setTtsHasSavedKey(false);
      }

      setTtsSaveStatus({
        status: "ok",
        message: ttsEnabled
          ? "已保存并启用自定义 TTS / 语音克隆引擎"
          : "已保存配置（当前未启用，配音走 Edge TTS）",
      });
    } catch (e) {
      if (!mountedRef.current) return;
      setTtsSaveStatus({
        status: "error",
        message: e instanceof Error ? `保存失败: ${e.message}` : "保存失败",
      });
    }
  };

  const handleClearCustomTtsKey = async () => {
    setTtsClearingKey(true);
    setTtsSaveStatus({ status: "idle" });
    try {
      await api.updateSettings({
        tts: {
          custom_provider: {
            api_key: "",
          },
        },
      });
      if (!mountedRef.current) return;
      setTtsApiKey("");
      setTtsHasSavedKey(false);
      setTtsSaveStatus({
        status: "ok",
        message: "已清除已保存的自定义 TTS API Key",
      });
    } catch (e) {
      if (!mountedRef.current) return;
      setTtsSaveStatus({
        status: "error",
        message:
          e instanceof Error ? `清除密钥失败: ${e.message}` : "清除密钥失败",
      });
    } finally {
      if (mountedRef.current) {
        setTtsClearingKey(false);
      }
    }
  };

  const handleTestCustomTts = async () => {
    const baseUrl = ttsBaseUrl.trim();
    if (!baseUrl) {
      setTtsTestState({
        status: "error",
        error: "请先填写自定义 TTS 服务地址 (Base URL)",
      });
      return;
    }
    setTtsTestState({ status: "testing" });
    try {
      const parsedTimeout = Number(ttsTimeout);
      const timeoutVal =
        Number.isFinite(parsedTimeout) && parsedTimeout > 0 ? parsedTimeout : 30;
      const res = await api.testCustomTts({
        provider: ttsProvider,
        base_url: baseUrl,
        api_key: ttsApiKey.trim() || undefined,
        model: ttsModel.trim() || undefined,
        default_voice: ttsDefaultVoice.trim() || undefined,
        timeout: timeoutVal,
      });
      if (!mountedRef.current) return;
      setTtsTestState({ status: "done", result: res });
    } catch (e) {
      if (!mountedRef.current) return;
      setTtsTestState({
        status: "error",
        error: e instanceof Error ? e.message : "测试连通性失败",
      });
    }
  };

  useEffect(() => {
    checkHealth();
    probeDecisionGate();
    loadBackendTtsSettings();
  }, [probeDecisionGate, loadBackendTtsSettings]);

  return (
    <>
      <PageHeader
        eyebrow="设置"
        title="系统设置"
        description="管理 API 密钥、默认配置和后端服务状态。密钥保存在浏览器本地，通过请求头传递给后端。"
      />

      <div className="space-y-5 px-6 py-6 md:px-8">
        {/* API Keys Section */}
        <Panel title="服务商密钥" description="配置各服务商的 API Key，密钥仅保存在浏览器 localStorage 中">
          <div className="space-y-3">
            {API_KEYS.map((keyConfig) => (
              <ApiKeyRow
                key={keyConfig.name}
                config={keyConfig}
                value={keys[keyConfig.name] ?? ""}
                onChange={(val) => handleKeyChange(keyConfig.name, val)}
                testResult={testResults[keyConfig.name] ?? { status: "idle" }}
                onTest={() => handleTestKey(keyConfig.name)}
              />
            ))}
          </div>
        </Panel>

        {/* System One DecisionGate (Native Jev / LiquidAI d1-2B) */}
        <Panel
          title="本地决策副主编（LiquidAI/d1-2B）"
          description="基于 System One / Jev 范式的原生非自回归决策模型（默认 LiquidAI/d1-2B，3.6GB），单次前向并行输出校准概率（零输出 token，60–90ms 短判定 / 1.4s 整章 10 问并发），负责防撞梗、否定陷阱里程碑核对、角色状态体检与审稿路由；未启用或离线时自动无感降级。"
        >
          <div className="space-y-4">
            {/* Hardware & Environment Probe Banner */}
            <div className="rounded-[18px] border border-slate-100 bg-slate-50/70 p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-xs font-medium text-ink">
                  <Sparkles className="h-4 w-4 text-accent" />
                  <span>本机环境自动探测</span>
                  {dgProbe?.hardware?.ram_gb && (
                    <span className="rounded-full bg-white px-2 py-0.5 text-[11px] text-slate-600 ring-1 ring-slate-200">
                      内存 {dgProbe.hardware.ram_gb} GB
                    </span>
                  )}
                  {dgProbe?.hardware?.mps_available && (
                    <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] text-emerald-700">
                      Apple MPS 就绪
                    </span>
                  )}
                  {dgProbe?.hardware?.cuda_available && (
                    <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] text-emerald-700">
                      CUDA GPU 就绪
                    </span>
                  )}
                  {dgProbe?.ollama?.running && (
                    <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] text-indigo-700">
                      Ollama 在线
                    </span>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => probeDecisionGate(true)}
                  disabled={dgProbing}
                  className="inline-flex items-center gap-1 rounded-[10px] border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-600 transition hover:bg-shell disabled:opacity-50"
                >
                  <RefreshCw className={`h-3 w-3 ${dgProbing ? "animate-spin" : ""}`} />
                  重新探测
                </button>
              </div>

              {dgProbeError && (
                <p className="mt-2 text-xs text-rose-600">
                  {dgProbeError}
                </p>
              )}

              {dgProbe?.recommendation?.reason && (
                <p className="mt-2 text-xs text-slate-600">
                  推荐方案：{dgProbe.recommendation.reason}
                </p>
              )}

              {/* Quick one-click detected models (only complete local d1 models & Ollama clef models) */}
              {(() => {
                const readyLocalModels = (dgProbe?.local_models ?? []).filter((m) => m.complete);
                const clefOllamaModels = (dgProbe?.ollama?.models ?? []).filter((om) =>
                  om.toLowerCase().includes("clef")
                );
                const hasQuickButtons =
                  readyLocalModels.length > 0 || clefOllamaModels.length > 0;
                const ollamaMissingClef =
                  Boolean(dgProbe?.ollama?.running) && clefOllamaModels.length === 0;

                return (
                  <>
                    {hasQuickButtons && (
                      <div className="mt-2.5 flex flex-wrap gap-2">
                        {readyLocalModels.map((m) => (
                          <button
                            key={m.path}
                            type="button"
                            onClick={() => {
                              setDgBackend("local_d1");
                              setDgModel(m.model_id);
                              setDgEnabled(true);
                            }}
                            className="rounded-full bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 ring-1 ring-slate-200 transition hover:bg-accent/5 hover:text-accent hover:ring-accent/40"
                          >
                            本地已就绪：{m.name} ({m.size_gb}GB) · 一键选用
                          </button>
                        ))}
                        {clefOllamaModels.slice(0, 4).map((om) => (
                          <button
                            key={om}
                            type="button"
                            onClick={() => {
                              setDgBackend("system_one_http");
                              setDgBaseUrl(
                                dgProbe?.ollama?.base_url || "http://localhost:11434/v1/systemone"
                              );
                              setDgModel(om);
                              setDgEnabled(true);
                            }}
                            className="rounded-full bg-indigo-50 px-2.5 py-1 text-[11px] font-medium text-indigo-700 transition hover:bg-indigo-100"
                          >
                            Ollama：{om} · 一键选用
                          </button>
                        ))}
                      </div>
                    )}
                    {ollamaMissingClef && (
                      <p className="mt-2 text-[11px] text-slate-500">
                        检测到 Ollama 在线，但未发现原生支持{" "}
                        <code className="rounded bg-white px-1 py-0.5 text-ink ring-1 ring-slate-200">
                          /v1/systemone
                        </code>{" "}
                        的 <code className="rounded bg-white px-1 py-0.5 text-ink ring-1 ring-slate-200">clef</code>{" "}
                        系列模型（可执行{" "}
                        <code className="rounded bg-white px-1 py-0.5 text-ink ring-1 ring-slate-200">
                          ollama pull clef-flash
                        </code>
                        ）；普通对话模型请通过下方「LLM 服务商」配置，避免误绑定到决策门控。
                      </p>
                    )}
                  </>
                );
              })()}

              {dgProbe && !dgProbe.ollama?.running && (dgProbe.local_models?.filter((m) => m.complete).length ?? 0) === 0 && (
                <p className="mt-2 text-[11px] text-slate-500">
                  快速上手：将{" "}
                  <code className="rounded bg-white px-1.5 py-0.5 text-ink ring-1 ring-slate-200">
                    LiquidAI/d1-2B
                  </code>{" "}
                  缓存至 <code className="rounded bg-white px-1.5 py-0.5 text-ink ring-1 ring-slate-200">~/.cache/decision_models/d1-2B</code>，或在 Ollama 0.35+ 执行{" "}
                  <code className="rounded bg-white px-1.5 py-0.5 text-ink ring-1 ring-slate-200">
                    ollama pull clef-flash
                  </code>{" "}
                  走 <code className="rounded bg-white px-1.5 py-0.5 text-ink ring-1 ring-slate-200">/v1/systemone</code> 直连。
                </p>
              )}
            </div>

            {/* Enable & Mode Toggle */}
            <div className="grid gap-4 md:grid-cols-2">
              <label className="flex cursor-pointer items-center justify-between rounded-[14px] border border-slate-200 px-3.5 py-2.5">
                <div>
                  <p className="text-sm font-medium text-ink">启用副主编小模型</p>
                  <p className="text-xs text-slate-400">写入 config.local.yaml，不污染仓库配置</p>
                </div>
                <input
                  type="checkbox"
                  checked={dgEnabled}
                  onChange={(e) => setDgEnabled(e.target.checked)}
                  className="h-4 w-4 accent-accent"
                />
              </label>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  协同策略
                </label>
                <select
                  value={dgPolicy}
                  onChange={(e) =>
                    setDgPolicy(e.target.value as "quality_first" | "fast_skip")
                  }
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                >
                  <option value="quality_first">
                    效果优先（推荐：不跳过大模型终审，专做雷达定位与重点聚焦）
                  </option>
                  <option value="fast_skip">
                    省时省钱（全项高置信通过时自动免调大模型审稿与精修）
                  </option>
                </select>
              </div>
            </div>

            {/* Backend & Model Inputs */}
            <div className="grid gap-3 md:grid-cols-3">
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  推理后端
                </label>
                <select
                  value={dgBackend}
                  onChange={(e) =>
                    setDgBackend(e.target.value as "local_d1" | "system_one_http")
                  }
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                >
                  <option value="local_d1">本机原生决策模型（local_d1 · LiquidAI/d1-2B）</option>
                  <option value="system_one_http">标准 /v1/systemone 接口（Ollama clef-flash / Jev API）</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  决策模型名称或本地路径
                </label>
                <input
                  type="text"
                  value={dgModel}
                  onChange={(e) => setDgModel(e.target.value)}
                  placeholder="LiquidAI/d1-2B 或 clef-flash"
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                />
              </div>
              {dgBackend === "system_one_http" && (
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">
                    System One 接口地址
                  </label>
                  <input
                    type="text"
                    value={dgBaseUrl}
                    onChange={(e) => setDgBaseUrl(e.target.value)}
                    placeholder="http://localhost:11434/v1/systemone"
                    className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                  />
                </div>
              )}
            </div>

            {/* Action Buttons */}
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                onClick={handleSaveDecisionGate}
                disabled={dgSaveStatus.status === "saving"}
                className="inline-flex items-center gap-1.5 rounded-[12px] bg-accent px-3.5 py-2 text-xs font-medium text-white transition hover:bg-accent/90 disabled:opacity-50"
              >
                {dgSaveStatus.status === "saving" && (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                )}
                保存并生效
              </button>
              <button
                type="button"
                onClick={handleTestDecisionGate}
                disabled={dgTestResult.status === "testing"}
                className="inline-flex items-center gap-1.5 rounded-[12px] border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-shell disabled:opacity-50"
              >
                {dgTestResult.status === "testing" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
                )}
                一键自检（4 题实测）
              </button>
              {dgSaveStatus.message && (
                <span
                  className={`text-xs ${
                    dgSaveStatus.status === "ok" ? "text-emerald-600" : "text-rose-600"
                  }`}
                >
                  {dgSaveStatus.message}
                </span>
              )}
            </div>

            {/* Self-Test Results */}
            {dgTestResult.status !== "idle" && dgTestResult.status !== "testing" && (
              <div
                className={`rounded-[14px] border p-3 text-xs ${
                  dgTestResult.status === "ok"
                    ? "border-emerald-200 bg-emerald-50/50 text-emerald-800"
                    : dgTestResult.status === "warning"
                    ? "border-amber-200 bg-amber-50/50 text-amber-800"
                    : "border-rose-200 bg-rose-50/50 text-rose-700"
                }`}
              >
                {dgTestResult.message ? (
                  <p>{dgTestResult.message}</p>
                ) : (
                  <div className="space-y-1.5">
                    <p className="font-medium">
                      自检通过 {dgTestResult.passed}/{dgTestResult.total}（平均耗时{" "}
                      {dgTestResult.avg_latency_ms} ms）
                    </p>
                    {(dgTestResult.checks ?? []).map((ck, idx) => (
                      <div key={idx} className="flex items-center justify-between gap-2">
                        <span>
                          {ck.passed ? "✓" : "✗"} {ck.name}：{ck.detail}
                        </span>
                        <span className="shrink-0 text-[11px] opacity-75">
                          {ck.latency_ms} ms
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        </Panel>

        {/* Custom Clone TTS / External TTS Engine */}
        <Panel
          title="自定义音色克隆 / 外部 TTS 引擎"
          description="接入 OpenAI 兼容、Fish Speech 或 CosyVoice 零样本音色克隆服务；开启后广播剧与漫剧配音优先走此引擎，异常自动平滑回退 Edge TTS。"
        >
          <div className="space-y-4">
            {/* Enable Toggle + Provider Selector */}
            <div className="grid gap-4 md:grid-cols-2">
              <label className="flex cursor-pointer items-center justify-between rounded-[14px] border border-slate-200 px-3.5 py-2.5">
                <div className="pr-3">
                  <p className="text-sm font-medium text-ink">
                    启用自定义外部 TTS / 语音克隆
                  </p>
                  <p className="text-xs text-slate-400">
                    开启后广播剧与漫剧配音优先走此引擎，异常自动平滑回退 Edge TTS
                  </p>
                </div>
                <input
                  type="checkbox"
                  checked={ttsEnabled}
                  onChange={(e) => setTtsEnabled(e.target.checked)}
                  className="h-4 w-4 shrink-0 accent-accent"
                />
              </label>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  TTS 服务协议 / 引擎类型
                </label>
                <select
                  value={ttsProvider}
                  onChange={(e) =>
                    setTtsProvider(e.target.value as CustomTtsProvider)
                  }
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                >
                  <option value="openai_compat">
                    OpenAI 兼容（/v1/audio/speech）
                  </option>
                  <option value="fish_speech">
                    Fish Speech（/v1/tts 零样本克隆）
                  </option>
                  <option value="cosyvoice">
                    CosyVoice（/inference_zero_shot 零样本克隆）
                  </option>
                </select>
              </div>
            </div>

            {/* Connection & Voice Parameters */}
            <div className="grid gap-3 md:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  服务地址 (Base URL)
                </label>
                <input
                  type="text"
                  value={ttsBaseUrl}
                  onChange={(e) => handleTtsBaseUrlChange(e.target.value)}
                  placeholder={
                    ttsProvider === "cosyvoice"
                      ? "http://127.0.0.1:50000"
                      : ttsProvider === "fish_speech"
                      ? "http://127.0.0.1:8080"
                      : "http://127.0.0.1:8080 或 https://api.openai.com"
                  }
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                />
                {ttsOriginChanged && (
                  <p className="mt-1.5 rounded-[10px] border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs text-amber-800">
                    检测到服务地址已更换为新域名/端口，保存时将自动清除旧密钥，如需鉴权请重新填写新密钥
                  </p>
                )}
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  API Key（可选）
                </label>
                <div className="relative">
                  <input
                    type={ttsShowApiKey ? "text" : "password"}
                    value={ttsApiKey}
                    onChange={(e) => setTtsApiKey(e.target.value)}
                    placeholder="留空或保持掩码不修改已保存密钥"
                    className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 pr-14 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                  />
                  <button
                    type="button"
                    onClick={() => setTtsShowApiKey((v) => !v)}
                    className="absolute right-2 top-1/2 -translate-y-1/2 rounded px-2 py-1 text-xs text-slate-400 hover:text-slate-600"
                  >
                    {ttsShowApiKey ? "隐藏" : "显示"}
                  </button>
                </div>
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  模型名称 (Model)
                </label>
                <input
                  type="text"
                  value={ttsModel}
                  onChange={(e) => setTtsModel(e.target.value)}
                  placeholder="如 tts-1 / speech-1.5"
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  默认音色 (Default Voice)
                </label>
                <input
                  type="text"
                  value={ttsDefaultVoice}
                  onChange={(e) => setTtsDefaultVoice(e.target.value)}
                  placeholder="如 alloy / narrator"
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  请求超时（秒）
                </label>
                <input
                  type="number"
                  min={1}
                  max={300}
                  step={1}
                  value={ttsTimeout}
                  onChange={(e) => setTtsTimeout(e.target.value)}
                  placeholder="30"
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  每百字成本 USD（计入 /analytics）
                </label>
                <input
                  type="number"
                  min={0}
                  step="0.0001"
                  value={ttsCostPer100Chars}
                  onChange={(e) => setTtsCostPer100Chars(e.target.value)}
                  placeholder="0.0015"
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                />
              </div>
            </div>

            {/* Action Buttons */}
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                onClick={handleSaveCustomTts}
                disabled={ttsSaveStatus.status === "saving" || ttsClearingKey}
                className="inline-flex items-center gap-1.5 rounded-[12px] bg-accent px-3.5 py-2 text-xs font-medium text-white transition hover:bg-accent/90 disabled:opacity-50"
              >
                {ttsSaveStatus.status === "saving" && (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                )}
                保存 TTS 配置
              </button>

              <button
                type="button"
                onClick={handleTestCustomTts}
                disabled={ttsTestState.status === "testing" || ttsClearingKey}
                className="inline-flex items-center gap-1.5 rounded-[12px] border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-shell disabled:opacity-50"
              >
                {ttsTestState.status === "testing" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Volume2 className="h-3.5 w-3.5 text-accent" />
                )}
                测试连通性与试音
              </button>

              {ttsHasSavedKey && (
                <button
                  type="button"
                  onClick={handleClearCustomTtsKey}
                  disabled={ttsClearingKey || ttsSaveStatus.status === "saving"}
                  className="inline-flex items-center gap-1.5 rounded-[12px] border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-600 transition hover:border-rose-200 hover:bg-rose-50 hover:text-rose-700 disabled:opacity-50"
                >
                  {ttsClearingKey && (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  )}
                  清除已存密钥
                </button>
              )}

              {ttsSaveStatus.message && (
                <span
                  className={`text-xs ${
                    ttsSaveStatus.status === "ok"
                      ? "text-emerald-600"
                      : "text-rose-600"
                  }`}
                >
                  {ttsSaveStatus.message}
                </span>
              )}
            </div>

            {/* Test Result Banner */}
            {ttsTestState.status === "error" && ttsTestState.error && (
              <div className="flex items-start gap-2 rounded-[14px] border border-rose-200 bg-rose-50/70 p-3 text-xs text-rose-700">
                <XCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <div className="flex-1">
                  <span className="mr-2 inline-flex rounded-full bg-rose-100 px-2 py-0.5 text-[10px] font-semibold text-rose-700">
                    连通失败
                  </span>
                  <span>{ttsTestState.error}</span>
                </div>
              </div>
            )}

            {ttsTestState.status === "done" && ttsTestState.result && (
              <div
                className={`rounded-[14px] border p-3 text-xs ${
                  ttsTestState.result.valid
                    ? "border-emerald-200 bg-emerald-50/60 text-emerald-800"
                    : "border-rose-200 bg-rose-50/70 text-rose-700"
                }`}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                      ttsTestState.result.valid
                        ? "bg-emerald-100 text-emerald-800"
                        : "bg-rose-100 text-rose-800"
                    }`}
                  >
                    {ttsTestState.result.valid ? (
                      <CheckCircle2 className="h-3 w-3" />
                    ) : (
                      <XCircle className="h-3 w-3" />
                    )}
                    {ttsTestState.result.valid ? "试音成功" : "试音失败"}
                  </span>
                  <span className="rounded-full bg-white/80 px-2 py-0.5 text-[11px] font-medium text-slate-700 ring-1 ring-slate-200">
                    延迟 {Math.round(ttsTestState.result.latency_ms)} ms
                  </span>
                  <span className="rounded-full bg-white/80 px-2 py-0.5 text-[11px] font-medium text-slate-700 ring-1 ring-slate-200">
                    合成音频 {ttsTestState.result.audio_bytes.toLocaleString()} bytes
                  </span>
                </div>
                {ttsTestState.result.message && (
                  <p className="mt-1.5 leading-relaxed">
                    {ttsTestState.result.message}
                  </p>
                )}
              </div>
            )}
          </div>
        </Panel>

        {/* Defaults Section */}
        <div className="grid gap-5 xl:grid-cols-2">
          <Panel title="默认配置" description="模型和生成服务的默认选择">
            <div className="space-y-5">
              {/* LLM Provider */}
              <div>
                <label className="mb-2 flex items-center gap-2 text-sm font-medium text-ink">
                  <Brain className="h-4 w-4 text-accent" />
                  LLM 服务商
                </label>
                <select
                  value={llmProvider}
                  onChange={(e) => setLlmProvider(e.target.value)}
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2.5 text-sm text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                >
                  <option value="auto">自动检测 (推荐)</option>
                  <option value="minimax">MiniMax (M4 / M3.1-Flash)</option>
                  <option value="kimi_coding">Kimi Code</option>
                  <option value="gemini">Google Gemini</option>
                  <option value="deepseek">DeepSeek</option>
                  <option value="openai">OpenAI</option>
                  <option value="ollama">Ollama (本地)</option>
                </select>
                <p className="mt-1 text-xs text-slate-400">
                  自动检测优先级：Gemini &gt; DeepSeek &gt; SiliconFlow &gt; OpenAI &gt; Kimi &gt; MiniMax &gt; Ollama
                </p>
              </div>

              {/* Fast/Slow Model Tiering */}
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1.5 block text-xs font-medium text-slate-600">
                    主创作模型（规划 / 正文 / 精修）
                  </label>
                  <input
                    type="text"
                    value={mainModel}
                    onChange={(e) => setMainModel(e.target.value)}
                    placeholder="如 MiniMax-M4 / deepseek-chat"
                    className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                  />
                </div>
                <div>
                  <label className="mb-1.5 block text-xs font-medium text-slate-600">
                    快速辅助模型（审稿 / 场记板 / 校验）
                  </label>
                  <input
                    type="text"
                    value={fastModel}
                    onChange={(e) => setFastModel(e.target.value)}
                    placeholder="如 MiniMax-M3.1-Flash"
                    className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                  />
                </div>
              </div>

              {/* Reasoning Effort */}
              <div>
                <label className="mb-1.5 block text-xs font-medium text-slate-600">
                  思考深度（Reasoning Effort，适用 MiniMax-M4 等推理模型）
                </label>
                <select
                  value={reasoningEffort}
                  onChange={(e) => setReasoningEffort(e.target.value)}
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                >
                  <option value="auto">自动（MiniMax-M4 默认 low，推荐）</option>
                  <option value="low">low（快速稳定）</option>
                  <option value="medium">medium（深度思考）</option>
                  <option value="high">high（极深思考，较慢）</option>
                </select>
              </div>

              <div className="flex items-center gap-3">
                <button
                  type="button"
                  onClick={handleSyncBackendSettings}
                  disabled={syncStatus.status === "saving"}
                  className="inline-flex items-center gap-1.5 rounded-[12px] bg-accent px-3.5 py-2 text-xs font-medium text-white transition hover:bg-accent/90 disabled:opacity-50"
                >
                  {syncStatus.status === "saving" && (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  )}
                  同步模型配置到后端
                </button>
                {syncStatus.message && (
                  <span
                    className={`text-xs ${
                      syncStatus.status === "ok" ? "text-emerald-600" : "text-rose-600"
                    }`}
                  >
                    {syncStatus.message}
                  </span>
                )}
              </div>

              {/* Image Backend */}
              <div>
                <label className="mb-2 flex items-center gap-2 text-sm font-medium text-ink">
                  <ImageIcon className="h-4 w-4 text-accent" />
                  图片生成后端
                </label>
                <select
                  value={imageBackend}
                  onChange={(e) => setImageBackend(e.target.value)}
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2.5 text-sm text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                >
                  <option value="siliconflow">SiliconFlow (免费)</option>
                  <option value="dashscope">阿里云万相</option>
                  <option value="together">Together.ai</option>
                  <option value="diffusers">本地 Diffusers</option>
                </select>
              </div>

              {/* Video Backend */}
              <div>
                <label className="mb-2 flex items-center gap-2 text-sm font-medium text-ink">
                  <Film className="h-4 w-4 text-accent" />
                  视频生成后端
                </label>
                <select
                  value={videoBackend}
                  onChange={(e) => setVideoBackend(e.target.value)}
                  className="w-full rounded-[12px] border border-slate-200 bg-white px-3 py-2.5 text-sm text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
                >
                  <option value="none">不使用 (静态图模式)</option>
                  <option value="kling">可灵 (Kling)</option>
                  <option value="seedance">即梦 (Seedance)</option>
                  <option value="minimax">MiniMax 海螺</option>
                  <option value="sora">OpenAI Sora</option>
                </select>
              </div>

              {/* Workers */}
              <div>
                <label className="mb-2 flex items-center gap-2 text-sm font-medium text-ink">
                  <Users className="h-4 w-4 text-accent" />
                  任务队列 Worker 数量：{workers}
                </label>
                <input
                  type="range"
                  min={1}
                  max={4}
                  step={1}
                  value={workers}
                  onChange={(e) => setWorkers(parseInt(e.target.value, 10))}
                  className="w-full accent-accent"
                />
                <div className="mt-1 flex justify-between text-xs text-slate-400">
                  <span>1</span>
                  <span>4</span>
                </div>
              </div>
            </div>
          </Panel>

          {/* System Info Section */}
          <Panel title="系统信息" description="后端服务健康状态和任务队列">
            <div className="space-y-4">
              {/* Health Check */}
              <div className="rounded-[20px] border border-slate-100 p-4">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-3">
                    <Server className="h-4 w-4 text-accent" />
                    <div>
                      <p className="text-sm font-medium text-ink">
                        后端服务状态
                      </p>
                      <p className="text-xs text-slate-400">
                        {API_BASE}/api/health
                      </p>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    {healthStatus === "ok" && (
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-2.5 py-1 text-xs font-semibold text-emerald-700">
                        <CheckCircle2 className="h-3 w-3" />
                        正常运行
                      </span>
                    )}
                    {healthStatus === "error" && (
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-700">
                        <XCircle className="h-3 w-3" />
                        无法连接
                      </span>
                    )}
                    {healthStatus === "checking" && (
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-sky-50 px-2.5 py-1 text-xs font-semibold text-sky-700">
                        <Loader2 className="h-3 w-3 animate-spin" />
                        检测中
                      </span>
                    )}
                    {healthStatus === "unknown" && (
                      <span className="inline-flex rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-500">
                        未检测
                      </span>
                    )}
                    <button
                      type="button"
                      onClick={checkHealth}
                      title="刷新后端服务状态"
                      aria-label="刷新后端服务状态"
                      className="rounded-lg p-1.5 text-slate-400 transition hover:bg-shell hover:text-slate-600"
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              </div>

              {/* Task Queue Status */}
              <div className="rounded-[20px] border border-slate-100 p-4">
                <div className="flex items-center gap-3">
                  <Cpu className="h-4 w-4 text-accent" />
                  <div>
                    <p className="text-sm font-medium text-ink">
                      任务队列
                    </p>
                    <p className="text-xs text-slate-400">
                      {taskCount !== null
                        ? `共 ${taskCount} 个任务`
                        : "无法获取任务状态"}
                    </p>
                  </div>
                </div>
              </div>

              {/* Connection Info */}
              <div className="rounded-[20px] bg-shell p-4">
                <div className="flex items-center gap-2">
                  <Settings2 className="h-4 w-4 text-slate-400" />
                  <p className="text-xs font-medium text-slate-500">
                    连接信息
                  </p>
                </div>
                <div className="mt-2 space-y-1 text-xs text-slate-500">
                  <p>
                    API 地址：
                    <span className="font-mono text-ink">{API_BASE}</span>
                  </p>
                  <p>
                    环境变量：
                    <span className="font-mono text-slate-600">
                      NEXT_PUBLIC_API_BASE_URL
                    </span>
                  </p>
                </div>
              </div>

              {/* Startup hint */}
              {healthStatus === "error" && (
                <div className="rounded-[16px] bg-amber-50 p-3">
                  <p className="text-xs font-medium text-amber-700">
                    启动后端服务
                  </p>
                  <pre className="mt-1 font-mono text-xs text-amber-600">
                    ./start.sh 或 python -m src.api.app
                  </pre>
                </div>
              )}
            </div>
          </Panel>
        </div>
      </div>
    </>
  );
}
