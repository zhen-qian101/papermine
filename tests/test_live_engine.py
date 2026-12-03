"""live/engine.py flows with the deterministic fake LLM (no glm, no network):
quick → done → continue_full, full → review → start, controls, priorities,
digests, restart, failures, slot waiting, outbox, threads."""

from __future__ import annotations

import sqlite3
import sys
import threading
import time
import types

import pytest

from papermine.live import engine as E
from papermine.live import fake, store
from papermine.llm.ollama import OllamaError, SlotWaitCancelled
from papermine.store import db

N_PAPERS = 200          # 160 with abstract (8 batches of 20) + 40 title-only (1 batch of 40)


@pytest.fixture
def corpus(pm_env, pm_db):
    pm_env.set(PM_LIVE_BATCH_SIZE="20", PM_LIVE_TITLE_BATCH_SIZE="40", PM_LIVE_QUICK_BATCHES="3",
               PM_LIVE_RANDOM_EVERY="4")
    return fake.seed_corpus(pm_db, N_PAPERS)


class Harness:
    """An Engine on the temp DB with recording fake glm functions."""

    def __init__(self, **kw):
        self.events: list[dict] = []
        self.scored: list[list[str]] = []        # titles per score call
        self.drafts = 0
        self.score_hook = None                   # (harness, items) -> None, may raise
        self.draft_hook = None
        self.digested: list[str] = []
        self.rescored: list[list[dict]] = []
        kw.setdefault("digest", self._digest)
        self.eng = E.Engine(db.connect, self.events.append, draft=self._draft, score=self._score,
                            rescore=self._rescore, log=lambda m: None, **kw)

    def _draft(self, query):
        self.drafts += 1
        if self.draft_hook:
            self.draft_hook(self)
        return fake.draft(query)

    def _score(self, spec, items, *, titles_only, on_split=None):
        self.scored.append([it["title"] for it in items])
        if self.score_hook:
            self.score_hook(self, items)
        return fake.score(spec, items, titles_only=titles_only)

    def _digest(self, conn, pid):
        self.digested.append(pid)
        return fake.digest(conn, pid)

    def _rescore(self, spec, items):
        self.rescored.append(items)
        return fake.rescore(spec, items)

    # helpers
    def cmd(self, kind, sid=None, **payload):
        return self.eng.handle_command({"cmd_id": 1, "kind": kind, "search_id": sid,
                                        "payload": payload})

    def create(self, sid, mode="quick", query="scientific claim verification"):
        self.cmd("search.create", sid, query=query, mode=mode)
        return sid

    def run(self, max_steps=500):
        for _ in range(max_steps):
            self.eng.run_keyword_jobs()
            if not self.eng.run_one_glm_task() and not self.eng.has_fast_work():
                return
        raise AssertionError("engine did not go idle")

    def step(self):
        self.eng.run_keyword_jobs()
        return self.eng.run_one_glm_task()

    def of(self, type_, sid=None):
        return [e["data"] for e in self.events
                if e["type"] == type_ and (sid is None or e["search_id"] == sid)]

    def statuses(self, sid):
        return [d["status"] for d in self.of("status", sid)]

    def search(self, sid):
        return self.eng.get_search(sid)


# ------------------------------------------------------------------ main flows
def test_quick_search_then_continue_full(corpus):
    h = Harness()
    sid = h.create("s1")
    h.run()
    assert h.statuses(sid) == ["keyword", "drafting", "queued", "planning", "scoring", "done"]
    types_ = [e["type"] for e in h.events]
    assert types_.index("keyword_results") < types_.index("spec") < types_.index("plan") \
        < types_.index("batch_started")
    kw, = h.of("keyword_results")
    assert kw["total_matches"] >= 1 and kw["papers"][0]["title"]
    plan_ev, = h.of("plan")
    assert plan_ev["total_batches"] == 9 and plan_ev["total_papers"] == N_PAPERS
    assert plan_ev["quick_batches"] == 3 and plan_ev["title_batches"] == 1
    s = h.search(sid)
    assert s["status"] == "done" and s["can_continue"] is True and s["finished"]
    p = s["progress"]
    assert p["done_batches"] == 3 and p["quick_batches"] == 3 and p["eta_s"] == 0
    assert len(h.scored) == 3
    for d in h.of("batch_done"):
        assert all(r["score"] >= 1 and r["paper"]["id"] for r in d["results"])
        assert d["zeros"] == d["n"] - len(d["results"])
    first = sum(len(d["results"]) for d in h.of("batch_done"))
    assert len(h.eng.results(sid)) == first and len(h.eng.keyword_results(sid)) == len(kw["papers"])

    h.cmd("search.control", sid, action="continue_full")
    assert h.statuses(sid)[-1] == "scoring"
    h.run()
    s = h.search(sid)
    assert s["status"] == "done" and s["can_continue"] is False and s["mode"] == "full"
    assert s["progress"]["quick_batches"] is None
    assert s["progress"]["read_papers"] == N_PAPERS and s["progress"]["done_batches"] == 9
    # nothing read twice: one score call per batch, and every paper scored once
    assert len(h.scored) == 9
    assert sorted(t for call in h.scored for t in call) == sorted(
        m["title"] for m in fake.order.paper_meta(h.eng._conn(), corpus))
    assert [d["batch_no"] for d in h.of("batch_done")] == list(range(1, 10))


