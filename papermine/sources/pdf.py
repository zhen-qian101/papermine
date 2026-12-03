"""PDF download (to the storage root) and text extraction.

:func:`download` fetches one URL with retries/backoff (HTTP 429/5xx, timeouts,
dropped connections), streams to a ``.part`` file with a size cap, verifies it
is a complete PDF (``%PDF-`` header and ``%%EOF`` trailer) and atomically
renames it into place. :func:`download_any` tries several candidate URLs (e.g.
every OpenAlex OA location plus the arXiv copy). Files are named by the
paper's id (filesystem-safe) so re-runs are idempotent.
"""

from __future__ import annotations

import bisect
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
# LREC splits its bibliography into "Bibliographical References" and "Language
# Resource References" (datasets/tools); both are reference lists.
_REF_HEADING = re.compile(
    rf"(?im)^[ \t]*{_NUM}(references|bibliography|reference list|works cited|literature cited"
    r"|bibliographical references|language resource references)"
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
    heading is found (e.g. the bibliography was cut off by extraction limits).

    LREC's two lists ("Bibliographical References", then "Language Resource
    References") are both recognised; the slice starts at the first, so it
    holds both. Whatever follows the list (an appendix) is included too: use
    :func:`appendix_start` to find where the list ends."""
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


# --------------------------------------------------------------------------- appendix
# The reference list ends at the first appendix heading after it. Precision comes
# first: a missed appendix only leaves text in the (budgeted) references, a false
# split cuts the reference list. Two kinds of heading lines count:
#   1. "Appendix" / "Supplementary" in any form, optionally lettered or numbered,
#      followed by at most a short heading: "Appendix", "A Appendix", "APPENDIX",
#      "A PPENDIX" (pypdf small caps), "Appendix B: Prompts", "Appendices",
#      "B Supplementary: Experimental design", "Supplementary Material".
#   2. a lettered heading: "A Detailed Implementation", "A.1 Hyperparameters",
#      "B. Prompt Template", docling "## A Details", small caps "A L IMIT GEN Data",
#      whose title looks like a heading (short, capitalised first word, no year,
#      venue word or sentence break). Reference lines often start with the article
#      "A" ("A Survey of ..."), so without a markdown "#" (docling marks headings) the
#      line must be "A" or "A.1" and the text after it must not read like a reference
#      list (entry markers "2020.", "Proceedings", "arXiv", "preprint", "pages 12"):
#      at most one marker in the next 1000 chars when one of the next few lettered
#      headings continues the numbering (A -> A.1 / B, A.1 -> A.2 / B), none in the
#      next 2000 chars for a single-section appendix. Measured on 311 PDFs: real
#      appendix headings are followed by 0-1 markers, title-cased reference lines
#      that pass the title test by 4-12.
# A bare year-like number may be part of a heading of either kind ("Results on the
# 2024 split", "Scaling to 2048 tokens", "ICLR 2025"; not "2020." / "(2020)" /
# ", 2020" as reference lists write years), and so may a URL or a venue word after
# "Appendix A:" ("Code (https://...)"). Such a line counts only when the next 1000
# chars hold at most one marker (a non-markdown lettered line must pass its usual
# check anyway).
_APPX_KEYWORD = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*)?"
    r"(?:(?:[A-Z]|\d{1,2}|[IVX]{1,4})(?:\.\d{1,2})*\.?[ \t]+)?"
    r"(?:Appendix|Appendices|APPENDIX|APPENDICES|A[ \t]PPENDIX|A[ \t]PPENDICES"
    r"|Supplementa(?:ry|l)|SUPPLEMENTA(?:RY|L)|S[ \t]UPPLEMENTA(?:RY|L))\b"
    r"(?P<rest>[^\n]{0,90})$")
_APPX_LETTER = re.compile(
    r"(?m)^[ \t]*(?P<md>#{1,6}[ \t]*)?(?:\*\*)?(?P<letter>[A-Z])(?P<sub>(?:\.\d{1,2}){0,3})\.?"
    r"[ \t]+(?P<title>[^\n]{1,90}?)(?:\*\*)?[ \t]*$")
# Year, venue and citation words: a line holding one is a reference entry.
_REF_WORDS = re.compile(
    r"(?:19|20)\d\d|arXiv|[Pp]reprint|Proceedings|\bpages\b|\bpp\.|\bdoi\b|https?:|www\.|"
    r"\bet al\b|\bIn: |Conference|Journal|Association for|Transactions|CoRR|\b[Vv]ol\.|"
    r"\bPress\b|\bURL\b")
# A year as reference lists write it: "2020." / "2021a," / "(2020)" / ", 2020".
_REF_YEAR = re.compile(r"[(\[,;][ \t]*(?:19|20)\d\d(?!\d)|(?<!\d)(?:19|20)\d\d[a-z]?[.,;:)\]]")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
# What still marks a line after "Appendix A:" as a reference entry when years,
# URLs and venue words are allowed.
_REF_LINE = re.compile(r"(?:19|20)\d\d[a-z]?\.|arXiv|[Pp]reprint|Proceedings|\bpages\b|\bpp\.|"
                       r"\bdoi\b|\bet al\b|\bIn: |\b[Vv]ol\.")
# First title word: capitalised ("Detailed", "LLM", "RankGPT", "GPT-4") or pypdf's
# split small caps ("L IMIT"); never a lone initial ("B. Smith").
_TITLE_START = re.compile(r"[A-Z][A-Za-z0-9]*[A-Za-z0-9]|[A-Z][ \t][A-Z]{2,}")
_SENTENCE_BREAK = re.compile(r"\.\s")
_LOOKAHEAD = 3          # lettered headings checked for the continuation of "A" / "A.1"
# Reference-entry markers: "Smith. 2020." / "2021a.", venues, preprints, page ranges.
# Narrow on purpose: appendix prose cites as "(Smith et al., 2020)", which is not counted.
_REF_ENTRY = re.compile(r"(?:19|20)\d\d[a-z]?\.|Proceedings|arXiv|[Pp]reprint|\bpages \d")


def _ref_markers(text: str) -> int:
    return len(_REF_ENTRY.findall(text))


def _without_bare_years(t: str) -> str:
    """``t`` without its year-like numbers, unless one is written as in a reference list."""
    return t if _REF_YEAR.search(t) else _YEAR.sub(" ", t)


def _heading_title(title: str, *, years: bool = False) -> bool:
    """True when ``title`` reads like an appendix heading, not a reference line.
    ``years``: allow a bare year-like number ("Results on the 2024 split")."""
    t = title.strip().rstrip("*").strip()
    return (0 < len(t) <= 80 and len(t.split()) <= 12
            and t[-1] not in ".;-–—"          # hyphenated / sentence-final: wrapped text
            and t.count(",") <= 2             # author lists are comma-heavy
            and not _REF_WORDS.search(_without_bare_years(t) if years else t)
            and not _SENTENCE_BREAK.search(t)
            and bool(_TITLE_START.match(t))
            and re.search(r"[A-Za-z]{3}", t) is not None)   # not a table row "A B C D"


def _keyword_rest(rest: str) -> str:
    """What may follow "Appendix"/"Supplementary" on a heading line: ``"yes"``,
    ``"check"`` (a year, URL or venue word: a heading only if no reference list
    follows) or ``"no"``."""
    r = rest.strip()
    # A lowercase word is prose ("Appendix shows ..."), except "Supplementary material".
    if r[:1].islower() and re.match(r"materials?\b|information\b", r) is None:
        return "no"
    if not _REF_WORDS.search(r):
        return "yes"
    return "no" if _REF_LINE.search(r) or _REF_YEAR.search(r) else "check"


def _continues(first_sub: str, letter: str, sub: str) -> bool:
    """Does lettered heading ``letter+sub`` continue an appendix opened by ``A+first_sub``?"""
    if letter == "B":
        return sub in ("", ".1")
    if letter == "A":
        return sub == ".1" if first_sub == "" else sub in (".2", ".1.1")
    return False


def appendix_start(text: str, pos: int = 1) -> Optional[int]:
    """Offset of the first appendix heading line in ``text`` at or after ``pos``,
    or None.

    Meant for the region that starts at the references heading
    (:func:`references_section` with a large window); ``pos=1`` skips that
    heading. See the comment above for which lines count as appendix headings.
    """
    if not text:
        return None

    def no_refs_follow(end: int) -> bool:
        return _ref_markers(text[end: end + 1000]) <= 1

    found: list[tuple[int, int, str, str, str]] = []   # (start, end, kind, letter, sub)
    for m in _APPX_KEYWORD.finditer(text, pos):
        rest = _keyword_rest(m.group("rest"))
        if rest == "yes" or (rest == "check" and no_refs_follow(m.end())):
            found.append((m.start(), m.end(), "keyword", "", ""))
            break                                          # the first one is enough
    for m in _APPX_LETTER.finditer(text, pos):
        title, kind = m.group("title"), "markdown" if m.group("md") else "letter"
        if _heading_title(title) or (_heading_title(title, years=True)
                                     and (kind == "letter" or no_refs_follow(m.end()))):
            found.append((m.start(), m.end(), kind, m.group("letter"), m.group("sub")))
    found.sort()
    lettered = [f for f in found if f[2] != "keyword"]
    lettered_starts = [f[0] for f in lettered]
    for start, end, kind, letter, sub in found:
        if kind != "letter":
            return start
        if letter != "A" or sub not in ("", ".1"):
            continue
        i = bisect.bisect_right(lettered_starts, start)
        later = lettered[i: i + _LOOKAHEAD]
        numbered = any(_continues(sub, f[3], f[4]) for f in later)
        if numbered and _ref_markers(text[end: end + 1000]) <= 1:
            return start
        if not numbered and _ref_markers(text[end: end + 2000]) == 0:
            return start                                   # single-section appendix
    return None
