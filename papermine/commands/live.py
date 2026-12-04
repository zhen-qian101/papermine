"""Live topic search commands: ``pm live search | status | export | serve | token | digest``.

    pm live search "<query>" [--full] [--quick-batches N] [--dry-llm] [--yes]
    pm live search --resume ID [--full] [--dry-llm] [--yes]
    pm live status [--limit N]
    pm live export [ID... | --all] [--out DIR] [--min-score N] [--abstracts all|strong|none] [--stdout]
    pm live serve [--hub URL] [--once] [--dry-llm]
    pm live token [--show] [--dev-vars]
    pm live digest PID... [--no-fetch] [--force]      (same as ``pm digest``)

``pm live search`` runs one search in this process, without the hub: it prints
the instant keyword matches (not yet read by glm), the glm-drafted spec, then
one line per glm batch. A quick search (default) reads the first
``[live].quick_batches`` batches; ``--full`` reads every paper after you
confirm the spec (``--yes`` skips the question). Ctrl-C pauses the search;
``--resume ID`` continues it without re-reading anything (``--resume ID
--full`` turns a finished quick search into the full screening).
``--dry-llm`` replaces every glm call with a deterministic fake (testing only:
its verdicts are meaningless and its spec label starts with "[fake]").

``pm live export`` writes a readable Markdown copy of searches (spec, every paper
scored >= 1 with glm's reason, digests, curated summary TL;DRs) to
``<storage>/live-exports/<id>.md`` plus an ``index.md``; ``--stdout`` prints one.

``pm live serve`` is the runner that connects this machine to the dashboard's
live hub (``papermine/live/runner.py``, docs/live-search.md §4.2, §5): it polls
for commands, runs the searches and digests with glm (one call at a time) and
sends events back. ``--once`` does one poll/handle/flush cycle without glm
(tests, smoke checks); ``--dry-llm`` fakes glm (testing only, loud banner).

``pm live token`` makes a new random runner token and writes it into
``config.local.toml`` as ``[live] runner_token`` (only that line changes; the
file stays mode 600); ``--dev-vars`` also writes ``dashboard/.dev.vars`` for
``wrangler dev``. Only the last 4 characters are printed unless ``--show``,
which prints the token alone on stdout so it can be piped into
``npx wrangler secret put RUNNER_TOKEN``.
"""

from __future__ import annotations

import math
import os
import re
import secrets
import sys
import time
import tomllib
from pathlib import Path
from typing import Optional

from ..config import ROOT

TERMINAL = ("done", "stopped", "failed", "paused")

# Files `pm live token` writes. Module attributes so tests point them at tmp files.
CONFIG_LOCAL = ROOT / "config.local.toml"
DEV_VARS = ROOT / "dashboard" / ".dev.vars"
DEV_GITIGNORE = ROOT / "dashboard" / ".gitignore"
DEV_EMAIL = "dev@localhost"


def _fmt_eta(s: Optional[float]) -> str:
    if s is None:
        return "ETA ?"
    s = int(s)
    if s < 90:
        return f"ETA {s}s"
    if s < 5400:
        return f"ETA {round(s / 60)} min"
    return f"ETA {s / 3600:.1f} h"


