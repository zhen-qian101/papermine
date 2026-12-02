"""DB → dashboard JSON (SPEC §5): meta, papers, works, edges, datasets, screening.

``export(topic, out_dir)`` writes the six contract files (``graph.json`` is built
by ``dashboard/scripts/layout.mjs``). Output is compact UTF-8 JSON with
deterministic ordering, and ``meta.generated_at`` is the newest timestamp in the
exported data (so re-exporting unchanged data yields identical bytes). Local
file paths (``pdf_path``) and corpus ``ext`` are never exported.

Rules implemented here:

* papers = every paper whose FINAL judgment score ≥ 1, sorted by score desc,
  pub_date desc, id; ``judgment`` = final (curated over glm), ``llm_judgment`` =
  best automatic (glm) judgment;
* datasets / methods / frameworks = normalised union of the summary and the
  final judgment; names are canonicalised by casefold + punctuation strip
  (``+`` kept as "plus", trailing "dataset"/"benchmark"/… dropped) plus an
  alias map from the topic's ``DATASETS`` / ``METHODS`` lists — so
  "SciFact Open" = "SciFact-Open" but "SciFact-Open" ≠ "SciFact";
* core works = :func:`papermine.pipeline.cite.core_works` (in-degree ≥ 3 among
  score ≥ 2 papers, or ≥ 2 when flagged key by the LLM; cap 200); a work that
  is itself a KB paper sets ``in_kb`` and edges point at the paper id;
* funnel stages and venue stats come from DB counts, models from ``CFG``, the
  judge name from the curated judgments;
* ``pdf_key`` = the paper's object key in the private R2 bucket when
  ``pm pdfs push`` uploaded it (the dashboard opens it at ``/pdf/<key>``, behind
  Cloudflare Access), else null.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from ..config import CFG
from ..llm import prompts_v2
from ..sources.venues._text import norm_title
from ..store import db
from . import cite, contract, r2

FILES = contract.FILES
_ROLE_RANK = {"new": 3, "curated": 2, "existing": 1, "unknown": 0}
_SUFFIX_WORDS = {"dataset", "datasets", "benchmark", "benchmarks", "corpus", "corpora"}
_ISO_TS = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})")


# ----------------------------------------------------------------- topic
def load_topic(key: str):
    """The topic module (``papermine.topics.get_topic``)."""
    try:
        from ..topics import get_topic
    except ImportError as e:  # pragma: no cover - C1's package missing
        raise RuntimeError("papermine.topics is not available") from e
    return get_topic(key)


def _variants(mod) -> list[dict]:
    out = []
    for v in getattr(mod, "VARIANT_META", None) or []:
        try:
            ring = min(3, max(1, int(v.get("ring", 3))))
        except (TypeError, ValueError):
            ring = 3
        out.append({"key": str(v.get("key", "")), "label": str(v.get("label", "")),
                    "ring": ring, "definition": str(v.get("definition", "") or ""),
                    "inclusion": str(v.get("inclusion", "") or "")})
    return out


# ----------------------------------------------------------------- normalisation
def name_key(name: str) -> str:
    """Canonical comparison key for dataset / method names.

    casefold, ``+`` → "plus", punctuation and spaces removed, a leading "the"
    and trailing "dataset"/"benchmark"/"corpus" words dropped:
    'SciFact Open' == 'SciFact-Open' != 'SciFact'; 'QuanTemp++' != 'QuanTemp'.
    """
    s = (name or "").casefold().replace("+", " plus ")
    words = re.findall(r"[^\W_]+", s)
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    while len(words) > 1 and words[-1] in _SUFFIX_WORDS:
        words = words[:-1]
    return "".join(words)


class Canon:
    """Maps raw names to canonical display names (topic aliases first, then the
    most frequent raw spelling, ties alphabetical)."""

    def __init__(self, known: Iterable[str]):
        self.alias: dict[str, str] = {}
        for n in known or ():
            k = name_key(n)
            if k and k not in self.alias:
                self.alias[k] = n
        self.seen: dict[str, Counter] = defaultdict(Counter)

    def observe(self, raw: str) -> None:
        raw = _clean_name(raw)
        k = name_key(raw)
        if k:
            self.seen[k][raw] += 1

    def name(self, raw: str) -> Optional[str]:
        k = name_key(_clean_name(raw))
        if not k:
            return None
        if k in self.alias:
            return self.alias[k]
        c = self.seen.get(k)
        if not c:
            return _clean_name(raw)
        return sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]

    def key_of(self, raw: str) -> str:
        return name_key(_clean_name(raw))


def _clean_name(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip(" .;,")


# ----------------------------------------------------------------- small helpers
def iso_ts(ts: Optional[str]) -> Optional[str]:
    """'YYYY-MM-DD HH:MM:SS' (UTC) → 'YYYY-MM-DDTHH:MM:SSZ'."""
    if not ts:
        return None
    m = _ISO_TS.match(str(ts))
    return f"{m.group(1)}T{m.group(2)}Z" if m else str(ts)


def _http(u: Optional[str]) -> Optional[str]:
    return u if isinstance(u, str) and u.lower().startswith(("http://", "https://")) else None


def _norm_doi(d: Optional[str]) -> Optional[str]:
    if not d:
        return None
    s = str(d).strip()
    for pre in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        if s.lower().startswith(pre):
            s = s[len(pre):]
    return s or None


def _opt_str(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _opt_int(v: Any) -> Optional[int]:
    try:
        return None if v is None or v == "" else int(v)
    except (TypeError, ValueError):
        return None


def _paper_url(rec: dict) -> Optional[str]:
    if _http(rec.get("landing_url")):
        return rec["landing_url"]
    doi = _norm_doi(rec.get("doi"))
    if doi:
        return f"https://doi.org/{doi}"
    if rec.get("openreview_id"):
        return f"https://openreview.net/forum?id={rec['openreview_id']}"
    if rec.get("arxiv_id"):
        return f"https://arxiv.org/abs/{rec['arxiv_id']}"
    return None


def _judgment(j: Optional[dict], known_variants: Optional[set] = None) -> Optional[dict]:
    """Contract Judgment; variants outside the topic's VARIANT_META are dropped."""
    if not j:
        return None
    variants = list(dict.fromkeys(str(v) for v in j.get("variants") or []))
    if known_variants:
        variants = [v for v in variants if v in known_variants]
    return {"judge": str(j["judge"]), "pass": j["pass"] if j["pass"] in contract.PASSES else "abstract",
            "score": int(j["score"]), "variants": variants,
            "d": _opt_int(j.get("d")), "m": _opt_int(j.get("m")), "f": _opt_int(j.get("f")),
            "evidence_modality": _opt_str(j.get("evidence_modality")),
            "domain": _opt_str(j.get("domain")), "rationale": str(j.get("rationale") or ""),
            "judged_at": iso_ts(j.get("judged_at")) or ""}


