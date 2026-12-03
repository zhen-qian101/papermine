"""`pm live serve` transport (live/runner.py, live/hub_client.py) against a fake hub
on 127.0.0.1 that implements the runner API of docs/live-search.md §4.2 minimally
(command queue, events sink, digest store). glm is always the deterministic fake;
no real network. Also `pm live token` (temp config files only) and `pm live digest`."""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import stat
import threading
import time
import tomllib
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from papermine import __version__, cli
from papermine.commands import live as live_cmd
from papermine.live import fake, store
from papermine.live import runner as R
from papermine.live.engine import LOST_TEXT, Engine
from papermine.live.hub_client import (HubAuthError, HubClient, HubConfigError,
                                       HubProtocolError, HubUnavailable, hub_base)
from papermine.store import db

TOKEN = "test-runner-token-0123456789abcdef"
SID = "hubSearch0000001"            # hub-style search id (16 url-safe chars)
HUB_ID = re.compile(r"[A-Za-z0-9-]{1,64}")      # what the real hub accepts back (P2)
EVENT_TYPES = {"status", "keyword_results", "spec", "plan", "batch_started", "batch_done",
               "batch_retry", "batch_failed", "progress", "digest_status", "rescored",
               "waiting_slot"}
FINISHED = ("done", "stopped", "failed")


# ------------------------------------------------------------------ fake hub
class FakeHub:
    """Minimal /live-runner/* hub. Knobs: ``secret_set`` (False -> 503 like a Worker
    without RUNNER_TOKEN), ``fail_events`` / ``fail_digests`` (answer that many calls
    with 500), ``lose_event_replies`` (store that many event calls, then answer 502 as
    if the answer got lost), ``redeliver`` (ignore after_cmd: at-least-once delivery),
    ``redirect_to`` (answer every call with a 302 there), ``poll_ms``,
    ``send_max_cmd_id`` (False: an older hub without it), ``hub_id`` (this storage's
    id, sent with each poll; None: an older hub without one), ``forget`` (search ids
    the hub does not have: their events are ``ignored``, listed in ``ignored_ids``
    unless ``send_ignored_ids`` is False), ``refuse_digests`` (answer that many PUTs
    with 413), ``retry_after`` (a Retry-After header on the ``fail_events`` answers),
    ``delays`` (path -> seconds to wait before answering, one per request; a long one
    is a hub that hangs, until :meth:`close`). :meth:`reset` wipes its storage (a new
    Durable Object).

    Searches (P9): ``searches`` holds the hub's snapshot per search id
    (``{status, create_cmd, lost, error}``): a ``search.create`` command records its
    ``cmd_id`` as ``create_cmd`` (None: a search from before the hub recorded it),
    ``search.delete`` drops it, and ``status`` events update it (``lost: true`` marks it
    lost, a status without it removes the mark; ``lost`` must be a boolean when present,
    else 400 like the real hub). Every
    poll answer carries ``open_ids``: the searches not done/stopped/failed whose
    ``create_cmd`` is set and <= the poll's ``after_cmd`` (oldest ``create_cmd`` first),
    only when the poll carries this hub's own ``hub_id`` (else ``[]``); at most 200.
    An older hub (``hub_id`` None, or ``send_open_ids`` False) sends none.
    ``open_ids_override``: answer these whatever the poll (a hub that misbehaves).

    Like the real hub (core.ts poll) it keeps an acknowledged-command floor
    (``acked``): a poll's ``after_cmd`` raises it only when the poll carries this
    hub's own ``hub_id`` (an older hub without one: any ``after_cmd`` <= max_cmd_id),
    and a command at or below it is never delivered again. Like the real hub's
    ingest, it keeps a per-runner high-water mark of the events' ``rseq`` and skips
    what is at or below it (``duplicates``)."""

    def __init__(self, token: str = TOKEN):
        self.token = token
        self.secret_set = True
        self.poll_ms = 50
        self.redeliver = False
        self.fail_events = 0
        self.lose_event_replies = 0
        self.send_max_cmd_id = True
        self.fail_digests = 0
        self.refuse_digests = 0
        self.retry_after: str | None = None
        self.delays: dict[str, list[float]] = {}
        self.closing = threading.Event()
        self.hub_id: str | None = "hub-0000-aaaa"
        self.acked = 0                         # the real hub's cmd_acked
        self.forget: set[str] = set()
        self.send_ignored_ids = True
        self.searches: dict[str, dict] = {}    # P9: the hub's snapshot per search id
        self.send_open_ids = True
        self.open_ids_override: list | None = None
        self.redirect_to: str | None = None
        self.commands: list[dict] = []
        self.events: list[dict] = []
        self.digests: dict[str, dict] = {}
        self.polls: list[dict] = []
        self.event_calls = 0
        self.event_bodies: list[dict] = []
        self.marks: dict[str, int] = {}        # runner_id -> highest rseq stored
        self.duplicates = 0
        self.requests: list[tuple[str, str, dict]] = []      # (method, path, headers)
        self.lock = threading.Lock()
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):            # keep pytest output clean
                pass

            def _reply(self, code: int, body: dict, headers: dict | None = None) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method: str) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                with hub.lock:
                    hub.requests.append((method, self.path, dict(self.headers)))
                    waits = hub.delays.get(self.path)
                    delay = waits.pop(0) if waits else 0.0
                if delay and hub.closing.wait(delay):
                    return                            # closed while hanging: no answer
                code, body, extra = hub.dispatch(method, self.path, self.headers, raw)
                try:
                    self._reply(code, body, extra)
                except OSError:                       # the client gave up (timed out)
                    pass

            def do_POST(self):
                self._handle("POST")

            def do_PUT(self):
                self._handle("PUT")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.closing.set()
        if self.thread.is_alive():
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(5)

    def reset(self, hub_id: str | None) -> None:
        """The hub loses its storage: commands (ids start at 1 again), events, marks and
        the ack floor are gone, and it gets a new ``hub_id`` (None: an older hub)."""
        with self.lock:
            self.commands.clear()
            self.events.clear()
            self.marks.clear()
            self.searches.clear()
            self.acked = 0
            self.hub_id = hub_id

    def add_command(self, kind: str, sid: str | None = None, /, **payload) -> int:
        with self.lock:
            cid = len(self.commands) + 1
            cmd = {"cmd_id": cid, "kind": kind, "payload": payload}
            if sid:
                cmd["search_id"] = sid
            self.commands.append(cmd)
            if kind == "search.create" and sid:
                self.searches[sid] = {"status": "queued", "create_cmd": cid, "lost": False,
                                      "error": None}
            elif kind == "search.delete":
                self.searches.pop(sid, None)
            return cid

    def open_ids(self, body: dict) -> list[str]:
        """P9 (a): what the real hub answers in ``open_ids`` (caller holds the lock)."""
        if body.get("hub_id") != self.hub_id:
            return []
        listed = [(s["create_cmd"], sid) for sid, s in self.searches.items()
                  if s["status"] not in FINISHED and s["create_cmd"] is not None
                  and s["create_cmd"] <= body["after_cmd"]]
        return [sid for _, sid in sorted(listed)][:200]          # oldest create first

    def of(self, type_: str, sid: str | None = None) -> list:
        with self.lock:
            return [e["data"] for e in self.events
                    if e["type"] == type_ and (sid is None or e["search_id"] == sid)]

    def statuses(self, sid: str) -> list[str]:
        return [d["status"] for d in self.of("status", sid)]

    def dispatch(self, method: str, path: str, headers, raw: bytes):
        if self.redirect_to:
            return 302, {}, {"Location": self.redirect_to + path}
        if not self.secret_set:
            return 503, {"error": "RUNNER_TOKEN is not set for this Worker."}, {}
        if headers.get("Authorization") != f"Bearer {self.token}":
            return 401, {"error": "Missing or wrong runner token."}, {}
        if headers.get("Content-Type", "").split(";")[0] != "application/json":
            return 415, {"error": "json only"}, {}
        body = json.loads(raw or b"{}")
        with self.lock:
            if method == "POST" and path == "/live-runner/poll":
                assert set(body) - {"hub_id"} == {"runner_id", "version", "busy", "after_cmd"}
                assert isinstance(body["busy"], bool) and isinstance(body["after_cmd"], int)
                if "hub_id" in body and not (isinstance(body["hub_id"], str)
                                             and HUB_ID.fullmatch(body["hub_id"])):
                    return 400, {"error": "hub_id must be 1..64 characters."}, {}
                self.polls.append(body)
                last = max((c["cmd_id"] for c in self.commands), default=0)
                after = body["after_cmd"]
                own = self.hub_id is None or body.get("hub_id") == self.hub_id
                if own and self.acked < after <= last:
                    self.acked = after
                floor = -1 if self.redeliver else max(after, self.acked)
                cmds = [c for c in self.commands if c["cmd_id"] > floor][:100]
                out = {"commands": cmds, "poll_ms": self.poll_ms}
                if self.send_max_cmd_id:
                    out["max_cmd_id"] = last
                if self.hub_id is not None:
                    out["hub_id"] = self.hub_id
                    if self.send_open_ids:
                        out["open_ids"] = (list(self.open_ids_override)
                                           if self.open_ids_override is not None
                                           else self.open_ids(body))
                return 200, out, {}
            if method == "POST" and path == "/live-runner/events":
                self.event_calls += 1
                if self.fail_events > 0:
                    self.fail_events -= 1
                    return 500, {"error": "hub down"}, \
                        ({"Retry-After": self.retry_after} if self.retry_after else {})
                evs = body.get("events")
                if not isinstance(evs, list) or len(evs) > 200:
                    return 400, {"error": "events must be a list of at most 200 events."}, {}
                for i, ev in enumerate(evs):         # all or nothing, like the real hub
                    if ev.get("type") not in EVENT_TYPES or not isinstance(ev.get("data"), dict):
                        return 400, {"error": f"events[{i}] is invalid."}, {}
                    if ev["type"] == "status" and "lost" in ev["data"] \
                            and not isinstance(ev["data"]["lost"], bool):
                        return 400, {"error": f"events[{i}].data.lost must be a boolean."}, {}
                self.event_bodies.append(body)
                rid = body.get("runner_id")
                mark = self.marks.get(rid, 0) if rid else 0
                dups = 0
                ignored: list[str] = []
                for ev in evs:
                    rseq = ev.get("rseq")
                    if rid and isinstance(rseq, int):
                        if rseq <= mark:
                            dups += 1
                            continue
                        mark = rseq
                    if ev.get("search_id") in self.forget:
                        ignored.append(ev["search_id"])
                        continue
                    self.events.append({"seq": len(self.events) + 1, **ev})
                    snap = self.searches.get(ev.get("search_id"))
                    if snap is not None and ev["type"] == "status":
                        d = ev["data"]
                        snap["status"] = d["status"]
                        snap["error"] = d.get("error") or (None if d["status"] != "failed"
                                                           else snap["error"])
                        snap["lost"] = d.get("lost") is True    # like core.ts applyStatus
                if rid:
                    self.marks[rid] = mark
                self.duplicates += dups
                if self.lose_event_replies > 0:
                    self.lose_event_replies -= 1
                    return 502, {"error": "the answer got lost"}, {}
                out = {"ok": True, "last_seq": len(self.events)}
                if dups:
                    out["duplicates"] = dups
                if ignored:
                    out["ignored"] = len(ignored)
                    if self.send_ignored_ids:
                        out["ignored_ids"] = sorted(set(ignored))
                return 200, out, {}
            if method == "PUT" and path.startswith("/live-runner/digests/"):
                if self.fail_digests > 0:
                    self.fail_digests -= 1
                    return 502, {"error": "bad gateway"}, {}
                if self.refuse_digests > 0:
                    self.refuse_digests -= 1
                    return 413, {"error": "digest too large"}, {}
                pid = urllib.parse.unquote(path[len("/live-runner/digests/"):])
                if not isinstance(body.get("digest"), dict):
                    return 400, {"error": "digest must be an object."}, {}
                self.digests[pid] = body
                return 200, {"ok": True}, {}
        return 404, {"error": "No such live API route."}, {}


