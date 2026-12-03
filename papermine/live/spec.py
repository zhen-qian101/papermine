"""Topic spec: glm turns a short user query into a relevance-screening spec.

One glm call (``CFG.models.screen`` at ``CFG.live.think``) writes the spec that
every scoring batch is judged against (docs/live-search.md §3, Spec in §6):
label, rewritten query, description, core definition, a one-sentence guard
(the necessary condition for a 2 or 3, phrased around the object of study),
interpretation notes, 1–16 variants ``V0..`` (the last few for adjacent
problems), a 0–3 rubric, near misses and 15–30 search phrases. The phrases only
order the reading queue (``order.build_order``); glm still reads every paper.

Recall first, since a 0 is never shown: score 1 is for ADJACENT work and does
not need the guard (the topic's own task outside the query's qualifiers, another
task on the topic's object, a general method run on the topic's own datasets);
2 and 3 stay strict and need the guard. Near misses share only vocabulary, a
method family or a general capability, never the object or the task. (Full
claim-verification run 2026-12-03: 64 of the 74 missed curated 2-3 papers were
scored 0 because the spec's guard or near misses excluded exactly this kind of
adjacent work.)

The prompt is the validated prototype (round2/proto2/step1_spec_v2.py, 27.7 s
at think=max) with the query as a parameter and its agent-topic examples
replaced by topic-neutral wording; the calibration rules are kept: a single
guard, a 3 that needs no conjunction of properties, benchmarks in scope, no
contradictions between near misses and rubric, no "could transfer" wording.

``normalize_spec`` validates and repairs a spec (glm output or a user edit);
``spec_hash`` fingerprints a normalised spec.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Callable, Optional

from ..config import CFG

MAX_VARIANTS = 16
MAX_KEYWORDS = 40
MAX_LIST = 20
# Clip limits (characters) per field: generous for edits, small enough that the
# spec block of every scoring prompt stays a few thousand tokens.
_CLIP = {"label": 120, "rewritten_query": 500, "description": 2000, "core_definition": 1000,
         "guard": 600}
_VARIANT_CLIP = {"label": 100, "inclusion": 600, "exclusion": 400}
_ITEM_CLIP = 300
_KEYWORD_CLIP = 100
DEFAULT_RUBRIC = {
    "3": "central: the paper's main contribution is squarely on the topic",
    "2": "substantial: a main contribution sits in one variant, or the topic is a major component",
    "1": ("adjacent or peripheral: the topic's own task on other content or in another setting, "
          "another task on the topic's object of study, a general method evaluated on the "
          "topic's own datasets, or the topic as a minor part of the paper"),
    "0": ("shares only vocabulary, a method family or a general capability with the topic, "
          "or is a near miss"),
}
SPEC_FIELDS = ("label", "rewritten_query", "description", "core_definition", "guard",
               "interpretation_notes", "variants", "rubric", "near_misses", "keywords")

SYSTEM = (
    "You are an expert NLP/ML researcher who turns a user's short, informal topic query into a "
    "precise relevance-screening specification for a literature knowledge base of 2025-2026 "
    "conference papers (ACL, EMNLP, NAACL, NeurIPS, ICML, ICLR, COLM). Another model will use your "
    "spec to judge each paper's relevance by meaning, not by keywords. Answer with one JSON object "
    "and nothing else."
)


def build_prompt(query: str) -> str:
    """The spec-drafting prompt for ``query`` (embedded as a JSON string, so quotes
    and newlines in the query cannot break the prompt)."""
    q = json.dumps(" ".join(str(query).split()), ensure_ascii=False)
    return f"""\
USER QUERY (verbatim): {q}

First interpret the query as a researcher in this field would mean it (resolve each informal or
ambiguous word; prefer the current 2025-2026 sense of terms of art). Then write ONE JSON object
with exactly these fields:

