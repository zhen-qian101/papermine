"""Live search engine: resumable search state machines, the digest queue and the
single-slot glm scheduler (docs/live-search.md §3, §5, §6).

Who calls what
--------------
The engine has no threads and no network. A host drives it:

* ``pm live search`` (``commands/live.py``): one thread, a loop of
  :meth:`Engine.run_keyword_jobs` + :meth:`Engine.run_one_glm_task`;
* ``pm live serve`` (``live/runner.py``): a transport thread calls
  :meth:`Engine.handle_command` for each hub command and flushes the outbox
  (:meth:`Engine.outbox_pending` / :meth:`Engine.outbox_ack`), a fast worker
  loops on :meth:`Engine.run_keyword_jobs`, and exactly ONE glm worker loops on
  :meth:`Engine.run_one_glm_task` (the cross-process slot lock in
  ``llm/ollama.py`` keeps ``max_concurrency = 1`` across all papermine processes).
  Workers sleep on :attr:`Engine.fast_wake` / :attr:`Engine.glm_wake` (set on
  every state change) with a timeout.

Methods are thread-safe: each thread gets its own sqlite connection from
``conn_factory`` and state transitions are serialised by one lock that is
never held across a glm call. All state lives in the local DB
(``live/store.py``), so :meth:`Engine.resume` after a restart continues every
unfinished search at its first unfinished batch; nothing is read twice. A plan
or digest whose last write failed (e.g. a locked DB) is not left half-done: the
next :meth:`Engine.run_keyword_jobs` / :meth:`Engine.run_one_glm_task` queues it
again.

Search life cycle (Status of docs §6)
-------------------------------------
``search.create`` → ``keyword`` (instant BM25 list, no glm) → ``drafting`` (glm
writes the spec) → quick: ``queued`` at once / full: ``review`` until
``search.start`` → ``planning`` (reading order + plan, no glm) → ``scoring``
(one batch per glm unit) → ``done``. A quick search is done after its first
``quick_batches`` batches with ``can_continue`` = true; ``continue_full``
switches it to a full screening of the remaining batches of the same plan.
``pause``/``resume``/``stop`` act between glm units; a running unit finishes
and its result is kept. A failed batch stays pending and is retried after
the others; 5 consecutive failures (3 for a spec draft) → ``failed`` with the
error (``resume`` retries).

A hub search this engine has no record of (its database was lost or replaced) is
reported once with a ``status`` event ``failed`` + ``lost: true`` (:data:`LOST_TEXT`)
when a control, start or spec edit names it, or when the runner's poll lists it as
unfinished (:meth:`Engine.report_lost`); a delete of it is a silent no-op. When the
runner starts, :meth:`Engine.resume` sends the status of every active search and of
this hub's searches in review or paused, so a search that a runner with another
database reported lost is given back.

glm priority (one unit per :meth:`run_one_glm_task` call, FIFO within a level):
1. spec drafts; 2. digests and their re-scores; 3. quick-search batches;
4. full-screening batches. The next unit is chosen from the DB state on every
call, so controls and new higher-priority work are always re-checked.

Events (docs §6) go to ``sink(event)`` after the state change is committed;
with ``outbox=True`` they are first stored in ``live_outbox`` in the same
transaction (``event["seq"]`` = outbox seq) so the hub transport can deliver
them after network errors and restarts. Event dict:
``{"seq": int | None, "search_id": str | None, "type": str, "data": dict, "ts": str}``.

Injectable glm functions (defaults call glm through ``papermine.llm.ollama``;
``live/fake.py`` provides deterministic stand-ins):

* ``draft(query) -> (spec, meta)``                      (spec.draft_spec)
* ``score(spec, items, *, titles_only, on_split=None) -> ({i: {score, variants, why}}, meta)``
                                                        (score.score_batch)
* ``digest(conn, paper_id) -> {level, text, digest, meta}``
                                                        (pipeline.digest.digest_paper)
* ``rescore(spec, items) -> ({i: {score, variants, why}}, meta)``
                                                        (score.score_digests; may
  leave an index out when glm gives no usable score: those papers get one more
  call of their own, then a ``rescored`` event with ``score`` None)
"""

from __future__ import annotations

import hashlib
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterable, Iterator, Optional

from ..llm.ollama import SlotWaitCancelled, slot_wait_hook

from ..config import CFG
from . import order, plan, store
from .spec import normalize_spec, spec_hash

EventSink = Callable[[dict], None]

MODES = ("quick", "full")
ACTIVE = ("keyword", "drafting", "queued", "planning", "scoring")
FINISHED = ("done", "stopped", "failed")
# unfinished but waiting for the user: the message of their status event
WAITING_MESSAGE = {"review": "review and edit the spec, then start the full screening",
                   "paused": "paused"}
MAX_BATCH_FAILURES = 5
MAX_DRAFT_FAILURES = 3
MAX_DIGEST_IDS = 50
MAX_HUB_SEARCHES = 50          # the hub keeps 50 searches (docs §6); so does the runner
RATE_WINDOW_S = 600.0          # ETA uses batches finished in the last 10 min
SLOT_EVENT_AFTER_S = 2.0       # first waiting_slot event after this wait
SLOT_EVENT_EVERY_S = 15.0
QUERY_MAX = 500
NO_DIGEST_SCORE = "glm gave no usable score from the digest"
# docs §4.2 "Searches this runner has no record of": the error of the lost event
LOST_TEXT = ("The runner on your computer has no record of this search (its database was "
             "reset or replaced). Results so far are kept; start a new search to read the rest.")
_AUTO = object()


def new_search_id() -> str:
    return uuid.uuid4().hex[:12]


def seed_for(search_id: str) -> int:
    """Plan seed derived from the search id (reproducible, fits SQLite INTEGER)."""
    return int(hashlib.sha256(search_id.encode("utf-8")).hexdigest()[:8], 16) & 0x7FFFFFFF


def _reason(e: BaseException) -> str:
    return f"{type(e).__name__}: {' '.join(str(e).split())}"[:300]


def _times(s: dict, data: dict) -> dict:
    """A status event's ``data`` plus the search's own ``started`` / ``finished``
    (ISO 8601 UTC) when it has them, so the hub need not use the time the event
    arrives (an outbox backlog after an outage arrives all at once)."""
    for k in ("started", "finished"):
        if s.get(k):
            data[k] = s[k]
    return data


def _is_lost(ev: dict) -> bool:
    """A lost event (see :meth:`Engine._lost`)."""
    return ev["type"] == "status" and bool(ev["search_id"]) and ev["data"].get("lost") is True


def _stderr(msg: str) -> None:
    print(f"papermine live: {msg}", file=sys.stderr)


# ------------------------------------------------------------------ default glm functions
def _default_draft(query: str) -> tuple[dict, dict]:
    from .spec import draft_spec
    return draft_spec(query)


def _default_score(spec: dict, items: list[dict], *, titles_only: bool,
                   on_split: Optional[Callable[[int, str], None]] = None):
    from .score import score_batch
    return score_batch(spec, items, titles_only=titles_only, on_split=on_split)


def _default_rescore(spec: dict, items: list[dict]):
    from .score import score_digests
    return score_digests(spec, items)


