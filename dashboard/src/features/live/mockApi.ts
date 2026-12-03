// DEV ONLY: a simulated live-search hub so the page can be checked without the Worker
// or the runner: `VITE_LIVE_MOCK=1 npm run dev`. api.ts imports this module only when
// import.meta.env.DEV is true, so production builds never contain it.
//
// It follows docs/live-search.md §4.1/§6: searches move through keyword -> drafting ->
// (review) -> planning -> scoring with the same events the runner emits, about ten
// times faster than glm (one batch every ~2.5 s). Papers, authors and venues are
// synthetic (titles are built from the query words); urls point at example.org.
// Add ?mock_offline=1 to the page URL to see the runner-offline state, ?mock_lost=1 for
// the runner losing its searches (docs/live-search.md, lost searches: its database was reset): every search it has
// not finished turns failed with `lost: true`, and a paused full screening is seeded for it.
import type {
  BatchKind, ControlAction, DigestStatus, LiveEvent, LiveEventType, Mode, PaperMeta, Progress, Result, Search, SearchSummary, Spec,
} from "../../../shared/live.ts";
import { LiveApiError, type LiveApi } from "./client.ts";
import { LOST_TEXT } from "./model.ts";

const BATCH_MS = 2500;
/** The hub's 409 reason for resume, continue, start and spec edits on a lost search. */
const LOST_CONFLICT = "The runner no longer has this search; start a new search.";
const TOTAL_PAPERS = 57_899;
const TOTAL_BATCHES = 865;
const QUICK_BATCHES = 12;

interface MockSearch {
  search: Search;
  results: Map<string, Result>;
  keyword: PaperMeta[];
  pool: PaperMeta[];
  timer: ReturnType<typeof setTimeout> | null;
  /** next batch to read (1-based) */
  next: number;
  pauseRequested: boolean;
  stopRequested: boolean;
  rng: () => number;
}

interface MockDigest { status: DigestStatus; level?: "fulltext" | "abstract"; updated: string; searchId: string | null; paper: PaperMeta | null }

let seq = 0;
const events: LiveEvent[] = [];
const searches = new Map<string, MockSearch>();
const digests = new Map<string, MockDigest>();
const digestQueue: string[] = [];
let digestBusy = false;

// ---------------------------------------------------------------- helpers

