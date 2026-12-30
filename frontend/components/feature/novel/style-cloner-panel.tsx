"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";
import { formatStyleLabel } from "@/lib/labels";
import { Panel } from "@/components/ui/panel";
import {
  AlertCircle,
  BookOpen,
  CheckCircle2,
  Compass,
  Eye,
  FileText,
  Gauge,
  Loader2,
  MessageSquareQuote,
  RefreshCw,
  RotateCcw,
  Save,
  ShieldAlert,
  Sparkles,
  Wand2,
} from "lucide-react";
import {
  btnCompactSecondary,
  btnDanger,
  btnPrimary,
  btnSecondary,
  inputCls,
  labelCls,
} from "./shared-styles";

// ─── Types ────────────────────────────────────────────────────────────────

interface SensoryChannelStat {
  count: number;
  percentage: number;
}

interface StyleMetrics {
  avg_sentence_length: number;
  dialogue_ratio: number;
  sensory_density: number;
  avg_paragraph_sentences: number;
  exclamation_ratio: number;
  sentence_length_std: number;
  pov_guess: string;
  sensory_breakdown: Record<string, SensoryChannelStat>;
  rhythm_label: string;
  ai_tic_count: number;
  char_count: number;
  paragraph_count: number;
  sentence_count: number;
}

interface StyleBibleData {
  quantitative_targets: Record<string, number[]>;
  voice_description: string;
  narrative_pov?: string;
  register_style?: string;
  dialogue_style?: string;
  exemplar_paragraphs: string[];
  anti_patterns?: string[];
  volume_overrides?: Record<string, unknown> | null;
  generated_at?: string | null;
  based_on_chapters?: number[] | null;
}

interface StyleCloneMeta {
  cloned_from_sample?: boolean;
  updated_at?: string | null;
  imitation_notes?: string;
  metrics?: StyleMetrics | null;
}

interface StylePreset {
  id: string;
  label: string;
  genre_hint: string;
  description: string;
  sample_text: string;
}

interface StyleBibleGetResponse {
  novel_id: string;
  genre?: string;
  style_name?: string;
  style_bible: StyleBibleData | null;
  style_clone_meta: StyleCloneMeta | null;
  presets?: StylePreset[];
}

interface AnalyzeSampleResponse {
  status: string;
  metrics: StyleMetrics;
  proposed_style_bible: StyleBibleData;
  imitation_notes: string;
  generation_mode: string;
  notice: string;
  applied: boolean;
}

// ─── Constants & Helpers ──────────────────────────────────────────────────

const MIN_SAMPLE_CHARS = 80;
const MAX_SAMPLE_CHARS = 15000;

const FALLBACK_PRESETS: StylePreset[] = [
  {
    id: "noir_detective",
    label: "冷峻硬汉悬疑",
    genre_hint: "悬疑推理",
    description: "第一人称贴身视角，短促凌厉与长短错落交替，雨夜质感与克制对白。",
    sample_text:
      "雨点敲在挡风玻璃上，像一把撒出去的碎铁钉。我把熄火的桑塔纳停在码头货仓外头，仪表盘的绿光映在手背上，凉得发青。卷烟抽到滤嘴，苦焦味顺着喉咙往下沉。\n\n仓库侧门虚掩着一条缝，潮湿的铁锈味混着鱼腥气钻进鼻腔。我推门进去，鞋底踩在积水上，发出闷沉的扑哧声。走廊尽头那盏白炽灯一明一暗，灯丝嗡嗡直响，照出一排锈迹斑斑的冷库铁门。\n\n“你迟到了七分钟。”老周靠在三号门边，手里转着一枚铜钥匙，声音沙哑得像砂纸磨过木头。\n\n“路上堵车。”我把档案袋递过去，“账本复印件齐了，缺的那一页在港务局副科长手里。”\n\n老周停下手里的动作，浑浊的眼睛在昏黄灯光里定住半秒，忽然低笑了一声。“那你最好祈祷，今晚这雨别下到天亮。”",
  },
  {
    id: "classical_wuxia",
    label: "新派意境武侠",
    genre_hint: "武侠仙侠",
    description: "第三人称有限视角，剑气风声入画，句式跌宕有锋芒，台词精炼藏机锋。",
    sample_text:
      "暮秋的风穿过残破的驿道酒旗，卷起半地枯叶。沈孤舟勒住枣红马，翻身落鞍时，靴尖几乎没有惊动尘土。客栈大堂里油灯昏暗，几张榆木方桌泛着经年的油光，空气里浮着劣质烧酒的辛辣与炖肉的咸香。\n\n角落里坐着个青衣剑客，面前只摆一碟盐水花生、一壶温过的老酒。他的手很稳，稳得连端杯时酒面都不起半点涟漪。窗外忽然劈下一道冷电，白光掠过他按在剑柄上的五指，指节苍白而修长。\n\n“阁下跟了我三百里。”沈孤舟在柜台前坐下，叩了叩桌面，“一壶竹叶青，烫热些。”\n\n青衣人头也不抬，慢条斯理剥开一粒花生。“我只跟活人，死人走不了三百里。”\n\n话音未落，檐下铁马骤然乱响。一股刺骨寒意贴着地面掠过，堂中烛火猛地矮了半寸。沈孤舟却笑了，端起滚烫的酒碗抿了一口，暖意顺着咽喉烧进胸口。“那就看看，今晚谁留在这间客栈里。”",
  },
  {
    id: "literary_city",
    label: "细腻烟火世情",
    genre_hint: "都市现实",
    description: "第三人称舒展绵长叙事，视听嗅味触细腻交织，人情世态与自然活人对话。",
    sample_text:
      "梅雨季刚过，老弄堂青石板缝里还渗着潮气，太阳一晒，便蒸出一股淡淡的青苔与旧砖味。林阿婆坐在煤炉边慢悠悠地扇着蒲扇，砂锅盖子被热气顶得咔哒咔哒轻跳，葱油和老鸭汤的香气顺着纱窗飘了半条巷子。院墙外头，修车铺的收音机正咿咿呀呀唱着评弹，夹杂着自行车铃清脆的叮当声，把午后拉得又长又软。\n\n许知遥提着两袋刚买的鲜菱角拐进院门，汗珠顺着鬓角滑进衣领，黏腻发痒。她把塑料袋往石桌上一放，顺手扯了张旧报纸给自己扇风，长长舒了口气。\n\n“回来了？瞧你晒得脸颊通红，冰箱里冰着绿豆汤，自己舀一碗解解暑。”林阿婆头也没回，只把火苗调小了些，“对了，刚才东头老陈家媳妇来过一趟，问你下个月铺子还续不续租，话里话外都在探口风呢。”\n\n许知遥端着冰凉的搪瓷碗抿了一大口，清甜的豆香凉透了舌尖。她望向屋檐下晾着的一排洗得发白的棉布衫，沉默片刻才笑道：“不急，等账目全盘清了再给她准话，咱们手里捏着主意，才不怕人拿捏。”",
  },
];

