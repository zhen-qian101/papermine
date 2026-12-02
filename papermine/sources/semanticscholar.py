"""Semantic Scholar Graph API (stdlib, via :mod:`papermine.net`).

Unauthenticated use shares a congested pool (frequent 429s, no Retry-After), so
calls are spaced 3 s apart with slow exponential backoff; a free key
(``[semanticscholar] api_key`` / ``S2_API_KEY``) is sent as ``x-api-key`` and
allows ~1 req/s. The key is never logged.

Notes from probing (2026-12): S2 does **not** resolve ``ACL:`` ids or ACL DOIs
for 2024–2026 papers — resolve those through ``ARXIV:`` ids or
:func:`match_title`. ``/paper/batch`` takes ≤ 500 ids with ``fields`` as a
*query* parameter. All functions raise :class:`papermine.net.NetError` on
persistent failure (e.g. 429 storms) so callers can skip S2 for the run.
"""

from __future__ import annotations

import urllib.parse
from typing import Iterable, Optional

from .. import net
from .venues._text import norm_title, title_similarity

API = "https://api.semanticscholar.org/graph/v1"
MATCH_FIELDS = "paperId,title,year,externalIds"
REF_FIELDS = "title,year,venue,externalIds,citationCount,isInfluential,contexts,intents"
BATCH_MAX = 500
S2_RETRIES = 7
S2_BACKOFF = 4.0          # seconds; 4, 8, 16, 32, 64, 128 (+ jitter, capped by net)
_CACHE_TTL = 7 * 24 * 3600


def _headers() -> dict:
    key = net.s2_api_key()
    return {"x-api-key": key} if key else {}


def _get(path: str, params: dict, *, cache: bool = True) -> Optional[dict]:
    return net.fetch_json(f"{API}{path}", params=params, headers=_headers(), cache=cache,
                          ttl=_CACHE_TTL if cache else None, retries=S2_RETRIES,
                          backoff=S2_BACKOFF)


def match_title(title: str, *, fields: str = MATCH_FIELDS,
                min_similarity: float = 0.9) -> Optional[dict]:
    """Best S2 paper for ``title`` via ``/paper/search/match``, verified locally
    (normalised titles equal or similarity ≥ ``min_similarity``).

    Returns the paper dict (``paperId, title, year, externalIds`` + any extra
    ``fields``) or None when S2 has no confident match.
    """
    if not norm_title(title):
        return None
    need = set(fields.split(",")) | {"title"}
    data = _get("/paper/search/match", {"query": title[:300], "fields": ",".join(sorted(need))})
    if not data:
        return None
    cands = data.get("data") or []
    if not cands:
        return None
    best = cands[0]
    if norm_title(best.get("title")) != norm_title(title) and \
            title_similarity(best.get("title") or "", title) < min_similarity:
        return None
    return best


def _quote_ref(paper_ref: str) -> str:
    return urllib.parse.quote(paper_ref.strip(), safe=":/.")


def paper(paper_ref: str, *, fields: str = MATCH_FIELDS) -> Optional[dict]:
    """One paper by S2 id / ``ARXIV:`` / ``DOI:`` / ``CorpusId:`` (None on 404)."""
    return _get(f"/paper/{_quote_ref(paper_ref)}", {"fields": fields})


def references(paper_ref: str, *, fields: str = REF_FIELDS, page_size: int = 1000,
               max_items: int = 9999) -> list[dict]:
    """All references of ``paper_ref`` (``'ARXIV:2506.07528'``, ``'DOI:...'`` or an
    S2 paperId), following ``next`` offsets. Items look like
    ``{"citedPaper": {...}, "isInfluential": bool, "contexts": [...], "intents": [...]}``.
    Returns [] when S2 does not know the paper.
    """
    out: list[dict] = []
    offset = 0
    while len(out) < max_items:
        data = _get(f"/paper/{_quote_ref(paper_ref)}/references",
                    {"fields": fields, "limit": page_size, "offset": offset or None})
        if not data:
            break
        items = data.get("data") or []
        out.extend(items)
        nxt = data.get("next")
        if nxt is None or not items:
            break
        offset = int(nxt)
    return out[:max_items]


def batch(ids: Iterable[str], fields: str = MATCH_FIELDS) -> list[Optional[dict]]:
    """``POST /paper/batch`` in chunks of ≤ 500 ids. The result is aligned with the
    input (None where S2 has no paper)."""
    ids = list(ids)
    out: list[Optional[dict]] = []
    for i in range(0, len(ids), BATCH_MAX):
        chunk = ids[i:i + BATCH_MAX]
        data = net.fetch_json(f"{API}/paper/batch", params={"fields": fields},
                              data={"ids": chunk}, headers=_headers(),
                              retries=S2_RETRIES, backoff=S2_BACKOFF)
        if not isinstance(data, list) or len(data) != len(chunk):
            raise net.NetError(f"unexpected S2 batch response for {len(chunk)} ids")
        out.extend(data)
    return out


def arxiv_id(paper_obj: Optional[dict]) -> Optional[str]:
    """``externalIds.ArXiv`` of an S2 paper dict (None if absent)."""
    if not paper_obj:
        return None
    return ((paper_obj.get("externalIds") or {}).get("ArXiv")) or None
