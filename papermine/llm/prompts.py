"""Prompt builders + typed LLM calls for the legacy ``pm add`` flow.

Summaries use ``CFG.models.summarize`` (glm-5.3-flash by default); lineage and
theme calls use ``CFG.ollama.model``. All calls ask for JSON and go through
``ollama.chat_json`` with an explicit expected top-level type. Model values are
coerced explicitly (:func:`as_text`) so ``null`` never becomes ``"None"`` and a
list/dict never becomes a Python repr.
"""

from __future__ import annotations

from typing import Any, Optional

from ..config import CFG
from . import ollama

_SUMMARY_SYSTEM = (
    "You are a meticulous CS research assistant. Read papers carefully and report "
    "only what the text supports. Be concrete and specific; never invent results, "
    "datasets, or citations. Output strictly valid JSON when asked."
)

SUMMARY_FIELDS = ("contribution", "dataset", "methods", "summary")


def as_text(v: Any) -> str:
    """Flatten an LLM JSON value into display text.

    None → '', str → stripped, list → '; '-joined items, dict with a
    name/title → 'name (type)', other dicts → 'key: value; ...'.
    """
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, dict):
        name = v.get("name") or v.get("title")
        kind = v.get("type") or v.get("role") or v.get("kind")
        if isinstance(name, str) and name.strip():
            kind_s = as_text(kind)
            return f"{name.strip()} ({kind_s})" if kind_s else name.strip()
        return "; ".join(f"{k}: {as_text(x)}" for k, x in v.items() if as_text(x))
    if isinstance(v, (list, tuple)):
        return "; ".join(t for t in (as_text(x) for x in v) if t)
    return str(v).strip()


def summarize_paper(
    *, title: str, abstract: Optional[str], full_text: Optional[str], brief: bool = False
) -> dict:
    """Return {contribution, dataset, methods, summary} (all strings).

    Returns empty strings WITHOUT calling the LLM when there is no text at all;
    callers must not record such a result as a finished summary.
    """
    body = (full_text or abstract or "").strip()
    if not body:
        return {k: "" for k in SUMMARY_FIELDS}
    limit = 6000 if brief else 60000
    body = body[:limit]
    depth_hint = (
        "Keep each field to 1-2 sentences (this is a secondary/related paper)."
        if brief else
        "Be thorough but precise; 2-5 sentences per field."
    )
    prompt = f"""\
Analyze this paper and return a JSON object with exactly these keys, each a
plain string (not a list or object):

- "contribution": the main contribution(s) — what is new and why it matters.
- "dataset": the dataset(s) used. Classify each as NEW (introduced by this paper),
  EXISTING (a standard/prior benchmark, name it), or CURATED (assembled/filtered
  from other sources by the authors), e.g. "FEVER (EXISTING); SciFact-X (NEW)".
  If no dataset, say "none". Be specific with names.
- "methods": the core approach/methodology — the technical idea, concretely.
- "summary": a tight overall summary a knowledgeable reader can act on.

{depth_hint}
Return ONLY the JSON object, no prose.

Title: {title}

Text:
{body}
"""
    data = ollama.chat_json(prompt, system=_SUMMARY_SYSTEM, expected=dict,
                            model=CFG.models.summarize)
    return {k: as_text(data.get(k)) for k in SUMMARY_FIELDS}


def select_related(
    *,
    title: str,
    summary: str,
    related_text: str,
    candidates: list[dict],   # [{id, title, year, cited_by}]
    top_k: int = 8,
) -> list[dict]:
    """Pick the most important foundational works, themed. Returns
    [{id, theme, reason}] referencing candidate ids."""
    if not candidates:
        return []
    listing = "\n".join(
        f'{c["id"]} | {c.get("year","?")} | cited {c.get("cited_by",0)} | {c["title"]}'
        for c in candidates
    )
    prompt = f"""\
You are mapping the intellectual lineage of a paper. Below is the target paper,
an excerpt of its introduction/related-work section, and a list of works it
cites (id | year | citations | title).

Select the {top_k} MOST IMPORTANT works this paper genuinely builds upon or
directly contrasts with — the foundational/most-related ones, NOT every citation.
Group them by theme (a short topic/methodology label; reuse the same label across
works that belong together). For each selected work, give a one-line reason.

Return ONLY a JSON array of objects with keys: "id" (must match a listed id),
"theme" (short label), "reason" (one line). No prose.

Target paper: {title}
Summary: {summary}

Related-work excerpt:
{related_text[:12000]}

Cited works:
{listing}
"""
    data = ollama.chat_json(prompt, system=_SUMMARY_SYSTEM, expected=list)
    valid_ids = {c["id"] for c in candidates}
    out, seen = [], set()
    for item in data:
        if not isinstance(item, dict):
            continue
        wid = as_text(item.get("id"))
        if wid in valid_ids and wid not in seen:
            seen.add(wid)
            out.append({
                "id": wid,
                "theme": as_text(item.get("theme")) or "Related",
                "reason": as_text(item.get("reason")),
            })
    return out


