"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Palette,
  RefreshCw,
  Save,
  Lock,
  Unlock,
  Headphones,
  Clapperboard,
  Presentation,
  Image as ImageIcon,
  Plus,
  Trash2,
  X,
  Loader2,
  AlertCircle,
  CheckCircle2,
  Sparkles,
  Camera,
  Users,
  MapPin,
  ShieldCheck,
  ShieldAlert,
  ArrowRight,
  Mic,
  Package,
  Download,
  Layers,
  Archive,
  Upload,
  Volume2,
} from "lucide-react";
import { api, API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";
import { subscribeTaskProgress } from "@/lib/use-task-stream";

export interface CharacterAsset {
  name: string;
  role: string;
  gender: string;
  voice: string;
  default_emotion: string;
  voice_notes: string;
  appearance_prompt: string;
  reference_image: string | null;
  reference_audio?: string | null;
  reference_audio_text?: string;
  locked: boolean;
}

export type CharacterAssetEntry = CharacterAsset;

export interface SceneAsset {
  scene_id: string;
  name: string;
  visual_prompt: string;
  mood: string;
  reference_image: string | null;
}

export interface HeroStills {
  cover_image: string | null;
  protagonist_image: string | null;
  world_image: string | null;
  highlight_image: string | null;
}

export interface IPAssetBible {
  novel_id: string;
  visual_style: string;
  aspect_ratio: string;
  narrator_voice: string;
  characters: CharacterAsset[];
  scenes: SceneAsset[];
  hero_stills: HeroStills;
  updated_at: string;
}

export interface ProjectStill {
  rel_path: string;
  filename: string;
  url: string;
  source: "storyboard" | "asset";
  chapter_number: number | null;
  shot_id: number | null;
  label: string;
  camera: string;
  qc_passed: boolean | null;
  size_bytes: number;
}

export interface AvailableVoice {
  id: string;
  name: string;
  gender: string;
  style?: string;
}

export interface AssetBibleStats {
  character_count: number;
  voice_assigned_count: number;
  visual_locked_count: number;
  still_count: number;
  ppt_slots_filled: number;
}

interface AssetBibleApiResponse {
  status?: string;
  asset_bible: IPAssetBible;
  stills?: ProjectStill[];
  available_voices?: AvailableVoice[];
  stats?: AssetBibleStats;
  synced?: {
    voices_updated?: number;
    visuals_updated?: number;
    stills_filled?: number;
  };
}

interface GeneratePortraitResponse {
  status?: string;
  character_name?: string;
  rel_path?: string;
  url?: string;
  generation_mode?: "imagegen" | "offline_card" | string;
  attempts?: number;
  qc_score?: number | null;
  qc_passed?: boolean | null;
  qc_feedback?: string;
  asset_bible?: IPAssetBible;
  stills?: ProjectStill[];
  stats?: AssetBibleStats;
}

interface PortraitFeedback {
  mode: string;
  qcScore: number | null;
  qcPassed: boolean | null;
  qcFeedback?: string;
  attempts?: number;
}

interface BatchAudioDramaQueueResponse {
  status?: string;
  task_id?: string;
  novel_id?: string;
  chapters?: number[];
}

interface TaskPollResponse {
  task_id?: string;
  task_type?: string;
  status?: "pending" | "running" | "completed" | "failed" | "cancelled" | string;
  progress?: number;
  progress_msg?: string;
  result?: string | Record<string, unknown> | null;
  error?: string | null;
}

interface BatchAudioDramaResult {
  status?: string;
  novel_id?: string;
  requested_chapters?: number[];
  completed_chapters?: number[];
  skipped_chapters?: number[];
  failed_chapters?: Array<{ chapter_number: number; error: string }>;
  total_duration_sec?: number;
}

interface ExportBundleSectionMeta {
  included: boolean;
  file_count: number;
}

interface ExportBundleManifest {
  novel_id?: string;
  title?: string;
  exported_at?: string;
  sections?: {
    novel?: ExportBundleSectionMeta;
    asset_bible?: ExportBundleSectionMeta;
    audio_drama?: ExportBundleSectionMeta;
    storyboards?: ExportBundleSectionMeta;
    ppt?: ExportBundleSectionMeta;
  };
  total_files?: number;
  total_bytes?: number;
}

interface ExportBundleResponse {
  status?: string;
  bundle_filename: string;
  download_url: string;
  size_bytes: number;
  manifest?: ExportBundleManifest;
}

const BATCH_POLL_INTERVAL_MS = 1500;
const MAX_REFERENCE_AUDIO_BYTES = 10 * 1024 * 1024;
const ALLOWED_REFERENCE_AUDIO_EXTS = [".wav", ".mp3", ".m4a", ".ogg", ".flac"];

const BUNDLE_SECTION_LABELS: Array<{
  key: keyof NonNullable<ExportBundleManifest["sections"]>;
  label: string;
}> = [
  { key: "novel", label: "小说正文" },
  { key: "asset_bible", label: "资产圣经与剧照" },
  { key: "audio_drama", label: "广播剧音频" },
  { key: "storyboards", label: "漫剧分镜与成片" },
  { key: "ppt", label: "IP 路演 PPT" },
];

function parseTaskResult<T>(raw: TaskPollResponse["result"]): T | null {
  if (!raw) return null;
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? (parsed as T) : null;
    } catch {
      return null;
    }
  }
  if (typeof raw === "object") {
    return raw as T;
  }
  return null;
}

function formatTaskError(raw: string | null | undefined, fallback: string): string {
  if (!raw || !raw.trim()) return fallback;
  const lines = raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  if (lines.length === 0) return fallback;
  const firstLine = lines[0];
  if (firstLine.startsWith("Traceback") && lines.length > 1) {
    return lines[lines.length - 1];
  }
  return firstLine;
}

function formatBundleSize(bytes?: number): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) {
    return "0 B";
  }
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${bytes} B`;
}

export interface AssetBiblePanelProps {
  novelId: string;
  novelTitle?: string;
  onGoToChapters?: () => void;
}

type HeroSlotTarget = "cover" | "world" | "protagonist" | "highlight";

const STYLE_PRESETS = [
  "国风动漫电影级光影",
  "水墨仙侠厚涂",
  "悬疑冷峻电影质感",
  "赛博霓虹暗调",
] as const;

const ASPECT_RATIOS = [
  { value: "9:16", label: "9:16 竖屏漫剧" },
  { value: "16:9", label: "16:9 横屏影视 / PPT" },
  { value: "1:1", label: "1:1 角色定妆卡" },
] as const;

const EMOTION_OPTIONS = [
  { value: "calm", label: "平静 (calm)" },
  { value: "angry", label: "愤怒 (angry)" },
  { value: "sad", label: "悲伤 (sad)" },
  { value: "happy", label: "喜悦 (happy)" },
  { value: "fear", label: "恐惧 (fear)" },
  { value: "whisper", label: "低语 (whisper)" },
  { value: "excited", label: "激动 (excited)" },
  { value: "sarcastic", label: "讽刺 (sarcastic)" },
] as const;

const FALLBACK_VOICES: AvailableVoice[] = [
  { id: "zh-CN-YunxiNeural", name: "云希 · 青年叙事", gender: "男", style: "叙事旁白" },
  { id: "zh-CN-XiaoxiaoNeural", name: "晓晓 · 温柔细腻", gender: "女", style: "情感多变" },
  { id: "zh-CN-YunjianNeural", name: "云健 · 沉稳刚毅", gender: "男", style: "热血硬朗" },
  { id: "zh-CN-YunyangNeural", name: "云扬 · 专业播音", gender: "男", style: "厚重旁白" },
  { id: "zh-CN-XiaoyiNeural", name: "晓伊 · 清脆活泼", gender: "女", style: "少女灵动" },
  { id: "zh-CN-YunxiaNeural", name: "云夏 · 少年清亮", gender: "男", style: "少年感" },
];

const HERO_SLOT_META: Array<{
  target: HeroSlotTarget;
  key: keyof HeroStills;
  title: string;
  pageTag: string;
  hint: string;
  btnLabel: string;
}> = [
  {
    target: "cover",
    key: "cover_image",
    title: "P1 封面主视觉",
    pageTag: "封面",
    hint: "自动嵌入 IP 路演 PPT 首页封面",
    btnLabel: "设为封面",
  },
  {
    target: "world",
    key: "world_image",
    title: "P4 世界观概念图",
    pageTag: "世界观",
    hint: "自动嵌入世界观架构页视觉锚点",
    btnLabel: "设为世界观",
  },
  {
    target: "protagonist",
    key: "protagonist_image",
    title: "P5 主角定妆卡",
    pageTag: "主角",
    hint: "自动嵌入核心人物卡展示页",
    btnLabel: "设为主角",
  },
  {
    target: "highlight",
    key: "highlight_image",
    title: "P8 精彩试读剧照",
    pageTag: "高光",
    hint: "自动嵌入名场面与高光剧情拆解页",
    btnLabel: "设为高光",
  },
];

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

function buildMediaUrl(
  novelId: string,
  pathOrUrl: string,
  cacheBust?: number
): string {
  if (!pathOrUrl) return "";
  let base = "";
  if (/^https?:\/\//i.test(pathOrUrl)) {
    base = pathOrUrl;
  } else if (pathOrUrl.startsWith("/api/")) {
    base = `${API_BASE}${pathOrUrl}`;
  } else {
    base = `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/asset-bible/media?path=${encodeURIComponent(pathOrUrl)}`;
  }
  if (typeof cacheBust === "number") {
    const sep = base.includes("?") ? "&" : "?";
    return `${base}${sep}t=${cacheBust}`;
  }
  return base;
}

function formatPortraitScore(score: number): string {
  return Number.isInteger(score) ? String(score) : score.toFixed(1);
}

function formatFileSize(bytes?: number): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes <= 0) {
    return "";
  }
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${bytes} B`;
}

function formatVoiceLabel(v: AvailableVoice): string {
  const parts = [v.name || v.id];
  if (v.gender) parts.push(v.gender);
  if (v.style) parts.push(v.style);
  return parts.join(" · ");
}

function normalizeBible(raw: IPAssetBible, novelId: string): IPAssetBible {
  return {
    novel_id: raw.novel_id || novelId,
    visual_style: raw.visual_style ?? "",
    aspect_ratio: raw.aspect_ratio || "9:16",
    narrator_voice: raw.narrator_voice ?? "",
    characters: Array.isArray(raw.characters)
      ? raw.characters.map((c) => ({
          name: c.name ?? "",
          role: c.role ?? "",
          gender: c.gender ?? "",
          voice: c.voice ?? "",
          default_emotion: c.default_emotion || "calm",
          voice_notes: c.voice_notes ?? "",
          appearance_prompt: c.appearance_prompt ?? "",
          reference_image: c.reference_image ?? null,
          reference_audio: c.reference_audio ?? null,
          reference_audio_text: c.reference_audio_text ?? "",
          locked: Boolean(c.locked),
        }))
      : [],
    scenes: Array.isArray(raw.scenes)
      ? raw.scenes.map((s, idx) => ({
          scene_id: s.scene_id || `scene_${idx + 1}`,
          name: s.name ?? "",
          visual_prompt: s.visual_prompt ?? "",
          mood: s.mood ?? "",
          reference_image: s.reference_image ?? null,
        }))
      : [],
    hero_stills: {
      cover_image: raw.hero_stills?.cover_image ?? null,
      protagonist_image: raw.hero_stills?.protagonist_image ?? null,
      world_image: raw.hero_stills?.world_image ?? null,
      highlight_image: raw.hero_stills?.highlight_image ?? null,
    },
    updated_at: raw.updated_at ?? "",
  };
}

