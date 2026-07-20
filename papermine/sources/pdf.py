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


_DOCLING_CONVERTER = None      # lazily built; model load is expensive


def _quiet_docling() -> None:
    import logging
    for name in ("docling", "docling_ibm_models", "rapidocr", "RapidOCR"):
        logging.getLogger(name).setLevel(logging.ERROR)


def _docling_markdown(path: Path) -> Optional[str]:
    """Convert a PDF to clean markdown via IBM Docling (layout/reading-order/
    tables/formulas aware). Returns None if docling isn't available or fails."""
    global _DOCLING_CONVERTER
    try:
        from docling.document_converter import DocumentConverter
    except ImportError:
        return None
    try:
        if _DOCLING_CONVERTER is None:
            _quiet_docling()
            _DOCLING_CONVERTER = DocumentConverter()
        doc = _DOCLING_CONVERTER.convert(str(path)).document
        return doc.export_to_markdown()
    except Exception:  # noqa: BLE001
        return None


def _pypdf_text(path: Path, max_chars: int) -> Optional[str]:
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


def extract_text(path: Path, *, max_chars: int = _MAX_CHARS) -> Optional[str]:
    """Extract paper text using the configured backend.

    'auto' prefers Docling (much cleaner for scientific PDFs) and falls back to
    pypdf; 'docling'/'pypdf' force one. Docling output is richer, so we don't
    truncate it as aggressively.
    """
    backend = CFG.pdf_backend
    if backend in ("auto", "docling"):
        md = _docling_markdown(path)
        if md:
            return md[:max_chars]
        if backend == "docling":
            return None
    return _pypdf_text(path, max_chars)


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


def references_section(text: str, *, window: int = 16_000) -> str:
    """Best-effort slice of the References/Bibliography at the end of the paper,
    used to mine related works when OpenAlex has no reference data (recent papers).
    """
    if not text:
        return ""
    low = text.lower()
    best = -1
    for marker in ("\nreferences", "references\n", "\nbibliography", "bibliography\n"):
        i = low.rfind(marker)
        if i > best:
            best = i
    if best == -1:
        return text[-window:]
    return text[best : best + window]
