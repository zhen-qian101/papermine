"""Reading order for live search: BM25 over ``corpus_fts`` (no glm, no precompute).

Keyword ranking never decides relevance (user rule): :func:`build_order`
returns EVERY corpus paper exactly once, best keyword candidates first and the
papers no query matched in seeded random order, so glm still reads them all.
:func:`keyword_search` is the instant "keyword matches, not yet read by glm"
list shown while glm drafts the spec (the clearly labelled quick-search list).

``corpus_fts`` uses the porter + unicode61 tokenizer. Every query term is
emitted as a quoted FTS5 string, so FTS5 syntax characters in user text
(quotes, ``-``, ``:``, ``*``, parentheses, AND/OR/NOT/NEAR) are always literal.
Titles weigh 2× abstracts in bm25, as in the prototype (round2/proto2/step4_bm25.py,
where BM25 over glm's phrases + variant labels found 97% of relevant papers
in the top 22% of the sample).
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
from typing import Any, Iterable, Optional

RRF_K = 60
TITLE_WEIGHT, ABSTRACT_WEIGHT = 2.0, 1.0
MAX_TERMS = 48          # per FTS query; long variant texts are clipped, not dropped
MAX_AUTHORS = 6
MAX_ABSTRACT = 1200
_CHUNK = 500            # ids per IN (...) query

# Function words and research boilerplate: frequent enough that they only add
# noise (they would match most of the corpus) and never identify a topic.
STOPWORDS = frozenset("""
a about above across after again against all also among an and any are around as at be
because been before being below between both but by can could did do does doing during each
either etc for from further had has have having here how however i if in into is it its
itself just may might more most much must my no nor not of off on once only or other our out
over own per same should so some such than that the their them then there these they this
those through to too toward towards under until up upon us using use used uses via was we
were what when where whether which while who whom whose why will with within without would yet
you your e g ie eg vs
paper papers work works study studies research researcher researchers approach approaches
method methods propose proposes proposed present presents introduce introduces novel new
based show shows result results include includes including especially particular specific
relevant related focus focuses kind kinds type types aspect aspects area areas topic topics
""".split())

_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def terms(texts: Iterable[str], *, keep_stopwords: bool = False) -> list[str]:
    """Distinct lower-case word tokens of ``texts`` in order (stopwords and
    1-character tokens dropped unless ``keep_stopwords``)."""
    out: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for t in _TOKEN.findall(str(text or "").lower()):
            if t in seen or (not keep_stopwords and (len(t) < 2 or t in STOPWORDS)):
                continue
            seen.add(t)
            out.append(t)
    return out


def _quote(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


def or_query(tokens: list[str]) -> str:
    """FTS5 query OR-ing quoted terms ('' when empty)."""
    return " OR ".join(_quote(t) for t in tokens[:MAX_TERMS])


def phrase_query(phrases: Iterable[str]) -> str:
    """FTS5 query OR-ing exact multi-word phrases (single words are skipped:
    the term query already has them)."""
    out, seen = [], set()
    for ph in phrases:
        toks = _TOKEN.findall(str(ph or "").lower())
        if len(toks) < 2:
            continue
        p = " ".join(toks)
        if p not in seen:
            seen.add(p)
            out.append(_quote(p))
    return " OR ".join(out[:MAX_TERMS])


def _ranked(conn: sqlite3.Connection, fts_query: str, *, limit: Optional[int] = None) -> list[str]:
    """Corpus ids matching ``fts_query``, bm25 best first (ties by id)."""
    if not fts_query:
        return []
    sql = (f"SELECT c.id FROM corpus_fts f JOIN corpus c ON c.rowid = f.rowid "
           f"WHERE corpus_fts MATCH ? "
           f"ORDER BY bm25(corpus_fts, {TITLE_WEIGHT}, {ABSTRACT_WEIGHT}), c.id")
    args: list[Any] = [fts_query]
    if limit is not None:
        sql += " LIMIT ?"
        args.append(int(limit))
    try:
        return [r[0] for r in conn.execute(sql, args)]
    except sqlite3.OperationalError:
        # Quoting makes syntax errors impossible; this guards a stale/missing index.
        return []


def _count(conn: sqlite3.Connection, fts_query: str) -> int:
    if not fts_query:
        return 0
    try:
        return int(conn.execute("SELECT COUNT(*) FROM corpus_fts WHERE corpus_fts MATCH ?",
                                (fts_query,)).fetchone()[0])
    except sqlite3.OperationalError:
        return 0


# ------------------------------------------------------------------ paper metadata
def _authors(raw: Any) -> list[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [raw]
    if not isinstance(raw, list):
        return []
    return [str(a) for a in raw if a][:MAX_AUTHORS]


def _meta(row: sqlite3.Row) -> dict:
    abstract = " ".join((row["abstract"] or "").split())
    if len(abstract) > MAX_ABSTRACT:
        abstract = abstract[: MAX_ABSTRACT - 1].rstrip() + "…"
    return {
        "id": row["id"],
        "title": " ".join((row["title"] or "").split()),
        "authors": _authors(row["authors"]),
        "venue": row["venue_name"] or row["venue_key"] or "",
        "year": int(row["year"]) if row["year"] is not None else None,
        "url": row["landing_url"] or row["pdf_url"] or None,
        "abstract": abstract or None,
        "title_only": not abstract,
    }


def paper_meta(conn: sqlite3.Connection, ids: Iterable[str]) -> list[dict]:
    """PaperMeta dicts (docs §6) for ``ids`` in the given order; unknown ids skipped."""
    ids = list(dict.fromkeys(ids))
    found: dict[str, dict] = {}
    cols = "id, title, authors, venue_name, venue_key, year, landing_url, pdf_url, abstract"
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i:i + _CHUNK]
        q = f"SELECT {cols} FROM corpus WHERE id IN ({','.join('?' * len(chunk))})"
        for row in conn.execute(q, chunk):
            found[row["id"]] = _meta(row)
    return [found[i] for i in ids if i in found]


# ------------------------------------------------------------------ keyword search
def keyword_search(conn: sqlite3.Connection, query: str,
                   limit: int = 100) -> tuple[list[dict], int]:
    """Instant BM25 over title + abstract for the raw user query.

    Stopwords are removed (all words are kept if nothing else remains), the
    terms are OR-ed, titles weigh more. Returns ``(papers, total_matches)``;
    ``papers`` are PaperMeta dicts, best first, at most ``limit``.
    """
    toks = terms([query]) or terms([query], keep_stopwords=True)
    q = or_query(toks)
    if not q:
        return [], 0
    ids = _ranked(conn, q, limit=max(0, int(limit)))
    return paper_meta(conn, ids), _count(conn, q)


# ------------------------------------------------------------------ reading order
def spec_queries(spec: dict) -> dict[str, str]:
    """Named FTS5 queries derived from a spec (all OR queries over quoted terms).

    ``keywords``: terms of the search phrases + variant labels (the prototype's
    best route); ``phrases``: the multi-word phrases verbatim (precision);
    ``query``: the rewritten query; ``V<n>``: each variant's label + inclusion.
    """
    kws = list(spec.get("keywords") or [])
    variants = list(spec.get("variants") or [])
    qs = {
        "keywords": or_query(terms(kws + [v.get("label", "") for v in variants])),
        "phrases": phrase_query(kws),
        "query": or_query(terms([spec.get("rewritten_query", ""), spec.get("label", "")])),
    }
    for v in variants:
        qs[str(v.get("id") or f"V{len(qs)}")] = or_query(
            terms([v.get("label", ""), v.get("inclusion", "")]))
    return {k: q for k, q in qs.items() if q}


def rrf(rankings: Iterable[list[str]], *, k: int = RRF_K) -> dict[str, float]:
    """Reciprocal-rank fusion: id -> sum over rankings of 1 / (k + rank), rank from 1."""
    score: dict[str, float] = {}
    for ranked in rankings:
        for r, pid in enumerate(ranked, start=1):
            score[pid] = score.get(pid, 0.0) + 1.0 / (k + r)
    return score


def build_order(conn: sqlite3.Connection, spec: dict, seed: int) -> tuple[list[str], list[str]]:
    """The reading order: ``(abstract_ids, title_ids)``.

    Every corpus paper appears exactly once: papers with an abstract in
    ``abstract_ids``, title-only papers in ``title_ids``. Within each list the
    papers matched by any spec query come first, by RRF (k=60) over the
    queries of :func:`spec_queries`; papers matched by none follow in an order
    shuffled with ``seed`` (deterministic). Nothing is dropped.
    """
    rows = conn.execute("SELECT id, (abstract IS NOT NULL AND trim(abstract) != '') "
                        "FROM corpus ORDER BY id").fetchall()
    has_abs = {r[0]: bool(r[1]) for r in rows}
    fused = rrf(_ranked(conn, q) for q in spec_queries(spec).values())
    out: list[list[str]] = []
    rng = random.Random(seed)
    for want in (True, False):
        pool = [pid for pid in has_abs if has_abs[pid] is want]
        matched = sorted((pid for pid in pool if pid in fused), key=lambda p: (-fused[p], p))
        rest = [pid for pid in pool if pid not in fused]
        rng.shuffle(rest)
        out.append(matched + rest)
    return out[0], out[1]
