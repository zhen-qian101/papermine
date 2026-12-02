"""ML venues (ICML / ICLR / NeurIPS / COLM): merge camera-ready proceedings with
the conference virtual-site dump (decision tier, OpenReview forum ids, 2025
abstracts) and build corpus records.

Merge rules
-----------
1. A proceedings item is matched to a dump paper by proceedings hash (COLM 2026
   dumps link the proceedings page), else by exact normalised title, else —
   for camera-ready title changes — by author-surname overlap + title similarity.
2. Matched → one record; unmatched dump papers (accepted on OpenReview but not
   (yet) in the proceedings) → their own record; unmatched proceedings → own record.
3. Ids: ``openreview:<forum>`` when a forum id is known, else
   ``iclr:<year>/<hash>`` / ``nips:<year>/<hash>`` / ``colm:<year>/<hash>`` /
   ``pmlr:v<volume>/<key>``.
"""

from __future__ import annotations

from typing import Iterator, Optional

from ... import net
from . import pmlr, proceedings, virtual_dump
from ._text import author_overlap, norm_title, surname_key, title_similarity

ID_PREFIX = {"iclr": "iclr", "neurips": "nips", "colm": "colm"}
PROC_TRACKS = {"Conference": "main", "Datasets_and_Benchmarks_Track": "datasets_and_benchmarks",
               "Position_Paper_Track": "position",
               "Evaluations_and_Datasets_Track": "evaluations_and_datasets"}


# ----------------------------------------------------------------- source loading
def _proceedings_items(spec, force: bool) -> list[dict]:
    """Normalised camera-ready items ``{title, authors, abstract, pdf_url, landing_url, ...}``."""
    p = spec.params
    if p.get("pmlr_volume"):
        vol = int(p["pmlr_volume"])
        out = []
        for e in pmlr.fetch_volume(vol, force=force):
            key = pmlr.short_key(e["key"])
            out.append({"title": e["title"], "authors": e["authors"], "abstract": e["abstract"],
                        "pdf_url": e["pdf"], "landing_url": e["url"] or pmlr.landing_url(vol, key),
                        "local_id": f"pmlr:v{vol}/{key}", "track": None,
                        "ext": {"pmlr_key": key}, "proc_hash": None})
        return out
    site = p.get("proceedings")
    if not site:
        return []
    try:
        items = proceedings.list_papers(site, spec.year, force=force)
    except net.NetError:
        if p.get("proceedings_optional"):
            return []
        raise
    prefix = ID_PREFIX[site]
    return [{"title": it["title"], "authors": it["authors"], "abstract": None,
             "pdf_url": it["pdf_url"], "landing_url": it["abstract_url"],
             "local_id": f"{prefix}:{spec.year}/{it['hash']}",
             "track": PROC_TRACKS.get(it["track"], it["track"].lower()),
             "ext": {"proc_hash": it["hash"], "proc_track": it["track"],
                     "abstract_url": it["abstract_url"]},
             "proc_hash": it["hash"]} for it in items]


def _dump_papers(spec, force: bool) -> list[dict]:
    p = spec.params
    out: list[dict] = []
    if p.get("dump"):
        host, conf = p["dump"]
        rows = virtual_dump.fetch_rows(host, conf, spec.year, force=force)
        out = virtual_dump.accepted(rows, p["groups"])
    if p.get("forum_page"):
        page = net.fetch_text(p["forum_page"], cache=True,
                              ttl=None if force else virtual_dump.METADATA_TTL)
        if page is None:
            raise net.NetError(f"{spec.key}: accepted-papers page missing ({p['forum_page']})")
        group = p["groups"][0]
        for e in virtual_dump.forum_links(page):
            badges = " ".join(e["badges"]).lower()
            out.append({"forum": e["forum"], "title": e["title"], "abstract": None,
                        "authors": e["authors"],
                        "decision": "oral" if "oral" in badges else
                                    "spotlight" if "spotlight" in badges else "poster",
                        "award": next((b for b in e["badges"] if "award" in b.lower()), None),
                        "track": "main", "or_venueid": group, "topic": None,
                        "proc_hash": None, "proc_track": None})
    return out


# ----------------------------------------------------------------- merging
_STOP = {"a", "an", "the", "of", "for", "and", "in", "on", "with", "to", "via", "by", "from",
         "is", "are", "at", "as", "towards", "toward", "using", "through", "into", "its", "your"}


def _tokens(title: str) -> set[str]:
    return {w for w in norm_title(title).split() if w not in _STOP and len(w) > 1}


def _fuzzy_ok(ov: float, sim: float) -> bool:
    return (ov >= 0.6 and sim >= 0.45) or (ov >= 0.3 and sim >= 0.8) or sim >= 0.9


