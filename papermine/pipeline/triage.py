"""Semantic relevance triage of the WHOLE corpus with glm (no keyword gate).

    pm triage claim-verification            # every ingested paper, resumable
    pm triage claim-verification --workers 3 # if [ollama].max_concurrency allows

Stages
------
1. **Abstract triage** — every paper with an abstract, ~60 per glm call
   (title + abstract excerpt), think="max". Sparse output: only score>=1 papers.
2. **Title triage** — papers whose venue metadata has no abstract (ICLR/NeurIPS
   2026, COLM), ~120 titles per call, recall-oriented.
3. **Refine** — title-flagged papers get their abstract fetched
   (``venues.fetch_abstract``) and are re-triaged with it.

Every triaged paper gets a ``triage`` row (score 0..3) so reruns skip it.
Flagged papers (score>=1) also get a ``judgments`` row from the glm judge
(pass='abstract') unless a richer glm judgment already exists — that is what
``pm judge export`` hands to the curated final judgment (Claude), and what the
dashboard shows as the glm opinion. Keyword (FTS) hits from ``pm screen`` are a
recall cross-check only (see ``pm triage --audit``), never a gate.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType
from typing import Callable, Iterable, Optional, Union

from .. import topics
from ..config import CFG
from ..llm import ollama
from ..llm import triage as tllm
from ..sources import venues
from ..store import db
from . import screen as screen_mod

Log = Optional[Callable[[str], None]]
MAX_CONSECUTIVE_FAILURES = 5


def _noop(_m: str) -> None:
    pass


def _venue_rank(key: str) -> tuple:
    """NLP venues first (most topic-dense), then ML; stable by key."""
    try:
        fam = venues.get_venue(key).family
    except KeyError:
        fam = "zz"
    return (0 if fam == "nlp" else 1, key)


def _pending(conn, topic: str, *, venue_keys: Optional[list[str]], force: bool,
             ids: Optional[list[str]] = None) -> tuple[list[dict], list[dict]]:
    """(with_abstract, title_only) corpus records still to triage, priority-ordered."""
    done = set() if force else db.triaged_ids(conn, topic)
    if ids:
        recs = [r for r in (db.get_corpus(conn, i) for i in ids) if r]
    else:
        recs = list(db.iter_corpus(conn, venue_keys=venue_keys))
    recs = [r for r in recs if r["id"] not in done]
    recs.sort(key=lambda r: (_venue_rank(r["venue_key"]), r["id"]))
    with_abs = [r for r in recs if (r.get("abstract") or "").strip()]
    title_only = [r for r in recs if not (r.get("abstract") or "").strip()]
    return with_abs, title_only


def _batches(recs: list[dict], size: int) -> list[list[dict]]:
    return [recs[i:i + size] for i in range(0, len(recs), size)]


def _record(conn, mod: ModuleType, batch: list[dict], res: dict[int, dict], *,
            input_: str) -> int:
    model = CFG.models.screen
    flagged = 0
    for i, rec in enumerate(batch):
        r = res.get(i)
        score = r["score"] if r else 0
        db.set_triage(conn, mod.KEY, rec["id"], model=model, score=score,
                      variants=r["variants"] if r else [], why=r["why"] if r else "",
                      input_=input_)
        existing = [j for j in db.get_judgments(conn, mod.KEY, rec["id"])
                    if j["judge"] == model and j["pass"] == "abstract"]
        # a detailed glm pre-screen judgment (D/M/F sub-scores) outranks the triage
        richer = bool(existing) and existing[0].get("d") is not None
        if score >= 1:
            flagged += 1
            if not richer:
                prefix = "[title only] " if input_ == "title" else ""
                db.upsert_judgment(conn, mod.KEY, rec["id"], judge=model, pass_="abstract",
                                   score=score, variants=r["variants"],
                                   rationale=prefix + (r["why"] or "glm semantic triage"))
        elif existing and not richer:
            # e.g. flagged from its title, then read with the abstract and dropped
            db.upsert_judgment(conn, mod.KEY, rec["id"], judge=model, pass_="abstract",
                               score=0, rationale="glm semantic triage: not relevant")
    conn.commit()
    return flagged


def _run(conn, mod: ModuleType, batches: list[list[dict]], *, titles_only: bool,
         workers: int, log: Callable[[str], None], label: str) -> dict:
    st = {"batches": len(batches), "papers": sum(map(len, batches)), "flagged": 0,
          "failed_batches": 0}
    if not batches:
        return st
    t0 = time.time()
    done_papers = 0
    fails = 0
    input_ = "title" if titles_only else "abstract"
    log(f"{label}: {st['papers']} papers in {len(batches)} batches "
        f"(model={CFG.models.screen}, think={CFG.models.think}, workers={workers})")

    def work(b):
        return tllm.triage_batch(mod, [{"title": r["title"], "abstract": r.get("abstract")}
                                       for r in b], titles_only=titles_only)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        # submit in waves so an early abort doesn't leave hundreds of calls queued
        wave = max(1, workers) * 2
        for w0 in range(0, len(batches), wave):
            chunk = batches[w0:w0 + wave]
            futs = [(b, ex.submit(work, b)) for b in chunk]
            for b, fut in futs:
                try:
                    res = fut.result()
                except ollama.OllamaError as e:
                    st["failed_batches"] += 1
                    fails += 1
                    log(f"  batch failed ({type(e).__name__}: {str(e)[:160]}); "
                        f"its papers stay pending for the next run")
                    if fails >= MAX_CONSECUTIVE_FAILURES:
                        log(f"  {fails} consecutive failures — stopping {label} early.")
                        return st
                    continue
                fails = 0
                st["flagged"] += _record(conn, mod, b, res, input_=input_)
                done_papers += len(b)
            el = time.time() - t0
            rate = done_papers / el if el else 0
            left = st["papers"] - done_papers
            eta = left / rate / 60 if rate else 0
            log(f"  {label}: {done_papers}/{st['papers']} papers, {st['flagged']} flagged, "
                f"{el / 60:.1f} min elapsed, ETA {eta:.0f} min")
    return st


def triage(topic: Union[str, ModuleType], *, venue_keys: Optional[Iterable[str]] = None,
           ids: Optional[list[str]] = None, limit: Optional[int] = None, force: bool = False,
           workers: int = 1, abstract_batch: int = tllm.ABSTRACT_BATCH,
           title_batch: int = tllm.TITLE_BATCH, refine: bool = True,
           refine_cap: int = 2000, log: Log = None) -> dict:
    """Semantic triage of the corpus. Resumable; returns stats."""
    log = log or _noop
    mod = topics.resolve(topic)
    vkeys = list(venue_keys) if venue_keys else None
    stats: dict = {}
    with db.session() as conn:
        run_id = db.start_run(conn, "triage", {"topic": mod.KEY, "venues": vkeys,
                                               "limit": limit, "workers": workers})
        conn.commit()
        with_abs, title_only = _pending(conn, mod.KEY, venue_keys=vkeys, force=force, ids=ids)
        if limit is not None:
            with_abs = with_abs[:limit]
            title_only = title_only[:max(0, limit - len(with_abs))]
        stats["abstract"] = _run(conn, mod, _batches(with_abs, abstract_batch),
                                 titles_only=False, workers=workers, log=log,
                                 label="abstract triage")
        stats["title"] = _run(conn, mod, _batches(title_only, title_batch),
                              titles_only=True, workers=workers, log=log, label="title triage")
        if refine:
            flagged_titles = [t["paper_id"] for t in
                              db.get_triage(conn, mod.KEY, min_score=1, input_="title")
                              if not vkeys or (db.get_corpus(conn, t["paper_id"]) or {})
                              .get("venue_key") in vkeys]
            fa = screen_mod.fetch_missing_abstracts(conn, flagged_titles, cap=refine_cap, log=log)
            got = [r for r in (db.get_corpus(conn, i) for i in fa.get("ids", [])) if r]
            stats["refine_fetch"] = {k: v for k, v in fa.items() if k != "ids"}
            stats["refine"] = _run(conn, mod, _batches(got, abstract_batch), titles_only=False,
                                   workers=workers, log=log, label="refine (title→abstract)")
        stats["counts"] = db.triage_counts(conn, mod.KEY)
        db.finish_run(conn, run_id, stats)
        conn.commit()
    return stats


def audit(topic: Union[str, ModuleType], *, min_provisional: int = 2) -> list[dict]:
    """Keyword cross-check: FTS hits (``pm screen``) with provisional >= N that glm
    triaged as 0 — candidates for a second look, never auto-included."""
    mod = topics.resolve(topic)
    with db.session() as conn:
        tri = {t["paper_id"]: t for t in db.get_triage(conn, mod.KEY)}
        out = []
        for h in db.get_topic_hits(conn, mod.KEY, min_provisional=min_provisional):
            t = tri.get(h["paper_id"])
            if t is not None and t["score"] == 0:
                rec = db.get_corpus(conn, h["paper_id"]) or {}
                out.append({"id": h["paper_id"], "title": rec.get("title"),
                            "venue": rec.get("venue_key"), "provisional": h["provisional"],
                            "variant_hits": h["variant_hits"]})
    return out
