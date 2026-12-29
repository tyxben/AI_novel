"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Headphones,
  Sparkles,
  Volume2,
  Download,
  RefreshCw,
  X,
  Loader2,
  AlertCircle,
  CheckCircle2,
  Mic,
  Users,
  MessageSquareText,
  Clock,
  SlidersHorizontal,
  Palette,
  Save,
} from "lucide-react";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";
import { useBodyScrollLock, useTopModalEscape } from "@/lib/modal-stack";

export interface AudioDramaDrawerProps {
  novelId: string;
  chapterNum: number;
  chapterTitle?: string;
  open: boolean;
  onClose: () => void;
}

export type EmotionKey =
  | "calm"
  | "angry"
  | "sarcastic"
  | "fearful"
  | "sad"
  | "excited";

export interface VoiceOption {
  id: string;
  label: string;
  gender?: string;
  style?: string;
}

export interface CastMember {
  speaker: string;
  character?: string;
  voice: string;
  role_hint?: string;
  gender?: string;
  [key: string]: unknown;
}

export interface DialogueLine {
  line_id?: string | number;
  index?: number;
  kind?: "narration" | "dialogue" | string;
  speaker: string;
  type?: "narration" | "dialogue" | string;
  is_narration?: boolean;
  emotion: EmotionKey | string;
  text: string;
  voice?: string;
  rate?: string;
  pitch?: string;
  pause_ms?: number;
  [key: string]: unknown;
}

export interface AudioDramaScript {
  chapter_number?: number;
  title?: string;
  cast?: CastMember[] | Record<string, string | { voice?: string; role_hint?: string; description?: string }>;
  lines: DialogueLine[];
  estimated_duration_sec?: number;
  decision_gate_used?: boolean;
  [key: string]: unknown;
}

interface AudioDramaResponse {
  script?: AudioDramaScript | null;
  audio_url?: string | null;
  audio_exists?: boolean;
  duration_sec?: number | null;
  audio_duration_sec?: number | null;
  line_count?: number;
  available_voices?: Array<string | Record<string, unknown>>;
  asset_bible_voice_count?: number;
  inherited_from_asset_bible?: boolean;
  [key: string]: unknown;
}

const DEFAULT_EDGE_TTS_VOICES: VoiceOption[] = [
  { id: "zh-CN-YunxiNeural", label: "云希 · 男声 / 青年叙事", gender: "男", style: "叙事旁白" },
  { id: "zh-CN-XiaoxiaoNeural", label: "晓晓 · 女声 / 温柔细腻", gender: "女", style: "情感多变" },
  { id: "zh-CN-YunjianNeural", label: "云健 · 男声 / 沉稳刚毅", gender: "男", style: "热血硬朗" },
  { id: "zh-CN-YunyangNeural", label: "云扬 · 男声 / 专业播音", gender: "男", style: "厚重旁白" },
  { id: "zh-CN-XiaoyiNeural", label: "晓伊 · 女声 / 清脆活泼", gender: "女", style: "少女灵动" },
  { id: "zh-CN-YunxiaNeural", label: "云夏 · 男声 / 少年清亮", gender: "男", style: "少年感" },
  { id: "zh-CN-liaoning-XiaobeiNeural", label: "晓北 · 女声 / 爽朗东北", gender: "女", style: "方言特色" },
  { id: "zh-CN-shaanxi-XiaoniNeural", label: "晓妮 · 女声 / 关中特色", gender: "女", style: "方言特色" },
];

const EMOTION_META: Record<
  EmotionKey,
  { label: string; badgeCls: string; selectCls: string }
> = {
  calm: {
    label: "平静",
    badgeCls: "bg-slate-100 text-slate-700 ring-slate-200",
    selectCls: "border-slate-200 bg-slate-50 text-slate-700",
  },
  angry: {
    label: "愤怒",
    badgeCls: "bg-rose-50 text-rose-700 ring-rose-200",
    selectCls: "border-rose-200 bg-rose-50/70 text-rose-700",
  },
  sarcastic: {
    label: "讽刺",
    badgeCls: "bg-purple-50 text-purple-700 ring-purple-200",
    selectCls: "border-purple-200 bg-purple-50/70 text-purple-700",
  },
  fearful: {
    label: "恐惧",
    badgeCls: "bg-indigo-50 text-indigo-700 ring-indigo-200",
    selectCls: "border-indigo-200 bg-indigo-50/70 text-indigo-700",
  },
  sad: {
    label: "悲伤",
    badgeCls: "bg-sky-50 text-sky-700 ring-sky-200",
    selectCls: "border-sky-200 bg-sky-50/70 text-sky-700",
  },
  excited: {
    label: "激动",
    badgeCls: "bg-amber-50 text-amber-800 ring-amber-200",
    selectCls: "border-amber-200 bg-amber-50/70 text-amber-800",
  },
};

const EMOTION_KEYS: EmotionKey[] = [
  "calm",
  "angry",
  "sarcastic",
  "fearful",
  "sad",
  "excited",
];

// 与后端 src/tts/audio_drama.py 的 EMOTION_PROSODY 保持一致
const EMOTION_PROSODY_MAP: Record<EmotionKey, { rate: string; pitch: string }> = {
  calm: { rate: "+0%", pitch: "+0Hz" },
  angry: { rate: "+12%", pitch: "+4Hz" },
  sarcastic: { rate: "-4%", pitch: "+2Hz" },
  fearful: { rate: "+8%", pitch: "+5Hz" },
  sad: { rate: "-12%", pitch: "-4Hz" },
  excited: { rate: "+14%", pitch: "+5Hz" },
};

const RENDER_AUDIO_TIMEOUT_MS = 300_000;