def _auto_rank(j: dict) -> tuple:
    return (j["pass"] == "fulltext", j.get("judged_at") or "", j["judge"])


def _year(rec: dict, venue_year: dict[str, int]) -> int:
    y = _opt_int(rec.get("year"))
    if y:
        return y
    if rec.get("venue_key") in venue_year:
        return venue_year[rec["venue_key"]]
    m = re.match(r"(\d{4})", rec.get("pub_date") or "") or \
        re.search(r"(?:^|-)((?:19|20)\d\d)$", rec.get("venue_key") or "")
    return int(m.group(1)) if m else 0


def _registry() -> dict:
    try:
        from ..sources.venues.registry import BY_KEY
        return BY_KEY
    except Exception:  # noqa: BLE001
        return {}


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


# ----------------------------------------------------------------- builders
class _State:
    """Everything loaded from the DB once."""

    def __init__(self, conn, topic: str, mod):
        self.conn, self.topic, self.mod = conn, topic, mod
        self.finals = db.final_scores(conn, topic)
        self.by_pid: dict[str, list[dict]] = defaultdict(list)
        for j in db.get_judgments(conn, topic):
            self.by_pid[j["paper_id"]].append(j)
        self.auto: dict[str, dict] = {}
        for pid, js in self.by_pid.items():
            autos = [j for j in js if db.is_auto_judge(j["judge"])]
            if autos:
                self.auto[pid] = max(autos, key=_auto_rank)
        self.hits = {h["paper_id"]: h for h in db.get_topic_hits(conn, topic)}
        self.kb = sorted(p for p, j in self.finals.items() if int(j["score"]) >= 1)
        self.kb_set = set(self.kb)
        self.score = {p: int(j["score"]) for p, j in self.finals.items()}
        cand = {p for p, h in self.hits.items() if int(h.get("provisional") or 0) >= 1}
        cand |= set(self.finals) | set(self.auto)
        self.corpus: dict[str, dict] = {}
        for pid in sorted(cand):
            rec = db.get_corpus(conn, pid)
            if rec is not None:
                self.corpus[pid] = rec
        self.kb = [p for p in self.kb if p in self.corpus]
        self.kb_set = set(self.kb)
        self.core_set = {p for p in self.kb if self.score[p] >= cite.CORE_MIN_SCORE}
        self.summaries = {p: s for p in self.kb if (s := db.get_summary_v2(conn, p))}
        self.refs = {p: db.refs_of(conn, p) for p in self.kb}
        self.works = {r["key"]: dict(r) for r in conn.execute("SELECT * FROM works ORDER BY key")}
        self.km = cite.KeyMap(conn)
        self.key_to_pid = {k: p for k, p in self.km.pid_of.items() if p in self.kb_set}
        self.core = cite.core_works(conn, self.core_set)
        self.core_keys = {w["key"] for w in self.core}
        reg = _registry()
        self.registry = reg
        self.venue_year = {k: v.year for k, v in reg.items()}
        self.ds = Canon(list(getattr(mod, "DATASETS", []) or []) +
                        sorted(getattr(mod, "CORE_DATASETS", set()) or []))
        self.me = Canon(list(getattr(mod, "METHODS", []) or []) +
                        sorted(getattr(mod, "CORE_METHODS", set()) or []))
        self.core_ds = {name_key(n) for n in getattr(mod, "CORE_DATASETS", set()) or []}
        self.variant_keys = {v["key"] for v in _variants(mod)}
        self.summ_data = {p: self._coerced(s) for p, s in self.summaries.items()}
        for p in self.kb:
            for d in (self.summ_data.get(p) or {}).get("datasets", []):
                self.ds.observe(d["name"])
            for n in self.finals[p].get("datasets") or []:
                self.ds.observe(n)
            for n in self.finals[p].get("methods") or []:
                self.me.observe(n)

    @staticmethod
    def _coerced(s: dict) -> dict:
        data, _, _ = prompts_v2.coerce_summary(s.get("data") or {})
        return data


