"""papermine CLI — build a paper knowledge base ("second brain").

    pm add "<paper title>"     resolve, summarize, map related works, grow the graph
    pm show "<title|id>"       show a paper's stored summary + neighbors
    pm search "<query>"        full-text search the base
    pm graph                   print the current relation graph (text)
    pm config-check            verify Ollama + storage are working
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional

from . import config
from .store import db


def _fmt_authors(js: str, n: int = 4) -> str:
    try:
        a = json.loads(js or "[]")
    except Exception:
        a = []
    if not a:
        return "?"
    return ", ".join(a[:n]) + (f", +{len(a) - n}" if len(a) > n else "")


def cmd_config_check(_args) -> int:
    c = config.CFG
    print(f"storage root : {c.storage_root}")
    print(f"  pdfs       : {c.pdf_dir}")
    print(f"  vault      : {c.vault_dir}")
    print(f"  db         : {c.db_path}")
    print(f"ollama model : {c.ollama.model}  (think={c.ollama.think}, "
          f"num_ctx={c.ollama.num_ctx}, num_predict={c.ollama.num_predict})")
    print(f"ollama key   : {'set' if c.ollama.api_key else 'MISSING'}")
    config.ensure_dirs()
    print(f"storage writable: {c.pdf_dir.exists() and c.vault_dir.exists()}")
    from .llm import ollama
    try:
        print("ollama healthcheck: ", end="", flush=True)
        print(f"OK ({ollama.healthcheck()!r})")
    except ollama.OllamaError as e:
        print(f"FAILED — {e}", file=sys.stderr)
        return 1
    return 0


def cmd_add(args) -> int:
    from .pipeline import build
    try:
        res = build.add_paper(args.title, max_depth=args.depth, log=lambda m: print(m))
    except LookupError as e:
        print(f"Not found: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(f"\nDone. {res['title']}")
    print(f"  {res['papers']} papers in this run across themes: "
          f"{', '.join(res['themes']) or '—'}")
    print(f"  note: {res['note']}")
    print(f"  Open the vault in Obsidian: {config.CFG.vault_dir}")
    return 0


def cmd_show(args) -> int:
    db.init_db()
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM papers WHERE id = ? OR title LIKE ? ORDER BY depth LIMIT 1",
            (args.query, f"%{args.query}%"),
        ).fetchone()
        if not row:
            print("No matching paper. Try `pm search`.", file=sys.stderr)
            return 2
        print(f"{row['title']} ({row['year']})")
        print(f"  {_fmt_authors(row['authors'], 99)}")
        print(f"  {row['venue'] or ''}  cited_by={row['cited_by']}  [{row['id']}]")
        if row["pdf_path"]:
            print(f"  PDF: {row['pdf_path']}")
        for label, key in (("Contribution", "contribution"), ("Dataset", "dataset"),
                           ("Methods", "methods"), ("Summary", "summary")):
            if row[key]:
                print(f"\n{label}:\n{row[key]}")
        nb = db.neighbors(conn, row["id"])
        if nb:
            print("\nRelated:")
            for e in nb:
                theme = f" [{e['theme']}]" if e["theme"] else ""
                print(f"  ({e['rel']}){theme} {e['dst_title']}")
        if row["note_path"]:
            print(f"\nnote: {row['note_path']}")
    return 0


def cmd_search(args) -> int:
    db.init_db()
    with db.session() as conn:
        try:
            rows = conn.execute(
                """SELECT p.* FROM papers_fts f JOIN papers p ON p.rowid = f.rowid
                   WHERE papers_fts MATCH ? ORDER BY bm25(papers_fts) LIMIT ?""",
                (args.query, args.limit),
            ).fetchall()
        except Exception as e:  # noqa: BLE001
            print(f"Search error: {e}", file=sys.stderr)
            return 2
    if not rows:
        print("No results.")
        return 0
    for r in rows:
        print(f"\n[{r['id']}] {r['title']} ({r['year']})  depth={r['depth']}")
        if r["contribution"]:
            print(f"    {r['contribution'][:150]}")
    print(f"\n{len(rows)} result(s).")
    return 0


def cmd_graph(args) -> int:
    db.init_db()
    with db.session() as conn:
        papers = {r["id"]: r for r in conn.execute("SELECT id,title,depth FROM papers")}
        edges = conn.execute(
            "SELECT src,dst,rel,theme FROM edges WHERE rel != 'shares_theme'").fetchall()
    if not papers:
        print("Base is empty. Add a paper with `pm add \"<title>\"`.")
        return 0
    print(f"Knowledge base: {len(papers)} papers, {len(edges)} edges\n")
    roots = [p for p in papers.values() if p["depth"] == 0]
    for root in roots:
        print(f"● {root['title']}")
        for e in edges:
            if e["src"] == root["id"] and e["dst"] in papers:
                theme = f" [{e['theme']}]" if e["theme"] else ""
                print(f"   └─{theme} {papers[e['dst']]['title']}")
    print(f"\nVisualize the full web in Obsidian: {config.CFG.vault_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pm", description="Paper knowledge base (second brain).")
    sub = p.add_subparsers(dest="cmd", required=True)

    pa = sub.add_parser("add", help="add a paper by title; build summary + relation graph")
    pa.add_argument("title")
    pa.add_argument("--depth", type=int, default=None,
                    help="recursion depth (default from config; 0=just this paper)")
    pa.set_defaults(func=cmd_add)

    ps = sub.add_parser("show", help="show a stored paper")
    ps.add_argument("query")
    ps.set_defaults(func=cmd_show)

    pse = sub.add_parser("search", help="full-text search the base")
    pse.add_argument("query")
    pse.add_argument("--limit", type=int, default=15)
    pse.set_defaults(func=cmd_search)

    pg = sub.add_parser("graph", help="print the relation graph")
    pg.set_defaults(func=cmd_graph)

    pc = sub.add_parser("consolidate", help="merge synonymous themes; rebuild the vault")
    pc.set_defaults(func=cmd_consolidate)

    pe = sub.add_parser("export", help="write a self-contained interactive graph.html")
    pe.add_argument("--out", default=None, help="output path (default: <storage>/graph.html)")
    pe.add_argument("--serve", action="store_true",
                    help="also serve it over HTTP for SSH port-forwarding")
    pe.add_argument("--port", type=int, default=8000)
    pe.set_defaults(func=cmd_export)

    sub.add_parser("config-check", help="verify Ollama + storage").set_defaults(
        func=cmd_config_check)
    return p


def cmd_consolidate(_args) -> int:
    from .pipeline import maintain
    db.init_db()
    stats = maintain.consolidate_themes(log=lambda m: print(m))
    print(f"Themes: {stats['before']} -> {stats['after']}")
    return 0


def cmd_export(args) -> int:
    from pathlib import Path
    from .pipeline import maintain
    db.init_db()
    out = maintain.export_html(Path(args.out) if args.out else None,
                               log=lambda m: print(m))
    if args.serve:
        import http.server, socketserver, functools, os
        directory = str(out.parent)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=directory)
        print(f"\nServing {directory} at http://localhost:{args.port}/{out.name}")
        print(f"From your laptop:  ssh -L {args.port}:localhost:{args.port} <this-server>")
        print(f"then open:         http://localhost:{args.port}/{out.name}   (Ctrl-C to stop)")
        with socketserver.TCPServer(("", args.port), handler) as httpd:
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                pass
    else:
        print(f"\nGraph written to: {out}")
        print(f"View it remotely by either:")
        print(f"  • scp it down:   scp <server>:{out} .  &&  open {out.name}")
        print(f"  • or:            ./pm export --serve   (then SSH port-forward)")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