class _Printer:
    """Event sink for the local run: concise progress lines on stdout."""

    def __init__(self, top: int = 10):
        self.top = top
        self.progress: dict = {}
        self.plan: dict = {}

    def __call__(self, ev: dict) -> None:
        t, d = ev["type"], ev["data"]
        fn = getattr(self, "_" + t, None)
        if fn is not None:
            fn(d)

    def _status(self, d: dict) -> None:
        msg = f" — {d['message']}" if d.get("message") else ""
        err = f" — ERROR: {d['error']}" if d.get("error") else ""
        print(f"[{d['status']}]{msg}{err}", flush=True)

    def _keyword_results(self, d: dict) -> None:
        papers = d.get("papers") or []
        print(f"\nKeyword matches: {d.get('total_matches', 0):,} (BM25 over title + abstract; "
              "NOT read by glm — only an early look)", flush=True)
        for i, p in enumerate(papers[: self.top], start=1):
            print(f"  {i:2}. {p['title'][:100]}  ({p['venue']})")
        print(flush=True)

    def _spec(self, d: dict) -> None:
        spec = d["spec"]
        secs = f" in {d['seconds']:.0f}s" if d.get("seconds") else ""
        print(f"\nSpec{secs}: {spec['label']}\n  {spec['rewritten_query']}")
        if spec.get("guard"):
            print(f"  guard: {spec['guard']}")
        for v in spec["variants"]:
            print(f"  {v['id']:>3} {v['label']}")
        print(f"  search phrases (ordering only): {', '.join(spec['keywords'][:12])}"
              + (" …" if len(spec["keywords"]) > 12 else ""), flush=True)

    def _plan(self, d: dict) -> None:
        self.plan = d
        quick = d.get("quick_batches") or 0              # 0 for a full screening
        print(f"Plan: {d['total_batches']:,} batches / {d['total_papers']:,} papers "
              f"({d['title_batches']} title-only, {d['random_batches']} fully random)"
              + (f"; quick search = first {quick} batches" if quick > 0 else ""), flush=True)

    def _progress(self, d: dict) -> None:
        self.progress = d or {}

    def _batch_done(self, d: dict) -> None:
        rel: dict[int, int] = {}
        for r in d.get("results") or []:
            rel[r["score"]] = rel.get(r["score"], 0) + 1
        split = " ".join(f"{k}:{rel[k]}" for k in (3, 2, 1) if rel.get(k))
        print(f"batch {d['batch_no']:>4} ({d['kind']}, {d['n']} papers): "
              f"{len(d.get('results') or [])} relevant{f' ({split})' if split else ''} "
              f"in {d['seconds']:.0f}s", flush=True)

    def _batch_retry(self, d: dict) -> None:
        # attempt = the number of the try now starting (2 = the first retry)
        print(f"batch {d['batch_no']:>4} try {d['attempt']}: {d['reason']}", flush=True)

    def _batch_failed(self, d: dict) -> None:
        print(f"batch {d['batch_no']:>4} FAILED (stays pending, retried later): {d['reason']}",
              flush=True)

    def _waiting_slot(self, d: dict) -> None:
        print(f"waiting {d['seconds']}s for the shared glm slot (another papermine process "
              "holds it; max_concurrency=1)", flush=True)

    def summary_line(self) -> str:
        p = self.progress
        if not p:
            return ""
        rel = p.get("relevant") or {}
        n_rel = sum(int(rel.get(k, 0)) for k in ("1", "2", "3"))
        target = p.get("quick_batches") or p.get("total_batches")
        return (f"  read {p['read_papers']:,}/{p['total_papers']:,} papers · batches "
                f"{p['done_batches']}/{target} · {n_rel} relevant "
                f"(3:{rel.get('3', 0)} 2:{rel.get('2', 0)} 1:{rel.get('1', 0)}) · "
                f"{_fmt_eta(p.get('eta_s'))}")


def _engine(args, printer: _Printer, scope: Optional[list[str]] = None):
    from ..live import fake
    from ..live.engine import Engine
    from ..store import db

    fns = fake.functions() if args.dry_llm else {}
    return Engine(db.connect, printer, origin="local", quick_batches=args.quick_batches,
                  scope=scope, **fns)


