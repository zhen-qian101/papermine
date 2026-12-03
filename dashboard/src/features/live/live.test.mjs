// Tests for the live-search view model, the hub client's error sorting and the
// wording helpers: `node --test src/features/live/*.test.mjs` from dashboard/
// (Node strips the TypeScript types of the imported modules). A .mjs file because
// tsconfig.app.json type-checks everything under src/ without Node's types.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { httpApi, LiveApiError, liveHeaders, readJson, scholarHref, VISIBLE_HEADER } from "./client.ts";
import { fmtLeft, settleEta } from "./eta.ts";
import { milestone, tabPrefix } from "./hooks.ts";
import {
  answersRequest, applyEvents, cleanSpec, controlButtons, controlDelayText, controlErrorText, coverageEstimate, coverageNotes, DIGEST_SECONDS, digestRescore, etaHold,
  etaLeftMs, holdSince, isLost, isSaving, keptText, keywordRowNote, LOST_TEXT, lostErrorText, MAX_QUERY_CHARS, MAX_RESULT_PAGES, NO_DIGEST_SCORE_TEXT, noRescoreText, normCheck, parseDigest,
  passiveStatePoll, pctDone, primarySearch, rankedRows, readState, refreshFromSnapshot, requestedNoteText, retryLine, RUNNER_BUSY_POLL_S, RUNNER_SLOW_POLL_S,
  SCREENING_TIME_LABEL, SCREENING_TIME_NOTE, screeningMs, searchAgainFrom, searchAgainHref, searchPollDelay, settleRequest, specDraftOnUpdate, specProblems,
  stageSteps, stallMs, summaryError, targetBatches, variantId, viewFromSnapshot, withResultPages, withStatusSeqs,
} from "./model.ts";

const NOW = Date.parse("2026-12-03T12:00:00Z");
const ts = (s) => new Date(NOW - 60_000 + s * 1000).toISOString();

const paper = (id, extra = {}) => ({ id, title: `Paper ${id}`, authors: ["A B"], venue: "ACL 2026", year: 2026, url: null, abstract: "x", title_only: false, ...extra });
const result = (id, score, batch_no, extra = {}) => ({ paper: paper(id), score, variants: ["V0"], why: `why ${id}`, batch_no, input: "abstract", ...extra });
const progress = (extra = {}) => ({
  total_batches: 865, done_batches: 0, failed_batches: 0, total_papers: 57899, read_papers: 0, quick_batches: 12,
  relevant: { 1: 0, 2: 0, 3: 0 }, eta_s: null, rate_batches_per_min: null, random_read: 0, random_relevant: 0, ...extra,
});
const search = (extra = {}) => ({
  id: "s1", query: "tool agents", mode: "quick", status: "scoring", spec: null, progress: progress(), error: null, can_continue: false,
  created: ts(0), updated: ts(0), started: ts(0), finished: null, ...extra,
});
const ev = (seq, type, data, search_id = "s1") => ({ seq, search_id, type, data, ts: ts(seq) });

test("snapshot rows get an arrival order from their batch", () => {
  const v = viewFromSnapshot({ search: search(), results: [result("b", 1, 3), result("a", 3, 1), result("c", 3, 2)], keyword: [], last_seq: 10 }, NOW);
  assert.equal(v.lastSeq, 10);
  assert.deepEqual(rankedRows(v).map((r) => r.paper.id), ["a", "c", "b"]);
});

test("events merge in seq order; old, foreign and malformed events are ignored", () => {
  let v = viewFromSnapshot({ search: search({ status: "queued", progress: null }), results: [], keyword: [], last_seq: 5 }, NOW);
  const { view, digests } = applyEvents(v, [
    ev(9, "batch_done", { batch_no: 1, kind: "mixed", n: 60, seconds: 28, results: [result("p1", 2, 1), result("p2", 3, 1)], zeros: 58 }),
    ev(4, "status", { status: "failed" }), // already seen: skipped
    ev(6, "status", { status: "keyword" }),
    ev(7, "keyword_results", { papers: [paper("k1")], total_matches: 321 }),
    ev(8, "spec", { spec: { label: "Tool agents" }, seconds: 24.4 }),
    ev(8.5, "plan", { total_batches: 865, total_papers: 57899, quick_batches: 12, title_batches: 100, random_batches: 86, head_fraction: 0.5, seed: 1 }),
    ev(10, "progress", progress({ done_batches: 1, read_papers: 60, relevant: { 1: 0, 2: 1, 3: 1 } })),
    ev(11, "batch_started", { batch_no: 2, kind: "random", wave: "head", n: 60 }),
    ev(12, "digest_status", { paper_id: "p2", status: "digesting" }, null),
    ev(13, "rescored", { paper_id: "p2", score: 1, why: "only a side experiment" }),
    ev(14, "batch_done", { batch_no: 2, kind: "random", n: 60, seconds: 30, results: [result("p1", 2, 2)], zeros: 59 }), // re-upsert keeps arrival
    ev(15, "status", { status: "done" }, "other-search"),
    ev(16, "progress", "garbage"),
    ev(17, "waiting_slot", { seconds: 12 }),
  ], NOW);
  v = view;
  assert.equal(v.lastSeq, 17);
  assert.equal(v.search.status, "keyword");
  assert.equal(v.keywordTotal, 321);
  assert.equal(v.search.spec.label, "Tool agents");
  assert.equal(v.activity.specSeconds, 24.4);
  assert.equal(v.plan.quick_batches, 12);
  assert.equal(v.search.progress.done_batches, 1);
  assert.deepEqual(rankedRows(v).map((r) => [r.paper.id, r.score, r.arrival]), [["p2", 3, 1], ["p1", 2, 0]]);
  assert.equal(v.results.p2.digest_score, 1);
  assert.equal(v.results.p2.digest_why, "only a side experiment");
  assert.equal(digests.p2.status, "digesting");
  assert.equal(v.activity.current, null, "batch 2 finished");
  assert.equal(v.activity.lastDone.batch_no, 2);
  assert.equal(v.activity.lastDone.hits, 1);
  assert.deepEqual(v.activity.durations, [28, 30]);
  assert.equal(v.activity.waitingSlot.seconds, 12);
  // replaying the same page changes nothing
  const again = applyEvents(v, [ev(13, "rescored", { paper_id: "p2", score: 3, why: "x" })], NOW).view;
  assert.equal(again.results.p2.digest_score, 1);
});

test("a terminal status marks the view stale so the snapshot is re-read", () => {
  const v0 = viewFromSnapshot({ search: search(), results: [result("a", 2, 1)], keyword: [], last_seq: 1 }, NOW);
  const v1 = applyEvents(v0, [ev(2, "status", { status: "done" })], NOW).view;
  assert.equal(v1.stale, true);
  assert.equal(v1.search.can_continue, true, "a finished quick search can continue");
  const v2 = refreshFromSnapshot(v1, { search: search({ status: "done", can_continue: true }), results: [result("z", 3, 9), result("a", 2, 1)], keyword: [], last_seq: 2 }, NOW);
  assert.equal(v2.stale, false);
  assert.equal(v2.results.a.arrival, 0, "known rows keep their arrival");
  assert.equal(v2.results.z.arrival, 1);
});

test("batch retries and failures show until the batch finishes", () => {
  const v0 = viewFromSnapshot({ search: search(), results: [], keyword: [], last_seq: 0 }, NOW);
  const v1 = applyEvents(v0, [
    ev(1, "batch_retry", { batch_no: 5, attempt: 1, wait_s: 10, reason: "HTTP 429" }),
    ev(2, "batch_failed", { batch_no: 4, reason: "5 tries" }),
  ], NOW).view;
  assert.equal(v1.activity.retry.batch_no, 5);
  assert.deepEqual(v1.activity.failed.map((f) => f.batch_no), [4]);
  const v2 = applyEvents(v1, [
    ev(3, "batch_done", { batch_no: 5, kind: "mixed", n: 60, seconds: 20, results: [], zeros: 60 }),
    ev(4, "batch_done", { batch_no: 4, kind: "mixed", n: 60, seconds: 20, results: [], zeros: 60 }),
  ], NOW).view;
  assert.equal(v2.activity.retry, null);
  assert.deepEqual(v2.activity.failed, []);
});

test("progress: quick searches count against the quick pass, full against all batches", () => {
  const p = progress({ done_batches: 6 });
  assert.equal(targetBatches("quick", p), 12);
  assert.equal(pctDone("quick", p), 50);
  assert.equal(targetBatches("full", { ...p, quick_batches: null }), 865);
  assert.equal(pctDone("full", { ...p, quick_batches: null }), 0);
  assert.equal(pctDone("quick", progress({ done_batches: 11 })), 91, "floored, never 100 early");
  assert.equal(pctDone("quick", null), 0);
});

