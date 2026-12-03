// LiveHub logic: the mailbox between the browser and the local runner, and the
// durable store the browser reads (docs/live-search.md §4, §6).
//
// Browsers create searches and ask for controls/digests; each request becomes a
// command in an increasing-id queue that the runner polls. The runner reports back
// with events; the hub keeps, per search, the latest Search snapshot, the results
// (score >= 1, upserted per paper), the keyword list and the event log, plus one
// digest row per paper. Everything is synchronous SQLite through SqlStore, so this
// class runs unchanged inside the Durable Object (hub.ts) and in Node tests.
//
// Cost notes (Workers Free: 100k requests, 100k rows written and 5M rows read per
// day): liveness timestamps are written at most every 20-30 s, a search snapshot is
// written once per runner call however many events it carries, and the search list
// is served from memory (the Durable Object is the only writer). The hub counts the
// requests it handles per UTC day (persisted every 100 requests or 60 s) and, past
// SOFT_DAILY, stops keeping the runner hot for watching browsers and busy-polling for
// its own work ("saver" mode). The request arithmetic is at SOFT_DAILY.
//
// Delivery guarantees towards the runner: command ids only ever increase (a pruned
// queue keeps its floor in meta), so `max_cmd_id` lets the runner notice a hub whose
// storage was reset, and so does `hub_id`, a random id made once per storage; a command
// a runner has acknowledged (its `after_cmd`, sent with this hub's `hub_id`) is never
// delivered again, not even to a runner with a fresh database; runner events carry the
// runner's outbox sequence number (`rseq`) and a per-runner high-water mark makes a
// resent call harmless. Because acknowledged commands are not delivered again, each
// poll answer also lists the unfinished searches the runner must already have
// (`open_ids`), so a runner whose database was lost or replaced can report them lost.
import type {
  BudgetState,
  Command,
  CommandKind,
  ControlAction,
  DigestStatus,
  DigestStatusItem,
  LiveEvent,
  LiveEventType,
  Mode,
  PaperMeta,
  PollResponse,
  Progress,
  Result,
  RunnerEventsResponse,
  RunnerState,
  Search,
  SearchSummary,
  Spec,
  Status,
} from "../../shared/live.ts";
import type { SqlStore, SqlValue } from "./sql.ts";
import {
  ACTIONS,
  DIGEST_STATUSES,
  EVENT_TYPES,
  HttpError,
  MODES,
  STATUSES,
  bad,
  cursor,
  int,
  isObject,
  isPaperId,
  isSearchId,
  oneOf,
  optHubId,
  optText,
  paperId,
  paperIds,
  parseJsonObject,
  query as checkQuery,
  spec as checkSpec,
  text,
} from "./validate.ts";

/** One API call as the Worker forwards it (strings only: it crosses the RPC boundary). */
export interface HubRequest {
  method: string;
  /** Path below the API prefix, still percent-encoded: "/searches/<id>/events". */
  path: string;
  /** The URL's query string, "" or "?after=12". */
  search: string;
  /** Raw request body (already size-limited by the Worker), or null. */
  body: string | null;
  /**
   * Browser calls: the X-Live-Visible header, "1" from a visible tab and "0" from a
   * hidden one. Absent or null (older clients) counts as visible.
   */
  visible?: string | null;
}

export interface HubResponse {
  status: number;
  /** The JSON response body. */
  json: string;
  headers?: Record<string, string>;
}

export interface HubOptions {
  /** Clock in ms (tests). */
  now?: () => number;
  /** Search id generator (tests). */
  newId?: () => string;
  maxSearches?: number;
  /** Per-search event log: trimmed to `eventsKeep` once it passes `eventsMax`. */
  eventsMax?: number;
  eventsKeep?: number;
  /** Requests per UTC day after which the hub saves requests (tests). */
  softDaily?: number;
  /** Results per page (`RESULTS_PAGE_MAX`) and result JSON characters per page (tests). */
  resultsPageMax?: number;
  resultsPageChars?: number;
}

export const MAX_SEARCHES = 50;
export const EVENTS_MAX = 5000;
export const EVENTS_KEEP = 4000;
export const EVENTS_PER_PAGE = 500;
export const RUNNER_EVENTS_MAX = 200;
export const COMMANDS_PER_POLL = 100;
export const KEYWORD_PAPERS_MAX = 200;
export const DIGEST_QUERY_IDS_MAX = 100;
/** Search ids listed in an events answer's `ignored_ids`. */
export const IGNORED_IDS_MAX = 200;
/** Search ids listed in a poll answer's `open_ids`. */
export const OPEN_IDS_MAX = 200;
/** Fallback error of a search the runner reported lost without an error text. */
export const LOST_ERROR =
  "The runner on your computer has no record of this search (its database was reset or replaced). " +
  "Results so far are kept; start a new search to read the rest.";
/** The 409 for resume / start / spec / continue on a lost search. */
export const LOST_CONFLICT = "The runner no longer has this search; start a new search.";
/** A runner's own `started` / `finished` further ahead of the hub's clock is not used. */
export const RUNNER_TIME_AHEAD_MS = 5 * 60_000;
/** digest_why of a re-score without a usable score when the runner sent no reason. */
const NO_DIGEST_SCORE = "glm gave no usable score from the digest";
/**
 * Results per page, best first (GET /searches/:id, then /searches/:id/results?after=).
 * A page also stops at about RESULTS_PAGE_CHARS characters of result JSON: a Durable
 * Object's RPC return value is limited to 32 MiB, and one non-Latin-1 character makes
 * V8 store the whole JSON string with two bytes per character (16.7M characters). 10M
 * characters of results (5,000 average results are about 7.9M) plus at most ~1M of
 * keyword list and spec stay well below that.
 */
export const RESULTS_PAGE_MAX = 5000;
export const RESULTS_PAGE_CHARS = 10_000_000;
/**
 * Commands the runner has acknowledged are kept a while for diagnosis, then deleted.
 * They are never delivered again (`cmd_acked` in meta, see poll()).
 */
const ACKED_COMMANDS_KEPT = 100;

export const POLL_HOT_MS = 1500;
export const POLL_COLD_MS = 15000;
/**
 * A runner working on a search (poll `busy`) that would poll cold: a control (pause,
 * stop) reaches it within about 5 s instead of 15 s. Not in saver mode.
 */
export const POLL_BUSY_MS = 5000;
/** A visible-tab request (or any mutation) in this window keeps the runner polling fast. */
export const HOT_WINDOW_MS = 120_000;
/** The runner counts as online when it polled within this window. */
export const ONLINE_WINDOW_MS = 45_000;
// Each liveness write is a billed row: in-memory values stay exact, storage lags.
const BROWSER_SAVE_MS = 30_000;
const RUNNER_SAVE_MS = 20_000;
/**
 * Requests per UTC day (browser + runner, as the hub counts them) past which the hub
 * saves requests: the runner polls cold even while a browser watches or it is busy
 * (pending commands still poll hot) and the page slows its event polling. Workers Free
 * allows 100k requests/day.
 *
 * Runner polls: cold (15 s) 240/hour, 5,760/day; busy (5 s) 720/hour, 17,280 for a
 * whole day of work; hot (1.5 s) 2,400/hour. Its event calls follow the batches (a few
 * per 15-90 s batch). So a runner working all day with nobody watching makes about 25k,
 * well under this limit; what reaches it is mostly a visible /live page on a running
 * search (the runner hot, /state every 10 s and events every 3 s: ~4k requests/hour),
 * after roughly 15 hours of watching.
 */
