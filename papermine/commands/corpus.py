"""Corpus commands: ``pm venues | ingest | triage | screen | judge export/import | status``.

Exit codes: 0 ok, 1 runtime failure, 2 usage error (unknown topic/venue/id, bad file).
"""

from __future__ import annotations

import sys

from ..config import CFG


def _err(msg: str) -> None:
    print(f"Error: {msg}", file=sys.stderr)


def _log(msg: str) -> None:
    print(msg, flush=True)


def _topic(name: str):
    from .. import topics
    try:
        return topics.get_topic(name)
    except KeyError as e:
        _err(e.args[0] if e.args else str(e))
        return None


# --------------------------------------------------------------------------- pm venues
def cmd_venues(args) -> int:
    from ..sources import venues
    from ..store import db

    with db.session() as conn:
        counts = db.corpus_counts(conn)
    specs = venues.list_venues(include_optional=args.all)
    print(f"{'key':<14} {'label':<32} {'family':<4} {'kind':<10} {'dflt':<4} {'bulk abs':<8} "
          f"{'papers':>7} {'w/ abs':>7}")
    tot_p = tot_a = 0
    for s in specs:
        c = counts.get(s.key, {"papers": 0, "with_abstract": 0})
        tot_p += c["papers"]
        tot_a += c["with_abstract"] or 0
        print(f"{s.key:<14} {s.label[:32]:<32} {s.family:<4} {s.kind:<10} "
              f"{'yes' if s.default else 'no':<4} {'yes' if s.has_abstracts else 'no':<8} "
              f"{c['papers']:>7} {c['with_abstract'] or 0:>7}")
    print(f"{len(specs)} venue(s); corpus: {tot_p} paper(s), {tot_a} with abstract")
    other = sorted(set(counts) - {s.key for s in specs})
    if other:
        print(f"also in the corpus: {', '.join(other)}")
    if args.all and venues.NOTES:
        print("\nNot available:")
        for k, note in sorted(venues.NOTES.items()):
            print(f"  {k:<14} {note}")
    elif not args.all:
        print("(--all also lists optional venues and editions that do not exist)")
    return 0


