"""Readable Markdown copies of live searches (``pm live export``).

One file per search, ``<storage>/live-exports/<id>.md``: the query, status and
progress, the topic spec glm drafted, then every paper glm scored >= 1, best
first, with its venue, links, matched variants and glm's reason, the digest
re-score and the digest itself when one exists, and the TL;DR of the curated
full-paper summary when the paper has one. Abstracts are included for scores
2 and 3 (all scores with ``abstracts="all"``). ``index.md`` in the same folder
lists every search in the database and links the exported files.

The files are snapshots: export again to refresh them. The database stays the
record (docs/live-search.md); nothing here writes to it.
"""

from __future__ import annotations

import datetime as _dt
import sqlite3
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import store

SCORE_HEAD = {3: "Score 3: core", 2: "Score 2: a variant of the topic", 1: "Score 1: adjacent work"}
ABSTRACTS = ("strong", "all", "none")


def default_dir() -> Path:
    from .. import config

    return Path(config.CFG.storage_root) / "live-exports"


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _one_line(s: object) -> str:
    return " ".join(str(s or "").split())


def _authors(a: object, n: int = 3) -> str:
    names = [x for x in (a if isinstance(a, list) else str(a or "").split(", ")) if x]
    return ", ".join(names[:n]) + (" et al." if len(names) > n else "")


def _engine_for(conn_factory: Callable[[], sqlite3.Connection], origin: str):
    from .engine import Engine

    return Engine(conn_factory, None, origin=origin, log=lambda m: None)


def _spec_md(spec: Optional[dict]) -> list[str]:
    if not spec:
        return ["## Topic spec", "", "No spec yet (glm has not drafted it).", ""]
    out = ["## Topic spec", ""]
    for key, label in (("description", "Description"), ("core_definition", "Core"),
                       ("guard", "Guard (needed for scores 2 and 3)")):
        if _one_line(spec.get(key)):
            out.append(f"**{label}:** {_one_line(spec.get(key))}")
            out.append("")
    variants = spec.get("variants") or []
    if variants:
        out.append("**Variants:**")
        out.append("")
        for v in variants:
            line = f"- **{v.get('id')}** {_one_line(v.get('label'))}"
            if _one_line(v.get("inclusion")):
                line += f": {_one_line(v.get('inclusion'))}"
            if _one_line(v.get("exclusion")):
                line += f" *Not:* {_one_line(v.get('exclusion'))}"
            out.append(line)
        out.append("")
    rubric = spec.get("rubric") or {}
    if rubric:
        out.append("**Rubric:**")
        out.append("")
        out.extend(f"- {k}: {_one_line(rubric.get(k))}" for k in ("3", "2", "1", "0")
                   if _one_line(rubric.get(k)))
        out.append("")
    if spec.get("near_misses"):
        out.append("**Near misses (score 0):** " + "; ".join(_one_line(x) for x in spec["near_misses"]))
        out.append("")
    if spec.get("keywords"):
        out.append("**Search phrases** (they only order the reading queue): "
                   + ", ".join(_one_line(x) for x in spec["keywords"]))
        out.append("")
    return out


def _digest_md(row: dict) -> list[str]:
    from ..pipeline import digest as dmod

    data = row.get("data") or {}
    checks = row.get("checks") or {}
    rate = checks.get("pass_rate")
    head = f"Digest ({row.get('level')} text, {int(row.get('source_chars') or 0):,} characters"
    head += f", {round(100 * rate)}% of evidence quotes verified)" if isinstance(rate, (int, float)) else ")"
    out = [f"**{head}**", ""]
    if _one_line(data.get("tldr")):
        out.append(f"- **TL;DR:** {_one_line(data.get('tldr'))}")
    meta = []
    if _one_line(data.get("paper_type")):
        meta.append(f"type: {_one_line(data.get('paper_type'))}")
    areas = [_one_line(x) for x in data.get("research_areas") or [] if _one_line(x)]
    if areas:
        meta.append("areas: " + ", ".join(areas))
    if meta:
        out.append("- " + "; ".join(meta))
    out.extend(f"- **{label}:** {body}" for label, body in dmod.aspect_lines(data))
    refs = [r for r in data.get("key_references") or [] if isinstance(r, dict) and r.get("title")]
    if refs:
        out.append("- **Key references:** " + "; ".join(
            _one_line(r["title"]) + (f" ({r['year']})" if r.get("year") else "")
            + (f": {_one_line(r.get('why'))}" if _one_line(r.get("why")) else "") for r in refs))
    out.append("")
    return out


