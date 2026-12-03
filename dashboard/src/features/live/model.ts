// Live topic search: pure view model. The browser mirrors a search that runs on the
// user's own machine (`pm live serve`) through the hub's event log (docs/live-search.md
// §6): a snapshot from GET /searches/:id, then events merged in seq order. No React,
// no fetch and no import.meta here, so `node --test` can exercise it directly.
import type {
  BatchDoneEvent, BatchFailedEvent, BatchKind, BatchRetryEvent, BatchStartedEvent, ControlAction, DigestStatus, DigestStatusEvent,
  KeywordResultsEvent, LiveEvent, Mode, PaperMeta, PlanEvent, Progress, Result, ResultsPageResponse, Search, SearchResponse,
  Spec, SpecEvent, StateResponse, Status, StatusEvent, WaitingSlotEvent,
} from "../../../shared/live.ts";
import { fmtInt, plural } from "../../lib/format.ts";
import { isFinished, isLost, isRunning, pctDone, relevantCount, targetBatches } from "./summary.ts";

export * from "./summary.ts";

// ---------------------------------------------------------------- constants

/** Corpus size used for copy until the search's plan reports its own total. */
export const CORPUS_PAPERS = 57_899;
/**
 * Typical seconds per batch at 1 glm slot, think=max, before a search has its own rate.
 * glm writes out only the relevant papers, so a batch costs a few seconds plus about
 * 1–2.4 s per relevant paper: about 1–13 s in the tail, 60–200 s for a head batch with
 * 15–26 relevant papers (measured 2026-12-03 and, with the recall-first prompt, 2026-12-04).
 */
export const PRIOR_BATCH_S = 15;
/**
 * Full screening at 1 slot, think=max. Measured 2026-12-03 on a narrow topic: 865 batches
 * in about 1.6 h of glm time (median 4.9 s per batch). The recall-first prompt (2026-12-04)
 * scores adjacent work 1, so more papers are written out: mid-tail batches went from 3–8 s
 * to 9–13 s, far-tail ones are unchanged. Estimates: about 2–2.5 h narrow, 5.5–7 h broad.
 */
export const FULL_SWEEP_TEXT = "about 2–7 h";
/** Batches in a full sweep of the corpus (60 abstracts or 120 titles per batch). */
export const FULL_SWEEP_BATCHES = 865;
/** The hub accepts 1-50 papers per digest request. */
export const MAX_DIGEST_BATCH = 50;
/**
 * glm time per digest at think=max, without the PDF download. Measured 2026-12-03 in the
 * hub end-to-end test: 80, 85, 86, 90, 125 and 150 s (median ~88 s) on papers of 35k–138k
 * characters; the earlier batch run had a median of 80 s. Every digest time the page
 * shows uses this.
 */
export const DIGEST_SECONDS = "1–2.5 min";

export const KIND_TEXT: Record<BatchKind, string> = {
  mixed: "abstracts (best candidates mixed with random ones)",
  head: "abstracts (best candidates)",
  random: "abstracts picked at random (coverage sample)",
  title: "titles (no abstract)",
};

// ---------------------------------------------------------------- polling cadence (docs/live-search.md §7)

/** Events of a search glm works on, while the tab is visible (a batch takes 15-90 s). */
export const EVENTS_POLL_RUNNING_MS = 3_000;
/** The slowest event polling while the hub saves requests (`budget.saver`). */
export const EVENTS_POLL_SAVER_MS = 10_000;

/** The hub passed its soft daily request limit: poll less until 00:00 UTC. */
export const isSaving = (state: Pick<StateResponse, "budget"> | null | undefined): boolean => state?.budget?.saver === true;

/**
 * Delay before the next poll of an open search (ms), or null for "wait for a kick".
 * Running (or digests in flight): 3 s visible, 15 s hidden; review/paused: 10 s / 30 s;
 * finished: once a minute while visible. While the hub saves requests, never under 10 s.
 */
export function searchPollDelay(status: Status | null | undefined, o: { visible: boolean; pendingDigests: boolean; saver: boolean }): number | null {
  let ms: number | null;
  if (!status || isRunning(status) || o.pendingDigests) ms = o.visible ? EVENTS_POLL_RUNNING_MS : 15_000;
  else if (status === "review" || status === "paused") ms = o.visible ? 10_000 : 30_000;
  else ms = o.visible ? 60_000 : null;
  return ms !== null && o.saver ? Math.max(ms, EVENTS_POLL_SAVER_MS) : ms;
}

// ---------------------------------------------------------------- progress

export interface Range { est: number; low: number; high: number }

export interface CoverageEstimate {
  /** relevant papers among the papers read in fully random batches */
  k: number;
  n: number;
  /** relevant papers glm found so far (scores 1-3): a hard floor under every figure */
  found: number;
  /** papers glm has not read yet */
  unread: number;
  /** relevant papers the unread papers probably hold: the random batches' hit rate x unread (95% Wilson range) */
  tail: Range;
  /** found + tail: relevant papers in the corpus */
  total: Range;
  /**
   * Whole percent of the relevant papers glm has found (found / total), floored, so it
   * stays below 100 while the unread papers probably hold one more relevant paper.
   * `low` comes from the high end of the tail, `high` from its low end.
   */
  share: Range;
}

const pctFloor = (part: number, whole: number): number => (whole > 0 ? Math.min(100, Math.floor((100 * part) / whole)) : 100);

/**
 * How many relevant papers the unread part of the corpus probably still holds, from
 * the fully random batches. Only those batches are an unbiased sample, and they are
 * drawn from the papers not read before them (papermine/live/plan.py), so their hit
 * rate applies to the unread papers, never to the papers already read: the corpus
 * total is what glm found plus that tail. Unread papers are not irrelevant.
 */
export function coverageEstimate(p: Progress | null): CoverageEstimate | null {
  if (!p || p.random_read <= 0 || !p.total_papers) return null;
  const n = p.random_read, k = Math.min(p.random_relevant, n);
  const z = 1.96, phat = k / n;
  const denom = 1 + (z * z) / n;
  const centre = (phat + (z * z) / (2 * n)) / denom;
  const half = (z * Math.sqrt((phat * (1 - phat)) / n + (z * z) / (4 * n * n))) / denom;
  const found = relevantCount(p);
  const unread = Math.max(0, p.total_papers - p.read_papers);
  const tail: Range = {
    est: Math.round(phat * unread),
    low: Math.max(0, Math.floor(Math.max(0, centre - half) * unread)),
    high: Math.ceil(Math.min(1, centre + half) * unread),
  };
  return {
    k, n, found, unread, tail,
    total: { est: found + tail.est, low: found + tail.low, high: found + tail.high },
    share: {
      est: pctFloor(found, found + tail.est),
      low: pctFloor(found, found + tail.high),
      high: pctFloor(found, found + tail.low),
    },
  };
}

/** Seconds left: the runner's estimate when it has one, else the 1-slot prior. */
export function etaSeconds(mode: Mode, p: Progress | null, typicalBatchS = PRIOR_BATCH_S): number | null {
  if (!p) return null;
  if (p.eta_s !== null && Number.isFinite(p.eta_s)) return Math.max(0, p.eta_s);
  const left = targetBatches(mode, p) - p.done_batches - p.failed_batches;
  return left > 0 ? left * typicalBatchS : 0;
}

