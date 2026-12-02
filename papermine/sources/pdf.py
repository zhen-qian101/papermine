"""PDF download (to the storage root) and text extraction.

:func:`download` fetches one URL with retries/backoff (HTTP 429/5xx, timeouts,
dropped connections), streams to a ``.part`` file with a size cap, verifies it
is a complete PDF (``%PDF-`` header and ``%%EOF`` trailer) and atomically
renames it into place. :func:`download_any` tries several candidate URLs (e.g.
every OpenAlex OA location plus the arXiv copy). Files are named by the
paper's id (filesystem-safe) so re-runs are idempotent.
"""

from __future__ import annotations

import http.client
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterable, Optional

from ..config import CFG

_MAX_CHARS = 300_000
_MAX_PAGES = 80
MAX_PDF_BYTES = 100 * 1024 * 1024
_SAFE = re.compile(r"[^A-Za-z0-9._-]")


def safe_id(paper_id: str) -> str:
    """Filesystem-safe form of an id: any char not in [A-Za-z0-9._-] -> '_'."""
    return _SAFE.sub("_", paper_id or "") or "_"


def pdf_path(paper_id: str) -> Path:
    return CFG.pdf_dir / f"{safe_id(paper_id)}.pdf"


def looks_complete_pdf(path: Path) -> bool:
    """Header ``%PDF-`` and an ``%%EOF`` marker near the end."""
    try:
        size = path.stat().st_size
        if size < 1024:
            return False
        with open(path, "rb") as f:
            if f.read(5) != b"%PDF-":
                return False
            f.seek(max(0, size - 4096))
            return b"%%EOF" in f.read()
    except OSError:
        return False


def _retry_wait(e: urllib.error.HTTPError, attempt: int) -> float:
    ra = e.headers.get("Retry-After") if e.headers else None
    try:
        return min(60.0, float(ra)) if ra else min(30.0, 3.0 * (attempt + 1))
    except ValueError:
        return min(30.0, 3.0 * (attempt + 1))


