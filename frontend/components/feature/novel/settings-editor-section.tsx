"use client";

import React, { useState, useEffect, useRef, useCallback } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  useNovelSettings,
  useSaveNovelSettings,
  useAnalyzeSettingImpact,
  useRewriteAffected,
} from "@/lib/hooks";
import { subscribeTaskProgress } from "@/lib/use-task-stream";
import { formatSeverityLabel } from "@/lib/labels";
import { Panel } from "@/components/ui/panel";
import {
  Loader2,
  Trash2,
  BookOpenText,
  Users,
  Globe,
  Save,
  AlertTriangle,
  RefreshCw,
  Plus,
  X,
  RotateCw,
} from "lucide-react";
import {
  btnPrimary,
  btnSecondary,
  btnDanger,
  btnCompactSecondary,
  inputCls,
  labelCls,
} from "./shared-styles";

export function flattenDict(d: any, prefix = ""): Record<string, any> {
  const items: Record<string, any> = {};
  if (!d || typeof d !== "object") return items;
  for (const [k, v] of Object.entries(d)) {
    const key = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object" && !Array.isArray(v)) {
      Object.assign(items, flattenDict(v, key));
    } else {
      items[key] = v;
    }
  }
  return items;
}

export function renderChangeDetails(oldVal: any, newVal: any): React.ReactNode {
  const oldFlat = flattenDict(oldVal);
  const newFlat = flattenDict(newVal);
  const allKeys = new Set([...Object.keys(oldFlat), ...Object.keys(newFlat)]);
  const changes: React.ReactNode[] = [];

  Array.from(allKeys)
    .sort()
    .forEach((key) => {
      const ov = oldFlat[key] ?? "(无)";
      const nv = newFlat[key] ?? "(无)";
      if (String(ov) !== String(nv)) {
        changes.push(
          <p key={key} className="text-xs">
            <code className="rounded bg-slate-100 px-1">{key}</code>:{" "}
            <span className="text-rose-600 line-through">{String(ov).slice(0, 40)}</span>{" "}
            → <span className="text-emerald-700">{String(nv).slice(0, 40)}</span>
          </p>
        );
      }
    });

  return changes.length > 0 ? changes : <p className="text-xs text-slate-500">无可见变更</p>;
}

type SettingsSectionKey = "world" | "characters" | "outline";

// Strictly aligned with src/novel/models/character.py CharacterProfile.status
const CHARACTER_STATUS_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "active", label: "活跃" },
  { value: "retired", label: "退隐" },
  { value: "absent", label: "暂离" },
  { value: "deceased", label: "已故" },
];

// Strictly aligned with src/novel/models/novel.py ChapterOutline.mood
const CHAPTER_MOOD_OPTIONS: ReadonlyArray<string> = [
  "蓄力",
  "小爽",
  "大爽",
  "过渡",
  "虐心",
  "反转",
  "日常",
];