export const SOFT_DAILY = 60_000;
// The day's request count lives in memory and is persisted every 100 requests or
// 60 s, whichever comes first, so an eviction loses little.
export const BUDGET_SAVE_EVERY = 100;
export const BUDGET_SAVE_MS = 60_000;
/** Event high-water marks kept for this many runner ids (one per runner database). */
const RUNNER_MARKS_KEPT = 20;

/** The runner is (or will be) working on these. */
const ACTIVE: readonly Status[] = ["queued", "keyword", "drafting", "review", "planning", "scoring"];
const FINISHED: readonly Status[] = ["done", "stopped", "failed"];
const PAUSABLE: readonly Status[] = ["queued", "keyword", "drafting", "planning", "scoring"];
/** `resume` continues these at the first unfinished batch (the runner's _resume_one). */
const RESUMABLE: readonly Status[] = ["paused", "stopped", "failed"];
/**
 * The first of these sets Search.started: the screening began. The keyword step,
 * drafting the spec and the wait in review are not part of "Time taken".
 */
const SCREENING: readonly Status[] = ["planning", "scoring"];

const SCHEMA = [
  // snapshot = the Search JSON; created/status/n_events duplicated as columns
  `CREATE TABLE IF NOT EXISTS searches (
     id TEXT PRIMARY KEY, created TEXT NOT NULL, status TEXT NOT NULL,
     n_events INTEGER NOT NULL DEFAULT 0, snapshot TEXT NOT NULL) WITHOUT ROWID`,
  `CREATE TABLE IF NOT EXISTS results (
     search_id TEXT NOT NULL, paper_id TEXT NOT NULL,
     score INTEGER NOT NULL CHECK (score BETWEEN 1 AND 3), data TEXT NOT NULL,
     PRIMARY KEY (search_id, paper_id)) WITHOUT ROWID`,
  `CREATE TABLE IF NOT EXISTS keyword (search_id TEXT PRIMARY KEY, data TEXT NOT NULL) WITHOUT ROWID`,
  // seq is global and only ever increases (see seq_floor in meta)
  `CREATE TABLE IF NOT EXISTS events (
     seq INTEGER PRIMARY KEY, search_id TEXT NOT NULL, type TEXT NOT NULL,
     data TEXT NOT NULL, ts TEXT NOT NULL)`,
  `CREATE INDEX IF NOT EXISTS events_by_search ON events (search_id, seq)`,
  `CREATE TABLE IF NOT EXISTS commands (
     cmd_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, search_id TEXT,
     payload TEXT NOT NULL, created TEXT NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS digests (
     paper_id TEXT PRIMARY KEY, status TEXT NOT NULL, level TEXT, digest TEXT, meta TEXT,
     reason TEXT, updated TEXT NOT NULL) WITHOUT ROWID`,
  // state counts queued/running digests without scanning every stored digest
  `CREATE INDEX IF NOT EXISTS digests_by_status ON digests (status)`,
  `CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID`,
  // per runner: the highest outbox sequence number (rseq) stored, for idempotent events
  `CREATE TABLE IF NOT EXISTS runner_marks (
     runner_id TEXT PRIMARY KEY, rseq INTEGER NOT NULL, updated TEXT NOT NULL) WITHOUT ROWID`,
];

/**
 * Changes to the tables above after their first version: each runs once, in order, at
 * start-up (meta "schema" = how many have run), on new and existing storage alike.
 * Append only; never edit or reorder.
 */
const MIGRATIONS = [
  // the cmd_id of the search's search.create (poll open_ids); NULL for searches made
  // before this column, which are never listed
  "ALTER TABLE searches ADD COLUMN create_cmd INTEGER",
];

interface Entry {
  search: Search;
  n_events: number;
  /** cmd_id of the search's search.create; null for searches from before it was kept. */
  create_cmd: number | null;
}

interface RunnerMeta {
  runner_id: string;
  version: string;
  busy: boolean;
  last_seen: string;
}

interface CheckedEvent {
  /** The runner's outbox sequence number, or null when the event has none. */
  rseq: number | null;
  search_id: string | null;
  type: LiveEventType;
  data: Record<string, unknown>;
}

/** "YYYY-MM-DD" of a UTC timestamp in ms. */
export function utcDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

function reply(status: number, body: unknown, headers?: Record<string, string>): HubResponse {
  return headers ? { status, json: JSON.stringify(body), headers } : { status, json: JSON.stringify(body) };
}

function notFound(what = "No such live API route."): HttpError {
  return new HttpError(404, what);
}

function conflict(message: string): HttpError {
  return new HttpError(409, message);
}

function methodNotAllowed(allow: string): HttpError {
  return new HttpError(405, `Method not allowed (use ${allow}).`, { Allow: allow });
}

/** 16 url-safe characters (96 random bits). */
export function randomId(): string {
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_");
}

function decode(segment: string): string | null {
  try {
    return decodeURIComponent(segment);
  } catch {
    return null;
  }
}

function asNumber(v: SqlValue | undefined): number {
  return typeof v === "number" ? v : Number(v ?? 0) || 0;
}

/** X-Live-Visible: "1" (or no header, from an older client) is a visible tab. */
function isVisible(header: string | null | undefined): boolean {
  return header === undefined || header === null || header.trim() === "1";
}

export class LiveHubCore {
  private readonly db: SqlStore;
  private readonly now: () => number;
  private readonly newId: () => string;
  private readonly maxSearches: number;
  private readonly eventsMax: number;
  private readonly eventsKeep: number;
  private readonly softDaily: number;
  private readonly resultsPageMax: number;
  private readonly resultsPageChars: number;

  // In-memory mirror of storage, (re)built by load(); only ever updated after a
  // successful write, and rebuilt from storage when a request fails.
  private searches = new Map<string, Entry>();
  private lastSeq = 0;
  private lastCmd = 0;
  /** Highest command id a runner acknowledged (meta cmd_acked): never delivered again. */
  private ackedCmd = 0;
  /** This storage's id (meta hub_id), made once; sent with every poll answer. */
  private hubId = "";
  private runnerMeta: RunnerMeta | null = null;
  private runnerSavedAt = 0;
  private lastBrowserAt = 0;
  private browserSavedAt = 0;
  private prunedBelow = 0;
  /** runner_id -> highest rseq stored (runner_marks). */
  private marks = new Map<string, number>();
  // Requests handled on `budgetDay` (UTC). Memory is the authority: it is read from
  // storage only when the object starts, never by load() after a failed request.
  private budgetDay = "";
  private budgetCount = 0;
  private budgetSavedCount = 0;
  private budgetSavedAt = 0;

  constructor(db: SqlStore, opts: HubOptions = {}) {
    this.db = db;
    this.now = opts.now ?? Date.now;
    this.newId = opts.newId ?? randomId;
    this.maxSearches = opts.maxSearches ?? MAX_SEARCHES;
    this.eventsMax = opts.eventsMax ?? EVENTS_MAX;
    this.eventsKeep = Math.min(opts.eventsKeep ?? EVENTS_KEEP, this.eventsMax);
    this.softDaily = opts.softDaily ?? SOFT_DAILY;
    this.resultsPageMax = Math.max(1, opts.resultsPageMax ?? RESULTS_PAGE_MAX);
    this.resultsPageChars = opts.resultsPageChars ?? RESULTS_PAGE_CHARS;
    for (const stmt of SCHEMA) this.db.all(stmt);
    this.migrate();
    this.load();
    this.loadBudget();
  }

  private migrate(): void {
    const raw = this.db.all("SELECT value FROM meta WHERE key = 'schema'")[0]?.value;
    const done = Number(raw ?? 0) || 0;
    for (let i = done; i < MIGRATIONS.length; i++) {
      this.db.transaction(() => {
        this.db.all(MIGRATIONS[i]);
        this.setMeta("schema", String(i + 1));
      });
    }
  }