def _default_digest(conn: sqlite3.Connection, paper_id: str) -> dict:
    """Digest one paper with ``papermine.pipeline.digest`` (PDF fetched when
    missing; abstract-only fallback is that module's job).

    Returns ``{level, text, digest, meta}``; raises on failure. The module is
    imported lazily: it is optional for searches that never request digests.
    """
    from ..pipeline import digest as dmod

    res = dmod.digest_paper(conn, paper_id, fetch_pdf=True)
    if res is None:
        raise RuntimeError("no digest produced")
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], dict):
        res = {**(res[0] if isinstance(res[0], dict) else {"digest": res[0]}), "meta": res[1]}
    if isinstance(res, dict) and (res.get("ok") is False or res.get("status") == "failed"):
        raise RuntimeError(str(res.get("error") or res.get("reason") or "digest failed"))
    meta = res.get("meta") if isinstance(res, dict) and isinstance(res.get("meta"), dict) else {}
    level = (res.get("level") if isinstance(res, dict) else None) or meta.get("level")
    try:
        text = dmod.digest_text_for_scoring(res)
    except (TypeError, KeyError, AttributeError, ValueError):
        if not (isinstance(res, dict) and "digest" in res):
            raise
        text = dmod.digest_text_for_scoring(res["digest"])
    return {"level": level if level in ("fulltext", "abstract") else None, "text": str(text or ""),
            "digest": res.get("digest", res) if isinstance(res, dict) else res, "meta": meta}


def slot_free() -> bool:
    """Non-blocking probe: is a shared Ollama cloud slot free right now?

    Mirrors the lock files of ``llm/ollama._CloudSlot`` (same directory and
    names). Used only to tell the user that another papermine process holds the
    slot (``waiting_slot``); the real call still takes the lock itself.
    """
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX
        return True
    from ..llm import ollama

    slot = ollama._CloudSlot(CFG.ollama.max_concurrency)
    try:
        slot.dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return True                     # the real call reports the error
    for i in range(slot.n):
        try:
            fh = open(slot.dir / f"cloud_{slot.tag}_slot{i}.lock", "w")
        except OSError:
            return True
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh, fcntl.LOCK_UN)
            return True
        except OSError:
            continue
        finally:
            fh.close()
    return False


