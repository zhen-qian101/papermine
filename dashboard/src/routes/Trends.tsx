// /trends: where the relevant papers appear (venue editions, stacked by primary variant,
// score or variant ring) and what grew between the two most recent years (datasets,
// methods, frameworks, method families, variants).
//   ?scope=all  &color=score|ring  &measure=rate  &rise=methods|frameworks|families|variants
import { useCallback, useMemo } from "react";
import { EmptyState, PageHeader, Section, StatTile, Table, TableScroll, Td, Th, THead, Tr } from "../components/index.ts";
import { useData } from "../data/index.ts";
import { usePalette } from "../lib/colors.ts";
import { fmtInt, plural } from "../lib/format.ts";
import { label as labelOf, METHOD_FAMILY_LABEL } from "../lib/labels.ts";
import { libraryHref, useParam } from "../lib/urlState.ts";
import { ControlBar, Legend, Segmented, TableTwin, TextValue } from "../features/coverage/ui.tsx";
import { buildGroups, pickerFor, risingBetween, stackByVenue, type ColorBy, type Group, type Measure, type RiseKind, type RiseRow } from "../features/trends/model.ts";
import { DivergingLegend, RisingTable } from "../features/trends/Rising.tsx";
import { VenueBars } from "../features/trends/VenueBars.tsx";

const RISE: { value: RiseKind; label: string; item: string }[] = [
  { value: "datasets", label: "Datasets", item: "Dataset" },
  { value: "methods", label: "Named methods", item: "Method" },
  { value: "frameworks", label: "Frameworks and models", item: "Framework or model" },
  { value: "families", label: "Method families", item: "Method family" },
  { value: "variants", label: "Variants", item: "Topic variant" },
];