def test_full_search_waits_for_review_then_starts(corpus):
    h = Harness()
    sid = h.create("f1", mode="full")
    h.run()
    assert h.search(sid)["status"] == "review" and h.eng.next_glm_task() is None
    n_events = len(h.events)
    h.create("f1", mode="full")                                   # repeated delivery
    assert len(h.events) == n_events
    h.cmd("search.start", sid, spec={"nonsense": 1})              # invalid edit refused
    assert h.of("status", sid)[-1]["error"].startswith("invalid spec")
    assert h.search(sid)["status"] == "review"
    spec = dict(h.search(sid)["spec"], label="Edited label")
    h.cmd("search.spec", sid, spec=spec)
    assert h.of("spec", sid)[-1]["spec"]["label"] == "Edited label"
    h.cmd("search.start", sid)
    h.cmd("search.start", sid)                                    # idempotent
    h.run()
    s = h.search(sid)
    assert s["status"] == "done" and not s["can_continue"] and s["spec"]["label"] == "Edited label"
    assert s["progress"]["done_batches"] == 9 and len(h.scored) == 9
    # the second "review" is the error event of the refused edit
    assert h.statuses(sid) == ["keyword", "drafting", "review", "review", "queued", "planning",
                               "scoring", "done"]


def test_continue_full_while_quick_is_running(corpus):
    h = Harness()
    sid = h.create("q1")
    h.step()                                                      # keyword + draft
    h.step()                                                      # plan + batch 1
    assert h.search(sid)["status"] == "scoring"
    h.cmd("search.control", sid, action="continue_full")
    h.run()
    s = h.search(sid)
    assert s["status"] == "done" and s["mode"] == "full" and s["progress"]["done_batches"] == 9


# ------------------------------------------------------------------ controls
def test_pause_resume_stop_delete(corpus):
    h = Harness()
    sid = h.create("c1")
    while not h.of("batch_done", sid):
        h.step()
    h.cmd("search.control", sid, action="pause")
    assert h.search(sid)["status"] == "paused" and h.eng.run_one_glm_task() is False
    h.cmd("search.control", sid, action="pause")                  # idempotent
    h.cmd("search.control", sid, action="resume")
    assert h.search(sid)["status"] == "scoring"
    h.run()
    assert h.search(sid)["status"] == "done" and len(h.scored) == 3

    s2 = h.create("c2")
    while not h.of("batch_done", s2):
        h.step()
    h.cmd("search.control", s2, action="stop")
    s = h.search(s2)
    assert s["status"] == "stopped" and s["finished"] and h.eng.run_one_glm_task() is False
    h.cmd("search.control", s2, action="resume")
    h.run()
    assert h.search(s2)["status"] == "done"

    h.cmd("search.delete", s2)
    assert h.search(s2) is None
    conn = h.eng._conn()
    for table in ("live_plan", "live_scores"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE search_id = ?",
                            (s2,)).fetchone()[0] == 0
    h.cmd("search.delete", s2)                                    # repeated: no error
    h.cmd("search.control", s2, action="resume")                  # unknown search: ignored
    assert h.eng.handle_command({"kind": "search.bogus", "payload": {}}) is False


def test_pause_during_a_running_batch_keeps_its_result(corpus):
    h = Harness()
    sid = h.create("p1")
    h.score_hook = lambda hh, items: hh.cmd("search.control", sid, action="pause") \
        if len(hh.scored) == 2 else None
    h.run()
    s = h.search(sid)
    assert s["status"] == "paused" and s["progress"]["done_batches"] == 2
    assert [d["batch_no"] for d in h.of("batch_done")] == [1, 2]
    h.score_hook = None
    h.cmd("search.control", sid, action="resume")
    h.run()
    assert h.search(sid)["status"] == "done" and len(h.scored) == 3


def test_delete_during_a_running_batch_discards_it(corpus):
    h = Harness()
    sid = h.create("d1")
    h.score_hook = lambda hh, items: hh.cmd("search.delete", sid)
    h.run()
    assert h.search(sid) is None and not h.of("batch_done") and len(h.scored) == 1


def test_pause_before_planning_and_resume(corpus):
    h = Harness()
    sid = h.create("pp")
    h.step()                                                      # keyword + draft -> queued
    assert h.search(sid)["status"] == "queued"
    h.cmd("search.control", sid, action="pause")
    h.eng.run_keyword_jobs()
    assert h.search(sid)["status"] == "paused" and h.search(sid)["progress"] is None
    h.cmd("search.control", sid, action="resume")
    assert h.search(sid)["status"] == "queued"
    h.run()
    assert h.search(sid)["status"] == "done"


# ------------------------------------------------------------------ priorities and digests
def test_priorities_drafts_digests_quick_full(corpus):
    h = Harness()
    full = h.create("A", mode="full")
    h.run()
    h.cmd("search.start", full)
    h.eng.run_keyword_jobs()                                      # plan A
    assert h.search(full)["status"] == "scoring"
    quick = h.create("B")
    h.eng.run_keyword_jobs()
    h.cmd("digest.request", None, paper_ids=[corpus[0], corpus[1]], search_id=full)
    order = []
    for _ in range(40):
        t = h.eng.next_glm_task()
        if t is None:
            break
        order.append((t["kind"], t["search_id"]))
        h.step()
    kinds = [k for k, _ in order]
    assert order[0] == ("draft", quick)
    assert kinds[1:4] == ["digest", "digest", "rescore"]
    first_full = next(i for i, (k, s) in enumerate(order) if k == "batch" and s == full)
    quick_batches = [i for i, (k, s) in enumerate(order) if k == "batch" and s == quick]
    assert len(quick_batches) == 3 and max(quick_batches) < first_full
    # digests: queued -> fetching -> done, then the batched re-score in search A
    st = [(d["paper_id"], d["status"]) for d in h.of("digest_status")]
    assert st[:2] == [(corpus[0], "queued"), (corpus[1], "queued")]
    assert (corpus[0], "fetching") in st and (corpus[1], "done") in st
    assert len(h.rescored) == 1 and len(h.rescored[0]) == 2
    rescored = {d["paper_id"]: d for d in h.of("rescored", full)}
    assert set(rescored) == {corpus[0], corpus[1]}
    assert all(0 <= d["score"] <= 3 and d["why"] for d in rescored.values())
    h.run()
    flagged = {r["paper"]["id"]: r for r in h.eng.results(full)}
    for pid in rescored:
        if pid in flagged:
            assert flagged[pid]["digest_score"] == rescored[pid]["score"]


