// LiveHub logic tests: `npm test` (node --test). The hub runs on node:sqlite through
// the same SqlStore interface the Durable Object gives it (sql.ts), with a fake clock.
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import {
  BUDGET_SAVE_EVERY,
  LiveHubCore,
  LOST_CONFLICT,
  LOST_ERROR,
  OPEN_IDS_MAX,
  POLL_BUSY_MS,
  POLL_COLD_MS,
  POLL_HOT_MS,
  SOFT_DAILY,
  type HubOptions,
} from "./core.ts";
import { syncDatabaseSql } from "./sql.ts";

const T0 = Date.parse("2026-12-03T12:00:00Z");

/** `start`: the clock when the hub object is constructed (a Durable Object waking up). */
function makeHub(opts: HubOptions = {}, db = new DatabaseSync(":memory:"), start = T0) {
  let t = start;
  let n = 0;
  const core = new LiveHubCore(syncDatabaseSql(db), {
    now: () => t,
    newId: () => `search${String(++n).padStart(4, "0")}`,
    ...opts,
  });
  /** This hub's storage id (meta hub_id), as a runner that polled it before has stored it. */
  const hubId = () => (db.prepare("SELECT value FROM meta WHERE key = 'hub_id'").get() as { value: string }).value;
  // `visible`: the X-Live-Visible header ("1" / "0"); undefined = not sent
  const call = (kind: "browser" | "runner", method: string, path: string, body?: unknown, search = "", visible?: string) => {
    const raw = body === undefined ? null : typeof body === "string" ? body : JSON.stringify(body);
    const req = { method, path, search, body: raw, ...(visible === undefined ? {} : { visible }) };
    const r = core.handle(kind, req);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return { status: r.status, body: JSON.parse(r.json) as any, headers: r.headers };
  };
  const h = {
    db,
    core,
    advance: (ms: number) => {
      t += ms;
    },
    now: () => t,
    hubId,
    browser: (method: string, path: string, body?: unknown, search = "") => call("browser", method, path, body, search),
    /** A browser call with X-Live-Visible: `visible` ("1" visible tab, "0" hidden). */
    tab: (visible: string, method: string, path: string, body?: unknown) => call("browser", method, path, body, "", visible),
    runner: (method: string, path: string, body?: unknown) => call("runner", method, path, body),
    /** Runner r1 polls with this hub's hub_id (`hub`: another one; null: none stored yet). */
    poll: (after = 0, busy = false, hub: string | null = hubId()) =>
      call("runner", "POST", "/poll", {
        runner_id: "r1", version: "0.4.0", busy, after_cmd: after, ...(hub === null ? {} : { hub_id: hub }),
      }),
    emit: (events: unknown[]) => call("runner", "POST", "/events", { events }),
    /** Events from runner `runnerId`, numbered with the given outbox sequence numbers. */
    emitSeq: (runnerId: string, events: [number, unknown][]) =>
      call("runner", "POST", "/events", {
        runner_id: runnerId,
        events: events.map(([rseq, ev]) => ({ rseq, ...(ev as object) })),
      }),
    create: (query = "claim verification over tables", mode = "quick") => {
      const r = call("browser", "POST", "/searches", { query, mode });
      assert.equal(r.status, 201, JSON.stringify(r.body));
      return r.body.id as string;
    },
  };
  return h;
}

function paper(id: string, title = `Paper ${id}`) {
  return { id, title, authors: ["A. Author"], venue: "ACL 2025", year: 2025, url: null, abstract: "An abstract.", title_only: false };
}

function result(id: string, score: number, batch_no = 0) {
  return { paper: paper(id), score, variants: ["V0"], why: `why ${id}`, batch_no, input: "abstract" };
}

const SPEC = {
  label: "Table claim verification",
  rewritten_query: "verifying claims against tables",
  description: "d",
  core_definition: "c",
  guard: "g",
  interpretation_notes: ["n1"],
  variants: [{ id: "V0", label: "core", inclusion: "i", exclusion: "e" }],
  rubric: { "3": "direct", "2": "strong", "1": "weak", "0": "none" },
  near_misses: ["fact checking without tables"],
  keywords: ["table fact verification"],
};

function progress(done: number, total = 100) {
  return {
    total_batches: total, done_batches: done, failed_batches: 0, total_papers: 6000, read_papers: done * 60,
    quick_batches: 12, relevant: { "1": 1, "2": 0, "3": 1 }, eta_s: 10, rate_batches_per_min: 2,
    random_read: 0, random_relevant: 0,
  };
}

test("create -> poll -> events -> GET search shows snapshot, results and keyword list", () => {
  const h = makeHub();
  const id = h.create();
  assert.match(id, /^[A-Za-z0-9_-]{8,64}$/);

  let r = h.browser("GET", "/state");
  assert.equal(r.status, 200);
  assert.equal(r.body.searches.length, 1);
  assert.deepEqual(
    { id: r.body.searches[0].id, status: r.body.searches[0].status, label: r.body.searches[0].label },
    { id, status: "queued", label: null },
  );
  assert.deepEqual(r.body.runner, { online: false, last_seen: null, version: null, busy: false, slot: "max_concurrency=1" });
  assert.deepEqual(r.body.digests, { queued: 0, running: 0 });

  r = h.poll(0);
  assert.equal(r.status, 200);
  assert.deepEqual(r.body.commands, [
    { cmd_id: 1, kind: "search.create", search_id: id, payload: { query: "claim verification over tables", mode: "quick" } },
  ]);
  assert.equal(r.body.poll_ms, POLL_HOT_MS);

  r = h.emit([
    { search_id: id, type: "status", data: { status: "keyword" } },
    { search_id: id, type: "keyword_results", data: { papers: [paper("acl:2025.acl-long.1"), paper("openreview:x1"), { id: "bad id!" }], total_matches: 42 } },
    { search_id: id, type: "status", data: { status: "drafting" } },
    { search_id: id, type: "spec", data: { spec: SPEC, seconds: 21 } },
    { search_id: id, type: "status", data: { status: "planning" } },
    { search_id: id, type: "plan", data: { total_batches: 100, total_papers: 6000, quick_batches: 12, title_batches: 5, random_batches: 10, head_fraction: 0.7, seed: 7 } },
    { search_id: id, type: "status", data: { status: "scoring" } },
    { search_id: id, type: "batch_started", data: { batch_no: 0, kind: "mixed", wave: "w0", n: 60 } },
    {
      search_id: id,
      type: "batch_done",
      data: {
        batch_no: 0, kind: "mixed", n: 60, seconds: 31, zeros: 57,
        results: [result("acl:2025.acl-long.1", 3), result("colm:2026/00d1f03b", 1), result("openreview:x1", 0), { junk: true }],
      },
    },
    { search_id: id, type: "progress", data: progress(12) },
    { search_id: id, type: "status", data: { status: "done" } },
  ]);
  assert.equal(r.status, 200, JSON.stringify(r.body));
  assert.deepEqual(r.body, { ok: true, last_seq: 11, skipped: 3, ignored_ids: [] });

  r = h.browser("GET", `/searches/${id}`);
  assert.equal(r.status, 200);
  const s = r.body.search;
  assert.equal(s.status, "done");
  assert.equal(s.mode, "quick");
  assert.equal(s.spec.label, "Table claim verification");
  assert.equal(s.progress.done_batches, 12);
  assert.equal(s.can_continue, true);
  assert.equal(s.error, null);
  assert.equal(s.started, new Date(T0).toISOString());
  assert.equal(s.finished, new Date(T0).toISOString());
  assert.deepEqual(r.body.results.map((x: { paper: { id: string }; score: number }) => [x.paper.id, x.score]), [
    ["acl:2025.acl-long.1", 3],
    ["colm:2026/00d1f03b", 1],
  ]);
  assert.deepEqual([r.body.results_total, r.body.results_next], [2, null]);
  assert.deepEqual(r.body.keyword.map((p: { id: string }) => p.id), ["acl:2025.acl-long.1", "openreview:x1"]);
  assert.equal(r.body.last_seq, 11);

  r = h.browser("GET", "/state");
  assert.equal(r.body.searches[0].label, "Table claim verification");
  assert.equal(r.body.searches[0].can_continue, true);

  r = h.browser("GET", `/searches/${id}/events`, undefined, "?after=0");
  assert.equal(r.body.events.length, 11);
  assert.deepEqual(r.body.events.map((e: { seq: number }) => e.seq), [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
  assert.equal(r.body.events[0].search_id, id);
  assert.deepEqual(r.body.events[0].data, { status: "keyword" });
  assert.equal(r.body.last_seq, 11);
  r = h.browser("GET", `/searches/${id}/events`, undefined, "?after=8");
  assert.deepEqual(r.body.events.map((e: { type: string }) => e.type), ["batch_done", "progress", "status"]);
  r = h.browser("GET", `/searches/${id}/events`, undefined, "?after=11");
  assert.deepEqual(r.body, { events: [], last_seq: 11 });
});

test("results come in pages, best first: GET /searches/:id holds the first, /results?after= the rest", () => {
  const h = makeHub({ resultsPageMax: 3 });
  const id = h.create();
  const scores: [string, number][] = [
    ["acl:a1", 1], ["acl:a2", 3], ["acl:a3", 2], ["acl:a4", 3], ["acl:a5", 1], ["acl:a6", 2], ["acl:a7", 3],
  ];
  h.emit([{ search_id: id, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, zeros: 53, results: scores.map(([p, s]) => result(p, s)) } }]);
  const ranked = ["acl:a2", "acl:a4", "acl:a7", "acl:a3", "acl:a6", "acl:a1", "acl:a5"];
  const pids = (rs: { paper: { id: string } }[]) => rs.map((x) => x.paper.id);
  const page = (after: string, extra = "") => h.browser("GET", `/searches/${id}/results`, undefined, `?after=${encodeURIComponent(after)}${extra}`);

  let r = h.browser("GET", `/searches/${id}`);
  assert.deepEqual([pids(r.body.results), r.body.results_total, r.body.results_next], [ranked.slice(0, 3), 7, "3:acl:a7"]);
  assert.equal(r.body.search.id, id, "the rest of the snapshot is unchanged");
  const seen = pids(r.body.results);
  // a paper of the first page is re-scored down before the next page is read: with
  // offsets acl:a3 would slip onto the page already read; the keyset skips nobody
  // (the re-scored paper itself also arrives as a batch_done event)
  h.emit([{ search_id: id, type: "batch_done", data: { batch_no: 1, kind: "mixed", n: 60, seconds: 1, zeros: 59, results: [result("acl:a4", 1)] } }]);
  r = page(r.body.results_next);
  assert.deepEqual(r.body, { results: r.body.results, results_total: 7, results_next: "1:acl:a1" });
  assert.deepEqual(pids(r.body.results), ["acl:a3", "acl:a6", "acl:a1"]);
  seen.push(...pids(r.body.results));
  r = page(r.body.results_next);
  assert.deepEqual([pids(r.body.results), r.body.results_next], [["acl:a4", "acl:a5"], null]);
  seen.push(...pids(r.body.results));
  assert.deepEqual([...new Set(seen)].sort(), [...ranked].sort());
  // a smaller page on request
  r = page("3:acl:a2", "&limit=1");
  assert.deepEqual([pids(r.body.results), r.body.results_next], [["acl:a7"], "3:acl:a7"]);
  // a search with few results has everything in the snapshot
  const small = h.create("a narrow topic");
  h.emit([{ search_id: small, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, zeros: 59, results: [result("acl:b1", 2)] } }]);
  r = h.browser("GET", `/searches/${small}`);
  assert.deepEqual([pids(r.body.results), r.body.results_total, r.body.results_next], [["acl:b1"], 1, null]);
  r = h.browser("GET", `/searches/${h.create("nothing read yet")}`);
  assert.deepEqual([r.body.results, r.body.results_total, r.body.results_next], [[], 0, null]);
  // the first page without a cursor
  r = h.browser("GET", `/searches/${id}/results`);
  assert.deepEqual([pids(r.body.results), r.body.results_next], [["acl:a2", "acl:a7", "acl:a3"], "2:acl:a3"]);

  // validation
  for (const bad of ["x", "4:acl:a1", "0:acl:a1", "3:", "3:bad id!", "3acl:a1"]) assert.equal(page(bad).status, 400, bad);
  for (const bad of ["0", "4", "-1", "1.5", "lots"]) assert.equal(page("3:acl:a2", `&limit=${bad}`).status, 400, bad);
  assert.equal(h.browser("GET", "/searches/nosuchsearch/results").status, 404);
  assert.equal(h.browser("POST", `/searches/${id}/results`, {}).status, 405);
});

