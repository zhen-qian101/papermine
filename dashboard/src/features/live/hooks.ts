// Small hooks for live searches: a 1 Hz clock, the tab-title prefix and the
// screen-reader milestone text (UX_SPEC §8, §12).
import { useEffect, useState } from "react";
import type { SearchSummary, Status } from "../../../shared/live.ts";
import { fmtInt, plural } from "../../lib/format.ts";
import { pctDone, relevantCount, summaryLabel } from "./summary.ts";

/** Current time, re-rendering every `intervalMs` while enabled. Keep it in leaf components. */
export function useNow(intervalMs = 1000, enabled = true): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!enabled) return;
    const t = window.setInterval(() => setNow(Date.now()), intervalMs);
    return () => window.clearInterval(t);
  }, [intervalMs, enabled]);
  return now;
}

// ---------------------------------------------------------------- tab title

const PREFIX_RE = /^\((?:\d{1,3}%|Paused \d{1,3}%|Queued|Keywords|Drafting|Review|Planning|Done|Stopped|Error)\)\s/;

/** "(37%)", "(Paused 37%)", "(Drafting)" ... or null when the title should be left alone. */
export function tabPrefix(s: Pick<SearchSummary, "status" | "mode" | "progress"> | null, finished: Status | null = null): string | null {
  if (s) {
    switch (s.status) {
      case "queued": return "(Queued)";
      case "keyword": return "(Keywords)";
      case "drafting": return "(Drafting)";
      case "review": return "(Review)";
      case "planning": return "(Planning)";
      case "scoring": return `(${pctDone(s.mode, s.progress)}%)`;
      case "paused": return `(Paused ${pctDone(s.mode, s.progress)}%)`;
      default: break;
    }
  }
  if (finished === "done") return "(Done)";
  if (finished === "stopped") return "(Stopped)";
  if (finished === "failed") return "(Error)";
  return null;
}

/**
 * Prefix the tab title while a search runs. Routes own <title> (React 19 hoists it), so
 * this re-applies the prefix whenever the head changes instead of owning the title.
 * The prefix only changes with the whole-number percent (about every 4 min at 1 slot).
 */
export function useTabTitlePrefix(prefix: string | null): void {
  useEffect(() => {
    const apply = () => {
      const base = document.title.replace(PREFIX_RE, "");
      const next = prefix ? `${prefix} ${base}` : base;
      if (document.title !== next) document.title = next;
    };
    apply();
    const mo = new MutationObserver(apply);
    mo.observe(document.head, { subtree: true, childList: true, characterData: true });
    return () => {
      mo.disconnect();
      const base = document.title.replace(PREFIX_RE, "");
      if (document.title !== base) document.title = base;
    };
  }, [prefix]);
}

// ---------------------------------------------------------------- screen-reader text

/**
 * The one sentence a screen reader should hear for the search's current milestone,
 * or null. Milestones: stage changes, each 10% of the batches, pause/stop/done/error.
 * Per-batch events, timers and retries are never announced.
 */
export function milestone(s: SearchSummary | null, finished: { status: Status; label: string } | null): { key: string; text: string } | null {
  if (!s) {
    if (!finished) return null;
    if (finished.status === "done") return { key: `fin-${finished.label}`, text: `Live search finished: ${finished.label}.` };
    if (finished.status === "failed") return { key: `fin-${finished.label}`, text: `Live search stopped by an error: ${finished.label}. Results so far are kept.` };
    return { key: `fin-${finished.label}`, text: `Live search stopped: ${finished.label}. Results so far are kept.` };
  }
  const label = summaryLabel(s);
  const n = relevantCount(s.progress);
  const found = `${plural(n, "relevant paper")} so far`;
  const id = s.id;
  switch (s.status) {
    case "queued": return { key: `${id}-queued`, text: `Live search queued: ${label}.` };
    case "keyword": return null;
    case "drafting": return { key: `${id}-drafting`, text: `glm is drafting the topic spec for “${s.query}”.` };
    case "review": return { key: `${id}-review`, text: `Topic spec ready to review: ${label}.` };
    case "planning": return { key: `${id}-planning`, text: "Planning the reading order." };
    case "scoring": {
      const pct = pctDone(s.mode, s.progress);
      const bucket = Math.floor(pct / 10) * 10;
      if (!s.progress || s.progress.done_batches === 0) return { key: `${id}-scoring-0`, text: `glm started reading papers for ${label}.` };
      return { key: `${id}-scoring-${bucket}`, text: `${label}: ${bucket}% read, ${found}.` };
    }
    case "paused": return { key: `${id}-paused`, text: `Paused at ${pctDone(s.mode, s.progress)}%, ${found}.` };
    case "stopped": return { key: `${id}-stopped`, text: `Search stopped. ${plural(n, "relevant paper")} kept.` };
    case "done": return { key: `${id}-done`, text: `Search finished: ${plural(n, "relevant paper")} (${fmtInt(s.progress?.relevant["3"] ?? 0)} core).` };
    case "failed": return { key: `${id}-failed`, text: `Search stopped by an error${s.error ? `: ${s.error}` : ""}. Results so far are kept.` };
  }
}

const MIN_GAP_MS = 20_000;

/**
 * Throttled text for the polite live region. Review, pause, stop, done and error speak
 * at once; progress milestones wait at least 20 s after the previous one, so a jump
 * from 0% to 60% says "60%" once instead of six times.
 */
export function useAnnouncement(m: { key: string; text: string } | null, urgent: boolean, now: number): string {
  const [spoken, setSpoken] = useState<{ key: string; text: string; at: number }>({ key: "", text: "", at: 0 });
  if (m && m.key !== spoken.key && (urgent || now - spoken.at >= MIN_GAP_MS)) setSpoken({ ...m, at: now });
  return spoken.text;
}