/** No progress for this long and the time left stops counting down (two typical batches, at least 90 s). */
export const stallMs = (typicalBatchS: number): number => Math.max(2 * typicalBatchS * 1000, 90_000);

/**
 * When the current hold began (local ms; null while not on hold). A stall begins `stallMs`
 * after the last progress; any other hold when it is first seen. A hold that only changes
 * its reason keeps its start, so the frozen time left does not move.
 */
export function holdSince(prev: number | null, hold: EtaHold | null, o: { now: number; progressAt: number; typicalBatchS: number }): number | null {
  if (hold === null) return null;
  if (prev !== null) return prev;
  return hold === "stalled" ? Math.min(o.now, o.progressAt + stallMs(o.typicalBatchS)) : o.now;
}

/** Why the time left is on hold instead of counting down (null: glm is reading this search). */
export type EtaHold = "offline" | "slot" | "digests" | "stalled";

/**
 * glm reads one request at a time and digests come before search batches, so the
 * time left only counts down while glm can read this search.
 */
export function etaHold(o: {
  runnerOnline: boolean; waitingSlot: boolean; digestsBusy: boolean;
  /** a batch of this search is in flight (batch_started without batch_done) */
  reading: boolean;
  sinceProgressMs: number; typicalBatchS: number;
}): EtaHold | null {
  if (!o.runnerOnline) return "offline";
  if (o.waitingSlot) return "slot";
  if (o.digestsBusy && !o.reading) return "digests";
  if (o.sinceProgressMs > stallMs(o.typicalBatchS)) return "stalled";
  return null;
}

/**
 * Milliseconds left to show while scoring. The runner's measured estimate counts down
 * between progress events, by at most `stallMs`, so a search nobody reads never reaches
 * "under a minute". On hold (`heldSince`, from holdSince) it stays at the value it had
 * counted down to when the hold began: no count-down, and no jump back up either.
 */
export function etaLeftMs(mode: Mode, p: Progress | null, o: { typicalBatchS: number; progressAt: number; now: number; heldSince: number | null }): number | null {
  const s = etaSeconds(mode, p, o.typicalBatchS);
  if (s === null || !p) return null;
  if (p.eta_s === null || p.eta_s === undefined) return s * 1000;
  const until = o.heldSince === null ? o.now : Math.min(o.now, o.heldSince);
  const since = Math.min(Math.max(0, until - o.progressAt), stallMs(o.typicalBatchS));
  return Math.max(0, s * 1000 - since);
}

/** The retry line of a batch. `attempt` is the try now starting (2 for the first retry, docs §5). */
export function retryLine(r: { attempt: number; wait_s: number; reason: string; at: number }, now: number): { reason: string; waitS: number; tryNo: number } {
  return {
    reason: r.reason || "glm did not answer",
    waitS: Math.ceil(Math.max(0, r.at + r.wait_s * 1000 - now) / 1000),
    tryNo: r.attempt,
  };
}

/**
 * "Screening time" of a finished search: from `started` (its first planning or scoring
 * status, i.e. the first batch) to `finished`, pauses included (docs §6). Null when unknown.
 */
export function screeningMs(s: Pick<Search, "started" | "finished">): number | null {
  if (!s.started || !s.finished) return null;
  const ms = Date.parse(s.finished) - Date.parse(s.started);
  return Number.isFinite(ms) && ms > 0 ? ms : null;
}
export const SCREENING_TIME_LABEL = "Screening time";
export const SCREENING_TIME_NOTE = "from the first batch to the end, pauses included";

export function median(xs: readonly number[]): number | null {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.floor(s.length / 2)];
}

// ---------------------------------------------------------------- view of one search

/** A result as the page keeps it. `digest_score` null: glm gave no usable score from the digest (digestRescore). */
export interface ResultRow extends Result {
  /** arrival order in this browser: the tie-break inside a score group */
  arrival: number;
}

export interface Activity {
  /** batch glm is reading now (from batch_started) */
  current: { batch_no: number; kind: BatchKind; wave: string; n: number; at: number } | null;
  lastDone: { batch_no: number; kind: BatchKind; n: number; seconds: number; hits: number; core: number; at: number } | null;
  retry: { batch_no: number; attempt: number; wait_s: number; reason: string; at: number } | null;
  failed: { batch_no: number; reason: string }[];
  /** the shared glm slot is busy with another papermine process */
  waitingSlot: { seconds: number; at: number } | null;
  /** last status message from the runner */
  message: string | null;
  specSeconds: number | null;
  /** seconds of the most recent batches (newest last, at most 20), for the slot meter */
  durations: number[];
}

export interface SearchView {
  search: Search;
  results: Record<string, ResultRow>;
  nextArrival: number;
  keyword: PaperMeta[];
  keywordTotal: number | null;
  plan: PlanEvent | null;
  activity: Activity;
  lastSeq: number;
  /** local time the progress last changed: the anchor of the ETA countdown */
  progressAt: number;
  /** a terminal status arrived through events: re-read the snapshot once */
  stale: boolean;
  /** per status, the seq of the last status event with it merged into this view (none since the first snapshot) */
  statusSeqs: Partial<Record<Status, number>>;
}

export interface DigestEntry {
  status: DigestStatus;
  level?: "fulltext" | "abstract";
  reason?: string;
  seconds?: number;
  /** local ms of the last change */
  at: number;
}

const EMPTY_ACTIVITY: Activity = {
  current: null, lastDone: null, retry: null, failed: [], waitingSlot: null, message: null, specSeconds: null, durations: [],
};

/** At most this many results pages in all (first page included): 100,000 results at 5,000 per page. */
export const MAX_RESULT_PAGES = 20;

/**
 * The snapshot with the further results pages (GET /searches/:id/results) merged in, by
 * paper id: a later page wins (a paper re-scored between two pages). `results_next` is
 * the last page's, so a non-null value means the merge stopped early.
 */
export function withResultPages(r: SearchResponse, pages: readonly ResultsPageResponse[]): SearchResponse {
  if (!pages.length) return r;
  const byId = new Map<string, Result>();
  for (const list of [r.results ?? [], ...pages.map((p) => p.results ?? [])]) {
    for (const x of list) if (x && x.paper && typeof x.paper.id === "string") byId.set(x.paper.id, x);
  }
  return { ...r, results: [...byId.values()], results_next: pages[pages.length - 1].results_next ?? null };
}

/** Results from a snapshot have no arrival order: use the batch they came from. */
function rowsFromSnapshot(results: readonly Result[], known: Record<string, ResultRow> | null, start: number): { rows: Record<string, ResultRow>; next: number } {
  const rows: Record<string, ResultRow> = {};
  let next = start;
  const ordered = [...results].sort((a, b) => a.batch_no - b.batch_no);
  for (const r of ordered) {
    if (!r || !r.paper || typeof r.paper.id !== "string") continue;
    const old = known?.[r.paper.id];
    rows[r.paper.id] = { ...r, arrival: old ? old.arrival : next++ };
  }
  return { rows, next };
}