test("a results page also stops at its character budget, and the default page holds 5,000 results", () => {
  // big results (long reasons, abstracts) fill a page before its count does
  const h = makeHub({ resultsPageChars: 1000 });
  const id = h.create();
  const long = (p: string, s: number) => ({ ...result(p, s), why: "w".repeat(400) });
  h.emit([{ search_id: id, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, zeros: 55, results: ["acl:c1", "acl:c2", "acl:c3", "acl:c4", "acl:c5"].map((p) => long(p, 2)) } }]);
  let r = h.browser("GET", `/searches/${id}`);
  const seen: string[] = r.body.results.map((x: { paper: { id: string } }) => x.paper.id);
  assert.ok(r.body.results.length >= 1 && r.body.results.length < 5, String(r.body.results.length));
  while (r.body.results_next) {
    r = h.browser("GET", `/searches/${id}/results`, undefined, `?after=${encodeURIComponent(r.body.results_next)}`);
    assert.ok(r.body.results.length >= 1);
    seen.push(...r.body.results.map((x: { paper: { id: string } }) => x.paper.id));
  }
  assert.deepEqual(seen, ["acl:c1", "acl:c2", "acl:c3", "acl:c4", "acl:c5"]);
  // one result larger than the whole budget still comes, alone
  const tiny = makeHub({ resultsPageChars: 10 });
  const t = tiny.create();
  tiny.emit([{ search_id: t, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, zeros: 58, results: [long("acl:d1", 3), long("acl:d2", 1)] } }]);
  r = tiny.browser("GET", `/searches/${t}`);
  assert.deepEqual([r.body.results.length, r.body.results_total, r.body.results_next], [1, 2, "3:acl:d1"]);

  // defaults: a broad full screening with 5,001 relevant papers
  const big = makeHub();
  const b = big.create();
  for (let k = 0; k < 6; k++) {
    const results = Array.from({ length: k < 5 ? 1000 : 1 }, (_, i) => result(`acl:p${k}-${i}`, 1 + (i % 3)));
    assert.equal(big.emit([{ search_id: b, type: "batch_done", data: { batch_no: k, kind: "mixed", n: 1000, seconds: 1, zeros: 0, results } }]).status, 200);
  }
  r = big.browser("GET", `/searches/${b}`);
  assert.deepEqual([r.body.results.length, r.body.results_total, typeof r.body.results_next], [5000, 5001, "string"]);
  r = big.browser("GET", `/searches/${b}/results`, undefined, `?after=${encodeURIComponent(r.body.results_next)}`);
  assert.deepEqual([r.body.results.length, r.body.results_next], [1, null]);
});

test("event pages hold at most 500 events and continue from the last one", () => {
  const h = makeHub();
  const id = h.create();
  for (let i = 0; i < 3; i++) {
    const r = h.emit(Array.from({ length: 200 }, () => ({ search_id: id, type: "waiting_slot", data: { seconds: 1 } })));
    assert.equal(r.status, 200);
  }
  let r = h.browser("GET", `/searches/${id}/events`);
  assert.equal(r.body.events.length, 500);
  assert.equal(r.body.last_seq, 500);
  r = h.browser("GET", `/searches/${id}/events`, undefined, `?after=${r.body.last_seq}`);
  assert.equal(r.body.events.length, 100);
  assert.equal(r.body.last_seq, 600);
});

test("controls: pause, resume, stop, continue_full, with optimistic status and commands", () => {
  const h = makeHub();
  const id = h.create();
  const status = () => h.browser("GET", `/searches/${id}`).body.search;
  const control = (action: string) => h.browser("POST", `/searches/${id}/control`, { action });

  assert.equal(control("resume").status, 409);
  assert.equal(control("continue_full").status, 409);
  assert.equal(control("pause").status, 200);
  assert.equal(status().status, "paused");
  assert.equal(control("pause").status, 409);
  assert.equal(control("resume").status, 200);
  assert.equal(status().status, "queued");
  assert.equal(control("explode").status, 400);

  let r = h.poll(0);
  assert.deepEqual(
    r.body.commands.map((c: { kind: string; payload: unknown }) => [c.kind, c.payload]),
    [
      ["search.create", { query: "claim verification over tables", mode: "quick" }],
      ["search.control", { action: "pause" }],
      ["search.control", { action: "resume" }],
    ],
  );

  // the runner reports done: a quick search can continue into the full screening
  h.emit([
    { search_id: id, type: "plan", data: { total_batches: 100, total_papers: 6000, quick_batches: 12 } },
    { search_id: id, type: "progress", data: progress(12) },
    { search_id: id, type: "status", data: { status: "done" } },
  ]);
  assert.equal(status().can_continue, true);
  assert.equal(control("continue_full").status, 200);
  let s = status();
  assert.deepEqual([s.mode, s.status, s.can_continue, s.finished], ["full", "queued", false, null]);
  assert.equal(control("continue_full").status, 409);
  r = h.poll(3);
  assert.deepEqual(r.body.commands.map((c: { kind: string; payload: unknown }) => [c.kind, c.payload]), [
    ["search.control", { action: "continue_full" }],
  ]);

  h.advance(1000);
  assert.equal(control("stop").status, 200);
  s = status();
  assert.equal(s.status, "stopped");
  assert.equal(s.finished, new Date(T0 + 1000).toISOString());
  assert.equal(control("stop").status, 409);
  assert.equal(control("pause").status, 409);

  // a quick search that read the whole plan has nothing left to continue
  const all = h.create("small corpus topic");
  h.emit([
    { search_id: all, type: "progress", data: progress(100) },
    { search_id: all, type: "status", data: { status: "done" } },
  ]);
  assert.equal(h.browser("GET", `/searches/${all}`).body.search.can_continue, false);
});

test("resume: a paused, stopped or failed search goes back to the runner (Resume / Retry)", () => {
  const h = makeHub();
  const id = h.create();
  const snap = () => h.browser("GET", `/searches/${id}`).body.search;
  const control = (action: string) => h.browser("POST", `/searches/${id}/control`, { action });
  const commands = (after: number) => h.poll(after).body.commands.map((c: { kind: string; payload: unknown }) => [c.kind, c.payload]);
  h.emit([
    { search_id: id, type: "status", data: { status: "planning" } },
    { search_id: id, type: "plan", data: { total_batches: 865, total_papers: 57899, quick_batches: 12 } },
    { search_id: id, type: "status", data: { status: "scoring" } },
  ]);

  // five batch failures in a row: the runner marks the search failed
  h.advance(60_000);
  h.emit([{ search_id: id, type: "status", data: { status: "failed", error: "5 consecutive batch failures (glm unreachable)" } }]);
  assert.deepEqual([snap().status, snap().finished !== null], ["failed", true]);
  let r = control("resume");
  assert.deepEqual([r.status, r.body], [200, { ok: true }]);
  let s = snap();
  assert.deepEqual([s.status, s.error, s.finished], ["queued", null, null], "optimistic: queued, error and finished cleared");
  assert.deepEqual(commands(1), [["search.control", { action: "resume" }]]);
  h.emit([{ search_id: id, type: "status", data: { status: "scoring", message: "resumed" } }]);
  assert.deepEqual([snap().status, snap().error, snap().finished], ["scoring", null, null]);

  // stopped -> Resume
  assert.equal(control("stop").status, 200);
  assert.equal(snap().status, "stopped");
  assert.equal(control("resume").status, 200);
  s = snap();
  assert.deepEqual([s.status, s.error, s.finished], ["queued", null, null]);
  assert.deepEqual(commands(2), [["search.control", { action: "stop" }], ["search.control", { action: "resume" }]]);

  // paused -> Resume (also clears an error the pause carried)
  h.emit([{ search_id: id, type: "status", data: { status: "paused", error: "glm slot busy" } }]);
  assert.equal(control("resume").status, 200);
  assert.deepEqual([snap().status, snap().error], ["queued", null]);

  // nothing to resume: running, in review, done
  assert.equal(control("resume").status, 409);
  h.emit([{ search_id: id, type: "status", data: { status: "done" } }]);
  r = control("resume");
  assert.deepEqual([r.status, r.body.error], [409, "Cannot resume a search that is done."]);
  const review = h.create("a full screening", "full");
  h.emit([{ search_id: review, type: "status", data: { status: "review" } }]);
  assert.equal(h.browser("POST", `/searches/${review}/control`, { action: "resume" }).status, 409);
});

test("searches a runner forgot (its database was lost) can still be stopped and deleted from the page", () => {
  const h = makeHub();
  const queued = h.create("never started");
  const review = h.create("waiting in review", "full");
  const scoring = h.create("was being read");
  const paused = h.create("was paused");
  assert.equal(h.poll(0).body.commands.length, 4);
  h.emit([
    { search_id: review, type: "status", data: { status: "review" } },
    { search_id: scoring, type: "status", data: { status: "scoring" } },
    { search_id: paused, type: "status", data: { status: "paused" } },
  ]);
  h.poll(4);
  // the runner's database is lost: the new one is told nothing about the four creates
  const fresh = h.runner("POST", "/poll", { runner_id: "r2-new-db", version: "0.4.0", busy: false, after_cmd: 0 });
  assert.deepEqual(fresh.body.commands, []);
  const snap = (id: string) => h.browser("GET", `/searches/${id}`).body.search;
  // Stop works from every status they can be left in; the hub's snapshot is the
  // stopped one, since no runner sends a status for them any more
  for (const id of [queued, review, scoring, paused]) {
    const r = h.browser("POST", `/searches/${id}/control`, { action: "stop" });
    assert.deepEqual([r.status, snap(id).status, snap(id).finished !== null], [200, "stopped", true], id);
  }
  // stopped means finished: they no longer hold a place against the 50-search limit
  const many = makeHub({ maxSearches: 2 }, new DatabaseSync(":memory:"));
  const old = many.create("forgotten search");
  many.create("current search");
  assert.equal(many.browser("POST", "/searches", { query: "one more", mode: "quick" }).status, 409);
  assert.equal(many.browser("POST", `/searches/${old}/control`, { action: "stop" }).status, 200);
  assert.equal(many.browser("POST", "/searches", { query: "one more", mode: "quick" }).status, 201);
  // and Delete takes them off the page whatever their status
  const other = h.create("still queued, never seen by a runner");
  for (const id of [queued, review, scoring, paused, other]) {
    assert.equal(h.browser("DELETE", `/searches/${id}`).status, 200, id);
    assert.equal(h.browser("GET", `/searches/${id}`).status, 404, id);
  }
  // the new runner gets the stop and delete commands (it has none of these searches and ignores them)
  assert.deepEqual(
    h.runner("POST", "/poll", { runner_id: "r2-new-db", version: "0.4.0", busy: false, after_cmd: 0 }).body.commands.map((c: { kind: string }) => c.kind),
    [...Array(4).fill("search.control"), "search.create", ...Array(5).fill("search.delete")],
  );
});

test("started is when the screening began: not the keyword step, the draft or the wait in review", () => {
  const h = makeHub();
  const id = h.create("verifying scientific claims", "full");
  const snap = () => h.browser("GET", `/searches/${id}`).body.search;
  const HOUR = 3_600_000;
  h.emit([
    { search_id: id, type: "status", data: { status: "keyword" } },
    { search_id: id, type: "status", data: { status: "drafting" } },
  ]);
  assert.equal(snap().started, null, "keyword and drafting do not start the clock");
  h.advance(60_000);
  h.emit([
    { search_id: id, type: "spec", data: { spec: SPEC, seconds: 25 } },
    { search_id: id, type: "status", data: { status: "review" } },
  ]);
  // the spec waits overnight for the user
  h.advance(14 * HOUR);
  assert.equal(h.browser("POST", `/searches/${id}/start`, {}).status, 200);
  assert.equal(snap().started, null);
  h.advance(5_000);
  const begun = h.now();
  h.emit([{ search_id: id, type: "status", data: { status: "planning" } }]);
  h.advance(10_000);
  h.emit([{ search_id: id, type: "status", data: { status: "scoring" } }]);
  // a pause in the middle does not move it either
  h.advance(HOUR);
  h.emit([{ search_id: id, type: "status", data: { status: "paused" } }]);
  h.emit([{ search_id: id, type: "status", data: { status: "scoring" } }]);
  h.advance(6 * HOUR - 10_000);
  h.emit([{ search_id: id, type: "status", data: { status: "done" } }]);
  const s = snap();
  assert.equal(s.started, new Date(begun).toISOString());
  assert.equal(Date.parse(s.finished) - Date.parse(s.started), 7 * HOUR, "Time taken: the screening, not the review wait");
});

