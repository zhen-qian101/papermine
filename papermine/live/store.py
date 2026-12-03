"""Local SQLite tables of live topic search (own DDL; ``store/db.py`` is untouched).

The runner's source of truth: searches survive restarts and continue at the
first unfinished batch (docs/live-search.md §3, §5).

live_searches      one row per search: query, mode, status, spec (JSON), seed,
                   quick-batch limit, keyword list, error, timestamps, and the
                   ``origin`` that owns it ('hub' = created through the Worker,
                   'local' = ``pm live search``) so a runner never runs CLI searches;
                   ``hub`` = the hub origin URL a hub search came from (one DB may
                   serve several hubs; NULL for local searches and for searches made
                   before the column existed)
live_plan          the stored reading plan: one row per batch (kind, wave, ids,
                   input 'abstract'|'title', status 'pending'|'done', attempts)
live_scores        glm verdicts with score >= 1 (a paper of a done batch without a
                   row scored 0), plus the digest re-score (``digest_score`` NULL with
                   a ``digest_why``: glm gave no usable score from the digest);
                   ``batch_no`` is NULL for a paper that only has a digest re-score
live_outbox        events not yet delivered to the hub (seq = event order; AUTOINCREMENT,
                   so a seq is never reused: the hub's duplicate check keys on it, rseq)
live_kv            small runner state (command cursor and hub_id per hub URL, runner
                   id, pending digest uploads)
live_digest_jobs   on-demand digest queue (+ follow-up re-score within a search)

Helpers never commit; callers own transactions. Timestamps are ISO-8601 UTC
strings (``...Z``); ``finished_ts`` columns are epoch seconds for rate maths.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

DDL = """
CREATE TABLE IF NOT EXISTS live_searches (
    id TEXT PRIMARY KEY,
    origin TEXT NOT NULL DEFAULT 'hub',
    query TEXT NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    prev_status TEXT,
    spec TEXT,
    spec_hash TEXT,
    spec_seconds REAL,
    seed INTEGER NOT NULL,
    quick_batches INTEGER,
    can_continue INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    fail_streak INTEGER NOT NULL DEFAULT 0,
    keyword_ids TEXT,
    keyword_total INTEGER,
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    started TEXT,
    finished TEXT,
    hub TEXT
);
CREATE INDEX IF NOT EXISTS idx_live_searches_status ON live_searches(origin, status);
CREATE TABLE IF NOT EXISTS live_plan (
    search_id TEXT NOT NULL,
    batch_no INTEGER NOT NULL,
    kind TEXT NOT NULL,
    wave TEXT NOT NULL,
    input TEXT NOT NULL,
    paper_ids TEXT NOT NULL,
    n INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    seconds REAL,
    n_relevant INTEGER,
    finished TEXT,
    finished_ts REAL,
    PRIMARY KEY (search_id, batch_no)
);
CREATE TABLE IF NOT EXISTS live_scores (
    search_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    batch_no INTEGER,
    input TEXT,
    score INTEGER NOT NULL DEFAULT 0,
    variants TEXT NOT NULL DEFAULT '[]',
    why TEXT NOT NULL DEFAULT '',
    digest_score INTEGER,
    digest_why TEXT,
    updated TEXT NOT NULL,
    PRIMARY KEY (search_id, paper_id)
);
CREATE TABLE IF NOT EXISTS live_outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    search_id TEXT,
    type TEXT NOT NULL,
    data TEXT NOT NULL,
    ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS live_kv (
    k TEXT PRIMARY KEY,
    v TEXT
);
CREATE TABLE IF NOT EXISTS live_digest_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id TEXT NOT NULL,
    search_id TEXT,
    origin TEXT NOT NULL DEFAULT 'hub',
    status TEXT NOT NULL DEFAULT 'queued',
    level TEXT,
    reason TEXT,
    seconds REAL,
    digest_text TEXT,
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_live_digest_status ON live_digest_jobs(origin, status);
"""

# Digest job states: queued -> running -> (rescore ->) done | failed.
# 'rescore' = digested inside a search, waiting for the batched glm re-score.
DIGEST_OPEN = ("queued", "running", "rescore")


# Columns added after the first release: (table, column, declaration). A database made
# before them gets them with ALTER TABLE ... ADD COLUMN (existing rows: NULL).
_ADDED_COLUMNS = (("live_searches", "hub", "TEXT"),)


def ensure_tables(conn: sqlite3.Connection) -> None:
    """Create the live tables if missing and add newer columns to older tables
    (idempotent, commits)."""
    conn.executescript(DDL)
    for table, column, decl in _ADDED_COLUMNS:
        if column in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():   # another process added it first
                raise
    conn.commit()


# ------------------------------------------------------------------ utils
def now_iso(ts: Optional[float] = None) -> str:
    t = time.time() if ts is None else ts
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _loads(s: Optional[str], default: Any) -> Any:
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default


def _row(r: Optional[sqlite3.Row]) -> Optional[dict]:
    return dict(r) if r is not None else None


# ------------------------------------------------------------------ searches
def insert_search(conn, sid: str, *, query: str, mode: str, origin: str, seed: int,
                  quick_batches: Optional[int], status: str = "keyword",
                  hub: Optional[str] = None, ts: Optional[float] = None) -> None:
    now = now_iso(ts)
    conn.execute(
        """INSERT INTO live_searches (id, origin, query, mode, status, seed, quick_batches,
                                      created, updated, hub)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (sid, origin, query, mode, status, int(seed), quick_batches, now, now, hub))


