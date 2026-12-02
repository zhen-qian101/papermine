"""ACL Anthology ingest from the collection XMLs on GitHub (stdlib only).

Source: ``https://raw.githubusercontent.com/acl-org/acl-anthology/master/data/xml/<cid>.xml``
(branch **master**; gzip + ETag conditional GET via :mod:`papermine.net`).

Handles both PDF markups:
  * current (since the 2026-08 refactor): ``<pdf hash="96890ff2"/>`` (hash = CRC32 of the PDF)
  * legacy: ``<url hash="...">2020.acl-main.1</url>``
Skips ``<frontmatter>`` (the volume's ``.0`` PDF; a different tag, never a paper)
and papers marked ``<removed>``/``<retracted>``. DOIs are read from the XML only
(the 10.18653 scheme changed in Oct 2026; never construct them).
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Iterator, Optional

from ... import net
from ._text import clean_ws

RAW = "https://raw.githubusercontent.com/acl-org/acl-anthology/master/data/xml/{cid}.xml"
SITE = "https://aclanthology.org/"
METADATA_TTL = 6 * 3600   # seconds a cached collection is reused without revalidation

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}


# ----------------------------------------------------------------- text helpers
def flatten(el: Optional[ET.Element]) -> Optional[str]:
    """Inline markup → plain text. ``<tex-math>`` becomes ``$...$``; every other
    tag (fixed-case, url, b, i, ...) keeps only its text."""
    if el is None:
        return None
    parts: list[str] = []

    def walk(e: ET.Element) -> None:
        if e.tag == "tex-math":
            parts.append("$" + "".join(e.itertext()) + "$")
            return
        if e.text:
            parts.append(e.text)
        for c in e:
            walk(c)
            if c.tail:
                parts.append(c.tail)

    walk(el)
    return clean_ws("".join(parts))


def person_name(el: ET.Element) -> str:
    first = (el.findtext("first") or "").strip()
    last = (el.findtext("last") or "").strip()
    return clean_ws(f"{first} {last}") or ""


def month_number(month: Optional[str]) -> Optional[int]:
    """'July' / 'July-August' / '06--11 Jul' / '7' → 7 (first month mentioned)."""
    if not month:
        return None
    m = month.strip().lower()
    if m.isdigit() and 1 <= int(m) <= 12:
        return int(m)
    for word in re.findall(r"[a-z]+", m):
        for name, num in _MONTHS.items():
            if len(word) >= 3 and name.startswith(word):
                return num
    return None


# ----------------------------------------------------------------- data model
@dataclass
class AclPaper:
    anthology_id: str                 # 2026.acl-long.1
    collection: str                   # 2026.acl
    volume: str                       # 2026.acl-long
    volume_type: str                  # proceedings | journal
    venues: list[str]                 # <venue> slugs of the volume
    year: Optional[int]
    month: Optional[str]
    booktitle: Optional[str]
    title: str
    authors: list[str]
    abstract: Optional[str]
    pages: Optional[str]
    doi: Optional[str]
    bibkey: Optional[str]
    pdf_url: Optional[str]
    pdf_hash: Optional[str]
    landing_url: str
    ingest_date: Optional[str]
    awards: list[str] = field(default_factory=list)
    n_revisions: int = 0
    withdrawn: Optional[str] = None   # 'removed' | 'retracted' | None


def _pdf(p: ET.Element, full_id: str) -> tuple[Optional[str], Optional[str]]:
    """(pdf_url, crc32 hash) from ``<pdf hash>`` (current) or ``<url>`` (legacy)."""
    pdf = p.find("pdf")
    if pdf is not None:
        return f"{SITE}{full_id}.pdf", (pdf.get("hash") or None)
    for u in p.findall("url"):
        txt = (u.text or "").strip()
        if not txt:
            continue
        if u.get("hash") is not None or not re.match(r"^[a-z]+://", txt):
            return f"{SITE}{txt}.pdf", (u.get("hash") or None)
        if txt.lower().endswith(".pdf"):
            return txt, None
    return None, None


def parse_collection(xml_bytes: bytes, *, include_withdrawn: bool = False) -> Iterator[AclPaper]:
    """Yield every paper of a collection XML (frontmatter is never yielded)."""
    root = ET.fromstring(xml_bytes)
    cid = root.get("id") or ""
    for vol in root.findall("volume"):
        full_vol = f"{cid}-{vol.get('id')}"
        vtype = vol.get("type", "proceedings")
        meta = vol.find("meta")
        venues = [v.text or "" for v in meta.findall("venue")] if meta is not None else []
        year = meta.findtext("year") if meta is not None else None
        booktitle = flatten(meta.find("booktitle")) if meta is not None else None
        month = meta.findtext("month") if meta is not None else None
        for p in vol.findall("paper"):
            withdrawn = ("removed" if p.find("removed") is not None else
                         "retracted" if p.find("retracted") is not None else None)
            if withdrawn and not include_withdrawn:
                continue
            pid = f"{full_vol}.{p.get('id')}"
            doi = (p.findtext("doi") or "").strip() or None
            pdf_url, pdf_hash = _pdf(p, pid)
            yield AclPaper(
                anthology_id=pid, collection=cid, volume=full_vol, volume_type=vtype,
                venues=venues, year=int(year) if year and year.strip().isdigit() else None,
                month=p.findtext("month") or month, booktitle=booktitle,
                title=flatten(p.find("title")) or "",
                authors=[n for n in (person_name(a) for a in p.findall("author")) if n],
                abstract=flatten(p.find("abstract")),
                pages=p.findtext("pages"), doi=doi, bibkey=p.findtext("bibkey"),
                pdf_url=pdf_url, pdf_hash=pdf_hash, landing_url=f"{SITE}{pid}/",
                ingest_date=vol.get("ingest-date"),
                awards=[a.get("name") or "" for a in p.findall("award")],
                n_revisions=len(p.findall("revision")), withdrawn=withdrawn,
            )


# ----------------------------------------------------------------- fetching
_PARSED: dict[tuple[str, str], dict[str, list[AclPaper]]] = {}


def fetch_collection(cid: str, *, force: bool = False) -> bytes:
    """Collection XML bytes (cached on disk; conditional GET). Raises NetError if missing."""
    data = net.fetch(RAW.format(cid=cid), cache=True, ttl=None if force else METADATA_TTL,
                     timeout=120)
    if data is None:
        raise net.NetError(f"ACL Anthology collection {cid!r} not found on GitHub (404)")
    return data


def collection_volumes(cid: str, *, force: bool = False) -> dict[str, list[AclPaper]]:
    """``{volume_full_id: [papers]}`` for one collection, parsed once per process
    per content version (the shared ``<year>.findings.xml`` is ~14 MB)."""
    data = fetch_collection(cid, force=force)
    key = (cid, hashlib.sha1(data).hexdigest())
    if key not in _PARSED:
        vols: dict[str, list[AclPaper]] = {}
        for paper in parse_collection(data):
            vols.setdefault(paper.volume, []).append(paper)
        for k in [k for k in _PARSED if k[0] == cid]:
            del _PARSED[k]
        _PARSED[key] = vols
    return _PARSED[key]


# ----------------------------------------------------------------- records
def classify_volume(volume_id: str, volume_type: str = "proceedings",
                    kind: str = "conference") -> tuple[str, str]:
    """(tier, track) for an anthology volume id such as '2026.findings-acl'."""
    v = volume_id.split(".", 1)[-1].lower()            # 'acl-long', 'findings-acl', 'tacl-1'
    if volume_type == "journal" or kind == "journal":
        return "journal", "journal"
    if kind == "workshop":
        return "workshop", "workshop"
    if v.startswith("findings"):
        return "findings", "findings"
    suffix = v.split("-", 1)[-1] if "-" in v else v
    if suffix in ("long", "short", "main"):
        return "main", suffix
    if suffix.startswith("demo"):
        return "demo", "demo"
    if suffix == "industry":
        return "industry", "industry"
    if suffix in ("srw",):
        return "other", "srw"
    if suffix.startswith("tutorial"):
        return "other", "tutorial"
    if suffix.isdigit():
        return "main", "main"                           # single-volume: conll-1, lrec-1
    return "other", suffix


def to_record(p: AclPaper, *, venue_key: str, venue_name: str, kind: str) -> dict:
    """AclPaper → corpus record dict (spec §3.1 columns)."""
    tier, track = classify_volume(p.volume, p.volume_type, kind)
    mnum = month_number(p.month)
    pub_date = (f"{p.year:04d}-{mnum:02d}" if p.year and mnum else
                (f"{p.year:04d}" if p.year else None))
    ext = {"anthology_id": p.anthology_id, "volume": p.volume, "crc32": p.pdf_hash,
           "bibkey": p.bibkey, "pages": p.pages}
    if p.awards:
        ext["awards"] = p.awards
    if p.n_revisions:
        ext["revisions"] = p.n_revisions
    return {
        "id": f"acl:{p.anthology_id}",
        "venue_key": venue_key,
        "venue_name": venue_name,
        "year": p.year,
        "track": track,
        "tier": tier,
        "title": p.title,
        "authors": p.authors,
        "abstract": p.abstract,
        "pdf_url": p.pdf_url,
        "landing_url": p.landing_url,
        "doi": p.doi,
        "arxiv_id": None,
        "openreview_id": None,
        "pub_date": pub_date,
        "ext": {k: v for k, v in ext.items() if v not in (None, "", [])},
    }


def iter_venue(spec, *, force: bool = False) -> Iterator[dict]:
    """Corpus records for an ACL-family VenueSpec.

    ``spec.params``: ``collections`` (list of collection ids) and either
    ``volumes`` (explicit full volume ids, in order) or ``all_volumes=True``.
    A listed volume that is missing raises NetError (configuration drift).
    """
    params = spec.params
    by_vol: dict[str, list[AclPaper]] = {}
    for cid in params["collections"]:
        by_vol.update(collection_volumes(cid, force=force))
    wanted = list(by_vol) if params.get("all_volumes") else list(params["volumes"])
    seen: set[str] = set()
    for vol in wanted:
        if vol not in by_vol:
            raise net.NetError(f"{spec.key}: volume {vol!r} not found in {params['collections']}")
        for paper in by_vol[vol]:
            if paper.anthology_id in seen:
                continue
            seen.add(paper.anthology_id)
            yield to_record(paper, venue_key=spec.key, venue_name=spec.label, kind=spec.kind)
