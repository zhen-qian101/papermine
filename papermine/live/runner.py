"""``pm live serve``: connects the local live-search engine to the Cloudflare hub
(docs/live-search.md §2, §4.2, §5).

The runner only makes outbound requests (no inbound port, no tunnel). Threads:

* **transport** (one): polls ``/live-runner/poll`` at the hub's ``poll_ms``
  clamped to ``[live].poll_ms_min..poll_ms_max``, hands each command to
  :meth:`Engine.handle_command` and persists the ``after_cmd`` cursor in
  ``live_kv`` after every handled command (at-least-once delivery; the engine
  is idempotent and commands at or below the cursor are skipped). Each poll
  carries the ``hub_id`` stored for this hub URL (newer hubs send theirs with every
  answer; the hub takes ``after_cmd`` as an acknowledgement only when the two
  match). When the hub's ``max_cmd_id`` (the highest command id it ever issued) is
  below the cursor, or its ``hub_id`` changed, the hub's storage was reset: the
  answer's commands are discarded, the unfinished local searches that came from
  this hub URL are stopped (the new hub does not know them), the cursor goes back
  to 0 with the new ``hub_id`` (one warning) and the runner polls again at once,
  getting every command of the new hub. A search the hub answers as unknown
  (``ignored_ids`` of an events call: deleted there) is stopped the same way, so
  it stops using glm. Searches of another hub URL sharing the database, and those
  made before searches recorded their hub, are never stopped this way.
  The other way round, searches the hub still shows as unfinished but this runner
  has no record of (``open_ids`` of a poll answer, or a control, start or spec edit
  naming them: its database was lost or replaced) get one ``status`` event
  ``failed`` with ``lost: true`` (:meth:`Engine.report_lost`). An answer without
  new commands moves the cursor up to ``max_cmd_id`` (every command up to it was
  handled, here or by an earlier database), so a runner with a fresh database
  learns of those searches on its next poll. Each poll says ``busy`` while the glm
  worker runs a unit (or waits for the shared slot) or has glm work queued, so the
  hub answers it sooner while a search runs.
  It uploads finished digests (``PUT /live-runner/digests/:id``) and flushes the
  event outbox (``live_outbox``) in chunks of <= 200 events (and < 1 MB). Each
  event carries its outbox ``seq`` as ``rseq`` with the call's ``runner_id``, so
  the hub stores a chunk resent after a lost answer only once. Events and
  pending digest uploads live in the local DB, so they survive hub outages and
  restarts; an event the hub rejects as invalid (400/413) is dropped with a log
  line instead of blocking the queue, and a digest it refuses is reported as
  ``digest_status`` failed. A local DB error (e.g. "database is locked" past the
  busy timeout) is retried with a backoff like a hub outage, never fatal.
* **fast worker** (one): keyword lists and reading plans (no glm), answered
  within a poll cycle.
* **glm worker** (exactly one): loops on :meth:`Engine.run_one_glm_task`, which
  picks the next unit by priority (spec drafts, digests, quick batches, full
  batches) and re-checks controls between units. The cross-process slot lock
  in ``llm/ollama.py`` keeps ``max_concurrency = 1`` across every papermine
  process.

Start-up: :meth:`Engine.resume` re-queues interrupted work, so a restart
continues every search at its first unfinished batch. It sends the status of every
active search and of this hub URL's searches in review or paused, so the hub clears a
lost mark that a runner with another database left on them. SIGINT/SIGTERM: no new
glm unit is started, the unit in flight may finish (up to ``grace_s`` from the
signal; a second signal abandons it, and an abandoned unit is simply run again
after the next start), a hub request in flight makes no further attempt and its
backoff wait ends, and every hub request that starts after the signal gets one
attempt of at most ``STOP_TIMEOUT_S`` (so the stop waits for the attempt in flight,
at most ``HubClient.timeout``, then at most ``STOP_TIMEOUT_S`` per later request),
the outbox is flushed (one short attempt per call; skipped when the last hub
request failed), then the process exits. After a second
signal nothing more is sent and the process exits within
``ABANDON_EXIT_S`` even if a hub request hangs: the outbox, the cursor and every
search are in the local DB. Only one runner per storage root (a lock file next to
the DB).

Never logs the runner token. ``--dry-llm`` swaps every glm call for
``live/fake.py`` (meaningless scores, loud banner, version tagged ``+dry-llm``).
"""

from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from .. import __version__
from ..config import CFG
from . import store
from .engine import Engine
from .hub_client import (HUB_ID_RE, HubAuthError, HubClient, HubConfigError, HubError,
                         HubProtocolError, HubRequestError, hub_base)