def _paper_md(conn: sqlite3.Connection, r: dict, variant_names: dict, *, abstract: bool) -> list[str]:
    from ..store import db

    p = r["paper"]
    full = conn.execute("SELECT abstract, landing_url, pdf_url FROM corpus WHERE id = ?",
                        (p["id"],)).fetchone()
    out = [f"### {r['score']} · {_one_line(p.get('title'))}", ""]
    venue, year = _one_line(p.get("venue")), p.get("year")
    where = venue if (year is None or str(year) in venue) else f"{venue} {year}".strip()
    bits = [where, _authors(p.get("authors")), f"`{p['id']}`"]
    links = []
    if full and full["landing_url"]:
        links.append(f"[page]({full['landing_url']})")
    if full and full["pdf_url"] and full["pdf_url"] != full["landing_url"]:
        links.append(f"[PDF]({full['pdf_url']})")
    out.append(" · ".join(b for b in bits + links if b))
    out.append("")
    vs = [f"{v} {variant_names[v]}" if v in variant_names else v for v in r.get("variants") or []]
    why = _one_line(r.get("why"))
    out.append(f"glm{' (title only)' if r.get('input') == 'title' else ''}: {why or '-'}"
               + (f" *Variants:* {', '.join(vs)}" if vs else ""))
    out.append("")
    if r.get("digest_score") is not None:
        out.append(f"After the digest: score {r['digest_score']}. {_one_line(r.get('digest_why'))}")
        out.append("")
    text = _one_line(full["abstract"] if full else p.get("abstract"))
    if abstract and text:
        out.append(f"> {text}")
        out.append("")
    dg = db.get_digest(conn, p["id"])
    if dg and dg.get("data"):
        out.extend(_digest_md(dg))
    sm = db.get_summary_v2(conn, p["id"])
    if sm and _one_line((sm.get("data") or {}).get("tldr")):
        out.append(f"Curated summary ({sm.get('level')}): {_one_line(sm['data']['tldr'])} "
                   f"Full summary: `./pm show {p['id']}`")
        out.append("")
    return out


def search_markdown(conn_factory: Callable[[], sqlite3.Connection], sid: str, *,
                    min_score: int = 1, abstracts: str = "strong") -> Optional[str]:
    """The Markdown copy of one search, or None when the id is unknown."""
    if abstracts not in ABSTRACTS:
        raise ValueError(f"abstracts must be one of {ABSTRACTS}")
    conn = conn_factory()
    conn.row_factory = sqlite3.Row
    store.ensure_tables(conn)
    row = store.get_search(conn, sid)
    if row is None:
        return None
    eng = _engine_for(conn_factory, row["origin"])
    try:
        view = eng.get_search(sid) or {}
        results = [r for r in eng.results(sid) if r["score"] >= min_score]
    finally:
        eng.close()
    spec = view.get("spec") or row.get("spec")
    label = _one_line((spec or {}).get("label")) or _one_line(row["query"])
    p = view.get("progress") or {}
    rel = p.get("relevant") or {}
    out = [f"# {label}", ""]
    status = row["status"] + (" (quick search done; it can continue to the full screening)"
                              if row.get("can_continue") else "")
    out.append(f"- **Query:** “{_one_line(row['query'])}”")
    out.append(f"- **Mode:** {row['mode']} · **Status:** {status} · **Search id:** `{sid}` "
               f"· **Started from:** {'the dashboard' if row['origin'] == 'hub' else 'the command line'}")
    out.append(f"- **Created:** {row.get('created')} · **Started:** {row.get('started') or '-'} "
               f"· **Finished:** {row.get('finished') or '-'} · **Exported:** {_now()}")
    if p:
        target = p.get("quick_batches") or p.get("total_batches")
        out.append(f"- **Read:** {int(p.get('read_papers') or 0):,} of {int(p.get('total_papers') or 0):,} "
                   f"papers ({p.get('done_batches')} of {target} batches)")
        out.append(f"- **Relevant:** {rel.get('3', 0)} at 3 · {rel.get('2', 0)} at 2 · {rel.get('1', 0)} at 1"
                   + (f" (this file lists scores {min_score} to 3)" if min_score > 1 else ""))
        if int(p.get("read_papers") or 0) < int(p.get("total_papers") or 0):
            out.append("- Papers not read yet have no score. Unread is not irrelevant.")
    if row.get("error"):
        out.append(f"- **Error:** {_one_line(row['error'])}")
    out.append("")
    out.extend(_spec_md(spec))
    names = {v.get("id"): _one_line(v.get("label")) for v in (spec or {}).get("variants") or []}
    for score in (3, 2, 1):
        group = [r for r in results if r["score"] == score]
        if score < min_score:
            continue
        out.append(f"## {SCORE_HEAD[score]} ({len(group)} papers)")
        out.append("")
        if not group:
            out.append("None.")
            out.append("")
        show_abs = abstracts == "all" or (abstracts == "strong" and score >= 2)
        for r in group:
            out.extend(_paper_md(conn, r, names, abstract=show_abs))
    out.append("---")
    out.append("glm's reasons are AI-generated and can be wrong; scores are from the title and "
               "abstract unless an 'After the digest' line says otherwise.")
    return "\n".join(out).rstrip() + "\n"