test("status events keep error, started and finished consistent", () => {
  const h = makeHub();
  const id = h.create();
  const snap = () => h.browser("GET", `/searches/${id}`).body.search;
  h.emit([{ search_id: id, type: "status", data: { status: "paused", error: "5 consecutive batch failures" } }]);
  assert.deepEqual([snap().status, snap().error, snap().started], ["paused", "5 consecutive batch failures", null]);
  h.advance(5000);
  h.emit([{ search_id: id, type: "status", data: { status: "scoring" } }]);
  assert.deepEqual([snap().status, snap().error, snap().started], ["scoring", null, new Date(T0 + 5000).toISOString()]);
  h.emit([{ search_id: id, type: "status", data: { status: "failed", message: "glm unreachable" } }]);
  assert.deepEqual([snap().status, snap().error, snap().can_continue], ["failed", "glm unreachable", false]);
  assert.equal(snap().finished, new Date(T0 + 5000).toISOString());
});

test("status events: the runner's own started / finished win over the receive time, unless unusable", () => {
  const h = makeHub();
  const HOUR = 3_600_000;
  const snapOf = (id: string) => h.browser("GET", `/searches/${id}`).body.search;
  const st = (id: string, status: string, times: Record<string, unknown> = {}) => ({ search_id: id, type: "status", data: { status, ...times } });
  // the runner writes times to the second: "2026-12-03T12:01:00Z"
  const runnerIso = (ms: number) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");
  const hubIso = (ms: number) => new Date(ms).toISOString();

  // the hub was unreachable for 3 h: the runner's outbox arrives all at once
  const id = h.create();
  const t0 = h.now();
  h.advance(3 * HOUR);
  h.emit([
    st(id, "planning"),
    st(id, "scoring", { started: runnerIso(t0 + 60_000) }),
    st(id, "done", { started: runnerIso(t0 + 60_000), finished: runnerIso(t0 + 2 * HOUR) }),
  ]);
  let s = snapOf(id);
  assert.deepEqual([s.started, s.finished], [hubIso(t0 + 60_000), hubIso(t0 + 2 * HOUR)]);
  assert.equal(Date.parse(s.finished) - Date.parse(s.started), 2 * HOUR - 60_000, "Time taken is not squeezed by the backlog");
  // continue_full clears finished; the next finish brings its own (an offset is fine too)
  assert.equal(h.browser("POST", `/searches/${id}/control`, { action: "continue_full" }).status, 200);
  h.emit([
    st(id, "scoring", { started: runnerIso(t0 + 60_000) }),
    st(id, "done", { started: runnerIso(t0 + 60_000), finished: "2026-12-03T14:30:00+00:00" }),
  ]);
  s = snapOf(id);
  assert.deepEqual([s.started, s.finished], [hubIso(t0 + 60_000), "2026-12-03T14:30:00.000Z"]);

  // the optimistic stop stamps the click; the runner's confirmation carries the exact time
  const stopped = h.create("stopped search");
  h.emit([st(stopped, "scoring", { started: runnerIso(h.now() - 1000) })]);
  h.advance(10_000);
  assert.equal(h.browser("POST", `/searches/${stopped}/control`, { action: "stop" }).status, 200);
  assert.equal(snapOf(stopped).finished, hubIso(h.now()));
  h.advance(5_000);
  h.emit([st(stopped, "stopped", { started: runnerIso(h.now() - 16_000), finished: runnerIso(h.now() - 2_000) })]);
  assert.equal(snapOf(stopped).finished, hubIso(h.now() - 2_000));

  // more than 5 minutes ahead of the hub's clock, or not a time: the receive time
  const ahead = h.create("runner clock far ahead");
  h.emit([st(ahead, "scoring", { started: runnerIso(h.now() + 6 * 60_000) })]);
  assert.equal(snapOf(ahead).started, hubIso(h.now()));
  h.advance(1000);
  h.emit([st(ahead, "done", { started: runnerIso(h.now() + 6 * 60_000), finished: runnerIso(h.now() + 6 * 60_000) })]);
  s = snapOf(ahead);
  assert.deepEqual([s.started, s.finished], [hubIso(h.now() - 1000), hubIso(h.now())]);
  const junk = h.create("times that are not times");
  const firstTry = h.now() + 1000;
  for (const bad of ["yesterday", "2026-12-03", "2026-12-03T12:00:00", "2026-13-03T12:00:00Z", 1796299200000, null, {}]) {
    h.advance(1000);
    const r = h.emit([st(junk, "scoring", { started: bad }), st(junk, "failed", { finished: bad })]);
    assert.equal(r.status, 200, String(bad));
  }
  s = snapOf(junk);
  assert.deepEqual([s.started, s.finished], [hubIso(firstTry), hubIso(h.now())]);
  // up to 5 minutes ahead is clock skew: used
  const skew = h.create("runner clock a little ahead");
  h.emit([st(skew, "scoring", { started: runnerIso(h.now() + 4 * 60_000) })]);
  assert.equal(snapOf(skew).started, hubIso(h.now() + 4 * 60_000));
  // a finished time on a status that can still run is not kept
  h.emit([st(skew, "paused", { finished: runnerIso(h.now()) })]);
  assert.equal(snapOf(skew).finished, null);
});

test("full mode: spec edits only in review, then start", () => {
  const h = makeHub();
  const id = h.create("verifying scientific claims", "full");
  assert.equal(h.browser("PATCH", `/searches/${id}/spec`, { spec: SPEC }).status, 409);
  assert.equal(h.browser("POST", `/searches/${id}/start`, {}).status, 409);

  h.emit([
    { search_id: id, type: "status", data: { status: "drafting" } },
    { search_id: id, type: "spec", data: { spec: SPEC, seconds: 25 } },
    { search_id: id, type: "status", data: { status: "review" } },
  ]);
  const edited = { ...SPEC, label: "Edited label" };
  assert.equal(h.browser("PATCH", `/searches/${id}/spec`, { spec: { ...SPEC, variants: [] } }).status, 400);
  assert.equal(h.browser("PATCH", `/searches/${id}/spec`, { spec: "nope" }).status, 400);
  assert.equal(h.browser("PATCH", `/searches/${id}/spec`, { spec: { ...SPEC, label: "x".repeat(40000) } }).status, 400);
  let r = h.browser("PATCH", `/searches/${id}/spec`, { spec: edited });
  assert.deepEqual([r.status, r.body], [200, { ok: true }]);
  assert.equal(h.browser("GET", `/searches/${id}`).body.search.spec.label, "Edited label");

  r = h.browser("POST", `/searches/${id}/start`, {});
  assert.equal(r.status, 200);
  assert.equal(h.browser("GET", `/searches/${id}`).body.search.status, "queued");
  assert.equal(h.browser("POST", `/searches/${id}/start`, {}).status, 409);
  assert.equal(h.browser("PATCH", `/searches/${id}/spec`, { spec: edited }).status, 409);

  r = h.poll(1);
  assert.deepEqual(r.body.commands.map((c: { kind: string }) => c.kind), ["search.spec", "search.start"]);
  assert.equal(r.body.commands[1].payload.spec.label, "Edited label");

  // start may also carry the final spec
  const id2 = h.create("another full screening", "full");
  h.emit([
    { search_id: id2, type: "spec", data: { spec: SPEC, seconds: 25 } },
    { search_id: id2, type: "status", data: { status: "review" } },
  ]);
  assert.equal(h.browser("POST", `/searches/${id2}/start`, { spec: { ...SPEC, label: "At start" } }).status, 200);
  assert.equal(h.browser("GET", `/searches/${id2}`).body.search.spec.label, "At start");
});

test("a spec edit the runner accepts clears the error an earlier edit left", () => {
  const h = makeHub();
  const id = h.create("verifying scientific claims", "full");
  const snap = () => h.browser("GET", `/searches/${id}`).body.search;
  const patch = (spec: unknown) => assert.equal(h.browser("PATCH", `/searches/${id}/spec`, { spec }).status, 200);
  // the runner's answers (engine._set_spec): an error on a spec it cannot use; a spec
  // event when it accepts a changed one; nothing when it accepts an unchanged one
  const refused = { search_id: id, type: "status", data: { status: "review", error: "invalid spec: spec needs at least one variant" } };
  const accepted = (spec: unknown) => ({ search_id: id, type: "spec", data: { spec, seconds: 0 } });
  const unusable = { ...SPEC, variants: [{ id: "V0" }] };
  h.emit([accepted(SPEC), { search_id: id, type: "status", data: { status: "review" } }]);

  patch(unusable);
  h.emit([refused]);
  assert.equal(snap().error, "invalid spec: spec needs at least one variant");
  // the user fixes it: the error goes with the edit, and the runner's acceptance keeps it gone
  patch({ ...SPEC, label: "Fixed" });
  assert.deepEqual([snap().status, snap().error], ["review", null]);
  h.emit([accepted({ ...SPEC, label: "Fixed" })]);
  assert.deepEqual([snap().error, snap().spec.label], [null, "Fixed"]);
  // back to a spec the runner already has (it sends nothing): no stale error either
  patch(unusable);
  h.emit([refused]);
  patch({ ...SPEC, label: "Fixed" });
  assert.equal(snap().error, null);

  // both edits saved before the runner handled the first: its error arrives after the
  // second edit, then the spec event of the second clears it
  patch(unusable);
  patch({ ...SPEC, label: "Second fix" });
  h.emit([refused, accepted({ ...SPEC, label: "Second fix" })]);
  assert.deepEqual([snap().error, snap().spec.label], [null, "Second fix"]);
  // an error about the latest edit stays
  patch({ ...SPEC, label: "Third" });
  patch(unusable);
  h.emit([accepted({ ...SPEC, label: "Third" }), refused]);
  assert.equal(snap().error, "invalid spec: spec needs at least one variant");
  // Start (it may carry the spec) clears it too, as before
  assert.equal(h.browser("POST", `/searches/${id}/start`, { spec: SPEC }).status, 200);
  assert.deepEqual([snap().status, snap().error], ["queued", null]);
});

test("delete removes the search, tells the runner, and late events do not bring it back", () => {
  const h = makeHub();
  const keep = h.create("kept search");
  const id = h.create("doomed search");
  h.emit([
    { search_id: id, type: "keyword_results", data: { papers: [paper("acl:1")], total_matches: 1 } },
    { search_id: id, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, results: [result("acl:1", 2)], zeros: 59 } },
  ]);
  assert.equal(h.browser("DELETE", `/searches/${id}`).status, 200);
  assert.equal(h.browser("GET", `/searches/${id}`).status, 404);
  assert.equal(h.browser("DELETE", `/searches/${id}`).status, 404);
  assert.deepEqual(h.browser("GET", "/state").body.searches.map((s: { id: string }) => s.id), [keep]);
  const cmds = h.poll(0).body.commands;
  assert.deepEqual(cmds.at(-1), { cmd_id: 3, kind: "search.delete", search_id: id, payload: {} });
  for (const table of ["results", "keyword", "events"]) {
    assert.equal((h.db.prepare(`SELECT COUNT(*) AS n FROM ${table} WHERE search_id = ?`).get(id) as { n: number }).n, 0);
  }

  const r = h.emit([{ search_id: id, type: "status", data: { status: "scoring" } }]);
  assert.deepEqual(r.body, { ok: true, last_seq: 2, ignored: 1, ignored_ids: [id] });
  assert.equal(h.browser("GET", `/searches/${id}`).status, 404);

  // the deleted events held the newest seq: numbering still never goes back,
  // even after a restart
  const again = makeHub({}, h.db);
  const r2 = again.emit([{ search_id: keep, type: "status", data: { status: "keyword" } }]);
  assert.equal(r2.body.last_seq, 3);
});