def test_digest_requests_validation_and_dedupe(corpus):
    h = Harness()
    h.cmd("digest.request", None, paper_ids=[corpus[0], "nope", corpus[0]])
    st = [(d["paper_id"], d["status"]) for d in h.of("digest_status")]
    assert st == [("nope", "failed"), (corpus[0], "queued")] or \
        st == [(corpus[0], "queued"), ("nope", "failed")]
    h.cmd("digest.request", None, paper_ids=[corpus[0]])          # already queued: no-op
    assert len(h.of("digest_status")) == 2
    h.cmd("digest.request", None, paper_ids=corpus[:80])
    conn = h.eng._conn()
    assert conn.execute("SELECT COUNT(*) FROM live_digest_jobs").fetchone()[0] == 50
    h.run()
    assert not h.rescored                                         # no search: no re-score
    assert len(h.digested) == 50


def test_default_digest_uses_pipeline_module(corpus, monkeypatch):
    calls = []
    mod = types.ModuleType("papermine.pipeline.digest")

    def digest_paper(conn, pid, fetch_pdf=False):
        calls.append((pid, fetch_pdf))
        if pid == corpus[1]:
            raise RuntimeError("PDF 403")
        return {"level": "fulltext", "digest": {"task": {"text": "T"}}, "meta": {"model": "m"}}

    mod.digest_paper = digest_paper
    mod.digest_text_for_scoring = lambda data: "task: T (from " + str(sorted(data)) + ")"
    import papermine.pipeline as pipeline_pkg
    monkeypatch.setitem(sys.modules, "papermine.pipeline.digest", mod)
    monkeypatch.setattr(pipeline_pkg, "digest", mod, raising=False)
    uploaded = []
    h = Harness(digest=None, on_digest=lambda pid, res, conn: uploaded.append(pid))
    sid = h.create("dg", mode="full")
    h.run()
    h.cmd("digest.request", sid, paper_ids=[corpus[0], corpus[1]])
    h.run()
    assert calls == [(corpus[0], True), (corpus[1], True)]
    done = [d for d in h.of("digest_status") if d["status"] in ("done", "failed")]
    assert done[0] == {"paper_id": corpus[0], "status": "done", "level": "fulltext",
                       "seconds": done[0]["seconds"]}
    assert done[1]["status"] == "failed" and "PDF 403" in done[1]["reason"]
    assert uploaded == [corpus[0]]
    assert len(h.rescored) == 1 and h.rescored[0][0]["digest"].startswith("task: T")
    assert [d["paper_id"] for d in h.of("rescored", sid)] == [corpus[0]]


# ------------------------------------------------------------------ restart and failures
def test_resume_after_restart_reads_nothing_twice(corpus):
    h1 = Harness()
    sid = h1.create("r1")
    while len(h1.of("batch_done")) < 1:
        h1.step()
    h1.cmd("digest.request", None, paper_ids=[corpus[3]])
    conn = h1.eng._conn()
    store.update_digest_job(conn, 1, status="running")            # crashed mid-digest
    conn.commit()
    h1.eng.close()

    h2 = Harness()                                                # "restarted runner"
    assert h2.eng.resume() == [sid]
    assert h2.of("status", sid)[0]["message"].startswith("runner restarted")
    assert h2.of("digest_status")[0] == {"paper_id": corpus[3], "status": "queued"}
    h2.run()
    assert h2.search(sid)["status"] == "done"
    assert len(h1.scored) + len(h2.scored) == 3
    assert h2.digested == [corpus[3]]


def test_resume_reruns_an_interrupted_planning(corpus):
    h = Harness()
    sid = h.create("r2")
    h.step()
    conn = h.eng._conn()
    store.update_search(conn, sid, status="planning")
    conn.commit()
    assert Harness().eng.resume() == [sid]
    assert h.search(sid)["status"] == "queued"
    h.run()
    assert h.search(sid)["status"] == "done"


def test_failed_batch_is_retried_at_the_end(corpus):
    h = Harness()
    sid = h.create("f")
    fails = {"left": 1}

    def hook(hh, items):
        if len(hh.scored) == 1 and fails["left"]:
            fails["left"] -= 1
            raise OllamaError("Ollama 503: busy")

    h.score_hook = hook
    h.run()
    assert h.of("batch_failed", sid) == [{"batch_no": 1, "reason": "OllamaError: Ollama 503: busy"}]
    retry, = h.of("batch_retry", sid)
    assert retry["batch_no"] == 1 and retry["attempt"] == 2
    assert [d["batch_no"] for d in h.of("batch_done", sid)] == [2, 3, 1]
    progress = h.of("progress", sid)
    assert any(p["failed_batches"] == 1 for p in progress) and progress[-1]["failed_batches"] == 0
    assert h.search(sid)["status"] == "done"


def test_five_consecutive_failures_fail_the_search_and_resume_retries(corpus):
    h = Harness()
    sid = h.create("ff")
    h.score_hook = lambda hh, items: (_ for _ in ()).throw(OllamaError("down"))
    h.run()
    s = h.search(sid)
    assert s["status"] == "failed" and "5 consecutive batch failures" in s["error"]
    assert len(h.of("batch_failed", sid)) == 5 and h.eng.run_one_glm_task() is False
    h.score_hook = None
    h.cmd("search.control", sid, action="resume")
    h.run()
    s = h.search(sid)
    assert s["status"] == "done" and s["error"] is None and s["progress"]["failed_batches"] == 0


