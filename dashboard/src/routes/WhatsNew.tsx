// /new: what's new. Papers grouped by venue edition (newest first) or by the date they
// were added, with a "New" badge on everything added since this browser's previous
// visit (localStorage via usePreviousVisit; works without storage, just no badges).
//   ?group=added  &scope=relevant|core  &only=1
import { useMemo } from "react";
import { Link } from "react-router";
import { EmptyState, PageHeader, ScoreBadge, VariantChip } from "../components/index.ts";
import { useData, type KB } from "../data/index.ts";
import { fmtDate, fmtDateTime, fmtInt, firstAuthorShort, plural } from "../lib/format.ts";
import { isNewSince, usePreviousVisit } from "../lib/storage.ts";
import { libraryHref, useParam, usePaperSelection } from "../lib/urlState.ts";
import type { Paper } from "../types.ts";
import { CheckField, ControlBar, NewBadge, Segmented, isOn } from "../features/coverage/ui.tsx";

type GroupBy = "venue" | "added";
type Scope = "all" | "relevant" | "core";
const MIN: Record<Scope, number> = { all: 1, relevant: 2, core: 3 };
const SCORES: Record<Scope, number[]> = { all: [], relevant: [3, 2], core: [3] };

/** Most precise "added" instant: added_at is a date; the final judgment may carry the time. */
function addedStamp(p: Paper): string {
  const a = p.added_at;
  if (a && /^\d{4}-\d{2}-\d{2}$/.test(a) && p.judgment.judged_at?.startsWith(a)) return p.judgment.judged_at;
  return a || p.judgment.judged_at || "";
}
const dateKey = (p: Paper) => (p.added_at || p.judgment.judged_at || "").slice(0, 10);

interface Group { key: string; label: string; sub: string; href: string | null; papers: Paper[]; newCount: number }

function groupPapers(kb: KB, papers: Paper[], by: GroupBy, isNew: (p: Paper) => boolean): Group[] {
  const map = new Map<string, Paper[]>();
  for (const p of papers) {
    const k = by === "venue" ? p.venue_key : dateKey(p) || "unknown";
    const arr = map.get(k);
    if (arr) arr.push(p); else map.set(k, [p]);
  }
  const byAddedThenScore = (a: Paper, b: Paper) => addedStamp(b).localeCompare(addedStamp(a)) || b.judgment.score - a.judgment.score
    || (b.pub_date ?? "").localeCompare(a.pub_date ?? "") || a.id.localeCompare(b.id);
  const byScore = (a: Paper, b: Paper) => b.judgment.score - a.judgment.score || (b.pub_date ?? "").localeCompare(a.pub_date ?? "") || a.id.localeCompare(b.id);
  const groups: (Group & { sortA: number; sortB: string })[] = [];
  for (const [key, ps] of map) {
    ps.sort(by === "venue" ? byAddedThenScore : byScore);
    const newCount = ps.filter(isNew).length;
    if (by === "venue") {
      const v = kb.venueByKey.get(key);
      const year = v?.year ?? ps[0].year;
      const latestPub = ps.reduce((m, p) => ((p.pub_date ?? "") > m ? p.pub_date ?? "" : m), "");
      groups.push({
        key, label: v?.label ?? ps[0].venue, sub: latestPub ? `published ${fmtDate(latestPub)}` : String(year),
        href: libraryHref({ venue: [key] }), papers: ps, newCount, sortA: year, sortB: latestPub,
      });
    } else {
      groups.push({ key, label: key === "unknown" ? "Date unknown" : fmtDate(key), sub: "added", href: null, papers: ps, newCount, sortA: 0, sortB: key });
    }
  }
  groups.sort((a, b) => b.sortA - a.sortA || b.sortB.localeCompare(a.sortB) || a.label.localeCompare(b.label));
  return groups;
}

export default function WhatsNew() {
  const kb = useData();
  const { previousVisit, markAllSeen } = usePreviousVisit();
  const [groupRaw, setGroup] = useParam("group");
  const [scopeRaw, setScope] = useParam("scope");
  const [onlyRaw, setOnly] = useParam("only");
  const groupBy: GroupBy = groupRaw === "added" ? "added" : "venue";
  const scope: Scope = scopeRaw === "relevant" || scopeRaw === "core" ? scopeRaw : "all";
  const only = isOn(onlyRaw) && previousVisit !== null;

  const isNew = useMemo(() => (p: Paper) => isNewSince(addedStamp(p), previousVisit), [previousVisit]);
  const inScope = useMemo(() => kb.papers.filter((p) => p.judgment.score >= MIN[scope]), [kb, scope]);
  const newCount = useMemo(() => inScope.filter(isNew).length, [inScope, isNew]);
  const shown = useMemo(() => (only ? inScope.filter(isNew) : inScope), [inScope, isNew, only]);
  const groups = useMemo(() => groupPapers(kb, shown, groupBy, isNew), [kb, shown, groupBy, isNew]);
  const latestAdded = useMemo(() => kb.papers.reduce((m, p) => (dateKey(p) > m ? dateKey(p) : m), ""), [kb]);

  return (
    <div className="page">
      <PageHeader
        title="What's new"
        lede="Papers as they entered the knowledge base, newest venue editions first. Anything added since your previous visit in this browser is marked New."
      />

      <VisitBanner previousVisit={previousVisit} newCount={newCount} latestAdded={latestAdded} generatedAt={kb.meta.generated_at}
        onShowNew={() => setOnly("1")} onMarkSeen={() => { markAllSeen(); setOnly(null); }} />

      <ControlBar>
        <Segmented label="Group by" value={groupBy} onChange={(v) => setGroup(v === "venue" ? null : v)}
          options={[{ value: "venue", label: "Venue edition" }, { value: "added", label: "Date added" }]} />
        <Segmented label="Papers" value={scope} onChange={(v) => setScope(v === "all" ? null : v)}
          options={[{ value: "all", label: "All (1–3)" }, { value: "relevant", label: "Relevant (2–3)" }, { value: "core", label: "Core (3)" }]} />
        {previousVisit ? <CheckField label={`Only new (${fmtInt(newCount)})`} checked={only} onChange={(v) => setOnly(v ? "1" : null)} /> : null}
      </ControlBar>

      {kb.papers.length === 0 ? (
        <EmptyState title="Nothing here yet">No paper has been judged relevant so far. Papers appear here as soon as they are judged and exported.</EmptyState>
      ) : groups.length === 0 ? (
        <EmptyState title={only ? "Nothing new since your last visit" : "No papers in this scope"}
          action={only ? <button type="button" className="btn" onClick={() => setOnly(null)}>Show everything</button> : <button type="button" className="btn" onClick={() => setScope(null)}>Show all scores</button>}>
          {only ? "Every paper in this scope was already here last time." : "Pick a wider scope to see more papers."}
        </EmptyState>
      ) : (
        <div className="grid grid-cols-1 gap-8">
          {groups.map((g) => <GroupBlock key={g.key} group={g} groupBy={groupBy} isNew={isNew} scope={SCORES[scope]} />)}
        </div>
      )}
    </div>
  );
}