test("events for searches the hub does not have: ignored_ids names each one once, at most 200", () => {
  const h = makeHub();
  const keep = h.create("kept search");
  const gone = h.create("deleted search");
  assert.equal(h.browser("DELETE", `/searches/${gone}`).status, 200);
  const wait = (sid: string | null) => ({ search_id: sid, type: "waiting_slot", data: { seconds: 1 } });
  let r = h.emit([
    wait(gone),
    wait(keep),
    wait("fromanotherhub01"),
    wait(gone),
    { search_id: gone, type: "status", data: { status: "scoring" } },
    wait("fromanotherhub01"),
    // a digest status without a search is global, not ignored
    { search_id: null, type: "digest_status", data: { paper_id: "acl:1", status: "queued" } },
  ]);
  assert.deepEqual(r.body, { ok: true, last_seq: 1, ignored: 5, ignored_ids: [gone, "fromanotherhub01"] });
  assert.equal(h.browser("GET", `/searches/${gone}`).status, 404, "not brought back");
  // a resent chunk (duplicates by rseq) is skipped before the check: nothing to stop twice
  h.emitSeq("r1", [[1, wait(gone)]]);
  assert.deepEqual(h.emitSeq("r1", [[1, wait(gone)]]).body, { ok: true, last_seq: 1, duplicates: 1, ignored_ids: [] });
  // the most a call can name: one per event
  const ids = Array.from({ length: 200 }, (_, i) => `unknown${String(i).padStart(4, "0")}`);
  r = h.emit(ids.map(wait));
  assert.deepEqual([r.body.ignored, r.body.ignored_ids], [200, ids]);
});

test("digests: request -> poll -> status events -> PUT -> GET, and the re-score", () => {
  const h = makeHub();
  const id = h.create();
  const A = "colm:2026/0073cc73e1873b35345209b50a3dab66";
  const B = "acl:2025.acl-long.7";
  h.emit([{ search_id: id, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, results: [result(A, 2)], zeros: 59 } }]);

  let r = h.browser("POST", "/digests", { paper_ids: [A, B, A], search_id: id });
  assert.deepEqual([r.status, r.body], [200, { queued: 2 }]);
  r = h.browser("GET", "/digests", undefined, `?ids=${encodeURIComponent(`${A},${B}`)}`);
  assert.deepEqual(r.body.items.map((i: { paper_id: string; status: string }) => [i.paper_id, i.status]).sort(), [
    [B, "queued"],
    [A, "queued"],
  ].sort());
  assert.deepEqual(h.browser("GET", "/state").body.digests, { queued: 2, running: 0 });

  r = h.poll(1);
  assert.deepEqual(r.body.commands, [
    { cmd_id: 2, kind: "digest.request", search_id: id, payload: { paper_ids: [A, B], search_id: id } },
  ]);

  h.emit([
    { search_id: id, type: "digest_status", data: { paper_id: A, status: "fetching" } },
    { search_id: id, type: "digest_status", data: { paper_id: A, status: "digesting", level: "fulltext" } },
  ]);
  assert.deepEqual(h.browser("GET", "/state").body.digests, { queued: 1, running: 1 });
  // "done" before the digest body arrived is held back as "digesting"
  h.emit([{ search_id: id, type: "digest_status", data: { paper_id: A, status: "done", seconds: 41 } }]);
  r = h.browser("GET", "/digests", undefined, `?ids=${encodeURIComponent(A)}`);
  assert.equal(r.body.items[0].status, "digesting");
  assert.equal(h.browser("GET", `/digests/${encodeURIComponent(A)}`).status, 404);

  const digest = { task: { text: "verify claims", evidence: "we verify" }, datasets: { text: "FEVEROUS" } };
  r = h.runner("PUT", `/digests/${encodeURIComponent(A)}`, { digest, meta: { level: "fulltext", model: "glm-5.3-flash" } });
  assert.deepEqual([r.status, r.body], [200, { ok: true }]);
  r = h.browser("GET", "/digests", undefined, `?ids=${encodeURIComponent(A)}`);
  assert.deepEqual(
    { status: r.body.items[0].status, level: r.body.items[0].level },
    { status: "done", level: "fulltext" },
  );
  // the path id may also arrive with its "/" unencoded
  r = h.browser("GET", `/digests/${A}`);
  assert.equal(r.status, 200);
  assert.deepEqual(r.body, { paper_id: A, digest, meta: { level: "fulltext", model: "glm-5.3-flash" } });

  h.emit([{ search_id: id, type: "rescored", data: { paper_id: A, score: 3, why: "the digest shows table claims" } }]);
  const res = h.browser("GET", `/searches/${id}`).body.results[0];
  assert.deepEqual([res.score, res.digest_score, res.digest_why], [2, 3, "the digest shows table claims"]);
  // a retried batch re-reads the paper and keeps its digest re-score
  h.emit([{ search_id: id, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, results: [result(A, 1)], zeros: 59 } }]);
  const res2 = h.browser("GET", `/searches/${id}`).body.results[0];
  assert.deepEqual([res2.score, res2.digest_score], [1, 3]);

  // B fails; a new request retries it while A's stored digest is reused
  h.emit([{ search_id: null, type: "digest_status", data: { paper_id: B, status: "failed", reason: "no PDF" } }]);
  r = h.browser("GET", "/digests", undefined, `?ids=${encodeURIComponent(B)}`);
  assert.deepEqual([r.body.items[0].status, r.body.items[0].reason], ["failed", "no PDF"]);
  assert.equal(h.browser("GET", `/digests/${encodeURIComponent(B)}`).status, 404);
  h.browser("POST", "/digests", { paper_ids: [A, B] });
  r = h.browser("GET", "/digests", undefined, `?ids=${encodeURIComponent(`${A},${B}`)}`);
  assert.deepEqual(
    Object.fromEntries(r.body.items.map((i: { paper_id: string; status: string }) => [i.paper_id, i.status])),
    { [A]: "done", [B]: "queued" },
  );
  const last = h.poll(2).body.commands.at(-1);
  assert.deepEqual([last.kind, last.search_id, last.payload], ["digest.request", undefined, { paper_ids: [A, B] }]);

  // unknown ids are simply absent
  r = h.browser("GET", "/digests", undefined, "?ids=acl:unknown");
  assert.deepEqual(r.body, { items: [] });
});

test("a re-score glm gave no usable score for: digest_score null with the reason", () => {
  const h = makeHub();
  const id = h.create();
  const A = "acl:2025.acl-long.1";
  const B = "acl:2025.acl-long.2";
  const rows = () =>
    Object.fromEntries(
      h.browser("GET", `/searches/${id}`).body.results.map((x: { paper: { id: string }; digest_score?: number | null; digest_why?: string }) => [
        x.paper.id,
        [x.digest_score, x.digest_why],
      ]),
    );
  const rescored = (data: unknown) => h.emit([{ search_id: id, type: "rescored", data }]);
  h.emit([{ search_id: id, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, results: [result(A, 2), result(B, 1)], zeros: 58 } }]);

  let r = rescored({ paper_id: A, score: null, why: "glm gave no usable score from the digest (asked twice)" });
  assert.equal(r.status, 200, JSON.stringify(r.body));
  // without a reason the hub says it itself, so the page can tell it from "not re-scored yet"
  assert.equal(rescored({ paper_id: B, score: null }).status, 200);
  assert.deepEqual(rows(), {
    [A]: [null, "glm gave no usable score from the digest (asked twice)"],
    [B]: [null, "glm gave no usable score from the digest"],
  });
  // stored as null in the row (not dropped), and kept when a retried batch reads the paper again
  const raw = h.db.prepare("SELECT data FROM results WHERE paper_id = ?").get(B) as { data: string };
  assert.equal(JSON.parse(raw.data).digest_score, null);
  h.emit([{ search_id: id, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, results: [result(B, 2)], zeros: 59 } }]);
  assert.deepEqual(rows()[B], [null, "glm gave no usable score from the digest"]);
  // a later usable score replaces it
  rescored({ paper_id: A, score: 3, why: "the digest shows table claims" });
  assert.deepEqual(rows()[A], [3, "the digest shows table claims"]);
  // score: null or an integer 0..3, nothing else (and not missing)
  for (const score of [undefined, "2", 4, -1, 1.5, false]) {
    assert.equal(rescored({ paper_id: A, score, why: "x" }).status, 400, String(score));
  }
  assert.deepEqual(rows()[A], [3, "the digest shows table claims"]);
});

test("retention keeps at most 50 searches, the oldest finished ones dropped first", () => {
  const h = makeHub();
  const ids: string[] = [];
  for (let i = 0; i < 52; i++) {
    const id = h.create(`topic number ${i}`);
    ids.push(id);
    h.emit([{ search_id: id, type: "status", data: { status: i % 3 === 0 ? "done" : i % 3 === 1 ? "stopped" : "failed" } }]);
    h.advance(1000);
  }
  const listed = h.browser("GET", "/state").body.searches.map((s: { id: string }) => s.id);
  assert.equal(listed.length, 50);
  assert.equal(listed[0], ids[51]); // newest first
  assert.equal(h.browser("GET", `/searches/${ids[0]}`).status, 404);
  assert.equal(h.browser("GET", `/searches/${ids[1]}`).status, 404);
  assert.equal(h.browser("GET", `/searches/${ids[2]}`).status, 200);
  const deletes = h.poll(0).body.commands.filter((c: { kind: string }) => c.kind === "search.delete");
  assert.deepEqual(
    deletes.map((c: { search_id: string; payload: unknown }) => [c.search_id, c.payload]),
    [
      [ids[0], { reason: "retention" }],
      [ids[1], { reason: "retention" }],
    ],
  );

  const small = makeHub({ maxSearches: 3 });
  const [a, b] = [small.create("first topic"), small.create("second topic")];
  small.create("third topic");
  small.emit([{ search_id: b, type: "status", data: { status: "done" } }]);
  small.create("fourth topic");
  assert.equal(small.browser("GET", `/searches/${b}`).status, 404, "the finished search goes first");
  assert.equal(small.browser("GET", `/searches/${a}`).status, 200);
});

test("retention never drops a paused, running or review search; with no finished one the new search is refused", () => {
  const h = makeHub({ maxSearches: 4 });
  const paused = h.create("a long full screening", "full");
  h.emit([
    { search_id: paused, type: "plan", data: { total_batches: 865, total_papers: 57899 } },
    { search_id: paused, type: "progress", data: progress(400, 865) },
    { search_id: paused, type: "status", data: { status: "paused" } },
  ]);
  h.advance(1000);
  const done = h.create("a finished quick search");
  h.emit([{ search_id: done, type: "status", data: { status: "done" } }]);
  h.advance(1000);
  const review = h.create("a spec waiting for review", "full");
  h.emit([{ search_id: review, type: "status", data: { status: "review" } }]);
  h.advance(1000);
  const running = h.create("a running search");
  h.emit([{ search_id: running, type: "status", data: { status: "scoring" } }]);
  h.advance(1000);

  // full: the oldest search is paused (400 of 865 batches read); the finished one goes
  const fifth = h.create("the fifth topic");
  for (const id of [paused, review, running, fifth]) assert.equal(h.browser("GET", `/searches/${id}`).status, 200, id);
  assert.equal(h.browser("GET", `/searches/${done}`).status, 404);
  let deletes = h.poll(0).body.commands.filter((c: { kind: string }) => c.kind === "search.delete");
  assert.deepEqual(deletes.map((c: { search_id: string }) => c.search_id), [done]);

  // nothing finished left: refused, and nothing is deleted or sent to the runner
  const before = h.poll(0).body.max_cmd_id;
  const r = h.browser("POST", "/searches", { query: "one topic too many", mode: "quick" });
  assert.equal(r.status, 409);
  assert.match(r.body.error, /at most 4 searches.*Stop or delete/s);
  assert.equal(h.browser("GET", "/state").body.searches.length, 4);
  for (const id of [paused, review, running, fifth]) assert.equal(h.browser("GET", `/searches/${id}`).status, 200, id);
  assert.equal(h.poll(0).body.max_cmd_id, before, "no command was queued");

  // once one is stopped it can make room again
  assert.equal(h.browser("POST", `/searches/${running}/control`, { action: "stop" }).status, 200);
  assert.equal(h.browser("POST", "/searches", { query: "one topic too many", mode: "quick" }).status, 201);
  assert.equal(h.browser("GET", `/searches/${running}`).status, 404);
  assert.equal(h.browser("GET", `/searches/${paused}`).status, 200);
  deletes = h.poll(0).body.commands.filter((c: { kind: string }) => c.kind === "search.delete");
  assert.deepEqual(deletes.map((c: { search_id: string }) => c.search_id).at(-1), running);
});

