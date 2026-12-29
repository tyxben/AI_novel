"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowDownToLine,
  ArrowRight,
  BookOpenCheck,
  Check,
  CheckCircle2,
  Copy,
  Cpu,
  Download,
  FileCheck2,
  Hash,
  Image as ImageIcon,
  Loader2,
  Megaphone,
  Palette,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Tag,
  Wand2,
} from "lucide-react";
import { API_BASE, getStoredApiKeysHeader } from "@/lib/api-client";

// ---------------------------------------------------------------------------
// Backend Contract Types
// ---------------------------------------------------------------------------

export interface EpubExportResponse {
  status: string;
  filename: string;
  display_filename: string;
  download_url: string;
  size_bytes: number;
  chapter_count: number;
  total_words: number;
  has_cover_image: boolean;
  included_characters: boolean;
}

export interface ComplianceFinding {
  chapter_number: number;
  chapter_title: string;
  category: string;
  severity: "high" | "medium" | "low";
  keyword: string;
  snippet: string;
  suggestion: string;
}

export interface ComplianceReport {
  novel_id: string;
  passed: boolean;
  compliance_score: number;
  total_chapters_scanned: number;
  high_count: number;
  medium_count: number;
  low_count: number;
  category_counts: Record<string, number>;
  findings: ComplianceFinding[];
  checked_at: string;
}

interface ComplianceCheckResponse {
  status: string;
  report: ComplianceReport;
}

export type PublishPlatformKey =
  | "tomato"
  | "qidian"
  | "jinjiang"
  | "xiaohongshu";

export interface TitleCandidate {
  title: string;
  hook_angle: string;
  score_hint: string;
}

export interface BlurbItem {
  style: string;
  content: string;
}

export interface ChapterTitleUpgrade {
  chapter_number: number;
  original_title: string;
  suggested_titles: string[];
}

export interface PromoPostItem {
  platform: string;
  headline: string;
  body: string;
  hashtags: string[];
}

export interface PlatformPackaging {
  novel_id: string;
  platform: string;
  platform_label: string;
  generation_mode: "llm" | "offline_rule";
  title_candidates: TitleCandidate[];
  blurbs: BlurbItem[];
  chapter_title_upgrades: ChapterTitleUpgrade[];
  promo_posts: PromoPostItem[];
  generated_at: string;
}

interface PackagingResponse {
  status: string;
  packaging: PlatformPackaging;
}

export type PromoCardStyleKey = "ink_gold" | "crimson_noir" | "jade_mist";

export interface PromoCardInfo {
  filename: string;
  rel_path: string;
  url: string;
  width: number;
  height: number;
  size_bytes: number;
  style: string;
  platform: string;
  used_hero_still: boolean;
}

interface PromoCardResponse {
  status: string;
  card: PromoCardInfo;
}

export interface PublishingStudioPanelProps {
  novelId: string;
  novelTitle?: string;
}

// ---------------------------------------------------------------------------
// Constants & Helpers
// ---------------------------------------------------------------------------

const PLATFORM_OPTIONS: Array<{
  key: PublishPlatformKey;
  label: string;
  hint: string;
}> = [
  { key: "tomato", label: "番茄小说", hint: "强爽点与节奏直给" },
  { key: "qidian", label: "起点中文网", hint: "世界观设定与大格局" },
  { key: "jinjiang", label: "晋江文学城", hint: "人设张力与情感拉扯" },
  { key: "xiaohongshu", label: "小红书 / 抖音推文", hint: "高情绪金句与种草钩子" },
];

const PROMO_STYLE_OPTIONS: Array<{
  key: PromoCardStyleKey;
  label: string;
  desc: string;
  swatchClass: string;
  previewBgClass: string;
}> = [
  {
    key: "ink_gold",
    label: "墨金古风",
    desc: "玄墨烫金 · 质感典雅",
    swatchClass: "bg-gradient-to-br from-slate-900 via-stone-800 to-amber-500",
    previewBgClass:
      "bg-gradient-to-b from-slate-900 via-stone-900 to-amber-950 text-amber-100",
  },
  {
    key: "crimson_noir",
    label: "绯红暗调",
    desc: "暗影猩红 · 悬疑张力",
    swatchClass: "bg-gradient-to-br from-zinc-950 via-rose-950 to-rose-600",
    previewBgClass:
      "bg-gradient-to-b from-zinc-950 via-rose-950 to-slate-950 text-rose-100",
  },
  {
    key: "jade_mist",
    label: "青玉薄雾",
    desc: "天青雾白 · 清冷仙气",
    swatchClass: "bg-gradient-to-br from-teal-900 via-emerald-700 to-cyan-300",
    previewBgClass:
      "bg-gradient-to-b from-teal-950 via-emerald-900 to-slate-900 text-emerald-100",
  },
];

const btnBase =
  "inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition cursor-pointer disabled:cursor-not-allowed disabled:opacity-50";
const btnPrimary = `${btnBase} bg-accent text-white hover:bg-accent/90`;
const btnSecondary = `${btnBase} border border-slate-200 bg-white text-ink hover:bg-shell`;
const inputCls =
  "w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-ink outline-none transition focus:border-accent focus:ring-1 focus:ring-accent/30";

async function extractErrorDetail(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string") return body.detail;
    if (Array.isArray(body?.detail)) {
      return body.detail
        .map((item: { msg?: string }) => item?.msg || JSON.stringify(item))
        .join("；");
    }
    if (body?.detail) return JSON.stringify(body.detail);
    if (typeof body?.message === "string") return body.message;
  } catch {
    // ignore json parse failure
  }
  return `请求失败 (HTTP ${res.status})`;
}

function isAbortError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === "AbortError") ||
    (typeof err === "object" &&
      err !== null &&
      "name" in err &&
      (err as { name?: string }).name === "AbortError")
  );
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(1)} KB`;
  return `${(kb / 1024).toFixed(2)} MB`;
}

function formatIsoTime(iso?: string): string {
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

function parseCustomWords(raw: string): string[] {
  const parts = raw
    .split(/[\s,，、;；]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  return Array.from(new Set(parts));
}

function normalizeHashtag(tag: string): string {
  const trimmed = tag.trim();
  if (!trimmed) return "";
  return trimmed.startsWith("#") ? trimmed : `#${trimmed}`;
}

