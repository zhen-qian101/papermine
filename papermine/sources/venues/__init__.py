"""Venue registry API: ACL-family (ACL Anthology XML) and ML venues (PMLR,
proceedings sites, conference virtual-site dumps) → corpus records.

Public API (used by ``pipeline/ingest.py``, ``pipeline/screen.py``, ``pipeline/fetch.py``)::

    VenueSpec, NOTES
    list_venues(include_optional=True) -> list[VenueSpec]
    get_venue(key) -> VenueSpec                      # KeyError if unknown
    default_keys() -> list[str]
    iter_records(key, *, force=False) -> Iterator[dict]   # corpus-column dicts (spec §3.1)
    fetch_abstract(rec) -> str | None
    resolve_pdf_url(rec) -> str | None

Records carry: id, venue_key, venue_name, year, track, tier, title,
authors (list[str]), abstract, pdf_url, landing_url, doi, arxiv_id,
openreview_id, pub_date ('YYYY-MM'), ext (dict). All network access goes
through :mod:`papermine.net` (per-host politeness, disk cache).
"""

from __future__ import annotations

import logging
from typing import Iterator, Optional

from ... import net
from . import acl_anthology, arxiv, ml, openreview_public, proceedings
from .registry import BY_KEY, NOTES, VENUES, VenueSpec

__all__ = ["VenueSpec", "NOTES", "list_venues", "get_venue", "default_keys", "iter_records",
           "fetch_abstract", "resolve_pdf_url"]

log = logging.getLogger("papermine.venues")


def list_venues(include_optional: bool = True) -> list[VenueSpec]:
    """All registered venues (``include_optional=False`` → only ``default=True`` ones)."""
    return [v for v in VENUES if include_optional or v.default]


def get_venue(key: str) -> VenueSpec:
    """VenueSpec by key, e.g. ``'acl-2026'``. Raises KeyError (with a note for
    known non-existent editions such as ``naacl-2026``)."""
    try:
        return BY_KEY[key]
    except KeyError:
        note = NOTES.get(key)
        raise KeyError(f"unknown venue {key!r}" + (f": {note}" if note else "")) from None


def default_keys() -> list[str]:
    return [v.key for v in VENUES if v.default]


def iter_records(key: str, *, force: bool = False) -> Iterator[dict]:
    """Yield corpus records for venue ``key``. ``force`` revalidates every cached
    source (otherwise sources fetched within the last few hours are reused).
    Raises :class:`papermine.net.NetError` when a required source is unavailable."""
    spec = get_venue(key)
    if spec.source == "acl_anthology":
        yield from acl_anthology.iter_venue(spec, force=force)
    else:
        yield from ml.iter_venue(spec, force=force)


def _spec_for(rec: dict) -> Optional[VenueSpec]:
    return BY_KEY.get(rec.get("venue_key") or "")


def _ext(rec: dict) -> dict:
    ext = rec.get("ext") or {}
    if isinstance(ext, str):           # tolerate raw DB rows
        import json
        try:
            ext = json.loads(ext)
        except ValueError:
            ext = {}
    return ext if isinstance(ext, dict) else {}


def _proceedings_abstract_url(rec: dict) -> Optional[str]:
    ext = _ext(rec)
    if ext.get("abstract_url"):
        return ext["abstract_url"]
    spec = _spec_for(rec)
    site = (spec.params.get("proceedings") if spec else None)
    if site and ext.get("proc_hash"):
        return proceedings.abstract_url(site, spec.year, ext["proc_hash"],
                                        ext.get("proc_track") or "Conference")
    return None


def fetch_abstract(rec: dict) -> Optional[str]:
    """Best-effort abstract for a record that lacks one.

    Order: existing ``rec['abstract']`` → proceedings abstract page (ICLR /
    NeurIPS / COLM hashes) → anonymous OpenReview title search (venue's
    accepted group) → Semantic Scholar title match. Returns None when nothing
    is found; network failures are logged, never raised.
    """
    if rec.get("abstract"):
        return rec["abstract"]
    url = _proceedings_abstract_url(rec)
    if url:
        try:
            page = proceedings.fetch_abstract_page(url)
            if page and page.get("abstract"):
                return page["abstract"]
        except net.NetError as e:
            log.info("proceedings abstract unavailable for %s: %s", rec.get("id"), e)
    title = rec.get("title") or ""
    spec = _spec_for(rec)
    venueid = _ext(rec).get("or_venueid") or (spec.openreview_venueid if spec else None)
    if title and venueid:
        hit = openreview_public.title_lookup(title, venueid)
        if hit and hit.get("abstract"):
            return hit["abstract"]
    if title:
        from .. import semanticscholar
        try:
            hit = semanticscholar.match_title(title, fields="paperId,title,year,externalIds,abstract")
            if hit and hit.get("abstract"):
                return hit["abstract"]
        except net.NetError as e:
            log.info("Semantic Scholar unavailable for %s: %s", rec.get("id"), e)
    return None


def _usable_pdf(url: Optional[str]) -> bool:
    # anonymous OpenReview PDF downloads are challenged (HTTP 403)
    return bool(url) and "openreview.net" not in url


def resolve_pdf_url(rec: dict) -> Optional[str]:
    """A downloadable PDF URL for ``rec``: its ``pdf_url`` → camera-ready
    proceedings PDF → its arXiv id → arXiv via a Semantic Scholar title match
    (``externalIds.ArXiv``). Returns None when nothing usable is known."""
    if _usable_pdf(rec.get("pdf_url")):
        return rec["pdf_url"]
    ext = _ext(rec)
    spec = _spec_for(rec)
    site = spec.params.get("proceedings") if spec else None
    if site and ext.get("proc_hash"):
        return proceedings.pdf_url(site, spec.year, ext["proc_hash"], ext.get("proc_track") or "Conference")
    aid = arxiv.normalize(rec.get("arxiv_id"))
    if aid:
        return arxiv.pdf_url(aid)
    title = rec.get("title") or ""
    if not title:
        return None
    from .. import semanticscholar
    try:
        hit = semanticscholar.match_title(title)
    except net.NetError as e:
        log.info("Semantic Scholar unavailable for %s: %s", rec.get("id"), e)
        return None
    aid = arxiv.normalize(semanticscholar.arxiv_id(hit))
    return arxiv.pdf_url(aid) if aid else None
