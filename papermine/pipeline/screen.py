"""Topic screening over the corpus (SPEC §4).

``screen(topic)`` runs, in order:

1. **FTS recall**: every variant query (``topic.fts_query``) and every
   dataset/method name term (``topic.name_term`` — ordinary-word names such as
   FEVER or SAFE only count with a claim/fact context) over ``corpus_fts``
   → ``variant_hits`` / ``name_hits`` per paper → ``topic.provisional_score``
   → ``topic_hits`` (papers that no longer match are dropped).
2. **Abstract channel** (``abstracts=True``):
   (a) for venues whose bulk metadata has no abstracts (registry
   ``has_abstracts=False``), anonymous OpenReview searches over
   ``topic.OPENREVIEW_TERMS`` × the venue's OpenReview groups fill abstracts of
   matching corpus rows (by forum id, else normalised title);
   (b) title-only FTS hits get ``venues.fetch_abstract(rec)`` (at most
   ``abstract_cap`` per run; papers already tried are skipped).
   FTS recall is then re-run so the new abstracts count.
3. **glm pre-screen** (``llm=True``): candidates with provisional ≥
   ``llm_min_provisional`` not yet judged by ``CFG.models.screen`` are sent in
   batches of 10 to :func:`papermine.llm.screening.screen_batch`; judgments are
   stored with ``judge=CFG.models.screen, pass='abstract'`` and committed per
   batch (resumable).

No write transaction is held across a network or LLM call.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from types import ModuleType
from typing import Callable, Iterable, Optional, Union

from .. import topics
from ..config import CFG
from ..llm import ollama, screening
from ..sources import venues
from ..sources.venues import openreview_public
from ..sources.venues._text import norm_title
from ..store import db

Log = Optional[Callable[[str], None]]
Hits = dict[str, tuple[set, set]]          # pid -> (variant keys, names)

ABSTRACT_FETCH_CAP = 200
MAX_CONSECUTIVE_LLM_FAILURES = 3


def _noop(_msg: str) -> None:
    pass


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _has_abstract(rec: Optional[dict]) -> bool:
    return bool(rec and (rec.get("abstract") or "").strip())


# =========================================================================== 1. FTS recall
def _fts_ids(conn, query: str, terms: list[str], venue_keys, log) -> list[str]:
    """Run one OR-query; if FTS5 rejects it, fall back to the terms one by one
    (logging and skipping the bad ones) so one typo never sinks a variant."""
    try:
        return db.fts_corpus_ids(conn, query, venue_keys=venue_keys)
    except sqlite3.OperationalError:
        pass
    out: list[str] = []
    for t in terms:
        try:
            out += db.fts_corpus_ids(conn, t, venue_keys=venue_keys)
        except sqlite3.OperationalError as e:
            log(f"  bad FTS term skipped: {t!r} ({e})")
    return list(dict.fromkeys(out))


def _texts(conn, ids: list[str]) -> dict[str, str]:
    """id -> 'title\\nabstract' (raw text, for case-sensitive confirmation)."""
    out: dict[str, str] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for pid, title, abstract in conn.execute(
                f"SELECT id, title, abstract FROM corpus WHERE id IN ({','.join('?' * len(chunk))})",
                chunk):
            out[pid] = f"{title or ''}\n{abstract or ''}"
    return out


def _confirmed(conn, topic_mod: ModuleType, name: str, ids: list[str]) -> list[str]:
    """Keep the ids whose raw text confirms ``name`` (topic ``confirm_name`` hook;
    FTS5 is case-insensitive, so names that are ordinary words over-match)."""
    confirm = getattr(topic_mod, "confirm_name", None)
    if confirm is None or not ids:
        return ids
    texts = _texts(conn, ids)
    return [pid for pid in ids if confirm(name, texts.get(pid, ""))]


def _variant_ids(conn, topic_mod: ModuleType, v: str, venue_keys, log) -> list[str]:
    terms = list(topic_mod.VARIANTS[v])
    gated = dict(getattr(topic_mod, "CONFIRM_TERMS", None) or {})
    if not gated or not any(t in gated for t in terms):
        return _fts_ids(conn, topic_mod.fts_query(v), terms, venue_keys, log)
    plain = [t for t in terms if t not in gated]
    ids = _fts_ids(conn, " OR ".join(f"({t})" for t in plain), plain, venue_keys, log) \
        if plain else []
    seen = set(ids)
    for t in terms:
        if t in gated:
            extra = _confirmed(conn, topic_mod, gated[t], _fts_ids(conn, t, [t], venue_keys, log))
            ids += [pid for pid in extra if pid not in seen]
            seen.update(extra)
    return ids


def recall(conn, topic_mod: ModuleType, *, venue_keys: Optional[list[str]] = None,
           log: Log = None) -> tuple[Hits, dict[str, int]]:
    """FTS recall. Returns ``(hits, per_variant_counts)`` where ``hits`` maps
    paper id -> (set of variant keys, set of dataset/method names).

    Optional topic hooks: ``confirm_name(name, text)`` re-checks FTS hits of a
    name against the raw title + abstract (e.g. case-sensitively), and
    ``CONFIRM_TERMS`` (variant term -> name) applies the same check to
    individual variant terms."""
    log = log or _noop
    hits: Hits = {}
    per_variant: dict[str, int] = {}
    for v in topic_mod.VARIANTS:
        ids = _variant_ids(conn, topic_mod, v, venue_keys, log)
        per_variant[v] = len(ids)
        for pid in ids:
            hits.setdefault(pid, (set(), set()))[0].add(v)
    names = list(dict.fromkeys(list(topic_mod.DATASETS) + list(topic_mod.METHODS)))
    for name in names:
        q = topic_mod.name_term(name)
        for pid in _confirmed(conn, topic_mod, name, _fts_ids(conn, q, [q], venue_keys, log)):
            hits.setdefault(pid, (set(), set()))[1].add(name)
    return hits, per_variant


def _scope_hit_ids(conn, topic: str, venue_keys: Optional[list[str]]) -> set[str]:
    """Existing topic_hits ids inside the venue scope (plus orphans when unscoped)."""
    sql = ("SELECT t.paper_id FROM topic_hits t LEFT JOIN corpus c ON c.id = t.paper_id "
           "WHERE t.topic = ?")
    args: list = [topic]
    if venue_keys:
        sql += f" AND c.venue_key IN ({','.join('?' * len(venue_keys))})"
        args += venue_keys
    return {r[0] for r in conn.execute(sql, args)}


def write_hits(conn, topic_mod: ModuleType, hits: Hits, *,
               venue_keys: Optional[list[str]] = None) -> dict:
    """Store hits + provisional scores; drop stale rows in scope. Commits."""
    key = topic_mod.KEY
    order = {v: i for i, v in enumerate(topic_mod.VARIANTS)}
    enriched = {r[0] for r in conn.execute(
        "SELECT id FROM corpus WHERE json_extract(ext, '$.abstract_source') IS NOT NULL")}
    before = _scope_hit_ids(conn, key, venue_keys)
    by_prov = {"3": 0, "2": 0, "1": 0, "0": 0}
    for pid in sorted(hits):
        vh, nh = hits[pid]
        prov = int(topic_mod.provisional_score(vh, nh))
        by_prov[str(prov)] = by_prov.get(str(prov), 0) + 1
        db.set_topic_hit(conn, key, pid, variant_hits=sorted(vh, key=lambda v: order.get(v, 99)),
                         name_hits=sorted(nh, key=str.lower), provisional=prov,
                         channel="abstract" if pid in enriched else "fts")
    stale = sorted(before - set(hits))
    for pid in stale:
        conn.execute("DELETE FROM topic_hits WHERE topic = ? AND paper_id = ?", (key, pid))
    conn.commit()
    return {"candidates": len(hits), "new": len(set(hits) - before), "dropped": len(stale),
            "by_provisional": by_prov}


# =========================================================================== 2. abstracts
def _no_abstract_specs(conn, venue_keys: Optional[list[str]]) -> list:
    present = set(db.corpus_counts(conn))
    specs = []
    for k in (venue_keys or sorted(present)):
        try:
            spec = venues.get_venue(k)
        except KeyError:
            continue
        if not spec.has_abstracts and k in present:
            specs.append(spec)
    return specs


def _groups(spec) -> list[str]:
    groups = list(spec.params.get("groups") or [])
    if not groups and spec.openreview_venueid:
        groups = [spec.openreview_venueid]
    return list(dict.fromkeys(groups))


def openreview_enrich(conn, topic_mod: ModuleType, specs: list, *, log: Log = None) -> dict:
    """Fill missing abstracts of title-only venues from OpenReview searches over
    ``topic.OPENREVIEW_TERMS`` (one request per term × OpenReview group; net.py
    keeps it under 20 requests/min and caches results for a day). Commits."""
    log = log or _noop
    st = {"searches": 0, "notes": 0, "filled": 0, "unmatched": 0, "ids": []}
    for spec in specs:
        by_forum: dict[str, dict] = {}
        by_title: dict[str, dict] = {}
        for rec in db.iter_corpus(conn, venue_keys=[spec.key]):
            if rec.get("openreview_id"):
                by_forum[rec["openreview_id"]] = rec
            by_title.setdefault(norm_title(rec["title"]), rec)
            alt = (rec.get("ext") or {}).get("openreview_title")
            if alt:
                by_title.setdefault(norm_title(alt), rec)
        groups = _groups(spec)
        log(f"{spec.key}: OpenReview search, {len(topic_mod.OPENREVIEW_TERMS)} terms x "
            f"{len(groups)} group(s) (<= 20 requests/min) ...")
        filled_before = st["filled"]
        for group in groups:
            for term in topic_mod.OPENREVIEW_TERMS:
                notes = openreview_public.search(term, group)
                st["searches"] += 1
                st["notes"] += len(notes)
                for n in notes:
                    rec = by_forum.get(n.get("forum") or "")
                    if rec is None:
                        rec = by_title.get(norm_title(n.get("title")))
                        if rec is not None and rec.get("openreview_id") \
                                and rec["openreview_id"] != n.get("forum"):
                            rec = None      # same title, different paper
                    if rec is None:
                        st["unmatched"] += 1
                        continue
                    abstract = (n.get("abstract") or "").strip()
                    if _has_abstract(rec) or not abstract:
                        continue
                    upd = {"id": rec["id"], "abstract": abstract,
                           "ext": {"abstract_source": "openreview_search"}}
                    if not rec.get("openreview_id") and n.get("forum"):
                        upd["openreview_id"] = n["forum"]
                    db.upsert_corpus(conn, upd)
                    rec["abstract"] = abstract
                    st["filled"] += 1
                    st["ids"].append(rec["id"])
                conn.commit()
        log(f"{spec.key}: {st['filled'] - filled_before} abstract(s) filled from OpenReview")
    return st


def fetch_missing_abstracts(conn, pids: Iterable[str], *, cap: int = ABSTRACT_FETCH_CAP,
                            retry_tried: bool = False, log: Log = None) -> dict:
    """``venues.fetch_abstract`` for papers (in the given priority order) that
    have no abstract. At most ``cap`` fetches; papers already tried without
    success (``ext.abstract_tried``) are skipped unless ``retry_tried``. Commits
    after every paper."""
    log = log or _noop
    st = {"wanted": 0, "fetched": 0, "not_found": 0, "skipped_tried": 0, "capped": 0, "ids": []}
    todo: list[dict] = []
    for pid in dict.fromkeys(pids):
        rec = db.get_corpus(conn, pid)
        if rec is None or _has_abstract(rec):
            continue
        if (rec.get("ext") or {}).get("abstract_tried") and not retry_tried:
            st["skipped_tried"] += 1
            continue
        todo.append(rec)
    st["wanted"] = len(todo)
    if len(todo) > cap:
        st["capped"] = len(todo) - cap
        log(f"abstract fetch capped at {cap} of {len(todo)} title-only papers "
            f"({st['capped']} left for the next run)")
        todo = todo[:cap]
    if todo:
        log(f"fetching abstracts for {len(todo)} title-only paper(s) ...")
    for k, rec in enumerate(todo, 1):
        try:
            abstract = venues.fetch_abstract(rec)
        except Exception as e:  # fetch_abstract should not raise; never let one paper stop the run
            log(f"  {rec['id']}: abstract fetch failed ({type(e).__name__}: {e})")
            abstract = None
        abstract = (abstract or "").strip()
        if abstract:
            db.upsert_corpus(conn, {"id": rec["id"], "abstract": abstract,
                                    "ext": {"abstract_source": "fetch_abstract"}})
            st["fetched"] += 1
            st["ids"].append(rec["id"])
        else:
            db.upsert_corpus(conn, {"id": rec["id"], "ext": {"abstract_tried": _today()}})
            st["not_found"] += 1
        conn.commit()
        if k % 10 == 0 or k == len(todo):
            log(f"  abstracts: {k}/{len(todo)} tried, {st['fetched']} found")
    return st


# =========================================================================== 3. glm pre-screen
def _item(rec: dict) -> dict:
    return {"id": rec["id"], "title": rec["title"], "abstract": rec.get("abstract"),
            "venue": rec.get("venue_name"), "year": rec.get("year")}


def _llm_candidates(conn, key: str, *, venue_keys, min_provisional: int) -> tuple[list[str], int]:
    judge = CFG.models.screen
    done = {r[0] for r in conn.execute(
        "SELECT paper_id FROM judgments WHERE topic = ? AND judge = ? AND pass = 'abstract'",
        (key, judge))}
    in_scope = None
    if venue_keys:
        in_scope = {r[0] for r in conn.execute(
            f"SELECT id FROM corpus WHERE venue_key IN ({','.join('?' * len(venue_keys))})",
            venue_keys)}
    cands, skipped = [], 0
    for h in db.get_topic_hits(conn, key, min_provisional=min_provisional):
        pid = h["paper_id"]
        if in_scope is not None and pid not in in_scope:
            continue
        if pid in done:
            skipped += 1
            continue
        cands.append(pid)
    return cands, skipped


def llm_screen(conn, topic_mod: ModuleType, *, venue_keys: Optional[list[str]] = None,
               min_provisional: int = 1, limit: Optional[int] = None,
               ids: Optional[list[str]] = None, log: Log = None) -> dict:
    """glm pre-screen of candidates (or exactly ``ids``, re-judged). Commits per batch."""
    log = log or _noop
    key, judge = topic_mod.KEY, CFG.models.screen
    st = {"model": judge, "candidates": 0, "already_judged": 0, "screened": 0, "missing": 0,
          "batches": 0, "failed_batches": 0, "scores": {"3": 0, "2": 0, "1": 0, "0": 0}}
    if not CFG.ollama.api_key:
        st["error"] = "no Ollama API key configured"
        log("glm pre-screen skipped: no Ollama API key configured")
        return st
    if ids:
        cands = list(dict.fromkeys(ids))
    else:
        cands, st["already_judged"] = _llm_candidates(conn, key, venue_keys=venue_keys,
                                                      min_provisional=min_provisional)
    if limit is not None and limit >= 0:
        cands = cands[:limit]
    st["candidates"] = len(cands)
    if not cands:
        log("glm pre-screen: nothing to do")
        return st
    log(f"glm pre-screen with {judge}: {len(cands)} paper(s) in batches of {screening.BATCH_SIZE}")
    failures = 0
    for b in range(0, len(cands), screening.BATCH_SIZE):
        recs = [r for r in (db.get_corpus(conn, pid) for pid in cands[b:b + screening.BATCH_SIZE]) if r]
        st["batches"] += 1
        t0 = time.monotonic()
        try:
            results = screening.screen_batch(topic_mod, [_item(r) for r in recs])
        except ollama.OllamaError as e:
            failures += 1
            st["failed_batches"] += 1
            log(f"  batch {st['batches']}: FAILED ({e})")
            if failures >= MAX_CONSECUTIVE_LLM_FAILURES:
                st["error"] = f"aborted after {failures} consecutive failed batches: {e}"
                log(f"glm pre-screen {st['error']}")
                break
            continue
        failures = 0
        for r in results:
            db.upsert_judgment(conn, key, r["id"], judge=judge, pass_="abstract", score=r["score"],
                               variants=r["variants"], d=r["d"], m=r["m"], f=r["f"],
                               datasets=r["datasets"], methods=r["methods"],
                               frameworks=r["frameworks"],
                               evidence_modality=r["evidence_modality"], domain=r["domain"],
                               rationale=r["rationale"])
            st["scores"][str(r["score"])] += 1
        conn.commit()
        st["screened"] += len(results)
        st["missing"] += len(recs) - len(results)
        log(f"  batch {st['batches']}: {len(results)}/{len(recs)} judged "
            f"[{time.monotonic() - t0:.0f}s] - total {st['screened']}/{len(cands)}")
    return st


# =========================================================================== orchestration
def _validate_venues(venue_keys: Optional[Iterable[str]]) -> Optional[list[str]]:
    if not venue_keys:
        return None
    keys = list(dict.fromkeys(venue_keys))
    for k in keys:
        venues.get_venue(k)          # KeyError for unknown keys
    return keys


def _scope_size(conn, venue_keys: Optional[list[str]]) -> int:
    counts = db.corpus_counts(conn)
    return sum(c["papers"] for k, c in counts.items() if not venue_keys or k in venue_keys)


def screen(topic: Union[str, ModuleType], *, venue_keys: Optional[Iterable[str]] = None,
           llm: bool = False, llm_min_provisional: int = 1, limit: Optional[int] = None,
           log: Log = None, ids: Optional[Iterable[str]] = None, abstracts: bool = True,
           abstract_cap: int = ABSTRACT_FETCH_CAP) -> dict:
    """Screen the corpus for ``topic`` (key or module). Returns a stats dict.

    ``venue_keys`` limits the scope; ``limit`` caps the number of papers sent
    to the glm pre-screen in this run; ``ids`` (with ``llm``) screens exactly
    those papers with glm, re-judging them, and skips the corpus-wide stages;
    ``abstracts=False`` disables the (networked) abstract channel.
    Raises KeyError for an unknown topic, venue or paper id.
    """
    mod = topics.resolve(topic)
    log = log or _noop
    vkeys = _validate_venues(venue_keys)
    ids = list(dict.fromkeys(ids)) if ids else None
    t0 = time.monotonic()
    conn = db.connect()
    try:
        if ids:
            missing = [p for p in ids if db.get_corpus(conn, p) is None]
            if missing:
                raise KeyError(f"not in corpus: {', '.join(missing)}")
        run_id = db.start_run(conn, "screen", {
            "topic": mod.KEY, "venues": vkeys, "llm": llm, "llm_min_provisional": llm_min_provisional,
            "limit": limit, "ids": ids, "abstracts": abstracts})
        conn.commit()
        stats: dict = {"topic": mod.KEY, "scope": vkeys or "all", "corpus": _scope_size(conn, vkeys)}
        if ids:
            if abstracts:
                stats["abstracts"] = {"fetch": _strip(fetch_missing_abstracts(
                    conn, ids, cap=abstract_cap, retry_tried=True, log=log))}
            stats["llm"] = llm_screen(conn, mod, ids=ids, log=log) if llm else None
        else:
            stats.update(_screen_corpus(conn, mod, vkeys, abstracts=abstracts,
                                        abstract_cap=abstract_cap, log=log))
            stats["llm"] = (llm_screen(conn, mod, venue_keys=vkeys, min_provisional=llm_min_provisional,
                                       limit=limit, log=log) if llm else None)
        stats["seconds"] = round(time.monotonic() - t0, 1)
        db.finish_run(conn, run_id, stats)
        conn.commit()
        return stats
    finally:
        conn.close()


def _strip(st: dict) -> dict:
    """Stats without the id lists (kept small for the runs table / CLI)."""
    return {k: v for k, v in st.items() if k != "ids"}


def _screen_corpus(conn, mod: ModuleType, vkeys: Optional[list[str]], *, abstracts: bool,
                   abstract_cap: int, log) -> dict:
    out: dict = {}
    log(f"FTS recall for {mod.KEY} over {_scope_size(conn, vkeys)} paper(s) ...")
    hits, per_variant = recall(conn, mod, venue_keys=vkeys, log=log)
    log(f"  {len(hits)} candidate(s)")
    if abstracts:
        ab: dict = {}
        added: list[str] = []
        specs = _no_abstract_specs(conn, vkeys)
        if specs:
            ost = openreview_enrich(conn, mod, specs, log=log)
            added += ost["ids"]
            ab["openreview"] = _strip(ost)
        if added:   # newly filled abstracts may already turn title-only rows into hits
            hits, per_variant = recall(conn, mod, venue_keys=vkeys, log=log)
        provs = {pid: mod.provisional_score(v, n) for pid, (v, n) in hits.items()}
        title_only = sorted((pid for pid in hits if not _has_abstract(db.get_corpus(conn, pid))),
                            key=lambda p: (-provs[p], p))
        fst = fetch_missing_abstracts(conn, title_only, cap=abstract_cap, log=log)
        added += fst["ids"]
        ab["fetch"] = _strip(fst)
        if fst["ids"]:
            hits, per_variant = recall(conn, mod, venue_keys=vkeys, log=log)
        ab["filled"] = len(set(added))
        out["abstracts"] = ab
        log(f"  abstract channel: {ab['filled']} abstract(s) added; {len(hits)} candidate(s)")
    out["variants"] = per_variant
    out.update(write_hits(conn, mod, hits, venue_keys=vkeys))
    bp = out["by_provisional"]
    log(f"  topic_hits: {out['candidates']} (provisional 3: {bp['3']}, 2: {bp['2']}, "
        f"1: {bp['1']}); {out['new']} new, {out['dropped']} dropped")
    return out


# =========================================================================== status
def funnel(conn, topic: Union[str, ModuleType]) -> list[dict]:
    """Pipeline funnel for ``pm status`` / dashboards:
    corpus → glm triage → fts hits → glm-screened → judged → score≥2 → pdf → summarized → refs."""
    key = topic.KEY if isinstance(topic, ModuleType) else topic
    q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731
    corpus = q("SELECT COUNT(*) FROM corpus")
    with_abs = q("SELECT COUNT(*) FROM corpus WHERE abstract IS NOT NULL AND trim(abstract) != ''")
    prov = dict(conn.execute("SELECT provisional, COUNT(*) FROM topic_hits WHERE topic = ? "
                             "GROUP BY provisional", (key,)).fetchall())
    hits = sum(prov.values())
    auto, curated = set(), set()
    auto_pos = set()
    for pid, judge, score in conn.execute(
            "SELECT paper_id, judge, score FROM judgments WHERE topic = ?", (key,)):
        if db.is_auto_judge(judge):
            auto.add(pid)
            if score >= 1:
                auto_pos.add(pid)
        else:
            curated.add(pid)
    finals = db.final_scores(conn, key)
    rel = {pid for pid, j in finals.items() if j["score"] >= 2}
    s3 = sum(1 for j in finals.values() if j["score"] == 3)
    with_pdf = {r[0] for r in conn.execute("SELECT id FROM corpus WHERE pdf_path IS NOT NULL "
                                           "AND pdf_path != ''")}
    summarized = {r[0] for r in conn.execute("SELECT paper_id FROM summaries")}
    with_refs = {r[0] for r in conn.execute("SELECT DISTINCT src FROM refs")}
    n_refs = sum(1 for (src,) in conn.execute("SELECT src FROM refs") if src in rel)
    tc = db.triage_counts(conn, key)
    tb = tc["by_score"]
    return [
        {"stage": "corpus", "count": corpus, "note": f"{with_abs} with abstract"},
        {"stage": "glm triage", "count": tc["total"],
         "note": f"semantic, whole corpus; score 3: {tb[3]}, 2: {tb[2]}, 1: {tb[1]} "
                 f"({tc['title_only']} from title only)"},
        {"stage": "fts hits", "count": hits,
         "note": f"provisional 3: {prov.get(3, 0)}, 2: {prov.get(2, 0)}, 1: {prov.get(1, 0)}"},
        {"stage": "glm-screened", "count": len(auto), "note": f"{len(auto_pos)} with glm score >= 1"},
        {"stage": "judged", "count": len(curated), "note": "curated final judgments"},
        {"stage": "score>=2", "count": len(rel), "note": f"final score 3: {s3}, 2: {len(rel) - s3}"},
        {"stage": "pdf", "count": len(rel & with_pdf), "note": "score>=2 papers with a PDF"},
        {"stage": "summarized", "count": len(rel & summarized), "note": "score>=2 papers summarised"},
        {"stage": "refs", "count": len(rel & with_refs), "note": f"{n_refs} reference edge(s)"},
    ]
