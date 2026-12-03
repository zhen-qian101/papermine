"""References and "core works" for a topic's knowledge base (SPEC §6).

``cite(topic, min_score=2)``:

1. **Resolve** each KB paper (final score ≥ 1) to OpenAlex — cheapest first:
   DOI batch (``filter=doi:a|b|…``, ≤ 50 per call; the venue DOI and the arXiv
   DOI ``10.48550/arxiv.<id>``) → for papers with score ≥ ``min_score`` only: a
   ``title.search`` filter call with an exact-normalised title match → Semantic
   Scholar (``ARXIV:<id>`` or ``search/match``, then ``/references``; skipped for
   the rest of the run after repeated 429s). Stores ``paper_works``, a ``works``
   row for the paper itself (``paper_id`` set) and its ``refs``.
2. **In-degree** of every referenced work among the score ≥ 2 papers; metadata
   is fetched (``filter=openalex:W1|W2…``, ≤ 50 per call) only for referenced
   OpenAlex works with in-degree ≥ 2 — KB papers already have theirs.
3. **Key references**: each summary's ``key_references`` titles are matched to
   fetched works (normalised-title similarity ≥ 0.85; one work per paper, the
   closest title wins) and stored with
   ``add_ref(source='llm', is_key=True, intent, stance, note='key_ref:<title>')``.
   Each run replaces the processed papers' earlier links, so the stats
   ``key_ref_links`` (distinct paper → work links) and ``key_refs_named`` are
   totals for those papers, not counts of new links.

OpenAlex cost (keyless: $0.10/day shared per IP; list/filter $0.0001, search
$0.001): one list call per 50 DOIs or 50 works, one ``title.search`` filter per
DOI-less relevant paper, never a ``search=`` call. ``CFG.openalex_api_key`` is
used by :mod:`papermine.sources.openalex` when set. Responses are disk-cached,
already-resolved papers are skipped, so re-runs are nearly free.

:func:`kb_in_degree` and :func:`core_works` implement the core-works rule and
are shared with ``pipeline/export_dashboard.py``.
"""

from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Iterable, Optional

from .. import net
from ..sources import openalex
from ..sources import semanticscholar as s2
from ..sources.venues import arxiv as arxiv_ids
from ..sources.venues._text import norm_title
from ..store import db
from .fetch import LogFn, _log

CORE_MIN_SCORE = 2          # in-degree is counted among papers with final score >= 2
CORE_MIN_INDEGREE = 3       # core work: in-degree >= 3 ...
CORE_KEY_MIN_INDEGREE = 2   # ... or >= 2 when an LLM flagged it as a key reference
CORE_CAP = 200
META_MIN_INDEGREE = 2       # fetch OpenAlex metadata for refs cited this often
KEYREF_MIN_SIM = 0.85
TITLE_MIN_SIM = 0.95        # non-exact title.search match (plus year within ±1)
UNRESOLVED_RETRY_DAYS = 7
S2_MAX_FAILURES = 2
LIGHT_SELECT = ("id,title,display_name,publication_year,doi,primary_location,"
                "best_oa_location,locations,open_access,cited_by_count")
REF_SELECT = LIGHT_SELECT + ",referenced_works"


# ----------------------------------------------------------------- small helpers
def arxiv_doi(aid: Optional[str]) -> Optional[str]:
    a = arxiv_ids.normalize(aid)
    return f"10.48550/arxiv.{a}".lower() if a else None


