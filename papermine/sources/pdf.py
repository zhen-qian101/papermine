"""PDF download (to /mnt/sandisk) and text extraction.

Tries the OpenAlex OA URL first, then arXiv as a fallback. Files are named by
the paper's stable OpenAlex id so re-runs are idempotent.
"""

from __future__ import annotations

import io
import urllib.request
from pathlib import Path
from typing import Optional

from ..config import CFG

_MAX_CHARS = 200_000
_MAX_PAGES = 60


def pdf_path(paper_id: str) -> Path:
    return CFG.pdf_dir / f"{paper_id}.pdf"


def download(url: str, paper_id: str) -> Optional[Path]:
    """Download a PDF to /mnt/sandisk. Returns the path, or None on failure."""
    CFG.pdf_dir.mkdir(parents=True, exist_ok=True)
    dest = pdf_path(paper_id)
    if dest.exists() and dest.stat().st_size > 1024:
        return dest
    if not url:
        return None
    req = urllib.request.Request(url, headers={"User-Agent": CFG.user_agent})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = resp.read()
    except Exception:  # noqa: BLE001
        return None
    if not data[:5] == b"%PDF-":
        return None  # HTML landing page, not a PDF
    dest.write_bytes(data)
    return dest


def extract_text(path: Path, *, max_chars: int = _MAX_CHARS) -> Optional[str]:
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    try:
        reader = PdfReader(str(path))
    except Exception:  # noqa: BLE001
        return None
    parts: list[str] = []
    total = 0
    for page in reader.pages[:_MAX_PAGES]:
        t = page.extract_text() or ""
        parts.append(t)
        total += len(t)
        if total > max_chars:
            break
    text = "\n".join(parts).strip()
    return text[:max_chars] if text else None


def related_work_section(text: str, *, window: int = 12_000) -> str:
    """Best-effort slice of the intro + related-work discussion for the LLM.

    Returns the region around the first 'related work'/'background' heading, else
    the first ``window`` chars (which usually covers abstract + intro).
    """
    if not text:
        return ""
    low = text.lower()
    for marker in ("related work", "related works", "background and related",
                   "prior work", "background"):
        i = low.find(marker)
        if i != -1:
            start = max(0, i - 1500)
            return text[start : start + window]
    return text[:window]