def _summary(st: _State, pid: str) -> Optional[dict]:
    s = st.summaries.get(pid)
    if not s:
        return None
    data = st.summ_data[pid]
    links: dict[str, str] = {}
    for r in st.refs.get(pid, []):
        note = r.get("note") or ""
        if r.get("is_key") and note.startswith("key_ref:"):
            links.setdefault(note[len("key_ref:"):], r["dst"])
    krefs = []
    for kr in data["key_references"]:
        dst = links.get(norm_title(kr["title"]))
        key = st.km.canon(dst) if dst else None
        pid2 = st.key_to_pid.get(dst) if dst else None
        if pid2 == pid:
            pid2 = key = None
        krefs.append({**kr, "work_key": key if key in st.core_keys else None,
                      "paper_id": pid2})
    level = s["level"] if s["level"] in contract.LEVELS else "abstract"
    out = {"model": str(s["model"]), "level": level, "created_at": iso_ts(s["created_at"]) or ""}
    for k in prompts_v2.SUMMARY_KEYS:
        out[k] = krefs if k == "key_references" else data[k]
    return out


def _paper_lists(st: _State, pid: str) -> tuple[list[dict], list[str], list[str]]:
    """(datasets, methods, frameworks) — normalised union of summary + final judgment."""
    data = st.summ_data.get(pid) or {}
    fj = st.finals[pid]
    ds: dict[str, dict] = {}
    for d in data.get("datasets", []):
        name = st.ds.name(d["name"])
        if not name:
            continue
        k = name_key(name)
        cur = ds.get(k)
        if cur is None or _ROLE_RANK[d["role"]] > _ROLE_RANK[cur["role"]]:
            ds[k] = {"name": name, "role": d["role"]} if cur is None else {**cur, "role": d["role"]}
    for n in fj.get("datasets") or []:
        name = st.ds.name(n)
        if name and name_key(name) not in ds:
            ds[name_key(name)] = {"name": name, "role": "unknown"}
    methods: dict[str, str] = {}
    for n in fj.get("methods") or []:
        name = st.me.name(n)
        if name:
            methods.setdefault(name_key(name), name)
    frameworks: dict[str, str] = {}
    for n in list(data.get("frameworks", [])) + list(fj.get("frameworks") or []):
        c = _clean_name(n)
        k = name_key(c)
        if not k:
            continue
        if k in st.me.alias:                    # a known topic method named as a framework
            methods.setdefault(k, st.me.alias[k])
        frameworks.setdefault(k, c)
    return list(ds.values()), list(methods.values()), list(frameworks.values())


