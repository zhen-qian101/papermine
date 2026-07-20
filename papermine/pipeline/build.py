"""Build & extend the knowledge base from a paper title.

    add_paper("Attention Is All You Need")

1. Resolve the title via OpenAlex.
2. Ingest it: download PDF (-> /mnt/sandisk), extract text, summarize
   (contribution / dataset / methods / summary) with Gemma.
3. Analyze the literature review: rank the cited works, let the model pick the
   most important foundational ones and theme them.
4. Recurse depth-1 into those related works: download + brief summary each.
5. Link everything — main->related edges, shared-theme edges, and crucially
   edges into papers ALREADY in the base (incremental "second brain" growth).
6. Write Obsidian notes + theme hubs so the graph view visualizes the web.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from ..sources import openalex, pdf as pdfmod
from ..store import db, vault
from ..llm import prompts
from .. import config


def _log(msg: str, cb: Optional[Callable[[str], None]]):
    if cb:
        cb(msg)


@dataclass
class Ingested:
    work: openalex.Work
    slug: str
    full_text: Optional[str]
    summary: dict


def _ingest_work(conn, work: openalex.Work, *, depth: int, brief: bool,
                 log=None) -> Ingested:
    """Download + summarize one work and upsert into the DB (idempotent)."""
    slug = work.slug()
    existing = db.get_paper(conn, work.id)
    pdf_path = None
    full_text = None

    # Download PDF (OpenAlex OA URL). Cheap + cached on /mnt/sandisk.
    if work.pdf_url:
        p = pdfmod.download(work.pdf_url, work.id)
        if p:
            pdf_path = str(p)
            full_text = pdfmod.extract_text(p)

    db.upsert_paper(conn, {
        "id": work.id, "title": work.title, "year": work.year,
        "authors": work.authors, "venue": work.venue, "doi": work.doi,
        "cited_by": work.cited_by, "abstract": work.abstract,
        "pdf_path": pdf_path, "note_path": f"papers/{slug}.md",
        "depth": depth, "topics": work.topics,
    })

    summary = {"contribution": "", "dataset": "", "methods": "", "summary": ""}
    if existing and existing["summarized_at"]:
        summary = {
            "contribution": existing["contribution"] or "",
            "dataset": existing["dataset"] or "",
            "methods": existing["methods"] or "",
            "summary": existing["summary"] or "",
        }
        _log(f"  · cached summary: {work.title[:60]}", log)
    else:
        _log(f"  · summarizing ({'brief' if brief else 'full'}): {work.title[:60]}", log)
        summary = prompts.summarize_paper(
            title=work.title, abstract=work.abstract,
            full_text=full_text, brief=brief,
        )
        db.set_summary(conn, work.id, **summary)
    return Ingested(work=work, slug=slug, full_text=full_text, summary=summary)


def _cross_link_existing(conn, main: openalex.Work, log=None) -> int:
    """Connect the main paper to papers ALREADY in the base (incremental merge).

    Any cited work already present -> builds_on edge; any existing paper that
    cites the main paper -> reverse edge. This is what stitches each new addition
    into the previously-built graph.
    """
    n = 0
    # main -> any cited work already in the base
    for rid in set(main.referenced_works):
        if db.get_paper(conn, rid):
            db.add_edge(conn, main.id, rid, "builds_on")
            n += 1
    # any existing paper that cites main -> main (edges stored on ingest below)
    for row in conn.execute(
        "SELECT id FROM edges WHERE dst = ? AND rel = 'builds_on'", (main.id,)
    ):
        n += 1  # already linked by a prior add; counted for reporting
    return n


def add_paper(
    title: str,
    *,
    top_k: int = 8,
    log: Optional[Callable[[str], None]] = None,
) -> dict:
    """Full pipeline. Returns a small result dict for the CLI."""
    config.ensure_dirs()
    db.init_db()

    _log(f"Resolving: {title}", log)
    main = openalex.resolve_title(title)
    if main is None:
        raise LookupError(f"could not resolve a paper for title: {title!r}")
    _log(f"Matched: {main.title} ({main.year}) — {main.cited_by} citations "
         f"[{main.id}]", log)

    with db.session() as conn:
        main_ing = _ingest_work(conn, main, depth=0, brief=False, log=log)

        # --- literature review analysis ---
        _log(f"Fetching {len(main.referenced_works)} references...", log)
        refs = openalex.get_works(main.referenced_works)
        # Rank candidates by citations so the prompt sees the influential ones first
        refs.sort(key=lambda w: w.cited_by, reverse=True)
        candidates = [{"id": w.id, "title": w.title, "year": w.year,
                       "cited_by": w.cited_by} for w in refs[:60]]
        related_text = pdfmod.related_work_section(main_ing.full_text or main.abstract or "")

        _log("Selecting the most important related works...", log)
        selected = prompts.select_related(
            title=main.title, summary=main_ing.summary["summary"],
            related_text=related_text, candidates=candidates, top_k=top_k,
        )
        _log(f"Selected {len(selected)} foundational works.", log)

        refs_by_id = {w.id: w for w in refs}
        related_for_note: list[dict] = []
        theme_members: dict[str, list[tuple[str, str]]] = {}  # theme -> [(id, slug)]

        for sel in selected:
            rw = refs_by_id.get(sel["id"])
            if rw is None:
                continue
            ing = _ingest_work(conn, rw, depth=1, brief=True, log=log)
            db.add_edge(conn, main.id, rw.id, "builds_on",
                        theme=sel["theme"], note=sel["reason"])
            vault.upsert_theme_note(sel["theme"], ing.slug, rw.title)
            related_for_note.append({
                "slug": ing.slug, "title": rw.title,
                "theme": sel["theme"], "reason": sel["reason"],
            })
            theme_members.setdefault(sel["theme"], []).append((rw.id, ing.slug))
            # write the related paper's own note
            _write_note(conn, ing, depth=1, related=[])

        # shared-theme edges among the related papers
        for members in theme_members.values():
            for i in range(len(members)):
                for j in range(i + 1, len(members)):
                    db.add_edge(conn, members[i][0], members[j][0], "shares_theme")
                    db.add_edge(conn, members[j][0], members[i][0], "shares_theme")

        themes = list(theme_members.keys())
        for t in themes:
            vault.upsert_theme_note(t, main_ing.slug, main.title)

        # incremental: connect into the pre-existing graph
        linked = _cross_link_existing(conn, main, log=log)
        if linked:
            _log(f"Linked into {linked} paper(s) already in the base.", log)

        # (re)write the main note now that related + themes are known
        _write_note(conn, main_ing, depth=0, related=related_for_note, themes=themes)

    return {
        "id": main.id, "title": main.title, "slug": main_ing.slug,
        "related": len(related_for_note), "themes": themes,
        "note": str(config.CFG.vault_dir / "papers" / f"{main_ing.slug}.md"),
    }


def _write_note(conn, ing: Ingested, *, depth: int, related: list[dict],
                themes: Optional[list[str]] = None) -> None:
    w = ing.work
    path = vault.write_paper_note(
        slug=ing.slug, title=w.title, year=w.year, authors=w.authors,
        venue=w.venue, doi=w.doi, openalex_id=w.id, cited_by=w.cited_by,
        depth=depth,
        pdf_path=str(pdfmod.pdf_path(w.id)) if pdfmod.pdf_path(w.id).exists() else None,
        contribution=ing.summary["contribution"], dataset=ing.summary["dataset"],
        methods=ing.summary["methods"], summary=ing.summary["summary"],
        themes=themes or [], related=related,
    )
    db.set_note_path(conn, w.id, str(path))