const SENSORY_CHANNELS: ReadonlyArray<{
  key: string;
  label: string;
  barCls: string;
  badgeCls: string;
}> = [
  { key: "视觉", label: "视觉", barCls: "bg-sky-500", badgeCls: "bg-sky-50 text-sky-700" },
  { key: "听觉", label: "听觉", barCls: "bg-violet-500", badgeCls: "bg-violet-50 text-violet-700" },
  { key: "嗅味觉", label: "嗅味觉", barCls: "bg-amber-500", badgeCls: "bg-amber-50 text-amber-700" },
  { key: "触温觉", label: "触温觉", barCls: "bg-rose-500", badgeCls: "bg-rose-50 text-rose-700" },
];

const TARGET_LABELS: Record<string, { label: string; format: (pair: number[]) => string }> = {
  avg_sentence_length: {
    label: "目标句长",
    format: ([lo, hi]) => `${lo}–${hi} 字`,
  },
  dialogue_ratio: {
    label: "目标对白占比",
    format: ([lo, hi]) => `${Math.round(lo * 100)}%–${Math.round(hi * 100)}%`,
  },
  paragraph_length: {
    label: "目标段落句数",
    format: ([lo, hi]) => `${lo}–${hi} 句/段`,
  },
  sensory_density: {
    label: "目标感官密度",
    format: ([lo, hi]) => `${lo}–${hi} /千字`,
  },
  exclamation_ratio: {
    label: "感叹句上限",
    format: ([lo, hi]) => `${Math.round(lo * 100)}%–${Math.round(hi * 100)}%`,
  },
};

function isAbortLikeError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === "AbortError") ||
    (typeof err === "object" &&
      err !== null &&
      "name" in err &&
      (err as { name?: string }).name === "AbortError")
  );
}

function parseLineList(raw: string): string[] {
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function extractApiError(body: unknown, fallback: string): string {
  if (!body || typeof body !== "object") return fallback;
  const obj = body as Record<string, unknown>;
  if (typeof obj.detail === "string" && obj.detail.trim()) {
    return obj.detail;
  }
  if (Array.isArray(obj.detail) && obj.detail.length > 0) {
    return obj.detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object" && "msg" in item) {
          return String((item as { msg?: unknown }).msg ?? "");
        }
        return JSON.stringify(item);
      })
      .filter(Boolean)
      .join("；");
  }
  if (typeof obj.message === "string" && obj.message.trim()) {
    return obj.message;
  }
  return fallback;
}