def _confirm_full(eng, sid: str, yes: bool) -> bool:
    """Ask before a full screening (it costs hours of the single glm slot)."""
    conn = eng._conn()
    n_abs, n_all = conn.execute("SELECT SUM(abstract IS NOT NULL AND trim(abstract) != ''), "
                                "COUNT(*) FROM corpus").fetchone()
    from ..config import CFG
    n_abs, n_all = int(n_abs or 0), int(n_all or 0)
    batches = math.ceil(n_abs / CFG.live.batch_size) + \
        math.ceil((n_all - n_abs) / CFG.live.title_batch_size)
    lo, hi = batches * 17 / 3600, batches * 32 / 3600      # measured 17-32 s per batch at max
    print(f"\nFull screening: glm reads all {n_all:,} papers in ~{batches:,} batches "
          f"(~{lo:.1f}-{hi:.1f} h at think={CFG.live.think}, one glm slot).")
    if yes:
        return True
    if not sys.stdin.isatty():
        print("Not a terminal: pass --yes to start the full screening.", file=sys.stderr)
        return False
    try:
        ans = input("Start the full screening with this spec? [y/N] ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes")


def _print_results(eng, sid: str, top: int) -> None:
    res = eng.results(sid)
    if not res:
        print("\nNo paper scored >= 1 yet.")
        return
    print(f"\nTop results ({len(res)} papers scored >= 1; showing {min(top, len(res))}):")
    for r in res[:top]:
        p = r["paper"]
        tag = " [title only]" if r["input"] == "title" else ""
        print(f"  {r['score']}  {p['title'][:95]}  ({p['venue']}){tag}\n"
              f"       {', '.join(r['variants']) or '-'}: {r['why']}")


def _drive(eng, sid: str, printer: _Printer, args) -> int:
    """Run the search until it is done/paused/stopped/failed (or awaits review)."""
    last_line = 0.0
    idle = 0
    while True:
        eng.run_keyword_jobs()
        s = eng.get_search(sid)
        if s is None:
            print("Error: the search was deleted.", file=sys.stderr)
            return 1
        if s["status"] == "review":
            if not _confirm_full(eng, sid, args.yes):
                print(f"Spec saved. Start later with: pm live search --resume {sid} --yes")
                return 0
            eng.handle_command({"kind": "search.start", "search_id": sid, "payload": {}})
            continue
        if s["status"] in TERMINAL:
            break
        if eng.run_one_glm_task():
            idle = 0
            if printer.progress and time.monotonic() - last_line > 0.5:
                print(printer.summary_line(), flush=True)
                last_line = time.monotonic()
        elif not eng.has_fast_work():
            # Active but nothing runnable: cannot happen by design; never spin forever.
            idle += 1
            if idle > 50:
                print(f"Error: search {sid} is {s['status']!r} but has no work left; "
                      f"try `pm live search --resume {sid}`.", file=sys.stderr)
                return 1
            time.sleep(0.2)
    s = eng.get_search(sid)
    _print_results(eng, sid, args.top)
    if s["status"] == "done" and s["can_continue"]:
        print(f"\nOnly part of the corpus was read. Continue with the full screening "
              f"(nothing is re-read):\n  pm live search --resume {sid} --full")
    if s["status"] == "failed":
        print(f"\nThe search failed: {s['error']}\nRetry with: pm live search --resume {sid}",
              file=sys.stderr)
        return 1
    return 0


