"""glm relevance scoring of one batch against a live-search spec.

Prompt: the validated prototype (round2/proto2/score2.py: recall 95.6 % relevant /
100 % strict on the agent sample) plus a title echo and the recall rule
(:data:`RECALL_RULE`): the guard is necessary for 2 and 3 only, and ADJACENT
work (the topic's own task on other content or in another setting, another task
on the topic's object, a general method run on the topic's own datasets) scores
1 even when it fails the guard or fits no variant; near misses stay 0. Each
returned object is::

    {"i": 7, "t": "ContextLens Modeling Long", "s": 2, "v": ["V3"], "why": "..."}

for papers with score >= 1 only (omitted papers are 0). :func:`parse` checks
every object (findings in verify/verify_result.json):

* ``i`` must be a batch index; the echoed first title words ``t`` must match
  that paper (normalised prefix). At think=high glm once attached paper [22]'s
  reason to [2]: on a mismatch the object is re-mapped to the unique paper
  whose title starts with the echo, else dropped, with a warning either way;
* ``s`` must be an integer 0..3;
* variant ids are accepted as "V3", "v3", 3, "3" or "V3_label" (glm sometimes
  returns bare integers) and kept only if the spec defines them.

:func:`score_batch` makes the glm call (``CFG.models.screen`` at
``CFG.live.think``, "high"/"max" only) and, like ``llm/triage.py``, splits the
batch in half on ``OllamaTruncated`` (a group of :data:`MIN_SPLIT` or fewer is
read one paper at a time); the think level is never lowered. A reply that is not
a JSON array of paper objects raises ``OllamaJSONError`` (``[]`` is a valid
reply). :func:`score_digests` re-scores up to 8 papers from their full-text
digests.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from typing import Any, Callable, Optional

from ..config import CFG
from .spec import live_think

WHY_WORDS = 20
ECHO_WORDS = 3
MIN_SPLIT = 5            # a truncated group this small is read one paper at a time
MAX_DIGEST_ITEMS = 8
# Output budget (shared with max thinking). glm test 2026-12-03: head-heavy batches
# used 31-44k tokens, so 32k truncated and wasted 89-139 s before ollama's retry.
NUM_PREDICT = 65_536
DIGEST_CHARS = 6000      # per paper in the re-score prompt

SYSTEM = (
    "You are an expert NLP/ML researcher triaging conference papers for a literature "
    "knowledge base. You judge relevance by meaning, not by keywords: a paper can be "
    "relevant without using the topic's vocabulary, and a paper that mentions the "
    "vocabulary in passing can be irrelevant. Answer with one JSON array and nothing else."
)


# ------------------------------------------------------------------ prompt
def _one_line(s: Any) -> str:
    return " ".join(str(s or "").split())


# Recall first (a 0 is never shown): adjacent work scores 1 without the guard, 2-3 stay
# strict. Full claim-verification run 2026-12-03: 64 of the 74 missed curated 2-3 papers
# were adjacent work that the guard or the near misses sent to 0.
RECALL_RULE = """\
Recall first: a paper scored 0 is never shown to the user. Give 1 to ADJACENT work even when it
fails the guard or fits no variant:
- the topic's own task on other content, or in another domain, setting, modality or language;
- another task on the topic's object of study (e.g. detecting, measuring, extracting, generating,
  correcting or auditing it);
- a general method or study whose experiments use the topic's own datasets or benchmarks.
Adjacent means the same task or object as researchers name it, not a loose analogy. Give 0 when
a paper shares only vocabulary, a method family or a general capability with the topic, or is a
near miss."""


def _spec_block(spec: dict) -> str:
    var = "\n".join(f"{v['id']} {v['label']}: {v['inclusion']}"
                    + (f" (Not: {v['exclusion']})" if v.get("exclusion") else "")
                    for v in spec["variants"])
    r = spec["rubric"]
    near = "\n".join(f"- {x}" for x in spec.get("near_misses") or []) or "- (none given)"
    guard = (f"GUARD (necessary for scores 2 and 3): {spec['guard']}\n"
             if spec.get("guard") else "")
    strict = ("Scores 2 and 3 stay strict: they need the guard." if spec.get("guard")
              else "Scores 2 and 3 stay strict.")
    return f"""\