function extractQuoteFromBody(body: string): string {
  const cleaned = (body || "")
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  if (cleaned.length === 0) return "";
  const firstLine = cleaned[0].replace(/^["“「『]+|["”」』]+$/g, "").trim();
  if (firstLine.length <= 72) return firstLine;
  const sentenceMatch = firstLine.match(/^[^。！？!?]+[。！？!?]/);
  if (sentenceMatch && sentenceMatch[0].length <= 80) {
    return sentenceMatch[0].trim();
  }
  return `${firstLine.slice(0, 68).trim()}…`;
}

function scoreTone(score: number): {
  text: string;
  bg: string;
  border: string;
} {
  if (score >= 85) {
    return {
      text: "text-emerald-700",
      bg: "bg-emerald-50",
      border: "border-emerald-200",
    };
  }
  if (score >= 65) {
    return {
      text: "text-amber-700",
      bg: "bg-amber-50",
      border: "border-amber-200",
    };
  }
  return {
    text: "text-rose-700",
    bg: "bg-rose-50",
    border: "border-rose-200",
  };
}

function severityMeta(severity: string): { label: string; cls: string } {
  const normalized = (severity || "").toLowerCase();
  if (normalized === "high") {
    return {
      label: "高危",
      cls: "border-rose-200 bg-rose-50 text-rose-700",
    };
  }
  if (normalized === "medium") {
    return {
      label: "中危",
      cls: "border-amber-200 bg-amber-50 text-amber-700",
    };
  }
  return {
    label: "低危",
    cls: "border-slate-200 bg-slate-50 text-slate-600",
  };
}

// ---------------------------------------------------------------------------
// Main Component
// ---------------------------------------------------------------------------