def cmd_search(args) -> int:
    from ..live.engine import ACTIVE
    from ..llm.ollama import OllamaError

    if bool(args.query) == bool(args.resume):
        print('Error: give a QUERY, or --resume ID (not both).', file=sys.stderr)
        return 2
    if args.quick_batches is not None and args.quick_batches < 1:
        print("Error: --quick-batches must be >= 1.", file=sys.stderr)
        return 2
    printer = _Printer()
    if args.dry_llm:
        print("--dry-llm: glm is replaced by a deterministic fake; the verdicts are meaningless.")
    sid = args.resume
    if sid is None:
        from ..live.engine import new_search_id
        sid = new_search_id()
    eng = _engine(args, printer, scope=[sid])
    try:
        if args.resume:
            s = eng.get_search(sid)
            if s is None:
                print(f"Error: no local search {sid!r} (see `pm live status`).", file=sys.stderr)
                return 1
            if s["status"] in ACTIVE:
                # left active by a process that died (closed terminal, kill): pick its
                # work up again (an interrupted plan is rebuilt, scoring continues at
                # the first unfinished batch)
                eng.resume(message="resuming an interrupted run")
                s = eng.get_search(sid)
            if args.full and s["mode"] == "quick":
                eng.handle_command({"kind": "search.control", "search_id": sid,
                                    "payload": {"action": "continue_full"}})
            elif s["status"] in ("paused", "stopped", "failed"):
                eng.handle_command({"kind": "search.control", "search_id": sid,
                                    "payload": {"action": "resume"}})
            elif s["status"] == "done":
                print(f"Search {sid} is already done.")
                _print_results(eng, sid, args.top)
                return 0
        else:
            print(f"Search {sid} ({'full screening' if args.full else 'quick search'}): "
                  f"{args.query!r}", flush=True)
            eng.create_search(args.query, "full" if args.full else "quick", search_id=sid)
        return _drive(eng, sid, printer, args)
    except KeyboardInterrupt:
        # The batch in flight is not recorded; it is read again on resume.
        eng.handle_command({"kind": "search.control", "search_id": sid,
                            "payload": {"action": "pause"}})
        print(f"\nInterrupted. Search {sid} is paused; continue with:\n"
              f"  pm live search --resume {sid}", file=sys.stderr)
        return 130
    except OllamaError as e:                   # setup errors (e.g. a missing key)
        print(f"Error: {e}", file=sys.stderr)
        return 1
    finally:
        eng.close()


def cmd_status(args) -> int:
    from ..live.engine import Engine
    from ..store import db

    eng = Engine(db.connect, None, origin="local")
    try:
        rows = eng.list_searches(limit=args.limit, all_origins=True)
    finally:
        eng.close()
    if not rows:
        print("No live searches yet. Try: pm live search \"<topic>\"")
        return 0
    print(f"{'ID':12}  {'ORIGIN':6} {'MODE':5} {'STATUS':8} {'BATCHES':>11} {'READ':>15} "
          f"{'3/2/1':>11}  LABEL / QUERY")
    for s in rows:
        p = s["progress"] or {}
        rel = p.get("relevant") or {}
        target = p.get("quick_batches") or p.get("total_batches")
        batches = f"{p['done_batches']}/{target}" if p else "-"
        read = f"{p['read_papers']:,}/{p['total_papers']:,}" if p else "-"
        r321 = f"{rel.get('3', 0)}/{rel.get('2', 0)}/{rel.get('1', 0)}" if p else "-"
        status = s["status"] + ("+" if s["can_continue"] else "")
        label = s.get("label") or s["query"]
        print(f"{s['id']:12}  {s['origin']:6} {s['mode']:5} {status:8} {batches:>11} {read:>15} "
              f"{r321:>11}  {label[:60]}")
        if s.get("error"):
            print(f"{'':14}error: {s['error'][:150]}")
    print("('+' = quick search done; `pm live search --resume ID --full` reads the rest)")
    return 0


# ------------------------------------------------------------------ export
def cmd_export(args) -> int:
    from ..live import export as ex
    from ..live import store as lstore
    from ..store import db

    ids = list(dict.fromkeys(args.ids or []))
    if args.all:
        conn = db.connect()
        try:
            lstore.ensure_tables(conn)
            ids += [s["id"] for s in lstore.list_searches(conn) if s["id"] not in ids]
        finally:
            conn.close()
    if not ids:
        print("Name one or more search ids (see `pm live status`) or use --all.", file=sys.stderr)
        return 2
    if args.stdout:
        if len(ids) != 1:
            print("--stdout prints one search; name exactly one id.", file=sys.stderr)
            return 2
        md = ex.search_markdown(db.connect, ids[0], min_score=args.min_score,
                                abstracts=args.abstracts)
        if md is None:
            print(f"No live search with id {ids[0]!r}.", file=sys.stderr)
            return 1
        sys.stdout.write(md)
        return 0
    out = Path(args.out) if args.out else ex.default_dir()
    written, unknown = ex.export(db.connect, ids, out, min_score=args.min_score,
                                 abstracts=args.abstracts)
    for p in written:
        print(p)
    print(f"{out / 'index.md'} (index of all searches)")
    for sid in unknown:
        print(f"No live search with id {sid!r}.", file=sys.stderr)
    return 1 if unknown else 0