test("coverage estimate comes only from the random batches", () => {
  assert.equal(coverageEstimate(progress()), null);
  const c = coverageEstimate(progress({ random_read: 600, random_relevant: 6 }));
  assert.equal(c.tail.est, 579, "1% of the 57,899 unread papers");
  assert.equal(c.total.est, 579);
  assert.ok(c.tail.low < c.tail.est && c.tail.est < c.tail.high);
  assert.ok(c.tail.low > 0 && c.tail.high < 2000, `${c.tail.low}..${c.tail.high}`);
  const zero = coverageEstimate(progress({ random_read: 120, random_relevant: 0 }));
  assert.equal(zero.tail.est, 0);
  assert.equal(zero.tail.low, 0);
  assert.ok(zero.tail.high > 0, "an upper bound even with no hits");
});

test("coverage: the random hit rate applies to the unread papers only, with the papers found as the floor", () => {
  // the review case: a full screening 300 of 865 batches in, 4 of 1,800 random papers relevant, 180 found
  const p = progress({
    quick_batches: null, done_batches: 300, read_papers: 18_000, random_read: 1_800, random_relevant: 4, relevant: { 1: 60, 2: 60, 3: 60 },
  });
  const c = coverageEstimate(p);
  assert.equal(c.found, 180);
  assert.equal(c.unread, 39_899);
  assert.equal(c.tail.est, 89, "0.22% of the 39,899 unread papers");
  assert.equal(c.total.est, 269);
  assert.ok(c.total.low >= 180, "the papers found are a floor");
  assert.ok(c.share.est >= 60 && c.share.est <= 70, `share ${c.share.est}%`);
  assert.ok(c.share.high < 100, `upper share ${c.share.high}%`);
  assert.ok(c.share.low < c.share.est && c.share.est <= c.share.high);
  // a quick search: 1 random batch of 60 with 1 hit, 40 found, ~57k unread -> far from complete
  const q = coverageEstimate(progress({ done_batches: 12, read_papers: 720, random_read: 60, random_relevant: 1, relevant: { 1: 10, 2: 10, 3: 20 } }));
  assert.ok(q.tail.est > 900, `tail ${q.tail.est}`);
  assert.ok(q.share.est < 10, `share ${q.share.est}%`);
  // no hit in the sample: an upper bound on the tail, and the share stays below 100 while it may hold one more
  const z = coverageEstimate(progress({ done_batches: 300, read_papers: 18_000, random_read: 1_800, random_relevant: 0, relevant: { 1: 0, 2: 0, 3: 50 } }));
  assert.equal(z.tail.low, 0);
  assert.ok(z.tail.high >= 1);
  assert.ok(z.share.low < 100);
  // ~100% only once (almost) everything was read
  const all = coverageEstimate(progress({ done_batches: 865, read_papers: 57_899, random_read: 5_000, random_relevant: 20, relevant: { 1: 0, 2: 0, 3: 200 } }));
  assert.equal(all.unread, 0);
  assert.equal(all.tail.high, 0);
  assert.equal(all.share.est, 100);
  const one = coverageEstimate(progress({ read_papers: 57_000, random_read: 5_000, random_relevant: 20, relevant: { 1: 0, 2: 0, 3: 200 } }));
  assert.ok(one.tail.est >= 1 && one.share.est < 100, `share ${one.share.est}% with ${one.tail.est} probably unread`);
});

test("digests of different shapes parse into the eight aspects", () => {
  const d = parseDigest(
    {
      tldr: "One line.",
      paper_type: "method",
      research_areas: ["nlp", { name: "evaluation" }],
      task: "Plain string task.",
      contribution_novelty: { summary: "New loss.", evidence: { quote: "we propose", check: "approx" } },
      datasets: [{ name: "SciFact", role: "existing" }, "NewSet"],
      methodology: { text: "Fine-tuning.", quote: "we fine-tune", verified: true },
      baselines: { items: ["BM25"], evidence: "we compare" },
      key_references: [{ title: "Fact or Fiction", year: 2020, why: "dataset" }, "Plain ref", { year: 2021 }],
      unknown_key: 1,
    },
    { level: "full_text", evidence_checks: { baselines: "missing" }, coverage: { fraction: 0.8, appendix_dropped: true }, model: "glm-5.3-flash" },
  );
  assert.equal(d.tldr, "One line.");
  assert.deepEqual(d.areas, ["nlp", "evaluation"]);
  assert.equal(d.level, "fulltext");
  assert.equal(d.aspects.length, 8);
  const by = Object.fromEntries(d.aspects.map((a) => [a.key, a]));
  assert.equal(by.task.text, "Plain string task.");
  assert.equal(by.contribution.text, "New loss.");
  assert.equal(by.contribution.evidence, "we propose");
  assert.equal(by.contribution.check, "approx");
  assert.deepEqual(by.datasets.items, ["SciFact (existing)", "NewSet"]);
  assert.equal(by.methodology.check, "exact");
  assert.equal(by.baselines.check, "missing", "check from meta.evidence_checks");
  assert.equal(by.results.text, "");
  assert.deepEqual(d.references.map((r) => r.title), ["Fact or Fiction", "Plain ref"]);
  assert.deepEqual(d.coverage, ["80% of the paper's text was read", "appendices were left out"]);
  const nested = parseDigest({ aspects: { limitations: { text: "Small.", evidence: "tiny", check: "exact" } } }, null, "abstract");
  assert.equal(nested.level, "abstract");
  assert.equal(nested.aspects.find((a) => a.key === "limitations").text, "Small.");
  assert.equal(parseDigest(null, null).aspects.length, 8, "garbage in, empty aspects out");
  assert.equal(normCheck("not_found"), "missing");
  assert.equal(normCheck("Exact match"), "exact");
  assert.equal(normCheck(42), null);
  assert.deepEqual(coverageNotes("abstract only"), ["abstract only"]);
});

test("spec editing: cleaned, renumbered, and checked", () => {
  const spec = cleanSpec({
    label: "  Agents ", rewritten_query: "", description: "", core_definition: "", guard: "", interpretation_notes: [],
    variants: [{ id: "V0", label: "Core", inclusion: "x", exclusion: "" }, { id: "V1", label: "", inclusion: "", exclusion: "" }, { id: "V7", label: "Bench", inclusion: "", exclusion: "" }],
    rubric: { 3: "core", 2: "", 1: "tangent", 0: "" },
    near_misses: ["a", " ", ""], keywords: [" tool use ", ""],
  });
  assert.equal(spec.label, "Agents");
  assert.deepEqual(spec.variants.map((v) => v.id), ["V0", "V1"]);
  assert.deepEqual(spec.near_misses, ["a"]);
  assert.deepEqual(spec.keywords, ["tool use"]);
  assert.deepEqual(specProblems(spec), []);
  assert.equal(specProblems({ ...spec, label: "", variants: [] }).length, 2);
  assert.equal(variantId("v3"), "V3");
  assert.equal(variantId(3), "V3");
  assert.equal(variantId("V12_label"), "V12_label");
});

test("header picks the search glm works on first", () => {
  const sum = (id, status) => ({ id, query: id, mode: "quick", status, progress: null, can_continue: false, created: ts(0), updated: ts(0), error: null, label: null });
  assert.equal(primarySearch([sum("a", "done"), sum("b", "paused"), sum("c", "scoring")]).id, "c");
  assert.equal(primarySearch([sum("a", "review"), sum("b", "queued")]).id, "b");
  assert.equal(primarySearch([sum("a", "done")]), null);
});

test("tab prefix and spoken milestones", () => {
  const s = { id: "s1", query: "q", mode: "quick", status: "scoring", progress: progress({ done_batches: 5 }), can_continue: false, created: ts(0), updated: ts(0), error: null, label: "Agents" };
  assert.equal(tabPrefix(s), "(41%)");
  assert.equal(tabPrefix({ ...s, status: "paused" }), "(Paused 41%)");
  assert.equal(tabPrefix(null, "done"), "(Done)");
  assert.equal(tabPrefix(null), null);
  assert.equal(milestone(s, null).key, "s1-scoring-40");
  assert.equal(milestone({ ...s, progress: progress({ done_batches: 6 }) }, null).key, "s1-scoring-50");
  assert.match(milestone({ ...s, status: "review" }, null).text, /ready to review: Agents/);
  assert.equal(milestone(null, null), null);
});

test("time left wording", () => {
  assert.equal(fmtLeft(20_000), "under a minute");
  assert.equal(fmtLeft(6 * 60_000), "about 6 min");
  assert.equal(fmtLeft(72 * 60_000), "about 1 h 10 min");
  assert.equal(fmtLeft(5.6 * 3600_000), "about 5 h 40 min");
});

