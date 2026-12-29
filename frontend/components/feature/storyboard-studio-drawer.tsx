"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Clapperboard,
  Sparkles,
  Save,
  Film,
  RefreshCw,
  X,
  Loader2,
  AlertCircle,
  CheckCircle2,
  Trash2,
  ShieldCheck,
  ShieldAlert,
  Image as ImageIcon,
  Video,
  ChevronDown,
  ChevronUp,
  Lock,
  ExternalLink,
  Wand2,
  Download,
  FileText,
  Clock,
  HardDrive,
  Film as FilmIcon,
  PlayCircle,
  Palette,
  Zap,
} from "lucide-react";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";
import { subscribeTaskProgress } from "@/lib/use-task-stream";
import { useBodyScrollLock, useTopModalEscape } from "@/lib/modal-stack";

export interface StoryboardStudioDrawerProps {
  novelId: string;
  chapterNum: number;
  chapterTitle?: string;
  open: boolean;
  onClose: () => void;
}

export type MotionMode = "static_ken_burns" | "ai_video";
export type VideoBackendId =
  | "siliconflow"
  | "kling"
  | "seedance"
  | "minimax"
  | "sora";
export type VideoBackendOption = "auto" | VideoBackendId;
export type TransitionType =
  | "fade"
  | "smoothleft"
  | "dissolve"
  | "zoomin"
  | "none";

export interface VideoBackendMeta {
  id: VideoBackendId;
  label: string;
  unit_cost_usd: number;
  configured: boolean;
}

const VALID_VIDEO_BACKEND_IDS = new Set<VideoBackendId>([
  "siliconflow",
  "kling",
  "seedance",
  "minimax",
  "sora",
]);

const DEFAULT_VIDEO_BACKENDS: VideoBackendMeta[] = [
  {
    id: "siliconflow",
    label: "SiliconFlow (Wan2.1)",
    unit_cost_usd: 0.14,
    configured: false,
  },
  {
    id: "seedance",
    label: "Seedance (即梦)",
    unit_cost_usd: 0.25,
    configured: false,
  },
  {
    id: "kling",
    label: "Kling (可灵)",
    unit_cost_usd: 0.28,
    configured: false,
  },
  {
    id: "minimax",
    label: "MiniMax (海螺)",
    unit_cost_usd: 0.3,
    configured: false,
  },
  {
    id: "sora",
    label: "Sora",
    unit_cost_usd: 0.5,
    configured: false,
  },
];

const MAX_AI_VIDEO_SHOT_OPTIONS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10] as const;

export interface CharacterAnchorItem {
  name: string;
  description: string;
  role?: string;
  reference_image?: string | null;
}

export type CharacterVisualAnchor = CharacterAnchorItem;

export interface StoryboardShot {
  shot_id: string | number;
  shot_number?: number;
  camera?: string;
  shot_type?: string;
  camera_angle?: string;
  framing?: string;
  narration?: string;
  dialogue?: string;
  voiceover?: string;
  visual_prompt?: string;
  image_prompt?: string;
  prompt?: string;
  asset_mode?: MotionMode | string;
  motion_mode?: MotionMode | string;
  motion_type?: MotionMode | string;
  motion_reason?: string;
  duration_sec?: number;
  image_path?: string | null;
  image_url?: string | null;
  qc_score?: number | null;
  qc_feedback?: string | null;
  qc_passed?: boolean | null;
  used_reference_image?: string | null;
  reference_character?: string | null;
  characters?: string[];
  i2v_clip_path?: string | null;
  i2v_cache_key?: string | null;
  [key: string]: unknown;
}

export interface StoryboardData {
  chapter_number?: number;
  title?: string;
  style?: string;
  art_style?: string;
  character_anchors?:
    | Record<string, string | Record<string, unknown>>
    | Array<Record<string, unknown>>;
  shots: StoryboardShot[];
  [key: string]: unknown;
}

interface StoryboardApiResponse {
  storyboard?: StoryboardData | null;
  shots?: StoryboardShot[];
  character_anchors?: StoryboardData["character_anchors"];
  style?: string;
  art_style?: string;
  has_video?: boolean;
  video_url?: string | null;
  has_subtitle?: boolean;
  subtitle_url?: string | null;
  shot_count?: number;
  duration_sec?: number;
  size_bytes?: number;
  asset_bible_linked?: boolean;
  video_backends?: VideoBackendMeta[];
  [key: string]: unknown;
}

interface AiVideoTelemetry {
  ai_video_shots?: number;
  ai_video_cached_hits?: number;
  ai_video_generated?: number;
  ai_video_budget_skipped?: number;
  estimated_ai_video_cost_usd?: number;
}

interface RenderTaskResponse extends AiVideoTelemetry {
  task_id?: string;
  status?: string;
  message?: string;
  video_url?: string | null;
  subtitle_url?: string | null;
  shot_count?: number;
  duration_sec?: number;
  size_bytes?: number;
  [key: string]: unknown;
}

interface RenderedVideoMeta {
  shotCount?: number;
  durationSec?: number;
  sizeBytes?: number;
}

interface AutoProduceQueueResponse {
  status?: string;
  task_id?: string;
  novel_id?: string;
  chapter_number?: number;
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

interface AutoProduceResultPayload extends AiVideoTelemetry {
  shot_count?: number;
  images_generated?: number;
  qc_retries_total?: number;
  qc_passed_count?: number;
  image_fallback_count?: number;
  synced_stills_filled?: number;
  audio_drama_ready?: boolean;
  video_url?: string | null;
  subtitle_url?: string | null;
  duration_sec?: number;
  size_bytes?: number;
  warnings?: string[];
}

function normalizeVideoBackends(raw: unknown): VideoBackendMeta[] | null {
  if (!Array.isArray(raw) || raw.length === 0) return null;
  const fallbackMap = new Map<VideoBackendId, VideoBackendMeta>(
    DEFAULT_VIDEO_BACKENDS.map((item) => [item.id, item])
  );
  const items: VideoBackendMeta[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== "object") continue;
    const rec = entry as Record<string, unknown>;
    const id = String(rec.id ?? "").trim().toLowerCase() as VideoBackendId;
    if (!VALID_VIDEO_BACKEND_IDS.has(id)) continue;
    const fb = fallbackMap.get(id);
    const label =
      typeof rec.label === "string" && rec.label.trim()
        ? rec.label.trim()
        : fb?.label ?? id;
    const unitCost =
      typeof rec.unit_cost_usd === "number" &&
      Number.isFinite(rec.unit_cost_usd) &&
      rec.unit_cost_usd >= 0
        ? rec.unit_cost_usd
        : fb?.unit_cost_usd ?? 0.25;
    items.push({
      id,
      label,
      unit_cost_usd: unitCost,
      configured: Boolean(rec.configured),
    });
  }
  return items.length > 0 ? items : null;
}

function formatAiVideoTelemetry(
  payload?: AiVideoTelemetry | null
): string | null {
  if (!payload || typeof payload !== "object") return null;
  const hasShots = typeof payload.ai_video_shots === "number";
  const hasCached = typeof payload.ai_video_cached_hits === "number";
  const hasGenerated = typeof payload.ai_video_generated === "number";
  const hasSkipped = typeof payload.ai_video_budget_skipped === "number";
  const hasCost =
    typeof payload.estimated_ai_video_cost_usd === "number" &&
    Number.isFinite(payload.estimated_ai_video_cost_usd);

  if (!hasShots && !hasCached && !hasGenerated && !hasSkipped && !hasCost) {
    return null;
  }

  const cachedHits = hasCached ? Math.max(0, payload.ai_video_cached_hits!) : 0;
  const generated = hasGenerated ? Math.max(0, payload.ai_video_generated!) : 0;
  const budgetSkipped = hasSkipped
    ? Math.max(0, payload.ai_video_budget_skipped!)
    : 0;
  const aiShots = hasShots
    ? Math.max(0, payload.ai_video_shots!)
    : generated + cachedHits;
  const estCost = hasCost
    ? Math.max(0, payload.estimated_ai_video_cost_usd!)
    : null;

  if (
    aiShots === 0 &&
    cachedHits === 0 &&
    budgetSkipped === 0 &&
    (estCost === null || estCost <= 0)
  ) {
    return null;
  }

  const details: string[] = [];
  if (hasCached || cachedHits > 0) {
    details.push(`缓存复用 ${cachedHits} 镜`);
  }
  if (budgetSkipped > 0) {
    details.push(`超限降级 ${budgetSkipped} 镜`);
  }
  if (estCost !== null) {
    details.push(`预估 $${estCost.toFixed(2)}`);
  }

  return `AI 动态 ${aiShots} 镜${details.length > 0 ? `（${details.join("，")}）` : ""}`;
}

const RENDER_TIMEOUT_MS = 180_000;
const AUTO_PRODUCE_POLL_INTERVAL_MS = 1500;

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

function resolveMediaUrl(url: string | null | undefined, ts?: number): string {
  if (!url) return "";
  const full = /^https?:\/\//i.test(url) ? url : `${API_BASE}${url}`;
  if (!ts) return full;
  const sep = full.includes("?") ? "&" : "?";
  return `${full}${sep}t=${ts}`;
}