def get_search(conn, sid: str) -> Optional[dict]:
    """Decoded search row (spec and keyword_ids parsed) or None."""
    d = _row(conn.execute("SELECT * FROM live_searches WHERE id = ?", (sid,)).fetchone())
    if d is None:
        return None
    d["spec"] = _loads(d.get("spec"), None)
    d["keyword_ids"] = _loads(d.get("keyword_ids"), [])
    d["can_continue"] = bool(d.get("can_continue"))
    return d


def search_exists(conn, sid: str) -> bool:
    """A ``live_searches`` row with this id (any origin)."""
    return conn.execute("SELECT 1 FROM live_searches WHERE id = ?", (sid,)).fetchone() is not None


def update_search(conn, sid: str, *, ts: Optional[float] = None, **fields) -> None:
    """Set columns (``spec``/``keyword_ids`` are JSON-encoded); bumps ``updated``."""
    if not fields:
        return
    vals = dict(fields)
    for k in ("spec", "keyword_ids"):
        if k in vals and vals[k] is not None:
            vals[k] = _dumps(vals[k])
    if "can_continue" in vals:
        vals["can_continue"] = 1 if vals["can_continue"] else 0
    vals["updated"] = now_iso(ts)
    sets = ", ".join(f"{c} = ?" for c in vals)
    conn.execute(f"UPDATE live_searches SET {sets} WHERE id = ?", (*vals.values(), sid))


def list_searches(conn, *, origin: Optional[str] = None,
                  statuses: Optional[Iterable[str]] = None,
                  limit: Optional[int] = None, oldest_first: bool = False) -> list[dict]:
    sql, args = "SELECT id FROM live_searches WHERE 1=1", []
    if origin is not None:
        sql += " AND origin = ?"
        args.append(origin)
    if statuses is not None:
        st = list(statuses)
        sql += f" AND status IN ({','.join('?' * len(st))})"
        args += st
    sql += " ORDER BY created ASC, rowid ASC" if oldest_first else \
        " ORDER BY created DESC, rowid DESC"
    if limit is not None:
        sql += " LIMIT ?"
        args.append(int(limit))
    out = []
    for (sid,) in conn.execute(sql, args).fetchall():
        d = get_search(conn, sid)
        if d is not None:
            out.append(d)
    return out


def delete_search(conn, sid: str) -> None:
    """Remove a search with its plan, scores and open digest re-scores."""
    conn.execute("DELETE FROM live_scores WHERE search_id = ?", (sid,))
    conn.execute("DELETE FROM live_plan WHERE search_id = ?", (sid,))
    conn.execute("DELETE FROM live_searches WHERE id = ?", (sid,))
    # Digests themselves are shared across searches: keep queued digests, but
    # drop the search link so no re-score runs against a deleted spec.
    conn.execute("UPDATE live_digest_jobs SET search_id = NULL WHERE search_id = ?", (sid,))
    conn.execute("UPDATE live_digest_jobs SET status = 'done' "
                 "WHERE search_id IS NULL AND status = 'rescore'")