def test_draft_failures(corpus):
    h = Harness()
    h.draft_hook = lambda hh: (_ for _ in ()).throw(OllamaError("no key"))
    sid = h.create("df")
    h.run()
    s = h.search(sid)
    assert s["status"] == "failed" and "spec draft failed 3x" in s["error"] and h.drafts == 3
    h.draft_hook = None
    h.cmd("search.control", sid, action="resume")
    h.run()
    assert h.search(sid)["status"] == "done"

    h2 = Harness()
    flaky = {"n": 1}

    def once(hh):
        if flaky["n"]:
            flaky["n"] = 0
            raise ValueError("unusable spec")

    h2.draft_hook = once
    sid2 = h2.create("df2")
    h2.run()
    assert "retrying" in h2.of("status", sid2)[2]["message"]
    assert h2.search(sid2)["status"] == "done"


def test_a_failed_draft_does_not_override_a_stop_or_pause(corpus):
    for action, want in (("stop", "stopped"), ("pause", "paused")):
        h = Harness()
        sid = h.create(f"ds-{action}")
        h.eng.run_keyword_jobs()                                  # -> drafting
        conn = h.eng._conn()
        store.update_search(conn, sid, fail_streak=E.MAX_DRAFT_FAILURES - 1)
        conn.commit()

        def click_then_fail(hh, action=action, sid=sid):
            hh.cmd("search.control", sid, action=action)          # while glm is drafting
            raise OllamaError("Ollama 503: busy")

        h.draft_hook = click_then_fail
        assert h.eng.run_one_glm_task() is True
        s = h.search(sid)
        assert s["status"] == want and s["error"] is None
        assert h.statuses(sid)[-1] == want                        # no "retrying" echo after it
    h.draft_hook = None                                           # the paused one resumes
    h.cmd("search.control", sid, action="resume")
    h.run()
    assert h.search(sid)["status"] == "done"