export function viewFromSnapshot(r: SearchResponse, now: number): SearchView {
  const { rows, next } = rowsFromSnapshot(r.results ?? [], null, 0);
  return {
    search: r.search,
    results: rows,
    nextArrival: next,
    keyword: r.keyword ?? [],
    keywordTotal: typeof r.keyword_total === "number" ? r.keyword_total : null,
    plan: null,
    activity: EMPTY_ACTIVITY,
    lastSeq: r.last_seq ?? 0,
    progressAt: now,
    stale: false,
    statusSeqs: {},
  };
}

/** A fresh snapshot of a search already on screen: keeps arrival order and the activity lines. */
export function refreshFromSnapshot(view: SearchView, r: SearchResponse, now: number): SearchView {
  const { rows, next } = rowsFromSnapshot(r.results ?? [], view.results, view.nextArrival);
  // keep digest re-scores (or "no usable score") that arrived through events but are missing from an older snapshot
  for (const [id, old] of Object.entries(view.results)) {
    const row = rows[id];
    if (row && !hasRescore(row) && hasRescore(old)) rows[id] = { ...row, digest_score: old.digest_score, digest_why: old.digest_why };
  }
  return {
    ...view,
    search: r.search,
    results: rows,
    nextArrival: next,
    keyword: r.keyword?.length ? r.keyword : view.keyword,
    keywordTotal: typeof r.keyword_total === "number" ? r.keyword_total : view.keywordTotal,
    lastSeq: Math.max(view.lastSeq, r.last_seq ?? 0),
    progressAt: sameProgress(view.search.progress, r.search.progress) ? view.progressAt : now,
    stale: false,
  };
}

const sameProgress = (a: Progress | null, b: Progress | null): boolean =>
  a === b || (!!a && !!b && a.done_batches === b.done_batches && a.eta_s === b.eta_s && a.total_batches === b.total_batches);

const tsOf = (e: LiveEvent, now: number): number => {
  const t = Date.parse(e.ts);
  return Number.isFinite(t) ? Math.min(t, now) : now;
};

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

export interface ApplyResult {
  view: SearchView;
  /** digest status changes carried by the events (paper id -> entry) */
  digests: Record<string, DigestEntry>;
}

/**
 * Merge events (in seq order) into a view. Events at or below the view's lastSeq are
 * skipped, so replaying a page twice is harmless. Unknown event types and malformed
 * payloads are ignored: the hub stores what the runner sent.
 */
export function applyEvents(view: SearchView, events: readonly LiveEvent[], now: number): ApplyResult {
  const digests: Record<string, DigestEntry> = {};
  let v = view;
  let results: Record<string, ResultRow> | null = null; // copied on first write
  let next = view.nextArrival;
  let act: Activity = view.activity;
  let search: Search = view.search;
  const writeRows = () => (results ??= { ...view.results });

  for (const e of [...events].sort((a, b) => a.seq - b.seq)) {
    if (e.seq <= v.lastSeq) continue;
    if (e.search_id !== null && e.search_id !== view.search.id) { v = { ...v, lastSeq: e.seq }; continue; }
    const at = tsOf(e, now);
    const d = e.data;
    switch (e.type) {
      case "status": {
        if (!isObj(d) || typeof d.status !== "string") break;
        const s = d as unknown as StatusEvent;
        // lost: the runner has no record of the search (docs/live-search.md). Like the hub,
        // the search is then failed with the runner's words (or LOST_TEXT), whatever status
        // the event names.
        const lost = d.lost === true;
        const status = eventStatus(d);
        const finished = isFinished(status);
        const wasFinished = isFinished(search.status);
        // the mark goes with the error it came with, whatever the new status (as on the hub)
        const prevError = search.lost === true && !lost ? null : search.error;
        search = {
          ...search,
          status,
          error: lost ? (typeof s.error === "string" && s.error ? s.error : LOST_TEXT) : s.error ?? (status === "failed" ? prevError : null),
          finished: finished ? search.finished ?? e.ts : null,
          // the snapshot is authoritative; this only covers the moments before it is re-read
          can_continue: status === "done" ? search.mode === "quick" : status === "stopped" ? search.can_continue : false,
        };
        // A later status without the mark means the runner has the search after all (its
        // old database came back, or it restarted and reports its review and paused
        // searches); the hub drops the mark and its error too.
        if (lost) search = { ...search, lost: true };
        else if (search.lost !== undefined) { search = { ...search }; delete search.lost; }
        act = { ...act, message: s.message ?? null, waitingSlot: null, current: status === "scoring" ? act.current : null };
        // Re-read the snapshot when the search ends, waits for review, or starts again
        // after it ended (resume, retry, continue_full): the mode, error and can_continue
        // of the hub's snapshot have no event of their own.
        if (finished || status === "review" || (wasFinished && !finished)) v = { ...v, stale: true };
        v = { ...v, statusSeqs: { ...v.statusSeqs, [status]: e.seq } };
        break;
      }
      case "keyword_results": {
        if (!isObj(d) || !Array.isArray(d.papers)) break;
        const k = d as unknown as KeywordResultsEvent;
        v = { ...v, keyword: k.papers, keywordTotal: typeof k.total_matches === "number" ? k.total_matches : null };
        break;
      }
      case "spec": {
        if (!isObj(d) || !isObj(d.spec)) break;
        const s = d as unknown as SpecEvent;
        search = { ...search, spec: s.spec };
        act = { ...act, specSeconds: typeof s.seconds === "number" ? s.seconds : null, waitingSlot: null };
        break;
      }
      case "plan": {
        if (!isObj(d) || typeof d.total_batches !== "number") break;
        const p = d as unknown as PlanEvent;
        v = { ...v, plan: p };
        if (!search.progress) {
          search = {
            ...search,
            progress: {
              total_batches: p.total_batches, done_batches: 0, failed_batches: 0, total_papers: p.total_papers, read_papers: 0,
              quick_batches: search.mode === "quick" ? p.quick_batches : null, relevant: { "1": 0, "2": 0, "3": 0 },
              eta_s: null, rate_batches_per_min: null, random_read: 0, random_relevant: 0,
            },
          };
        }
        break;
      }
      case "batch_started": {
        if (!isObj(d) || typeof d.batch_no !== "number") break;
        const b = d as unknown as BatchStartedEvent;
        act = { ...act, current: { batch_no: b.batch_no, kind: b.kind, wave: String(b.wave ?? ""), n: b.n, at }, waitingSlot: null };
        if (act.retry && act.retry.batch_no !== b.batch_no) act = { ...act, retry: null };
        break;
      }
      case "batch_done": {
        if (!isObj(d) || typeof d.batch_no !== "number") break;
        const b = d as unknown as BatchDoneEvent;
        const got = Array.isArray(b.results) ? b.results : [];
        for (const r of got) {
          if (!r || !r.paper || typeof r.paper.id !== "string") continue;
          const rows = writeRows();
          const old = rows[r.paper.id];
          const re = hasRescore(r) ? r : old ?? r;
          rows[r.paper.id] = old
            ? { ...old, ...r, arrival: old.arrival, digest_score: re.digest_score, digest_why: re.digest_why }
            : { ...r, arrival: next++ };
        }
        const seconds = typeof b.seconds === "number" ? b.seconds : 0;
        act = {
          ...act,
          current: act.current?.batch_no === b.batch_no ? null : act.current,
          retry: act.retry?.batch_no === b.batch_no ? null : act.retry,
          failed: act.failed.filter((f) => f.batch_no !== b.batch_no),
          waitingSlot: null,
          lastDone: { batch_no: b.batch_no, kind: b.kind, n: b.n, seconds, hits: got.length, core: got.filter((r) => r.score === 3).length, at },
          durations: seconds > 0 && b.kind !== "title" ? [...act.durations, seconds].slice(-20) : act.durations,
        };
        break;
      }
      case "batch_retry": {
        if (!isObj(d) || typeof d.batch_no !== "number") break;
        const b = d as unknown as BatchRetryEvent;
        act = { ...act, retry: { batch_no: b.batch_no, attempt: b.attempt, wait_s: b.wait_s, reason: String(b.reason ?? ""), at } };
        break;
      }
      case "batch_failed": {
        if (!isObj(d) || typeof d.batch_no !== "number") break;
        const b = d as unknown as BatchFailedEvent;
        act = {
          ...act,
          current: act.current?.batch_no === b.batch_no ? null : act.current,
          retry: act.retry?.batch_no === b.batch_no ? null : act.retry,
          failed: [...act.failed.filter((f) => f.batch_no !== b.batch_no), { batch_no: b.batch_no, reason: String(b.reason ?? "") }],
        };
        break;
      }
      case "progress": {
        if (!isObj(d) || typeof d.done_batches !== "number") break;
        search = { ...search, progress: d as unknown as Progress };
        v = { ...v, progressAt: now };
        break;
      }
      case "digest_status": {
        if (!isObj(d) || typeof d.paper_id !== "string") break;
        const s = d as unknown as DigestStatusEvent;
        digests[s.paper_id] = { status: s.status, level: s.level, reason: s.reason, seconds: s.seconds, at: now };
        break;
      }
      case "rescored": {
        // score 0-3, or null: glm gave no usable score from the digest (`why` says so)
        if (!isObj(d) || typeof d.paper_id !== "string") break;
        const score = d.score === null ? null : d.score === 0 || d.score === 1 || d.score === 2 || d.score === 3 ? d.score : undefined;
        if (score === undefined) break;
        const rows = writeRows();
        const old = rows[d.paper_id];
        if (old) rows[d.paper_id] = { ...old, digest_score: score, digest_why: typeof d.why === "string" ? d.why : "" };
        break;
      }
      case "waiting_slot": {
        if (!isObj(d)) break;
        const s = d as unknown as WaitingSlotEvent;
        act = { ...act, waitingSlot: { seconds: typeof s.seconds === "number" ? s.seconds : 0, at } };
        break;
      }
      default:
        break;
    }
    v = { ...v, lastSeq: e.seq };
  }
  return { view: { ...v, search, results: results ?? v.results, nextArrival: next, activity: act }, digests };
}