test("hub responses are sorted into the cases the page explains", async () => {
  const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  assert.deepEqual(await readJson(json(200, { ok: true })), { ok: true });
  const kind = async (r) => { try { await readJson(r); return "ok"; } catch (e) { assert.ok(e instanceof LiveApiError); return e.kind; } };
  assert.equal(await kind(json(403, { error: "no jwt" })), "forbidden");
  assert.equal(await kind(new Response("x", { status: 401 })), "forbidden");
  assert.equal(await kind(json(503, { error: "not configured" })), "unavailable");
  assert.equal(await kind(json(404, { error: "no such search" })), "not-found");
  assert.equal(await kind(new Response("<!doctype html>", { status: 404, headers: { "Content-Type": "text/html" } })), "not-deployed");
  assert.equal(await kind(new Response("<!doctype html>", { status: 200, headers: { "Content-Type": "text/html" } })), "not-deployed", "SPA fallback");
  assert.equal(await kind(json(409, { error: "not in review" })), "conflict");
  assert.equal(await kind(json(500, {})), "server");
  assert.equal(await kind(new Response(null, { status: 302, headers: { Location: "https://team.cloudflareaccess.com/login" } })), "signed-out");
  try { await readJson(json(403, { error: "Sign in through Cloudflare Access" })); } catch (e) { assert.equal(e.message, "Sign in through Cloudflare Access"); }
  assert.equal(scholarHref(" claim verification & tables "), "https://scholar.google.com/scholar?q=claim%20verification%20%26%20tables");
});

test("a real v3 digest (pipeline/digest.py) renders every aspect", () => {
  const digest = {
    tldr: "SciVer is a benchmark.", paper_type: "dataset_benchmark", research_areas: ["fact verification"],
    task: { summary: "Decide whether a claim is entailed.", domain: "computer science", input: "claim + context", output: "entailed or refuted", setting: "zero-shot CoT", evidence: "each example" },
    contribution: { novelty: "First benchmark of its kind.", items: [{ statement: "Introduce SciVer", type: "benchmark" }], evidence: "SciVer consists" },
    datasets: { items: [{ name: "SciVer", role: "new", usage: "eval", size: "3,000 examples", domain: "CS", notes: "four subsets" }], evidence: "We filter" },
    methodology: { overview: "Built from arXiv papers.", steps: ["Collect papers"], models: [{ name: "o4-mini", role: "evaluated" }], evidence: "vLLM" },
    baselines: { items: [{ name: "Human Expert", kind: "human", note: "two annotators" }], evidence: "Two expert" },
    metrics: { protocol: "1,000 / 2,000 split", items: [{ name: "accuracy", definition: "share correct" }], evidence: "We use accuracy" },
    results: { summary: "o4-mini is best.", items: [{ setting: "Test, direct", metric: "accuracy", value: "85.0", best_baseline: "Human Expert", baseline_value: "100.0", outcome: "loss", source: "Table 3" }], evidence: "achieves" },
    limitations: { author_stated: ["Only CS papers"], evident: ["Human bound from 40 claims"], evidence: "First, SCIVER" },
    key_references: [{ title: "Tabfact", year: 2020, intent: "conceptual_contrast", why: "refuted claims" }],
  };
  const meta = {
    model: "glm-5.3-flash", level: "fulltext", created_at: "2026-12-03 10:30:11",
    evidence_checks: { task: "exact", contribution: "exact", datasets: "exact", methodology: "exact", baselines: "exact", metrics: "approx", results: "exact", limitations: "missing" },
    coverage: { total_chars: 66241, body_chars_total: 36490, body_chars_kept: 36490, appendix_detected: true, appendix_chars_total: 17221, appendix_chars_kept: 17221, refs_detected: true, refs_chars_total: 12528, refs_chars_kept: 12528, body_truncated: false, appendix_partially_read: false },
  };
  const d = parseDigest(digest, meta);
  const by = Object.fromEntries(d.aspects.map((a) => [a.key, a]));
  assert.equal(by.task.text, "Decide whether a claim is entailed.");
  assert.deepEqual(by.task.facts.map(([k]) => k), ["Domain", "Input", "Output", "Setting"]);
  assert.equal(by.contribution.text, "First benchmark of its kind.");
  assert.deepEqual(by.contribution.items, ["Introduce SciVer [benchmark]"]);
  assert.deepEqual(by.datasets.items, ["SciVer — new data, eval, 3,000 examples, CS — four subsets"]);
  assert.equal(by.methodology.text, "Built from arXiv papers.");
  assert.deepEqual(by.methodology.lists, [{ title: "Steps", items: ["Collect papers"] }, { title: "Models", items: ["o4-mini — evaluated"] }]);
  assert.deepEqual(by.baselines.items, ["Human Expert (human) — two annotators"]);
  assert.equal(by.metrics.text, "1,000 / 2,000 split");
  assert.deepEqual(by.metrics.items, ["accuracy — share correct"]);
  assert.equal(by.results.items.length, 0, "results go to the table");
  assert.deepEqual(by.results.table.rows, [["Test, direct", "accuracy", "85.0", "Human Expert (100.0)", "worse", "Table 3"]]);
  assert.deepEqual(by.limitations.lists.map((l) => l.items[0]), ["Only CS papers", "Human bound from 40 claims"]);
  assert.equal(by.limitations.check, "missing");
  assert.equal(by.metrics.check, "approx");
  assert.deepEqual(d.coverage, ["the whole extracted text was read (66,241 characters)"]);
  assert.deepEqual(coverageNotes({ total_chars: 200000, body_chars_total: 150000, body_chars_kept: 100000, appendix_chars_total: 40000, appendix_chars_kept: 20000, appendix_partially_read: true, refs_detected: false, body_truncated: true }),
    ["60% of the extracted text was read (120,000 of 200,000 characters)", "the main text was cut to fit (100,000 of 150,000 characters)",
      "the appendix was read in part (20,000 of 40,000 characters)", "no reference list was found"]);
  assert.deepEqual(coverageNotes({ fallback_reason: "pdf_download_failed", abstract_chars: 1200 }), ["abstract only: pdf download failed", "abstract of 1,200 characters"]);
});

test("every hub call says whether the tab is visible", () => {
  assert.equal(VISIBLE_HEADER, "X-Live-Visible");
  assert.deepEqual(liveHeaders(false, true), { Accept: "application/json", "X-Live-Visible": "1" });
  assert.deepEqual(liveHeaders(false, false), { Accept: "application/json", "X-Live-Visible": "0" });
  assert.deepEqual(liveHeaders(true, false), { Accept: "application/json", "X-Live-Visible": "0", "Content-Type": "application/json" });
});

test("open-search polling: 3 s while running and visible, at least 10 s while the hub saves requests", () => {
  const at = (status, extra = {}) => searchPollDelay(status, { visible: true, pendingDigests: false, saver: false, ...extra });
  assert.equal(at("scoring"), 3_000);
  assert.equal(at("queued"), 3_000);
  assert.equal(at(null), 3_000, "not loaded yet");
  assert.equal(at("scoring", { visible: false }), 15_000);
  assert.equal(at("done", { pendingDigests: true }), 3_000, "digests in flight");
  assert.equal(at("review"), 10_000);
  assert.equal(at("paused", { visible: false }), 30_000);
  assert.equal(at("done"), 60_000);
  assert.equal(at("done", { visible: false }), null);
  // saver: the running cadence slows to 10 s; slower ones stay as they are
  assert.equal(at("scoring", { saver: true }), 10_000);
  assert.equal(at("done", { saver: true, pendingDigests: true }), 10_000);
  assert.equal(at("scoring", { saver: true, visible: false }), 15_000);
  assert.equal(at("done", { saver: true }), 60_000);
  assert.equal(at("done", { saver: true, visible: false }), null);

  assert.equal(isSaving(null), false);
  assert.equal(isSaving({}), false, "a hub without the budget field");
  assert.equal(isSaving({ budget: { day: "2026-12-03", requests: 100, soft_limit: 60000, saver: false } }), false);
  assert.equal(isSaving({ budget: { day: "2026-12-03", requests: 60001, soft_limit: 60000, saver: true } }), true);
});

// ---------------------------------------------------------------- review fixes (UI)

const doneQuick = () => viewFromSnapshot({
  search: search({ status: "done", can_continue: true, finished: ts(5), progress: progress({ done_batches: 12, read_papers: 720 }) }),
  results: [result("a", 3, 1)], keyword: [], last_seq: 20,
}, NOW);

test("a search that starts again after it ended re-reads the snapshot (continue_full switches the mode there)", () => {
  // the runner's status event after continue_full carries no mode: only the snapshot has mode "full"
  const v1 = applyEvents(doneQuick(), [
    ev(21, "status", { status: "scoring", message: "continuing with the full screening (papers already read are kept)" }),
    ev(22, "progress", progress({ quick_batches: null, done_batches: 12, read_papers: 720 })),
  ], NOW).view;
  assert.equal(v1.stale, true, "re-read the snapshot");
  assert.deepEqual(v1.statusSeqs, { scoring: 21 });
  const v2 = refreshFromSnapshot(v1, { search: search({ mode: "full", status: "scoring", can_continue: false, progress: progress({ quick_batches: null, done_batches: 12 }) }), results: [result("a", 3, 1)], keyword: [], last_seq: 22 }, NOW);
  assert.equal(v2.search.mode, "full");
  assert.equal(v2.stale, false);
  assert.equal(targetBatches(v2.search.mode, v2.search.progress), 865);
  // resume of a stopped or failed search, from this tab or another one: the same re-read
  for (const from of ["stopped", "failed"]) {
    const v = viewFromSnapshot({ search: search({ status: from, error: from === "failed" ? "5 batches failed" : null }), results: [], keyword: [], last_seq: 3 }, NOW);
    const after = applyEvents(v, [ev(4, "status", { status: "scoring", message: "resumed" })], NOW).view;
    assert.equal(after.stale, true, from);
    assert.equal(after.search.error, null, from);
  }
  // an ordinary step forward does not
  const run = viewFromSnapshot({ search: search({ status: "planning" }), results: [], keyword: [], last_seq: 3 }, NOW);
  assert.equal(applyEvents(run, [ev(4, "status", { status: "scoring" })], NOW).view.stale, false);
});