def prune_searches(conn, *, origin: str, keep: int) -> list[str]:
    """Delete finished (done/stopped/failed) searches of ``origin`` older than the
    newest ``keep``; active and paused ones are never pruned. Returns the ids."""
    rows = conn.execute("SELECT id, status FROM live_searches WHERE origin = ? "
                        "ORDER BY created DESC, rowid DESC", (origin,)).fetchall()
    victims = [r[0] for r in rows[max(0, keep):] if r[1] in ("done", "stopped", "failed")]
    for sid in victims:
        delete_search(conn, sid)
    return victims


# ------------------------------------------------------------------ plan
def insert_plan(conn, sid: str, batches: list[dict]) -> None:
    """Store a plan from :func:`papermine.live.plan.make_plan` (replaces any old one)."""
    conn.execute("DELETE FROM live_plan WHERE search_id = ?", (sid,))
    conn.executemany(
        """INSERT INTO live_plan (search_id, batch_no, kind, wave, input, paper_ids, n)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        [(sid, b["no"], b["kind"], b["wave"], "title" if b["kind"] == "title" else "abstract",
          _dumps(b["paper_ids"]), len(b["paper_ids"])) for b in batches])


def has_plan(conn, sid: str) -> bool:
    return conn.execute("SELECT 1 FROM live_plan WHERE search_id = ? LIMIT 1",
                        (sid,)).fetchone() is not None


def _decode_batch(r: Optional[sqlite3.Row]) -> Optional[dict]:
    d = _row(r)
    if d is not None:
        d["paper_ids"] = _loads(d["paper_ids"], [])
    return d


def get_batch(conn, sid: str, batch_no: int) -> Optional[dict]:
    return _decode_batch(conn.execute(
        "SELECT * FROM live_plan WHERE search_id = ? AND batch_no = ?",
        (sid, batch_no)).fetchone())


def next_pending_batch(conn, sid: str, *, max_no: Optional[int] = None) -> Optional[dict]:
    """First pending batch in plan order; batches that already failed go last
    (docs §5: a failed batch stays pending and is retried at the end)."""
    sql = "SELECT * FROM live_plan WHERE search_id = ? AND status = 'pending'"
    args: list[Any] = [sid]
    if max_no is not None:
        sql += " AND batch_no <= ?"
        args.append(max_no)
    sql += " ORDER BY (attempts > 0), batch_no LIMIT 1"
    return _decode_batch(conn.execute(sql, args).fetchone())


def count_pending(conn, sid: str, *, max_no: Optional[int] = None,
                  min_no: Optional[int] = None) -> int:
    sql = "SELECT COUNT(*) FROM live_plan WHERE search_id = ? AND status = 'pending'"
    args: list[Any] = [sid]
    if max_no is not None:
        sql += " AND batch_no <= ?"
        args.append(max_no)
    if min_no is not None:
        sql += " AND batch_no >= ?"
        args.append(min_no)
    return int(conn.execute(sql, args).fetchone()[0])


def mark_batch_done(conn, sid: str, batch_no: int, *, seconds: float, n_relevant: int,
                    ts: Optional[float] = None) -> None:
    t = time.time() if ts is None else ts
    conn.execute(
        """UPDATE live_plan SET status = 'done', seconds = ?, n_relevant = ?, error = NULL,
                  finished = ?, finished_ts = ?
           WHERE search_id = ? AND batch_no = ?""",
        (round(float(seconds), 3), int(n_relevant), now_iso(t), t, sid, batch_no))


def mark_batch_failed(conn, sid: str, batch_no: int, error: str) -> int:
    """Count a failed attempt (the batch stays pending); returns attempts so far."""
    conn.execute("UPDATE live_plan SET attempts = attempts + 1, error = ? "
                 "WHERE search_id = ? AND batch_no = ?", (error[:500], sid, batch_no))
    r = conn.execute("SELECT attempts FROM live_plan WHERE search_id = ? AND batch_no = ?",
                     (sid, batch_no)).fetchone()
    return int(r[0]) if r else 0


def plan_stats(conn, sid: str) -> dict:
    """Raw counts for Progress (see engine.progress)."""
    r = conn.execute(
        """SELECT COUNT(*), COALESCE(SUM(n), 0),
                  COALESCE(SUM(status = 'done'), 0),
                  COALESCE(SUM(CASE WHEN status = 'done' THEN n ELSE 0 END), 0),
                  COALESCE(SUM(status = 'pending' AND attempts > 0), 0),
                  COALESCE(SUM(CASE WHEN status = 'done' AND kind = 'random' THEN n ELSE 0 END), 0),
                  COALESCE(SUM(kind = 'title'), 0),
                  COALESCE(SUM(kind = 'random'), 0)
           FROM live_plan WHERE search_id = ?""", (sid,)).fetchone()
    return {"total_batches": r[0], "total_papers": r[1], "done_batches": r[2],
            "read_papers": r[3], "failed_batches": r[4], "random_read": r[5],
            "title_batches": r[6], "random_batches": r[7]}


def recent_batch_durations(conn, sid: str, *, since_ts: float, fallback: int = 5) -> list[float]:
    """Seconds of batches finished since ``since_ts`` (else the last ``fallback``)."""
    rows = conn.execute("SELECT seconds FROM live_plan WHERE search_id = ? AND status = 'done' "
                        "AND finished_ts >= ? AND seconds IS NOT NULL",
                        (sid, since_ts)).fetchall()
    if not rows:
        rows = conn.execute("SELECT seconds FROM live_plan WHERE search_id = ? AND status = 'done' "
                            "AND seconds IS NOT NULL ORDER BY finished_ts DESC LIMIT ?",
                            (sid, fallback)).fetchall()
    return [float(r[0]) for r in rows]


# ------------------------------------------------------------------ scores
def save_scores(conn, sid: str, batch_no: int, input_: str, rows: list[dict],
                ts: Optional[float] = None) -> None:
    """Upsert first-pass verdicts ``[{paper_id, score, variants, why}]`` (score >= 1).
    A digest re-score already stored for the paper is kept."""
    now = now_iso(ts)
    conn.executemany(
        """INSERT INTO live_scores (search_id, paper_id, batch_no, input, score, variants, why,
                                    updated)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(search_id, paper_id) DO UPDATE SET
               batch_no = excluded.batch_no, input = excluded.input, score = excluded.score,
               variants = excluded.variants, why = excluded.why, updated = excluded.updated""",
        [(sid, r["paper_id"], batch_no, input_, int(r["score"]), _dumps(r.get("variants") or []),
          r.get("why") or "", now) for r in rows])


def set_digest_score(conn, sid: str, pid: str, score: Optional[int], why: str,
                     ts: Optional[float] = None) -> None:
    """Store a digest re-score; ``score`` None = glm gave no usable score from the
    digest (``why`` says so; the first-pass score stands)."""
    conn.execute(
        """INSERT INTO live_scores (search_id, paper_id, score, digest_score, digest_why, updated)
           VALUES (?, ?, 0, ?, ?, ?)
           ON CONFLICT(search_id, paper_id) DO UPDATE SET
               digest_score = excluded.digest_score, digest_why = excluded.digest_why,
               updated = excluded.updated""",
        (sid, pid, None if score is None else int(score), why, now_iso(ts)))


def get_scores(conn, sid: str, *, min_score: int = 1) -> list[dict]:
    """Stored verdicts, best first (score desc, batch order)."""
    rows = conn.execute(
        """SELECT * FROM live_scores WHERE search_id = ? AND score >= ?
           ORDER BY score DESC, COALESCE(batch_no, 1e9), paper_id""",
        (sid, min_score)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["variants"] = _loads(d.get("variants"), [])
        out.append(d)
    return out


def relevant_counts(conn, sid: str) -> dict:
    """{"1": n, "2": n, "3": n} over first-pass verdicts, plus random-batch hits."""
    counts = {"1": 0, "2": 0, "3": 0}
    for s, n in conn.execute("SELECT score, COUNT(*) FROM live_scores WHERE search_id = ? "
                             "AND batch_no IS NOT NULL AND score >= 1 GROUP BY score", (sid,)):
        if str(s) in counts:
            counts[str(s)] = int(n)
    rnd = conn.execute(
        """SELECT COUNT(*) FROM live_scores s JOIN live_plan p
             ON p.search_id = s.search_id AND p.batch_no = s.batch_no
           WHERE s.search_id = ? AND s.score >= 1 AND p.kind = 'random'""", (sid,)).fetchone()[0]
    return {"relevant": counts, "random_relevant": int(rnd)}


# ------------------------------------------------------------------ outbox
def outbox_add(conn, search_id: Optional[str], type_: str, data: Any, ts: str) -> int:
    cur = conn.execute("INSERT INTO live_outbox (search_id, type, data, ts) VALUES (?, ?, ?, ?)",
                       (search_id, type_, _dumps(data), ts))
    return int(cur.lastrowid)


def outbox_pending(conn, *, limit: int = 200) -> list[dict]:
    """Oldest undelivered events: ``[{seq, search_id, type, data, ts}]``."""
    rows = conn.execute("SELECT * FROM live_outbox ORDER BY seq LIMIT ?", (int(limit),)).fetchall()
    return [{"seq": r["seq"], "search_id": r["search_id"], "type": r["type"],
             "data": _loads(r["data"], None), "ts": r["ts"]} for r in rows]


def outbox_ack(conn, upto_seq: int) -> int:
    """Delete delivered events with seq <= ``upto_seq``; returns rows removed."""
    return conn.execute("DELETE FROM live_outbox WHERE seq <= ?", (int(upto_seq),)).rowcount


def outbox_has_search(conn, sid: str) -> bool:
    """Undelivered events of this search are waiting in the outbox."""
    return conn.execute("SELECT 1 FROM live_outbox WHERE search_id = ? LIMIT 1",
                        (sid,)).fetchone() is not None


def outbox_count(conn) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM live_outbox").fetchone()[0])


# ------------------------------------------------------------------ kv
def kv_get(conn, key: str, default: Optional[str] = None) -> Optional[str]:
    r = conn.execute("SELECT v FROM live_kv WHERE k = ?", (key,)).fetchone()
    return r[0] if r is not None else default


def kv_set(conn, key: str, value: Optional[str]) -> None:
    conn.execute("INSERT INTO live_kv (k, v) VALUES (?, ?) "
                 "ON CONFLICT(k) DO UPDATE SET v = excluded.v", (key, value))


# ------------------------------------------------------------------ digest jobs
def add_digest_job(conn, pid: str, *, search_id: Optional[str], origin: str,
                   ts: Optional[float] = None) -> Optional[int]:
    """Queue a digest unless the same (paper, search) is already open; returns the id."""
    open_ = conn.execute(
        f"""SELECT id FROM live_digest_jobs WHERE paper_id = ? AND origin = ?
              AND status IN ({','.join('?' * len(DIGEST_OPEN))})
              AND COALESCE(search_id, '') = COALESCE(?, '')""",
        (pid, origin, *DIGEST_OPEN, search_id)).fetchone()
    if open_ is not None:
        return None
    now = now_iso(ts)
    cur = conn.execute("INSERT INTO live_digest_jobs (paper_id, search_id, origin, status, "
                       "created, updated) VALUES (?, ?, ?, 'queued', ?, ?)",
                       (pid, search_id, origin, now, now))
    return int(cur.lastrowid)


def next_digest_job(conn, *, origin: str) -> Optional[dict]:
    return _row(conn.execute("SELECT * FROM live_digest_jobs WHERE origin = ? "
                             "AND status = 'queued' ORDER BY id LIMIT 1", (origin,)).fetchone())


def get_digest_job(conn, job_id: int) -> Optional[dict]:
    return _row(conn.execute("SELECT * FROM live_digest_jobs WHERE id = ?", (job_id,)).fetchone())


def update_digest_job(conn, job_id: int, *, ts: Optional[float] = None, **fields) -> None:
    if not fields:
        return
    vals = dict(fields)
    vals["updated"] = now_iso(ts)
    sets = ", ".join(f"{c} = ?" for c in vals)
    conn.execute(f"UPDATE live_digest_jobs SET {sets} WHERE id = ?", (*vals.values(), job_id))


def digest_jobs(conn, *, origin: Optional[str] = None, search_id: Optional[str] = None,
                statuses: Optional[Iterable[str]] = None) -> list[dict]:
    sql, args = "SELECT * FROM live_digest_jobs WHERE 1=1", []
    if origin is not None:
        sql += " AND origin = ?"
        args.append(origin)
    if search_id is not None:
        sql += " AND search_id = ?"
        args.append(search_id)
    if statuses is not None:
        st = list(statuses)
        sql += f" AND status IN ({','.join('?' * len(st))})"
        args += st
    return [dict(r) for r in conn.execute(sql + " ORDER BY id", args).fetchall()]