TOPIC: {spec['label']}
{spec['description']}
Core question: {spec['core_definition']}
{guard}
Variants (use the short ids):
{var}

Scores:
3 = {r['3']}
2 = {r['2']}
1 = {r['1']}
0 = {r['0']} (omit it)

{RECALL_RULE} {strict}

Near misses (score 0):
{near}
"""


def build_prompt(spec: dict, items: list[dict], *, titles_only: bool) -> str:
    """``items``: ``[{title, abstract?}]`` in batch order (index = position)."""
    chars = CFG.live.abstract_chars
    if titles_only:
        listing = "\n".join(f"[{i}] {_one_line(it.get('title'))}" for i, it in enumerate(items))
        how = ("Only TITLES are available for these papers. Be recall-oriented: give a score >= 1 "
               "whenever the title plausibly fits the topic, a variant or adjacent work "
               "(the abstract is checked later). Still omit clearly unrelated papers.")
    else:
        listing = "\n".join(
            f"[{i}] {_one_line(it.get('title'))} :: {_one_line(it.get('abstract'))[:chars]}"
            for i, it in enumerate(items))
        how = "Each paper is given as  [index] title :: abstract excerpt."
    return f"""\
{_spec_block(spec)}
{how}
Return ONLY a JSON array with one object per paper whose score >= 1:
{{"i": <index>, "t": "<the first {ECHO_WORDS} words of that paper's title, copied exactly>", "s": <1|2|3>, "v": ["<variant ids>"], "why": "<= {WHY_WORDS} words"}}
"t" lets the client check that "i" points at the paper you mean.
Return [] if no paper qualifies.

Papers:
{listing}
"""


# ------------------------------------------------------------------ parsing
def _norm(s: Any) -> str:
    """Accent-, case- and punctuation-insensitive form for title/echo matching."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[\W_]+", " ", s).split())


def _int_in(v: Any, lo: int, hi: int) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, float):
        if not v.is_integer():
            return None
        v = int(v)
    try:
        n = int(str(v).strip()) if isinstance(v, str) else int(v)
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


_VID = re.compile(r"^\s*v?\s*(\d+)(?!\d)", re.I)


def variant_ids(spec: dict, raw: Any) -> list[str]:
    """Spec variant ids named by ``raw`` ("V3", "v3", 3, "3", "V3_x", or a list /
    comma-separated string of those); unknown ids dropped, order kept, no duplicates."""
    known = {v["id"].upper() for v in spec.get("variants") or []}
    if isinstance(raw, str):
        items: list[Any] = [x for x in re.split(r"[,;/]", raw) if x.strip()]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    elif raw is None or isinstance(raw, bool):
        items = []
    else:
        items = [raw]
    out: list[str] = []
    for x in items:
        if isinstance(x, bool):
            continue
        if isinstance(x, float) and x.is_integer():
            x = int(x)
        m = _VID.match(str(x))
        vid = f"V{int(m.group(1))}" if m else None
        if vid and vid in known and vid not in out:
            out.append(vid)
    return out


def _why(v: Any) -> str:
    words = _one_line(v if isinstance(v, str) else "").split()
    s = " ".join(words[: WHY_WORDS * 2])
    return s[:400]


def _overlap(echo: str, title: str) -> float:
    """Share of echo words found among the title's first words (fuzzy fallback for
    titles glm cannot copy verbatim, e.g. LaTeX ``$\\pi$-Bench`` echoed as ``π-Bench``)."""
    e = echo.split()
    head = set(title.split()[: len(e) + 3])
    return sum(1 for w in e if w in head) / len(e) if e else 0.0