/** Rank: glm's score, highest first; inside a score, the order papers arrived in. */
export const byRank = (a: ResultRow, b: ResultRow): number => b.score - a.score || a.arrival - b.arrival;

export function rankedRows(view: SearchView): ResultRow[] {
  return Object.values(view.results).sort(byRank);
}

// ---------------------------------------------------------------- the re-score from the digest

type Rescore = Pick<Result, "digest_score" | "digest_why">;

/** The row has a re-score from the digest, or glm's "no usable score" (score null with a why). */
const hasRescore = (r: Rescore): boolean => r.digest_score !== undefined || r.digest_why !== undefined;

export const NO_DIGEST_SCORE_TEXT = "glm gave no usable score from the digest";

export type DigestRescore =
  | { kind: "none" }
  | { kind: "scored"; score: 0 | 1 | 2 | 3; why: string }
  /**
   * glm read the digest but gave no usable score, even after one extra try. `text` is
   * NO_DIGEST_SCORE_TEXT, or the whole why when the why begins with it (the runner's
   * "… (2 tries); the second try failed: …"), so it is said once; `why` is then "".
   */
  | { kind: "unscored"; text: string; why: string };

/** What the page says about a row's re-score from the digest ("Not re-scored yet" for none). */
export function digestRescore(r: Rescore): DigestRescore {
  const why = typeof r.digest_why === "string" ? r.digest_why.trim() : "";
  if (typeof r.digest_score === "number") return { kind: "scored", score: r.digest_score, why };
  if (r.digest_score === null || why) {
    const said = why.replace(/[.\s]+$/, "");
    if (said.toLowerCase().startsWith(NO_DIGEST_SCORE_TEXT)) {
      return { kind: "unscored", text: NO_DIGEST_SCORE_TEXT + said.slice(NO_DIGEST_SCORE_TEXT.length), why: "" };
    }
    return { kind: "unscored", text: NO_DIGEST_SCORE_TEXT, why };
  }
  return { kind: "none" };
}

/**
 * What the re-score cell says before there is a re-score. A lost search never gets one:
 * the hub queues its digests without the search (docs/live-search.md, lost searches).
 */
export function noRescoreText(lost: boolean): string {
  return lost
    ? "No re-score. The runner lost this search, so it does not re-score papers here."
    : "Not re-scored yet. It follows a digest made inside this search.";
}

// ---------------------------------------------------------------- controls the user sent

/** A control the user sent, until the runner answers it with a status event (settleRequest). */
export interface ControlRequest {
  action: ControlAction | "start";
  /** local ms it was sent */
  at: number;
  /** status the view showed when it was sent */
  from: Status;
  /** the view's lastSeq when it was sent: a later status event is the runner's answer */
  seq: number;
}

/** A request is dropped after this long, but only while the runner is online. */
export const REQUEST_TIMEOUT_MS = 120_000;

export const REQUESTED_TEXT: Record<ControlRequest["action"], string> = {
  pause: "Pause requested", resume: "Resume requested", stop: "Stop requested", continue_full: "Full screening requested", start: "Start requested",
};

/**
 * How often the runner polls the hub, so how soon it gets a control (worker core.ts): every
 * 1.5 s while a visible /live page watched it in the last 2 minutes (POLL_HOT_MS); else
 * every 5 s while it works on a search (POLL_BUSY_MS) and 15 s when idle (POLL_COLD_MS).
 * While the hub saves requests it is always 15 s. A control sent in the first seconds after
 * opening the page waits for the runner's next poll at the slower rate.
 */
export const RUNNER_BUSY_POLL_S = 5;
export const RUNNER_SLOW_POLL_S = 15;

/** How soon the runner gets a control sent from this page. `saver`: the hub saves requests (budget.saver). */
export function controlDelayText(saver = false): string {
  if (saver) return `The hub is saving requests today, so the runner gets it within ${RUNNER_SLOW_POLL_S} s.`;
  return `The runner gets it in a few seconds while this page is open, within about ${RUNNER_BUSY_POLL_S} s while it is working on a search, and up to ${RUNNER_SLOW_POLL_S} s when it is idle.`;
}

