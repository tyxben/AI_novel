"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  BarChart3,
  BookOpenText,
  Clapperboard,
  FileStack,
  ListTodo,
  PanelLeftClose,
  PanelLeftOpen,
  Settings2,
  Sparkles,
  Wand2,
} from "lucide-react";
import { cn } from "@/lib/utils";

const SIDEBAR_STORAGE_KEY = "ai_novel_sidebar_collapsed";

const navItems = [
  { href: "/", label: "创作台", icon: Sparkles },
  { href: "/novel", label: "小说", icon: BookOpenText },
  { href: "/video", label: "视频", icon: Clapperboard },
  { href: "/ppt", label: "PPT", icon: FileStack },
  { href: "/tasks", label: "任务", icon: ListTodo },
  { href: "/analytics", label: "效能看板", icon: BarChart3 },
  { href: "/prompts", label: "Prompt", icon: Wand2 },
  { href: "/settings", label: "设置", icon: Settings2 },
];

function isActive(pathname: string, href: string) {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(href + "/");
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname() ?? "/";
  // Always default to expanded so SSR matches initial render and E2E tests see full nav labels
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(SIDEBAR_STORAGE_KEY);
      if (saved === "true") {
        setCollapsed(true);
      }
    } catch {
      // Ignore storage errors in restricted environments
    }
  }, []);

  const handleToggleCollapse = () => {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(SIDEBAR_STORAGE_KEY, String(next));
      } catch {
        // Ignore storage errors in restricted environments
      }
      return next;
    });
  };

  return (
    <div className="min-h-screen px-4 py-5 md:px-6">
      <div
        className={cn(
          "mx-auto grid max-w-[1440px] gap-4 transition-[grid-template-columns] duration-200",
          collapsed
            ? "lg:grid-cols-[72px_minmax(0,1fr)]"
            : "lg:grid-cols-[256px_minmax(0,1fr)]"
        )}
      >
        <aside
          className={cn(
            "flex flex-col rounded-[28px] border border-white/70 bg-white/75 p-5 shadow-panel backdrop-blur transition-all duration-200",
            collapsed && "lg:items-center lg:px-2.5 lg:py-4"
          )}
        >
          {/* Brand header & desktop collapse toggle */}
          <div className={cn("mb-7 w-full", collapsed && "lg:mb-5")}>
            <div
              className={cn(
                "flex items-center justify-between gap-2",
                collapsed && "lg:flex-col lg:gap-2.5"
              )}
            >
              <div
                className={cn(
                  "flex items-center gap-2",
                  collapsed && "lg:justify-center"
                )}
              >
                {collapsed && (
                  <div
                    className="hidden h-9 w-9 items-center justify-center rounded-2xl bg-accent/10 text-accent lg:flex"
                    title="AI 创作工坊 v4.8"
                  >
                    <Sparkles className="h-4 w-4" />
                  </div>
                )}
                <p
                  className={cn(
                    "text-xs font-semibold uppercase tracking-[0.24em] text-accent",
                    collapsed && "lg:hidden"
                  )}
                >
                  AI 创作工坊
                </p>
              </div>

              <button
                type="button"
                onClick={handleToggleCollapse}
                title={collapsed ? "展开侧边栏" : "收起侧边栏"}
                aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"}
                className="hidden h-8 w-8 shrink-0 items-center justify-center rounded-xl text-slate-400 transition hover:bg-shell hover:text-ink lg:inline-flex"
              >
                {collapsed ? (
                  <PanelLeftOpen className="h-4 w-4" />
                ) : (
                  <PanelLeftClose className="h-4 w-4" />
                )}
              </button>
            </div>

            <div className={cn(collapsed && "lg:hidden")}>
              <h1 className="mt-3 text-2xl font-semibold text-ink">
                小说、视频、PPT 一站创作
              </h1>
              <p className="mt-3 text-sm leading-6 text-slate-600">
                多 Agent 驱动的中文创作平台，统一管理所有创作项目和后台任务。
              </p>
            </div>
          </div>

          {/* Primary Navigation */}
          <nav className="w-full space-y-1.5">
            {navItems.map(({ href, label, icon: Icon }) => {
              const active = isActive(pathname, href);
              return (
                <Link
                  key={href}
                  href={href}
                  title={collapsed ? label : undefined}
                  aria-label={collapsed ? label : undefined}
                  className={cn(
                    "flex items-center gap-3 rounded-2xl px-3 py-2.5 text-sm font-medium transition",
                    collapsed && "lg:justify-center lg:px-0",
                    active
                      ? "bg-accent/10 text-accent"
                      : "text-slate-700 hover:bg-shell hover:text-ink"
                  )}
                >
                  <Icon
                    className={cn(
                      "h-4 w-4 shrink-0",
                      active ? "text-accent" : "text-slate-400"
                    )}
                  />
                  <span className={cn(collapsed && "lg:hidden")}>{label}</span>
                </Link>
              );
            })}
          </nav>

          {/* Bottom Version Card */}
          <div className={cn("mt-auto pt-8 w-full", collapsed && "lg:pt-6")}>
            {collapsed ? (
              <>
                <div
                  className="hidden items-center justify-center rounded-2xl bg-ink py-2.5 text-[11px] font-semibold text-white lg:flex"
                  title="AI 创作工坊 v4.8 · Writers' Room + d1-2B + 全链路 IP 工坊"
                >
                  v4.8
                </div>
                <div className="rounded-2xl bg-ink px-4 py-4 text-sm text-slate-200 lg:hidden">
                  <p className="font-medium text-white">AI 创作工坊 v4.8</p>
                  <p className="mt-2 leading-6 text-slate-300">
                    Writers&apos; Room 编剧室 + 本地 d1-2B 决策引擎，全链路 IP 创作与衍生工坊。
                  </p>
                </div>
              </>
            ) : (
              <div className="rounded-2xl bg-ink px-4 py-4 text-sm text-slate-200">
                <p className="font-medium text-white">AI 创作工坊 v4.8</p>
                <p className="mt-2 leading-6 text-slate-300">
                  Writers&apos; Room 编剧室 + 本地 d1-2B 决策引擎，全链路 IP 创作与衍生工坊。
                </p>
              </div>
            )}
          </div>
        </aside>

        <main className="min-w-0 rounded-[28px] border border-white/70 bg-white/80 shadow-panel backdrop-blur">
          {children}
        </main>
      </div>
    </div>
  );
}
