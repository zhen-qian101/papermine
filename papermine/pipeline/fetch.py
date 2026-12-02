"""Download PDFs for a topic's relevant papers (or a venue, or explicit ids).

``fetch(topic, min_score=2)`` selects corpus papers whose FINAL judgment score
(:func:`papermine.store.db.final_scores`) is ≥ ``min_score``; ``venue_key`` limits
to (or, without a topic, selects all of) one venue; ``ids`` selects explicit
corpus ids. For each paper it resolves a PDF URL (``pdf_url`` →
:func:`papermine.sources.venues.resolve_pdf_url` → arXiv; when all of those fail,
open-access copies found by title on OpenAlex, then arXiv via Semantic Scholar),
downloads it with
:func:`papermine.net.download_file` (per-host politeness, atomic write, CRC32
check when ``ext.crc32`` is known) to ``CFG.pdf_dir/<safe id>.pdf`` and records
``pdf_path``. Already-downloaded valid files are skipped, so runs are resumable.

:func:`select_papers` is shared with ``pipeline/summarize.py``.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Iterable, Optional

from .. import net
from ..config import CFG
from ..sources import pdf as pdf_src
from ..store import db

LogFn = Callable[[str], None]


def _log(log: Optional[LogFn]) -> LogFn:
    return log or (lambda msg: print(msg, flush=True))


def _sort_key_desc_date(rec: dict) -> str:
    return rec.get("pub_date") or ""


def select_papers(conn, topic: Optional[str] = None, *, venue_key: Optional[str] = None,
                  min_score: int = 2, ids: Optional[Iterable[str]] = None,
                  limit: Optional[int] = None, log: Optional[LogFn] = None) -> list[dict]:
    """Corpus records to process, most relevant first.

    * ``ids`` → exactly those papers (unknown ids are reported and skipped);
    * ``topic`` → papers with final score ≥ ``min_score`` (restricted to
      ``venue_key`` when given);
    * ``venue_key`` alone → every paper of that venue.

    Each record gets ``_score`` (final score or None). Order: score desc,
    pub_date desc, id. ``limit`` caps the list.
    """
    say = _log(log)
    scores = db.final_scores(conn, topic) if topic else {}
    recs: list[dict] = []
    if ids:
        for pid in dict.fromkeys(i.strip() for i in ids if i and i.strip()):
            rec = db.get_corpus(conn, pid)
            if rec is None:
                say(f"  ! unknown corpus id: {pid}")
                continue
            recs.append(rec)
    elif topic:
        for pid, j in scores.items():
            if int(j["score"]) < min_score:
                continue
            rec = db.get_corpus(conn, pid)
            if rec is None or (venue_key and rec["venue_key"] != venue_key):
                continue
            recs.append(rec)
    elif venue_key:
        recs = list(db.iter_corpus(conn, venue_keys=[venue_key]))
    else:
        raise ValueError("select_papers: give a topic, a venue_key or explicit ids")
    for r in recs:
        j = scores.get(r["id"])
        r["_score"] = int(j["score"]) if j else None
    recs.sort(key=lambda r: r["id"])
    recs.sort(key=_sort_key_desc_date, reverse=True)
    recs.sort(key=lambda r: -1 if r["_score"] is None else r["_score"], reverse=True)
    return recs[:limit] if limit else recs


def pdf_dest(pid: str) -> Path:
    """``CFG.pdf_dir/<safe id>.pdf`` (any char outside [A-Za-z0-9._-] → '_')."""
    return CFG.pdf_dir / f"{pdf_src.safe_id(pid)}.pdf"


def has_pdf(rec: dict) -> bool:
    """True when the record's stored ``pdf_path`` is a valid PDF on disk."""
    p = rec.get("pdf_path")
    return bool(p) and net.file_is_valid(Path(p), expect_pdf=True)


def _candidates(rec: dict) -> list[tuple[str, Optional[str]]]:
    """(url, crc32-or-None) candidates, best first. The CRC32 only applies to the
    record's own (camera-ready) ``pdf_url``."""
    from ..sources import venues
    from ..sources.venues import arxiv

    ext = rec.get("ext") or {}
    crc = ext.get("crc32") if isinstance(ext, dict) else None
    out: list[tuple[str, Optional[str]]] = []
    try:
        url = venues.resolve_pdf_url(rec)
    except Exception as e:  # noqa: BLE001 - resolution is best effort
        print(f"  ! PDF URL resolution failed for {rec['id']}: {e}", flush=True)
        url = None
    if url:
        out.append((url, crc if url == rec.get("pdf_url") else None))
    aid = arxiv.normalize(rec.get("arxiv_id"))
    if aid:
        a_url = arxiv.pdf_url(aid)
        if a_url and all(a_url != u for u, _ in out):
            out.append((a_url, None))
    return out


