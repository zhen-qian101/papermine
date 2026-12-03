// Tests for the per-search store (store.ts) against a fake hub: `node --test
// src/features/live/*.test.mjs` from dashboard/. store.ts reaches the dev-mock switch in
// api.ts, which reads Vite's import.meta.env; the load hook below gives it the
// production value (no mock), so the real HTTP client runs against a stubbed fetch.
import assert from "node:assert/strict";
import { register } from "node:module";
import { after, test } from "node:test";

const HOOKS = `
export async function load(url, context, next) {
  const r = await next(url, context);
  if (url.includes("/src/features/live/") && url.endsWith(".ts") && r.source) {
    return { ...r, source: String(r.source).replaceAll("import.meta.env", "({ DEV: false })") };
  }
  return r;
}`;
register(`data:text/javascript,${encodeURIComponent(HOOKS)}`, import.meta.url);

const { controlSearch, deleteSearch, getLiveSnapshot, openSearch, refreshSearch } = await import("./store.ts");
const { controlErrorText, MAX_RESULT_PAGES } = await import("./model.ts");

// ---------------------------------------------------------------- fake hub

const NOW = Date.now();
const ts = (s) => new Date(NOW - 60_000 + s * 1000).toISOString();
const paper = (id) => ({ id, title: `Paper ${id}`, authors: ["A B"], venue: "ACL 2026", year: 2026, url: null, abstract: "x", title_only: false });
const progress = (extra = {}) => ({
  total_batches: 865, done_batches: 12, failed_batches: 0, total_papers: 57899, read_papers: 720, quick_batches: 12,
  relevant: { 1: 1, 2: 1, 3: 1 }, eta_s: null, rate_batches_per_min: null, random_read: 60, random_relevant: 0, ...extra,
});
const search = (id, extra = {}) => ({
  id, query: "tool agents", mode: "quick", status: "scoring", spec: null, progress: progress(), error: null, can_continue: false,
  created: ts(0), updated: ts(0), started: ts(0), finished: null, ...extra,
});
const snapshot = (s, last_seq) => ({ search: s, results: [{ paper: paper("a"), score: 3, variants: ["V0"], why: "on topic", batch_no: 1, input: "abstract" }], keyword: [], last_seq });
const ev = (seq, search_id, type, data) => ({ seq, search_id, type, data, ts: ts(seq) });

/** "METHOD /path" (no query) -> handler returning [status, body]. */
let routes = {};
const calls = [];
globalThis.fetch = async (url, init) => {
  const path = String(url).replace(/^\/api\/live/, "");
  const key = `${init.method} ${path.split("?")[0]}`;
  calls.push(key);
  const h = routes[key];
  const [status, body] = h ? h(path) : [500, { error: `no route for ${key}` }];
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
};
const settle = () => new Promise((r) => setTimeout(r, 30));
const vsOf = (id) => getLiveSnapshot().views[id];

const open = [];
after(() => open.forEach((close) => close()));
async function follow(id) {
  open.push(openSearch(id));
  await settle();
}

// ---------------------------------------------------------------- continue_full and resume

test("continue_full: the open view takes the hub's snapshot, so it shows the full screening at once", async () => {
  const id = "cf1";
  routes = {
    [`GET /searches/${id}`]: () => [200, snapshot(search(id, { status: "done", can_continue: true, finished: ts(5) }), 10)],
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 10 }],
  };
  await follow(id);
  assert.equal(vsOf(id).view.search.mode, "quick");
  // the hub: optimistic snapshot (mode full, queued), no event
  routes[`POST /searches/${id}/control`] = () => [200, { ok: true }];
  routes[`GET /searches/${id}`] = () => [200, snapshot(search(id, { mode: "full", status: "queued", can_continue: false }), 10)];
  await controlSearch(id, "continue_full");
  await settle();
  let vs = vsOf(id);
  assert.equal(vs.view.search.mode, "full", "mode from the snapshot");
  assert.equal(vs.view.search.status, "queued");
  assert.equal(vs.view.search.can_continue, false);
  assert.equal(vs.requested?.action, "continue_full", "waiting for the runner");
  // the runner's status event (no mode in it) answers the request
  routes[`GET /searches/${id}/events`] = () => [200, {
    events: [ev(11, id, "status", { status: "scoring", message: "continuing with the full screening" }), ev(12, id, "progress", progress({ quick_batches: null }))],
    last_seq: 12,
  }];
  refreshSearch(id);
  await settle();
  vs = vsOf(id);
  assert.equal(vs.view.search.status, "scoring");
  assert.equal(vs.view.search.mode, "full");
  assert.equal(vs.requested, null);
});

