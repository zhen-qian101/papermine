"""PMLR (ICML) proceedings: one ``bibliography.bib`` per volume carries title,
authors, abstract, PDF and landing URL for every paper.

``https://proceedings.mlr.press/v<volume>/assets/bib/bibliography.bib``
(ICML 2025 = v267, ICML 2026 = v306).
"""

from __future__ import annotations

import re
from typing import Optional

from ... import net
from ._text import bib_name_to_plain, clean_ws, latex_to_text

BIB_URL = "https://proceedings.mlr.press/v{volume}/assets/bib/bibliography.bib"
METADATA_TTL = 6 * 3600

_ENTRY_SPLIT = re.compile(r"\n@InProceedings\{", re.I)
_FIELD_START = re.compile(r"^\s*(\w+)\s*=\s*", re.M)


def _field_value(entry: str, pos: int) -> tuple[str, int]:
    """Read a ``{...}`` (brace-balanced) or ``"..."`` or bare value starting at ``pos``."""
    if pos >= len(entry):
        return "", pos
    ch = entry[pos]
    if ch == "{":
        depth, i = 0, pos
        while i < len(entry):
            c = entry[i]
            if c == "\\":
                i += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return entry[pos + 1:i], i + 1
            i += 1
        return entry[pos + 1:], len(entry)
    if ch == '"':
        end = entry.find('"', pos + 1)
        end = len(entry) if end < 0 else end
        return entry[pos + 1:end], end + 1
    m = re.match(r"[^,\n}]*", entry[pos:])
    return (m.group(0).strip() if m else ""), pos + (m.end() if m else 0)


def parse_entry(entry: str) -> dict[str, str]:
    """Fields of one BibTeX entry body (text after ``@InProceedings{``)."""
    fields: dict[str, str] = {"_key": entry.split(",", 1)[0].strip()}
    pos = entry.find(",") + 1
    while True:
        m = _FIELD_START.search(entry, pos)
        if not m:
            break
        val, pos = _field_value(entry, m.end())
        fields[m.group(1).lower()] = val
    return fields


def parse_bib(text: str) -> list[dict]:
    """Parse a PMLR volume bibliography → list of normalised dicts
    ``{key, title, authors, abstract, pdf, url, year, pages, month}``."""
    out = []
    for raw in _ENTRY_SPLIT.split("\n" + text)[1:]:
        f = parse_entry(raw)
        authors = [bib_name_to_plain(a) for a in re.split(r"\s+and\s+", f.get("author", "")) if a.strip()]
        year = f.get("year", "").strip()
        out.append({
            "key": f["_key"],                                  # pmlr-v306-abas26a
            "title": latex_to_text(f.get("title")) or "",
            "authors": [a for a in authors if a],
            "abstract": latex_to_text(f.get("abstract")),
            "pdf": clean_ws(f.get("pdf")),
            "url": clean_ws(f.get("url")),
            "year": int(year) if year.isdigit() else None,
            "pages": clean_ws(f.get("pages")),
            "month": clean_ws(f.get("month")),
        })
    return out


def short_key(bib_key: str) -> str:
    """'pmlr-v306-abas26a' → 'abas26a'."""
    return re.sub(r"^pmlr-v\d+-", "", bib_key)


def fetch_volume(volume: int, *, force: bool = False) -> list[dict]:
    """All papers of a PMLR volume (one request; cached with conditional GET)."""
    raw = net.fetch(BIB_URL.format(volume=volume), cache=True,
                    ttl=None if force else METADATA_TTL, timeout=180)
    if raw is None:
        raise net.NetError(f"PMLR volume v{volume} bibliography not found")
    return parse_bib(raw.decode("utf-8", "replace"))


def landing_url(volume: int, key: str) -> str:
    return f"https://proceedings.mlr.press/v{volume}/{short_key(key)}.html"


def pick(entries: list[dict], key: Optional[str]) -> Optional[dict]:
    """Entry by bib key or short key (helper for tests/debugging)."""
    for e in entries:
        if key in (e["key"], short_key(e["key"])):
            return e
    return None
