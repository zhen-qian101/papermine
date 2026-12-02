"""Camera-ready "paper_files" proceedings sites (same software on all three):

* ICLR    — ``https://proceedings.iclr.cc/paper_files/paper/<year>``
* NeurIPS — ``https://papers.nips.cc/paper_files/paper/<year>`` (the year page is
  the Creative-AI volume; the main volume is linked as ``vol<N>-main-conference``)
* COLM    — ``https://proceedings.colm.cc/paper_files/paper/<year>``

List page → hash, track, title, authors. Per paper: abstract page
``/hash/<hash>-Abstract-<Track>.html`` and PDF ``/file/<hash>-Paper-<Track>.pdf``.
"""

from __future__ import annotations

import html
import re
from typing import Optional

from ... import net
from ._text import clean_ws, html_to_text

SITES = {
    "iclr": "https://proceedings.iclr.cc",
    "neurips": "https://papers.nips.cc",
    "colm": "https://proceedings.colm.cc",
}
LIST_TTL = 6 * 3600
ABSTRACT_TTL = 30 * 24 * 3600        # camera-ready abstract pages practically never change

_ITEM_SPLIT = re.compile(r"<li\b", re.I)


def list_url(site: str, year: int) -> str:
    return f"{SITES[site]}/paper_files/paper/{year}"


def abstract_url(site: str, year: int, h: str, track: str = "Conference") -> str:
    return f"{SITES[site]}/paper_files/paper/{year}/hash/{h}-Abstract-{track}.html"


def pdf_url(site: str, year: int, h: str, track: str = "Conference") -> str:
    return f"{SITES[site]}/paper_files/paper/{year}/file/{h}-Paper-{track}.pdf"


def main_volume_link(page: str, year: int) -> Optional[str]:
    """NeurIPS: href of the 'vol<N>-main-conference' page linked from the year page."""
    m = re.search(rf'href="(/paper_files/paper/{year}/vol\d+-main-conference)"', page)
    return m.group(1) if m else None


def parse_list(page: str, year: int) -> list[dict]:
    """Parse a list page → ``[{hash, track, title, authors}]`` (order preserved, deduped by hash)."""
    link = re.compile(
        rf'href="/paper_files/paper/{year}/hash/([0-9a-f]{{32}})-Abstract-([A-Za-z_]+)\.html"[^>]*>(.*?)</a>',
        re.S)
    authors_re = re.compile(r'<span class="paper-authors">(.*?)</span>', re.S)
    out, seen = [], set()
    for chunk in _ITEM_SPLIT.split(page):
        m = link.search(chunk)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        am = authors_re.search(chunk, m.end())
        names = (html_to_text(am.group(1)) or "") if am else ""
        authors = [a.strip() for a in names.split(",") if a.strip()]
        out.append({"hash": m.group(1), "track": m.group(2),
                    "title": html_to_text(m.group(3)) or "", "authors": authors})
    return out


def list_papers(site: str, year: int, *, force: bool = False) -> list[dict]:
    """All papers listed for ``site``/``year`` plus derived URLs. Raises NetError if missing."""
    url = list_url(site, year)
    page = net.fetch_text(url, cache=True, ttl=None if force else LIST_TTL, timeout=120)
    if page is None:
        raise net.NetError(f"{site} proceedings {year} not found ({url})")
    vol = main_volume_link(page, year)
    if vol:
        page = net.fetch_text(SITES[site] + vol, cache=True, ttl=None if force else LIST_TTL,
                              timeout=120)
        if page is None:
            raise net.NetError(f"{site} proceedings {year}: main volume page missing")
    items = parse_list(page, year)
    for it in items:
        it["abstract_url"] = abstract_url(site, year, it["hash"], it["track"])
        it["pdf_url"] = pdf_url(site, year, it["hash"], it["track"])
    return items


def parse_abstract_page(page: str) -> dict:
    """Abstract page → ``{abstract, doi, pdf_url, pub_date, title}`` (None when absent)."""
    def meta(name: str) -> Optional[str]:
        m = re.search(rf'<meta name="{name}" content="([^"]*)"', page)
        return clean_ws(html.unescape(m.group(1))) if m else None

    abstract = None
    m = re.search(r'class="paper-abstract"[^>]*>(.*?)</section>', page, re.S)
    if m:
        abstract = html_to_text(m.group(1))
    else:  # older template: <h4>Abstract</h4> <p>...</p>
        m = re.search(r"<h\d[^>]*>\s*Abstract\s*</h\d>(.*?)</(?:div|section)>", page, re.S | re.I)
        if m:
            abstract = html_to_text(m.group(1))
    pdf = meta("citation_pdf_url")
    if pdf and not pdf.startswith("http"):
        pdf = "https://" + pdf.lstrip("/")
    return {"abstract": abstract, "doi": meta("citation_doi"), "pdf_url": pdf,
            "pub_date": meta("citation_publication_date"), "title": meta("citation_title")}


def fetch_abstract_page(url: str) -> Optional[dict]:
    """Fetch + parse one abstract page (disk-cached for 30 days). None on 404."""
    page = net.fetch_text(url, cache=True, ttl=ABSTRACT_TTL, timeout=60)
    return None if page is None else parse_abstract_page(page)