def test_a_failed_last_write_leaves_no_plan_or_digest_stuck(corpus, monkeypatch):
    """A DB error in the final write of a plan or a digest (e.g. a locked DB) must not
    leave the search in 'planning' or the job in 'running': the next call picks it up."""
    h = Harness()
    sid = h.create("st1")
    h.eng.run_keyword_jobs()
    h.eng.run_one_glm_task()                                      # spec: queued
    real_insert = store.insert_plan
    fails = {"plan": 1, "digest": 1}

    def flaky_insert(*a, **kw):
        if fails["plan"]:
            fails["plan"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real_insert(*a, **kw)

    monkeypatch.setattr(store, "insert_plan", flaky_insert)
    with pytest.raises(sqlite3.OperationalError):
        h.eng.run_keyword_jobs()
    assert h.search(sid)["status"] == "planning" and h.eng.has_fast_work()
    h.run()
    assert h.search(sid)["status"] == "done"
    assert "planning was interrupted; planning again" in [d.get("message")
                                                         for d in h.of("status", sid)]

    h.cmd("digest.request", sid, paper_ids=[corpus[0], corpus[1]])
    real_update = store.update_digest_job

    def flaky_update(conn, job_id, **fields):
        if fields.get("status") in ("rescore", "done") and fails["digest"]:
            fails["digest"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real_update(conn, job_id, **fields)

    monkeypatch.setattr(store, "update_digest_job", flaky_update)
    with pytest.raises(sqlite3.OperationalError):
        h.eng.run_one_glm_task()
    h.run()
    jobs = store.digest_jobs(h.eng._conn(), search_id=sid)
    assert [j["status"] for j in jobs] == ["done", "done"]
    assert h.digested == [corpus[0], corpus[0], corpus[1]]        # the first one ran again
    assert len(h.rescored) == 1 and len(h.rescored[0]) == 2


def test_the_digest_upload_is_queued_in_the_same_transaction_as_the_job(corpus):
    calls = []

    def on_digest(pid, res, conn):
        calls.append(pid)
        store.kv_set(conn, f"upload:{pid}", "queued")
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")

    h = Harness(on_digest=on_digest)
    h.cmd("digest.request", None, paper_ids=[corpus[0]])
    with pytest.raises(sqlite3.OperationalError):
        h.eng.run_one_glm_task()
    conn = h.eng._conn()
    job, = store.digest_jobs(conn)
    assert job["status"] == "running" and store.kv_get(conn, f"upload:{corpus[0]}") is None
    assert "done" not in [d["status"] for d in h.of("digest_status")]
    h.run()                                                       # run again, then queued
    job, = store.digest_jobs(conn)
    assert job["status"] == "done" and store.kv_get(conn, f"upload:{corpus[0]}") == "queued"
    assert calls == [corpus[0], corpus[0]] and h.of("digest_status")[-1]["status"] == "done"

    h.eng.on_digest = lambda pid, res, conn: 1 / 0                # a bug there is only logged
    h.cmd("digest.request", None, paper_ids=[corpus[1]])
    h.run()
    assert [j["status"] for j in store.digest_jobs(conn)] == ["done", "done"]


def test_batch_retry_attempt_is_the_try_now_starting(corpus):
    """attempt = 2 for the first retry; a split (truncated reply) counts as a retry."""
    events = []
    calls = {"n": 0}

    def score(spec, items, *, titles_only, on_split=None):
        calls["n"] += 1
        if calls["n"] == 1:                                       # batch 1, first try
            on_split(len(items), "output truncated: splitting the batch in half")
            on_split(len(items) // 2, "output truncated: splitting the batch in half")
            raise OllamaError("Ollama 503: busy")
        return fake.score(spec, items, titles_only=titles_only)

    eng = E.Engine(db.connect, events.append, log=lambda m: None,
                   **{**fake.functions(), "score": score})
    eng.create_search("scientific claim verification", search_id="sp1")
    for _ in range(100):
        eng.run_keyword_jobs()
        if not eng.run_one_glm_task() and not eng.has_fast_work():
            break
    retries = [(e["data"]["batch_no"], e["data"]["attempt"]) for e in events
               if e["type"] == "batch_retry"]
    assert retries == [(1, 2), (1, 3), (1, 2)]
    assert eng.get_search("sp1")["status"] == "done"


def test_status_events_carry_the_searchs_own_times(corpus):
    """P7: status events carry the search's started / finished (ISO 8601 UTC, the
    engine's clock), so the hub need not stamp the time an event arrives (an outbox
    backlog arrives at once). started = the first planning status (docs §6)."""
    t = [1_800_000_000.0]

    def clock():                                 # every reading is one second later
        t[0] += 1.0
        return t[0]

    h = Harness(clock=clock)
    sid = h.create("tm1")
    h.run()
    s = h.search(sid)
    assert s["status"] == "done" and s["started"] and s["finished"]
    by = {d["status"]: d for d in h.of("status", sid)}
    for st in ("keyword", "drafting", "queued"):              # before the screening began
        assert "started" not in by[st] and "finished" not in by[st]
    assert by["planning"]["started"] == by["scoring"]["started"] == s["started"]
    assert "finished" not in by["scoring"]
    assert by["done"]["started"] == s["started"] and by["done"]["finished"] == s["finished"]
    assert s["started"] < s["finished"]
    assert s["started"].endswith("Z") and E.store.now_iso(0) == "1970-01-01T00:00:00Z"
    # started is kept when the search runs again; finished is cleared, then set anew
    h.cmd("search.control", sid, action="continue_full")
    again = h.of("status", sid)[-1]
    assert again["started"] == s["started"] and "finished" not in again
    h.cmd("search.control", sid, action="stop")
    stopped = h.of("status", sid)[-1]
    assert stopped["status"] == "stopped" and stopped["finished"] > s["finished"]
    h.cmd("search.control", sid, action="resume")
    assert h.eng.resume() == [sid]                               # a restart
    assert h.of("status", sid)[-1]["started"] == s["started"]


def test_error_statuses_in_review_carry_the_searchs_started(corpus, monkeypatch):
    """P7 for the status events emitted outside _status: a full search whose planning
    failed is resumed back into review (no plan); its started stays, and the error
    status an invalid spec gets there carries it too (finished was cleared)."""
    h = Harness()
    sid = h.create("tm2", mode="full")
    h.run()
    assert h.search(sid)["status"] == "review"

    def boom(*a, **kw):
        raise RuntimeError("no order")

    with monkeypatch.context() as m:
        m.setattr(E.order, "build_order", boom)
        h.cmd("search.start", sid)
        h.run()
    s = h.search(sid)
    assert s["status"] == "failed" and s["started"] and s["finished"]
    h.cmd("search.control", sid, action="resume")
    assert h.search(sid)["status"] == "review" and h.search(sid)["finished"] is None
    h.cmd("search.spec", sid, spec={"variants": []})              # unusable
    last = h.of("status", sid)[-1]
    assert last["status"] == "review" and last["error"].startswith("invalid spec")
    assert last["started"] == s["started"] and "finished" not in last


def test_an_edit_back_to_the_stored_spec_is_reported(corpus):
    """W6: an unusable edit, then an edit back to the spec the runner already has (both
    saved on the hub before the runner handled the first). The second changes nothing
    here but still sends the spec event, so the hub clears the "invalid spec" error of
    the first. Repeating it changes nothing but sends it again (idempotent)."""
    h = Harness()
    sid = h.create("w6", mode="full")
    h.run()
    s = h.search(sid)
    assert s["status"] == "review"
    spec, updated = s["spec"], s["updated"]
    conn = h.eng._conn()
    stored = conn.execute("SELECT spec, spec_hash FROM live_searches WHERE id = ?",
                          (sid,)).fetchone()
    h.cmd("search.spec", sid, spec={"variants": []})              # unusable
    assert h.events[-1]["type"] == "status"
    assert h.events[-1]["data"]["error"].startswith("invalid spec")
    for _ in range(2):
        n = len(h.events)
        h.cmd("search.spec", sid, spec=spec)                      # back to the stored one
        assert [e["type"] for e in h.events[n:]] == ["spec"]
        assert h.events[-1]["data"] == {"spec": spec, "seconds": 0}
    assert tuple(conn.execute("SELECT spec, spec_hash FROM live_searches WHERE id = ?",
                              (sid,)).fetchone()) == tuple(stored)
    assert h.search(sid)["updated"] == updated and h.search(sid)["status"] == "review"
    # a start with the same spec announces nothing but the start
    n = len(h.events)
    h.cmd("search.start", sid, spec=spec)
    assert [e["type"] for e in h.events[n:]] == ["status"]
    assert h.statuses(sid)[-1] == "queued"


def test_lost_text_is_the_hubs_lost_error():
    """P9: the runner's lost event carries the contract text; the hub (core.ts
    LOST_ERROR, its fallback) and the page (model.ts LOST_TEXT, tied to LOST_ERROR by
    live.test.mjs) show the same words."""
    import re
    from pathlib import Path

    core = (Path(__file__).resolve().parents[1] / "dashboard/worker/live/core.ts").read_text()
    m = re.search(r'export const LOST_ERROR =\s*((?:"[^"]*"\s*\+\s*)*"[^"]*");', core)
    assert m, "LOST_ERROR not found in core.ts"
    assert E.LOST_TEXT == "".join(re.findall(r'"([^"]*)"', m.group(1)))
    assert E.LOST_TEXT == ("The runner on your computer has no record of this search (its "
                           "database was reset or replaced). Results so far are kept; start a "
                           "new search to read the rest.")


def test_commands_for_unknown_searches_report_them_lost(corpus):
    """P9 (b): an engine serving a hub answers a control, start or spec edit for a
    search it has no record of with one lost event per search; a delete stays silent.
    report_lost (poll open_ids) does the same for ids without a row. No event while
    the outbox still holds events of that search (the hub has not caught up), and
    none from an engine without a hub (the local CLI)."""
    h = Harness(hub="https://hub.example", outbox=True)
    kept = h.create("lostkeep01")
    h.cmd("search.control", "lost000001", action="resume")
    h.cmd("search.start", "lost000002", spec={"label": "x"})
    h.cmd("search.spec", "lost000003", spec={"label": "x"})
    h.cmd("search.delete", "lost000004")
    h.eng.outbox_ack(max(e["seq"] for e in h.events if e["seq"] is not None))   # delivered
    h.cmd("search.control", "lost000001", action="pause")        # once per process
    lost = [e for e in h.events if e["type"] == "status" and e["data"].get("lost")]
    assert [e["search_id"] for e in lost] == ["lost000001", "lost000002", "lost000003"]
    assert all(e["data"] == {"status": "failed", "error": E.LOST_TEXT, "lost": True}
               and e["seq"] is not None for e in lost)
    assert h.eng.report_lost([kept, "lost000001", "lost000005", "lost000005"]) == ["lost000005"]
    # a search deleted here whose events are still in the outbox: the hub catches up first
    gone = h.create("lostgone01")
    h.cmd("search.delete", gone)
    assert h.eng.report_lost([gone]) == []
    h.eng.outbox_ack(max(e["seq"] for e in h.events if e["seq"] is not None))
    assert h.eng.report_lost([gone]) == [gone]

    local = Harness()                              # no hub: nothing to report to
    local.cmd("search.control", "lost000009", action="resume")
    assert local.events == [] and local.eng.report_lost(["lost000009"]) == []


def _rescore_setup(rescore):
    """A full search in review with a spec, and 3 digests requested in it; ``rescore``
    replaces the fake re-score. Returns (harness, search id, logs)."""
    logs: list[str] = []
    h = Harness()
    h.eng._rescore = rescore
    h.eng._log = logs.append
    sid = h.create("rs1", mode="full")
    h.run()
    assert h.search(sid)["status"] == "review"
    return h, sid, logs


def test_papers_glm_left_out_of_a_re_score_get_one_more_try(corpus):
    """P8: papers glm left out of a digest re-score (or gave no usable score) get ONE
    more call with only them; those still unscored get a rescored event with score
    None and a why (stored as digest_score NULL), not "Not re-scored yet" for ever.
    glm's warnings are logged like a batch's."""
    calls: list[list[str]] = []

    def rescore(spec, items):
        calls.append([it["title"] for it in items])
        res, meta = fake.rescore(spec, items)
        keep = {0}                               # glm scores only the first paper it gets
        meta["warnings"] = [f"no usable score for index {i}: left unscored"
                            for i in range(len(items)) if i not in keep]
        return {i: r for i, r in res.items() if i in keep}, meta

    h, sid, logs = _rescore_setup(rescore)
    papers = corpus[:3]
    h.cmd("digest.request", sid, paper_ids=papers, search_id=sid)
    h.run()
    titles = [m["title"] for m in E.order.paper_meta(h.eng._conn(), papers)]
    assert calls == [titles, titles[1:]]          # the second call has only the left-out ones
    got = {d["paper_id"]: d for d in h.of("rescored", sid)}
    assert set(got) == set(papers)
    assert isinstance(got[papers[0]]["score"], int) and isinstance(got[papers[1]]["score"], int)
    assert got[papers[2]]["score"] is None
    assert got[papers[2]]["why"].startswith(E.NO_DIGEST_SCORE)
    row = h.eng._conn().execute("SELECT digest_score, digest_why FROM live_scores "
                                "WHERE search_id = ? AND paper_id = ?",
                                (sid, papers[2])).fetchone()
    assert row[0] is None and row[1].startswith(E.NO_DIGEST_SCORE)
    assert [j["status"] for j in store.digest_jobs(h.eng._conn(), search_id=sid)] == \
        ["done"] * 3
    assert f"{sid} digest re-score: no usable score for index 1: left unscored" in logs
    assert f"{sid} digest re-score (second try): no usable score for index 1: left unscored" \
        in logs


def test_a_failed_or_cancelled_second_re_score_try(corpus):
    """The second try fails: the papers get score None with the failure in why. It is
    cancelled (the runner stops while it waits for the glm slot): glm's first scores
    are kept and the papers left out stay queued for the next run."""
    calls: list[int] = []
    second = {"raise": OllamaError("Ollama 500: boom")}

    def rescore(spec, items):
        calls.append(len(items))
        if len(calls) % 2 == 0:
            raise second["raise"]
        res, meta = fake.rescore(spec, items)
        return {0: res[0]}, meta

    h, sid, logs = _rescore_setup(rescore)
    h.cmd("digest.request", sid, paper_ids=corpus[:2], search_id=sid)
    h.run()
    assert calls == [2, 1]
    got = {d["paper_id"]: d for d in h.of("rescored", sid)}
    assert isinstance(got[corpus[0]]["score"], int) and got[corpus[1]]["score"] is None
    assert "the second try failed: OllamaError: Ollama 500: boom" in got[corpus[1]]["why"]

    second["raise"] = SlotWaitCancelled("the runner is stopping")
    h.cmd("digest.request", sid, paper_ids=corpus[2:4], search_id=sid)
    while h.eng.next_glm_task()["kind"] != "rescore":
        h.step()
    assert h.step() is True                                       # cancelled in the 2nd try
    assert calls == [2, 1, 2, 1]
    assert [d["paper_id"] for d in h.of("rescored", sid)][-1] == corpus[2]
    jobs = {j["paper_id"]: j["status"] for j in store.digest_jobs(h.eng._conn(), search_id=sid)}
    assert jobs[corpus[2]] == "done" and jobs[corpus[3]] == "rescore"
    h.run()                                      # the paper left out is tried again
    assert calls == [2, 1, 2, 1, 1]
    last = h.of("rescored", sid)[-1]
    assert last["paper_id"] == corpus[3] and isinstance(last["score"], int)


def test_live_searches_gains_the_hub_column_on_an_older_database(corpus):
    """P6 migration: a live_searches table made before the hub column gets it (rows:
    NULL); running it again, or after another process added it, changes nothing."""
    conn = db.connect()
    conn.executescript("DROP TABLE IF EXISTS live_searches;" + store.DDL.split(
        "CREATE INDEX IF NOT EXISTS idx_live_searches_status")[0].replace(
        "    finished TEXT,\n    hub TEXT\n", "    finished TEXT\n"))
    assert "hub" not in {r[1] for r in conn.execute("PRAGMA table_info(live_searches)")}
    conn.execute("INSERT INTO live_searches (id, query, mode, status, seed, created, updated) "
                 "VALUES ('old1', 'q', 'quick', 'scoring', 1, 't', 't')")
    conn.commit()

    class Racing:                                # another process adds the column first
        def __init__(self, c):
            self.c = c

        def executescript(self, sql):
            return self.c.executescript(sql)

        def commit(self):
            self.c.commit()

        def execute(self, sql, *a):
            if sql.startswith("PRAGMA table_info"):
                return [r for r in self.c.execute(sql, *a).fetchall() if r[1] != "hub"]
            return self.c.execute(sql, *a)

    store.ensure_tables(conn)
    store.ensure_tables(conn)
    store.ensure_tables(Racing(conn))            # "duplicate column name" is fine
    assert conn.execute("SELECT hub FROM live_searches WHERE id = 'old1'").fetchone()[0] is None
    conn.close()
    eng = E.Engine(db.connect, None, origin="hub", hub="https://hub.example", log=lambda m: None)
    eng.create_search("claims", search_id="new1")
    assert store.get_search(eng._conn(), "new1")["hub"] == "https://hub.example"
    assert eng.stop_orphans(reason="r") == ["new1"]               # old1: no hub, left alone
    assert eng.get_search("old1")["status"] == "scoring"
    eng.close()


def test_empty_query_and_invalid_mode(corpus):
    h = Harness()
    h.create("e1", query="   ")
    assert h.search("e1")["status"] == "failed" and h.search("e1")["error"] == "empty query"
    h.cmd("search.create", "e2", query="claims", mode="weird")
    assert h.search("e2")["mode"] == "quick"


# ------------------------------------------------------------------ slot, outbox, ETA, threads
def test_waiting_for_the_shared_slot(corpus, monkeypatch):
    monkeypatch.setattr(E, "SLOT_EVENT_AFTER_S", 0.0)
    states = iter([False, False, True, True, True])
    sleeps = []
    h = Harness(slot_probe=lambda: next(states, True), sleep=sleeps.append)
    sid = h.create("w1")
    h.eng.run_keyword_jobs()
    assert h.eng.run_one_glm_task() is True and h.drafts == 0
    waiting, = h.of("waiting_slot", sid)
    assert waiting["seconds"] >= 0 and sleeps == [1.0]
    assert h.eng.run_one_glm_task() is True and h.drafts == 0     # rate-limited: no 2nd event
    assert len(h.of("waiting_slot")) == 1
    assert h.eng.run_one_glm_task() is True and h.drafts == 1


def test_outbox_sequence_and_kv(corpus):
    h = Harness(outbox=True)
    sid = h.create("o1")
    h.run()
    seqs = [e["seq"] for e in h.events]
    assert seqs == sorted(seqs) and None not in seqs
    pending = h.eng.outbox_pending(limit=1000)
    assert [p["seq"] for p in pending] == seqs
    assert [(p["type"], p["search_id"]) for p in pending] == \
        [(e["type"], e["search_id"]) for e in h.events]
    assert pending[0]["data"] == h.events[0]["data"]
    assert h.eng.outbox_ack(seqs[4]) == 5
    assert h.eng.outbox_pending(limit=1000)[0]["seq"] == seqs[5]
    h.eng.kv_set("after_cmd", "42")
    assert h.eng.kv_get("after_cmd") == "42" and h.eng.kv_get("missing", "d") == "d"
    assert Harness().events == [] and not Harness(outbox=False).eng.outbox  # default off
    assert sid


def test_progress_rate_and_eta_follow_the_clock(corpus):
    now = [1_000_000.0]
    h = Harness(clock=lambda: now[0])

    def advance(hh, items):
        now[0] += 30.0                                            # every batch takes 30 s
    h.score_hook = advance
    sid = h.create("eta")
    while len(h.of("batch_done")) < 1:
        h.step()
    p = h.of("progress", sid)[-1]
    assert p["rate_batches_per_min"] == 2.0 and p["eta_s"] == 60   # 2 quick batches left
    assert h.of("batch_done")[0]["seconds"] == 30.0
    now[0] += 3600                                                # an hour later: fallback
    assert h.eng.progress(sid)["rate_batches_per_min"] == 2.0


def test_engine_threads_smoke(corpus):
    h = Harness()
    stop = threading.Event()
    errors = []

    def glm_worker():
        try:
            while not stop.is_set():
                h.eng.run_keyword_jobs()
                if not h.eng.run_one_glm_task():
                    h.eng.glm_wake.wait(0.02)
                    h.eng.glm_wake.clear()
        except Exception as e:  # noqa: BLE001
            errors.append(e)
        finally:
            h.eng.close()

    t = threading.Thread(target=glm_worker)
    t.start()
    try:
        sid = h.create("t1")

        def wait_for(pred, timeout=20.0):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if pred():
                    return True
                time.sleep(0.01)
            return False

        assert wait_for(lambda: h.search(sid)["status"] == "done")
        h.cmd("search.control", sid, action="continue_full")
        h.cmd("search.control", sid, action="pause")
        h.cmd("search.control", sid, action="resume")
        assert wait_for(lambda: h.search(sid)["status"] == "done"
                        and h.search(sid)["mode"] == "full")
    finally:
        stop.set()
        t.join(10)
    assert not errors
    assert h.search(sid)["progress"]["done_batches"] == 9 and len(h.scored) == 9


def test_list_searches_and_scope(corpus):
    h = Harness()
    h.create("x1")
    h.create("x2", mode="full")
    scoped = Harness(scope=["x2"])
    scoped.run()
    assert scoped.search("x1")["status"] == "keyword"             # out of scope: untouched
    assert scoped.search("x2")["status"] == "review"
    rows = h.eng.list_searches()
    assert [r["id"] for r in rows] == ["x2", "x1"]
    assert rows[0]["label"] and rows[1]["label"] is None
    local = Harness(origin="local")
    assert local.eng.get_search("x1") is None and local.eng.list_searches() == []
    assert len(local.eng.list_searches(all_origins=True)) == 2


def test_hub_searches_are_pruned_like_the_hub(corpus):
    h = Harness(keep_searches=3)
    for i in range(5):
        h.create(f"p{i}", query="   ")                           # fails at once: finished
    h.create("active")
    ids = [r["id"] for r in h.eng.list_searches()]
    assert ids == ["active", "p4", "p3"]
    assert Harness().eng.keep_searches == E.MAX_HUB_SEARCHES
    assert Harness(origin="local").eng.keep_searches is None


def test_slot_wait_inside_the_lock_reports_and_cancels(corpus, monkeypatch):
    """No probe: the unit waits inside ollama's FIFO slot lock; the engine's hook emits
    waiting_slot and gives up (no failure counted) when the search is paused."""
    from papermine.llm import ollama
    monkeypatch.setattr(E, "SLOT_EVENT_AFTER_S", 0.0)
    monkeypatch.setattr(ollama._CloudSlot, "HOOK_EVERY", 0.05)
    monkeypatch.setattr(ollama._CloudSlot, "POLL", 0.02)
    h = Harness(slot_probe=None)

    def score_through_the_slot(harness, items):
        with ollama._CloudSlot(1):          # what ollama._post does around the request
            pass
    h.score_hook = score_through_the_slot
    sid = h.create("lk1")
    while h.search(sid)["status"] != "scoring":
        h.eng.run_keyword_jobs()
        h.eng.run_one_glm_task()

    done_before = len(h.of("batch_done", sid))
    held, release = threading.Event(), threading.Event()

    def holder():                            # "another papermine process" holds the slot
        with ollama._CloudSlot(1):
            held.set()
            release.wait(10)
    t = threading.Thread(target=holder)
    t.start()
    assert held.wait(5)
    paused = []

    def pause_soon():
        time.sleep(0.3)
        paused.append(h.cmd("search.control", sid, action="pause"))
    p = threading.Thread(target=pause_soon)
    p.start()
    assert h.eng.run_one_glm_task() is True          # waits, reports, then gives up
    p.join(5)
    release.set()
    t.join(5)
    assert paused == [True]
    assert h.of("waiting_slot", sid), "the wait was reported"
    s = h.search(sid)
    assert s["status"] == "paused" and int(s.get("fail_streak") or 0) == 0
    assert not h.of("batch_failed", sid)
    assert len(h.of("batch_done", sid)) == done_before
    # resumed: the same batch runs once the slot is free
    h.cmd("search.control", sid, action="resume")
    assert h.eng.run_one_glm_task() is True
    assert len(h.of("batch_done", sid)) == done_before + 1


def test_runner_stop_cancels_a_slot_wait(corpus, monkeypatch):
    from papermine.llm import ollama
    monkeypatch.setattr(ollama._CloudSlot, "HOOK_EVERY", 0.05)
    monkeypatch.setattr(ollama._CloudSlot, "POLL", 0.02)
    h = Harness(slot_probe=None)
    h.score_hook = lambda harness, items: ollama._CloudSlot(1).__enter__().__exit__()
    sid = h.create("lk2")
    while h.search(sid)["status"] != "scoring":
        h.eng.run_keyword_jobs()
        h.eng.run_one_glm_task()
    stop = threading.Event()
    h.eng.should_stop = stop.is_set
    held, release = threading.Event(), threading.Event()

    def holder():
        with ollama._CloudSlot(1):
            held.set()
            release.wait(10)
    t = threading.Thread(target=holder)
    t.start()
    assert held.wait(5)
    threading.Timer(0.2, stop.set).start()
    t0 = time.monotonic()
    assert h.eng.run_one_glm_task() is True
    assert time.monotonic() - t0 < 3
    release.set()
    t.join(5)
    assert h.search(sid)["status"] == "scoring" and not h.of("batch_failed", sid)