# --------------------------------------------------------------------------- pm ingest
def cmd_ingest(args) -> int:
    from ..pipeline import ingest
    from ..sources import venues

    keys = list(args.keys or [])
    if args.default:
        keys = venues.default_keys() + keys
    if not keys:
        _err("give venue keys (see `pm venues`) or --default")
        return 2
    try:
        keys = ingest.resolve_keys(keys)
    except KeyError as e:
        _err(e.args[0] if e.args else str(e))
        return 2
    stats = ingest.ingest(keys, force=args.force, log=_log)
    failed = [k for k, s in stats.items() if s.get("error")]
    new = sum(s.get("new", 0) for s in stats.values())
    upd = sum(s.get("updated", 0) for s in stats.values())
    recs = sum(s.get("records", 0) for s in stats.values())
    print(f"\nDone. {len(stats) - len(failed)}/{len(stats)} venue(s): {recs} record(s), "
          f"{new} new, {upd} updated.")
    if failed:
        print(f"Failed (retry later): {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


# --------------------------------------------------------------------------- pm screen
def cmd_screen(args) -> int:
    from ..pipeline import screen

    mod = _topic(args.topic)
    if mod is None:
        return 2
    if args.ids and not args.llm:
        _err("--id selects papers for the glm pre-screen; add --llm")
        return 2
    try:
        st = screen.screen(mod, venue_keys=args.venues, llm=args.llm,
                           llm_min_provisional=args.min_provisional, limit=args.limit, log=_log,
                           ids=args.ids, abstracts=not args.no_abstracts,
                           abstract_cap=args.abstract_cap)
    except KeyError as e:
        _err(e.args[0] if e.args else str(e))
        return 2
    print()
    if "candidates" in st:
        bp = st["by_provisional"]
        print(f"{mod.KEY}: {st['candidates']} candidate(s) of {st['corpus']} paper(s) "
              f"(provisional 3: {bp['3']}, 2: {bp['2']}, 1: {bp['1']}; "
              f"{st['new']} new, {st['dropped']} dropped)")
    llm = st.get("llm")
    if llm:
        if llm.get("error"):
            print(f"glm pre-screen: {llm['error']}", file=sys.stderr)
        sc = llm["scores"]
        print(f"glm pre-screen ({llm['model']}): {llm['screened']}/{llm['candidates']} judged "
              f"(score 3: {sc['3']}, 2: {sc['2']}, 1: {sc['1']}, 0: {sc['0']}); "
              f"{llm['already_judged']} already judged; {llm['missing']} unanswered")
        if llm.get("error") and not llm["screened"]:
            return 1
    print(f"Next: pm judge export {mod.KEY}")
    return 0


# --------------------------------------------------------------------------- pm triage
def cmd_triage(args) -> int:
    from ..llm import ollama
    from ..pipeline import triage

    mod = _topic(args.topic)
    if mod is None:
        return 2
    if args.audit:
        rows = triage.audit(mod, min_provisional=args.min_provisional)
        for r in rows:
            print(f"{r['id']}\tprov={r['provisional']}\t{r['venue']}\t{r['title']}")
        print(f"{len(rows)} keyword hit(s) with provisional >= {args.min_provisional} "
              f"that glm triaged as 0", file=sys.stderr)
        return 0
    try:
        st = triage.triage(mod, venue_keys=args.venues, ids=args.ids, limit=args.limit,
                           force=args.force, workers=args.workers,
                           abstract_batch=args.batch, title_batch=args.title_batch,
                           refine=not args.no_refine, refine_cap=args.refine_cap, log=_log)
    except KeyError as e:
        _err(e.args[0] if e.args else str(e))
        return 2
    except ollama.OllamaError as e:
        _err(f"triage stopped: {e}")
        return 1
    c = st["counts"]
    by = c["by_score"]
    print()
    print(f"{mod.KEY}: {c['total']} paper(s) triaged by {CFG.models.screen} "
          f"(score 3: {by[3]}, 2: {by[2]}, 1: {by[1]}, 0: {by[0]}; "
          f"{c['title_only']} judged from the title only)")
    failed = sum(v.get("failed_batches", 0) for v in st.values()
                 if isinstance(v, dict) and "failed_batches" in v)
    if failed:
        print(f"{failed} batch(es) failed; re-run the same command to retry them.",
              file=sys.stderr)
    print(f"Next: pm judge export {mod.KEY}")
    return 1 if failed and not c["total"] else 0


# --------------------------------------------------------------------------- pm judge
def cmd_judge_export(args) -> int:
    from ..pipeline import judge_io

    mod = _topic(args.topic)
    if mod is None:
        return 2
    out = args.out or judge_io.default_export_path(mod)
    n = judge_io.export_candidates(mod, out, min_provisional=args.min_provisional,
                                   include_llm_positive=not args.no_llm_positive)
    print(f"Wrote {n} candidate(s) to {out}")
    return 0


def cmd_judge_import(args) -> int:
    from ..pipeline import judge_io

    mod = _topic(args.topic)
    if mod is None:
        return 2
    try:
        st = judge_io.import_file(mod, args.path, default_judge=args.judge)
    except (OSError, UnicodeDecodeError) as e:
        _err(f"cannot read {args.path}: {e}")
        return 2
    print(f"Imported {st['imported']} judgment(s) for {mod.KEY} "
          f"({st['skipped']} skipped, {st['warnings']} warning(s))")
    return 0 if st["imported"] or not st["lines"] else 1


# --------------------------------------------------------------------------- pm status
def cmd_status(args) -> int:
    from ..pipeline import screen
    from ..store import db

    mod = _topic(args.topic)
    if mod is None:
        return 2
    with db.session() as conn:
        stages = screen.funnel(conn, mod)
        venues_n = len(db.corpus_counts(conn))
    print(f"{mod.LABEL} ({mod.KEY}) - {venues_n} venue(s) ingested; storage {CFG.storage_root}")
    width = max(len(str(s["count"])) for s in stages)
    for s in stages:
        print(f"  {s['stage']:<13} {s['count']:>{width}}   {s.get('note') or ''}")
    return 0


# --------------------------------------------------------------------------- registration
def register(sub) -> None:
    """Register the corpus commands on the ``pm`` sub-parsers."""
    from ..llm.triage import ABSTRACT_BATCH as TRIAGE_BATCH
    from ..llm.triage import TITLE_BATCH as TRIAGE_TITLE_BATCH
    from ..pipeline.screen import ABSTRACT_FETCH_CAP

    p = sub.add_parser("venues", help="list registered venues with corpus counts")
    p.add_argument("--all", action="store_true",
                   help="include optional venues and editions that do not exist")
    p.set_defaults(func=cmd_venues)

    p = sub.add_parser("ingest", help="ingest venue metadata into the corpus")
    p.add_argument("keys", nargs="*", metavar="KEY", help="venue keys (see `pm venues`)")
    p.add_argument("--default", action="store_true", help="all default venues")
    p.add_argument("--force", action="store_true", help="revalidate cached venue sources")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("triage",
                       help=f"semantic relevance triage of the WHOLE corpus with {CFG.models.screen}")
    p.add_argument("topic", metavar="TOPIC")
    p.add_argument("--venue", dest="venues", action="extend", nargs="+", metavar="KEY",
                   help="restrict to these venues")
    p.add_argument("--id", dest="ids", action="extend", nargs="+", metavar="PID",
                   help="triage exactly these corpus ids")
    p.add_argument("--limit", type=int, default=None, help="max papers this run")
    p.add_argument("--force", action="store_true", help="re-triage papers already triaged")
    p.add_argument("--workers", type=int, default=1,
                   help="parallel glm calls (still capped by [ollama].max_concurrency)")
    p.add_argument("--batch", type=int, default=TRIAGE_BATCH,
                   help=f"papers per call with abstracts (default {TRIAGE_BATCH})")
    p.add_argument("--title-batch", type=int, default=TRIAGE_TITLE_BATCH,
                   help=f"papers per call, titles only (default {TRIAGE_TITLE_BATCH})")
    p.add_argument("--no-refine", action="store_true",
                   help="skip fetching abstracts for title-flagged papers")
    p.add_argument("--refine-cap", type=int, default=2000,
                   help="max abstract fetches in the refine stage (default 2000)")
    p.add_argument("--audit", action="store_true",
                   help="list keyword hits (pm screen) that glm triaged as 0; no LLM calls")
    p.add_argument("--min-provisional", type=int, default=2,
                   help="with --audit: minimum keyword provisional score (default 2)")
    p.set_defaults(func=cmd_triage)

    p = sub.add_parser("screen", help="keyword (FTS) recall cross-check + provisional scores "
                                     "(+ detailed glm pre-screen with --llm)")
    p.add_argument("topic", metavar="TOPIC")
    p.add_argument("--venue", dest="venues", action="extend", nargs="+", metavar="KEY",
                   help="restrict to these venues")
    p.add_argument("--llm", action="store_true",
                   help=f"also pre-screen candidates with the screen model ({CFG.models.screen})")
    p.add_argument("--limit", type=int, default=None, help="max papers sent to the glm pre-screen")
    p.add_argument("--min-provisional", type=int, default=1,
                   help="minimum provisional score for the glm pre-screen (default 1)")
    p.add_argument("--id", dest="ids", action="extend", nargs="+", metavar="PID",
                   help="with --llm: (re-)screen exactly these corpus ids")
    p.add_argument("--no-abstracts", action="store_true",
                   help="skip the networked abstract channel (OpenReview search / abstract fetch)")
    p.add_argument("--abstract-cap", type=int, default=ABSTRACT_FETCH_CAP,
                   help=f"max abstract fetches per run (default {ABSTRACT_FETCH_CAP})")
    p.set_defaults(func=cmd_screen)

    p = sub.add_parser("judge", help="export candidates / import curated judgments")
    jsub = p.add_subparsers(dest="judge_cmd", required=True)
    pe = jsub.add_parser("export", help="write screening candidates as JSONL")
    pe.add_argument("topic", metavar="TOPIC")
    pe.add_argument("--out", default=None,
                    help="output path (default: <storage>/exports/<topic>/candidates.jsonl)")
    pe.add_argument("--min-provisional", type=int, default=1)
    pe.add_argument("--no-llm-positive", action="store_true",
                    help="do not add papers that only the glm pre-screen scored >= 1")
    pe.set_defaults(func=cmd_judge_export)
    pi = jsub.add_parser("import", help="import curated judgments (JSONL)")
    pi.add_argument("topic", metavar="TOPIC")
    pi.add_argument("path", metavar="PATH")
    pi.add_argument("--judge", default="claude-opus-5-5",
                    help="judge name for rows without one (default claude-opus-5-5)")
    pi.set_defaults(func=cmd_judge_import)

    p = sub.add_parser("status", help="pipeline funnel for a topic")
    p.add_argument("topic", metavar="TOPIC")
    p.set_defaults(func=cmd_status)
