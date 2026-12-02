"""Small text helpers shared by the venue parsers (titles, LaTeX, HTML)."""

from __future__ import annotations

import html
import re
import unicodedata
from difflib import SequenceMatcher
from typing import Iterable, Optional

_WS = re.compile(r"\s+")
_NONWORD = re.compile(r"[^0-9a-z]+")


def clean_ws(s: Optional[str]) -> Optional[str]:
    """Collapse whitespace; '' -> None."""
    if s is None:
        return None
    s = _WS.sub(" ", s).strip()
    return s or None


def norm_title(t: Optional[str]) -> str:
    """Title key for cross-source matching: NFKD, accents stripped, lowercase,
    LaTeX/markup removed, punctuation collapsed to single spaces."""
    if not t:
        return ""
    t = latex_to_text(t) if ("\\" in t or "{" in t) else t
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.lower().replace("$", " ")
    return _NONWORD.sub(" ", t).strip()


def title_similarity(a: str, b: str) -> float:
    """SequenceMatcher ratio of two normalised titles (0..1)."""
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def surname_key(name: str) -> str:
    """Lowercased, accent-free last token of an author name ('Last, First' aware)."""
    name = (name or "").strip()
    if "," in name:
        name = name.split(",", 1)[0]
    else:
        parts = name.split()
        name = parts[-1] if parts else ""
    name = unicodedata.normalize("NFKD", name)
    return _NONWORD.sub("", "".join(c for c in name if not unicodedata.combining(c)).lower())


def author_overlap(a: Iterable[str], b: Iterable[str]) -> float:
    """Jaccard overlap of author surname sets."""
    sa = {surname_key(x) for x in a if x} - {""}
    sb = {surname_key(x) for x in b if x} - {""}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


# ----------------------------------------------------------------- LaTeX -> text
_ACCENTS = {
    "'": "\u0301", "`": "\u0300", "^": "\u0302", '"': "\u0308", "~": "\u0303",
    "=": "\u0304", ".": "\u0307", "u": "\u0306", "v": "\u030c", "H": "\u030b",
    "c": "\u0327", "k": "\u0328", "r": "\u030a", "d": "\u0323", "b": "\u0331",
}
_SYMBOLS = {
    "ss": "ß", "o": "ø", "O": "Ø", "ae": "æ", "AE": "Æ", "oe": "œ", "OE": "Œ",
    "aa": "å", "AA": "Å", "l": "ł", "L": "Ł", "i": "ı", "j": "ȷ",
    "dh": "ð", "DH": "Ð", "th": "þ", "TH": "Þ", "dj": "đ", "DJ": "Đ",
}
_ACCENT_RE = re.compile(
    r"\\([`'^\"~=.])\s*(?:\{\s*(\\?[A-Za-z])\s*\}|(\\?[A-Za-z]))"      # \'e  \'{e}
    r"|\\([uvHckrdb])(?:\s*\{\s*(\\?[A-Za-z])\s*\}|\s+([A-Za-z]))")      # \v{c}  \c c
_SYMBOL_RE = re.compile(r"\\(?:(dh|DH)|(ss|ae|AE|oe|OE|aa|AA|th|TH|dj|DJ|o|O|l|L|i|j)(?![A-Za-z]))\s*(?:\{\})?")
_ESCAPED = re.compile(r"\\([&%$#_{}])")
_TEXTCMD = re.compile(r"\\(?:textbf|textit|emph|textsc|texttt|textrm|textsf|mathrm|text)\s*\{([^{}]*)\}")


def _accent(m: re.Match) -> str:
    if m.group(1):
        mark, base = m.group(1), m.group(2) or m.group(3)
    else:
        mark, base = m.group(4), m.group(5) or m.group(6)
    if base.startswith("\\"):
        base = _SYMBOLS.get(base[1:], base[1:])
    return unicodedata.normalize("NFC", base + _ACCENTS[mark])


def latex_to_text(s: Optional[str]) -> Optional[str]:
    """Best-effort BibTeX/LaTeX → Unicode: accents, special letters, escaped
    chars, simple text commands, ``--``/``---`` dashes; braces are removed
    outside ``$...$`` math (math is kept verbatim)."""
    if s is None:
        return None
    s = s.replace("\\$", "\x01")                 # escaped dollar is not math
    parts = re.split(r"(\$[^$]*\$)", s)
    out = []
    for i, part in enumerate(parts):
        if i % 2 == 1:           # math segment
            out.append(part)
            continue
        p = _ACCENT_RE.sub(_accent, part)
        p = _SYMBOL_RE.sub(lambda m: _SYMBOLS[m.group(1) or m.group(2)], p)
        for _ in range(3):
            p = _TEXTCMD.sub(r"\1", p)
        p = p.replace("---", "\u2014").replace("--", "\u2013").replace("~", " ")
        p = p.replace("``", "\u201c").replace("''", "\u201d")
        p = _ESCAPED.sub(lambda m: "\x00" + m.group(1), p)    # protect escaped braces
        p = p.replace("{", "").replace("}", "")
        p = p.replace("\x00", "")
        p = p.replace("\\\\", " ").replace("\\ ", " ")
        out.append(p)
    return clean_ws(unicodedata.normalize("NFC", "".join(out)).replace("\x01", "$"))


def bib_name_to_plain(name: str) -> str:
    """'Last, First' / 'von Last, Jr., First' → 'First Last'."""
    name = clean_ws(latex_to_text(name)) or ""
    parts = [p.strip() for p in name.split(",")]
    if len(parts) == 2:
        return f"{parts[1]} {parts[0]}".strip()
    if len(parts) == 3:
        return f"{parts[2]} {parts[0]} {parts[1]}".strip()
    return name


# ----------------------------------------------------------------- HTML -> text
_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(p|br|div|li|ul|ol|h\d)\b[^>]*>", re.I)


def html_to_text(s: Optional[str]) -> Optional[str]:
    """Strip tags (block tags become spaces), unescape entities, collapse whitespace."""
    if s is None:
        return None
    s = _BLOCK.sub(" ", s)
    s = _TAG.sub("", s)
    return clean_ws(html.unescape(s))