{{
  "label": "<short title, <= 8 words>",
  "rewritten_query": "<the user's query rewritten as one clear sentence>",
  "description": "<3-5 sentences for a relevance judge: what is in scope, and which adjacent work should still surface>",
  "core_definition": "<1-2 sentences: the central research problem>",
  "guard": "<ONE sentence: the necessary condition for a score of 2 or 3 (the object of study a paper must involve). A paper failing it scores 1 when it is adjacent work, else 0.>",
  "interpretation_notes": ["<how each ambiguous word of the query was resolved; which senses are in and out>"],
  "variants": [
    {{"id": "V0", "label": "<short>", "inclusion": "<what belongs, <= 40 words>",
      "exclusion": "<what looks similar but does not belong, <= 25 words>"}}
  ],
  "rubric": {{
    "3": "<central: the paper's MAIN contribution is squarely on the topic>",
    "2": "<substantial: a main contribution sits in one variant, or the topic is a major component>",
    "1": "<adjacent or peripheral: name the adjacent kinds of work for this topic (see the score-1 rule below), or the topic is a minor part of the paper>",
    "0": "<shares only vocabulary, a method family or a general capability with the topic, or is a near miss>"
  }},
  "near_misses": ["<5-8 concrete kinds of papers that share vocabulary, a method family or a general capability but neither the topic's object of study nor its task (score 0)>"],
  "keywords": ["<15-30 search phrases a keyword engine could use to find candidate papers (synonyms, terms of art, method, dataset and system names)>"]
}}

Rules for a calibrated spec:
- Recall comes first: this spec drives a search, and a paper scored 0 is never shown to the user.
  Work a researcher typing this query would plausibly want to see must be able to score at least 1.
- Score 1 is for ADJACENT work and does not need the guard. Adjacent work is:
  (a) the topic's own task (as researchers name it, not a loose analogy) outside the query's
      qualifiers: in another domain, on another kind of content, data or system, or in another
      modality or language. When the query narrows a task with a qualifier, the same task without
      it is adjacent, never a near miss;
  (b) another task on the topic's object of study (e.g. detecting, measuring, extracting,
      generating, correcting or auditing it; upstream or downstream steps);
  (c) a general method or study whose experiments use the topic's own datasets or benchmarks.
  Rubric 1 names the concrete adjacent kinds for this topic.
- Scores 2 and 3 stay strict: both need the guard.
- 6 to 14 variants; V0 is the core topic; ids V0, V1, ... in order. Together they cover the
  sub-areas a researcher typing this query wants surfaced (methods/systems, data and resources,
  training, benchmarks/evaluation, analyses/failure studies, applications, and safety or societal
  aspects where they concern the same object of study), without drifting into the whole of NLP/ML.
  The last 2-4 variants cover ADJACENT problems of kinds (a) and (b); these usually score 1, or 2
  when the adjacent problem is the paper's main contribution and the guard holds.
- The guard is a single necessary condition for scores 2 and 3, not a list of features. It names
  the object of study a paper must involve (the kind of system, content, phenomenon or data)
  rather than one task on it, so that adjacent problems on the same object still pass it.
- Score 3 must NOT require a conjunction of several properties (e.g. a specific method AND a
  specific setting AND a specific kind of evaluation). Any paper whose main contribution is a
  system, method, dataset, benchmark or analysis squarely on the core topic is a 3, even if it
  covers only one facet of the topic.
- Benchmarks, datasets and evaluation studies whose object of study satisfies the guard are in
  scope (at least 1, usually 2), even when they propose no new method.
- near_misses are only papers that share vocabulary, a method family or a general capability but
  neither the topic's object of study nor its task. Never list an adjacent problem on the same
  object as a near miss, nor the topic's own task in another domain, setting or kind of content.
- No contradictions: anything listed in near_misses must score 0 and must not be reused as an
  example for score 1 or 2; variant exclusions must not exclude what the rubric includes.
- Do not use wording like "could transfer" or "machinery that might apply" for score 1: score 1
  still needs the topic's object of study or its task, not only a method that might be reused.