# ------------------------------------------------------------------ serve / digest
def cmd_serve(args) -> int:
    from ..live import runner

    return runner.serve(args.hub, once=args.once, dry_llm=args.dry_llm)


def cmd_digest(args) -> int:
    """``pm live digest`` = ``pm digest``: one implementation, two names."""
    from .kb import cmd_digest as digest

    return digest(args)


# ------------------------------------------------------------------ token
_HEADER = re.compile(r"^\s*\[\[?\s*([^\]]*?)\s*\]\]?\s*(?:#.*)?$")
_TOKEN_KEY = re.compile(r"^(\s*)runner_token\s*=")
_TOKEN_OK = re.compile(r"^[A-Za-z0-9_-]{16,200}$")


def _toggle_multiline(line: str, open_delim: Optional[str]) -> Optional[str]:
    """Track TOML multi-line strings so a "[x]" inside one is not taken for a header."""
    if open_delim is not None:
        return None if line.count(open_delim) % 2 == 1 else open_delim
    for delim in ('"""', "'''"):
        if line.count(delim) % 2 == 1:
            return delim
    return None


def set_runner_token_text(text: str, token: str) -> str:
    """``text`` with ``runner_token = "<token>"`` inside ``[live]``: an existing
    ``runner_token`` line there is replaced, else the line is added at the end of
    the section, else a ``[live]`` section is appended. Nothing else changes."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    entry = f'runner_token = "{token}"'
    start = key_at = last = None
    in_string: Optional[str] = None
    for i, line in enumerate(lines):
        body = line.rstrip("\r\n")
        if in_string is None:
            m = _HEADER.match(body)
            if m:
                if start is not None:
                    break                      # the next table ends [live]
                if m.group(1) == "live" and not body.lstrip().startswith("[["):
                    start = i
                in_string = _toggle_multiline(body, None)
                continue
            if start is not None and key_at is None and _TOKEN_KEY.match(body):
                key_at = i
        if start is not None and body.strip() and (in_string is not None
                                                   or not body.lstrip().startswith("#")):
            last = i                           # last line of the section's values
        in_string = _toggle_multiline(body, in_string)
    if key_at is not None:
        old = lines[key_at]
        ending = old[len(old.rstrip("\r\n")):] or ""
        lines[key_at] = _TOKEN_KEY.match(old).group(1) + entry + ending
        return "".join(lines)
    if start is not None:
        at = (last if last is not None else start) + 1
        if not lines[at - 1].endswith(("\n", "\r")):
            lines[at - 1] += nl
        lines.insert(at, entry + nl)
        return "".join(lines)
    out = text
    if out and not out.endswith(("\n", "\r")):
        out += nl
    if out.strip():
        out += nl
    return out + "[live]" + nl + entry + nl


def _without_token(cfg: dict) -> dict:
    out = dict(cfg)
    live = dict(out.get("live") or {})
    live.pop("runner_token", None)
    if live:
        out["live"] = live
    else:
        out.pop("live", None)
    return out


def _write_private(path: Path, text: str) -> None:
    """Atomic replace with mode 600 (a temp file in the same directory)."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_runner_token(path: Path, token: str) -> Path:
    """Set ``[live] runner_token`` in the TOML file at ``path`` (must exist).

    The file is edited as text, so comments and layout stay as they are, and the
    result is checked with ``tomllib``: refused (ValueError) unless the token is
    the only value that changed. Never prints any value from the file."""
    if not _TOKEN_OK.match(token):
        raise ValueError("refusing an unusual token (expected 16+ url-safe characters)")
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(
            f"{path} not found. Create it first (cp config.example.toml config.local.toml; "
            "chmod 600 config.local.toml), then run `pm live token` again.")
    real = path.resolve()
    with open(real, encoding="utf-8", newline="") as f:
        text = f.read()
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{path.name} is not valid TOML ({e}); fix it first") from None
    new_text = set_runner_token_text(text, token)
    try:
        after = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError:
        after = {}
    if (after.get("live") or {}).get("runner_token") != token \
            or _without_token(after) != _without_token(before):
        raise ValueError(f"could not place runner_token safely in {path.name}; add it by hand "
                         "under [live] (runner_token = \"...\")")
    _write_private(real, new_text)
    return real