export default function Trends() {
  const kb = useData();
  const pal = usePalette();
  const [scopeRaw, setScope] = useParam("scope");
  const [colorRaw, setColor] = useParam("color");
  const [measureRaw, setMeasure] = useParam("measure");
  const [riseRaw, setRise] = useParam("rise");
  const scope = scopeRaw === "all" ? "all" : "relevant";
  const minScore = scope === "all" ? 1 : 2;
  const scopeScores = useMemo(() => (scope === "all" ? [] : [3, 2]), [scope]);
  const colorBy: ColorBy = colorRaw === "score" || colorRaw === "ring" ? colorRaw : "variant";
  const measure: Measure = measureRaw === "rate" ? "rate" : "count";
  const rise: RiseKind = RISE.some((r) => r.value === riseRaw) ? (riseRaw as RiseKind) : "datasets";

  const papers = useMemo(() => kb.papers.filter((p) => p.judgment.score >= minScore), [kb, minScore]);
  const palette = useMemo(() => ({ categorical: pal.categorical, score: pal.score, sequential: pal.sequential, line2: pal.line2 }), [pal.categorical, pal.score, pal.sequential, pal.line2]);
  const groups = useMemo(() => buildGroups(kb, papers, colorBy, palette), [kb, papers, colorBy, palette]);
  const stack = useMemo(() => stackByVenue(kb, papers, colorBy, measure, groups), [kb, papers, colorBy, measure, groups]);

  const [y1, y2] = kb.years.length >= 2 ? kb.years.slice(-2) : [null, null];
  const riseData = useMemo(() => (y1 !== null && y2 !== null ? risingBetween(papers, y1, y2, pickerFor(kb, rise)) : null), [kb, papers, y1, y2, rise]);
  const topDataset = useMemo(() => {
    if (y1 === null || y2 === null) return null;
    return risingBetween(papers, y1, y2, pickerFor(kb, "datasets")).rows.find((r) => r.delta > 0) ?? null;
  }, [kb, papers, y1, y2]);

  const hrefFor = useCallback((venueKey: string, g: Group) => libraryHref({
    venue: [venueKey],
    score: g.score !== undefined ? [g.score] : scopeScores,
    variant: colorBy !== "score" && g.variants?.length ? g.variants : undefined,
  }), [scopeScores, colorBy]);

  const riseHref = (r: RiseRow): string | null => {
    const base = { year: y2 !== null ? [y2] : undefined, score: scopeScores };
    switch (rise) {
      case "datasets": return libraryHref({ ...base, dataset: [r.name] });
      case "frameworks": return libraryHref({ ...base, framework: [r.name] });
      case "methods": return libraryHref({ ...base, q: r.name });
      case "families": return libraryHref({ ...base, family: [r.name] });
      case "variants": return libraryHref({ ...base, variant: [r.name] });
    }
  };
  const perYear = (y: number) => {
    const n = papers.filter((p) => p.year === y).length;
    const ingested = kb.meta.venues.filter((v) => v.year === y).reduce((s, v) => s + v.papers, 0);
    return { n, ingested };
  };

  return (
    <div className="page">
      <PageHeader
        title="Trends"
        lede="Where the relevant work appears and what changed between years: relevant papers per venue edition, and the datasets, methods and models whose share of papers grew or shrank."
      />
      <ControlBar label="Scope">
        <Segmented label="Papers" value={scope} onChange={(v) => setScope(v === "relevant" ? null : v)}
          options={[{ value: "relevant", label: "Relevant (2–3)", title: "Core and variant papers" }, { value: "all", label: "All (1–3)", title: "Include tangential papers" }]} />
      </ControlBar>

      {papers.length === 0 ? (
        <EmptyState title="No papers in this scope yet">Once papers are judged relevant, this page shows where they were published and what is growing.</EmptyState>
      ) : (
        <>
          {y1 !== null && y2 !== null ? (
            <div className="mb-8 grid grid-cols-2 gap-3 md:grid-cols-3">
              {[y1, y2].map((y) => {
                const { n, ingested } = perYear(y);
                return <StatTile key={y} label={`${scope === "all" ? "Papers" : "Relevant papers"} from ${y}`} value={fmtInt(n)}
                  hint={ingested ? `${(1000 * n / ingested).toFixed(1)} per 1,000 ingested` : undefined} to={libraryHref({ year: [y], score: scopeScores })} />;
              })}
              <StatTile label="Fastest-growing dataset" value={<TextValue>{topDataset?.name ?? "—"}</TextValue>} className="col-span-2 md:col-span-1"
                hint={topDataset ? `${fmtInt(topDataset.c1)} → ${fmtInt(topDataset.c2)} papers (${y1} → ${y2})` : "No dataset grew"}
                to={topDataset ? libraryHref({ dataset: [topDataset.name], year: [y2], score: scopeScores }) : undefined} />
            </div>
          ) : null}

          <Section id="venues" title={`${scope === "all" ? "Papers" : "Relevant papers"} per venue edition`}
            description={colorBy === "variant"
              ? "Each paper is counted once, under the first variant in its judgment (its primary variant). The seven most common variants keep their own color; the rest are grouped. Click a segment to open those papers in the Library."
              : colorBy === "score" ? "Each bar is split by the final relevance score. Click a segment to open those papers in the Library."
                : "Each paper is counted once, under the ring of its primary variant: ring 1 is the core of the topic, ring 3 the outer edge."}>
            <ControlBar label="Chart options">
              <Segmented label="Color by" value={colorBy} onChange={(v) => setColor(v === "variant" ? null : v)}
                options={[{ value: "variant", label: "Primary variant" }, { value: "score", label: "Score" }, { value: "ring", label: "Variant ring" }]} />
              <Segmented label="Measure" value={measure} onChange={(v) => setMeasure(v === "count" ? null : v)}
                options={[{ value: "count", label: "Papers" }, { value: "rate", label: "Per 1,000 in venue", title: "Relevant papers per 1,000 papers the venue edition published" }]} />
            </ControlBar>
            <Legend className="mb-3" label="Bar colors" items={stack.groups.map((g) => ({ key: g.key, label: g.label, color: g.color, title: g.title }))} />
            <VenueBars data={stack} measure={measure} hrefFor={hrefFor} />
            <TableTwin>
              <StackTable groups={stack.groups} data={stack} />
            </TableTwin>
          </Section>

          <Section id="rising" title={y1 !== null && y2 !== null ? `Rising and falling, ${y1} → ${y2}` : "Rising and falling"}
            description="Change in the share of papers that use each item. Shares, not raw counts, so a year with more papers does not make everything look like it grew.">
            {riseData && y1 !== null && y2 !== null ? (
              <>
                <ControlBar label="Category">
                  <Segmented label="Compare" value={rise} onChange={(v) => setRise(v === "datasets" ? null : v)} options={RISE.map((r) => ({ value: r.value, label: r.label }))} />
                </ControlBar>
                <DivergingLegend />
                <div className="mt-3">
                  <RisingTable
                    key={rise}
                    data={riseData}
                    itemLabel={RISE.find((r) => r.value === rise)?.item ?? "Item"}
                    display={rise === "families" ? (r) => labelOf(METHOD_FAMILY_LABEL, r.name)
                      : rise === "variants" ? (r) => kb.variantByKey.get(r.name)?.label ?? r.name : undefined}
                    hrefFor={riseHref}
                  />
                </div>
                {rise === "families" ? <p className="mt-2 text-xs text-ink-3">Method families come from summaries, so only summarized papers count here ({plural(riseData.n1, "paper")} from {y1}, {plural(riseData.n2, "paper")} from {y2}).</p> : null}
              </>
            ) : (
              <EmptyState title="Only one year of papers so far">Rising and falling items need papers from at least two years.</EmptyState>
            )}
          </Section>
        </>
      )}
    </div>
  );
}

function StackTable({ groups, data }: { groups: Group[]; data: ReturnType<typeof stackByVenue> }) {
  return (
    <TableScroll maxHeight="50vh">
      <Table className="min-w-[520px]">
        <THead>
          <tr>
            <Th>Venue edition</Th>
            {groups.map((g) => <Th key={g.key} align="right" title={g.title}>{g.label}</Th>)}
            <Th align="right">Total</Th>
            <Th align="right">Papers in venue</Th>
          </tr>
        </THead>
        <tbody>
          {data.years.flatMap((y) => y.rows).map((r) => (
            <Tr key={r.venueKey}>
              <Td wrap={false}>{r.label}</Td>
              {groups.map((g) => <Td key={g.key} align="right" muted>{fmtInt(r.byGroup.get(g.key) ?? 0)}</Td>)}
              <Td align="right">{fmtInt(r.count)}</Td>
              <Td align="right" muted>{fmtInt(r.papers)}</Td>
            </Tr>
          ))}
        </tbody>
      </Table>
    </TableScroll>
  );
}
