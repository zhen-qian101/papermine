"""Deterministic stand-ins for every glm call of live search (tests, ``--dry-llm``).

Never used unless explicitly selected (``Engine(**fake.functions())``,
``pm live search --dry-llm``, ``pm live serve --dry-llm``). Results are
hash-based, so the same query, spec and papers always give the same output:

* :func:`draft` writes a plausible spec from the query words;
* :func:`score` gives ~30 % of papers a score >= 1, more when a spec keyword
  term occurs in the title/abstract;
* :func:`digest` returns an abstract-level 8-aspect digest built from the
  corpus row (no PDF, no network);
* :func:`rescore` scores every digest 0..3 (the real one may leave papers out).

``functions(delay=s)`` returns the four callables with an optional sleep per
call, so a dashboard can be exercised end to end at a realistic pace.
:func:`seed_corpus` fills an EMPTY test database with synthetic papers.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any, Callable, Optional

from . import order
from .spec import normalize_spec

ASPECTS = ("task", "contribution", "datasets", "methodology", "baselines", "metrics", "results",
           "limitations")


def _h(*parts: Any) -> int:
    return int(hashlib.sha256("\x1f".join(map(str, parts)).encode("utf-8")).hexdigest()[:12], 16)


def draft(query: str) -> tuple[dict, dict]:
    """A plausible normalised spec for ``query`` (no LLM)."""
    q = " ".join(str(query).split())
    words = order.terms([q]) or ["topic"]
    variants = [{"label": f"{q[:60]} (core)",
                 "inclusion": f"Papers whose main contribution is {q}.",
                 "exclusion": "Papers that only mention it in passing."}]
    for w in words[:5]:
        variants.append({"label": f"{w} methods", "inclusion": f"Methods centred on {w} for {q}.",
                         "exclusion": f"Generic uses of {w}."})
    variants.append({"label": "benchmarks and evaluation",
                     "inclusion": f"Datasets, benchmarks and evaluation studies of {q}.",
                     "exclusion": "Benchmarks of unrelated tasks."})
    keywords = [q] + words
    for w in words:
        keywords += [f"{w} benchmark", f"{w} dataset", f"{w} evaluation"]
    spec = normalize_spec({
        "label": "[fake] " + q[:60],     # visible in `pm live status` and the UI
        "rewritten_query": f"Research on {q}.",
        "description": f"Papers about {q}: methods, data, evaluation and analyses. "
                       "(fake spec written without glm)",
        "core_definition": f"How to address {q}.",
        "guard": f"The paper must study {q} directly.",
        "interpretation_notes": [f"'{w}' is read in its usual research sense." for w in words[:3]],
        "variants": variants,
        "rubric": {"3": f"Main contribution is on {q}.", "2": "A variant is a main contribution.",
                   "1": "Adjacent work (it may fail the guard), or the topic is a minor part.",
                   "0": "Shares only words with the topic, or is a near miss."},
        "near_misses": [f"Papers that use the word '{w}' in an unrelated sense."
                        for w in words[:5]],
        "keywords": keywords[:30],
    })
    return spec, {"seconds": 0.0, "model": "fake", "think": "max"}


def _keyword_terms(spec: dict) -> set[str]:
    return set(order.terms(spec.get("keywords") or []))


def _score_one(spec: dict, title: str, text: str, salt: str) -> int:
    hit = bool(_keyword_terms(spec) & set(order.terms([title, text])))
    r = _h(spec.get("label"), title, salt) % 100
    base = 0 if r < 70 else 1 if r < 85 else 2 if r < 95 else 3
    return min(3, base + (1 if hit and base > 0 else 0) + (1 if hit and r < 15 else 0))


def score(spec: dict, items: list[dict], *, titles_only: bool,
          on_split: Optional[Callable[[int, str], None]] = None) -> tuple[dict[int, dict], dict]:
    """Same contract as ``score.score_batch`` (results for score >= 1 only)."""
    out: dict[int, dict] = {}
    ids = [v["id"] for v in spec.get("variants") or []] or ["V0"]
    for i, it in enumerate(items):
        title = str(it.get("title") or "")
        s = _score_one(spec, title, "" if titles_only else str(it.get("abstract") or ""), "abs")
        if s >= 1:
            out[i] = {"score": s, "variants": [ids[_h(title) % len(ids)]],
                      "why": f"fake verdict (score {s}) for testing; no glm call"}
    return out, {"seconds": 0.0, "calls": 1, "splits": 0, "warnings": [], "model": "fake",
                 "think": "max"}


def digest(conn, paper_id: str) -> dict:
    """Engine digest contract: {level, text, digest, meta}; abstract-level, no PDF."""
    row = conn.execute("SELECT title, abstract FROM corpus WHERE id = ?", (paper_id,)).fetchone()
    if row is None:
        raise LookupError(f"paper {paper_id} is not in the corpus")
    title, abstract = row[0] or "", (row[1] or "").strip()
    data = {a: {"text": f"[fake] {a} of '{title[:80]}'",
                "evidence": abstract[:120] or title[:120]} for a in ASPECTS}
    text = "\n".join(f"{a}: {v['text']}" for a, v in data.items())
    return {"level": "abstract", "text": text, "digest": data,
            "meta": {"model": "fake", "level": "abstract"}}


def rescore(spec: dict, items: list[dict]) -> tuple[dict[int, dict], dict]:
    """The contract of ``score.score_digests``: ``({index: {score 0..3, variants, why}},
    meta)``. The real one may leave an index out (glm gave no usable score for that
    paper; ``meta["warnings"]`` says so) and the engine then tries those papers once
    more; this fake always scores every index."""
    out = {}
    for i, it in enumerate(items):
        s = _score_one(spec, str(it.get("title") or ""), str(it.get("digest") or ""), "digest")
        out[i] = {"score": s, "variants": [], "why": f"fake digest re-score {s}; no glm call"}
    return out, {"seconds": 0.0, "calls": 1, "warnings": [], "model": "fake", "think": "max"}


def functions(delay: float = 0.0) -> dict[str, Callable[..., Any]]:
    """Engine keyword arguments ``draft``/``score``/``digest``/``rescore``, each
    sleeping ``delay`` seconds per call (0 = instant)."""
    def slow(fn: Callable[..., Any]) -> Callable[..., Any]:
        if delay <= 0:
            return fn

        def wrapped(*a, **kw):
            time.sleep(delay)
            return fn(*a, **kw)
        return wrapped

    return {"draft": slow(draft), "score": slow(score), "digest": slow(digest),
            "rescore": slow(rescore)}


# ------------------------------------------------------------------ synthetic corpus
_TOPICS = (
    ("scientific claim verification", "evidence retrieval for scientific claims and fact checking"),
    ("multi-agent tool use", "LLM agents calling tools in multi-step loops with a harness"),
    ("low-resource machine translation", "translation for languages with little parallel data"),
    ("diffusion image generation", "denoising diffusion models that synthesise images"),
    ("reward modeling for RLHF", "learning reward models from human preference comparisons"),
    ("speech recognition", "automatic speech recognition of spoken audio"),
)
# Titles that exercise FTS5 syntax characters, LaTeX and non-ASCII text.
_ODD_TITLES = (
    '"Quoted" claims: NOT AND OR - a (study) of C++ code*',
    "$\\pi$-Bench: Evaluating Proactive Agents",
    "Évaluation multilingue: vérification des faits",
    "Q&A: what's NEAR(a b)? ^caret {braces}",
)


def seed_corpus(conn, n: int = 300, *, title_only_every: int = 5) -> list[str]:
    """Insert ``n`` synthetic corpus papers (every ``title_only_every``-th without an
    abstract) and commit; returns their ids. Refuses a non-empty corpus, so it can
    never add fake rows to a real database."""
    from ..store import db

    if conn.execute("SELECT COUNT(*) FROM corpus").fetchone()[0]:
        raise RuntimeError("seed_corpus only fills an EMPTY corpus (test databases)")
    ids = []
    for i in range(n):
        name, desc = _TOPICS[i % len(_TOPICS)]
        title = _ODD_TITLES[i // len(_TOPICS) % len(_ODD_TITLES)] if i % 37 == 0 else \
            f"{['Towards', 'Revisiting', 'Scaling', 'A Survey of'][i % 4]} {name} {i}"
        pid = f"test:{i:04d}"
        rec = {"id": pid, "venue_key": ["acl-2026", "neurips-2025", "iclr-2026"][i % 3],
               "venue_name": ["ACL 2026", "NeurIPS 2025", "ICLR 2026"][i % 3],
               "year": 2025 + i % 2, "title": title,
               "authors": [f"Author {i}-{k}" for k in range(1 + i % 9)],
               "landing_url": f"https://example.org/paper/{i}" if i % 2 else None,
               "pdf_url": f"https://example.org/pdf/{i}.pdf"}
        if title_only_every <= 0 or i % title_only_every != title_only_every - 1:
            rec["abstract"] = (f"We study {name}: {desc}. " * (1 + i % 3)
                               + f"Paper number {i} reports experiments and analysis.")
        db.upsert_corpus(conn, rec)
        ids.append(pid)
    conn.commit()
    return ids