  private load(): void {
    this.searches = new Map();
    for (const r of this.db.all("SELECT n_events, snapshot, create_cmd FROM searches")) {
      const search = JSON.parse(String(r.snapshot)) as Search;
      const createCmd = r.create_cmd === null || r.create_cmd === undefined ? null : asNumber(r.create_cmd);
      this.searches.set(search.id, { search, n_events: asNumber(r.n_events), create_cmd: createCmd });
    }
    const meta = new Map(this.db.all("SELECT key, value FROM meta").map((r) => [String(r.key), String(r.value)]));
    const maxSeq = asNumber(this.db.all("SELECT MAX(seq) AS m FROM events")[0]?.m);
    this.lastSeq = Math.max(maxSeq, Number(meta.get("seq_floor") ?? 0) || 0);
    // command ids never restart: pruning records the newest id it ever saw (cmd_floor)
    const maxCmd = asNumber(this.db.all("SELECT MAX(cmd_id) AS m FROM commands")[0]?.m);
    this.lastCmd = Math.max(maxCmd, Number(meta.get("cmd_floor") ?? 0) || 0);
    this.ackedCmd = Math.min(this.lastCmd, Number(meta.get("cmd_acked") ?? 0) || 0);
    // made once and kept: it changes only when the storage is wiped (a reset hub)
    let hubId = meta.get("hub_id");
    if (!hubId) {
      hubId = crypto.randomUUID();
      this.setMeta("hub_id", hubId);
    }
    this.hubId = hubId;
    const runner = meta.get("runner");
    this.runnerMeta = runner ? (JSON.parse(runner) as RunnerMeta) : null;
    this.runnerSavedAt = this.runnerMeta ? Date.parse(this.runnerMeta.last_seen) || 0 : 0;
    this.lastBrowserAt = Number(meta.get("last_browser_at") ?? 0) || 0;
    this.browserSavedAt = this.lastBrowserAt;
    this.marks = new Map(
      this.db.all("SELECT runner_id, rseq FROM runner_marks").map((r) => [String(r.runner_id), asNumber(r.rseq)]),
    );
  }

  private loadBudget(): void {
    const raw = this.db.all("SELECT value FROM meta WHERE key = 'budget'")[0]?.value;
    let saved: { day?: unknown; requests?: unknown } = {};
    try {
      saved = typeof raw === "string" ? (JSON.parse(raw) as typeof saved) : {};
    } catch {
      saved = {};
    }
    const now = this.now();
    const today = utcDay(now);
    const n = typeof saved.requests === "number" && Number.isFinite(saved.requests) ? Math.max(0, Math.floor(saved.requests)) : 0;
    this.budgetDay = today;
    // a count saved on an earlier day starts over
    this.budgetCount = saved.day === today ? n : 0;
    this.budgetSavedCount = this.budgetCount;
    this.budgetSavedAt = now;
  }

  /** Answer one browser (/api/live/*) or runner (/live-runner/*) call. Never throws. */
  handle(kind: "browser" | "runner", req: HubRequest): HubResponse {
    try {
      this.countRequest();
      if (kind === "browser") {
        // only a visible tab, or someone acting (POST/PATCH/DELETE), keeps the runner hot
        if (req.method !== "GET" || isVisible(req.visible)) this.markBrowser();
        return this.browserRoute(req);
      }
      return this.runnerRoute(req);
    } catch (e) {
      if (e instanceof HttpError) {
        return reply(e.status, { error: e.message }, Object.keys(e.headers).length ? e.headers : undefined);
      }
      console.error("live hub: request failed", req.method, req.path, e);
      this.load(); // memory may be ahead of what storage kept
      return reply(500, { error: "The live hub failed to handle this request." });
    }
  }

  // ------------------------------------------------------------------ routing

  private browserRoute(req: HubRequest): HubResponse {
    const parts = req.path.split("/").filter((p) => p !== "");
    const m = req.method;
    const [head, second, third] = parts;
    if (head === "state" && parts.length === 1) {
      if (m !== "GET") throw methodNotAllowed("GET");
      return this.state();
    }
    if (head === "searches") {
      if (parts.length === 1) {
        if (m !== "POST") throw methodNotAllowed("POST");
        return this.createSearch(parseJsonObject(req.body));
      }
      const id = decode(second);
      if (!isSearchId(id) || parts.length > 3) throw notFound();
      if (parts.length === 2) {
        if (m === "GET") return this.getSearch(id);
        if (m === "DELETE") return this.deleteSearch(id);
        throw methodNotAllowed("GET, DELETE");
      }
      const need = (method: string) => {
        if (m !== method) throw methodNotAllowed(method);
      };
      switch (third) {
        case "events":
          need("GET");
          return this.events(id, cursor(new URLSearchParams(req.search).get("after"), "after"));
        case "results":
          need("GET");
          return this.results(id, new URLSearchParams(req.search));
        case "spec":
          need("PATCH");
          return this.patchSpec(id, parseJsonObject(req.body));
        case "start":
          need("POST");
          return this.start(id, parseJsonObject(req.body));
        case "control":
          need("POST");
          return this.control(id, parseJsonObject(req.body));
        default:
          throw notFound();
      }
    }
    if (head === "digests") {
      if (parts.length === 1) {
        if (m === "GET") return this.digestStatuses(new URLSearchParams(req.search).get("ids"));
        if (m === "POST") return this.requestDigests(parseJsonObject(req.body));
        throw methodNotAllowed("GET, POST");
      }
      if (m !== "GET") throw methodNotAllowed("GET");
      return this.getDigest(this.pathPaperId(req.path));
    }
    throw notFound();
  }

  private runnerRoute(req: HubRequest): HubResponse {
    const parts = req.path.split("/").filter((p) => p !== "");
    const m = req.method;
    if (parts.length === 1 && parts[0] === "poll") {
      if (m !== "POST") throw methodNotAllowed("POST");
      return this.poll(parseJsonObject(req.body));
    }
    if (parts.length === 1 && parts[0] === "events") {
      if (m !== "POST") throw methodNotAllowed("POST");
      return this.ingest(parseJsonObject(req.body));
    }
    if (parts[0] === "digests" && parts.length > 1) {
      if (m !== "PUT") throw methodNotAllowed("PUT");
      return this.putDigest(this.pathPaperId(req.path), parseJsonObject(req.body));
    }
    throw notFound();
  }