function VisitBanner({ previousVisit, newCount, latestAdded, generatedAt, onShowNew, onMarkSeen }: {
  previousVisit: string | null; newCount: number; latestAdded: string; generatedAt: string; onShowNew: () => void; onMarkSeen: () => void;
}) {
  return (
    <div className="mb-6 flex flex-wrap items-center gap-x-6 gap-y-3 rounded-lg border border-line bg-subtle px-4 py-3">
      <div className="min-w-0 flex-[1_1_16rem] text-[0.8125rem]">
        {previousVisit === null ? (
          <>
            <p className="font-medium text-ink">First visit from this browser</p>
            <p className="text-ink-2">Everything is shown. Next time, papers added after today are marked New. (Your visit time stays in this browser only.)</p>
          </>
        ) : newCount > 0 ? (
          <>
            <p className="font-medium text-ink">{plural(newCount, "paper")} added since your last visit</p>
            <p className="text-ink-2">Last visit {fmtDateTime(previousVisit)}.</p>
          </>
        ) : (
          <>
            <p className="font-medium text-ink">You are up to date</p>
            <p className="text-ink-2">Nothing was added since your last visit on {fmtDateTime(previousVisit)}.</p>
          </>
        )}
        <p className="mt-1 text-xs text-ink-3">Snapshot of {fmtDateTime(generatedAt)}{latestAdded ? ` · latest paper added ${fmtDate(latestAdded)}` : ""}</p>
      </div>
      {previousVisit !== null && newCount > 0 ? (
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn" onClick={onShowNew}>Show only new</button>
          <button type="button" className="btn btn-ghost" onClick={onMarkSeen} title="Clear the New badges until more papers arrive">Mark all as seen</button>
        </div>
      ) : null}
    </div>
  );
}

function GroupBlock({ group: g, groupBy, isNew, scope }: { group: Group; groupBy: GroupBy; isNew: (p: Paper) => boolean; scope: number[] }) {
  const { hrefFor } = usePaperSelection();
  const kb = useData();
  const headingId = `grp-${g.key.replace(/[^A-Za-z0-9_-]/g, "_")}`;
  return (
    <section aria-labelledby={headingId}>
      <div className="mb-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-line pb-2">
        <h2 id={headingId} className="text-[1.0625rem] font-semibold">{g.label}</h2>
        <span className="text-xs text-ink-3">{plural(g.papers.length, "paper")}{groupBy === "venue" ? ` · ${g.sub}` : ""}</span>
        {g.newCount ? <span className="text-xs font-medium text-accent">{fmtInt(g.newCount)} new</span> : null}
        {g.href ? <Link to={groupBy === "venue" ? libraryHref({ venue: [g.key], score: scope }) : g.href} className="link ml-auto text-xs">Open in Library</Link> : null}
      </div>
      <ol className="grid grid-cols-1">
        {g.papers.map((p) => {
          const fresh = isNew(p);
          return (
            <li key={p.id} className="grid grid-cols-[auto_minmax(0,1fr)] items-start gap-x-3 border-b border-line/70 py-2 last:border-0">
              <span className="pt-0.5"><ScoreBadge score={p.judgment.score} variant="number" judge={p.judgment.judge} /></span>
              <div className="min-w-0">
                <div className="flex min-w-0 items-start gap-2">
                  <Link to={hrefFor(p.id)} preventScrollReset className="min-w-0 text-[0.875rem] font-medium leading-snug text-ink hover:text-accent">{p.title}</Link>
                  {fresh ? <NewBadge className="mt-px shrink-0" /> : null}
                </div>
                <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-ink-3">
                  <span>{firstAuthorShort(p.authors)}</span>
                  <span aria-hidden="true">·</span>
                  {groupBy === "venue"
                    ? <span>added {fmtDate(p.added_at || p.judgment.judged_at)}</span>
                    : <span>{kb.venueByKey.get(p.venue_key)?.label ?? p.venue}</span>}
                  {p.judgment.variants.slice(0, 2).map((v) => <VariantChip key={v} variant={v} display="code" className="h-[18px]" />)}
                  {p.judgment.variants.length > 2 ? <span>+{p.judgment.variants.length - 2}</span> : null}
                  {!p.summary ? <span className="italic">no summary yet</span> : null}
                </p>
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
