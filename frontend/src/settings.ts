/** 用户偏好：全部存在 localStorage，首帧前 applyPrefs() 一次，避免主题闪白。 */

import { useSyncExternalStore } from "react";

export type ThemeMode = "dark" | "light" | "system";
export type FontSize = "small" | "normal" | "large";
export type Permission = "readonly" | "workspace" | "full";
export type SendMode = "enter" | "mod-enter";

export interface Prefs {
  theme: ThemeMode;
  fontSize: FontSize;
  language: "zh";
  permission: Permission;
  sendMode: SendMode;
  showReasoning: boolean;
}

export const DEFAULT_PREFS: Prefs = {
  theme: "dark",
  fontSize: "normal",
  language: "zh",
  permission: "workspace",
  sendMode: "enter",
  showReasoning: true,
};

const KEY = "harness.prefs";

function load(): Prefs {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return { ...DEFAULT_PREFS };
    const parsed = JSON.parse(raw) as Partial<Prefs>;
    return { ...DEFAULT_PREFS, ...parsed };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

let current: Prefs = load();
const listeners = new Set<() => void>();

export function getPrefs(): Prefs {
  return current;
}

export function setPrefs(patch: Partial<Prefs>): void {
  current = { ...current, ...patch };
  try {
    localStorage.setItem(KEY, JSON.stringify(current));
  } catch {
    /* 隐私模式：只在本次会话生效 */
  }
  applyPrefs();
  for (const fn of listeners) fn();
}

export function resetPrefs(): void {
  setPrefs({ ...DEFAULT_PREFS });
}

export function subscribePrefs(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

export function usePrefs(): Prefs {
  return useSyncExternalStore(subscribePrefs, getPrefs, getPrefs);
}

function media(): MediaQueryList | null {
  return typeof window === "undefined" ? null : window.matchMedia("(prefers-color-scheme: light)");
}

export function resolvedTheme(mode: ThemeMode): "dark" | "light" {
  if (mode === "system") return media()?.matches ? "light" : "dark";
  return mode;
}

/** 把偏好写到 <html> 的 data-* 上，CSS 只认属性不认 JS */
export function applyPrefs(): void {
  const root = document.documentElement;
  const theme = resolvedTheme(current.theme);
  root.dataset.theme = theme;
  root.dataset.fs = current.fontSize;
  root.style.colorScheme = theme;
}

export function initPrefs(): void {
  applyPrefs();
  media()?.addEventListener("change", () => {
    if (current.theme === "system") applyPrefs();
  });
}

/** 设置页勾选的技能 id；随每次对话带给后端，不写进会话历史 */
const SKILLS_KEY = "harness.skills";

export function getEnabledSkills(): string[] {
  try {
    const raw = localStorage.getItem(SKILLS_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

export function setEnabledSkills(ids: string[]): void {
  try {
    localStorage.setItem(SKILLS_KEY, JSON.stringify([...new Set(ids)]));
  } catch {
    /* 隐私模式：只在本次生效 */
  }
}