def title_sim(a: str, b: str) -> float:
    """Similarity of two titles after :func:`norm_title` (1.0 when equal)."""
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def _work_url(w: openalex.Work) -> str:
    if w.landing_url:
        return w.landing_url
    d = openalex.norm_doi(w.doi)
    return f"https://doi.org/{d}" if d else f"https://openalex.org/{w.id}"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _recently_unresolved(pw: Optional[dict]) -> bool:
    if not pw or pw.get("resolved_via") != "unresolved":
        return False
    try:
        t = datetime.strptime(pw["resolved_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    return _now_utc() - t < timedelta(days=UNRESOLVED_RETRY_DAYS)


def _is_resolved(pw: Optional[dict]) -> bool:
    return bool(pw) and bool(pw.get("openalex_id") or pw.get("s2_id"))


# ----------------------------------------------------------------- phase 1: resolve
class _Ctx:
    """Per-run state: budgets, service switches, stats."""

    def __init__(self, conn, say: LogFn, *, use_s2: bool, max_title_searches: Optional[int]):
        self.conn = conn
        self.say = say
        self.oa_ok = True
        self.s2_ok = use_s2
        self.s2_wanted = use_s2
        self.s2_failures = 0
        self.title_budget = max_title_searches
        self.stats = Counter()

    def oa_quota(self, e: Exception) -> None:
        self.oa_ok = False
        self.say(f"  ! OpenAlex budget exhausted — skipping further OpenAlex calls ({e})")

    def s2_failed(self, e: Exception) -> None:
        self.s2_failures += 1
        self.stats["s2_errors"] += 1
        if self.s2_failures >= S2_MAX_FAILURES and self.s2_ok:
            self.s2_ok = False
            self.say(f"  ! Semantic Scholar keeps failing ({e}) — skipped for the rest of this run")


def _store_openalex(ctx: _Ctx, rec: dict, w: openalex.Work, via: str) -> None:
    conn, pid = ctx.conn, rec["id"]
    db.set_paper_work(conn, pid, openalex_id=w.id, ref_count=len(w.referenced_works),
                      resolved_via=via)
    db.upsert_work(conn, {
        "key": w.id, "title": rec["title"], "year": rec.get("year") or w.year,
        "venue": rec.get("venue_name") or w.venue,
        "doi": openalex.norm_doi(rec.get("doi")) or openalex.norm_doi(w.doi),
        "arxiv_id": arxiv_ids.normalize(rec.get("arxiv_id")) or w.arxiv_id,
        "openalex_id": w.id, "cited_by": w.cited_by,
        "url": rec.get("landing_url") or _work_url(w), "paper_id": pid,
    })
    for ref in w.referenced_works:
        if ref and ref != w.id:
            db.add_ref(conn, pid, ref, source="openalex")
    ctx.stats[f"resolved_{via}"] += 1


def _resolve_by_doi(ctx: _Ctx, recs: list[dict]) -> list[dict]:
    """DOI batch (venue + arXiv DOIs). Returns the records still unresolved."""
    by_doi: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for rec in recs:
        d = openalex.norm_doi(rec.get("doi"))
        if d:
            by_doi[d].append((rec["id"], "doi"))
        ad = arxiv_doi(rec.get("arxiv_id"))
        if ad and ad != d:
            by_doi[ad].append((rec["id"], "arxiv_doi"))
    if not by_doi or not ctx.oa_ok:
        return recs
    try:
        found = openalex.works_by_dois(sorted(by_doi), select=REF_SELECT)
    except openalex.QuotaError as e:
        ctx.oa_quota(e)
        return recs
    except openalex.OpenAlexError as e:
        ctx.say(f"  ! OpenAlex DOI batch failed: {e}")
        return recs
    best: dict[str, tuple[openalex.Work, str]] = {}
    for d, pairs in by_doi.items():
        w = found.get(d)
        if not w:
            continue
        for pid, via in pairs:
            cur = best.get(pid)
            # prefer the version with more references; the venue DOI wins ties
            if cur is None or (len(w.referenced_works), via == "doi") > \
                    (len(cur[0].referenced_works), cur[1] == "doi"):
                best[pid] = (w, via)
    left = []
    for rec in recs:
        hit = best.get(rec["id"])
        if hit:
            _store_openalex(ctx, rec, *hit)
        else:
            left.append(rec)
    ctx.conn.commit()
    return left


def _title_filter_value(title: str) -> str:
    return re.sub(r"[,|]", " ", title).strip()


def title_lookup(title: str, year: Optional[int] = None) -> Optional[openalex.Work]:
    """One ``title.search`` filter call; the exact normalised-title match (or
    similarity ≥ 0.95 with a year within ±1). Among several matches the
    version with the most references wins. Raises QuotaError."""
    target = norm_title(title)
    if not target:
        return None
    data = openalex.raw_get("/works", {"filter": f"title.search:{_title_filter_value(title)}",
                                       "per-page": 10, "select": REF_SELECT})
    cands = []
    for raw in data.get("results", []) or []:
        w = openalex._to_work(raw)
        nt = norm_title(w.title)
        if nt == target:
            cands.append((2, len(w.referenced_works), w.cited_by, w.id, w))
        elif (title_sim(w.title, title) >= TITLE_MIN_SIM and
              (year is None or w.year is None or abs(int(w.year) - int(year)) <= 1)):
            cands.append((1, len(w.referenced_works), w.cited_by, w.id, w))
    if not cands:
        return None
    return max(cands, key=lambda c: c[:4])[4]


def _resolve_by_title(ctx: _Ctx, recs: list[dict]) -> list[dict]:
    """One title lookup per record. Returns the records OpenAlex answered for
    but does not know (lookups skipped for budget/quota/errors are dropped:
    they are retried on the next run, never sent to S2 or marked unresolved)."""
    not_found = []
    for rec in recs:
        if not ctx.oa_ok or (ctx.title_budget is not None and ctx.title_budget <= 0):
            ctx.stats["title_skipped"] += 1
            continue
        if ctx.title_budget is not None:
            ctx.title_budget -= 1
        ctx.stats["title_searches"] += 1
        try:
            w = title_lookup(rec["title"], rec.get("year"))
        except openalex.QuotaError as e:
            ctx.oa_quota(e)
            continue
        except openalex.OpenAlexError as e:
            ctx.say(f"  ! OpenAlex title lookup failed for {rec['id']}: {e}")
            continue
        if w is None:
            not_found.append(rec)
            continue
        _store_openalex(ctx, rec, w, "title")
        ctx.conn.commit()
    return not_found


def _s2_work_key(conn, cited: dict) -> Optional[str]:
    """works key for an S2 reference: an existing work with the same DOI/arXiv
    id, else ``s2:<paperId>``, else ``t:<normalised title>``."""
    ext = cited.get("externalIds") or {}
    doi = openalex.norm_doi(ext.get("DOI"))
    aid = arxiv_ids.normalize(ext.get("ArXiv"))
    for col, val in (("doi", doi), ("arxiv_id", aid)):
        if val:
            row = conn.execute(f"SELECT key FROM works WHERE {col} = ? ORDER BY key LIMIT 1",
                               (val,)).fetchone()
            if row:
                return row[0]
    if cited.get("paperId"):
        return f"s2:{cited['paperId']}"
    nt = norm_title(cited.get("title"))
    return f"t:{nt}" if nt else None


def _resolve_s2(ctx: _Ctx, rec: dict, *, only_refs: bool = False) -> Optional[bool]:
    """Semantic Scholar fallback: references of the paper. True on success,
    False when S2 does not know the paper, None when S2 was skipped or failed."""
    if not ctx.s2_ok:
        return None
    conn, pid = ctx.conn, rec["id"]
    aid = arxiv_ids.normalize(rec.get("arxiv_id"))
    try:
        if aid:
            ref, s2_id = f"ARXIV:{aid}", f"ARXIV:{aid}"
        else:
            hit = s2.match_title(rec["title"])
            if not hit or not hit.get("paperId"):
                return False
            ref = s2_id = hit["paperId"]
        items = s2.references(ref)
    except net.NetError as e:
        ctx.s2_failed(e)
        return None
    ctx.s2_failures = 0
    if not items:
        return False
    for it in items:
        cited = it.get("citedPaper") or {}
        key = _s2_work_key(conn, cited)
        if not key:
            continue
        ext = cited.get("externalIds") or {}
        if not key.startswith("W"):
            db.upsert_work(conn, {
                "key": key, "title": cited.get("title"), "year": cited.get("year"),
                "venue": cited.get("venue") or None, "doi": openalex.norm_doi(ext.get("DOI")),
                "arxiv_id": arxiv_ids.normalize(ext.get("ArXiv")),
                "s2_id": cited.get("paperId"), "cited_by": cited.get("citationCount"),
                "url": (f"https://www.semanticscholar.org/paper/{cited['paperId']}"
                        if cited.get("paperId") else None),
            })
        db.add_ref(conn, pid, key, source="s2")
    if only_refs:       # OpenAlex identity kept; its reference list was empty
        db.set_paper_work(conn, pid, s2_id=s2_id, ref_count=len(items))
        ctx.stats["s2_refs_only"] += 1
    else:
        db.set_paper_work(conn, pid, s2_id=s2_id, ref_count=len(items), resolved_via="s2")
        db.upsert_work(conn, {"key": f"s2:{s2_id}", "title": rec["title"],
                              "year": rec.get("year"), "venue": rec.get("venue_name"),
                              "doi": openalex.norm_doi(rec.get("doi")), "arxiv_id": aid,
                              "s2_id": s2_id, "url": rec.get("landing_url"), "paper_id": pid})
        ctx.stats["resolved_s2"] += 1
    conn.commit()
    return True


def resolve_papers(ctx: _Ctx, kb: list[dict], core: set[str], *, force: bool) -> None:
    """Phase 1 for KB records ``kb``; title search / S2 only for ids in ``core``.

    A paper is marked ``resolved_via='unresolved'`` (retried after
    ``UNRESOLVED_RETRY_DAYS``) only when OpenAlex answered its title lookup
    without a match and S2 found nothing either — never because a budget ran
    out or a service failed. Papers outside ``core`` only get the cheap DOI batch.
    """
    todo = []
    for rec in kb:
        pw = db.get_paper_work(ctx.conn, rec["id"])
        if not force and (_is_resolved(pw) or _recently_unresolved(pw)):
            ctx.stats["already_resolved"] += 1
            continue
        todo.append(rec)
    if not todo:
        return
    ctx.say(f"  resolving {len(todo)} paper(s): DOI batch ...")
    left = _resolve_by_doi(ctx, todo)
    left_core = [r for r in left if r["id"] in core]
    not_found: list[dict] = []
    if left_core:
        ctx.say(f"  resolving {len(left_core)} paper(s) by title (OpenAlex title.search) ...")
        not_found = _resolve_by_title(ctx, left_core)
    if not_found and ctx.s2_ok:
        ctx.say(f"  resolving {len(not_found)} paper(s) via Semantic Scholar (slow) ...")
    for rec in not_found:
        got = _resolve_s2(ctx, rec)
        if got:
            continue
        if got is False or not ctx.s2_wanted:         # S2 answered too (or is off by choice)
            db.set_paper_work(ctx.conn, rec["id"], resolved_via="unresolved")
            ctx.conn.commit()                         # never hold a write across S2 calls
            ctx.stats["unresolved"] += 1
    # OpenAlex knew the paper but has no reference list: try S2 for references only
    if ctx.s2_ok:
        for rec in todo:
            if rec["id"] not in core:
                continue
            pw = db.get_paper_work(ctx.conn, rec["id"]) or {}
            if pw.get("openalex_id") and not pw.get("ref_count") and not pw.get("s2_id"):
                _resolve_s2(ctx, rec, only_refs=True)
    ctx.conn.commit()


# ----------------------------------------------------------------- phase 2: in-degree
class KeyMap:
    """Identities of corpus papers among works keys.

    A corpus paper can appear under several keys (its OpenAlex venue record,
    an arXiv duplicate matched by DOI/title, an S2 key). ``pid_of[key]`` gives
    the corpus id; ``canon(key)`` folds every key of one paper onto a single
    canonical key (``paper_works.openalex_id`` if any, else the smallest key)
    so citation counts are not split between duplicates.
    """

    def __init__(self, conn):
        self.pid_of: dict[str, str] = {}
        for row in conn.execute("SELECT key, paper_id FROM works WHERE paper_id IS NOT NULL "
                                "ORDER BY key"):
            self.pid_of[row["key"]] = row["paper_id"]
        primary: dict[str, str] = {}
        for row in conn.execute("SELECT paper_id, openalex_id FROM paper_works "
                                "WHERE openalex_id IS NOT NULL ORDER BY paper_id"):
            self.pid_of.setdefault(row["openalex_id"], row["paper_id"])
            primary[row["paper_id"]] = row["openalex_id"]
        self.key_of: dict[str, str] = {}
        for key in sorted(self.pid_of):
            pid = self.pid_of[key]
            self.key_of.setdefault(pid, primary.get(pid, key))

    def canon(self, key: str) -> str:
        pid = self.pid_of.get(key)
        return self.key_of[pid] if pid else key


def kb_paper_keys(conn, pids: Iterable[str]) -> dict[str, str]:
    """works key -> paper id, restricted to the given (KB) papers."""
    pids = set(pids)
    return {k: p for k, p in KeyMap(conn).pid_of.items() if p in pids}


def kb_in_degree(conn, citing: Iterable[str], km: Optional[KeyMap] = None) -> dict[str, set[str]]:
    """canonical works key -> set of citing paper ids (from ``citing``);
    self-citations excluded, duplicate identities of one corpus paper merged."""
    citing = set(citing)
    if not citing:
        return {}
    km = km or KeyMap(conn)
    deg: dict[str, set[str]] = defaultdict(set)
    for row in conn.execute("SELECT src, dst FROM refs ORDER BY src, dst"):
        if row["src"] in citing and km.pid_of.get(row["dst"]) != row["src"]:
            deg[km.canon(row["dst"])].add(row["src"])
    return dict(deg)


def _fetch_metadata(ctx: _Ctx, keys: list[str], kb_titles: dict[str, str]) -> None:
    """Batch-fetch OpenAlex metadata for W keys; link works that are corpus papers."""
    if not keys or not ctx.oa_ok:
        return
    try:
        got = openalex.works_by_ids(keys, select=LIGHT_SELECT)
    except openalex.QuotaError as e:
        ctx.oa_quota(e)
        return
    except openalex.OpenAlexError as e:
        ctx.say(f"  ! OpenAlex metadata batch failed: {e}")
        return
    conn = ctx.conn
    # Map DOIs / arXiv ids to corpus ids in one read pass BEFORE the first write:
    # a per-work `lower(doi) = ?` lookup cannot use the index, and ~1k full scans
    # inside the write transaction held the DB lock past other processes' busy
    # timeout (a concurrent `pm summarize` failed with "database is locked").
    by_doi: dict[str, str] = {}
    by_arxiv: dict[str, str] = {}
    for pid_, doi_, aid_ in conn.execute(
            "SELECT id, doi, arxiv_id FROM corpus WHERE doi IS NOT NULL OR arxiv_id IS NOT NULL "
            "ORDER BY id"):
        d_ = openalex.norm_doi(doi_)
        if d_:
            by_doi.setdefault(d_, pid_)
        if aid_:
            by_arxiv.setdefault(aid_, pid_)
    for key in keys:
        w = got.get(key)
        if not w:
            continue
        doi = openalex.norm_doi(w.doi)
        pid = by_doi.get(doi) if doi else None
        if pid is None and w.arxiv_id:
            pid = by_arxiv.get(w.arxiv_id)
        if pid is None:
            pid = kb_titles.get(norm_title(w.title))
        db.upsert_work(conn, {"key": key, "title": w.title, "year": w.year, "venue": w.venue,
                              "doi": doi, "arxiv_id": w.arxiv_id, "openalex_id": w.id,
                              "cited_by": w.cited_by, "url": _work_url(w), "paper_id": pid})
        ctx.stats["works_fetched"] += 1
    conn.commit()


# ----------------------------------------------------------------- phase 3: key refs
class _TitleIndex:
    """Fuzzy title lookup over works rows (token prefilter + SequenceMatcher)."""

    def __init__(self, works: list[dict]):
        self.exact: dict[str, list[dict]] = defaultdict(list)
        self.by_tok: dict[str, set[int]] = defaultdict(set)
        self.works = works
        self.norm = [norm_title(w.get("title")) for w in works]
        for i, nt in enumerate(self.norm):
            if not nt:
                continue
            self.exact[nt].append(works[i])
            for tok in set(nt.split()):
                if len(tok) >= 4:
                    self.by_tok[tok].add(i)

    def best(self, title: str, year: Optional[int], *,
             min_sim: float) -> Optional[tuple[dict, float]]:
        """``(work, similarity)`` of the closest title (1.0 = exact), or None."""
        nt = norm_title(title)
        if not nt:
            return None
        if self.exact.get(nt):
            return sorted(self.exact[nt], key=lambda w: w["key"])[0], 1.0
        toks = [t for t in set(nt.split()) if len(t) >= 4]
        hits = Counter(i for t in toks for i in self.by_tok.get(t, ()))
        need = min(2, len(toks))
        best, best_sim = None, 0.0
        for i, c in sorted(hits.items()):
            if c < need:
                continue
            cand = self.norm[i]
            if not 0.7 <= len(cand) / max(1, len(nt)) <= 1.4:
                continue
            sm = SequenceMatcher(None, nt, cand)
            if sm.quick_ratio() < min_sim:
                continue
            sim = sm.ratio()
            w = self.works[i]
            if year and w.get("year") and abs(int(w["year"]) - int(year)) > 1:
                continue
            if sim > best_sim:          # works are key-ordered: ties keep the first
                best, best_sim = w, sim
        return (best, best_sim) if best is not None and best_sim >= min_sim else None


def _reset_key_refs(conn, pid: str) -> None:
    """Forget a paper's previous key-reference links (the summary may have
    changed): drop LLM-only refs, clear the key flag on bibliography refs."""
    conn.execute("DELETE FROM refs WHERE src = ? AND source = 'llm'", (pid,))
    conn.execute("UPDATE refs SET is_key = 0, intent = NULL, stance = NULL, note = NULL "
                 "WHERE src = ? AND note LIKE 'key_ref:%'", (pid,))


def map_key_references(conn, pids: Iterable[str]) -> dict[str, int]:
    """Phase 3: link summary key_references to fetched works, replacing each
    paper's previous links.

    A paper links a work at most once: when several of its key references
    match the same work (e.g. "SemEval-2025 Task 3: Mu-SHROOM …" and
    "SemEval-2024 Task 6: SHROOM …" both near one work's title), the closest
    title keeps the link (exact beats fuzzy; a tie keeps the first listed).

    Returns totals over ``pids`` (not just what changed): ``papers`` with a
    summary, key references ``named`` in them, and distinct paper → work
    ``links`` now stored."""
    works = [dict(r) for r in conn.execute(
        "SELECT key, title, year, paper_id FROM works WHERE title IS NOT NULL AND title != '' "
        "ORDER BY key")]
    global_idx = _TitleIndex(works)
    by_key = {w["key"]: w for w in works}
    out = {"papers": 0, "named": 0, "links": 0}
    for pid in pids:
        summ = db.get_summary_v2(conn, pid)
        if summ is None:
            continue
        out["papers"] += 1
        _reset_key_refs(conn, pid)
        krefs = [kr for kr in (summ.get("data") or {}).get("key_references") or []
                 if isinstance(kr, dict) and kr.get("title")]
        out["named"] += len(krefs)
        if not krefs:
            conn.commit()
            continue
        own = [by_key[r["dst"]] for r in db.refs_of(conn, pid) if r["dst"] in by_key]
        own_idx = _TitleIndex(own)
        chosen: dict[str, tuple[float, dict]] = {}     # work key -> (similarity, key reference)
        for kr in krefs:
            year = kr.get("year") if isinstance(kr.get("year"), int) else None
            hit = own_idx.best(kr["title"], None, min_sim=KEYREF_MIN_SIM) or \
                global_idx.best(kr["title"], year, min_sim=KEYREF_MIN_SIM)
            if not hit or hit[0].get("paper_id") == pid:
                continue
            w, sim = hit
            if w["key"] not in chosen or sim > chosen[w["key"]][0]:
                chosen[w["key"]] = (sim, kr)
        for key, (_, kr) in chosen.items():
            db.add_ref(conn, pid, key, source="llm", is_key=True,
                       intent=kr.get("intent"), stance=kr.get("stance"),
                       note="key_ref:" + norm_title(kr["title"]))
        out["links"] += len(chosen)
        conn.commit()
    return out


# ----------------------------------------------------------------- core works
def core_works(conn, kb_pids: Iterable[str], *, cap: int = CORE_CAP) -> list[dict]:
    """The core-works rule (SPEC §5) over refs of ``kb_pids`` (the score ≥ 2 set):
    works with in-degree ≥ 3, plus in-degree ≥ 2 when an LLM flagged them as key;
    capped at ``cap`` by in-degree. Returns
    ``[{key, citing: sorted ids, kb_in_degree, key_mentions}]`` sorted by
    in-degree desc, key_mentions desc, key."""
    kb_pids = set(kb_pids)
    km = KeyMap(conn)
    deg = kb_in_degree(conn, kb_pids, km)
    keyed: dict[str, set[str]] = defaultdict(set)
    for row in conn.execute("SELECT src, dst FROM refs WHERE is_key = 1 ORDER BY src, dst"):
        if row["src"] in kb_pids:
            keyed[km.canon(row["dst"])].add(row["src"])
    out = []
    for key, citing in deg.items():
        d = len(citing)
        n_key = len(keyed.get(key, ()))
        if d >= CORE_MIN_INDEGREE or (d >= CORE_KEY_MIN_INDEGREE and n_key > 0):
            out.append({"key": key, "citing": sorted(citing), "kb_in_degree": d,
                        "key_mentions": n_key})
    out.sort(key=lambda w: (-w["kb_in_degree"], -w["key_mentions"], w["key"]))
    return out[:cap]


# ----------------------------------------------------------------- driver
def cite(topic: str, *, min_score: int = 2, ids: Optional[Iterable[str]] = None,
         s2_fallback: bool = True, force: bool = False,
         max_title_searches: Optional[int] = None, log: Optional[LogFn] = None) -> dict:
    """Resolve references and core works for ``topic`` (see module doc).

    ``ids`` restricts phases 1 and 3 to those papers (in-degree still uses the
    whole score ≥ 2 set). ``force`` re-resolves already-resolved papers.
    Returns stats.
    """
    say = _log(log)
    conn = db.connect()
    ctx = _Ctx(conn, say, use_s2=s2_fallback, max_title_searches=max_title_searches)
    run_id = db.start_run(conn, "cite", {"topic": topic, "min_score": min_score,
                                         "ids": list(ids or []), "force": force})
    conn.commit()
    t0 = time.monotonic()
    try:
        scores = db.final_scores(conn, topic)
        kb_ids = sorted(pid for pid, j in scores.items() if int(j["score"]) >= 1)
        core_ids = {pid for pid in kb_ids if int(scores[pid]["score"]) >= min_score}
        degree_set = {pid for pid in kb_ids if int(scores[pid]["score"]) >= CORE_MIN_SCORE}
        if ids:
            wanted = list(dict.fromkeys(ids))
            sel = [p for p in wanted if db.get_corpus(conn, p) is not None]
            for p in wanted:
                if p not in sel:
                    say(f"  ! unknown corpus id: {p}")
            kb_sel, core_sel = sel, set(sel)
        else:
            kb_sel, core_sel = kb_ids, core_ids
        recs = [r for r in (db.get_corpus(conn, p) for p in kb_sel) if r]
        say(f"cite: {len(recs)} paper(s) ({len(core_sel)} with full resolution), "
            f"in-degree over {len(degree_set)} paper(s) with score >= {CORE_MIN_SCORE}")
        resolve_papers(ctx, recs, core_sel, force=force)

        # phase 2: metadata for frequently cited OpenAlex works
        deg = kb_in_degree(conn, degree_set)
        kb_titles: dict[str, str] = {}
        for pid in kb_ids:
            rec = db.get_corpus(conn, pid)
            if rec and norm_title(rec["title"]):
                kb_titles.setdefault(norm_title(rec["title"]), pid)
        need = sorted(k for k, c in deg.items()
                      if len(c) >= META_MIN_INDEGREE and k.startswith("W")
                      and not (db.get_work(conn, k) or {}).get("title"))
        if need:
            say(f"  fetching metadata for {len(need)} work(s) cited by >= {META_MIN_INDEGREE} "
                f"KB papers ({(len(need) + 49) // 50} OpenAlex call(s)) ...")
            _fetch_metadata(ctx, need, kb_titles)

        # phase 3: LLM key references -> works
        kr = map_key_references(conn, sorted(core_sel))
        ctx.stats["key_ref_links"] = kr["links"]
        ctx.stats["key_refs_named"] = kr["named"]
        say(f"  key references: {kr['links']} of {kr['named']} named in {kr['papers']} "
            f"summar{'y' if kr['papers'] == 1 else 'ies'} are linked to a work "
            "(a total for these papers, not new links: each run replaces their earlier links)")
        core = core_works(conn, degree_set)
        ctx.stats["core_works"] = len(core)
        ctx.stats["seconds"] = round(time.monotonic() - t0, 1)
        stats = dict(sorted(ctx.stats.items()))
        say(f"cite: {stats.get('core_works', 0)} core works; "
            + ", ".join(f"{k}={v}" for k, v in stats.items() if k not in ("core_works",)))
        return stats
    finally:
        db.finish_run(conn, run_id, dict(ctx.stats))
        conn.commit()
        conn.close()