def download(url: str, paper_id: str, *, retries: int = 3,
             max_bytes: int = MAX_PDF_BYTES, timeout: int = 90) -> Optional[Path]:
    """Download a PDF. Returns the path, or None (not a PDF / gave up).

    Never raises for network or disk problems; a partial file is never left
    at the final path.
    """
    try:
        CFG.pdf_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    dest = pdf_path(paper_id)
    if looks_complete_pdf(dest):
        return dest
    if not url or not url.lower().startswith(("http://", "https://")):
        return None
    tmp = dest.with_name(dest.name + ".part")
    for attempt in range(retries):
        final = attempt == retries - 1
        wait = min(30.0, 3.0 * (attempt + 1))
        req = urllib.request.Request(url, headers={"User-Agent": CFG.user_agent,
                                                   "Accept": "application/pdf,*/*;q=0.8"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                first = resp.read(1024)
                if not first.startswith(b"%PDF-"):
                    return None  # HTML landing page / bot wall, not a PDF
                too_big = False
                with open(tmp, "wb") as out:
                    out.write(first)
                    total = len(first)
                    while True:
                        chunk = resp.read(1 << 16)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            too_big = True
                            break
                        out.write(chunk)
            if too_big:
                return _cleanup(tmp)
            if not looks_complete_pdf(tmp):
                raise http.client.IncompleteRead(b"")  # truncated transfer -> retry
            os.replace(tmp, dest)
            return dest
        except urllib.error.HTTPError as e:
            _cleanup(tmp)
            if e.code not in (408, 425, 429, 500, 502, 503, 504):
                return None
            wait = _retry_wait(e, attempt)
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError,
                TimeoutError) as e:
            _cleanup(tmp)
            if isinstance(e, urllib.error.URLError) and isinstance(
                    getattr(e, "reason", None), str) and "unknown url type" in e.reason:
                return None
        except OSError:  # disk full / permissions: give up cleanly
            return _cleanup(tmp)
        if not final:
            time.sleep(wait)
    return None


def _cleanup(tmp: Path) -> None:
    try:
        tmp.unlink()
    except OSError:
        pass
    return None


def download_any(urls: Iterable[Optional[str]], paper_id: str) -> Optional[Path]:
    """Try each candidate URL in order; first complete PDF wins."""
    dest = pdf_path(paper_id)
    if looks_complete_pdf(dest):
        return dest
    seen: set[str] = set()
    for u in urls:
        if not u or u in seen:
            continue
        seen.add(u)
        p = download(u, paper_id)
        if p:
            return p
    return None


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
        parts: list[str] = []
        total = 0
        for page in reader.pages[:_MAX_PAGES]:
            t = page.extract_text() or ""
            parts.append(t)
            total += len(t)
            if total > max_chars:
                break
    except Exception:  # noqa: BLE001 - malformed PDFs raise many types
        return None
    text = "\n".join(parts).strip()
    return text[:max_chars] if text else None


def extract_text(path: Path, *, max_chars: int = _MAX_CHARS) -> Optional[str]:
    """Extract paper text using the configured backend.

    'auto' prefers Docling (much cleaner for scientific PDFs) and falls back to
    pypdf; 'docling'/'pypdf' force one.
    """
    backend = CFG.pdf_backend
    if backend in ("auto", "docling"):
        md = _docling_markdown(path)
        if md:
            return md[:max_chars]
        if backend == "docling":
            return None
    return _pypdf_text(path, max_chars)


# --------------------------------------------------------------------------- sections
# Optional markdown hashes / bold, optional section number ("6", "6.", "A.1", "VI."),
# then the heading words alone on their line. Heading words must start with a
# capital letter (body-text mentions like "...see related work" are lowercase).
_NUM = (r"(?:#{1,6}[ \t]*)?(?:\*\*)?"
        r"(?:(?:\d+(?:\.\d+)*|(?-i:[A-Z])(?:\.\d+)*|(?-i:[IVXLC]+))\.?[ \t]+)?")
_REF_HEADING = re.compile(
    rf"(?im)^[ \t]*{_NUM}(references|bibliography|reference list|works cited|literature cited)"
    r"[ \t]*:?(?:\*\*)?[ \t]*$")
# pypdf sometimes glues the heading to the first entry: "References Alice Smith, ..."
_REF_INLINE = re.compile(r"(?m)^[ \t]*(?:\d+\.?[ \t]+)?(?:References|REFERENCES)[ \t]+(?=[A-Z\[(])")
_RW_HEADINGS = (
    r"related work|related works|related literature|related research|"
    r"background and related (?:work|works|literature)|prior work|previous work|"
    r"literature review",
    r"background(?: and motivation)?|preliminaries",
)


def _heading_starts(rx: re.Pattern, text: str) -> list[int]:
    return [m.start(1) for m in rx.finditer(text) if m.group(1)[:1].isupper()]


def _pick(starts: list[int], n: int, *, min_frac: float) -> Optional[int]:
    if not starts:
        return None
    if len(starts) == 1:
        return starts[0] if starts[0] >= n * 0.05 else None
    later = [s for s in starts if s >= n * min_frac]
    return later[0] if later else starts[-1]


def references_section(text: str, *, window: int = 16_000) -> str:
    """The References/Bibliography section (up to ``window`` chars), found by a
    heading *line* (not a substring like "preferences"). Returns '' when no
    heading is found (e.g. the bibliography was cut off by extraction limits)."""
    if not text:
        return ""
    n = len(text)
    start = _pick(_heading_starts(_REF_HEADING, text), n, min_frac=0.25)
    if start is None:
        start = _pick([m.start() for m in _REF_INLINE.finditer(text)], n, min_frac=0.25)
    if start is None:
        return ""
    return text[start: start + window]


def related_work_section(text: str, *, window: int = 12_000) -> str:
    """Best-effort slice of the related-work discussion for the LLM.

    Looks for a related-work heading *line* (then 'background'-style headings),
    returning the region from just before it; else the first ``window`` chars
    (abstract + intro), which usually discusses prior work too.
    """
    if not text:
        return ""
    for alts in _RW_HEADINGS:
        rx = re.compile(rf"(?im)^[ \t]*{_NUM}({alts})\b[^\n.,;]{{0,30}}$")
        starts = _heading_starts(rx, text)
        if starts:
            start = max(0, starts[0] - 200)
            return text[start: start + window]
    return text[:window]
