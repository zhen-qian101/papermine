"""glm semantic triage: read MANY papers per call and flag the relevant ones.

This is the first, recall-oriented relevance pass over the *whole* corpus — no
keyword gate. One prompt carries ~60 papers (title + abstract excerpt) or ~120
titles for venues whose metadata has no abstracts. The model (``CFG.models.screen``,
glm-5.3-flash at think="max") returns a sparse JSON array listing only papers
with score >= 1::

    [{"i": 7, "s": 2, "v": ["V6"], "why": "checks citation support in science"}]

Papers it omits are score 0. Measured (2026-12-02): 60 papers/call in ~19 s.
Detailed rubric judgments (D/M/F) and the final decision happen later on the
much smaller flagged set.
"""

from __future__ import annotations

from types import ModuleType
from typing import Any, Optional

from .. import topics
from ..config import CFG
from . import ollama

ABSTRACT_BATCH = 60
TITLE_BATCH = 120
ABSTRACT_SNIPPET = 700
WHY_WORDS = 14

SYSTEM = (
    "You are an expert NLP/ML researcher triaging conference papers for a literature "
    "knowledge base. You judge relevance by meaning, not by keywords: a paper can be "
    "relevant without using the topic's vocabulary, and a paper that mentions the "
    "vocabulary in passing can be irrelevant. Answer with one JSON array and nothing else."
)


def _variant_lines(mod: ModuleType) -> str:
    lines = []
    for v in mod.VARIANT_META:
        short = v["key"].split("_", 1)[0]
        lines.append(f"{short} {v['label']}: {v['inclusion'][:170]}")
    return "\n".join(lines)


def build_prompt(mod: ModuleType, items: list[dict], *, titles_only: bool) -> str:
    """``items``: [{title, abstract?}] in batch order (index = position)."""
    if titles_only:
        listing = "\n".join(f"[{i}] {it['title']}" for i, it in enumerate(items))
        mode = (
            "Only TITLES are available for these papers. Be recall-oriented: give a "
            "score >= 1 whenever the title plausibly fits the topic or any variant "
            "(the abstract will be checked later). Still omit clearly unrelated papers."
        )
    else:
        listing = "\n".join(
            f"[{i}] {it['title']} :: {(it.get('abstract') or '').strip()[:ABSTRACT_SNIPPET]}"
            for i, it in enumerate(items))
        mode = "Each paper is given as  [index] title :: abstract excerpt."
    return f"""\
TOPIC: {mod.LABEL}
{mod.DESCRIPTION}

Variants (use the short ids):
{_variant_lines(mod)}

Scores:
3 = directly on the core topic (claims verified against scientific/scholarly evidence),
    or introduces/evaluates on a core scientific claim-verification dataset.
2 = a variant above with scientific/scholarly content, OR a general method evaluated on a
    scientific claim-verification dataset, OR numerical-claim verification in any domain.
1 = tangential but transferable: general-domain fact-checking, hallucination/factuality,
    attribution, grounding/NLI checkers, misinformation, multimodal fact-checking.
0 = unrelated (omit it).

{mode}
Return ONLY a JSON array with one object per paper whose score >= 1:
{{"i": <index>, "s": <1|2|3>, "v": [<variant short ids>], "why": "<= {WHY_WORDS} words"}}
Return [] if no paper qualifies.

Papers:
{listing}
"""


def _int_in(v: Any, lo: int, hi: int) -> Optional[int]:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def _why(v: Any) -> str:
    if not isinstance(v, str):
        return ""
    words = v.strip().split()
    return " ".join(words[: WHY_WORDS * 2])


def parse(mod: ModuleType, n_items: int, raw: Any) -> dict[int, dict]:
    """Validated {index: {score, variants, why}} for flagged papers (score 1..3)."""
    if isinstance(raw, dict):            # tolerate {"papers": [...]} wrappers
        raw = next((v for v in raw.values() if isinstance(v, list)), [])
    out: dict[int, dict] = {}
    if not isinstance(raw, list):
        return out
    for o in raw:
        if not isinstance(o, dict):
            continue
        i = _int_in(o.get("i", o.get("index")), 0, n_items - 1)
        s = _int_in(o.get("s", o.get("score")), 0, 3)
        if i is None or s is None or s == 0:
            continue
        variants = topics.normalize_variants(mod, o.get("v", o.get("variants", [])))
        prev = out.get(i)
        if prev is None or s > prev["score"]:
            out[i] = {"score": s, "variants": variants, "why": _why(o.get("why", ""))}
    return out


def triage_batch(mod: ModuleType, items: list[dict], *, titles_only: bool) -> dict[int, dict]:
    """One glm call. Splits the batch in half on truncation (thinking level unchanged)."""
    if not items:
        return {}
    try:
        raw = ollama.chat_json(build_prompt(mod, items, titles_only=titles_only),
                               system=SYSTEM, expected=list, model=CFG.models.screen)
    except ollama.OllamaTruncated:
        if len(items) <= 5:
            raise
        h = len(items) // 2
        left = triage_batch(mod, items[:h], titles_only=titles_only)
        right = triage_batch(mod, items[h:], titles_only=titles_only)
        return {**left, **{k + h: v for k, v in right.items()}}
    return parse(mod, len(items), raw)