test("resume of a stopped search: queued from the hub, then the runner's scoring; a 409 re-reads the search", async () => {
  const id = "rs1";
  routes = {
    [`GET /searches/${id}`]: () => [200, snapshot(search(id, { mode: "full", status: "stopped", finished: ts(5), progress: progress({ quick_batches: null, done_batches: 300 }) }), 20)],
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 20 }],
  };
  await follow(id);
  routes[`POST /searches/${id}/control`] = () => [200, { ok: true }];
  routes[`GET /searches/${id}`] = () => [200, snapshot(search(id, { mode: "full", status: "queued", progress: progress({ quick_batches: null, done_batches: 300 }) }), 20)];
  await controlSearch(id, "resume");
  await settle();
  assert.equal(vsOf(id).view.search.status, "queued");
  assert.equal(vsOf(id).view.search.finished, null);
  assert.equal(vsOf(id).requested?.action, "resume");
  routes[`GET /searches/${id}/events`] = () => [200, { events: [ev(21, id, "status", { status: "scoring", message: "resumed" })], last_seq: 21 }];
  refreshSearch(id);
  await settle();
  assert.equal(vsOf(id).view.search.status, "scoring");
  assert.equal(vsOf(id).requested, null);

  // a refusal: the hub's reason reaches the user, and the view re-reads the search
  routes[`POST /searches/${id}/control`] = () => [409, { error: "Cannot resume a search that is done." }];
  routes[`GET /searches/${id}`] = () => [200, snapshot(search(id, { mode: "full", status: "done", finished: ts(9) }), 30)];
  const before = calls.filter((c) => c === `GET /searches/${id}`).length;
  const err = await controlSearch(id, "resume").then(() => null, (e) => e);
  assert.equal(err?.kind, "conflict");
  assert.match(controlErrorText(err), /Cannot resume a search that is done\./);
  await settle();
  assert.equal(calls.filter((c) => c === `GET /searches/${id}`).length, before + 1, "snapshot re-read");
  assert.equal(vsOf(id).view.search.status, "done", "the buttons now match the hub");
});

test("pause: the hub's optimistic status shows at once; the request waits for the runner's own status event", async () => {
  const id = "pa1";
  routes = {
    [`GET /searches/${id}`]: () => [200, snapshot(search(id), 40)],
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 40 }],
  };
  await follow(id);
  routes[`POST /searches/${id}/control`] = () => [200, { ok: true }];
  routes[`GET /searches/${id}`] = () => [200, snapshot(search(id, { status: "paused" }), 40)];
  await controlSearch(id, "pause");
  await settle();
  assert.equal(vsOf(id).view.search.status, "paused", "Pause/Stop match what the hub accepts");
  assert.equal(vsOf(id).requested?.action, "pause", "the runner has not answered yet");
  routes[`GET /searches/${id}/events`] = () => [200, { events: [ev(41, id, "status", { status: "paused", message: "paused" })], last_seq: 41 }];
  refreshSearch(id);
  await settle();
  assert.equal(vsOf(id).requested, null);
});

// ---------------------------------------------------------------- gone, or not loading

test("a search deleted elsewhere: the cached view goes, so the page says it no longer exists", async () => {
  const id = "dl1";
  routes = {
    [`GET /searches/${id}`]: () => [200, snapshot(search(id), 50)],
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 50 }],
  };
  await follow(id);
  assert.ok(vsOf(id).view);
  routes[`GET /searches/${id}/events`] = () => [404, { error: "No such search." }];
  refreshSearch(id);
  await settle();
  assert.equal(vsOf(id).view, null);
  assert.equal(vsOf(id).error?.kind, "not-found");
});

