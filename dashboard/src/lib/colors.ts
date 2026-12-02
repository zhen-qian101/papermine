// Color scales. Every value here mirrors a CSS token in src/index.css; use the
// CSS variables in DOM/SVG (they switch with the theme) and the hex arrays only
// where a library needs literal colors (Observable Plot, sigma WebGL).
//
// - Score 0-3: ordinal ramp in the accent hue (ink density = relevance), 0 = neutral.
//   Never color alone: ScoreBadge also draws 0-3 filled bars and a text label.
// - Categorical: 15 slots validated for adjacent-pair CVD separation in both themes
//   (dataviz validator). Slots 9-15 have low contrast on light surfaces, so always
//   pair them with a text label (VariantChip does).
// - Sequential: 7 steps for heatmap cells, with a matching readable ink per step.
import { useSyncExternalStore } from "react";
import type { Score } from "../types.ts";

export type ResolvedTheme = "light" | "dark";

export const CATEGORICAL = {
  light: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647",
    "#1949c5", "#79c316", "#950681", "#1bbbf0", "#a21c10", "#a79bfe", "#49620e"],
  dark: ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263",
    "#076be3", "#72700d", "#9842c4", "#11a1b4", "#cc2631", "#6c76ff", "#05831a"],
} as const;

export const SCORE_COLORS = {
  light: ["#c3c8d1", "#a2afec", "#6478d9", "#2b3fae"],
  dark: ["#4a505c", "#3d4a8c", "#5f72cf", "#a3b3fa"],
} as const;

export const SEQUENTIAL = {
  light: ["#f3f5fd", "#dde2f8", "#bcc6f1", "#93a2e6", "#6478d9", "#3f53c0", "#26368f"],
  dark: ["#1d2130", "#232b4b", "#2c3870", "#3a4b98", "#5468c4", "#7d8fe8", "#b0bdfb"],
} as const;

export const CHROME = {
  light: { surface: "#ffffff", canvas: "#f4f5f7", ink: "#171a20", ink2: "#4f5663", ink3: "#6b7280", line: "#e3e6eb", line2: "#cbd0d8", accent: "#2f45b5" },
  dark: { surface: "#181b21", canvas: "#111318", ink: "#e9ebef", ink2: "#aab1bd", ink3: "#8a919e", line: "#2a2f38", line2: "#3c424d", accent: "#9dadf8" },
} as const;

/** CSS variable for a score (0-3); null/undefined -> neutral line color. */
export const scoreVar = (s: number | null | undefined): string =>
  s === null || s === undefined ? "var(--line-2)" : `var(--score-${Math.max(0, Math.min(3, Math.round(s))) as Score})`;

/** CSS variable for categorical slot i (0-based). Indexes past 15 wrap. */
export const categoricalVar = (i: number): string => `var(--cat-${(((i % 15) + 15) % 15) + 1})`;

/** Sequential step (0..6) for t in [0, 1]; 0 maps to the lightest non-empty step. */
export function seqStep(t: number): number {
  if (!Number.isFinite(t) || t <= 0) return 0;
  return Math.max(1, Math.min(6, Math.ceil(t * 6)));
}
export const seqVar = (t: number): string => `var(--seq-${seqStep(t)})`;
export const seqInkVar = (t: number): string => `var(--seq-ink-${seqStep(t)})`;

// ---------------------------------------------------------------- resolved theme
function readResolved(): ResolvedTheme {
  return typeof document !== "undefined" && document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
}
const themeListeners = new Set<() => void>();
let observer: MutationObserver | null = null;
function subscribeTheme(listener: () => void) {
  themeListeners.add(listener);
  if (!observer && typeof MutationObserver !== "undefined") {
    observer = new MutationObserver(() => themeListeners.forEach((l) => l()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }
  return () => {
    themeListeners.delete(listener);
    if (themeListeners.size === 0 && observer) { observer.disconnect(); observer = null; }
  };
}

/** "light" | "dark" as currently rendered (re-renders on theme change). */
export function useResolvedTheme(): ResolvedTheme {
  return useSyncExternalStore(subscribeTheme, readResolved, () => "light");
}

/** Literal palettes for the current theme, for chart/graph libraries. */
export function usePalette() {
  const theme = useResolvedTheme();
  return {
    theme,
    categorical: CATEGORICAL[theme] as readonly string[],
    score: SCORE_COLORS[theme] as readonly string[],
    sequential: SEQUENTIAL[theme] as readonly string[],
    ...CHROME[theme],
  };
}
