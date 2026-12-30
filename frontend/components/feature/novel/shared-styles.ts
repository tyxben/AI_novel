export const btnBase =
  "inline-flex items-center gap-2 rounded-xl font-semibold transition disabled:opacity-50";
export const btnCls = btnBase + " px-4 py-2.5 text-sm";
export const btnPrimary = btnCls + " bg-accent text-white hover:bg-accent/90";
export const btnSecondary =
  btnCls + " border border-slate-200 bg-white text-ink hover:bg-shell";
export const btnDanger =
  btnCls + " border border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100";
export const btnCompactCls =
  "inline-flex items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs font-semibold transition whitespace-nowrap disabled:opacity-50";
export const btnCompactPrimary =
  btnCompactCls + " bg-accent text-white hover:bg-accent/90";
export const btnCompactSecondary =
  btnCompactCls + " border border-slate-200 bg-white text-ink hover:bg-shell";
export const inputCls =
  "w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm text-ink outline-none transition focus:border-accent focus:ring-1 focus:ring-accent/30";
export const labelCls =
  "mb-1.5 block text-xs font-semibold uppercase tracking-[0.15em] text-slate-500";
export const tabCls =
  "inline-flex items-center px-3.5 py-2 text-sm font-semibold rounded-xl transition cursor-pointer whitespace-nowrap";
export const tabActive = tabCls + " bg-accent text-white shadow-sm";
export const tabInactive = tabCls + " text-slate-600 hover:bg-shell hover:text-ink";

export const subTabCls =
  "inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold transition cursor-pointer whitespace-nowrap";
export const subTabActive =
  subTabCls + " bg-white text-accent shadow-sm ring-1 ring-slate-200/80";
export const subTabInactive =
  subTabCls + " text-slate-500 hover:bg-white/70 hover:text-ink";

export type NovelStageKey =
  | "overview"
  | "chapters"
  | "assets"
  | "editorial"
  | "publish";

export type OverviewSubTab = "overview" | "volumes";
export type ChaptersSubTab = "reader" | "live";
export type AssetsSubTab = "bible" | "settings" | "narrative" | "style";
export type EditorialSubTab = "studio" | "agent" | "feedback" | "edit";
export type PublishSubTab = "publishing" | "media";

// Kept for backward compatibility
export type NovelTabKey = NovelStageKey;

export interface StudioNavigateTarget {
  stage: NovelStageKey;
  chapterNum?: number;
  overviewSubTab?: OverviewSubTab;
  chaptersSubTab?: ChaptersSubTab;
  liveWriteChapterNum?: number;
  assetsSubTab?: AssetsSubTab;
  editorialSubTab?: EditorialSubTab;
  publishSubTab?: PublishSubTab;
}

export interface DrawerChapterTarget {
  chapterNum: number;
  title?: string;
}