def _clean_mapping(data: Any, labels: list[str]) -> dict[str, str]:
    """Validate a {label: canonical} reply. Accepts the inverted
    {canonical: [labels]} shape; keeps a label unchanged when its value is not
    a non-empty string."""
    labels_set = set(labels)
    out: dict[str, str] = {}
    if isinstance(data, dict):
        inverted = sum(isinstance(v, list) for v in data.values()) > len(data) / 2
        if inverted:
            for canon, members in data.items():
                canon_s = canon.strip() if isinstance(canon, str) else ""
                if not canon_s or not isinstance(members, list):
                    continue
                for m in members:
                    if isinstance(m, str) and m in labels_set and m not in out:
                        out[m] = canon_s
        else:
            for k, v in data.items():
                if k in labels_set and isinstance(v, str) and v.strip():
                    out[k] = v.strip()
    return {t: out.get(t, t) for t in labels}


def canonicalize_themes(themes: list[str]) -> dict:
    """Group theme labels into a canonical set (full re-grouping).

    Returns a mapping {raw_label -> canonical_label} covering every input label.
    Used for the first consolidation of a base and for ``pm consolidate --full``;
    incremental runs use :func:`assign_themes`.
    """
    themes = sorted({t for t in themes if t})
    if len(themes) < 2:
        return {t: t for t in themes}
    listing = "\n".join(f"- {t}" for t in themes)
    target = min(len(themes), max(6, min(15, round(len(themes) / 3))))
    prompt = f"""\
Below are {len(themes)} theme/topic labels used to cluster papers in a research
knowledge base. Group them into at most {target} broader, coherent research
themes so papers cluster meaningfully.

Rules:
- Merge not only exact synonyms/variants ("Fact-checking Framework" /
  "Frameworks") but also closely related sub-topics into one broader theme
  (e.g. "Dynamic Benchmarking", "Dynamic Adversarial Benchmarking", "Static
  Benchmarking", "Dynamic Data Collection" -> "Benchmarking"; "Automated Fact
  Checking", "Multi-Source Fact Checking", "Real-World Fact Checking" ->
  "Automated Fact-Checking").
- Keep clearly different research areas separate (e.g. "Diffusion Models" vs
  "Fact-Checking" must not merge).
- Prefer a clear, broad, standard label for each group.

Return ONLY a JSON object mapping EVERY input label (as the key, verbatim) to its
canonical label (a string). No prose.

Labels:
{listing}
"""
    data = ollama.chat_json(prompt, system=_SUMMARY_SYSTEM, expected=dict)
    return _clean_mapping(data, themes)


def assign_themes(new_labels: list[str], canonical: list[str]) -> dict:
    """Map NEW raw labels onto an existing canonical theme set.

    Each new label maps to the best-fitting existing theme, or to itself (or a
    clean broader label) when nothing fits — existing themes are never merged.
    """
    new_labels = sorted({t for t in new_labels if t})
    if not new_labels:
        return {}
    canon = sorted({t for t in canonical if t})
    if not canon:
        return canonicalize_themes(new_labels)
    prompt = f"""\
A research knowledge base clusters papers under these EXISTING themes:
{chr(10).join(f"- {t}" for t in canon)}

New papers arrived with the NEW labels below. Map each new label to the existing
theme it belongs to. If none fits, map it to a new short, clear theme label
(possibly the label itself). Do not rename or merge existing themes.

Return ONLY a JSON object mapping EVERY new label (verbatim key) to a theme
label (a string). No prose.

NEW labels:
{chr(10).join(f"- {t}" for t in new_labels)}
"""
    data = ollama.chat_json(prompt, system=_SUMMARY_SYSTEM, expected=dict)
    return _clean_mapping(data, new_labels)


def extract_related_from_text(
    *, title: str, summary: str, related_text: str, references_text: str, top_k: int = 8
) -> list[dict]:
    """Mine the most important related works directly from the paper's text.

    Used when OpenAlex has no reference data (recent papers). Returns
    [{title, theme, reason}] — titles are then resolved against OpenAlex.
    """
    prompt = f"""\
You are mapping the intellectual lineage of a recent paper whose citation data is
not yet available in databases. Using the paper's own related-work discussion and
its reference list below, identify the {top_k} MOST IMPORTANT prior works it builds
upon or directly contrasts with — the foundational/most-related ones, not every
reference. Group them by theme (a short topic/methodology label). Only use titles
that appear in the reference list; never invent one.

Return ONLY a JSON array of objects with keys:
- "title": the exact paper title as it should be searched (no author/venue/year),
- "theme": short label,
- "reason": one line on why it matters to this paper.
No prose.

Target paper: {title}
Summary: {summary}

Related-work discussion:
{related_text[:9000]}

Reference list:
{references_text[:12000]}
"""
    data = ollama.chat_json(prompt, system=_SUMMARY_SYSTEM, expected=list)
    out = []
    for item in data:
        if isinstance(item, dict) and as_text(item.get("title")):
            out.append({
                "title": as_text(item.get("title")),
                "theme": as_text(item.get("theme")) or "Related",
                "reason": as_text(item.get("reason")),
            })
    return out
