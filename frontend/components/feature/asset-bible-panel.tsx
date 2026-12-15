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
  Users,
  MapPin,
  ShieldCheck,
  ShieldAlert,
  ArrowRight,
  Mic,
} from "lucide-react";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export interface CharacterAsset {
  name: string;
  role: string;
  gender: string;
  voice: string;
  default_emotion: string;
  voice_notes: string;
  appearance_prompt: string;
  reference_image: string | null;
  locked: boolean;
}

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

function getStoredApiKeysHeader(): Record<string, string> {
  if (typeof window === "undefined") return {};
  try {
    const raw = localStorage.getItem("ai-novel-settings");
    if (!raw) return {};
    const settings = JSON.parse(raw);
    const keys: Record<string, string> = {};
    const envKeys = [
      "GEMINI_API_KEY",
      "DEEPSEEK_API_KEY",
      "OPENAI_API_KEY",
      "SILICONFLOW_API_KEY",
      "DASHSCOPE_API_KEY",
      "MINIMAX_API_KEY",
      "KIMI_CODING_API_KEY",
    ];
    for (const envKey of envKeys) {
      const val = settings?.[envKey];
      if (val) keys[envKey] = val;
    }
    return Object.keys(keys).length > 0
      ? { "x-api-keys": JSON.stringify(keys) }
      : {};
  } catch {
    return {};
  }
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

function buildMediaUrl(novelId: string, pathOrUrl: string): string {
  if (!pathOrUrl) return "";
  if (/^https?:\/\//i.test(pathOrUrl)) return pathOrUrl;
  if (pathOrUrl.startsWith("/api/")) return `${API_BASE}${pathOrUrl}`;
  return `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/asset-bible/media?path=${encodeURIComponent(pathOrUrl)}`;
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
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadAbortRef = useRef<AbortController | null>(null);
  const actionAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const activeNovelIdRef = useRef(novelId);
  activeNovelIdRef.current = novelId;

  const basePath = useMemo(
    () => `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/asset-bible`,
    [novelId]
  );

  const abortAll = useCallback(() => {
    loadAbortRef.current?.abort();
    loadAbortRef.current = null;
    actionAbortRef.current?.abort();
    actionAbortRef.current = null;
  }, []);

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
    setDirty(false);
    setError(null);
    setNotice(null);
    loadAssetBible();
    return () => {
      abortAll();
    };
  }, [novelId, loadAssetBible, abortAll]);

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
              disabled={!bible || saving || syncing}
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
              <p className="text-xs font-semibold text-indigo-950">
                {computedStats.visual_locked_count} 角色已锁定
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
                    ? buildMediaUrl(novelId, ch.reference_image)
                    : null;
                  const isBindingChar =
                    assigningKey !== null &&
                    assigningKey.startsWith(`character:${ch.name}:`);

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
                            <div className="relative h-14 w-14 shrink-0 overflow-hidden rounded-xl border border-slate-200 bg-slate-100">
                              {/* eslint-disable-next-line @next/next/no-img-element */}
                              <img
                                src={portraitUrl}
                                alt={`${ch.name} 定妆参考图`}
                                className="h-full w-full object-cover"
                              />
                              <button
                                type="button"
                                onClick={() =>
                                  updateCharacter(idx, { reference_image: null })
                                }
                                title="清空定妆参考图"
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
                            {ch.reference_image && (
                              <p className="mt-1 truncate text-[10px] text-slate-400">
                                定妆图：{ch.reference_image}
                              </p>
                            )}
                          </div>
                        </div>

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
                {bible.scenes.map((scene, idx) => (
                  <div
                    key={scene.scene_id || idx}
                    className="rounded-2xl border border-slate-200 bg-shell/30 p-4"
                  >
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
                      <div>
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
                      </div>
                      <div>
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
                      <button
                        type="button"
                        onClick={() => handleRemoveScene(idx)}
                        className="inline-flex items-center justify-center gap-1 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-700 transition hover:bg-rose-100"
                        title="删除场景锚点"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        删除
                      </button>
                    </div>
                    <div className="mt-3">
                      <label className={labelCls}>场景视觉提示词</label>
                      <textarea
                        rows={2}
                        value={scene.visual_prompt}
                        onChange={(e) =>
                          updateScene(idx, { visual_prompt: e.target.value })
                        }
                        placeholder="描述空间结构、标志地标、天气雾效、材质色彩..."
                        className={`${inputCls} resize-y leading-relaxed`}
                      />
                    </div>
                  </div>
                ))}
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
        </>
      )}
    </div>
  );
}