- Write the spec in English, even if the query is in another language.
"""


# ------------------------------------------------------------------ normalisation
def _text(v: Any, limit: int) -> str:
    """Whitespace-collapsed string clipped to ``limit`` characters ('' for non-text)."""
    if v is None or isinstance(v, (dict, list, tuple, bool)):
        return ""
    s = " ".join(str(v).split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def _str_list(v: Any, *, limit: int, max_items: int, split_commas: bool = False) -> list[str]:
    """List of distinct (case-insensitive) clipped strings; a string becomes one item
    per line (and per comma when ``split_commas``)."""
    if isinstance(v, str):
        parts = re.split(r"[\n,;]" if split_commas else r"\n", v)
    elif isinstance(v, (list, tuple)):
        parts = list(v)
    else:
        parts = []
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        s = _text(p, limit).strip(" -•*")
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
        if len(out) >= max_items:
            break
    return out


def _variants(v: Any) -> list[dict]:
    items = v if isinstance(v, (list, tuple)) else ([v] if isinstance(v, (dict, str)) else [])
    out: list[dict] = []
    seen: set[str] = set()
    for it in items:
        if isinstance(it, str):
            it = {"label": it}
        if not isinstance(it, dict):
            continue
        label = _text(it.get("label") or it.get("name"), _VARIANT_CLIP["label"])
        inclusion = _text(it.get("inclusion") or it.get("definition"), _VARIANT_CLIP["inclusion"])
        exclusion = _text(it.get("exclusion"), _VARIANT_CLIP["exclusion"])
        if not label and not inclusion:
            continue
        label = label or _text(inclusion, _VARIANT_CLIP["label"])
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append({"label": label, "inclusion": inclusion, "exclusion": exclusion})
        if len(out) >= MAX_VARIANTS:
            break
    return [{"id": f"V{i}", **v} for i, v in enumerate(out)]


def _rubric(v: Any) -> dict:
    src = v if isinstance(v, dict) else {}
    out = {}
    for k in ("3", "2", "1", "0"):
        val = src.get(k, src.get(int(k)))
        out[k] = _text(val, 600) or DEFAULT_RUBRIC[k]
    return out


def normalize_spec(spec: Any) -> dict:
    """Validated copy of ``spec`` with exactly the Spec fields of docs §6.

    Repairs what it can: strings collapsed and clipped, lists deduplicated
    (case-insensitive) and capped, 1–16 variants renumbered ``V0..`` in order,
    missing rubric levels filled with neutral defaults, unknown keys dropped,
    an empty label/description derived from the other fields. Raises
    ValueError when the spec is unusable (not an object, no variant, or no
    text that says what the topic is).
    """
    if not isinstance(spec, dict):
        raise ValueError("spec must be a JSON object")
    out: dict[str, Any] = {k: _text(spec.get(k), n) for k, n in _CLIP.items()}
    variants = _variants(spec.get("variants"))
    if not variants:
        raise ValueError("spec needs at least one variant with a label or inclusion text")
    if not (out["label"] or out["rewritten_query"] or out["description"]
            or out["core_definition"]):
        raise ValueError("spec needs a label, rewritten_query, description or core_definition")
    out["label"] = out["label"] or _text(out["rewritten_query"] or variants[0]["label"],
                                         _CLIP["label"])
    out["rewritten_query"] = out["rewritten_query"] or out["label"]
    out["description"] = out["description"] or out["core_definition"] or out["rewritten_query"]
    out["core_definition"] = out["core_definition"] or out["rewritten_query"]
    out["interpretation_notes"] = _str_list(spec.get("interpretation_notes"), limit=_ITEM_CLIP,
                                            max_items=MAX_LIST)
    out["variants"] = variants
    out["rubric"] = _rubric(spec.get("rubric"))
    out["near_misses"] = _str_list(spec.get("near_misses"), limit=_ITEM_CLIP, max_items=MAX_LIST)
    out["keywords"] = _str_list(spec.get("keywords"), limit=_KEYWORD_CLIP,
                                max_items=MAX_KEYWORDS, split_commas=True)
    return {k: out[k] for k in SPEC_FIELDS}


def spec_hash(spec: dict) -> str:
    """Stable 16-hex fingerprint of a (normalised) spec."""
    canon = json.dumps(spec, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------ glm call
def live_think() -> str:
    """``CFG.live.think``, re-checked: live glm calls run at "high" or "max" only."""
    think = CFG.live.think
    if think not in ("high", "max"):
        raise ValueError(f"[live].think must be 'high' or 'max', not {think!r}")
    return think


def draft_spec(query: str, *, llm: Optional[Callable[..., Any]] = None) -> tuple[dict, dict]:
    """One glm call: ``query`` -> (normalised spec, meta).

    ``llm`` has the signature of :func:`papermine.llm.ollama.chat_json` (the
    default; tests inject a fake). ``meta`` = {seconds, model, think}. Raises
    ``OllamaError`` on LLM failure and ValueError when glm's spec is unusable.
    """
    query = " ".join(str(query or "").split())
    if not query:
        raise ValueError("empty query")
    if llm is None:
        from ..llm import ollama
        llm = ollama.chat_json
    think = live_think()
    model = CFG.models.screen
    t0 = time.monotonic()
    raw = llm(build_prompt(query), system=SYSTEM, expected=dict, model=model, think=think,
              num_predict=max(CFG.models.num_predict, 65_536), timeout=900)
    spec = normalize_spec(raw)
    return spec, {"seconds": round(time.monotonic() - t0, 2), "model": model, "think": think}
