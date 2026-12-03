"""glm batch relevance pre-screen (SPEC §4 step 3).

``screen_batch(topic_mod, items)`` sends ~10 papers (title + abstract) in one
prompt to ``CFG.models.screen`` (glm-5.3-flash on Ollama Cloud) and returns
one validated judgment dict per paper it could parse::

    {id, score 0-3, variants [topic variant keys], d, m, f (0-3 or None),
     datasets [], methods [], frameworks [], evidence_modality, domain, rationale}

glm ignores Ollama's ``format`` schema, so the schema is written into the
prompt and the reply is parsed leniently (fences / prose tolerated, short
variant ids such as ``"V4"`` mapped to full keys, out-of-range values dropped).
Papers missing from the reply are asked for once more; anything still missing
is simply not returned (the caller retries on the next run).

These are *pre-screen* judgments: the curated final decision is imported with
``pm judge import`` (see :mod:`papermine.pipeline.judge_io`).
"""

from __future__ import annotations

import json
import re
from types import ModuleType
from typing import Any, Iterable, Optional, Union

from .. import topics
from ..config import CFG, parse_think
from . import ollama

BATCH_SIZE = 10
MAX_ABSTRACT_CHARS = 4000
MAX_RATIONALE_WORDS = 40
MAX_LIST_ITEMS = 20
MAX_NAME_CHARS = 120

DEFAULT_THINK = "max"          # user requirement: glm thinking effort high or max
DEFAULT_NUM_PREDICT = 32000
DEFAULT_NUM_CTX = 131072

SYSTEM = (
    "You are an expert research assistant screening conference papers for a curated "
    "literature knowledge base. You judge each paper's relevance strictly with the given "
    "rubric, using only its title and abstract, and you never invent facts that are not "
    "in them. You answer with a single JSON array and nothing else."
)


# --------------------------------------------------------------------------- options
def llm_options() -> dict:
    """Model / think / context options for screening calls.

    Uses ``CFG.models.screen`` and, when the config provides them,
    ``CFG.models.think`` / ``num_predict`` / ``num_ctx`` (defaults: "max",
    32000, 131072). If the installed client does not accept ``"max"`` yet, the
    level falls back to "high" — never lower (user requirement).
    """
    m = CFG.models
    think: Any = getattr(m, "think", None) or DEFAULT_THINK
    try:
        think = parse_think(think)
    except ValueError:
        think = "high"
    # glm accepts only "high" / "max" here (ollama.check_think enforces it):
    # True/xhigh -> "max" (never send a boolean), anything lower -> "high".
    if think is True or think == "xhigh":
        think = "max"
    elif think not in ("high", "max"):
        think = "high"
    return {
        "model": m.screen,
        "think": think,
        "num_predict": int(getattr(m, "num_predict", 0) or DEFAULT_NUM_PREDICT),
        "num_ctx": int(getattr(m, "num_ctx", 0) or DEFAULT_NUM_CTX),
    }


# --------------------------------------------------------------------------- prompt
def _clip(s: Optional[str], n: int) -> Optional[str]:
    if not s:
        return None
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _item_payload(i: int, it: dict) -> dict:
    return {
        "n": i + 1,
        "id": it["id"],
        "title": " ".join(str(it.get("title") or "").split()),
        "venue": it.get("venue") or it.get("venue_name") or it.get("venue_key"),
        "year": it.get("year"),
        "abstract": _clip(it.get("abstract"), MAX_ABSTRACT_CHARS),
    }


def build_prompt(topic_mod: ModuleType, items: list[dict]) -> str:
    """The user prompt for one batch (rubric + variants + schema + papers)."""
    variants = "\n".join(f"- {m['key']}: {m['label']} (ring {m['ring']}) - {m['inclusion']}"
                         for m in topic_mod.VARIANT_META)
    papers = "\n".join(json.dumps(_item_payload(i, it), ensure_ascii=False)
                       for i, it in enumerate(items))
    return f"""TOPIC: {topic_mod.LABEL}
{topic_mod.DESCRIPTION}

RUBRIC
{topic_mod.RUBRIC}
VARIANTS (use these exact keys in "variants"; list every variant the paper fits, most relevant first; [] if none):
{variants}

TASK
Judge each of the {len(items)} papers below against the rubric, using only its title and abstract.
If the abstract is null, judge from the title alone and be conservative.

OUTPUT
Return ONLY a JSON array with exactly one object per paper, in the input order:
[{{"id": "<copy the paper id exactly>", "score": 0, "variants": ["<variant key>"],
  "d": 0, "m": 0, "f": 0,
  "datasets": ["datasets the paper introduces or evaluates on"],
  "methods": ["named methods, models or systems it proposes or compares"],
  "frameworks": ["named frameworks, toolkits or agents it uses or builds"],
  "evidence_modality": "abstract|fulltext|table|figure|chart|web|kb|none",
  "domain": "biomed|climate|cs|materials|social|general|...",
  "rationale": "at most {MAX_RATIONALE_WORDS} words: why this score"}}]
"score", "d", "m" and "f" are integers 0-3. Use [] for empty lists and null when unknown.
Do not wrap the array in an object and do not add any text outside it.

PAPERS (one JSON object per line):
{papers}
"""