test("a control stays requested until the runner answers with a status event, and never expires while it is offline", () => {
  const v = viewFromSnapshot({ search: search(), results: [], keyword: [], last_seq: 40 }, NOW);
  const req = { action: "pause", at: NOW, from: "scoring", seq: 40 };
  // the hub's optimistic snapshot moves the status at once: that is not the runner's answer
  const optimistic = refreshFromSnapshot(v, { search: search({ status: "paused" }), results: [], keyword: [], last_seq: 40 }, NOW);
  assert.deepEqual(settleRequest(req, optimistic, { runnerOnline: true, now: NOW + 5_000 }), req);
  // runner offline: the request waits in the hub, however long
  assert.deepEqual(settleRequest(req, optimistic, { runnerOnline: false, now: NOW + 30 * 60_000 }), req);
  // online, it gives up after 2 minutes
  assert.equal(settleRequest(req, optimistic, { runnerOnline: true, now: NOW + 121_000 }), null);
  // the runner's status event answers it
  const answered = applyEvents(optimistic, [ev(41, "status", { status: "paused", message: "paused" })], NOW).view;
  assert.equal(settleRequest(req, answered, { runnerOnline: true, now: NOW + 5_000 }), null);
  assert.equal(settleRequest(null, answered, { runnerOnline: true, now: NOW }), null);
});

test("a refused control says what the hub said", () => {
  const e = new LiveApiError("conflict", 409, "Cannot resume a search that is done.");
  assert.match(controlErrorText(e), /did not accept this: Cannot resume a search that is done\./);
  assert.match(controlErrorText(new LiveApiError("not-found", 404, "No such search.")), /No such search\. It was deleted/);
  assert.equal(controlErrorText(new LiveApiError("network", 0, "Network error")), "Network error");
  assert.equal(controlErrorText(null), "The request failed.");
});

test("stepper: a queued search shows the stage it really waits at", () => {
  const states = (view) => stageSteps(view).map((s) => `${s.key}:${s.state}`).join(" ");
  // a new search: nothing done yet
  const fresh = viewFromSnapshot({ search: search({ status: "queued", progress: null }), results: [], keyword: [], last_seq: 0 }, NOW);
  assert.equal(states(fresh), "keyword:queued spec:todo plan:todo read:todo");
  // a full screening started after review: keyword, spec and review are done; the plan waits
  const started = viewFromSnapshot({ search: search({ mode: "full", status: "queued", spec: { label: "x" }, progress: null }), results: [], keyword: [paper("k")], keyword_total: 40, last_seq: 0 }, NOW);
  assert.equal(states(started), "keyword:done spec:done review:done plan:queued read:todo");
  assert.equal(stageSteps(started).find((s) => s.key === "review").note, "Approved");
  // resumed (or continued) with a plan: only reading is left
  const resumed = viewFromSnapshot({ search: search({ mode: "full", status: "queued", spec: { label: "x" }, progress: progress({ quick_batches: null, done_batches: 300 }) }), results: [], keyword: [], keyword_total: 40, last_seq: 0 }, NOW);
  assert.equal(states(resumed), "keyword:done spec:done review:done plan:done read:queued");
  assert.equal(stageSteps(resumed).at(-1).note, "Queued · 34%");
  // the other statuses are unchanged
  assert.equal(states(viewFromSnapshot({ search: search(), results: [], keyword: [], last_seq: 0 }, NOW)), "keyword:done spec:done plan:done read:active");
});

test("keyword matches: glm's score where it read them, unread never called irrelevant", () => {
  assert.equal(readState(null), "none");
  assert.equal(readState(progress()), "none");
  assert.equal(readState(progress({ done_batches: 12, read_papers: 720 })), "some");
  assert.equal(readState(progress({ done_batches: 865, read_papers: 57_899 })), "all");
  // a scored paper was read, whatever the stage
  for (const st of ["none", "some", "all"]) assert.doesNotMatch(keywordRowNote(st, { score: 3 }), /not read/i);
  assert.match(keywordRowNote("some", { score: 2 }), /scored it 2/);
  assert.equal(keywordRowNote("none", null), "Not read by glm yet");
  // mid-sweep the browser cannot tell read-and-0 from unread: say both, claim neither
  const some = keywordRowNote("some", null);
  assert.match(some, /not read yet, or read and scored 0/);
  assert.doesNotMatch(some, /^Not read by glm/);
  assert.match(keywordRowNote("all", null), /score 0/);
});

test("spec editor: a new copy from the hub replaces the draft only when it has no unsaved edits", () => {
  const base = { label: "Agents", description: "line one line two", keywords: ["tool use"] };
  const saved = { ...base, description: "line one\nline two" };
  const normalised = { ...base, description: "line one line two" };
  // the user saved, then the runner normalised the saved copy: no unsaved edits -> take it
  assert.deepEqual(specDraftOnUpdate(saved, saved, normalised), normalised);
  // the user kept typing after Save: the edits stay
  const typing = { ...saved, label: "Agents and tools" };
  assert.deepEqual(specDraftOnUpdate(typing, saved, normalised), typing);
});

test("spec editor: the first re-read after Save may already be the runner's normalised copy", () => {
  const original = { label: "Agents", description: "glm's draft", keywords: ["tool use"] };
  const draft = { ...original, description: "line one\nline two  " }; // typed, then Save
  const sent = cleanSpec(draft);
  const normalised = { ...original, description: "line one line two" };
  // the hub's copy goes from the original straight to the normalised one: the draft is the saved version
  assert.deepEqual(specDraftOnUpdate(draft, original, normalised, sent), normalised);
  // a re-read that still carries the copy as sent: the same
  assert.deepEqual(specDraftOnUpdate(draft, original, sent, sent), sent);
  // typed while the save was in flight, or after it: genuinely unsaved, kept
  const more = { ...draft, label: "Agents and tools" };
  assert.deepEqual(specDraftOnUpdate(more, original, normalised, sent), more);
  // no save: an edit from elsewhere does not replace unsaved edits
  assert.deepEqual(specDraftOnUpdate(draft, original, normalised, null), draft);
  // the editor passes the copy of its last Save
  const editor = readFileSync(new URL("./SpecView.tsx", import.meta.url), "utf8");
  assert.match(editor, /specDraftOnUpdate\(draft, base, spec, sent\)/);
  assert.match(editor, /setSent\(clean\); await onSave\(clean\)/);
});