/** The note under a control the runner has not answered yet. */
export function requestedNoteText(action: ControlRequest["action"], runnerOnline: boolean, saver = false): string {
  const what = `${REQUESTED_TEXT[action] ?? "Request sent"}.`;
  if (!runnerOnline) return `${what} The runner is offline: the request waits in the hub until it starts again.`;
  const gets = controlDelayText(saver);
  if (action === "pause" || action === "stop") {
    return `${what} ${gets} A batch already being read for this search finishes first: usually under a minute, about 3 min for a batch with many relevant papers. If the runner is only waiting for glm, it stops waiting at once.`;
  }
  return `${what} ${gets} A batch or digest already being read finishes first; then glm starts on it.`;
}

// ---------------------------------------------------------------- a search the runner lost (docs/live-search.md, lost searches)

/**
 * The runner's words for a search it has no record of (its database was reset or replaced):
 * papermine/live/runner.py sends them as the error of its `{status: "failed", lost: true}` event.
 */
export const LOST_TEXT = "The runner on your computer has no record of this search (its database was reset or replaced). Results so far are kept; start a new search to read the rest.";

/** The error a lost search shows: the runner's words, or LOST_TEXT when the hub has none. */
export const lostErrorText = (s: Pick<Search, "error">): string => s.error?.trim() || LOST_TEXT;

/** The status a status event leaves the search in: failed when it marks the search lost (as the hub stores it). */
const eventStatus = (d: Record<string, unknown>): Status => (d.lost === true ? "failed" : (d.status as Status));

/** What a failed or lost search keeps: "60 relevant papers from 40 batches are kept." */
export function keptText(p: Progress | null): string {
  const batches = p?.done_batches ?? 0;
  if (!batches) return "No batches were read, so there are no results.";
  const n = relevantCount(p);
  const from = plural(batches, "batch", "batches");
  if (!n) return `No relevant paper in ${from}.`;
  return `${plural(n, "relevant paper")} from ${from} ${n === 1 ? "is" : "are"} kept.`;
}

export type ControlIcon = "pause" | "play" | "stop" | "retry";
export interface ControlButton { action: ControlAction; label: string; icon: ControlIcon; primary: boolean; title?: string }

/**
 * The control buttons of a search, by status. A lost search has none (no Retry or Resume:
 * the runner cannot continue it); the page offers Search again and Delete instead.
 */
export function controlButtons(s: Pick<Search, "status" | "can_continue"> & { lost?: boolean | null }): ControlButton[] {
  if (isLost(s)) return [];
  const stop = (title?: string): ControlButton => ({ action: "stop", label: "Stop", icon: "stop", primary: false, title });
  switch (s.status) {
    case "queued": case "keyword": case "drafting": case "planning":
      return [stop("Stop this search; whatever it found is kept")];
    case "scoring":
      return [{ action: "pause", label: "Pause", icon: "pause", primary: false, title: "glm finishes the batch it is reading, then waits" }, stop("Stop and keep the results so far")];
    case "paused":
      return [{ action: "resume", label: "Resume", icon: "play", primary: true }, stop()];
    case "stopped":
      return [{ action: "resume", label: "Resume", icon: "play", primary: false, title: "Continue reading from the first unread batch" }];
    case "failed":
      return [{ action: "resume", label: "Retry", icon: "retry", primary: true, title: "Resume at the first unfinished batch" }];
    case "done":
      return s.can_continue
        ? [{ action: "continue_full", label: "Continue to full screening", icon: "play", primary: true, title: "Read the rest of the corpus in the same order; no paper is read twice" }]
        : [];
    case "review":
      return []; // the spec editor owns Start
  }
}

/** Longest query the hub accepts (and the search form takes). */
export const MAX_QUERY_CHARS = 500;

/** "Search again": the search form, filled in with the same words and mode (a new search). */
export function searchAgainHref(s: Pick<Search, "query" | "mode">): string {
  return `/live?${new URLSearchParams({ q: s.query, mode: s.mode })}`;
}

/** What /live?q=<words>&mode=<quick|full> fills the search form with (searchAgainHref); null without words. */
export function searchAgainFrom(params: URLSearchParams): { query: string; mode: Mode } | null {
  const query = (params.get("q") ?? "").trim().slice(0, MAX_QUERY_CHARS);
  if (!query) return null;
  return { query, mode: params.get("mode") === "full" ? "full" : "quick" };
}

/**
 * The view with the status events of this search in (after, upTo] noted in statusSeqs.
 * A snapshot re-read folds every event up to its last_seq into the view; when the runner
 * answered a control before the re-read, its status event is among them (store.ts looks
 * them up).
 */
export function withStatusSeqs(view: SearchView, events: readonly LiveEvent[], after: number, upTo: number): SearchView {
  let seqs = view.statusSeqs;
  for (const e of events) {
    if (e.type !== "status" || e.search_id !== view.search.id || e.seq <= after || e.seq > upTo) continue;
    const st = isObj(e.data) && typeof e.data.status === "string" ? eventStatus(e.data) : null;
    if (st && e.seq > (seqs[st] ?? 0)) seqs = { ...seqs, [st]: e.seq };
  }
  return seqs === view.statusSeqs ? view : { ...view, statusSeqs: seqs };
}

/**
 * Whether a status the runner sent answers this request. A pause or stop is answered
 * only by its outcome, or by the search ending: a step the search took before the runner
 * got the request (queued -> planning -> scoring, maybe sent just before the click) is no
 * answer. Any status answers a resume, a continue or a start: the states they are sent
 * from have no status event until the runner acts.
 */
export function answersRequest(action: ControlRequest["action"], status: Status): boolean {
  if (action === "pause") return status === "paused" || isFinished(status);
  if (action === "stop") return isFinished(status);
  // A resume (or continue/start) is never answered by paused or stopped: such an event
  // is the runner's late answer to an earlier Pause/Stop, not to this request.
  return status !== "paused" && status !== "stopped";
}

/** The runner answered this request: a status event after it that answersRequest. */
export function requestAnswered(req: ControlRequest, view: SearchView): boolean {
  return Object.entries(view.statusSeqs).some(([st, seq]) => (seq ?? 0) > req.seq && answersRequest(req.action, st as Status));
}

/**
 * The request still waiting for the runner, or null. The hub's snapshot shows the
 * control's effect at once (optimistic status), so the status moving is no answer:
 * the runner's own status event is (requestAnswered). While the runner is offline the
 * request really waits in the hub, so it never expires then.
 */
export function settleRequest(req: ControlRequest | null, view: SearchView, o: { runnerOnline: boolean; now: number }): ControlRequest | null {
  if (!req) return null;
  if (requestAnswered(req, view)) return null;
  if (o.runnerOnline && o.now - req.at > REQUEST_TIMEOUT_MS) return null;
  return req;
}

/** What to tell the user when the hub refused a control (409/404 come with the hub's reason). */
export function controlErrorText(e: unknown): string {
  const msg = e instanceof Error && e.message ? e.message : "The request failed.";
  const kind = (e as { kind?: unknown } | null)?.kind;
  if (kind === "conflict") return `The hub did not accept this: ${msg} The page now shows the search as the hub has it.`;
  if (kind === "not-found") return `${msg} It was deleted, or the hub dropped it.`;
  return msg;
}

