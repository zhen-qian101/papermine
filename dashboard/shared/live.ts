// Live topic search: data shapes shared by the Worker/Durable Object and the SPA.
// Mirrors docs/live-search.md §4 and §6 (the Python runner emits the same JSON).
// Types only — no runtime code, so both tsconfig.app.json and tsconfig.worker.json
// can include this directory.

export type Mode = "quick" | "full";

export type Status =
  | "queued"
  | "keyword"
  | "drafting"
  | "review"
  | "planning"
  | "scoring"
  | "paused"
  | "stopped"
  | "done"
  | "failed";

export interface PaperMeta {
  id: string;
  title: string;
  /** At most 6 names. */
  authors: string[];
  venue: string;
  year: number | null;
  url: string | null;
  /** At most 1200 characters; null when the corpus has no abstract. */
  abstract: string | null;
  title_only: boolean;
}

export interface SpecVariant {
  /** "V0", "V1", ... in order; V0 is the core topic. */
  id: string;
  label: string;
  inclusion: string;
  exclusion: string;
}

export interface Spec {
  label: string;
  rewritten_query: string;
  description: string;
  core_definition: string;
  guard: string;
  interpretation_notes: string[];
  variants: SpecVariant[];
  rubric: { "3": string; "2": string; "1": string; "0": string };
  near_misses: string[];
  /** Search phrases. They only order the reading queue; glm decides relevance. */
  keywords: string[];
}

export interface Progress {
  total_batches: number;
  done_batches: number;
  failed_batches: number;
  total_papers: number;
  read_papers: number;
  /** Batches a quick search reads before it stops (null for a full screening). */
  quick_batches: number | null;
  relevant: { "1": number; "2": number; "3": number };
  eta_s: number | null;
  rate_batches_per_min: number | null;
  /** Papers read in fully random batches, and how many of them glm found relevant. */
  random_read: number;
  random_relevant: number;
}

export interface Search {
  id: string;
  query: string;
  mode: Mode;
  status: Status;
  spec: Spec | null;
  progress: Progress | null;
  error: string | null;
  /** A finished quick search that can continue into the full screening. */
  can_continue: boolean;
  created: string;
  updated: string;
  /**
   * When the screening began: the first `planning` or `scoring` status (the keyword
   * step, the spec draft and the wait in review are not counted). Set once from the hub's
   * receive time; a usable `started` in a runner status event replaces it (docs §6).
   */
  started: string | null;
  /** When the search became done, stopped or failed; null while it can still run. */
  finished: string | null;
  /**
   * The runner has no record of this search (its database was reset or replaced):
   * status is `failed`, `error` says so, and resume / start answer 409. Results so far
   * are kept. Present (true) only on such a search; a later status the runner sends for
   * the search (it has it after all) removes it.
   */
  lost?: boolean;
}

/** `lost` is present (true) only on a lost search. */
export type SearchSummary = Pick<
  Search,
  "id" | "query" | "mode" | "status" | "progress" | "can_continue" | "created" | "updated" | "error" | "lost"
> & { label: string | null };

export interface Result {
  paper: PaperMeta;
  score: 1 | 2 | 3;
  variants: string[];
  why: string;
  batch_no: number;
  input: "abstract" | "title";
  /**
   * Re-score by glm from the paper's 8-aspect digest, when one was made in this search.
   * null: glm gave no usable score from the digest (`digest_why` says why).
   */
  digest_score?: 0 | 1 | 2 | 3 | null;
  digest_why?: string;
}

export interface LiveEvent {
  seq: number;
  search_id: string | null;
  type: LiveEventType;
  data: unknown;
  ts: string;
}

export type LiveEventType =
  | "status"
  | "keyword_results"
  | "spec"
  | "plan"
  | "batch_started"
  | "batch_done"
  | "batch_retry"
  | "batch_failed"
  | "progress"
  | "digest_status"
  | "rescored"
  | "waiting_slot";

export interface StatusEvent {
  status: Status;
  message?: string;
  error?: string;
  /**
   * The runner's own times (ISO 8601 UTC), sent whenever the engine has set them. The
   * hub prefers them to the time it received the event (exact after an outbox backlog),
   * unless they cannot be parsed or are more than 5 minutes ahead of its clock.
   */
  started?: string;
  finished?: string;
  /**
   * The runner has no record of this search (sent with status "failed" and the reason
   * in `error`). The hub marks the search lost (Search.lost) and applies status failed
   * whatever `status` says. Must be a boolean when present.
   */
  lost?: boolean;
}
export interface KeywordResultsEvent { papers: PaperMeta[]; total_matches: number }
export interface SpecEvent { spec: Spec; seconds: number }
export interface PlanEvent {
  total_batches: number;
  total_papers: number;
  quick_batches: number;
  title_batches: number;
  random_batches: number;
  head_fraction: number;
  seed: number;
}
export type BatchKind = "mixed" | "head" | "random" | "title";
export interface BatchStartedEvent { batch_no: number; kind: BatchKind; wave: string; n: number }
export interface BatchDoneEvent {
  batch_no: number;
  kind: BatchKind;
  n: number;
  seconds: number;
  /** Score >= 1 only. */
  results: Result[];
  zeros: number;
}
export interface BatchRetryEvent { batch_no: number; attempt: number; wait_s: number; reason: string }
export interface BatchFailedEvent { batch_no: number; reason: string }
export type DigestStatus = "queued" | "fetching" | "digesting" | "done" | "failed";
export interface DigestStatusEvent {
  paper_id: string;
  status: DigestStatus;
  level?: "fulltext" | "abstract";
  reason?: string;
  seconds?: number;
}
/** score null: glm gave no usable score from the digest, even on a second try; `why` says so. */
export interface RescoredEvent { paper_id: string; score: 0 | 1 | 2 | 3 | null; why: string }
export interface WaitingSlotEvent { seconds: number }