function buildAssetMediaUrl(novelId: string, relPath: string): string {
  if (!relPath) return "";
  if (/^https?:\/\//i.test(relPath)) return relPath;
  if (relPath.startsWith("/api/")) return `${API_BASE}${relPath}`;
  return `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/asset-bible/media?path=${encodeURIComponent(relPath)}`;
}

function formatDurationSec(sec?: number): string {
  if (typeof sec !== "number" || !Number.isFinite(sec) || sec <= 0) return "--";
  if (sec < 60) return `${sec.toFixed(1)} 秒`;
  const mins = Math.floor(sec / 60);
  const rem = Math.round(sec % 60);
  return `${mins} 分 ${rem} 秒`;
}

function formatFileSize(bytes?: number): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes <= 0) {
    return "--";
  }
  if (bytes >= 1024 * 1024) {
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }
  if (bytes >= 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${bytes} B`;
}

const SHOT_COUNT_OPTIONS = [6, 8, 10, 12] as const;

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

function extractStoryboardFromResponse(
  json: StoryboardApiResponse | null | undefined
): StoryboardData | null {
  if (!json || typeof json !== "object") return null;
  if (json.storyboard && Array.isArray(json.storyboard.shots)) {
    return json.storyboard;
  }
  if (Array.isArray(json.shots)) {
    return {
      ...json,
      shots: json.shots,
    };
  }
  return null;
}

function normalizeCharacterAnchors(
  raw: StoryboardData["character_anchors"]
): CharacterAnchorItem[] {
  if (!raw) return [];
  const items: CharacterAnchorItem[] = [];

  if (Array.isArray(raw)) {
    for (const entry of raw) {
      if (!entry || typeof entry !== "object") continue;
      const name = String(
        entry.name ?? entry.character ?? entry.speaker ?? ""
      ).trim();
      const desc = String(
        entry.appearance_prompt ??
          entry.appearance ??
          entry.prompt_anchor ??
          entry.anchor ??
          entry.description ??
          entry.prompt ??
          ""
      ).trim();
      const refRaw = entry.reference_image ?? null;
      const refImage =
        typeof refRaw === "string" && refRaw.trim() ? refRaw.trim() : null;
      if (!name && !desc) continue;
      items.push({
        name: name || "未命名角色",
        description: desc || "已锁定角色外貌特征",
        role: entry.role ? String(entry.role) : undefined,
        reference_image: refImage,
      });
    }
    return items;
  }

  if (typeof raw === "object") {
    for (const [key, val] of Object.entries(raw)) {
      const name = key.trim();
      if (!name) continue;
      if (typeof val === "string") {
        items.push({ name, description: val });
      } else if (val && typeof val === "object") {
        const desc = String(
          val.appearance_prompt ??
            val.appearance ??
            val.prompt_anchor ??
            val.anchor ??
            val.description ??
            val.prompt ??
            ""
        ).trim();
        const refRaw = val.reference_image ?? null;
        const refImage =
          typeof refRaw === "string" && refRaw.trim() ? refRaw.trim() : null;
        items.push({
          name,
          description: desc || "已锁定角色外貌特征",
          role: val.role ? String(val.role) : undefined,
          reference_image: refImage,
        });
      }
    }
  }
  return items;
}

function getShotMotionMode(shot: StoryboardShot): MotionMode {
  const raw = String(
    shot.asset_mode ?? shot.motion_mode ?? shot.motion_type ?? "static_ken_burns"
  ).toLowerCase();
  if (raw === "ai_video" || raw === "video" || raw === "image2video") {
    return "ai_video";
  }
  return "static_ken_burns";
}

function getShotNarration(shot: StoryboardShot): string {
  if (typeof shot.narration === "string") return shot.narration;
  if (typeof shot.dialogue === "string") return shot.dialogue;
  if (typeof shot.voiceover === "string") return shot.voiceover;
  return "";
}

function getShotVisualPrompt(shot: StoryboardShot): string {
  if (typeof shot.visual_prompt === "string") return shot.visual_prompt;
  if (typeof shot.image_prompt === "string") return shot.image_prompt;
  if (typeof shot.prompt === "string") return shot.prompt;
  return "";
}

function formatQcScore(score: number): string {
  return Number.isInteger(score) ? String(score) : score.toFixed(1);
}

function normalizeStillRelPath(imagePath: string): string {
  const cleaned = imagePath.replace(/\\/g, "/").trim();
  if (!cleaned) return "";
  const sbIdx = cleaned.indexOf("storyboards/");
  if (sbIdx >= 0) return cleaned.slice(sbIdx);
  const assetsIdx = cleaned.indexOf("assets/");
  if (assetsIdx >= 0) return cleaned.slice(assetsIdx);
  const basename = cleaned.split("/").pop() ?? cleaned;
  return `storyboards/${basename}`;
}

export function StoryboardStudioDrawer({
  novelId,
  chapterNum,
  chapterTitle,
  open,
  onClose,
}: StoryboardStudioDrawerProps) {
  const [mounted, setMounted] = useState(false);
  const [pendingDirtyAction, setPendingDirtyAction] = useState<
    "close" | "refresh" | null
  >(null);
  const [storyboard, setStoryboard] = useState<StoryboardData | null>(null);
  const [shotCount, setShotCount] = useState<number>(8);
  const [artStyle, setArtStyle] = useState<string>("国风仙侠电影感");
  const [anchorsExpanded, setAnchorsExpanded] = useState<boolean>(false);

  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [rendering, setRendering] = useState(false);
  const [dirty, setDirty] = useState(false);

  const [regeneratingMap, setRegeneratingMap] = useState<
    Record<string, boolean>
  >({});
  const [imgTsMap, setImgTsMap] = useState<Record<string, number>>({});
  const [imgErrorMap, setImgErrorMap] = useState<Record<string, boolean>>({});
  const [assetBibleLinked, setAssetBibleLinked] = useState<boolean>(false);
  const [promotingMap, setPromotingMap] = useState<Record<string, string | null>>({});
  const [promotedLabelMap, setPromotedLabelMap] = useState<Record<string, string>>({});

  const [renderTaskId, setRenderTaskId] = useState<string | null>(null);
  const [renderProgress, setRenderProgress] = useState<number>(0);
  const [renderProgressMsg, setRenderProgressMsg] = useState<string>("");
  const [useMultiRoleAudio, setUseMultiRoleAudio] = useState<boolean>(true);
  const [useAiVideo, setUseAiVideo] = useState<boolean>(false);
  const [videoBackend, setVideoBackend] = useState<VideoBackendOption>("auto");
  const [maxAiVideoShots, setMaxAiVideoShots] = useState<number>(3);
  const [reuseCachedI2v, setReuseCachedI2v] = useState<boolean>(true);
  const [videoBackendsMeta, setVideoBackendsMeta] = useState<VideoBackendMeta[]>(
    DEFAULT_VIDEO_BACKENDS
  );
  const [transition, setTransition] = useState<TransitionType>("fade");
  const [bgmDucking, setBgmDucking] = useState<boolean>(true);
  const [videoUrl, setVideoUrl] = useState<string | null>(null);
  const [subtitleUrl, setSubtitleUrl] = useState<string | null>(null);
  const [videoTs, setVideoTs] = useState<number>(() => Date.now());
  const [videoMeta, setVideoMeta] = useState<RenderedVideoMeta>({});

  // Unattended auto-produce state
  const [autoMaxQcRetries, setAutoMaxQcRetries] = useState<number>(2);
  const [autoSyncAssetBible, setAutoSyncAssetBible] = useState<boolean>(true);
  const [autoForceRegenerate, setAutoForceRegenerate] = useState<boolean>(false);
  const [autoProducing, setAutoProducing] = useState<boolean>(false);
  const [autoTaskId, setAutoTaskId] = useState<string | null>(null);
  const [autoProgress, setAutoProgress] = useState<number>(0);
  const [autoProgressMsg, setAutoProgressMsg] = useState<string>("");

  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const renderAbortRef = useRef<AbortController | null>(null);
  const renderUnsubRef = useRef<(() => void) | null>(null);
  const renderRunSeqRef = useRef<number>(0);
  const actionAbortRef = useRef<AbortController | null>(null);
  const autoAbortRef = useRef<AbortController | null>(null);
  const autoUnsubRef = useRef<(() => void) | null>(null);
  const autoRunSeqRef = useRef<number>(0);
  const regenAbortMapRef = useRef<Map<string, AbortController>>(new Map());
  const promoteAbortMapRef = useRef<Map<string, AbortController>>(new Map());
  const onCloseRef = useRef(onClose);
  const dirtyRef = useRef(dirty);
  const mountedRef = useRef(true);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    dirtyRef.current = dirty;
    if (!dirty) {
      setPendingDirtyAction(null);
    }
  }, [dirty]);

  const requestClose = useCallback(() => {
    if (dirtyRef.current) {
      setPendingDirtyAction("close");
      return;
    }
    setPendingDirtyAction(null);
    onCloseRef.current();
  }, []);

  const handleForceClose = useCallback(() => {
    setPendingDirtyAction(null);
    setDirty(false);
    onCloseRef.current();
  }, []);

  const safeId = useMemo(() => encodeURIComponent(novelId), [novelId]);
  const basePath = useMemo(
    () => `${API_BASE}/api/novels/${safeId}/chapters/${chapterNum}/storyboard`,
    [safeId, chapterNum]
  );
  const activeBasePathRef = useRef(basePath);
  activeBasePathRef.current = basePath;

  const stopAutoProducePolling = useCallback(() => {
    autoRunSeqRef.current += 1;
    if (autoUnsubRef.current) {
      autoUnsubRef.current();
      autoUnsubRef.current = null;
    }
    autoAbortRef.current?.abort();
    autoAbortRef.current = null;
  }, []);

  const stopRenderTracking = useCallback(() => {
    renderRunSeqRef.current += 1;
    if (renderUnsubRef.current) {
      renderUnsubRef.current();
      renderUnsubRef.current = null;
    }
    renderAbortRef.current?.abort();
    renderAbortRef.current = null;
  }, []);

  const abortAllPending = useCallback(() => {
    stopAutoProducePolling();
    stopRenderTracking();
    abortRef.current?.abort();
    abortRef.current = null;
    actionAbortRef.current?.abort();
    actionAbortRef.current = null;
    regenAbortMapRef.current.forEach((ctrl) => ctrl.abort());
    regenAbortMapRef.current.clear();
    promoteAbortMapRef.current.forEach((ctrl) => ctrl.abort());
    promoteAbortMapRef.current.clear();
  }, [stopAutoProducePolling, stopRenderTracking]);

  useEffect(() => {
    setMounted(true);
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortAllPending();
    };
  }, [abortAllPending]);

  const loadStoryboard = useCallback(async () => {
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
        setStoryboard(null);
        setVideoUrl(null);
        setSubtitleUrl(null);
        setVideoMeta({});
        setDirty(false);
        return;
      }
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as StoryboardApiResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return;
      }
      const sb = extractStoryboardFromResponse(json);
      setStoryboard(sb);
      setAssetBibleLinked(Boolean(json.asset_bible_linked));
      const normalizedBackends = normalizeVideoBackends(json.video_backends);
      if (normalizedBackends) {
        setVideoBackendsMeta(normalizedBackends);
      }
      setDirty(false);
      setImgErrorMap({});
      if (json.has_video && json.video_url) {
        setVideoUrl(json.video_url);
        setVideoTs(Date.now());
      } else if (json.video_url) {
        setVideoUrl(json.video_url);
        setVideoTs(Date.now());
      } else {
        setVideoUrl(null);
      }
      if (json.has_subtitle && json.subtitle_url) {
        setSubtitleUrl(json.subtitle_url);
      } else if (json.subtitle_url) {
        setSubtitleUrl(json.subtitle_url);
      } else {
        setSubtitleUrl(null);
      }
      setVideoMeta({
        shotCount:
          typeof json.shot_count === "number" ? json.shot_count : undefined,
        durationSec:
          typeof json.duration_sec === "number"
            ? json.duration_sec
            : undefined,
        sizeBytes:
          typeof json.size_bytes === "number" ? json.size_bytes : undefined,
      });
      if (sb?.style || sb?.art_style) {
        setArtStyle(String(sb.style ?? sb.art_style));
      }
      if (sb?.shots && sb.shots.length > 0) {
        const now = Date.now();
        const tsInit: Record<string, number> = {};
        for (const shot of sb.shots) {
          tsInit[String(shot.shot_id)] = now;
        }
        setImgTsMap(tsInit);
      } else {
        setImgTsMap({});
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (
        !controller.signal.aborted &&
        mountedRef.current &&
        activeBasePathRef.current === reqBasePath
      ) {
        setError(e instanceof Error ? e.message : "加载分镜表失败");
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
  }, [basePath]);

  const requestRefresh = useCallback(() => {
    if (dirtyRef.current) {
      setPendingDirtyAction("refresh");
      return;
    }
    setPendingDirtyAction(null);
    void loadStoryboard();
  }, [loadStoryboard]);

  const handleConfirmRefresh = useCallback(() => {
    setPendingDirtyAction(null);
    setDirty(false);
    void loadStoryboard();
  }, [loadStoryboard]);

  useBodyScrollLock(open);
  useTopModalEscape(open, requestClose);

  // Chapter switch / open data loading (only depends on open & basePath)
  useEffect(() => {
    abortAllPending();
    setPendingDirtyAction(null);
    setStoryboard(null);
    setVideoUrl(null);
    setSubtitleUrl(null);
    setVideoMeta({});
    setDirty(false);
    setRegeneratingMap({});
    setImgErrorMap({});
    setImgTsMap({});
    setAssetBibleLinked(false);
    setPromotingMap({});
    setPromotedLabelMap({});
    setError(null);
    setNotice(null);
    setRenderTaskId(null);
    setRenderProgress(0);
    setRenderProgressMsg("");
    setGenerating(false);
    setSaving(false);
    setRendering(false);
    setAutoProducing(false);
    setAutoTaskId(null);
    setAutoProgress(0);
    setAutoProgressMsg("");

    if (!open) {
      setLoading(false);
      return;
    }

    loadStoryboard();
    return () => {
      abortAllPending();
    };
  }, [open, basePath, loadStoryboard, abortAllPending]);

  const handleGenerateStoryboard = async () => {
    const reqBasePath = basePath;
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setGenerating(true);
    setError(null);
    setNotice(null);
    setRenderTaskId(null);
    try {
      const styleValue = artStyle.trim() || "国风仙侠电影感";
      const res = await fetch(`${reqBasePath}/generate`, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({
          num_shots: shotCount,
          target_shots: shotCount,
          style: styleValue,
          art_style: styleValue,
        }),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as StoryboardApiResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return;
      }
      const sb = extractStoryboardFromResponse(json);
      if (typeof json.asset_bible_linked === "boolean") {
        setAssetBibleLinked(json.asset_bible_linked);
      }
      setVideoUrl(null);
      setSubtitleUrl(null);
      setVideoMeta({});
      if (sb) {
        setStoryboard(sb);
        setDirty(false);
        setImgErrorMap({});
        const now = Date.now();
        const tsNext: Record<string, number> = {};
        for (const shot of sb.shots) {
          tsNext[String(shot.shot_id)] = now;
        }
        setImgTsMap(tsNext);
        setNotice(`已成功提取 ${sb.shots.length} 组漫剧分镜与角色定妆锚点。`);
      } else {
        setNotice("分镜生成请求已完成，请刷新查看最新分镜表。");
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setError(e instanceof Error ? e.message : "提取漫剧分镜失败");
      }
    } finally {
      if (actionAbortRef.current === controller) {
        actionAbortRef.current = null;
      }
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setGenerating(false);
      }
    }
  };

  const handleSaveStoryboard = async (): Promise<boolean> => {
    if (!storyboard) return false;
    const reqBasePath = basePath;
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const payloadStoryboard: StoryboardData = {
        ...storyboard,
        style: artStyle.trim() || storyboard.style || "国风仙侠电影感",
      };
      const res = await fetch(reqBasePath, {
        method: "PUT",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({ storyboard: payloadStoryboard }),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as StoryboardApiResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return false;
      }
      const sb = extractStoryboardFromResponse(json);
      if (sb) {
        setStoryboard(sb);
      } else {
        setStoryboard(payloadStoryboard);
      }
      setDirty(false);
      setNotice("分镜表修改已保存。");
      return true;
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return false;
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setError(e instanceof Error ? e.message : "保存分镜表失败");
      }
      return false;
    } finally {
      if (actionAbortRef.current === controller) {
        actionAbortRef.current = null;
      }
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setSaving(false);
      }
    }
  };

  const handleRenderVideo = async () => {
    if (!storyboard || storyboard.shots.length === 0) {
      setError("当前没有可合成的分镜，请先提取漫剧分镜。");
      return;
    }
    const reqBasePath = basePath;
    stopRenderTracking();
    const renderSeq = renderRunSeqRef.current;

    setRendering(true);
    setError(null);
    setNotice(null);
    setRenderTaskId(null);
    setRenderProgress(0);
    setRenderProgressMsg("");

    const controller = new AbortController();
    renderAbortRef.current = controller;
    let timedOut = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, RENDER_TIMEOUT_MS);

    let trackingAsyncTask = false;

    try {
      // Auto-save unsaved edits before submitting render task
      if (dirty) {
        const savedOk = await handleSaveStoryboard();
        if (
          !savedOk ||
          controller.signal.aborted ||
          !mountedRef.current ||
          activeBasePathRef.current !== reqBasePath
        ) {
          return;
        }
      }
      const res = await fetch(`${reqBasePath}/render`, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({
          use_multi_role_audio: useMultiRoleAudio,
          use_ai_video: useAiVideo,
          video_backend: videoBackend === "auto" ? undefined : videoBackend,
          max_ai_video_shots: Math.max(1, Math.min(10, maxAiVideoShots)),
          reuse_cached_i2v: reuseCachedI2v,
          async_mode: useAiVideo,
          transition,
          bgm_ducking: bgmDucking,
        }),
      });
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as RenderTaskResponse;
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return;
      }
      if (json.video_url) {
        setVideoUrl(json.video_url);
        setSubtitleUrl(json.subtitle_url ?? null);
        setVideoMeta({
          shotCount:
            typeof json.shot_count === "number"
              ? json.shot_count
              : storyboard.shots.length,
          durationSec:
            typeof json.duration_sec === "number"
              ? json.duration_sec
              : undefined,
          sizeBytes:
            typeof json.size_bytes === "number" ? json.size_bytes : undefined,
        });
        setVideoTs(Date.now());
        setRenderTaskId(null);
        const aiTelemetry = formatAiVideoTelemetry(json);
        setNotice(
          `竖屏漫剧 MP4 合成完成（共 ${json.shot_count ?? storyboard.shots.length} 镜${
            typeof json.duration_sec === "number"
              ? ` · ${formatDurationSec(json.duration_sec)}`
              : ""
          }${aiTelemetry ? ` · ${aiTelemetry}` : ""}），已在顶部播放器就绪！`
        );
      } else if (json.task_id) {
        const taskId = String(json.task_id);
        trackingAsyncTask = true;
        setRenderTaskId(taskId);
        setRenderProgress(0.05);
        setRenderProgressMsg("竖屏漫剧 MP4 合成任务已入队，实时监听进度中...");

        const isRenderStale = () =>
          !mountedRef.current ||
          activeBasePathRef.current !== reqBasePath ||
          renderRunSeqRef.current !== renderSeq;

        renderUnsubRef.current = subscribeTaskProgress(taskId, {
          pollIntervalMs: AUTO_PRODUCE_POLL_INTERVAL_MS,
          onUpdate: (task) => {
            if (isRenderStale()) return;
            if (
              typeof task.progress === "number" &&
              Number.isFinite(task.progress)
            ) {
              setRenderProgress(Math.max(0, Math.min(1, task.progress)));
            }
            if (
              typeof task.progress_msg === "string" &&
              task.progress_msg.trim()
            ) {
              setRenderProgressMsg(task.progress_msg);
            }
          },
          onDone: (task) => {
            if (isRenderStale()) return;
            renderUnsubRef.current = null;
            if (task.status === "completed") {
              const renderResult = parseTaskResult<RenderTaskResponse>(
                task.result
              );
              const aiTelemetry = formatAiVideoTelemetry(renderResult);
              setRenderProgress(1);
              setRenderProgressMsg("合成完成，正在刷新成片预览...");
              void (async () => {
                await loadStoryboard();
                if (isRenderStale()) return;
                setRendering(false);
                setRenderTaskId(null);
                setNotice(
                  aiTelemetry
                    ? `竖屏漫剧 MP4 异步合成完成（${aiTelemetry}），已在顶部播放器就绪！`
                    : "竖屏漫剧 MP4 异步合成完成，已在顶部播放器就绪！"
                );
              })();
              return;
            }
            setRendering(false);
            setRenderTaskId(null);
            setError(
              task.status === "cancelled"
                ? "竖屏漫剧合成任务已被取消。"
                : formatTaskError(task.error, "竖屏漫剧合成任务执行失败")
            );
          },
          onError: (err) => {
            if (isRenderStale()) return;
            renderUnsubRef.current = null;
            setRendering(false);
            setRenderTaskId(null);
            setRenderProgressMsg("");
            setError(
              err instanceof Error
                ? `实时监听合成任务失败：${err.message}`
                : "实时监听合成任务失败"
            );
          },
        });
      } else if (json.status === "queued") {
        setRenderTaskId("已加入队列");
        setNotice("竖屏漫剧 MP4 合成任务已排队。");
      } else {
        setNotice(json.message || "竖屏漫剧 MP4 合成请求已完成。");
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") {
        if (
          timedOut &&
          mountedRef.current &&
          activeBasePathRef.current === reqBasePath
        ) {
          setError("视频合成等待超时（180s），请稍后刷新查看或重试。");
        }
      } else if (
        mountedRef.current &&
        activeBasePathRef.current === reqBasePath
      ) {
        setError(e instanceof Error ? e.message : "提交竖屏漫剧合成任务失败");
      }
    } finally {
      window.clearTimeout(timeoutId);
      if (renderAbortRef.current === controller) {
        renderAbortRef.current = null;
      }
      if (
        !trackingAsyncTask &&
        mountedRef.current &&
        activeBasePathRef.current === reqBasePath
      ) {
        setRendering(false);
      }
    }
  };

  const handleAutoProduce = async () => {
    const reqBasePath = basePath;
    const shouldSyncAssetBible = autoSyncAssetBible;
    stopAutoProducePolling();
    const runSeq = autoRunSeqRef.current;

    const controller = new AbortController();
    autoAbortRef.current = controller;

    setAutoProducing(true);
    setAutoTaskId(null);
    setAutoProgress(0.02);
    setAutoProgressMsg("正在提交全自动出片任务...");
    setError(null);
    setNotice(null);
    setRenderTaskId(null);

    const isStale = () =>
      controller.signal.aborted ||
      !mountedRef.current ||
      activeBasePathRef.current !== reqBasePath ||
      autoRunSeqRef.current !== runSeq;

    try {
      // Auto-save unsaved edits before starting unattended production
      if (storyboard && dirty) {
        const savedOk = await handleSaveStoryboard();
        if (!savedOk || isStale()) {
          if (mountedRef.current && activeBasePathRef.current === reqBasePath && autoRunSeqRef.current === runSeq) {
            setAutoProducing(false);
          }
          return;
        }
      }

      const res = await fetch(`${reqBasePath}/auto-produce`, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...getStoredApiKeysHeader(),
        },
        body: JSON.stringify({
          target_shots: shotCount,
          max_qc_retries: autoMaxQcRetries,
          force_regenerate_images: autoForceRegenerate,
          use_decision_gate: true,
          use_audio_drama: useMultiRoleAudio,
          use_ai_video: useAiVideo,
          video_backend: videoBackend === "auto" ? undefined : videoBackend,
          max_ai_video_shots: Math.max(1, Math.min(10, maxAiVideoShots)),
          reuse_cached_i2v: reuseCachedI2v,
          sync_to_asset_bible: shouldSyncAssetBible,
          async_mode: true,
        }),
      });

      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }

      const queued = (await res.json()) as AutoProduceQueueResponse;
      if (isStale()) return;

      const taskId = queued.task_id ? String(queued.task_id) : "";
      if (!taskId) {
        throw new Error("全自动出片任务提交成功，但未返回有效的 task_id");
      }

      setAutoTaskId(taskId);
      setAutoProgress(0.05);
      setAutoProgressMsg("任务已入队，准备执行分镜出图、d1 质检与 MP4 合成...");

      autoUnsubRef.current = subscribeTaskProgress(taskId, {
        pollIntervalMs: AUTO_PRODUCE_POLL_INTERVAL_MS,
        onUpdate: (task) => {
          if (isStale()) return;
          if (typeof task.progress === "number" && Number.isFinite(task.progress)) {
            setAutoProgress(Math.max(0, Math.min(1, task.progress)));
          }
          if (typeof task.progress_msg === "string" && task.progress_msg.trim()) {
            setAutoProgressMsg(task.progress_msg);
          }
        },
        onDone: (task) => {
          if (isStale()) return;
          autoUnsubRef.current = null;

          if (task.status === "completed") {
            const result = parseTaskResult<AutoProduceResultPayload>(task.result);
            setAutoProgress(1);
            setAutoProgressMsg("全自动出片完成，正在刷新分镜与成片预览...");
            void (async () => {
              await loadStoryboard();
              if (isStale()) return;

              setAutoProducing(false);
              setAutoTaskId(null);

              const renderedCount =
                typeof result?.images_generated === "number"
                  ? result.images_generated
                  : typeof result?.shot_count === "number"
                    ? result.shot_count
                    : shotCount;
              const qcRetries =
                typeof result?.qc_retries_total === "number"
                  ? result.qc_retries_total
                  : 0;
              const fallbackCount =
                typeof result?.image_fallback_count === "number"
                  ? result.image_fallback_count
                  : 0;
              const syncedStills =
                typeof result?.synced_stills_filled === "number"
                  ? result.synced_stills_filled
                  : 0;

              const extras: string[] = [];
              if (fallbackCount > 0) {
                extras.push(`降级分镜卡 ${fallbackCount} 镜`);
              }
              if (syncedStills > 0) {
                extras.push(`回填资产圣经 ${syncedStills} 槽位`);
              }
              if (shouldSyncAssetBible || syncedStills > 0) {
                window.dispatchEvent(
                  new CustomEvent("ai-novel:asset-bible-updated", {
                    detail: { novelId },
                  })
                );
              }
              const aiTelemetry = formatAiVideoTelemetry(result);
              const aiSuffix = aiTelemetry ? ` · ${aiTelemetry}` : "";
              const extraText = extras.length > 0 ? `（${extras.join(" · ")}）` : "";

              setNotice(
                `全自动出片完成：出图 ${renderedCount} 镜 · 质检重绘 ${qcRetries} 次 · 已生成成片 MP4${aiSuffix}${extraText}`
              );
            })();
            return;
          }

          setAutoProducing(false);
          setAutoTaskId(null);
          setError(
            task.status === "cancelled"
              ? "全自动出片任务已被取消。"
              : formatTaskError(task.error, "全自动出片任务执行失败")
          );
        },
        onError: (pollErr) => {
          if (isStale()) return;
          autoUnsubRef.current = null;
          setAutoProducing(false);
          setAutoTaskId(null);
          setError(
            pollErr instanceof Error
              ? `查询全自动出片任务进度失败：${pollErr.message}`
              : "查询全自动出片任务进度失败"
          );
        },
      });
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (
        mountedRef.current &&
        activeBasePathRef.current === reqBasePath &&
        autoRunSeqRef.current === runSeq
      ) {
        setAutoProducing(false);
        setAutoTaskId(null);
        setError(e instanceof Error ? e.message : "提交全自动出片任务失败");
      }
    }
  };

  const handleRegenerateShotImage = async (shot: StoryboardShot) => {
    const reqBasePath = basePath;
    const key = String(shot.shot_id);
    regenAbortMapRef.current.get(key)?.abort();
    const controller = new AbortController();
    regenAbortMapRef.current.set(key, controller);

    setRegeneratingMap((prev) => ({ ...prev, [key]: true }));
    setError(null);
    try {
      const promptText = getShotVisualPrompt(shot);
      const res = await fetch(
        `${reqBasePath}/shots/${encodeURIComponent(key)}/regenerate-image`,
        {
          method: "POST",
          signal: controller.signal,
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            visual_prompt: promptText,
            image_prompt: promptText,
            prompt: promptText,
            style: artStyle.trim() || storyboard?.style || "国风仙侠电影感",
            shot,
          }),
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const json = (await res.json()) as {
        shot?: StoryboardShot;
        image_path?: string;
        qc_score?: number;
        qc_feedback?: string;
        qc_passed?: boolean;
        used_reference_image?: string | null;
        reference_character?: string | null;
      };
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return;
      }
      const updatedShot: Partial<StoryboardShot> = json.shot ?? {
        image_path: json.image_path,
        qc_score: json.qc_score,
        qc_feedback: json.qc_feedback,
        qc_passed: json.qc_passed,
        used_reference_image: json.used_reference_image,
        reference_character: json.reference_character,
      };

      setStoryboard((prev) => {
        if (!prev) return prev;
        return {
          ...prev,
          shots: prev.shots.map((s) =>
            String(s.shot_id) === key
              ? {
                  ...s,
                  ...updatedShot,
                  image_path:
                    updatedShot.image_path ?? s.image_path ?? `shot_${key}.png`,
                }
              : s
          ),
        };
      });
      setImgErrorMap((prev) => ({ ...prev, [key]: false }));
      setImgTsMap((prev) => ({ ...prev, [key]: Date.now() }));
      if (typeof updatedShot.qc_score === "number") {
        setNotice(
          `镜头 #${key} 重绘完成，d1-2B 视觉质检 ${formatQcScore(updatedShot.qc_score)}/10。`
        );
      } else {
        setNotice(`镜头 #${key} 重绘完成。`);
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setError(
          e instanceof Error
            ? `镜头 #${key} 重绘失败：${e.message}`
            : `镜头 #${key} 重绘失败`
        );
      }
    } finally {
      if (regenAbortMapRef.current.get(key) === controller) {
        regenAbortMapRef.current.delete(key);
      }
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setRegeneratingMap((prev) => ({ ...prev, [key]: false }));
      }
    }
  };

  const updateShot = (
    shotId: string | number,
    updater: (shot: StoryboardShot) => StoryboardShot
  ) => {
    const key = String(shotId);
    setStoryboard((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        shots: prev.shots.map((s) =>
          String(s.shot_id) === key ? updater(s) : s
        ),
      };
    });
    setDirty(true);
  };

  const handleToggleMotionMode = (
    shotId: string | number,
    nextMode: MotionMode
  ) => {
    updateShot(shotId, (shot) => {
      const next: StoryboardShot = {
        ...shot,
        asset_mode: nextMode,
        motion_mode: nextMode,
      };
      if ("motion_type" in shot) {
        next.motion_type = nextMode;
      }
      return next;
    });
  };

  const handleNarrationChange = (shotId: string | number, value: string) => {
    updateShot(shotId, (shot) => {
      const next: StoryboardShot = { ...shot, narration: value };
      if ("dialogue" in shot && !("narration" in shot)) {
        next.dialogue = value;
      }
      if ("voiceover" in shot && !("narration" in shot)) {
        next.voiceover = value;
      }
      return next;
    });
  };

  const handleVisualPromptChange = (shotId: string | number, value: string) => {
    updateShot(shotId, (shot) => {
      const next: StoryboardShot = { ...shot, visual_prompt: value };
      if ("image_prompt" in shot && !("visual_prompt" in shot)) {
        next.image_prompt = value;
      }
      if ("prompt" in shot && !("visual_prompt" in shot)) {
        next.prompt = value;
      }
      return next;
    });
  };

  const handlePromoteShotStill = async (
    shot: StoryboardShot,
    target: "cover" | "protagonist" | "world"
  ) => {
    if (!shot.image_path) return;
    const reqBasePath = basePath;
    const shotKey = String(shot.shot_id);
    const relPath = normalizeStillRelPath(shot.image_path);
    if (!relPath) return;

    promoteAbortMapRef.current.get(shotKey)?.abort();
    const controller = new AbortController();
    promoteAbortMapRef.current.set(shotKey, controller);

    setPromotingMap((prev) => ({ ...prev, [shotKey]: target }));
    setError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${safeId}/asset-bible/assign-still`,
        {
          method: "POST",
          signal: controller.signal,
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({ rel_path: relPath, target }),
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      if (
        controller.signal.aborted ||
        !mountedRef.current ||
        activeBasePathRef.current !== reqBasePath
      ) {
        return;
      }
      const confirmMap: Record<"cover" | "protagonist" | "world", string> = {
        cover: "已设为封面",
        protagonist: "已设为主角图",
        world: "已设为世界观",
      };
      setPromotedLabelMap((prev) => ({
        ...prev,
        [shotKey]: confirmMap[target],
      }));
      window.dispatchEvent(
        new CustomEvent("ai-novel:asset-bible-updated", { detail: { novelId } })
      );
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setError(e instanceof Error ? e.message : "设为资产圣经原画失败");
      }
    } finally {
      if (promoteAbortMapRef.current.get(shotKey) === controller) {
        promoteAbortMapRef.current.delete(shotKey);
      }
      if (mountedRef.current && activeBasePathRef.current === reqBasePath) {
        setPromotingMap((prev) => ({ ...prev, [shotKey]: null }));
      }
    }
  };

  const handleDeleteShot = (shotId: string | number) => {
    const key = String(shotId);
    setStoryboard((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        shots: prev.shots.filter((s) => String(s.shot_id) !== key),
      };
    });
    setDirty(true);
  };

  if (!open || !mounted || typeof document === "undefined") return null;

  const shots = storyboard?.shots ?? [];
  const characterAnchors = normalizeCharacterAnchors(
    storyboard?.character_anchors
  );
  const aiVideoShots = shots.filter(
    (s) => getShotMotionMode(s) === "ai_video"
  );
  const aiVideoCount = aiVideoShots.length;
  const staticCount = shots.length - aiVideoCount;
  const renderedImagesCount = shots.filter(
    (s) => Boolean(s.image_path || s.image_url)
  ).length;

  const clampedMaxAiVideoShots = Math.max(1, Math.min(10, maxAiVideoShots));
  const cachedAiShots = reuseCachedI2v
    ? aiVideoShots.filter(
        (s) =>
          typeof s.i2v_clip_path === "string" &&
          s.i2v_clip_path.trim().length > 0
      ).length
    : 0;
  const pendingNewAiShots = Math.max(0, aiVideoCount - cachedAiShots);
  const newPaidShots = Math.min(pendingNewAiShots, clampedMaxAiVideoShots);
  const overflowKenBurnsShots = Math.max(
    0,
    pendingNewAiShots - clampedMaxAiVideoShots
  );
  const activeVideoBackendMeta =
    videoBackend === "auto"
      ? videoBackendsMeta.find((b) => b.configured) ?? videoBackendsMeta[0]
      : videoBackendsMeta.find((b) => b.id === videoBackend) ??
        videoBackendsMeta[0];
  const activeUnitCost = activeVideoBackendMeta?.unit_cost_usd ?? 0.14;
  const estAiVideoUsd = newPaidShots * activeUnitCost;

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/30 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label="推文漫剧交互式分镜台"
      onClick={requestClose}
    >
      <div
        className="flex h-full w-full max-w-4xl flex-col bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Drawer Header */}
        <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-highlight/10 text-highlight">
              <Clapperboard className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="truncate text-base font-semibold text-ink">
                  推文漫剧交互式分镜台
                </h2>
                {assetBibleLinked && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2 py-0.5 text-[10px] font-semibold text-indigo-700 ring-1 ring-indigo-200">
                    <Palette className="h-3 w-3" />
                    已继承资产圣经定妆
                  </span>
                )}
                {dirty && (
                  <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-800">
                    有未保存修改
                  </span>
                )}
              </div>
              <p className="truncate text-xs text-slate-500">
                第 {chapterNum} 章{chapterTitle ? ` · ${chapterTitle}` : ""} · 9:16 竖屏漫剧工作台
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={requestRefresh}
              disabled={loading || generating || saving || rendering || autoProducing}
              className="rounded-lg border border-slate-200 p-1.5 text-slate-500 transition hover:bg-shell hover:text-ink disabled:opacity-50"
              title="重新加载分镜表"
              aria-label="重新加载分镜表"
            >
              <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              type="button"
              onClick={requestClose}
              className="rounded-lg border border-slate-200 p-1.5 text-slate-500 transition hover:bg-shell hover:text-ink"
              title="关闭"
              aria-label="关闭漫剧分镜台"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Inline Unsaved-Changes Confirmation Bar */}
        {pendingDirtyAction && dirty && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-200 bg-amber-50 px-6 py-2.5 text-xs text-amber-900"
          >
            <div className="flex items-center gap-2 font-medium">
              <AlertCircle className="h-4 w-4 shrink-0 text-amber-700" />
              <span>
                {pendingDirtyAction === "close"
                  ? "有未保存的分镜改动，确认放弃并关闭？"
                  : "有未保存的分镜改动，重新加载将丢弃当前编辑，确认刷新？"}
              </span>
            </div>
            <div className="flex items-center gap-2">
              {pendingDirtyAction === "close" ? (
                <>
                  <button
                    type="button"
                    onClick={handleForceClose}
                    className="rounded-lg border border-rose-200 bg-white px-3 py-1 text-xs font-semibold text-rose-700 transition hover:bg-rose-50"
                  >
                    放弃并关闭
                  </button>
                  <button
                    type="button"
                    onClick={() => setPendingDirtyAction(null)}
                    className="rounded-lg bg-amber-600 px-3 py-1 text-xs font-semibold text-white transition hover:bg-amber-700"
                  >
                    继续编辑
                  </button>
                </>
              ) : (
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
                    onClick={() => setPendingDirtyAction(null)}
                    className="rounded-lg bg-amber-600 px-3 py-1 text-xs font-semibold text-white transition hover:bg-amber-700"
                  >
                    取消
                  </button>
                </>
              )}
            </div>
          </div>
        )}

        {/* Sticky Top Toolbar */}
        <div className="border-b border-slate-200 bg-paper/50 px-6 py-3.5">
          <div className="flex flex-wrap items-center gap-2.5">
            {/* Shot Count Select */}
            <div className="flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-2.5 py-1.5">
              <span className="text-xs font-medium text-slate-500">镜头数</span>
              <select
                aria-label="目标镜头数"
                value={shotCount}
                onChange={(e) => setShotCount(Number(e.target.value))}
                disabled={generating || autoProducing}
                className="bg-transparent text-xs font-semibold text-ink outline-none"
              >
                {SHOT_COUNT_OPTIONS.map((n) => (
                  <option key={n} value={n}>
                    {n} 镜
                  </option>
                ))}
              </select>
            </div>

            {/* Art Style Input */}
            <div className="flex min-w-[180px] flex-1 items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 focus-within:border-accent focus-within:ring-1 focus-within:ring-accent/30">
              <span className="shrink-0 text-xs font-medium text-slate-500">
                画风
              </span>
              <input
                type="text"
                aria-label="漫剧画风"
                value={artStyle}
                onChange={(e) => {
                  setArtStyle(e.target.value);
                  if (storyboard) setDirty(true);
                }}
                placeholder="国风仙侠电影感"
                className="w-full bg-transparent text-xs text-ink outline-none placeholder:text-slate-400"
              />
            </div>

            {/* Generate Storyboard */}
            <button
              type="button"
              onClick={handleGenerateStoryboard}
              disabled={generating || rendering || autoProducing}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-ink shadow-sm transition hover:bg-shell disabled:cursor-not-allowed disabled:opacity-50"
            >
              {generating ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
              ) : (
                <Sparkles className="h-3.5 w-3.5 text-accent" />
              )}
              {generating ? "正在提取分镜..." : "一键提取漫剧分镜"}
            </button>

            {/* Save Edits */}
            <button
              type="button"
              onClick={handleSaveStoryboard}
              disabled={!storyboard || saving || generating || rendering || autoProducing}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-3.5 py-2 text-xs font-semibold transition disabled:cursor-not-allowed disabled:opacity-50 ${
                dirty
                  ? "border-accent/40 bg-accent/10 text-accent hover:bg-accent/15"
                  : "border-slate-200 bg-white text-ink hover:bg-shell"
              }`}
            >
              {saving ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
              {saving ? "保存中..." : "保存修改"}
            </button>

            {/* Render Vertical MP4 */}
            <button
              type="button"
              onClick={handleRenderVideo}
              disabled={
                !storyboard ||
                shots.length === 0 ||
                rendering ||
                generating ||
                autoProducing
              }
              className="inline-flex items-center gap-1.5 rounded-xl bg-accent px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-accent/90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {rendering ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Film className="h-3.5 w-3.5" />
              )}
              {rendering ? "正在合成竖屏 MP4..." : "一键合成竖屏漫剧 MP4"}
            </button>

            {/* Unattended Auto-Produce */}
            <button
              type="button"
              onClick={handleAutoProduce}
              disabled={loading || generating || saving || rendering || autoProducing}
              className="inline-flex items-center gap-1.5 rounded-xl bg-highlight px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-highlight/90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {autoProducing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Zap className="h-3.5 w-3.5" />
              )}
              {autoProducing
                ? `全自动出片中 ${Math.round(autoProgress * 100)}%...`
                : "一键全自动出片（出图 + d1 质检 + 配音 + MP4）"}
            </button>
          </div>

          {/* Render Options Strip */}
          <div className="mt-2.5 flex flex-wrap items-center gap-x-5 gap-y-2 rounded-xl border border-slate-200/80 bg-white/80 px-3 py-2 text-xs">
            <span className="text-[11px] font-semibold text-slate-500">
              合成选项
            </span>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-ink select-none">
              <input
                type="checkbox"
                checked={useMultiRoleAudio}
                onChange={(e) => setUseMultiRoleAudio(e.target.checked)}
                disabled={rendering || autoProducing}
                className="h-3.5 w-3.5 rounded border-slate-300 accent-accent"
              />
              <span className="font-medium">🎙️ 融合多角色情绪配音</span>
              <span className="hidden text-[11px] text-slate-400 sm:inline">
                （复用广播剧引擎）
              </span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-ink select-none">
              <input
                type="checkbox"
                checked={useAiVideo}
                onChange={(e) => setUseAiVideo(e.target.checked)}
                disabled={rendering || autoProducing}
                className="h-3.5 w-3.5 rounded border-slate-300 accent-highlight"
              />
              <span className="font-medium">🎬 高燃镜调 AI 视频</span>
              <span className="hidden text-[11px] text-slate-400 sm:inline">
                （未勾选走免费 Ken Burns）
              </span>
            </label>
            <label className="inline-flex items-center gap-1.5 text-ink select-none">
              <span className="font-medium text-slate-600">🎞️ 镜头转场</span>
              <select
                aria-label="镜头转场"
                value={transition}
                onChange={(e) =>
                  setTransition(e.target.value as TransitionType)
                }
                disabled={rendering || autoProducing}
                className="rounded-lg border border-slate-200 bg-white px-2 py-0.5 text-xs font-semibold text-ink outline-none focus:border-accent disabled:opacity-50"
              >
                <option value="fade">电影淡入淡出</option>
                <option value="smoothleft">平滑横推</option>
                <option value="dissolve">柔和溶解</option>
                <option value="zoomin">推进转场</option>
                <option value="none">硬切无转场</option>
              </select>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-ink select-none">
              <input
                type="checkbox"
                checked={bgmDucking}
                onChange={(e) => setBgmDucking(e.target.checked)}
                disabled={rendering || autoProducing}
                className="h-3.5 w-3.5 rounded border-slate-300 accent-accent"
              />
              <span className="font-medium">🎚️ 人声 BGM 自动闪避</span>
            </label>
          </div>

          {/* Climax Motion Shot (I2V) Parameters Strip */}
          {useAiVideo && (
            <div className="mt-2 space-y-2 rounded-xl border border-amber-200/80 bg-amber-50/40 px-3 py-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-amber-900">
                  <Video className="h-3.5 w-3.5 text-highlight" />
                  高潮镜头 I2V 动态视频参数
                </span>

                {/* I2V Engine Select */}
                <label className="inline-flex items-center gap-1.5 text-ink select-none">
                  <span className="text-[11px] font-medium text-slate-600">
                    I2V 引擎
                  </span>
                  <select
                    aria-label="I2V 引擎"
                    value={videoBackend}
                    onChange={(e) =>
                      setVideoBackend(e.target.value as VideoBackendOption)
                    }
                    disabled={rendering || autoProducing}
                    className="rounded-lg border border-slate-200 bg-white px-2 py-0.5 text-xs font-semibold text-ink outline-none focus:border-highlight disabled:opacity-50"
                  >
                    <option value="auto">自动（全局配置）</option>
                    {videoBackendsMeta.map((backend) => (
                      <option key={backend.id} value={backend.id}>
                        {backend.configured ? "● " : "○ "}
                        {backend.label}（{backend.configured ? "已配置" : "未配置"} · ~$
                        {backend.unit_cost_usd.toFixed(2)}/镜）
                      </option>
                    ))}
                  </select>
                </label>

                {/* Max AI Video Shots per Chapter */}
                <label
                  className="inline-flex items-center gap-1.5 text-ink select-none"
                  title="限制单章新生成 AI 动态视频的镜头上限，防误烧额度，超出镜头自动降级免费 Ken Burns"
                >
                  <span className="text-[11px] font-medium text-slate-600">
                    单章上限
                  </span>
                  <select
                    aria-label="单章上限"
                    value={clampedMaxAiVideoShots}
                    onChange={(e) =>
                      setMaxAiVideoShots(
                        Math.max(1, Math.min(10, Number(e.target.value) || 3))
                      )
                    }
                    disabled={rendering || autoProducing}
                    className="rounded-lg border border-slate-200 bg-white px-2 py-0.5 text-xs font-semibold text-ink outline-none focus:border-highlight disabled:opacity-50"
                  >
                    {MAX_AI_VIDEO_SHOT_OPTIONS.map((n) => (
                      <option key={n} value={n}>
                        {n} 镜
                      </option>
                    ))}
                  </select>
                  <span className="hidden text-[11px] text-slate-500 md:inline">
                    （超出自动降级 Ken Burns）
                  </span>
                </label>

                {/* Reuse Cached I2V Checkbox */}
                <label className="inline-flex cursor-pointer items-center gap-1.5 text-ink select-none">
                  <input
                    type="checkbox"
                    checked={reuseCachedI2v}
                    onChange={(e) => setReuseCachedI2v(e.target.checked)}
                    disabled={rendering || autoProducing}
                    className="h-3.5 w-3.5 rounded border-slate-300 accent-emerald-600"
                  />
                  <span className="font-medium">复用已生成动态片段（$0）</span>
                </label>
              </div>

              {/* Live Cost Estimation Pill */}
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`inline-flex flex-wrap items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium ${
                    overflowKenBurnsShots > 0
                      ? "border-amber-300 bg-amber-100/70 text-amber-900"
                      : newPaidShots === 0 && cachedAiShots > 0
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                        : "border-slate-200 bg-white text-ink"
                  }`}
                >
                  <span>
                    高潮 I2V：拟新生成{" "}
                    <strong className="font-semibold text-highlight">
                      {newPaidShots}
                    </strong>{" "}
                    镜（约{" "}
                    <strong className="font-mono font-semibold">
                      ${estAiVideoUsd.toFixed(2)}
                    </strong>
                    ）· 缓存复用{" "}
                    <strong className="font-semibold text-emerald-700">
                      {cachedAiShots}
                    </strong>{" "}
                    镜
                  </span>
                  {overflowKenBurnsShots > 0 && (
                    <span className="font-semibold text-amber-800">
                      · 超出上限 {overflowKenBurnsShots} 镜将自动降级 Ken Burns
                    </span>
                  )}
                  {shots.length > 0 && aiVideoCount === 0 && (
                    <span className="text-slate-500">
                      · 当前分镜均设为免费静态图
                    </span>
                  )}
                </span>
                {videoBackend !== "auto" &&
                  activeVideoBackendMeta &&
                  !activeVideoBackendMeta.configured && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-800 ring-1 ring-amber-200">
                      <AlertCircle className="h-3 w-3 shrink-0" />
                      当前所选引擎未配置 API Key
                    </span>
                  )}
              </div>
            </div>
          )}

          {/* Unattended Auto-Produce Options Strip */}
          <div className="mt-2 flex flex-wrap items-center gap-x-5 gap-y-2 rounded-xl border border-highlight/20 bg-highlight/[0.04] px-3 py-2 text-xs">
            <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-highlight">
              <Zap className="h-3 w-3" />
              全自动出片选项
            </span>
            <label className="inline-flex items-center gap-1.5 text-ink select-none">
              <span className="text-[11px] text-slate-600">
                d1 质检不通过自动重绘次数
              </span>
              <select
                aria-label="d1 质检不通过自动重绘次数"
                value={autoMaxQcRetries}
                onChange={(e) => setAutoMaxQcRetries(Number(e.target.value))}
                disabled={autoProducing}
                className="rounded-lg border border-slate-200 bg-white px-2 py-0.5 text-xs font-semibold text-ink outline-none focus:border-highlight disabled:opacity-50"
              >
                <option value={0}>0 次</option>
                <option value={1}>1 次</option>
                <option value={2}>2 次</option>
              </select>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-ink select-none">
              <input
                type="checkbox"
                checked={autoSyncAssetBible}
                onChange={(e) => setAutoSyncAssetBible(e.target.checked)}
                disabled={autoProducing}
                className="h-3.5 w-3.5 rounded border-slate-300 accent-highlight"
              />
              <span className="font-medium">同步精选剧照到资产圣经</span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-ink select-none">
              <input
                type="checkbox"
                checked={autoForceRegenerate}
                onChange={(e) => setAutoForceRegenerate(e.target.checked)}
                disabled={autoProducing}
                className="h-3.5 w-3.5 rounded border-slate-300 accent-highlight"
              />
              <span className="font-medium">强制重绘已有镜头</span>
            </label>
          </div>

          {/* Live Auto-Produce Progress Bar */}
          {autoProducing && (
            <div className="mt-2.5 rounded-xl border border-highlight/25 bg-white px-3.5 py-3 shadow-sm">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex min-w-0 items-center gap-2 text-ink">
                  <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-highlight" />
                  <span className="truncate font-medium">
                    {autoProgressMsg || "正在执行全自动漫剧生产..."}
                  </span>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {autoTaskId && (
                    <code className="hidden rounded bg-shell px-1.5 py-0.5 font-mono text-[10px] text-slate-500 sm:inline">
                      {autoTaskId.slice(0, 8)}
                    </code>
                  )}
                  <span className="font-mono text-xs font-semibold text-highlight">
                    {Math.round(autoProgress * 100)}%
                  </span>
                </div>
              </div>
              <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-100">
                <div
                  className="h-full rounded-full bg-highlight transition-all duration-300"
                  style={{
                    width: `${Math.max(4, Math.min(100, Math.round(autoProgress * 100)))}%`,
                  }}
                />
              </div>
            </div>
          )}

          {/* Render Task Submitted Callout */}
          {renderTaskId && (
            <div className="mt-3 space-y-2 rounded-xl border border-accent/25 bg-accent/5 px-3.5 py-2.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2 text-ink">
                  {rendering ? (
                    <Loader2 className="h-4 w-4 shrink-0 animate-spin text-accent" />
                  ) : (
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-accent" />
                  )}
                  <span className="truncate">
                    {renderProgressMsg || "竖屏漫剧合成任务已提交"}
                    <code className="ml-1.5 rounded bg-white px-1.5 py-0.5 font-mono text-[11px] font-semibold text-accent ring-1 ring-accent/20">
                      {renderTaskId}
                    </code>
                  </span>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {rendering && (
                    <span className="font-mono text-xs font-semibold text-accent">
                      {Math.round(renderProgress * 100)}%
                    </span>
                  )}
                  <Link
                    href="/tasks"
                    className="inline-flex items-center gap-1 rounded-lg bg-accent px-2.5 py-1 text-xs font-semibold text-white transition hover:bg-accent/90"
                  >
                    前往任务中心查看进度
                    <ExternalLink className="h-3 w-3" />
                  </Link>
                </div>
              </div>
              {rendering && (
                <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/80">
                  <div
                    className="h-full rounded-full bg-accent transition-all duration-300"
                    style={{
                      width: `${Math.max(4, Math.min(100, Math.round(renderProgress * 100)))}%`,
                    }}
                  />
                </div>
              )}
            </div>
          )}
        </div>

        {/* Scrollable Body */}
        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5 text-sm">
          {/* Error Banner */}
          {error && (
            <div className="flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <div className="flex-1 leading-relaxed">{error}</div>
            </div>
          )}

          {/* Notice Banner */}
          {notice && !renderTaskId && (
            <div className="flex items-start gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 text-xs text-emerald-800">
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
              <div className="flex-1 leading-relaxed">{notice}</div>
            </div>
          )}

          {/* Rendered Vertical Comic Video Preview Bar */}
          {videoUrl && (
            <section className="rounded-2xl border border-accent/25 bg-gradient-to-br from-paper/70 via-white to-shell/60 p-4 shadow-sm">
              <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
                <div className="flex shrink-0 justify-center sm:justify-start">
                  <video
                    key={`${videoUrl}-${videoTs}`}
                    controls
                    playsInline
                    preload="metadata"
                    src={resolveMediaUrl(videoUrl, videoTs)}
                    className="max-h-72 rounded-xl bg-black shadow-md ring-1 ring-slate-200"
                  />
                </div>

                <div className="flex min-w-0 flex-1 flex-col justify-between gap-3">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                        <PlayCircle className="h-3.5 w-3.5" />
                        成品有声漫剧已就绪
                      </span>
                      <span className="rounded-full bg-shell px-2 py-0.5 text-[11px] text-slate-600">
                        9:16 竖屏 MP4
                      </span>
                    </div>
                    <h3 className="mt-2 text-sm font-semibold text-ink">
                      第 {chapterNum} 章成片预览
                      {chapterTitle ? ` · ${chapterTitle}` : ""}
                    </h3>
                    <p className="mt-0.5 text-xs text-slate-500">
                      所见即所得直接试看当前分镜成片，支持修改分镜后重新一键覆盖合成。
                    </p>
                  </div>

                  {/* Metadata Chips */}
                  <div className="grid grid-cols-3 gap-2">
                    <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                      <div className="flex items-center gap-1 text-[11px] text-slate-500">
                        <Clock className="h-3 w-3 text-accent" />
                        <span>成片时长</span>
                      </div>
                      <p className="mt-0.5 text-xs font-semibold text-ink">
                        {formatDurationSec(videoMeta.durationSec)}
                      </p>
                    </div>
                    <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                      <div className="flex items-center gap-1 text-[11px] text-slate-500">
                        <FilmIcon className="h-3 w-3 text-accent" />
                        <span>合成镜数</span>
                      </div>
                      <p className="mt-0.5 text-xs font-semibold text-ink">
                        {videoMeta.shotCount != null
                          ? `${videoMeta.shotCount} 镜`
                          : shots.length > 0
                            ? `${shots.length} 镜`
                            : "--"}
                      </p>
                    </div>
                    <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                      <div className="flex items-center gap-1 text-[11px] text-slate-500">
                        <HardDrive className="h-3 w-3 text-accent" />
                        <span>文件大小</span>
                      </div>
                      <p className="mt-0.5 text-xs font-semibold text-ink">
                        {formatFileSize(videoMeta.sizeBytes)}
                      </p>
                    </div>
                  </div>

                  {/* Download Actions */}
                  <div className="flex flex-wrap items-center gap-2 pt-1">
                    <a
                      href={resolveMediaUrl(videoUrl, videoTs)}
                      download={`chapter_${chapterNum}_comic.mp4`}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1.5 rounded-xl bg-accent px-3.5 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-accent/90"
                    >
                      <Download className="h-3.5 w-3.5" />
                      下载 MP4
                    </a>
                    {subtitleUrl && (
                      <a
                        href={resolveMediaUrl(subtitleUrl, videoTs)}
                        download={`chapter_${chapterNum}_comic.srt`}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-ink transition hover:bg-shell"
                      >
                        <FileText className="h-3.5 w-3.5 text-accent" />
                        下载 SRT 字幕
                      </a>
                    )}
                  </div>
                </div>
              </div>
            </section>
          )}

          {/* Initial Loading State */}
          {loading && !storyboard && (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-slate-50/60 py-16 text-slate-500">
              <Loader2 className="mb-2.5 h-6 w-6 animate-spin text-accent" />
              <p className="text-xs">正在加载本章漫剧分镜表与角色定妆锚点...</p>
            </div>
          )}

          {/* Empty State */}
          {!loading && !storyboard && (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-paper/40 px-6 py-14 text-center">
              <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-highlight/10 text-highlight">
                <Clapperboard className="h-6 w-6" />
              </div>
              <h3 className="text-sm font-semibold text-ink">
                尚未生成第 {chapterNum} 章推文漫剧分镜表
              </h3>
              <p className="mt-1.5 max-w-lg text-xs leading-relaxed text-slate-500">
                点击「一键提取漫剧分镜」，系统将自动提取当前小说设定中的角色定妆外貌锚点（确保跨镜头不换脸），并按镜头动态复杂度智能分配「免费静态图 Ken Burns」或「AI 动态视频」。
              </p>
              <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">
                <button
                  type="button"
                  onClick={handleGenerateStoryboard}
                  disabled={generating || autoProducing}
                  className="inline-flex items-center gap-2 rounded-xl bg-accent px-5 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-accent/90 disabled:opacity-50"
                >
                  {generating ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Sparkles className="h-4 w-4" />
                  )}
                  {generating ? "正在提取分镜表..." : `一键提取 ${shotCount} 镜漫剧分镜`}
                </button>
                <button
                  type="button"
                  onClick={handleAutoProduce}
                  disabled={generating || autoProducing}
                  className="inline-flex items-center gap-2 rounded-xl bg-highlight px-5 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-highlight/90 disabled:opacity-50"
                >
                  {autoProducing ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Zap className="h-4 w-4" />
                  )}
                  {autoProducing
                    ? `全自动出片中 ${Math.round(autoProgress * 100)}%...`
                    : "直接一键全自动出片"}
                </button>
              </div>
            </div>
          )}

          {/* Character Anchors Section */}
          {storyboard && (
            <section className="rounded-2xl border border-slate-200 bg-white p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Lock className="h-4 w-4 text-accent" />
                  <h3 className="text-sm font-semibold text-ink">
                    锁定角色定妆卡 ({characterAnchors.length})
                  </h3>
                  <span className="hidden rounded-full bg-accent/10 px-2 py-0.5 text-[11px] font-medium text-accent sm:inline">
                    跨镜头人物不换脸
                  </span>
                </div>

                {characterAnchors.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setAnchorsExpanded((v) => !v)}
                    className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-slate-500 transition hover:bg-shell hover:text-ink"
                  >
                    {anchorsExpanded ? "收起详情" : "展开外貌锚点"}
                    {anchorsExpanded ? (
                      <ChevronUp className="h-3.5 w-3.5" />
                    ) : (
                      <ChevronDown className="h-3.5 w-3.5" />
                    )}
                  </button>
                )}
              </div>

              <p className="mt-1 text-[11px] text-slate-500">
                自动从当前小说设定中提取角色外貌定妆锚点，在每镜重绘与视频合成中统一注入，避免跨镜头人物换脸。
              </p>

              {characterAnchors.length === 0 ? (
                <p className="mt-2.5 text-xs text-slate-400">
                  本章分镜未检测到具名角色定妆锚点
                </p>
              ) : anchorsExpanded ? (
                <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
                  {characterAnchors.map((anchor) => (
                    <div
                      key={anchor.name}
                      className="rounded-xl border border-slate-200/80 bg-paper/40 p-3 text-xs"
                    >
                      <div className="flex items-start gap-3">
                        {anchor.reference_image && (
                          // eslint-disable-next-line @next/next/no-img-element
                          <img
                            src={buildAssetMediaUrl(novelId, anchor.reference_image)}
                            alt={`${anchor.name} 定妆参考图`}
                            className="h-14 w-11 shrink-0 rounded-lg object-cover ring-1 ring-emerald-300/80"
                          />
                        )}
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5 font-semibold text-ink">
                            <Lock className="h-3 w-3 shrink-0 text-accent" />
                            <span>{anchor.name}</span>
                            {anchor.role && (
                              <span className="rounded bg-white px-1.5 py-0.5 text-[10px] font-normal text-slate-500 ring-1 ring-slate-200">
                                {anchor.role}
                              </span>
                            )}
                            {anchor.reference_image && (
                              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                                <ShieldCheck className="h-3 w-3 shrink-0 text-emerald-600" />
                                参考图已锁定 · 跨镜不换脸
                              </span>
                            )}
                          </div>
                          <p className="mt-1 leading-relaxed text-slate-600">
                            {anchor.description}
                          </p>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="mt-2.5 flex gap-2 overflow-x-auto pb-1">
                  {characterAnchors.map((anchor) => (
                    <div
                      key={anchor.name}
                      title={anchor.description}
                      className={`inline-flex max-w-[260px] shrink-0 items-center gap-1.5 rounded-full border bg-shell/60 py-1 text-xs ${
                        anchor.reference_image
                          ? "border-emerald-200 pl-1.5 pr-3"
                          : "border-slate-200 px-3"
                      }`}
                    >
                      {anchor.reference_image && (
                        // eslint-disable-next-line @next/next/no-img-element
                        <img
                          src={buildAssetMediaUrl(novelId, anchor.reference_image)}
                          alt={`${anchor.name} 定妆参考图`}
                          className="h-5 w-5 shrink-0 rounded-full object-cover ring-1 ring-emerald-400"
                        />
                      )}
                      <span className="shrink-0 whitespace-nowrap font-semibold text-ink">
                        {anchor.name}
                      </span>
                      <span className="min-w-0 truncate text-[11px] text-slate-500">
                        {anchor.description}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </section>
          )}

          {/* Shots Summary Strip */}
          {storyboard && (
            <div className="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-slate-500">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-ink">
                  交互式分镜列表 ({shots.length} 镜)
                </span>
                <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] text-slate-600">
                  免费静态图 {staticCount} 镜
                </span>
                <span className="rounded-full bg-highlight/10 px-2.5 py-0.5 text-[11px] font-medium text-highlight">
                  AI 动态视频 {aiVideoCount} 镜
                </span>
                <span className="rounded-full bg-accent/10 px-2.5 py-0.5 text-[11px] font-medium text-accent">
                  已出图 {renderedImagesCount}/{shots.length}
                </span>
              </div>
              <span className="text-[11px] text-slate-400">
                编辑台词或 Prompt 后可单镜重绘，或保存后整章合成 MP4
              </span>
            </div>
          )}

          {/* Shot Cards List */}
          {storyboard && shots.length === 0 && (
            <div className="rounded-2xl border border-dashed border-slate-200 py-10 text-center text-xs text-slate-400">
              当前分镜列表为空，请点击顶部「一键提取漫剧分镜」重新生成。
            </div>
          )}

          {storyboard && shots.length > 0 && (
            <div className="space-y-4">
              {shots.map((shot, idx) => {
                const shotKey = String(shot.shot_id);
                const motionMode = getShotMotionMode(shot);
                const isAiVideo = motionMode === "ai_video";
                const isRegenerating = Boolean(regeneratingMap[shotKey]);
                const hasImage = Boolean(shot.image_path || shot.image_url);
                const imgErrored = Boolean(imgErrorMap[shotKey]);
                const imgTs = imgTsMap[shotKey] ?? 0;
                const imgSrc = `${API_BASE}/api/novels/${safeId}/chapters/${chapterNum}/storyboard/shots/${encodeURIComponent(
                  shotKey
                )}/image?t=${imgTs}`;

                const shotTypeLabel =
                  shot.camera ||
                  shot.shot_type ||
                  shot.camera_angle ||
                  shot.framing ||
                  "中景";
                const hasQc = typeof shot.qc_score === "number";
                const qcGood =
                  typeof shot.qc_passed === "boolean"
                    ? shot.qc_passed
                    : hasQc && (shot.qc_score as number) >= 7;
                const usedRefImage =
                  typeof shot.used_reference_image === "string"
                    ? shot.used_reference_image.trim()
                    : "";
                const hasCachedI2v =
                  typeof shot.i2v_clip_path === "string" &&
                  shot.i2v_clip_path.trim().length > 0;

                return (
                  <article
                    key={shotKey}
                    className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm transition hover:border-slate-300"
                  >
                    <div className="flex flex-col gap-4 sm:flex-row">
                      {/* Left 9:16 Preview + Regenerate */}
                      <div className="flex w-full shrink-0 flex-col gap-2 sm:w-40">
                        <div className="relative aspect-[9/16] w-full overflow-hidden rounded-xl border border-slate-200 bg-slate-900/5">
                          {hasImage && !imgErrored ? (
                            // eslint-disable-next-line @next/next/no-img-element
                            <img
                              src={imgSrc}
                              alt={`分镜 #${idx + 1} 预览图`}
                              onError={() =>
                                setImgErrorMap((prev) => ({
                                  ...prev,
                                  [shotKey]: true,
                                }))
                              }
                              className="h-full w-full object-cover"
                            />
                          ) : (
                            <div className="flex h-full w-full flex-col items-center justify-center bg-gradient-to-b from-slate-50 to-slate-100 px-3 text-center text-slate-400">
                              <ImageIcon className="mb-2 h-7 w-7 text-slate-300" />
                              <span className="text-[11px] font-medium text-slate-500">
                                9:16 竖屏预览
                              </span>
                              <span className="mt-0.5 text-[10px] leading-tight text-slate-400">
                                点击下方生成分镜图并触发 d1 质检
                              </span>
                            </div>
                          )}

                          {/* Corner Shot Number Overlay */}
                          <span className="absolute left-2 top-2 rounded-md bg-ink/80 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white backdrop-blur-sm">
                            #{String(idx + 1).padStart(2, "0")}
                          </span>

                          {isRegenerating && (
                            <div className="absolute inset-0 flex flex-col items-center justify-center gap-1.5 bg-white/80 text-xs font-medium text-ink backdrop-blur-[2px]">
                              <Loader2 className="h-5 w-5 animate-spin text-accent" />
                              <span>重绘 + d1 质检中</span>
                            </div>
                          )}
                        </div>

                        <button
                          type="button"
                          onClick={() => handleRegenerateShotImage(shot)}
                          disabled={isRegenerating || generating || rendering || autoProducing}
                          className="inline-flex w-full items-center justify-center gap-1.5 rounded-xl border border-slate-200 bg-white px-2.5 py-2 text-xs font-semibold text-ink transition hover:border-accent/40 hover:bg-accent/5 hover:text-accent disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          {isRegenerating ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Wand2 className="h-3.5 w-3.5 text-accent" />
                          )}
                          {isRegenerating ? "重绘质检中..." : "重绘此镜 + d1 质检"}
                        </button>

                        {Boolean(shot.image_path) && (
                          <div className="space-y-1">
                            <div className="flex flex-wrap gap-1">
                              {(
                                [
                                  { target: "cover" as const, label: "设为 PPT 封面" },
                                  { target: "protagonist" as const, label: "设为主角图" },
                                  { target: "world" as const, label: "设为世界观" },
                                ]
                              ).map((btn) => {
                                const busy = promotingMap[shotKey] === btn.target;
                                return (
                                  <button
                                    key={btn.target}
                                    type="button"
                                    disabled={Boolean(promotingMap[shotKey])}
                                    onClick={() =>
                                      handlePromoteShotStill(shot, btn.target)
                                    }
                                    className="inline-flex flex-1 items-center justify-center gap-1 whitespace-nowrap rounded-lg border border-slate-200 bg-shell/50 px-1.5 py-1 text-[10px] font-medium text-slate-600 transition hover:border-accent/40 hover:bg-accent/5 hover:text-accent disabled:opacity-50"
                                  >
                                    {busy && (
                                      <Loader2 className="h-2.5 w-2.5 animate-spin" />
                                    )}
                                    {btn.label}
                                  </button>
                                );
                              })}
                            </div>
                            {promotedLabelMap[shotKey] && (
                              <p className="flex items-center justify-center gap-1 rounded-md bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                                <CheckCircle2 className="h-3 w-3 shrink-0" />
                                {promotedLabelMap[shotKey]}
                              </p>
                            )}
                          </div>
                        )}
                      </div>

                      {/* Right Editing Column */}
                      <div className="flex min-w-0 flex-1 flex-col gap-3">
                        {/* Shot Header */}
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="rounded-lg bg-ink px-2 py-0.5 font-mono text-xs font-semibold text-white">
                              镜 {idx + 1}
                            </span>
                            <span className="rounded-full bg-shell px-2.5 py-0.5 text-xs font-medium text-ink">
                              {shotTypeLabel}
                            </span>
                            {typeof shot.duration_sec === "number" && (
                              <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-500">
                                {shot.duration_sec}s
                              </span>
                            )}
                            {hasQc && (
                              <span
                                className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ring-1 ${
                                  qcGood
                                    ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                                    : "bg-amber-50 text-amber-800 ring-amber-200"
                                }`}
                              >
                                {qcGood ? (
                                  <ShieldCheck className="h-3.5 w-3.5" />
                                ) : (
                                  <ShieldAlert className="h-3.5 w-3.5" />
                                )}
                                d1-2B 视觉质检 {formatQcScore(shot.qc_score as number)}/10
                              </span>
                            )}
                            {usedRefImage && (
                              <span
                                title={`已注入参考图：${usedRefImage}`}
                                className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 py-0.5 pl-1 pr-2.5 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200"
                              >
                                {/* eslint-disable-next-line @next/next/no-img-element */}
                                <img
                                  src={buildAssetMediaUrl(novelId, usedRefImage)}
                                  alt={shot.reference_character || "角色定妆"}
                                  className="h-4 w-4 shrink-0 rounded-sm object-cover ring-1 ring-emerald-300"
                                />
                                <span>
                                  参考图一致 · {shot.reference_character || "角色定妆"}
                                </span>
                              </span>
                            )}
                          </div>

                          <button
                            type="button"
                            onClick={() => handleDeleteShot(shot.shot_id)}
                            className="inline-flex items-center gap-1 rounded-lg border border-transparent px-2 py-1 text-xs text-slate-400 transition hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600"
                            title="删除此分镜"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                            删除
                          </button>
                        </div>

                        {/* Motion Mode One-Click Switch */}
                        <div className="rounded-xl border border-slate-200/80 bg-shell/40 p-2.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-[11px] font-semibold text-slate-600">
                                画面运动模式
                              </span>
                              {hasCachedI2v && (
                                <span
                                  title={
                                    shot.i2v_cache_key
                                      ? `缓存键：${shot.i2v_cache_key}`
                                      : String(shot.i2v_clip_path)
                                  }
                                  className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 ring-1 ring-emerald-200"
                                >
                                  <CheckCircle2 className="h-3 w-3 shrink-0 text-emerald-600" />
                                  已缓存 I2V 片段（$0 复用）
                                </span>
                              )}
                            </div>
                            <div
                              className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5"
                              role="group"
                              aria-label={`镜 ${idx + 1} 运动模式切换`}
                            >
                              <button
                                type="button"
                                onClick={() =>
                                  handleToggleMotionMode(
                                    shot.shot_id,
                                    "static_ken_burns"
                                  )
                                }
                                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-semibold transition ${
                                  !isAiVideo
                                    ? "bg-accent text-white shadow-sm"
                                    : "text-slate-600 hover:text-ink"
                                }`}
                              >
                                <ImageIcon className="h-3 w-3" />
                                免费静态图
                              </button>
                              <button
                                type="button"
                                onClick={() =>
                                  handleToggleMotionMode(
                                    shot.shot_id,
                                    "ai_video"
                                  )
                                }
                                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-semibold transition ${
                                  isAiVideo
                                    ? "bg-highlight text-white shadow-sm"
                                    : "text-slate-600 hover:text-ink"
                                }`}
                              >
                                <Video className="h-3 w-3" />
                                AI 动态视频
                              </button>
                            </div>
                          </div>

                          {shot.motion_reason && (
                            <p className="mt-1.5 text-[11px] leading-relaxed text-slate-500">
                              <span className="font-medium text-slate-600">
                                推荐理由：
                              </span>
                              {shot.motion_reason}
                            </p>
                          )}
                        </div>

                        {/* d1-2B QC Feedback */}
                        {Boolean(shot.qc_feedback) && (
                          <div
                            className={`rounded-xl px-3 py-2 text-xs leading-relaxed ${
                              hasQc || typeof shot.qc_passed === "boolean"
                                ? qcGood
                                  ? "border border-emerald-200/70 bg-emerald-50/60 text-emerald-900"
                                  : "border border-amber-200/80 bg-amber-50/70 text-amber-900"
                                : "border border-slate-200 bg-slate-50 text-slate-700"
                            }`}
                          >
                            <span className="font-semibold">d1 质检反馈：</span>
                            {shot.qc_feedback}
                          </div>
                        )}

                        {/* Narration / Dialogue Textarea */}
                        <div>
                          <label className="mb-1 block text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-500">
                            旁白 / 台词
                          </label>
                          <textarea
                            rows={2}
                            value={getShotNarration(shot)}
                            onChange={(e) =>
                              handleNarrationChange(
                                shot.shot_id,
                                e.target.value
                              )
                            }
                            placeholder="输入本镜配音旁白或角色台词..."
                            className="w-full resize-y rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs leading-relaxed text-ink outline-none transition focus:border-accent focus:ring-1 focus:ring-accent/30"
                          />
                        </div>

                        {/* Visual Prompt Textarea */}
                        <div>
                          <label className="mb-1 block text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-500">
                            画面 Prompt（绘图 / 视频生成提示词）
                          </label>
                          <textarea
                            rows={3}
                            value={getShotVisualPrompt(shot)}
                            onChange={(e) =>
                              handleVisualPromptChange(
                                shot.shot_id,
                                e.target.value
                              )
                            }
                            placeholder="描述本镜画面构图、光线、角色动作与景别..."
                            className="w-full resize-y rounded-xl border border-slate-200 bg-slate-50/50 px-3 py-2 font-mono text-[11px] leading-relaxed text-ink outline-none transition focus:border-accent focus:bg-white focus:ring-1 focus:ring-accent/30"
                          />
                        </div>
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>,
    document.body
  );
}