EVENTS_PER_CALL = 200              # hub limit (RUNNER_EVENTS_MAX)
EVENTS_BYTES_PER_CALL = 900_000    # hub body limit is 1 MiB (RUNNER_BODY_MAX)
DEFAULT_POLL_MS = 15_000           # when the hub's answer has no usable poll_ms
COMMANDS_PER_POLL = 100            # hub limit: a full page means "poll again at once"
MAX_COMMAND_FAILURES = 3           # a command that keeps raising is skipped after this
# how long a stop waits for the glm unit in flight: busy head batches take up to ~165 s
# at think=max (measured 2026-12-03), and an abandoned unit is paid for and re-run
GRACE_S = 180.0
HUB_ONLINE_WINDOW_MS = 45_000      # the hub shows the runner offline after this
ERROR_LOG_EVERY_S = 300.0
DRY_LLM_DELAY_S = 1.0              # fake glm pace for --dry-llm (UI streaming stays visible)
STOP_TIMEOUT_S = 10.0              # per hub request while stopping (one attempt each)
ABANDON_EXIT_S = 2.0               # after a second signal, exit even if a request hangs
STOPPING_IDLE_S = 0.5              # transport wake-up while waiting for the glm unit
MAX_IGNORED_IDS = 200              # search ids taken from one events answer
MAX_OPEN_IDS = 200                 # search ids taken from one poll answer (hub limit)
SEARCH_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

KV_RUNNER_ID = "runner_id"
KV_CURSOR = "after_cmd"            # one cursor per hub: "after_cmd@<hub origin>"
KV_HUB_ID = "hub_id"               # the hub's storage id, per hub: "hub_id@<hub origin>"
KV_UPLOADS = "digest_uploads"      # {paper_id: {"digest": {...}, "meta": {...}}}
RESET_REASON = "the hub's storage was reset; it no longer has this search"
UNKNOWN_REASON = "the hub no longer has this search (deleted there)"


def _stderr(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} pm live serve: {msg}", file=sys.stderr, flush=True)


def _reason(e: BaseException) -> str:
    return f"{type(e).__name__}: {' '.join(str(e).split())}"[:300]


