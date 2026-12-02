"""papermine CLI.

Knowledge-base ("second brain") commands:

    pm add "<paper title>" [--depth N]   resolve, summarize, map related works, grow the graph
    pm show "<title|id>"                 show a paper's stored summary + neighbors
    pm search "<query>" [--raw]          full-text search the base (--raw: FTS5 syntax)
    pm graph                             print the current relation graph (text)
    pm consolidate [--full] [--no-llm]   merge theme labels; rebuild the Obsidian vault
    pm export [--out F] [--serve]        write a self-contained graph.html (serve on 127.0.0.1)
    pm config-check                      verify Ollama + storage are working

v0.3 corpus / topic knowledge-base commands (venues, ingest, screen, judge,
status, fetch, summarize, cite, dashboard, run) are registered from
``papermine.commands``; see ``pm -h``.
"""

from __future__ import annotations

import argparse
import http.server
import json
import socket
import sys
import urllib.parse
from pathlib import Path
from typing import Optional

from . import commands, config
from .store import db


def _fmt_authors(js: str, n: int = 4) -> str:
    try:
        a = json.loads(js or "[]")
    except (TypeError, ValueError):
        a = []
    if not a:
        return "?"
    return ", ".join(a[:n]) + (f", +{len(a) - n}" if len(a) > n else "")


