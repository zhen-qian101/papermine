// /timeline: KB papers placed by publication month (venue-edition month when the
// paper has no date), y = relevance score (jittered) or citations from other KB
// papers, colored by main topic variant, with KB->KB citations drawn as arrows.
// URL state: ?y=citations &lanes=1 &links=0 &min=2|3 &focus=<variant key>  (+ ?sel= opens the drawer)
import { lazy, Suspense, useCallback, useMemo, useState } from "react";
import { Link } from "react-router";
import { EmptyState, PageHeader, ScoreBadge, Table, TableScroll, Td, Th, Tr, nextSort, type SortDir } from "../components/index.ts";
import { useData } from "../data/index.ts";
import { CATEGORICAL, useResolvedTheme } from "../lib/colors.ts";
import { fmtInt, fmtMonth, plural, truncate } from "../lib/format.ts";
import { variantCode } from "../lib/labels.ts";
import { useParam, usePaperSelection } from "../lib/urlState.ts";
import { buildTimeline, layoutTimeline, type TPoint, type YMode } from "../features/timeline/model.ts";
import { CheckField, ControlBar, Legend, Segmented, SelectField, Swatch, TableTwin, type LegendItem } from "../features/graph/ui.tsx";

const TimelineChart = lazy(() => import("../features/timeline/TimelineChart.tsx"));

const NEUTRAL = { light: "#9aa1ad", dark: "#7b828f" } as const;

type SortKey = "date" | "title" | "score" | "cited";

export default function Timeline() {
  const kb = useData();
  const theme = useResolvedTheme();
  const { selected, open, hrefFor } = usePaperSelection();
  const [yRaw, setY] = useParam("y");
  const [lanesRaw, setLanes] = useParam("lanes");
  const [linksRaw, setLinks] = useParam("links");
  const [minRaw, setMin] = useParam("min");
  const [focusRaw, setFocus] = useParam("focus");
  const mode: YMode = yRaw === "citations" ? "citations" : "score";
  const swim = lanesRaw === "1";
  const showLinks = linksRaw !== "0";
  const minScore = minRaw === "3" ? 3 : minRaw === "2" ? 2 : 1;

  const model = useMemo(() => buildTimeline(kb, minScore), [kb, minScore]);
  const view = useMemo(() => layoutTimeline(model, mode, swim), [model, mode, swim]);
  const focusKey = focusRaw === "_none" ? "" : focusRaw;
  const focusLane = focusKey !== null && model.lanes.some((l) => l.key === focusKey) ? focusKey : null;

  const colorOf = useCallback((lane: string) => {
    const i = kb.variantIndex.get(lane);
    return i === undefined ? NEUTRAL[theme] : CATEGORICAL[theme][i % 15];
  }, [kb, theme]);

  const laneTicks = useMemo(() => model.lanes.map((l) => {
    const v = kb.variantByKey.get(l.key);
    return { index: l.index, short: l.key ? variantCode(l.key) : "—", label: l.key ? `${variantCode(l.key)} ${truncate(v?.label ?? l.key, 26)}` : "No variant" };
  }), [model, kb]);

  const legend: LegendItem[] = useMemo(() => model.lanes.map((l) => ({
    key: l.key || "_none",
    label: l.key ? `${variantCode(l.key)} ${kb.variantByKey.get(l.key)?.label ?? l.key}` : "No variant",
    color: colorOf(l.key), shape: "dot" as const, count: l.count,
    title: kb.variantByKey.get(l.key)?.definition || undefined,
  })), [model, kb, colorOf]);

  const range = useMemo(() => {
    if (!model.points.length) return null;
    let lo = model.points[0], hi = model.points[0];
    for (const p of model.points) { if (p.date < lo.date) lo = p; if (p.date > hi.date) hi = p; }
    return { from: fmtMonth(lo.month), to: fmtMonth(hi.month) };
  }, [model]);

  const chartLabel = `Timeline of ${plural(view.points.length, "paper")} by publication month, ${mode === "score" ? "by relevance score" : "by citations from other KB papers"}${swim ? ", one lane per topic variant" : ""}`;

  const header = (
    <PageHeader
      title="Timeline"
      lede="Every paper in the knowledge base at its publication month, colored by its main topic variant. Arrows run from a citing paper to the KB paper it cites, so they mostly point back in time. Click a dot to open the paper."
    />
  );

  if (kb.papers.length === 0) {
    return <div className="page">{header}<EmptyState title="No papers yet">Judge papers and re-export the dashboard data to see them on a timeline.</EmptyState></div>;
  }

  return (
    <div className="page">
      {header}

      <ControlBar label="Timeline options">
        <Segmented label="Height" value={mode} onChange={(v) => setY(v === "score" ? null : v)}
          options={[{ value: "score", label: "Score", title: "Relevance score 1-3, spread a little so dots do not overlap" }, { value: "citations", label: "KB citations", title: "How many other KB papers cite the paper" }]} />
        <SelectField label="Papers shown" value={String(minScore)} onChange={(v) => setMin(v === "1" ? null : v)}
          options={[{ value: "1", label: "All scores" }, { value: "2", label: "Score 2 and 3" }, { value: "3", label: "Score 3 only" }]} />
        <div className="flex flex-wrap items-center gap-x-4">
          <CheckField label="Lane per variant" checked={swim} onChange={(v) => setLanes(v ? "1" : null)} hint="Give each main variant its own row" />
          <CheckField label="Citation arrows" checked={showLinks} onChange={(v) => setLinks(v ? null : "0")} hint="Draw an arrow from each citing paper to the KB paper it cites" />
        </div>
        {focusLane !== null ? <button type="button" className="btn sm:ml-auto" onClick={() => setFocus(null)}>Show all variants</button> : null}
      </ControlBar>

      {view.points.length === 0 ? (
        <EmptyState title="No papers match">No paper with this score has a publication date or venue year.</EmptyState>
      ) : (
        <>
          <p className="mb-2 text-xs text-ink-2">
            <span className="tnum font-medium text-ink">{fmtInt(view.points.length)}</span> {view.points.length === 1 ? "paper" : "papers"}
            {range ? <> from {range.from} to {range.to}</> : null}
            {" · "}<span className="tnum">{fmtInt(view.links.length)}</span> {view.links.length === 1 ? "citation" : "citations"} between them
            {model.estimatedCount ? <> · {plural(model.estimatedCount, "paper")} placed at the venue date (hollow dots)</> : null}
          </p>

          <div className="rounded-lg border border-line bg-surface px-2 py-3 sm:px-3">
            <Suspense fallback={<div className="grid h-[440px] place-items-center text-xs text-ink-3">Drawing the timeline…</div>}>
              <TimelineChart
                points={view.points} links={view.links} lanes={laneTicks}
                mode={mode} swim={swim} showLinks={showLinks} maxInKb={model.maxInKb}
                theme={theme} colorOf={colorOf} focusLane={focusLane}
                selected={selected} onSelect={open} label={chartLabel}
              />
            </Suspense>
          </div>

          <div className="mt-3 grid gap-2">
            <Legend label="Main topic variant (click to highlight)" items={legend} activeKey={focusLane === null ? null : focusLane || "_none"}
              onItemClick={(k) => setFocus((focusLane === null ? null : focusLane || "_none") === k ? null : k)} />
            <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2" aria-label="Marks">
              <li className="inline-flex items-center gap-1.5"><Swatch color="var(--ink-3)" shape="dot" />Paper with its own date</li>
              {model.estimatedCount ? <li className="inline-flex items-center gap-1.5"><Swatch color="var(--ink-3)" shape="ring" />Date taken from the venue</li> : null}
              {showLinks ? <li className="inline-flex items-center gap-1.5"><svg width="18" height="8" aria-hidden="true"><path d="M1 4h13" stroke="var(--ink-3)" strokeWidth="1.2" /><path d="m11 1.5 4 2.5-4 2.5" fill="none" stroke="var(--ink-3)" strokeWidth="1.2" /></svg>Cites (citing to cited)</li> : null}
            </ul>
          </div>

          <TableTwin summary="Show the papers as a table">
            <PaperTable points={view.points} hrefFor={hrefFor} />
          </TableTwin>
        </>
      )}
    </div>
  );
}