def _citations(st: _State) -> tuple[dict, dict, dict, list[dict]]:
    cites: dict[str, set] = defaultdict(set)
    cited_by: dict[str, set] = defaultdict(set)
    core_refs: dict[str, set] = defaultdict(set)
    edges: dict[tuple, dict] = {}
    for src in st.kb:
        for r in st.refs.get(src, []):
            dst = r["dst"]
            tgt = st.km.pid_of.get(dst)
            if tgt == src:                                 # self-citation (own identity)
                continue
            key = st.km.canon(dst)
            if tgt in st.kb_set:
                cites[src].add(tgt)
                cited_by[tgt].add(src)
                t = tgt
            elif key in st.core_keys:
                t = key
            else:
                continue
            if key in st.core_keys:
                core_refs[src].add(key)
            e = edges.get((src, t))
            if e is None:
                edges[(src, t)] = {"s": src, "t": t, "kind": "cites", "intent": r.get("intent"),
                                   "stance": r.get("stance"), "key": bool(r.get("is_key"))}
            else:
                e["key"] = e["key"] or bool(r.get("is_key"))
                e["intent"] = e["intent"] or r.get("intent")
                e["stance"] = e["stance"] or r.get("stance")
    return cites, cited_by, core_refs, [edges[k] for k in sorted(edges)]


def build_papers(st: _State, cites, cited_by, core_refs) -> list[dict]:
    out = []
    in_r2 = r2.uploaded_keys()  # PDFs in the private bucket (served at /pdf/<key> behind Access)
    for pid in st.kb:
        rec = st.corpus[pid]
        h = st.hits.get(pid) or {}
        ds, methods, frameworks = _paper_lists(st, pid)
        pw = db.get_paper_work(st.conn, pid) or {}
        first = min((j.get("judged_at") or "" for j in st.by_pid.get(pid, [])), default="")
        tier = rec.get("tier") if rec.get("tier") in contract.TIERS else "other"
        out.append({
            "id": pid, "title": rec["title"], "authors": [str(a) for a in rec.get("authors") or []],
            "venue_key": rec["venue_key"], "venue": rec["venue_name"],
            "year": _year(rec, st.venue_year), "track": _opt_str(rec.get("track")), "tier": tier,
            "pub_date": _opt_str(rec.get("pub_date")), "url": _paper_url(rec),
            "pdf_url": _http(rec.get("pdf_url")),
            "pdf_key": (k if (k := r2.pdf_key(pid)) in in_r2 else None),
            "doi": _norm_doi(rec.get("doi")),
            "arxiv": _opt_str(rec.get("arxiv_id")), "openreview": _opt_str(rec.get("openreview_id")),
            "abstract": _opt_str(rec.get("abstract")),
            "judgment": _judgment(st.finals[pid], st.variant_keys),
            "llm_judgment": _judgment(st.auto.get(pid), st.variant_keys),
            "screen": {"provisional": int(h.get("provisional") or 0),
                       "variant_hits": [str(x) for x in h.get("variant_hits") or []],
                       "name_hits": [str(x) for x in h.get("name_hits") or []]},
            "summary": _summary(st, pid),
            "datasets": ds, "methods": methods, "frameworks": frameworks,
            "cites": sorted(cites.get(pid, ())), "cited_by": sorted(cited_by.get(pid, ())),
            "core_refs": sorted(core_refs.get(pid, ())),
            "ref_count": _opt_int(pw.get("ref_count")),
            "added_at": (first[:10] if first else ""),
        })
    out.sort(key=lambda p: p["id"])
    out.sort(key=lambda p: p["pub_date"] or "", reverse=True)
    out.sort(key=lambda p: p["judgment"]["score"], reverse=True)
    return out