test("the per-search event log is trimmed to the newest events", () => {
  const h = makeHub({ eventsMax: 10, eventsKeep: 6 });
  const id = h.create();
  h.emit(Array.from({ length: 12 }, (_, i) => ({ search_id: id, type: "batch_started", data: { batch_no: i, kind: "mixed", wave: "w", n: 60 } })));
  const r = h.browser("GET", `/searches/${id}/events`);
  assert.deepEqual(r.body.events.map((e: { seq: number }) => e.seq), [7, 8, 9, 10, 11, 12]);
  assert.equal(r.body.last_seq, 12);
  h.emit([{ search_id: id, type: "status", data: { status: "scoring" } }]);
  assert.equal(h.browser("GET", `/searches/${id}/events`).body.events.length, 7);
});

test("poll_ms is hot after a browser request or with pending commands, else cold; online within 45 s", () => {
  const h = makeHub();
  let r = h.poll(0);
  assert.deepEqual(r.body, { commands: [], poll_ms: POLL_COLD_MS, max_cmd_id: 0, hub_id: h.hubId(), open_ids: [] });

  h.browser("GET", "/state");
  h.advance(60_000);
  assert.equal(h.poll(0).body.poll_ms, POLL_HOT_MS);
  h.advance(61_000);
  assert.equal(h.poll(0).body.poll_ms, POLL_COLD_MS);

  h.create();
  h.advance(300_000);
  r = h.poll(0);
  assert.equal(r.body.commands.length, 1);
  assert.equal(r.body.poll_ms, POLL_HOT_MS, "pending commands keep it hot");
  assert.equal(h.poll(1).body.poll_ms, POLL_COLD_MS);

  h.poll(1, true);
  const seen = new Date(T0 + 421_000).toISOString();
  h.advance(30_000);
  r = h.browser("GET", "/state");
  assert.deepEqual(r.body.runner, { online: true, last_seen: seen, version: "0.4.0", busy: true, slot: "max_concurrency=1" });
  h.advance(16_000);
  r = h.browser("GET", "/state");
  assert.deepEqual(r.body.runner, { online: false, last_seen: seen, version: "0.4.0", busy: false, slot: "max_concurrency=1" });
});

test("commands: after_cmd filter, at most 100 per poll, acknowledged ones pruned", () => {
  const h = makeHub();
  for (let i = 0; i < 300; i++) h.browser("POST", "/digests", { paper_ids: [`acl:p${i}`] });
  let r = h.poll(0);
  assert.equal(r.body.commands.length, 100);
  assert.deepEqual([r.body.commands[0].cmd_id, r.body.commands[99].cmd_id], [1, 100]);
  r = h.poll(250);
  assert.deepEqual(r.body.commands.map((c: { cmd_id: number }) => c.cmd_id), Array.from({ length: 50 }, (_, i) => 251 + i));
  // everything up to 250 was acknowledged: all but the last 100 of those are deleted
  const ids = () => (h.db.prepare("SELECT cmd_id FROM commands ORDER BY cmd_id").all() as { cmd_id: number }[]).map((x) => x.cmd_id);
  assert.deepEqual([ids()[0], ids().length], [151, 150]);
  // ... and the kept ones are for diagnosis only: never delivered again
  r = h.poll(0);
  assert.equal(r.body.commands[0].cmd_id, 251);
  // new commands keep counting up
  h.browser("POST", "/digests", { paper_ids: ["acl:new"] });
  assert.equal(h.poll(300).body.commands[0].cmd_id, 301);
});

test("an acknowledged command is never delivered again, not even to a runner with a fresh database", () => {
  const h = makeHub();
  const id = h.create();
  h.browser("POST", "/digests", { paper_ids: ["acl:2025.acl-long.1"], search_id: id });
  // a runner that polled this hub before sends its hub_id; one with a fresh database has none
  const pollAs = (runnerId: string, after: number, hub?: string) =>
    h.runner("POST", "/poll", { runner_id: runnerId, version: "0.4.0", busy: false, after_cmd: after, hub_id: hub }).body;
  // runner r1 handles both commands, acknowledges them, and the search finishes
  assert.deepEqual(pollAs("r1", 0).commands.map((c: { kind: string }) => c.kind), ["search.create", "digest.request"]);
  assert.deepEqual(pollAs("r1", 2, h.hubId()).commands, []);
  h.emitSeq("r1", [
    [1, { search_id: id, type: "progress", data: progress(12) }],
    [2, { search_id: id, type: "status", data: { status: "done" } }],
  ]);

  // a runner with a new local database (cursor 0), or the same one under a new hub_url
  let r = pollAs("r2-fresh-db", 0);
  assert.deepEqual([r.commands, r.max_cmd_id], [[], 2], "no replayed search.create / digest.request");
  const s = h.browser("GET", `/searches/${id}`).body.search;
  assert.deepEqual([s.status, s.can_continue], ["done", true]);
  // new work still reaches whichever runner polls
  h.browser("POST", `/searches/${id}/control`, { action: "continue_full" });
  r = pollAs("r2-fresh-db", 0);
  assert.deepEqual(r.commands.map((c: { cmd_id: number; kind: string }) => [c.cmd_id, c.kind]), [[3, "search.control"]]);
  // the acknowledgment survives a restart of the hub
  const again = makeHub({}, h.db);
  assert.deepEqual(again.runner("POST", "/poll", { runner_id: "r3", version: "1", busy: false, after_cmd: 0 }).body.commands.map((c: { cmd_id: number }) => c.cmd_id), [3]);
});

test("a cursor from a reset hub acknowledges nothing: the runner still gets every command after resetting", () => {
  const h = makeHub();
  for (let i = 0; i < 300; i++) h.browser("POST", "/digests", { paper_ids: [`acl:p${i}`] });
  // the runner's cursor (500) is from the hub's previous storage
  let r = h.poll(500);
  assert.deepEqual([r.body.commands, r.body.max_cmd_id], [[], 300]);
  assert.equal((h.db.prepare("SELECT COUNT(*) AS n FROM commands").get() as { n: number }).n, 300, "nothing pruned");
  // it resets its cursor to 0 and gets all 300, in pages of 100
  r = h.poll(0);
  assert.deepEqual([r.body.commands[0].cmd_id, r.body.commands.length], [1, 100]);
  r = h.poll(100);
  assert.equal(r.body.commands[0].cmd_id, 101);
});