// ---------------------------------------------------------------- stage stepper

export type StepState = "todo" | "queued" | "active" | "waiting" | "done" | "paused" | "error";
export interface Step { key: string; label: string; state: StepState; note: string }

/** Step of a queued search: work done so far tells where it stands (a new search, an approved spec, a resumed sweep). */
function queuedAt(view: SearchView): string {
  const { search, plan, keyword, keywordTotal } = view;
  const p = search.progress;
  if (plan || (p && (p.total_batches > 0 || p.done_batches > 0))) return "read";
  if (search.spec) return "plan";
  if (keywordTotal !== null || keyword.length) return "spec";
  return "keyword";
}

/** The stage stepper of one search: each stage done, current (in its state), or not started. */
export function stageSteps(view: SearchView): Step[] {
  const { search, activity, plan, keyword, keywordTotal } = view;
  const s = search.status;
  const p = search.progress;
  const keys = search.mode === "full" ? ["keyword", "spec", "review", "plan", "read"] : ["keyword", "spec", "plan", "read"];
  // index of the current stage for each status
  const at: Record<Status, string> = {
    queued: queuedAt(view), keyword: "keyword", drafting: "spec", review: "review", planning: "plan", scoring: "read",
    paused: "read", stopped: "read", done: "read", failed: p?.done_batches ? "read" : search.spec ? "plan" : "spec",
  };
  const cur = keys.indexOf(at[s]);
  const pct = pctDone(search.mode, p);
  const notes: Record<string, string> = {
    keyword: keywordTotal !== null ? plural(keywordTotal, "match", "matches") : keyword.length ? `${fmtInt(keyword.length)} shown` : "",
    spec: activity.specSeconds ? `${Math.round(activity.specSeconds)} s` : s === "drafting" ? "usually ~25 s" : "",
    review: s === "review" ? "Waiting for you" : cur > keys.indexOf("review") ? "Approved" : "",
    plan: plan ? plural(plan.total_batches, "batch", "batches") : p?.total_batches ? plural(p.total_batches, "batch", "batches") : "",
    read: s === "scoring" ? `${pct}%` : s === "paused" ? `Paused · ${pct}%` : s === "stopped" ? `Stopped · ${pct}%` : s === "done" ? plural(p?.read_papers ?? 0, "paper")
      : s === "failed" && at[s] === "read" ? `Error · ${pct}%` : s === "queued" && at[s] === "read" ? `Queued · ${pct}%` : "",
  };
  const labels: Record<string, string> = {
    keyword: "Keyword matches", spec: "Topic spec", review: "Review", plan: "Reading order", read: search.mode === "quick" ? "glm reads the best candidates" : "glm reads every paper",
  };
  return keys.map((key, i) => {
    let state: StepState = i < cur ? "done" : i > cur ? "todo" : "active";
    if (i === cur) {
      if (s === "queued") state = "queued";
      else if (s === "review") state = "waiting";
      else if (s === "paused") state = "paused";
      else if (s === "failed") state = "error";
      else if (s === "done" || s === "stopped") state = "done";
    }
    return { key, label: labels[key], state, note: notes[key] };
  });
}

// ---------------------------------------------------------------- keyword matches

/**
 * What glm has read, as far as this browser can tell: "none" before the first batch is
 * done, "all" once every batch is, else "some". Under "some" the client does not know
 * which papers were read: only papers glm scored 1-3 are known to be read.
 */
export type ReadState = "none" | "some" | "all";

export function readState(p: Progress | null): ReadState {
  if (!p || p.done_batches <= 0) return "none";
  if (p.total_batches > 0 && p.done_batches >= p.total_batches && p.read_papers >= p.total_papers) return "all";
  return "some";
}

/** Title and screen-reader text of a keyword match's score glyph. Unread papers are never called irrelevant. */
export function keywordRowNote(state: ReadState, row: Pick<ResultRow, "score"> | null | undefined): string {
  if (row) return `glm read it and scored it ${row.score} of 3`;
  if (state === "none") return "Not read by glm yet";
  if (state === "all") return "glm read it: not relevant (score 0)";
  return "No glm score so far: not read yet, or read and scored 0";
}

// ---------------------------------------------------------------- spec editing (draft vs. the hub's copy)

/**
 * The editor's draft after the spec on the hub changed (a save re-read, the runner's
 * normalised copy, an edit from another tab): take the new spec when the draft had no
 * unsaved edits against the previous one, else keep the user's edits. `saved` is the
 * copy the editor sent with its last Save (in flight or done): a draft unchanged since
 * then has no unsaved edits either, so the hub's (or the runner's normalised) version of
 * it replaces the draft even when the first re-read after Save already brings the latter.
 */
export function specDraftOnUpdate(draft: Spec, prev: Spec, next: Spec, saved: Spec | null = null): Spec {
  const d = cleanSpec(draft);
  return sameSpec(d, cleanSpec(prev)) || (saved !== null && sameSpec(d, cleanSpec(saved))) ? next : draft;
}

// ---------------------------------------------------------------- spec editing

/** Clean a spec from the editor: trims text, drops empty list items, renumbers variants V0.. in order. */
export function cleanSpec(spec: Spec): Spec {
  const t = (s: unknown) => (typeof s === "string" ? s.trim() : "");
  const list = (xs: unknown) => (Array.isArray(xs) ? xs.map(t).filter(Boolean) : []);
  return {
    ...spec,
    label: t(spec.label),
    rewritten_query: t(spec.rewritten_query),
    description: t(spec.description),
    core_definition: t(spec.core_definition),
    guard: t(spec.guard),
    interpretation_notes: list(spec.interpretation_notes),
    variants: (spec.variants ?? [])
      .map((v) => ({ id: t(v.id), label: t(v.label), inclusion: t(v.inclusion), exclusion: t(v.exclusion) }))
      .filter((v) => v.label || v.inclusion)
      .map((v, i) => ({ ...v, id: `V${i}` })),
    rubric: { "3": t(spec.rubric?.["3"]), "2": t(spec.rubric?.["2"]), "1": t(spec.rubric?.["1"]), "0": t(spec.rubric?.["0"]) },
    near_misses: list(spec.near_misses),
    keywords: list(spec.keywords),
  };
}

/** Problems that block starting a search with this spec (empty = fine). */
export function specProblems(spec: Spec): string[] {
  const out: string[] = [];
  if (!spec.label.trim()) out.push("The label is empty.");
  if (!spec.variants.some((v) => v.label.trim() || v.inclusion.trim())) out.push("Add at least one variant.");
  if (!spec.rubric["3"].trim() || !spec.rubric["1"].trim()) out.push("Describe at least scores 3 and 1 in the rubric.");
  return out;
}

export const sameSpec = (a: Spec | null, b: Spec | null): boolean => JSON.stringify(a) === JSON.stringify(b);

/** Variant id ("V3", "v3", 3) -> "V3", so results and spec agree. */
export function variantId(raw: unknown): string {
  const s = String(raw ?? "").trim();
  const m = /^v?(\d+)$/i.exec(s);
  return m ? `V${Number(m[1])}` : s;
}