def index_markdown(conn_factory: Callable[[], sqlite3.Connection], out_dir: Path) -> str:
    """``index.md``: every search in the database, newest first, linking exported files."""
    conn = conn_factory()
    conn.row_factory = sqlite3.Row
    store.ensure_tables(conn)
    lines = ["# Live searches", "", f"Exported {_now()}. One file per search; export again "
             "(`./pm live export --all`) to refresh.", "",
             "| Search | Mode | Status | 3 / 2 / 1 | Read | File |", "|---|---|---|---|---|---|"]
    rows = store.list_searches(conn)
    engines: dict[str, object] = {}
    try:
        for s in rows:
            eng = engines.get(s["origin"])
            if eng is None:
                eng = engines[s["origin"]] = _engine_for(conn_factory, s["origin"])
            p = eng.progress(s["id"]) or {}
            rel = p.get("relevant") or {}
            label = _one_line((s.get("spec") or {}).get("label")) or _one_line(s["query"])
            f = out_dir / f"{s['id']}.md"
            link = f"[{s['id']}.md]({s['id']}.md)" if f.exists() else "not exported"
            read = f"{int(p.get('read_papers') or 0):,} of {int(p.get('total_papers') or 0):,}" if p else "-"
            lines.append(f"| {label.replace('|', '/')} | {s['mode']} | {s['status']} | "
                         f"{rel.get('3', 0)} / {rel.get('2', 0)} / {rel.get('1', 0)} | {read} | {link} |")
    finally:
        for eng in engines.values():
            eng.close()
    if not rows:
        lines.append("| (no live searches yet) | | | | | |")
    return "\n".join(lines) + "\n"


def export(conn_factory: Callable[[], sqlite3.Connection], ids: Iterable[str], out_dir: Path, *,
           min_score: int = 1, abstracts: str = "strong") -> tuple[list[Path], list[str]]:
    """Write ``<out_dir>/<id>.md`` for each id and refresh ``index.md``.
    Returns ``(written paths, unknown ids)``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written, unknown = [], []
    for sid in ids:
        md = search_markdown(conn_factory, sid, min_score=min_score, abstracts=abstracts)
        if md is None:
            unknown.append(sid)
            continue
        path = out_dir / f"{sid}.md"
        tmp = path.with_suffix(".md.tmp")
        tmp.write_text(md, encoding="utf-8")
        tmp.replace(path)
        written.append(path)
    (out_dir / "index.md").write_text(index_markdown(conn_factory, out_dir), encoding="utf-8")
    return written, unknown