function normalizeVoices(
  raw: Array<string | Record<string, unknown>> | undefined
): VoiceOption[] {
  if (!Array.isArray(raw) || raw.length === 0) {
    return DEFAULT_EDGE_TTS_VOICES;
  }
  const seen = new Set<string>();
  const parsed: VoiceOption[] = [];
  for (const item of raw) {
    if (typeof item === "string") {
      const id = item.trim();
      if (!id || seen.has(id)) continue;
      seen.add(id);
      const fallback = DEFAULT_EDGE_TTS_VOICES.find((v) => v.id === id);
      parsed.push(fallback ?? { id, label: id });
    } else if (item && typeof item === "object") {
      const id = String(
        item.id ?? item.voice ?? item.voice_id ?? item.short_name ?? ""
      ).trim();
      if (!id || seen.has(id)) continue;
      seen.add(id);
      const name = String(item.label ?? item.name ?? item.display_name ?? "").trim();
      const gender = item.gender ? String(item.gender) : undefined;
      const style = item.style
        ? String(item.style)
        : item.description
        ? String(item.description)
        : undefined;
      const fallback = DEFAULT_EDGE_TTS_VOICES.find((v) => v.id === id);
      parsed.push({
        id,
        label: name || fallback?.label || id,
        gender,
        style,
      });
    }
  }
  return parsed.length > 0 ? parsed : DEFAULT_EDGE_TTS_VOICES;
}

function normalizeCast(
  rawCast: AudioDramaScript["cast"],
  lines: DialogueLine[],
  defaultVoice: string
): CastMember[] {
  const result: CastMember[] = [];
  const seen = new Set<string>();

  if (Array.isArray(rawCast)) {
    for (const item of rawCast) {
      if (!item || typeof item !== "object") continue;
      const speaker = String(
        item.speaker ?? item.character ?? item.name ?? ""
      ).trim();
      if (!speaker || seen.has(speaker)) continue;
      seen.add(speaker);
      result.push({
        ...item,
        speaker,
        character: speaker,
        voice: String(item.voice ?? item.voice_id ?? defaultVoice),
        role_hint: String(
          item.role_hint ?? item.role ?? item.description ?? item.persona ?? ""
        ),
        gender: item.gender ? String(item.gender) : undefined,
      });
    }
  } else if (rawCast && typeof rawCast === "object") {
    for (const [speaker, val] of Object.entries(rawCast)) {
      const name = speaker.trim();
      if (!name || seen.has(name)) continue;
      seen.add(name);
      if (typeof val === "string") {
        result.push({ speaker: name, character: name, voice: val, role_hint: "" });
      } else if (val && typeof val === "object") {
        result.push({
          speaker: name,
          character: name,
          voice: String(val.voice ?? defaultVoice),
          role_hint: String(val.role_hint ?? val.description ?? ""),
        });
      }
    }
  }

  for (const line of lines) {
    const sp = String(line.speaker || "旁白").trim();
    if (!seen.has(sp)) {
      seen.add(sp);
      result.push({
        speaker: sp,
        character: sp,
        voice: line.voice || defaultVoice,
        role_hint: sp === "旁白" ? "全章叙事旁白" : "出场角色",
      });
    }
  }

  return result;
}

function normalizeEmotion(val: unknown): EmotionKey {
  const s = String(val ?? "calm").toLowerCase().trim();
  if (
    s === "calm" ||
    s === "angry" ||
    s === "sarcastic" ||
    s === "fearful" ||
    s === "sad" ||
    s === "excited"
  ) {
    return s;
  }
  return "calm";
}

function isNarrationLine(line: DialogueLine): boolean {
  if (line.kind === "narration") return true;
  if (line.kind === "dialogue") return false;
  if (typeof line.is_narration === "boolean") return line.is_narration;
  if (line.type === "narration" || line.type === "旁白") return true;
  if (line.type === "dialogue" || line.type === "对白") return false;
  return line.speaker === "旁白" || line.speaker.toLowerCase() === "narrator";
}

function formatDuration(seconds: number | null | undefined): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0) {
    return "";
  }
  const total = Math.round(seconds);
  const m = Math.floor(total / 60);
  const s = total % 60;
  if (m === 0) return `${s} 秒`;
  return `${m} 分 ${s.toString().padStart(2, "0")} 秒`;
}

function resolveMediaUrl(url: string, cacheBust: number): string {
  const full = url.startsWith("http") ? url : `${API_BASE}${url}`;
  const sep = full.includes("?") ? "&" : "?";
  return `${full}${sep}t=${cacheBust}`;
}

async function extractErrorDetail(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string") return body.detail;
    if (body?.detail) return JSON.stringify(body.detail);
    if (typeof body?.message === "string") return body.message;
  } catch {
    // ignore parse failure
  }
  return `请求失败 (HTTP ${res.status})`;
}

