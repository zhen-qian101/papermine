"""Prompt builders + typed LLM calls for paper understanding.

All calls run on Gemma via Ollama (llm/ollama.py). We ask for JSON so the
pipeline can consume results structurally; ollama.chat_json tolerates fences.
"""

from __future__ import annotations

from typing import Optional

from . import ollama

_SUMMARY_SYSTEM = (
    "You are a meticulous CS research assistant. Read papers carefully and report "
    "only what the text supports. Be concrete and specific; never invent results, "
    "datasets, or citations. Output strictly valid JSON when asked."
)


def summarize_paper(
    *, title: str, abstract: Optional[str], full_text: Optional[str], brief: bool = False
) -> dict:
    """Return {contribution, dataset, methods, summary}.

    `dataset` must classify as new / existing / curated (or none) and name it.
    """
    body = (full_text or abstract or "").strip()
    if not body:
        return {"contribution": "", "dataset": "", "methods": "", "summary": ""}
    limit = 6000 if brief else 60000
    body = body[:limit]
    depth_hint = (
        "Keep each field to 1-2 sentences (this is a secondary/related paper)."
        if brief else
        "Be thorough but precise; 2-5 sentences per field."
    )
    prompt = f"""\
Analyze this paper and return a JSON object with exactly these keys:

- "contribution": the main contribution(s) — what is new and why it matters.
- "dataset": the dataset(s) used. Classify each as NEW (introduced by this paper),
  EXISTING (a standard/prior benchmark, name it), or CURATED (assembled/filtered
  from other sources by the authors). If no dataset, say "none". Be specific with names.
- "methods": the core approach/methodology — the technical idea, concretely.
- "summary": a tight overall summary a knowledgeable reader can act on.

{depth_hint}
Return ONLY the JSON object, no prose.

Title: {title}

Text:
{body}
"""
    data = ollama.chat_json(prompt, system=_SUMMARY_SYSTEM)
    if not isinstance(data, dict):
        raise ollama.OllamaError("summarize: model did not return a JSON object")
    return {
        "contribution": str(data.get("contribution", "")).strip(),
        "dataset": str(data.get("dataset", "")).strip(),
        "methods": str(data.get("methods", "")).strip(),
        "summary": str(data.get("summary", "")).strip(),
    }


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
    data = ollama.chat_json(prompt, system=_SUMMARY_SYSTEM)
    if not isinstance(data, list):
        return []
    valid_ids = {c["id"] for c in candidates}
    out = []
    for item in data:
        if isinstance(item, dict) and item.get("id") in valid_ids:
            out.append({
                "id": item["id"],
                "theme": str(item.get("theme", "Related")).strip() or "Related",
                "reason": str(item.get("reason", "")).strip(),
            })
    return out


def canonicalize_themes(themes: list[str]) -> dict:
    """Merge near-duplicate theme labels into a canonical set.

    Returns a mapping {raw_label -> canonical_label} covering every input label.
    Synonyms/variants collapse to one label; genuinely distinct concepts stay
    separate. Used to keep the graph's theme hubs from fragmenting.
    """
    themes = sorted({t for t in themes if t})
    if len(themes) < 2:
        return {t: t for t in themes}
    listing = "\n".join(f"- {t}" for t in themes)
    target = max(6, min(15, round(len(themes) / 3)))
    prompt = f"""\
Below are {len(themes)} theme/topic labels used to cluster papers in a research
knowledge base. There are far too many — they fragment the graph. Group them into
about {target} broader, coherent research themes so papers cluster meaningfully.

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

Return ONLY a JSON object mapping EVERY input label to its (broader) canonical
label. No prose.

Labels:
{listing}
"""
    data = ollama.chat_json(prompt, system=_SUMMARY_SYSTEM)
    if not isinstance(data, dict):
        return {t: t for t in themes}
    # Ensure every input is covered; unmapped labels map to themselves.
    out = {t: str(data.get(t, t)).strip() or t for t in themes}
    return out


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
reference. Group them by theme (a short topic/methodology label).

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
    data = ollama.chat_json(prompt, system=_SUMMARY_SYSTEM)
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if isinstance(item, dict) and item.get("title"):
            out.append({
                "title": str(item["title"]).strip(),
                "theme": str(item.get("theme", "Related")).strip() or "Related",
                "reason": str(item.get("reason", "")).strip(),
            })
    return out