// ---------------------------------------------------------------- browser API (§4.1)

export interface RunnerState {
  online: boolean;
  last_seen: string | null;
  version: string | null;
  busy: boolean;
  slot: string;
}

/**
 * Requests the hub handled today (UTC, browser + runner). Past `soft_limit` the hub
 * saves requests (`saver`): the runner polls slowly unless commands are waiting, and
 * the page slows its event polling until 00:00 UTC.
 */
export interface BudgetState {
  /** "YYYY-MM-DD" (UTC) */
  day: string;
  requests: number;
  soft_limit: number;
  saver: boolean;
}

export interface StateResponse {
  runner: RunnerState;
  searches: SearchSummary[];
  digests: { queued: number; running: number };
  /** Absent from hubs older than the request budget guard. */
  budget?: BudgetState;
}

export interface CreateSearchRequest { query: string; mode: Mode }
export interface CreateSearchResponse { id: string }

export interface SearchResponse {
  search: Search;
  /**
   * The first page of results, best first (score, then paper id): at most 5,000 and
   * about 10M characters of JSON. `results_next` says whether more follow.
   */
  results: Result[];
  keyword: PaperMeta[];
  /** BM25 match count behind `keyword` (null before the keyword step). */
  keyword_total?: number | null;
  last_seq: number;
  /** Results stored for the search (score >= 1), all pages. Absent from older hubs. */
  results_total?: number;
  /**
   * null when `results` holds every result; else the `after` value for
   * GET /searches/:id/results?after=<results_next>. Absent from older hubs.
   */
  results_next?: string | null;
}

/** GET /searches/:id/results?after=<results_next>&limit=<1..5000>: the next page. */
export interface ResultsPageResponse {
  results: Result[];
  results_total: number;
  results_next: string | null;
}

export interface EventsResponse { events: LiveEvent[]; last_seq: number }

export type ControlAction = "pause" | "resume" | "stop" | "continue_full";

export interface DigestRequest { paper_ids: string[]; search_id?: string }
export interface DigestStatusItem {
  paper_id: string;
  status: DigestStatus;
  level?: "fulltext" | "abstract";
  updated: string;
}

/** Topic-neutral 8-aspect digest (papermine/llm/digest.py). Open-ended on purpose:
 * the UI renders known aspects and ignores unknown keys. */
export interface Digest {
  [aspect: string]: unknown;
}

export interface DigestResponse {
  paper_id: string;
  digest: Digest;
  meta: Record<string, unknown>;
}

// ---------------------------------------------------------------- runner API (§4.2)

export type CommandKind =
  | "search.create"
  | "search.start"
  | "search.spec"
  | "search.control"
  | "search.delete"
  | "digest.request";

export interface Command {
  cmd_id: number;
  kind: CommandKind;
  search_id?: string;
  payload: Record<string, unknown>;
}

export interface PollRequest {
  runner_id: string;
  version: string;
  /**
   * The runner is working on a search. A busy runner that would poll cold (15 s) is
   * answered with poll_ms 5000 instead, except in saver mode.
   */
  busy: boolean;
  after_cmd: number;
  /**
   * The `hub_id` this runner last stored for the hub URL; omitted when it has none.
   * `after_cmd` acknowledges commands only when this equals the hub's own id.
   */
  hub_id?: string;
}
export interface PollResponse {
  commands: Command[];
  /**
   * 1500 while hot (commands in this answer, or a watching browser), else 5000 when the
   * request said busy, else 15000. In saver mode only commands make it 1500, else 15000.
   */
  poll_ms: number;
  /**
   * The highest command id this hub has ever issued (0 if none). Ids never restart,
   * so a runner cursor above it means the hub's storage was reset.
   */
  max_cmd_id: number;
  /**
   * This hub's storage id: random, made once and kept in its storage, so it changes
   * only when the storage is wiped. A runner that sees it change knows the hub was reset.
   */
  hub_id: string;
  /**
   * Unfinished searches (not done, stopped or failed) the runner must already have:
   * their search.create cmd_id is at or below the request's after_cmd. Oldest first, at
   * most 200. [] unless the request carried this hub's own hub_id. A runner with no
   * record of one of them reports it lost (StatusEvent.lost). An older hub sends no
   * open_ids (read it as []).
   */
  open_ids: string[];
}
export interface RunnerEventsRequest {
  /** With `rseq` on the events: the hub skips events it already stored for this runner. */
  runner_id?: string;
  events: {
    /** The runner's outbox sequence number (>= 1, strictly increasing per runner). */
    rseq?: number;
    search_id?: string | null;
    type: LiveEventType;
    data: unknown;
  }[];
}
export interface RunnerEventsResponse {
  ok: true;
  last_seq: number;
  /** events for a search the hub does not have (deleted): not stored */
  ignored?: number;
  /** The distinct search ids of those ignored events (at most 200); [] when none. */
  ignored_ids: string[];
  /** malformed results / keyword papers left out */
  skipped?: number;
  /** events at or below the runner's high-water mark: stored before, skipped */
  duplicates?: number;
}