# --------------------------------------------------------------------------- parsing
def _int03(v: Any) -> Optional[int]:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, str):
        m = re.match(r"^\s*(-?\d+(?:\.\d+)?)", v)
        if not m:
            return None
        v = float(m.group(1))
    if not isinstance(v, (int, float)) or v != v:
        return None
    x = int(round(v))
    return x if 0 <= x <= 3 else None


def _str_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = re.split(r"[;,]", v)
    if not isinstance(v, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for x in v:
        if isinstance(x, dict):
            x = x.get("name") or x.get("title")
        if not isinstance(x, (str, int, float)) or isinstance(x, bool):
            continue
        s = " ".join(str(x).split())[:MAX_NAME_CHARS]
        if not s or s.lower() in ("none", "null", "n/a", "-") or s.lower() in seen:
            continue
        seen.add(s.lower())
        out.append(s)
        if len(out) >= MAX_LIST_ITEMS:
            break
    return out


def _short(v: Any, n: int = 40) -> Optional[str]:
    if not isinstance(v, str):
        return None
    s = " ".join(v.split()).lower()[:n]
    return s or None


def _rationale(v: Any) -> str:
    if not isinstance(v, str):
        return ""
    words = v.split()
    if len(words) > MAX_RATIONALE_WORDS:
        return " ".join(words[:MAX_RATIONALE_WORDS]) + " …"
    return " ".join(words)


def _as_list(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for k in ("results", "papers", "items", "judgments", "data", "output"):
            if isinstance(raw.get(k), list):
                return raw[k]
        if "id" in raw:
            return [raw]
    return []


def parse_results(topic_mod: ModuleType, items: list[dict], raw: Any) -> list[dict]:
    """Validate a model reply against the batch. Returns judgments for known
    ids only (input order, first answer per id wins); entries with an unknown
    id or an invalid score are dropped."""
    ids = [it["id"] for it in items]
    exact = set(ids)
    loose = {str(i).strip().lower(): i for i in ids}
    found: dict[str, dict] = {}
    for e in _as_list(raw):
        if not isinstance(e, dict):
            continue
        rid = e.get("id")
        pid = None
        if isinstance(rid, (str, int)) and not isinstance(rid, bool):
            pid = rid if rid in exact else loose.get(str(rid).strip().lower())
        if pid is None:
            n = _int_index(e.get("n"), len(ids))
            pid = ids[n] if n is not None else None
        if pid is None or pid in found:
            continue
        score = _int03(e.get("score"))
        if score is None:
            continue
        found[pid] = {
            "id": pid,
            "score": score,
            "variants": topics.normalize_variants(topic_mod, e.get("variants")),
            "d": _int03(e.get("d", e.get("D"))),
            "m": _int03(e.get("m", e.get("M"))),
            "f": _int03(e.get("f", e.get("F"))),
            "datasets": _str_list(e.get("datasets")),
            "methods": _str_list(e.get("methods")),
            "frameworks": _str_list(e.get("frameworks")),
            "evidence_modality": _short(e.get("evidence_modality")),
            "domain": _short(e.get("domain")),
            "rationale": _rationale(e.get("rationale")),
        }
    return [found[i] for i in ids if i in found]


def _int_index(v: Any, n: int) -> Optional[int]:
    if isinstance(v, bool) or not isinstance(v, (int, str)):
        return None
    try:
        k = int(v)
    except ValueError:
        return None
    return k - 1 if 1 <= k <= n else None


# --------------------------------------------------------------------------- call
def _call(topic_mod: ModuleType, items: list[dict]) -> list[dict]:
    try:
        raw = ollama.chat_json(build_prompt(topic_mod, items), system=SYSTEM, expected=list,
                               **llm_options())
    except ollama.OllamaTruncated:
        if len(items) == 1:
            raise
        half = len(items) // 2      # smaller batch -> shorter answer; thinking level unchanged
        return _call(topic_mod, items[:half]) + _call(topic_mod, items[half:])
    return parse_results(topic_mod, items, raw)


def screen_batch(topic_mod: Union[str, ModuleType], items: Iterable[dict], *,
                 retry_missing: bool = True) -> list[dict]:
    """Pre-screen a batch (≈ :data:`BATCH_SIZE`) of papers with ``CFG.models.screen``.

    ``items``: dicts with ``id``, ``title``, ``abstract`` (may be None) and
    optionally ``venue``/``venue_name``, ``year``. Returns validated judgments
    (see module doc) in input order; papers the model skipped are re-asked
    once (``retry_missing``) and otherwise omitted. Raises
    :class:`~papermine.llm.ollama.OllamaError` when the call itself fails.
    """
    mod = topics.resolve(topic_mod)
    items = [it for it in items if it.get("id")]
    if not items:
        return []
    out = _call(mod, items)
    if retry_missing and len(out) < len(items):
        got = {r["id"] for r in out}
        missing = [it for it in items if it["id"] not in got]
        try:
            out += _call(mod, missing)
        except ollama.OllamaError:
            pass
        order = {it["id"]: k for k, it in enumerate(items)}
        seen: set[str] = set()
        out = [r for r in sorted(out, key=lambda r: order[r["id"]])
               if not (r["id"] in seen or seen.add(r["id"]))]
    return out
