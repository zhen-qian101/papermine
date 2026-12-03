// Live search: the small helpers the header indicator needs on every page (status
// words, percent read, which search to show). Kept apart from model.ts so the app's
// entry chunk does not carry the event merging and digest parsing.
import type { Mode, Progress, SearchSummary, Status } from "../../../shared/live.ts";

/** glm (or the runner) is working on the search, or will once it gets the slot. */
const RUNNING: ReadonlySet<Status> = new Set<Status>(["queued", "keyword", "drafting", "planning", "scoring"]);
const FINISHED: ReadonlySet<Status> = new Set<Status>(["done", "stopped", "failed"]);
export const isRunning = (s: Status): boolean => RUNNING.has(s);
export const isFinished = (s: Status): boolean => FINISHED.has(s);
/**
 * The hub marked the search lost: the runner has no record of it (its database was reset
 * or replaced; docs/live-search.md, lost searches). Status is failed and the results are kept, but it cannot run
 * again: the hub answers 409 to resume and start.
 */
export const isLost = (s: { status: Status; lost?: boolean | null }): boolean => s.lost === true;

export const STATUS_LABEL: Record<Status, string> = {
  queued: "Queued",
  keyword: "Keyword search",
  drafting: "Drafting spec",
  review: "Review",
  planning: "Planning",
  scoring: "Reading",
  paused: "Paused",
  stopped: "Stopped",
  done: "Done",
  failed: "Failed",
};

export const MODE_LABEL: Record<Mode, string> = { quick: "Quick search", full: "Full screening" };

// ---------------------------------------------------------------- progress

/** Batches this search means to read: the quick pass for a quick search, else every batch. */
export function targetBatches(mode: Mode, p: Progress | null): number {
  if (!p) return 0;
  if (mode === "quick" && p.quick_batches) return Math.min(p.quick_batches, p.total_batches || p.quick_batches);
  return p.total_batches;
}

/** Whole percent of the target read; floored so it never shows 100% early. */
export function pctDone(mode: Mode, p: Progress | null): number {
  const t = targetBatches(mode, p);
  if (!p || !t) return 0;
  return Math.min(100, Math.floor((100 * p.done_batches) / t));
}

export const relevantCount = (p: Progress | null): number => (p ? p.relevant["1"] + p.relevant["2"] + p.relevant["3"] : 0);

// ---------------------------------------------------------------- /state polling

/**
 * Whether a GET /state is a passive read that must not keep the runner hot
 * (X-Live-Visible: 0): every header-only poll (no /live page open), also while a search
 * runs. Nothing the header shows needs the runner to poll fast: the runner sends its
 * events as they happen, whatever its poll cadence, and commands come only from the
 * /live page (its own polls keep saying whether the tab is visible) or a mutation,
 * which makes the hub hot by itself.
 */
export function passiveStatePoll(pageOpen: boolean): boolean {
  return !pageOpen;
}

// ---------------------------------------------------------------- summaries (recent list, header)

/** The search the header is about: one glm works on first, then one waiting for review, then a paused one. */
export function primarySearch(searches: readonly SearchSummary[]): SearchSummary | null {
  return searches.find((s) => s.status === "scoring" || s.status === "planning" || s.status === "drafting" || s.status === "keyword")
    ?? searches.find((s) => s.status === "queued")
    ?? searches.find((s) => s.status === "review")
    ?? searches.find((s) => s.status === "paused")
    ?? null;
}

export const summaryLabel = (s: Pick<SearchSummary, "label" | "query">): string => s.label?.trim() || s.query;

/** The error a list line shows (cut at 80 characters); a lost search says so in a few words. */
export function summaryError(s: Pick<SearchSummary, "status" | "error" | "lost">): string | null {
  if (isLost(s)) return "The runner lost this search";
  return s.error ? s.error.slice(0, 80) : null;
}

/** The page of one search: /live?id=<id> (URL state, so it survives reloads and can be shared). */
export const liveHref = (id: string): string => `/live?id=${encodeURIComponent(id)}`;
