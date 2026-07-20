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
     paper's own related-work/reference text, then resolve each title on OpenAlex.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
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

    if existing and existing["summarized_at"]:
        summary = {k: existing[k] or "" for k in ("contribution", "dataset",
                                                   "methods", "summary")}
        _log(f"  · cached: {work.title[:60]}", log)
    else:
        _log(f"  · summarizing ({'brief' if brief else 'full'}, d{depth}): "
             f"{work.title[:56]}", log)
        summary = prompts.summarize_paper(
            title=work.title, abstract=work.abstract,
            full_text=full_text, brief=brief,
        )
        db.set_summary(conn, work.id, **summary)
    return Ingested(work=work, slug=slug, full_text=full_text, summary=summary)


def _find_related(ing: Ingested, *, fanout: int, log=None) -> list[dict]:
    """Return [{work, theme, reason}] — the key works this paper builds upon."""
    if fanout <= 0:
        return []
    text = ing.full_text or ing.work.abstract or ""
    related_text = pdfmod.related_work_section(text)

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
        out = []
        for s in sel:
            w = by_id.get(s["id"])
            if w:
                out.append({"work": w, "theme": s["theme"], "reason": s["reason"]})
        return out

    # Mode B: no references in OpenAlex — mine them from the PDF text.
    if not text:
        return []
    _log("  · no OpenAlex refs; mining related works from the PDF text...", log)
    items = prompts.extract_related_from_text(
        title=ing.work.title, summary=ing.summary["summary"],
        related_text=related_text,
        references_text=pdfmod.references_section(text), top_k=fanout)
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
    related: list[dict] = field(default_factory=list)  # for the note


def add_paper(
    title: str,
    *,
    max_depth: Optional[int] = None,
    log: Optional[Callable[[str], None]] = None,
) -> dict:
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

    theme_members: dict[str, list[str]] = {}   # theme -> [paper_id]
    nodes: dict[str, _Node] = {}

    with db.session() as conn:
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
            conn.commit()  # persist expensive summary immediately

            if depth >= max_depth:
                continue

            fanout = cfg.fanout_at(depth)
            related = _find_related(ing, fanout=fanout, log=log)
            _log(f"  → {len(related)} related (d{depth}→d{depth+1}) "
                 f"for {work.title[:40]}", log)

            for r in related:
                rw, theme = r["work"], r["theme"]
                db.add_edge(conn, work.id, rw.id, "builds_on",
                            theme=theme, note=r["reason"])
                node.related.append({"slug": rw.slug(), "title": rw.title,
                                     "theme": theme, "reason": r["reason"]})
                if theme not in node.themes:
                    node.themes.append(theme)
                theme_members.setdefault(theme, [])
                if rw.id not in theme_members[theme]:
                    theme_members[theme].append(rw.id)
                vault.upsert_theme_note(theme, rw.slug(), rw.title)
                if (rw.id not in queued and processed + len(queue) < cfg.max_papers):
                    queue.append((rw, depth + 1))
                    queued.add(rw.id)
            # this paper also belongs to the themes of what it builds on
            for t in node.themes:
                theme_members.setdefault(t, [])
                if work.id not in theme_members[t]:
                    theme_members[t].append(work.id)
                vault.upsert_theme_note(t, ing.slug, work.title)
            conn.commit()

        # shared-theme edges among all papers in a theme
        for members in theme_members.values():
            for i in range(len(members)):
                for j in range(i + 1, len(members)):
                    db.add_edge(conn, members[i], members[j], "shares_theme")
                    db.add_edge(conn, members[j], members[i], "shares_theme")

        # incremental: connect into papers already present before this run
        linked = _cross_link_existing(conn, main)
        if linked:
            _log(f"Cross-linked into {linked} pre-existing paper(s).", log)

        # write every node's note now that themes/related are settled
        for node in nodes.values():
            _write_note(conn, node.ing, depth=node.depth,
                        related=node.related, themes=node.themes)
        conn.commit()

    return {
        "id": main.id, "title": main.title, "slug": main.slug(),
        "papers": len(nodes), "themes": sorted(theme_members.keys()),
        "note": str(cfg.vault_dir / "papers" / f"{main.slug()}.md"),
    }


def _cross_link_existing(conn, main: openalex.Work) -> int:
    n = 0
    for rid in set(main.referenced_works):
        if db.get_paper(conn, rid):
            db.add_edge(conn, main.id, rid, "builds_on")
            n += 1
    return n


def _write_note(conn, ing: Ingested, *, depth: int, related: list[dict],
                themes: list[str]) -> None:
    w = ing.work
    path = vault.write_paper_note(
        slug=ing.slug, title=w.title, year=w.year, authors=w.authors,
        venue=w.venue, doi=w.doi, openalex_id=w.id, cited_by=w.cited_by,
        depth=depth,
        pdf_path=str(pdfmod.pdf_path(w.id)) if pdfmod.pdf_path(w.id).exists() else None,
        contribution=ing.summary["contribution"], dataset=ing.summary["dataset"],
        methods=ing.summary["methods"], summary=ing.summary["summary"],
        themes=themes, related=related,
    )
    db.set_note_path(conn, w.id, str(path))