def build_works(st: _State) -> list[dict]:
    out = []
    for c in st.core:
        w = st.works.get(c["key"]) or {}
        in_kb = st.key_to_pid.get(c["key"])
        in_kb = in_kb if in_kb in st.kb_set else None
        title = _opt_str(w.get("title")) or (st.corpus[in_kb]["title"] if in_kb else None) or c["key"]
        doi = _norm_doi(w.get("doi"))
        url = _http(w.get("url")) or (f"https://doi.org/{doi}" if doi else None) or \
            (f"https://openalex.org/{c['key']}" if re.match(r"^W\d+$", c["key"]) else None)
        out.append({"key": c["key"], "title": title, "year": _opt_int(w.get("year")),
                    "venue": _opt_str(w.get("venue")), "doi": doi,
                    "arxiv": _opt_str(w.get("arxiv_id")), "url": url,
                    "cited_by_global": _opt_int(w.get("cited_by")),
                    "kb_in_degree": c["kb_in_degree"], "citing": c["citing"],
                    "key_mentions": c["key_mentions"], "in_kb": in_kb})
    return out


def build_datasets(st: _State, papers: list[dict]) -> list[dict]:
    year = {p["id"]: p["year"] for p in papers}
    entries: dict[str, dict] = {}
    raw_names: dict[str, set] = defaultdict(set)
    attrs: dict[str, dict[str, Counter]] = defaultdict(lambda: {"domain": Counter(),
                                                                "modality": Counter()})
    for p in papers:
        pid = p["id"]
        for d in p["datasets"]:
            k = name_key(d["name"])
            e = entries.setdefault(k, {"name": d["name"], "new_in": set(), "existing_in": set(),
                                       "curated_in": set(), "unknown_in": set()})
            e[f"{d['role']}_in"].add(pid)
        for d in (st.summ_data.get(pid) or {}).get("datasets", []):
            k = name_key(st.ds.name(d["name"]) or "")
            raw_names[k].add(_clean_name(d["name"]))
            for a in ("domain", "modality"):
                if d.get(a):
                    attrs[k][a][d[a]] += 1
        for n in st.finals[pid].get("datasets") or []:
            k = name_key(st.ds.name(n) or "")
            raw_names[k].add(_clean_name(n))
    out = []
    for k, e in entries.items():
        def top(c: Counter) -> Optional[str]:
            return sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if c else None
        users = e["new_in"] | e["existing_in"] | e["curated_in"] | e["unknown_in"]
        yrs = [year[p] for p in (e["new_in"] or users) if year.get(p)]
        out.append({"name": e["name"],
                    "aliases": sorted(n for n in raw_names.get(k, ()) if n and n != e["name"]),
                    "new_in": sorted(e["new_in"]), "existing_in": sorted(e["existing_in"]),
                    "curated_in": sorted(e["curated_in"]), "unknown_in": sorted(e["unknown_in"]),
                    "domain": top(attrs[k]["domain"]), "modality": top(attrs[k]["modality"]),
                    "first_year": min(yrs) if yrs else None, "core": k in st.core_ds,
                    "_n": len(e["new_in"]) + len(e["existing_in"]) + len(e["curated_in"])
                    + len(e["unknown_in"])})
    out.sort(key=lambda d: (-d["_n"], d["name"].casefold(), d["name"]))
    for d in out:
        del d["_n"]
    return out


