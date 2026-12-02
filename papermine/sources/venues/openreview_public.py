"""Anonymous OpenReview API v2 full-text search (the only notes endpoint that
still works without login; ``/notes``, ``/forum`` and ``/pdf`` now sit behind a
Cloudflare Turnstile challenge, which we never try to bypass).

``GET https://api2.openreview.net/notes/search?term=..&venueid=..&content=..&limit<=1000``
is limited to 20 requests/min (``net`` spaces calls 3.2 s apart). Always pass a
``venueid`` (accepted papers carry ``content.venueid == <VenueId>``) — without it
the search also returns ARR/under-review submissions.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from ... import net
from ._text import clean_ws, norm_title, title_similarity

API = "https://api2.openreview.net"
SEARCH_TTL = 24 * 3600
MAX_PAGE = 1000
log = logging.getLogger("papermine.openreview")

_warned = False
_blocked = False
_STOPWORDS = {"and", "or", "not", "to"}


def _v(content: dict, key: str):
    x = content.get(key)
    return x.get("value") if isinstance(x, dict) else x


def normalize_note(n: dict) -> dict:
    """API v2 note → ``{forum, title, abstract, authors, venue, venueid, pdf_url}``.

    ``pdf_url`` is always None: anonymous OpenReview PDF downloads are challenged
    (HTTP 403), so the URL would only mislead the downloader. Use
    ``venues.resolve_pdf_url`` (proceedings / arXiv) instead.
    """
    c = n.get("content") or {}
    authors = _v(c, "authors") or []
    return {
        "forum": n.get("forum") or n.get("id"),
        "title": clean_ws(_v(c, "title")) or "",
        "abstract": clean_ws(_v(c, "abstract")),
        "authors": [a for a in authors if isinstance(a, str)],
        "venue": clean_ws(_v(c, "venue")),
        "venueid": _v(c, "venueid"),
        "pdf_url": None,
    }


def _warn_once(msg: str) -> None:
    global _warned
    if not _warned:
        log.warning(msg)
        _warned = True


def reset() -> None:
    """Clear the 'blocked'/'warned' state (tests)."""
    global _warned, _blocked
    _warned = _blocked = False


def search(term: str, venueid: Optional[str], *, content: str = "all",
           limit: int = 1000) -> list[dict]:
    """Full-text search restricted to accepted papers of ``venueid``.

    ``content``: all|title|abstract|keywords|authors. Pages with ``offset`` when
    ``limit`` > 1000. Returns normalised notes (see :func:`normalize_note`) whose
    ``venueid`` equals the requested one. Returns ``[]`` (with one warning per
    process) when OpenReview demands a bot challenge or the API is unreachable.
    """
    global _blocked
    if _blocked or not term or not term.strip():
        return []
    out: list[dict] = []
    offset = 0
    while len(out) < limit:
        page_size = min(MAX_PAGE, limit - len(out))
        params = {"term": term, "content": content, "source": "forum",
                  "limit": page_size, "offset": offset or None}
        if venueid:
            params["venueid"] = venueid
        try:
            data = net.fetch_json(f"{API}/notes/search", params=params, cache=True, ttl=SEARCH_TTL)
        except net.ChallengeRequired:
            _blocked = True
            _warn_once("OpenReview requires a bot challenge (HTTP 403); skipping OpenReview "
                       "search for this run (not bypassed by design).")
            return out
        except net.HTTPStatusError as e:
            if e.status == 403:
                _blocked = True
                _warn_once("OpenReview search returned HTTP 403; skipping OpenReview for this run.")
                return out
            log.warning("OpenReview search failed (%s) for term %r", e, term[:60])
            return out
        except net.NetError as e:
            _warn_once(f"OpenReview search unavailable: {e}")
            return out
        notes = (data or {}).get("notes") or []
        for n in notes:
            rec = normalize_note(n)
            if venueid and rec["venueid"] and rec["venueid"] != venueid:
                continue
            out.append(rec)
        if len(notes) < page_size:
            break
        offset += len(notes)
    return out[:limit]


def _title_query(title: str, max_words: int = 14) -> str:
    """Search-safe query: alphanumeric words only, boolean operators dropped."""
    words = [w for w in re.findall(r"[0-9A-Za-z]+", title or "") if w.lower() not in _STOPWORDS]
    return " ".join(words[:max_words])


def title_lookup(title: str, venueid: Optional[str], *, min_similarity: float = 0.93) -> Optional[dict]:
    """Find one accepted paper of ``venueid`` by title (normalised exact match, else
    the best candidate with similarity ≥ ``min_similarity``). None when not found."""
    q = _title_query(title)
    if not q:
        return None
    hits = search(q, venueid, content="title", limit=25)
    want = norm_title(title)
    best, best_sim = None, 0.0
    for h in hits:
        if norm_title(h["title"]) == want:
            return h
        sim = title_similarity(h["title"], title)
        if sim > best_sim:
            best, best_sim = h, sim
    return best if best_sim >= min_similarity else None