test("deleting a search in this tab drops its cached view (Back must not show it running)", async () => {
  const id = "dl2";
  routes = {
    [`GET /searches/${id}`]: () => [200, snapshot(search(id), 60)],
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 60 }],
    [`DELETE /searches/${id}`]: () => [200, { ok: true }],
  };
  await follow(id);
  assert.ok(vsOf(id).view);
  await deleteSearch(id);
  assert.equal(vsOf(id), undefined);
});

test("a first load that fails for a transient reason keeps the reason and the next try", async () => {
  const id = "ld1";
  routes = { [`GET /searches/${id}`]: () => [500, { error: "hub storage error" }] };
  await follow(id);
  const vs = vsOf(id);
  assert.equal(vs.view, null);
  assert.equal(vs.error, null, "not a final error");
  assert.equal(vs.retrying, true);
  assert.ok(vs.retryAt > Date.now());
  assert.equal(vs.lastError?.kind, "server");
  assert.equal(vs.lastError?.message, "hub storage error");
});

// ---------------------------------------------------------------- results pages, and an answer folded into a re-read

test("results beyond the first page: loaded with the snapshot, and kept when a control re-reads it", async () => {
  const id = "pg1";
  const r = (pid, score, batch_no) => ({ paper: paper(pid), score, variants: ["V0"], why: "w", batch_no, input: "abstract" });
  const pages = {
    "": { results: [r("a", 3, 1), r("b", 3, 2)], results_next: "3:b" },
    "3:b": { results: [r("c", 2, 3)], results_next: "2:c" },
    "2:c": { results: [r("d", 1, 4)], results_next: null },
  };
  const afters = [];
  const snapshotWith = (s) => ({ search: s, ...pages[""], keyword: [], last_seq: 70, results_total: 4 });
  routes = {
    [`GET /searches/${id}`]: () => [200, snapshotWith(search(id))],
    [`GET /searches/${id}/results`]: (path) => {
      const cursor = new URLSearchParams(path.split("?")[1]).get("after");
      afters.push(cursor);
      return [200, { ...pages[cursor], results_total: 4 }];
    },
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 70 }],
  };
  await follow(id);
  assert.deepEqual(afters, ["3:b", "2:c"], "pages fetched with the cursor the hub gave");
  assert.deepEqual(Object.keys(vsOf(id).view.results).sort(), ["a", "b", "c", "d"]);
  // a control re-reads the snapshot: the rows past the first page stay
  routes[`POST /searches/${id}/control`] = () => [200, { ok: true }];
  routes[`GET /searches/${id}`] = () => [200, snapshotWith(search(id, { status: "paused" }))];
  await controlSearch(id, "pause");
  await settle();
  assert.equal(vsOf(id).view.search.status, "paused");
  assert.deepEqual(Object.keys(vsOf(id).view.results).sort(), ["a", "b", "c", "d"]);
  assert.deepEqual(afters, ["3:b", "2:c", "3:b", "2:c"]);
});

test("a runner answer folded into the post-control re-read settles the request at once", async () => {
  const id = "fa1";
  routes = {
    [`GET /searches/${id}`]: () => [200, snapshot(search(id), 80)],
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 80 }],
  };
  await follow(id);
  // the runner answered before the re-read: its status event (82) is inside the snapshot's last_seq
  routes[`POST /searches/${id}/control`] = () => [200, { ok: true }];
  routes[`GET /searches/${id}`] = () => [200, snapshot(search(id, { status: "paused" }), 82)];
  const asked = [];
  routes[`GET /searches/${id}/events`] = (path) => {
    asked.push(path.split("?")[1]);
    return [200, { events: [ev(81, id, "progress", progress({ done_batches: 13 })), ev(82, id, "status", { status: "paused", message: "paused" })], last_seq: 82 }];
  };
  await controlSearch(id, "pause");
  await settle();
  assert.equal(asked[0], "after=80", "the events after the request");
  assert.equal(vsOf(id).view.search.status, "paused");
  assert.equal(vsOf(id).requested, null, "answered: no 2-minute wait");

  // only the hub's optimistic status (and a batch that finished meanwhile): still waiting for the runner
  const id2 = "fa2";
  routes = {
    [`GET /searches/${id2}`]: () => [200, snapshot(search(id2), 90)],
    [`GET /searches/${id2}/events`]: () => [200, { events: [], last_seq: 90 }],
  };
  await follow(id2);
  routes[`POST /searches/${id2}/control`] = () => [200, { ok: true }];
  routes[`GET /searches/${id2}`] = () => [200, snapshot(search(id2, { status: "stopped", finished: ts(30) }), 91)];
  routes[`GET /searches/${id2}/events`] = () => [200, { events: [ev(91, id2, "batch_done", { batch_no: 13, kind: "mixed", n: 60, seconds: 30, results: [], zeros: 60 })], last_seq: 91 }];
  await controlSearch(id2, "stop");
  await settle();
  assert.equal(vsOf(id2).view.search.status, "stopped");
  assert.equal(vsOf(id2).requested?.action, "stop");
});

