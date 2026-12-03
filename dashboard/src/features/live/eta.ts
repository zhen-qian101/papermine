// Time wording for live searches, and a time-left value that counts down smoothly.
// The estimate itself comes from the runner (Progress.eta_s, measured throughput at
// 1 glm slot), or from the 1-slot prior (model.ts PRIOR_BATCH_S) before it has one.
import { useState } from "react";

export interface EtaAnchor {
  value: number;
  at: number;
  /** on hold since `at`: `value` stays as it is */
  held?: boolean;
}

/**
 * Display value for an estimate: it counts down between updates and only jumps when
 * the fresh estimate drifts by more than max(1 min, 10%). Stops the "1 h 10 / 1 h 14 /
 * 1 h 09" flicker that per-batch re-estimation causes. With `counting` false (on hold:
 * nothing reads the search) the value shown when the hold began stays, without counting
 * down; when the hold ends it counts down from there.
 */
export function settleEta(anchor: EtaAnchor | null, ms: number | null, now: number, counting = true): { shown: number | null; anchor: EtaAnchor | null } {
  if (ms === null) return { shown: null, anchor: null };
  const held = !counting;
  const shown = anchor ? (anchor.held ? anchor.value : Math.max(0, anchor.value - (now - anchor.at))) : null;
  if (!anchor || shown === null || Math.abs(ms - shown) > Math.max(60_000, 0.1 * ms)) return { shown: ms, anchor: { value: ms, at: now, held } };
  // a hold begins or ends: re-anchor at the value shown now
  if (!!anchor.held !== held) return { shown, anchor: { value: shown, at: now, held } };
  return { shown, anchor };
}

export function useSettledEta(ms: number | null, now: number, counting = true): number | null {
  const [anchor, setAnchor] = useState<EtaAnchor | null>(null);
  const next = settleEta(anchor, ms, now, counting);
  if (next.anchor !== anchor) setAnchor(next.anchor);
  return next.shown;
}

/** Rough time left: "under a minute", "about 4 min", "about 1 h 10 min", "about 5 h 40 min". */
export function fmtLeft(ms: number): string {
  const min = ms / 60_000;
  if (min < 0.75) return "under a minute";
  if (min < 60) return `about ${Math.max(1, Math.round(min))} min`;
  const step = min < 120 ? 5 : 10;
  const r = Math.round(min / step) * step;
  const h = Math.floor(r / 60), m = r % 60;
  return `about ${h} h${m ? ` ${m} min` : ""}`;
}

/** Elapsed or measured time: "14 s", "6 min 12 s", "1 h 52 min". */
export function fmtElapsed(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min${s % 60 && m < 10 ? ` ${s % 60} s` : ""}`;
  return `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ""}`;
}

/** Spoken form for aria text: "about 1 hour 10 minutes". Same rounding as fmtLeft. */
export function fmtLeftSpoken(ms: number): string {
  return fmtLeft(ms)
    .replace(/(\d+) h\b/, (_, h: string) => `${h} ${h === "1" ? "hour" : "hours"}`)
    .replace(/(\d+) min\b/, (_, m: string) => `${m} ${m === "1" ? "minute" : "minutes"}`);
}

const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
/** Local wall-clock time: "16:40". Local on purpose: it is about the reader's day. */
export const fmtClock = (epochMs: number): string => clock.format(new Date(epochMs));

/** "just now", "3 min ago", "2 h ago", "4 Dec" for list timestamps. */
export function fmtAgo(iso: string | null | undefined, now: number): string {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "—";
  const s = Math.max(0, (now - t) / 1000);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min ago`;
  if (s < 86_400) return `${Math.round(s / 3600)} h ago`;
  return new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short" }).format(new Date(t));
}
