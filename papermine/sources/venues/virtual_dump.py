"""Conference "virtual site" dumps: every accepted paper with decision and
OpenReview forum id (abstracts only in the 2025 dumps).

``https://<host>/static/virtual/data/<conf>-<year>-orals-posters.json``
(iclr.cc, neurips.cc, icml.cc, colm.cc). A paper appears once per event
(Oral + Poster), so rows are deduped by forum id (else proceedings hash, else
normalised title). Rows whose ``sourceurl`` is not one of the venue's
OpenReview groups (TMLR/JMLR/blog/satellite rows) are dropped.
"""

from __future__ import annotations

import re
from typing import Optional

from ... import net
from ._text import clean_ws, norm_title

DUMP_URL = "https://{host}/static/virtual/data/{conf}-{year}-orals-posters.json"
METADATA_TTL = 6 * 3600
_GROUP_PREFIX = "https://openreview.net/group?id="
_FORUM_RE = re.compile(r"forum\?id=([\w-]+)")
_HASH_RE = re.compile(r"/hash/([0-9a-f]{32})-Abstract-([A-Za-z_]+)\.html")

# OpenReview group suffix → corpus track
TRACKS = {
    "Conference": "main",
    "Datasets_and_Benchmarks_Track": "datasets_and_benchmarks",
    "Evaluations_and_Datasets_Track": "evaluations_and_datasets",
    "Position_Paper_Track": "position",
}


def dump_url(host: str, conf: str, year: int) -> str:
    return DUMP_URL.format(host=host, conf=conf, year=year)


def fetch_rows(host: str, conf: str, year: int, *, force: bool = False) -> list[dict]:
    """Raw rows of a dump (cached with conditional GET). Raises NetError if missing."""
    url = dump_url(host, conf, year)
    data = net.fetch_json(url, cache=True, ttl=None if force else METADATA_TTL, timeout=180)
    if data is None:
        raise net.NetError(f"virtual-site dump not found: {url}")
    return data.get("results", data) if isinstance(data, dict) else data


def normalize_decision(decision: Optional[str]) -> Optional[str]:
    """'Accept (Oral)' → 'oral'; '(spotlight poster)' → 'spotlight'; '(regular)' → 'poster'."""
    if not decision:
        return None
    d = decision.lower()
    for word in ("oral", "spotlight", "poster"):
        if word in d:
            return word
    if "regular" in d:
        return "poster"
    return "accept" if "accept" in d else clean_ws(d)


def accepted(rows: list[dict], groups: list[str]) -> list[dict]:
    """Distinct accepted papers from dump rows restricted to OpenReview ``groups``
    (venue ids such as ``ICLR.cc/2026/Conference``).

    Returns ``[{forum, title, abstract, authors, decision, track, or_venueid,
    topic, proc_hash, proc_track}]``. Rows of the same paper (Oral + Poster
    events) are merged by forum id / proceedings hash, or by normalised title
    when a row carries neither.
    """
    allowed = {_GROUP_PREFIX + g: g for g in groups}
    out: list[dict] = []
    by_id: dict[str, int] = {}
    by_title: dict[str, int] = {}
    for x in rows:
        group = allowed.get(x.get("sourceurl") or "")
        if not group or not x.get("name"):
            continue
        paper_url = x.get("paper_url") or ""
        fm = _FORUM_RE.search(paper_url)
        hm = _HASH_RE.search(paper_url)
        forum = fm.group(1) if fm else None
        phash = hm.group(1) if hm else None
        ident = forum or phash
        tkey = norm_title(x["name"])
        is_oral = (x.get("eventtype") or "").lower() == "oral"
        idx = by_id.get(ident) if ident else None
        if idx is None:
            j = by_title.get(tkey)
            # same title: merge when at most one of the two rows carries an id
            if j is not None and (not ident or not (out[j]["forum"] or out[j]["proc_hash"])):
                idx = j
        if idx is not None:
            prev = out[idx]
            if is_oral:
                prev["decision"] = "oral"
            if not prev.get("abstract") and x.get("abstract"):
                prev["abstract"] = clean_ws(x["abstract"])
            if forum and not prev["forum"]:
                prev["forum"] = forum
            if phash and not prev["proc_hash"]:
                prev["proc_hash"], prev["proc_track"] = phash, hm.group(2)
            if ident:
                by_id[ident] = idx
            continue
        out.append({
            "forum": forum,
            "title": clean_ws(x["name"]) or "",
            "abstract": clean_ws(x.get("abstract")),
            "authors": [a.get("fullname", "").strip() for a in (x.get("authors") or [])
                        if isinstance(a, dict) and a.get("fullname")],
            "decision": "oral" if is_oral else normalize_decision(x.get("decision")),
            "track": TRACKS.get(group.rsplit("/", 1)[-1], "main"),
            "or_venueid": group,
            "topic": x.get("topic") or None,
            "proc_hash": phash,
            "proc_track": hm.group(2) if hm else None,
        })
        if ident:
            by_id[ident] = len(out) - 1
        by_title.setdefault(tkey, len(out) - 1)
    return out


def forum_links(page: str) -> list[dict]:
    """Accepted papers from an HTML page of OpenReview forum links (e.g.
    colmweb.org/2025/AcceptedPapers.html): ``[{forum, title, authors, badges}]``.
    ``authors`` come from the ``<em>`` that follows the link; ``badges`` are the
    texts of preceding ``<span class="badge">`` elements (e.g. 'Spotlight')."""
    import html as _html
    out, seen = [], set()
    link = re.compile(r'href="https://openreview\.net/forum\?id=([\w-]+)"[^>]*>(.*?)</a>', re.S)
    for block in re.split(r"<p\b", page):
        m = link.search(block)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        em = re.search(r"<em>(.*?)</em>", block[m.end():], re.S)
        names = _html.unescape(re.sub(r"<[^>]+>", "", em.group(1))) if em else ""
        badges = [clean_ws(_html.unescape(re.sub(r"<[^>]+>", "", b))) or ""
                  for b in re.findall(r'<span class="badge[^"]*">(.*?)</span>', block[:m.start()], re.S)]
        out.append({
            "forum": m.group(1),
            "title": clean_ws(_html.unescape(re.sub(r"<[^>]+>", "", m.group(2)))) or "",
            "authors": [a.strip() for a in names.split(",") if a.strip()],
            "badges": [re.sub(r"^[^A-Za-z]+", "", b) for b in badges if b],
        })
    return out