def cmd_config_check(_args) -> int:
    c = config.CFG
    print(f"config file  : {c.config_file or '(none — defaults + env)'}")
    print(f"storage root : {c.storage_root}")
    print(f"  pdfs       : {c.pdf_dir}")
    print(f"  vault      : {c.vault_dir}")
    print(f"  db         : {c.db_path}")
    print(f"  cache      : {c.cache_dir}")
    print(f"  exports    : {c.export_dir}")
    print(f"ollama host  : {c.ollama.host}")
    print(f"ollama model : {c.ollama.model}  (think={c.ollama.think}, "
          f"num_ctx={c.ollama.num_ctx}, num_predict={c.ollama.num_predict})")
    print(f"models       : summarize={c.models.summarize}  screen={c.models.screen}")
    print(f"ollama key   : {'set' if c.ollama.api_key else 'MISSING'}")
    print(f"openalex key : {'set' if c.openalex_api_key else 'not set (shared keyless budget)'}")
    print(f"s2 key       : {'set' if c.s2_api_key else 'not set'}")
    try:
        config.ensure_dirs()
    except OSError as e:
        print(f"storage writable: NO — {e}", file=sys.stderr)
        return 1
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
    print(f"  {res['papers']} paper(s) in this run; the base now has "
          f"{res['themes']} theme(s) after consolidation")
    if res.get("errors"):
        print(f"  warning: {res['errors']} paper(s) could not be summarized this time "
              "(they are retried on the next run)")
    print(f"  note: {res['note']}")
    print(f"  Open the vault in Obsidian: {config.CFG.vault_dir}")
    return 0


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def cmd_show(args) -> int:
    with db.session() as conn:
        row = conn.execute(
            r"""SELECT * FROM papers
                WHERE id = ? OR title LIKE ? ESCAPE '\'
                ORDER BY (id = ?) DESC, (lower(title) = lower(?)) DESC,
                         depth, cited_by DESC
                LIMIT 1""",
            (args.query, f"%{_like_escape(args.query)}%", args.query, args.query),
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
    query = args.query if args.raw else db.safe_fts_query(args.query)
    if not query.strip():
        print("Empty query.", file=sys.stderr)
        return 2
    with db.session() as conn:
        try:
            rows = conn.execute(
                """SELECT p.* FROM papers_fts f JOIN papers p ON p.rowid = f.rowid
                   WHERE papers_fts MATCH ? ORDER BY bm25(papers_fts) LIMIT ?""",
                (query, args.limit),
            ).fetchall()
        except Exception as e:  # noqa: BLE001
            hint = " (FTS5 syntax; drop --raw for plain-text search)" if args.raw else ""
            print(f"Search error: {e}{hint}", file=sys.stderr)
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


def cmd_consolidate(args) -> int:
    from .pipeline import maintain
    try:
        stats = maintain.consolidate_themes(full=args.full, use_llm=not args.no_llm,
                                            log=lambda m: print(m))
    except Exception as e:  # noqa: BLE001
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(f"Themes: {stats['before']} -> {stats['after']}")
    return 0


def make_file_server(path: Path, host: str = "127.0.0.1",
                     port: int = 8000) -> http.server.ThreadingHTTPServer:
    """HTTP server that serves ONLY ``path`` (at ``/`` and ``/<name>``); every
    other path is 404, so nothing else in the directory is exposed."""
    path = Path(path).resolve()
    allowed = {"/", "/" + path.name, "/" + urllib.parse.quote(path.name)}

    class OneFileHandler(http.server.BaseHTTPRequestHandler):
        server_version = "papermine"
        sys_version = ""

        def _serve(self, body: bool) -> None:
            if urllib.parse.urlsplit(self.path).path not in allowed:
                self.send_error(404)
                return
            try:
                data = path.read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if body:
                self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            self._serve(True)

        def do_HEAD(self):  # noqa: N802
            self._serve(False)

        def log_message(self, fmt, *a):  # quieter than the default
            sys.stderr.write(f"[serve] {self.address_string()} {fmt % a}\n")

    class Server(http.server.ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True
        address_family = socket.AF_INET6 if ":" in host else socket.AF_INET

    return Server((host, port), OneFileHandler)


def cmd_export(args) -> int:
    from .pipeline import maintain
    out = maintain.export_html(Path(args.out) if args.out else None,
                               log=lambda m: print(m))
    if args.serve:
        try:
            httpd = make_file_server(out, args.host, args.port)
        except OSError as e:
            print(f"Cannot listen on {args.host}:{args.port}: {e}", file=sys.stderr)
            return 1
        bound_host, bound_port = httpd.server_address[:2]
        if args.host not in ("127.0.0.1", "localhost", "::1"):
            print(f"WARNING: listening on {bound_host} — reachable from other machines.",
                  file=sys.stderr)
        print(f"\nServing only {out.name} on http://{bound_host}:{bound_port}/")
        print(f"From your laptop:  ssh -L {bound_port}:localhost:{bound_port} <this-server>")
        print(f"then open:         http://localhost:{bound_port}/   (Ctrl-C to stop)")
        with httpd:
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                pass
    else:
        print(f"\nGraph written to: {out}")
        print("View it remotely by either:")
        print(f"  • scp it down:   scp <server>:{out} .  &&  open {out.name}")
        print("  • or:            ./pm export --serve   (then SSH port-forward)")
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
    pse.add_argument("--raw", action="store_true",
                     help="pass the query to SQLite FTS5 unchanged (operators, prefix*)")
    pse.set_defaults(func=cmd_search)

    pg = sub.add_parser("graph", help="print the relation graph")
    pg.set_defaults(func=cmd_graph)

    pc = sub.add_parser("consolidate", help="merge theme labels; rebuild the vault")
    pc.add_argument("--full", action="store_true",
                    help="re-group ALL original labels from scratch (not just new ones)")
    pc.add_argument("--no-llm", action="store_true",
                    help="only rebuild the Obsidian vault from the DB (no LLM call)")
    pc.set_defaults(func=cmd_consolidate)

    pe = sub.add_parser("export", help="write a self-contained interactive graph.html")
    pe.add_argument("--out", default=None, help="output path (default: <storage>/graph.html)")
    pe.add_argument("--serve", action="store_true",
                    help="also serve that one file over HTTP (for SSH port-forwarding)")
    pe.add_argument("--host", default="127.0.0.1",
                    help="address to bind with --serve (default 127.0.0.1)")
    pe.add_argument("--port", type=int, default=8000)
    pe.set_defaults(func=cmd_export)

    sub.add_parser("config-check", help="verify Ollama + storage").set_defaults(
        func=cmd_config_check)

    commands.register(sub)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except OSError as e:
        if "storage directory" in str(e):
            print(f"Error: {e}", file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    sys.exit(main())
