"""OpenAlex client — the citation-graph backbone.

OpenAlex exposes what a relation graph needs: a work's ``referenced_works``,
``related_works``, topics, citation counts, a reconstructable abstract, DOI and
open-access PDF locations.

Cost & politeness (2026): keyless traffic shares a $0.10/day budget per IP
(singleton ``/works/<id>`` $0, list/filter $0.0001, ``search`` $0.001). Set
``[openalex].api_key`` / ``OPENALEX_API_KEY`` for an own $1/day budget. The
``mailto`` parameter is sent only when ``[contact].email`` is configured.
Responses are cached on disk (``CFG.cache_dir/openalex``, keyed by URL without
credentials). HTTP 429 raises :class:`QuotaError` (after one short wait when
``Retry-After`` is small); other 4xx are not retried.

Title resolution ranks candidates by title similarity first (citations only
break near-ties) — OpenAlex contains copycat/preprint duplicates, so "first
hit" is not safe.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Optional

from ..config import CFG

_API = "https://api.openalex.org"
_last = 0.0
_DELAY = 0.15  # stay well under ~10 req/s
_CACHE_TTL = 14 * 24 * 3600
_SIM_BAND = 0.02  # citations only break ties within this similarity band

_WS = re.compile(r"\s+")
_NONALNUM = re.compile(r"[^a-z0-9 ]+")
_ARXIV_ABS = re.compile(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/[0-9]{7})",
                        re.I)


class OpenAlexError(RuntimeError):
    """OpenAlex request failed."""


class QuotaError(OpenAlexError):
    """OpenAlex budget / rate limit exhausted (HTTP 429)."""


def _ascii(t: str) -> str:
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode("ascii")


def _norm(t: str) -> str:
    return _WS.sub(" ", _NONALNUM.sub(" ", _ascii(t).lower())).strip()


def short_id(openalex_id: str) -> str:
    """'https://openalex.org/W2001' -> 'W2001'."""
    return (openalex_id or "").rstrip("/").split("/")[-1]


def norm_doi(doi: Optional[str]) -> Optional[str]:
    """'https://doi.org/10.1/ABC' -> '10.1/abc' (None if empty)."""
    if not doi:
        return None
    d = doi.strip().lower()
    for pre in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        if d.startswith(pre):
            d = d[len(pre):]
    return d or None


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
    pdf_urls: list[str] = field(default_factory=list)  # all OA PDF candidates, best first
    arxiv_id: Optional[str] = None

    def slug(self) -> str:
        return _slug(self.title, self.year)


def _slug(title: str, year: Optional[int]) -> str:
    base = _NONALNUM.sub("", _ascii(title or "untitled").lower()).strip()
    base = _WS.sub(" ", base)
    words = base.split()[:8]
    stub = "-".join(words) or "untitled"
    return f"{stub}-{year}" if year else stub


# --------------------------------------------------------------------------- HTTP + cache
def _cache_path(path: str, params: dict) -> Path:
    key = path + "?" + urllib.parse.urlencode(sorted(params.items()))
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return CFG.cache_dir / "openalex" / h[:2] / f"{h}.json"


def _cache_get(p: Path) -> Optional[dict]:
    try:
        if time.time() - p.stat().st_mtime > _CACHE_TTL:
            return None
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _cache_put(p: Path, data: dict) -> None:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass  # cache is best-effort


def _header_wait(headers) -> Optional[float]:
    if headers is None:
        return None
    for h in ("Retry-After", "X-RateLimit-Reset", "x-ratelimit-reset"):
        v = headers.get(h)
        if v:
            try:
                return max(0.0, float(v))
            except ValueError:
                continue
    return None


def _get(path: str, params: dict, *, retries: int = 4, cache: bool = True) -> dict:
    """GET an OpenAlex endpoint (JSON). Raises OpenAlexError / QuotaError."""
    global _last
    params = dict(params)
    cpath = _cache_path(path, params)  # cache key excludes credentials / mailto
    if cache:
        hit = _cache_get(cpath)
        if hit is not None:
            return hit
    q = dict(params)
    if CFG.contact_email:
        q["mailto"] = CFG.contact_email
    if CFG.openalex_api_key:
        q["api_key"] = CFG.openalex_api_key
    url = f"{_API}{path}?{urllib.parse.urlencode(q)}"
    shown = f"{_API}{path}?{urllib.parse.urlencode(params)}"  # never show the key
    last_err = "unknown error"
    for attempt in range(retries):
        final = attempt == retries - 1
        wait = _DELAY - (time.time() - _last)
        if wait > 0:
            time.sleep(wait)
        _last = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": CFG.user_agent})
        backoff = min(20.0, 2.0 * (attempt + 1))
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if cache:
                _cache_put(cpath, data)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 429:
                ra = _header_wait(e.headers)
                if ra is not None and ra <= 30 and not final:
                    time.sleep(ra + 0.5)
                    continue
                hint = f" (resets in ~{ra / 3600:.1f} h)" if ra else ""
                raise QuotaError(
                    f"OpenAlex rate limit / daily budget exhausted{hint}. Set "
                    "[openalex].api_key (OPENALEX_API_KEY) for an own budget."
                ) from None
            if 400 <= e.code < 500:
                raise OpenAlexError(f"OpenAlex {e.code} for {shown}") from None
            last_err = f"HTTP {e.code}"
            ra = _header_wait(e.headers)
            if ra is not None:
                backoff = min(60.0, ra)
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError,
                TimeoutError, ValueError) as e:
            last_err = f"{type(e).__name__}: {e}"
        if not final:
            time.sleep(backoff)
    raise OpenAlexError(f"OpenAlex request failed ({last_err}): {shown}")


# --------------------------------------------------------------------------- parsing
def _abstract(inv: Optional[dict]) -> Optional[str]:
    if not inv:
        return None
    positions: list[tuple[int, str]] = []
    for word, idxs in inv.items():
        for i in idxs:
            positions.append((i, word))
    positions.sort()
    return " ".join(w for _, w in positions) or None


def _pdf_candidates(w: dict) -> tuple[list[str], Optional[str], Optional[str]]:
    """(pdf urls best-first, landing url, arXiv id) from a raw work."""
    urls: list[str] = []
    arxiv: Optional[str] = None

    def add(u: Optional[str]):
        if u and u.lower().startswith(("http://", "https://")) and u not in urls:
            urls.append(u)

    locs = [w.get("best_oa_location"), w.get("primary_location")] + list(w.get("locations") or [])
    for loc in locs:
        loc = loc or {}
        add(loc.get("pdf_url"))
        for u in (loc.get("landing_page_url"), loc.get("pdf_url")):
            m = _ARXIV_ABS.search(u or "")
            if m and not arxiv:
                arxiv = m.group(1)
    add((w.get("open_access") or {}).get("oa_url") if
        str((w.get("open_access") or {}).get("oa_url") or "").lower().endswith(".pdf") else None)
    if arxiv:
        add(f"https://arxiv.org/pdf/{arxiv}")
    landing = ((w.get("primary_location") or {}).get("landing_page_url")
               or (w.get("best_oa_location") or {}).get("landing_page_url"))
    return urls, landing, arxiv


def _to_work(w: dict) -> Work:
    pdfs, landing, arxiv = _pdf_candidates(w)
    oa_url = (w.get("open_access") or {}).get("oa_url")
    return Work(
        id=short_id(w.get("id", "")),
        title=(w.get("title") or w.get("display_name") or "Untitled").strip(),
        year=w.get("publication_year"),
        authors=[a["author"]["display_name"] for a in w.get("authorships", []) or []
                 if (a.get("author") or {}).get("display_name")],
        doi=(w.get("doi") or None),
        venue=((w.get("primary_location") or {}).get("source") or {}).get("display_name"),
        cited_by=int(w.get("cited_by_count") or 0),
        abstract=_abstract(w.get("abstract_inverted_index")),
        pdf_url=pdfs[0] if pdfs else oa_url,
        landing_url=landing,
        topics=[t["display_name"] for t in w.get("topics", []) or [] if t.get("display_name")],
        referenced_works=[short_id(x) for x in w.get("referenced_works", []) or []],
        related_works=[short_id(x) for x in w.get("related_works", []) or []],
        pdf_urls=pdfs,
        arxiv_id=arxiv,
    )


_SELECT = ("id,title,display_name,publication_year,authorships,doi,"
           "primary_location,best_oa_location,locations,open_access,cited_by_count,"
           "abstract_inverted_index,topics,referenced_works,related_works")


# --------------------------------------------------------------------------- resolution
def _rank(raw_results: list[dict], target_norm: str, threshold: float):
    """Best candidate above the similarity threshold. Returns (Work, key) or
    (None, None). Exact normalised-title matches win (citations pick among
    exact duplicates, e.g. preprint vs proceedings); otherwise the closest
    title wins and citations only break ties within ``_SIM_BAND``. The
    threshold is a hard gate — never an off-topic high-citation paper."""
    cands: list[tuple[bool, float, Work]] = []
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
        cands.append((exact, sim, cand))
    if not cands:
        return None, None
    exacts = [c for c in cands if c[0]]
    if exacts:
        pool = exacts
    else:
        top = max(c[1] for c in cands)
        pool = [c for c in cands if c[1] >= top - _SIM_BAND]
    exact, sim, best = max(pool, key=lambda c: (c[2].cited_by, c[1], c[2].id))
    return best, (exact, round(sim, 3), best.cited_by)


def resolve_title(title: str, *, threshold: float = 0.75) -> Optional[Work]:
    """Find the canonical Work for a title. None if nothing crosses `threshold`.

    Runs a title-field search first (most-cited first); the costlier relevance
    ``search`` runs only when that found no exact normalised-title match.
    Raises :class:`QuotaError` when the OpenAlex budget is exhausted (instead of
    silently returning None).
    """
    target = _norm(title)
    if not target:
        return None
    pool: dict[str, dict] = {}
    queries = [
        {"filter": f"title.search:{title.replace(',', ' ').replace('|', ' ')}",
         "sort": "cited_by_count:desc", "per-page": 25, "select": _SELECT},
        {"search": title, "per-page": 25, "select": _SELECT},
    ]
    for n, q in enumerate(queries):
        if n == 1 and any(_norm(r.get("title") or r.get("display_name") or "") == target
                          for r in pool.values()):
            break  # exact match already found — skip the $0.001 search call
        try:
            data = _get("/works", q)
        except QuotaError:
            raise
        except OpenAlexError:
            continue
        for raw in data.get("results", []) or []:
            pool[raw.get("id", "")] = raw
    best, _ = _rank(list(pool.values()), target, threshold)
    return best


def get_work(work_id: str) -> Optional[Work]:
    """Fetch one work by id (free singleton call). None if not found."""
    wid = short_id(work_id)
    try:
        raw = _get(f"/works/{wid}", {"select": _SELECT})
    except QuotaError:
        raise
    except OpenAlexError:
        return None
    return _to_work(raw)


def _batch(filter_key: str, values: list[str], *, select: str) -> list[dict]:
    out: list[dict] = []
    for i in range(0, len(values), 50):
        chunk = values[i: i + 50]
        data = _get("/works", {"filter": f"{filter_key}:{'|'.join(chunk)}",
                               "per-page": 100, "select": select})
        out.extend(data.get("results", []) or [])
    return out


def get_works(work_ids: list[str]) -> list[Work]:
    """Batch-fetch works by id (incl. their referenced_works). 50 ids per call."""
    ids = list(dict.fromkeys(short_id(x) for x in work_ids if x))
    return [_to_work(w) for w in _batch("openalex", ids, select=_SELECT)]


def works_by_ids(ids: list[str], *, select: str = _SELECT) -> dict[str, Work]:
    """Batch lookup ``filter=openalex:W1|W2...`` (≤50/call, $0.0001 each).
    Returns {short id: Work}; ids OpenAlex does not know are absent."""
    wanted = list(dict.fromkeys(short_id(x) for x in ids if x))
    return {w.id: w for w in (_to_work(r) for r in _batch("openalex", wanted, select=select))}


def works_by_dois(dois: list[str], *, select: str = _SELECT) -> dict[str, Work]:
    """Batch lookup ``filter=doi:a|b...`` (≤50/call). Returns {normalised DOI
    (lowercase, no https://doi.org/): Work}; unknown DOIs are absent."""
    wanted = list(dict.fromkeys(d for d in (norm_doi(x) for x in dois) if d and "|" not in d))
    out: dict[str, Work] = {}
    for raw in _batch("doi", wanted, select=select):
        w = _to_work(raw)
        key = norm_doi(w.doi)
        if key:
            out[key] = w
    return out


def raw_get(path: str, params: dict[str, Any]) -> dict:
    """Low-level cached GET (for callers needing fields Work does not carry)."""
    return _get(path, params)