def set_dev_vars_text(text: str, token: str) -> str:
    """``.dev.vars`` with ``RUNNER_TOKEN=<token>`` (replaced or added) and
    ``LIVE_DEV_EMAIL`` (added when missing); other lines are kept."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    out, seen_token = [], False
    for line in lines:
        if re.match(r"^\s*RUNNER_TOKEN\s*=", line):
            if not seen_token:
                out.append(f"RUNNER_TOKEN={token}")
                seen_token = True
            continue                            # a duplicate would shadow the new value
        out.append(line)
    if not seen_token:
        out.append(f"RUNNER_TOKEN={token}")
    if not any(re.match(r"^\s*LIVE_DEV_EMAIL\s*=", x) for x in out):
        out.append(f"LIVE_DEV_EMAIL={DEV_EMAIL}")
    return nl.join(out) + nl


def write_dev_vars(path: Path, token: str) -> Path:
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    real = path.resolve() if path.exists() else path
    _write_private(real, set_dev_vars_text(text, token))
    return real


def _dev_vars_ignored(gitignore: Path) -> bool:
    try:
        rules = {x.strip() for x in gitignore.read_text(encoding="utf-8").splitlines()}
    except OSError:
        return False
    return bool(rules & {".dev.vars", "/.dev.vars", ".dev.vars*", "*.dev.vars"})


def cmd_token(args) -> int:
    from ..config import CFG

    token = secrets.token_urlsafe(32)
    info = sys.stderr if args.show else sys.stdout   # --show: stdout carries the token only
    try:
        path = write_runner_token(CONFIG_LOCAL, token)
    except (OSError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(f"New runner token written to {path} ([live] runner_token, mode 600): "
          f"...{token[-4:]}", file=info)
    if args.dev_vars:
        try:
            dv = write_dev_vars(DEV_VARS, token)
        except OSError as e:
            print(f"Error: cannot write {DEV_VARS}: {e}", file=sys.stderr)
            return 1
        print(f"Also written to {dv} (RUNNER_TOKEN, LIVE_DEV_EMAIL; for `wrangler dev`).",
              file=info)
        if not _dev_vars_ignored(DEV_GITIGNORE):
            print(f"WARNING: {DEV_GITIGNORE} does not list .dev.vars; add it before committing.",
                  file=sys.stderr)
    if os.environ.get("PM_LIVE_TOKEN"):
        print("Note: PM_LIVE_TOKEN is set in this environment and overrides the file.",
              file=sys.stderr)
    if CFG.config_file is not None and CFG.config_file.resolve() != path:
        print(f"Note: papermine currently loads {CFG.config_file}, not this file.",
              file=sys.stderr)
    print("Next: give the Worker the same value (it asks for it), then restart "
          "`pm live serve`:\n  cd dashboard && npx wrangler secret put RUNNER_TOKEN\n"
          "or make a new token and pipe it in without showing it:\n"
          "  ./pm live token --show | (cd dashboard && npx wrangler secret put RUNNER_TOKEN)",
          file=info)
    if args.show:
        print(token, flush=True)
    return 0


def register(sub) -> None:
    """Register ``pm live`` (search, status, export, serve, token, digest)."""
    p = sub.add_parser("live", help="live topic search: glm reads the corpus for a query")
    lsub = p.add_subparsers(dest="live_cmd", required=True)

    ps = lsub.add_parser("search", help="run a live search locally (no hub), printing progress")
    ps.add_argument("query", nargs="?", default=None, help="the topic, in plain words")
    ps.add_argument("--full", action="store_true",
                    help="full screening: glm reads every paper (hours; asks first)")
    ps.add_argument("--quick-batches", type=int, default=None, metavar="N",
                    help="batches a quick search reads (default [live].quick_batches)")
    ps.add_argument("--resume", default=None, metavar="ID",
                    help="continue a paused/stopped/failed local search, or one left "
                         "running by a process that died (with --full: turn a quick "
                         "search into the full screening)")
    ps.add_argument("--dry-llm", action="store_true",
                    help="deterministic fake instead of glm (testing only)")
    ps.add_argument("--yes", "-y", action="store_true",
                    help="start the full screening without asking")
    ps.add_argument("--top", type=int, default=20, help="results to print at the end")
    ps.set_defaults(func=cmd_search)

    pst = lsub.add_parser("status", help="list live searches in the local DB with progress")
    pst.add_argument("--limit", type=int, default=20)
    pst.set_defaults(func=cmd_status)

    pe = lsub.add_parser("export", help="write readable Markdown copies of live searches "
                                        "(<storage>/live-exports/)")
    pe.add_argument("ids", nargs="*", metavar="ID", help="search id(s), see `pm live status`")
    pe.add_argument("--all", action="store_true", help="every search in the database")
    pe.add_argument("--out", default=None, metavar="DIR",
                    help="output folder (default <storage>/live-exports)")
    pe.add_argument("--min-score", type=int, choices=(1, 2, 3), default=1,
                    help="lowest glm score to list (default 1)")
    pe.add_argument("--abstracts", choices=("strong", "all", "none"), default="strong",
                    help="include abstracts for scores 2-3 (strong, default), every score, or none")
    pe.add_argument("--stdout", action="store_true", help="print one search instead of writing files")
    pe.set_defaults(func=cmd_export)

    pv = lsub.add_parser("serve", help="run the live-search runner: connect this machine to "
                                       "the dashboard hub (polls; outbound only)")
    pv.add_argument("--hub", default=None, metavar="URL",
                    help="hub origin (default [live].hub_url); https, or http for localhost")
    pv.add_argument("--once", action="store_true",
                    help="one poll/handle/flush cycle without glm, then exit (smoke test)")
    pv.add_argument("--dry-llm", action="store_true",
                    help="deterministic FAKE glm (testing only; scores are meaningless)")
    pv.set_defaults(func=cmd_serve)

    pt = lsub.add_parser("token", help="write a new random runner token into config.local.toml "
                                       "([live] runner_token)")
    pt.add_argument("--show", action="store_true",
                    help="print the whole token (alone on stdout, for piping into "
                         "`npx wrangler secret put RUNNER_TOKEN`)")
    pt.add_argument("--dev-vars", action="store_true",
                    help="also write dashboard/.dev.vars (RUNNER_TOKEN, LIVE_DEV_EMAIL) for "
                         "`wrangler dev`")
    pt.set_defaults(func=cmd_token)

    pd = lsub.add_parser("digest", help="8-aspect digests of explicit papers, locally (same as "
                                        "`pm digest`)")
    pd.add_argument("ids", nargs="+", metavar="PID", help="corpus id(s)")
    pd.add_argument("--no-fetch", action="store_true",
                    help="never download a missing PDF (use a local PDF or the abstract)")
    pd.add_argument("--force", action="store_true", help="re-digest papers that have a digest")
    pd.set_defaults(func=cmd_digest)
