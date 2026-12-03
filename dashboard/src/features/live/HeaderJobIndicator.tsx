// Top-bar indicator for a live search running in the background: progress ring and
// percent while glm reads, a link to the search, the tab-title prefix, and the one
// polite live region that announces milestones on every page (UX_SPEC §8, §12).
// It polls /state only while a search is active (stateStore.ts), so pages stay quiet
// when nothing runs.
import { Link } from "react-router";
import { cx } from "../../lib/cx.ts";
import { fmtInt, plural } from "../../lib/format.ts";
import { milestone, tabPrefix, useAnnouncement, useNow, useTabTitlePrefix } from "./hooks.ts";
import { StatusGlyph } from "./glyphs.tsx";
import { dismissFinishedNotice, useLiveState, useLiveStatePolling } from "./stateStore.ts";
import { liveHref, pctDone, primarySearch, relevantCount, STATUS_LABEL, summaryLabel } from "./summary.ts";

export function HeaderJobIndicator() {
  useLiveStatePolling("header");
  const snap = useLiveState();
  const searches = snap.state?.searches ?? [];
  const s = primarySearch(searches);
  const fin = !s ? snap.finishedNotice : null;
  const others = s ? searches.filter((x) => x.id !== s.id && (x.status === "scoring" || x.status === "queued" || x.status === "drafting" || x.status === "planning")).length : 0;
  const now = useNow(5000, !!s);
  useTabTitlePrefix(tabPrefix(s, fin?.status ?? null));
  const m = milestone(s, fin);
  const urgent = !s || s.status === "review" || s.status === "paused" || s.status === "stopped" || s.status === "done" || s.status === "failed";
  const spoken = useAnnouncement(m, urgent, now);

  let pill = null;
  if (s) {
    const pct = pctDone(s.mode, s.progress);
    const n = relevantCount(s.progress);
    const short = s.status === "scoring" ? `${pct}%` : s.status === "paused" ? `Paused ${pct}%` : STATUS_LABEL[s.status];
    const label = summaryLabel(s);
    pill = (
      <Link
        to={liveHref(s.id)}
        className="btn btn-ghost h-8 gap-1.5 px-2"
        aria-label={`Live search “${label}”: ${STATUS_LABEL[s.status].toLowerCase()}${s.status === "scoring" || s.status === "paused" ? `, ${pct} percent read, ${plural(n, "relevant paper")} so far` : ""}. Open it.`}
        title={`Live search: ${label}`}
      >
        <StatusGlyph status={s.status} pct={pct} />
        <span className="tnum text-xs font-medium text-ink">{short}</span>
        <span className="hidden max-w-[160px] truncate text-xs text-ink-2 xl:inline">{label}</span>
        {others ? <span className="tnum rounded bg-accent-soft px-1 text-2xs font-semibold text-accent">+{fmtInt(others)}</span> : null}
      </Link>
    );
  } else if (fin) {
    pill = (
      <span className="flex items-center">
        <Link
          to={liveHref(fin.id)}
          className={cx("btn btn-ghost h-8 gap-1.5 px-2", fin.status === "failed" && "text-danger")}
          aria-label={`Live search “${fin.label}” ${fin.status === "done" ? "finished" : fin.status === "failed" ? "stopped by an error" : "stopped"}. Open the results.`}
          title={fin.label}
        >
          <StatusGlyph status={fin.status} pct={100} />
          <span className="text-xs font-medium text-ink">{STATUS_LABEL[fin.status]}</span>
          <span className="hidden max-w-[160px] truncate text-xs text-ink-2 xl:inline">{fin.label}</span>
        </Link>
        <button type="button" className="btn btn-ghost h-8 px-1.5 text-xs text-ink-3" onClick={dismissFinishedNotice} aria-label="Dismiss the finished-search notice" title="Dismiss">×</button>
      </span>
    );
  }

  return (
    <>
      {/* always mounted, so the first message is announced; polite and atomic */}
      <div className="sr-only" aria-live="polite" aria-atomic="true">{spoken}</div>
      {pill}
    </>
  );
}