def _fallback_urls(rec: dict) -> Iterable[str]:
    """Open-access copies found by title, tried only after the venue's own URLs fail
    (e.g. a pre-proceedings page without a PDF yet): OpenAlex locations first, then
    arXiv via a Semantic Scholar title match. Lazy, so a hit stops further lookups.
    Both lookups gate on title similarity; OpenReview PDFs are skipped (anonymous
    downloads are challenged)."""
    from ..sources import openalex, semanticscholar
    from ..sources.venues import arxiv

    title = rec.get("title") or ""
    if not title:
        return
    try:
        work = openalex.resolve_title(title, threshold=0.9)
    except Exception as e:  # noqa: BLE001 - best effort (quota, network)
        print(f"  ! OpenAlex lookup failed for {rec['id']}: {e}", flush=True)
        work = None
    for u in (work.pdf_urls if work else []):
        if "openreview.net" not in u:
            yield u
    try:
        aid = arxiv.normalize(semanticscholar.arxiv_id(semanticscholar.match_title(title)))
    except net.NetError:
        aid = None
    if aid:
        yield arxiv.pdf_url(aid)


def fetch_one(rec: dict) -> Optional[Path]:
    """Download one paper's PDF (no DB write). Returns the path or None."""
    dest = pdf_dest(rec["id"])
    tried: set[str] = set()
    for url, crc in _candidates(rec):
        tried.add(url)
        p = net.download_file(url, dest, expect_pdf=True, crc32=crc)
        if p:
            return p
    for url in _fallback_urls(rec):
        if url in tried:
            continue
        tried.add(url)
        p = net.download_file(url, dest, expect_pdf=True)
        if p:
            return p
    return None


def fetch(topic: Optional[str] = None, *, venue_key: Optional[str] = None, min_score: int = 2,
          limit: Optional[int] = None, ids: Optional[Iterable[str]] = None,
          log: Optional[LogFn] = None) -> dict:
    """Download PDFs for the selected papers (see :func:`select_papers`).
    Commits ``pdf_path`` per paper. Returns stats
    ``{selected, have, downloaded, failed}``."""
    say = _log(log)
    conn = db.connect()
    stats = {"selected": 0, "have": 0, "downloaded": 0, "failed": 0}
    run_id = db.start_run(conn, "fetch", {"topic": topic, "venue": venue_key,
                                          "min_score": min_score, "limit": limit,
                                          "ids": list(ids or [])})
    conn.commit()
    try:
        recs = select_papers(conn, topic, venue_key=venue_key, min_score=min_score, ids=ids,
                             limit=limit, log=say)
        stats["selected"] = len(recs)
        say(f"fetch: {len(recs)} paper(s) selected")
        t_start = time.monotonic()
        for n, rec in enumerate(recs, 1):
            pid = rec["id"]
            if has_pdf(rec):
                stats["have"] += 1
                continue
            dest = pdf_dest(pid)
            if net.file_is_valid(dest, expect_pdf=True):     # downloaded earlier, path unset
                db.set_corpus_fields(conn, pid, pdf_path=str(dest))
                conn.commit()
                stats["have"] += 1
                continue
            t0 = time.monotonic()
            path = fetch_one(rec)
            dt = time.monotonic() - t0
            if path:
                db.set_corpus_fields(conn, pid, pdf_path=str(path))
                conn.commit()
                stats["downloaded"] += 1
                say(f"  [{n}/{len(recs)}] {pid}: downloaded ({dt:.1f}s)")
            else:
                stats["failed"] += 1
                say(f"  [{n}/{len(recs)}] {pid}: no PDF ({dt:.1f}s)")
        stats["seconds"] = round(time.monotonic() - t_start, 1)
        say(f"fetch: {stats['downloaded']} downloaded, {stats['have']} already present, "
            f"{stats['failed']} failed ({stats['seconds']}s)")
        return stats
    finally:
        db.finish_run(conn, run_id, stats)
        conn.commit()
        conn.close()