const inputCls =
  "w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs text-ink outline-none transition focus:border-accent focus:ring-1 focus:ring-accent/30";
const labelCls =
  "mb-1 block text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-500";

export function AssetBiblePanel({
  novelId,
  novelTitle,
  onGoToChapters,
}: AssetBiblePanelProps) {
  const [bible, setBible] = useState<IPAssetBible | null>(null);
  const [stills, setStills] = useState<ProjectStill[]>([]);
  const [voices, setVoices] = useState<AvailableVoice[]>(FALLBACK_VOICES);
  const [serverStats, setServerStats] = useState<AssetBibleStats | null>(null);

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [assigningKey, setAssigningKey] = useState<string | null>(null);
  const [generatingPortraitChar, setGeneratingPortraitChar] = useState<string | null>(null);
  const [portraitBust, setPortraitBust] = useState<Record<string, number>>({});
  const [portraitFeedback, setPortraitFeedback] = useState<Record<string, PortraitFeedback>>({});
  const [uploadingAudioChar, setUploadingAudioChar] = useState<string | null>(null);
  const [deletingAudioChar, setDeletingAudioChar] = useState<string | null>(null);
  const [audioBust, setAudioBust] = useState<Record<string, number>>({});
  const [dirty, setDirty] = useState(false);
  const [hasRemoteUpdate, setHasRemoteUpdate] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Section 5 Card A: Batch Audio Drama state
  const [batchStartChapter, setBatchStartChapter] = useState<string>("");
  const [batchEndChapter, setBatchEndChapter] = useState<string>("");
  const [batchSkipExisting, setBatchSkipExisting] = useState<boolean>(true);
  const [batchUseDecisionGate, setBatchUseDecisionGate] = useState<boolean>(true);
  const [batchRunning, setBatchRunning] = useState<boolean>(false);
  const [batchTaskId, setBatchTaskId] = useState<string | null>(null);
  const [batchProgress, setBatchProgress] = useState<number>(0);
  const [batchProgressMsg, setBatchProgressMsg] = useState<string>("");
  const [batchError, setBatchError] = useState<string | null>(null);
  const [batchResult, setBatchResult] = useState<BatchAudioDramaResult | null>(null);

  // Section 5 Card B: One-Click IP Delivery Bundle state
  const [bundleIncludeNovel, setBundleIncludeNovel] = useState<boolean>(true);
  const [bundleIncludeAudioDrama, setBundleIncludeAudioDrama] = useState<boolean>(true);
  const [bundleIncludeStoryboards, setBundleIncludeStoryboards] = useState<boolean>(true);
  const [bundleIncludePpt, setBundleIncludePpt] = useState<boolean>(true);
  const [bundleAutoGeneratePpt, setBundleAutoGeneratePpt] = useState<boolean>(true);
  const [bundleBuilding, setBundleBuilding] = useState<boolean>(false);
  const [bundleError, setBundleError] = useState<string | null>(null);
  const [bundleResult, setBundleResult] = useState<ExportBundleResponse | null>(null);
  const [bundleTs, setBundleTs] = useState<number>(() => Date.now());

  const loadAbortRef = useRef<AbortController | null>(null);
  const actionAbortRef = useRef<AbortController | null>(null);
  const portraitAbortRef = useRef<AbortController | null>(null);
  const batchAbortRef = useRef<AbortController | null>(null);
  const batchUnsubRef = useRef<(() => void) | null>(null);
  const batchRunSeqRef = useRef<number>(0);
  const audioInputRefs = useRef<Record<string, HTMLInputElement | null>>({});
  const bundleAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const activeNovelIdRef = useRef(novelId);
  activeNovelIdRef.current = novelId;

  const basePath = useMemo(
    () => `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/asset-bible`,
    [novelId]
  );

  const stopBatchAudioPolling = useCallback(() => {
    batchRunSeqRef.current += 1;
    if (batchUnsubRef.current) {
      batchUnsubRef.current();
      batchUnsubRef.current = null;
    }
    batchAbortRef.current?.abort();
    batchAbortRef.current = null;
  }, []);

  const abortAll = useCallback(() => {
    stopBatchAudioPolling();
    loadAbortRef.current?.abort();
    loadAbortRef.current = null;
    actionAbortRef.current?.abort();
    actionAbortRef.current = null;
    portraitAbortRef.current?.abort();
    portraitAbortRef.current = null;
    bundleAbortRef.current?.abort();
    bundleAbortRef.current = null;
  }, [stopBatchAudioPolling]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortAll();
    };
  }, [abortAll]);

  const applyPayload = useCallback(
    (json: AssetBibleApiResponse, reqNovelId: string) => {
      if (json.asset_bible) {
        setBible(normalizeBible(json.asset_bible, reqNovelId));
      }
      if (Array.isArray(json.stills)) {
        setStills(json.stills);
      }
      if (Array.isArray(json.available_voices) && json.available_voices.length > 0) {
        setVoices(json.available_voices);
      }
      if (json.stats) {
        setServerStats(json.stats);
      }
    },
    []
  );

  const loadAssetBible = useCallback(async () => {
    const reqNovelId = novelId;
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    setLoading(true);
    setError(null);
    try {
      const res = await fetch(basePath, {
        signal: controller.signal,
        headers: {
          ...getStoredApiKeysHeader(),
        },
        cache: "no-store",
      });
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeNovelIdRef.current !== reqNovelId
      ) {
        return;
      }
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as AssetBibleApiResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeNovelIdRef.current !== reqNovelId
      ) {
        return;
      }
      applyPayload(json, reqNovelId);
      setDirty(false);
      setHasRemoteUpdate(false);
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setError(e instanceof Error ? e.message : "加载 IP 资产圣经失败");
      }
    } finally {
      if (
        !controller.signal.aborted &&
        mountedRef.current &&
        activeNovelIdRef.current === reqNovelId
      ) {
        setLoading(false);
      }
    }
  }, [basePath, novelId, applyPayload]);

  useEffect(() => {
    abortAll();
    setBible(null);
    setStills([]);
    setServerStats(null);
    setGeneratingPortraitChar(null);
    setPortraitBust({});
    setPortraitFeedback({});
    setUploadingAudioChar(null);
    setDeletingAudioChar(null);
    setAudioBust({});
    setDirty(false);
    setHasRemoteUpdate(false);
    setError(null);
    setNotice(null);
    setBatchStartChapter("");
    setBatchEndChapter("");
    setBatchRunning(false);
    setBatchTaskId(null);
    setBatchProgress(0);
    setBatchProgressMsg("");
    setBatchError(null);
    setBatchResult(null);
    setBundleBuilding(false);
    setBundleError(null);
    setBundleResult(null);
    loadAssetBible();
    return () => {
      abortAll();
    };
  }, [novelId, loadAssetBible, abortAll]);

  // Listen for cross-workshop Asset Bible & novel background task updates
  useEffect(() => {
    const handleRemoteUpdate = (e: Event) => {
      const detail = (e as CustomEvent<{ novelId?: string }>).detail;
      if (!detail || detail.novelId !== novelId) return;
      if (dirtyRef.current) {
        setHasRemoteUpdate(true);
      } else {
        setHasRemoteUpdate(false);
        void loadAssetBible();
      }
    };
    window.addEventListener("ai-novel:asset-bible-updated", handleRemoteUpdate);
    window.addEventListener("ai-novel:novel-updated", handleRemoteUpdate);
    return () => {
      window.removeEventListener(
        "ai-novel:asset-bible-updated",
        handleRemoteUpdate
      );
      window.removeEventListener("ai-novel:novel-updated", handleRemoteUpdate);
    };
  }, [novelId, loadAssetBible]);

  const handleSave = async () => {
    if (!bible) return;
    const reqNovelId = novelId;
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(basePath, {
        method: "PUT",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({ asset_bible: bible }),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as AssetBibleApiResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeNovelIdRef.current !== reqNovelId
      ) {
        return;
      }
      applyPayload(json, reqNovelId);
      setDirty(false);
      setHasRemoteUpdate(false);
      setNotice("IP 资产圣经已保存，广播剧、漫剧分镜与路演 PPT 将自动继承最新配置。");
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setError(e instanceof Error ? e.message : "保存资产圣经失败");
      }
    } finally {
      if (actionAbortRef.current === controller) {
        actionAbortRef.current = null;
      }
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setSaving(false);
      }
    }
  };

  const handleSyncFromWorkshops = async () => {
    const reqNovelId = novelId;
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setSyncing(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${basePath}/sync-from-workshops`, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({ auto_fill_stills: true }),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as AssetBibleApiResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeNovelIdRef.current !== reqNovelId
      ) {
        return;
      }
      applyPayload(json, reqNovelId);
      setDirty(false);
      setHasRemoteUpdate(false);
      const synced = json.synced ?? {};
      const vCount = synced.voices_updated ?? 0;
      const visCount = synced.visuals_updated ?? 0;
      const stillCount = synced.stills_filled ?? 0;
      setNotice(
        `同步完成：更新音色 ${vCount} 项、外貌定妆 ${visCount} 项、自动填充原画槽位 ${stillCount} 个。`
      );
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setError(e instanceof Error ? e.message : "从工坊同步资产失败");
      }
    } finally {
      if (actionAbortRef.current === controller) {
        actionAbortRef.current = null;
      }
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setSyncing(false);
      }
    }
  };

  const handleAssignStill = async (
    relPath: string,
    target: HeroSlotTarget | "character",
    characterName?: string
  ) => {
    const reqNovelId = novelId;
    const actionKey = `${target}:${characterName ?? ""}:${relPath}`;
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setAssigningKey(actionKey);
    setError(null);
    setNotice(null);
    try {
      const payload: Record<string, string> = { rel_path: relPath, target };
      if (characterName) payload.character_name = characterName;

      const res = await fetch(`${basePath}/assign-still`, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as AssetBibleApiResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeNovelIdRef.current !== reqNovelId
      ) {
        return;
      }

      if (dirty && json.asset_bible) {
        // Preserve unsaved local edits while updating the bound slot/reference image
        setBible((prev) => {
          if (!prev) return normalizeBible(json.asset_bible, reqNovelId);
          if (target === "character" && characterName) {
            return {
              ...prev,
              characters: prev.characters.map((c) =>
                c.name === characterName ? { ...c, reference_image: relPath } : c
              ),
            };
          }
          return {
            ...prev,
            hero_stills: {
              ...prev.hero_stills,
              ...(json.asset_bible.hero_stills ?? {}),
            },
          };
        });
      } else {
        applyPayload(json, reqNovelId);
      }

      if (Array.isArray(json.stills)) setStills(json.stills);
      if (json.stats) setServerStats(json.stats);

      const labelMap: Record<HeroSlotTarget, string> = {
        cover: "P1 封面主视觉",
        world: "P4 世界观概念图",
        protagonist: "P5 主角定妆卡",
        highlight: "P8 精彩试读剧照",
      };
      if (target === "character" && characterName) {
        setPortraitBust((prev) => ({ ...prev, [characterName]: Date.now() }));
        setNotice(`已将剧照绑定为角色「${characterName}」的定妆参考图。`);
      } else if (target !== "character") {
        setNotice(`已将剧照设为「${labelMap[target]}」，生成 IP 路演 PPT 时将自动嵌入。`);
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setError(e instanceof Error ? e.message : "分配原画剧照失败");
      }
    } finally {
      if (actionAbortRef.current === controller) {
        actionAbortRef.current = null;
      }
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setAssigningKey(null);
      }
    }
  };

  const handleGeneratePortrait = async (ch: CharacterAsset) => {
    const charName = ch.name?.trim();
    if (!bible || !charName) return;
    const reqNovelId = novelId;
    portraitAbortRef.current?.abort();
    const controller = new AbortController();
    portraitAbortRef.current = controller;

    setGeneratingPortraitChar(ch.name);
    setError(null);
    setNotice(null);
    try {
      const payload: Record<string, unknown> = {
        max_qc_retries: 2,
        use_decision_gate: true,
        allow_offline_card: true,
      };
      if (bible.visual_style.trim()) {
        payload.style = bible.visual_style.trim();
      }
      if (ch.appearance_prompt.trim()) {
        payload.appearance_prompt = ch.appearance_prompt.trim();
      }

      const res = await fetch(
        `${basePath}/characters/${encodeURIComponent(ch.name)}/generate-portrait`,
        {
          method: "POST",
          signal: controller.signal,
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify(payload),
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as GeneratePortraitResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeNovelIdRef.current !== reqNovelId
      ) {
        return;
      }

      const targetName = json.character_name || ch.name;
      if (dirty && json.asset_bible) {
        const normalizedServer = normalizeBible(json.asset_bible, reqNovelId);
        const serverChar = normalizedServer.characters.find(
          (c) => c.name === targetName
        );
        setBible((prev) => {
          if (!prev) return normalizedServer;
          return {
            ...prev,
            characters: prev.characters.map((c) =>
              c.name === targetName
                ? {
                    ...c,
                    reference_image:
                      json.rel_path ||
                      serverChar?.reference_image ||
                      c.reference_image,
                    locked: serverChar ? serverChar.locked : c.locked,
                  }
                : c
            ),
            hero_stills: {
              cover_image:
                prev.hero_stills.cover_image ??
                normalizedServer.hero_stills.cover_image,
              protagonist_image:
                prev.hero_stills.protagonist_image ??
                normalizedServer.hero_stills.protagonist_image,
              world_image:
                prev.hero_stills.world_image ??
                normalizedServer.hero_stills.world_image,
              highlight_image:
                prev.hero_stills.highlight_image ??
                normalizedServer.hero_stills.highlight_image,
            },
            updated_at: normalizedServer.updated_at || prev.updated_at,
          };
        });
        if (Array.isArray(json.stills)) setStills(json.stills);
        if (json.stats) setServerStats(json.stats);
      } else if (json.asset_bible) {
        applyPayload(
          {
            status: json.status,
            asset_bible: json.asset_bible,
            stills: json.stills,
            stats: json.stats,
          },
          reqNovelId
        );
      } else {
        if (Array.isArray(json.stills)) setStills(json.stills);
        if (json.stats) setServerStats(json.stats);
      }

      const bustTs = Date.now();
      setPortraitBust((prev) => ({
        ...prev,
        [ch.name]: bustTs,
        [targetName]: bustTs,
      }));

      const mode = json.generation_mode || "imagegen";
      const qcScore = typeof json.qc_score === "number" ? json.qc_score : null;
      const qcPassed = typeof json.qc_passed === "boolean" ? json.qc_passed : null;
      setPortraitFeedback((prev) => ({
        ...prev,
        [ch.name]: {
          mode,
          qcScore,
          qcPassed,
          qcFeedback: json.qc_feedback || "",
          attempts: typeof json.attempts === "number" ? json.attempts : undefined,
        },
      }));

      if (mode === "offline_card") {
        setNotice(
          `已为角色「${targetName}」生成离线定妆立绘卡并锁定参考图，漫剧生图将自动注入保持不换脸。`
        );
      } else if (qcScore !== null) {
        const passText =
          qcPassed === true ? " · 通过" : qcPassed === false ? " · 待优" : "";
        setNotice(
          `角色「${targetName}」定妆照生成完成（d1 质检 ${formatPortraitScore(qcScore)} 分${passText}），已锁定参考图并在漫剧生图时自动注入。`
        );
      } else {
        setNotice(
          `角色「${targetName}」定妆照生成完成并已锁定参考图，漫剧分镜生图将自动注入保持一致性。`
        );
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setError(
          e instanceof Error
            ? `生成角色「${ch.name}」定妆照失败：${e.message}`
            : `生成角色「${ch.name}」定妆照失败`
        );
      }
    } finally {
      if (portraitAbortRef.current === controller) {
        portraitAbortRef.current = null;
      }
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setGeneratingPortraitChar(null);
      }
    }
  };

  const handleUploadReferenceAudio = async (
    ch: CharacterAsset,
    idx: number,
    file: File
  ) => {
    const charName = ch.name?.trim();
    if (!bible || !charName) return;
    const reqNovelId = novelId;

    if (file.size > MAX_REFERENCE_AUDIO_BYTES) {
      setError(
        `参考音频不能超过 10 MB（当前文件为 ${formatFileSize(file.size) || `${file.size} B`}），请裁剪为 5–15 秒清晰人声后重试。`
      );
      return;
    }

    const lowerName = file.name.toLowerCase();
    const hasValidExt = ALLOWED_REFERENCE_AUDIO_EXTS.some((ext) =>
      lowerName.endsWith(ext)
    );
    if (!hasValidExt) {
      setError(
        "参考音频格式不支持，请上传 .wav、.mp3、.m4a、.ogg 或 .flac 音频文件。"
      );
      return;
    }

    setUploadingAudioChar(ch.name);
    setError(null);
    setNotice(null);
    try {
      const res = await api.uploadCharacterReferenceAudio(
        reqNovelId,
        ch.name,
        file,
        ch.reference_audio_text ?? ""
      );
      if (!mountedRef.current || activeNovelIdRef.current !== reqNovelId) {
        return;
      }

      const targetName = res.character_name || ch.name;
      if (dirty && res.asset_bible) {
        const normalizedServer = normalizeBible(res.asset_bible, reqNovelId);
        const serverChar = normalizedServer.characters.find(
          (c) => c.name === targetName
        );
        setBible((prev) => {
          if (!prev) return normalizedServer;
          return {
            ...prev,
            characters: prev.characters.map((c, i) =>
              i === idx || c.name === targetName
                ? {
                    ...c,
                    reference_audio:
                      res.reference_audio ||
                      serverChar?.reference_audio ||
                      c.reference_audio ||
                      null,
                    reference_audio_text:
                      res.reference_audio_text ??
                      serverChar?.reference_audio_text ??
                      c.reference_audio_text ??
                      "",
                  }
                : c
            ),
            updated_at: normalizedServer.updated_at || prev.updated_at,
          };
        });
        if (Array.isArray(res.stills)) setStills(res.stills);
        if (res.stats) setServerStats(res.stats);
      } else if (res.asset_bible) {
        applyPayload(
          {
            status: res.status,
            asset_bible: res.asset_bible,
            stills: res.stills,
            stats: res.stats,
          },
          reqNovelId
        );
      } else {
        setBible((prev) => {
          if (!prev) return prev;
          return {
            ...prev,
            characters: prev.characters.map((c, i) =>
              i === idx || c.name === targetName
                ? {
                    ...c,
                    reference_audio: res.reference_audio || c.reference_audio || null,
                    reference_audio_text:
                      res.reference_audio_text ?? c.reference_audio_text ?? "",
                  }
                : c
            ),
          };
        });
      }

      const bustTs = Date.now();
      setAudioBust((prev) => ({
        ...prev,
        [ch.name]: bustTs,
        [targetName]: bustTs,
      }));
      const sizeHint = formatFileSize(res.size_bytes ?? file.size);
      setNotice(
        `已为角色「${targetName}」上传克隆参考音色${sizeHint ? `（${sizeHint}）` : ""}，启用外部克隆 TTS 时将自动复用该声纹。`
      );
    } catch (e) {
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setError(
          e instanceof Error
            ? `上传角色「${ch.name}」参考音频失败：${e.message}`
            : `上传角色「${ch.name}」参考音频失败`
        );
      }
    } finally {
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setUploadingAudioChar(null);
      }
    }
  };

  const handleDeleteReferenceAudio = async (ch: CharacterAsset, idx: number) => {
    const charName = ch.name?.trim();
    if (!bible || !charName) return;
    const reqNovelId = novelId;

    setDeletingAudioChar(ch.name);
    setError(null);
    setNotice(null);
    try {
      const res = await api.deleteCharacterReferenceAudio(reqNovelId, ch.name);
      if (!mountedRef.current || activeNovelIdRef.current !== reqNovelId) {
        return;
      }

      const targetName = res.character_name || ch.name;
      if (dirty && res.asset_bible) {
        const normalizedServer = normalizeBible(res.asset_bible, reqNovelId);
        setBible((prev) => {
          if (!prev) return normalizedServer;
          return {
            ...prev,
            characters: prev.characters.map((c, i) =>
              i === idx || c.name === targetName
                ? { ...c, reference_audio: null, reference_audio_text: "" }
                : c
            ),
            updated_at: normalizedServer.updated_at || prev.updated_at,
          };
        });
        if (Array.isArray(res.stills)) setStills(res.stills);
        if (res.stats) setServerStats(res.stats);
      } else if (res.asset_bible) {
        applyPayload(
          {
            status: res.status,
            asset_bible: res.asset_bible,
            stills: res.stills,
            stats: res.stats,
          },
          reqNovelId
        );
      } else {
        setBible((prev) => {
          if (!prev) return prev;
          return {
            ...prev,
            characters: prev.characters.map((c, i) =>
              i === idx || c.name === targetName
                ? { ...c, reference_audio: null, reference_audio_text: "" }
                : c
            ),
          };
        });
      }
      setNotice(`已清除角色「${targetName}」的克隆参考音色。`);
    } catch (e) {
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setError(
          e instanceof Error
            ? `清除角色「${ch.name}」参考音频失败：${e.message}`
            : `清除角色「${ch.name}」参考音频失败`
        );
      }
    } finally {
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setDeletingAudioChar(null);
      }
    }
  };

  const updateBible = (updater: (prev: IPAssetBible) => IPAssetBible) => {
    setBible((prev) => (prev ? updater(prev) : prev));
    setDirty(true);
  };

  const updateCharacter = (
    idx: number,
    patch: Partial<CharacterAsset>
  ) => {
    updateBible((prev) => ({
      ...prev,
      characters: prev.characters.map((c, i) =>
        i === idx ? { ...c, ...patch } : c
      ),
    }));
  };

  const updateScene = (idx: number, patch: Partial<SceneAsset>) => {
    updateBible((prev) => ({
      ...prev,
      scenes: prev.scenes.map((s, i) => (i === idx ? { ...s, ...patch } : s)),
    }));
  };

  const handleAddScene = () => {
    updateBible((prev) => ({
      ...prev,
      scenes: [
        ...prev.scenes,
        {
          scene_id: `scene_${Date.now().toString(36)}`,
          name: "",
          mood: "",
          visual_prompt: "",
          reference_image: null,
        },
      ],
    }));
  };

  const handleRemoveScene = (idx: number) => {
    updateBible((prev) => ({
      ...prev,
      scenes: prev.scenes.filter((_, i) => i !== idx),
    }));
  };

  const handleClearHeroSlot = (slotKey: keyof HeroStills) => {
    updateBible((prev) => ({
      ...prev,
      hero_stills: {
        ...prev.hero_stills,
        [slotKey]: null,
      },
    }));
  };

  const handleBatchRenderAudioDrama = async () => {
    const reqNovelId = novelId;
    setBatchError(null);
    setBatchResult(null);

    // Parse optional chapter range
    const startRaw = batchStartChapter.trim();
    const endRaw = batchEndChapter.trim();
    let chapters: number[] = [];

    if (startRaw || endRaw) {
      const startNum = startRaw ? Number.parseInt(startRaw, 10) : 1;
      const endNum = endRaw ? Number.parseInt(endRaw, 10) : startNum;
      if (
        !Number.isInteger(startNum) ||
        !Number.isInteger(endNum) ||
        startNum < 1 ||
        endNum < 1 ||
        (startRaw && !/^\d+$/.test(startRaw)) ||
        (endRaw && !/^\d+$/.test(endRaw))
      ) {
        setBatchError("请输入有效的正整数章节范围，或留空以自动处理全部已写章节。");
        return;
      }
      if (startNum > endNum) {
        setBatchError("起始章不能大于结束章，请检查章节范围。");
        return;
      }
      if (endNum - startNum + 1 > 500) {
        setBatchError("单次批量范围建议不超过 500 章，请分段提交。");
        return;
      }
      chapters = Array.from(
        { length: endNum - startNum + 1 },
        (_, i) => startNum + i
      );
    }

    stopBatchAudioPolling();
    const runSeq = batchRunSeqRef.current;
    const controller = new AbortController();
    batchAbortRef.current = controller;

    setBatchRunning(true);
    setBatchTaskId(null);
    setBatchProgress(0.02);
    setBatchProgressMsg("正在提交整卷多角色广播剧批量合成任务...");

    const isStale = () =>
      controller.signal.aborted ||
      !mountedRef.current ||
      activeNovelIdRef.current !== reqNovelId ||
      batchRunSeqRef.current !== runSeq;

    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(reqNovelId)}/audio-drama/batch-render`,
        {
          method: "POST",
          signal: controller.signal,
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            chapters,
            skip_existing: batchSkipExisting,
            use_decision_gate: batchUseDecisionGate,
            async_mode: true,
          }),
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const queued = (await res.json()) as BatchAudioDramaQueueResponse;
      if (isStale()) return;

      const taskId = queued.task_id ? String(queued.task_id) : "";
      if (!taskId) {
        throw new Error("批量广播剧任务提交成功，但未返回有效的 task_id");
      }

      setBatchTaskId(taskId);
      setBatchProgress(0.05);
      const countHint =
        Array.isArray(queued.chapters) && queued.chapters.length > 0
          ? `共 ${queued.chapters.length} 章，`
          : "";
      setBatchProgressMsg(`任务已入队（${countHint}正在准备合成）...`);

      batchUnsubRef.current = subscribeTaskProgress(taskId, {
        pollIntervalMs: BATCH_POLL_INTERVAL_MS,
        onUpdate: (task) => {
          if (isStale()) return;
          if (typeof task.progress === "number" && Number.isFinite(task.progress)) {
            setBatchProgress(Math.max(0, Math.min(1, task.progress)));
          }
          if (typeof task.progress_msg === "string" && task.progress_msg.trim()) {
            setBatchProgressMsg(task.progress_msg);
          }
        },
        onDone: (task) => {
          if (isStale()) return;
          batchUnsubRef.current = null;

          if (task.status === "completed") {
            const parsed = parseTaskResult<BatchAudioDramaResult>(task.result);
            setBatchProgress(1);
            setBatchRunning(false);
            setBatchTaskId(null);
            setBatchResult(
              parsed ?? {
                completed_chapters: [],
                skipped_chapters: [],
                failed_chapters: [],
                total_duration_sec: 0,
              }
            );
            return;
          }

          setBatchRunning(false);
          setBatchTaskId(null);
          setBatchError(
            task.status === "cancelled"
              ? "整卷广播剧批量生成任务已被取消。"
              : formatTaskError(task.error, "整卷广播剧批量生成失败")
          );
        },
        onError: (pollErr) => {
          if (isStale()) return;
          batchUnsubRef.current = null;
          setBatchRunning(false);
          setBatchTaskId(null);
          setBatchError(
            pollErr instanceof Error
              ? `查询批量广播剧任务进度失败：${pollErr.message}`
              : "查询批量广播剧任务进度失败"
          );
        },
      });
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (
        mountedRef.current &&
        activeNovelIdRef.current === reqNovelId &&
        batchRunSeqRef.current === runSeq
      ) {
        setBatchRunning(false);
        setBatchTaskId(null);
        setBatchError(
          e instanceof Error ? e.message : "提交整卷广播剧批量合成任务失败"
        );
      }
    }
  };

  const handleExportBundle = async () => {
    const reqNovelId = novelId;
    bundleAbortRef.current?.abort();
    const controller = new AbortController();
    bundleAbortRef.current = controller;

    setBundleBuilding(true);
    setBundleError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(reqNovelId)}/export-bundle`,
        {
          method: "POST",
          signal: controller.signal,
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            include_novel: bundleIncludeNovel,
            include_audio_drama: bundleIncludeAudioDrama,
            include_storyboards: bundleIncludeStoryboards,
            include_ppt: bundleIncludePpt,
            auto_generate_ppt: bundleIncludePpt ? bundleAutoGeneratePpt : false,
          }),
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as ExportBundleResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeNovelIdRef.current !== reqNovelId
      ) {
        return;
      }
      setBundleResult(json);
      setBundleTs(Date.now());
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setBundleError(
          e instanceof Error ? e.message : "打包 IP 交付压缩包失败"
        );
      }
    } finally {
      if (bundleAbortRef.current === controller) {
        bundleAbortRef.current = null;
      }
      if (mountedRef.current && activeNovelIdRef.current === reqNovelId) {
        setBundleBuilding(false);
      }
    }
  };

  const computedStats = useMemo<AssetBibleStats>(() => {
    if (!bible) {
      return (
        serverStats ?? {
          character_count: 0,
          voice_assigned_count: 0,
          visual_locked_count: 0,
          still_count: stills.length,
          ppt_slots_filled: 0,
        }
      );
    }
    if (!dirty && serverStats) {
      return serverStats;
    }
    const heroValues = [
      bible.hero_stills.cover_image,
      bible.hero_stills.protagonist_image,
      bible.hero_stills.world_image,
      bible.hero_stills.highlight_image,
    ];
    return {
      character_count: bible.characters.length,
      voice_assigned_count: bible.characters.filter((c) => Boolean(c.voice?.trim())).length,
      visual_locked_count: bible.characters.filter(
        (c) => c.locked && Boolean(c.appearance_prompt?.trim())
      ).length,
      still_count: stills.length,
      ppt_slots_filled: heroValues.filter((v) => Boolean(v?.trim())).length,
    };
  }, [bible, dirty, serverStats, stills.length]);

  const portraitsReady = useMemo(
    () =>
      bible?.characters.filter((c) => Boolean(c.reference_image?.trim())).length ??
      0,
    [bible]
  );

  const getBoundSlotTags = (relPath: string): string[] => {
    if (!bible) return [];
    const tags: string[] = [];
    if (bible.hero_stills.cover_image === relPath) tags.push("P1 封面");
    if (bible.hero_stills.world_image === relPath) tags.push("P4 世界观");
    if (bible.hero_stills.protagonist_image === relPath) tags.push("P5 主角");
    if (bible.hero_stills.highlight_image === relPath) tags.push("P8 试读");
    return tags;
  };

  if (loading && !bible) {
    return (
      <div className="rounded-[20px] border border-slate-200 bg-white p-12 text-center shadow-sm">
        <Loader2 className="mx-auto mb-3 h-6 w-6 animate-spin text-accent" />
        <p className="text-sm font-medium text-ink">正在加载 IP 资产圣经...</p>
        <p className="mt-1 text-xs text-slate-500">
          汇总全书角色音色、漫剧定妆锚点与项目剧照池
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {/* Top Header & Cross-Workshop Status Strip */}
      <section className="rounded-[20px] border border-slate-200 bg-white p-5 shadow-sm">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-accent/10 text-accent">
                <Palette className="h-5 w-5" />
              </span>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-base font-semibold text-ink">
                    IP 资产圣经 · 跨工坊统一资产中心
                  </h2>
                  {dirty && (
                    <span className="inline-flex items-center rounded-full bg-amber-50 px-2.5 py-0.5 text-[11px] font-semibold text-amber-800 ring-1 ring-amber-200">
                      有未保存修改
                    </span>
                  )}
                </div>
                <p className="mt-0.5 text-xs text-slate-500">
                  {novelTitle ? `《${novelTitle}》` : `项目 ${novelId}`} · 一次锁定全书音色、跨镜外貌定妆与路演原画，自动贯通广播剧 / 漫剧 / IP PPT 三大工坊
                </p>
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={loadAssetBible}
              disabled={loading || saving || syncing}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-600 transition hover:bg-shell hover:text-ink disabled:opacity-50"
              title="重新加载资产圣经"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              刷新
            </button>
            <button
              type="button"
              onClick={handleSyncFromWorkshops}
              disabled={syncing || saving || loading}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-ink transition hover:border-accent/40 hover:bg-shell disabled:opacity-50"
            >
              {syncing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
              ) : (
                <Sparkles className="h-3.5 w-3.5 text-accent" />
              )}
              {syncing ? "正在同步..." : "从广播剧 / 分镜同步"}
            </button>
            <button
              type="button"
              onClick={handleSave}
              disabled={!bible || saving || syncing || hasRemoteUpdate}
              title={
                hasRemoteUpdate
                  ? "资产圣经已在其他工坊更新，请先重新加载或点击下方提示条中的「强制覆盖保存」"
                  : undefined
              }
              className="inline-flex items-center gap-1.5 rounded-xl bg-accent px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-accent/90 disabled:opacity-50"
            >
              {saving ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
              {saving ? "保存中..." : "保存资产圣经"}
            </button>
          </div>
        </div>

        {/* 3 Live Cross-Workshop Status Chips */}
        <div className="mt-4 grid grid-cols-1 gap-2.5 sm:grid-cols-3">
          <div className="flex items-center gap-2.5 rounded-2xl border border-emerald-200/70 bg-emerald-50/50 px-3.5 py-2.5">
            <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-emerald-100/80 text-emerald-700">
              <Headphones className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <p className="text-[11px] font-medium text-emerald-800/80">
                广播剧全局音色
              </p>
              <p className="text-xs font-semibold text-emerald-950">
                {computedStats.voice_assigned_count}/{computedStats.character_count} 角色已锁定
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5 rounded-2xl border border-indigo-200/70 bg-indigo-50/50 px-3.5 py-2.5">
            <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-indigo-100/80 text-indigo-700">
              <Clapperboard className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <p className="text-[11px] font-medium text-indigo-800/80">
                漫剧跨章定妆
              </p>
              <p className="text-xs font-semibold tabular-nums text-indigo-950">
                定妆照 {portraitsReady}/{computedStats.character_count} 已生成
              </p>
              <p className="mt-0.5 text-[11px] tabular-nums text-indigo-700/80">
                文本锚点 {computedStats.visual_locked_count} 已锁定
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5 rounded-2xl border border-amber-200/70 bg-amber-50/50 px-3.5 py-2.5">
            <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-amber-100/80 text-amber-700">
              <Presentation className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <p className="text-[11px] font-medium text-amber-800/80">
                IP 路演原画
              </p>
              <p className="text-xs font-semibold text-amber-950">
                {computedStats.ppt_slots_filled}/4 槽位已挂接
              </p>
            </div>
          </div>
        </div>

        {/* Remote Conflict Protection Banner */}
        {hasRemoteUpdate && dirty && (
          <div
            role="alert"
            className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-950"
          >
            <div className="flex items-start gap-2">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
              <div>
                <p className="font-semibold">
                  资产圣经已在其他工坊更新，当前有未保存修改
                </p>
                <p className="mt-0.5 text-[11px] text-amber-800/90">
                  为避免盲目覆盖其他工坊最新写入的音色或原画，请先重新加载最新资产，或明确点击「强制覆盖保存」。
                </p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => void loadAssetBible()}
                disabled={loading || saving || syncing}
                className="inline-flex items-center gap-1.5 rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-amber-700 disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
                放弃本地修改并重新加载
              </button>
              <button
                type="button"
                onClick={() => void handleSave()}
                disabled={!bible || saving || syncing}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-xs font-semibold text-rose-700 transition hover:bg-rose-50 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" />
                强制覆盖保存
              </button>
            </div>
          </div>
        )}

        {/* Feedback Banners */}
        {error && (
          <div className="mt-4 flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <div className="flex-1 leading-relaxed">{error}</div>
          </div>
        )}
        {notice && (
          <div className="mt-4 flex items-start gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 text-xs text-emerald-800">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
            <div className="flex-1 leading-relaxed">{notice}</div>
          </div>
        )}
      </section>

      {bible && (
        <>
          {/* Section 1: 全局视听定调 */}
          <section className="rounded-[20px] border border-slate-200 bg-white p-5 shadow-sm">
            <div className="mb-4 flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-accent" />
              <h3 className="text-sm font-semibold text-ink">
                一、全局视听定调
              </h3>
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
              {/* Visual style preset */}
              <div className="lg:col-span-2 space-y-2">
                <label className={labelCls} htmlFor="asset-visual-style">
                  视觉风格预设
                </label>
                <input
                  id="asset-visual-style"
                  type="text"
                  value={bible.visual_style}
                  onChange={(e) =>
                    updateBible((prev) => ({
                      ...prev,
                      visual_style: e.target.value,
                    }))
                  }
                  placeholder="例如：国风动漫电影级光影、细腻笔触、高对比体积光"
                  className={inputCls}
                />
                <div className="flex flex-wrap gap-1.5">
                  {STYLE_PRESETS.map((preset) => {
                    const active = bible.visual_style === preset;
                    return (
                      <button
                        key={preset}
                        type="button"
                        onClick={() =>
                          updateBible((prev) => ({
                            ...prev,
                            visual_style: preset,
                          }))
                        }
                        className={`rounded-full border px-2.5 py-1 text-[11px] font-medium transition ${
                          active
                            ? "border-accent bg-accent/10 text-accent"
                            : "border-slate-200 bg-shell/60 text-slate-600 hover:border-accent/40 hover:text-ink"
                        }`}
                      >
                        {preset}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Narrator voice & Aspect ratio */}
              <div className="space-y-3">
                <div>
                  <label className={labelCls} htmlFor="asset-narrator-voice">
                    全局旁白音色
                  </label>
                  <select
                    id="asset-narrator-voice"
                    value={bible.narrator_voice}
                    onChange={(e) =>
                      updateBible((prev) => ({
                        ...prev,
                        narrator_voice: e.target.value,
                      }))
                    }
                    className={inputCls}
                  >
                    <option value="">自动匹配默认旁白</option>
                    {bible.narrator_voice &&
                      !voices.some((v) => v.id === bible.narrator_voice) && (
                        <option value={bible.narrator_voice}>
                          {bible.narrator_voice}
                        </option>
                      )}
                    {voices.map((v) => (
                      <option key={v.id} value={v.id}>
                        {formatVoiceLabel(v)}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <span className={labelCls}>默认画幅</span>
                  <div className="grid grid-cols-3 gap-1.5">
                    {ASPECT_RATIOS.map((ar) => {
                      const selected = bible.aspect_ratio === ar.value;
                      return (
                        <button
                          key={ar.value}
                          type="button"
                          onClick={() =>
                            updateBible((prev) => ({
                              ...prev,
                              aspect_ratio: ar.value,
                            }))
                          }
                          title={ar.label}
                          className={`rounded-xl border px-2 py-1.5 text-center text-xs font-semibold transition ${
                            selected
                              ? "border-accent bg-accent text-white shadow-sm"
                              : "border-slate-200 bg-white text-slate-600 hover:bg-shell hover:text-ink"
                          }`}
                        >
                          {ar.value}
                        </button>
                      );
                    })}
                  </div>
                </div>
              </div>
            </div>
          </section>

          {/* Section 2: 角色资产圣经（跨章音色 + 跨镜定妆） */}
          <section className="rounded-[20px] border border-slate-200 bg-white p-5 shadow-sm">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Users className="h-4 w-4 text-accent" />
                <h3 className="text-sm font-semibold text-ink">
                  二、角色资产圣经（跨章音色 + 跨镜定妆 · {bible.characters.length} 人）
                </h3>
              </div>
              <span className="text-[11px] text-slate-400">
                锁定后的音色与外貌提示词将在后续章节广播剧与漫剧分镜中自动复用
              </span>
            </div>

            {bible.characters.length === 0 ? (
              <div className="rounded-2xl border border-dashed border-slate-200 bg-shell/40 px-6 py-10 text-center">
                <p className="text-xs font-medium text-slate-600">
                  当前尚未同步到角色档案
                </p>
                <p className="mt-1 text-[11px] text-slate-400">
                  可先在「设定」中完善人物，或点击上方「从广播剧 / 分镜同步」自动抽取角色音色与定妆。
                </p>
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                {bible.characters.map((ch, idx) => {
                  const portraitUrl = ch.reference_image
                    ? buildMediaUrl(
                        novelId,
                        ch.reference_image,
                        portraitBust[ch.name] ?? 0
                      )
                    : null;
                  const isBindingChar =
                    assigningKey !== null &&
                    assigningKey.startsWith(`character:${ch.name}:`);
                  const isGeneratingPortrait = generatingPortraitChar === ch.name;
                  const isUploadingAudio = uploadingAudioChar === ch.name;
                  const isDeletingAudio = deletingAudioChar === ch.name;
                  const audioBusy =
                    uploadingAudioChar !== null || deletingAudioChar !== null;
                  const audioRefKey = `${ch.name}-${idx}`;
                  const referenceAudioUrl = ch.reference_audio
                    ? buildMediaUrl(
                        novelId,
                        ch.reference_audio,
                        audioBust[ch.name] ?? 0
                      )
                    : null;
                  const feedback = portraitFeedback[ch.name];

                  return (
                    <article
                      key={`${ch.name}-${idx}`}
                      className={`flex flex-col gap-3 rounded-2xl border p-4 transition ${
                        ch.locked
                          ? "border-accent/30 bg-white shadow-sm"
                          : "border-slate-200 bg-shell/25"
                      }`}
                    >
                      {/* Character Card Header */}
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex min-w-0 items-start gap-3">
                          {portraitUrl ? (
                            <div className="relative h-14 w-14 shrink-0 overflow-hidden rounded-xl border border-emerald-300/80 bg-slate-100 ring-1 ring-emerald-200/70">
                              {/* eslint-disable-next-line @next/next/no-img-element */}
                              <img
                                src={portraitUrl}
                                alt={`${ch.name} 定妆参考图`}
                                className="h-full w-full object-cover"
                              />
                              <button
                                type="button"
                                onClick={() => {
                                  updateCharacter(idx, { reference_image: null });
                                  setPortraitFeedback((prev) => {
                                    if (!(ch.name in prev)) return prev;
                                    const next = { ...prev };
                                    delete next[ch.name];
                                    return next;
                                  });
                                }}
                                title="清空定妆参考图"
                                aria-label={`清空 ${ch.name} 定妆参考图`}
                                className="absolute right-0.5 top-0.5 rounded-md bg-black/60 p-0.5 text-white transition hover:bg-rose-600"
                              >
                                <X className="h-3 w-3" />
                              </button>
                            </div>
                          ) : (
                            <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl border border-dashed border-slate-200 bg-shell text-slate-400">
                              <Mic className="h-4 w-4" />
                            </div>
                          )}

                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <h4 className="truncate text-sm font-semibold text-ink">
                                {ch.name || `角色 #${idx + 1}`}
                              </h4>
                              {ch.role && (
                                <span className="rounded-full bg-accent/10 px-2 py-0.5 text-[10px] font-semibold text-accent">
                                  {ch.role}
                                </span>
                              )}
                              {ch.gender && (
                                <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                                  {ch.gender}
                                </span>
                              )}
                            </div>

                            {(ch.reference_image || feedback) && (
                              <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                                {ch.reference_image && (
                                  <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                                    <ShieldCheck className="h-3 w-3 shrink-0 text-emerald-600" />
                                    参考图已锁定 · 漫剧生图自动注入
                                  </span>
                                )}
                                {feedback && (
                                  <span
                                    title={feedback.qcFeedback || undefined}
                                    className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold ring-1 ${
                                      feedback.mode === "offline_card"
                                        ? "bg-indigo-50 text-indigo-700 ring-indigo-200"
                                        : feedback.qcPassed === false
                                          ? "bg-amber-50 text-amber-800 ring-amber-200"
                                          : "bg-emerald-50 text-emerald-700 ring-emerald-200"
                                    }`}
                                  >
                                    {feedback.mode === "offline_card" ? (
                                      "离线定妆立绘卡已生成"
                                    ) : feedback.qcScore !== null ? (
                                      <>
                                        {feedback.qcPassed === false ? (
                                          <ShieldAlert className="h-3 w-3 shrink-0" />
                                        ) : (
                                          <CheckCircle2 className="h-3 w-3 shrink-0" />
                                        )}
                                        d1 质检 {formatPortraitScore(feedback.qcScore)} 分
                                        {feedback.qcPassed === true
                                          ? " · 通过"
                                          : feedback.qcPassed === false
                                            ? " · 待优"
                                            : ""}
                                      </>
                                    ) : (
                                      "定妆照已生成"
                                    )}
                                  </span>
                                )}
                              </div>
                            )}

                            {ch.reference_image && (
                              <p className="mt-1 truncate text-[10px] text-slate-400">
                                定妆图：{ch.reference_image}
                              </p>
                            )}
                          </div>
                        </div>

                        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
                          <button
                            type="button"
                            onClick={() => handleGeneratePortrait(ch)}
                            disabled={
                              !ch.name?.trim() ||
                              generatingPortraitChar !== null ||
                              saving ||
                              syncing
                            }
                            title={
                              ch.reference_image
                                ? "使用当前视觉风格与外貌提示词重新生成定妆照"
                                : "使用当前视觉风格与外貌提示词一键生成角色定妆照"
                            }
                            className="inline-flex shrink-0 items-center gap-1 rounded-full bg-accent/10 px-2.5 py-1 text-[11px] font-semibold text-accent ring-1 ring-accent/25 transition hover:bg-accent hover:text-white disabled:cursor-not-allowed disabled:opacity-50"
                          >
                            {isGeneratingPortrait ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : ch.reference_image ? (
                              <Camera className="h-3 w-3" />
                            ) : (
                              <Sparkles className="h-3 w-3" />
                            )}
                            {isGeneratingPortrait
                              ? "生成中..."
                              : ch.reference_image
                                ? "重绘定妆照"
                                : "一键生成定妆照"}
                          </button>

                          <button
                            type="button"
                            onClick={() =>
                              updateCharacter(idx, { locked: !ch.locked })
                            }
                            className={`inline-flex shrink-0 items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-semibold transition ${
                              ch.locked
                                ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200 hover:bg-emerald-100"
                                : "bg-slate-100 text-slate-500 ring-1 ring-slate-200 hover:bg-slate-200/70"
                            }`}
                          >
                            {ch.locked ? (
                              <Lock className="h-3 w-3" />
                            ) : (
                              <Unlock className="h-3 w-3" />
                            )}
                            {ch.locked ? "已锁定" : "未锁定"}
                          </button>
                        </div>
                      </div>

                      {/* Voice + Default Emotion */}
                      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                        <div>
                          <label className={labelCls}>配音音色</label>
                          <select
                            aria-label={`${ch.name} 配音音色`}
                            value={ch.voice}
                            onChange={(e) =>
                              updateCharacter(idx, { voice: e.target.value })
                            }
                            className={inputCls}
                          >
                            <option value="">未指定音色</option>
                            {ch.voice &&
                              !voices.some((v) => v.id === ch.voice) && (
                                <option value={ch.voice}>{ch.voice}</option>
                              )}
                            {voices.map((v) => (
                              <option key={v.id} value={v.id}>
                                {formatVoiceLabel(v)}
                              </option>
                            ))}
                          </select>
                        </div>

                        <div>
                          <label className={labelCls}>默认情绪基调</label>
                          <select
                            aria-label={`${ch.name} 默认情绪`}
                            value={ch.default_emotion || "calm"}
                            onChange={(e) =>
                              updateCharacter(idx, {
                                default_emotion: e.target.value,
                              })
                            }
                            className={inputCls}
                          >
                            {!EMOTION_OPTIONS.some(
                              (opt) => opt.value === ch.default_emotion
                            ) &&
                              ch.default_emotion && (
                                <option value={ch.default_emotion}>
                                  {ch.default_emotion}
                                </option>
                              )}
                            {EMOTION_OPTIONS.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>

                      {/* Clone Reference Audio */}
                      <div className="rounded-xl border border-slate-200/80 bg-shell/40 p-2.5 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5 min-w-0">
                            <Volume2 className="h-3.5 w-3.5 shrink-0 text-accent" />
                            <span className="text-[11px] font-semibold text-ink">
                              克隆参考音色
                            </span>
                            {ch.reference_audio ? (
                              <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                                已绑定样音
                              </span>
                            ) : (
                              <span className="text-[10px] text-slate-400">
                                5–15 秒干声 · ≤10 MB
                              </span>
                            )}
                          </div>

                          <div className="flex items-center gap-1.5">
                            <input
                              ref={(el) => {
                                audioInputRefs.current[audioRefKey] = el;
                              }}
                              type="file"
                              accept=".wav,.mp3,.m4a,.ogg,.flac"
                              aria-label={`上传 ${ch.name} 克隆参考音色`}
                              className="hidden"
                              onChange={(e) => {
                                const file = e.target.files?.[0];
                                e.target.value = "";
                                if (file) {
                                  void handleUploadReferenceAudio(ch, idx, file);
                                }
                              }}
                            />
                            <button
                              type="button"
                              onClick={() =>
                                audioInputRefs.current[audioRefKey]?.click()
                              }
                              disabled={
                                !ch.name?.trim() ||
                                audioBusy ||
                                saving ||
                                syncing
                              }
                              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-semibold text-ink transition hover:border-accent/40 hover:bg-accent/5 hover:text-accent disabled:cursor-not-allowed disabled:opacity-50"
                            >
                              {isUploadingAudio ? (
                                <Loader2 className="h-3 w-3 animate-spin text-accent" />
                              ) : (
                                <Upload className="h-3 w-3 text-accent" />
                              )}
                              {isUploadingAudio
                                ? "上传中..."
                                : ch.reference_audio
                                  ? "替换样音"
                                  : "上传样音"}
                            </button>

                            {ch.reference_audio && (
                              <button
                                type="button"
                                onClick={() =>
                                  void handleDeleteReferenceAudio(ch, idx)
                                }
                                disabled={
                                  !ch.name?.trim() ||
                                  audioBusy ||
                                  saving ||
                                  syncing
                                }
                                className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-2 py-1 text-[11px] font-semibold text-rose-700 transition hover:bg-rose-100 disabled:cursor-not-allowed disabled:opacity-50"
                              >
                                {isDeletingAudio ? (
                                  <Loader2 className="h-3 w-3 animate-spin" />
                                ) : (
                                  <Trash2 className="h-3 w-3" />
                                )}
                                {isDeletingAudio ? "清除中..." : "清除样音"}
                              </button>
                            )}
                          </div>
                        </div>

                        {referenceAudioUrl ? (
                          <div className="space-y-2">
                            <audio
                              key={`${ch.reference_audio}-${audioBust[ch.name] ?? 0}`}
                              controls
                              preload="none"
                              className="h-8 w-full"
                              src={referenceAudioUrl}
                            />
                            <input
                              type="text"
                              aria-label={`${ch.name} 参考音频对应台词`}
                              value={ch.reference_audio_text ?? ""}
                              onChange={(e) =>
                                updateCharacter(idx, {
                                  reference_audio_text: e.target.value,
                                })
                              }
                              placeholder="参考音频对应台词（供 Fish Speech / CosyVoice 零样本克隆使用）"
                              className={inputCls}
                            />
                          </div>
                        ) : (
                          <p className="text-[10px] leading-relaxed text-slate-400">
                            上传角色专属参考人声（.wav / .mp3 / .m4a / .ogg / .flac），启用自定义克隆 TTS 后自动用于零样本声纹克隆。
                          </p>
                        )}
                      </div>

                      {/* Appearance Prompt */}
                      <div>
                        <label className={labelCls}>锁定外貌定妆提示词</label>
                        <textarea
                          rows={3}
                          value={ch.appearance_prompt}
                          onChange={(e) =>
                            updateCharacter(idx, {
                              appearance_prompt: e.target.value,
                            })
                          }
                          placeholder="描述角色固定发型、五官、服饰配色、标志道具等，用于跨分镜不换脸..."
                          className={`${inputCls} resize-y leading-relaxed`}
                        />
                      </div>

                      {/* Still Reference Picker */}
                      {stills.length > 0 && (
                        <div className="flex items-center gap-2 pt-0.5">
                          <ImageIcon className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                          <select
                            aria-label={`为 ${ch.name} 绑定定妆参考剧照`}
                            value={ch.reference_image ?? ""}
                            disabled={isBindingChar}
                            onChange={(e) => {
                              const relPath = e.target.value;
                              if (!relPath) {
                                updateCharacter(idx, { reference_image: null });
                              } else {
                                handleAssignStill(relPath, "character", ch.name);
                              }
                            }}
                            className="flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] text-ink outline-none transition focus:border-accent"
                          >
                            <option value="">
                              从项目剧照池绑定角色定妆参考图...
                            </option>
                            {stills.map((st) => (
                              <option key={st.rel_path} value={st.rel_path}>
                                {st.label || st.filename}
                                {st.camera ? ` (${st.camera})` : ""}
                              </option>
                            ))}
                          </select>
                          {isBindingChar && (
                            <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-accent" />
                          )}
                        </div>
                      )}
                    </article>
                  );
                })}
              </div>
            )}
          </section>

          {/* Section 3: 核心场景视觉锚点 */}
          <section className="rounded-[20px] border border-slate-200 bg-white p-5 shadow-sm">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <MapPin className="h-4 w-4 text-accent" />
                <h3 className="text-sm font-semibold text-ink">
                  三、核心场景视觉锚点 ({bible.scenes.length})
                </h3>
              </div>
              <button
                type="button"
                onClick={handleAddScene}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-semibold text-ink transition hover:border-accent/40 hover:bg-shell"
              >
                <Plus className="h-3.5 w-3.5 text-accent" />
                添加场景锚点
              </button>
            </div>

            {bible.scenes.length === 0 ? (
              <div className="rounded-2xl border border-dashed border-slate-200 bg-shell/40 px-6 py-8 text-center">
                <p className="text-xs text-slate-500">
                  暂无核心场景视觉锚点。可点击右上角「添加场景锚点」，固定高频场景的建筑风格、光影与氛围。
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                {bible.scenes.map((scene, idx) => {
                  const nameLen = scene.name.trim().length;
                  const isNameTooLong = nameLen > 24;
                  return (
                    <div
                      key={scene.scene_id || idx}
                      className="rounded-2xl border border-slate-200 bg-shell/30 p-4"
                    >
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-start">
                        <div className="min-w-0">
                          <label className={labelCls}>场景名称</label>
                          <input
                            type="text"
                            value={scene.name}
                            onChange={(e) =>
                              updateScene(idx, { name: e.target.value })
                            }
                            placeholder="例如：青云宗演武场 / 赛博暗巷茶馆"
                            className={inputCls}
                          />
                          {isNameTooLong && (
                            <p className="mt-1 text-[11px] leading-snug text-amber-700">
                              场景名较长（{nameLen} 字），建议精简为 2–16 字地标简称，详细环境描写请移至下方视觉提示词。
                            </p>
                          )}
                        </div>
                        <div className="min-w-0">
                          <label className={labelCls}>光影 / 氛围基调</label>
                          <input
                            type="text"
                            value={scene.mood}
                            onChange={(e) =>
                              updateScene(idx, { mood: e.target.value })
                            }
                            placeholder="例如：冷月薄雾、孤寂肃杀"
                            className={inputCls}
                          />
                        </div>
                        <div className="sm:pt-5">
                          <button
                            type="button"
                            onClick={() => handleRemoveScene(idx)}
                            className="inline-flex items-center justify-center gap-1 whitespace-nowrap rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-700 transition hover:bg-rose-100"
                            title="删除场景锚点"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                            删除
                          </button>
                        </div>
                      </div>
                      <div className="mt-3">
                        <label className={labelCls}>场景视觉提示词</label>
                        <textarea
                          rows={3}
                          value={scene.visual_prompt}
                          onChange={(e) =>
                            updateScene(idx, { visual_prompt: e.target.value })
                          }
                          placeholder="描述空间结构、标志地标、天气雾效、材质色彩..."
                          className={`${inputCls} min-h-[76px] resize-y leading-6`}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {/* Section 4: IP 路演 PPT 精选原画槽位 & 项目剧照池 */}
          <section className="rounded-[20px] border border-slate-200 bg-white p-5 shadow-sm space-y-5">
            <div>
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Presentation className="h-4 w-4 text-accent" />
                  <h3 className="text-sm font-semibold text-ink">
                    四、IP 路演 PPT 精选原画槽位 ({computedStats.ppt_slots_filled}/4)
                  </h3>
                </div>
                <span className="text-[11px] text-slate-400">
                  生成 IP 路演提案 .pptx 时将自动把已挂接原画嵌入对应幻灯片
                </span>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
                {HERO_SLOT_META.map((slot) => {
                  const relPath = bible.hero_stills[slot.key];
                  const imgUrl = relPath ? buildMediaUrl(novelId, relPath) : null;

                  return (
                    <div
                      key={slot.key}
                      className="flex flex-col overflow-hidden rounded-2xl border border-slate-200 bg-shell/30"
                    >
                      <div className="relative aspect-[16/10] w-full overflow-hidden bg-slate-100">
                        {imgUrl ? (
                          // eslint-disable-next-line @next/next/no-img-element
                          <img
                            src={imgUrl}
                            alt={slot.title}
                            className="h-full w-full object-cover"
                          />
                        ) : (
                          <div className="flex h-full w-full flex-col items-center justify-center px-3 pt-6 pb-2 text-center text-slate-400">
                            <ImageIcon className="mb-1.5 h-6 w-6 text-slate-300" />
                            <span className="text-[11px] font-medium text-slate-500">
                              暂未挂接原画
                            </span>
                            <span className="mt-0.5 text-[10px] leading-snug text-slate-400">
                              {slot.hint}
                            </span>
                          </div>
                        )}
                        <span className="absolute left-2 top-2 rounded-md bg-ink/80 px-2 py-0.5 text-[10px] font-semibold text-white backdrop-blur-sm">
                          {slot.pageTag}
                        </span>
                      </div>

                      <div className="flex items-center justify-between gap-2 px-3 py-2.5">
                        <div className="min-w-0">
                          <p className="truncate text-xs font-semibold text-ink">
                            {slot.title}
                          </p>
                          <p className="truncate text-[10px] text-slate-400">
                            {relPath ? relPath : "待从下方剧照池选定"}
                          </p>
                        </div>
                        {relPath && (
                          <button
                            type="button"
                            onClick={() => handleClearHeroSlot(slot.key)}
                            className="shrink-0 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-600 transition hover:border-rose-200 hover:bg-rose-50 hover:text-rose-700"
                          >
                            清空
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Project Stills Pool */}
            <div className="border-t border-slate-100 pt-5">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ImageIcon className="h-4 w-4 text-accent" />
                  <h4 className="text-sm font-semibold text-ink">
                    项目剧照池 ({stills.length} 张)
                  </h4>
                </div>
                <span className="text-[11px] text-slate-400">
                  来自章节漫剧分镜出图与项目资产目录，支持一键晋升为 PPT 原画或角色定妆图
                </span>
              </div>

              {stills.length === 0 ? (
                <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-shell/40 px-6 py-10 text-center">
                  <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-2xl bg-accent/10 text-accent">
                    <Clapperboard className="h-5 w-5" />
                  </div>
                  <p className="text-sm font-semibold text-ink">
                    项目剧照池暂无已渲染原画
                  </p>
                  <p className="mt-1.5 max-w-md text-xs leading-relaxed text-slate-500">
                    在任意章节的「漫剧分镜」中点击「重绘此镜」出图后，剧照会自动汇总到这里，并支持一键设为 IP 路演 PPT 封面、世界观图或角色定妆参考图。
                  </p>
                  {onGoToChapters && (
                    <button
                      type="button"
                      onClick={onGoToChapters}
                      className="mt-4 inline-flex items-center gap-1.5 rounded-xl bg-accent px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-accent/90"
                    >
                      去章节分镜出图
                      <ArrowRight className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              ) : (
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                  {stills.map((still) => {
                    const thumbUrl = buildMediaUrl(
                      novelId,
                      still.url || still.rel_path
                    );
                    const displayLabel =
                      still.label ||
                      (still.chapter_number != null && still.shot_id != null
                        ? `第 ${still.chapter_number} 章 · 第 ${still.shot_id} 镜`
                        : still.filename);
                    const boundTags = getBoundSlotTags(still.rel_path);
                    const sizeText = formatFileSize(still.size_bytes);

                    return (
                      <article
                        key={still.rel_path}
                        className="flex flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm transition hover:border-slate-300"
                      >
                        <div className="relative aspect-[16/10] w-full overflow-hidden bg-slate-100">
                          {/* eslint-disable-next-line @next/next/no-img-element */}
                          <img
                            src={thumbUrl}
                            alt={displayLabel}
                            className="h-full w-full object-cover"
                          />
                          {still.qc_passed !== null && (
                            <span
                              className={`absolute right-2 top-2 inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold backdrop-blur-sm ${
                                still.qc_passed
                                  ? "bg-emerald-600/90 text-white"
                                  : "bg-amber-500/90 text-white"
                              }`}
                            >
                              {still.qc_passed ? (
                                <ShieldCheck className="h-3 w-3" />
                              ) : (
                                <ShieldAlert className="h-3 w-3" />
                              )}
                              {still.qc_passed ? "QC 通过" : "QC 待优"}
                            </span>
                          )}
                          {boundTags.length > 0 && (
                            <div className="absolute bottom-2 left-2 flex flex-wrap gap-1">
                              {boundTags.map((tag) => (
                                <span
                                  key={tag}
                                  className="rounded-md bg-accent/90 px-1.5 py-0.5 text-[10px] font-semibold text-white shadow-sm"
                                >
                                  {tag}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>

                        <div className="flex flex-1 flex-col justify-between gap-2.5 p-3">
                          <div>
                            <p className="truncate text-xs font-semibold text-ink">
                              {displayLabel}
                            </p>
                            <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-slate-400">
                              {still.camera && (
                                <span className="rounded bg-shell px-1.5 py-0.5 text-slate-600">
                                  {still.camera}
                                </span>
                              )}
                              <span>
                                {still.source === "storyboard" ? "分镜剧照" : "资产图"}
                              </span>
                              {sizeText && <span>· {sizeText}</span>}
                            </div>
                          </div>

                          <div className="grid grid-cols-2 gap-1.5">
                            {HERO_SLOT_META.map((slot) => {
                              const isCurrent =
                                bible.hero_stills[slot.key] === still.rel_path;
                              const isBusy =
                                assigningKey === `${slot.target}::${still.rel_path}`;
                              return (
                                <button
                                  key={slot.target}
                                  type="button"
                                  disabled={assigningKey !== null}
                                  onClick={() =>
                                    handleAssignStill(still.rel_path, slot.target)
                                  }
                                  className={`inline-flex items-center justify-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition disabled:opacity-50 ${
                                    isCurrent
                                      ? "border-accent bg-accent/10 text-accent"
                                      : "border-slate-200 bg-white text-slate-600 hover:border-accent/40 hover:bg-shell hover:text-ink"
                                  }`}
                                >
                                  {isBusy && (
                                    <Loader2 className="h-3 w-3 animate-spin" />
                                  )}
                                  {slot.btnLabel}
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      </article>
                    );
                  })}
                </div>
              )}
            </div>
          </section>

          {/* Section 5: 无人值守批产与 IP 交付中心 */}
          <section className="rounded-[20px] border border-slate-200 bg-white p-5 shadow-sm">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Layers className="h-4 w-4 text-accent" />
                <h3 className="text-sm font-semibold text-ink">
                  五、无人值守批产与 IP 交付中心
                </h3>
              </div>
              <span className="text-[11px] text-slate-400">
                自动继承本页全局音色与原画槽位，实现整卷广播剧批产与整套 IP 资产一键交付
              </span>
            </div>

            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              {/* Card A: 整卷多角色广播剧批量生成 */}
              <div className="flex flex-col justify-between gap-4 rounded-2xl border border-slate-200 bg-shell/25 p-4">
                <div className="space-y-3.5">
                  <div className="flex items-start gap-2.5">
                    <span className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-emerald-100/80 text-emerald-700">
                      <Headphones className="h-4 w-4" />
                    </span>
                    <div className="min-w-0">
                      <h4 className="text-sm font-semibold text-ink">
                        整卷多角色广播剧批量生成
                      </h4>
                      <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500">
                        自动复用上方锁定的角色音色映射，后台逐章解析台本并合成多角色有声剧 MP3，单章异常不中断整批。
                      </p>
                    </div>
                  </div>

                  {/* Chapter Range Input */}
                  <div className="rounded-xl border border-slate-200/80 bg-white p-3">
                    <div className="mb-2 flex items-center justify-between gap-2">
                      <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-500">
                        章节范围（可选）
                      </span>
                      <span className="text-[10px] text-slate-400">
                        留空表示自动扫描全部已写章节
                      </span>
                    </div>
                    <div className="grid grid-cols-2 gap-2.5">
                      <div>
                        <label
                          htmlFor="batch-audio-start-ch"
                          className="mb-1 block text-[11px] font-medium text-slate-600"
                        >
                          起始章
                        </label>
                        <input
                          id="batch-audio-start-ch"
                          type="number"
                          min={1}
                          inputMode="numeric"
                          value={batchStartChapter}
                          onChange={(e) => setBatchStartChapter(e.target.value)}
                          disabled={batchRunning}
                          placeholder="留空=第 1 章"
                          className={inputCls}
                        />
                      </div>
                      <div>
                        <label
                          htmlFor="batch-audio-end-ch"
                          className="mb-1 block text-[11px] font-medium text-slate-600"
                        >
                          结束章
                        </label>
                        <input
                          id="batch-audio-end-ch"
                          type="number"
                          min={1}
                          inputMode="numeric"
                          value={batchEndChapter}
                          onChange={(e) => setBatchEndChapter(e.target.value)}
                          disabled={batchRunning}
                          placeholder="留空=全部已写"
                          className={inputCls}
                        />
                      </div>
                    </div>
                  </div>

                  {/* Toggles */}
                  <div className="flex flex-col gap-2 rounded-xl border border-slate-200/80 bg-white p-3 text-xs">
                    <label className="inline-flex cursor-pointer items-center justify-between gap-2 select-none">
                      <span className="font-medium text-ink">
                        跳过已合成章节
                      </span>
                      <input
                        type="checkbox"
                        checked={batchSkipExisting}
                        onChange={(e) => setBatchSkipExisting(e.target.checked)}
                        disabled={batchRunning}
                        className="h-4 w-4 rounded border-slate-300 accent-accent"
                      />
                    </label>
                    <label className="inline-flex cursor-pointer items-center justify-between gap-2 border-t border-slate-100 pt-2 select-none">
                      <span className="font-medium text-ink">
                        启用本地 d1-2B 情绪归因
                      </span>
                      <input
                        type="checkbox"
                        checked={batchUseDecisionGate}
                        onChange={(e) =>
                          setBatchUseDecisionGate(e.target.checked)
                        }
                        disabled={batchRunning}
                        className="h-4 w-4 rounded border-slate-300 accent-accent"
                      />
                    </label>
                  </div>

                  {/* Live Batch Progress */}
                  {batchRunning && (
                    <div className="rounded-xl border border-emerald-200 bg-white p-3">
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <div className="flex min-w-0 items-center gap-2 text-ink">
                          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-emerald-600" />
                          <span className="truncate font-medium">
                            {batchProgressMsg || "正在批量合成广播剧..."}
                          </span>
                        </div>
                        <span className="shrink-0 font-mono text-xs font-semibold text-emerald-700">
                          {Math.round(batchProgress * 100)}%
                        </span>
                      </div>
                      <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-100">
                        <div
                          className="h-full rounded-full bg-emerald-500 transition-all duration-300"
                          style={{
                            width: `${Math.max(4, Math.min(100, Math.round(batchProgress * 100)))}%`,
                          }}
                        />
                      </div>
                      {batchTaskId && (
                        <p className="mt-1.5 text-[10px] text-slate-400">
                          任务 ID：<code className="font-mono">{batchTaskId}</code>
                        </p>
                      )}
                    </div>
                  )}

                  {/* Batch Error */}
                  {batchError && (
                    <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                      <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <div className="flex-1 leading-relaxed">{batchError}</div>
                    </div>
                  )}

                  {/* Batch Completed Result */}
                  {batchResult && !batchRunning && (
                    <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 p-3 text-xs text-emerald-900">
                      <div className="flex items-center gap-1.5 font-semibold text-emerald-800">
                        <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                        <span>
                          完成 {batchResult.completed_chapters?.length ?? 0} 章 · 跳过{" "}
                          {batchResult.skipped_chapters?.length ?? 0} 章 · 失败{" "}
                          {batchResult.failed_chapters?.length ?? 0} 章 · 总时长{" "}
                          {typeof batchResult.total_duration_sec === "number"
                            ? Math.round(batchResult.total_duration_sec)
                            : 0}{" "}
                          秒
                        </span>
                      </div>
                      {Array.isArray(batchResult.failed_chapters) &&
                        batchResult.failed_chapters.length > 0 && (
                          <div className="mt-2 space-y-1 rounded-lg border border-amber-200 bg-amber-50/80 px-2.5 py-2 text-[11px] text-amber-900">
                            <p className="font-semibold">以下章节合成失败：</p>
                            {batchResult.failed_chapters.slice(0, 5).map((item) => (
                              <p key={item.chapter_number} className="truncate">
                                第 {item.chapter_number} 章：{item.error}
                              </p>
                            ))}
                            {batchResult.failed_chapters.length > 5 && (
                              <p className="text-amber-700">
                                另有 {batchResult.failed_chapters.length - 5} 章失败...
                              </p>
                            )}
                          </div>
                        )}
                    </div>
                  )}
                </div>

                <button
                  type="button"
                  onClick={handleBatchRenderAudioDrama}
                  disabled={batchRunning}
                  className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-accent px-4 py-2.5 text-xs font-semibold text-white shadow-sm transition hover:bg-accent/90 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {batchRunning ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Headphones className="h-4 w-4" />
                  )}
                  {batchRunning
                    ? `批产进行中 (${Math.round(batchProgress * 100)}%)...`
                    : "一键批产整卷广播剧"}
                </button>
              </div>

              {/* Card B: 整套 IP 资产包一键打包交付 (.zip) */}
              <div className="flex flex-col justify-between gap-4 rounded-2xl border border-slate-200 bg-shell/25 p-4">
                <div className="space-y-3.5">
                  <div className="flex items-start gap-2.5">
                    <span className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-indigo-100/80 text-indigo-700">
                      <Package className="h-4 w-4" />
                    </span>
                    <div className="min-w-0">
                      <h4 className="text-sm font-semibold text-ink">
                        整套 IP 资产包一键打包交付（.zip）
                      </h4>
                      <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500">
                        将小说正文、资产圣经与剧照、广播剧音频、漫剧分镜成片及路演提案 PPTX 汇总打包，并附带完整 MANIFEST.json 清单。
                      </p>
                    </div>
                  </div>

                  {/* Bundle Content Checkboxes */}
                  <div className="space-y-2 rounded-xl border border-slate-200/80 bg-white p-3 text-xs">
                    <label className="flex cursor-pointer items-center justify-between gap-2 select-none">
                      <span className="font-medium text-ink">
                        小说全本 (.txt / .md)
                      </span>
                      <input
                        type="checkbox"
                        checked={bundleIncludeNovel}
                        onChange={(e) => setBundleIncludeNovel(e.target.checked)}
                        disabled={bundleBuilding}
                        className="h-4 w-4 rounded border-slate-300 accent-accent"
                      />
                    </label>

                    <label className="flex items-center justify-between gap-2 border-t border-slate-100 pt-2 select-none">
                      <span className="flex items-center gap-1.5 font-medium text-ink">
                        资产圣经与剧照
                        <span className="rounded-full bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-500">
                          必含
                        </span>
                      </span>
                      <input
                        type="checkbox"
                        checked
                        disabled
                        readOnly
                        className="h-4 w-4 rounded border-slate-300 accent-accent opacity-70"
                      />
                    </label>

                    <label className="flex cursor-pointer items-center justify-between gap-2 border-t border-slate-100 pt-2 select-none">
                      <span className="font-medium text-ink">
                        广播剧音频合集
                      </span>
                      <input
                        type="checkbox"
                        checked={bundleIncludeAudioDrama}
                        onChange={(e) =>
                          setBundleIncludeAudioDrama(e.target.checked)
                        }
                        disabled={bundleBuilding}
                        className="h-4 w-4 rounded border-slate-300 accent-accent"
                      />
                    </label>

                    <label className="flex cursor-pointer items-center justify-between gap-2 border-t border-slate-100 pt-2 select-none">
                      <span className="font-medium text-ink">
                        漫剧分镜与成片 MP4/SRT
                      </span>
                      <input
                        type="checkbox"
                        checked={bundleIncludeStoryboards}
                        onChange={(e) =>
                          setBundleIncludeStoryboards(e.target.checked)
                        }
                        disabled={bundleBuilding}
                        className="h-4 w-4 rounded border-slate-300 accent-accent"
                      />
                    </label>

                    <div className="space-y-1.5 border-t border-slate-100 pt-2">
                      <label className="flex cursor-pointer items-center justify-between gap-2 select-none">
                        <span className="font-medium text-ink">
                          IP 路演商业提案 .pptx
                        </span>
                        <input
                          type="checkbox"
                          checked={bundleIncludePpt}
                          onChange={(e) => setBundleIncludePpt(e.target.checked)}
                          disabled={bundleBuilding}
                          className="h-4 w-4 rounded border-slate-300 accent-accent"
                        />
                      </label>
                      <label
                        className={`flex items-center justify-between gap-2 pl-4 text-[11px] select-none ${
                          bundleIncludePpt
                            ? "cursor-pointer text-slate-600"
                            : "cursor-not-allowed text-slate-400"
                        }`}
                      >
                        <span>无现成提案时自动带图生成</span>
                        <input
                          type="checkbox"
                          checked={bundleIncludePpt && bundleAutoGeneratePpt}
                          onChange={(e) =>
                            setBundleAutoGeneratePpt(e.target.checked)
                          }
                          disabled={bundleBuilding || !bundleIncludePpt}
                          className="h-3.5 w-3.5 rounded border-slate-300 accent-accent"
                        />
                      </label>
                    </div>
                  </div>

                  {/* Bundle Error */}
                  {bundleError && (
                    <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                      <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <div className="flex-1 leading-relaxed">{bundleError}</div>
                    </div>
                  )}

                  {/* Built Bundle Summary Card */}
                  {bundleResult && (
                    <div className="space-y-3 rounded-xl border border-indigo-200/80 bg-white p-3.5 shadow-sm">
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-2">
                          <Archive className="h-4 w-4 shrink-0 text-indigo-600" />
                          <div className="min-w-0">
                            <p className="truncate text-xs font-semibold text-ink">
                              {bundleResult.bundle_filename}
                            </p>
                            <p className="text-[11px] text-slate-500">
                              共 {bundleResult.manifest?.total_files ?? 0} 个交付文件 ·{" "}
                              {formatBundleSize(bundleResult.size_bytes)}
                            </p>
                          </div>
                        </div>
                        <span className="shrink-0 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                          打包就绪
                        </span>
                      </div>

                      {bundleResult.manifest?.sections && (
                        <div className="flex flex-wrap gap-1.5">
                          {BUNDLE_SECTION_LABELS.map(({ key, label }) => {
                            const sec = bundleResult.manifest?.sections?.[key];
                            if (!sec) return null;
                            return (
                              <span
                                key={key}
                                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium ${
                                  sec.included && sec.file_count > 0
                                    ? "bg-indigo-50 text-indigo-700 ring-1 ring-indigo-200/80"
                                    : "bg-slate-100 text-slate-500"
                                }`}
                              >
                                {label}
                                <span className="font-mono font-semibold">
                                  {sec.included ? `${sec.file_count}` : "跳过"}
                                </span>
                              </span>
                            );
                          })}
                        </div>
                      )}

                      <a
                        href={`${API_BASE}${bundleResult.download_url}?t=${bundleTs}`}
                        download={bundleResult.bundle_filename}
                        className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-emerald-700"
                      >
                        <Download className="h-3.5 w-3.5" />
                        下载完整 IP 交付包 (.zip)
                      </a>
                    </div>
                  )}
                </div>

                <button
                  type="button"
                  onClick={handleExportBundle}
                  disabled={bundleBuilding}
                  className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-ink px-4 py-2.5 text-xs font-semibold text-white shadow-sm transition hover:bg-ink/90 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {bundleBuilding ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Package className="h-4 w-4" />
                  )}
                  {bundleBuilding
                    ? "正在打包完整 IP 资产包..."
                    : "一键打包 IP 交付包 (.zip)"}
                </button>
              </div>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
