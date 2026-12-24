export const btnCls =
  "inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold transition disabled:opacity-50";
export const btnPrimary = btnCls + " bg-accent text-white hover:bg-accent/90";
export const btnSecondary =
  btnCls + " border border-slate-200 bg-white text-ink hover:bg-shell";
export const btnDanger =
  btnCls + " border border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100";
export const inputCls =
  "w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm text-ink outline-none transition focus:border-accent focus:ring-1 focus:ring-accent/30";
export const labelCls =
  "mb-1.5 block text-xs font-semibold uppercase tracking-[0.15em] text-slate-500";
export const tabCls =
  "px-4 py-2 text-sm font-semibold rounded-xl transition cursor-pointer whitespace-nowrap";
export const tabActive = tabCls + " bg-accent text-white";
export const tabInactive = tabCls + " text-slate-500 hover:bg-shell hover:text-ink";

export type NovelTabKey =
  | "overview"
  | "chapters"
  | "settings"
  | "assets"
  | "editorial"
  | "publish"
  | "feedback"
  | "edit"
  | "agent"
  | "narrative";

export interface DrawerChapterTarget {
  chapterNum: number;
  title?: string;
}