class Runner:
    """The hub transport around one :class:`Engine` (origin ``"hub"``, outbox on).

    ``glm``: engine keyword arguments replacing the glm functions
    (``fake.functions()`` for ``--dry-llm`` and tests). ``conn_factory``
    defaults to ``store.db.connect``. Tests drive the pieces directly
    (:meth:`startup`, :meth:`poll_once`, :meth:`flush_events`,
    :meth:`upload_digests`, :meth:`run_once`) or the threads
    (:meth:`start`, :meth:`request_stop`, :meth:`wait`).
    """

    def __init__(self, client: HubClient, *, conn_factory: Optional[Callable[[], Any]] = None,
                 glm: Optional[dict] = None, version: Optional[str] = None,
                 log: Optional[Callable[[str], None]] = None, idle_s: float = 5.0,
                 debounce_s: float = 0.25, grace_s: float = GRACE_S,
                 events_per_call: int = EVENTS_PER_CALL,
                 events_bytes_per_call: int = EVENTS_BYTES_PER_CALL):
        self.client = client
        self.version = version or __version__
        self._log = log or _stderr
        self.idle_s = idle_s
        self.debounce_s = debounce_s
        self.grace_s = grace_s
        self.events_per_call = max(1, min(EVENTS_PER_CALL, int(events_per_call)))
        self.events_bytes_per_call = int(events_bytes_per_call)
        self.engine = Engine(conn_factory, self._on_event, origin="hub", outbox=True,
                             hub=client.base_url, on_digest=self._on_digest, log=self._log,
                             **(glm or {}))
        self._cursor_key = f"{KV_CURSOR}@{client.base_url}"
        self._hub_id_key = f"{KV_HUB_ID}@{client.base_url}"
        self._hub_id: Optional[str] = None    # cache of the stored hub_id
        self._runner_id: Optional[str] = None
        self._cmd_failures: dict[int, int] = {}
        # thread coordination
        self._wake = threading.Event()        # new events / digests / stop: transport wakes
        self._stopping = threading.Event()    # no new glm units or fast jobs
        self._abandon = threading.Event()     # do not wait for the glm unit in flight
        self._abandon_at: Optional[float] = None
        self._stop_at: Optional[float] = None  # the first stop request (the grace counts from it)
        # a unit still waiting for the shared glm slot gives up when we stop, and so does a
        # hub request between its retries (the stop waits for the attempt in flight); every
        # hub request that starts after the stop gets one attempt of STOP_TIMEOUT_S
        self.engine.should_stop = self._stopping.is_set
        self.client.should_stop = self._stopping.is_set
        self.client.stop_timeout = STOP_TIMEOUT_S
        self._done = threading.Event()        # transport finished (final flush done)
        self._threads: list[threading.Thread] = []
        self._glm_thread: Optional[threading.Thread] = None
        self._once = False                    # `--once`: no glm worker
        self.fatal: Optional[str] = None      # auth/config failure: exit code 1
        # transport timers (monotonic seconds)
        self._next_poll = 0.0
        self._retry_at = 0.0
        self._backoff = 0.0
        self._down_since: Optional[float] = None
        self._down_logged = 0.0
        self._db_logged = float("-inf")

    # -------------------------------------------------------------- state
    @property
    def runner_id(self) -> str:
        """Stable id of this runner (``live_kv``), created on first use."""
        if self._runner_id is None:
            rid = self.engine.kv_get(KV_RUNNER_ID)
            if not rid:
                rid = "runner-" + uuid.uuid4().hex[:12]
                self.engine.kv_set(KV_RUNNER_ID, rid)
            self._runner_id = rid
        return self._runner_id

    @property
    def cursor(self) -> int:
        """Highest ``cmd_id`` fully handled for this hub (persisted)."""
        try:
            return max(0, int(self.engine.kv_get(self._cursor_key) or 0))
        except ValueError:
            return 0

    def _set_cursor(self, cmd_id: int) -> None:
        self.engine.kv_set(self._cursor_key, str(int(cmd_id)))

    @property
    def busy(self) -> bool:
        """What polls send as ``busy``: a glm unit is running (or waiting for the shared
        glm slot), or glm work is queued for the glm worker (a spec draft, a digest or
        re-score, a pending batch of a scoring search). Read from the local DB, so it
        holds between two units, before the glm worker has started (the first poll)
        and while the worker sleeps. False while stopping and in ``--once`` (no glm
        worker runs). The hub answers a busy runner's polls within about 5 s."""
        if self.engine.busy:
            return True
        if self._once or self._stopping.is_set():
            return False
        return self.engine.has_glm_work()

    def outbox_count(self) -> int:
        """Events waiting for the hub (for log lines)."""
        return store.outbox_count(self.engine._conn())   # this thread's engine connection

    def pending_uploads(self) -> dict[str, dict]:
        return _uploads(self.engine.kv_get(KV_UPLOADS))

    # -------------------------------------------------------------- engine callbacks
    def _on_event(self, ev: dict) -> None:
        self._wake.set()                       # the event is already in the outbox

    def _on_digest(self, paper_id: str, res: dict, conn: Optional[sqlite3.Connection] = None
                   ) -> None:
        """Queue a finished digest for upload (glm thread). Stored in ``live_kv``;
        the engine calls this inside the transaction that marks the digest job done
        (``conn``), so the job is never done without its upload queued, and the
        queue survives hub outages and restarts."""
        digest = res.get("digest") if isinstance(res, dict) else None
        if not isinstance(digest, dict):
            self._log(f"digest of {paper_id} is not an object; not uploaded")
            return
        meta = dict(res.get("meta") or {}) if isinstance(res.get("meta"), dict) else {}
        if res.get("level") in ("fulltext", "abstract"):
            meta.setdefault("level", res["level"])
        payload = json.loads(json.dumps({"digest": digest, "meta": meta}, default=str))
        if conn is None:
            with self.engine.transaction() as (c, _emit):
                _queue_upload(c, paper_id, payload)
        else:
            _queue_upload(conn, paper_id, payload)     # the engine holds its lock
        self._wake.set()

    # -------------------------------------------------------------- transport pieces
    def startup(self) -> list[str]:
        """Runner id + :meth:`Engine.resume` (re-queue interrupted work, announce the
        unfinished searches' statuses)."""
        _ = self.runner_id
        return self.engine.resume()

    def clamp_poll_ms(self, value: Any) -> int:
        lo, hi = CFG.live.poll_ms_min, CFG.live.poll_ms_max
        try:
            ms = int(value)
        except (TypeError, ValueError):
            ms = DEFAULT_POLL_MS
        if ms <= 0:
            ms = DEFAULT_POLL_MS
        return max(lo, min(hi, ms))

    def _stored_hub_id(self) -> Optional[str]:
        """The hub_id last seen from this hub URL (``live_kv``), or None."""
        if self._hub_id is None:
            self._hub_id = _hub_id(self.engine.kv_get(self._hub_id_key))
        return self._hub_id

    @staticmethod
    def _hub_reset(resp: dict, after: int, known: Optional[str],
                   hub_id: Optional[str]) -> Optional[str]:
        """Why the hub looks reset (it lost its storage: a new Durable Object, a wiped
        `wrangler dev` state, so its commands start again at 1), or None."""
        if known and hub_id and hub_id != known:
            return "hub state looks reset (its hub_id changed)"
        max_cmd = resp.get("max_cmd_id")
        if isinstance(max_cmd, int) and not isinstance(max_cmd, bool) and 0 <= max_cmd < after:
            # command ids never restart on a hub
            return f"hub state looks reset (cursor {after} > max_cmd_id {max_cmd})"
        return None

    def _reset_cursor(self, why: str, hub_id: Optional[str]) -> None:
        """The hub was reset: stop its old searches, then cursor 0 and its new hub_id
        (none from an older hub: the old one is forgotten, it belongs to the lost
        storage)."""
        self._log(f"{why}: resetting the command cursor")
        # the old hub's searches are not on the new one: nobody can see or control them
        # any more, so they stop using glm (their local results are kept). Stopped first:
        # if this process dies before the cursor is written, the reset is seen again.
        self._stop_searches(None, RESET_REASON, "of the old hub")
        with self.engine.transaction() as (conn, _emit):
            store.kv_set(conn, self._cursor_key, "0")
            store.kv_set(conn, self._hub_id_key, hub_id)
        self._hub_id = hub_id
        self._cmd_failures.clear()

    def _stop_searches(self, ids: Optional[list[str]], reason: str, what: str) -> None:
        """Stop this hub URL's unfinished searches (``ids``, or all when None)."""
        stopped = self.engine.stop_orphans(ids, reason=reason)
        if stopped:
            self._log(f"stopped {len(stopped)} search(es) {what}: "
                      f"{', '.join(stopped[:10])}" + (" ..." if len(stopped) > 10 else ""))

    def poll_once(self, *, retries: Optional[int] = None) -> int:
        """One poll: handle new commands in ``cmd_id`` order, persisting the cursor
        after each. Returns the next poll interval in ms (clamped)."""
        after = self.cursor
        known = self._stored_hub_id()
        resp = self.client.poll(self.runner_id, self.version, self.busy, after,
                                hub_id=known, retries=retries)
        hub_id = _hub_id(resp.get("hub_id"))
        why = self._hub_reset(resp, after, known, hub_id)
        if why is not None:
            # the answer's commands are the new hub's, cut at the old cursor: discarded;
            # the next poll (cursor 0) gets them all (the hub acknowledged nothing,
            # since this poll carried another hub's id or a cursor above its ids)
            self._reset_cursor(why, hub_id)
            return CFG.live.poll_ms_min        # fetch the new hub's commands at once
        if hub_id and hub_id != known:
            self.engine.kv_set(self._hub_id_key, hub_id)     # first time this hub sends one
            self._hub_id = hub_id
        raw = resp.get("commands")
        commands = [c for c in (raw if isinstance(raw, list) else [])
                    if isinstance(c, dict) and isinstance(c.get("cmd_id"), int)
                    and not isinstance(c.get("cmd_id"), bool)]
        if isinstance(raw, list) and len(commands) != len(raw):
            self._log(f"ignored {len(raw) - len(commands)} malformed command(s) from the hub")
        cursor = self.cursor
        for cmd in sorted(commands, key=lambda c: c["cmd_id"]):
            cid = cmd["cmd_id"]
            if cid <= cursor:
                continue                       # re-delivered: already handled
            try:
                self.engine.handle_command(cmd)
            except Exception as e:  # noqa: BLE001 - e.g. a locked DB; retried next poll
                n = self._cmd_failures.get(cid, 0) + 1
                self._cmd_failures[cid] = n
                if n < MAX_COMMAND_FAILURES:
                    self._log(f"command {cid} ({cmd.get('kind')}) failed ({_reason(e)}); "
                              "retrying on the next poll")
                    return CFG.live.poll_ms_min
                self._log(f"command {cid} ({cmd.get('kind')}) failed {n}x; skipping it: "
                          f"{_reason(e)}")
            self._cmd_failures.pop(cid, None)
            self._set_cursor(cid)
            cursor = cid
        max_cmd = resp.get("max_cmd_id")
        if isinstance(raw, list) and not raw and isinstance(max_cmd, int) \
                and not isinstance(max_cmd, bool) and max_cmd > cursor:
            # No command above max(after_cmd, the hub's acknowledged id): every command up
            # to max_cmd_id was handled, here or by a runner database before this one (a
            # fresh database starts at 0). Taking it as the cursor lets the next poll ask
            # for the searches those commands created (open_ids) and acknowledges nothing
            # new. Not after a reset (returned above) nor a malformed answer.
            self._set_cursor(max_cmd)
        self._report_lost(resp.get("open_ids"))
        if len(commands) >= COMMANDS_PER_POLL:
            return CFG.live.poll_ms_min        # a full page: more are waiting
        return self.clamp_poll_ms(resp.get("poll_ms"))

    def _report_lost(self, raw: Any) -> None:
        """``open_ids`` of a poll answer handled as usual (never one discarded as a hub
        reset): searches the hub shows as unfinished whose ``search.create`` was at or
        below this poll's cursor. Each one this runner has no record of gets the lost
        event (once per process)."""
        if not isinstance(raw, list):
            return                             # an older hub
        ids = [x for x in raw[:MAX_OPEN_IDS] if isinstance(x, str) and SEARCH_ID_RE.fullmatch(x)]
        lost = self.engine.report_lost(ids) if ids else []
        if lost:
            self._log(f"the hub shows {len(lost)} unfinished search(es) this runner has no "
                      f"record of (its database was reset or replaced?); marked lost: "
                      f"{', '.join(lost[:10])}" + (" ..." if len(lost) > 10 else ""))

    def upload_digests(self, *, retries: Optional[int] = None,
                       timeout: Optional[float] = None) -> int:
        """PUT every pending digest; returns how many the hub stored. A digest the
        hub refuses (400/404/413) is dropped with a log line and reported to the hub
        as ``digest_status`` failed (else it would show "digesting" for ever)."""
        n = 0
        for pid, payload in self.pending_uploads().items():
            if self._abandon.is_set():
                break                              # still queued for the next start
            refused: Optional[HubRequestError] = None
            try:
                self.client.put_digest(pid, payload.get("digest") or {},
                                       payload.get("meta") or {}, retries=retries,
                                       timeout=timeout)
                n += 1
            except HubRequestError as e:
                if e.status not in (400, 404, 413):
                    raise
                refused = e
                self._log(f"hub refused the digest of {pid}; dropped: {e}")
            with self.engine.transaction() as (conn, emit):
                pending = _uploads(store.kv_get(conn, KV_UPLOADS))
                if pending.get(pid) == payload:   # not replaced by a newer digest meanwhile
                    pending.pop(pid)
                    store.kv_set(conn, KV_UPLOADS, json.dumps(pending, ensure_ascii=False))
                if refused is not None:
                    emit(None, "digest_status", {
                        "paper_id": pid, "status": "failed",
                        "reason": f"the hub refused the digest upload: {refused}"[:300]})
        return n

    def flush_events(self, *, retries: Optional[int] = None,
                     timeout: Optional[float] = None) -> int:
        """Deliver the outbox in order; returns the number of events delivered.
        Raises :class:`HubError` (the rest stays in the outbox) on failure."""
        sent = 0
        while not self._abandon.is_set():
            pending = self.engine.outbox_pending(limit=self.events_per_call)
            if not pending:
                break
            sent += self._send_events(self._fit(pending), retries, timeout)
        return sent

    def _fit(self, events: list[dict]) -> list[dict]:
        """The longest prefix under the per-call byte budget (at least one event)."""
        out, size = [], 2
        for ev in events:
            n = len(json.dumps(_wire(ev), ensure_ascii=False, default=str).encode("utf-8")) + 1
            if out and size + n > self.events_bytes_per_call:
                break
            out.append(ev)
            size += n
        return out

    def _send_events(self, events: list[dict], retries: Optional[int] = None,
                     timeout: Optional[float] = None) -> int:
        """Send ``events`` (consecutive outbox rows) and ack them. When the hub
        rejects the call as invalid, halve it to find and drop the bad event(s);
        every delivered part is acked at once, so nothing is sent twice."""
        good = [ev for ev in events if isinstance(ev.get("data"), dict) and ev.get("type")]
        for ev in events:
            if ev not in good:
                self._log(f"dropping event {ev.get('seq')} ({ev.get('type')}): no data object")
        resp: Any = None
        try:
            if good:
                resp = self.client.post_events([_wire(ev) for ev in good],
                                               runner_id=self.runner_id, retries=retries,
                                               timeout=timeout)
        except HubRequestError as e:
            if e.status not in (400, 413):
                raise
            if len(events) > 1:
                mid = len(events) // 2
                return (self._send_events(events[:mid], retries, timeout)
                        + self._send_events(events[mid:], retries, timeout))
            self._log(f"hub rejected event {events[0].get('seq')} ({events[0].get('type')}); "
                      f"dropped: {e}")
            good = []
        self.engine.outbox_ack(events[-1]["seq"])
        self._stop_unknown(resp)
        return len(good)

    def _stop_unknown(self, resp: Any) -> None:
        """The hub answered events with ``ignored_ids``: searches it does not have
        (deleted there, or the hub was reset). Stop the local copies so they stop
        using glm; the stop is a no-op for searches already finished."""
        raw = resp.get("ignored_ids") if isinstance(resp, dict) else None
        if not isinstance(raw, list):
            return
        ids = [x for x in raw[:MAX_IGNORED_IDS] if isinstance(x, str) and x]
        if ids:
            self._stop_searches(ids, UNKNOWN_REASON, "the hub no longer has")

    def first_poll(self) -> None:
        """Poll in the caller's thread before :meth:`start` (fails fast on a wrong
        token or URL) and schedule the transport's next poll after it. One attempt:
        an unreachable hub is the transport thread's job (it backs off)."""
        self._next_poll = time.monotonic() + self.poll_once(retries=1) / 1000.0

    def run_once(self) -> dict:
        """``pm live serve --once``: start-up, one poll, the fast (no-glm) jobs,
        digest uploads and an outbox flush. Raises :class:`HubError`."""
        self._once = True                     # no glm worker runs: polls are not busy
        resumed = self.startup()
        self.poll_once()
        fast = self.engine.run_keyword_jobs()
        uploaded = self.upload_digests()
        sent = self.flush_events()
        return {"resumed": len(resumed), "fast_jobs": fast, "uploaded": uploaded,
                "events": sent, "cursor": self.cursor}

    # -------------------------------------------------------------- threads
    def start(self) -> None:
        """Start the transport, fast and glm threads (call :meth:`startup` first)."""
        self._glm_thread = threading.Thread(target=self._glm_loop, name="live-glm", daemon=True)
        self._threads = [
            threading.Thread(target=self._fast_loop, name="live-fast", daemon=True),
            self._glm_thread,
            threading.Thread(target=self._transport_loop, name="live-transport", daemon=True),
        ]
        for t in self._threads:
            t.start()

    def request_stop(self, *, abandon: bool = False) -> None:
        """Stop taking new work; ``abandon`` = do not wait for the glm unit in flight
        and send nothing more (the outbox is kept for the next start)."""
        now = time.monotonic()
        if self._stop_at is None:
            self._stop_at = now
        if abandon:
            if self._abandon_at is None:
                self._abandon_at = now
            self._abandon.set()
        self._stopping.set()
        self.engine.fast_wake.set()
        self.engine.glm_wake.set()
        self._wake.set()

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        """True once the transport has finished (after a stop or a fatal error)."""
        return self._done.wait(timeout)

    def abandon_expired(self) -> bool:
        """An abandoning stop was asked ``ABANDON_EXIT_S`` ago and the transport is
        still busy (a hub request that hangs): the process may exit without it.
        Nothing is lost: the outbox, the cursor and every search are in the local DB."""
        return self._abandon_at is not None and \
            time.monotonic() - self._abandon_at >= ABANDON_EXIT_S

    def _glm_loop(self) -> None:
        try:
            while not self._stopping.is_set():
                self.engine.glm_wake.clear()
                try:
                    ran = self.engine.run_one_glm_task()
                except Exception as e:  # noqa: BLE001 - glm errors are caught inside; DB trouble
                    self._log(f"glm worker error: {_reason(e)}; retrying in 10 s")
                    ran = False
                    self._stopping.wait(10.0)
                if not ran:
                    self.engine.glm_wake.wait(self.idle_s)
        finally:
            self.engine.close()
            self._wake.set()

    def _fast_loop(self) -> None:
        try:
            while not self._stopping.is_set():
                self.engine.fast_wake.clear()
                try:
                    n = self.engine.run_keyword_jobs()
                except Exception as e:  # noqa: BLE001
                    self._log(f"keyword/plan worker error: {_reason(e)}; retrying in 10 s")
                    n = 0
                    self._stopping.wait(10.0)
                if n == 0:
                    self.engine.fast_wake.wait(self.idle_s)
        finally:
            self.engine.close()

    def _transport_loop(self) -> None:
        deadline: Optional[float] = None
        try:
            while True:
                if self._stopping.is_set():
                    now = time.monotonic()
                    if deadline is None:
                        # from the stop request, not from when this thread saw it (it may
                        # have been inside a slow hub request)
                        deadline = (self._stop_at if self._stop_at is not None else now) \
                            + self.grace_s
                    glm_alive = self._glm_thread is not None and self._glm_thread.is_alive()
                    if not glm_alive:
                        break
                    if self._abandon.is_set() or now >= deadline:
                        self._log("abandoning the glm unit in flight (it is run again on the "
                                  "next start)")
                        break
                if self.fatal is None:
                    self._transport_step(polling=not self._stopping.is_set())
                self._idle()
        except Exception as e:  # noqa: BLE001 - never die silently
            self.fatal = self.fatal or f"transport crashed: {_reason(e)}"
            self._log(self.fatal)
            self.request_stop()
        finally:
            try:
                if self.fatal is None and not self._abandon.is_set():
                    self._final_flush()
            finally:
                self.engine.close()
                self._done.set()

    def _transport_step(self, *, polling: bool = True) -> None:
        now = time.monotonic()
        if now < self._retry_at:
            return
        # while stopping the client gives each request one short attempt (STOP_TIMEOUT_S),
        # decided when the request starts: a stop during this step's poll also covers the
        # uploads and event chunks after it
        try:
            if polling and now >= self._next_poll:
                ms = self.poll_once()
                self._next_poll = time.monotonic() + ms / 1000.0
            self.upload_digests()
            self.flush_events()
        except HubAuthError as e:
            self.fatal = str(e)
            self._log(f"stopping: {e}")
            self.request_stop()
            return
        except HubError as e:
            self._hub_failed(e)
            return
        except sqlite3.Error as e:
            self._db_failed(e)
            return
        self._hub_ok()

    def _backoff_step(self) -> float:
        lo, hi = CFG.live.poll_ms_min / 1000.0, CFG.live.poll_ms_max / 1000.0
        self._backoff = min(hi, max(lo, self._backoff * 2 or lo))
        self._retry_at = time.monotonic() + self._backoff
        return self._backoff

    def _db_failed(self, e: sqlite3.Error) -> None:
        """A local DB error in the transport (e.g. "database is locked" past the busy
        timeout, an I/O error): back off and retry like a hub outage; never fatal.
        Nothing is lost: a command whose cursor was not saved is delivered again
        (handling is idempotent) and events stay in the outbox."""
        wait = self._backoff_step()
        now = time.monotonic()
        if now - self._db_logged >= ERROR_LOG_EVERY_S:
            self._db_logged = now
            self._log(f"local database error ({_reason(e)}); retrying in {wait:.0f}s")

    def _hub_failed(self, e: HubError) -> None:
        self._backoff_step()
        now = time.monotonic()
        if self._down_since is None:
            self._down_since = now
            self._down_logged = now
            self._log(f"hub unreachable ({e}); retrying, events stay in the local outbox")
        elif now - self._down_logged >= ERROR_LOG_EVERY_S:
            self._down_logged = now
            self._log(f"hub still unreachable after {now - self._down_since:.0f}s "
                      f"({self._outbox_count_text()} events waiting): {e}")

    def _hub_ok(self) -> None:
        if self._down_since is not None:
            self._log(f"hub reachable again after {time.monotonic() - self._down_since:.0f}s")
        self._down_since = None
        self._backoff = 0.0
        self._retry_at = 0.0

    def _idle(self) -> None:
        """Sleep until the next poll / retry, or until new events or a stop. While
        stopping there is no next poll: wake up every STOPPING_IDLE_S (or when the glm
        worker ends) to check the grace period, never in a busy loop."""
        now = time.monotonic()
        until = max(self._next_poll, self._retry_at)
        timeout = max(0.0, until - now)
        if self._stopping.is_set():
            timeout = STOPPING_IDLE_S
        woke = self._wake.wait(timeout)
        if woke and self.debounce_s > 0 and not self._stopping.is_set():
            time.sleep(self.debounce_s)        # let a burst of events gather into one call
        self._wake.clear()

    def _outbox_count_text(self) -> str:
        try:
            return str(self.outbox_count())
        except sqlite3.Error:
            return "?"

    def _final_flush(self) -> None:
        # One short attempt per call, none when the hub is known to be down: a stop must
        # not outlast a service manager's stop timeout. The outbox keeps what is left.
        if self._down_since is not None:
            self._log(f"hub unreachable; {self._outbox_count_text()} event(s) stay in the "
                      "outbox for the next start")
            return
        try:
            self.upload_digests(retries=1, timeout=STOP_TIMEOUT_S)
            self.flush_events(retries=1, timeout=STOP_TIMEOUT_S)
        except (HubError, sqlite3.Error) as e:
            self._log(f"could not deliver every event before exit ({e}); "
                      f"{self._outbox_count_text()} stay in the outbox for the next start")