test("hub_id: made once per storage, the same after a restart, in every poll answer", () => {
  const h = makeHub();
  const hub = h.poll(0, false, null).body.hub_id;
  assert.match(hub, /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
  h.create();
  assert.equal(h.poll(0).body.hub_id, hub);
  assert.equal(h.poll(1, false, "another-hub").body.hub_id, hub);
  // the Durable Object is evicted and wakes up on the same storage
  const again = makeHub({}, h.db);
  assert.equal(again.poll(0, false, null).body.hub_id, hub);
  assert.equal((h.db.prepare("SELECT COUNT(*) AS n FROM meta WHERE key = 'hub_id'").get() as { n: number }).n, 1);
  // wiped storage (a new Durable Object, a fresh `wrangler dev` state): a new id
  assert.notEqual(makeHub().poll(0, false, null).body.hub_id, hub);

  // the request's hub_id: absent, or 1..64 characters of A-Z a-z 0-9 and "-"
  const poll = (hub_id: unknown) =>
    h.runner("POST", "/poll", { runner_id: "r1", version: "1", busy: false, after_cmd: 0, hub_id }).status;
  for (const ok of [undefined, "a", "x".repeat(64), "AZaz09-", hub]) assert.equal(poll(ok), 200, String(ok));
  for (const bad of ["", "x".repeat(65), "has space", "under_score", "hub.id", 42, null, true, ["a"], {}]) {
    assert.equal(poll(bad), 400, JSON.stringify(bad));
  }
});

test("only a poll with this hub's hub_id acknowledges: after a reset the runner still gets every command", () => {
  const h = makeHub();
  for (const q of ["first search", "second search", "third search"]) h.create(q);
  const cmdIds = (r: { body: { commands: { cmd_id: number }[] } }) => r.body.commands.map((c) => c.cmd_id);
  const acked = () => (h.db.prepare("SELECT value FROM meta WHERE key = 'cmd_acked'").get() as { value: string } | undefined)?.value;
  const hub = h.hubId();
  // A runner that talked to this URL before its storage was wiped: cursor 3 (as high as
  // this hub's max_cmd_id, so max_cmd_id alone cannot tell) and the old hub's id.
  // Answered normally, but nothing is acknowledged.
  let r = h.poll(3, false, "5b1d7c52-8f0e-4d3a-9c6b-2a4e8f1d0c37");
  assert.deepEqual([r.status, cmdIds(r), r.body.max_cmd_id, r.body.hub_id], [200, [], 3, hub]);
  // nor by a runner that has no hub_id stored yet
  r = h.poll(2, false, null);
  assert.deepEqual(cmdIds(r), [3]);
  assert.equal(acked(), undefined);
  // the runner sees the new hub_id, resets its cursor and polls with it: every command
  r = h.poll(0);
  assert.deepEqual(cmdIds(r), [1, 2, 3]);
  // from now on its cursor counts
  h.poll(3);
  assert.equal(acked(), "3");
  assert.deepEqual(cmdIds(h.poll(0, false, null)), [], "acknowledged: never delivered again");
  // a different hub_id still cannot lower or raise the floor
  h.create("fourth search");
  r = h.poll(4, false, "5b1d7c52-8f0e-4d3a-9c6b-2a4e8f1d0c37");
  assert.equal(acked(), "3");
  assert.deepEqual(cmdIds(h.poll(0, false, null)), [4]);
});

test("state survives a restart (new core on the same database)", () => {
  const h = makeHub();
  const id = h.create();
  h.poll(0, true);
  h.emit([
    { search_id: id, type: "spec", data: { spec: SPEC, seconds: 1 } },
    { search_id: id, type: "batch_done", data: { batch_no: 0, kind: "title", n: 120, seconds: 1, results: [{ ...result("acl:t1", 2), input: undefined }], zeros: 119 } },
  ]);
  const again = makeHub({}, h.db);
  const r = again.browser("GET", `/searches/${id}`);
  assert.equal(r.body.search.spec.label, SPEC.label);
  assert.equal(r.body.results[0].input, "title");
  assert.equal(r.body.last_seq, 2);
  assert.equal(again.browser("GET", "/state").body.runner.version, "0.4.0");
  assert.equal(again.poll(0).body.commands[0].cmd_id, 1);
  const next = again.create("after the restart");
  assert.notEqual(next, id);
  assert.equal(again.poll(1).body.commands[0].cmd_id, 2);
});

test("validation errors", () => {
  const h = makeHub();
  const create = (body: unknown) => h.browser("POST", "/searches", body);
  assert.equal(create({ query: "ab", mode: "quick" }).status, 400);
  assert.equal(create({ query: "x".repeat(501), mode: "quick" }).status, 400);
  assert.equal(create({ query: "abc\u0000def", mode: "quick" }).status, 400);
  assert.equal(create({ query: 42, mode: "quick" }).status, 400);
  assert.equal(create({ query: "valid query", mode: "deep" }).status, 400);
  assert.equal(create("{not json").status, 400);
  assert.equal(create([1, 2]).status, 400);
  const r = create({ query: "   padded query   " });
  assert.equal(r.status, 201);
  assert.equal(h.browser("GET", `/searches/${r.body.id}`).body.search.query, "padded query");
  assert.equal(h.browser("GET", `/searches/${r.body.id}`).body.search.mode, "quick");
  const id = r.body.id;

  const digests = (body: unknown) => h.browser("POST", "/digests", body).status;
  assert.equal(digests({ paper_ids: [] }), 400);
  assert.equal(digests({ paper_ids: Array.from({ length: 51 }, (_, i) => `acl:${i}`) }), 400);
  assert.equal(digests({ paper_ids: ["bad id!"] }), 400);
  assert.equal(digests({ paper_ids: ["acl:" + "x".repeat(300)] }), 400);
  assert.equal(digests({ paper_ids: "acl:1" }), 400);
  assert.equal(digests({ paper_ids: ["acl:1"], search_id: "nosuchsearch" }), 404);
  assert.equal(h.browser("GET", "/digests").status, 400);
  assert.equal(h.browser("GET", "/digests", undefined, "?ids=a%20b").status, 400);

  assert.equal(h.browser("GET", `/searches/${id}/events`, undefined, "?after=-1").status, 400);
  assert.equal(h.browser("GET", `/searches/${id}/events`, undefined, "?after=abc").status, 400);
  assert.equal(h.browser("GET", "/searches/x").status, 404);
  assert.equal(h.browser("GET", "/searches/nosuchsearch").status, 404);
  assert.equal(h.browser("GET", `/searches/${id}/nope`).status, 404);
  assert.equal(h.browser("GET", "/nope").status, 404);
  const wrong = h.browser("PUT", "/state");
  assert.deepEqual([wrong.status, wrong.headers], [405, { Allow: "GET" }]);
  assert.equal(h.browser("GET", `/searches/${id}/control`).status, 405);

  const before = h.emit([]).body.last_seq;
  const ev = (e: unknown) => h.emit([{ search_id: id, type: "status", data: { status: "scoring" } }, e]).status;
  assert.equal(ev({ search_id: id, type: "telepathy", data: {} }), 400);
  assert.equal(ev({ search_id: id, type: "status", data: { status: "sleeping" } }), 400);
  assert.equal(ev({ search_id: id, type: "status" }), 400);
  assert.equal(ev({ search_id: "x", type: "status", data: { status: "done" } }), 400);
  assert.equal(ev({ search_id: id, type: "batch_done", data: { batch_no: 1, results: "none" } }), 400);
  assert.equal(ev({ search_id: id, type: "rescored", data: { paper_id: "acl:1", score: 7 } }), 400);
  assert.equal(ev({ search_id: id, type: "digest_status", data: { paper_id: "acl:1", status: "lost" } }), 400);
  assert.equal(ev("string event"), 400);
  // a rejected call writes nothing, not even its valid events
  assert.equal(h.emit([]).body.last_seq, before);
  assert.equal(h.browser("GET", `/searches/${id}`).body.search.status, "queued");
  assert.equal(
    h.emit(Array.from({ length: 201 }, () => ({ search_id: id, type: "waiting_slot", data: { seconds: 1 } }))).status,
    400,
  );
  assert.equal(h.runner("POST", "/events", { events: "x" }).status, 400);

  const poll = (body: unknown) => h.runner("POST", "/poll", body).status;
  assert.equal(poll({ version: "1", busy: false, after_cmd: 0 }), 400);
  assert.equal(poll({ runner_id: "r", version: "1", busy: "no", after_cmd: 0 }), 400);
  assert.equal(poll({ runner_id: "r", version: "1", busy: false, after_cmd: -1 }), 400);
  assert.equal(poll({ runner_id: "r", version: "1", busy: false, after_cmd: 1.5 }), 400);
  assert.equal(h.runner("PUT", "/digests/acl%3A1", { digest: "text" }).status, 400);
  assert.equal(h.runner("PUT", "/digests/acl%3A1", { digest: {}, meta: [] }).status, 400);
  assert.equal(h.runner("PUT", "/digests/bad%20id", { digest: {} }).status, 404);
  assert.equal(h.runner("PUT", "/digests/acl:1/", { digest: {} }).status, 404);
  assert.equal(h.runner("PUT", "/digests/acl:1//x", { digest: {} }).status, 404);
  assert.equal(h.runner("GET", "/poll").status, 405);
  assert.equal(h.runner("POST", "/nope", {}).status, 404);
});

// ------------------------------------------------------------------ visibility, budget, reset, idempotency

test("only a visible tab (or a mutation) keeps the runner hot; a hidden tab does not", () => {
  const h = makeHub();
  const pollMs = (after = 0) => h.poll(after).body.poll_ms;
  assert.equal(pollMs(), POLL_COLD_MS);

  // a hidden tab polling all day leaves the runner cold
  for (let i = 0; i < 5; i++) {
    assert.equal(h.tab("0", "GET", "/state").status, 200);
    h.advance(10_000);
    assert.equal(pollMs(), POLL_COLD_MS);
  }
  // anything but "1" counts as hidden
  h.tab("yes", "GET", "/state");
  assert.equal(pollMs(), POLL_COLD_MS);

  // a visible tab: hot for 120 s
  h.tab("1", "GET", "/state");
  h.advance(119_000);
  assert.equal(pollMs(), POLL_HOT_MS);
  h.advance(2_000);
  assert.equal(pollMs(), POLL_COLD_MS);

  // no header at all (an older page) counts as visible
  h.browser("GET", "/state");
  assert.equal(pollMs(), POLL_HOT_MS);
  h.advance(121_000);
  assert.equal(pollMs(), POLL_COLD_MS);

  // a mutation from a hidden tab still counts: someone acted
  const r = h.tab("0", "POST", "/searches", { query: "claim verification", mode: "quick" });
  assert.equal(r.status, 201);
  assert.equal(h.poll(1).body.commands.length, 0);
  assert.equal(pollMs(1), POLL_HOT_MS, "mutation, no command pending");
  h.advance(121_000);
  h.tab("0", "DELETE", `/searches/${r.body.id}`);
  assert.equal(pollMs(2), POLL_HOT_MS);
  h.advance(121_000);
  assert.equal(pollMs(2), POLL_COLD_MS);

  // the timestamp write stays throttled, and hidden reads never persist it
  const saved = () => h.db.prepare("SELECT value FROM meta WHERE key = 'last_browser_at'").get() as { value: string } | undefined;
  const before = saved()?.value;
  h.tab("0", "GET", "/state");
  assert.equal(saved()?.value, before);
  h.tab("1", "GET", "/state");
  assert.equal(saved()?.value, String(h.now()));
  h.advance(10_000);
  h.tab("1", "GET", "/state");
  assert.equal(saved()?.value, String(h.now() - 10_000), "at most one write per 30 s");
  const again = makeHub({}, h.db, h.now());
  assert.equal(again.poll(2).body.poll_ms, POLL_HOT_MS, "a restart keeps the saved activity");
});

test("request budget: every request counted per UTC day, persisted in steps, reset at midnight", () => {
  const h = makeHub();
  const budget = () => h.browser("GET", "/state").body.budget;
  assert.deepEqual(budget(), { day: "2026-12-03", requests: 1, soft_limit: SOFT_DAILY, saver: false });
  h.poll(0);
  h.emit([]);
  h.runner("POST", "/nope", {}); // a 404 is still a request the hub handled
  h.tab("0", "GET", "/state");
  h.browser("GET", "/searches/nosuchsearch");
  assert.equal(budget().requests, 7);

  // persisted every BUDGET_SAVE_EVERY requests (or 60 s), not on every request
  const stored = () => {
    const row = h.db.prepare("SELECT value FROM meta WHERE key = 'budget'").get() as { value: string } | undefined;
    return row ? (JSON.parse(row.value) as { day: string; requests: number }) : null;
  };
  assert.equal(stored(), null);
  for (let i = 7; i < BUDGET_SAVE_EVERY - 1; i++) h.poll(0);
  assert.equal(stored(), null, "99 requests: nothing written yet");
  h.poll(0);
  assert.deepEqual(stored(), { day: "2026-12-03", requests: BUDGET_SAVE_EVERY });
  for (let i = 0; i < 10; i++) h.poll(0);
  assert.equal(stored()?.requests, BUDGET_SAVE_EVERY);
  h.advance(60_000);
  h.poll(0);
  assert.equal(stored()?.requests, BUDGET_SAVE_EVERY + 11, "60 s passed: written");

  // an eviction loses at most the unsaved tail
  for (let i = 0; i < 5; i++) h.poll(0);
  const restarted = makeHub({}, h.db, h.now());
  assert.equal(restarted.browser("GET", "/state").body.budget.requests, BUDGET_SAVE_EVERY + 12);

  // a hub that wakes up on the next UTC day, with yesterday's count stored, starts from zero
  const midnight = Date.parse("2026-12-04T00:00:00.000Z");
  assert.equal(stored()?.day, "2026-12-03");
  const nextDay = makeHub({}, h.db, midnight + 500);
  assert.deepEqual(nextDay.browser("GET", "/state").body.budget, { day: "2026-12-04", requests: 1, soft_limit: SOFT_DAILY, saver: false });
  // and a running hub rolls over at midnight
  h.advance(midnight - 1 - h.now());
  assert.equal(budget().day, "2026-12-03");
  h.advance(1);
  assert.deepEqual(budget(), { day: "2026-12-04", requests: 1, soft_limit: SOFT_DAILY, saver: false });
});

test("saver mode: past the soft limit a watching browser no longer keeps the runner hot", () => {
  const h = makeHub({ softDaily: 10 });
  h.tab("1", "GET", "/state");
  assert.equal(h.poll(0).body.poll_ms, POLL_HOT_MS);
  while (h.browser("GET", "/state").body.budget.requests <= 10) h.poll(0);
  const b = h.browser("GET", "/state").body.budget;
  assert.deepEqual([b.saver, b.soft_limit, b.requests > 10], [true, 10, true]);
  assert.equal(h.poll(0).body.poll_ms, POLL_COLD_MS, "browser active, but saving requests");

  // a user action still reaches the runner fast
  const id = h.create();
  let r = h.poll(0);
  assert.deepEqual([r.body.commands.length, r.body.poll_ms], [1, POLL_HOT_MS]);
  r = h.poll(1);
  assert.deepEqual([r.body.commands.length, r.body.poll_ms], [0, POLL_COLD_MS]);
  assert.equal(h.browser("GET", `/searches/${id}`).status, 200, "the browser API keeps answering");

  // the next UTC day is back to normal
  h.advance(Date.parse("2026-12-04T00:00:01Z") - h.now());
  h.tab("1", "GET", "/state");
  assert.equal(h.browser("GET", "/state").body.budget.saver, false);
  assert.equal(h.poll(1).body.poll_ms, POLL_HOT_MS);
});

test("max_cmd_id: the highest command id ever issued, through pruning and restarts", () => {
  const h = makeHub();
  assert.equal(h.poll(0).body.max_cmd_id, 0);
  for (let i = 0; i < 300; i++) h.browser("POST", "/digests", { paper_ids: [`acl:p${i}`] });
  assert.equal(h.poll(0).body.max_cmd_id, 300);
  // the runner acknowledged everything: old commands are pruned, the max stays
  let r = h.poll(300);
  assert.deepEqual([r.body.commands.length, r.body.max_cmd_id], [0, 300]);
  assert.ok((h.db.prepare("SELECT COUNT(*) AS n FROM commands").get() as { n: number }).n <= 100);
  // even if every row were gone, a restarted hub never hands out an id twice
  h.db.exec("DELETE FROM commands");
  const again = makeHub({}, h.db);
  assert.equal(again.poll(300).body.max_cmd_id, 300);
  again.browser("POST", "/digests", { paper_ids: ["acl:new"] });
  r = again.poll(300);
  assert.deepEqual([r.body.commands.map((c: { cmd_id: number }) => c.cmd_id), r.body.max_cmd_id], [[301], 301]);
  // a runner far ahead of the hub (its storage was reset) sees max_cmd_id below its cursor
  const fresh = makeHub();
  fresh.create();
  r = fresh.poll(301);
  assert.deepEqual([r.body.commands, r.body.max_cmd_id], [[], 1]);
  assert.equal(fresh.poll(0).body.commands[0].cmd_id, 1, "after the runner resets its cursor");
});

test("runner events are idempotent per runner: a resend is skipped, a dropped event only skips ahead", () => {
  const h = makeHub();
  const id = h.create();
  const st = (status: string) => ({ search_id: id, type: "status", data: { status } });
  const wait = { search_id: id, type: "waiting_slot", data: { seconds: 1 } };
  const logged = () => h.browser("GET", `/searches/${id}/events`).body.events.map((e: { type: string; data: { status?: string } }) => e.data.status ?? e.type);

  let r = h.emitSeq("runner-a", [[1, st("keyword")], [2, st("drafting")], [3, wait]]);
  assert.deepEqual(r.body, { ok: true, last_seq: 3, ignored_ids: [] });
  // the answer got lost: the runner sends the same chunk again
  r = h.emitSeq("runner-a", [[1, st("keyword")], [2, st("drafting")], [3, wait]]);
  assert.deepEqual(r.body, { ok: true, last_seq: 3, duplicates: 3, ignored_ids: [] });
  // partly new
  r = h.emitSeq("runner-a", [[3, wait], [4, st("planning")], [5, st("scoring")]]);
  assert.deepEqual(r.body, { ok: true, last_seq: 5, duplicates: 1, ignored_ids: [] });
  // rseq 6 was dropped by the runner (invalid): 7 is new, and 6 arriving late is old
  r = h.emitSeq("runner-a", [[7, st("done")]]);
  assert.deepEqual(r.body, { ok: true, last_seq: 6, ignored_ids: [] });
  r = h.emitSeq("runner-a", [[6, st("scoring")]]);
  assert.deepEqual(r.body, { ok: true, last_seq: 6, duplicates: 1, ignored_ids: [] });
  assert.equal(h.browser("GET", `/searches/${id}`).body.search.status, "done", "an old status is not re-applied");
  assert.deepEqual(logged(), ["keyword", "drafting", "waiting_slot", "planning", "scoring", "done"]);

  // a call the hub rejects stores nothing and does not move the mark
  r = h.emitSeq("runner-a", [[8, wait], [9, { search_id: id, type: "telepathy", data: {} }]]);
  assert.equal(r.status, 400);
  r = h.emitSeq("runner-a", [[8, wait]]);
  assert.deepEqual(r.body, { ok: true, last_seq: 7, ignored_ids: [] });
  // the halves of a split chunk after a 400: the first half, then the rest past the bad one
  r = h.emitSeq("runner-a", [[9, wait], [10, wait]]);
  assert.deepEqual(r.body, { ok: true, last_seq: 9, ignored_ids: [] });

  // marks are per runner; events without rseq or runner_id are always stored
  assert.deepEqual(h.emitSeq("runner-b", [[1, wait]]).body, { ok: true, last_seq: 10, ignored_ids: [] });
  assert.deepEqual(h.runner("POST", "/events", { runner_id: "runner-a", events: [wait] }).body, { ok: true, last_seq: 11, ignored_ids: [] });
  assert.deepEqual(h.emit([{ rseq: 1, ...wait }]).body, { ok: true, last_seq: 12, ignored_ids: [] });
  // a digest status that was already applied is not applied again
  const A = "acl:2025.acl-long.9";
  h.emitSeq("runner-a", [[11, { search_id: null, type: "digest_status", data: { paper_id: A, status: "fetching" } }]]);
  h.emitSeq("runner-a", [[12, { search_id: null, type: "digest_status", data: { paper_id: A, status: "failed", reason: "no PDF" } }]]);
  h.emitSeq("runner-a", [[11, { search_id: null, type: "digest_status", data: { paper_id: A, status: "fetching" } }]]);
  assert.equal(h.browser("GET", "/digests", undefined, `?ids=${A}`).body.items[0].status, "failed");

  // the marks survive a restart
  const again = makeHub({}, h.db);
  r = again.emitSeq("runner-a", [[10, wait], [12, wait], [13, wait]]);
  assert.deepEqual(r.body, { ok: true, last_seq: 13, duplicates: 2, ignored_ids: [] });
  r = again.emitSeq("runner-b", [[1, wait]]);
  assert.deepEqual(r.body, { ok: true, last_seq: 13, duplicates: 1, ignored_ids: [] });

  // validation
  for (const bad of [0, -1, 1.5, "3", true]) {
    assert.equal(again.emitSeq("runner-a", [[bad as number, wait]]).status, 400, String(bad));
  }
  assert.equal(again.runner("POST", "/events", { runner_id: "", events: [] }).status, 400);
  assert.equal(again.runner("POST", "/events", { runner_id: 7, events: [] }).status, 400);
  assert.equal(again.runner("POST", "/events", { runner_id: "x".repeat(101), events: [] }).status, 400);
});

test("event marks are kept for the 20 most recently active runners", () => {
  const h = makeHub();
  const id = h.create();
  const wait = { search_id: id, type: "waiting_slot", data: { seconds: 1 } };
  for (let i = 0; i < 21; i++) {
    h.advance(1000);
    assert.equal(h.emitSeq(`runner-${i}`, [[5, wait]]).status, 200);
  }
  assert.equal((h.db.prepare("SELECT COUNT(*) AS n FROM runner_marks").get() as { n: number }).n, 20);
  // runner-0 was the least recently active: forgotten; runner-1 and runner-20 are kept
  assert.equal(h.emitSeq("runner-1", [[5, wait]]).body.duplicates, 1);
  assert.equal(h.emitSeq("runner-20", [[5, wait]]).body.duplicates, 1);
  assert.equal(h.emitSeq("runner-0", [[5, wait]]).body.duplicates, undefined);
});

// The text a runner sends with a lost search (P9); the hub's fallback is the same.
const LOST_TEXT =
  "The runner on your computer has no record of this search (its database was reset or replaced). " +
  "Results so far are kept; start a new search to read the rest.";

test("open_ids: the unfinished searches a runner must already have, only for this hub's hub_id", () => {
  const h = makeHub();
  const [a, b, c] = ["first search", "second search", "third search"].map((q) => h.create(q));
  const open = (after: number, hub?: string | null) => h.poll(after, false, hub === undefined ? h.hubId() : hub).body.open_ids;
  // nothing handled yet: the creates come in this answer
  let r = h.poll(0);
  assert.deepEqual([r.body.commands.length, r.body.open_ids], [3, []]);
  // a search whose search.create is above the cursor is not listed (not handled yet)
  assert.deepEqual(open(2), [a, b]);
  // another hub's id, or none stored yet: the cursor counts another hub's commands
  assert.deepEqual(open(2, null), []);
  assert.deepEqual(open(2, "5b1d7c52-8f0e-4d3a-9c6b-2a4e8f1d0c37"), []);
  assert.deepEqual(open(3), [a, b, c]);

  // in review, paused or queued again: still unfinished, still listed
  h.emit([
    { search_id: a, type: "status", data: { status: "review" } },
    { search_id: b, type: "status", data: { status: "paused" } },
  ]);
  assert.deepEqual(open(3), [a, b, c]);
  // done, stopped (also the page's optimistic Stop) and failed ones are not
  h.emit([{ search_id: a, type: "status", data: { status: "done" } }]);
  assert.equal(h.browser("POST", `/searches/${b}/control`, { action: "stop" }).status, 200);
  assert.deepEqual(open(4), [c]);
  h.emit([{ search_id: c, type: "status", data: { status: "failed", error: "5 consecutive batch failures" } }]);
  assert.deepEqual(open(4), []);
  // ... until they run again
  assert.equal(h.browser("POST", `/searches/${c}/control`, { action: "resume" }).status, 200);
  assert.deepEqual(open(5), [c]);

  // A runner with a fresh database (this hub's id stored from its first poll): its
  // cursor 0 counts none of the searches, even those a runner before it acknowledged
  // (commands it will never get) ...
  const d = h.create("fourth search");
  r = h.poll(0);
  assert.deepEqual([r.body.commands.map((x: { search_id: string }) => x.search_id), r.body.open_ids, r.body.max_cmd_id], [[d], [], 6]);
  // ... until its cursor passes their search.create (handled commands, or max_cmd_id
  // taken as the cursor after an answer with no command)
  assert.deepEqual(open(5), [c]);
  assert.deepEqual(open(6), [c, d]);

  // kept in storage: the same after a restart
  const again = makeHub({}, h.db);
  assert.deepEqual(again.poll(6, false, h.hubId()).body.open_ids, [c, d]);
  // deleted: gone
  h.browser("DELETE", `/searches/${c}`);
  assert.deepEqual(open(7), [d]);
});

test("open_ids: oldest first, at most 200", () => {
  const h = makeHub({ maxSearches: 300 });
  const ids = Array.from({ length: OPEN_IDS_MAX + 5 }, (_, i) => h.create(`search number ${i}`));
  const r = h.poll(ids.length);
  assert.equal(OPEN_IDS_MAX, 200);
  assert.deepEqual(r.body.open_ids, ids.slice(0, OPEN_IDS_MAX));
});

test("storage from before create_cmd: the column is added once, and its old searches are never listed", () => {
  const db = new DatabaseSync(":memory:");
  // the searches and meta tables as the previous hub version made them
  db.exec(`CREATE TABLE searches (
     id TEXT PRIMARY KEY, created TEXT NOT NULL, status TEXT NOT NULL,
     n_events INTEGER NOT NULL DEFAULT 0, snapshot TEXT NOT NULL) WITHOUT ROWID`);
  db.exec("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID");
  db.exec("CREATE TABLE commands (cmd_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, search_id TEXT, payload TEXT NOT NULL, created TEXT NOT NULL)");
  const created = new Date(T0 - 60_000).toISOString();
  const old = {
    id: "oldsearch01", query: "an older search", mode: "quick", status: "scoring", spec: null, progress: null, error: null,
    can_continue: false, created, updated: created, started: created, finished: null,
  };
  db.prepare("INSERT INTO searches (id, created, status, n_events, snapshot) VALUES (?, ?, ?, 0, ?)").run(old.id, created, old.status, JSON.stringify(old));
  db.prepare("INSERT INTO commands VALUES (1, 'search.create', ?, '{}', ?)").run(old.id, created);
  db.prepare("INSERT INTO meta VALUES ('hub_id', 'old-hub-0001'), ('cmd_acked', '1')").run();

  const h = makeHub({}, db);
  const columns = () => (db.prepare("SELECT name FROM pragma_table_info('searches')").all() as { name: string }[]).map((x) => x.name);
  assert.ok(columns().includes("create_cmd"));
  const schema = () => (db.prepare("SELECT value FROM meta WHERE key = 'schema'").get() as { value: string }).value;
  assert.equal(schema(), "1");
  assert.equal(h.browser("GET", `/searches/${old.id}`).body.search.status, "scoring", "the old search is kept");
  // unfinished, but with no recorded search.create: never listed
  assert.deepEqual(h.poll(1, false, "old-hub-0001").body.open_ids, []);
  const fresh = h.create("a new search");
  assert.deepEqual(h.poll(2, false, "old-hub-0001").body.open_ids, [fresh]);
  // a restart does not run the change again
  const again = makeHub({}, db);
  assert.equal(schema(), "1");
  assert.deepEqual(again.poll(2, false, "old-hub-0001").body.open_ids, [fresh]);
  // a new storage gets the column the same way
  const blank = makeHub();
  assert.equal((blank.db.prepare("SELECT value FROM meta WHERE key = 'schema'").get() as { value: string }).value, "1");
});

test("a search the runner has no record of: lost, failed with the reason, and it cannot run again", () => {
  const h = makeHub();
  const quick = h.create("was being read");
  const review = h.create("waiting in review", "full");
  const other = h.create("still fine");
  h.poll(0);
  h.emit([
    { search_id: quick, type: "status", data: { status: "scoring" } },
    { search_id: quick, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, zeros: 59, results: [result("acl:kept", 2)] } },
    { search_id: review, type: "spec", data: { spec: SPEC, seconds: 1 } },
    { search_id: review, type: "status", data: { status: "review" } },
    { search_id: other, type: "status", data: { status: "scoring" } },
  ]);
  assert.deepEqual(h.poll(3).body.open_ids, [quick, review, other]);
  const snap = (id: string) => h.browser("GET", `/searches/${id}`).body;
  // the runner (a new database) answers open_ids, or a control for a search it lacks
  h.advance(5_000);
  let r = h.emit([
    { search_id: quick, type: "status", data: { status: "failed", error: LOST_TEXT, lost: true } },
    // the status is failed whatever the event says; the hub has its own text if none is sent
    { search_id: review, type: "status", data: { status: "review", lost: true } },
  ]);
  assert.equal(r.status, 200, JSON.stringify(r.body));
  let s = snap(quick);
  assert.deepEqual(
    [s.search.status, s.search.lost, s.search.error, s.search.can_continue, s.search.finished],
    ["failed", true, LOST_TEXT, false, new Date(T0 + 5_000).toISOString()],
  );
  assert.deepEqual(s.results.map((x: { paper: { id: string } }) => x.paper.id), ["acl:kept"], "results so far are kept");
  assert.deepEqual([snap(review).search.status, snap(review).search.lost, snap(review).search.error], ["failed", true, LOST_ERROR]);
  assert.equal(LOST_ERROR, LOST_TEXT);
  assert.deepEqual(h.poll(3).body.open_ids, [other], "a lost search is finished");
  // the list says so too; other searches carry no lost field
  const summaries = new Map(h.browser("GET", "/state").body.searches.map((x: { id: string }) => [x.id, x]));
  assert.equal((summaries.get(quick) as { lost?: boolean }).lost, true);
  assert.equal("lost" in (summaries.get(other) as object), false);
  assert.equal("lost" in snap(other).search, false);

  // nothing can run it again: 409 with a short reason, and no command is queued
  const before = h.poll(3).body.max_cmd_id;
  const refused = [
    h.browser("POST", `/searches/${quick}/control`, { action: "resume" }),
    h.browser("POST", `/searches/${quick}/control`, { action: "continue_full" }),
    h.browser("POST", `/searches/${review}/start`, {}),
    h.browser("POST", `/searches/${review}/start`, { spec: SPEC }),
    h.browser("PATCH", `/searches/${review}/spec`, { spec: SPEC }),
  ];
  for (const x of refused) assert.deepEqual([x.status, x.body], [409, { error: LOST_CONFLICT }]);
  assert.equal(LOST_CONFLICT, "The runner no longer has this search; start a new search.");
  assert.equal(h.poll(3).body.max_cmd_id, before);
  // the mark is kept in storage
  const again = makeHub({}, h.db);
  assert.equal(again.browser("GET", `/searches/${quick}`).body.search.lost, true);
  assert.equal(again.browser("POST", `/searches/${quick}/control`, { action: "resume" }).status, 409);

  // pause / stop / delete are not refused for being lost (a failed search has nothing to
  // pause or stop: the usual answers); delete takes it off the page
  r = h.browser("POST", `/searches/${quick}/control`, { action: "stop" });
  assert.deepEqual([r.status, r.body.error], [409, "The search is already failed."]);
  r = h.browser("POST", `/searches/${quick}/control`, { action: "pause" });
  assert.deepEqual([r.status, r.body.error], [409, "Cannot pause a search that is failed."]);
  assert.equal(h.browser("DELETE", `/searches/${quick}`).status, 200);
  assert.equal(h.browser("GET", `/searches/${quick}`).status, 404);

  // a later status from the runner itself (its old database came back): no longer lost
  h.emit([{ search_id: review, type: "status", data: { status: "review" } }]);
  s = snap(review).search;
  assert.deepEqual([s.status, "lost" in s, s.error], ["review", false, null]);
  assert.equal(h.browser("POST", `/searches/${review}/start`, {}).status, 200);

  // validation: a boolean when present
  for (const bad of ["yes", 1, null, {}]) {
    r = h.emit([{ search_id: other, type: "status", data: { status: "failed", lost: bad } }]);
    assert.equal(r.status, 400, JSON.stringify(bad));
  }
  assert.equal(snap(other).search.status, "scoring", "a rejected call changes nothing");
  h.emit([{ search_id: other, type: "status", data: { status: "paused", lost: false } }]);
  assert.deepEqual([snap(other).search.status, "lost" in snap(other).search], ["paused", false]);
});