function formatTimestamp(iso?: string | null): string {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

// ─── Component ────────────────────────────────────────────────────────────

export function StyleClonerPanel({
  novelId,
  genre,
  styleName,
}: {
  novelId: string;
  genre?: string;
  styleName?: string;
}) {
  const qc = useQueryClient();

  // Persisted server state
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [serverGenre, setServerGenre] = useState<string>(genre ?? "");
  const [serverStyleName, setServerStyleName] = useState<string>(styleName ?? "");
  const [savedBible, setSavedBible] = useState<StyleBibleData | null>(null);
  const [savedMeta, setSavedMeta] = useState<StyleCloneMeta | null>(null);
  const [presets, setPresets] = useState<StylePreset[]>(FALLBACK_PRESETS);

  // Sample input state
  const [sampleText, setSampleText] = useState("");
  const [activePresetId, setActivePresetId] = useState<string | null>(null);
  const [applyImmediately, setApplyImmediately] = useState(false);

  // Analysis & editable StyleBible draft state
  const [metrics, setMetrics] = useState<StyleMetrics | null>(null);
  const [draftBible, setDraftBible] = useState<StyleBibleData | null>(null);
  const [antiPatternsRaw, setAntiPatternsRaw] = useState("");
  const [imitationNotes, setImitationNotes] = useState("");
  const [generationMode, setGenerationMode] = useState<string>("");
  const [notice, setNotice] = useState<string>("");
  const [clonedFromSample, setClonedFromSample] = useState<boolean>(true);
  const [isDirty, setIsDirty] = useState(false);
  const [hasRemoteUpdate, setHasRemoteUpdate] = useState(false);

  // Action states
  const [analyzing, setAnalyzing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Lifecycle refs
  const mountedRef = useRef(true);
  const activeNovelIdRef = useRef(novelId);
  const isDirtyRef = useRef(false);
  const loadAbortRef = useRef<AbortController | null>(null);
  const actionAbortRef = useRef<AbortController | null>(null);
  const suppressSelfEventRef = useRef(false);

  isDirtyRef.current = isDirty;

  const hydrateEditorFromBible = useCallback(
    (
      bible: StyleBibleData | null,
      meta: StyleCloneMeta | null,
      markDirty = false
    ) => {
      setDraftBible(bible);
      setAntiPatternsRaw((bible?.anti_patterns ?? []).join("\n"));
      setImitationNotes(meta?.imitation_notes ?? "");
      setMetrics(meta?.metrics ?? null);
      setClonedFromSample(Boolean(meta?.cloned_from_sample ?? true));
      setIsDirty(markDirty);
    },
    []
  );

  const loadStyleBible = useCallback(
    async (opts?: { forceHydrate?: boolean }) => {
      const targetId = novelId;
      loadAbortRef.current?.abort();
      const controller = new AbortController();
      loadAbortRef.current = controller;

      setLoading(true);
      setLoadError(null);
      try {
        const res = await fetch(
          `${API_BASE}/api/novels/${encodeURIComponent(targetId)}/style-bible`,
          {
            method: "GET",
            headers: {
              ...getStoredApiKeysHeader(),
            },
            cache: "no-store",
            signal: controller.signal,
          }
        );

        if (!res.ok) {
          let detail = res.statusText || `HTTP ${res.status}`;
          try {
            detail = extractApiError(await res.json(), detail);
          } catch {
            // ignore JSON parse failure
          }
          throw new Error(`加载 StyleBible 失败（${res.status}）：${detail}`);
        }

        const data = (await res.json()) as StyleBibleGetResponse;
        if (!mountedRef.current || activeNovelIdRef.current !== targetId) return;

        setServerGenre(data.genre || genre || "");
        setServerStyleName(data.style_name || styleName || "");
        setSavedBible(data.style_bible ?? null);
        setSavedMeta(data.style_clone_meta ?? null);
        if (Array.isArray(data.presets) && data.presets.length > 0) {
          setPresets(data.presets);
        }
        setHasRemoteUpdate(false);

        if (opts?.forceHydrate || !isDirtyRef.current) {
          hydrateEditorFromBible(
            data.style_bible ?? null,
            data.style_clone_meta ?? null,
            false
          );
        }
      } catch (err) {
        if (controller.signal.aborted || isAbortLikeError(err)) return;
        if (!mountedRef.current || activeNovelIdRef.current !== targetId) return;
        setLoadError(
          err instanceof Error ? err.message : "无法连接到后端服务，请稍后重试。"
        );
      } finally {
        if (mountedRef.current && activeNovelIdRef.current === targetId) {
          setLoading(false);
        }
      }
    },
    [novelId, genre, styleName, hydrateEditorFromBible]
  );

  // Mount / unmount cleanup
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadAbortRef.current?.abort();
      actionAbortRef.current?.abort();
    };
  }, []);

  // Reset & load when novelId changes
  useEffect(() => {
    activeNovelIdRef.current = novelId;
    loadAbortRef.current?.abort();
    actionAbortRef.current?.abort();

    setServerGenre(genre ?? "");
    setServerStyleName(styleName ?? "");
    setSavedBible(null);
    setSavedMeta(null);
    setDraftBible(null);
    setMetrics(null);
    setAntiPatternsRaw("");
    setImitationNotes("");
    setGenerationMode("");
    setNotice("");
    setSampleText("");
    setActivePresetId(null);
    setApplyImmediately(false);
    setIsDirty(false);
    setHasRemoteUpdate(false);
    setConfirmReset(false);
    setActionError(null);
    setSuccessMsg(null);

    void loadStyleBible({ forceHydrate: true });
  }, [novelId, genre, styleName, loadStyleBible]);

  // Listen for cross-component novel updates
  useEffect(() => {
    const handleNovelUpdated = (event: Event) => {
      const detail = (event as CustomEvent<{ novelId?: string }>).detail;
      if (!detail || detail.novelId !== novelId) return;
      if (suppressSelfEventRef.current) {
        suppressSelfEventRef.current = false;
        return;
      }
      if (isDirtyRef.current) {
        setHasRemoteUpdate(true);
      } else {
        setHasRemoteUpdate(false);
        void loadStyleBible();
      }
    };
    window.addEventListener("ai-novel:novel-updated", handleNovelUpdated);
    return () => {
      window.removeEventListener("ai-novel:novel-updated", handleNovelUpdated);
    };
  }, [novelId, loadStyleBible]);

  const broadcastNovelUpdated = useCallback(() => {
    void qc.invalidateQueries({ queryKey: ["novel", novelId] });
    suppressSelfEventRef.current = true;
    window.dispatchEvent(
      new CustomEvent("ai-novel:novel-updated", { detail: { novelId } })
    );
  }, [qc, novelId]);

  const sampleCharCount = useMemo(
    () => Array.from(sampleText).length,
    [sampleText]
  );
  const trimmedSampleCharCount = useMemo(
    () => Array.from(sampleText.trim()).length,
    [sampleText]
  );
  const sampleLengthValid =
    trimmedSampleCharCount >= MIN_SAMPLE_CHARS &&
    trimmedSampleCharCount <= MAX_SAMPLE_CHARS;

  const effectiveGenre = serverGenre || genre || "";
  const effectiveStyleName = serverStyleName || styleName || "";

  // ── Handlers ──────────────────────────────────────────────────────────

  const handleSelectPreset = (preset: StylePreset) => {
    setSampleText(preset.sample_text);
    setActivePresetId(preset.id);
    setActionError(null);
    setSuccessMsg(null);
  };

  const handleAnalyzeSample = async () => {
    if (!sampleLengthValid || analyzing) return;

    const targetId = novelId;
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setAnalyzing(true);
    setActionError(null);
    setSuccessMsg(null);
    setConfirmReset(false);

    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(targetId)}/style-bible/analyze-sample`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            sample_text: sampleText,
            apply_immediately: applyImmediately,
          }),
          cache: "no-store",
          signal: controller.signal,
        }
      );

      if (!res.ok) {
        let detail = res.statusText || `HTTP ${res.status}`;
        try {
          detail = extractApiError(await res.json(), detail);
        } catch {
          // ignore
        }
        throw new Error(detail);
      }

      const data = (await res.json()) as AnalyzeSampleResponse;
      if (!mountedRef.current || activeNovelIdRef.current !== targetId) return;

      setMetrics(data.metrics);
      setDraftBible(data.proposed_style_bible);
      setAntiPatternsRaw((data.proposed_style_bible.anti_patterns ?? []).join("\n"));
      setImitationNotes(data.imitation_notes || "");
      setGenerationMode(data.generation_mode || "");
      setNotice(data.notice || "");
      setClonedFromSample(true);

      if (data.applied) {
        const appliedMeta: StyleCloneMeta = {
          cloned_from_sample: true,
          updated_at: new Date().toISOString(),
          imitation_notes: data.imitation_notes || "",
          metrics: data.metrics,
        };
        setSavedBible(data.proposed_style_bible);
        setSavedMeta(appliedMeta);
        setIsDirty(false);
        setSuccessMsg("已提取样章风格指纹，并直接应用到本书 StyleBible。");
        broadcastNovelUpdated();
      } else {
        setIsDirty(true);
        setSuccessMsg("风格指纹提取完成！可在下方微调后点击「保存到本书 StyleBible」。");
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortLikeError(err)) return;
      if (!mountedRef.current || activeNovelIdRef.current !== targetId) return;
      setActionError(
        err instanceof Error ? err.message : "样章分析失败，请重试。"
      );
    } finally {
      if (mountedRef.current && activeNovelIdRef.current === targetId) {
        setAnalyzing(false);
      }
    }
  };

  const handleSaveStyleBible = async () => {
    if (!draftBible || saving) return;

    const voiceDesc = (draftBible.voice_description || "").trim();
    if (Array.from(voiceDesc).length < 5) {
      setActionError("核心语感描述（voice_description）至少需要 5 个字。");
      return;
    }
    if (Array.from(voiceDesc).length > 300) {
      setActionError("核心语感描述（voice_description）不能超过 300 个字。");
      return;
    }

    const parsedAnti = parseLineList(antiPatternsRaw);
    const payloadBible: StyleBibleData = {
      ...draftBible,
      voice_description: voiceDesc,
      narrative_pov: (draftBible.narrative_pov || "第三人称有限视角").trim(),
      register_style: (draftBible.register_style || "").trim(),
      dialogue_style: (draftBible.dialogue_style || "").trim(),
      anti_patterns: parsedAnti,
    };

    const targetId = novelId;
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setSaving(true);
    setActionError(null);
    setSuccessMsg(null);
    setConfirmReset(false);

    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(targetId)}/style-bible`,
        {
          method: "PUT",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            style_bible: payloadBible,
            imitation_notes: imitationNotes,
            metrics,
            cloned_from_sample: clonedFromSample,
          }),
          cache: "no-store",
          signal: controller.signal,
        }
      );

      if (!res.ok) {
        let detail = res.statusText || `HTTP ${res.status}`;
        try {
          detail = extractApiError(await res.json(), detail);
        } catch {
          // ignore
        }
        throw new Error(detail);
      }

      const data = (await res.json()) as {
        style_bible: StyleBibleData;
        style_clone_meta: StyleCloneMeta;
      };
      if (!mountedRef.current || activeNovelIdRef.current !== targetId) return;

      setSavedBible(data.style_bible);
      setSavedMeta(data.style_clone_meta);
      setDraftBible(data.style_bible);
      setAntiPatternsRaw((data.style_bible.anti_patterns ?? []).join("\n"));
      setIsDirty(false);
      setHasRemoteUpdate(false);
      setSuccessMsg("已保存到本书 StyleBible，后续章节写作与文字精修将自动对齐该风格。");
      broadcastNovelUpdated();
    } catch (err) {
      if (controller.signal.aborted || isAbortLikeError(err)) return;
      if (!mountedRef.current || activeNovelIdRef.current !== targetId) return;
      setActionError(
        err instanceof Error ? err.message : "保存 StyleBible 失败，请检查输入。"
      );
    } finally {
      if (mountedRef.current && activeNovelIdRef.current === targetId) {
        setSaving(false);
      }
    }
  };

  const handleConfirmReset = async () => {
    if (resetting) return;

    const targetId = novelId;
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setResetting(true);
    setActionError(null);
    setSuccessMsg(null);

    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(targetId)}/style-bible`,
        {
          method: "DELETE",
          headers: {
            ...getStoredApiKeysHeader(),
          },
          cache: "no-store",
          signal: controller.signal,
        }
      );

      if (!res.ok) {
        let detail = res.statusText || `HTTP ${res.status}`;
        try {
          detail = extractApiError(await res.json(), detail);
        } catch {
          // ignore
        }
        throw new Error(detail);
      }

      if (!mountedRef.current || activeNovelIdRef.current !== targetId) return;

      setSavedBible(null);
      setSavedMeta(null);
      setDraftBible(null);
      setMetrics(null);
      setAntiPatternsRaw("");
      setImitationNotes("");
      setNotice("");
      setGenerationMode("");
      setIsDirty(false);
      setConfirmReset(false);
      setSuccessMsg("已恢复为本书默认题材文风。");
      broadcastNovelUpdated();
    } catch (err) {
      if (controller.signal.aborted || isAbortLikeError(err)) return;
      if (!mountedRef.current || activeNovelIdRef.current !== targetId) return;
      setActionError(
        err instanceof Error ? err.message : "恢复默认文风失败，请重试。"
      );
    } finally {
      if (mountedRef.current && activeNovelIdRef.current === targetId) {
        setResetting(false);
      }
    }
  };

  const updateDraftField = <K extends keyof StyleBibleData>(
    key: K,
    value: StyleBibleData[K]
  ) => {
    setDraftBible((prev) => (prev ? { ...prev, [key]: value } : prev));
    setIsDirty(true);
    setSuccessMsg(null);
  };

  // ── Derived Display State ─────────────────────────────────────────────

  const hasActiveBible = Boolean(savedBible);
  const isSampleCloned = Boolean(savedBible && savedMeta?.cloned_from_sample);
  const voiceCharCount = Array.from(draftBible?.voice_description ?? "").length;

  return (
    <div className="space-y-5">
      {/* Remote update notice */}
      {hasRemoteUpdate ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-xs text-amber-800">
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0" />
            <span>检测到本书风格设定已在后台更新，当前编辑器有未保存修改。</span>
          </div>
          <button
            type="button"
            onClick={() => void loadStyleBible({ forceHydrate: true })}
            className={btnCompactSecondary}
          >
            <RefreshCw className="h-3.5 w-3.5" />
            拉取最新配置
          </button>
        </div>
      ) : null}

      {/* Top Status Card */}
      <Panel
        title="样章文风克隆 · StyleBible 状态"
        description="粘贴 1–3 段目标范文，一键量化提取句长节奏、对白占比与感官通道，生成本书专属声音圣经（Writer 与 LineEditor 自动对齐）。"
      >
        {loading ? (
          <div className="flex items-center gap-2 py-4 text-sm text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin text-accent" />
            正在读取本书文风配置…
          </div>
        ) : loadError ? (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
            <div className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>{loadError}</span>
            </div>
            <button
              type="button"
              onClick={() => void loadStyleBible({ forceHydrate: true })}
              className={btnCompactSecondary}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              重试
            </button>
          </div>
        ) : (
          <div className="rounded-2xl border border-slate-200/90 bg-shell/50 p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  {isSampleCloned ? (
                    <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-100 px-2.5 py-1 text-xs font-semibold text-emerald-800">
                      <Sparkles className="h-3.5 w-3.5" />
                      已启用样章克隆
                    </span>
                  ) : hasActiveBible ? (
                    <span className="inline-flex items-center gap-1.5 rounded-full bg-sky-100 px-2.5 py-1 text-xs font-semibold text-sky-800">
                      <BookOpen className="h-3.5 w-3.5" />
                      自定义 StyleBible
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-200/80 px-2.5 py-1 text-xs font-semibold text-slate-700">
                      默认题材文风
                    </span>
                  )}

                  {effectiveGenre ? (
                    <span className="rounded-full border border-slate-200 bg-white px-2.5 py-0.5 text-xs text-slate-600">
                      题材：{effectiveGenre}
                    </span>
                  ) : null}
                  {effectiveStyleName ? (
                    <span className="rounded-full border border-slate-200 bg-white px-2.5 py-0.5 text-xs text-slate-600">
                      基底：{formatStyleLabel(effectiveStyleName)}
                    </span>
                  ) : null}
                  {(savedMeta?.updated_at || savedBible?.generated_at) ? (
                    <span className="text-xs text-slate-400">
                      更新于 {formatTimestamp(savedMeta?.updated_at || savedBible?.generated_at)}
                    </span>
                  ) : null}
                </div>

                {savedBible ? (
                  <div className="space-y-1 text-sm text-ink">
                    <p className="leading-6 font-medium">
                      {savedBible.voice_description}
                    </p>
                    <p className="text-xs text-slate-500">
                      叙述视角：{savedBible.narrative_pov || "第三人称有限视角"} · 范例段落{" "}
                      {savedBible.exemplar_paragraphs?.length ?? 0} 段 · 禁用模式{" "}
                      {savedBible.anti_patterns?.length ?? 0} 条
                    </p>
                  </div>
                ) : (
                  <p className="text-sm text-slate-600">
                    当前未配置项目专属 StyleBible，生成章节时将沿用题材默认文风。在下方粘贴样章或选用示范预设即可快速克隆文风。
                  </p>
                )}
              </div>

              {/* 2-step inline reset confirmation (no window.confirm) */}
              {hasActiveBible ? (
                <div className="flex flex-wrap items-center gap-2">
                  {!confirmReset ? (
                    <button
                      type="button"
                      onClick={() => {
                        setConfirmReset(true);
                        setActionError(null);
                      }}
                      disabled={resetting}
                      className={btnCompactSecondary}
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      恢复默认文风
                    </button>
                  ) : (
                    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-1.5">
                      <span className="text-xs font-medium text-rose-700">
                        确认清除本书 StyleBible？
                      </span>
                      <button
                        type="button"
                        onClick={() => void handleConfirmReset()}
                        disabled={resetting}
                        className="inline-flex items-center gap-1 rounded-lg bg-rose-600 px-2.5 py-1 text-xs font-semibold text-white transition hover:bg-rose-700 disabled:opacity-50"
                      >
                        {resetting ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : null}
                        确认恢复
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmReset(false)}
                        disabled={resetting}
                        className="rounded-lg border border-rose-200 bg-white px-2.5 py-1 text-xs font-semibold text-slate-600 transition hover:bg-slate-50"
                      >
                        取消
                      </button>
                    </div>
                  )}
                </div>
              ) : null}
            </div>
          </div>
        )}
      </Panel>

      {/* Banners */}
      {successMsg ? (
        <div className="flex items-center gap-2 rounded-2xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm font-medium text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
          <span>{successMsg}</span>
        </div>
      ) : null}

      {actionError ? (
        <div className="flex items-center gap-2 rounded-2xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{actionError}</span>
        </div>
      ) : null}

      {/* Main Responsive Grid: Input Card + Result/Editor Card */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
        {/* Left / Top Input Card — 样章采集区 */}
        <div className="xl:col-span-5">
          <Panel
            title="样章采集区"
            description="支持粘贴你喜欢的 1–3 段中文正文（80–15,000 字），也可点击下方预设样章一键体验。"
            className="h-full"
          >
            <div className="space-y-4">
              {/* 3 One-click preset chips */}
              <div>
                <span className={labelCls}>一键试玩示范样章</span>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-3 xl:grid-cols-1">
                  {presets.map((preset) => {
                    const selected = activePresetId === preset.id;
                    return (
                      <button
                        key={preset.id}
                        type="button"
                        onClick={() => handleSelectPreset(preset)}
                        className={`flex flex-col items-start rounded-xl border px-3 py-2.5 text-left transition cursor-pointer ${
                          selected
                            ? "border-accent bg-accent/5 ring-1 ring-accent/30"
                            : "border-slate-200 bg-white hover:border-slate-300 hover:bg-shell/60"
                        }`}
                      >
                        <div className="flex w-full items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-ink">
                            {preset.label}
                          </span>
                          <span className="rounded-md bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">
                            {preset.genre_hint}
                          </span>
                        </div>
                        <span className="mt-1 text-[11px] leading-4 text-slate-500 line-clamp-2">
                          {preset.description}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Sample Textarea */}
              <div>
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <label htmlFor="style-cloner-sample" className={labelCls + " mb-0"}>
                    目标文风样章正文
                  </label>
                  <span
                    className={`text-xs font-medium ${
                      sampleCharCount === 0
                        ? "text-slate-400"
                        : sampleLengthValid
                          ? "text-emerald-600"
                          : "text-amber-600"
                    }`}
                  >
                    {sampleCharCount.toLocaleString()} / {MAX_SAMPLE_CHARS.toLocaleString()} 字
                    {sampleCharCount > 0 && trimmedSampleCharCount < MIN_SAMPLE_CHARS
                      ? `（还差 ${MIN_SAMPLE_CHARS - trimmedSampleCharCount} 字）`
                      : ""}
                  </span>
                </div>
                <textarea
                  id="style-cloner-sample"
                  rows={7}
                  value={sampleText}
                  onChange={(e) => {
                    setSampleText(e.target.value);
                    if (activePresetId) setActivePresetId(null);
                  }}
                  placeholder="粘贴 1–3 段具有代表性的小说正文（建议 300–1500 字，包含环境、动作与人物对白，提取效果最佳）……"
                  className={inputCls + " min-h-[180px] resize-y leading-6"}
                />
              </div>

              {/* Checkbox + Action CTA */}
              <div className="space-y-3 pt-1">
                <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-600 select-none">
                  <input
                    type="checkbox"
                    checked={applyImmediately}
                    onChange={(e) => setApplyImmediately(e.target.checked)}
                    className="h-4 w-4 rounded border-slate-300 text-accent focus:ring-accent"
                  />
                  <span>分析后直接应用到本书（立即保存 StyleBible）</span>
                </label>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void handleAnalyzeSample()}
                    disabled={!sampleLengthValid || analyzing}
                    className={btnPrimary + " flex-1 justify-center"}
                  >
                    {analyzing ? (
                      <>
                        <Loader2 className="h-4 w-4 animate-spin" />
                        正在解构风格指纹…
                      </>
                    ) : (
                      <>
                        <Wand2 className="h-4 w-4" />
                        提取风格指纹
                      </>
                    )}
                  </button>
                  {sampleText ? (
                    <button
                      type="button"
                      onClick={() => {
                        setSampleText("");
                        setActivePresetId(null);
                      }}
                      disabled={analyzing}
                      className={btnSecondary}
                    >
                      清空
                    </button>
                  ) : null}
                </div>
              </div>

              {/* Offline / Fallback Notice */}
              {notice ? (
                <div className="rounded-xl border border-amber-200 bg-amber-50/80 px-3.5 py-2.5 text-xs leading-5 text-amber-800">
                  <span className="font-semibold">
                    {generationMode === "offline_fallback"
                      ? "离线降级提示："
                      : "本地量化模式："}
                  </span>
                  {notice}
                </div>
              ) : null}
            </div>
          </Panel>
        </div>

        {/* Right / Bottom Result & Editor Card — 风格指纹 & StyleBible 精修 */}
        <div className="xl:col-span-7">
          <Panel
            title="风格指纹 & StyleBible 精修"
            description="基于样章实测指标与 AI/规则解构结果，可逐项微调后保存为本书唯一声音锚定。"
            className="h-full"
          >
            {!metrics && !draftBible ? (
              <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 bg-shell/40 px-6 py-14 text-center">
                <Sparkles className="mb-3 h-8 w-8 text-slate-300" />
                <p className="text-sm font-semibold text-slate-600">
                  尚未提取风格指纹
                </p>
                <p className="mt-1 max-w-md text-xs leading-5 text-slate-500">
                  在左侧选择任一示范样章，或粘贴 80 字以上的目标正文并点击「提取风格指纹」，即可实时查看 5 维风格量化指标、4 通道感官分布与可编辑 StyleBible。
                </p>
              </div>
            ) : (
              <div className="space-y-5">
                {/* 5-Metric Visual Fingerprint Cards */}
                {metrics ? (
                  <div className="space-y-4">
                    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
                      <div className="rounded-2xl border border-slate-200/80 bg-shell/40 p-3">
                        <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-500">
                          <FileText className="h-3.5 w-3.5 text-sky-500" />
                          平均句长
                        </div>
                        <div className="mt-1.5 text-lg font-bold text-ink">
                          {metrics.avg_sentence_length}
                          <span className="ml-0.5 text-xs font-normal text-slate-500">
                            字
                          </span>
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-400">
                          标准差 {metrics.sentence_length_std}
                        </div>
                      </div>

                      <div className="rounded-2xl border border-slate-200/80 bg-shell/40 p-3">
                        <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-500">
                          <MessageSquareQuote className="h-3.5 w-3.5 text-violet-500" />
                          对白占比
                        </div>
                        <div className="mt-1.5 text-lg font-bold text-ink">
                          {Math.round(metrics.dialogue_ratio * 100)}%
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-400">
                          感叹句 {Math.round(metrics.exclamation_ratio * 100)}%
                        </div>
                      </div>

                      <div className="rounded-2xl border border-slate-200/80 bg-shell/40 p-3">
                        <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-500">
                          <Eye className="h-3.5 w-3.5 text-amber-500" />
                          感官密度
                        </div>
                        <div className="mt-1.5 whitespace-nowrap text-base font-bold tabular-nums text-ink">
                          {metrics.sensory_density}
                          <span className="ml-0.5 text-[11px] font-normal text-slate-500">
                            /千字
                          </span>
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-400">
                          共 {metrics.char_count} 字
                        </div>
                      </div>

                      <div className="rounded-2xl border border-slate-200/80 bg-shell/40 p-3">
                        <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-500">
                          <Gauge className="h-3.5 w-3.5 text-emerald-500" />
                          段落节奏
                        </div>
                        <div className="mt-1.5 text-base font-bold text-ink">
                          {metrics.rhythm_label}
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-400">
                          {metrics.avg_paragraph_sentences} 句/段 · {metrics.paragraph_count} 段
                        </div>
                      </div>

                      <div className="col-span-2 rounded-2xl border border-slate-200/80 bg-shell/40 p-3 sm:col-span-1">
                        <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-500">
                          <Compass className="h-3.5 w-3.5 text-rose-500" />
                          叙述视角
                        </div>
                        <div className="mt-1.5 text-sm font-bold leading-snug text-ink">
                          {metrics.pov_guess}
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-400">
                          {metrics.sentence_count} 句样本
                        </div>
                      </div>
                    </div>

                    {/* Sensory Distribution Bars */}
                    <div className="rounded-2xl border border-slate-200/80 bg-white p-3.5">
                      <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-slate-700">
                          四通道感官分布（视觉 / 听觉 / 嗅味觉 / 触温觉）
                        </span>
                        {metrics.ai_tic_count > 0 ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-800">
                            <ShieldAlert className="h-3 w-3" />
                            样章含 {metrics.ai_tic_count} 处 AI 否定排比/生硬否定词
                          </span>
                        ) : (
                          <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
                            零 AI 排比套话检出
                          </span>
                        )}
                      </div>

                      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                        {SENSORY_CHANNELS.map(({ key, label, barCls, badgeCls }) => {
                          const stat = metrics.sensory_breakdown?.[key] ?? {
                            count: 0,
                            percentage: 0,
                          };
                          const pct = Math.max(0, Math.min(100, Number(stat.percentage) || 0));
                          return (
                            <div key={key} className="space-y-1">
                              <div className="flex items-center justify-between text-xs">
                                <span
                                  className={`rounded-md px-1.5 py-0.5 font-semibold ${badgeCls}`}
                                >
                                  {label}
                                </span>
                                <span className="text-slate-600">
                                  {stat.count} 处 ·{" "}
                                  <span className="font-semibold text-ink">
                                    {pct.toFixed(1)}%
                                  </span>
                                </span>
                              </div>
                              <div className="h-2 w-full overflow-hidden rounded-full bg-slate-100">
                                <div
                                  className={`h-full rounded-full transition-all duration-300 ${barCls}`}
                                  style={{ width: `${pct}%` }}
                                />
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>

                    {/* Imitation Notes */}
                    {imitationNotes ? (
                      <div className="rounded-xl border border-slate-200/80 bg-shell/60 px-3.5 py-2.5 text-xs leading-5 text-slate-700">
                        <span className="font-semibold text-ink">仿写要点：</span>
                        {imitationNotes}
                      </div>
                    ) : null}
                  </div>
                ) : null}

                {/* Editable StyleBible Form */}
                {draftBible ? (
                  <div className="space-y-4 border-t border-slate-100 pt-4">
                    {/* Calibrated Quantitative Target Pills */}
                    {draftBible.quantitative_targets &&
                    Object.keys(draftBible.quantitative_targets).length > 0 ? (
                      <div>
                        <span className={labelCls}>已校准量化目标区间</span>
                        <div className="flex flex-wrap gap-2">
                          {Object.entries(draftBible.quantitative_targets).map(
                            ([k, val]) => {
                              if (!Array.isArray(val) || val.length !== 2) return null;
                              const meta = TARGET_LABELS[k];
                              return (
                                <span
                                  key={k}
                                  className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-shell/50 px-2.5 py-1 text-xs text-slate-700"
                                >
                                  <span className="text-slate-500">
                                    {meta ? meta.label : k}：
                                  </span>
                                  <span className="font-semibold text-ink">
                                    {meta ? meta.format(val) : `${val[0]}–${val[1]}`}
                                  </span>
                                </span>
                              );
                            }
                          )}
                        </div>
                      </div>
                    ) : null}

                    {/* voice_description */}
                    <div>
                      <div className="mb-1.5 flex items-center justify-between">
                        <label
                          htmlFor="sb-voice-desc"
                          className={labelCls + " mb-0"}
                        >
                          核心语感描述（voice_description）
                        </label>
                        <span
                          className={`text-xs ${
                            voiceCharCount >= 5 && voiceCharCount <= 300
                              ? "text-slate-400"
                              : "text-rose-600"
                          }`}
                        >
                          {voiceCharCount} / 300 字
                        </span>
                      </div>
                      <textarea
                        id="sb-voice-desc"
                        rows={2}
                        value={draftBible.voice_description ?? ""}
                        onChange={(e) =>
                          updateDraftField("voice_description", e.target.value)
                        }
                        className={inputCls + " resize-y leading-6"}
                      />
                    </div>

                    {/* narrative_pov */}
                    <div>
                      <label htmlFor="sb-pov" className={labelCls}>
                        叙述视角（narrative_pov）
                      </label>
                      <input
                        id="sb-pov"
                        type="text"
                        value={draftBible.narrative_pov ?? ""}
                        onChange={(e) =>
                          updateDraftField("narrative_pov", e.target.value)
                        }
                        className={inputCls}
                      />
                    </div>

                    {/* register_style & dialogue_style */}
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                      <div>
                        <label htmlFor="sb-register" className={labelCls}>
                          书面语域底线（register_style）
                        </label>
                        <textarea
                          id="sb-register"
                          rows={3}
                          value={draftBible.register_style ?? ""}
                          onChange={(e) =>
                            updateDraftField("register_style", e.target.value)
                          }
                          className={inputCls + " resize-y leading-6"}
                        />
                      </div>

                      <div>
                        <label htmlFor="sb-dialogue" className={labelCls}>
                          对话风格规范（dialogue_style）
                        </label>
                        <textarea
                          id="sb-dialogue"
                          rows={3}
                          value={draftBible.dialogue_style ?? ""}
                          onChange={(e) =>
                            updateDraftField("dialogue_style", e.target.value)
                          }
                          className={inputCls + " resize-y leading-6"}
                        />
                      </div>
                    </div>

                    {/* anti_patterns (raw textarea parsed on blur/save) */}
                    <div>
                      <label htmlFor="sb-anti-patterns" className={labelCls}>
                        禁用写法清单（anti_patterns，每行一条）
                      </label>
                      <textarea
                        id="sb-anti-patterns"
                        rows={4}
                        value={antiPatternsRaw}
                        onChange={(e) => {
                          setAntiPatternsRaw(e.target.value);
                          setIsDirty(true);
                          setSuccessMsg(null);
                        }}
                        onBlur={() => {
                          const parsed = parseLineList(antiPatternsRaw);
                          setDraftBible((prev) =>
                            prev ? { ...prev, anti_patterns: parsed } : prev
                          );
                        }}
                        placeholder="每行填写一条禁用写法，回车换行……"
                        className={inputCls + " resize-y leading-6"}
                      />
                    </div>

                    {/* exemplar_paragraphs preview cards */}
                    <div>
                      <div className="mb-2 flex items-center justify-between">
                        <span className={labelCls + " mb-0"}>
                          代表性范例段落（exemplar_paragraphs ·{" "}
                          {draftBible.exemplar_paragraphs?.length ?? 0} 段）
                        </span>
                        <span className="text-[11px] text-slate-400">
                          写作与精修节点将直接作为 Few-shot 语感参考
                        </span>
                      </div>
                      <div className="space-y-2.5">
                        {(draftBible.exemplar_paragraphs ?? []).map((para, idx) => (
                          <div
                            key={`ex-${idx}`}
                            className="rounded-2xl border border-slate-200/80 bg-shell/40 p-3.5"
                          >
                            <div className="mb-1.5 flex items-center justify-between text-[11px] text-slate-500">
                              <span className="font-semibold text-slate-700">
                                范例 {idx + 1}
                              </span>
                              <span>{Array.from(para).length} 字</span>
                            </div>
                            <p className="whitespace-pre-wrap text-xs leading-6 text-slate-700">
                              {para}
                            </p>
                          </div>
                        ))}
                      </div>
                    </div>

                    {/* Save Footer */}
                    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-3">
                      <span className="text-xs text-slate-500">
                        {isDirty
                          ? "当前有未保存的风格调整，点击右侧按钮写入本书 novel.json。"
                          : "当前编辑内容与本书已生效的 StyleBible 一致。"}
                      </span>

                      <div className="flex items-center gap-2">
                        {isDirty && savedBible ? (
                          <button
                            type="button"
                            onClick={() => {
                              hydrateEditorFromBible(savedBible, savedMeta, false);
                              setActionError(null);
                              setSuccessMsg(null);
                            }}
                            disabled={saving}
                            className={btnDanger}
                          >
                            放弃修改
                          </button>
                        ) : null}

                        <button
                          type="button"
                          onClick={() => void handleSaveStyleBible()}
                          disabled={saving || !draftBible}
                          className={btnPrimary}
                        >
                          {saving ? (
                            <>
                              <Loader2 className="h-4 w-4 animate-spin" />
                              保存中…
                            </>
                          ) : (
                            <>
                              <Save className="h-4 w-4" />
                              保存到本书 StyleBible
                            </>
                          )}
                        </button>
                      </div>
                    </div>
                  </div>
                ) : null}
              </div>
            )}
          </Panel>
        </div>
      </div>
    </div>
  );
}