@pytest.fixture
def hub():
    h = FakeHub()
    try:
        yield h
    finally:
        h.close()


@pytest.fixture
def corpus(pm_env, pm_db):
    pm_env.set(PM_LIVE_BATCH_SIZE="20", PM_LIVE_TITLE_BATCH_SIZE="40", PM_LIVE_QUICK_BATCHES="3",
               PM_LIVE_POLL_MS_MIN="100", PM_LIVE_POLL_MS_MAX="1000")
    return fake.seed_corpus(pm_db, 200)


def make_runner(hub: FakeHub, glm: dict | None = None, **kw) -> R.Runner:
    client = HubClient(hub.url, hub.token, retries=1, backoff=0.0, timeout=5)
    logs: list[str] = []
    kw.setdefault("idle_s", 0.05)
    kw.setdefault("debounce_s", 0.0)
    r = R.Runner(client, conn_factory=db.connect, glm=glm or fake.functions(), log=logs.append,
                 **kw)
    r.logs = logs                               # type: ignore[attr-defined]
    return r


def wait_for(pred, timeout: float = 30.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def local_search(sid: str) -> dict | None:
    eng = Engine(db.connect, None, origin="hub")
    try:
        return eng.get_search(sid)
    finally:
        eng.close()


# ------------------------------------------------------------------ end to end (threads)
def test_threaded_runner_quick_search_then_digest(corpus, hub):
    hub.add_command("search.create", SID, query="scientific claim verification", mode="quick")
    r = make_runner(hub)
    r.startup()
    r.start()
    try:
        assert wait_for(lambda: "done" in hub.statuses(SID)), r.logs
        # a digest requested inside the finished search: uploaded, then re-scored
        hub.add_command("digest.request", SID, paper_ids=["test:0001"], search_id=SID)
        assert wait_for(lambda: "test:0001" in hub.digests and hub.of("rescored", SID)), r.logs
        assert wait_for(lambda: r.outbox_count() == 0)
    finally:
        r.request_stop()
        assert r.wait(20)
    assert r.fatal is None

    types = [e["type"] for e in hub.events if e["search_id"] == SID]
    assert types[:9] == ["status", "keyword_results", "status", "spec", "status", "status",
                         "plan", "status", "progress"]
    st = hub.statuses(SID)
    assert st[:5] == ["keyword", "drafting", "queued", "planning", "scoring"] and "done" in st
    # the search's own times travel with its status events (P7)
    by = {d["status"]: d for d in hub.of("status", SID)}
    assert "started" not in by["drafting"] and by["planning"]["started"] == by["done"]["started"]
    assert by["done"]["finished"] == local_search(SID)["finished"]
    done = hub.of("batch_done", SID)
    assert [d["batch_no"] for d in done] == [1, 2, 3]            # quick = first 3 batches
    assert hub.of("spec", SID)[0]["spec"]["label"].startswith("[fake]")
    assert [d["status"] for d in hub.of("digest_status", SID)] == ["queued", "fetching", "done"]
    put = hub.digests["test:0001"]
    assert set(put["digest"]) == set(fake.ASPECTS) and put["meta"]["level"] == "abstract"
    assert hub.of("rescored", SID)[0]["paper_id"] == "test:0001"

    # polls: stable runner id, version; the cursor never goes back and ends past cmd 2
    ids = {p["runner_id"] for p in hub.polls}
    assert len(ids) == 1 and ids.pop().startswith("runner-")
    assert {p["version"] for p in hub.polls} == {__version__}
    cursors = [p["after_cmd"] for p in hub.polls]
    assert cursors[0] == 0 and cursors == sorted(cursors) and r.cursor == 2
    # every events call names the runner; rseq (the outbox seq) only ever increases
    assert hub.event_bodies and all(b["runner_id"] == r.runner_id for b in hub.event_bodies)
    rseqs = [e["rseq"] for e in hub.events]
    assert all(isinstance(x, int) for x in rseqs) and rseqs == sorted(set(rseqs))
    assert hub.duplicates == 0
    # every request carried the bearer token; none of it leaked into the logs
    assert all(h.get("Authorization") == f"Bearer {TOKEN}" for _, _, h in hub.requests)
    assert not any(TOKEN in line for line in r.logs)
    s = local_search(SID)
    assert s["status"] == "done" and s["can_continue"]


def test_hub_outage_in_threads_loses_nothing(corpus, hub):
    hub.fail_events = 4                          # the events endpoint fails, then recovers
    hub.add_command("search.create", SID, query="speech recognition", mode="quick")
    r = make_runner(hub)
    r.startup()
    r.start()
    try:
        assert wait_for(lambda: "done" in hub.statuses(SID) and r.outbox_count() == 0), r.logs
    finally:
        r.request_stop()
        assert r.wait(20)
    assert any("hub unreachable" in x for x in r.logs)
    assert any("reachable again" in x for x in r.logs)
    assert len(hub.of("keyword_results", SID)) == 1                 # delivered exactly once
    assert [d["batch_no"] for d in hub.of("batch_done", SID)] == [1, 2, 3]


def test_transport_survives_a_transient_db_error(corpus, hub):
    """A "database is locked" in the transport (here: saving the command cursor) is
    retried with a backoff, like a hub outage; it never stops the runner."""
    hub.add_command("search.create", SID, query="scientific claim verification", mode="quick")
    r = make_runner(hub)
    r.startup()
    real = r.engine.kv_set
    fails = {"n": 1}

    def flaky(key, value):
        if key.startswith(R.KV_CURSOR) and fails["n"]:
            fails["n"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real(key, value)

    r.engine.kv_set = flaky
    r.start()
    try:
        assert wait_for(lambda: "done" in hub.statuses(SID) or r.wait(0)), r.logs
    finally:
        r.request_stop()
        assert r.wait(20)
    assert r.fatal is None and fails["n"] == 0 and r.cursor == 1
    assert any("local database error" in x and "database is locked" in x for x in r.logs)
    assert "done" in hub.statuses(SID)
    assert len(hub.of("keyword_results", SID)) == 1      # the re-delivered create was a no-op


# ------------------------------------------------------------------ outbox, cursor, restart
def test_outbox_survives_hub_outage_and_restart(corpus, hub):
    hub.add_command("search.create", SID, query="scientific claim verification", mode="quick")
    hub.fail_events = 10**6
    r = make_runner(hub)
    with pytest.raises(HubUnavailable):
        r.run_once()
    waiting = r.outbox_count()
    assert waiting >= 3 and hub.events == [] and hub.event_calls >= 1
    assert r.cursor == 1                         # the command itself was handled
    r.engine.close()

    hub.fail_events = 0                          # hub back; a new process on the same DB
    r2 = make_runner(hub)
    st = r2.run_once()
    assert st["events"] >= waiting and r2.outbox_count() == 0
    types = [e["type"] for e in hub.events]
    assert types[:3] == ["status", "keyword_results", "status"]
    assert hub.statuses(SID)[:2] == ["keyword", "drafting"]
    assert len(hub.of("keyword_results")) == 1
    r2.engine.close()


def test_cursor_persists_and_redelivered_commands_are_not_handled_twice(corpus, hub,
                                                                        monkeypatch):
    calls: list[int] = []
    real = Engine.handle_command

    def counting(self, cmd):
        calls.append(cmd["cmd_id"])
        return real(self, cmd)

    monkeypatch.setattr(Engine, "handle_command", counting)
    hub.redeliver = True                         # the hub re-sends everything (at-least-once)
    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    r = make_runner(hub)
    r.run_once()
    assert calls == [1] and r.cursor == 1
    rid = r.runner_id
    r.engine.close()

    hub.add_command("search.control", SID, action="pause")
    r2 = make_runner(hub)                        # restart
    r2.run_once()
    assert calls == [1, 2] and r2.cursor == 2
    assert hub.polls[-1]["after_cmd"] == 1 and hub.polls[-1]["runner_id"] == rid
    assert len(hub.of("keyword_results")) <= 1 and local_search(SID)["status"] == "paused"
    r2.engine.close()

    # the cursor belongs to one hub: another hub URL starts from 0
    other = R.Runner(HubClient("https://other.example", TOKEN), conn_factory=db.connect,
                     glm=fake.functions(), log=lambda m: None)
    assert other.cursor == 0 and other.runner_id == rid
    other.engine.close()


def test_cursor_resets_when_the_hub_was_reset(corpus, hub):
    hub.hub_id = None                            # an older hub: max_cmd_id is the only signal
    hub.poll_ms = 800                            # a normal answer waits 800 ms (> poll_ms_min)
    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    hub.add_command("search.control", SID, action="pause")
    r = make_runner(hub)
    r.run_once()
    assert r.cursor == 2 and hub.polls[-1]["after_cmd"] == 0
    assert "hub_id" not in hub.polls[-1]         # none stored: none sent

    # the hub loses its storage (a new Durable Object): its command ids start at 1 again
    hub.reset(None)
    sid2 = "hubSearch0000002"
    hub.add_command("search.create", sid2, query="speech recognition", mode="quick")
    assert r.poll_once() == R.CFG.live.poll_ms_min          # poll again at once
    assert r.cursor == 0
    warn = [x for x in r.logs if "looks reset" in x]
    assert warn == ["hub state looks reset (cursor 2 > max_cmd_id 1): resetting the command "
                    "cursor"]
    assert r.poll_once() == 800
    assert r.cursor == 1 and hub.polls[-1]["after_cmd"] == 0
    assert local_search(sid2) is not None                    # the new hub's command was handled
    r.poll_once()
    assert r.cursor == 1 and len([x for x in r.logs if "looks reset" in x]) == 1

    # a cursor at max_cmd_id is normal; a hub without max_cmd_id (older) is trusted as is
    hub.send_max_cmd_id = False
    r._set_cursor(99)
    r.poll_once()
    assert r.cursor == 99 and len([x for x in r.logs if "looks reset" in x]) == 1
    r.engine.close()


def test_poll_sends_the_stored_hub_id_so_the_hub_can_acknowledge(corpus, hub):
    """P2/P3: the first poll has no hub_id (none stored), so the hub acknowledges
    nothing; the runner stores the answer's hub_id (no reset) and sends it from then
    on, and only then does after_cmd raise the hub's ack floor."""
    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    r = make_runner(hub)
    assert r.poll_once() and r.cursor == 1 and local_search(SID) is not None
    assert "hub_id" not in hub.polls[-1] and hub.acked == 0
    assert r.engine.kv_get(f"{R.KV_HUB_ID}@{hub.url}") == hub.hub_id
    r.poll_once()
    assert hub.polls[-1]["hub_id"] == hub.hub_id and hub.acked == 1
    assert not [x for x in r.logs if "looks reset" in x]
    # an id the hub would refuse back (P2: 1..64 of A-Z a-z 0-9 -) is never stored or sent
    hub.hub_id = "x" * 65
    r.poll_once()
    assert hub.polls[-1]["hub_id"] == "hub-0000-aaaa"
    assert r.engine.kv_get(f"{R.KV_HUB_ID}@{hub.url}") == "hub-0000-aaaa"
    assert not [x for x in r.logs if "looks reset" in x]
    r.engine.close()


def test_hub_reset_delivers_every_new_command_exactly_once(corpus, hub, monkeypatch):
    """P4 against the real hub's ack floor (round-1 verifier's scenario): the saved
    cursor is 7 and the reset hub has already issued 9 commands. The poll that shows
    the new hub_id still carries the old one, so the hub acknowledges nothing; the
    answer's commands (8 and 9) are discarded, the old hub's searches are stopped, and
    the next poll (cursor 0, new hub_id) gets all 9, each handled exactly once."""
    handled: list[int] = []
    real = Engine.handle_command

    def counting(self, cmd):
        handled.append(cmd["cmd_id"])
        return real(self, cmd)

    monkeypatch.setattr(Engine, "handle_command", counting)
    hub.hub_id = "hub-A"
    hub.poll_ms = 800                            # a normal answer waits 800 ms (> poll_ms_min)
    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    for i in range(6):
        hub.add_command("search.control", SID, action="pause" if i % 2 == 0 else "resume")
    r = make_runner(hub)
    r.run_once()
    r.poll_once()
    assert r.cursor == 7 and hub.acked == 7 and handled == list(range(1, 8))

    hub.reset("hub-B")                           # the hub loses its storage while we are away
    new = [f"hubSearch00010{i:02d}" for i in range(9)]
    for sid in new:
        hub.add_command("search.create", sid, query="speech recognition", mode="quick")
    handled.clear()
    r2 = make_runner(hub)                        # a restart keeps the stored hub id
    assert r2.poll_once() == R.CFG.live.poll_ms_min          # poll again at once
    assert hub.polls[-1]["hub_id"] == "hub-A" and hub.polls[-1]["after_cmd"] == 7
    assert hub.acked == 0                        # another hub's id: nothing acknowledged
    assert handled == [] and all(local_search(sid) is None for sid in new)   # discarded
    assert r2.cursor == 0
    assert [x for x in r2.logs if "looks reset" in x] == [
        "hub state looks reset (its hub_id changed): resetting the command cursor"]
    old = local_search(SID)                      # nobody can see or control it any more
    assert old["status"] == "stopped" and "reset" in old["error"]

    assert r2.poll_once() == 800
    assert hub.polls[-1]["hub_id"] == "hub-B" and hub.polls[-1]["after_cmd"] == 0
    assert handled == list(range(1, 10)) and r2.cursor == 9
    assert all(local_search(sid)["status"] == "keyword" for sid in new)
    r2.poll_once()
    assert hub.acked == 9 and handled == list(range(1, 10))   # nothing twice
    assert len([x for x in r2.logs if "looks reset" in x]) == 1
    r.engine.close()
    r2.engine.close()


def test_a_reset_or_unknown_search_stops_only_that_hubs_searches(corpus, hub):
    """P6: two hubs (production and a `wrangler dev`) share one runner database. A
    reset of one hub (hub_id or max_cmd_id) and its ignored_ids stop only the
    unfinished searches that came from it; a search made before searches recorded
    their hub (hub NULL) is never stopped this way."""
    other = FakeHub()
    try:
        a1, a2, b1, legacy = ("hubSearchA000001", "hubSearchA000002", "hubSearchB000001",
                              "hubSearchL000001")
        hub.hub_id, other.hub_id = "hub-A", "hub-B"
        hub.add_command("search.create", a1, query="claim verification", mode="quick")
        hub.add_command("search.create", a2, query="claim verification", mode="full")
        other.add_command("search.create", b1, query="speech recognition", mode="quick")
        ra, rb = make_runner(hub), make_runner(other)
        ra.run_once()
        rb.run_once()
        old = Engine(db.connect, None, origin="hub")           # no hub recorded
        old.create_search("diffusion image generation", search_id=legacy)
        old.close()
        conn = db.connect()
        hubs = dict(conn.execute("SELECT id, hub FROM live_searches").fetchall())
        conn.close()
        assert hubs == {a1: hub.url, a2: hub.url, b1: other.url, legacy: None}

        def statuses() -> dict:
            return {sid: local_search(sid)["status"] for sid in (a1, a2, b1, legacy)}

        assert statuses() == {a1: "drafting", a2: "drafting", b1: "drafting",
                              legacy: "keyword"}
        # the outbox is shared: hub A gets events of B's and of the legacy search too,
        # and answers them as unknown; only A's own a1 is stopped
        hub.forget = {a1, b1, legacy}
        conn = db.connect()
        for sid in (a1, b1, legacy):
            store.outbox_add(conn, sid, "status", {"status": "drafting"}, "t")
        conn.commit()
        conn.close()
        ra.flush_events()
        assert statuses() == {a1: "stopped", a2: "drafting", b1: "drafting",
                              legacy: "keyword"}
        assert "no longer has" in local_search(a1)["error"]

        hub.reset("hub-A2")                      # hub A loses its storage: only a2 stops
        ra.poll_once()
        assert statuses() == {a1: "stopped", a2: "stopped", b1: "drafting",
                              legacy: "keyword"}
        assert any("stopped 1 search(es) of the old hub: " + a2 in x for x in ra.logs)

        other.reset(None)                        # hub B (an older hub): max_cmd_id 0 < cursor 1
        rb.poll_once()
        assert [x for x in rb.logs if "looks reset" in x] == [
            "hub state looks reset (cursor 1 > max_cmd_id 0): resetting the command cursor"]
        assert rb.engine.kv_get(f"{R.KV_HUB_ID}@{other.url}") is None   # the lost storage's
        assert statuses() == {a1: "stopped", a2: "stopped", b1: "stopped",
                              legacy: "keyword"}
        ra.engine.close()
        rb.engine.close()
    finally:
        other.close()


def test_a_search_the_hub_no_longer_has_is_stopped(corpus, hub):
    sid2 = "hubSearch0000002"
    hub.add_command("search.create", SID, query="scientific claim verification", mode="quick")
    hub.add_command("search.create", sid2, query="speech recognition", mode="quick")
    r = make_runner(hub)
    r.run_once()
    assert local_search(SID)["status"] == "drafting"
    # deleted on the hub, but its search.delete never reached this runner
    hub.forget = {SID, sid2}
    hub.send_ignored_ids = False                 # an older hub: only a count, nothing is done
    assert r.engine.run_one_glm_task() is True   # SID's spec
    r.flush_events()
    assert local_search(SID)["status"] == "queued"
    hub.send_ignored_ids = True
    assert r.engine.run_one_glm_task() is True   # sid2's spec: the hub ignores its events
    r.flush_events()
    s = local_search(sid2)
    assert s["status"] == "stopped" and "no longer has" in s["error"]
    assert any("stopped 1 search(es) the hub no longer has" in x for x in r.logs)
    assert hub.of("spec") == [] and r.outbox_count() == 0
    r.engine.close()


def test_ignored_ids_are_capped(corpus, hub, monkeypatch):
    """At most MAX_IGNORED_IDS search ids are taken from one events answer."""
    monkeypatch.setattr(R, "MAX_IGNORED_IDS", 2)
    sids = [f"hubSearch000020{i}" for i in range(3)]
    for sid in sids:
        hub.add_command("search.create", sid, query="claim verification", mode="quick")
    r = make_runner(hub)
    r.run_once()
    hub.forget = set(sids)                       # answered sorted: the first two are taken
    conn = db.connect()
    for sid in sids:
        store.outbox_add(conn, sid, "status", {"status": "drafting"}, "t")
    conn.commit()
    conn.close()
    r.flush_events()
    assert [local_search(sid)["status"] for sid in sids] == ["stopped", "stopped", "drafting"]
    r.engine.close()


# ------------------------------------------------------------------ lost searches (P9)
def _lost_events(hub: FakeHub) -> list[tuple[str, dict]]:
    with hub.lock:
        return [(e["search_id"], e["data"]) for e in hub.events
                if e["type"] == "status" and e["data"].get("lost") is True]


def _legacy_search(hub: FakeHub, sid: str, status: str = "scoring") -> None:
    """A search the hub made before it recorded create_cmd: never in open_ids."""
    with hub.lock:
        hub.searches[sid] = {"status": status, "create_cmd": None, "lost": False, "error": None}


def test_a_fresh_database_reports_the_hubs_old_unfinished_searches_lost(corpus, hub):
    """P9: the runner's database was lost (or replaced) after an earlier one handled and
    acknowledged commands 1..7. The hub never delivers those again, so the new runner
    would leave their searches "running" on the page for ever. Its first poll has no
    hub_id (open_ids []) and gets no command: the cursor moves up to max_cmd_id, so the
    next poll lists the old unfinished searches, and each gets exactly one lost event.
    Finished ones, one from before create_cmd and the runner's own search get none."""
    old = {"hubSearchOld00001": "scoring", "hubSearchOld00002": "review",
           "hubSearchOld00003": "paused", "hubSearchOld00004": "queued",
           "hubSearchOld00005": "done", "hubSearchOld00006": "stopped",
           "hubSearchOld00007": "failed"}
    for sid, st in old.items():
        hub.add_command("search.create", sid, query="claim verification", mode="quick")
        hub.searches[sid]["status"] = st
    hub.acked = 7                                 # handled by the lost database
    legacy = "hubSearchLegacy01"
    _legacy_search(hub, legacy)
    open_old = sorted(sid for sid, st in old.items() if st not in FINISHED)

    r = make_runner(hub)
    r.run_once()
    assert "hub_id" not in hub.polls[-1] and hub.polls[-1]["after_cmd"] == 0
    assert r.cursor == 7 and _lost_events(hub) == []      # nothing new: cursor = max_cmd_id
    hub.add_command("search.create", SID, query="speech recognition", mode="quick")
    r.poll_once()                                 # after_cmd 7: the old ones are listed
    assert hub.polls[-1]["after_cmd"] == 7 and hub.polls[-1]["hub_id"] == hub.hub_id
    assert r.cursor == 8 and local_search(SID) is not None
    r.poll_once()                                 # listed again (not delivered yet) + SID
    assert hub.polls[-1]["after_cmd"] == 8
    r.flush_events()
    lost = _lost_events(hub)
    assert sorted(sid for sid, _ in lost) == open_old              # exactly one each
    assert all(d == {"status": "failed", "error": LOST_TEXT, "lost": True} for _, d in lost)
    assert all(hub.searches[sid]["status"] == "failed" and hub.searches[sid]["lost"]
               for sid in open_old)
    assert hub.searches[legacy]["status"] == "scoring" and not hub.searches[legacy]["lost"]
    assert hub.searches[SID]["status"] not in FINISHED            # the runner's own search
    assert any(f"marked lost: {', '.join(open_old)}" in x for x in r.logs)
    r.poll_once()                                 # finished on the hub: no longer listed
    r.flush_events()
    assert len(_lost_events(hub)) == len(open_old)
    r.engine.close()

    r2 = make_runner(hub)                         # a restart reports nothing again
    r2.run_once()
    assert len(_lost_events(hub)) == len(open_old)
    r2.engine.close()


def test_cursor_moves_to_max_cmd_id_only_after_an_empty_answer(corpus, hub):
    """The cursor jumps to max_cmd_id only when an answer brings no command: after a
    full page (100 commands) the rest are still waiting, and skipping to max_cmd_id
    would lose them."""
    for i in range(149):
        hub.add_command("search.delete", f"hubSearchNone{i:04d}")   # silent no-ops
    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    r = make_runner(hub)
    r.startup()
    assert r.poll_once() == R.CFG.live.poll_ms_min    # a full page: poll again at once
    assert r.cursor == 100 and local_search(SID) is None
    r.poll_once()
    assert r.cursor == 150 and local_search(SID) is not None
    r.engine.close()


def test_once_polls_are_never_busy(corpus, hub):
    """`pm live serve --once` runs no glm worker, so its poll never says busy, even with
    glm work queued (a draft) from an earlier run."""
    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    r = make_runner(hub)
    r.run_once()                                  # keyword list; the draft is queued
    r.engine.close()
    r2 = make_runner(hub)                         # a second `--once` on the same database
    assert r2.engine.has_glm_work()
    r2.run_once()
    assert hub.polls[-1]["busy"] is False and local_search(SID)["status"] == "drafting"
    r2.engine.close()


def test_a_command_for_a_search_this_runner_does_not_have_reports_it_lost(corpus, hub):
    """P9: a control, start or spec edit naming a search the runner has no record of
    gets the lost event (else a Resume would be ignored silently); once per search per
    process. A delete of an unknown search stays a silent no-op."""
    gone = [f"hubSearchGone{i:04d}" for i in range(4)]
    for sid in gone:
        _legacy_search(hub, sid, "paused")
    r = make_runner(hub)
    r.run_once()
    hub.add_command("search.control", gone[0], action="resume")
    hub.add_command("search.start", gone[1], spec={"label": "x"})
    hub.add_command("search.spec", gone[2], spec={"label": "x"})
    hub.add_command("search.delete", gone[3])
    hub.add_command("search.control", gone[0], action="stop")    # the same search again
    r.poll_once()
    r.flush_events()
    assert r.cursor == 5
    assert [sid for sid, _ in _lost_events(hub)] == gone[:3]
    assert all(d == {"status": "failed", "error": LOST_TEXT, "lost": True}
               for _, d in _lost_events(hub))
    assert [hub.searches[sid]["status"] for sid in gone[:3]] == ["failed"] * 3
    with hub.lock:
        assert not [e for e in hub.events if e["search_id"] == gone[3]]
    # delivered; then the user pauses it on the page anyway (the hub allows pause, stop and
    # delete): open again, listed, and paused again here: no second lost event
    hub.searches[gone[0]].update(status="paused", create_cmd=1)
    hub.add_command("search.control", gone[0], action="pause")
    r.poll_once()
    r.poll_once()
    r.flush_events()
    assert r.outbox_count() == 0 and [sid for sid, _ in _lost_events(hub)] == gone[:3]
    r.engine.close()


def test_no_lost_event_from_an_answer_discarded_as_a_hub_reset(corpus, hub):
    """P9: open_ids of an answer the runner discards as a hub reset are not looked at
    (the cursor it was asked with belongs to the old hub)."""
    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    r = make_runner(hub)
    r.run_once()
    r.poll_once()
    assert r.cursor == 1 and hub.polls[-1]["hub_id"] == "hub-0000-aaaa"
    hub.reset("hub-0000-bbbb")
    other = "hubSearchOther001"
    _legacy_search(hub, other)
    hub.open_ids_override = [other]               # listed even though the hub_id differs
    assert r.poll_once() == R.CFG.live.poll_ms_min
    assert any("looks reset" in x for x in r.logs) and r.cursor == 0
    r.flush_events()
    assert _lost_events(hub) == [] and local_search(SID)["status"] == "stopped"
    hub.open_ids_override = None
    r.poll_once()                                 # cursor 0: nothing listed by the new hub
    r.flush_events()
    assert _lost_events(hub) == []
    r.engine.close()


def test_older_hubs_and_odd_open_ids(corpus, hub):
    """No open_ids (a hub from before P9): nothing happens. Ids that are not strings or
    not search ids are skipped; at most MAX_OPEN_IDS are taken from one answer."""
    r = make_runner(hub)
    r.run_once()
    hub.send_open_ids = False
    r.poll_once()
    hub.send_open_ids = True
    good = [f"hubSearchOdd{i:05d}" for i in range(R.MAX_OPEN_IDS + 1)]
    hub.open_ids_override = [None, 7, "", "bad id!", "x" * 65] + good
    r.poll_once()
    r.flush_events()
    lost = [sid for sid, _ in _lost_events(hub)]
    assert lost == good[:R.MAX_OPEN_IDS - 5]
    r.engine.close()


@pytest.mark.parametrize("path", ["open_ids", "command"])
def test_a_lost_event_rolled_back_by_a_locked_database_is_sent_later(corpus, hub, path):
    """A lost event whose write is rolled back (another process held the database's write
    lock past the busy timeout) is not counted as sent: once the lock is gone, the next
    poll (open_ids) or the command handled again sends it. Exactly one reaches the hub."""
    gone = "hubSearchGone0001"
    if path == "command":
        _legacy_search(hub, gone, "paused")      # never listed: only a command names it
    r = make_runner(hub)
    r.run_once()                                 # stores the hub_id: open_ids from now on
    if path == "open_ids":
        with hub.lock:
            hub.searches[gone] = {"status": "scoring", "create_cmd": 0, "lost": False,
                                  "error": None}
    else:
        hub.add_command("search.control", gone, action="resume")
    r.engine._conn().execute("PRAGMA busy_timeout = 50")
    locker = sqlite3.connect(db.CFG.db_path, isolation_level=None)
    locker.execute("BEGIN IMMEDIATE")            # another papermine process writing
    try:
        if path == "open_ids":
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                r.poll_once()                    # the transport backs off and polls again
        else:
            assert r.poll_once() == R.CFG.live.poll_ms_min and r.cursor == 0   # retried
    finally:
        locker.rollback()
        locker.close()
    assert r.outbox_count() == 0
    r.poll_once()
    r.poll_once()                                # listed again before delivery: no second
    r.flush_events()
    if path == "command":
        assert r.cursor == 1
        hub.add_command("search.control", gone, action="stop")   # once per process
        r.poll_once()
        r.flush_events()
    assert _lost_events(hub) == [(gone, {"status": "failed", "error": LOST_TEXT, "lost": True})]
    assert hub.searches[gone]["status"] == "failed" and hub.searches[gone]["lost"]
    r.engine.close()


def test_a_restart_sends_the_status_of_this_hubs_searches_in_review_or_paused(corpus, hub):
    """A runner with another database reported this hub's searches in review and paused
    lost; the runner with the real database starts again. It sends one status event for
    each (its status as it is, no lost), so the hub has them back. An active search gets
    its usual single restart status. Searches of another hub or with no recorded hub (made
    before the column existed) send nothing. Every restart sends them again; the hub's
    state stays the same."""
    review, paused, active = "hubSearchRevw0001", "hubSearchPaus0001", "hubSearchActv0001"
    hub.add_command("search.create", review, query="claim verification", mode="full")
    hub.add_command("search.create", paused, query="speech recognition", mode="quick")
    hub.add_command("search.create", active, query="graph neural networks", mode="quick")
    r = make_runner(hub)
    r.run_once()                                 # keyword lists: all three drafting
    assert r.engine.run_one_glm_task()           # the oldest draft first: review
    hub.add_command("search.control", paused, action="pause")
    r.poll_once()
    r.flush_events()
    r.engine.close()
    others = {"hubSearchOthr0001": ("https://other.example", "review"),
              "hubSearchOthr0002": ("https://other.example", "paused"),
              "hubSearchLegc0001": (None, "review"), "hubSearchLegc0002": (None, "paused")}
    for sid, (url, st) in others.items():
        eng = Engine(db.connect, None, origin="hub", hub=url)
        eng.create_search("claim verification", search_id=sid)
        conn = eng._conn()
        store.update_search(conn, sid, status=st)
        conn.commit()
        eng.close()
    assert {sid: local_search(sid)["status"] for sid in (review, paused, active)} == {
        review: "review", paused: "paused", active: "drafting"}
    with hub.lock:                               # what the other runner's lost events left
        for sid in (review, paused, active):
            hub.searches[sid].update(status="failed", lost=True, error=LOST_TEXT)

    for _ in range(2):                           # a restart, then another one
        before = {sid: len(hub.of("status", sid)) for sid in (review, paused, active, *others)}
        r2 = make_runner(hub)
        assert r2.startup() == [active]
        r2.flush_events()
        r2.engine.close()
        new = {sid: hub.of("status", sid)[n:] for sid, n in before.items()}
        assert new[review] == [{"status": "review", "message": "review and edit the spec, "
                                                               "then start the full screening"}]
        assert new[paused] == [{"status": "paused", "message": "paused"}]
        assert [d["status"] for d in new[active]] == ["drafting"]
        assert all(new[sid] == [] for sid in others)
        assert {sid: (s["status"], s["lost"], s["error"]) for sid, s in hub.searches.items()} \
            == {review: ("review", False, None), paused: ("paused", False, None),
                active: ("drafting", False, None)}


def test_events_carry_rseq_and_a_resent_chunk_is_stored_once(corpus, hub):
    r = make_runner(hub, events_per_call=3)
    conn = db.connect()
    store.ensure_tables(conn)
    seqs = [store.outbox_add(conn, None, "status", {"status": "queued", "message": f"m{i}"}, "t")
            for i in range(5)]
    conn.commit()
    conn.close()
    hub.lose_event_replies = 1                   # the hub stores the first chunk, the answer is lost
    with pytest.raises(HubUnavailable):
        r.flush_events()
    assert [e["data"]["message"] for e in hub.events] == ["m0", "m1", "m2"]
    assert r.outbox_count() == 5                 # not acked: the runner sends it again

    assert r.flush_events() == 5
    assert [e["data"]["message"] for e in hub.events] == ["m0", "m1", "m2", "m3", "m4"]
    assert hub.duplicates == 3 and r.outbox_count() == 0
    # the wire format: the call names the runner, each event its outbox seq
    assert [b["runner_id"] for b in hub.event_bodies] == [r.runner_id] * 3
    assert [[e["rseq"] for e in b["events"]] for b in hub.event_bodies] == \
        [seqs[:3], seqs[:3], seqs[3:]]
    assert hub.marks == {r.runner_id: seqs[-1]}

    # new events after an outbox that emptied keep counting up (AUTOINCREMENT), so the
    # hub's mark never swallows them
    conn = db.connect()
    later = store.outbox_add(conn, None, "status", {"status": "queued", "message": "m5"}, "t")
    conn.commit()
    conn.close()
    assert later > seqs[-1]
    assert r.flush_events() == 1 and hub.events[-1]["data"]["message"] == "m5"
    r.engine.close()


def test_invalid_event_is_dropped_and_chunks_respect_limits(corpus, hub):
    r = make_runner(hub, events_per_call=2)
    conn = db.connect()
    store.ensure_tables(conn)
    for i in range(5):
        type_ = "bogus" if i == 2 else "status"
        store.outbox_add(conn, None, type_, {"status": "queued", "message": f"m{i}"}, "t")
    conn.commit()
    conn.close()
    assert r.flush_events() == 4
    assert [e["data"]["message"] for e in hub.events] == ["m0", "m1", "m3", "m4"]
    assert r.outbox_count() == 0 and any("dropped" in x for x in r.logs)
    # 3 chunks of <= 2 events, plus the split of the chunk holding the bad event
    assert hub.event_calls == 5
    # dropping the bad event only skipped its rseq: the later ones were not duplicates
    assert [e["rseq"] for e in hub.events] == [1, 2, 4, 5] and hub.duplicates == 0

    r_bytes = make_runner(hub, events_bytes_per_call=10)        # one event per call
    conn = db.connect()
    for i in range(3):
        store.outbox_add(conn, None, "status", {"status": "queued"}, "t")
    conn.commit()
    conn.close()
    before = hub.event_calls
    assert r_bytes.flush_events() == 3 and hub.event_calls - before == 3
    r.engine.close()
    r_bytes.engine.close()


def test_digest_upload_waits_for_the_hub(corpus, hub):
    r = make_runner(hub)
    conn = db.connect()
    r._on_digest("test:0001", fake.digest(conn, "test:0001"))
    r._on_digest("test:0002", {"digest": "not an object"})       # never queued
    conn.close()
    hub.fail_digests = 1
    with pytest.raises(HubUnavailable):
        r.upload_digests()
    assert set(r.pending_uploads()) == {"test:0001"} and hub.digests == {}
    r.engine.close()
    r2 = make_runner(hub)                        # restart: the upload is still queued
    assert r2.upload_digests() == 1 and r2.pending_uploads() == {}
    assert hub.digests["test:0001"]["meta"] == {"model": "fake", "level": "abstract"}
    r2.engine.close()


def test_a_refused_digest_upload_is_reported_failed(corpus, hub):
    r = make_runner(hub)
    conn = db.connect()
    r._on_digest("test:0001", fake.digest(conn, "test:0001"))
    conn.close()
    hub.refuse_digests = 1
    assert r.upload_digests() == 0 and r.pending_uploads() == {} and hub.digests == {}
    r.flush_events()
    st, = hub.of("digest_status")                # else the hub shows "digesting" for ever
    assert st["paper_id"] == "test:0001" and st["status"] == "failed"
    assert st["reason"].startswith("the hub refused the digest upload: hub 413")
    r.engine.close()


def test_busy_flag_and_poll_interval_clamp(corpus, hub):
    r = make_runner(hub)
    r.engine._busy.set()                         # a glm unit is running
    r.poll_once()
    r.engine._busy.clear()
    r.poll_once()
    assert [p["busy"] for p in hub.polls] == [True, False]
    hub.poll_ms = 50
    assert r.poll_once() == 100                  # clamped up to [live].poll_ms_min
    assert r.clamp_poll_ms(10**9) == 1000 and r.clamp_poll_ms("x") == 1000
    assert r.clamp_poll_ms(None) == 1000 and r.clamp_poll_ms(500) == 500
    r.engine.close()


def test_busy_while_glm_work_is_queued_or_running(corpus, hub):
    """P10: polls say busy while a glm unit runs or glm work is queued (a draft, a
    digest, a pending batch), read from the local DB: also before the glm worker has
    started (the first poll after a restart) and between two units. Not for a search
    in review, paused or done, nor in `--once` (no glm worker runs)."""
    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    r = make_runner(hub)
    r.run_once()                                  # keyword list; the draft is queued
    assert local_search(SID)["status"] == "drafting" and hub.polls[-1]["busy"] is False
    r.engine.close()

    r2 = make_runner(hub)                         # `pm live serve` after a restart
    r2.startup()
    r2.first_poll()                               # before the glm worker starts
    assert hub.polls[-1]["busy"] is True
    eng = r2.engine
    assert eng.run_one_glm_task() is True         # the draft
    eng.run_keyword_jobs()                        # the plan
    assert local_search(SID)["status"] == "scoring"
    r2.poll_once()
    assert hub.polls[-1]["busy"] is True          # between two units
    hub.add_command("search.control", SID, action="pause")
    r2.poll_once()
    assert local_search(SID)["status"] == "paused"
    r2.poll_once()
    assert hub.polls[-1]["busy"] is False
    hub.add_command("search.control", SID, action="resume")
    r2.poll_once()
    while eng.run_one_glm_task():
        pass
    assert local_search(SID)["status"] == "done"
    r2.poll_once()
    assert hub.polls[-1]["busy"] is False
    hub.add_command("digest.request", SID, paper_ids=["test:0001"], search_id=SID)
    r2.poll_once()                                # handles the request: a digest is queued
    r2.poll_once()
    assert hub.polls[-1]["busy"] is True
    r2.request_stop()
    assert r2.busy is False                       # stopping: no new glm unit
    r2.engine.close()


def test_busy_holds_from_one_glm_unit_to_the_next_in_threads(corpus, hub, monkeypatch):
    """Sampled when each glm unit ends (the glm worker thread): busy while the search
    still has batches to read, not once it is done. The plan takes a moment, so the
    glm worker sleeps between the draft and the first batch."""
    real_plan = R.Engine._build_plan

    def slow_plan(self, sid, s):
        time.sleep(0.3)
        return real_plan(self, sid, s)

    monkeypatch.setattr(R.Engine, "_build_plan", slow_plan)
    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    r = make_runner(hub)
    samples: list[tuple[str, bool]] = []

    class Probe(threading.Event):
        def clear(self):
            super().clear()
            conn = db.connect()
            try:
                st = conn.execute("SELECT status FROM live_searches WHERE id = ?",
                                  (SID,)).fetchone()[0]
            finally:
                conn.close()
            samples.append((st, r.busy))

    r.engine._busy = Probe()
    r.startup()
    r.start()
    try:
        assert wait_for(lambda: "done" in hub.statuses(SID)), r.logs
    finally:
        r.request_stop()
        assert r.wait(20)
    batches = [(st, busy) for st, busy in samples if st in ("scoring", "done")]
    assert [st for st, _ in batches] == ["scoring", "scoring", "done"]
    assert [busy for _, busy in batches] == [True, True, False]


# ------------------------------------------------------------------ stop / abandon
def test_graceful_stop_keeps_the_search_resumable(corpus, hub):
    hub.add_command("search.create", SID, query="scientific claim verification", mode="quick")
    r = make_runner(hub, glm=fake.functions(delay=0.4))
    r.startup()
    r.start()
    try:
        assert wait_for(lambda: hub.of("batch_done", SID)), r.logs
    finally:
        r.request_stop()
    assert r.wait(20) and r.fatal is None and r.outbox_count() == 0
    assert local_search(SID)["status"] in ("scoring", "done")

    r2 = make_runner(hub)                        # restart continues where it stopped
    r2.startup()
    r2.start()
    try:
        assert wait_for(lambda: "done" in hub.statuses(SID)), r2.logs
    finally:
        r2.request_stop()
        assert r2.wait(20)
    nos = [d["batch_no"] for d in hub.of("batch_done", SID)]
    assert sorted(nos) == [1, 2, 3]              # nothing read twice, nothing lost


def test_stop_abandons_a_stuck_glm_call_after_the_grace_period(corpus, hub):
    release = threading.Event()
    started = threading.Event()

    def stuck_score(spec, items, *, titles_only, on_split=None):
        started.set()
        release.wait(30)
        raise RuntimeError("abandoned")

    hub.add_command("search.create", SID, query="claim verification", mode="quick")
    glm = {**fake.functions(), "score": stuck_score}
    r = make_runner(hub, glm=glm, grace_s=0.3)
    r.startup()
    r.start()
    try:
        assert started.wait(20)
        t0 = time.monotonic()
        r.request_stop()
        assert r.wait(10) and time.monotonic() - t0 < 5
        assert any("abandoning" in x for x in r.logs)
        s = local_search(SID)
        assert s["status"] == "scoring" and s["progress"]["done_batches"] == 0   # resumable
    finally:
        release.set()
        for t in r._threads:
            t.join(10)


def test_a_second_stop_exits_even_while_a_hub_request_hangs(corpus, monkeypatch):
    monkeypatch.setattr(R, "ABANDON_EXIT_S", 0.3)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    srv.settimeout(0.05)
    accepted: list[socket.socket] = []
    stop = threading.Event()

    def acceptor():                              # a hub that accepts and never answers
        while not stop.is_set():
            try:
                accepted.append(srv.accept()[0])
            except OSError:
                pass

    threading.Thread(target=acceptor, daemon=True).start()
    client = HubClient(f"http://127.0.0.1:{srv.getsockname()[1]}", TOKEN, timeout=1.0,
                       retries=10, backoff=0.0)           # one hung poll: ~10 s
    r = R.Runner(client, conn_factory=db.connect, glm=fake.functions(), log=lambda m: None,
                 idle_s=0.05, debounce_s=0.0)
    said: list[str] = []
    rc: list[int] = []
    t = threading.Thread(target=lambda: rc.append(R._run_threads(r, said.append)))
    t.start()
    try:
        # the first poll timed out; the transport is now inside its own hung poll
        assert wait_for(lambda: len(accepted) >= 2, 10)
        t0 = time.monotonic()
        r.request_stop()
        r.request_stop(abandon=True)             # the second Ctrl-C / SIGTERM
        t.join(5)
        assert not t.is_alive() and rc == [0] and time.monotonic() - t0 < 3
        assert any("without waiting for the hub request" in x for x in said)
    finally:
        stop.set()
        for c in accepted:
            c.close()
        srv.close()
        assert r.wait(20)                        # the hung request fails fast now
        for th in r._threads:
            th.join(5)


def test_a_first_stop_does_not_wait_for_the_retries_of_a_hung_request(corpus):
    """One signal while the transport is inside a hub request that hangs, with many
    retries left: the request makes no further attempt, so the stop waits at most
    for the attempt in flight (here 1 s, not 10 x 1 s)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    srv.settimeout(0.05)
    accepted: list[socket.socket] = []
    stop = threading.Event()

    def acceptor():                              # a hub that accepts and never answers
        while not stop.is_set():
            try:
                accepted.append(srv.accept()[0])
            except OSError:
                pass

    threading.Thread(target=acceptor, daemon=True).start()
    client = HubClient(f"http://127.0.0.1:{srv.getsockname()[1]}", TOKEN, timeout=1.0,
                       retries=10, backoff=0.0)
    r = R.Runner(client, conn_factory=db.connect, glm=fake.functions(), log=lambda m: None,
                 idle_s=0.05, debounce_s=0.0)
    said: list[str] = []
    rc: list[int] = []
    t = threading.Thread(target=lambda: rc.append(R._run_threads(r, said.append)))
    t.start()
    try:
        # the first poll (one attempt) timed out; the transport is now in its own poll
        assert wait_for(lambda: len(accepted) >= 2, 10)
        t0 = time.monotonic()
        r.request_stop()                         # one Ctrl-C / SIGTERM only
        t.join(6)
        assert not t.is_alive() and rc == [0] and time.monotonic() - t0 < 3
        assert r.wait(0) and said[-1] == "stopped"
        assert len(accepted) <= 3                # no new attempt after the stop
    finally:
        stop.set()
        t.join(20)
        for c in accepted:
            c.close()
        srv.close()
        for th in r._threads:
            th.join(5)


def test_the_grace_period_counts_from_the_stop_request(corpus):
    """A stop that arrives while the transport is in a slow hub request: the glm unit
    in flight gets grace_s from the stop request, not from when the request ends."""
    release = threading.Event()
    in_poll = threading.Event()

    class SlowClient:
        base_url = "http://127.0.0.1:9"

        def poll(self, *a, **kw):
            in_poll.set()
            release.wait(10)
            return {"commands": [], "poll_ms": 15000, "max_cmd_id": 0}

        def post_events(self, *a, **kw):
            return {"ok": True}

        def put_digest(self, *a, **kw):
            return {"ok": True}

    logs: list[str] = []
    r = R.Runner(SlowClient(), conn_factory=db.connect, glm=fake.functions(), log=logs.append,
                 grace_s=2.0)
    unit = threading.Event()
    r._glm_thread = threading.Thread(target=unit.wait, args=(20,), daemon=True)  # a long unit
    r._glm_thread.start()
    t = threading.Thread(target=r._transport_loop)
    t.start()
    try:
        assert in_poll.wait(5)
        t0 = time.monotonic()
        r.request_stop()
        time.sleep(2.5)                          # the request outlasts the grace period
        release.set()
        assert r.wait(5)
        assert time.monotonic() - t0 < 3.5       # not 2.5 s + another 2 s of grace
        assert any("abandoning the glm unit" in x for x in logs)
    finally:
        release.set()
        unit.set()
        t.join(10)
        r._glm_thread.join(5)


@pytest.mark.parametrize("slow", ["/live-runner/poll", "/live-runner/events"])
def test_every_hub_request_after_a_stop_gets_one_short_attempt(corpus, hub, monkeypatch,
                                                               slow):
    """A stop arrives while a hub request is slow but answers (the poll, or the first
    event chunk of a flush); the next request of the same transport step hangs. It
    gets one attempt of STOP_TIMEOUT_S (here 0.3 s), not the client's timeout (here
    5 s): the stop takes about 1 + 0.3 s, not 1 + 5 s."""
    monkeypatch.setattr(R, "STOP_TIMEOUT_S", 0.3)        # stands in for 10 s
    in_poll = slow == "/live-runner/poll"
    hub.delays = {"/live-runner/poll": [1.0] if in_poll else [],
                  "/live-runner/events": ([] if in_poll else [1.0]) + [60.0]}   # 60: hangs
    client = HubClient(hub.url, TOKEN, timeout=5.0, retries=3, backoff=0.0)
    r = R.Runner(client, conn_factory=db.connect, glm=fake.functions(), log=lambda m: None,
                 idle_s=0.05, debounce_s=0.0, events_per_call=1)
    conn = db.connect()
    store.ensure_tables(conn)
    for pid in ("p1", "p2"):                     # two outbox events: two chunks
        store.outbox_add(conn, None, "digest_status", {"paper_id": pid, "status": "queued"},
                         "t")
    conn.commit()
    conn.close()
    t = threading.Thread(target=r._transport_loop)
    t.start()
    try:
        assert wait_for(lambda: any(p == slow for _, p, _ in hub.requests), 5)
        t0 = time.monotonic()
        r.request_stop()
        assert r.wait(10)
        took = time.monotonic() - t0
        assert took < 3.0, f"the stop took {took:.1f} s"
        events = [p for _, p, _ in hub.requests if p == "/live-runner/events"]
        assert len(events) == (1 if in_poll else 2)      # the hung chunk: one attempt
        assert r.outbox_count() == (2 if in_poll else 1)  # kept for the next start
    finally:
        hub.close()
        t.join(10)


def test_a_stop_ends_the_clients_backoff_wait(hub):
    """The hub asks for a 10 s Retry-After between attempts: a stop ends the wait (the
    client's own sleep, in short slices) and no further attempt is made."""
    hub.fail_events = 5
    hub.retry_after = "10"
    c = HubClient(hub.url, TOKEN, retries=3, timeout=5)
    stop = threading.Event()
    c.should_stop = stop.is_set
    errors: list[Exception] = []

    def call():
        try:
            c.post_events([])
        except HubUnavailable as e:
            errors.append(e)

    t = threading.Thread(target=call, daemon=True)
    t.start()
    assert wait_for(lambda: hub.event_calls == 1, 5)
    time.sleep(0.3)                              # in the Retry-After wait now
    t0 = time.monotonic()
    stop.set()
    t.join(3)
    assert not t.is_alive() and time.monotonic() - t0 < 1.0
    assert len(errors) == 1 and "500" in str(errors[0]) and hub.event_calls == 1


def test_waiting_for_the_glm_unit_on_stop_does_not_spin(corpus):
    class StubClient:
        base_url = "http://127.0.0.1:9"

        def poll(self, *a, **kw):
            return {"commands": [], "poll_ms": 15000, "max_cmd_id": 0}

        def post_events(self, *a, **kw):
            return {"ok": True}

        def put_digest(self, *a, **kw):
            return {"ok": True}

    r = R.Runner(StubClient(), conn_factory=db.connect, glm=fake.functions(),
                 log=lambda m: None, grace_s=1.0)
    steps: list[int] = []
    real = r._transport_step
    r._transport_step = lambda **kw: (steps.append(1), real(**kw))
    r._glm_thread = threading.Thread(target=time.sleep, args=(1.5,))   # outlives the grace
    r._glm_thread.start()
    r._next_poll = time.monotonic() + 0.1        # no poll is due while stopping
    t = threading.Thread(target=r._transport_loop)
    t.start()
    time.sleep(0.05)
    r.request_stop()
    t.join(10)
    r._glm_thread.join(5)
    assert not t.is_alive() and r.wait(0)
    assert len(steps) < 20, f"{len(steps)} transport steps in a 1 s grace"


# ------------------------------------------------------------------ CLI: serve
def test_serve_once_dry_llm_via_cli(corpus, hub, pm_env, capsys):
    pm_env.set(PM_LIVE_HUB=hub.url, PM_LIVE_TOKEN=TOKEN)
    hub.add_command("search.create", SID, query="scientific claim verification", mode="quick")
    assert cli.main(["live", "serve", "--once", "--dry-llm"]) == 0
    err = capsys.readouterr().err
    assert "FAKE" in err and "MEANINGLESS" in err and TOKEN not in err
    assert hub.polls[0]["version"] == f"{__version__}+dry-llm"
    assert hub.statuses(SID)[:2] == ["keyword", "drafting"]     # fast work done, no glm yet
    assert not hub.of("spec")


def test_serve_auth_errors_have_clear_messages(corpus, hub, pm_env, capsys):
    pm_env.set(PM_LIVE_HUB=hub.url, PM_LIVE_TOKEN="wrong-token-0123456789")
    assert cli.main(["live", "serve", "--once"]) == 1
    err = capsys.readouterr().err
    assert "runner token rejected" in err and "wrangler secret put RUNNER_TOKEN" in err
    assert "wrong-token-0123456789" not in err

    hub.secret_set = False
    pm_env.set(PM_LIVE_TOKEN=TOKEN)
    assert cli.main(["live", "serve", "--once"]) == 1
    assert "hub has no RUNNER_TOKEN" in capsys.readouterr().err
    # the long-running mode fails fast on the first poll too
    assert cli.main(["live", "serve"]) == 1
    assert "hub has no RUNNER_TOKEN" in capsys.readouterr().err


def test_serve_needs_hub_and_token(pm_env, capsys):
    assert cli.main(["live", "serve", "--once"]) == 2
    assert "No hub URL" in capsys.readouterr().err
    pm_env.set(PM_LIVE_HUB="https://hub.example")
    assert cli.main(["live", "serve", "--once"]) == 2
    assert "No runner token" in capsys.readouterr().err
    pm_env.set(PM_LIVE_TOKEN=TOKEN)
    assert cli.main(["live", "serve", "--once", "--hub", "http://hub.example"]) == 2
    assert "plain http" in capsys.readouterr().err


def test_only_one_runner_per_storage_root(corpus, hub, pm_env, capsys):
    pm_env.set(PM_LIVE_HUB=hub.url, PM_LIVE_TOKEN=TOKEN)
    with R._SingleRunner(R.lock_path()):
        assert cli.main(["live", "serve", "--once"]) == 1
    assert "already running" in capsys.readouterr().err
    assert cli.main(["live", "serve", "--once"]) == 0             # lock released


# ------------------------------------------------------------------ hub client
def test_hub_url_rules_and_token_hygiene():
    assert hub_base("https://x.workers.dev/") == "https://x.workers.dev"
    assert hub_base("http://localhost:8787") == "http://localhost:8787"
    assert hub_base("http://127.0.0.1:8787") == "http://127.0.0.1:8787"
    for bad in ("", "ftp://x", "http://x.workers.dev", "https://x.dev/?a=1",
                "https://user:pw@x.dev", "https://x.dev/dashboard"):
        with pytest.raises(HubConfigError):
            hub_base(bad)
    with pytest.raises(HubConfigError):
        HubClient("https://x.dev", "  ")
    c = HubClient("https://x.dev", TOKEN)
    assert TOKEN not in repr(c) and "token=***" in repr(c)
    assert c._scrub(f"echo {TOKEN} back") == "echo *** back"


def test_redirects_are_not_followed(hub):
    elsewhere = FakeHub()
    try:
        hub.redirect_to = elsewhere.url
        c = HubClient(hub.url, TOKEN, retries=1, backoff=0.0, timeout=5)
        with pytest.raises(HubProtocolError) as ei:
            c.poll("r", "v", False, 0)
        assert "redirected" in str(ei.value) and "Access" in str(ei.value)
        assert elsewhere.requests == []          # the token never went to another host
    finally:
        elsewhere.close()


def test_client_retries_transient_errors_then_raises(hub):
    hub.fail_events = 2
    sleeps: list[float] = []
    c = HubClient(hub.url, TOKEN, retries=3, backoff=0.5, sleep=sleeps.append)
    assert c.post_events([{"search_id": None, "type": "status",
                           "data": {"status": "queued"}}])["ok"] is True
    assert hub.event_calls == 3 and len(sleeps) == 2 and sleeps[1] > sleeps[0] > 0
    hub.fail_events = 5
    with pytest.raises(HubUnavailable) as ei:
        HubClient(hub.url, TOKEN, retries=2, sleep=lambda s: None).post_events([])
    assert "500" in str(ei.value)
    with pytest.raises(HubAuthError):
        HubClient(hub.url, "x" * 20, retries=3, sleep=lambda s: None).poll("r", "v", False, 0)
    closed = hub.url                              # nothing listens there once it is closed
    hub.close()
    with pytest.raises(HubUnavailable) as ei:
        HubClient(closed, TOKEN, retries=2, sleep=lambda s: None).poll("r", "v", False, 0)
    assert "Connection refused" in str(ei.value) or "URLError" in str(ei.value)


# ------------------------------------------------------------------ pm live token
CONFIG = """\
# my papermine config
[ollama]
api_key = "sk-very-secret-value"   # keep me

[live]
hub_url = "https://hub.example"
# Bearer token for /live-runner/*
runner_token = "old-token-value"
think = "max"

[storage]
root = "/data/papermine"
"""


@pytest.fixture
def token_paths(tmp_path, monkeypatch):
    cfg = tmp_path / "config.local.toml"
    dev = tmp_path / "dashboard" / ".dev.vars"
    dev.parent.mkdir()
    gi = tmp_path / "dashboard" / ".gitignore"
    gi.write_text("node_modules\n.dev.vars\n")
    monkeypatch.setattr(live_cmd, "CONFIG_LOCAL", cfg)
    monkeypatch.setattr(live_cmd, "DEV_VARS", dev)
    monkeypatch.setattr(live_cmd, "DEV_GITIGNORE", gi)
    return cfg, dev, gi


def test_token_replaces_only_the_runner_token_line(token_paths, capsys):
    cfg, dev, _ = token_paths
    cfg.write_text(CONFIG)
    os.chmod(cfg, 0o644)
    assert cli.main(["live", "token"]) == 0
    out = capsys.readouterr()
    new = cfg.read_text()
    tok = tomllib.loads(new)["live"]["runner_token"]
    assert len(tok) >= 40 and tok != "old-token-value"
    old_lines, new_lines = CONFIG.splitlines(), new.splitlines()
    assert len(old_lines) == len(new_lines)
    assert [(a, b) for a, b in zip(old_lines, new_lines) if a != b] == \
        [('runner_token = "old-token-value"', f'runner_token = "{tok}"')]
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    assert tok not in out.out + out.err and f"...{tok[-4:]}" in out.out
    assert "sk-very-secret-value" not in out.out + out.err
    assert "wrangler secret put RUNNER_TOKEN" in out.out
    assert not dev.exists()


def test_token_adds_the_live_section_and_show_prints_only_the_token(token_paths, capsys):
    cfg, _, _ = token_paths
    cfg.write_text('[ollama]\napi_key = "k"')                     # no newline at the end
    assert cli.main(["live", "token", "--show"]) == 0
    out = capsys.readouterr()
    data = tomllib.loads(cfg.read_text())
    tok = data["live"]["runner_token"]
    assert data["ollama"] == {"api_key": "k"}
    assert out.out == tok + "\n" and "..." + tok[-4:] in out.err
    assert cfg.read_text().startswith('[ollama]\napi_key = "k"\n\n[live]\n')

    cfg.write_text('[live]\nhub_url = "h"\n\n[x]\ny = 1\n')       # section without the key
    assert cli.main(["live", "token"]) == 0
    capsys.readouterr()
    text = cfg.read_text()
    tok = tomllib.loads(text)["live"]["runner_token"]
    assert text == f'[live]\nhub_url = "h"\nrunner_token = "{tok}"\n\n[x]\ny = 1\n'


def test_token_dev_vars_and_refusals(token_paths, capsys):
    cfg, dev, gi = token_paths
    cfg.write_text(CONFIG)
    dev.write_text("OTHER=1\nRUNNER_TOKEN=old\nRUNNER_TOKEN=older\n")
    assert cli.main(["live", "token", "--dev-vars"]) == 0
    capsys.readouterr()
    tok = tomllib.loads(cfg.read_text())["live"]["runner_token"]
    assert dev.read_text() == f"OTHER=1\nRUNNER_TOKEN={tok}\nLIVE_DEV_EMAIL=dev@localhost\n"
    assert stat.S_IMODE(dev.stat().st_mode) == 0o600
    gi.write_text("node_modules\n")
    assert cli.main(["live", "token", "--dev-vars"]) == 0
    assert "does not list .dev.vars" in capsys.readouterr().err

    before = cfg.read_text()
    cfg.write_text("[live\nbroken")                                # invalid TOML: untouched
    assert cli.main(["live", "token"]) == 1
    assert "not valid TOML" in capsys.readouterr().err and cfg.read_text() == "[live\nbroken"
    cfg.unlink()                                                  # missing file: not created
    assert cli.main(["live", "token"]) == 1
    assert "not found" in capsys.readouterr().err and not cfg.exists()
    assert before


# ------------------------------------------------------------------ pm live digest
def test_live_digest_is_pm_digest(monkeypatch, capsys):
    seen = {}

    def fake_digest_ids(ids, *, fetch_pdf=True, force=False, log=None):
        seen.update(ids=list(ids), fetch_pdf=fetch_pdf, force=force)
        return {"failed": 0}

    monkeypatch.setattr("papermine.pipeline.digest.digest_ids", fake_digest_ids)
    assert cli.main(["live", "digest", "acl:1", "colm:2026/abc", "--no-fetch", "--force"]) == 0
    assert seen == {"ids": ["acl:1", "colm:2026/abc"], "fetch_pdf": False, "force": True}
