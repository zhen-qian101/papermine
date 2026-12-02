// Theme preference: "light" | "dark" | "system" (default), persisted in localStorage.
// The resolved theme is stamped on <html data-theme>; CSS tokens switch on it.
import { useSyncExternalStore } from "react";
import { readStorage, writeStorage } from "../lib/storage.ts";

export type ThemePref = "light" | "dark" | "system";
const KEY = "theme";
const media = typeof window !== "undefined" && window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

function readPref(): ThemePref {
  const v = readStorage(KEY);
  return v === "light" || v === "dark" ? v : "system";
}

let pref: ThemePref = readPref();
const listeners = new Set<() => void>();

function apply() {
  const dark = pref === "dark" || (pref === "system" && Boolean(media?.matches));
  const root = document.documentElement;
  root.setAttribute("data-theme", dark ? "dark" : "light");
  root.setAttribute("data-theme-pref", pref);
}

export function initTheme() {
  apply();
  media?.addEventListener("change", () => { if (pref === "system") apply(); });
  window.addEventListener("storage", (e) => {
    if (e.key === `pm:${KEY}`) { pref = readPref(); apply(); listeners.forEach((l) => l()); }
  });
}

export function setThemePref(next: ThemePref) {
  pref = next;
  writeStorage(KEY, next === "system" ? null : next);
  apply();
  listeners.forEach((l) => l());
}

export function useThemePref(): [ThemePref, (p: ThemePref) => void] {
  const value = useSyncExternalStore(
    (l) => { listeners.add(l); return () => listeners.delete(l); },
    () => pref,
    () => "system" as ThemePref,
  );
  return [value, setThemePref];
}