// ---------------------------------------------------------------- digests (open-ended JSON)

export type EvidenceCheck = "exact" | "approx" | "missing";

export interface DigestAspect {
  key: string;
  label: string;
  text: string;
  /** Short labelled fields (task: domain, input, output, setting). */
  facts: [string, string][];
  items: string[];
  /** Secondary titled lists (methodology steps and models; limitations by source). */
  lists: { title: string; items: string[] }[];
  /** Results as a table (setting, metric, value, best baseline, outcome, source). */
  table: { head: string[]; rows: string[][] } | null;
  evidence: string | null;
  check: EvidenceCheck | null;
}

export interface DigestReference { title: string; year: number | null; note: string }

export interface ParsedDigest {
  tldr: string;
  paperType: string;
  areas: string[];
  aspects: DigestAspect[];
  references: DigestReference[];
  level: "fulltext" | "abstract" | null;
  coverage: string[];
  model: string | null;
  created: string | null;
}

/** The eight topic-neutral aspects, in reading order, with the key spellings a digest may use. */
export const DIGEST_ASPECTS: { key: string; label: string; aliases: string[] }[] = [
  { key: "task", label: "Task", aliases: ["task", "problem"] },
  { key: "contribution", label: "Contribution and novelty", aliases: ["contribution", "contribution_novelty", "novelty", "contributions"] },
  { key: "datasets", label: "Datasets", aliases: ["datasets", "data", "dataset"] },
  { key: "methodology", label: "Methodology", aliases: ["methodology", "method", "methods", "approach"] },
  { key: "baselines", label: "Baselines", aliases: ["baselines", "baseline", "compared_against"] },
  { key: "metrics", label: "Metrics", aliases: ["metrics", "evaluation_metrics", "metric"] },
  { key: "results", label: "Results", aliases: ["results", "findings", "main_results"] },
  { key: "limitations", label: "Limitations", aliases: ["limitations", "limitation", "weaknesses"] },
];

const str = (v: unknown): string => (typeof v === "string" ? v.trim() : typeof v === "number" ? String(v) : "");

function itemText(v: unknown): string {
  if (typeof v === "string" || typeof v === "number") return String(v).trim();
  if (!isObj(v)) return "";
  const name = str(v.name) || str(v.title) || str(v.label) || str(v.statement) || str(v.metric) || str(v.text);
  const extra = str(v.role) || str(v.value) || str(v.note) || str(v.notes) || str(v.detail) || str(v.definition);
  return name && extra && extra !== name ? `${name} (${extra})` : name || extra;
}

const human = (s: string) => s.replace(/_/g, " ");
const joinParts = (parts: string[], sep = " · ") => parts.filter(Boolean).join(sep);

/** One list entry of a v3 aspect, by aspect (falls back to the generic text). */
function v3Item(aspect: string, v: unknown): string {
  if (!isObj(v)) return itemText(v);
  switch (aspect) {
    case "contribution":
      return str(v.type) ? `${str(v.statement) || itemText(v)} [${human(str(v.type))}]` : itemText(v);
    case "datasets": {
      const tags = joinParts([str(v.role) && `${human(str(v.role))} data`, str(v.usage) && human(str(v.usage)), str(v.size), str(v.domain)], ", ");
      return joinParts([str(v.name), tags, str(v.notes)], " — ") || itemText(v);
    }
    case "baselines":
      return joinParts([str(v.name) + (str(v.kind) ? ` (${human(str(v.kind))})` : ""), str(v.note)], " — ") || itemText(v);
    case "metrics":
      return joinParts([str(v.name), str(v.definition)], " — ") || itemText(v);
    case "models":
      return joinParts([str(v.name), str(v.role)], " — ") || itemText(v);
    default:
      return itemText(v);
  }
}

const listOf = (v: unknown, aspect: string): string[] => (Array.isArray(v) ? v.map((x) => v3Item(aspect, x)).filter(Boolean) : []);

const OUTCOME_TEXT: Record<string, string> = { win: "better", loss: "worse", tie: "tie", na: "" };

function resultsTable(list: unknown): DigestAspect["table"] {
  if (!Array.isArray(list) || !list.some(isObj)) return null;
  const rows = list.filter(isObj).map((r) => [
    str(r.setting),
    str(r.metric),
    str(r.value),
    joinParts([str(r.best_baseline), str(r.baseline_value) && `(${str(r.baseline_value)})`], " "),
    OUTCOME_TEXT[str(r.outcome)] ?? str(r.outcome),
    str(r.source),
  ]);
  return { head: ["Setting", "Metric", "Value", "Best baseline", "vs. baseline", "Source"], rows };
}

export function normCheck(v: unknown): EvidenceCheck | null {
  if (v === true) return "exact";
  if (v === false) return "missing";
  if (isObj(v)) return normCheck(v.check ?? v.result ?? v.status ?? v.match);
  const s = str(v).toLowerCase();
  if (!s) return null;
  if (s.startsWith("exact") || s === "verbatim" || s === "ok" || s === "found") return "exact";
  if (s.startsWith("approx") || s === "fuzzy" || s === "partial" || s === "near") return "approx";
  if (s.startsWith("miss") || s === "not_found" || s === "none" || s === "failed" || s === "absent") return "missing";
  return null;
}

function lookup(obj: Record<string, unknown> | null, aliases: readonly string[]): unknown {
  if (!obj) return undefined;
  for (const a of aliases) if (obj[a] !== undefined && obj[a] !== null) return obj[a];
  return undefined;
}