export function PublishingStudioPanel({
  novelId,
  novelTitle,
}: PublishingStudioPanelProps) {
  // --- Card 1: EPUB3 Exporter ---
  const [authorName, setAuthorName] = useState<string>("AI 创作工坊");
  const [includeCharacters, setIncludeCharacters] = useState<boolean>(true);
  const [epubLoading, setEpubLoading] = useState<boolean>(false);
  const [epubResult, setEpubResult] = useState<EpubExportResponse | null>(null);
  const [epubTs, setEpubTs] = useState<number>(0);
  const [epubError, setEpubError] = useState<string | null>(null);

  // --- Card 2: Compliance Check ---
  const [customWordsInput, setCustomWordsInput] = useState<string>("");
  const [complianceLoading, setComplianceLoading] = useState<boolean>(false);
  const [complianceReport, setComplianceReport] =
    useState<ComplianceReport | null>(null);
  const [complianceError, setComplianceError] = useState<string | null>(null);
  const [selectedCategory, setSelectedCategory] = useState<string>("ALL");

  // --- Row 2: Platform Packaging ---
  const [platform, setPlatform] = useState<PublishPlatformKey>("tomato");
  const [packagingLoading, setPackagingLoading] = useState<boolean>(false);
  const [packaging, setPackaging] = useState<PlatformPackaging | null>(null);
  const [packagingError, setPackagingError] = useState<string | null>(null);

  // --- Row 3: 3:4 Promo Card Studio ---
  const [promoStyle, setPromoStyle] = useState<PromoCardStyleKey>("ink_gold");
  const [promoHeadline, setPromoHeadline] = useState<string>("");
  const [promoQuote, setPromoQuote] = useState<string>("");
  const [promoCardLoading, setPromoCardLoading] = useState<boolean>(false);
  const [promoCard, setPromoCard] = useState<PromoCardInfo | null>(null);
  const [promoCardTs, setPromoCardTs] = useState<number>(0);
  const [promoCardError, setPromoCardError] = useState<string | null>(null);
  const [filledFromPromoNotice, setFilledFromPromoNotice] =
    useState<boolean>(false);
  const [novelUpdatedNotice, setNovelUpdatedNotice] = useState<boolean>(false);

  // --- Clipboard feedback ---
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const fillTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const promoCardSectionRef = useRef<HTMLDivElement | null>(null);
  const hasComplianceRef = useRef<boolean>(false);
  hasComplianceRef.current = Boolean(complianceReport);
  const hasPackagingOrEpubRef = useRef<boolean>(false);
  hasPackagingOrEpubRef.current = Boolean(packaging || epubResult || promoCard);

  // --- AbortController refs ---
  const epubAbortRef = useRef<AbortController | null>(null);
  const complianceAbortRef = useRef<AbortController | null>(null);
  const packagingAbortRef = useRef<AbortController | null>(null);
  const promoCardAbortRef = useRef<AbortController | null>(null);

  const abortAllRequests = useCallback(() => {
    epubAbortRef.current?.abort();
    complianceAbortRef.current?.abort();
    packagingAbortRef.current?.abort();
    promoCardAbortRef.current?.abort();
  }, []);

  // Reset state & abort in-flight requests on novelId change or unmount
  useEffect(() => {
    setEpubLoading(false);
    setEpubResult(null);
    setEpubTs(0);
    setEpubError(null);

    setComplianceLoading(false);
    setComplianceReport(null);
    setComplianceError(null);
    setSelectedCategory("ALL");

    setPackagingLoading(false);
    setPackaging(null);
    setPackagingError(null);

    setPromoHeadline("");
    setPromoQuote("");
    setPromoCardLoading(false);
    setPromoCard(null);
    setPromoCardTs(0);
    setPromoCardError(null);
    setFilledFromPromoNotice(false);
    setNovelUpdatedNotice(false);
    setCopiedKey(null);

    return () => {
      abortAllRequests();
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      if (fillTimerRef.current) clearTimeout(fillTimerRef.current);
    };
  }, [novelId, abortAllRequests]);

  // Clipboard copy helper with inline "已复制" visual feedback
  const handleCopy = useCallback(async (key: string, text: string) => {
    const content = text.trim();
    if (!content) return;

    let copied = false;
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(content);
        copied = true;
      }
    } catch {
      copied = false;
    }

    if (!copied && typeof document !== "undefined") {
      try {
        const textarea = document.createElement("textarea");
        textarea.value = content;
        textarea.setAttribute("readonly", "");
        textarea.style.position = "fixed";
        textarea.style.opacity = "0";
        document.body.appendChild(textarea);
        textarea.select();
        copied = document.execCommand("copy");
        document.body.removeChild(textarea);
      } catch {
        copied = false;
      }
    }

    if (copied) {
      setCopiedKey(key);
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      copyTimerRef.current = setTimeout(() => {
        setCopiedKey((prev) => (prev === key ? null : prev));
      }, 1800);
    }
  }, []);

  // 1. Generate EPUB3
  const handleGenerateEpub = useCallback(async () => {
    epubAbortRef.current?.abort();
    const controller = new AbortController();
    epubAbortRef.current = controller;

    setEpubLoading(true);
    setEpubError(null);
    try {
      const payload: { author?: string; include_characters: boolean } = {
        include_characters: includeCharacters,
      };
      if (authorName.trim()) {
        payload.author = authorName.trim();
      }
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(novelId)}/publish/epub`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify(payload),
          signal: controller.signal,
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const data: EpubExportResponse = await res.json();
      setEpubResult(data);
      setEpubTs(Date.now());
    } catch (err) {
      if (isAbortError(err)) return;
      setEpubError(
        err instanceof Error ? err.message : "生成 EPUB3 电子书失败"
      );
    } finally {
      if (!controller.signal.aborted) {
        setEpubLoading(false);
      }
    }
  }, [novelId, authorName, includeCharacters]);

  // 2. Run Compliance Check
  const handleRunComplianceCheck = useCallback(async () => {
    complianceAbortRef.current?.abort();
    const controller = new AbortController();
    complianceAbortRef.current = controller;

    setComplianceLoading(true);
    setComplianceError(null);
    try {
      const customWords = parseCustomWords(customWordsInput);
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(
          novelId
        )}/publish/compliance-check`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({
            chapters: null,
            custom_words: customWords,
          }),
          signal: controller.signal,
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const data: ComplianceCheckResponse = await res.json();
      setComplianceReport(data.report);
      setSelectedCategory("ALL");
    } catch (err) {
      if (isAbortError(err)) return;
      setComplianceError(
        err instanceof Error ? err.message : "全书合规预检失败"
      );
    } finally {
      if (!controller.signal.aborted) {
        setComplianceLoading(false);
      }
    }
  }, [novelId, customWordsInput]);

  // 3. Generate Platform Packaging
  const handleGeneratePackaging = useCallback(async () => {
    packagingAbortRef.current?.abort();
    const controller = new AbortController();
    packagingAbortRef.current = controller;

    setPackagingLoading(true);
    setPackagingError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(
          novelId
        )}/publish/packaging`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify({ platform }),
          signal: controller.signal,
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const data: PackagingResponse = await res.json();
      setPackaging(data.packaging);
      setNovelUpdatedNotice(false);
    } catch (err) {
      if (isAbortError(err)) return;
      setPackagingError(
        err instanceof Error ? err.message : "生成平台包装方案失败"
      );
    } finally {
      if (!controller.signal.aborted) {
        setPackagingLoading(false);
      }
    }
  }, [novelId, platform]);

  // 4. Generate 3:4 Promo Card
  const handleGeneratePromoCard = useCallback(async () => {
    promoCardAbortRef.current?.abort();
    const controller = new AbortController();
    promoCardAbortRef.current = controller;

    setPromoCardLoading(true);
    setPromoCardError(null);
    try {
      const payload: {
        platform: string;
        headline?: string;
        quote?: string;
        style: PromoCardStyleKey;
      } = {
        platform,
        style: promoStyle,
      };
      if (promoHeadline.trim()) {
        payload.headline = promoHeadline.trim();
      }
      if (promoQuote.trim()) {
        payload.quote = promoQuote.trim();
      }
      const res = await fetch(
        `${API_BASE}/api/novels/${encodeURIComponent(
          novelId
        )}/publish/promo-card`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...getStoredApiKeysHeader(),
          },
          body: JSON.stringify(payload),
          signal: controller.signal,
        }
      );
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res));
      }
      const data: PromoCardResponse = await res.json();
      setPromoCard(data.card);
      setPromoCardTs(Date.now());
    } catch (err) {
      if (isAbortError(err)) return;
      setPromoCardError(
        err instanceof Error ? err.message : "生成 3:4 推文封面卡失败"
      );
    } finally {
      if (!controller.signal.aborted) {
        setPromoCardLoading(false);
      }
    }
  }, [novelId, platform, promoStyle, promoHeadline, promoQuote]);

  // Populate Promo Card inputs from a generated promo post
  const handleFillPromoCardFromPost = useCallback((post: PromoPostItem) => {
    setPromoHeadline(post.headline?.trim() || "");
    setPromoQuote(extractQuoteFromBody(post.body || ""));
    setFilledFromPromoNotice(true);
    if (fillTimerRef.current) clearTimeout(fillTimerRef.current);
    fillTimerRef.current = setTimeout(() => {
      setFilledFromPromoNotice(false);
    }, 3200);
    promoCardSectionRef.current?.scrollIntoView({
      behavior: "smooth",
      block: "nearest",
    });
  }, []);

  // Listen for background novel updates to refresh compliance & surface packaging freshness notice
  useEffect(() => {
    const handleNovelUpdated = (e: Event) => {
      const detail = (e as CustomEvent<{ novelId?: string }>).detail;
      if (!detail || detail.novelId !== novelId) return;
      if (hasComplianceRef.current) {
        void handleRunComplianceCheck();
      }
      if (hasComplianceRef.current || hasPackagingOrEpubRef.current) {
        setNovelUpdatedNotice(true);
      }
    };
    window.addEventListener("ai-novel:novel-updated", handleNovelUpdated);
    return () => {
      window.removeEventListener("ai-novel:novel-updated", handleNovelUpdated);
    };
  }, [novelId, handleRunComplianceCheck]);

  const categoryEntries = useMemo(() => {
    if (!complianceReport?.category_counts) return [];
    return Object.entries(complianceReport.category_counts).filter(
      ([, count]) => count > 0
    );
  }, [complianceReport]);

  const filteredFindings = useMemo(() => {
    const list = complianceReport?.findings ?? [];
    if (selectedCategory === "ALL") return list;
    return list.filter((item) => item.category === selectedCategory);
  }, [complianceReport, selectedCategory]);

  const activePlatformMeta = useMemo(
    () =>
      PLATFORM_OPTIONS.find((item) => item.key === platform) ??
      PLATFORM_OPTIONS[0],
    [platform]
  );

  const activeStyleMeta = useMemo(
    () =>
      PROMO_STYLE_OPTIONS.find((item) => item.key === promoStyle) ??
      PROMO_STYLE_OPTIONS[0],
    [promoStyle]
  );

  return (
    <div className="space-y-5">
      {/* ================================================================= */}
      {/* TOP HEADER STRIP                                                  */}
      {/* ================================================================= */}
      <div className="rounded-[20px] border border-slate-200 bg-white p-5">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1.5 rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-xs font-semibold text-indigo-700">
                <Send className="h-3.5 w-3.5" />
                发布与宣发工坊
              </span>
              {novelTitle && (
                <span className="text-xs font-medium text-slate-500">
                  《{novelTitle}》
                </span>
              )}
            </div>
            <h2 className="mt-1.5 text-lg font-bold text-ink">
              发布与宣发工坊 · EPUB3 电子书 · 合规预检 · 平台爆款包装
            </h2>
            <p className="mt-0.5 text-xs text-slate-500">
              收口成书交付与分发「最后一公里」：封装出版级标准 EPUB3
              电子书、扫描全书敏感词合规风险、生成多平台爆款宣发文案与 3:4
              高清图文推文卡
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
            <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-shell px-3 py-1 font-medium text-slate-600">
              <BookOpenCheck className="h-3.5 w-3.5 text-accent" />
              EPUB3 标准封装
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-shell px-3 py-1 font-medium text-slate-600">
              <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
              全书合规预检
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-shell px-3 py-1 font-medium text-slate-600">
              <Megaphone className="h-3.5 w-3.5 text-amber-600" />
              多平台宣发直出
            </span>
          </div>
        </div>
      </div>

      {/* Novel Updated Freshness Notice */}
      {novelUpdatedNotice && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900"
        >
          <div className="flex items-center gap-2 font-medium">
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" />
            <span>
              检测到小说章节已更新：合规预检状态已同步刷新，如已生成 EPUB 或宣发包装可按需重新生成。
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {packaging && (
              <button
                type="button"
                onClick={() => void handleGeneratePackaging()}
                disabled={packagingLoading}
                className="rounded-lg bg-amber-600 px-3 py-1 text-xs font-semibold text-white transition hover:bg-amber-700 disabled:opacity-50"
              >
                {packagingLoading ? "重新生成中..." : "刷新平台包装"}
              </button>
            )}
            <button
              type="button"
              onClick={() => setNovelUpdatedNotice(false)}
              className="rounded-lg border border-amber-300 bg-white px-2.5 py-1 text-xs font-medium text-amber-900 transition hover:bg-amber-100/70"
            >
              知道了
            </button>
          </div>
        </div>
      )}

      {/* ================================================================= */}
      {/* ROW 1: EPUB3 EXPORTER + COMPLIANCE CHECK (2-COLUMN GRID)          */}
      {/* ================================================================= */}
      <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-2">
        {/* Card 1: Publication-Grade EPUB3 Exporter */}
        <section className="rounded-[20px] border border-slate-200 bg-white p-5 space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <div className="flex items-center gap-2">
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-indigo-50 text-accent">
                  <BookOpenCheck className="h-4 w-4" />
                </span>
                <h3 className="text-base font-bold text-ink">
                  出版级 EPUB3 电子书导出
                </h3>
              </div>
              <p className="mt-1 text-xs text-slate-500">
                自动排版目录、中文书脊样式与章节正文，并优先嵌入「资产圣经」封面原画
              </p>
            </div>
          </div>

          <div className="space-y-3 rounded-2xl border border-slate-100 bg-shell p-4">
            <div>
              <label
                htmlFor="epub-author-input"
                className="mb-1.5 block text-xs font-semibold uppercase tracking-[0.12em] text-slate-500"
              >
                作者署名
              </label>
              <input
                id="epub-author-input"
                type="text"
                className={inputCls}
                placeholder="例如：AI 创作工坊（留空使用默认署名）"
                value={authorName}
                onChange={(e) => setAuthorName(e.target.value)}
              />
            </div>

            <label className="flex cursor-pointer items-center gap-2.5 text-sm text-slate-700 select-none">
              <input
                type="checkbox"
                checked={includeCharacters}
                onChange={(e) => setIncludeCharacters(e.target.checked)}
                className="h-4 w-4 rounded border-slate-300 accent-accent"
              />
              <span>附带「人物志」章节</span>
              <span className="text-xs text-slate-400">
                （自动整理核心角色档案作为附录）
              </span>
            </label>

            <div className="pt-1">
              <button
                type="button"
                onClick={handleGenerateEpub}
                disabled={epubLoading}
                className={btnPrimary}
              >
                {epubLoading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <BookOpenCheck className="h-4 w-4" />
                )}
                {epubLoading ? "正在封装 EPUB3..." : "生成标准 EPUB3 电子书"}
              </button>
            </div>
          </div>

          {epubError && (
            <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{epubError}</span>
            </div>
          )}

          {epubResult ? (
            <div className="space-y-3 rounded-2xl border border-emerald-200/80 bg-emerald-50/40 p-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-emerald-700">
                    <FileCheck2 className="h-4 w-4 shrink-0" />
                    EPUB3 成书已就绪
                  </div>
                  <p className="mt-1 truncate text-sm font-bold text-ink">
                    {epubResult.display_filename}
                  </p>
                </div>
                <span className="shrink-0 rounded-full border border-emerald-200 bg-white px-2.5 py-0.5 text-xs font-semibold text-emerald-700">
                  {formatBytes(epubResult.size_bytes)}
                </span>
              </div>

              <div className="grid grid-cols-3 gap-2.5">
                <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                  <p className="text-[11px] font-medium text-slate-500">
                    收录章节
                  </p>
                  <p className="mt-0.5 text-sm font-bold text-ink">
                    {epubResult.chapter_count} 章
                  </p>
                </div>
                <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                  <p className="text-[11px] font-medium text-slate-500">
                    正文总字数
                  </p>
                  <p className="mt-0.5 text-sm font-bold text-ink">
                    {epubResult.total_words.toLocaleString()} 字
                  </p>
                </div>
                <div className="rounded-xl border border-slate-200/80 bg-white px-3 py-2">
                  <p className="text-[11px] font-medium text-slate-500">
                    文件体积
                  </p>
                  <p className="mt-0.5 text-sm font-bold text-ink">
                    {formatBytes(epubResult.size_bytes)}
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {epubResult.has_cover_image ? (
                  <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-100/70 px-2.5 py-0.5 text-xs font-semibold text-emerald-800">
                    <ImageIcon className="h-3.5 w-3.5" />
                    已嵌入资产圣经封面图
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2.5 py-0.5 text-xs font-medium text-slate-600">
                    <Palette className="h-3.5 w-3.5 text-slate-400" />
                    自动排版封面
                  </span>
                )}
                <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2.5 py-0.5 text-xs font-medium text-slate-600">
                  {epubResult.included_characters
                    ? "已附带「人物志」"
                    : "不含人物志附录"}
                </span>
              </div>

              <div className="pt-1">
                <a
                  href={`${API_BASE}${epubResult.download_url}?t=${epubTs}`}
                  download={epubResult.display_filename}
                  className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-600 px-4 py-2 text-sm font-semibold text-white transition hover:bg-emerald-700"
                >
                  <Download className="h-4 w-4" />
                  下载 .epub 电子书
                </a>
              </div>
            </div>
          ) : (
            <div className="rounded-2xl border border-dashed border-slate-200 bg-shell/60 px-4 py-6 text-center text-xs text-slate-500">
              点击上方按钮即可实时打包标准 EPUB3 文件，兼容 Apple Books、Kindle
              转换器及主流电子书阅读器
            </div>
          )}
        </section>

        {/* Card 2: Compliance & Sensitive Word Pre-check */}
        <section className="rounded-[20px] border border-slate-200 bg-white p-5 space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <div className="flex items-center gap-2">
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-emerald-50 text-emerald-700">
                  <ShieldCheck className="h-4 w-4" />
                </span>
                <h3 className="text-base font-bold text-ink">
                  网文合规与敏感词预检
                </h3>
              </div>
              <p className="mt-1 text-xs text-slate-500">
                投稿前扫描全书正文，提前识别平台高危词、低俗暴力表述与自定义禁用词并给出替换建议
              </p>
            </div>
          </div>

          <div className="space-y-3 rounded-2xl border border-slate-100 bg-shell p-4">
            <div>
              <label
                htmlFor="compliance-custom-words"
                className="mb-1.5 block text-xs font-semibold uppercase tracking-[0.12em] text-slate-500"
              >
                自定义禁用词（可选）
              </label>
              <input
                id="compliance-custom-words"
                type="text"
                className={inputCls}
                placeholder="支持逗号或空格分隔，例如：品牌名, 敏感设定词"
                value={customWordsInput}
                onChange={(e) => setCustomWordsInput(e.target.value)}
              />
            </div>

            <div className="pt-1">
              <button
                type="button"
                onClick={handleRunComplianceCheck}
                disabled={complianceLoading}
                className={btnPrimary}
              >
                {complianceLoading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <ShieldCheck className="h-4 w-4" />
                )}
                {complianceLoading ? "正在扫描全书..." : "运行全书合规预检"}
              </button>
            </div>
          </div>

          {complianceError && (
            <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{complianceError}</span>
            </div>
          )}

          {complianceReport ? (
            <div className="space-y-3.5">
              {/* Score & Status Header */}
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-shell/70 p-3.5">
                <div className="flex flex-wrap items-center gap-2.5">
                  {(() => {
                    const tone = scoreTone(complianceReport.compliance_score);
                    return (
                      <span
                        className={`inline-flex items-center rounded-xl border px-3 py-1 text-sm font-bold ${tone.border} ${tone.bg} ${tone.text}`}
                      >
                        {complianceReport.compliance_score} / 100
                      </span>
                    );
                  })()}

                  {complianceReport.passed ? (
                    <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1 text-xs font-semibold text-emerald-700">
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      预检通过 · 无高危敏感词
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1.5 rounded-full border border-rose-200 bg-rose-50 px-3 py-1 text-xs font-semibold text-rose-700">
                      <ShieldAlert className="h-3.5 w-3.5" />
                      发现 {complianceReport.high_count} 处高危待修改
                    </span>
                  )}
                </div>

                <span className="text-xs text-slate-500">
                  已扫 {complianceReport.total_chapters_scanned} 章
                  {complianceReport.checked_at
                    ? ` · ${formatIsoTime(complianceReport.checked_at)}`
                    : ""}
                </span>
              </div>

              {/* Severity Counters */}
              <div className="grid grid-cols-3 gap-2.5">
                <div className="rounded-xl border border-rose-200/80 bg-rose-50/50 px-3 py-2">
                  <p className="text-[11px] font-semibold text-rose-600">
                    高危
                  </p>
                  <p className="mt-0.5 text-base font-bold text-rose-700">
                    {complianceReport.high_count}
                  </p>
                </div>
                <div className="rounded-xl border border-amber-200/80 bg-amber-50/50 px-3 py-2">
                  <p className="text-[11px] font-semibold text-amber-600">
                    中危
                  </p>
                  <p className="mt-0.5 text-base font-bold text-amber-700">
                    {complianceReport.medium_count}
                  </p>
                </div>
                <div className="rounded-xl border border-slate-200 bg-slate-50/70 px-3 py-2">
                  <p className="text-[11px] font-semibold text-slate-500">
                    低危
                  </p>
                  <p className="mt-0.5 text-base font-bold text-slate-700">
                    {complianceReport.low_count}
                  </p>
                </div>
              </div>

              {/* Category Chips */}
              {categoryEntries.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setSelectedCategory("ALL")}
                    className={`rounded-full border px-2.5 py-1 text-xs font-medium transition cursor-pointer ${
                      selectedCategory === "ALL"
                        ? "border-accent bg-accent text-white"
                        : "border-slate-200 bg-white text-slate-600 hover:bg-shell"
                    }`}
                  >
                    全部 ({complianceReport.findings.length})
                  </button>
                  {categoryEntries.map(([cat, count]) => (
                    <button
                      key={cat}
                      type="button"
                      onClick={() => setSelectedCategory(cat)}
                      className={`rounded-full border px-2.5 py-1 text-xs font-medium transition cursor-pointer ${
                        selectedCategory === cat
                          ? "border-accent bg-accent text-white"
                          : "border-slate-200 bg-white text-slate-600 hover:bg-shell"
                      }`}
                    >
                      {cat} ({count})
                    </button>
                  ))}
                </div>
              )}

              {/* Findings List or Clean Green Empty State */}
              {complianceReport.findings.length === 0 ? (
                <div className="flex items-center gap-3 rounded-2xl border border-emerald-200 bg-emerald-50/70 p-4 text-emerald-800">
                  <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600" />
                  <div>
                    <p className="text-sm font-semibold">
                      全书合规预检通过，未检出敏感词或违规表达
                    </p>
                    <p className="mt-0.5 text-xs text-emerald-700/80">
                      可直接进入下方平台包装与发布流程
                    </p>
                  </div>
                </div>
              ) : (
                <div className="max-h-[340px] space-y-2.5 overflow-y-auto pr-1">
                  {filteredFindings.map((finding, idx) => {
                    const sev = severityMeta(finding.severity);
                    return (
                      <div
                        key={`${finding.chapter_number}-${finding.keyword}-${idx}`}
                        className="rounded-xl border border-slate-200 bg-white p-3 space-y-2"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-ink">
                            第 {finding.chapter_number} 章 ·{" "}
                            {finding.chapter_title || "未命名章节"}
                          </span>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="rounded-full border border-slate-200 bg-shell px-2 py-0.5 text-[11px] font-medium text-slate-600">
                              {finding.category}
                            </span>
                            <span
                              className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold ${sev.cls}`}
                            >
                              {sev.label}
                            </span>
                          </div>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5 text-xs">
                          <span className="text-slate-500">命中词：</span>
                          <span className="rounded-md border border-rose-200 bg-rose-50 px-1.5 py-0.5 font-mono text-xs font-semibold text-rose-700">
                            {finding.keyword}
                          </span>
                        </div>

                        {finding.snippet && (
                          <p className="rounded-lg bg-shell px-2.5 py-2 text-xs leading-relaxed text-slate-600">
                            「{finding.snippet}」
                          </p>
                        )}

                        {finding.suggestion && (
                          <div className="flex items-start gap-1.5 text-xs text-emerald-700">
                            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-500" />
                            <span>
                              <span className="font-semibold">建议替换：</span>
                              {finding.suggestion}
                            </span>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          ) : (
            <div className="rounded-2xl border border-dashed border-slate-200 bg-shell/60 px-4 py-6 text-center text-xs text-slate-500">
              点击上方按钮运行全书敏感词与合规预检，快速定位各章高危风险点与替换建议
            </div>
          )}
        </section>
      </div>

      {/* ================================================================= */}
      {/* ROW 2: PLATFORM PACKAGING & PROMO COPY GENERATOR (FULL WIDTH)     */}
      {/* ================================================================= */}
      <section className="rounded-[20px] border border-slate-200 bg-white p-5 space-y-5">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <div className="flex items-center gap-2">
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-amber-50 text-amber-600">
                <Megaphone className="h-4 w-4" />
              </span>
              <h3 className="text-base font-bold text-ink">
                平台爆款包装 &amp; 推文文案生成器
              </h3>
            </div>
            <p className="mt-1 text-xs text-slate-500">
              针对目标网文/社媒平台调性，一次性生成爆款书名候选、双版本简介、黄金三章钩子章名与可直接发布的推文正文
            </p>
          </div>

          <button
            type="button"
            onClick={handleGeneratePackaging}
            disabled={packagingLoading}
            className={btnPrimary}
          >
            {packagingLoading ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Sparkles className="h-4 w-4" />
            )}
            {packagingLoading ? "正在生成包装方案..." : "一键生成平台包装方案"}
          </button>
        </div>

        {/* Platform Selector Pills */}
        <div className="flex flex-wrap items-center gap-2">
          {PLATFORM_OPTIONS.map((opt) => {
            const active = platform === opt.key;
            return (
              <button
                key={opt.key}
                type="button"
                onClick={() => setPlatform(opt.key)}
                className={`inline-flex items-center gap-2 rounded-xl border px-3.5 py-2 text-sm font-semibold transition cursor-pointer ${
                  active
                    ? "border-accent bg-accent text-white shadow-sm"
                    : "border-slate-200 bg-shell text-slate-600 hover:bg-white hover:text-ink"
                }`}
              >
                <span>{opt.label}</span>
                <span
                  className={`hidden text-[11px] font-normal sm:inline ${
                    active ? "text-white/80" : "text-slate-400"
                  }`}
                >
                  · {opt.hint}
                </span>
              </button>
            );
          })}
        </div>

        {packagingError && (
          <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{packagingError}</span>
          </div>
        )}

        {packaging ? (
          <div className="space-y-5">
            {/* Generation Mode & Platform Meta Strip */}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-slate-200 bg-shell/70 px-4 py-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-ink">
                  目标平台：{packaging.platform_label}
                </span>
                {packaging.generation_mode === "llm" ? (
                  <span className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-xs font-semibold text-indigo-700">
                    <Sparkles className="h-3 w-3" />
                    大模型深度包装
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2.5 py-0.5 text-xs font-semibold text-amber-700">
                    <Cpu className="h-3 w-3" />
                    离线规则引擎
                  </span>
                )}
              </div>
              {packaging.generated_at && (
                <span className="text-slate-500">
                  生成于 {formatIsoTime(packaging.generated_at)}
                </span>
              )}
            </div>

            {/* Sub-block 1: 爆款书名候选（3 组） */}
            <div className="space-y-2.5">
              <div className="flex items-center gap-2">
                <Tag className="h-4 w-4 text-accent" />
                <h4 className="text-sm font-bold text-ink">
                  1. 爆款书名候选（{packaging.title_candidates.length} 组）
                </h4>
              </div>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                {packaging.title_candidates.map((cand, idx) => {
                  const copyId = `title-${idx}`;
                  const isCopied = copiedKey === copyId;
                  return (
                    <div
                      key={`${cand.title}-${idx}`}
                      className="flex flex-col justify-between gap-3 rounded-2xl border border-slate-200 bg-shell/50 p-4"
                    >
                      <div className="space-y-2">
                        <div className="flex items-start justify-between gap-2">
                          <p className="text-base font-bold text-ink leading-snug">
                            《{cand.title}》
                          </p>
                          <button
                            type="button"
                            onClick={() => handleCopy(copyId, cand.title)}
                            className={`inline-flex shrink-0 items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-semibold transition cursor-pointer ${
                              isCopied
                                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                                : "border-slate-200 bg-white text-slate-600 hover:bg-shell hover:text-ink"
                            }`}
                          >
                            {isCopied ? (
                              <Check className="h-3.5 w-3.5" />
                            ) : (
                              <Copy className="h-3.5 w-3.5" />
                            )}
                            {isCopied ? "已复制" : "复制"}
                          </button>
                        </div>
                        {cand.hook_angle && (
                          <span className="inline-block rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-[11px] font-semibold text-indigo-700">
                            {cand.hook_angle}
                          </span>
                        )}
                      </div>
                      {cand.score_hint && (
                        <p className="text-xs leading-relaxed text-slate-500">
                          {cand.score_hint}
                        </p>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Sub-block 2: 双版本简介文案 */}
            <div className="space-y-2.5">
              <div className="flex items-center gap-2">
                <Wand2 className="h-4 w-4 text-accent" />
                <h4 className="text-sm font-bold text-ink">
                  2. 双版本简介文案
                </h4>
              </div>
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                {packaging.blurbs.map((blurb, idx) => {
                  const copyId = `blurb-${idx}`;
                  const isCopied = copiedKey === copyId;
                  return (
                    <div
                      key={`${blurb.style}-${idx}`}
                      className="rounded-2xl border border-slate-200 bg-white p-4 space-y-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex items-center rounded-full border border-slate-200 bg-shell px-2.5 py-0.5 text-xs font-semibold text-ink">
                          {blurb.style}
                        </span>
                        <button
                          type="button"
                          onClick={() => handleCopy(copyId, blurb.content)}
                          className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-semibold transition cursor-pointer ${
                            isCopied
                              ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                              : "border-slate-200 bg-white text-slate-600 hover:bg-shell hover:text-ink"
                          }`}
                        >
                          {isCopied ? (
                            <Check className="h-3.5 w-3.5" />
                          ) : (
                            <Copy className="h-3.5 w-3.5" />
                          )}
                          {isCopied ? "已复制" : "复制"}
                        </button>
                      </div>
                      <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-700">
                        {blurb.content}
                      </p>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Sub-block 3: 前 3 章钩子章名升级 */}
            {packaging.chapter_title_upgrades.length > 0 && (
              <div className="space-y-2.5">
                <div className="flex items-center gap-2">
                  <Sparkles className="h-4 w-4 text-amber-500" />
                  <h4 className="text-sm font-bold text-ink">
                    3. 前 3 章钩子章名升级（点击候选即可复制）
                  </h4>
                </div>
                <div className="space-y-2.5">
                  {packaging.chapter_title_upgrades.map((item) => (
                    <div
                      key={item.chapter_number}
                      className="flex flex-col gap-3 rounded-2xl border border-slate-200 bg-shell/50 p-3.5 lg:flex-row lg:items-center lg:justify-between"
                    >
                      <div className="flex items-center gap-2.5 text-sm">
                        <span className="shrink-0 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-bold text-slate-600">
                          第 {item.chapter_number} 章
                        </span>
                        <span className="text-slate-500 line-through decoration-slate-300">
                          {item.original_title || "未命名"}
                        </span>
                        <ArrowRight className="hidden h-4 w-4 shrink-0 text-slate-400 lg:inline" />
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        {item.suggested_titles.map((titleText, tIdx) => {
                          const copyId = `ch-${item.chapter_number}-${tIdx}`;
                          const isCopied = copiedKey === copyId;
                          return (
                            <button
                              key={`${titleText}-${tIdx}`}
                              type="button"
                              onClick={() => handleCopy(copyId, titleText)}
                              className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs font-semibold transition cursor-pointer ${
                                isCopied
                                  ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                                  : "border-indigo-200/80 bg-white text-ink hover:border-accent hover:bg-indigo-50/40"
                              }`}
                            >
                              <span>{titleText}</span>
                              {isCopied ? (
                                <span className="inline-flex items-center gap-0.5 text-[11px] text-emerald-700">
                                  <Check className="h-3 w-3" />
                                  已复制
                                </span>
                              ) : (
                                <Copy className="h-3 w-3 text-slate-400" />
                              )}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Sub-block 4: 社媒推文正文 & 话题标签 */}
            {packaging.promo_posts.length > 0 && (
              <div className="space-y-2.5">
                <div className="flex items-center gap-2">
                  <Hash className="h-4 w-4 text-accent" />
                  <h4 className="text-sm font-bold text-ink">
                    4. 社媒推文正文 &amp; 话题标签
                  </h4>
                </div>
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                  {packaging.promo_posts.map((post, idx) => {
                    const copyId = `post-${idx}`;
                    const isCopied = copiedKey === copyId;
                    const normalizedTags = (post.hashtags ?? [])
                      .map(normalizeHashtag)
                      .filter(Boolean);
                    const fullPostText = [
                      post.headline,
                      "",
                      post.body,
                      normalizedTags.length > 0
                        ? `\n${normalizedTags.join(" ")}`
                        : "",
                    ]
                      .join("\n")
                      .trim();

                    return (
                      <div
                        key={`${post.platform}-${idx}`}
                        className="flex flex-col justify-between gap-3 rounded-2xl border border-slate-200 bg-white p-4"
                      >
                        <div className="space-y-2.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="inline-flex items-center rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-xs font-semibold text-indigo-700">
                              {post.platform || packaging.platform_label}
                            </span>
                            <div className="flex flex-wrap items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() =>
                                  handleFillPromoCardFromPost(post)
                                }
                                className="inline-flex items-center gap-1 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1 text-xs font-semibold text-amber-800 transition hover:bg-amber-100 cursor-pointer"
                              >
                                <ArrowDownToLine className="h-3.5 w-3.5" />
                                一键填入下方封面卡
                              </button>
                              <button
                                type="button"
                                onClick={() => handleCopy(copyId, fullPostText)}
                                className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-semibold transition cursor-pointer ${
                                  isCopied
                                    ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                                    : "border-slate-200 bg-white text-slate-600 hover:bg-shell hover:text-ink"
                                }`}
                              >
                                {isCopied ? (
                                  <Check className="h-3.5 w-3.5" />
                                ) : (
                                  <Copy className="h-3.5 w-3.5" />
                                )}
                                {isCopied ? "已复制" : "复制完整推文"}
                              </button>
                            </div>
                          </div>

                          <p className="text-sm font-bold text-ink leading-snug">
                            {post.headline}
                          </p>
                          <p className="whitespace-pre-wrap text-xs leading-relaxed text-slate-700">
                            {post.body}
                          </p>
                        </div>

                        {normalizedTags.length > 0 && (
                          <div className="flex flex-wrap gap-1.5 border-t border-slate-100 pt-2.5">
                            {normalizedTags.map((tag, tIdx) => (
                              <span
                                key={`${tag}-${tIdx}`}
                                className="rounded-full border border-slate-200 bg-shell px-2.5 py-0.5 text-[11px] font-medium text-slate-600"
                              >
                                {tag}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="rounded-2xl border border-dashed border-slate-200 bg-shell/60 px-4 py-7 text-center text-xs text-slate-500">
            选择目标分发平台（当前：{activePlatformMeta.label}
            ），点击「一键生成平台包装方案」，自动输出书名候选、双版本简介、前 3
            章钩子升级及推文正文
          </div>
        )}
      </section>

      {/* ================================================================= */}
      {/* ROW 3: 3:4 PROMO CARD STUDIO (1080 x 1440, FULL WIDTH)            */}
      {/* ================================================================= */}
      <section
        ref={promoCardSectionRef}
        className="rounded-[20px] border border-slate-200 bg-white p-5 space-y-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-rose-50 text-rose-600">
                <ImageIcon className="h-4 w-4" />
              </span>
              <h3 className="text-base font-bold text-ink">
                3:4 推文图文封面卡工坊 · 1080×1440
              </h3>
            </div>
            <p className="mt-1 text-xs text-slate-500">
              直出小红书 / 抖音图文黄金 3:4
              高清封面卡，自动融合「资产圣经」主视觉原画与排版金句
            </p>
          </div>
          {filledFromPromoNotice && (
            <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1 text-xs font-semibold text-emerald-700">
              <CheckCircle2 className="h-3.5 w-3.5" />
              已从推文填入主推标题与金句钩子
            </span>
          )}
        </div>

        <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-[1fr_300px]">
          {/* Left Controls */}
          <div className="space-y-4 rounded-2xl border border-slate-100 bg-shell p-4">
            {/* Style Theme Pills */}
            <div className="space-y-2">
              <label className="block text-xs font-semibold uppercase tracking-[0.12em] text-slate-500">
                视觉风格主题
              </label>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                {PROMO_STYLE_OPTIONS.map((opt) => {
                  const active = promoStyle === opt.key;
                  return (
                    <button
                      key={opt.key}
                      type="button"
                      onClick={() => setPromoStyle(opt.key)}
                      className={`flex items-center gap-3 rounded-xl border p-3 text-left transition cursor-pointer ${
                        active
                          ? "border-accent bg-white ring-1 ring-accent/30 shadow-sm"
                          : "border-slate-200 bg-white/70 hover:bg-white"
                      }`}
                    >
                      <span
                        className={`h-8 w-8 shrink-0 rounded-lg border border-black/10 ${opt.swatchClass}`}
                      />
                      <div className="min-w-0">
                        <p className="text-sm font-semibold text-ink">
                          {opt.label}
                        </p>
                        <p className="line-clamp-2 text-[11px] leading-snug text-slate-500">
                          {opt.desc}
                        </p>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Custom Headline */}
            <div>
              <label
                htmlFor="promo-card-headline"
                className="mb-1.5 block text-xs font-semibold uppercase tracking-[0.12em] text-slate-500"
              >
                主推标题（可选）
              </label>
              <input
                id="promo-card-headline"
                type="text"
                className={inputCls}
                placeholder={
                  novelTitle
                    ? `留空默认使用《${novelTitle}》`
                    : "留空自动使用作品书名"
                }
                value={promoHeadline}
                onChange={(e) => setPromoHeadline(e.target.value)}
              />
            </div>

            {/* Custom Quote */}
            <div>
              <label
                htmlFor="promo-card-quote"
                className="mb-1.5 block text-xs font-semibold uppercase tracking-[0.12em] text-slate-500"
              >
                金句钩子（可选）
              </label>
              <textarea
                id="promo-card-quote"
                rows={3}
                className={inputCls}
                placeholder="输入一句高情绪钩子金句，或从上方推文卡片点击「一键填入下方封面卡」"
                value={promoQuote}
                onChange={(e) => setPromoQuote(e.target.value)}
              />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
              <button
                type="button"
                onClick={handleGeneratePromoCard}
                disabled={promoCardLoading}
                className={btnPrimary}
              >
                {promoCardLoading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <ImageIcon className="h-4 w-4" />
                )}
                {promoCardLoading
                  ? "正在渲染高清封面卡..."
                  : "生成 3:4 高清推文封面卡"}
              </button>

              <span className="text-xs text-slate-500">
                当前平台标签：{activePlatformMeta.label}
              </span>
            </div>

            {promoCardError && (
              <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>{promoCardError}</span>
              </div>
            )}
          </div>

          {/* Right Preview Frame (3:4) */}
          <div className="mx-auto w-full max-w-[300px] space-y-3">
            <div className="relative aspect-[3/4] w-full overflow-hidden rounded-2xl border border-slate-200 bg-shell shadow-sm">
              {promoCard ? (
                <img
                  src={`${API_BASE}${promoCard.url}?t=${promoCardTs}`}
                  alt={`${novelTitle || "小说"} 3:4 推文封面卡`}
                  className="h-full w-full object-cover"
                />
              ) : (
                <div
                  className={`flex h-full w-full flex-col items-center justify-between p-5 text-center ${activeStyleMeta.previewBgClass}`}
                >
                  <span className="rounded-full border border-white/20 bg-black/20 px-2.5 py-0.5 text-[11px] font-medium tracking-wider">
                    1080 × 1440 · 3:4
                  </span>
                  <div className="space-y-2 px-2">
                    <ImageIcon className="mx-auto h-8 w-8 opacity-60" />
                    <p className="text-sm font-bold leading-snug">
                      {promoHeadline.trim() || novelTitle || "推文封面卡预览"}
                    </p>
                    <p className="line-clamp-3 text-xs opacity-75">
                      {promoQuote.trim() ||
                        "点击左侧按钮渲染高清 PNG 封面卡，支持直接保存发布"}
                    </p>
                  </div>
                  <span className="text-[11px] opacity-70">
                    风格：{activeStyleMeta.label}
                  </span>
                </div>
              )}
            </div>

            {promoCard && (
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-1.5 text-xs">
                  <span className="rounded-full border border-slate-200 bg-shell px-2.5 py-0.5 font-semibold text-slate-700">
                    {promoCard.width}×{promoCard.height} ·{" "}
                    {formatBytes(promoCard.size_bytes)}
                  </span>
                  {promoCard.used_hero_still ? (
                    <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 font-semibold text-emerald-700">
                      <Sparkles className="h-3 w-3" />
                      融合资产圣经原画
                    </span>
                  ) : (
                    <span className="rounded-full border border-slate-200 bg-white px-2.5 py-0.5 font-medium text-slate-500">
                      纯色质感排版
                    </span>
                  )}
                </div>

                <a
                  href={`${API_BASE}${promoCard.url}?t=${promoCardTs}`}
                  download={promoCard.filename}
                  className={`${btnSecondary} w-full`}
                >
                  <Download className="h-4 w-4 text-accent" />
                  下载高清 PNG
                </a>
              </div>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