  /** Paper ids contain ":" and "/" ("colm:2026/00d1..."): take the whole rest of the path. */
  private pathPaperId(path: string): string {
    const rest = path.replace(/^\/*digests\//, "");
    const id = decode(rest);
    if (!isPaperId(id)) throw notFound("No such paper id.");
    return id;
  }

  // ------------------------------------------------------------------ browser API

  private state(): HubResponse {
    const counts = new Map(
      this.db
        .all(
          "SELECT status, COUNT(*) AS n FROM digests WHERE status IN ('queued', 'fetching', 'digesting') GROUP BY status",
        )
        .map((r) => [String(r.status), asNumber(r.n)]),
    );
    const searches: SearchSummary[] = this.ordered()
      .reverse()
      .slice(0, this.maxSearches)
      .map(({ search: s }) => ({
        id: s.id,
        query: s.query,
        mode: s.mode,
        status: s.status,
        progress: s.progress,
        can_continue: s.can_continue,
        created: s.created,
        updated: s.updated,
        error: s.error,
        label: s.spec && typeof s.spec.label === "string" ? s.spec.label : null,
        ...(s.lost ? { lost: true } : {}),
      }));
    return reply(200, {
      runner: this.runnerState(),
      searches,
      digests: {
        queued: counts.get("queued") ?? 0,
        running: (counts.get("fetching") ?? 0) + (counts.get("digesting") ?? 0),
      },
      budget: this.budgetState(),
    });
  }

  private budgetState(): BudgetState {
    return { day: this.budgetDay, requests: this.budgetCount, soft_limit: this.softDaily, saver: this.saver() };
  }

  /** Past the soft daily limit: the hub saves requests until 00:00 UTC. */
  private saver(): boolean {
    return this.budgetCount > this.softDaily;
  }

  private runnerState(): RunnerState {
    const r = this.runnerMeta;
    const online = r !== null && this.now() - Date.parse(r.last_seen) <= ONLINE_WINDOW_MS;
    return {
      online,
      last_seen: r?.last_seen ?? null,
      version: r?.version ?? null,
      busy: online && r !== null && r.busy,
      slot: "max_concurrency=1",
    };
  }

  private createSearch(body: Record<string, unknown>): HubResponse {
    const q = checkQuery(body.query);
    const mode: Mode = body.mode === undefined ? "quick" : oneOf(body.mode, MODES, "mode");
    let id = this.newId();
    while (this.searches.has(id)) id = this.newId();
    if (!isSearchId(id)) throw new Error(`bad generated search id ${id}`);
    const ts = this.iso();
    const search: Search = {
      id,
      query: q,
      mode,
      status: "queued",
      spec: null,
      progress: null,
      error: null,
      can_continue: false,
      created: ts,
      updated: ts,
      started: null,
      finished: null,
    };
    const victims = this.retentionVictims(1);
    let createCmd = 0;
    this.db.transaction(() => {
      createCmd = this.enqueue("search.create", id, { query: q, mode });
      this.writeSearch({ search, n_events: 0, create_cmd: createCmd });
      for (const v of victims) {
        this.deleteRows(v);
        // the runner forgets it too, so it stops spending glm on a search nobody can see
        this.enqueue("search.delete", v, { reason: "retention" });
      }
    });
    for (const v of victims) this.searches.delete(v);
    this.searches.set(id, { search, n_events: 0, create_cmd: createCmd });
    return reply(201, { id });
  }

  /**
   * Searches to drop so that `adding` more fit: the oldest finished ones (done, stopped,
   * failed), like the runner's own pruning. Work that can still go on (queued, running,
   * in review, paused) is never dropped, nor is a lost search (failed, but the page
   * promises it keeps its results until the user deletes it): with too few searches to
   * drop the new search is refused (409) and nothing changes.
   */
  private retentionVictims(adding: number): string[] {
    const excess = this.searches.size + adding - this.maxSearches;
    if (excess <= 0) return [];
    const droppable = this.ordered().filter((e) => FINISHED.includes(e.search.status) && !e.search.lost);
    if (droppable.length < excess) {
      throw conflict(
        `The hub keeps at most ${this.maxSearches} searches. None can make room: they are still ` +
          "queued, running, paused or in review, or the runner lost them. " +
          "Stop or delete a search you no longer need, then try again.",
      );
    }
    return droppable.slice(0, excess).map((e) => e.search.id);
  }

  /** Oldest first (stable for equal timestamps). */
  private ordered(): Entry[] {
    return [...this.searches.values()].sort(
      (a, b) => a.search.created.localeCompare(b.search.created) || a.search.id.localeCompare(b.search.id),
    );
  }

  private entry(id: string): Entry {
    const e = this.searches.get(id);
    if (!e) throw notFound("No such search.");
    return e;
  }

  private getSearch(id: string): HubResponse {
    const { search } = this.entry(id);
    // the first page of results; `results_next` (non-null) continues at /results?after=
    const page = this.resultsPage(id, null, this.resultsPageMax);
    const kw = this.db.all("SELECT data FROM keyword WHERE search_id = ?", id)[0];
    const kwData = kw ? (JSON.parse(String(kw.data)) as { papers?: PaperMeta[]; total_matches?: number }) : null;
    const keyword: PaperMeta[] = kwData?.papers ?? [];
    const keyword_total = typeof kwData?.total_matches === "number" ? kwData.total_matches : null;
    return reply(200, {
      search,
      results: page.results,
      keyword,
      keyword_total,
      last_seq: this.lastSeq,
      results_total: page.total,
      results_next: page.next,
    });
  }

  /** GET /searches/:id/results?after=<results_next>&limit=<n>: the next page of results. */
  private results(id: string, params: URLSearchParams): HubResponse {
    this.entry(id);
    const rawAfter = params.get("after");
    let after: { score: number; paperId: string } | null = null;
    if (rawAfter !== null && rawAfter !== "") {
      // "<score>:<paper id>" of the last result of the previous page (paper ids hold ":" too)
      const m = /^([1-3]):(.+)$/.exec(rawAfter);
      if (!m || !isPaperId(m[2])) throw bad("after must be a results_next value from the previous page.");
      after = { score: Number(m[1]), paperId: m[2] };
    }
    const rawLimit = params.get("limit");
    const limit = rawLimit === null || rawLimit === "" ? this.resultsPageMax : cursor(rawLimit, "limit");
    if (limit < 1 || limit > this.resultsPageMax) throw bad(`limit must be an integer in 1..${this.resultsPageMax}.`);
    const page = this.resultsPage(id, after, limit);
    return reply(200, { results: page.results, results_total: page.total, results_next: page.next });
  }

  /**
   * Results best first (score, then paper id), after the keyset `after`: at most `limit`
   * results and about `resultsPageChars` characters of JSON (always at least one result).
   * Keyset paging: a paper re-scored between two pages also arrives as an event, and
   * every other paper keeps its place, so no paper is skipped.
   */
  private resultsPage(
    id: string,
    after: { score: number; paperId: string } | null,
    limit: number,
  ): { results: Result[]; total: number; next: string | null } {
    const rows = after
      ? this.db.all(
          `SELECT score, paper_id, data FROM results WHERE search_id = ? AND (score < ? OR (score = ? AND paper_id > ?))
           ORDER BY score DESC, paper_id LIMIT ?`,
          id,
          after.score,
          after.score,
          after.paperId,
          limit + 1,
        )
      : this.db.all(
          "SELECT score, paper_id, data FROM results WHERE search_id = ? ORDER BY score DESC, paper_id LIMIT ?",
          id,
          limit + 1,
        );
    const results: Result[] = [];
    let chars = 0;
    let last: (typeof rows)[number] | null = null;
    let more = false;
    for (const r of rows) {
      const data = String(r.data);
      if (results.length >= limit || (results.length > 0 && chars + data.length > this.resultsPageChars)) {
        more = true;
        break;
      }
      chars += data.length + 1;
      results.push(JSON.parse(data) as Result);
      last = r;
    }
    const next = more && last ? `${asNumber(last.score)}:${String(last.paper_id)}` : null;
    // counting reads every row of the search: only when the answer is not already known
    const total =
      after === null && !more
        ? results.length
        : asNumber(this.db.all("SELECT COUNT(*) AS n FROM results WHERE search_id = ?", id)[0]?.n);
    return { results, total, next };
  }

  private events(id: string, after: number): HubResponse {
    this.entry(id);
    const rows = this.db.all(
      "SELECT seq, type, data, ts FROM events WHERE search_id = ? AND seq > ? ORDER BY seq LIMIT ?",
      id,
      after,
      EVENTS_PER_PAGE,
    );
    const events: LiveEvent[] = rows.map((r) => ({
      seq: asNumber(r.seq),
      search_id: id,
      type: String(r.type) as LiveEventType,
      data: JSON.parse(String(r.data)) as unknown,
      ts: String(r.ts),
    }));
    // a full page means there may be more: continue from its last event, not the head
    const last = events.length === EVENTS_PER_PAGE ? events[events.length - 1].seq : this.lastSeq;
    return reply(200, { events, last_seq: last });
  }

  private patchSpec(id: string, body: Record<string, unknown>): HubResponse {
    const e = this.entry(id);
    const search = e.search;
    notLost(search);
    if (search.status !== "review") throw conflict(`The spec can only be edited in review (status is ${search.status}).`);
    const spec = checkSpec(body.spec);
    // the edit replaces the spec an earlier error was about ("invalid spec: ..."); the
    // runner reports again if this one cannot be used either
    const next: Search = { ...search, spec: spec as unknown as Spec, error: null, updated: this.iso() };
    this.commitSearch({ ...e, search: next }, () => this.enqueue("search.spec", id, { spec }));
    return reply(200, { ok: true });
  }

  private start(id: string, body: Record<string, unknown>): HubResponse {
    const e = this.entry(id);
    const search = e.search;
    notLost(search);
    if (search.status !== "review") throw conflict(`Only a search in review can be started (status is ${search.status}).`);
    const spec = body.spec !== undefined ? (checkSpec(body.spec) as unknown as Spec) : search.spec;
    if (!spec) throw conflict("The spec has not been drafted yet.");
    const next: Search = { ...search, spec, status: "queued", error: null, updated: this.iso() };
    this.commitSearch({ ...e, search: next }, () => this.enqueue("search.start", id, { spec }));
    return reply(200, { ok: true });
  }

  private control(id: string, body: Record<string, unknown>): HubResponse {
    const action: ControlAction = oneOf(body.action, ACTIONS, "action");
    const e = this.entry(id);
    const s = e.search;
    const ts = this.iso();
    // Optimistic snapshot: the runner confirms with a status event within a poll cycle.
    let next: Search;
    switch (action) {
      case "pause":
        if (!PAUSABLE.includes(s.status)) throw conflict(`Cannot pause a search that is ${s.status}.`);
        next = { ...s, status: "paused" };
        break;
      case "resume":
        // no runner would confirm it: the one there is has no record of the search
        notLost(s);
        // paused, or stopped / failed (Retry): the runner continues at the first unfinished batch
        if (!RESUMABLE.includes(s.status)) throw conflict(`Cannot resume a search that is ${s.status}.`);
        next = { ...s, status: "queued", error: null, finished: null };
        break;
      case "stop":
        if (FINISHED.includes(s.status)) throw conflict(`The search is already ${s.status}.`);
        next = { ...s, status: "stopped", finished: ts, can_continue: false };
        break;
      case "continue_full":
        notLost(s);
        if (!s.can_continue) throw conflict("Only a finished quick search can continue to the full screening.");
        next = { ...s, mode: "full", status: "queued", can_continue: false, finished: null };
        break;
    }
    next.updated = ts;
    this.commitSearch({ ...e, search: next }, () => this.enqueue("search.control", id, { action }));
    return reply(200, { ok: true });
  }

  private deleteSearch(id: string): HubResponse {
    this.entry(id);
    this.db.transaction(() => {
      this.deleteRows(id);
      this.enqueue("search.delete", id, {});
    });
    this.searches.delete(id);
    return reply(200, { ok: true });
  }

  private requestDigests(body: Record<string, unknown>): HubResponse {
    const ids = paperIds(body.paper_ids);
    let searchId: string | null = null;
    if (body.search_id !== undefined && body.search_id !== null) {
      const e = isSearchId(body.search_id) ? this.searches.get(body.search_id) : undefined;
      if (!e) throw notFound("No such search.");
      // a lost search gets no re-score (the runner has no record of it): the digest is
      // still made and shared by every search, but queued without the search
      if (!e.search.lost) searchId = e.search.id;
    }
    const ts = this.iso();
    const payload: Record<string, unknown> = searchId ? { paper_ids: ids, search_id: searchId } : { paper_ids: ids };
    this.db.transaction(() => {
      for (const pid of ids) {
        // a stored digest is reused (the runner only re-scores it in the search);
        // one in progress stays as it is; a failed one is retried
        this.db.all(
          `INSERT INTO digests (paper_id, status, updated) VALUES (?, 'queued', ?)
           ON CONFLICT (paper_id) DO UPDATE SET status = 'queued', reason = NULL, updated = excluded.updated
           WHERE digests.status = 'failed'`,
          pid,
          ts,
        );
      }
      this.enqueue("digest.request", searchId, payload);
    });
    return reply(200, { queued: ids.length });
  }

  private digestStatuses(idsParam: string | null): HubResponse {
    const ids = [...new Set((idsParam ?? "").split(",").map((s) => s.trim()).filter((s) => s !== ""))];
    if (ids.length < 1 || ids.length > DIGEST_QUERY_IDS_MAX) {
      throw bad(`ids must list 1..${DIGEST_QUERY_IDS_MAX} paper ids.`);
    }
    ids.forEach((id, i) => paperId(id, `ids[${i}]`));
    const rows = this.db.all(
      `SELECT paper_id, status, level, reason, updated FROM digests WHERE paper_id IN (${ids.map(() => "?").join(",")})`,
      ...ids,
    );
    const items = rows.map((r) => {
      const item: DigestStatusItem & { reason?: string } = {
        paper_id: String(r.paper_id),
        status: String(r.status) as DigestStatus,
        updated: String(r.updated),
      };
      if (r.level === "fulltext" || r.level === "abstract") item.level = r.level;
      if (typeof r.reason === "string" && r.reason) item.reason = r.reason;
      return item;
    });
    return reply(200, { items });
  }

  private getDigest(pid: string): HubResponse {
    const r = this.db.all("SELECT digest, meta FROM digests WHERE paper_id = ? AND digest IS NOT NULL", pid)[0];
    if (!r) throw notFound("No digest for this paper yet.");
    return reply(200, {
      paper_id: pid,
      digest: JSON.parse(String(r.digest)) as unknown,
      meta: r.meta ? (JSON.parse(String(r.meta)) as unknown) : {},
    });
  }

  // ------------------------------------------------------------------ runner API

  private poll(body: Record<string, unknown>): HubResponse {
    const runnerId = text(body.runner_id, "runner_id", 100, 1);
    const version = text(body.version, "version", 100);
    if (typeof body.busy !== "boolean") throw bad("busy must be true or false.");
    const after = int(body.after_cmd, "after_cmd");
    const hubId = optHubId(body.hub_id);
    this.saveRunner({ runner_id: runnerId, version, busy: body.busy, last_seen: this.iso() });

    // `after_cmd` acknowledges every command up to it, but only from a runner that sends
    // this hub's own hub_id: without it (a runner that has none stored yet) or with
    // another one (this hub's storage was reset since), the cursor may count another
    // hub's commands. The runner then resets its cursor and gets every command. A cursor
    // above every id this hub ever issued is another hub's too and acknowledges nothing.
    if (hubId === this.hubId && after <= this.lastCmd && after > this.ackedCmd) {
      this.setMeta("cmd_acked", String(after));
      this.ackedCmd = after;
    }
    // An acknowledged command is never delivered again: a runner with a fresh database
    // (cursor 0) or a new hub_url must not re-create old searches, re-run old controls
    // or re-digest old requests. It gets only the commands no runner has handled yet.
    const commands: Command[] = this.db
      .all(
        "SELECT cmd_id, kind, search_id, payload FROM commands WHERE cmd_id > ? ORDER BY cmd_id LIMIT ?",
        Math.max(after, this.ackedCmd),
        COMMANDS_PER_POLL,
      )
      .map((r) => {
        const c: Command = {
          cmd_id: asNumber(r.cmd_id),
          kind: String(r.kind) as CommandKind,
          payload: JSON.parse(String(r.payload)) as Record<string, unknown>,
        };
        if (typeof r.search_id === "string") c.search_id = r.search_id;
        return c;
      });
    this.pruneCommands(this.ackedCmd);
    // pending commands always poll hot (a user action stays responsive); a watching
    // browser only while the day's requests are under the soft limit; a runner at work
    // polls every 5 s (a control reaches it sooner), also only under the soft limit
    const watched = !this.saver() && this.now() - this.lastBrowserAt < HOT_WINDOW_MS;
    const hot = commands.length > 0 || watched;
    const pollMs = hot ? POLL_HOT_MS : body.busy && !this.saver() ? POLL_BUSY_MS : POLL_COLD_MS;
    const out: PollResponse = {
      commands,
      poll_ms: pollMs,
      max_cmd_id: this.lastCmd,
      hub_id: this.hubId,
      // only for a runner that sends this hub's id: another one's cursor counts another
      // hub's commands, and a runner without one stored has handled none of them yet
      open_ids: hubId === this.hubId ? this.openIds(after) : [],
    };
    return reply(200, out);
  }

  /**
   * Unfinished searches the runner must already have: their search.create is at or
   * below `handled`, the poll's cursor. A runner without such a search reports it lost.
   * (A runner with a fresh database, cursor 0, takes max_cmd_id as its cursor when an
   * answer brings no command, so its next poll lists the searches a runner before it
   * acknowledged.) Searches from before create_cmd was kept are never listed. Oldest
   * first, at most OPEN_IDS_MAX.
   */
  private openIds(handled: number): string[] {
    const open: { id: string; cmd: number }[] = [];
    for (const e of this.searches.values()) {
      if (e.create_cmd !== null && e.create_cmd <= handled && !FINISHED.includes(e.search.status)) {
        open.push({ id: e.search.id, cmd: e.create_cmd });
      }
    }
    return open
      .sort((a, b) => a.cmd - b.cmd)
      .slice(0, OPEN_IDS_MAX)
      .map((o) => o.id);
  }

  private ingest(body: Record<string, unknown>): HubResponse {
    const list = body.events;
    if (!Array.isArray(list) || list.length > RUNNER_EVENTS_MAX) {
      throw bad(`events must be a list of at most ${RUNNER_EVENTS_MAX} events.`);
    }
    const runnerId = body.runner_id === undefined || body.runner_id === null ? null : text(body.runner_id, "runner_id", 100, 1);
    // validate everything before writing anything: a bad call changes nothing (nor the mark)
    const events = list.map((ev, i) => checkEvent(ev, i));
    const ts = this.iso();
    const touched = new Map<string, Entry>();
    let seq = this.lastSeq;
    let ignored = 0;
    // the runner stops its own copy of these: deleted here, or from a hub reset since
    const ignoredIds = new Set<string>();
    let skipped = 0;
    let duplicates = 0;
    // Idempotency: the runner numbers its outbox (rseq, strictly increasing). An event
    // at or below the runner's mark was stored before (a resend after a lost answer)
    // and is skipped; a gap (an event the runner dropped as invalid) only moves on.
    const markBefore = runnerId === null ? 0 : (this.marks.get(runnerId) ?? 0);
    let mark = markBefore;
    let marksPruned = false;
    this.db.transaction(() => {
      for (const ev of events) {
        if (runnerId !== null && ev.rseq !== null) {
          if (ev.rseq <= mark) {
            duplicates += 1;
            continue;
          }
          mark = ev.rseq;
        }
        if (ev.type === "digest_status") this.applyDigestStatus(ev.data, ts);
        // events without a search only update global state (digests); they are not logged
        if (ev.search_id === null) continue;
        let e = touched.get(ev.search_id);
        if (!e) {
          const cur = this.searches.get(ev.search_id);
          if (!cur) {
            // deleted (or never created here): do not bring it back
            ignored += 1;
            if (ignoredIds.size < IGNORED_IDS_MAX) ignoredIds.add(ev.search_id);
            continue;
          }
          e = { ...cur, search: { ...cur.search } };
          touched.set(ev.search_id, e);
        }
        skipped += this.applyToSearch(e.search, ev, ts);
        seq += 1;
        this.db.all(
          "INSERT INTO events (seq, search_id, type, data, ts) VALUES (?, ?, ?, ?, ?)",
          seq,
          ev.search_id,
          ev.type,
          JSON.stringify(ev.data),
          ts,
        );
        e.n_events += 1;
      }
      for (const e of touched.values()) {
        e.search.updated = ts;
        this.trimEvents(e);
        this.writeSearch(e);
      }
      if (runnerId !== null && mark !== markBefore) marksPruned = this.saveMark(runnerId, mark, ts);
    });
    this.lastSeq = seq;
    for (const [id, e] of touched) this.searches.set(id, e);
    if (runnerId !== null && mark !== markBefore) {
      if (marksPruned) this.reloadMarks();
      else this.marks.set(runnerId, mark);
    }
    const out: RunnerEventsResponse = { ok: true, last_seq: seq, ignored_ids: [...ignoredIds] };
    if (ignored) out.ignored = ignored;
    if (skipped) out.skipped = skipped;
    if (duplicates) out.duplicates = duplicates;
    return reply(200, out);
  }

  private putDigest(pid: string, body: Record<string, unknown>): HubResponse {
    if (!isObject(body.digest)) throw bad("digest must be an object.");
    if (body.meta !== undefined && !isObject(body.meta)) throw bad("meta must be an object.");
    const meta = (body.meta ?? {}) as Record<string, unknown>;
    const level = meta.level === "fulltext" || meta.level === "abstract" ? meta.level : null;
    this.db.all(
      `INSERT INTO digests (paper_id, status, level, digest, meta, reason, updated) VALUES (?, 'done', ?, ?, ?, NULL, ?)
       ON CONFLICT (paper_id) DO UPDATE SET status = 'done', level = COALESCE(excluded.level, digests.level),
         digest = excluded.digest, meta = excluded.meta, reason = NULL, updated = excluded.updated`,
      pid,
      level,
      JSON.stringify(body.digest),
      JSON.stringify(meta),
      this.iso(),
    );
    return reply(200, { ok: true });
  }

  // ------------------------------------------------------------------ event effects

  /** Update the snapshot / results / keyword list for one event. Returns skipped items. */
  private applyToSearch(s: Search, ev: CheckedEvent, ts: string): number {
    const d = ev.data;
    switch (ev.type) {
      case "status":
        applyStatus(s, d, ts);
        return 0;
      case "spec":
        s.spec = d.spec as Spec;
        // in review the runner accepted an edited spec: an error about an earlier edit is over
        if (s.status === "review") s.error = null;
        return 0;
      case "plan":
        s.progress = planProgress(s, d);
        return 0;
      case "progress":
        s.progress = d as unknown as Progress;
        return 0;
      case "batch_done":
        return this.upsertResults(s.id, d);
      case "keyword_results":
        return this.saveKeyword(s.id, d);
      case "rescored":
        this.applyRescore(s.id, d);
        return 0;
      default:
        return 0; // batch_started, batch_retry, batch_failed, waiting_slot, digest_status: log only
    }
  }

  private upsertResults(searchId: string, d: Record<string, unknown>): number {
    const results = d.results as unknown[];
    const fallbackInput = d.kind === "title" ? "title" : "abstract";
    let skipped = 0;
    for (const raw of results) {
      const r = normalizeResult(raw, d.batch_no as number, fallbackInput);
      if (!r) {
        skipped += 1;
        continue;
      }
      // a paper read again (a retried batch) keeps its digest re-score
      const prev = this.db.all(
        "SELECT data FROM results WHERE search_id = ? AND paper_id = ?",
        searchId,
        r.paper.id,
      )[0];
      if (prev) {
        const old = JSON.parse(String(prev.data)) as Result;
        if (old.digest_score !== undefined) r.digest_score = old.digest_score;
        if (old.digest_why !== undefined) r.digest_why = old.digest_why;
      }
      this.db.all(
        `INSERT INTO results (search_id, paper_id, score, data) VALUES (?, ?, ?, ?)
         ON CONFLICT (search_id, paper_id) DO UPDATE SET score = excluded.score, data = excluded.data`,
        searchId,
        r.paper.id,
        r.score,
        JSON.stringify(r),
      );
    }
    return skipped;
  }

  private saveKeyword(searchId: string, d: Record<string, unknown>): number {
    const all = d.papers as unknown[];
    const papers = all.filter((p) => isObject(p) && isPaperId(p.id) && typeof p.title === "string");
    const total = typeof d.total_matches === "number" ? d.total_matches : papers.length;
    this.db.all(
      `INSERT INTO keyword (search_id, data) VALUES (?, ?)
       ON CONFLICT (search_id) DO UPDATE SET data = excluded.data`,
      searchId,
      JSON.stringify({ papers: papers.slice(0, KEYWORD_PAPERS_MAX), total_matches: total }),
    );
    return all.length - papers.length;
  }

  private applyRescore(searchId: string, d: Record<string, unknown>): void {
    const pid = d.paper_id as string;
    const row = this.db.all("SELECT data FROM results WHERE search_id = ? AND paper_id = ?", searchId, pid)[0];
    // no result row (glm scored the abstract 0, or never read it): the event log keeps it
    if (!row) return;
    const r = JSON.parse(String(row.data)) as Result;
    // null: glm gave no usable score from the digest; `why` says so
    r.digest_score = d.score as 0 | 1 | 2 | 3 | null;
    r.digest_why = optText(d.why, 4000, "") ?? "";
    if (r.digest_score === null && r.digest_why === "") r.digest_why = NO_DIGEST_SCORE;
    this.db.all(
      "UPDATE results SET data = ? WHERE search_id = ? AND paper_id = ?",
      JSON.stringify(r),
      searchId,
      pid,
    );
  }

  private applyDigestStatus(d: Record<string, unknown>, ts: string): void {
    const pid = d.paper_id as string;
    let status = d.status as DigestStatus;
    if (status === "done") {
      // "done" is reported only once the digest itself is stored (PUT), so the
      // browser never sees done and then gets a 404 for the digest
      const stored = this.db.all("SELECT 1 AS x FROM digests WHERE paper_id = ? AND digest IS NOT NULL", pid);
      if (stored.length === 0) status = "digesting";
    }
    const level = d.level === "fulltext" || d.level === "abstract" ? d.level : null;
    const reason = status === "failed" ? (optText(d.reason, 2000) ?? "failed") : null;
    this.db.all(
      `INSERT INTO digests (paper_id, status, level, reason, updated) VALUES (?, ?, ?, ?, ?)
       ON CONFLICT (paper_id) DO UPDATE SET status = excluded.status,
         level = COALESCE(excluded.level, digests.level), reason = excluded.reason, updated = excluded.updated`,
      pid,
      status,
      level,
      reason,
      ts,
    );
  }

  // ------------------------------------------------------------------ storage helpers

  private iso(): string {
    return new Date(this.now()).toISOString();
  }

  private writeSearch(e: Entry): void {
    // create_cmd is written with the row and never changes
    this.db.all(
      `INSERT INTO searches (id, created, status, n_events, snapshot, create_cmd) VALUES (?, ?, ?, ?, ?, ?)
       ON CONFLICT (id) DO UPDATE SET status = excluded.status, n_events = excluded.n_events,
         snapshot = excluded.snapshot`,
      e.search.id,
      e.search.created,
      e.search.status,
      e.n_events,
      JSON.stringify(e.search),
      e.create_cmd,
    );
  }

  /** Write a changed snapshot plus its command atomically, then update memory. */
  private commitSearch(e: Entry, also: () => void): void {
    this.db.transaction(() => {
      this.writeSearch(e);
      also();
    });
    this.searches.set(e.search.id, e);
  }

  /** Queue a command for the runner; returns its cmd_id. */
  private enqueue(kind: CommandKind, searchId: string | null, payload: Record<string, unknown>): number {
    this.lastCmd += 1;
    this.db.all(
      "INSERT INTO commands (cmd_id, kind, search_id, payload, created) VALUES (?, ?, ?, ?, ?)",
      this.lastCmd,
      kind,
      searchId,
      JSON.stringify(payload),
      this.iso(),
    );
    return this.lastCmd;
  }

  private deleteRows(id: string): void {
    for (const table of ["events", "results", "keyword"]) {
      this.db.all(`DELETE FROM ${table} WHERE search_id = ?`, id);
    }
    this.db.all("DELETE FROM searches WHERE id = ?", id);
    // the newest event may have been deleted: keep seq from ever going back
    this.setMeta("seq_floor", String(this.lastSeq));
  }

  private trimEvents(e: Entry): void {
    if (e.n_events <= this.eventsMax) return;
    const drop = e.n_events - this.eventsKeep;
    this.db.all(
      "DELETE FROM events WHERE seq IN (SELECT seq FROM events WHERE search_id = ? ORDER BY seq LIMIT ?)",
      e.search.id,
      drop,
    );
    e.n_events = this.eventsKeep;
  }

  /** Delete acknowledged commands (`acked`: ids up to it), keeping the newest ones for diagnosis. */
  private pruneCommands(acked: number): void {
    const below = acked - ACKED_COMMANDS_KEPT;
    if (below <= this.prunedBelow + 50) return;
    this.db.transaction(() => {
      this.db.all("DELETE FROM commands WHERE cmd_id <= ?", below);
      // whatever is deleted, the next command id stays above every id ever issued
      this.setMeta("cmd_floor", String(this.lastCmd));
    });
    this.prunedBelow = below;
  }

  /** Store a runner's event mark; true when old runner ids were pruned (reload the map). */
  private saveMark(runnerId: string, rseq: number, ts: string): boolean {
    this.db.all(
      `INSERT INTO runner_marks (runner_id, rseq, updated) VALUES (?, ?, ?)
       ON CONFLICT (runner_id) DO UPDATE SET rseq = excluded.rseq, updated = excluded.updated`,
      runnerId,
      rseq,
      ts,
    );
    if (this.marks.has(runnerId) || this.marks.size < RUNNER_MARKS_KEPT) return false;
    // a new runner id: keep it and the most recently active others
    this.db.all(
      `DELETE FROM runner_marks WHERE runner_id <> ? AND runner_id NOT IN
         (SELECT runner_id FROM runner_marks WHERE runner_id <> ? ORDER BY updated DESC, runner_id LIMIT ?)`,
      runnerId,
      runnerId,
      RUNNER_MARKS_KEPT - 1,
    );
    return true;
  }

  private reloadMarks(): void {
    this.marks = new Map(
      this.db.all("SELECT runner_id, rseq FROM runner_marks").map((r) => [String(r.runner_id), asNumber(r.rseq)]),
    );
  }

  /** Count this request against the UTC day; persist every BUDGET_SAVE_EVERY requests or BUDGET_SAVE_MS. */
  private countRequest(): void {
    const now = this.now();
    const day = utcDay(now);
    if (day !== this.budgetDay) {
      this.budgetDay = day;
      this.budgetCount = 0;
      this.budgetSavedCount = 0;
    }
    this.budgetCount += 1;
    if (this.budgetCount - this.budgetSavedCount >= BUDGET_SAVE_EVERY || now - this.budgetSavedAt >= BUDGET_SAVE_MS) {
      this.setMeta("budget", JSON.stringify({ day, requests: this.budgetCount }));
      this.budgetSavedCount = this.budgetCount;
      this.budgetSavedAt = now;
    }
  }

  private setMeta(key: string, value: string): void {
    this.db.all(
      "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
      key,
      value,
    );
  }

  private markBrowser(): void {
    const now = this.now();
    this.lastBrowserAt = now;
    if (now - this.browserSavedAt >= BROWSER_SAVE_MS) {
      this.setMeta("last_browser_at", String(now));
      this.browserSavedAt = now;
    }
  }

  private saveRunner(next: RunnerMeta): void {
    const prev = this.runnerMeta;
    const now = this.now();
    const changed =
      prev === null || prev.runner_id !== next.runner_id || prev.version !== next.version || prev.busy !== next.busy;
    if (changed || now - this.runnerSavedAt >= RUNNER_SAVE_MS) {
      this.setMeta("runner", JSON.stringify(next));
      this.runnerSavedAt = now;
    }
    this.runnerMeta = next;
  }
}

// ------------------------------------------------------------------ pure helpers

function checkEvent(ev: unknown, i: number): CheckedEvent {
  const at = `events[${i}]`;
  if (!isObject(ev)) throw bad(`${at} must be an object.`);
  const rseq = ev.rseq === undefined || ev.rseq === null ? null : int(ev.rseq, `${at}.rseq`, 1);
  const type = oneOf(ev.type, EVENT_TYPES, `${at}.type`);
  let searchId: string | null = null;
  if (ev.search_id !== undefined && ev.search_id !== null) {
    if (!isSearchId(ev.search_id)) throw bad(`${at}.search_id is not a valid search id.`);
    searchId = ev.search_id;
  }
  const d = ev.data;
  if (!isObject(d)) throw bad(`${at}.data must be an object.`);
  const field = (k: string) => `${at}.data.${k}`;
  switch (type) {
    case "status":
      oneOf(d.status, STATUSES, field("status"));
      if (d.message !== undefined) text(d.message, field("message"), 4000);
      if (d.error !== undefined && d.error !== null) text(d.error, field("error"), 4000);
      if (d.lost !== undefined && typeof d.lost !== "boolean") throw bad(`${field("lost")} must be true or false.`);
      break;
    case "spec":
      if (!isObject(d.spec)) throw bad(`${field("spec")} must be an object.`);
      break;
    case "plan":
      int(d.total_batches, field("total_batches"));
      int(d.total_papers, field("total_papers"));
      break;
    case "progress":
      int(d.total_batches, field("total_batches"));
      int(d.done_batches, field("done_batches"));
      break;
    case "batch_started":
    case "batch_retry":
    case "batch_failed":
      int(d.batch_no, field("batch_no"));
      break;
    case "batch_done":
      int(d.batch_no, field("batch_no"));
      if (!Array.isArray(d.results) || d.results.length > 1000) {
        throw bad(`${field("results")} must be a list of at most 1000 results.`);
      }
      break;
    case "keyword_results":
      if (!Array.isArray(d.papers) || d.papers.length > 1000) {
        throw bad(`${field("papers")} must be a list of at most 1000 papers.`);
      }
      break;
    case "digest_status":
      paperId(d.paper_id, field("paper_id"));
      oneOf(d.status, DIGEST_STATUSES, field("status"));
      break;
    case "rescored":
      paperId(d.paper_id, field("paper_id"));
      // null: glm gave no usable score from the digest
      if (d.score !== null) int(d.score, field("score"), 0, 3);
      break;
    case "waiting_slot":
      break;
  }
  return { rseq, search_id: searchId, type, data: d };
}

/** A search the runner has no record of cannot run again: refuse with 409. */
function notLost(s: Search): void {
  if (s.lost) throw conflict(LOST_CONFLICT);
}

function applyStatus(s: Search, d: Record<string, unknown>, ts: string): void {
  // lost: the runner has no record of the search (its database was reset or replaced).
  // The search is failed for good; only a later status of the runner's own (it has the
  // search after all: its old database came back, or a restarted runner reports its
  // review and paused searches) takes the mark away, and the error that came with it,
  // whatever the new status; an error of the new event's own is kept (below).
  const lost = d.lost === true;
  if (lost) s.lost = true;
  else {
    if (s.lost) s.error = null;
    delete s.lost;
  }
  const status: Status = lost ? "failed" : (d.status as Status);
  s.status = status;
  // The runner's own times when it sends them: exact even when an outbox backlog
  // arrives at once. Otherwise the time the hub received the event.
  const nowMs = Date.parse(ts);
  const started = runnerTime(d.started, nowMs);
  // started: the screening began (planning, then glm scoring), not the keyword step,
  // the spec draft or the hours a full screening may wait in review
  if (started !== null) s.started = started;
  else if (SCREENING.includes(status) && s.started === null) s.started = ts;
  s.finished = FINISHED.includes(status) ? (runnerTime(d.finished, nowMs) ?? s.finished ?? ts) : null;
  if (typeof d.error === "string" && d.error !== "") s.error = d.error;
  else if (lost) s.error = LOST_ERROR;
  else if (status === "failed") s.error = optText(d.message, 4000) ?? s.error ?? "The search failed.";
  else if (ACTIVE.includes(status)) s.error = null;
  if (typeof d.can_continue === "boolean") s.can_continue = d.can_continue;
  else s.can_continue = s.mode === "quick" && status === "done" && !readAll(s.progress);
}

/** ISO 8601 date-time with seconds and a zone ("2026-12-03T12:00:00Z", "...+00:00"). */
const ISO_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})$/;