function mulberry32(start: number): () => number {
  let a = start >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const hash = (s: string) => [...s].reduce((h, c) => (Math.imul(h, 31) + c.charCodeAt(0)) >>> 0, 7);
const pick = <T,>(rng: () => number, xs: readonly T[]): T => xs[Math.floor(rng() * xs.length)];
const iso = (t = Date.now()) => new Date(t).toISOString();
const delay = <T,>(v: T) => new Promise<T>((r) => setTimeout(() => r(v), 80 + Math.random() * 120));
const titleCase = (s: string) => s.replace(/\s+/g, " ").trim().replace(/\b\w/g, (c) => c.toUpperCase());

function emit(searchId: string | null, type: LiveEventType, data: unknown): void {
  seq += 1;
  events.push({ seq, search_id: searchId, type, data, ts: iso() });
}

const VENUES = ["ACL 2026", "EMNLP 2025", "NAACL 2025", "NeurIPS 2025", "ICLR 2026", "ICML 2026", "COLM 2025", "TACL 2026", "EMNLP 2025 Findings"];
const FIRST = ["Ana", "Wei", "Priya", "Jonas", "Mei", "Omar", "Lucía", "Kenji", "Sara", "Tomás", "Ines", "Ravi", "Hana", "Leo"];
const LAST = ["Rivera", "Chen", "Natarajan", "Weber", "Tanaka", "Haddad", "García", "Sato", "Lindqvist", "Costa", "Moreau", "Iyer", "Kim", "Novak"];
const PATTERNS = [
  (t: string, m: string) => `${m} for ${t}`,
  (t: string, m: string) => `Rethinking ${t}: ${m} at Scale`,
  (t: string, m: string) => `${titleCase(t)} Benchmark: Measuring ${m}`,
  (t: string, m: string) => `When Does ${m} Help ${titleCase(t)}?`,
  (t: string, m: string) => `A Survey of ${m} in ${titleCase(t)}`,
  (t: string, m: string) => `${m}-Guided ${titleCase(t)} with Small Models`,
];
const METHODS = ["Retrieval Augmentation", "Self-Verification", "Contrastive Training", "Program Synthesis", "Preference Optimisation", "Chain-of-Thought Distillation", "Graph Reasoning", "Multi-Agent Debate", "Curriculum Learning", "Uncertainty Calibration"];
const OFF_TOPIC = ["Efficient Tokenisation for Low-Resource Languages", "Speech Translation with Discrete Units", "Diffusion Models for Protein Design", "Sparse Attention for Long Documents", "Emotion Recognition in Conversations", "Image Captioning with Grounded Objects"];

function makePool(query: string, rng: () => number, n: number): PaperMeta[] {
  const topic = query.toLowerCase().replace(/\s+/g, " ").trim().slice(0, 60);
  return Array.from({ length: n }, (_, i) => {
    const on = rng() < 0.55;
    const title = on ? pick(rng, PATTERNS)(topic, pick(rng, METHODS)) : `${pick(rng, OFF_TOPIC)}${rng() < 0.5 ? "" : `: ${pick(rng, METHODS)}`}`;
    const titleOnly = rng() < 0.12;
    const authors = Array.from({ length: 2 + Math.floor(rng() * 5) }, () => `${pick(rng, FIRST)} ${pick(rng, LAST)}`);
    const venue = pick(rng, VENUES);
    return {
      id: `mock-${hash(query).toString(36)}-${i}`,
      title,
      authors,
      venue,
      year: Number(/\d{4}/.exec(venue)?.[0] ?? 2026),
      url: `https://example.org/paper/${i}`,
      abstract: titleOnly ? null : `We study ${on ? topic : "a related problem"} and propose ${pick(rng, METHODS).toLowerCase()} to address it. Experiments on three benchmarks show consistent gains over strong baselines, and an analysis of failure cases points to open problems. (Simulated abstract from the dev mock.)`,
      title_only: titleOnly,
    };
  });
}

function makeSpec(query: string): Spec {
  const t = query.trim();
  return {
    label: titleCase(t).slice(0, 80),
    rewritten_query: `Research on ${t}, including methods, benchmarks and analyses`,
    description: `Papers whose main subject is ${t}: new methods, datasets, evaluations or analyses of it.`,
    core_definition: `The paper proposes, evaluates or analyses ${t} as its main contribution.`,
    guard: `The paper must study ${t} itself, not only mention it as background.`,
    interpretation_notes: [`“${t}” is read as a research topic, not as a single system name.`, "Surveys count when they focus on the topic."],
    variants: [
      { id: "V0", label: "Core topic", inclusion: `Directly about ${t}.`, exclusion: "Only a passing mention." },
      { id: "V1", label: "Benchmarks and evaluation", inclusion: `New datasets or evaluation protocols for ${t}.`, exclusion: "Generic benchmarks." },
      { id: "V2", label: "Methods and training", inclusion: `Methods that improve ${t}.`, exclusion: "Unrelated training tricks." },
      { id: "V3", label: "Analyses and failure modes", inclusion: `Studies of where ${t} fails.`, exclusion: "Opinion pieces without evidence." },
    ],
    rubric: { "3": `Core: ${t} is the main contribution.`, "2": "A variant: adjacent task or a method evaluated on the topic.", "1": "Tangential: could transfer.", "0": "Not relevant." },
    near_misses: ["Papers that only cite the topic in related work"],
    keywords: t.split(/\s+/).filter((w) => w.length > 3).slice(0, 6),
  };
}

function emptyProgress(mode: Mode): Progress {
  return {
    total_batches: TOTAL_BATCHES, done_batches: 0, failed_batches: 0, total_papers: TOTAL_PAPERS, read_papers: 0,
    quick_batches: mode === "quick" ? QUICK_BATCHES : null, relevant: { "1": 0, "2": 0, "3": 0 },
    eta_s: null, rate_batches_per_min: null, random_read: 0, random_relevant: 0,
  };
}

function setStatus(m: MockSearch, status: Search["status"], message?: string): void {
  m.search = { ...m.search, status, updated: iso(), finished: status === "done" || status === "stopped" || status === "failed" ? iso() : null };
  if (status === "done") m.search.can_continue = m.search.mode === "quick";
  else if (status !== "stopped") m.search.can_continue = false;
  emit(m.search.id, "status", { status, ...(message ? { message } : {}) });
}

// ---------------------------------------------------------------- the simulated runner

function after(m: MockSearch, ms: number, fn: () => void): void {
  if (m.timer) clearTimeout(m.timer);
  m.timer = setTimeout(() => { m.timer = null; if (searches.has(m.search.id)) fn(); }, ms);
}

function beginSearch(m: MockSearch): void {
  after(m, 400, () => {
    setStatus(m, "keyword");
    after(m, 900, () => {
      m.keyword = m.pool.filter((p) => /for|benchmark|survey|rethinking|when/i.test(p.title)).slice(0, 40);
      emit(m.search.id, "keyword_results", { papers: m.keyword, total_matches: 412 });
      setStatus(m, "drafting");
      // the first draft waits a moment for the shared glm slot, like a busy runner would
      after(m, 600, () => {
        emit(m.search.id, "waiting_slot", { seconds: 3 });
        after(m, 2400, () => {
          m.search.spec = makeSpec(m.search.query);
          emit(m.search.id, "spec", { spec: m.search.spec, seconds: 24 });
          if (m.search.mode === "full") setStatus(m, "review");
          else plan(m);
        });
      });
    });
  });
}

function plan(m: MockSearch): void {
  setStatus(m, "planning");
  after(m, 800, () => {
    m.search.progress = emptyProgress(m.search.mode);
    m.search.started = iso();
    emit(m.search.id, "plan", { total_batches: TOTAL_BATCHES, total_papers: TOTAL_PAPERS, quick_batches: QUICK_BATCHES, title_batches: 101, random_batches: 86, head_fraction: 0.5, seed: 7 });
    emit(m.search.id, "progress", m.search.progress);
    setStatus(m, "scoring");
    nextBatch(m);
  });
}

const kindOf = (no: number): BatchKind => (no % 10 === 0 ? "random" : no % 9 === 0 ? "title" : "mixed");

function nextBatch(m: MockSearch): void {
  const p = m.search.progress;
  if (!p) return;
  const target = m.search.mode === "quick" && p.quick_batches ? p.quick_batches : p.total_batches;
  if (m.stopRequested) { m.stopRequested = false; setStatus(m, "stopped"); return; }
  if (m.pauseRequested) { m.pauseRequested = false; setStatus(m, "paused"); return; }
  if (m.next > target) { setStatus(m, "done"); return; }
  const no = m.next;
  const kind = kindOf(no);
  const n = kind === "title" ? 120 : 60;
  emit(m.search.id, "batch_started", { batch_no: no, kind, wave: no <= QUICK_BATCHES ? "head" : "tail", n });
  const retry = no === 5;
  // its own timer: `after` keeps one per search and would cancel it
  if (retry) setTimeout(() => { if (searches.has(m.search.id)) emit(m.search.id, "batch_retry", { batch_no: no, attempt: 2, wait_s: 3, reason: "glm busy (HTTP 429)" }); }, 900);
  after(m, BATCH_MS + (retry ? 3000 : 0) + Math.random() * 800, () => finishBatch(m, no, kind, n));
}

function finishBatch(m: MockSearch, no: number, kind: BatchKind, n: number, chain = true): void {
  const p = m.search.progress;
  if (!p) return;
  const early = no <= QUICK_BATCHES;
  const hits = kind === "random" ? Math.floor(m.rng() * 3) : Math.floor(m.rng() * (early ? 7 : 3));
  const results: Result[] = [];
  for (let i = 0; i < hits; i++) {
    const paper = m.pool[Math.floor(m.rng() * m.pool.length)];
    if (m.results.has(paper.id)) continue;
    const r = m.rng();
    const score = (early ? (r < 0.25 ? 3 : r < 0.6 ? 2 : 1) : r < 0.08 ? 3 : r < 0.35 ? 2 : 1) as 1 | 2 | 3;
    const res: Result = {
      paper,
      score,
      variants: ["V0", "V1", "V2", "V3"].filter(() => m.rng() < 0.4).slice(0, 2).concat(score === 3 ? ["V0"] : []).filter((v, j, a) => a.indexOf(v) === j),
      why: score === 3 ? "Directly studies the topic and proposes a new method with a focused evaluation." : score === 2 ? "Evaluates a related setting; the method could apply to the topic." : "Mentions the topic as one of several applications.",
      batch_no: no,
      input: paper.title_only ? "title" : "abstract",
    };
    m.results.set(paper.id, res);
    results.push(res);
  }
  const prog: Progress = {
    ...p,
    done_batches: p.done_batches + 1,
    read_papers: p.read_papers + n,
    relevant: {
      "1": p.relevant["1"] + results.filter((r) => r.score === 1).length,
      "2": p.relevant["2"] + results.filter((r) => r.score === 2).length,
      "3": p.relevant["3"] + results.filter((r) => r.score === 3).length,
    },
    random_read: p.random_read + (kind === "random" ? n : 0),
    random_relevant: p.random_relevant + (kind === "random" ? results.length : 0),
    rate_batches_per_min: 2.1,
  };
  const target = m.search.mode === "quick" && prog.quick_batches ? prog.quick_batches : prog.total_batches;
  prog.eta_s = Math.max(0, (target - prog.done_batches) * 29);
  m.search.progress = prog;
  m.next = no + 1;
  emit(m.search.id, "batch_done", { batch_no: no, kind, n, seconds: 26 + Math.round(m.rng() * 9), results, zeros: n - results.length });
  emit(m.search.id, "progress", prog);
  if (chain) nextBatch(m);
}

function pumpDigests(): void {
  if (digestBusy) return;
  const id = digestQueue.shift();
  if (!id) return;
  const d = digests.get(id);
  if (!d) { pumpDigests(); return; }
  digestBusy = true;
  const step = (status: DigestStatus, ms: number, then: () => void) => setTimeout(() => {
    d.status = status;
    d.updated = iso();
    emit(d.searchId, "digest_status", { paper_id: id, status, ...(status === "done" ? { level: d.level, seconds: 41 } : {}) });
    then();
  }, ms);
  d.level = hash(id) % 3 === 0 ? "abstract" : "fulltext";
  step("fetching", 600, () => step("digesting", 1200, () => step("done", 2500, () => {
    const m = d.searchId ? searches.get(d.searchId) : undefined;
    const r = m?.results.get(id);
    if (m && r) {
      const score = Math.max(0, Math.min(3, r.score + (hash(id) % 3) - 1)) as 0 | 1 | 2 | 3;
      const why = score >= r.score ? "The full text confirms the abstract: the topic is the main contribution." : "The full text shows the topic is only a side experiment.";
      m.results.set(id, { ...r, digest_score: score, digest_why: why });
      emit(m.search.id, "rescored", { paper_id: id, score, why });
    }
    digestBusy = false;
    pumpDigests();
  })));
}

function digestDoc(id: string, d: MockDigest): Record<string, unknown> {
  const t = d.paper?.title ?? id;
  return {
    tldr: `${t} proposes a method, evaluates it on three benchmarks and reports consistent gains. (Simulated digest.)`,
    paper_type: "method",
    research_areas: ["natural language processing", "evaluation"],
    task: { text: "Given an input text, decide whether the claim it makes is supported, and explain why.", evidence: "We formulate the task as three-way classification with rationales.", check: "exact" },
    contribution: { text: "A new training objective and a benchmark split that controls for leakage.", evidence: "Our main contribution is a leakage-controlled split.", check: "exact" },
    datasets: { items: ["SciFact (existing)", "A new 2k-example test set (new)"], evidence: "We evaluate on SciFact and our new test set.", check: "approx" },
    methodology: { text: "Fine-tunes a 7B model with the new objective; retrieval uses BM25 over abstracts.", evidence: "We fine-tune with the objective in Eq. 3.", check: "exact" },
    baselines: { items: ["BM25 + NLI", "GPT-4o zero-shot", "MultiVerS"], evidence: "We compare against three baselines.", check: "exact" },
    metrics: { items: ["macro-F1", "rationale F1"], evidence: "We report macro-F1.", check: "exact" },
    results: { text: "+4.1 macro-F1 over the strongest baseline; gains shrink on the new split.", evidence: "improves macro-F1 by 4.1 points", check: "approx" },
    limitations: { text: "English only; the new test set is small.", evidence: "Our study is limited to English sources.", check: "missing" },
    key_references: [{ title: "Fact or Fiction: Verifying Scientific Claims", year: 2020, why: "task definition and dataset" }, { title: "MultiVerS", year: 2022, why: "main baseline" }],
  };
}

// ---------------------------------------------------------------- seed: one finished quick search

function seed(): void {
  if (searches.size) return;
  if (new URLSearchParams(location.search).has("mock_lost")) seedPaused();
  const q = "evaluating retrieval-augmented generation";
  const m = newSearch(q, "quick", Date.now() - 50 * 60_000);
  m.keyword = m.pool.slice(0, 30);
  m.search.spec = makeSpec(q);
  m.search.progress = emptyProgress("quick");
  m.search.started = iso(Date.now() - 49 * 60_000);
  const before = events.length;
  for (let no = 1; no <= QUICK_BATCHES; no++) finishBatch(m, no, kindOf(no), kindOf(no) === "title" ? 120 : 60, false);
  events.length = before; // the seed has no event history: its snapshot carries everything
  m.search.status = "done";
  m.search.can_continue = true;
  m.search.finished = iso(Date.now() - 43 * 60_000);
  const top = [...m.results.values()].sort((a, b) => b.score - a.score)[0];
  if (top) {
    digests.set(top.paper.id, { status: "done", level: "fulltext", updated: iso(), searchId: m.search.id, paper: top.paper });
    m.results.set(top.paper.id, { ...top, digest_score: top.score, digest_why: "The full text confirms the abstract: the topic is the main contribution." });
  }
}

/** A full screening paused at batch 40, for mock_lost to lose. */
function seedPaused(): void {
  const m = newSearch("scientific claim verification with tables and charts", "full", Date.now() - 3 * 3600_000);
  m.keyword = m.pool.slice(0, 30);
  m.search.spec = makeSpec(m.search.query);
  m.search.progress = emptyProgress("full");
  m.search.started = iso(Date.now() - 3 * 3600_000 + 60_000);
  const before = events.length;
  for (let no = 1; no <= 40; no++) finishBatch(m, no, kindOf(no), kindOf(no) === "title" ? 120 : 60, false);
  events.length = before;
  m.search.status = "paused";
}

/** mock_lost: the runner reports every search it has not finished as lost (docs/live-search.md, lost searches), like after a database reset. */
function loseOpenSearches(): void {
  for (const m of searches.values()) {
    const s = m.search;
    if (s.lost || s.status === "done" || s.status === "stopped" || s.status === "failed") continue;
    if (m.timer) clearTimeout(m.timer);
    m.timer = null;
    m.search = { ...s, status: "failed", error: LOST_TEXT, lost: true, can_continue: false, updated: iso(), finished: iso() };
    emit(s.id, "status", { status: "failed", error: LOST_TEXT, lost: true });
  }
}

function newSearch(query: string, mode: Mode, created = Date.now()): MockSearch {
  const id = `s${(Date.now() + Math.floor(Math.random() * 1e6)).toString(36)}`;
  const rng = mulberry32(hash(query + id));
  const m: MockSearch = {
    search: {
      id, query, mode, status: "queued", spec: null, progress: null, error: null, can_continue: false,
      created: iso(created), updated: iso(created), started: null, finished: null,
    },
    results: new Map(), keyword: [], pool: makePool(query, rng, 400), timer: null, next: 1, pauseRequested: false, stopRequested: false, rng,
  };
  searches.set(id, m);
  return m;
}

const summary = (m: MockSearch): SearchSummary => ({
  id: m.search.id, query: m.search.query, mode: m.search.mode, status: m.search.status, progress: m.search.progress, can_continue: m.search.can_continue,
  created: m.search.created, updated: m.search.updated, error: m.search.error, label: m.search.spec?.label ?? null,
  ...(m.search.lost ? { lost: true } : {}),
});

function get(id: string): MockSearch {
  const m = searches.get(id);
  if (!m) throw new LiveApiError("not-found", 404, "No such search.");
  return m;
}

// ---------------------------------------------------------------- the API

export function createMockApi(): LiveApi {
  seed();
  return {
    state: () => {
      const params = new URLSearchParams(location.search);
      const offline = params.has("mock_offline");
      const saver = params.has("mock_saver");
      if (params.has("mock_lost")) loseOpenSearches();
      const all = [...searches.values()].sort((a, b) => b.search.created.localeCompare(a.search.created));
      const busy = all.some((m) => m.search.status === "scoring" || m.search.status === "drafting");
      const queued = [...digests.values()].filter((d) => d.status === "queued").length;
      const running = [...digests.values()].filter((d) => d.status === "fetching" || d.status === "digesting").length;
      return delay({
        runner: { online: !offline, last_seen: iso(Date.now() - (offline ? 26 * 60_000 : 2_000)), version: "mock", busy, slot: "max_concurrency=1" },
        searches: all.map(summary),
        digests: { queued, running },
        budget: { day: new Date().toISOString().slice(0, 10), requests: saver ? 61_234 : 4_321, soft_limit: 60_000, saver },
      });
    },
    createSearch: (req) => {
      const q = req.query.trim();
      if (q.length < 3 || q.length > 500) return Promise.reject(new LiveApiError("bad-request", 400, "The query needs 3 to 500 characters."));
      const m = newSearch(q, req.mode);
      emit(m.search.id, "status", { status: "queued" });
      beginSearch(m);
      return delay({ id: m.search.id });
    },
    search: (id) => {
      try {
        const m = get(id);
        const own = events.filter((e) => e.search_id === id || e.search_id === null);
        // one page holds every result here (the hub pages past 5,000)
        return delay({
          search: { ...m.search }, results: [...m.results.values()], keyword: m.keyword, last_seq: own.length ? own[own.length - 1].seq : seq,
          results_total: m.results.size, results_next: null,
        });
      } catch (e) { return Promise.reject(e); }
    },
    results: (id) => {
      try {
        const m = get(id);
        return delay({ results: [], results_total: m.results.size, results_next: null });
      } catch (e) { return Promise.reject(e); }
    },
    events: (id, afterSeq) => {
      if (!searches.has(id)) return Promise.reject(new LiveApiError("not-found", 404, "No such search."));
      const out = events.filter((e) => e.seq > afterSeq && (e.search_id === id || e.search_id === null)).slice(0, 500);
      return delay({ events: out, last_seq: out.length ? out[out.length - 1].seq : Math.max(afterSeq, 0) });
    },
    patchSpec: (id, spec) => {
      try {
        const m = get(id);
        if (m.search.lost) throw new LiveApiError("conflict", 409, LOST_CONFLICT);
        if (m.search.status !== "review") throw new LiveApiError("conflict", 409, "The spec can only change during review.");
        m.search.spec = spec;
        emit(id, "spec", { spec, seconds: 0 });
        return delay({ ok: true });
      } catch (e) { return Promise.reject(e); }
    },
    start: (id, spec) => {
      try {
        const m = get(id);
        if (m.search.lost) throw new LiveApiError("conflict", 409, LOST_CONFLICT);
        if (m.search.status !== "review") throw new LiveApiError("conflict", 409, "Only a search in review can start.");
        if (spec) m.search.spec = spec;
        setStatus(m, "queued");
        after(m, 1200, () => plan(m));
        return delay({ ok: true });
      } catch (e) { return Promise.reject(e); }
    },
    control: (id, action: ControlAction) => {
      try {
        const m = get(id);
        const s = m.search.status;
        if (m.search.lost && (action === "resume" || action === "continue_full")) throw new LiveApiError("conflict", 409, LOST_CONFLICT);
        if (action === "pause" && s === "scoring") m.pauseRequested = true;
        else if (action === "stop" && s === "scoring") m.stopRequested = true;
        else if (action === "stop" && s !== "done" && s !== "stopped" && s !== "failed") { if (m.timer) clearTimeout(m.timer); setStatus(m, "stopped"); }
        else if (action === "resume" && (s === "paused" || s === "stopped" || s === "failed")) { setStatus(m, "scoring"); after(m, 1500, () => nextBatch(m)); }
        else if (action === "continue_full" && s === "done" && m.search.mode === "quick") {
          m.search.mode = "full";
          if (m.search.progress) m.search.progress = { ...m.search.progress, quick_batches: null };
          setStatus(m, "scoring");
          emit(id, "progress", m.search.progress);
          after(m, 1500, () => nextBatch(m));
        } else throw new LiveApiError("conflict", 409, `Cannot ${action} a search that is ${s}.`);
        return delay({ ok: true });
      } catch (e) { return Promise.reject(e); }
    },
    remove: (id) => {
      const m = searches.get(id);
      if (m?.timer) clearTimeout(m.timer);
      searches.delete(id);
      return delay({ ok: true });
    },
    requestDigests: (req) => {
      const ids = req.paper_ids.slice(0, 50);
      let queued = 0;
      for (const id of ids) {
        if (digests.get(id)?.status === "done") continue;
        const m = req.search_id ? searches.get(req.search_id) : undefined;
        const paper = m?.results.get(id)?.paper ?? null;
        // like the hub: a digest asked for in a lost search is not linked to it (no re-score)
        const searchId = m && !m.search.lost ? m.search.id : null;
        digests.set(id, { status: "queued", updated: iso(), searchId, paper });
        emit(searchId, "digest_status", { paper_id: id, status: "queued" });
        digestQueue.push(id);
        queued += 1;
      }
      pumpDigests();
      return delay({ queued });
    },
    digestStatus: (ids) => delay({
      items: ids.flatMap((id) => {
        const d = digests.get(id);
        return d ? [{ paper_id: id, status: d.status, level: d.level, updated: d.updated }] : [];
      }),
    }),
    digest: (paperId) => {
      const d = digests.get(paperId);
      if (!d || d.status !== "done") return delay(null);
      return delay({
        paper_id: paperId,
        digest: digestDoc(paperId, d),
        meta: { level: d.level, model: "glm-5.3-flash", created_at: d.updated, coverage: d.level === "fulltext" ? { fraction: 0.82, appendix_dropped: true } : "abstract only: the PDF could not be fetched (HTTP 403)" },
      });
    },
  };
}