def _resolve_index(items: list[dict], i: Optional[int], echo: str,
                   warnings: list[str]) -> Optional[int]:
    """Index the object really refers to, using the title echo (None = drop).

    1. the echo is a prefix of the indexed title -> keep ``i``;
    2. it is a prefix of exactly one other title -> re-map;
    3. else the titles sharing most echo words (at least half): keep ``i`` when it
       is one of them (a tie does not discard the index glm gave), else re-map
       to the single best title;
    4. else drop. Each re-map or drop leaves a warning.
    """
    if not echo:
        return i                        # nothing to check against: trust a valid index
    titles = [_norm(it.get("title")) for it in items]
    if i is not None and titles[i].startswith(echo):
        return i
    hits = [k for k, t in enumerate(titles) if t.startswith(echo)]
    if len(hits) == 1:
        warnings.append(f"re-mapped index {i} to {hits[0]}: title echo {echo!r} names that paper")
        return hits[0]
    if not hits:
        scores = [_overlap(echo, t) for t in titles]
        best = max(scores, default=0.0)
        tops = [k for k, s in enumerate(scores) if s == best]
        if best >= 0.5 and i in tops:
            return i
        if best >= 0.5 and len(tops) == 1:
            warnings.append(f"re-mapped index {i} to {tops[0]}: title echo {echo!r} "
                            "is closest to that paper")
            return tops[0]
    warnings.append(f"dropped index {i}: title echo {echo!r} matches "
                    f"{'no' if not hits else 'several'} batch papers")
    return None


def _objects(raw: Any) -> list:
    if isinstance(raw, dict):            # tolerate {"papers": [...]} wrappers
        raw = next((v for v in raw.values() if isinstance(v, list)), [])
    return raw if isinstance(raw, list) else []


def check_reply(raw: Any) -> None:
    """Raise ``OllamaJSONError`` unless ``raw`` is a JSON array that is empty
    ("no paper qualifies") or holds at least one object; a ``{"papers": [...]}``
    wrapper is unwrapped the way ``ollama.chat_json`` does it.

    A list of bare numbers or strings is what the JSON extraction returns when
    text such as "Relevant: [1] and [2]." comes before an unfenced array (it
    gives ``[1]``); an object without such a list is a lone paper object or a
    note. Accepting either would save the batch as read with every paper scored 0.
    """
    from ..llm.ollama import OllamaJSONError

    v = raw
    if isinstance(v, dict):
        lists = [x for x in v.values() if isinstance(x, list)]
        v = lists[0] if len(lists) == 1 and (lists[0] or len(v) == 1) else None
    if isinstance(v, list) and (not v or any(isinstance(o, dict) for o in v)):
        return
    text = repr(raw)
    raise OllamaJSONError(f"reply is not a JSON array of paper objects: {text[:160]}",
                          text=text[:2000])


def parse(spec: dict, items: list[dict], raw: Any, *,
          keep_zero: bool = False,
          stats: Optional[dict] = None) -> tuple[dict[int, dict], list[str]]:
    """Validated ``{index: {score, variants, why}}`` and warnings.

    Only scores 1..3 are kept unless ``keep_zero`` (digest re-scores report 0 too).
    When glm names one paper twice, the higher score wins. ``stats`` (optional)
    is incremented in place: ``objects`` (dicts in the reply) and ``no_echo``
    (objects without a title echo, accepted on their index alone).
    """
    warnings: list[str] = []
    out: dict[int, dict] = {}
    n = len(items)
    objs = _objects(raw)
    if raw is not None and not objs and not isinstance(raw, (list, dict)):
        warnings.append(f"reply is not a JSON array ({type(raw).__name__})")
    for o in objs:
        if not isinstance(o, dict):
            warnings.append("dropped a non-object entry")
            continue
        i = _int_in(o.get("i", o.get("index")), 0, n - 1) if n else None
        echo = _norm(" ".join(str(o.get("t", o.get("title", "")) or "").split()[:ECHO_WORDS]))
        if stats is not None:
            stats["objects"] = stats.get("objects", 0) + 1
            if not echo:
                stats["no_echo"] = stats.get("no_echo", 0) + 1
        if i is None and not echo:
            warnings.append(f"dropped an object with index {o.get('i', o.get('index'))!r}: "
                            "out of range and no title echo")
            continue
        i = _resolve_index(items, i, echo, warnings)
        if i is None:
            continue
        s = _int_in(o.get("s", o.get("score")), 0, 3)
        if s is None:
            warnings.append(f"dropped index {i}: score {o.get('s', o.get('score'))!r} "
                            "is not an integer 0..3")
            continue
        if s == 0 and not keep_zero:
            continue
        prev = out.get(i)
        if prev is None or s > prev["score"]:
            out[i] = {"score": s, "variants": variant_ids(spec, o.get("v", o.get("variants"))),
                      "why": _why(o.get("why", o.get("reason", "")))}
    return out, warnings


