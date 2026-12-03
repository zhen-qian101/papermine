"""Topic registry: each topic is a module in this package (pure data + a few
small functions). Add a topic by dropping a new module here that defines the
names in :data:`REQUIRED` (see :mod:`.claim_verification` for the reference
implementation); it is discovered automatically by its ``KEY``.

Topic module interface
----------------------
``KEY`` (str, e.g. ``"claim-verification"``), ``LABEL``, ``DESCRIPTION``,
``RUBRIC`` (prompt-ready text), ``VARIANTS`` (variant key -> list of FTS5
terms), ``VARIANT_META`` (list of ``{key, label, ring, definition, inclusion}``,
same keys and order as ``VARIANTS``), ``DATASETS`` / ``METHODS`` (name lists),
``fts_query(variant) -> str``, ``name_term(name) -> str``,
``provisional_score(variant_hits, name_hits) -> int`` (0..3),
``OPENREVIEW_TERMS`` (short search terms) and ``EXTRA_VENUES`` (venue keys).

Optional: ``confirm_name(name, text) -> bool`` re-checks each FTS hit of a
name against the raw title + abstract (FTS5 is case-insensitive, so names that
are ordinary words over-match), and ``CONFIRM_TERMS`` (variant term -> name)
applies the same check to individual variant terms (see ``pipeline/screen.py``).
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from types import ModuleType
from typing import Optional, Union

REQUIRED = ("KEY", "LABEL", "DESCRIPTION", "RUBRIC", "VARIANTS", "VARIANT_META", "DATASETS",
            "METHODS", "fts_query", "name_term", "provisional_score", "OPENREVIEW_TERMS",
            "EXTRA_VENUES")


def _discover() -> dict[str, ModuleType]:
    out: dict[str, ModuleType] = {}
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{__name__}.{info.name}")
        key = getattr(mod, "KEY", None)
        if isinstance(key, str) and key:
            out[key] = mod
    return out


TOPICS: dict[str, ModuleType] = _discover()


def get_topic(key: str) -> ModuleType:
    """Topic module by key (``'claim-verification'``; ``'claim_verification'``
    is accepted too). Raises KeyError listing the known topics."""
    k = (key or "").strip()
    mod = TOPICS.get(k) or TOPICS.get(k.replace("_", "-"))
    if mod is None:
        raise KeyError(f"unknown topic {key!r}; known topics: {', '.join(sorted(TOPICS)) or '(none)'}")
    return mod


def resolve(topic: Union[str, ModuleType]) -> ModuleType:
    """Accept a topic key or an already-imported topic module."""
    return topic if isinstance(topic, ModuleType) else get_topic(topic)


def list_topics() -> list[str]:
    return sorted(TOPICS)


def missing_names(mod: ModuleType) -> list[str]:
    """Interface names a topic module lacks (empty list = valid)."""
    return [n for n in REQUIRED if not hasattr(mod, n)]


def variant_keys(mod: ModuleType) -> list[str]:
    """Variant keys in display order (VARIANT_META order, else VARIANTS order)."""
    keys = [m["key"] for m in getattr(mod, "VARIANT_META", [])] or list(mod.VARIANTS)
    return keys


_SHORT = re.compile(r"^\s*(v\d+)(?!\d)", re.I)
_DIGITS = re.compile(r"^\s*(\d+)\s*$")


def variant_key(mod: ModuleType, raw: object) -> Optional[str]:
    """Canonical variant key for ``raw`` or None.

    Accepts the exact key, any case, the short id (``'V4'``, ``'v4_multimodal'``)
    or the bare number (``4``, ``'4'`` -> the key whose short id is ``V4``) —
    LLM output often abbreviates, and glm sometimes returns variant ids as
    integers.
    """
    if isinstance(raw, int) and not isinstance(raw, bool):   # True is not variant 1
        raw = f"V{raw}" if raw >= 0 else ""
    if not isinstance(raw, str) or not raw.strip():
        return None
    m = _DIGITS.match(raw)
    if m:
        raw = f"V{int(m.group(1))}"                             # "03" -> "V3"
    keys = variant_keys(mod)
    s = raw.strip()
    if s in keys:
        return s
    low = {k.lower(): k for k in keys}
    if s.lower() in low:
        return low[s.lower()]
    m = _SHORT.match(s)
    if m:
        short = m.group(1).upper()
        for k in keys:
            if k.split("_", 1)[0].upper() == short:
                return k
    return None


def normalize_variants(mod: ModuleType, raw: object) -> list[str]:
    """List of canonical variant keys from ``raw`` (str, int or a list of them);
    unknown dropped, duplicates removed, order kept."""
    if isinstance(raw, (str, int)) and not isinstance(raw, bool):
        items: list = [raw]
    else:
        items = list(raw) if isinstance(raw, (list, tuple)) else []
    out: list[str] = []
    for it in items:
        k = variant_key(mod, it)
        if k and k not in out:
            out.append(k)
    return out
