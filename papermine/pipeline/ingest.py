"""Venue metadata -> ``corpus`` table (SPEC §4).

``ingest(keys)`` pulls every record of each venue through
:func:`papermine.sources.venues.iter_records` *before* touching the database
(so no write transaction is held across network calls), then upserts in
batched transactions. Re-running is idempotent: unchanged records are skipped
(no FTS churn), changed ones are updated through ``db.upsert_corpus`` (which
keeps stored values for empty fields, so abstracts filled later by
``pm screen`` survive a re-ingest).
"""

from __future__ import annotations

import json
import time
from typing import Callable, Iterable, Optional

from ..sources import venues
from ..store import db

Log = Optional[Callable[[str], None]]

BATCH = 1000


def _noop(_msg: str) -> None:
    pass


def _empty(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or \
        (isinstance(v, (list, tuple, dict)) and len(v) == 0)


def _norm(v):
    """Comparable form of a corpus value (lists/dicts as canonical JSON)."""
    if isinstance(v, (list, tuple)):
        return json.dumps(list(v), ensure_ascii=False)
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    return v


def _changed(old: dict, rec: dict) -> bool:
    """Would ``db.upsert_corpus(rec)`` modify the stored row ``old``?"""
    for k, v in rec.items():
        if k not in db.CORPUS_COLS or k in ("id", "ingested_at", "updated_at") or _empty(v):
            continue
        if k == "ext":
            merged = dict(old.get("ext") or {})
            merged.update(v)
            if _norm(merged) != _norm(old.get("ext") or {}):
                return True
        elif _norm(v) != _norm(old.get(k)):
            return True
    return False


def resolve_keys(keys: Iterable[str]) -> list[str]:
    """Validate venue keys (order kept, duplicates dropped). Raises KeyError
    for an unknown key (the message names known non-existent editions)."""
    out: list[str] = []
    for k in keys:
        venues.get_venue(k)
        if k not in out:
            out.append(k)
    return out


def _write(conn, recs: list[dict]) -> dict:
    st = {"new": 0, "updated": 0, "unchanged": 0}
    for i in range(0, len(recs), BATCH):
        for rec in recs[i:i + BATCH]:
            old = db.get_corpus(conn, rec["id"])
            if old is None:
                st["new"] += 1
            elif _changed(old, rec):
                st["updated"] += 1
            else:
                st["unchanged"] += 1
                continue
            db.upsert_corpus(conn, rec)
        conn.commit()
    return st


def ingest_venue(conn, key: str, *, force: bool = False, log: Log = None) -> dict:
    """Ingest one venue. Returns ``{records, new, updated, unchanged,
    with_abstract, seconds}`` or ``{error, seconds}`` when its source is
    unavailable (nothing is written in that case)."""
    log = log or _noop
    t0 = time.monotonic()
    spec = venues.get_venue(key)
    log(f"{key}: fetching {spec.label} metadata ...")
    try:
        recs, seen = [], set()
        for rec in venues.iter_records(key, force=force):
            if not rec.get("id") or not rec.get("title") or rec["id"] in seen:
                continue
            seen.add(rec["id"])
            recs.append(rec)
    except Exception as e:  # NetError, parse errors: report and move on to the next venue
        log(f"{key}: FAILED ({type(e).__name__}: {e})")
        return {"error": f"{type(e).__name__}: {e}", "seconds": round(time.monotonic() - t0, 1)}
    st = _write(conn, recs)
    st["records"] = len(recs)
    st["with_abstract"] = sum(1 for r in recs if (r.get("abstract") or "").strip())
    st["seconds"] = round(time.monotonic() - t0, 1)
    log(f"{key}: {st['records']} records ({st['with_abstract']} with abstract) - "
        f"{st['new']} new, {st['updated']} updated, {st['unchanged']} unchanged "
        f"[{st['seconds']}s]")
    return st


def ingest(keys: Iterable[str], *, force: bool = False, log: Log = None) -> dict:
    """Ingest venues into ``corpus``. Returns ``{venue_key: stats}`` (see
    :func:`ingest_venue`). Unknown keys raise KeyError before anything runs.
    ``force`` revalidates cached venue sources."""
    keys = resolve_keys(keys)
    stats: dict[str, dict] = {}
    conn = db.connect()
    try:
        run_id = db.start_run(conn, "ingest", {"keys": keys, "force": force})
        conn.commit()
        for key in keys:
            stats[key] = ingest_venue(conn, key, force=force, log=log)
        db.finish_run(conn, run_id, stats)
        conn.commit()
    finally:
        conn.close()
    return stats
