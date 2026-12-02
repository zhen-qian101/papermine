"""Live smoke test for the venue registry (does not touch the database).

    python3 -m papermine.sources.venues --smoke [KEY ...] [--all] [--force]

Fetches each venue's metadata (through the HTTP disk cache in
``CFG.cache_dir/http``) and prints per-venue record counts, abstract / PDF /
DOI / forum-id coverage, tier counts and duplicate-id checks.
"""

from __future__ import annotations

import argparse
import collections
import logging
import sys
import time

from ... import net
from . import NOTES, default_keys, get_venue, iter_records, list_venues


def smoke(keys: list[str], *, force: bool = False, out=sys.stdout) -> list[dict]:
    rows = []
    hdr = (f"{'venue':14} {'fam':3} {'kind':10} {'papers':>6} {'abs':>6} {'abs%':>6} {'pdf':>6} "
           f"{'doi':>6} {'forum':>6} {'dup':>4} {'secs':>5}  tiers / tracks")
    print(hdr, file=out)
    print("-" * len(hdr), file=out)
    for key in keys:
        spec = get_venue(key)
        t0 = time.time()
        try:
            recs = list(iter_records(key, force=force))
        except net.NetError as e:
            print(f"{key:14} ERROR {e}", file=out)
            rows.append({"key": key, "error": str(e)})
            continue
        ids = collections.Counter(r["id"] for r in recs)
        n = len(recs)
        row = {
            "key": key, "papers": n,
            "abstracts": sum(1 for r in recs if r.get("abstract")),
            "pdf": sum(1 for r in recs if r.get("pdf_url")),
            "doi": sum(1 for r in recs if r.get("doi")),
            "forum": sum(1 for r in recs if r.get("openreview_id")),
            "dup": sum(c - 1 for c in ids.values() if c > 1),
            "tiers": dict(collections.Counter(r["tier"] for r in recs)),
            "tracks": dict(collections.Counter(r["track"] for r in recs)),
            "secs": time.time() - t0,
        }
        rows.append(row)
        pct = 100.0 * row["abstracts"] / n if n else 0.0
        tiers = " ".join(f"{k}:{v}" for k, v in sorted(row["tiers"].items(), key=lambda x: -x[1]))
        tracks = " ".join(f"{k}:{v}" for k, v in sorted(row["tracks"].items(), key=lambda x: -x[1]))
        print(f"{key:14} {spec.family:3} {spec.kind:10} {n:6d} {row['abstracts']:6d} {pct:5.1f}% "
              f"{row['pdf']:6d} {row['doi']:6d} {row['forum']:6d} {row['dup']:4d} {row['secs']:5.1f}  "
              f"{tiers} | {tracks}", file=out)
        out.flush()
    ok = [r for r in rows if "error" not in r]
    tot = sum(r["papers"] for r in ok)
    tab = sum(r["abstracts"] for r in ok)
    print("-" * len(hdr), file=out)
    print(f"{'TOTAL':14} {'':3} {'':10} {tot:6d} {tab:6d} "
          f"{(100.0 * tab / tot if tot else 0):5.1f}%", file=out)
    for k, note in NOTES.items():
        print(f"note: {k}: {note}", file=out)
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m papermine.sources.venues", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("keys", nargs="*", help="venue keys (default: all default venues)")
    ap.add_argument("--smoke", action="store_true", help="fetch + parse and print coverage")
    ap.add_argument("--all", action="store_true", help="include optional (non-default) venues")
    ap.add_argument("--force", action="store_true", help="revalidate cached sources")
    ap.add_argument("--list", action="store_true", help="list registered venues and exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if a.list or not a.smoke:
        for v in list_venues(include_optional=True):
            print(f"{v.key:14} {v.label:32} {v.family:3} {v.kind:10} default={str(v.default):5} "
                  f"abstracts={str(v.has_abstracts):5} source={v.source}")
        for k, note in NOTES.items():
            print(f"{k:14} -- {note}")
        return 0
    keys = a.keys or ([v.key for v in list_venues(include_optional=True)] if a.all else default_keys())
    rows = smoke(keys, force=a.force)
    return 1 if any("error" in r for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