test("a status the runner sent before the click, folded into the re-read, does not answer a pause", async () => {
  const id = "fa3";
  // the page last saw seq 80 (planning); the runner then sent status scoring (81) before the user clicked Pause
  routes = {
    [`GET /searches/${id}`]: () => [200, snapshot(search(id, { status: "planning" }), 80)],
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 80 }],
  };
  await follow(id);
  routes[`GET /searches/${id}/events`] = () => [200, { events: [ev(81, id, "status", { status: "scoring", message: "glm is reading the papers" })], last_seq: 81 }];
  routes[`POST /searches/${id}/control`] = () => [200, { ok: true }];
  // the hub: optimistic paused; the runner has not handled the pause yet
  routes[`GET /searches/${id}`] = () => [200, snapshot(search(id, { status: "paused" }), 81)];
  await controlSearch(id, "pause");
  await settle();
  assert.equal(vsOf(id).view.search.status, "paused");
  assert.equal(vsOf(id).requested?.action, "pause", "the scoring step is no answer");
  // the runner's paused status is
  routes[`GET /searches/${id}/events`] = () => [200, { events: [ev(82, id, "status", { status: "paused", message: "paused" })], last_seq: 82 }];
  refreshSearch(id);
  await settle();
  assert.equal(vsOf(id).requested, null);
});

test("Stop while planning: the step to scoring the runner sends before it gets the stop does not answer it", async () => {
  const id = "st1";
  routes = {
    [`GET /searches/${id}`]: () => [200, snapshot(search(id, { status: "planning" }), 110)],
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 110 }],
  };
  await follow(id);
  routes[`POST /searches/${id}/control`] = () => [200, { ok: true }];
  routes[`GET /searches/${id}`] = () => [200, snapshot(search(id, { status: "stopped", finished: ts(30) }), 110)];
  await controlSearch(id, "stop");
  await settle();
  assert.equal(vsOf(id).requested?.action, "stop");
  // planning ends before the runner polls: its scoring status reaches the page as an event
  routes[`GET /searches/${id}/events`] = () => [200, { events: [ev(111, id, "status", { status: "scoring", message: "glm is reading the papers" })], last_seq: 111 }];
  refreshSearch(id);
  await settle();
  assert.equal(vsOf(id).view.statusSeqs.scoring, 111, "the runner's step to scoring reached the page");
  assert.equal(vsOf(id).requested?.action, "stop", "still waiting for the runner");
  routes[`GET /searches/${id}/events`] = () => [200, { events: [ev(112, id, "status", { status: "stopped", message: "stopped; papers not read yet have no score" })], last_seq: 112 }];
  refreshSearch(id);
  await settle();
  assert.equal(vsOf(id).requested, null);
});

test("results paging stops at MAX_RESULT_PAGES pages in all, whatever the hub says", async () => {
  const id = "pg2";
  let n = 0;
  routes = {
    [`GET /searches/${id}`]: () => [200, { ...snapshot(search(id), 100), results_total: 1e6, results_next: "3:p0" }],
    [`GET /searches/${id}/results`]: () => {
      n += 1;
      return [200, { results: [{ paper: paper(`p${n}`), score: 3, variants: [], why: "w", batch_no: n, input: "abstract" }], results_total: 1e6, results_next: `3:p${n}` }];
    },
    [`GET /searches/${id}/events`]: () => [200, { events: [], last_seq: 100 }],
  };
  await follow(id);
  assert.equal(n, MAX_RESULT_PAGES - 1, "the first page plus 19 more");
  assert.equal(Object.keys(vsOf(id).view.results).length, MAX_RESULT_PAGES);
});
