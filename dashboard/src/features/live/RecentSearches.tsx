// Recent searches from GET /api/live/state (newest first, at most 50), each a link to
// /live?id=<id> so a search is addressable and survives reloads.
import { Link } from "react-router";
import type { SearchSummary } from "../../../shared/live.ts";
import { EmptyState } from "../../components/Layout.tsx";
import { fmtInt, plural } from "../../lib/format.ts";
import { fmtAgo } from "./eta.ts";
import { useNow } from "./hooks.ts";
import { liveHref, MODE_LABEL, pctDone, relevantCount, summaryError, summaryLabel } from "./model.ts";
import { StatusChip } from "./ui.tsx";

export function RecentSearches({ searches, loading }: { searches: readonly SearchSummary[]; loading: boolean }) {
  const now = useNow(30_000);
  if (!searches.length) {
    return loading
      ? <p className="text-[0.8125rem] text-ink-3" role="status">Loading recent searches…</p>
      : <EmptyState title="No live searches yet">Type a topic above. Searches you start are listed here and keep running while this page is closed.</EmptyState>;
  }
  return (
    <ul className="overflow-hidden rounded-lg border border-line bg-surface">
      {searches.map((s) => {
        const p = s.progress;
        const label = summaryLabel(s);
        const error = summaryError(s);
        return (
          <li key={s.id} className="border-b border-line last:border-0">
            <Link to={liveHref(s.id)} className="grid gap-x-4 gap-y-1 px-4 py-3 hover:bg-subtle sm:grid-cols-[minmax(0,1fr)_auto]">
              <span className="min-w-0">
                <span className="block truncate text-[0.875rem] font-medium text-ink">{label}</span>
                <span className="block truncate text-xs text-ink-2">
                  {label !== s.query ? <>“{s.query}” · </> : null}{MODE_LABEL[s.mode]} · started {fmtAgo(s.created, now)}
                  {error ? <span className="text-danger"> · {error}</span> : null}
                </span>
              </span>
              <span className="flex flex-wrap items-center gap-2 text-xs text-ink-2 sm:justify-end">
                <StatusChip status={s.status} pct={p ? pctDone(s.mode, p) : null} />
                {p ? <span className="tnum">{plural(relevantCount(p), "relevant paper")}</span> : null}
                {p ? <span className="tnum text-ink-3">{fmtInt(p.read_papers)} read</span> : null}
                {s.can_continue ? <span className="chip">can continue</span> : null}
              </span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}