test("retention never drops a lost search: it keeps its results until the user deletes it", () => {
  const h = makeHub();
  // a long full screening, paused with a result
  const paused = h.create("table claim verification", "full");
  h.emit([
    { search_id: paused, type: "plan", data: { total_batches: 865, total_papers: 57899 } },
    { search_id: paused, type: "batch_done", data: { batch_no: 0, kind: "mixed", n: 60, seconds: 1, zeros: 59, results: [result("acl:kept", 3)] } },
    { search_id: paused, type: "status", data: { status: "paused" } },
  ]);
  // months of quick searches later the hub is full; all of them are finished
  for (let i = 0; i < 120; i++) {
    h.advance(60_000);
    const id = h.create(`quick topic number ${i}`);
    h.emit([{ search_id: id, type: "status", data: { status: "done" } }]);
  }
  assert.equal(h.browser("GET", "/state").body.searches.length, 50);
  // the runner's database was reset: it reports the paused search lost
  h.advance(1000);
  h.emit([{ search_id: paused, type: "status", data: { status: "failed", error: LOST_ERROR, lost: true } }]);
  // Search again (same words and mode): an older finished search makes room, not the lost one
  h.advance(1000);
  const again = h.create("table claim verification", "full");
  const s = h.browser("GET", `/searches/${paused}`);
  assert.equal(s.status, 200, "the lost search is kept");
  assert.equal(s.body.search.lost, true);
  assert.deepEqual(s.body.results.map((x: { paper: { id: string } }) => x.paper.id), ["acl:kept"], "with its results");
  const listed = h.browser("GET", "/state").body.searches.map((x: { id: string }) => x.id);
  assert.equal(listed.length, 50);
  assert.ok(listed.includes(paused) && listed.includes(again));
  const dropped = (h.db.prepare("SELECT search_id FROM commands WHERE kind = 'search.delete'").all() as { search_id: string }[])
    .map((r) => r.search_id);
  assert.equal(dropped.includes(paused), false, "the runner is not told to delete it");

  // only lost and unfinished searches left: refused (the reason says to delete one), nothing dropped
  const small = makeHub({ maxSearches: 2 });
  const lost = small.create("first topic");
  const running = small.create("second topic");
  small.emit([
    { search_id: lost, type: "status", data: { status: "failed", lost: true } },
    { search_id: running, type: "status", data: { status: "scoring" } },
  ]);
  const before = small.poll(0).body.max_cmd_id;
  const r = small.browser("POST", "/searches", { query: "third topic", mode: "quick" });
  assert.equal(r.status, 409);
  assert.match(r.body.error, /^The hub keeps at most 2 searches\. None can make room: .*the runner lost them\. Stop or delete /);
  assert.equal(small.poll(0).body.max_cmd_id, before, "no command was queued");
  for (const id of [lost, running]) assert.equal(small.browser("GET", `/searches/${id}`).status, 200, id);
  // deleting the lost search makes room
  assert.equal(small.browser("DELETE", `/searches/${lost}`).status, 200);
  assert.equal(small.browser("POST", "/searches", { query: "third topic", mode: "quick" }).status, 201);
  assert.equal(small.browser("GET", `/searches/${running}`).status, 200);
});