def merge(procs: list[dict], dump: list[dict]) -> list[tuple[Optional[dict], Optional[dict]]]:
    """Pair proceedings items with dump papers → ``[(proc|None, dump|None)]``.

    Passes: (1) proceedings hash / exact normalised title; (2) fuzzy — candidates
    share an author surname or title words, accepted on author overlap + title
    similarity; (3) identical author sets that are unique among the leftovers
    (camera-ready retitles such as 'Position: X' → 'Position: Y').
    """
    pairs: list[tuple[Optional[dict], Optional[dict]]] = []
    used: set[int] = set()
    by_hash = {d["proc_hash"]: i for i, d in enumerate(dump) if d.get("proc_hash")}
    by_title: dict[str, list[int]] = {}
    for i, d in enumerate(dump):
        by_title.setdefault(norm_title(d["title"]), []).append(i)

    deferred: list[dict] = []
    for pr in procs:
        idx = by_hash.get(pr.get("proc_hash")) if pr.get("proc_hash") else None
        if idx is None or idx in used:
            idx = next((i for i in by_title.get(norm_title(pr["title"]), []) if i not in used), None)
        if idx is None:
            deferred.append(pr)
            continue
        used.add(idx)
        pairs.append((pr, dump[idx]))

    # (2) fuzzy pass over the leftovers only (small sets)
    left = [i for i in range(len(dump)) if i not in used]
    by_author: dict[str, set[int]] = {}
    by_word: dict[str, set[int]] = {}
    for i in left:
        for a in dump[i].get("authors") or []:
            by_author.setdefault(surname_key(a), set()).add(i)
        for w in _tokens(dump[i]["title"]):
            by_word.setdefault(w, set()).add(i)
    still: list[dict] = []
    for pr in deferred:
        cands: set[int] = set()
        for a in pr.get("authors") or []:
            cands |= by_author.get(surname_key(a), set())
        words = _tokens(pr["title"])
        counts: dict[int, int] = {}
        for w in words:
            for i in by_word.get(w, ()):
                counts[i] = counts.get(i, 0) + 1
        cands |= {i for i, c in counts.items() if words and c >= max(2, len(words) // 2)}
        best, best_score = None, 0.0
        for i in cands - used:
            d = dump[i]
            ov = author_overlap(pr.get("authors") or [], d.get("authors") or [])
            sim = title_similarity(pr["title"], d["title"])
            if _fuzzy_ok(ov, sim) and ov + sim > best_score:
                best, best_score = i, ov + sim
        if best is None:
            still.append(pr)
            continue
        used.add(best)
        pairs.append((pr, dump[best]))

    # (3) identical author sets, unique on both sides among the leftovers
    left = [i for i in range(len(dump)) if i not in used]
    full: dict[int, list[int]] = {}
    for k, pr in enumerate(still):
        full[k] = [i for i in left
                   if author_overlap(pr.get("authors") or [], dump[i].get("authors") or []) == 1.0]
    claimed: dict[int, int] = {}
    for k, idxs in full.items():
        if len(idxs) == 1:
            claimed[idxs[0]] = -1 if idxs[0] in claimed else k
    for k, pr in enumerate(still):
        idxs = full[k]
        if len(idxs) == 1 and claimed.get(idxs[0]) == k:
            used.add(idxs[0])
            pairs.append((pr, dump[idxs[0]]))
        else:
            pairs.append((pr, None))
    pairs.extend((None, d) for i, d in enumerate(dump) if i not in used)
    return pairs


def build_record(spec, pr: Optional[dict], d: Optional[dict]) -> dict:
    """One corpus record from a (proceedings, dump) pair."""
    forum = (d or {}).get("forum")
    rid = f"openreview:{forum}" if forum else (pr or {}).get("local_id")
    if not rid:  # dump-only paper without forum id or proceedings hash (rare)
        rid = f"{ID_PREFIX.get(spec.params.get('proceedings') or '', spec.key.split('-')[0])}:" \
              f"{spec.year}/t-{norm_title(d['title']).replace(' ', '-')[:80]}"
    ext: dict = {}
    if pr:
        ext.update(pr.get("ext") or {})
    if d:
        ext.update({k: v for k, v in (("decision", d.get("decision")),
                                      ("or_venueid", d.get("or_venueid")),
                                      ("topic", d.get("topic")),
                                      ("award", d.get("award"))) if v})
        if d.get("proc_hash") and "proc_hash" not in ext:
            ext["proc_hash"] = d["proc_hash"]
    ext["in_proceedings"] = pr is not None
    title = (pr or {}).get("title") or (d or {}).get("title") or ""
    if pr and d and norm_title(pr["title"]) != norm_title(d["title"]):
        ext["openreview_title"] = d["title"]
    month = spec.params.get("month")
    landing = (pr or {}).get("landing_url") or (f"https://openreview.net/forum?id={forum}" if forum else None)
    return {
        "id": rid,
        "venue_key": spec.key,
        "venue_name": spec.label,
        "year": spec.year,
        "track": (d or {}).get("track") or (pr or {}).get("track") or "main",
        "tier": "main",
        "title": title,
        "authors": (pr or {}).get("authors") or (d or {}).get("authors") or [],
        "abstract": (pr or {}).get("abstract") or (d or {}).get("abstract"),
        "pdf_url": (pr or {}).get("pdf_url"),
        "landing_url": landing,
        "doi": None,
        "arxiv_id": None,
        "openreview_id": forum,
        "pub_date": f"{spec.year:04d}-{int(month):02d}" if month else str(spec.year),
        "ext": {k: v for k, v in ext.items() if v not in (None, "", [])},
    }


def iter_venue(spec, *, force: bool = False) -> Iterator[dict]:
    """Corpus records for an ML VenueSpec (deduplicated by id)."""
    procs = _proceedings_items(spec, force)
    dump = _dump_papers(spec, force)
    supplementary = bool(spec.params.get("proceedings_supplementary"))
    seen: set[str] = set()
    for pr, d in merge(procs, dump):
        if supplementary and d is None:
            continue       # proceedings item not in the authoritative accepted list
        rec = build_record(spec, pr, d)
        if rec["id"] in seen or not rec["title"]:
            continue
        seen.add(rec["id"])
        yield rec