# ------------------------------------------------------------------ glm calls
def _chat_json() -> Callable[..., Any]:
    from ..llm import ollama
    return ollama.chat_json


def _call(llm: Optional[Callable[..., Any]], prompt: str) -> Any:
    return (llm or _chat_json())(prompt, system=SYSTEM, expected=list,
                                 model=CFG.models.screen, think=live_think(),
                                 num_predict=max(CFG.models.num_predict, NUM_PREDICT), timeout=900)


# Parts of a split batch that has not completed yet. When a part still fails, the
# engine retries the whole batch later with the same request; the retry reuses the
# parts already scored and splits a part that ran out of output tokens straight
# away (splitting loses nothing), so it pays only for what failed. Key: model,
# think, llm function and the part's prompt; the entries of a batch are dropped
# when it completes. Bounded, in memory only.
PARTS_KEEP = 256
_PARTS: "OrderedDict[tuple, Any]" = OrderedDict()
_PARTS_LOCK = threading.Lock()
_TRUNCATED = object()


def _part_get(key: tuple) -> Any:
    with _PARTS_LOCK:
        v = _PARTS.get(key)
        if v is not None:
            _PARTS.move_to_end(key)
        return v


def _part_put(key: tuple, value: Any) -> None:
    with _PARTS_LOCK:
        _PARTS[key] = value
        _PARTS.move_to_end(key)
        while len(_PARTS) > PARTS_KEEP:
            _PARTS.popitem(last=False)


def score_batch(spec: dict, items: list[dict], *, titles_only: bool,
                llm: Optional[Callable[..., Any]] = None,
                on_split: Optional[Callable[[int, str], None]] = None
                ) -> tuple[dict[int, dict], dict]:
    """Score one batch: ``({index: {score, variants, why}}, meta)``.

    ``llm`` has the signature of ``ollama.chat_json`` (default). On
    ``OllamaTruncated`` (after ollama's own retry with a bigger budget) the batch
    is split in half and each half scored separately, think unchanged; a group of
    :data:`MIN_SPLIT` or fewer papers is read one paper at a time, and only a
    single paper that still truncates raises. ``on_split(n_items, reason)`` is
    told of a split just before the first glm call for its parts, and only for a
    truncation seen by this attempt: a retry that reuses a kept truncation, or
    whose parts are all kept, tells nothing. ``meta`` = {seconds, calls, splits,
    warnings, model, think}; ``calls`` counts glm calls made by this attempt
    (parts kept from an earlier failed attempt of the same batch are reused, see
    ``_PARTS``). Raises
    ``OllamaError`` when glm fails, ``OllamaJSONError`` when a reply is not a
    JSON array of paper objects (:func:`check_reply`).
    """
    from ..llm.ollama import OllamaTruncated

    model, think = CFG.models.screen, live_think()
    meta = {"seconds": 0.0, "calls": 0, "splits": 0, "warnings": [],
            "objects": 0, "no_echo": 0, "model": model, "think": think}
    fn = llm or _chat_json()
    used: list[tuple] = []
    t0 = time.monotonic()

    def scored(res: dict, warns: list, stats: dict) -> dict[int, dict]:
        meta["warnings"].extend(warns)
        for k, n in stats.items():
            meta[k] = meta.get(k, 0) + n
        return dict(res)

    pending: list[tuple[int, str]] = []    # split notices still waiting for a glm call

    def run(part: list[dict], sub: bool) -> dict[int, dict]:
        if not part:
            return {}
        prompt = build_prompt(spec, part, titles_only=titles_only)
        key = (model, think, fn, hashlib.sha256(prompt.encode("utf-8")).hexdigest())
        kept = _part_get(key)
        fresh = kept is None
        if fresh:
            if on_split is not None:            # the split this call is part of
                for notice in pending:
                    on_split(*notice)
            pending.clear()
            meta["calls"] += 1
            try:
                raw = _call(fn, prompt)
            except OllamaTruncated:
                if len(part) == 1:
                    raise                       # a single paper: nothing left to split
                kept = _TRUNCATED
            else:
                check_reply(raw)
                stats: dict = {}
                res, warns = parse(spec, part, raw, stats=stats)
                kept = (res, warns, stats)
            if sub or kept is _TRUNCATED:       # a whole batch that succeeded is not kept
                _part_put(key, kept)
        used.append(key)
        if kept is not _TRUNCATED:
            return scored(*kept)
        meta["splits"] += 1
        halves = len(part) > MIN_SPLIT
        how = ("splitting the batch in half" if halves
               else f"scoring these {len(part)} papers one at a time")
        notice = (len(part), f"output truncated: {how} (think level unchanged)")
        if fresh:
            # told just before the next glm call (there may be none: all parts kept);
            # a truncation kept from an earlier attempt is not told again
            pending.append(notice)
        if halves:
            h = len(part) // 2
            left = run(part[:h], True)
            right = run(part[h:], True)
            out = {**left, **{k + h: v for k, v in right.items()}}
        else:
            out = {}
            for j, p in enumerate(part):
                out.update({k + j: v for k, v in run([p], True).items()})
        if pending and pending[-1] is notice:
            pending.pop()                       # its parts needed no glm call: not told
        return out

    results = run(items, False)
    with _PARTS_LOCK:                    # the batch completed: nothing to keep for a retry
        for key in used:
            _PARTS.pop(key, None)
    meta["seconds"] = round(time.monotonic() - t0, 2)
    return results, meta


