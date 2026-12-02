"""Validator for the dashboard data contract (SPEC §5).

:func:`validate_dashboard_dir` checks ``meta.json``, ``papers.json``,
``works.json``, ``edges.json``, ``datasets.json`` and ``screening.json`` (and
``graph.json`` when present) field by field against the TypeScript interfaces:
types, enums, nullability, no unknown keys, sort orders, referential integrity
between the files, count consistency and "no local file paths". Returns a list
of human-readable error strings (empty = valid). Used by the exporter's tests
and by ``pm dashboard --check DIR``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA_VERSION = 1
FILES = ("meta.json", "papers.json", "works.json", "edges.json", "datasets.json",
         "screening.json")

TIERS = ("main", "findings", "demo", "industry", "journal", "workshop", "other")
FAMILIES = ("nlp", "ml")
KINDS = ("conference", "journal", "workshop")
PASSES = ("abstract", "fulltext")
SCORES = (0, 1, 2, 3)
ROLES = ("new", "existing", "curated", "unknown")
SUMMARY_ROLES = ("new", "existing", "curated")
LEVELS = ("fulltext", "abstract")
METHOD_FAMILIES = ("pipeline_classifier", "joint_model", "llm_prompting", "llm_finetuning",
                   "retrieval_augmented", "agentic", "nli_entailment", "multimodal_model",
                   "dataset_benchmark", "evaluation_metric", "survey_position", "other")
PIPELINE_STAGES = ("claim_detection", "claim_extraction", "claim_decomposition",
                   "evidence_retrieval", "rationale_selection", "verdict_prediction",
                   "explanation", "correction_revision", "citation_verification", "attribution",
                   "dataset_construction", "evaluation", "other")
INTENTS = ("uses_dataset", "extends_method", "compares_against", "background")
STANCES = ("supports", "contrasts", "neutral")

# ----------------------------------------------------------------- type specs
STR, NUM, INT, BOOL = "str", "num", "int", "bool"


def nul(t):
    return ("null", t)


def lst(t):
    return ("list", t)


def enum(*values):
    return ("enum", values)


def lit(value):
    return ("lit", value)


def obj(fields: dict, optional: Iterable[str] = ()):
    return ("obj", fields, frozenset(optional))


VARIANT = obj({"key": STR, "label": STR, "ring": enum(1, 2, 3), "definition": STR,
               "inclusion": STR})
VENUE_STAT = obj({"key": STR, "label": STR, "year": NUM, "family": enum(*FAMILIES),
                  "kind": enum(*KINDS), "papers": NUM, "with_abstract": NUM, "candidates": NUM,
                  "relevant": NUM, "tangential": NUM})
META = obj({
    "schema": lit(SCHEMA_VERSION), "generated_at": STR, "fixture": BOOL,
    "topic": obj({"key": STR, "label": STR, "description": STR, "rubric": STR,
                  "variants": lst(VARIANT)}),
    "models": obj({"summarizer": STR, "screener": STR, "judge": STR}),
    "counts": obj({k: NUM for k in ("corpus", "venues", "candidates", "llm_screened", "judged",
                                    "score3", "score2", "score1", "summarized", "core_works",
                                    "edges")}),
    "funnel": lst(obj({"stage": STR, "count": NUM, "note": STR}, optional=("note",))),
    "venues": lst(VENUE_STAT),
}, optional=("fixture",))
JUDGMENT = obj({"judge": STR, "pass": enum(*PASSES), "score": enum(*SCORES), "variants": lst(STR),
                "d": nul(NUM), "m": nul(NUM), "f": nul(NUM), "evidence_modality": nul(STR),
                "domain": nul(STR), "rationale": STR, "judged_at": STR})
SUMMARY = obj({
    "model": STR, "level": enum(*LEVELS), "created_at": STR,
    "tldr": STR, "problem": STR, "contribution": STR, "methodology": STR,
    "method_family": enum(*METHOD_FAMILIES), "pipeline_stages": lst(enum(*PIPELINE_STAGES)),
    "frameworks": lst(STR),
    "datasets": lst(obj({"name": STR, "role": enum(*SUMMARY_ROLES), "domain": nul(STR),
                         "modality": nul(STR), "notes": nul(STR)})),
    "results": STR, "limitations": STR,
    "key_references": lst(obj({"title": STR, "year": nul(NUM), "why": STR,
                               "intent": enum(*INTENTS), "stance": enum(*STANCES),
                               "work_key": nul(STR), "paper_id": nul(STR)})),
})
PAPER = obj({
    "id": STR, "title": STR, "authors": lst(STR), "venue_key": STR, "venue": STR, "year": NUM,
    "track": nul(STR), "tier": enum(*TIERS), "pub_date": nul(STR), "url": nul(STR),
    "pdf_url": nul(STR), "pdf_key": nul(STR), "doi": nul(STR), "arxiv": nul(STR),
    "openreview": nul(STR), "abstract": nul(STR), "judgment": JUDGMENT, "llm_judgment": nul(JUDGMENT),
    "screen": obj({"provisional": NUM, "variant_hits": lst(STR), "name_hits": lst(STR)}),
    "summary": nul(SUMMARY),
    "datasets": lst(obj({"name": STR, "role": enum(*ROLES)})),
    "methods": lst(STR), "frameworks": lst(STR), "cites": lst(STR), "cited_by": lst(STR),
    "core_refs": lst(STR), "ref_count": nul(NUM), "added_at": STR,
})
WORK = obj({"key": STR, "title": STR, "year": nul(NUM), "venue": nul(STR), "doi": nul(STR),
            "arxiv": nul(STR), "url": nul(STR), "cited_by_global": nul(NUM),
            "kb_in_degree": NUM, "citing": lst(STR), "key_mentions": NUM, "in_kb": nul(STR)})
EDGE = obj({"s": STR, "t": STR, "kind": lit("cites"), "intent": nul(STR), "stance": nul(STR),
            "key": BOOL})
DATASET = obj({"name": STR, "aliases": lst(STR), "new_in": lst(STR), "existing_in": lst(STR),
               "curated_in": lst(STR), "unknown_in": lst(STR), "domain": nul(STR),
               "modality": nul(STR), "first_year": nul(NUM), "core": BOOL})
SCREEN_ROW = obj({"id": STR, "title": STR, "venue_key": STR, "year": NUM, "provisional": NUM,
                  "variant_hits": lst(STR), "llm_score": nul(NUM), "score": nul(NUM),
                  "judge": nul(STR), "rationale": nul(STR)})
GRAPH = obj({
    "nodes": lst(obj({"id": STR, "kind": enum("paper", "work"), "label": STR, "x": NUM, "y": NUM,
                      "size": NUM, "community": NUM, "score": nul(NUM), "variant": nul(STR),
                      "year": nul(NUM)})),
    "edges": lst(obj({"s": STR, "t": STR, "key": BOOL})),
})


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v  # not NaN


def check(value: Any, spec: Any, path: str, errors: list[str], *, limit: int = 200) -> None:
    """Append type errors of ``value`` against ``spec`` (see module specs)."""
    if len(errors) >= limit:
        return
    if spec == STR:
        if not isinstance(value, str):
            errors.append(f"{path}: expected string, got {_tn(value)}")
    elif spec == NUM:
        if not _is_num(value):
            errors.append(f"{path}: expected number, got {_tn(value)}")
    elif spec == INT:
        if not (isinstance(value, int) and not isinstance(value, bool)):
            errors.append(f"{path}: expected integer, got {_tn(value)}")
    elif spec == BOOL:
        if not isinstance(value, bool):
            errors.append(f"{path}: expected boolean, got {_tn(value)}")
    elif spec[0] == "null":
        if value is not None:
            check(value, spec[1], path, errors, limit=limit)
    elif spec[0] == "lit":
        if value != spec[1] or isinstance(value, bool) != isinstance(spec[1], bool):
            errors.append(f"{path}: expected {spec[1]!r}, got {value!r}")
    elif spec[0] == "enum":
        ok = any(value == v and type(value) is type(v) for v in spec[1])
        if not ok:
            errors.append(f"{path}: {value!r} not in {list(spec[1])}")
    elif spec[0] == "list":
        if not isinstance(value, list):
            errors.append(f"{path}: expected array, got {_tn(value)}")
            return
        for i, v in enumerate(value):
            check(v, spec[1], f"{path}[{i}]", errors, limit=limit)
    elif spec[0] == "obj":
        if not isinstance(value, dict):
            errors.append(f"{path}: expected object, got {_tn(value)}")
            return
        fields, optional = spec[1], spec[2]
        for k, sub in fields.items():
            if k not in value:
                if k not in optional:
                    errors.append(f"{path}.{k}: missing")
                continue
            check(value[k], sub, f"{path}.{k}", errors, limit=limit)
        for k in value:
            if k not in fields:
                errors.append(f"{path}.{k}: unknown key")
    else:  # pragma: no cover - programming error
        raise ValueError(f"bad spec {spec!r}")


def _tn(v: Any) -> str:
    return "null" if v is None else type(v).__name__


# ----------------------------------------------------------------- local paths
_PATHLIKE = re.compile(r"^(?:/|~/|file:|[A-Za-z]:\\)|/mnt/|/home/|/Users/|\.pdf\.part\b")


def _strings(v: Any, path: str):
    if isinstance(v, str):
        yield path, v
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from _strings(x, f"{path}[{i}]")
    elif isinstance(v, dict):
        for k, x in v.items():
            yield from _strings(x, f"{path}.{k}")


def local_path_errors(name: str, data: Any, extra_roots: Iterable[str] = ()) -> list[str]:
    """Strings that look like local file paths (never allowed in exports)."""
    roots = [r for r in extra_roots if r and len(r) > 3]
    out = []
    for p, s in _strings(data, name):
        if _PATHLIKE.search(s) or any(r in s for r in roots):
            out.append(f"{p}: looks like a local file path: {s[:80]!r}")
            if len(out) >= 20:
                break
    return out


# ----------------------------------------------------------------- semantic checks
def _sorted_desc(seq: list, what: str, errors: list[str]) -> None:
    for i in range(1, len(seq)):
        if seq[i - 1] < seq[i]:
            errors.append(f"{what}: not sorted (index {i})")
            return


def _dupes(values: list[str], what: str, errors: list[str]) -> set[str]:
    seen, dup = set(), set()
    for v in values:
        (dup if v in seen else seen).add(v)
    if dup:
        errors.append(f"{what}: duplicate ids {sorted(dup)[:5]}")
    return seen


def _semantic(meta, papers, works, edges, datasets, screening, errors: list[str]) -> None:
    if not all(isinstance(x, list) for x in (papers, works, edges, datasets, screening)) \
            or not isinstance(meta, dict):
        return
    P = [p for p in papers if isinstance(p, dict) and isinstance(p.get("id"), str)]
    W = [w for w in works if isinstance(w, dict) and isinstance(w.get("key"), str)]
    pids = _dupes([p["id"] for p in P], "papers.json", errors)
    wkeys = _dupes([w["key"] for w in W], "works.json", errors)
    sids = _dupes([r.get("id") for r in screening if isinstance(r, dict)], "screening.json", errors)

    def score(p):
        j = p.get("judgment") if isinstance(p.get("judgment"), dict) else {}
        return j.get("score") if isinstance(j.get("score"), int) else -1

    for p in P:
        if score(p) < 1:
            errors.append(f"papers.json {p['id']}: final score < 1 (only score >= 1 belong here)")
    order = [(score(p), p.get("pub_date") or "") for p in P]
    for i in range(1, len(P)):
        a, b = order[i - 1], order[i]
        if a[0] < b[0] or (a[0] == b[0] and a[1] < b[1]) or \
                (a == b and P[i - 1]["id"] > P[i]["id"]):
            errors.append(f"papers.json: not sorted by score desc, pub_date desc, id (index {i})")
            break
    cites = {p["id"]: set(p.get("cites") or []) for p in P}
    for p in P:
        for f in ("cites", "cited_by"):
            bad = [x for x in p.get(f) or [] if x not in pids]
            if bad:
                errors.append(f"papers.json {p['id']}.{f}: unknown paper ids {bad[:3]}")
        for x in p.get("cited_by") or []:
            if x in cites and p["id"] not in cites[x]:
                errors.append(f"papers.json {p['id']}.cited_by has {x}, but {x}.cites lacks it")
                break
        bad = [x for x in p.get("core_refs") or [] if x not in wkeys]
        if bad:
            errors.append(f"papers.json {p['id']}.core_refs: unknown works keys {bad[:3]}")
        summ = p.get("summary")
        if isinstance(summ, dict):
            for i, kr in enumerate(summ.get("key_references") or []):
                if not isinstance(kr, dict):
                    continue
                if kr.get("work_key") is not None and kr["work_key"] not in wkeys:
                    errors.append(f"papers.json {p['id']}.summary.key_references[{i}].work_key "
                                  f"not in works.json")
                if kr.get("paper_id") is not None and kr["paper_id"] not in pids:
                    errors.append(f"papers.json {p['id']}.summary.key_references[{i}].paper_id "
                                  f"not in papers.json")
        if p["id"] not in sids:
            errors.append(f"screening.json: missing KB paper {p['id']}")
    _sorted_desc([w.get("kb_in_degree", 0) for w in W if _is_num(w.get("kb_in_degree"))],
                 "works.json (kb_in_degree desc)", errors)
    for w in W:
        bad = [x for x in w.get("citing") or [] if x not in pids]
        if bad:
            errors.append(f"works.json {w['key']}.citing: unknown paper ids {bad[:3]}")
        if w.get("in_kb") is not None and w["in_kb"] not in pids:
            errors.append(f"works.json {w['key']}.in_kb: {w['in_kb']!r} not in papers.json")
    seen_e = set()
    for i, e in enumerate(edges):
        if not isinstance(e, dict):
            continue
        if e.get("s") not in pids:
            errors.append(f"edges.json[{i}].s: {e.get('s')!r} not a KB paper")
        if e.get("t") not in pids and e.get("t") not in wkeys:
            errors.append(f"edges.json[{i}].t: {e.get('t')!r} not a KB paper or works key")
        if e.get("s") == e.get("t"):
            errors.append(f"edges.json[{i}]: self-loop {e.get('s')!r}")
        k = (e.get("s"), e.get("t"))
        if k in seen_e:
            errors.append(f"edges.json[{i}]: duplicate edge {k}")
        seen_e.add(k)
    totals = []
    names = []
    for d in datasets:
        if not isinstance(d, dict):
            continue
        names.append(d.get("name"))
        n = 0
        for f in ("new_in", "existing_in", "curated_in", "unknown_in"):
            ids = d.get(f) or []
            n += len(ids) if isinstance(ids, list) else 0
            bad = [x for x in ids if x not in pids] if isinstance(ids, list) else []
            if bad:
                errors.append(f"datasets.json {d.get('name')!r}.{f}: unknown paper ids {bad[:3]}")
        totals.append(n)
    _dupes([n for n in names if isinstance(n, str)], "datasets.json (names)", errors)
    _sorted_desc(totals, "datasets.json (total usage desc)", errors)
    c = meta.get("counts") if isinstance(meta.get("counts"), dict) else {}
    if c.get("core_works") != len(works):
        errors.append(f"meta.counts.core_works={c.get('core_works')} but works.json has {len(works)}")
    if c.get("edges") != len(edges):
        errors.append(f"meta.counts.edges={c.get('edges')} but edges.json has {len(edges)}")
    n_scored = sum(c.get(k, 0) for k in ("score1", "score2", "score3") if _is_num(c.get(k, 0)))
    if n_scored != len(papers):
        errors.append(f"meta.counts score1+score2+score3={n_scored} but papers.json has "
                      f"{len(papers)}")
    vkeys = [v.get("key") for v in meta.get("venues") or [] if isinstance(v, dict)]
    _dupes([k for k in vkeys if isinstance(k, str)], "meta.venues", errors)
    variants = {v.get("key") for v in ((meta.get("topic") or {}).get("variants") or [])
                if isinstance(v, dict)}
    _dupes([v.get("key") for v in ((meta.get("topic") or {}).get("variants") or [])
            if isinstance(v, dict) and isinstance(v.get("key"), str)], "meta.topic.variants",
           errors)
    if variants:
        for p in P:
            j = p.get("judgment") if isinstance(p.get("judgment"), dict) else {}
            bad = [v for v in j.get("variants") or [] if v not in variants]
            if bad:
                errors.append(f"papers.json {p['id']}.judgment.variants: unknown {bad[:3]}")


def _load(path: Path, errors: list[str]) -> Optional[Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        errors.append(f"{path.name}: missing")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        errors.append(f"{path.name}: unreadable JSON ({e})")
    return None


def validate_data(files: dict[str, Any], *, extra_roots: Iterable[str] = ()) -> list[str]:
    """Validate already-loaded contract files ``{'meta.json': ..., ...}``."""
    errors: list[str] = []
    specs = {"meta.json": META, "papers.json": lst(PAPER), "works.json": lst(WORK),
             "edges.json": lst(EDGE), "datasets.json": lst(DATASET),
             "screening.json": lst(SCREEN_ROW)}
    if "graph.json" in files and files["graph.json"] is not None:
        specs["graph.json"] = GRAPH
    for name, spec in specs.items():
        if files.get(name) is None:
            continue
        check(files[name], spec, name.removesuffix(".json"), errors)
        errors += local_path_errors(name.removesuffix(".json"), files[name], extra_roots)
    if all(files.get(n) is not None for n in FILES):
        _semantic(files["meta.json"], files["papers.json"], files["works.json"],
                  files["edges.json"], files["datasets.json"], files["screening.json"], errors)
    return errors


def validate_dashboard_dir(path) -> list[str]:
    """Validate the contract files in ``path``. Returns error strings ([] = valid)."""
    d = Path(path)
    errors: list[str] = []
    if not d.is_dir():
        return [f"{d}: not a directory"]
    files = {n: _load(d / n, errors) for n in FILES}
    if (d / "graph.json").is_file():
        files["graph.json"] = _load(d / "graph.json", errors)
    roots: list[str] = []
    try:
        from ..config import CFG
        roots = [str(CFG.storage_root), str(CFG.pdf_dir)]
    except Exception:  # noqa: BLE001 - config is optional for validation
        pass
    return errors + validate_data(files, extra_roots=roots)