/**
 * A time the runner sent (status data `started` / `finished`), as the hub writes times;
 * null when it is missing, unparseable or more than RUNNER_TIME_AHEAD_MS ahead of `nowMs`.
 */
function runnerTime(v: unknown, nowMs: number): string | null {
  if (typeof v !== "string" || !ISO_TIME.test(v)) return null;
  const ms = Date.parse(v);
  if (!Number.isFinite(ms) || ms > nowMs + RUNNER_TIME_AHEAD_MS) return null;
  return new Date(ms).toISOString();
}

function readAll(p: Progress | null): boolean {
  return p !== null && p.total_batches > 0 && p.done_batches >= p.total_batches;
}

function planProgress(s: Search, d: Record<string, unknown>): Progress {
  const prev = s.progress;
  return {
    total_batches: d.total_batches as number,
    done_batches: prev?.done_batches ?? 0,
    failed_batches: prev?.failed_batches ?? 0,
    total_papers: d.total_papers as number,
    read_papers: prev?.read_papers ?? 0,
    quick_batches: s.mode === "quick" && typeof d.quick_batches === "number" ? d.quick_batches : null,
    relevant: prev?.relevant ?? { "1": 0, "2": 0, "3": 0 },
    eta_s: prev?.eta_s ?? null,
    rate_batches_per_min: prev?.rate_batches_per_min ?? null,
    random_read: prev?.random_read ?? 0,
    random_relevant: prev?.random_relevant ?? 0,
  };
}

function normalizeResult(raw: unknown, batchNo: number, fallbackInput: "abstract" | "title"): Result | null {
  if (!isObject(raw) || !isObject(raw.paper)) return null;
  const paper = raw.paper;
  if (!isPaperId(paper.id) || typeof paper.title !== "string") return null;
  const score = raw.score;
  if (score !== 1 && score !== 2 && score !== 3) return null;
  return {
    paper: paper as unknown as PaperMeta,
    score,
    variants: Array.isArray(raw.variants) ? raw.variants.filter((v) => typeof v === "string").slice(0, 50) : [],
    why: optText(raw.why, 4000, "") ?? "",
    batch_no: Number.isInteger(raw.batch_no) ? (raw.batch_no as number) : batchNo,
    input: raw.input === "title" || raw.input === "abstract" ? raw.input : fallbackInput,
  };
}
