"""arXiv id helpers (no network): normalisation, abs/PDF URLs, id extraction."""

from __future__ import annotations

import re
from typing import Optional

_NEW = r"\d{4}\.\d{4,5}"
_OLD = r"[a-z][a-z\-]*(?:\.[A-Z]{2})?/\d{7}"
_ID_RE = re.compile(rf"(?<![\w.])(?:arxiv:\s*)?({_NEW}|{_OLD})(v\d+)?(?![\w])", re.I)
_URL_RE = re.compile(rf"arxiv\.org/(?:abs|pdf|html)/({_NEW}|{_OLD})(v\d+)?", re.I)


def normalize(arxiv_id: Optional[str], *, keep_version: bool = False) -> Optional[str]:
    """'arXiv:2506.07528v2' / 'https://arxiv.org/abs/2506.07528' → '2506.07528'.

    Returns None when no arXiv id can be recognised.
    """
    if not arxiv_id:
        return None
    s = str(arxiv_id).strip()
    m = _URL_RE.search(s) or _ID_RE.search(s)
    if not m:
        return None
    base = m.group(1)
    if "/" in base:                      # old-style: archive part is lowercase
        arch, num = base.split("/", 1)
        base = f"{arch.lower()}/{num}"
    if keep_version and m.group(2):
        return base + m.group(2).lower()
    return base


def abs_url(arxiv_id: str) -> str:
    """Landing page URL for an arXiv id."""
    return f"https://arxiv.org/abs/{normalize(arxiv_id, keep_version=True) or arxiv_id}"


def pdf_url(arxiv_id: str) -> str:
    """PDF URL for an arXiv id (latest version unless a version is given)."""
    return f"https://arxiv.org/pdf/{normalize(arxiv_id, keep_version=True) or arxiv_id}"


def find_ids(text: Optional[str]) -> list[str]:
    """All distinct arXiv ids mentioned in ``text`` (URLs or 'arXiv:' forms), in order."""
    if not text:
        return []
    out: list[str] = []
    found = list(_URL_RE.finditer(text)) + list(re.finditer(rf"arxiv:\s*({_NEW}|{_OLD})", text, re.I))
    for m in sorted(found, key=lambda m: m.start()):
        nid = normalize(m.group(0))
        if nid and nid not in out:
            out.append(nid)
    return out