def build_digest_prompt(spec: dict, items: list[dict]) -> str:
    """Re-score prompt: ``items`` = ``[{title, digest}]`` (digest = plain text)."""
    listing = "\n\n".join(f"[{i}] {_one_line(it.get('title'))}\n"
                          f"{str(it.get('digest') or '').strip()[:DIGEST_CHARS]}"
                          for i, it in enumerate(items))
    return f"""\
{_spec_block(spec)}
Each paper is given as [index] title, followed by a digest of its FULL TEXT (task, contribution,
datasets, methodology, baselines, metrics, results, limitations). Judge from the digest.
Return ONLY a JSON array with one object for EVERY paper, including score 0:
{{"i": <index>, "t": "<the first {ECHO_WORDS} words of that paper's title, copied exactly>", "s": <0|1|2|3>, "v": ["<variant ids>"], "why": "<= {WHY_WORDS} words"}}

Papers:
{listing}
"""


def score_digests(spec: dict, items: list[dict], *,
                  llm: Optional[Callable[..., Any]] = None) -> tuple[dict[int, dict], dict]:
    """Re-score up to 8 papers from their digest text: ``({index: {score, variants,
    why}}, meta)``.

    Only the papers glm scored get a result (0..3 with glm's own reason). A paper
    glm left out, or whose object :func:`parse` dropped (title echo of another
    paper, a score that is not an integer 0..3), has no entry and a warning in
    ``meta``: it keeps its abstract score and is never shown as judged 0 from the
    digest. Raises ``OllamaJSONError`` when the reply is not a JSON array of
    paper objects (:func:`check_reply`)."""
    if len(items) > MAX_DIGEST_ITEMS:
        raise ValueError(f"score_digests takes at most {MAX_DIGEST_ITEMS} papers")
    meta = {"seconds": 0.0, "calls": 0, "warnings": [], "model": CFG.models.screen,
            "think": live_think()}
    if not items:
        return {}, meta
    t0 = time.monotonic()
    meta["calls"] = 1
    raw = _call(llm, build_digest_prompt(spec, items))
    check_reply(raw)
    meta.update(objects=0, no_echo=0)
    res, warns = parse(spec, items, raw, keep_zero=True, stats=meta)
    warns += [f"no usable score for index {i}: left unscored"
              for i in range(len(items)) if i not in res]
    meta["warnings"] = warns
    meta["seconds"] = round(time.monotonic() - t0, 2)
    return res, meta
