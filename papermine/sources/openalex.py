"""OpenAlex client — the citation-graph backbone.

OpenAlex is free, keyless, and exposes exactly what we need for a relation
graph: a work's ``referenced_works`` (what it cites), ``related_works``, topics,
citation counts, a reconstructable abstract, DOI, and an open-access PDF URL.

Title resolution ranks candidates by title similarity then citation count —
OpenAlex contains copycat/preprint duplicates, so "first hit" is not safe.
"""

from __future__ import annotations

import re
import time
import urllib.parse
import urllib.request
import json
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Optional

from ..config import CFG

_API = "https://api.openalex.org"
_last = 0.0
_DELAY = 0.15  # OpenAlex polite pool allows ~10 req/s; stay well under

_WS = re.compile(r"\s+")
_NONALNUM = re.compile(r"[^a-z0-9 ]+")


def _norm(t: str) -> str:
    return _WS.sub(" ", _NONALNUM.sub(" ", (t or "").lower())).strip()


def short_id(openalex_id: str) -> str:
    """'https://openalex.org/W2001' -> 'W2001'."""
    return (openalex_id or "").rstrip("/").split("/")[-1]


@dataclass
class Work:
    id: str                      # short OpenAlex id, e.g. W2963403868
    title: str
    year: Optional[int]
    authors: list[str]
    doi: Optional[str]
    venue: Optional[str]
    cited_by: int
    abstract: Optional[str]
    pdf_url: Optional[str]
    landing_url: Optional[str]
    topics: list[str]
    referenced_works: list[str] = field(default_factory=list)  # short ids
    related_works: list[str] = field(default_factory=list)

    def slug(self) -> str:
        return _slug(self.title, self.year)


def _slug(title: str, year: Optional[int]) -> str:
    base = _NONALNUM.sub("", (title or "untitled").lower()).strip()
    base = _WS.sub(" ", base)
    words = base.split()[:8]
    stub = "-".join(words) or "untitled"
    return f"{stub}-{year}" if year else stub


def _get(path: str, params: dict, *, retries: int = 4) -> dict:
    global _last
    params = {**params, "mailto": CFG.contact_email}
    url = f"{_API}{path}?{urllib.parse.urlencode(params)}"
    for attempt in range(retries):
        wait = _DELAY - (time.time() - _last)
        if wait > 0:
            time.sleep(wait)
        _last = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": CFG.user_agent})
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            time.sleep(min(20, 2 * (attempt + 1)))
    raise RuntimeError(f"OpenAlex request failed: {url}")


def _abstract(inv: Optional[dict]) -> Optional[str]:
    if not inv:
        return None
    positions: list[tuple[int, str]] = []
    for word, idxs in inv.items():
        for i in idxs:
            positions.append((i, word))
    positions.sort()
    return " ".join(w for _, w in positions) or None


def _best_pdf(w: dict) -> tuple[Optional[str], Optional[str]]:
    for loc_key in ("best_oa_location", "primary_location"):
        loc = w.get(loc_key) or {}
        if loc.get("pdf_url"):
            return loc["pdf_url"], loc.get("landing_page_url")
    oa = (w.get("open_access") or {}).get("oa_url")
    landing = (w.get("primary_location") or {}).get("landing_page_url")
    return oa, landing


def _to_work(w: dict) -> Work:
    pdf, landing = _best_pdf(w)
    return Work(
        id=short_id(w.get("id", "")),
        title=(w.get("title") or w.get("display_name") or "Untitled").strip(),
        year=w.get("publication_year"),
        authors=[a["author"]["display_name"] for a in w.get("authorships", [])
                 if a.get("author", {}).get("display_name")],
        doi=(w.get("doi") or None),
        venue=((w.get("primary_location") or {}).get("source") or {}).get("display_name"),
        cited_by=int(w.get("cited_by_count") or 0),
        abstract=_abstract(w.get("abstract_inverted_index")),
        pdf_url=pdf,
        landing_url=landing,
        topics=[t["display_name"] for t in w.get("topics", [])],
        referenced_works=[short_id(x) for x in w.get("referenced_works", [])],
        related_works=[short_id(x) for x in w.get("related_works", [])],
    )


_SELECT = ("id,title,display_name,publication_year,authorships,doi,"
           "primary_location,best_oa_location,open_access,cited_by_count,"
           "abstract_inverted_index,topics,referenced_works,related_works")


def _rank(raw_results: list[dict], target_norm: str, threshold: float):
    """Best candidate above the similarity threshold, preferring exact-title then
    citations. Returns (Work, score) or (None, -1). Never returns an off-topic
    high-citation paper — the threshold is a hard gate."""
    best, best_key = None, None
    for raw in raw_results:
        cand = _to_work(raw)
        cn = _norm(cand.title)
        sim = SequenceMatcher(None, target_norm, cn).ratio()
        if sim < threshold:
            continue
        exact = cn == target_norm     # strict: avoids matching summaries/annotations
        # Reject bloated titles (annotations/summaries that embed the real title).
        if not exact and len(cn) > 1.7 * len(target_norm):
            continue
        key = (exact, cand.cited_by, round(sim, 3))
        if best_key is None or key > best_key:
            best, best_key = cand, key
    return best, best_key


def resolve_title(title: str, *, threshold: float = 0.75) -> Optional[Work]:
    """Find the canonical Work for a title. None if nothing crosses `threshold`.

    Primary strategy is a title-field search (OpenAlex full-text `search` buries
    famous originals under derivative works); we fall back to full-text search
    only if the title search finds nothing.
    """
    target = _norm(title)
    pool: dict[str, dict] = {}
    # Gather candidates from both a title-field search (most-cited first) and a
    # relevance search, then rank the merged pool once. Neither strategy alone
    # reliably surfaces famous originals, but their union does.
    queries = [
        {"filter": f"title.search:{title}", "sort": "cited_by_count:desc",
         "per-page": 25, "select": _SELECT},
        {"search": title, "per-page": 25, "select": _SELECT},
    ]
    for q in queries:
        try:
            data = _get("/works", q)
        except RuntimeError:
            continue
        for raw in data.get("results", []):
            pool[raw.get("id", "")] = raw
    best, _ = _rank(list(pool.values()), target, threshold)
    return best


def get_work(work_id: str) -> Optional[Work]:
    wid = short_id(work_id)
    try:
        raw = _get(f"/works/{wid}", {})
    except RuntimeError:
        return None
    return _to_work(raw)


def get_works(work_ids: list[str]) -> list[Work]:
    """Batch-fetch works by id (for reference metadata). Paginates in groups of 50."""
    out: list[Work] = []
    ids = [short_id(x) for x in work_ids if x]
    for i in range(0, len(ids), 50):
        chunk = ids[i : i + 50]
        data = _get("/works", {
            "filter": f"openalex:{'|'.join(chunk)}",
            "per-page": 50,
            "select": ("id,title,display_name,publication_year,authorships,doi,"
                       "primary_location,best_oa_location,open_access,cited_by_count,"
                       "abstract_inverted_index,topics"),
        })
        out.extend(_to_work(w) for w in data.get("results", []))
    return out