function PaperTable({ points, hrefFor }: { points: TPoint[]; hrefFor: (id: string) => string }) {
  const [sort, setSort] = useState<{ key: SortKey; dir: SortDir }>({ key: "date", dir: "desc" });
  const rows = useMemo(() => {
    const sign = sort.dir === "asc" ? 1 : -1;
    const cmp: Record<SortKey, (a: TPoint, b: TPoint) => number> = {
      date: (a, b) => a.date.getTime() - b.date.getTime(),
      title: (a, b) => a.paper.title.localeCompare(b.paper.title),
      score: (a, b) => a.score - b.score,
      cited: (a, b) => a.inKb - b.inKb,
    };
    return [...points].sort((a, b) => sign * cmp[sort.key](a, b) || a.id.localeCompare(b.id));
  }, [points, sort]);
  const th = (key: SortKey, first: "asc" | "desc" = "desc") => ({
    sort: sort.key === key ? sort.dir : null,
    onSort: () => setSort((s) => {
      const d = nextSort(s.key === key ? s.dir : null, first);
      return d === null ? { key: "date", dir: "desc" } : { key, dir: d };
    }),
  });
  return (
    <TableScroll maxHeight={480}>
      <Table className="min-w-[720px]">
        <thead>
          <tr>
            <Th {...th("date")}>Month</Th>
            <Th {...th("title", "asc")}>Paper</Th>
            <Th>Main variant</Th>
            <Th {...th("score")}>Score</Th>
            <Th {...th("cited")} align="right">Cited by KB papers</Th>
          </tr>
        </thead>
        <tbody>
          {rows.map((p) => (
            <Tr key={p.id}>
              <Td className="whitespace-nowrap tnum text-ink-2">{fmtMonth(p.month)}{p.estimated ? <span className="text-ink-3" title="Date taken from the venue"> *</span> : null}</Td>
              <Td><Link to={hrefFor(p.id)} preventScrollReset className="text-ink hover:text-accent" title={p.paper.title}>{truncate(p.paper.title, 110)}</Link> <span className="text-2xs text-ink-3">{p.paper.venue}</span></Td>
              <Td className="whitespace-nowrap text-ink-2">{p.lane ? variantCode(p.lane) : "—"}</Td>
              <Td><ScoreBadge score={p.paper.judgment.score} variant="meter" size="sm" /></Td>
              <Td align="right" className="tnum">{p.inKb}</Td>
            </Tr>
          ))}
        </tbody>
      </Table>
    </TableScroll>
  );
}
