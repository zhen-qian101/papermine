"""Build & extend the knowledge base from a paper title (recursive).

    add_paper("VeriTaS ...", max_depth=3)

Breadth-first expansion of the citation graph:

    depth 0  the paper you asked for               (full summary)
    depth 1  its most important related works       (brief summaries)
    depth 2  their most important related works
    depth d  ... up to max_depth

Fan-out shrinks with depth (config ``recursion.fan_out``) and a global
``max_papers`` cap tames the branching factor. Papers are de-duplicated by
OpenAlex id, so a work cited by several papers becomes one node with several
incoming edges — that convergence is what makes the graph a web rather than a
tree, and what lets a new ``add`` merge into the existing base.

Related-work discovery has two modes:
  A. OpenAlex has the paper's references -> rank + let the model pick the key ones.
  B. OpenAlex has no references yet (recent papers) -> mine the key works from the
     paper's own related-work/reference text (full text only), then resolve each
     title on OpenAlex.

Write transactions are kept short: downloads, text extraction and LLM calls
happen with no transaction open, so concurrent ``pm`` processes don't hit
"database is locked". Per-paper LLM failures are logged and skipped (the paper
is retried on a later run), and the vault is regenerated even when the run or
theme consolidation fails.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional

from .. import config
from ..llm import ollama, prompts
from ..sources import openalex, pdf as pdfmod
from ..store import db

_LEVEL_RANK = {"brief": 0, "full": 1}


def _log(msg: str, cb: Optional[Callable[[str], None]]):
    if cb:
        cb(msg)


@dataclass
class Ingested:
    work: openalex.Work
    slug: str
    full_text: Optional[str]
    summary: dict
    failed: bool = False


def _note_path_for(conn, work: openalex.Work) -> str:
    """Stable vault path: keep an existing one; on a slug collision with a
    different paper, append the OpenAlex id."""
    existing = db.get_paper(conn, work.id)
    if existing and existing["note_path"]:
        return existing["note_path"]
    path = f"papers/{work.slug()}.md"
    owner = db.note_path_owner(conn, path)
    if owner and owner != work.id:
        path = f"papers/{work.slug()}-{work.id.lower()}.md"
    return path


def cached_summary_ok(existing, *, want_level: str, have_fulltext: bool) -> bool:
    """True if the stored summary can be reused: non-empty, at least the wanted
    level (brief < full), and made from the full text whenever we now have it."""
    if not existing or not existing["summarized_at"]:
        return False
    if not any((existing[k] or "").strip() for k in prompts.SUMMARY_FIELDS):
        return False
    level = existing["summary_level"] or "brief"
    if _LEVEL_RANK.get(level, 0) < _LEVEL_RANK[want_level]:
        return False
    return not (have_fulltext and existing["summary_source"] != "fulltext")


def _ingest_work(conn, work: openalex.Work, *, depth: int, brief: bool,
                 log=None) -> Ingested:
    """Download + summarize one work and upsert it into the DB (idempotent).

    No write transaction is open during the download or the LLM call; the DB
    writes happen at the end and are committed immediately.
    """
    note_path = _note_path_for(conn, work)
    slug = note_path.rsplit("/", 1)[-1][:-3]
    pdf_path = None
    full_text = None
    urls = list(work.pdf_urls or []) or ([work.pdf_url] if work.pdf_url else [])
    if urls:
        p = pdfmod.download_any(urls, work.id)
        if p:
            pdf_path = str(p)
            full_text = pdfmod.extract_text(p)

    existing = db.get_paper(conn, work.id)
    want = "brief" if brief else "full"
    failed = False
    level = source = None
    if cached_summary_ok(existing, want_level=want, have_fulltext=bool(full_text)):
        summary = {k: existing[k] or "" for k in prompts.SUMMARY_FIELDS}
        _log(f"  · cached: {work.title[:60]}", log)
    else:
        _log(f"  · summarizing ({want}, d{depth}): {work.title[:56]}", log)
        try:
            summary = prompts.summarize_paper(
                title=work.title, abstract=work.abstract,
                full_text=full_text, brief=brief,
            )
            level, source = want, ("fulltext" if full_text else "abstract")
        except ollama.OllamaError as e:
            _log(f"  ! summary failed ({e}); will retry on a later run", log)
            summary = {k: "" for k in prompts.SUMMARY_FIELDS}
            failed = True
        if not any(summary.values()) and existing is not None:
            summary = {k: existing[k] or "" for k in prompts.SUMMARY_FIELDS}

    db.upsert_paper(conn, {
        "id": work.id, "title": work.title, "year": work.year,
        "authors": work.authors, "venue": work.venue, "doi": work.doi,
        "cited_by": work.cited_by, "abstract": work.abstract,
        "pdf_path": pdf_path, "note_path": note_path,
        "depth": depth, "topics": work.topics, "refs": work.referenced_works,
    })
    if level is not None:
        if not db.set_summary(conn, work.id, **summary, level=level, source=source):
            _log("  · no abstract or PDF text yet; summary left pending", log)
    conn.commit()
    return Ingested(work=work, slug=slug, full_text=full_text, summary=summary,
                    failed=failed)


def _find_related(ing: Ingested, *, fanout: int, log=None) -> list[dict]:
    """Return [{work, theme, reason}] — the key works this paper builds upon."""
    if fanout <= 0:
        return []
    text = ing.full_text or ing.work.abstract or ""
    related_text = pdfmod.related_work_section(text)

    try:
        # Mode A: OpenAlex knows the references.
        if ing.work.referenced_works:
            refs = openalex.get_works(ing.work.referenced_works)
            refs.sort(key=lambda w: w.cited_by, reverse=True)
            candidates = [{"id": w.id, "title": w.title, "year": w.year,
                           "cited_by": w.cited_by} for w in refs[:60]]
            sel = prompts.select_related(
                title=ing.work.title, summary=ing.summary["summary"],
                related_text=related_text, candidates=candidates, top_k=fanout)
            by_id = {w.id: w for w in refs}
            return [{"work": by_id[s["id"]], "theme": s["theme"], "reason": s["reason"]}
                    for s in sel if s["id"] in by_id]

        # Mode B: no references in OpenAlex — mine them from the full text.
        if not ing.full_text:
            _log("  · no OpenAlex refs and no full text; skipping related-work mining", log)
            return []
        refs_text = pdfmod.references_section(ing.full_text)
        if not refs_text:
            _log("  · no reference list found in the PDF text; skipping mining", log)
            return []
        _log("  · no OpenAlex refs; mining related works from the PDF text...", log)
        items = prompts.extract_related_from_text(
            title=ing.work.title, summary=ing.summary["summary"],
            related_text=related_text, references_text=refs_text, top_k=fanout)
    except openalex.QuotaError:
        raise  # out of OpenAlex budget: stop the run (the vault is still rebuilt)
    except (ollama.OllamaError, openalex.OpenAlexError) as e:
        _log(f"  ! related-work selection failed ({e}); continuing", log)
        return []
    out = []
    for it in items:
        w = openalex.resolve_title(it["title"])
        if w and w.id != ing.work.id:
            out.append({"work": w, "theme": it["theme"], "reason": it["reason"]})
    return out


@dataclass
class _Node:
    ing: Ingested
    depth: int
    themes: list[str] = field(default_factory=list)


def add_paper(
    title: str,
    *,
    max_depth: Optional[int] = None,
    log: Optional[Callable[[str], None]] = None,
) -> dict:
    """Resolve ``title``, grow the graph breadth-first and regenerate the vault.

    Returns {id, title, slug, papers (int, this run), themes (int, after
    consolidation), errors (int, papers whose LLM step failed), note}.
    """
    config.ensure_dirs()
    db.init_db()
    cfg = config.CFG
    max_depth = cfg.max_depth if max_depth is None else max_depth

    _log(f"Resolving: {title}", log)
    main = openalex.resolve_title(title)
    if main is None:
        raise LookupError(f"could not resolve a paper for title: {title!r}")
    _log(f"Matched: {main.title} ({main.year}) — {main.cited_by} citations "
         f"[{main.id}]", log)

    from . import maintain  # local import: maintain imports this package's deps

    theme_members: dict[str, list[str]] = {}   # theme -> [paper_id]
    nodes: dict[str, _Node] = {}
    try:
        with db.session() as conn:
            preexisting = {r[0] for r in conn.execute("SELECT id FROM papers")}
            queue: deque[tuple[openalex.Work, int]] = deque([(main, 0)])
            queued = {main.id}
            processed = 0

            while queue:
                work, depth = queue.popleft()
                if processed >= cfg.max_papers:
                    _log(f"Reached max_papers={cfg.max_papers}; stopping expansion.", log)
                    break
                processed += 1

                ing = _ingest_work(conn, work, depth=depth, brief=(depth > 0), log=log)
                node = _Node(ing=ing, depth=depth)
                nodes[work.id] = node

                if depth >= max_depth:
                    continue

                related = _find_related(ing, fanout=cfg.fanout_at(depth), log=log)
                _log(f"  → {len(related)} related (d{depth}→d{depth+1}) "
                     f"for {work.title[:40]}", log)

                for r in related:
                    rw, theme = r["work"], r["theme"]
                    db.add_edge(conn, work.id, rw.id, "builds_on",
                                theme=theme, note=r["reason"])
                    if theme not in node.themes:
                        node.themes.append(theme)
                    members = theme_members.setdefault(theme, [])
                    if rw.id not in members:
                        members.append(rw.id)
                    if rw.id not in queued and processed + len(queue) < cfg.max_papers:
                        queue.append((rw, depth + 1))
                        queued.add(rw.id)
                # this paper also belongs to the themes of what it builds on
                for t in node.themes:
                    members = theme_members.setdefault(t, [])
                    if work.id not in members:
                        members.append(work.id)
                conn.commit()

            # shared-theme edges among all papers in a theme
            for members in theme_members.values():
                for i in range(len(members)):
                    for j in range(i + 1, len(members)):
                        db.add_edge(conn, members[i], members[j], "shares_theme")
                        db.add_edge(conn, members[j], members[i], "shares_theme")

            # incremental: connect this run's papers with papers already in the base
            linked = _cross_link_existing(conn, set(nodes), preexisting)
            if linked:
                _log(f"Cross-linked {linked} edge(s) with pre-existing papers.", log)
            conn.commit()
            row = db.get_paper(conn, main.id)
            main_note = row["note_path"] if row and row["note_path"] else f"papers/{main.slug()}.md"
    except BaseException:
        # Keep the vault in sync with whatever was committed, then re-raise.
        try:
            maintain.consolidate_themes(use_llm=False, log=log)
        except Exception as e:  # noqa: BLE001
            _log(f"Vault rebuild failed: {e}", log)
        raise

    # Consolidate themes across the whole base (LLM failures are logged, not
    # fatal), then re-project the vault from the DB.
    tstats = maintain.consolidate_themes(log=log)

    return {
        "id": main.id, "title": main.title,
        "slug": main_note.rsplit("/", 1)[-1][:-3],
        "papers": len(nodes), "themes": tstats.get("after", 0),
        "errors": sum(1 for n in nodes.values() if n.ing.failed),
        "note": str(cfg.vault_dir / main_note),
    }


def _cross_link_existing(conn, run_ids: set[str], preexisting: set[str]) -> int:
    """Add builds_on edges (theme-less) between this run's papers and papers
    that were already in the base, in both directions, from stored OpenAlex
    references. Returns the number of NEW edges."""
    refs = db.paper_refs(conn)
    n = 0
    for nid in sorted(run_ids):
        pairs = [(nid, rid) for rid in refs.get(nid, ()) if rid in preexisting]
        pairs += [(pid, nid) for pid in preexisting if nid in refs.get(pid, ())]
        for src, dst in pairs:
            if src == dst or db.edge_exists(conn, src, dst, "builds_on"):
                continue
            db.add_edge(conn, src, dst, "builds_on")
            n += 1
    return n
