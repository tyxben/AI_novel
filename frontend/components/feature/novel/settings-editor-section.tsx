"use client";

import React, { useState, useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  useNovelSettings,
  useSaveNovelSettings,
  useAnalyzeSettingImpact,
  useRewriteAffected,
} from "@/lib/hooks";
import { subscribeTaskProgress } from "@/lib/use-task-stream";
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
} from "lucide-react";
import {
  btnPrimary,
  btnSecondary,
  btnDanger,
  inputCls,
  labelCls,
  tabActive,
  tabInactive,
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

// ─── Settings Editor Section ──────────────────────────────────────────
export function SettingsEditorSection({ novelId }: { novelId: string }) {
  const qc = useQueryClient();
  const { data: settings, isLoading, isError, error } = useNovelSettings(novelId);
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
  const rewriteUnsubRef = useRef<(() => void) | null>(null);
  const mountedRef = useRef(true);
  const activeNovelIdRef = useRef(novelId);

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
    rewriteUnsubRef.current?.();
    rewriteUnsubRef.current = null;
    setImpactResult(null);
    setRewriteTaskId(null);
    setRewriteProgress(0);
    setRewriteProgressMsg("");
    setRewriteSummary(null);
    setRewriteError(null);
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

  // Load settings into state
  useEffect(() => {
    if (settings) {
      // World
      const ws = settings.world_setting ?? {};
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

      // Characters
      setCharacters(settings.characters ?? []);
      setSelectedCharIdx(0);

      // Outline
      const outline = settings.outline ?? {};
      setOutlineChapters(outline.chapters ?? []);
      setMainStoryline(outline.main_storyline ?? {});
      setSelectedChIdx(0);
    }
  }, [settings]);

  const handleSave = () => {
    // Build settings object from form state
    const newSettings: any = {
      world_setting: {
        era,
        location,
        power_system: {
          name: powerName,
          levels: powerLevels
            .filter((l) => l.name.trim())
            .map((l, i) => ({
              rank: i + 1,
              name: l.name,
              description: l.description || l.name,
              typical_abilities: l.abilities
                .split(",")
                .map((a) => a.trim())
                .filter(Boolean),
            })),
        },
        rules: rules
          .split("\n")
          .map((r) => r.trim())
          .filter(Boolean),
        terms: Object.fromEntries(
          terms.filter((t) => t.term.trim()).map((t) => [t.term.trim(), t.desc.trim()])
        ),
      },
      characters,
      outline: {
        main_storyline: mainStoryline,
        chapters: outlineChapters,
      },
    };
    saveMut.mutate(newSettings);
  };

  const handleAnalyzeImpact = () => {
    setRewriteSummary(null);
    setRewriteError(null);
    impactMut.mutate(
      {
        modified_field: "world_setting",
        new_value: {
          era,
          location,
          power_system: {
            name: powerName,
            levels: powerLevels
              .filter((l) => l.name.trim())
              .map((l, i) => ({
                rank: i + 1,
                name: l.name,
                description: l.description || l.name,
                typical_abilities: l.abilities
                  .split(",")
                  .map((a) => a.trim())
                  .filter(Boolean),
              })),
          },
          rules: rules
            .split("\n")
            .map((r) => r.trim())
            .filter(Boolean),
          terms: Object.fromEntries(
            terms.filter((t) => t.term.trim()).map((t) => [t.term.trim(), t.desc.trim()])
          ),
        },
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

  const updateChar = (field: string, value: any) => {
    setCharacters((prev) => {
      const copy = [...prev];
      copy[selectedCharIdx] = { ...copy[selectedCharIdx], [field]: value };
      return copy;
    });
  };

  const updateCharNested = (parent: string, field: string, value: any) => {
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

  const addCharacter = () => {
    const newChar = {
      character_id: `new_${Date.now()}`,
      name: `新角色${characters.length + 1}`,
      gender: "男",
      age: 20,
      occupation: "待设定",
      status: "active",
      alias: [],
      appearance: { height: "", build: "", hair: "", eyes: "", clothing_style: "", distinctive_features: [] },
      personality: { traits: [], core_belief: "", motivation: "", flaw: "", speech_style: "", catchphrases: [] },
      character_arc: { initial_state: "", final_state: "", turning_points: [] },
    };
    setCharacters([...characters, newChar]);
    setSelectedCharIdx(characters.length);
  };

  const deleteCharacter = () => {
    if (characters.length <= 1) return;
    setCharacters((prev) => prev.filter((_, i) => i !== selectedCharIdx));
    setSelectedCharIdx(Math.max(0, selectedCharIdx - 1));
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
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
          加载失败：{(error as Error)?.message}
        </div>
      </Panel>
    );
  }

  return (
    <div className="space-y-5">
      {/* Settings sub-tabs */}
      <div className="flex gap-2">
        {[
          { key: "world" as const, label: "世界观", icon: Globe },
          { key: "characters" as const, label: "角色", icon: Users },
          { key: "outline" as const, label: "大纲", icon: BookOpenText },
        ].map((tab) => (
          <button
            key={tab.key}
            onClick={() => setSettingsTab(tab.key)}
            className={settingsTab === tab.key ? tabActive : tabInactive}
          >
            <tab.icon className="mr-1 inline h-3.5 w-3.5" />
            {tab.label}
          </button>
        ))}
      </div>

      {/* World setting editor */}
      {settingsTab === "world" && (
        <Panel title="世界观编辑">
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className={labelCls}>时代</label>
                <input className={inputCls} value={era} onChange={(e) => setEra(e.target.value)} placeholder="如: 仙侠世界" />
              </div>
              <div>
                <label className={labelCls}>地点</label>
                <input className={inputCls} value={location} onChange={(e) => setLocation(e.target.value)} placeholder="如: 天元大陆" />
              </div>
            </div>

            <div>
              <label className={labelCls}>力量体系名称</label>
              <input className={inputCls} value={powerName} onChange={(e) => setPowerName(e.target.value)} placeholder="如: 灵气修炼" />
            </div>

            {/* Power levels table */}
            <div>
              <label className={labelCls}>等级体系</label>
              <div className="space-y-2">
                {powerLevels.map((level, i) => (
                  <div key={i} className="flex items-center gap-2">
                    <span className="min-w-[2rem] text-center text-xs font-mono text-slate-400">{i + 1}</span>
                    <input
                      className={inputCls + " max-w-[120px]"}
                      value={level.name}
                      onChange={(e) => {
                        const copy = [...powerLevels];
                        copy[i] = { ...copy[i], name: e.target.value };
                        setPowerLevels(copy);
                      }}
                      placeholder="等级名"
                    />
                    <input
                      className={inputCls + " max-w-[200px]"}
                      value={level.description}
                      onChange={(e) => {
                        const copy = [...powerLevels];
                        copy[i] = { ...copy[i], description: e.target.value };
                        setPowerLevels(copy);
                      }}
                      placeholder="描述"
                    />
                    <input
                      className={inputCls}
                      value={level.abilities}
                      onChange={(e) => {
                        const copy = [...powerLevels];
                        copy[i] = { ...copy[i], abilities: e.target.value };
                        setPowerLevels(copy);
                      }}
                      placeholder="能力（逗号分隔）"
                    />
                    <button
                      className="text-slate-400 hover:text-rose-500"
                      onClick={() => setPowerLevels(powerLevels.filter((_, j) => j !== i))}
                    >
                      <X className="h-4 w-4" />
                    </button>
                  </div>
                ))}
                <button
                  className="text-xs font-semibold text-accent hover:underline"
                  onClick={() => setPowerLevels([...powerLevels, { name: "", description: "", abilities: "" }])}
                >
                  <Plus className="mr-1 inline h-3 w-3" />
                  添加等级
                </button>
              </div>
            </div>

            <div>
              <label className={labelCls}>世界规则（每行一条）</label>
              <textarea
                className={inputCls + " min-h-[80px] resize-y"}
                value={rules}
                onChange={(e) => setRules(e.target.value)}
                placeholder="每行一条世界规则..."
                rows={3}
              />
            </div>

            {/* Terms dictionary */}
            <div>
              <label className={labelCls}>专有名词</label>
              <div className="space-y-2">
                {terms.map((t, i) => (
                  <div key={i} className="flex items-center gap-2">
                    <input
                      className={inputCls + " max-w-[150px]"}
                      value={t.term}
                      onChange={(e) => {
                        const copy = [...terms];
                        copy[i] = { ...copy[i], term: e.target.value };
                        setTerms(copy);
                      }}
                      placeholder="名词"
                    />
                    <input
                      className={inputCls}
                      value={t.desc}
                      onChange={(e) => {
                        const copy = [...terms];
                        copy[i] = { ...copy[i], desc: e.target.value };
                        setTerms(copy);
                      }}
                      placeholder="释义"
                    />
                    <button
                      className="text-slate-400 hover:text-rose-500"
                      onClick={() => setTerms(terms.filter((_, j) => j !== i))}
                    >
                      <X className="h-4 w-4" />
                    </button>
                  </div>
                ))}
                <button
                  className="text-xs font-semibold text-accent hover:underline"
                  onClick={() => setTerms([...terms, { term: "", desc: "" }])}
                >
                  <Plus className="mr-1 inline h-3 w-3" />
                  添加名词
                </button>
              </div>
            </div>

            {/* Action buttons */}
            <div className="flex flex-wrap gap-3 border-t border-slate-100 pt-4">
              <button className={btnPrimary} onClick={handleSave} disabled={saveMut.isPending}>
                {saveMut.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
                保存设定
              </button>
              <button className={btnSecondary} onClick={handleAnalyzeImpact} disabled={impactMut.isPending}>
                {impactMut.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <AlertTriangle className="h-4 w-4" />}
                评估影响
              </button>
              {impactResult?.affected_chapters?.length > 0 && (
                <button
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
            <div className="flex items-center gap-3">
              <select
                className={inputCls + " max-w-xs"}
                value={selectedCharIdx}
                onChange={(e) => setSelectedCharIdx(Number(e.target.value))}
              >
                {characters.map((c, i) => (
                  <option key={i} value={i}>
                    {c.name || "未命名"} ({c.gender ?? "?"}, {c.occupation ?? "?"})
                  </option>
                ))}
              </select>
              <button className={btnSecondary} onClick={addCharacter}>
                <Plus className="h-3.5 w-3.5" />
                新增
              </button>
              <button
                className={btnDanger}
                onClick={deleteCharacter}
                disabled={characters.length <= 1}
              >
                <Trash2 className="h-3.5 w-3.5" />
                删除
              </button>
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
                    <input type="number" className={inputCls} value={currentChar.age ?? 18} onChange={(e) => updateChar("age", Number(e.target.value))} />
                  </div>
                  <div>
                    <label className={labelCls}>职业</label>
                    <input className={inputCls} value={currentChar.occupation ?? ""} onChange={(e) => updateChar("occupation", e.target.value)} />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className={labelCls}>状态</label>
                    <select className={inputCls} value={currentChar.status ?? "active"} onChange={(e) => updateChar("status", e.target.value)}>
                      <option value="active">活跃</option>
                      <option value="inactive">不活跃</option>
                      <option value="deceased">死亡</option>
                    </select>
                  </div>
                  <div>
                    <label className={labelCls}>别名（逗号分隔）</label>
                    <input
                      className={inputCls}
                      value={(currentChar.alias ?? []).join(", ")}
                      onChange={(e) => updateChar("alias", e.target.value.split(",").map((a: string) => a.trim()).filter(Boolean))}
                    />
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
                      <input
                        className={inputCls}
                        value={(currentChar.appearance?.distinctive_features ?? []).join(", ")}
                        onChange={(e) =>
                          updateCharNested(
                            "appearance",
                            "distinctive_features",
                            e.target.value.split(",").map((f: string) => f.trim()).filter(Boolean)
                          )
                        }
                      />
                    </div>
                  </div>
                </div>

                {/* Personality */}
                <div>
                  <p className="mb-2 text-xs font-semibold uppercase tracking-[0.15em] text-accent">性格</p>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className={labelCls}>性格特质（逗号分隔）</label>
                      <input
                        className={inputCls}
                        value={(currentChar.personality?.traits ?? []).join(", ")}
                        onChange={(e) =>
                          updateCharNested("personality", "traits", e.target.value.split(",").map((t: string) => t.trim()).filter(Boolean))
                        }
                      />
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
                      <input
                        className={inputCls}
                        value={(currentChar.personality?.catchphrases ?? []).join(", ")}
                        onChange={(e) =>
                          updateCharNested("personality", "catchphrases", e.target.value.split(",").map((p: string) => p.trim()).filter(Boolean))
                        }
                      />
                    </div>
                  </div>
                </div>

                {/* Character Arc */}
                <div>
                  <p className="mb-2 text-xs font-semibold uppercase tracking-[0.15em] text-accent">角色弧线</p>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className={labelCls}>初始状态</label>
                      <input
                        className={inputCls}
                        value={currentChar.character_arc?.initial_state ?? ""}
                        onChange={(e) => updateCharNested("character_arc", "initial_state", e.target.value)}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>最终状态</label>
                      <input
                        className={inputCls}
                        value={currentChar.character_arc?.final_state ?? ""}
                        onChange={(e) => updateCharNested("character_arc", "final_state", e.target.value)}
                      />
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* Save button */}
            <button className={btnPrimary} onClick={handleSave} disabled={saveMut.isPending}>
              {saveMut.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              保存全部设定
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
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className={labelCls}>主角目标</label>
                  <input
                    className={inputCls}
                    value={mainStoryline.protagonist_goal ?? ""}
                    onChange={(e) => setMainStoryline({ ...mainStoryline, protagonist_goal: e.target.value })}
                  />
                </div>
                <div>
                  <label className={labelCls}>核心冲突</label>
                  <input
                    className={inputCls}
                    value={mainStoryline.core_conflict ?? ""}
                    onChange={(e) => setMainStoryline({ ...mainStoryline, core_conflict: e.target.value })}
                  />
                </div>
                <div>
                  <label className={labelCls}>赌注</label>
                  <input
                    className={inputCls}
                    value={mainStoryline.stakes ?? ""}
                    onChange={(e) => setMainStoryline({ ...mainStoryline, stakes: e.target.value })}
                  />
                </div>
                <div>
                  <label className={labelCls}>角色弧线</label>
                  <input
                    className={inputCls}
                    value={mainStoryline.character_arc ?? ""}
                    onChange={(e) => setMainStoryline({ ...mainStoryline, character_arc: e.target.value })}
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

                {outlineChapters[selectedChIdx] && (
                  <div className="space-y-3 rounded-[20px] border border-slate-100 p-4">
                    <div className="grid grid-cols-2 gap-3">
                      <div>
                        <label className={labelCls}>章节标题</label>
                        <input
                          className={inputCls}
                          value={outlineChapters[selectedChIdx]?.title ?? ""}
                          onChange={(e) => {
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
                          value={outlineChapters[selectedChIdx]?.mood ?? "蓄力"}
                          onChange={(e) => {
                            const copy = [...outlineChapters];
                            copy[selectedChIdx] = { ...copy[selectedChIdx], mood: e.target.value };
                            setOutlineChapters(copy);
                          }}
                        >
                          {["蓄力", "爆发", "过渡", "高潮", "低谷", "转折", "平稳"].map((m) => (
                            <option key={m} value={m}>{m}</option>
                          ))}
                        </select>
                      </div>
                    </div>
                    <div>
                      <label className={labelCls}>章节目标</label>
                      <input
                        className={inputCls}
                        value={outlineChapters[selectedChIdx]?.goal ?? ""}
                        onChange={(e) => {
                          const copy = [...outlineChapters];
                          copy[selectedChIdx] = { ...copy[selectedChIdx], goal: e.target.value };
                          setOutlineChapters(copy);
                        }}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>关键事件（每行一条）</label>
                      <textarea
                        className={inputCls + " min-h-[80px] resize-y"}
                        value={(outlineChapters[selectedChIdx]?.key_events ?? []).join("\n")}
                        onChange={(e) => {
                          const copy = [...outlineChapters];
                          copy[selectedChIdx] = {
                            ...copy[selectedChIdx],
                            key_events: e.target.value.split("\n").filter((l: string) => l.trim()),
                          };
                          setOutlineChapters(copy);
                        }}
                        rows={3}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>章节摘要</label>
                      <textarea
                        className={inputCls + " min-h-[60px] resize-y"}
                        value={outlineChapters[selectedChIdx]?.chapter_summary ?? ""}
                        onChange={(e) => {
                          const copy = [...outlineChapters];
                          copy[selectedChIdx] = { ...copy[selectedChIdx], chapter_summary: e.target.value };
                          setOutlineChapters(copy);
                        }}
                        rows={2}
                      />
                    </div>
                  </div>
                )}
              </>
            )}

            {/* Save button */}
            <button className={btnPrimary} onClick={handleSave} disabled={saveMut.isPending}>
              {saveMut.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              保存全部设定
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

  const severityColors: Record<string, string> = {
    high: "bg-rose-100 text-rose-700 border-rose-200",
    medium: "bg-amber-100 text-amber-700 border-amber-200",
    low: "bg-emerald-100 text-emerald-700 border-emerald-200",
  };

  return (
    <div className={`rounded-[20px] border p-4 ${severityColors[impact.severity] ?? "bg-slate-100 text-slate-700 border-slate-200"}`}>
      <p className="mb-2 text-sm font-semibold">影响评估报告</p>
      <div className="space-y-2 text-sm">
        <p>
          <span className="font-semibold">严重度: </span>
          {impact.severity ?? "未知"}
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