/** Render-ready view of a digest. Unknown keys are ignored; missing aspects come back empty. */
export function parseDigest(digest: unknown, meta: unknown, fallbackLevel?: "fulltext" | "abstract" | null): ParsedDigest {
  const d = isObj(digest) ? digest : {};
  const m = isObj(meta) ? meta : {};
  const nested = isObj(d.aspects) ? d.aspects : null;
  // evidence checks may sit beside the digest (meta.evidence_checks / meta.checks) instead of in each aspect
  const checks = (isObj(m.evidence_checks) && m.evidence_checks) || (isObj(m.checks) && m.checks) || (isObj(m.quote_checks) && m.quote_checks)
    || (isObj(d.evidence_checks) && d.evidence_checks) || null;
  const evidenceMap = isObj(d.evidence) ? d.evidence : null;

  const aspects: DigestAspect[] = DIGEST_ASPECTS.map(({ key, label, aliases }) => {
    const raw = lookup(nested, aliases) ?? lookup(d, aliases);
    let text = "", items: string[] = [], evidence: string | null = null, check: EvidenceCheck | null = null;
    const facts: [string, string][] = [];
    const lists: { title: string; items: string[] }[] = [];
    let table: DigestAspect["table"] = null;
    if (typeof raw === "string") text = raw.trim();
    else if (Array.isArray(raw)) items = raw.map(itemText).filter(Boolean);
    else if (isObj(raw)) {
      // v3 prose fields: summary (task, results), novelty (contribution), overview (methodology), protocol (metrics)
      text = str(raw.summary) || str(raw.overview) || str(raw.novelty) || str(raw.protocol) || str(raw.text) || str(raw.value)
        || str(raw.content) || str(raw.description) || str(raw.answer);
      if (key === "contribution" && str(raw.novelty) && text !== str(raw.novelty)) facts.push(["Novelty", str(raw.novelty)]);
      if (key === "metrics" && str(raw.protocol) && text !== str(raw.protocol)) facts.push(["Protocol", str(raw.protocol)]);
      if (key === "task") {
        for (const [k, lab] of [["domain", "Domain"], ["input", "Input"], ["output", "Output"], ["setting", "Setting"]] as const) {
          if (str(raw[k])) facts.push([lab, str(raw[k])]);
        }
      }
      if (key === "results") table = resultsTable(raw.items);
      const list = key === "results" && table ? undefined
        : raw.items ?? raw.list ?? raw.names ?? raw.values ?? (Array.isArray(raw.datasets) ? raw.datasets : undefined);
      if (Array.isArray(list)) items = listOf(list, key);
      if (key === "methodology") {
        const steps = listOf(raw.steps, "steps"), models = listOf(raw.models, "models");
        if (steps.length) lists.push({ title: "Steps", items: steps });
        if (models.length) lists.push({ title: "Models", items: models });
      }
      if (key === "limitations") {
        const stated = listOf(raw.author_stated, "limitations"), evident = listOf(raw.evident, "limitations");
        if (stated.length) lists.push({ title: "Stated by the authors", items: stated });
        if (evident.length) lists.push({ title: "Evident from the paper (glm's reading)", items: evident });
      }
      const ev = raw.evidence ?? raw.quote ?? raw.evidence_quote;
      if (isObj(ev)) {
        evidence = str(ev.quote) || str(ev.text) || null;
        check = normCheck(ev.check ?? ev.result ?? ev.match);
      } else evidence = str(ev) || null;
      check = check ?? normCheck(raw.check ?? raw.evidence_check ?? raw.quote_check ?? raw.match ?? raw.verified);
    }
    if (!evidence && evidenceMap) {
      const ev = lookup(evidenceMap, aliases);
      evidence = isObj(ev) ? str(ev.quote) || str(ev.text) || null : str(ev) || null;
      if (isObj(ev)) check = check ?? normCheck(ev.check ?? ev.result);
    }
    if (!check && checks) check = normCheck(lookup(checks, aliases));
    return { key, label, text, facts, items, lists, table, evidence, check };
  });

  const refs = Array.isArray(d.key_references) ? d.key_references : [];
  const references: DigestReference[] = refs
    .map((r) => (typeof r === "string"
      ? { title: r.trim(), year: null, note: "" }
      : isObj(r) ? { title: str(r.title), year: typeof r.year === "number" ? r.year : null, note: str(r.why) || str(r.intent) || str(r.note) } : null))
    .filter((r): r is DigestReference => !!r && !!r.title);

  const lv = str(m.level) || str(d.level) || str(m.coverage_level);
  const level = lv === "fulltext" || lv === "full_text" || lv === "full" ? "fulltext" : lv === "abstract" ? "abstract" : fallbackLevel ?? null;

  return {
    tldr: str(d.tldr) || str(d.tl_dr) || str(d.summary),
    paperType: str(d.paper_type) || str(d.type),
    areas: Array.isArray(d.research_areas) ? d.research_areas.map(itemText).filter(Boolean) : [],
    aspects,
    references,
    level,
    coverage: coverageNotes(m.coverage ?? d.coverage),
    model: str(m.model) || null,
    created: str(m.created_at) || str(m.created) || str(m.updated) || null,
  };
}

/** Short human notes from the text-coverage metadata (string, fraction, or a small object). */
export function coverageNotes(c: unknown): string[] {
  if (c === undefined || c === null || c === "") return [];
  if (typeof c === "string") return [c.trim()];
  if (typeof c === "number" && c >= 0 && c <= 1) return [`${Math.round(c * 100)}% of the paper's text was read`];
  if (!isObj(c)) return [];
  const out: string[] = [];
  const n = (v: unknown) => (typeof v === "number" ? v : 0);
  const fmt = (v: number) => v.toLocaleString("en-US");
  if (typeof c.total_chars === "number" && c.total_chars > 0) {
    // v3 (prompts_v2.prepare_text_ex): body + appendix + references kept of the extracted text
    const kept = n(c.body_chars_kept) + n(c.appendix_chars_kept) + n(c.refs_chars_kept);
    const whole = c.body_truncated !== true && c.appendix_partially_read !== true && n(c.refs_chars_kept) >= n(c.refs_chars_total);
    // part totals exclude whitespace stripped at section boundaries, so "whole" is decided by the cut flags
    out.push(whole ? `the whole extracted text was read (${fmt(c.total_chars)} characters)`
      : `${Math.min(100, Math.round((100 * kept) / c.total_chars))}% of the extracted text was read (${fmt(kept)} of ${fmt(c.total_chars)} characters)`);
    if (c.body_truncated === true) out.push(`the main text was cut to fit (${fmt(n(c.body_chars_kept))} of ${fmt(n(c.body_chars_total))} characters)`);
    if (c.appendix_partially_read === true) out.push(`the appendix was read in part (${fmt(n(c.appendix_chars_kept))} of ${fmt(n(c.appendix_chars_total))} characters)`);
    if (c.refs_detected === false) out.push("no reference list was found");
    else if (n(c.refs_chars_total) > n(c.refs_chars_kept)) out.push("the reference list was shortened");
    return out;
  }
  if (typeof c.fallback_reason === "string" || typeof c.abstract_chars === "number") {
    if (typeof c.fallback_reason === "string" && c.fallback_reason) out.push(`abstract only: ${human(c.fallback_reason)}`);
    if (typeof c.abstract_chars === "number") out.push(`abstract of ${fmt(c.abstract_chars)} characters`);
    return out;
  }
  const frac = typeof c.fraction === "number" ? c.fraction : typeof c.ratio === "number" ? c.ratio : null;
  if (frac !== null && frac >= 0 && frac <= 1) out.push(`${Math.round(frac * 100)}% of the paper's text was read`);
  if (typeof c.chars_used === "number" && typeof c.chars_total === "number" && c.chars_total > 0) {
    out.push(`${Math.round((100 * c.chars_used) / c.chars_total)}% of the text (${c.chars_used.toLocaleString("en-US")} of ${c.chars_total.toLocaleString("en-US")} characters)`);
  }
  if (c.truncated === true) out.push("the text was cut to fit the model's input");
  if (c.appendix_dropped === true || c.appendix_removed === true) out.push("appendices were left out");
  if (c.references_dropped === true) out.push("the reference list was left out");
  for (const [k, v] of Object.entries(c)) {
    if (["fraction", "ratio", "chars_used", "chars_total", "truncated", "appendix_dropped", "appendix_removed", "references_dropped"].includes(k)) continue;
    if (typeof v === "string" && v.length <= 80) out.push(`${k.replace(/_/g, " ")}: ${v}`);
    else if (typeof v === "number") out.push(`${k.replace(/_/g, " ")}: ${v.toLocaleString("en-US")}`);
  }
  return out.slice(0, 6);
}
