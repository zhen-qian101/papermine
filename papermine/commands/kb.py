"""Knowledge-base commands: ``pm fetch | summarize | digest | cite | dashboard | run``.

    pm fetch [TOPIC] [--venue KEY] [--min-score 2] [--limit N] [--id PID ...]
    pm pdfs push [--dry-run] [--limit N] [--bucket NAME]  copy PDFs to the private R2 bucket
    pm summarize [TOPIC] [--venue KEY] [--min-score 2] [--limit N] [--force] [--id PID ...]
    pm digest PID [PID ...] [--no-fetch] [--force]   topic-neutral 8-aspect digests (glm)
    pm cite TOPIC [--min-score 2] [--id PID ...] [--no-s2] [--force] [--max-title-searches N]
    pm dashboard TOPIC [--out DIR] [--no-check]      export the dashboard JSON (+ validate)
    pm dashboard --check DIR                         validate an existing data directory
    pm run TOPIC [--llm-screen] [--skip-ingest]      ingest → screen → fetch → summarize → cite → dashboard
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from .. import config

DEFAULT_DASHBOARD_DIR = config.ROOT / "dashboard" / "public" / "data"


def _selection_args(p, *, topic_required: bool = False) -> None:
    if topic_required:
        p.add_argument("topic", help="topic key, e.g. claim-verification")
    else:
        p.add_argument("topic", nargs="?", default=None,
                       help="topic key (selects papers by final relevance score)")
        p.add_argument("--venue", default=None, metavar="KEY",
                       help="venue key (alone: every paper of the venue; with TOPIC: restrict)")
    p.add_argument("--min-score", type=int, default=2,
                   help="minimum final relevance score (default 2)")
    p.add_argument("--id", dest="ids", action="append", default=None, metavar="PID",
                   help="explicit corpus id (repeatable); overrides the score selection")


def _need_selection(args) -> bool:
    if not (args.topic or getattr(args, "venue", None) or args.ids):
        print("Error: give a TOPIC, --venue KEY or --id PID.", file=sys.stderr)
        return False
    return _canon_topic(args)


def _canon_topic(args, *, strict: bool = False) -> bool:
    """Replace ``args.topic`` by the registered topic's canonical key
    ('claim_verification' -> 'claim-verification'; judgments are stored by key).
    An unregistered topic is an error when ``strict`` (dashboard/run need the
    topic module), else it is used as a plain judgments key with a warning."""
    if not getattr(args, "topic", None):
        return True
    from .. import topics
    try:
        args.topic = topics.get_topic(args.topic).KEY
    except KeyError as e:
        msg = e.args[0] if e.args else str(e)
        if strict:
            print(f"Error: {msg}", file=sys.stderr)
            return False
        print(f"warning: {msg}; using {args.topic!r} as a judgments key", file=sys.stderr)
    return True


# ----------------------------------------------------------------- handlers
def cmd_fetch(args) -> int:
    from ..pipeline.fetch import fetch

    if not _need_selection(args):
        return 2
    stats = fetch(args.topic, venue_key=args.venue, min_score=args.min_score, limit=args.limit,
                  ids=args.ids)
    return 0 if stats["failed"] == 0 or stats["downloaded"] + stats["have"] > 0 else 1


def cmd_pdfs(args) -> int:
    from ..pipeline.r2 import push_pdfs

    try:
        stats = push_pdfs(args.bucket, dry_run=args.dry_run, limit=args.limit)
    except RuntimeError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0 if stats["failed"] == 0 else 1


def cmd_summarize(args) -> int:
    from ..llm.ollama import OllamaError
    from ..pipeline.summarize import summarize

    if not _need_selection(args):
        return 2
    try:
        stats = summarize(args.topic, venue_key=args.venue, min_score=args.min_score,
                          limit=args.limit, force=args.force, ids=args.ids)
    except OllamaError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0 if stats["failed"] == 0 else 1


def cmd_digest(args) -> int:
    from ..llm.ollama import OllamaError
    from ..pipeline.digest import digest_ids

    try:
        stats = digest_ids(args.ids, fetch_pdf=not args.no_fetch, force=args.force)
    except OllamaError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0 if stats["failed"] == 0 else 1


def cmd_cite(args) -> int:
    from ..pipeline.cite import cite

    if not _canon_topic(args):
        return 2
    cite(args.topic, min_score=args.min_score, ids=args.ids, s2_fallback=not args.no_s2,
         force=args.force, max_title_searches=args.max_title_searches)
    return 0


def _print_errors(errors: list[str], *, limit: int = 40) -> None:
    for e in errors[:limit]:
        print(f"  ✗ {e}", file=sys.stderr)
    if len(errors) > limit:
        print(f"  ... and {len(errors) - limit} more", file=sys.stderr)


def cmd_dashboard(args) -> int:
    from ..pipeline import contract

    if args.check:
        if args.topic:
            print("Error: use either `pm dashboard TOPIC` (export + validate) or "
                  "`pm dashboard --check DIR` (validate only).", file=sys.stderr)
            return 2
        errors = contract.validate_dashboard_dir(args.check)
        if errors:
            print(f"{args.check}: {len(errors)} contract error(s)", file=sys.stderr)
            _print_errors(errors)
            return 1
        print(f"{args.check}: valid (dashboard data contract, schema {contract.SCHEMA_VERSION})")
        return 0
    if not args.topic:
        print("Error: give a TOPIC to export, or --check DIR to validate.", file=sys.stderr)
        return 2
    if not _canon_topic(args, strict=True):
        return 2
    return _export(args.topic, Path(args.out) if args.out else DEFAULT_DASHBOARD_DIR,
                   check=not args.no_check)


def _export(topic: str, out: Path, *, check: bool = True) -> int:
    from ..pipeline.export_dashboard import export

    res = export(topic, out, check=check)
    print(f"dashboard data -> {out}: {res['papers']} papers, {res['works']} core works, "
          f"{res['edges']} edges, {res['datasets']} datasets, {res['screening']} screened")
    if res["errors"]:
        print(f"{len(res['errors'])} contract error(s):", file=sys.stderr)
        _print_errors(res["errors"])
        return 1
    return 0


def _sub_cli(argv: list[str]) -> int:
    """Run another ``pm`` sub-command (owned by another module) in-process."""
    from .. import cli

    try:
        return int(cli.main(argv) or 0)
    except SystemExit as e:  # argparse error / unknown command
        return int(e.code or 0) if isinstance(e.code, int) else 2


def cmd_run(args) -> int:
    from ..llm.ollama import OllamaError
    from ..pipeline.cite import cite
    from ..pipeline.fetch import fetch
    from ..pipeline.summarize import summarize

    if not _canon_topic(args, strict=True):
        return 2
    topic = args.topic
    t0 = time.monotonic()
    rc = 0

    def step(name: str) -> None:
        print(f"\n=== {name} ({time.monotonic() - t0:.0f}s) ===", flush=True)

    if not args.skip_ingest:
        step("ingest default venues")
        if _sub_cli(["ingest", "--default"]) != 0:
            print("warning: ingest reported problems; continuing with the stored corpus",
                  file=sys.stderr)
    if not args.no_triage:
        step("semantic triage (glm, whole corpus)")
        if _sub_cli(["triage", topic]) != 0:
            print("warning: triage reported problems; continuing", file=sys.stderr)
    step("keyword cross-check")
    if _sub_cli(["screen", topic] + (["--llm"] if args.llm_screen else [])) != 0:
        print("warning: screening reported problems; continuing", file=sys.stderr)
    step("fetch PDFs")
    fetch(topic, min_score=args.min_score, limit=args.limit)
    step("summarize")
    try:
        summarize(topic, min_score=args.min_score, limit=args.limit)
    except OllamaError as e:
        print(f"warning: summarization stopped: {e}", file=sys.stderr)
        rc = 1
    step("citations")
    cite(topic, min_score=args.min_score, s2_fallback=not args.no_s2)
    step("dashboard")
    rc = _export(topic, Path(args.out) if args.out else DEFAULT_DASHBOARD_DIR) or rc
    print(f"\nDone in {time.monotonic() - t0:.0f}s.")
    print("Reminder: the FINAL relevance decisions are curated judgments. Export the candidates "
          f"with `pm judge export {topic}`, judge them, import with "
          f"`pm judge import {topic} PATH`, then re-run `pm summarize {topic}`, "
          f"`pm cite {topic}` and `pm dashboard {topic}`.")
    return rc


# ----------------------------------------------------------------- registration
def register(sub) -> None:
    """Register fetch / pdfs / summarize / digest / cite / dashboard / run on the ``pm``
    sub-parsers."""
    p = sub.add_parser("fetch", help="download PDFs for a topic's relevant papers (or a venue)")
    _selection_args(p)
    p.add_argument("--limit", type=int, default=None)
    p.set_defaults(func=cmd_fetch)

    from ..pipeline.r2 import DEFAULT_BUCKET

    p = sub.add_parser("pdfs", help="private PDF storage (Cloudflare R2)")
    psub = p.add_subparsers(dest="pdfs_cmd", required=True)
    pp = psub.add_parser("push", help="upload new/changed PDFs to the private R2 bucket")
    pp.add_argument("--bucket", default=DEFAULT_BUCKET)
    pp.add_argument("--dry-run", action="store_true", help="only count what would be uploaded")
    pp.add_argument("--limit", type=int, default=None)
    pp.set_defaults(func=cmd_pdfs)

    p = sub.add_parser("summarize",
                       help="structured full-paper summaries (glm) for a topic / venue / ids")
    _selection_args(p)
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--force", action="store_true",
                   help="re-summarize papers that already have a summary")
    p.set_defaults(func=cmd_summarize)

    p = sub.add_parser("digest", help="topic-neutral 8-aspect digests (glm) of explicit papers, "
                                      "with verified evidence quotes")
    p.add_argument("ids", nargs="+", metavar="PID", help="corpus id(s)")
    p.add_argument("--no-fetch", action="store_true",
                   help="never download a missing PDF (use a local PDF or the abstract)")
    p.add_argument("--force", action="store_true", help="re-digest papers that have a digest")
    p.set_defaults(func=cmd_digest)

    p = sub.add_parser("cite", help="resolve references (OpenAlex, S2 fallback) + core works")
    _selection_args(p, topic_required=True)
    p.add_argument("--no-s2", action="store_true", help="skip the Semantic Scholar fallback")
    p.add_argument("--force", action="store_true", help="re-resolve already-resolved papers")
    p.add_argument("--max-title-searches", type=int, default=None, metavar="N",
                   help="cap OpenAlex title lookups this run (cost control)")
    p.set_defaults(func=cmd_cite)

    p = sub.add_parser("dashboard", help="export dashboard JSON (or --check a data directory)")
    p.add_argument("topic", nargs="?", default=None)
    p.add_argument("--out", default=None,
                   help=f"output directory (default {DEFAULT_DASHBOARD_DIR})")
    p.add_argument("--check", default=None, metavar="DIR",
                   help="only validate DIR against the dashboard data contract")
    p.add_argument("--no-check", action="store_true", help="skip validation after export")
    p.set_defaults(func=cmd_dashboard)

    p = sub.add_parser("run", help="ingest → triage → screen → fetch → summarize → cite → dashboard")
    p.add_argument("topic")
    p.add_argument("--no-triage", action="store_true",
                   help="skip the glm semantic triage of the whole corpus")
    p.add_argument("--llm-screen", action="store_true",
                   help="also run the detailed glm pre-screen on keyword hits")
    p.add_argument("--skip-ingest", action="store_true", help="use the stored corpus as is")
    p.add_argument("--min-score", type=int, default=2)
    p.add_argument("--limit", type=int, default=None, help="cap papers per fetch/summarize step")
    p.add_argument("--no-s2", action="store_true", help="skip the Semantic Scholar fallback")
    p.add_argument("--out", default=None, help=f"dashboard dir (default {DEFAULT_DASHBOARD_DIR})")
    p.set_defaults(func=cmd_run)