def build_screening(st: _State) -> list[dict]:
    rows = []
    for pid, rec in st.corpus.items():
        h = st.hits.get(pid) or {}
        fj = st.finals.get(pid)
        aj = st.auto.get(pid)
        rows.append({"id": pid, "title": rec["title"], "venue_key": rec["venue_key"],
                     "year": _year(rec, st.venue_year),
                     "provisional": int(h.get("provisional") or 0),
                     "variant_hits": [str(x) for x in h.get("variant_hits") or []],
                     "llm_score": int(aj["score"]) if aj else None,
                     "score": int(fj["score"]) if fj else None,
                     "judge": str(fj["judge"]) if fj else None,
                     "rationale": _opt_str(fj.get("rationale")) if fj else None})
    rows.sort(key=lambda r: (-(r["score"] if r["score"] is not None else -1),
                             -r["provisional"], r["id"]))
    return rows


def _venue_stats(st: _State, screening: list[dict]) -> list[dict]:
    counts = db.corpus_counts(st.conn)
    cand = Counter(r["venue_key"] for r in screening)
    rel, tan = Counter(), Counter()
    for p in st.kb:
        vk = st.corpus[p]["venue_key"]
        if st.score[p] >= 2:
            rel[vk] += 1
        elif st.score[p] == 1:
            tan[vk] += 1
    out = []
    for vk, c in counts.items():
        spec = st.registry.get(vk)
        if spec is not None:
            label, year, family, kind = spec.label, spec.year, spec.family, spec.kind
        else:
            row = st.conn.execute(
                "SELECT venue_name, year FROM corpus WHERE venue_key = ? "
                "GROUP BY venue_name, year ORDER BY COUNT(*) DESC, venue_name LIMIT 1",
                (vk,)).fetchone()
            label = row["venue_name"] if row else vk
            year = _opt_int(row["year"]) if row else None
            if not year:
                m = re.search(r"(\d{4})", vk)
                year = int(m.group(1)) if m else 0
            family, kind = "nlp", "conference"
        out.append({"key": vk, "label": label, "year": int(year),
                    "family": family if family in contract.FAMILIES else "nlp",
                    "kind": kind if kind in contract.KINDS else "conference",
                    "papers": int(c["papers"]), "with_abstract": int(c["with_abstract"] or 0),
                    "candidates": cand.get(vk, 0), "relevant": rel.get(vk, 0),
                    "tangential": tan.get(vk, 0)})
    out.sort(key=lambda v: (v["family"], v["key"]))
    return out