function splitCommaList(raw: string): string[] {
  return raw
    .split(/[,，]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function splitLineList(raw: string): string[] {
  return raw
    .split("\n")
    .map((item) => item.trim())
    .filter(Boolean);
}

function getCharKey(char: any, idx: number): string {
  return String(char?.character_id ?? `char-idx-${idx}`);
}

function getOutlineChapterKey(ch: any, idx: number): string {
  return String(ch?.chapter_number ?? `ch-idx-${idx}`);
}

// ─── Settings Editor Section ──────────────────────────────────────────
export function SettingsEditorSection({ novelId }: { novelId: string }) {
  const qc = useQueryClient();
  const {
    data: settings,
    isLoading,
    isError,
    error,
    refetch,
    isFetching,
  } = useNovelSettings(novelId);
  const saveMut = useSaveNovelSettings(novelId);
  const impactMut = useAnalyzeSettingImpact(novelId);
  const rewriteMut = useRewriteAffected(novelId);

  const [settingsTab, setSettingsTab] = useState<"world" | "characters" | "outline">("world");
  const [impactResult, setImpactResult] = useState<any>(null);
  const [rewriteTaskId, setRewriteTaskId] = useState<string | null>(null);
  const [rewriteProgress, setRewriteProgress] = useState<number>(0);
  const [rewriteProgressMsg, setRewriteProgressMsg] = useState<string>("");
  const [rewriteSummary, setRewriteSummary] = useState<{
    rewritten: Array<{ chapter_number: number; old_chars: number; new_chars: number }>;
    errors: string[];
  } | null>(null);
  const [rewriteError, setRewriteError] = useState<string | null>(null);
  const [dirtySections, setDirtySections] = useState<Set<SettingsSectionKey>>(
    () => new Set()
  );
  const [hasRemoteUpdate, setHasRemoteUpdate] = useState(false);
  const [confirmDeleteChar, setConfirmDeleteChar] = useState(false);
  const [rawListInputs, setRawListInputs] = useState<Record<string, string>>({});

  const isDirty = dirtySections.size > 0;

  const rewriteUnsubRef = useRef<(() => void) | null>(null);
  const mountedRef = useRef(true);
  const activeNovelIdRef = useRef(novelId);
  const hydratedNovelIdRef = useRef<string | null>(null);
  const lastHydratedJsonRef = useRef<string>("");
  const draftRevisionRef = useRef(0);
  const isDirtyRef = useRef(false);
  isDirtyRef.current = isDirty;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      rewriteUnsubRef.current?.();
      rewriteUnsubRef.current = null;
    };
  }, []);

  useEffect(() => {
    activeNovelIdRef.current = novelId;
    hydratedNovelIdRef.current = null;
    lastHydratedJsonRef.current = "";
    draftRevisionRef.current += 1;
    rewriteUnsubRef.current?.();
    rewriteUnsubRef.current = null;
    setImpactResult(null);
    setRewriteTaskId(null);
    setRewriteProgress(0);
    setRewriteProgressMsg("");
    setRewriteSummary(null);
    setRewriteError(null);
    setDirtySections(new Set());
    setHasRemoteUpdate(false);
    setConfirmDeleteChar(false);
    setRawListInputs({});
  }, [novelId]);

  // World setting state
  const [era, setEra] = useState("");
  const [location, setLocation] = useState("");
  const [powerName, setPowerName] = useState("");
  const [powerLevels, setPowerLevels] = useState<Array<{ name: string; description: string; abilities: string }>>([]);
  const [rules, setRules] = useState("");
  const [terms, setTerms] = useState<Array<{ term: string; desc: string }>>([]);

  // Character state
  const [selectedCharIdx, setSelectedCharIdx] = useState(0);
  const [characters, setCharacters] = useState<any[]>([]);

  // Outline state
  const [outlineChapters, setOutlineChapters] = useState<any[]>([]);
  const [selectedChIdx, setSelectedChIdx] = useState(0);
  const [mainStoryline, setMainStoryline] = useState<any>({});

  const hydrateFromSettings = useCallback(
    (data: any, targetNovelId: string, resetSelection = false) => {
      const ws = data.world_setting ?? {};
      setEra(ws.era ?? "");
      setLocation(ws.location ?? "");
      const ps = ws.power_system ?? {};
      setPowerName(ps.name ?? "");
      setPowerLevels(
        (ps.levels ?? []).map((l: any) => ({
          name: l.name ?? "",
          description: l.description ?? "",
          abilities: (l.typical_abilities ?? []).join(", "),
        }))
      );
      setRules((ws.rules ?? []).join("\n"));
      setTerms(
        Object.entries(ws.terms ?? {}).map(([term, desc]) => ({
          term,
          desc: String(desc),
        }))
      );

      const nextChars = data.characters ?? [];
      setCharacters(nextChars);
      setSelectedCharIdx((prev) =>
        resetSelection ? 0 : Math.min(prev, Math.max(0, nextChars.length - 1))
      );

      const outline = data.outline ?? {};
      const nextChapters = outline.chapters ?? [];
      setOutlineChapters(nextChapters);
      setMainStoryline(outline.main_storyline ?? {});
      setSelectedChIdx((prev) =>
        resetSelection ? 0 : Math.min(prev, Math.max(0, nextChapters.length - 1))
      );

      hydratedNovelIdRef.current = targetNovelId;
      try {
        lastHydratedJsonRef.current = JSON.stringify(data);
      } catch {
        lastHydratedJsonRef.current = "";
      }
      draftRevisionRef.current += 1;
      setDirtySections(new Set());
      setRawListInputs({});
      setHasRemoteUpdate(false);
      setConfirmDeleteChar(false);
    },
    []
  );

  // Hydrate form from settings ONLY when not dirty (or when novelId changes)
  useEffect(() => {
    if (!settings) return;
    let serialized = "";
    try {
      serialized = JSON.stringify(settings);
    } catch {
      serialized = "";
    }

    const novelChanged = hydratedNovelIdRef.current !== novelId;
    if (novelChanged) {
      hydrateFromSettings(settings, novelId, true);
      return;
    }

    if (serialized && serialized === lastHydratedJsonRef.current) {
      return;
    }

    if (!isDirtyRef.current) {
      hydrateFromSettings(settings, novelId, false);
    } else {
      setHasRemoteUpdate(true);
    }
  }, [settings, novelId, hydrateFromSettings]);

  const markDirty = useCallback((section: SettingsSectionKey) => {
    draftRevisionRef.current += 1;
    setDirtySections((prev) => {
      if (prev.has(section)) return prev;
      const next = new Set(prev);
      next.add(section);
      return next;
    });
  }, []);

  const buildWorldSettingPayload = useCallback(() => {
    const trimmedPowerName = powerName.trim();
    const normalizedLevels = powerLevels
      .filter((l) => l.name.trim())
      .map((l, i) => ({
        rank: i + 1,
        name: l.name.trim(),
        description: l.description.trim() || l.name.trim(),
        typical_abilities: splitCommaList(l.abilities),
      }));
    const powerSystemPayload =
      !trimmedPowerName && normalizedLevels.length === 0
        ? null
        : {
            name: trimmedPowerName || "力量体系",
            levels: normalizedLevels,
          };

    return {
      era,
      location,
      power_system: powerSystemPayload,
      rules: splitLineList(rules),
      terms: Object.fromEntries(
        terms
          .filter((t) => t.term.trim())
          .map((t) => [t.term.trim(), t.desc.trim()])
      ),
    };
  }, [era, location, powerName, powerLevels, rules, terms]);

  const buildCharactersPayload = useCallback(() => {
    return characters.map((char, idx) => {
      const key = getCharKey(char, idx);
      const aliasKey = `char:${key}:alias`;
      const featuresKey = `char:${key}:distinctive_features`;
      const traitsKey = `char:${key}:traits`;
      const catchphrasesKey = `char:${key}:catchphrases`;

      const nextAppearance = {
        ...(char.appearance ?? {}),
        ...(featuresKey in rawListInputs
          ? { distinctive_features: splitCommaList(rawListInputs[featuresKey]) }
          : {}),
      };
      const nextPersonality = {
        ...(char.personality ?? {}),
        ...(traitsKey in rawListInputs
          ? { traits: splitCommaList(rawListInputs[traitsKey]) }
          : {}),
        ...(catchphrasesKey in rawListInputs
          ? { catchphrases: splitCommaList(rawListInputs[catchphrasesKey]) }
          : {}),
      };

      // Avoid serializing an empty character_arc object that fails Pydantic min_length=1
      let nextArc = char.character_arc ?? null;
      if (nextArc && typeof nextArc === "object") {
        const initState = String(nextArc.initial_state ?? "").trim();
        const finalState = String(nextArc.final_state ?? "").trim();
        const tp = Array.isArray(nextArc.turning_points)
          ? nextArc.turning_points
          : [];
        if (!initState && !finalState && tp.length === 0) {
          nextArc = null;
        }
      }

      return {
        ...char,
        ...(aliasKey in rawListInputs
          ? { alias: splitCommaList(rawListInputs[aliasKey]) }
          : {}),
        appearance: nextAppearance,
        personality: nextPersonality,
        character_arc: nextArc,
      };
    });
  }, [characters, rawListInputs]);

  const buildOutlinePayload = useCallback(() => {
    const resolvedChapters = outlineChapters.map((ch, idx) => {
      const key = getOutlineChapterKey(ch, idx);
      const eventsKey = `outline:${key}:key_events`;
      if (eventsKey in rawListInputs) {
        return {
          ...ch,
          key_events: splitLineList(rawListInputs[eventsKey]),
        };
      }
      return ch;
    });
    return {
      main_storyline: mainStoryline,
      chapters: resolvedChapters,
    };
  }, [mainStoryline, outlineChapters, rawListInputs]);

  const handleSave = (allowRemoteOverwrite = false) => {
    if (saveMut.isPending) return;
    if (hasRemoteUpdate && !allowRemoteOverwrite) return;
    if (dirtySections.size === 0) return;

    // Partial payload: include ONLY sections touched by the user so untouched sections
    // cannot silently overwrite AI edits or background task updates.
    const partialSettings: Record<string, any> = {};
    if (dirtySections.has("world")) {
      partialSettings.world_setting = buildWorldSettingPayload();
    }
    if (dirtySections.has("characters")) {
      partialSettings.characters = buildCharactersPayload();
    }
    if (dirtySections.has("outline")) {
      partialSettings.outline = buildOutlinePayload();
    }

    const targetNovelId = novelId;
    const submittedRevision = draftRevisionRef.current;

    saveMut.mutate(partialSettings, {
      onSuccess: () => {
        if (!mountedRef.current || activeNovelIdRef.current !== targetNovelId) {
          return;
        }
        // Only clear dirty state if no newer local edits happened while save was in flight
        if (draftRevisionRef.current === submittedRevision) {
          if (partialSettings.characters) {
            setCharacters(partialSettings.characters);
          }
          if (partialSettings.outline?.chapters) {
            setOutlineChapters(partialSettings.outline.chapters);
          }
          isDirtyRef.current = false;
          setRawListInputs({});
          setDirtySections(new Set());
          setHasRemoteUpdate(false);
        }
      },
    });
  };

  const handleAnalyzeImpact = () => {
    setRewriteSummary(null);
    setRewriteError(null);
    impactMut.mutate(
      {
        modified_field: "world_setting",
        new_value: buildWorldSettingPayload(),
      },
      {
        onSuccess: (data) => setImpactResult(data),
      }
    );
  };

  const handleRewriteAffected = () => {
    if (!impactResult || rewriteMut.isPending || rewriteTaskId) return;
    const targetNovelId = novelId;
    setRewriteSummary(null);
    setRewriteError(null);
    setRewriteProgress(0);
    setRewriteProgressMsg("正在提交受影响章节重写任务...");

    rewriteMut.mutate(
      { impact: impactResult },
      {
        onSuccess: (data: any) => {
          if (!mountedRef.current || activeNovelIdRef.current !== targetNovelId) return;
          const taskId = data?.task_id ? String(data.task_id) : null;
          if (!taskId) {
            if (Array.isArray(data?.rewritten)) {
              setRewriteSummary({
                rewritten: data.rewritten,
                errors: Array.isArray(data.errors) ? data.errors : [],
              });
              qc.invalidateQueries({ queryKey: ["novel", targetNovelId] });
              qc.invalidateQueries({ queryKey: ["chapter", targetNovelId] });
            } else {
              setRewriteError("重写任务提交后未返回任务 ID");
            }
            return;
          }

          setRewriteTaskId(taskId);
          setRewriteProgress(0.05);
          setRewriteProgressMsg("受影响章节重写任务已入队，正在执行...");
          qc.invalidateQueries({ queryKey: ["tasks"] });

          rewriteUnsubRef.current?.();
          rewriteUnsubRef.current = subscribeTaskProgress(taskId, {
            onUpdate: (task) => {
              if (!mountedRef.current || activeNovelIdRef.current !== targetNovelId) return;
              if (typeof task.progress === "number" && Number.isFinite(task.progress)) {
                setRewriteProgress(Math.max(0, Math.min(1, task.progress)));
              }
              if (typeof task.progress_msg === "string" && task.progress_msg.trim()) {
                setRewriteProgressMsg(task.progress_msg);
              }
            },
            onDone: (task) => {
              if (!mountedRef.current || activeNovelIdRef.current !== targetNovelId) return;
              rewriteUnsubRef.current = null;
              setRewriteTaskId(null);
              qc.invalidateQueries({ queryKey: ["tasks"] });
              qc.invalidateQueries({ queryKey: ["novel", targetNovelId] });
              qc.invalidateQueries({ queryKey: ["chapter", targetNovelId] });

              if (task.status === "completed") {
                let parsed: any = null;
                try {
                  parsed =
                    typeof task.result === "string"
                      ? JSON.parse(task.result)
                      : task.result;
                } catch {
                  parsed = null;
                }
                setRewriteProgress(1);
                setRewriteProgressMsg("重写完成");
                setRewriteSummary({
                  rewritten: Array.isArray(parsed?.rewritten) ? parsed.rewritten : [],
                  errors: Array.isArray(parsed?.errors) ? parsed.errors : [],
                });
              } else if (task.status === "cancelled") {
                setRewriteError("重写任务已取消");
              } else {
                setRewriteError(task.error || "重写受影响章节失败");
              }
            },
            onError: (err) => {
              if (!mountedRef.current || activeNovelIdRef.current !== targetNovelId) return;
              rewriteUnsubRef.current = null;
              setRewriteTaskId(null);
              setRewriteError(err.message || "监听重写任务进度失败");
            },
          });
        },
        onError: (err: any) => {
          if (!mountedRef.current || activeNovelIdRef.current !== targetNovelId) return;
          setRewriteError(err instanceof Error ? err.message : "提交重写任务失败");
        },
      }
    );
  };

  const currentChar = characters[selectedCharIdx] ?? {};
  const currentCharKey = getCharKey(currentChar, selectedCharIdx);

  const updateChar = (field: string, value: any) => {
    markDirty("characters");
    setCharacters((prev) => {
      const copy = [...prev];
      copy[selectedCharIdx] = { ...copy[selectedCharIdx], [field]: value };
      return copy;
    });
  };

  const updateCharNested = (parent: string, field: string, value: any) => {
    markDirty("characters");
    setCharacters((prev) => {
      const copy = [...prev];
      const existing = copy[selectedCharIdx]?.[parent] ?? {};
      copy[selectedCharIdx] = {
        ...copy[selectedCharIdx],
        [parent]: { ...existing, [field]: value },
      };
      return copy;
    });
  };

  const getRawListValue = (
    key: string,
    arr: unknown,
    joiner: string
  ): string => {
    if (key in rawListInputs) return rawListInputs[key];
    return Array.isArray(arr) ? arr.join(joiner) : "";
  };

  const handleRawListChange = (
    section: SettingsSectionKey,
    key: string,
    rawValue: string
  ) => {
    markDirty(section);
    setRawListInputs((prev) => ({ ...prev, [key]: rawValue }));
  };

  const commitCharListField = (
    field: string,
    key: string,
    parser: (raw: string) => string[]
  ) => {
    if (!(key in rawListInputs)) return;
    const parsed = parser(rawListInputs[key]);
    setCharacters((prev) => {
      const copy = [...prev];
      if (!copy[selectedCharIdx]) return prev;
      copy[selectedCharIdx] = { ...copy[selectedCharIdx], [field]: parsed };
      return copy;
    });
    setRawListInputs((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  };

  const commitCharNestedListField = (
    parent: string,
    field: string,
    key: string,
    parser: (raw: string) => string[]
  ) => {
    if (!(key in rawListInputs)) return;
    const parsed = parser(rawListInputs[key]);
    setCharacters((prev) => {
      const copy = [...prev];
      if (!copy[selectedCharIdx]) return prev;
      const existing = copy[selectedCharIdx]?.[parent] ?? {};
      copy[selectedCharIdx] = {
        ...copy[selectedCharIdx],
        [parent]: { ...existing, [field]: parsed },
      };
      return copy;
    });
    setRawListInputs((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  };

  const commitRawListInput = (
    key: string,
    parser: (raw: string) => string[],
    onCommit: (parsed: string[]) => void
  ) => {
    if (!(key in rawListInputs)) return;
    const parsed = parser(rawListInputs[key]);
    onCommit(parsed);
    setRawListInputs((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  };

  const addCharacter = () => {
    const newChar = {
      character_id: `new_${Date.now()}`,
      name: `新角色${characters.length + 1}`,
      gender: "男",
      age: 20,
      occupation: "待设定",
      role: "配角",
      status: "active",
      alias: [],
      appearance: {
        height: "中等身高",
        build: "匀称",
        hair: "黑色短发",
        eyes: "深邃黑眸",
        clothing_style: "简约常服",
        distinctive_features: [],
      },
      personality: {
        traits: ["冷静", "谨慎", "重情义"],
        core_belief: "待补充核心信念",
        motivation: "待补充核心动机",
        flaw: "待补充性格缺陷",
        speech_style: "平实自然",
        catchphrases: [],
      },
      relationships: [],
      character_arc: null,
    };
    markDirty("characters");
    setCharacters([...characters, newChar]);
    setSelectedCharIdx(characters.length);
    setConfirmDeleteChar(false);
  };

  const deleteCharacter = () => {
    if (characters.length <= 1) return;
    const deletedKey = getCharKey(characters[selectedCharIdx], selectedCharIdx);
    markDirty("characters");
    setRawListInputs((prev) => {
      const prefix = `char:${deletedKey}:`;
      const next: Record<string, string> = {};
      for (const [k, v] of Object.entries(prev)) {
        if (!k.startsWith(prefix)) next[k] = v;
      }
      return next;
    });
    setCharacters((prev) => prev.filter((_, i) => i !== selectedCharIdx));
    setSelectedCharIdx(Math.max(0, selectedCharIdx - 1));
    setConfirmDeleteChar(false);
  };

  if (isLoading) {
    return (
      <Panel title="设定编辑">
        <div className="flex items-center gap-2 py-8 text-sm text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          加载设定...
        </div>
      </Panel>
    );
  }

  if (isError) {
    return (
      <Panel title="设定编辑">
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-xs text-rose-700">
          <span>加载失败：{(error as Error)?.message ?? "未知错误"}</span>
          <button
            type="button"
            onClick={() => void refetch()}
            disabled={isFetching}
            className={btnCompactSecondary}
          >
            {isFetching ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RotateCw className="h-3.5 w-3.5" />
            )}
            重试
          </button>
        </div>
      </Panel>
    );
  }

  return (
    <div className="space-y-4">
      {/* Lightweight underline sub-tabs + dirty indicator */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200">
        <div
          role="tablist"
          aria-label="设定分类"
          className="flex items-center gap-1"
        >
          {[
            { key: "world" as const, label: "世界观", icon: Globe },
            { key: "characters" as const, label: "角色", icon: Users },
            { key: "outline" as const, label: "大纲", icon: BookOpenText },
          ].map((tab) => {
            const active = settingsTab === tab.key;
            return (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setSettingsTab(tab.key)}
                className={`-mb-px inline-flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3.5 py-2 text-sm font-semibold transition cursor-pointer ${
                  active
                    ? "border-accent text-accent"
                    : "border-transparent text-slate-500 hover:border-slate-300 hover:text-ink"
                }`}
              >
                <tab.icon className="h-3.5 w-3.5" />
                {tab.label}
              </button>
            );
          })}
        </div>

        {isDirty && !hasRemoteUpdate && (
          <div className="flex items-center gap-2 pb-1.5">
            <span className="rounded-full bg-amber-50 px-2.5 py-0.5 text-[11px] font-semibold text-amber-800 ring-1 ring-amber-200">
              有未保存修改
            </span>
            <button
              type="button"
              onClick={() => settings && hydrateFromSettings(settings, novelId, false)}
              className="text-xs font-medium text-slate-500 underline-offset-2 hover:text-ink hover:underline"
            >
              重新加载最新设定
            </button>
          </div>
        )}
      </div>

      {/* Non-destructive remote update banner when background refetch happened during dirty editing */}
      {hasRemoteUpdate && isDirty && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-950"
        >
          <span className="inline-flex items-center gap-2 font-medium">
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" />
            后台设定已更新，当前有未保存修改；请先处理冲突后再保存
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={saveMut.isPending}
              onClick={() => settings && hydrateFromSettings(settings, novelId, false)}
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-amber-300 bg-white px-3 py-1.5 text-xs font-semibold text-amber-900 transition hover:bg-amber-100 disabled:opacity-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              放弃本地修改并加载最新
            </button>
            <button
              type="button"
              disabled={saveMut.isPending}
              onClick={() => handleSave(true)}
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-amber-700 disabled:opacity-50"
            >
              {saveMut.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
              确认以本地内容覆盖远程
            </button>
          </div>
        </div>
      )}

      {/* World setting editor */}
      {settingsTab === "world" && (
        <Panel title="世界观编辑">
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <div>
                <label className={labelCls}>时代</label>
                <textarea
                  rows={2}
                  className={inputCls + " resize-y leading-6"}
                  value={era}
                  onChange={(e) => {
                    markDirty("world");
                    setEra(e.target.value);
                  }}
                  placeholder="如: 仙侠世界"
                />
              </div>
              <div>
                <label className={labelCls}>地点</label>
                <textarea
                  rows={2}
                  className={inputCls + " resize-y leading-6"}
                  value={location}
                  onChange={(e) => {
                    markDirty("world");
                    setLocation(e.target.value);
                  }}
                  placeholder="如: 天元大陆"
                />
              </div>
            </div>

            <div>
              <label className={labelCls}>力量体系名称</label>
              <input
                className={inputCls}
                value={powerName}
                onChange={(e) => {
                  markDirty("world");
                  setPowerName(e.target.value);
                }}
                placeholder="如: 灵气修炼"
              />
            </div>

            {/* Power levels table */}
            <div>
              <label className={labelCls}>等级体系</label>
              <div className="space-y-2.5">
                {powerLevels.map((level, i) => (
                  <div
                    key={i}
                    className="grid grid-cols-1 gap-2 rounded-2xl border border-slate-100 bg-shell/35 p-3 md:grid-cols-[2rem_140px_minmax(0,1.2fr)_minmax(0,1fr)_auto] md:items-start"
                  >
                    <span className="pt-2 text-center font-mono text-xs text-slate-400">
                      {i + 1}
                    </span>
                    <input
                      className={inputCls}
                      value={level.name}
                      onChange={(e) => {
                        markDirty("world");
                        const copy = [...powerLevels];
                        copy[i] = { ...copy[i], name: e.target.value };
                        setPowerLevels(copy);
                      }}
                      placeholder="等级名"
                    />
                    <textarea
                      rows={2}
                      className={inputCls + " resize-y leading-6"}
                      value={level.description}
                      onChange={(e) => {
                        markDirty("world");
                        const copy = [...powerLevels];
                        copy[i] = { ...copy[i], description: e.target.value };
                        setPowerLevels(copy);
                      }}
                      placeholder="等级描述"
                    />
                    <textarea
                      rows={2}
                      className={inputCls + " resize-y leading-6"}
                      value={level.abilities}
                      onChange={(e) => {
                        markDirty("world");
                        const copy = [...powerLevels];
                        copy[i] = { ...copy[i], abilities: e.target.value };
                        setPowerLevels(copy);
                      }}
                      placeholder="典型能力（逗号分隔）"
                    />
                    <button
                      type="button"
                      aria-label={`删除第 ${i + 1} 个等级`}
                      className="mt-2 text-slate-400 hover:text-rose-500"
                      onClick={() => {
                        markDirty("world");
                        setPowerLevels(powerLevels.filter((_, j) => j !== i));
                      }}
                    >
                      <X className="h-4 w-4" />
                    </button>
                  </div>
                ))}
                <button
                  type="button"
                  className="text-xs font-semibold text-accent hover:underline"
                  onClick={() => {
                    markDirty("world");
                    setPowerLevels([
                      ...powerLevels,
                      { name: "", description: "", abilities: "" },
                    ]);
                  }}
                >
                  <Plus className="mr-1 inline h-3 w-3" />
                  添加等级
                </button>
              </div>
            </div>

            <div>
              <label className={labelCls}>世界规则（每行一条）</label>
              <textarea
                className={inputCls + " min-h-[80px] resize-y leading-6"}
                value={rules}
                onChange={(e) => {
                  markDirty("world");
                  setRules(e.target.value);
                }}
                placeholder="每行一条世界规则..."
                rows={3}
              />
            </div>

            {/* Terms dictionary */}
            <div>
              <label className={labelCls}>专有名词</label>
              <div className="space-y-2.5">
                {terms.map((t, i) => (
                  <div
                    key={i}
                    className="grid grid-cols-1 gap-2 sm:grid-cols-[160px_minmax(0,1fr)_auto] sm:items-start"
                  >
                    <input
                      className={inputCls}
                      value={t.term}
                      onChange={(e) => {
                        markDirty("world");
                        const copy = [...terms];
                        copy[i] = { ...copy[i], term: e.target.value };
                        setTerms(copy);
                      }}
                      placeholder="名词"
                    />
                    <textarea
                      rows={2}
                      className={inputCls + " resize-y leading-6"}
                      value={t.desc}
                      onChange={(e) => {
                        markDirty("world");
                        const copy = [...terms];
                        copy[i] = { ...copy[i], desc: e.target.value };
                        setTerms(copy);
                      }}
                      placeholder="释义"
                    />
                    <button
                      type="button"
                      aria-label={`删除专有名词 ${t.term || i + 1}`}
                      className="mt-2 text-slate-400 hover:text-rose-500"
                      onClick={() => {
                        markDirty("world");
                        setTerms(terms.filter((_, j) => j !== i));
                      }}
                    >
                      <X className="h-4 w-4" />
                    </button>
                  </div>
                ))}
                <button
                  type="button"
                  className="text-xs font-semibold text-accent hover:underline"
                  onClick={() => {
                    markDirty("world");
                    setTerms([...terms, { term: "", desc: "" }]);
                  }}
                >
                  <Plus className="mr-1 inline h-3 w-3" />
                  添加名词
                </button>
              </div>
            </div>

            {/* Action buttons */}
            <div className="flex flex-wrap gap-3 border-t border-slate-100 pt-4">
              <button
                type="button"
                className={btnPrimary}
                onClick={() => handleSave(false)}
                disabled={saveMut.isPending || hasRemoteUpdate || !isDirty}
                title={
                  hasRemoteUpdate
                    ? "后台设定已更新，请先在顶部冲突提示中选择加载最新或确认覆盖"
                    : undefined
                }
              >
                {saveMut.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
                保存设定
              </button>
              <button type="button" className={btnSecondary} onClick={handleAnalyzeImpact} disabled={impactMut.isPending}>
                {impactMut.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <AlertTriangle className="h-4 w-4" />}
                评估影响
              </button>
              {impactResult?.affected_chapters?.length > 0 && (
                <button
                  type="button"
                  className={btnSecondary}
                  onClick={handleRewriteAffected}
                  disabled={rewriteMut.isPending || !!rewriteTaskId}
                >
                  {rewriteMut.isPending || rewriteTaskId ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <RefreshCw className="h-4 w-4" />
                  )}
                  {rewriteTaskId
                    ? "正在重写受影响章节..."
                    : `重写受影响章节 (${impactResult.affected_chapters.length})`}
                </button>
              )}
            </div>

            {saveMut.isSuccess && (
              <p className="text-xs text-emerald-600">设定已保存（旧版本已备份）</p>
            )}
            {saveMut.isError && (
              <p className="text-xs text-rose-600">保存失败：{(saveMut.error as Error)?.message}</p>
            )}
            {impactMut.isError && (
              <p className="text-xs text-rose-600">
                影响评估失败：{(impactMut.error as Error)?.message}
              </p>
            )}

            {/* Impact analysis result */}
            {impactResult && (
              <ImpactReport impact={impactResult} />
            )}

            {rewriteTaskId && (
              <div className="space-y-2 rounded-xl border border-sky-200 bg-sky-50 p-3 text-xs text-sky-800">
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 font-medium">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    {rewriteProgressMsg || "正在重写受影响章节..."}
                  </span>
                  <span className="font-mono font-semibold">
                    {Math.round(rewriteProgress * 100)}%
                  </span>
                </div>
                <div className="h-1.5 overflow-hidden rounded-full bg-sky-100">
                  <div
                    className="h-full rounded-full bg-sky-500 transition-all duration-300"
                    style={{ width: `${Math.max(5, Math.round(rewriteProgress * 100))}%` }}
                  />
                </div>
              </div>
            )}

            {rewriteSummary && (
              <div className="space-y-1 rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
                <div>
                  已重写 {rewriteSummary.rewritten.length} 章
                  {rewriteSummary.rewritten.map((r) => (
                    <span key={r.chapter_number} className="ml-2">
                      第{r.chapter_number}章: {r.old_chars}→{r.new_chars}字
                    </span>
                  ))}
                </div>
                {rewriteSummary.errors.length > 0 && (
                  <p className="text-amber-700">
                    部分章节未重写：{rewriteSummary.errors.join("；")}
                  </p>
                )}
              </div>
            )}
            {rewriteError && (
              <p className="text-xs text-rose-600">重写失败：{rewriteError}</p>
            )}
          </div>
        </Panel>
      )}

      {/* Character editor */}
      {settingsTab === "characters" && (
        <Panel title="角色编辑">
          <div className="space-y-4">
            {/* Character selector */}
            <div className="flex flex-wrap items-center gap-3">
              <select
                className={inputCls + " max-w-xs"}
                value={selectedCharIdx}
                onChange={(e) => {
                  setSelectedCharIdx(Number(e.target.value));
                  setConfirmDeleteChar(false);
                }}
              >
                {characters.map((c, i) => (
                  <option key={i} value={i}>
                    {c.name || "未命名"} ({c.gender ?? "?"}, {c.occupation ?? "?"})
                  </option>
                ))}
              </select>
              <button type="button" className={btnSecondary} onClick={addCharacter}>
                <Plus className="h-3.5 w-3.5" />
                新增
              </button>
              {confirmDeleteChar ? (
                <div className="flex flex-wrap items-center gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs text-rose-800">
                  <span>
                    确认删除「{currentChar.name || "未命名"}」？
                  </span>
                  <button
                    type="button"
                    className="rounded-lg bg-rose-600 px-2.5 py-1 text-xs font-semibold text-white transition hover:bg-rose-700"
                    onClick={deleteCharacter}
                  >
                    确认删除
                  </button>
                  <button
                    type="button"
                    className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-600 transition hover:bg-shell"
                    onClick={() => setConfirmDeleteChar(false)}
                  >
                    取消
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  className={btnDanger}
                  onClick={() => setConfirmDeleteChar(true)}
                  disabled={characters.length <= 1}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  删除
                </button>
              )}
            </div>

            {characters.length > 0 && (
              <div className="space-y-4 rounded-[20px] border border-slate-100 p-4">
                {/* Basic info */}
                <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                  <div>
                    <label className={labelCls}>姓名</label>
                    <input className={inputCls} value={currentChar.name ?? ""} onChange={(e) => updateChar("name", e.target.value)} />
                  </div>
                  <div>
                    <label className={labelCls}>性别</label>
                    <select className={inputCls} value={currentChar.gender ?? "男"} onChange={(e) => updateChar("gender", e.target.value)}>
                      <option value="男">男</option>
                      <option value="女">女</option>
                      <option value="其他">其他</option>
                    </select>
                  </div>
                  <div>
                    <label className={labelCls}>年龄</label>
                    <input
                      type="number"
                      min={0}
                      max={1000000}
                      className={inputCls}
                      value={currentChar.age ?? 18}
                      onChange={(e) => {
                        const n = Number(e.target.value);
                        updateChar(
                          "age",
                          Number.isFinite(n)
                            ? Math.max(0, Math.min(1_000_000, Math.trunc(n)))
                            : 0
                        );
                      }}
                    />
                  </div>
                  <div>
                    <label className={labelCls}>职业</label>
                    <input className={inputCls} value={currentChar.occupation ?? ""} onChange={(e) => updateChar("occupation", e.target.value)} />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className={labelCls}>状态</label>
                    {(() => {
                      const currentStatus = String(currentChar.status ?? "active");
                      const hasUnknownStatus =
                        Boolean(currentStatus) &&
                        !CHARACTER_STATUS_OPTIONS.some(
                          (opt) => opt.value === currentStatus
                        );
                      return (
                        <select
                          className={inputCls}
                          value={currentStatus}
                          onChange={(e) => updateChar("status", e.target.value)}
                        >
                          {CHARACTER_STATUS_OPTIONS.map((opt) => (
                            <option key={opt.value} value={opt.value}>
                              {opt.label}
                            </option>
                          ))}
                          {hasUnknownStatus && (
                            <option value={currentStatus}>
                              {currentStatus}（旧值）
                            </option>
                          )}
                        </select>
                      );
                    })()}
                  </div>
                  <div>
                    <label className={labelCls}>别名（逗号分隔）</label>
                    {(() => {
                      const fieldKey = `char:${currentCharKey}:alias`;
                      return (
                        <input
                          className={inputCls}
                          value={getRawListValue(fieldKey, currentChar.alias, ", ")}
                          onChange={(e) =>
                            handleRawListChange("characters", fieldKey, e.target.value)
                          }
                          onBlur={() =>
                            commitCharListField("alias", fieldKey, splitCommaList)
                          }
                        />
                      );
                    })()}
                  </div>
                </div>

                {/* Appearance */}
                <div>
                  <p className="mb-2 text-xs font-semibold uppercase tracking-[0.15em] text-accent">外貌</p>
                  <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
                    {[
                      { key: "height", label: "身高" },
                      { key: "build", label: "体型" },
                      { key: "hair", label: "发型" },
                      { key: "eyes", label: "眼睛" },
                      { key: "clothing_style", label: "服装风格" },
                    ].map(({ key, label }) => (
                      <div key={key}>
                        <label className={labelCls}>{label}</label>
                        <input
                          className={inputCls}
                          value={currentChar.appearance?.[key] ?? ""}
                          onChange={(e) => updateCharNested("appearance", key, e.target.value)}
                        />
                      </div>
                    ))}
                    <div>
                      <label className={labelCls}>特征（逗号分隔）</label>
                      {(() => {
                        const fieldKey = `char:${currentCharKey}:distinctive_features`;
                        return (
                          <input
                            className={inputCls}
                            value={getRawListValue(
                              fieldKey,
                              currentChar.appearance?.distinctive_features,
                              ", "
                            )}
                            onChange={(e) =>
                              handleRawListChange("characters", fieldKey, e.target.value)
                            }
                            onBlur={() =>
                              commitCharNestedListField(
                                "appearance",
                                "distinctive_features",
                                fieldKey,
                                splitCommaList
                              )
                            }
                          />
                        );
                      })()}
                    </div>
                  </div>
                </div>

                {/* Personality */}
                <div>
                  <p className="mb-2 text-xs font-semibold uppercase tracking-[0.15em] text-accent">性格</p>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className={labelCls}>性格特质（逗号分隔，3–7 项）</label>
                      {(() => {
                        const fieldKey = `char:${currentCharKey}:traits`;
                        return (
                          <input
                            className={inputCls}
                            value={getRawListValue(
                              fieldKey,
                              currentChar.personality?.traits,
                              ", "
                            )}
                            onChange={(e) =>
                              handleRawListChange("characters", fieldKey, e.target.value)
                            }
                            onBlur={() =>
                              commitCharNestedListField(
                                "personality",
                                "traits",
                                fieldKey,
                                splitCommaList
                              )
                            }
                          />
                        );
                      })()}
                    </div>
                    <div>
                      <label className={labelCls}>说话风格</label>
                      <input
                        className={inputCls}
                        value={currentChar.personality?.speech_style ?? ""}
                        onChange={(e) => updateCharNested("personality", "speech_style", e.target.value)}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>核心信念</label>
                      <input
                        className={inputCls}
                        value={currentChar.personality?.core_belief ?? ""}
                        onChange={(e) => updateCharNested("personality", "core_belief", e.target.value)}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>动机</label>
                      <input
                        className={inputCls}
                        value={currentChar.personality?.motivation ?? ""}
                        onChange={(e) => updateCharNested("personality", "motivation", e.target.value)}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>缺点</label>
                      <input
                        className={inputCls}
                        value={currentChar.personality?.flaw ?? ""}
                        onChange={(e) => updateCharNested("personality", "flaw", e.target.value)}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>口头禅（逗号分隔）</label>
                      {(() => {
                        const fieldKey = `char:${currentCharKey}:catchphrases`;
                        return (
                          <input
                            className={inputCls}
                            value={getRawListValue(
                              fieldKey,
                              currentChar.personality?.catchphrases,
                              ", "
                            )}
                            onChange={(e) =>
                              handleRawListChange("characters", fieldKey, e.target.value)
                            }
                            onBlur={() =>
                              commitCharNestedListField(
                                "personality",
                                "catchphrases",
                                fieldKey,
                                splitCommaList
                              )
                            }
                          />
                        );
                      })()}
                    </div>
                  </div>
                </div>

                {/* Character Arc */}
                <div>
                  <p className="mb-2 text-xs font-semibold uppercase tracking-[0.15em] text-accent">角色弧线</p>
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    <div>
                      <label className={labelCls}>初始状态</label>
                      <textarea
                        rows={2}
                        className={inputCls + " resize-y leading-6"}
                        value={currentChar.character_arc?.initial_state ?? ""}
                        onChange={(e) => updateCharNested("character_arc", "initial_state", e.target.value)}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>最终状态</label>
                      <textarea
                        rows={2}
                        className={inputCls + " resize-y leading-6"}
                        value={currentChar.character_arc?.final_state ?? ""}
                        onChange={(e) => updateCharNested("character_arc", "final_state", e.target.value)}
                      />
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* Save button */}
            <button
              type="button"
              className={btnPrimary}
              onClick={() => handleSave(false)}
              disabled={saveMut.isPending || hasRemoteUpdate || !isDirty}
              title={
                hasRemoteUpdate
                  ? "后台设定已更新，请先在顶部冲突提示中选择加载最新或确认覆盖"
                  : undefined
              }
            >
              {saveMut.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              保存设定
            </button>
            {saveMut.isSuccess && <p className="text-xs text-emerald-600">设定已保存</p>}
            {saveMut.isError && <p className="text-xs text-rose-600">保存失败：{(saveMut.error as Error)?.message}</p>}
          </div>
        </Panel>
      )}

      {/* Outline editor */}
      {settingsTab === "outline" && (
        <Panel title="大纲编辑">
          <div className="space-y-4">
            {/* Main storyline */}
            <div className="rounded-[20px] border border-accent/20 bg-accent/5 p-4">
              <p className="mb-3 text-sm font-semibold text-accent">主线设定</p>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div>
                  <label className={labelCls}>主角目标</label>
                  <textarea
                    rows={2}
                    className={inputCls + " resize-y leading-6"}
                    value={mainStoryline.protagonist_goal ?? ""}
                    onChange={(e) => {
                      markDirty("outline");
                      setMainStoryline({ ...mainStoryline, protagonist_goal: e.target.value });
                    }}
                  />
                </div>
                <div>
                  <label className={labelCls}>核心冲突</label>
                  <textarea
                    rows={2}
                    className={inputCls + " resize-y leading-6"}
                    value={mainStoryline.core_conflict ?? ""}
                    onChange={(e) => {
                      markDirty("outline");
                      setMainStoryline({ ...mainStoryline, core_conflict: e.target.value });
                    }}
                  />
                </div>
                <div>
                  <label className={labelCls}>赌注</label>
                  <textarea
                    rows={2}
                    className={inputCls + " resize-y leading-6"}
                    value={mainStoryline.stakes ?? ""}
                    onChange={(e) => {
                      markDirty("outline");
                      setMainStoryline({ ...mainStoryline, stakes: e.target.value });
                    }}
                  />
                </div>
                <div>
                  <label className={labelCls}>角色弧线</label>
                  <textarea
                    rows={2}
                    className={inputCls + " resize-y leading-6"}
                    value={mainStoryline.character_arc ?? ""}
                    onChange={(e) => {
                      markDirty("outline");
                      setMainStoryline({ ...mainStoryline, character_arc: e.target.value });
                    }}
                  />
                </div>
              </div>
            </div>

            {/* Chapter selector */}
            {outlineChapters.length > 0 && (
              <>
                <div className="flex items-center gap-3">
                  <label className={labelCls + " mb-0"}>章节</label>
                  <select
                    className={inputCls + " max-w-xs"}
                    value={selectedChIdx}
                    onChange={(e) => setSelectedChIdx(Number(e.target.value))}
                  >
                    {outlineChapters.map((ch: any, i: number) => (
                      <option key={i} value={i}>
                        第{ch.chapter_number ?? i + 1}章: {ch.title || "无标题"}
                      </option>
                    ))}
                  </select>
                </div>

                {outlineChapters[selectedChIdx] && (() => {
                  const selectedOutlineCh = outlineChapters[selectedChIdx];
                  const selectedOutlineKey = getOutlineChapterKey(
                    selectedOutlineCh,
                    selectedChIdx
                  );
                  const currentMood = String(selectedOutlineCh?.mood ?? "蓄力");
                  const hasUnknownMood =
                    Boolean(currentMood) &&
                    !CHAPTER_MOOD_OPTIONS.includes(currentMood);
                  const keyEventsFieldKey = `outline:${selectedOutlineKey}:key_events`;

                  return (
                    <div className="space-y-3 rounded-[20px] border border-slate-100 p-4">
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                        <div>
                          <label className={labelCls}>章节标题</label>
                          <input
                            className={inputCls}
                            value={selectedOutlineCh?.title ?? ""}
                            onChange={(e) => {
                              markDirty("outline");
                              const copy = [...outlineChapters];
                              copy[selectedChIdx] = { ...copy[selectedChIdx], title: e.target.value };
                              setOutlineChapters(copy);
                            }}
                          />
                        </div>
                        <div>
                          <label className={labelCls}>基调</label>
                          <select
                            className={inputCls}
                            value={currentMood}
                            onChange={(e) => {
                              markDirty("outline");
                              const copy = [...outlineChapters];
                              copy[selectedChIdx] = { ...copy[selectedChIdx], mood: e.target.value };
                              setOutlineChapters(copy);
                            }}
                          >
                            {CHAPTER_MOOD_OPTIONS.map((m) => (
                              <option key={m} value={m}>{m}</option>
                            ))}
                            {hasUnknownMood && (
                              <option value={currentMood}>{currentMood}（旧值）</option>
                            )}
                          </select>
                        </div>
                      </div>
                      <div>
                        <label className={labelCls}>章节目标</label>
                        <textarea
                          rows={2}
                          className={inputCls + " resize-y leading-6"}
                          value={selectedOutlineCh?.goal ?? ""}
                          onChange={(e) => {
                            markDirty("outline");
                            const copy = [...outlineChapters];
                            copy[selectedChIdx] = { ...copy[selectedChIdx], goal: e.target.value };
                            setOutlineChapters(copy);
                          }}
                        />
                      </div>
                      <div>
                        <label className={labelCls}>关键事件（每行一条）</label>
                        <textarea
                          className={inputCls + " min-h-[80px] resize-y leading-6"}
                          value={getRawListValue(
                            keyEventsFieldKey,
                            selectedOutlineCh?.key_events,
                            "\n"
                          )}
                          onChange={(e) =>
                            handleRawListChange("outline", keyEventsFieldKey, e.target.value)
                          }
                          onBlur={() =>
                            commitRawListInput(keyEventsFieldKey, splitLineList, (parsed) => {
                              setOutlineChapters((prev) => {
                                const copy = [...prev];
                                if (!copy[selectedChIdx]) return prev;
                                copy[selectedChIdx] = {
                                  ...copy[selectedChIdx],
                                  key_events: parsed,
                                };
                                return copy;
                              });
                            })
                          }
                          rows={3}
                        />
                      </div>
                      <div>
                        <label className={labelCls}>章节摘要</label>
                        <textarea
                          className={inputCls + " min-h-[76px] resize-y leading-6"}
                          value={selectedOutlineCh?.chapter_summary ?? ""}
                          onChange={(e) => {
                            markDirty("outline");
                            const copy = [...outlineChapters];
                            copy[selectedChIdx] = { ...copy[selectedChIdx], chapter_summary: e.target.value };
                            setOutlineChapters(copy);
                          }}
                          rows={3}
                        />
                      </div>
                    </div>
                  );
                })()}
              </>
            )}

            {/* Save button */}
            <button
              type="button"
              className={btnPrimary}
              onClick={() => handleSave(false)}
              disabled={saveMut.isPending || hasRemoteUpdate || !isDirty}
              title={
                hasRemoteUpdate
                  ? "后台设定已更新，请先在顶部冲突提示中选择加载最新或确认覆盖"
                  : undefined
              }
            >
              {saveMut.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              保存设定
            </button>
            {saveMut.isSuccess && <p className="text-xs text-emerald-600">设定已保存</p>}
            {saveMut.isError && <p className="text-xs text-rose-600">保存失败：{(saveMut.error as Error)?.message}</p>}
          </div>
        </Panel>
      )}
    </div>
  );
}

// ─── Impact Report ────────────────────────────────────────────────────
export function ImpactReport({ impact }: { impact: any }) {
  if (!impact) return null;

  const severityKey = String(impact.severity ?? "").toLowerCase();
  const severityColors: Record<string, string> = {
    critical: "bg-rose-100 text-rose-800 border-rose-300",
    high: "bg-rose-100 text-rose-700 border-rose-200",
    medium: "bg-amber-100 text-amber-700 border-amber-200",
    low: "bg-emerald-100 text-emerald-700 border-emerald-200",
  };
  const badgeColors: Record<string, string> = {
    critical: "bg-rose-200/80 text-rose-900",
    high: "bg-rose-200/70 text-rose-800",
    medium: "bg-amber-200/70 text-amber-900",
    low: "bg-emerald-200/70 text-emerald-900",
  };

  return (
    <div className={`rounded-[20px] border p-4 ${severityColors[severityKey] ?? "bg-slate-100 text-slate-700 border-slate-200"}`}>
      <p className="mb-2 text-sm font-semibold">影响评估报告</p>
      <div className="space-y-2 text-sm">
        <p className="flex items-center gap-2">
          <span className="font-semibold">严重度:</span>
          <span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${badgeColors[severityKey] ?? "bg-slate-200 text-slate-700"}`}>
            {formatSeverityLabel(impact.severity)}
          </span>
        </p>
        {impact.summary && (
          <p>
            <span className="font-semibold">总结: </span>
            {impact.summary}
          </p>
        )}
        {impact.affected_chapters?.length > 0 ? (
          <p>
            <span className="font-semibold">受影响章节: </span>
            第{impact.affected_chapters.join("、")}章
          </p>
        ) : (
          <p>
            <span className="font-semibold">受影响章节: </span>无
          </p>
        )}
        {impact.conflicts?.length > 0 && (
          <div>
            <span className="font-semibold">具体矛盾:</span>
            <ul className="ml-4 mt-1 list-disc space-y-1">
              {impact.conflicts.map((c: any, i: number) => (
                <li key={i} className="text-xs">
                  <span className="font-medium">第{c.chapter_number}章</span>: {c.reason}
                  {c.conflict_text && (
                    <span className="ml-1 opacity-70">({c.conflict_text.slice(0, 80)})</span>
                  )}
                  {c.suggested_fix && (
                    <span className="ml-1 italic">建议: {c.suggested_fix.slice(0, 80)}</span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}