# ------------------------------------------------------------------ engine
class Engine:
    """Live-search state machines over the local DB. See the module docstring.

    ``conn_factory``: opens a connection to the papermine DB (default
    ``store.db.connect``); called once per thread. ``sink``: receives every
    event after commit (exceptions are logged, never raised). ``origin``:
    the searches this engine owns ('hub' for the runner, 'local' for the CLI).
    ``scope``: if given, only these search ids are scheduled (fast jobs, glm
    units, resume), so two ``pm live search`` processes never run each other's
    batches; digests without a search are then left alone.
    ``quick_batches``: override of ``CFG.live.quick_batches`` for new searches.
    ``keep_searches``: finished searches of this origin beyond the newest N are
    deleted when a search is created (default 50 for 'hub', unlimited otherwise).
    ``hub``: the hub origin URL (runner) recorded on the searches this engine
    creates; :meth:`stop_orphans` stops only that hub's searches.
    ``slot_probe``: callable -> bool (slot free?) or None; by default the real
    probe is used only when no glm function was injected. ``on_digest(paper_id,
    result, conn)`` is called for each successful digest inside the transaction
    that marks its job done (the runner queues the upload there with ``conn``, so
    a crash cannot separate the two; it must not commit). A ``sqlite3.Error`` from
    it rolls the job back (it is run again); any other error is only logged.
    """

    def __init__(self, conn_factory: Optional[Callable[[], sqlite3.Connection]] = None,
                 sink: Optional[EventSink] = None, *,
                 draft: Optional[Callable[..., Any]] = None,
                 score: Optional[Callable[..., Any]] = None,
                 digest: Optional[Callable[..., Any]] = None,
                 rescore: Optional[Callable[..., Any]] = None,
                 origin: str = "hub", outbox: bool = False, hub: Optional[str] = None,
                 quick_batches: Optional[int] = None,
                 scope: Optional[Iterable[str]] = None,
                 keep_searches: Any = _AUTO,
                 slot_probe: Any = _AUTO,
                 on_digest: Optional[Callable[[str, dict, sqlite3.Connection], None]] = None,
                 log: Optional[Callable[[str], None]] = None,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep):
        if conn_factory is None:
            from ..store import db
            conn_factory = db.connect
        self._factory = conn_factory
        self._sink = sink
        injected = any(f is not None for f in (draft, score, digest, rescore))
        self._draft = draft or _default_draft
        self._score = score or _default_score
        self._digest = digest or _default_digest
        self._rescore = rescore or _default_rescore
        # Waiting for the shared glm slot happens inside the (first-come, first-served)
        # slot lock itself: the unit runs under ``slot_wait_hook`` (see _slot_hook), which
        # reports ``waiting_slot`` and gives up when the unit is no longer wanted. An
        # explicit ``slot_probe`` (tests) adds the old pre-check that skips the unit.
        del injected
        self._slot_probe = None if slot_probe is _AUTO else slot_probe
        #: set by the runner (its stop flag): a unit still waiting for the slot gives up
        self.should_stop: Callable[[], bool] = lambda: False
        self.origin = origin
        self.outbox = outbox
        self.hub = hub
        self.quick_batches = quick_batches
        self.scope: Optional[set[str]] = set(scope) if scope is not None else None
        self.keep_searches: Optional[int] = (
            (MAX_HUB_SEARCHES if origin == "hub" else None) if keep_searches is _AUTO
            else keep_searches)
        self.on_digest = on_digest
        self._log = log or _stderr
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.RLock()
        self._local = threading.local()
        self._busy = threading.Event()
        self.fast_wake = threading.Event()
        self.glm_wake = threading.Event()
        self._wait_since: Optional[float] = None
        self._wait_emitted: Optional[float] = None
        # Work this engine is doing right now. A search in 'planning' or a digest job
        # in 'running' that is not listed here was left so by an error in its last
        # write (e.g. a locked DB): it is queued again (see _requeue_stale_*).
        self._planning_now: set[str] = set()
        self._digesting_now: set[int] = set()
        # hub searches reported lost by this process (at most one lost event per id),
        # added when the event's transaction commits (_tx)
        self._lost_sent: set[str] = set()

    # -------------------------------------------------------------- plumbing
    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._factory()
            conn.row_factory = sqlite3.Row
            store.ensure_tables(conn)
            self._local.conn = conn
        return conn

    def close(self) -> None:
        """Close the calling thread's connection (other threads close their own)."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    @property
    def busy(self) -> bool:
        """True while a glm unit is running."""
        return self._busy.is_set()

    @contextmanager
    def _tx(self) -> Iterator[tuple[sqlite3.Connection, list[dict]]]:
        """Locked write transaction; events queued in it are delivered after commit."""
        events: list[dict] = []
        with self._lock:
            conn = self._conn()
            try:
                yield conn, events
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            # a lost event counts as sent only once committed: one rolled back with its
            # transaction (e.g. a locked DB) is sent by a later poll or command
            self._lost_sent.update(e["search_id"] for e in events if _is_lost(e))
        if events:
            self.fast_wake.set()
            self.glm_wake.set()
        for ev in events:
            self._deliver(ev)

    def _emit(self, conn: sqlite3.Connection, events: list[dict], search_id: Optional[str],
              type_: str, data: dict) -> None:
        ts = store.now_iso(self._clock())
        seq = store.outbox_add(conn, search_id, type_, data, ts) if self.outbox else None
        events.append({"seq": seq, "search_id": search_id, "type": type_, "data": data, "ts": ts})

    def _deliver(self, ev: dict) -> None:
        if self._sink is None:
            return
        try:
            self._sink(ev)
        except Exception as e:  # noqa: BLE001 - a broken sink must not stop the engine
            self._log(f"event sink failed on {ev.get('type')}: {_reason(e)}")

    def _status(self, conn, events, s: dict, status: str, *, message: Optional[str] = None,
                error: Optional[str] = None, **fields) -> None:
        """Set a search's status (+ other columns) and emit the ``status`` event."""
        now = self._clock()
        if status in FINISHED:
            fields.setdefault("finished", store.now_iso(now))
        if error is not None or status != "failed":
            fields.setdefault("error", error)
        store.update_search(conn, s["id"], status=status, ts=now, **fields)
        s.update(status=status, **fields)
        data: dict[str, Any] = {"status": status}
        if message:
            data["message"] = message
        if error:
            data["error"] = error
        self._emit(conn, events, s["id"], "status", _times(s, data))

    def _searches(self, conn, statuses: Iterable[str]) -> list[dict]:
        """This engine's searches in ``statuses`` (oldest first), limited to ``scope``."""
        rows = store.list_searches(conn, origin=self.origin, statuses=statuses, oldest_first=True)
        return [s for s in rows if self.scope is None or s["id"] in self.scope]

    def _own(self, conn, sid: Optional[str]) -> Optional[dict]:
        """The search if it exists and belongs to this engine's origin."""
        if not sid:
            return None
        s = store.get_search(conn, sid)
        return s if s is not None and s["origin"] == self.origin else None

    # -------------------------------------------------------------- commands
    def handle_command(self, cmd: dict) -> bool:
        """Apply one hub command (docs §4.2). Idempotent: a repeated command is a
        no-op. Returns False only for an unknown ``kind`` (the caller should still
        advance its cursor). Invalid payloads are reported as ``status`` events
        with an ``error`` and never raise."""
        kind = cmd.get("kind")
        sid = cmd.get("search_id")
        payload = cmd.get("payload") or {}
        handlers = {
            "search.create": self._cmd_create,
            "search.start": self._cmd_start,
            "search.spec": self._cmd_spec,
            "search.control": self._cmd_control,
            "search.delete": self._cmd_delete,
            "digest.request": self._cmd_digest,
        }
        fn = handlers.get(str(kind))
        if fn is None:
            self._log(f"ignoring unknown command kind {kind!r}")
            return False
        fn(sid, payload if isinstance(payload, dict) else {})
        return True

    def create_search(self, query: str, mode: str = "quick", *,
                      search_id: Optional[str] = None) -> str:
        """Create a search (the CLI's ``search.create``); returns its id."""
        sid = search_id or new_search_id()
        self._cmd_create(sid, {"query": query, "mode": mode})
        return sid

    def _cmd_create(self, sid: Optional[str], p: dict) -> None:
        query = " ".join(str(p.get("query") or "").split())[:QUERY_MAX]
        mode = p.get("mode") if p.get("mode") in MODES else "quick"
        sid = sid or new_search_id()
        with self._tx() as (conn, ev):
            if store.get_search(conn, sid) is not None:
                return                                  # repeated delivery
            quick = (self.quick_batches or CFG.live.quick_batches) if mode == "quick" else None
            store.insert_search(conn, sid, query=query or "(empty query)", mode=mode,
                                origin=self.origin, seed=seed_for(sid), quick_batches=quick,
                                hub=self.hub, ts=self._clock())
            if self.keep_searches is not None:
                store.prune_searches(conn, origin=self.origin, keep=self.keep_searches)
            s = store.get_search(conn, sid)
            if not query:
                self._status(conn, ev, s, "failed", error="empty query")
                return
            self._emit(conn, ev, sid, "status",
                       {"status": "keyword", "message": "keyword matches (not yet read by glm)"})

    def _cmd_spec(self, sid: Optional[str], p: dict) -> None:
        with self._tx() as (conn, ev):
            s = self._own(conn, sid)
            if s is None:
                self._unknown(conn, ev, sid, "search.spec")
                return
            if s["status"] != "review":
                return
            self._set_spec(conn, ev, s, p.get("spec"), report_same=True)

    def _set_spec(self, conn, ev, s: dict, raw: Any, *, report_same: bool = False) -> bool:
        """Validate and store a user-edited spec; False (and an error event) if unusable.

        The ``spec`` event goes out when the spec changed, and with ``report_same`` (an
        edit, ``search.spec``) also when it equals the stored one: the hub clears an
        "invalid spec" error of an earlier edit on it, so an unusable edit followed by an
        edit back to the spec the runner already has leaves no stale error. Repeating it
        changes nothing."""
        try:
            spec = normalize_spec(raw)
        except ValueError as e:
            self._emit(conn, ev, s["id"], "status", _times(s, {"status": s["status"],
                                                               "error": f"invalid spec: {e}"}))
            return False
        h = spec_hash(spec)
        changed = h != s.get("spec_hash")
        if changed:
            store.update_search(conn, s["id"], spec=spec, spec_hash=h, ts=self._clock())
            s.update(spec=spec, spec_hash=h)
        if changed or report_same:
            self._emit(conn, ev, s["id"], "spec", {"spec": spec, "seconds": 0})
        return True

    def _cmd_start(self, sid: Optional[str], p: dict) -> None:
        with self._tx() as (conn, ev):
            s = self._own(conn, sid)
            if s is None:
                self._unknown(conn, ev, sid, "search.start")
                return
            if s["status"] != "review":
                return
            if p.get("spec") is not None and not self._set_spec(conn, ev, s, p["spec"]):
                return
            if s.get("spec") is None:
                self._emit(conn, ev, s["id"], "status",
                           _times(s, {"status": "review", "error": "no spec to start with"}))
                return
            self._status(conn, ev, s, "queued", message="full screening queued")

    def _cmd_delete(self, sid: Optional[str], p: dict) -> None:
        with self._tx() as (conn, ev):
            if self._own(conn, sid) is not None:   # an unknown search: a silent no-op
                store.delete_search(conn, sid)

    def _unknown(self, conn, ev, sid: Optional[str], what: str) -> None:
        """A command names a search this engine does not have: report it lost."""
        if self._lost(conn, ev, sid):
            self._log(f"{sid}: {what} for a search this runner has no record of; "
                      "reported it lost to the hub")

    def _lost(self, conn, ev, sid: Optional[str]) -> bool:
        """A hub search this runner has no record of (no ``live_searches`` row: its
        database was lost or replaced, or the search's ``search.create`` was skipped):
        emit ONE ``status`` event ``{status: "failed", error: LOST_TEXT, lost: true}`` so
        the hub stops showing it as running. Only for an engine serving a hub; at most
        once per id per process (counted when the transaction commits: an event rolled
        back by a DB error is sent again later), and not while the outbox still holds
        events of that id (the hub has not caught up yet: e.g. the final status of a
        search pruned here, or a lost event of an earlier run). Returns True if it
        emitted the event."""
        if not self.hub or not sid or sid in self._lost_sent:
            return False
        if store.search_exists(conn, sid) or store.outbox_has_search(conn, sid):
            return False
        self._emit(conn, ev, sid, "status", {"status": "failed", "error": LOST_TEXT,
                                             "lost": True})
        return True

    def report_lost(self, ids: Iterable[str]) -> list[str]:
        """The hub lists these searches as unfinished (poll ``open_ids``): emit the lost
        event (see :meth:`_lost`) for each one this runner has no record of. Returns
        the ids reported."""
        want = [sid for sid in dict.fromkeys(ids) if sid and sid not in self._lost_sent]
        if not want or not self.hub:
            return []
        with self._tx() as (conn, ev):
            return [sid for sid in want if self._lost(conn, ev, sid)]

    def _cmd_control(self, sid: Optional[str], p: dict) -> None:
        action = p.get("action")
        with self._tx() as (conn, ev):
            s = self._own(conn, sid)
            if s is None:
                self._unknown(conn, ev, sid, f"search.control {action}")
                return
            if action == "pause":
                self._pause(conn, ev, s)
            elif action == "resume":
                self._resume_one(conn, ev, s)
            elif action == "stop":
                if s["status"] in ACTIVE + ("review", "paused"):
                    self._status(conn, ev, s, "stopped", can_continue=False,
                                 message="stopped; papers not read yet have no score")
            elif action == "continue_full":
                self._continue_full(conn, ev, s)
            else:
                self._log(f"ignoring unknown control action {action!r}")

    def _pause(self, conn, ev, s: dict) -> None:
        if s["status"] not in ACTIVE:
            return
        # planning restarts from 'queued' (the plan is rebuilt or found stored)
        prev = "queued" if s["status"] == "planning" else s["status"]
        self._status(conn, ev, s, "paused", prev_status=prev, message=WAITING_MESSAGE["paused"])

    def _next_after_spec(self, s: dict) -> str:
        return "queued" if s["mode"] == "quick" else "review"

    def _resume_one(self, conn, ev, s: dict) -> None:
        """paused → previous state; stopped/failed → wherever the work stands."""
        st = s["status"]
        if st == "paused":
            target = s.get("prev_status") or "scoring"
            if target == "drafting" and s.get("spec") is not None:
                target = self._next_after_spec(s)
        elif st in ("stopped", "failed"):
            if store.has_plan(conn, s["id"]):
                target = "scoring"
            elif s.get("spec") is not None:
                target = self._next_after_spec(s)
            else:
                target = "drafting" if s.get("keyword_total") is not None else "keyword"
        else:
            return
        if target == "scoring" and not store.has_plan(conn, s["id"]):
            target = "queued"
        extra = {"started": store.now_iso(self._clock())} \
            if target == "scoring" and not s.get("started") else {}
        self._status(conn, ev, s, target, prev_status=None, fail_streak=0, error=None,
                     finished=None, message="resumed", **extra)
        if target == "scoring":
            self._emit(conn, ev, s["id"], "progress", self._progress(conn, s))
            self._maybe_finish(conn, ev, s)

    def _continue_full(self, conn, ev, s: dict) -> None:
        if s["mode"] != "quick":
            return
        store.update_search(conn, s["id"], mode="full", quick_batches=None, can_continue=False,
                            ts=self._clock())
        s.update(mode="full", quick_batches=None, can_continue=False)
        target = s["status"]                 # a running quick search just keeps going
        if target in ("done", "stopped", "failed", "paused"):
            if store.has_plan(conn, s["id"]):
                target = "scoring"
            elif s.get("spec") is not None:
                target = "queued"
            else:
                target = "drafting"
        # Always announce it: the mode change has no event of its own.
        self._status(conn, ev, s, target, prev_status=None, fail_streak=0, error=None,
                     finished=None, message="continuing with the full screening "
                                            "(papers already read are kept)")
        if store.has_plan(conn, s["id"]):
            self._emit(conn, ev, s["id"], "progress", self._progress(conn, s))
            self._maybe_finish(conn, ev, s)

    def _cmd_digest(self, sid: Optional[str], p: dict) -> None:
        raw = p.get("paper_ids") or []
        ids = [str(x) for x in (raw if isinstance(raw, list) else [raw]) if x]
        ids = list(dict.fromkeys(ids))[:MAX_DIGEST_IDS]
        search_id = p.get("search_id") or sid
        with self._tx() as (conn, ev):
            s = self._own(conn, search_id)
            link = s["id"] if s is not None else None
            known = {m["id"] for m in order.paper_meta(conn, ids)}
            for pid in ids:
                if pid not in known:
                    self._emit(conn, ev, link, "digest_status",
                               {"paper_id": pid, "status": "failed",
                                "reason": "paper is not in the corpus"})
                    continue
                if store.add_digest_job(conn, pid, search_id=link, origin=self.origin,
                                        ts=self._clock()) is not None:
                    self._emit(conn, ev, link, "digest_status",
                               {"paper_id": pid, "status": "queued"})

    # -------------------------------------------------------------- fast jobs (no glm)
    def run_keyword_jobs(self) -> int:
        """Run every pending glm-free job: keyword lists of new searches, then the
        reading order + plan of started searches. Returns the number of jobs run."""
        n = 0
        conn = self._conn()
        self._requeue_stale_plans(conn)
        for s in self._searches(conn, ["keyword"]):
            papers, total = order.keyword_search(conn, s["query"])
            with self._tx() as (conn, ev):
                s = self._own(conn, s["id"])
                if s is None or s["status"] != "keyword":
                    continue
                store.update_search(conn, s["id"], keyword_ids=[p["id"] for p in papers],
                                    keyword_total=total, ts=self._clock())
                s["keyword_total"] = total
                self._emit(conn, ev, s["id"], "keyword_results",
                           {"papers": papers, "total_matches": total})
                if s.get("spec") is None:
                    self._status(conn, ev, s, "drafting", message="glm is writing the topic spec")
                else:
                    self._status(conn, ev, s, self._next_after_spec(s))
            n += 1
        for s in self._searches(conn, ["queued"]):
            self._plan_search(s["id"])
            n += 1
        return n

    def _stale_plans(self, conn) -> list[dict]:
        return [s for s in self._searches(conn, ["planning"]) if s["id"] not in self._planning_now]

    def _requeue_stale_plans(self, conn) -> None:
        """A search left in 'planning' by a failed write of an earlier plan run (or by a
        process that died while planning) goes back to 'queued': the plan is built again.
        A search this engine is planning right now is left alone."""
        for stale in self._stale_plans(conn):
            with self._tx() as (conn, ev):
                s = self._own(conn, stale["id"])
                if s is None or s["status"] != "planning" or s["id"] in self._planning_now:
                    continue
                self._status(conn, ev, s, "queued", message="planning was interrupted; "
                                                            "planning again")

    def _plan_search(self, sid: str) -> None:
        mine = False
        try:
            with self._tx() as (conn, ev):
                s = self._own(conn, sid)
                if s is None or s["status"] != "queued":
                    return
                if store.has_plan(conn, sid):           # resumed / continued: plan is stored
                    self._start_scoring(conn, ev, s)
                    return
                # the screening begins (docs §6: started = the first planning/scoring)
                fields = {} if s.get("started") else {"started": store.now_iso(self._clock())}
                self._status(conn, ev, s, "planning", message="ordering the corpus for reading",
                             **fields)
                self._planning_now.add(sid)
                mine = True
            self._build_plan(sid, s)
        finally:
            # if the last write failed the search is still 'planning': no longer ours, so
            # the next run_keyword_jobs queues it again
            if mine:
                self._planning_now.discard(sid)

    def _build_plan(self, sid: str, s: dict) -> None:
        conn = self._conn()
        cfg = CFG.live
        t0 = time.monotonic()
        try:
            abstract_ids, title_ids = order.build_order(conn, s["spec"], s["seed"])
            batches = plan.make_plan(abstract_ids, title_ids, batch_size=cfg.batch_size,
                                     title_batch_size=cfg.title_batch_size,
                                     head_fraction=cfg.head_fraction,
                                     random_every=cfg.random_every, seed=s["seed"])
        except Exception as e:  # noqa: BLE001 - never leave a search stuck in 'planning'
            with self._tx() as (conn, ev):
                s = self._own(conn, sid)
                if s is not None and s["status"] == "planning":
                    self._status(conn, ev, s, "failed", error=f"planning failed: {_reason(e)}")
            return
        with self._tx() as (conn, ev):
            s = self._own(conn, sid)
            if s is None:
                return
            store.insert_plan(conn, sid, batches)
            summ = plan.summary(batches, quick_batches=s["quick_batches"] or 0,
                                head_fraction=cfg.head_fraction, seed=s["seed"])
            self._emit(conn, ev, sid, "plan", summ)
            self._log(f"{sid}: planned {summ['total_batches']} batches / "
                      f"{summ['total_papers']} papers in {time.monotonic() - t0:.1f}s")
            if s["status"] == "planning":
                self._start_scoring(conn, ev, s)
            elif s["status"] == "paused":
                store.update_search(conn, sid, prev_status="scoring", ts=self._clock())

    def _start_scoring(self, conn, ev, s: dict) -> None:
        fields = {} if s.get("started") else {"started": store.now_iso(self._clock())}
        self._status(conn, ev, s, "scoring", message="glm is reading the papers", **fields)
        self._emit(conn, ev, s["id"], "progress", self._progress(conn, s))
        self._maybe_finish(conn, ev, s)

    def _maybe_finish(self, conn, ev, s: dict) -> None:
        """A scoring search whose target batches are all done becomes ``done``."""
        if s["status"] != "scoring":
            return
        quick = s["quick_batches"] if s["mode"] == "quick" else None
        if store.count_pending(conn, s["id"], max_no=quick) > 0:
            return
        rest = store.count_pending(conn, s["id"]) if quick else 0
        if quick:
            st = store.plan_stats(conn, s["id"])
            msg = (f"quick search done: {st['read_papers']:,} of {st['total_papers']:,} papers "
                   "read by glm" + ("; continue to the full screening to read the rest"
                                    if rest else ""))
        else:
            msg = "full screening done: glm read every paper"
        self._status(conn, ev, s, "done", can_continue=rest > 0, message=msg)

    # -------------------------------------------------------------- glm scheduling
    def next_glm_task(self) -> Optional[dict]:
        """The next glm unit by priority, or None:
        ``{"kind": "draft"|"digest"|"rescore"|"batch", "search_id", ...}``."""
        conn = self._conn()
        drafting = self._searches(conn, ["drafting"])
        if drafting:
            return {"kind": "draft", "search_id": drafting[0]["id"]}
        t = self._next_digest_task(conn)
        if t is not None:
            return t
        scoring = self._searches(conn, ["scoring"])
        scoring.sort(key=lambda s: (s.get("started") or s["created"], s["created"]))
        for want in ("quick", "full"):
            for s in scoring:
                if s["mode"] != want:
                    continue
                quick = s["quick_batches"] if want == "quick" else None
                b = store.next_pending_batch(conn, s["id"], max_no=quick)
                if b is not None:
                    return {"kind": "batch", "search_id": s["id"], "batch_no": b["batch_no"],
                            "quick": want == "quick"}
        return None

    def _next_digest_task(self, conn) -> Optional[dict]:
        jobs = store.digest_jobs(conn, origin=self.origin, statuses=store.DIGEST_OPEN)
        if self.scope is not None:
            jobs = [j for j in jobs if j["search_id"] in self.scope]
        waiting: dict[str, list[dict]] = {}
        busy: set[str] = set()
        for j in jobs:
            if j["status"] == "rescore" and j["search_id"]:
                waiting.setdefault(j["search_id"], []).append(j)
            elif j["search_id"]:
                busy.add(j["search_id"])
        from .score import MAX_DIGEST_ITEMS
        # A search's re-score waits until its requested digests are all made (one
        # call for up to 8 papers), unless 8 are already waiting.
        ready = [(min(j["id"] for j in js), sid) for sid, js in waiting.items()
                 if sid not in busy or len(js) >= MAX_DIGEST_ITEMS]
        queued = next((j for j in jobs if j["status"] == "queued"), None)
        first_ready = min(ready) if ready else None
        if first_ready is not None and (queued is None or first_ready[0] < queued["id"]):
            return {"kind": "rescore", "search_id": first_ready[1]}
        if queued is not None:
            return {"kind": "digest", "job_id": queued["id"], "paper_id": queued["paper_id"],
                    "search_id": queued["search_id"]}
        return None

    def has_glm_work(self) -> bool:
        """A glm unit is waiting to run: a spec draft, a digest or re-score, or a
        pending batch of a scoring search (what :meth:`run_one_glm_task` would run)."""
        return self.next_glm_task() is not None

    def has_fast_work(self) -> bool:
        conn = self._conn()
        return bool(self._searches(conn, ["keyword", "queued"]) or self._stale_plans(conn))

    def run_one_glm_task(self) -> bool:
        """Run exactly one glm unit (draft, digest, re-score or batch).

        Returns False when there is nothing to do. When another papermine process
        holds the shared glm slot it emits ``waiting_slot`` (rate-limited), sleeps
        1 s and returns True without running anything, so the caller re-checks
        controls and priorities on its next call.
        """
        self._requeue_stale_digests()
        task = self.next_glm_task()
        if task is None:
            self._wait_since = None
            return False
        if self._slot_probe is not None and not self._slot_probe():
            self._waiting(task)
            return True
        self._wait_since = None
        self._wait_emitted = None
        self._busy.set()
        try:
            with slot_wait_hook(self._slot_hook(task)):
                {"draft": self._run_draft, "digest": self._run_digest,
                 "rescore": self._run_rescore, "batch": self._run_batch}[task["kind"]](task)
        except SlotWaitCancelled as e:
            # nothing was sent: the unit stays queued (a running digest job is queued
            # again by the next call, or by resume() after a restart)
            self._log(f"{task.get('search_id') or task['kind']}: gave up waiting for the "
                      f"glm slot ({e})")
        finally:
            self._busy.clear()
        return True

    def _slot_hook(self, task: dict) -> Callable[[float], None]:
        """Called about once a second while this unit waits for the shared glm slot
        (another papermine process holds it): emits ``waiting_slot`` (rate-limited) and
        raises SlotWaitCancelled when the runner stops or the unit is no longer wanted
        (its search was paused, stopped or deleted)."""
        def hook(waited: float) -> None:
            if self.should_stop():
                raise SlotWaitCancelled("the runner is stopping")
            if self._unit_unwanted(task):
                raise SlotWaitCancelled("the search was paused, stopped or deleted")
            now = time.monotonic()
            if waited >= SLOT_EVENT_AFTER_S and (self._wait_emitted is None
                                                 or now - self._wait_emitted >= SLOT_EVENT_EVERY_S):
                self._wait_emitted = now
                with self._tx() as (conn, ev):
                    self._emit(conn, ev, task.get("search_id"), "waiting_slot",
                               {"seconds": round(waited)})
        return hook

    def _unit_unwanted(self, task: dict) -> bool:
        kind = task["kind"]
        if kind == "digest":
            return False                    # a requested digest is kept even if its search goes
        sid = task.get("search_id")
        s = self._own(self._conn(), sid) if sid else None
        if s is None:
            return True
        if kind == "batch":
            return s["status"] != "scoring"
        if kind == "draft":
            return s["status"] != "drafting"
        return False

    def _waiting(self, task: dict) -> None:
        now = time.monotonic()
        if self._wait_since is None:
            self._wait_since, self._wait_emitted = now, None
        waited = now - self._wait_since
        if waited >= SLOT_EVENT_AFTER_S and (self._wait_emitted is None
                                             or now - self._wait_emitted >= SLOT_EVENT_EVERY_S):
            self._wait_emitted = now
            with self._tx() as (conn, ev):
                self._emit(conn, ev, task.get("search_id"), "waiting_slot",
                           {"seconds": round(waited)})
        self._sleep(1.0)

    # -------------------------------------------------------------- glm units
    def _run_draft(self, task: dict) -> None:
        sid = task["search_id"]
        s = self._own(self._conn(), sid)
        if s is None or s["status"] != "drafting":
            return
        try:
            spec, meta = self._draft(s["query"])
            spec = normalize_spec(spec)
        except SlotWaitCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - any failure is reported on the search
            with self._tx() as (conn, ev):
                s = self._own(conn, sid)
                if s is None:
                    return
                if s["status"] != "drafting":
                    # paused or stopped while the call ran: the user's state stays
                    # (resume starts a fresh streak)
                    self._log(f"{sid}: spec draft failed after a {s['status']}: {_reason(e)}")
                    return
                streak = int(s.get("fail_streak") or 0) + 1
                if streak >= MAX_DRAFT_FAILURES:
                    self._status(conn, ev, s, "failed", fail_streak=streak,
                                 error=f"spec draft failed {streak}x: {_reason(e)}")
                else:
                    store.update_search(conn, sid, fail_streak=streak, ts=self._clock())
                    self._emit(conn, ev, sid, "status", _times(s, {
                        "status": s["status"],
                        "message": f"spec draft failed ({_reason(e)}); retrying"}))
            return
        with self._tx() as (conn, ev):
            s = self._own(conn, sid)
            if s is None:
                return
            seconds = float((meta or {}).get("seconds") or 0.0)
            store.update_search(conn, sid, spec=spec, spec_hash=spec_hash(spec),
                                spec_seconds=seconds, fail_streak=0, ts=self._clock())
            s.update(spec=spec)
            self._emit(conn, ev, sid, "spec", {"spec": spec, "seconds": round(seconds, 2)})
            if s["status"] == "drafting":
                nxt = self._next_after_spec(s)
                self._status(conn, ev, s, nxt, message=(
                    "spec accepted automatically; planning the quick search" if nxt == "queued"
                    else WAITING_MESSAGE["review"]))

    def _run_batch(self, task: dict) -> None:
        sid, no = task["search_id"], task["batch_no"]
        with self._tx() as (conn, ev):
            s = self._own(conn, sid)
            b = store.get_batch(conn, sid, no) if s is not None else None
            if s is None or s["status"] != "scoring" or b is None or b["status"] != "pending":
                return
            # batch_retry.attempt = the number of the try now starting (2 = the first
            # retry): failed tries so far + 1, and each split (a truncated reply whose
            # halves are sent again) counts as one more try
            if b["attempts"] > 0:
                self._emit(conn, ev, sid, "batch_retry",
                           {"batch_no": no, "attempt": b["attempts"] + 1, "wait_s": 0,
                            "reason": f"retrying after: {b.get('error') or 'failure'}"})
            self._emit(conn, ev, sid, "batch_started", {"batch_no": no, "kind": b["kind"],
                                                         "wave": b["wave"], "n": b["n"]})
        conn = self._conn()
        metas = order.paper_meta(conn, b["paper_ids"])
        titles_only = b["input"] == "title"
        items = [{"title": m["title"], "abstract": None if titles_only else m["abstract"]}
                 for m in metas]
        tries = [b["attempts"] + 1]

        def on_split(n_items: int, reason: str) -> None:
            tries[0] += 1
            with self._tx() as (c, e):
                self._emit(c, e, sid, "batch_retry", {"batch_no": no, "attempt": tries[0],
                                                       "wait_s": 0, "reason": reason})

        t0 = self._clock()                       # injectable: tests drive the ETA maths
        try:
            res, meta = self._score(s["spec"], items, titles_only=titles_only, on_split=on_split)
        except SlotWaitCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - OllamaError and anything unexpected
            self._batch_failed(sid, no, _reason(e))
            return
        seconds = max(0.0, self._clock() - t0)
        for w in (meta or {}).get("warnings") or []:
            self._log(f"{sid} batch {no}: {w}")
        rows, results = [], []
        for i, r in sorted((res or {}).items()):
            if not (isinstance(i, int) and 0 <= i < len(metas)) or int(r.get("score", 0)) < 1:
                continue
            m = metas[i]
            rows.append({"paper_id": m["id"], "score": int(r["score"]),
                         "variants": list(r.get("variants") or []), "why": r.get("why") or ""})
            results.append({"paper": m, "score": int(r["score"]),
                            "variants": list(r.get("variants") or []), "why": r.get("why") or "",
                            "batch_no": no, "input": b["input"]})
        results.sort(key=lambda x: -x["score"])
        with self._tx() as (conn, ev):
            s = self._own(conn, sid)
            cur = store.get_batch(conn, sid, no) if s is not None else None
            if s is None or cur is None or cur["status"] == "done":
                return                              # deleted meanwhile: discard
            store.save_scores(conn, sid, no, b["input"], rows, ts=self._clock())
            store.mark_batch_done(conn, sid, no, seconds=seconds, n_relevant=len(rows),
                                  ts=self._clock())
            store.update_search(conn, sid, fail_streak=0, ts=self._clock())
            self._emit(conn, ev, sid, "batch_done",
                       {"batch_no": no, "kind": b["kind"], "n": b["n"],
                        "seconds": round(seconds, 2), "results": results,
                        "zeros": b["n"] - len(rows)})
            self._emit(conn, ev, sid, "progress", self._progress(conn, s))
            self._maybe_finish(conn, ev, s)

    def _batch_failed(self, sid: str, no: int, reason: str) -> None:
        with self._tx() as (conn, ev):
            s = self._own(conn, sid)
            if s is None or store.get_batch(conn, sid, no) is None:
                return
            store.mark_batch_failed(conn, sid, no, reason)
            streak = int(s.get("fail_streak") or 0) + 1
            store.update_search(conn, sid, fail_streak=streak, ts=self._clock())
            s["fail_streak"] = streak
            self._emit(conn, ev, sid, "batch_failed", {"batch_no": no, "reason": reason})
            if streak >= MAX_BATCH_FAILURES and s["status"] == "scoring":
                self._status(conn, ev, s, "failed",
                             error=f"{streak} consecutive batch failures; last: {reason}")
            self._emit(conn, ev, sid, "progress", self._progress(conn, s))

    def _run_digest(self, task: dict) -> None:
        job_id = task["job_id"]
        mine = False
        try:
            with self._tx() as (conn, ev):
                job = store.get_digest_job(conn, job_id)
                if job is None or job["status"] != "queued":
                    return
                row = conn.execute("SELECT pdf_path FROM corpus WHERE id = ?",
                                   (job["paper_id"],)).fetchone()
                phase = "digesting" if row is not None and row[0] else "fetching"
                store.update_digest_job(conn, job_id, status="running", ts=self._clock())
                self._emit(conn, ev, job["search_id"], "digest_status",
                           {"paper_id": job["paper_id"], "status": phase})
                self._digesting_now.add(job_id)
                mine = True
            self._digest_job(job_id, job)
        finally:
            # a job still 'running' after this (its last write failed, or the slot wait
            # was cancelled) is queued again by the next run_one_glm_task
            if mine:
                self._digesting_now.discard(job_id)

    def _requeue_stale_digests(self) -> None:
        """Digest jobs left 'running' by an earlier failure (or a dead process) and not
        run by this engine right now go back to 'queued' (with a ``digest_status``)."""
        conn = self._conn()
        if not any(j["id"] not in self._digesting_now for j in self._running_digests(conn)):
            return
        with self._tx() as (conn, ev):
            self._requeue_running_digests(conn, ev)

    def _running_digests(self, conn) -> list[dict]:
        jobs = store.digest_jobs(conn, origin=self.origin, statuses=["running"])
        return [j for j in jobs if self.scope is None or j["search_id"] in self.scope]

    def _requeue_running_digests(self, conn, ev) -> None:
        for j in self._running_digests(conn):
            if j["id"] in self._digesting_now:
                continue
            store.update_digest_job(conn, j["id"], status="queued", ts=self._clock())
            self._emit(conn, ev, j["search_id"], "digest_status",
                       {"paper_id": j["paper_id"], "status": "queued"})

    def _digest_job(self, job_id: int, job: dict) -> None:
        pid = job["paper_id"]
        t0 = time.monotonic()
        try:
            res = self._digest(self._conn(), pid)
            if not isinstance(res, dict):
                raise RuntimeError("digest function returned no result")
        except SlotWaitCancelled:
            raise
        except Exception as e:  # noqa: BLE001
            with self._tx() as (conn, ev):
                store.update_digest_job(conn, job_id, status="failed", reason=_reason(e),
                                        seconds=round(time.monotonic() - t0, 2), ts=self._clock())
                self._emit(conn, ev, job["search_id"], "digest_status",
                           {"paper_id": pid, "status": "failed", "reason": _reason(e),
                            "seconds": round(time.monotonic() - t0, 2)})
            return
        seconds = round(time.monotonic() - t0, 2)
        level = res.get("level") if res.get("level") in ("fulltext", "abstract") else None
        with self._tx() as (conn, ev):
            job = store.get_digest_job(conn, job_id) or job
            s = self._own(conn, job["search_id"])
            follow = s is not None and s.get("spec") is not None and bool(res.get("text"))
            store.update_digest_job(conn, job_id, status="rescore" if follow else "done",
                                    level=level, seconds=seconds,
                                    digest_text=str(res.get("text") or "") if follow else None,
                                    ts=self._clock())
            data = {"paper_id": pid, "status": "done", "seconds": seconds}
            if level:
                data["level"] = level
            self._emit(conn, ev, job["search_id"], "digest_status", data)
            if self.on_digest is not None:
                # in this transaction: the job is never done without its upload queued
                try:
                    self.on_digest(pid, res, conn)
                except sqlite3.Error:
                    raise                   # rolled back with the job; the digest runs again
                except Exception as e:  # noqa: BLE001
                    self._log(f"on_digest failed for {pid}: {_reason(e)}")

    def _run_rescore(self, task: dict) -> None:
        from .score import MAX_DIGEST_ITEMS

        sid = task["search_id"]
        conn = self._conn()
        s = self._own(conn, sid)
        jobs = store.digest_jobs(conn, origin=self.origin, search_id=sid, statuses=["rescore"])
        if s is None or s.get("spec") is None:
            with self._tx() as (conn, ev):
                for j in jobs:
                    store.update_digest_job(conn, j["id"], status="done", ts=self._clock())
            return
        batch, seen = [], set()
        for j in jobs:
            if j["paper_id"] not in seen:
                seen.add(j["paper_id"])
                batch.append(j)
            if len(batch) >= MAX_DIGEST_ITEMS:
                break
        metas = {m["id"]: m for m in order.paper_meta(conn, [j["paper_id"] for j in batch])}
        items = [{"title": metas.get(j["paper_id"], {}).get("title", ""),
                  "digest": j["digest_text"] or ""} for j in batch]
        same_paper = [j for j in jobs if j["paper_id"] in seen]
        try:
            res = self._rescore_call(sid, s["spec"], items)
        except SlotWaitCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - the digest itself is kept; only the re-score is lost
            self._log(f"{sid}: digest re-score failed: {_reason(e)}")
            with self._tx() as (conn, ev):
                for j in same_paper:
                    store.update_digest_job(conn, j["id"], status="done",
                                            reason=f"re-score failed: {_reason(e)}",
                                            ts=self._clock())
            return
        left = [i for i in range(len(batch)) if res.get(i) is None]
        # glm's scores are kept even if the second try below is cancelled (a stop): the
        # papers left out stay 'rescore' and are tried again on the next run
        self._save_rescores(sid, same_paper, [(batch[i], res[i]) for i in range(len(batch))
                                              if i not in left])
        if not left or self._own(self._conn(), sid) is None:
            return                     # deleted meanwhile: delete_search closed its jobs
        # glm left papers out (or gave no usable score): ONE more call with only them
        note = ""
        try:
            again = self._rescore_call(sid, s["spec"], [items[i] for i in left], second=True)
        except SlotWaitCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - reported on each paper below
            self._log(f"{sid}: digest re-score (second try) failed: {_reason(e)}")
            again, note = {}, f"; the second try failed: {_reason(e)}"
        none = {"score": None, "why": f"{NO_DIGEST_SCORE} (2 tries){note}"[:500]}
        self._save_rescores(sid, same_paper, [(batch[i], again.get(k) or none)
                                              for k, i in enumerate(left)])

    def _rescore_call(self, sid: str, spec: dict, items: list[dict], *,
                      second: bool = False) -> dict:
        """One digest re-score call; logs glm's warnings (papers left unscored and why)
        like a batch does. Returns ``{index: {score, why, ...}}`` for the papers with an
        integer score (anything else counts as left out)."""
        res, meta = self._rescore(spec, items)
        for w in (meta or {}).get("warnings") or []:
            self._log(f"{sid} digest re-score{' (second try)' if second else ''}: {w}")
        return {i: r for i, r in (res or {}).items()
                if isinstance(i, int) and 0 <= i < len(items) and isinstance(r, dict)
                and isinstance(r.get("score"), int) and not isinstance(r["score"], bool)}

    def _save_rescores(self, sid: str, jobs: list[dict], scored: list[tuple[dict, dict]]) -> None:
        """Store and announce re-scores (``score`` None: glm gave no usable score) and
        mark the papers' jobs among ``jobs`` done."""
        if not scored:
            return
        pids = {j["paper_id"] for j, _ in scored}
        with self._tx() as (conn, ev):
            if self._own(conn, sid) is not None:
                for j, r in scored:
                    score = None if r.get("score") is None else max(0, min(3, int(r["score"])))
                    why = r.get("why") or ""
                    store.set_digest_score(conn, sid, j["paper_id"], score, why, ts=self._clock())
                    self._emit(conn, ev, sid, "rescored",
                               {"paper_id": j["paper_id"], "score": score, "why": why})
            for j in jobs:
                if j["paper_id"] in pids:
                    store.update_digest_job(conn, j["id"], status="done", ts=self._clock())

    # -------------------------------------------------------------- restart
    def resume(self, message: str = "runner restarted; resuming") -> list[str]:
        """Reload unfinished work after a restart: interrupted plans and digests
        are re-queued, scoring continues at the first unfinished batch. Emits a
        ``status`` event (with ``message``) per active search; returns their ids.

        An engine serving a hub also sends one ``status`` event, with the status as it
        is (no ``lost``), for each of that hub's searches in review or paused (``hub``
        equal to :attr:`hub`, as in :meth:`stop_orphans`; not in the returned ids). A
        runner with another database may have reported them lost; this gives them back
        to the hub. Every restart sends it again (the hub's state stays the same)."""
        ids: list[str] = []
        with self._tx() as (conn, ev):
            self._requeue_running_digests(conn, ev)
            for s in self._searches(conn, ACTIVE):
                status = "queued" if s["status"] == "planning" else s["status"]
                self._status(conn, ev, s, status, message=message)
                if status == "scoring":
                    self._emit(conn, ev, s["id"], "progress", self._progress(conn, s))
                    self._maybe_finish(conn, ev, s)
                ids.append(s["id"])
            waiting = self._searches(conn, ("review", "paused")) if self.hub else []
            for s in waiting:
                if s.get("hub") != self.hub:
                    continue
                data: dict[str, Any] = {"status": s["status"],
                                        "message": WAITING_MESSAGE[s["status"]]}
                if s.get("error"):
                    data["error"] = s["error"]
                self._emit(conn, ev, s["id"], "status", _times(s, data))
        return ids

    def stop_orphans(self, ids: Optional[Iterable[str]] = None, *, reason: str) -> list[str]:
        """Stop this origin's unfinished searches that came from this engine's ``hub``
        and that the hub no longer has: those in ``ids``, or all of them when ``ids`` is
        None (the hub's storage was reset). Searches of another hub (one DB may serve
        several) and those with no recorded hub (made before the column existed) are
        left alone. They keep their local results but use no more glm; ``reason``
        becomes their error. Returns the ids stopped."""
        if not self.hub:
            return []
        want = None if ids is None else set(ids)
        out: list[str] = []
        with self._tx() as (conn, ev):
            for s in self._searches(conn, ACTIVE + ("review", "paused")):
                if s.get("hub") != self.hub or (want is not None and s["id"] not in want):
                    continue
                self._status(conn, ev, s, "stopped", can_continue=False, prev_status=None,
                             message=reason, error=reason)
                out.append(s["id"])
        return out

    # -------------------------------------------------------------- views
    def _progress(self, conn, s: dict) -> Optional[dict]:
        st = store.plan_stats(conn, s["id"])
        if st["total_batches"] == 0:
            return None
        quick = s["quick_batches"] if s["mode"] == "quick" else None
        rc = store.relevant_counts(conn, s["id"])
        remaining = store.count_pending(conn, s["id"], max_no=quick)
        durations = store.recent_batch_durations(conn, s["id"],
                                                 since_ts=self._clock() - RATE_WINDOW_S)
        total_s = sum(durations)
        rate = len(durations) / (total_s / 60.0) if durations and total_s > 0 else None
        if remaining == 0:
            eta: Optional[float] = 0.0
        else:
            eta = round(remaining / rate * 60.0) if rate else None
        return {
            "total_batches": st["total_batches"],
            "done_batches": st["done_batches"],
            "failed_batches": st["failed_batches"],
            "total_papers": st["total_papers"],
            "read_papers": st["read_papers"],
            "quick_batches": min(quick, st["total_batches"]) if quick else None,
            "relevant": rc["relevant"],
            "eta_s": eta,
            "rate_batches_per_min": round(rate, 3) if rate else None,
            "random_read": st["random_read"],
            "random_relevant": rc["random_relevant"],
        }

    def _view(self, conn, s: dict) -> dict:
        return {
            "id": s["id"], "query": s["query"], "mode": s["mode"], "status": s["status"],
            "spec": s.get("spec"), "progress": self._progress(conn, s), "error": s.get("error"),
            "can_continue": bool(s.get("can_continue")), "created": s["created"],
            "updated": s["updated"], "started": s.get("started"), "finished": s.get("finished"),
        }

    def get_search(self, sid: str) -> Optional[dict]:
        """The ``Search`` snapshot of docs §6, or None."""
        conn = self._conn()
        s = self._own(conn, sid)
        return self._view(conn, s) if s is not None else None

    def progress(self, sid: str) -> Optional[dict]:
        conn = self._conn()
        s = self._own(conn, sid)
        return self._progress(conn, s) if s is not None else None

    def list_searches(self, limit: int = 50, *, all_origins: bool = False) -> list[dict]:
        """Newest first: ``Search`` snapshots plus ``label`` (spec label) and ``origin``."""
        conn = self._conn()
        out = []
        for s in store.list_searches(conn, origin=None if all_origins else self.origin,
                                     limit=limit):
            v = self._view(conn, s)
            v["label"] = (s.get("spec") or {}).get("label")
            v["origin"] = s["origin"]
            out.append(v)
        return out

    def results(self, sid: str) -> list[dict]:
        """``Result`` list (score >= 1, best first) with digest re-scores attached."""
        conn = self._conn()
        if self._own(conn, sid) is None:
            return []
        rows = [r for r in store.get_scores(conn, sid) if r["batch_no"] is not None]
        metas = {m["id"]: m for m in order.paper_meta(conn, [r["paper_id"] for r in rows])}
        out = []
        for r in rows:
            m = metas.get(r["paper_id"])
            if m is None:
                continue
            item = {"paper": m, "score": r["score"], "variants": r["variants"], "why": r["why"],
                    "batch_no": r["batch_no"], "input": r["input"]}
            if r.get("digest_score") is not None:
                item["digest_score"] = r["digest_score"]
                item["digest_why"] = r.get("digest_why") or ""
            out.append(item)
        return out

    def keyword_results(self, sid: str) -> list[dict]:
        """The stored keyword list (PaperMeta, BM25 order)."""
        conn = self._conn()
        s = self._own(conn, sid)
        return order.paper_meta(conn, s["keyword_ids"]) if s is not None else []

    # -------------------------------------------------------------- runner helpers
    @contextmanager
    def transaction(self) -> Iterator[tuple[sqlite3.Connection, Callable[[Optional[str], str, dict], None]]]:
        """A locked write transaction for the host (the runner): yields ``(conn, emit)``.
        ``emit(search_id, type_, data)`` adds an event that is committed with the
        writes and delivered after the commit. Uses the same lock as every state change,
        so read-modify-write of a ``live_kv`` value here is never interleaved."""
        with self._tx() as (conn, ev):
            yield conn, lambda sid, type_, data: self._emit(conn, ev, sid, type_, data)

    def outbox_pending(self, limit: int = 200) -> list[dict]:
        """Undelivered events (oldest first) for the hub transport."""
        return store.outbox_pending(self._conn(), limit=limit)

    def outbox_ack(self, upto_seq: int) -> int:
        """Forget events delivered up to ``upto_seq``."""
        with self._tx() as (conn, _ev):
            return store.outbox_ack(conn, upto_seq)

    def kv_get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        return store.kv_get(self._conn(), key, default)

    def kv_set(self, key: str, value: Optional[str]) -> None:
        with self._tx() as (conn, _ev):
            store.kv_set(conn, key, value)