test("spec view: the guard copy follows the scoring prompt (needed for 2 and 3; adjacent work can score 1)", () => {
  // papermine/live/score.py tells glm the guard is necessary for scores 2 and 3 only
  const score = readFileSync(new URL("../../../../papermine/live/score.py", import.meta.url), "utf8");
  assert.match(score, /GUARD \(necessary for scores 2 and 3\)/);
  assert.match(score, /Give 1 to ADJACENT work even when it\s+fails the guard/);
  const view = readFileSync(new URL("./SpecView.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(view, /any score/, "the guard no longer has to hold for a score of 1");
  assert.match(view, /<Def term="Guard \(must hold for a score of 2 or 3\)">/);
  assert.match(view, /<Field label="Guard" hint="Must hold for a score of 2 or 3\. Adjacent work that fails it can still score 1\.">/);
});

test("time left: on hold while nothing reads the search, never down to 'under a minute' on its own", () => {
  const p = progress({ quick_batches: null, done_batches: 300, eta_s: 600 });
  const at = (o) => etaHold({ runnerOnline: true, waitingSlot: false, digestsBusy: false, reading: false, sinceProgressMs: 10_000, typicalBatchS: 30, ...o });
  assert.equal(at({}), null);
  assert.equal(at({ runnerOnline: false }), "offline");
  assert.equal(at({ waitingSlot: true }), "slot");
  assert.equal(at({ digestsBusy: true }), "digests");
  assert.equal(at({ digestsBusy: true, reading: true }), null, "the batch in flight finishes first");
  assert.equal(at({ sinceProgressMs: stallMs(30) + 1 }), "stalled");
  // 50 digests queued from the last progress on, for 40 min: the estimate holds at the runner's 10 min
  const t0 = NOW - 40 * 60_000;
  assert.equal(etaLeftMs("full", p, { typicalBatchS: 30, progressAt: t0, now: NOW, heldSince: t0 }), 600_000);
  // not on hold: counts down between progress events, by at most stallMs
  assert.equal(etaLeftMs("full", p, { typicalBatchS: 30, progressAt: NOW - 20_000, now: NOW, heldSince: null }), 580_000);
  assert.equal(etaLeftMs("full", p, { typicalBatchS: 30, progressAt: t0, now: NOW, heldSince: null }), 600_000 - stallMs(30));
  assert.notEqual(fmtLeft(etaLeftMs("full", p, { typicalBatchS: 30, progressAt: t0, now: NOW, heldSince: null })), "under a minute");
  // the displayed value: counts down from its anchor while counting, stays put while on hold
  const a = settleEta(null, 600_000, NOW);
  assert.equal(a.shown, 600_000);
  assert.equal(settleEta(a.anchor, 590_000, NOW + 10_000).shown, 590_000);
  const held = settleEta(a.anchor, 600_000, NOW + 30 * 60_000, false);
  assert.equal(held.shown, 600_000);
  assert.equal(held.anchor.held, true);
  assert.equal(settleEta(held.anchor, 600_000, NOW + 40 * 60_000, false).shown, 600_000, "no count-down on hold");
});

test("time left: a hold freezes the value it had counted down to, with no jump when the stall begins", () => {
  const p = progress({ quick_batches: null, done_batches: 300, eta_s: 600 });
  const t0 = NOW - 10 * 60_000; // last progress
  const stall = t0 + stallMs(30);
  const o = (now, heldSince) => ({ typicalBatchS: 30, progressAt: t0, now, heldSince });
  // just before and just after the stall begins: the same value, not the runner's raw 600 s
  const before = etaLeftMs("full", p, o(stall - 1_000, null));
  assert.equal(before, 600_000 - stallMs(30) + 1_000);
  const since = holdSince(null, "stalled", { now: stall + 1_000, progressAt: t0, typicalBatchS: 30 });
  assert.equal(since, stall);
  const after = etaLeftMs("full", p, o(stall + 1_000, since));
  assert.equal(after, 600_000 - stallMs(30));
  assert.ok(after <= before, `no jump up: ${before} -> ${after}`);
  assert.equal(etaLeftMs("full", p, o(NOW, since)), after, "frozen while on hold");
  // a hold that begins 20 s after the last progress (digests queued) freezes at 580 s
  const d = holdSince(null, "digests", { now: t0 + 20_000, progressAt: t0, typicalBatchS: 30 });
  assert.equal(etaLeftMs("full", p, o(NOW, d)), 580_000);
  // its reason may change (digests, then a stall): the start stays, so the value does not move
  assert.equal(holdSince(d, "stalled", { now: NOW, progressAt: t0, typicalBatchS: 30 }), d);
  assert.equal(holdSince(d, null, { now: NOW, progressAt: t0, typicalBatchS: 30 }), null);
  // fresh progress during a hold: the new estimate, still not counting down
  assert.equal(etaLeftMs("full", p, { typicalBatchS: 30, progressAt: NOW - 5_000, now: NOW, heldSince: d }), 600_000);
  // the shown value freezes where it was when the hold began, then counts down from there
  const a = settleEta(null, 600_000, t0);
  const h = settleEta(a.anchor, 570_000, t0 + 30_000, false);
  assert.equal(h.shown, 570_000);
  assert.equal(settleEta(h.anchor, 570_000, t0 + 5 * 60_000, false).shown, 570_000);
  const back = settleEta(settleEta(h.anchor, 570_000, t0 + 5 * 60_000, true).anchor, 560_000, t0 + 5 * 60_000 + 10_000, true);
  assert.equal(back.shown, 560_000);
});

test("header-only /state polls are passive, also while a search runs", () => {
  // the runner flushes its events as they happen whatever its poll cadence, and commands
  // come only from the /live page (or a mutation, which makes the hub hot by itself)
  const sums = (...st) => st.map((status) => ({ status }));
  assert.equal(passiveStatePoll(false), true);
  // (round 1 took the /state searches and kept the header visible while one ran: extra arguments must not matter)
  assert.equal(passiveStatePoll(false, sums("scoring", "queued")), true, "a running search does not need a hot runner for the header");
  assert.equal(passiveStatePoll(false, sums("paused", "review")), true);
  assert.equal(passiveStatePoll(true), false, "the /live page keeps its visible polls");
  assert.equal(passiveStatePoll(true, sums("scoring")), false);
  // and the header's poll uses it with nothing but whether the /live page is open
  assert.match(readFileSync(new URL("./stateStore.ts", import.meta.url), "utf8"), /api\.state\(\{ passive: passiveStatePoll\(pageMounts > 0\) \}\)/);
});

test("a passive /state call says X-Live-Visible: 0 even from a visible tab", async (t) => {
  const seen = [];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    seen.push(init.headers["X-Live-Visible"]);
    return new Response(JSON.stringify({ runner: {}, searches: [], digests: { queued: 0, running: 0 } }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  await httpApi.state({ passive: true });
  await httpApi.state();
  assert.deepEqual(seen, ["0", "1"]);
});

test("route wiring: another search gets a fresh body; the spec editor is not keyed on the spec text", () => {
  // React keeps a component's state while its key stays: SearchBody holds the digest selection and
  // filters of one search, and SpecEditor the edits typed since Save.
  const src = readFileSync(new URL("../../routes/Live.tsx", import.meta.url), "utf8");
  assert.match(src, /<SearchBody key=\{id\}/);
  assert.match(src, /<SpecEditor key=\{id\}/);
  assert.doesNotMatch(src, /key=\{JSON\.stringify\(spec\)\}/);
});

// ---------------------------------------------------------------- review fixes, round 2 (UI)

test("batch retry: the line says the try now starting (attempt 2 = the first retry)", () => {
  const r = retryLine({ batch_no: 5, attempt: 2, wait_s: 10, reason: "HTTP 429", at: NOW }, NOW + 2_500);
  assert.equal(r.tryNo, 2, "try 2, not try 3");
  assert.equal(r.waitS, 8);
  assert.equal(r.reason, "HTTP 429");
  const now = retryLine({ batch_no: 5, attempt: 3, wait_s: 1, reason: "", at: NOW }, NOW + 5_000);
  assert.deepEqual(now, { reason: "glm did not answer", waitS: 0, tryNo: 3 });
  // the dev mock sends a first retry as attempt 2 too
  const mock = readFileSync(new URL("./mockApi.ts", import.meta.url), "utf8");
  assert.match(mock, /"batch_retry", \{ batch_no: no, attempt: 2,/);
  const card = readFileSync(new URL("./LiveSearchProgress.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(card, /attempt \+ 1/);
  assert.match(card, /· try \{r\.tryNo\}</);
});

test("a finished search shows its screening time: from the first batch to the end", () => {
  assert.equal(SCREENING_TIME_LABEL, "Screening time");
  assert.match(SCREENING_TIME_NOTE, /^from the first batch to the end/);
  assert.equal(screeningMs({ started: "2026-12-03T08:00:00Z", finished: "2026-12-03T12:10:00Z" }), (4 * 60 + 10) * 60_000);
  assert.equal(screeningMs({ started: null, finished: "2026-12-03T12:10:00Z" }), null);
  assert.equal(screeningMs({ started: "2026-12-03T12:10:00Z", finished: "2026-12-03T12:10:00Z" }), null);
  const card = readFileSync(new URL("./LiveSearchProgress.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(card, /from start to finish|"Time taken"/);
});

test("digest time: 1–2.5 min (measured 80–150 s, median ~88 s), and every mention uses the constant", () => {
  assert.equal(DIGEST_SECONDS, "1–2.5 min");
  const list = readFileSync(new URL("./ResultList.tsx", import.meta.url), "utf8");
  assert.equal((list.match(/\$\{DIGEST_SECONDS\}/g) ?? []).length, 3);
  assert.doesNotMatch(list, /1–1\.5 min/);
});

test("requested note: a few seconds while the page is open, ~5 s while the runner works, up to 15 s idle; a batch in flight finishes first", () => {
  // the runner polls every 1.5 s while a visible /live page watched it in the last 2 min, else
  // every 5 s while it works on a search (POLL_BUSY_MS) and 15 s when idle; always 15 s in saver mode
  assert.equal(RUNNER_BUSY_POLL_S, 5);
  assert.equal(RUNNER_SLOW_POLL_S, 15);
  const delay = "The runner gets it in a few seconds while this page is open, within about 5 s while it is working on a search, and up to 15 s when it is idle.";
  assert.equal(controlDelayText(), delay);
  assert.equal(controlDelayText(true), "The hub is saving requests today, so the runner gets it within 15 s.");
  for (const a of ["pause", "stop"]) {
    const t = requestedNoteText(a, true);
    assert.doesNotMatch(t, /35 s|between glm calls|within 15 s, usually/, a);
    assert.ok(t.includes(delay), a);
    assert.match(t, /A batch already being read for this search finishes first: usually under a minute, about 3 min/, a);
    assert.match(t, /only waiting for glm, it stops waiting at once/, a);
    assert.match(requestedNoteText(a, true, true), /saving requests today, so the runner gets it within 15 s\. A batch already being read/, a);
  }
  assert.match(requestedNoteText("pause", true), /^Pause requested\. The runner gets it in a few seconds/);
  for (const a of ["resume", "continue_full", "start"]) {
    const t = requestedNoteText(a, true);
    assert.ok(t.includes(delay), a);
    assert.match(t, /A batch or digest already being read finishes first; then glm starts on it\.$/, a);
  }
  assert.match(requestedNoteText("resume", true), /^Resume requested\. The runner gets it in a few seconds while this page is open/);
  assert.match(requestedNoteText("continue_full", false), /^Full screening requested\. The runner is offline: the request waits in the hub/);
  assert.equal(requestedNoteText("pause", false, true), requestedNoteText("pause", false), "offline: the hub holds it, whatever the poll rate");
  // the card shows this text with the hub's saver flag, and no copy of its own
  const card = readFileSync(new URL("./LiveSearchProgress.tsx", import.meta.url), "utf8");
  assert.match(card, /\{requestedNoteText\(action, runnerOnline, saver\)\}/);
  assert.match(card, /<RequestedNote action=\{vs\.requested\.action\} runnerOnline=\{runner\?\.online \?\? true\} saver=\{saver\} \/>/);
  assert.doesNotMatch(card, /35 s|between glm calls|within a few seconds|within 15 s/);
  const route = readFileSync(new URL("../../routes/Live.tsx", import.meta.url), "utf8");
  assert.match(route, /saver=\{isSaving\(snap\.state\)\}/);
});

test("a re-read snapshot that already holds the runner's status event answers the control", () => {
  const evs = [
    ev(41, "progress", progress()), ev(42, "status", { status: "paused" }), ev(43, "status", { status: "done" }, "other"),
    ev(45, "status", { status: "scoring" }),
  ];
  const req = { action: "pause", at: NOW, from: "scoring", seq: 40 };
  const v = refreshFromSnapshot(viewFromSnapshot({ search: search(), results: [], keyword: [], last_seq: 40 }, NOW),
    { search: search({ status: "paused" }), results: [], keyword: [], last_seq: 44 }, NOW);
  assert.deepEqual(withStatusSeqs(v, evs, 40, 44).statusSeqs, { paused: 42 }, "only this search, only up to the snapshot's last_seq");
  assert.deepEqual(withStatusSeqs(v, evs, 42, 44).statusSeqs, {});
  assert.equal(withStatusSeqs(v, [ev(41, "progress", progress())], 40, 41), v, "a progress event is no status");
  // folded into the view, the request settles at once instead of after 2 min
  assert.deepEqual(settleRequest(req, v, { runnerOnline: true, now: NOW + 3_000 }), req, "the paused status alone may be the hub's optimistic one");
  assert.equal(settleRequest(req, withStatusSeqs(v, evs, 40, 44), { runnerOnline: true, now: NOW + 3_000 }), null);
  // a step the runner sent just before the click (planning -> scoring) is folded in too: no answer to a pause
  const early = withStatusSeqs(v, [ev(41, "status", { status: "scoring", message: "glm is reading the papers" })], 40, 41);
  assert.deepEqual(early.statusSeqs, { scoring: 41 });
  assert.deepEqual(settleRequest(req, early, { runnerOnline: true, now: NOW + 3_000 }), req);
});

test("a pause or stop is answered only by its outcome, not by a step the search took before the runner got it", () => {
  // the outcome, or the search ending (then the control is moot)
  for (const st of ["paused", "stopped", "done", "failed"]) assert.equal(answersRequest("pause", st), true, st);
  for (const st of ["stopped", "done", "failed"]) assert.equal(answersRequest("stop", st), true, st);
  for (const st of ["queued", "keyword", "drafting", "planning", "scoring", "review"]) {
    assert.equal(answersRequest("pause", st), false, st);
    assert.equal(answersRequest("stop", st), false, st);
  }
  assert.equal(answersRequest("stop", "paused"), false);
  // resume, continue and start: a paused, stopped, failed, done or review search sends no status until the runner acts
  for (const a of ["resume", "continue_full", "start"]) assert.equal(answersRequest(a, "queued"), true, a);
  assert.equal(answersRequest("continue_full", "scoring"), true);
  // the runner's late paused/stopped answer to an earlier Pause/Stop does not answer a Resume
  for (const a of ["resume", "continue_full", "start"]) {
    assert.equal(answersRequest(a, "paused"), false, a);
    assert.equal(answersRequest(a, "stopped"), false, a);
  }

  // Stop while planning: the runner reaches scoring before it gets the command, then stops
  const planning = viewFromSnapshot({ search: search({ status: "planning" }), results: [], keyword: [], last_seq: 50 }, NOW);
  const req = { action: "stop", at: NOW, from: "planning", seq: 50 };
  const o = { runnerOnline: true, now: NOW + 5_000 };
  const scoring = applyEvents(planning, [ev(51, "status", { status: "scoring", message: "glm is reading the papers" })], NOW).view;
  assert.equal(scoring.search.status, "scoring");
  assert.deepEqual(settleRequest(req, scoring, o), req, "still waiting for the runner");
  const stopped = applyEvents(scoring, [ev(52, "status", { status: "stopped", message: "stopped" })], NOW).view;
  assert.equal(settleRequest(req, stopped, o), null);
  // one events page with the answer and a later step (resumed from another tab): answered
  const pause = { action: "pause", at: NOW, from: "scoring", seq: 50 };
  const both = applyEvents(planning, [ev(51, "status", { status: "paused" }), ev(52, "status", { status: "scoring", message: "resumed" })], NOW).view;
  assert.equal(settleRequest(pause, both, o), null);
});

test("re-score from the digest: no usable score shows as such, not as 'Not re-scored yet'", () => {
  assert.deepEqual(digestRescore({}), { kind: "none" });
  assert.deepEqual(digestRescore({ digest_score: 2, digest_why: "a side topic" }), { kind: "scored", score: 2, why: "a side topic" });
  assert.deepEqual(digestRescore({ digest_score: 0, digest_why: "" }), { kind: "scored", score: 0, why: "" });
  assert.deepEqual(digestRescore({ digest_score: null, digest_why: "the reply had no score for this paper" }),
    { kind: "unscored", text: NO_DIGEST_SCORE_TEXT, why: "the reply had no score for this paper" });
  assert.equal(NO_DIGEST_SCORE_TEXT, "glm gave no usable score from the digest");
  // a why that only repeats the text is not shown twice; a hub that drops the null keeps the why
  assert.deepEqual(digestRescore({ digest_score: null, digest_why: "glm gave no usable score from the digest." }), { kind: "unscored", text: NO_DIGEST_SCORE_TEXT, why: "" });
  assert.equal(digestRescore({ digest_why: "no usable score" }).kind, "unscored");
  // the runner's why begins with the same words (engine._run_rescore): said once, with its reason
  for (const why of ["glm gave no usable score from the digest (2 tries)",
    "glm gave no usable score from the digest (2 tries); the second try failed: OllamaError: Ollama 500: boom"]) {
    const re = digestRescore({ digest_score: null, digest_why: why });
    assert.deepEqual(re, { kind: "unscored", text: why, why: "" });
    assert.equal(`${re.text}.`.split(NO_DIGEST_SCORE_TEXT).length - 1, 1);
  }
  // the event (score null) reaches the row, and a later snapshot without it does not wipe it
  const v0 = viewFromSnapshot({ search: search(), results: [result("p1", 3, 1)], keyword: [], last_seq: 1 }, NOW);
  const v1 = applyEvents(v0, [ev(2, "rescored", { paper_id: "p1", score: null, why: "no score in two tries" })], NOW).view;
  assert.equal(v1.results.p1.digest_score, null);
  assert.equal(digestRescore(v1.results.p1).kind, "unscored");
  const v2 = refreshFromSnapshot(v1, { search: search(), results: [result("p1", 3, 1)], keyword: [], last_seq: 1 }, NOW);
  assert.equal(v2.results.p1.digest_score, null);
  assert.equal(v2.results.p1.digest_why, "no score in two tries");
  // the hub's snapshot row with digest_score null
  const v3 = viewFromSnapshot({ search: search(), results: [result("p1", 3, 1, { digest_score: null, digest_why: "x" })], keyword: [], last_seq: 1 }, NOW);
  assert.equal(digestRescore(v3.results.p1).kind, "unscored");
  // a malformed score is ignored; a later real score replaces the "no score"
  assert.equal(applyEvents(v0, [ev(2, "rescored", { paper_id: "p1", score: 7, why: "x" })], NOW).view.results.p1.digest_score, undefined);
  const v4 = applyEvents(v1, [ev(3, "rescored", { paper_id: "p1", score: 1, why: "only a side experiment" })], NOW).view;
  assert.deepEqual(digestRescore(v4.results.p1), { kind: "scored", score: 1, why: "only a side experiment" });
  // the drawer and the row read it through digestRescore
  for (const f of ["DigestViewer.tsx", "ResultList.tsx"]) {
    assert.match(readFileSync(new URL(`./${f}`, import.meta.url), "utf8"), /digestRescore\(/, f);
  }
});

test("results pages merge into the snapshot by paper id, a later page winning", () => {
  const first = { search: search(), results: [result("a", 3, 1), result("b", 3, 2)], keyword: [], last_seq: 9, results_total: 4, results_next: "3:b" };
  assert.equal(withResultPages(first, []), first);
  const merged = withResultPages(first, [
    { results: [result("c", 2, 3), result("b", 1, 2)], results_total: 4, results_next: "1:b" },
    { results: [result("d", 1, 4)], results_total: 4, results_next: null },
  ]);
  assert.deepEqual(merged.results.map((r) => [r.paper.id, r.score]), [["a", 3], ["b", 1], ["c", 2], ["d", 1]]);
  assert.equal(merged.results_next, null);
  assert.equal(merged.last_seq, 9);
  assert.equal(MAX_RESULT_PAGES, 20);
});

// ---------------------------------------------------------------- a search the runner lost (P9)

test("lost search: the runner's lost status marks the view, a later status without the mark clears it", () => {
  assert.equal(LOST_TEXT, "The runner on your computer has no record of this search (its database was reset or replaced). Results so far are kept; start a new search to read the rest.");
  const v0 = viewFromSnapshot({ search: search({ status: "paused", progress: progress({ done_batches: 40 }) }), results: [result("a", 3, 1)], keyword: [], last_seq: 30 }, NOW);
  assert.equal(isLost(v0.search), false);
  const v1 = applyEvents(v0, [ev(31, "status", { status: "failed", error: LOST_TEXT, lost: true })], NOW).view;
  assert.equal(v1.search.status, "failed");
  assert.equal(v1.search.lost, true);
  assert.equal(isLost(v1.search), true);
  assert.equal(v1.search.error, LOST_TEXT);
  assert.equal(v1.stale, true, "re-read the snapshot, which carries lost: true");
  assert.equal(v1.results.a.score, 3, "results so far are kept");
  // the snapshot is authoritative
  const v2 = refreshFromSnapshot(v1, { search: search({ status: "failed", error: LOST_TEXT, lost: true }), results: [result("a", 3, 1)], keyword: [], last_seq: 31 }, NOW);
  assert.equal(isLost(v2.search), true);
  // a status without the mark: the runner has the search after all (the hub drops the mark too)
  const v3 = applyEvents(v2, [ev(32, "status", { status: "scoring" })], NOW).view;
  assert.equal(isLost(v3.search), false);
  assert.equal("lost" in v3.search, false);
  // only a real true marks it
  for (const lost of [false, "true", 1, null]) {
    assert.equal(isLost(applyEvents(v0, [ev(31, "status", { status: "failed", error: "x", lost })], NOW).view.search), false, String(lost));
    assert.equal(isLost({ status: "failed", lost }), false, `isLost(${String(lost)})`);
    assert.equal(summaryError({ status: "failed", error: "x", lost }), "x", `summaryError(${String(lost)})`);
  }
  // like the hub (worker/live/core.ts applyStatus): a lost event leaves the search failed,
  // with the runner's words or LOST_TEXT, whatever status it names
  const odd = applyEvents(v0, [ev(31, "status", { status: "paused", lost: true })], NOW).view;
  assert.equal(odd.search.status, "failed");
  assert.equal(odd.search.error, LOST_TEXT);
  assert.equal(odd.search.can_continue, false);
  assert.ok(odd.search.finished, "a failed search has ended");
  assert.equal(odd.statusSeqs.failed, 31);
  assert.equal(odd.statusSeqs.paused, undefined, "a lost event never answers a pause as paused");
  assert.equal(odd.stale, true);
  assert.equal(applyEvents(v0, [ev(31, "status", { status: "failed", error: "", lost: true })], NOW).view.search.error, LOST_TEXT);
  assert.deepEqual(withStatusSeqs(v0, [ev(31, "status", { status: "paused", lost: true })], 30, 31).statusSeqs, { ...v0.statusSeqs, failed: 31 });
  assert.equal(lostErrorText({ error: null }), LOST_TEXT);
  assert.equal(lostErrorText({ error: "  " }), LOST_TEXT);
  assert.equal(lostErrorText({ error: "its database was replaced" }), "its database was replaced");
});

test("lost search: a later status without the mark clears the lost error too, as on the hub", () => {
  const actions = (s) => controlButtons(s).map((b) => `${b.action}:${b.label}`).join(" ");
  const lostView = (error) => viewFromSnapshot({ search: search({ mode: "full", status: "failed", error, lost: true, finished: ts(30), progress: progress({ done_batches: 40 }) }), results: [result("a", 3, 1)], keyword: [], last_seq: 30 }, NOW);
  for (const error of [LOST_TEXT, "its database was replaced"]) {
    const v0 = lostView(error);
    assert.equal(actions(v0.search), "");
    // a restarted runner reports each of its review and paused searches once
    const review = applyEvents(v0, [ev(31, "status", { status: "review" })], NOW).view;
    assert.deepEqual([review.search.status, "lost" in review.search, review.search.error], ["review", false, null]);
    assert.equal(review.stale, true, "re-read the snapshot");
    const paused = applyEvents(v0, [ev(31, "status", { status: "paused" })], NOW).view;
    assert.deepEqual([paused.search.status, "lost" in paused.search, paused.search.error], ["paused", false, null]);
    assert.equal(actions(paused.search), "resume:Resume stop:Stop", "it can be resumed again");
    assert.equal(paused.stale, true);
    // whatever the status: a failed one without an error of its own drops the lost text too
    for (const status of ["queued", "scoring", "done", "stopped", "failed"]) {
      const v = applyEvents(v0, [ev(31, "status", { status })], NOW).view;
      assert.deepEqual([v.search.status, isLost(v.search), v.search.error], [status, false, null], `${status} after lost (${error})`);
    }
    // an error of the new event's own is kept
    const own = applyEvents(v0, [ev(31, "status", { status: "failed", error: "glm is down" })], NOW).view;
    assert.deepEqual([own.search.error, isLost(own.search)], ["glm is down", false]);
  }
  // a failed search that was never lost keeps its error, as before
  const failed = viewFromSnapshot({ search: search({ status: "failed", error: "glm is down", finished: ts(30) }), results: [], keyword: [], last_seq: 30 }, NOW);
  assert.equal(applyEvents(failed, [ev(31, "status", { status: "failed" })], NOW).view.search.error, "glm is down");
});

test("lost search: the drawer's re-score cell says there is no re-score", () => {
  assert.equal(noRescoreText(false), "Not re-scored yet. It follows a digest made inside this search.");
  assert.equal(noRescoreText(true), "No re-score. The runner lost this search, so it does not re-score papers here.");
  const viewer = readFileSync(new URL("./DigestViewer.tsx", import.meta.url), "utf8");
  assert.match(viewer, /noRescoreText\(lost\)/);
  assert.doesNotMatch(viewer, /Not re-scored yet/, "the drawer says it through noRescoreText");
  assert.match(readFileSync(new URL("../../routes/Live.tsx", import.meta.url), "utf8"), /<DigestViewer[^>]*\slost=\{isLost\(search\)\}/s);
});

test("lost search: no Retry or Resume; other searches keep their controls", () => {
  const actions = (s) => controlButtons(s).map((b) => `${b.action}:${b.label}`).join(" ");
  assert.equal(actions({ status: "failed", can_continue: false }), "resume:Retry");
  assert.equal(actions({ status: "failed", can_continue: false, lost: true }), "");
  // lost is failed on the hub; the view never offers a resume for it, whatever the status
  for (const status of ["paused", "stopped", "scoring", "queued", "done"]) assert.equal(actions({ status, can_continue: true, lost: true }), "", status);
  assert.equal(actions({ status: "paused", can_continue: false }), "resume:Resume stop:Stop");
  assert.equal(actions({ status: "scoring", can_continue: false }), "pause:Pause stop:Stop");
  assert.equal(actions({ status: "stopped", can_continue: false }), "resume:Resume");
  assert.equal(actions({ status: "done", can_continue: true }), "continue_full:Continue to full screening");
  assert.equal(actions({ status: "done", can_continue: false }), "");
  assert.equal(actions({ status: "review", can_continue: false }), "");
  for (const status of ["queued", "keyword", "drafting", "planning"]) assert.equal(actions({ status, can_continue: false }), "stop:Stop", status);
  assert.deepEqual(controlButtons({ status: "failed", can_continue: false }).map((b) => [b.icon, b.primary]), [["retry", true]]);
});

test("lost search: Search again fills the form with the same words and mode", () => {
  const words = "claims & tables: \"charts\" 100% über alles?";
  for (const mode of ["quick", "full"]) {
    const href = searchAgainHref({ query: words, mode });
    assert.match(href, /^\/live\?q=/);
    assert.doesNotMatch(href, /[?&]id=/, "a new search, not the lost one");
    assert.deepEqual(searchAgainFrom(new URL(href, "https://x.example").searchParams), { query: words, mode });
  }
  assert.equal(searchAgainFrom(new URLSearchParams("")), null);
  assert.equal(searchAgainFrom(new URLSearchParams("q=%20%20&mode=full")), null);
  assert.deepEqual(searchAgainFrom(new URLSearchParams("q=tool+agents&mode=bogus")), { query: "tool agents", mode: "quick" });
  assert.deepEqual(searchAgainFrom(new URLSearchParams("q=tool+agents")), { query: "tool agents", mode: "quick" });
  assert.equal(searchAgainFrom(new URLSearchParams({ q: "x".repeat(900) })).query.length, MAX_QUERY_CHARS);
  // the recent list says it in a few words instead of cutting the runner's sentence
  assert.equal(summaryError({ status: "failed", error: LOST_TEXT, lost: true }), "The runner lost this search");
  assert.equal(summaryError({ status: "failed", error: "x".repeat(100) }), "x".repeat(80));
  assert.equal(summaryError({ status: "done", error: null }), null);
});

test("lost search wiring: the card shows the error with Search again and Delete; the form takes the words and mode", () => {
  const card = readFileSync(new URL("./LiveSearchProgress.tsx", import.meta.url), "utf8");
  assert.match(card, /\{isLost\(search\) \? <LostNote view=\{view\} onDelete=\{onDelete\} \/> : search\.status === "failed" \? <ErrorNote/);
  // icon and text side by side in a row that keeps 16rem; the buttons wrap below it on a
  // phone instead of squeezing the text to one word per line (measured: 33 px at 375 px)
  assert.match(card, /<div className="flex min-w-0 flex-1 basis-64 items-start gap-x-3">\s*<IconWarning className="mt-0\.5 shrink-0 text-danger" \/>\s*<div className="min-w-0">\s*<p>\{lostErrorText\(search\)\}<\/p>\s*<p className="mt-0\.5 text-ink-2">\{keptText\(search\.progress\)\}<\/p>\s*<\/div>\s*<\/div>\s*<div className="flex shrink-0 flex-wrap items-center gap-2">/);
  assert.match(card, /<p className="mt-0\.5 text-ink-2">\{keptText\(view\.search\.progress\)\}<\/p>/, "the failed note says what is kept the same way");
  assert.doesNotMatch(card, /batches are kept/);
  assert.match(card, /<Link to=\{searchAgainHref\(search\)\}[^>]*>\s*<IconRetry size=\{14\} \/> Search again\s*<\/Link>/);
  assert.match(card, /onClick=\{onDelete\}[^>]*>\s*<IconTrash size=\{14\} \/> Delete/);
  assert.match(card, /controlButtons\(search\)\.map/);
  assert.match(card, /if \(isLost\(search\)\) return "The runner lost this search";/);
  // the subline of a lost search must not fall through to the failed one ("Retry resumes ..."):
  // there is no Retry, and the hub refuses to resume it
  assert.match(card, /took = screeningMs\(search\);\s*if \(isLost\(search\)\) return "Search again starts a new search with the same words and mode\. This one keeps its results until you delete it\.";\s*switch \(search\.status\)/);
  const route = readFileSync(new URL("../../routes/Live.tsx", import.meta.url), "utf8");
  assert.match(route, /again=\{searchAgainFrom\(sp\)\}/);
  assert.match(route, /<SearchForm key=\{again \? `\$\{again\.mode\}:\$\{again\.query\}` : ""\} initial=\{again\}/);
  assert.match(route, /onDelete=\{\(\) => setConfirmDelete\(true\)\}/);
  // the recent list shows summaryError, not the runner's sentence cut at 80 characters
  const recent = readFileSync(new URL("./RecentSearches.tsx", import.meta.url), "utf8");
  assert.match(recent, /const error = summaryError\(s\);/);
  assert.match(recent, /\{error \? <span className="text-danger"> · \{error\}<\/span> : null\}/);
  assert.doesNotMatch(recent, /s\.error/);
  const form = readFileSync(new URL("./SearchForm.tsx", import.meta.url), "utf8");
  assert.match(form, /useState\(initial\?\.query \?\? ""\)/);
  assert.match(form, /const primary: Mode = initial\?\.mode \?\? "quick";/);
  assert.match(form, /void go\(primary\)/);
  assert.match(form, /type=\{mode === primary \? "submit" : "button"\}/);
  // filled in from Search again: focused, and one line saying where the words came from
  assert.match(form, /autoFocus=\{initial !== null\}/);
  assert.match(form, /\{initial \? <p className="mt-2 text-xs text-ink-2">Filled in from an earlier search \(\{MODE_LABEL\[initial\.mode\]\}\)\. Check the words, then start it\.<\/p> : null\}/);
});

test("what a failed or lost search keeps: counted words, nothing to keep said plainly", () => {
  assert.equal(keptText(null), "No batches were read, so there are no results.");
  assert.equal(keptText(progress()), "No batches were read, so there are no results.");
  assert.equal(keptText(progress({ done_batches: 1, relevant: { 1: 0, 2: 0, 3: 1 } })), "1 relevant paper from 1 batch is kept.");
  assert.equal(keptText(progress({ done_batches: 40, relevant: { 1: 10, 2: 20, 3: 30 } })), "60 relevant papers from 40 batches are kept.");
  assert.equal(keptText(progress({ done_batches: 1200, relevant: { 1: 1500, 2: 0, 3: 0 } })), "1,500 relevant papers from 1,200 batches are kept.");
  assert.equal(keptText(progress({ done_batches: 3 })), "No relevant paper in 3 batches.");
  assert.equal(keptText(progress({ done_batches: 1 })), "No relevant paper in 1 batch.");
});

test("dev mock (?mock_lost=1): loses the open search the way the runner reports it; the hub's 409 for resume, continue, start and spec", async (t) => {
  const hub = await import("../../../worker/live/core.ts");
  const had = Object.getOwnPropertyDescriptor(globalThis, "location");
  globalThis.location = { search: "?mock_lost=1" };
  let api = null;
  t.after(async () => {
    // deleting every search clears the mock's timers, so a search it wrongly resumed cannot keep the test process alive
    if (api) for (const s of (await api.state()).searches) await api.remove(s.id);
    if (had) Object.defineProperty(globalThis, "location", had);
    else delete globalThis.location;
  });
  const { createMockApi } = await import("./mockApi.ts");
  api = createMockApi();
  const state = await api.state();
  const lost = state.searches.filter((s) => s.lost === true);
  assert.equal(lost.length, 1, "the seeded paused full screening is lost; the finished quick search is not");
  assert.equal(lost[0].status, "failed");
  assert.equal(lost[0].error, LOST_TEXT);
  assert.ok(state.searches.some((s) => s.status === "done" && !("lost" in s)));
  const { events } = await api.events(lost[0].id, 0);
  assert.deepEqual(events.filter((e) => e.type === "status").map((e) => e.data), [{ status: "failed", error: LOST_TEXT, lost: true }]);
  const snap = await api.search(lost[0].id);
  assert.equal(snap.search.lost, true);
  const refused = async (call) => {
    const e = await call().then(() => null, (err) => err);
    assert.ok(e, "refused");
    return `${e.status} ${e.message}`;
  };
  const conflict = `409 ${hub.LOST_CONFLICT}`;
  assert.equal(await refused(() => api.start(lost[0].id)), conflict, "start");
  assert.equal(await refused(() => api.control(lost[0].id, "resume")), conflict, "resume");
  assert.equal(await refused(() => api.control(lost[0].id, "continue_full")), conflict, "continue_full");
  assert.equal(await refused(() => api.patchSpec(lost[0].id, snap.search.spec)), conflict, "spec");
  // as on the hub: stop is refused because a failed search has already ended; delete works
  assert.equal(await refused(() => api.control(lost[0].id, "stop")), "409 Cannot stop a search that is failed.");
  await api.remove(lost[0].id);
  assert.equal((await api.state()).searches.some((s) => s.id === lost[0].id), false);
});

test("the page's poll and lost texts match the hub's (worker/live/core.ts)", async () => {
  const hub = await import("../../../worker/live/core.ts");
  assert.equal(RUNNER_BUSY_POLL_S * 1000, hub.POLL_BUSY_MS);
  assert.equal(RUNNER_SLOW_POLL_S * 1000, hub.POLL_COLD_MS);
  assert.ok(hub.POLL_HOT_MS <= 2000, "hot polling is what 'a few seconds while this page is open' means");
  assert.equal(LOST_TEXT, hub.LOST_ERROR);
  const mock = readFileSync(new URL("./mockApi.ts", import.meta.url), "utf8");
  assert.ok(mock.includes(`const LOST_CONFLICT = "${hub.LOST_CONFLICT}";`), "the dev mock refuses with the hub's words");
});