def _judge_name(st: _State) -> str:
    curated = Counter(j["judge"] for js in st.by_pid.values() for j in js
                      if not db.is_auto_judge(j["judge"]))
    pool = curated or Counter(j["judge"] for js in st.by_pid.values() for j in js)
    return sorted(pool.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if pool else ""


def _generated_at(st: _State) -> str:
    q = [("SELECT max(judged_at) FROM judgments WHERE topic = ?", (st.topic,)),
         ("SELECT max(screened_at) FROM topic_hits WHERE topic = ?", (st.topic,)),
         ("SELECT max(triaged_at) FROM triage WHERE topic = ?", (st.topic,)),
         ("SELECT max(created_at) FROM summaries", ()),
         ("SELECT max(fetched_at) FROM works", ()),
         ("SELECT max(coalesce(updated_at, ingested_at)) FROM corpus", ())]
    stamps = [r[0] for sql, a in q if (r := st.conn.execute(sql, a).fetchone()) and r[0]]
    if not stamps:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return iso_ts(max(str(s) for s in stamps)) or ""


def build_meta(st: _State, papers, works, edges, screening) -> dict:
    corpus_n = st.conn.execute("SELECT COUNT(*) FROM corpus").fetchone()[0]
    venues_n = st.conn.execute("SELECT COUNT(DISTINCT venue_key) FROM corpus").fetchone()[0]
    sc = Counter(p["judgment"]["score"] for p in papers)
    judged = len(st.finals)
    curated = sum(1 for js in st.by_pid.values() if any(not db.is_auto_judge(j["judge"]) for j in js))
    rel = sorted(st.core_set)
    pdf_n = sum(1 for p in rel if st.corpus[p].get("pdf_path"))
    summ_rel = [p for p in rel if p in st.summaries]
    full = sum(1 for p in summ_rel if st.summaries[p]["level"] == "fulltext")
    resolved = sum(1 for p in rel if (pw := db.get_paper_work(st.conn, p))
                   and (pw.get("openalex_id") or pw.get("s2_id")))
    judge = _judge_name(st)
    tri = db.triage_counts(st.conn, st.topic)
    triage_scope = ("every paper" if tri["total"] >= corpus_n
                    else f"{tri['total']:,} of {corpus_n:,} papers so far")
    counts = {"corpus": corpus_n, "venues": venues_n, "candidates": len(screening),
              "llm_screened": len(st.auto), "judged": judged, "score3": sc.get(3, 0),
              "score2": sc.get(2, 0), "score1": sc.get(1, 0),
              "summarized": sum(1 for p in st.kb if p in st.summaries),
              "core_works": len(works), "edges": len(edges)}
    funnel = [
        {"stage": "Corpus", "count": corpus_n, "note": f"{venues_n} venue editions"},
        {"stage": "Semantic triage", "count": tri["total"],
         "note": f"{CFG.models.screen} read the title + abstract of {triage_scope}; "
                 f"{tri['total'] - tri['by_score'][0]:,} flagged as possibly relevant"},
        {"stage": "Candidates", "count": len(screening),
         "note": "flagged by the semantic triage, plus keyword hits kept as a recall "
                 "cross-check and any judged paper"},
        {"stage": "LLM pre-screened", "count": len(st.auto),
         "note": f"{CFG.models.screen} relevance opinion (triage or detailed pre-screen)"},
        {"stage": "Judged", "count": judged,
         "note": f"final relevance judgment; {curated} by {judge or 'a curated judge'}"
                 if curated else "final relevance judgment (LLM pre-screen only so far)"},
        {"stage": "Relevant (score >= 2)", "count": len(rel)},
        {"stage": "PDF available", "count": pdf_n, "note": "relevant papers"},
        {"stage": "Summarized", "count": len(summ_rel),
         "note": f"relevant papers; {full} from full text, {len(summ_rel) - full} from abstract"},
        {"stage": "References resolved", "count": resolved,
         "note": f"relevant papers; {len(works)} core works"},
    ]
    return {
        "schema": contract.SCHEMA_VERSION, "generated_at": _generated_at(st),
        "topic": {"key": str(getattr(st.mod, "KEY", st.topic) or st.topic),
                  "label": str(getattr(st.mod, "LABEL", st.topic) or st.topic),
                  "description": str(getattr(st.mod, "DESCRIPTION", "") or ""),
                  "rubric": str(getattr(st.mod, "RUBRIC", "") or ""),
                  "variants": _variants(st.mod)},
        "models": {"summarizer": CFG.models.summarize, "screener": CFG.models.screen,
                   "judge": judge},
        "counts": counts, "funnel": funnel, "venues": _venue_stats(st, screening),
    }


def build(conn, topic: str, mod=None) -> dict[str, Any]:
    """All contract files as Python objects: ``{'meta.json': ..., ...}``."""
    st = _State(conn, topic, mod if mod is not None else load_topic(topic))
    cites, cited_by, core_refs, edges = _citations(st)
    papers = build_papers(st, cites, cited_by, core_refs)
    works = build_works(st)
    screening = build_screening(st)
    return {"meta.json": build_meta(st, papers, works, edges, screening),
            "papers.json": papers, "works.json": works, "edges.json": edges,
            "datasets.json": build_datasets(st, papers), "screening.json": screening}


def export(topic: str, out_dir, *, check: bool = True) -> dict:
    """Write the SPEC §5 files for ``topic`` into ``out_dir`` (except graph.json).

    Returns ``{'papers', 'works', 'edges', 'datasets', 'screening', 'errors'}``
    where ``errors`` is the contract validation result (``[]`` = valid; not run
    when ``check=False``).
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    conn = db.connect()
    try:
        files = build(conn, topic)
    finally:
        conn.close()
    for name in FILES:
        _write_json(out / name, files[name])
    errors = contract.validate_dashboard_dir(out) if check else []
    return {"papers": len(files["papers.json"]), "works": len(files["works.json"]),
            "edges": len(files["edges.json"]), "datasets": len(files["datasets.json"]),
            "screening": len(files["screening.json"]), "errors": errors}