test("a digest asked for in a lost search is queued without the search: no re-score can follow", () => {
  const h = makeHub();
  const lost = h.create("a search the runner lost");
  const fine = h.create("a search the runner has");
  h.emit([{ search_id: lost, type: "status", data: { status: "failed", lost: true } }]);
  const after = h.poll(0).body.max_cmd_id;
  let r = h.browser("POST", "/digests", { paper_ids: ["acl:a"], search_id: lost });
  assert.deepEqual([r.status, r.body], [200, { queued: 1 }]);
  r = h.browser("POST", "/digests", { paper_ids: ["acl:b"], search_id: fine });
  assert.deepEqual([r.status, r.body], [200, { queued: 1 }]);
  const cmds = h.poll(after).body.commands.map((c: { kind: string; search_id?: string; payload: unknown }) => [c.kind, c.search_id, c.payload]);
  assert.deepEqual(cmds, [
    ["digest.request", undefined, { paper_ids: ["acl:a"] }],
    ["digest.request", fine, { paper_ids: ["acl:b"], search_id: fine }],
  ]);
  // the digest itself is queued all the same (it is shared by every search)
  r = h.browser("GET", "/digests", undefined, "?ids=acl:a");
  assert.deepEqual(r.body.items.map((x: { paper_id: string; status: string }) => [x.paper_id, x.status]), [["acl:a", "queued"]]);
  // an unknown search is still a 404
  assert.equal(h.browser("POST", "/digests", { paper_ids: ["acl:c"], search_id: "nosuchsearch" }).status, 404);
  // once the runner reports the search again, digests are linked to it again
  h.emit([{ search_id: lost, type: "status", data: { status: "paused" } }]);
  h.browser("POST", "/digests", { paper_ids: ["acl:d"], search_id: lost });
  const last = h.poll(after).body.commands.at(-1);
  assert.deepEqual([last.search_id, last.payload], [lost, { paper_ids: ["acl:d"], search_id: lost }]);
});

test("a status after a lost one clears the mark and the lost error, whatever the status", () => {
  const h = makeHub();
  const snap = (id: string) => h.browser("GET", `/searches/${id}`).body.search;
  const lose = (id: string, error?: string) =>
    h.emit([{ search_id: id, type: "status", data: { status: "failed", lost: true, ...(error ? { error } : {}) } }]);
  for (const status of ["review", "paused", "queued", "scoring", "done", "stopped"]) {
    for (const error of [undefined, "its database was replaced"]) {
      const id = h.create(`a search that comes back as ${status}`, "full");
      lose(id, error);
      assert.equal(snap(id).error, error ?? LOST_ERROR);
      h.emit([{ search_id: id, type: "status", data: { status } }]);
      const s = snap(id);
      assert.deepEqual([s.status, "lost" in s, s.error], [status, false, null], `${status} after lost (${error ?? "LOST_ERROR"})`);
    }
  }
  // a failed status without the mark: its own message, else the usual text, never the lost one
  const failed = h.create("a search that comes back failed");
  lose(failed);
  h.emit([{ search_id: failed, type: "status", data: { status: "failed" } }]);
  assert.deepEqual([snap(failed).error, "lost" in snap(failed)], ["The search failed.", false]);
  lose(failed);
  h.emit([{ search_id: failed, type: "status", data: { status: "failed", message: "glm is down" } }]);
  assert.equal(snap(failed).error, "glm is down");
  // an error of the new event's own is kept
  const own = h.create("a search that comes back with its own error");
  lose(own);
  h.emit([{ search_id: own, type: "status", data: { status: "paused", error: "paused after a glm error" } }]);
  assert.deepEqual([snap(own).status, snap(own).error, "lost" in snap(own)], ["paused", "paused after a glm error", false]);

  // the 409 gates follow the mark: a paused one can be resumed again, a review one started
  const paused = h.create("paused when its runner restarted", "full");
  const review = h.create("in review when its runner restarted", "full");
  h.emit([{ search_id: review, type: "spec", data: { spec: SPEC, seconds: 1 } }]);
  lose(paused);
  lose(review);
  assert.equal(h.browser("POST", `/searches/${paused}/control`, { action: "resume" }).status, 409);
  assert.equal(h.browser("POST", `/searches/${review}/start`, {}).status, 409);
  // a restarted runner reports each of its review and paused searches once
  h.emit([
    { search_id: paused, type: "status", data: { status: "paused" } },
    { search_id: review, type: "status", data: { status: "review" } },
  ]);
  // the cleared mark and error are stored
  const again = makeHub({}, h.db);
  for (const id of [paused, review]) {
    const s = again.browser("GET", `/searches/${id}`).body.search;
    assert.deepEqual(["lost" in s, s.error], [false, null], id);
  }
  assert.equal(h.browser("PATCH", `/searches/${review}/spec`, { spec: SPEC }).status, 200);
  assert.equal(h.browser("POST", `/searches/${review}/start`, {}).status, 200);
  assert.equal(h.browser("POST", `/searches/${paused}/control`, { action: "resume" }).status, 200);
  assert.deepEqual([snap(paused).status, snap(paused).error], ["queued", null]);
});

test("poll_ms: a busy runner polls every 5 s instead of 15 s; hot and saver mode are unchanged", () => {
  const h = makeHub({ softDaily: 40 });
  const pollMs = (busy: boolean, after = 0) => h.poll(after, busy).body.poll_ms;
  assert.equal(POLL_BUSY_MS, 5000);
  // nobody watching: cold when idle, 5 s while working
  assert.equal(pollMs(false), POLL_COLD_MS);
  assert.equal(pollMs(true), POLL_BUSY_MS);
  assert.equal(pollMs(false), POLL_COLD_MS, "busy is read from each poll");
  // a watching browser or a pending command: hot, busy or not
  h.tab("1", "GET", "/state");
  assert.equal(pollMs(true), POLL_HOT_MS);
  assert.equal(pollMs(false), POLL_HOT_MS);
  h.advance(121_000);
  assert.equal(pollMs(true), POLL_BUSY_MS);
  h.tab("0", "POST", "/digests", { paper_ids: ["acl:2025.acl-long.1"] });
  h.advance(121_000);
  let r = h.poll(0, true);
  assert.deepEqual([r.body.commands.length, r.body.poll_ms], [1, POLL_HOT_MS]);
  assert.equal(pollMs(true, 1), POLL_BUSY_MS);

  // saver mode: busy no longer speeds it up; commands still do
  while (!h.browser("GET", "/state").body.budget.saver) h.poll(1);
  assert.equal(pollMs(true, 1), POLL_COLD_MS);
  assert.equal(pollMs(false, 1), POLL_COLD_MS);
  h.tab("1", "GET", "/state");
  assert.equal(pollMs(true, 1), POLL_COLD_MS, "watched and busy, but saving requests");
  h.create();
  r = h.poll(1, true);
  assert.deepEqual([r.body.commands.length, r.body.poll_ms], [1, POLL_HOT_MS]);
  // the next UTC day: busy polling is back
  h.advance(Date.parse("2026-12-04T00:00:01Z") - h.now());
  assert.equal(pollMs(true, 2), POLL_BUSY_MS);
});