def _hub_id(v: Any) -> Optional[str]:
    """A usable hub_id (what the hub accepts back: 1..64 of A-Z a-z 0-9 -), else None."""
    return v if isinstance(v, str) and HUB_ID_RE.fullmatch(v) else None


def _uploads(raw: Optional[str]) -> dict[str, dict]:
    """The pending digest uploads stored under ``KV_UPLOADS``."""
    try:
        v = json.loads(raw or "{}")
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def _queue_upload(conn: sqlite3.Connection, paper_id: str, payload: dict) -> None:
    """Add (or replace) one pending upload; the caller holds the engine's transaction."""
    pending = _uploads(store.kv_get(conn, KV_UPLOADS))
    pending[paper_id] = payload
    store.kv_set(conn, KV_UPLOADS, json.dumps(pending, ensure_ascii=False))


def _wire(ev: dict) -> dict:
    """An outbox row as the hub's RunnerEventsRequest item (the hub stamps ts/seq).
    ``rseq`` is the outbox seq (AUTOINCREMENT: strictly increasing, never reused),
    the key of the hub's per-runner duplicate check."""
    return {"rseq": ev.get("seq"), "search_id": ev.get("search_id"), "type": ev.get("type"),
            "data": ev.get("data")}


# ------------------------------------------------------------------ CLI entry
class RunnerLocked(RuntimeError):
    """Another ``pm live serve`` holds the lock for this storage root."""