export function AudioDramaDrawer({
  novelId,
  chapterNum,
  chapterTitle,
  open,
  onClose,
}: AudioDramaDrawerProps) {
  const [mounted, setMounted] = useState(false);
  const [script, setScript] = useState<AudioDramaScript | null>(null);
  const [castFormat, setCastFormat] = useState<"array" | "record">("array");
  const [castList, setCastList] = useState<CastMember[]>([]);
  const [voices, setVoices] = useState<VoiceOption[]>(DEFAULT_EDGE_TTS_VOICES);
  const [audioUrl, setAudioUrl] = useState<string | null>(null);
  const [durationSec, setDurationSec] = useState<number | null>(null);
  const [cacheBust, setCacheBust] = useState<number>(() => Date.now());

  const [loading, setLoading] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [savingScript, setSavingScript] = useState(false);
  const [rendering, setRendering] = useState(false);
  const [syncingAssetBible, setSyncingAssetBible] = useState(false);
  const [syncToAssetBible, setSyncToAssetBible] = useState(true);
  const [assetBibleVoiceCount, setAssetBibleVoiceCount] = useState<number>(0);
  const [inheritedFromAssetBible, setInheritedFromAssetBible] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [pendingGuardAction, setPendingGuardAction] = useState<
    "close" | "refresh" | "analyze" | null
  >(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const analyzeAbortRef = useRef<AbortController | null>(null);
  const saveAbortRef = useRef<AbortController | null>(null);
  const renderAbortRef = useRef<AbortController | null>(null);
  const syncAbortRef = useRef<AbortController | null>(null);
  const onCloseRef = useRef(onClose);
  const dirtyRef = useRef(dirty);
  const mountedRef = useRef(true);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    dirtyRef.current = dirty;
    if (!dirty) {
      setPendingGuardAction(null);
    }
  }, [dirty]);

  const basePath = useMemo(
    () =>
      `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/chapters/${chapterNum}/audio-drama`,
    [novelId, chapterNum]
  );
  const activeBasePathRef = useRef(basePath);
  activeBasePathRef.current = basePath;

  const abortAllPending = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    analyzeAbortRef.current?.abort();
    analyzeAbortRef.current = null;
    saveAbortRef.current?.abort();
    saveAbortRef.current = null;
    renderAbortRef.current?.abort();
    renderAbortRef.current = null;
    syncAbortRef.current?.abort();
    syncAbortRef.current = null;
  }, []);

  useEffect(() => {
    setMounted(true);
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortAllPending();
    };
  }, [abortAllPending]);

  const applyResponseData = useCallback((json: AudioDramaResponse) => {
    const hasIncomingVoices =
      Array.isArray(json.available_voices) && json.available_voices.length > 0;
    const voiceList = hasIncomingVoices
      ? normalizeVoices(json.available_voices)
      : DEFAULT_EDGE_TTS_VOICES;
    if (hasIncomingVoices) {
      setVoices(voiceList);
    }
    const defaultVoice = voiceList[0]?.id ?? "zh-CN-YunxiNeural";

    if (json.script && Array.isArray(json.script.lines)) {
      const incomingCast = json.script.cast;
      const isRecord =
        Boolean(incomingCast) &&
        !Array.isArray(incomingCast) &&
        typeof incomingCast === "object";
      setCastFormat(isRecord ? "record" : "array");

      const normalizedLines: DialogueLine[] = json.script.lines.map(
        (line, idx) => ({
          ...line,
          index: line.index ?? idx + 1,
          speaker: String(line.speaker || "旁白"),
          emotion: normalizeEmotion(line.emotion),
          text: String(line.text ?? ""),
        })
      );

      const normalizedCast = normalizeCast(
        incomingCast,
        normalizedLines,
        defaultVoice
      );
      const voiceBySpeaker = new Map(
        normalizedCast.map((c) => [c.speaker, c.voice])
      );

      const syncedLines = normalizedLines.map((line) => ({
        ...line,
        voice: line.voice || voiceBySpeaker.get(line.speaker) || defaultVoice,
      }));

      setCastList(normalizedCast);
      setScript({
        ...json.script,
        lines: syncedLines,
        cast: isRecord
          ? Object.fromEntries(normalizedCast.map((c) => [c.speaker, c.voice]))
          : normalizedCast,
      });
    } else if (json.script === null) {
      setScript(null);
      setCastList([]);
    }

    if (typeof json.audio_url === "string" && json.audio_url.trim()) {
      setAudioUrl(json.audio_url);
      setCacheBust(Date.now());
    } else if (json.audio_url === null) {
      setAudioUrl(null);
    }

    const dur =
      json.duration_sec ??
      json.audio_duration_sec ??
      json.script?.estimated_duration_sec ??
      null;
    if (typeof dur === "number") {
      setDurationSec(dur);
    } else {
      setDurationSec((prev) => (json.audio_url === null ? null : prev ?? null));
    }
    if (typeof json.asset_bible_voice_count === "number") {
      setAssetBibleVoiceCount(json.asset_bible_voice_count);
    }
    if (typeof json.inherited_from_asset_bible === "boolean") {
      setInheritedFromAssetBible(json.inherited_from_asset_bible);
    }
  }, []);

  const loadAudioDrama = useCallback(async () => {
    const reqBasePath = basePath;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(reqBasePath, {
        signal: controller.signal,
        headers: {
          ...getStoredApiKeysHeader(),
        },
        cache: "no-store",
      });
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return;
      }
      if (res.status === 404) {
        setScript(null);
        setCastList([]);
        setAudioUrl(null);
        setDurationSec(null);
        setDirty(false);
        setPendingGuardAction(null);
        return;
      }
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as AudioDramaResponse;
      if (
        !controller.signal.aborted &&
        mountedRef.current &&
        activeBasePathRef.current === reqBasePath
      ) {
        applyResponseData(json);
        setDirty(false);
        setPendingGuardAction(null);
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (
        !controller.signal.aborted &&
        mountedRef.current &&
        activeBasePathRef.current === reqBasePath
      ) {
        setError(e instanceof Error ? e.message : "加载广播剧台本失败");
      }
    } finally {
      if (
        !controller.signal.aborted &&
        mountedRef.current &&
        activeBasePathRef.current === reqBasePath
      ) {
        setLoading(false);
      }
    }
  }, [basePath, applyResponseData]);

  const handleRequestClose = useCallback(() => {
    if (dirtyRef.current) {
      setPendingGuardAction("close");
      return;
    }
    setPendingGuardAction(null);
    onCloseRef.current();
  }, []);

  const handleForceClose = useCallback(() => {
    setPendingGuardAction(null);
    setDirty(false);
    onCloseRef.current();
  }, []);

  const handleRequestRefresh = useCallback(() => {
    if (dirtyRef.current) {
      setPendingGuardAction("refresh");
      return;
    }
    setPendingGuardAction(null);
    void loadAudioDrama();
  }, [loadAudioDrama]);

  const handleConfirmRefresh = useCallback(() => {
    setPendingGuardAction(null);
    setDirty(false);
    void loadAudioDrama();
  }, [loadAudioDrama]);

  useBodyScrollLock(open);
  useTopModalEscape(open, handleRequestClose);

  // Chapter switch / open data loading (only depends on open & basePath)
  useEffect(() => {
    abortAllPending();
    setScript(null);
    setCastList([]);
    setAudioUrl(null);
    setDurationSec(null);
    setDirty(false);
    setPendingGuardAction(null);
    setError(null);
    setNotice(null);
    setAnalyzing(false);
    setSavingScript(false);
    setRendering(false);
    setSyncingAssetBible(false);
    setAssetBibleVoiceCount(0);
    setInheritedFromAssetBible(false);

    if (!open) {
      setLoading(false);
      return;
    }

    loadAudioDrama();
    return () => {
      abortAllPending();
    };
  }, [open, basePath, loadAudioDrama, abortAllPending]);

  const customCastMap = useMemo(() => {
    const map: Record<string, string> = {};
    for (const c of castList) {
      if (c.speaker && c.voice) {
        map[c.speaker] = c.voice;
      }
    }
    return map;
  }, [castList]);

  const buildPayloadScript = useCallback((): AudioDramaScript | null => {
    if (!script) return null;
    const normalizedCastPayload: CastMember[] = castList.map((member) => ({
      ...member,
      character: member.speaker,
    }));
    return {
      ...script,
      cast:
        castFormat === "record"
          ? Object.fromEntries(normalizedCastPayload.map((c) => [c.speaker, c.voice]))
          : normalizedCastPayload,
    };
  }, [script, castList, castFormat]);

  const handleSaveScript = async (): Promise<boolean> => {
    const payloadScript = buildPayloadScript();
    if (!payloadScript) return false;
    const reqBasePath = basePath;
    saveAbortRef.current?.abort();
    const controller = new AbortController();
    saveAbortRef.current = controller;

    setSavingScript(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${reqBasePath}/script`, {
        method: "PUT",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({ script: payloadScript }),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as AudioDramaResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return false;
      }
      applyResponseData(json);
      setDirty(false);
      setPendingGuardAction(null);
      setNotice("广播剧台本与配音修改已保存。");
      return true;
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return false;
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setError(e instanceof Error ? e.message : "保存广播剧台本失败");
      }
      return false;
    } finally {
      if (saveAbortRef.current === controller) {
        saveAbortRef.current = null;
      }
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setSavingScript(false);
      }
    }
  };

  const handleSaveAndClose = async () => {
    const ok = await handleSaveScript();
    if (ok) {
      setPendingGuardAction(null);
      onCloseRef.current();
    }
  };

  const handleRequestAnalyze = () => {
    if (dirtyRef.current) {
      setPendingGuardAction("analyze");
      return;
    }
    setPendingGuardAction(null);
    void handleAnalyzeScript();
  };

  const handleConfirmAnalyze = () => {
    setPendingGuardAction(null);
    setDirty(false);
    void handleAnalyzeScript();
  };

  const handleAnalyzeScript = async () => {
    const reqBasePath = basePath;
    analyzeAbortRef.current?.abort();
    const controller = new AbortController();
    analyzeAbortRef.current = controller;

    setAnalyzing(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${reqBasePath}/script`, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({
          custom_cast: customCastMap,
          use_decision_gate: true,
        }),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as AudioDramaResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return;
      }
      applyResponseData(json);
      setDirty(false);
      setPendingGuardAction(null);
      const count = json.script?.lines?.length ?? 0;
      setNotice(`台本分析完成，已切分 ${count} 句台词并分配角色音色。`);
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setError(e instanceof Error ? e.message : "分析台本失败，请稍后重试");
      }
    } finally {
      if (analyzeAbortRef.current === controller) {
        analyzeAbortRef.current = null;
      }
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setAnalyzing(false);
      }
    }
  };

  const handleRenderAudio = async () => {
    const payloadScript = buildPayloadScript();
    if (!payloadScript || payloadScript.lines.length === 0) {
      setError("请先点击「分析台本与分配音色」生成分角色台本。");
      return;
    }
    const reqBasePath = basePath;
    const shouldSyncBible = syncToAssetBible;
    renderAbortRef.current?.abort();
    const controller = new AbortController();
    renderAbortRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, RENDER_AUDIO_TIMEOUT_MS);

    setRendering(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${reqBasePath}/render`, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({
          script: payloadScript,
          custom_cast: customCastMap,
          sync_to_asset_bible: shouldSyncBible,
        }),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as AudioDramaResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return;
      }
      applyResponseData(json);
      setDirty(false);
      setPendingGuardAction(null);
      setCacheBust(Date.now());
      if (shouldSyncBible) {
        window.dispatchEvent(
          new CustomEvent("ai-novel:asset-bible-updated", { detail: { novelId } })
        );
      }
      setNotice(
        shouldSyncBible
          ? "多角色广播剧 MP3 合成成功，角色音色已同步写回全局资产圣经。"
          : "多角色广播剧 MP3 合成成功，可直接试听或下载。"
      );
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") {
        if (
          timedOut &&
          mountedRef.current &&
          activeBasePathRef.current === reqBasePath
        ) {
          setError("多角色广播剧合成等待超时（300s），请稍后刷新查看或重试。");
        }
      } else if (
        mountedRef.current &&
        activeBasePathRef.current === reqBasePath
      ) {
        setError(e instanceof Error ? e.message : "合成多角色 MP3 失败");
      }
    } finally {
      window.clearTimeout(timeoutId);
      if (renderAbortRef.current === controller) {
        renderAbortRef.current = null;
      }
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setRendering(false);
      }
    }
  };

  const handleSyncVoicesToAssetBible = async () => {
    const reqBasePath = basePath;
    syncAbortRef.current?.abort();
    const controller = new AbortController();
    syncAbortRef.current = controller;

    setSyncingAssetBible(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/asset-bible/sync-from-workshops`,
        {
          method: "POST",
          signal: controller.signal,
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            chapter_number: chapterNum,
            auto_fill_stills: false,
            sync_visuals: false,
            cast_overrides: Object.fromEntries(
              castList
                .filter((c) => c.speaker && c.voice)
                .map((c) => [c.speaker, c.voice])
            ),
          }),
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as {
        synced?: { voices_updated?: number };
        stats?: { voice_assigned_count?: number };
      };
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return;
      }
      const updated = json.synced?.voices_updated ?? 0;
      if (typeof json.stats?.voice_assigned_count === "number") {
        setAssetBibleVoiceCount(json.stats.voice_assigned_count);
      }
      window.dispatchEvent(
        new CustomEvent("ai-novel:asset-bible-updated", { detail: { novelId } })
      );
      setNotice(
        updated > 0
          ? `已将本章 ${updated} 个角色音色保存到全局资产圣经。`
          : "已同步当前章节角色音色到全局资产圣经。"
      );
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setError(e instanceof Error ? e.message : "保存音色到资产圣经失败");
      }
    } finally {
      if (syncAbortRef.current === controller) {
        syncAbortRef.current = null;
      }
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setSyncingAssetBible(false);
      }
    }
  };

  const handleCastVoiceChange = (speaker: string, newVoice: string) => {
    const nextCast = castList.map((member) =>
      member.speaker === speaker ? { ...member, voice: newVoice } : member
    );
    setCastList(nextCast);
    setScript((prev) => {
      if (!prev) return prev;
      const nextLines = prev.lines.map((line) =>
        line.speaker === speaker ? { ...line, voice: newVoice } : line
      );
      return {
        ...prev,
        cast:
          castFormat === "record"
            ? Object.fromEntries(nextCast.map((c) => [c.speaker, c.voice]))
            : nextCast,
        lines: nextLines,
      };
    });
    setDirty(true);
  };

  const handleLineSpeakerChange = (lineIdx: number, newSpeaker: string) => {
    const targetVoice =
      customCastMap[newSpeaker] ?? voices[0]?.id ?? "zh-CN-YunxiNeural";
    const narration =
      newSpeaker === "旁白" || newSpeaker.toLowerCase() === "narrator";
    setScript((prev) => {
      if (!prev) return prev;
      const nextLines = prev.lines.map((line, i) =>
        i === lineIdx
          ? {
              ...line,
              speaker: newSpeaker,
              voice: targetVoice,
              kind: narration ? "narration" : "dialogue",
              type: narration ? "narration" : "dialogue",
              is_narration: narration,
            }
          : line
      );
      return { ...prev, lines: nextLines };
    });
    setDirty(true);
  };

  const handleLineEmotionChange = (lineIdx: number, emotion: EmotionKey) => {
    const prosody = EMOTION_PROSODY_MAP[emotion] ?? EMOTION_PROSODY_MAP.calm;
    setScript((prev) => {
      if (!prev) return prev;
      const nextLines = prev.lines.map((line, i) =>
        i === lineIdx
          ? { ...line, emotion, rate: prosody.rate, pitch: prosody.pitch }
          : line
      );
      return { ...prev, lines: nextLines };
    });
    setDirty(true);
  };

  const handleLineTextChange = (lineIdx: number, text: string) => {
    setScript((prev) => {
      if (!prev) return prev;
      const nextLines = prev.lines.map((line, i) =>
        i === lineIdx ? { ...line, text } : line
      );
      return { ...prev, lines: nextLines };
    });
    setDirty(true);
  };

  if (!open || !mounted || typeof document === "undefined") return null;

  const lines = script?.lines ?? [];
  const speakerOptions = Array.from(
    new Set([
      "旁白",
      ...castList.map((c) => c.speaker),
      ...lines.map((l) => l.speaker),
    ])
  ).filter(Boolean);

  const narrationCount = lines.filter((l) => isNarrationLine(l)).length;
  const dialogueCount = lines.length - narrationCount;
  const resolvedAudioSrc = audioUrl ? resolveMediaUrl(audioUrl, cacheBust) : null;
  const durationLabel = formatDuration(durationSec);

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/30 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label="多角色广播剧工坊"
      onClick={handleRequestClose}
    >
      <div
        className="flex h-full w-full max-w-3xl flex-col bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Drawer Header */}
        <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-accent/10 text-accent">
                <Headphones className="h-4 w-4" />
              </span>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="truncate text-base font-semibold text-ink">
                    多角色广播剧工坊
                  </h2>
                  {(inheritedFromAssetBible || assetBibleVoiceCount > 0) && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                      <Palette className="h-3 w-3" />
                      已联动资产圣经全局音色
                    </span>
                  )}
                  {dirty && (
                    <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-800">
                      有未保存修改
                    </span>
                  )}
                </div>
                <p className="truncate text-xs text-slate-500">
                  第 {chapterNum} 章{chapterTitle ? ` · ${chapterTitle}` : ""}
                </p>
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleRequestRefresh}
              disabled={loading || analyzing || savingScript || rendering}
              className="rounded-lg border border-slate-200 p-1.5 text-slate-500 transition hover:bg-shell hover:text-ink disabled:opacity-50"
              title="刷新台本与音频状态"
              aria-label="刷新台本与音频状态"
            >
              <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              type="button"
              onClick={handleRequestClose}
              className="rounded-lg border border-slate-200 p-1.5 text-slate-500 transition hover:bg-shell hover:text-ink"
              title="关闭"
              aria-label="关闭广播剧工坊"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Inline Unsaved-Changes Confirmation Bar */}
        {pendingGuardAction && dirty && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-200 bg-amber-50 px-6 py-2.5 text-xs text-amber-900"
          >
            <div className="flex items-center gap-2 font-medium">
              <AlertCircle className="h-4 w-4 shrink-0 text-amber-700" />
              <span>
                {pendingGuardAction === "close"
                  ? "有未保存的广播剧台本/配音修改，确认放弃？"
                  : pendingGuardAction === "refresh"
                  ? "有未保存的广播剧台本/配音修改，刷新将丢弃当前改动？"
                  : "有未保存的广播剧台本/配音修改，重新分析将覆盖当前改动？"}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {pendingGuardAction === "close" && (
                <>
                  <button
                    type="button"
                    onClick={() => void handleSaveAndClose()}
                    disabled={savingScript}
                    className="inline-flex items-center gap-1 rounded-lg bg-accent px-3 py-1 text-xs font-semibold text-white transition hover:bg-accent/90 disabled:opacity-50"
                  >
                    {savingScript && <Loader2 className="h-3 w-3 animate-spin" />}
                    保存并关闭
                  </button>
                  <button
                    type="button"
                    onClick={handleForceClose}
                    disabled={savingScript}
                    className="rounded-lg border border-rose-200 bg-white px-3 py-1 text-xs font-semibold text-rose-700 transition hover:bg-rose-50 disabled:opacity-50"
                  >
                    放弃并关闭
                  </button>
                  <button
                    type="button"
                    onClick={() => setPendingGuardAction(null)}
                    disabled={savingScript}
                    className="rounded-lg bg-amber-600 px-3 py-1 text-xs font-semibold text-white transition hover:bg-amber-700 disabled:opacity-50"
                  >
                    继续编辑
                  </button>
                </>
              )}
              {pendingGuardAction === "refresh" && (
                <>
                  <button
                    type="button"
                    onClick={handleConfirmRefresh}
                    className="rounded-lg border border-rose-200 bg-white px-3 py-1 text-xs font-semibold text-rose-700 transition hover:bg-rose-50"
                  >
                    放弃修改并刷新
                  </button>
                  <button
                    type="button"
                    onClick={() => setPendingGuardAction(null)}
                    className="rounded-lg bg-amber-600 px-3 py-1 text-xs font-semibold text-white transition hover:bg-amber-700"
                  >
                    取消
                  </button>
                </>
              )}
              {pendingGuardAction === "analyze" && (
                <>
                  <button
                    type="button"
                    onClick={handleConfirmAnalyze}
                    className="rounded-lg border border-rose-200 bg-white px-3 py-1 text-xs font-semibold text-rose-700 transition hover:bg-rose-50"
                  >
                    放弃修改并重新分析
                  </button>
                  <button
                    type="button"
                    onClick={() => setPendingGuardAction(null)}
                    className="rounded-lg bg-amber-600 px-3 py-1 text-xs font-semibold text-white transition hover:bg-amber-700"
                  >
                    取消
                  </button>
                </>
              )}
            </div>
          </div>
        )}

        {/* Sticky Top Action Bar */}
        <div className="border-b border-slate-200 bg-paper/50 px-6 py-3.5">
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              onClick={handleRequestAnalyze}
              disabled={analyzing || savingScript || rendering}
              className="inline-flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-4 py-2 text-sm font-semibold text-ink shadow-sm transition hover:bg-shell disabled:cursor-not-allowed disabled:opacity-50"
            >
              {analyzing ? (
                <Loader2 className="h-4 w-4 animate-spin text-accent" />
              ) : (
                <Sparkles className="h-4 w-4 text-accent" />
              )}
              {analyzing ? "正在切分台本与判别情绪..." : "分析台本与分配音色"}
            </button>

            {script && (
              <button
                type="button"
                onClick={() => void handleSaveScript()}
                disabled={!dirty || savingScript || analyzing || rendering}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-sm font-semibold text-ink shadow-sm transition hover:bg-shell disabled:cursor-not-allowed disabled:opacity-50"
              >
                {savingScript ? (
                  <Loader2 className="h-4 w-4 animate-spin text-accent" />
                ) : (
                  <Save className="h-4 w-4 text-accent" />
                )}
                {savingScript ? "保存中..." : "保存台本"}
              </button>
            )}

            <button
              type="button"
              onClick={handleRenderAudio}
              disabled={rendering || analyzing || savingScript || lines.length === 0}
              className="inline-flex items-center gap-2 rounded-xl bg-accent px-4 py-2 text-sm font-semibold text-white shadow-sm transition hover:bg-accent/90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {rendering ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Volume2 className="h-4 w-4" />
              )}
              {rendering ? "正在合成多角色 MP3..." : "合成多角色 MP3"}
            </button>

            {lines.length > 0 && (
              <div className="ml-auto hidden items-center gap-2 text-xs text-slate-500 sm:flex">
                <span className="rounded-full bg-white px-2.5 py-1 ring-1 ring-slate-200">
                  共 {lines.length} 句（旁白 {narrationCount} / 对白 {dialogueCount}）
                </span>
              </div>
            )}
          </div>

          {/* Asset Bible Voice Sync Controls */}
          <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200/80 bg-white/80 px-3 py-2 text-xs">
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-ink select-none">
              <input
                type="checkbox"
                checked={syncToAssetBible}
                onChange={(e) => setSyncToAssetBible(e.target.checked)}
                disabled={rendering}
                className="h-3.5 w-3.5 rounded border-slate-300 accent-accent"
              />
              <span className="font-medium">同时写回全局资产圣经</span>
              <span className="hidden text-[11px] text-slate-400 sm:inline">
                （后续章节自动沿用角色音色）
              </span>
            </label>

            {script && (
              <button
                type="button"
                onClick={handleSyncVoicesToAssetBible}
                disabled={syncingAssetBible || analyzing || rendering}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-semibold text-ink transition hover:border-accent/40 hover:bg-shell disabled:opacity-50"
              >
                {syncingAssetBible ? (
                  <Loader2 className="h-3 w-3 animate-spin text-accent" />
                ) : (
                  <Save className="h-3 w-3 text-accent" />
                )}
                {syncingAssetBible ? "同步中..." : "保存音色到资产圣经"}
              </button>
            )}
          </div>

          {/* Audio Player Bar */}
          {resolvedAudioSrc && (
            <div className="mt-3 rounded-2xl border border-accent/20 bg-white p-3.5 shadow-sm">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="inline-flex items-center gap-1 rounded-full bg-accent/10 px-2.5 py-0.5 text-xs font-semibold text-accent">
                    <Volume2 className="h-3.5 w-3.5" />
                    广播剧音频已就绪
                  </span>
                  {durationLabel && (
                    <span className="inline-flex items-center gap-1 text-xs text-slate-500">
                      <Clock className="h-3.5 w-3.5" />
                      时长 {durationLabel}
                    </span>
                  )}
                  {lines.length > 0 && (
                    <span className="text-xs text-slate-400">
                      · {lines.length} 句台词
                    </span>
                  )}
                </div>

                <a
                  href={resolvedAudioSrc}
                  download={`novel-${novelId}-ch${chapterNum}-audio-drama.mp3`}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-shell/60 px-2.5 py-1 text-xs font-medium text-ink transition hover:border-accent/40 hover:bg-accent/5 hover:text-accent"
                >
                  <Download className="h-3.5 w-3.5" />
                  下载 MP3
                </a>
              </div>
              <audio
                key={resolvedAudioSrc}
                controls
                preload="metadata"
                src={resolvedAudioSrc}
                className="h-9 w-full"
              />
            </div>
          )}
        </div>

        {/* Scrollable Content */}
        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5 text-sm">
          {/* Error Banner */}
          {error && (
            <div className="flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <div className="flex-1 leading-relaxed">{error}</div>
            </div>
          )}

          {/* Notice Banner */}
          {notice && (
            <div className="flex items-start gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 text-xs text-emerald-800">
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
              <div className="flex-1 leading-relaxed">{notice}</div>
            </div>
          )}

          {/* Initial Loading State */}
          {loading && !script && (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-slate-50/60 py-16 text-slate-500">
              <Loader2 className="mb-2.5 h-6 w-6 animate-spin text-accent" />
              <p className="text-xs">正在加载本章广播剧台本与配音状态...</p>
            </div>
          )}

          {/* Empty State */}
          {!loading && !script && (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-paper/40 px-6 py-14 text-center">
              <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-accent/10 text-accent">
                <Mic className="h-6 w-6" />
              </div>
              <h3 className="text-sm font-semibold text-ink">
                尚未生成第 {chapterNum} 章广播剧台本
              </h3>
              <p className="mt-1.5 max-w-md text-xs leading-relaxed text-slate-500">
                系统将自动拆解本章旁白与角色对白，结合角色性格与情绪强度分配多角色{" "}
                <code className="whitespace-nowrap rounded bg-white px-1 py-0.5 text-[11px] ring-1 ring-slate-200">
                  edge-tts
                </code>{" "}
                中文音色，支持自由微调后再合成完整 MP3。
              </p>
              <button
                type="button"
                onClick={handleAnalyzeScript}
                disabled={analyzing}
                className="mt-5 inline-flex items-center gap-2 rounded-xl bg-accent px-5 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-accent/90 disabled:opacity-50"
              >
                {analyzing ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Sparkles className="h-4 w-4" />
                )}
                {analyzing ? "正在分析台本..." : "开始分析台本与分配音色"}
              </button>
            </div>
          )}

          {/* Voice Cast Section */}
          {script && (
            <section className="rounded-2xl border border-slate-200 bg-white p-4">
              <div className="mb-3 flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Users className="h-4 w-4 text-accent" />
                  <h3 className="text-sm font-semibold text-ink">
                    角色配音卡 (Voice Cast · {castList.length} 人)
                  </h3>
                </div>
                <span className="flex items-center gap-1 text-[11px] text-slate-400">
                  <SlidersHorizontal className="h-3 w-3" />
                  切换音色将同步更新全部对应台词
                </span>
              </div>

              {castList.length === 0 ? (
                <p className="text-xs text-slate-400">暂无角色配音分配</p>
              ) : (
                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  {castList.map((member) => {
                    const isNarrator =
                      member.speaker === "旁白" ||
                      member.speaker.toLowerCase() === "narrator";
                    const lineCountForSpeaker = lines.filter(
                      (l) => l.speaker === member.speaker
                    ).length;

                    return (
                      <div
                        key={member.speaker}
                        className="flex flex-col justify-between gap-2 rounded-xl border border-slate-200/80 bg-shell/40 p-3 transition hover:border-accent/30"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex items-center gap-1.5">
                              <span className="truncate font-semibold text-ink">
                                {member.speaker}
                              </span>
                              <span
                                className={`rounded-full px-1.5 py-0.5 text-[10px] font-medium ${
                                  isNarrator
                                    ? "bg-slate-200/80 text-slate-700"
                                    : "bg-accent/10 text-accent"
                                }`}
                              >
                                {isNarrator ? "旁白" : "角色"}
                              </span>
                            </div>
                            {member.role_hint && (
                              <p className="mt-0.5 line-clamp-2 text-[11px] leading-relaxed text-slate-500">
                                {member.role_hint}
                              </p>
                            )}
                          </div>
                          <span className="shrink-0 rounded-md bg-white px-1.5 py-0.5 text-[10px] text-slate-500 ring-1 ring-slate-200">
                            {lineCountForSpeaker} 句
                          </span>
                        </div>

                        <select
                          aria-label={`${member.speaker} 配音音色`}
                          value={member.voice}
                          onChange={(e) =>
                            handleCastVoiceChange(member.speaker, e.target.value)
                          }
                          className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-ink outline-none transition focus:border-accent focus:ring-1 focus:ring-accent/30"
                        >
                          {!voices.some((v) => v.id === member.voice) &&
                            member.voice && (
                              <option value={member.voice}>{member.voice}</option>
                            )}
                          {voices.map((v) => (
                            <option key={v.id} value={v.id}>
                              {v.label}
                            </option>
                          ))}
                        </select>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          )}

          {/* Dialogue Timeline Section */}
          {script && (
            <section className="rounded-2xl border border-slate-200 bg-white p-4">
              <div className="mb-3 flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <MessageSquareText className="h-4 w-4 text-accent" />
                  <h3 className="text-sm font-semibold text-ink">
                    分角色台本时间线 ({lines.length} 句)
                  </h3>
                </div>
                <span className="text-[11px] text-slate-400">
                  可直接微调说话人、情绪与台词后合成 MP3
                </span>
              </div>

              {lines.length === 0 ? (
                <p className="py-6 text-center text-xs text-slate-400">
                  当前台本暂无台词条目
                </p>
              ) : (
                <div className="space-y-2.5">
                  {lines.map((line, idx) => {
                    const narration = isNarrationLine(line);
                    const emotionKey = normalizeEmotion(line.emotion);
                    const emotionStyle = EMOTION_META[emotionKey];

                    return (
                      <div
                        key={line.line_id ?? idx}
                        className={`rounded-xl border p-3 transition ${
                          narration
                            ? "border-slate-200/80 bg-slate-50/70"
                            : "border-slate-200 bg-white hover:border-accent/30"
                        }`}
                      >
                        {/* Meta Row */}
                        <div className="mb-2 flex flex-wrap items-center gap-2">
                          <span className="font-mono text-[11px] font-semibold text-slate-400">
                            #{String(idx + 1).padStart(2, "0")}
                          </span>

                          <span
                            className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                              narration
                                ? "bg-slate-200/80 text-slate-700"
                                : "bg-accent/10 text-accent"
                            }`}
                          >
                            {narration ? "旁白" : "对白"}
                          </span>

                          {/* Speaker Selector */}
                          <select
                            aria-label={`第 ${idx + 1} 句说话人`}
                            value={line.speaker}
                            onChange={(e) =>
                              handleLineSpeakerChange(idx, e.target.value)
                            }
                            className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-ink outline-none transition focus:border-accent focus:ring-1 focus:ring-accent/30"
                          >
                            {speakerOptions.map((sp) => (
                              <option key={sp} value={sp}>
                                {sp}
                              </option>
                            ))}
                          </select>

                          {/* Emotion Selector + Colored Tag */}
                          <div className="flex items-center gap-1.5">
                            <select
                              aria-label={`第 ${idx + 1} 句情绪`}
                              value={emotionKey}
                              onChange={(e) =>
                                handleLineEmotionChange(
                                  idx,
                                  e.target.value as EmotionKey
                                )
                              }
                              className={`rounded-lg border px-2 py-1 text-xs font-medium outline-none transition focus:ring-1 focus:ring-accent/30 ${emotionStyle.selectCls}`}
                            >
                              {EMOTION_KEYS.map((key) => (
                                <option key={key} value={key}>
                                  {EMOTION_META[key].label} ({key})
                                </option>
                              ))}
                            </select>

                            <span
                              className={`hidden rounded-full px-2 py-0.5 text-[10px] font-medium ring-1 sm:inline-flex ${emotionStyle.badgeCls}`}
                            >
                              {emotionStyle.label}
                            </span>
                          </div>

                          {line.voice && (
                            <span className="ml-auto hidden truncate text-[10px] text-slate-400 md:inline">
                              {line.voice}
                            </span>
                          )}
                        </div>

                        {/* Line Text */}
                        <textarea
                          rows={Math.min(
                            4,
                            Math.max(1, Math.ceil((line.text?.length ?? 0) / 36))
                          )}
                          value={line.text}
                          onChange={(e) =>
                            handleLineTextChange(idx, e.target.value)
                          }
                          placeholder="输入台词或旁白正文..."
                          className="w-full resize-y rounded-lg border border-transparent bg-transparent px-2 py-1 text-sm leading-relaxed text-ink outline-none transition hover:border-slate-200 hover:bg-white focus:border-accent focus:bg-white focus:ring-1 focus:ring-accent/20"
                        />
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          )}
        </div>
      </div>
    </div>,
    document.body
  );
}