class _SingleRunner:
    """One ``pm live serve`` per storage root (an flock on a file next to the DB)."""

    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def __enter__(self) -> "_SingleRunner":
        try:
            import fcntl
        except ImportError:  # pragma: no cover - non-POSIX
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            raise RunnerLocked(f"another `pm live serve` is already running for this database "
                               f"(lock {self.path})") from None
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        self._fh = fh
        return self

    def __exit__(self, *exc) -> bool:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
        return False


def lock_path() -> Path:
    return CFG.storage_root / "live-runner.lock"


def make_client(hub: Optional[str] = None) -> HubClient:
    """Client from ``--hub`` / ``[live].hub_url`` and ``[live].runner_token``.
    Raises :class:`HubConfigError` with a helpful message when either is missing."""
    return HubClient(hub_base(hub if hub else CFG.live.hub_url), CFG.live.runner_token)


def serve(hub: Optional[str] = None, *, once: bool = False, dry_llm: bool = False,
          client: Optional[HubClient] = None, log: Optional[Callable[[str], None]] = None) -> int:
    """``pm live serve``. Returns the process exit code (0 ok, 1 hub/runtime
    error, 2 configuration missing)."""
    say = log or _stderr
    try:
        client = client or make_client(hub)
    except HubConfigError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    glm = None
    version = __version__
    if dry_llm:
        from . import fake
        glm = fake.functions(delay=0.0 if once else DRY_LLM_DELAY_S)
        version = f"{__version__}+dry-llm"
        bar = "!" * 78
        print(f"{bar}\n!! --dry-llm: glm is replaced by a deterministic FAKE. Every spec, "
              "score and\n!! digest this runner sends to the hub is MEANINGLESS (testing only)."
              f"\n{bar}", file=sys.stderr, flush=True)
    elif not CFG.ollama.api_key:
        say("warning: no Ollama API key ([ollama].api_key / OLLAMA_API_KEY); every glm task "
            "will fail until it is set")
    if CFG.ollama.max_concurrency != 1:
        say(f"warning: [ollama].max_concurrency = {CFG.ollama.max_concurrency}; live search "
            "expects 1 (one glm request at a time across all papermine processes)")
    if CFG.live.poll_ms_max >= HUB_ONLINE_WINDOW_MS:
        say(f"warning: [live].poll_ms_max = {CFG.live.poll_ms_max} ms; the hub shows the runner "
            "offline after 45 s without a poll")
    try:
        with _SingleRunner(lock_path()):
            runner = Runner(client, glm=glm, version=version, log=say)
            try:
                return _serve_locked(runner, once=once, say=say)
            finally:
                runner.engine.close()
    except RunnerLocked as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def _serve_locked(runner: Runner, *, once: bool, say: Callable[[str], None]) -> int:
    from ..llm.ollama import OllamaError

    think = CFG.live.think
    say(f"hub {runner.client.base_url} · runner {runner.runner_id} · papermine {runner.version} "
        f"· glm {CFG.models.screen} think={think} (one slot)")
    if once:
        try:
            st = runner.run_once()
        except HubError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        except OllamaError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        say(f"--once: resumed {st['resumed']} search(es), {st['fast_jobs']} keyword/plan job(s), "
            f"{st['uploaded']} digest(s) uploaded, {st['events']} event(s) delivered, "
            f"cursor {st['cursor']} (glm work runs only in the long-running mode)")
        return 0
    previous = _install_signals(runner, say)
    try:
        return _run_threads(runner, say)
    finally:
        for sig, h in previous.items():
            signal.signal(sig, h)


def _run_threads(runner: Runner, say: Callable[[str], None]) -> int:
    resumed = runner.startup()
    if resumed:
        say(f"resuming {len(resumed)} unfinished search(es): {', '.join(resumed[:10])}"
            + (" ..." if len(resumed) > 10 else ""))
    # First poll in the foreground: a wrong token or hub URL fails fast and clearly.
    try:
        runner.first_poll()
    except (HubAuthError, HubRequestError, HubProtocolError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except HubError as e:
        say(f"hub not reachable yet ({e}); working locally and retrying")
    runner.start()
    say("running; Ctrl-C (or SIGTERM) stops after the glm call in flight, a second one at once")
    while not runner.wait(0.5):
        if runner.abandon_expired():
            # the transport is stuck in a hub request; everything it has not sent is in
            # the local DB (outbox, cursor, searches), so exiting loses nothing
            say("exiting without waiting for the hub request in flight; undelivered "
                "events stay in the local outbox")
            break
    if runner.fatal:
        print(f"Error: {runner.fatal}", file=sys.stderr)
        return 1
    say("stopped")
    return 0


def _install_signals(runner: Runner, say: Callable[[str], None]) -> dict:
    """SIGINT/SIGTERM -> graceful stop (second one: abandon). Returns the previous
    handlers so the caller can restore them."""
    if threading.current_thread() is not threading.main_thread():
        return {}                               # tests drive request_stop() themselves

    def handler(signum, frame):  # noqa: ARG001
        if runner.stopping:
            say("second signal: exiting without waiting for the glm call")
            runner.request_stop(abandon=True)
        else:
            say(f"{signal.Signals(signum).name}: finishing the glm call in flight, flushing "
                "events, then exiting (signal again to exit at once)")
            runner.request_stop()

    previous = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    for s in previous:
        signal.signal(s, handler)
    return previous
