// /relevance: how papers spread over the topic variants and the 0-3 scale, what
// each variant means, how scores are given, and where the glm pre-screen and the
// final judgment disagree.
// URL state: ?variant=<key> highlights a variant card, ?cm=<glm>-<final> selects a matrix cell.
import { useCallback, useMemo } from "react";
import { Link, useNavigate } from "react-router";
import { EmptyState, Heatmap, PageHeader, ScoreBadge, Section, StatTile, type HeatmapAxisItem } from "../components/index.ts";
import { useData, variantColor } from "../data/index.ts";
import { fmtInt, fmtPct, plural } from "../lib/format.ts";
import { SCORE_DESCRIPTION, SCORE_LABEL, variantCode } from "../lib/labels.ts";
import { libraryHref, useParam } from "../lib/urlState.ts";
import { useMediaQuery } from "../features/graph/ui.tsx";
import type { Score } from "../types.ts";
import { AgreementPanel } from "../features/relevance/AgreementPanel.tsx";
import { buildAgreement } from "../features/relevance/agreement.ts";
import { VariantCards, variantRows } from "../features/relevance/VariantCards.tsx";

const SCORE_COLS: HeatmapAxisItem[] = ([3, 2, 1] as const).map((s) => ({ key: String(s), label: `${s} ${SCORE_LABEL[s]}`, title: SCORE_DESCRIPTION[s] }));
const SCORE_COLS_SHORT: HeatmapAxisItem[] = SCORE_COLS.map((c) => ({ ...c, label: `Score ${c.key}` }));

const DIMENSIONS = [
  { key: "d", label: "D · dataset", title: "Does the paper introduce or use a claim verification dataset?" },
  { key: "m", label: "M · method", title: "Is the method claim -> evidence -> verdict over scientific evidence?" },
  { key: "f", label: "F · framework", title: "Is it an end-to-end verification system, agent or benchmark harness?" },
] as const;

export default function Relevance() {
  const kb = useData();
  const navigate = useNavigate();
  const [variantParam] = useParam("variant");
  const wide = useMediaQuery("(min-width: 640px)");
  const rows = useMemo(() => variantRows(kb), [kb]);
  const agreement = useMemo(() => buildAgreement(kb), [kb]);
  const counts = useMemo(() => {
    const c: [number, number, number, number] = [0, 0, 0, 0];
    for (const p of kb.papers) c[p.judgment.score]++;
    return c;
  }, [kb]);
  const unassigned = useMemo(() => kb.papers.filter((p) => p.judgment.variants.length === 0).length, [kb]);

  const heatRows: HeatmapAxisItem[] = useMemo(() => rows.filter((r) => r.papers.length > 0 || r.known).map((r) => ({
    key: r.variant.key, label: `${variantCode(r.variant.key)} ${r.variant.label}`, color: variantColor(kb, r.variant.key),
    title: r.variant.definition || r.variant.label,
  })), [rows, kb]);
  const byVariantScore = useMemo(() => {
    const m = new Map<string, number>();
    for (const r of rows) ([1, 2, 3] as const).forEach((s) => m.set(`${r.variant.key}|${s}`, r.byScore[s]));
    return m;
  }, [rows]);
  const cellValue = useCallback((row: string, col: string) => byVariantScore.get(`${row}|${col}`) ?? 0, [byVariantScore]);

  const dims = useMemo(() => {
    const m = new Map<string, number>();
    let judged = 0;
    for (const p of kb.papers) {
      const j = p.judgment;
      if (j.d === null && j.m === null && j.f === null) continue;
      judged++;
      for (const d of DIMENSIONS) {
        const v = j[d.key];
        if (v !== null) m.set(`${d.key}|${Math.max(0, Math.min(3, Math.round(v)))}`, (m.get(`${d.key}|${Math.max(0, Math.min(3, Math.round(v)))}`) ?? 0) + 1);
      }
    }
    return { m, judged };
  }, [kb]);
  const dimValue = useCallback((row: string, col: string) => dims.m.get(`${row}|${col}`) ?? 0, [dims]);

  const highlighted = variantParam && rows.some((r) => r.variant.key === variantParam) ? variantParam : null;
  const total = kb.papers.length;

  return (
    <div className="page">
      <PageHeader
        title="Relevance"
        lede={`Every paper in the knowledge base was scored 0 to 3 for ${kb.meta.topic.label.toLowerCase()} and tagged with the topic variants it belongs to. This page shows how the scores spread over the ${kb.meta.topic.variants.length || rows.length} variants, what each variant covers, how scores are given, and how often the cheap pre-screen agreed with the final judgment.`}
      />

      <div className="mb-10 grid grid-cols-2 gap-3 md:grid-cols-4">
        {([3, 2, 1] as const).map((s) => (
          <StatTile key={s} to={libraryHref({ score: [s] })} value={fmtInt(counts[s])}
            label={<span className="inline-flex items-center gap-2"><ScoreBadge score={s} variant="meter" />Score {s}: {SCORE_LABEL[s].toLowerCase()}</span>}
            hint={total ? `${fmtPct(counts[s], total)} of the library` : undefined} />
        ))}
        <StatTile to="/coverage" value={fmtInt(kb.meta.counts.judged)} label="Candidates judged" hint={`including ${fmtInt(Math.max(0, kb.meta.counts.judged - total))} scored 0 (excluded)`} />
      </div>

      <Section id="matrix" title="Variants by score"
        description={`Number of papers per variant and score. A paper can belong to several variants, so rows add up to more than the ${fmtInt(total)} papers. Click a cell to open those papers in the Library.`}>
        {total === 0 ? (
          <EmptyState title="No judged papers yet">Import judgments with <code className="font-mono text-xs">pm judge import</code> and re-export the dashboard data.</EmptyState>
        ) : (
          <Heatmap
            rows={heatRows}
            cols={wide ? SCORE_COLS : SCORE_COLS_SHORT}
            value={cellValue}
            label="Papers per topic variant and relevance score"
            rowLabelWidth={wide ? 300 : 168}
            cellWidth={wide ? 92 : 60}
            cellHeight={28}
            onCellClick={(row, col) => navigate(libraryHref({ variant: [row], score: [col] }))}
            cellTitle={(r, c, v) => `${r.label}, ${c.label}: ${plural(v, "paper")}. Click to open them in the Library.`}
            footer={unassigned ? <p className="mt-1 text-2xs text-ink-3">{plural(unassigned, "paper")} carry no variant and are not in this grid.</p> : null}
          />
        )}
      </Section>

      <Section id="variants" title={`The ${rows.length} variants`}
        description="Variants are grouped in three rings by how close they are to the core task. Each card gives the definition and inclusion rule used by the judge, the papers per score and the three most relevant papers.">
        {rows.length ? <VariantCards kb={kb} rows={rows} highlighted={highlighted} /> : <EmptyState title="No variants defined">meta.json lists no topic variants.</EmptyState>}
      </Section>

      <Section id="rubric" title="How a score is given"
        description="The judge rates three dimensions from 0 to 3 and then assigns the final score. The final score is what the rest of the site uses.">
        <div className="grid items-start gap-x-10 gap-y-6 lg:grid-cols-[minmax(0,1fr)_auto]">
          <ul className="grid max-w-3xl gap-2">
            {([3, 2, 1, 0] as Score[]).map((s) => (
              <li key={s} className="grid grid-cols-[124px_1fr] items-baseline gap-3 border-b border-line pb-2 last:border-0">
                <ScoreBadge score={s} size="lg" />
                <span className="text-[0.8125rem] text-ink-2">{SCORE_DESCRIPTION[s]}</span>
              </li>
            ))}
            {DIMENSIONS.map((d) => (
              <li key={d.key} className="grid grid-cols-[124px_1fr] items-baseline gap-3 border-b border-line pb-2 last:border-0">
                <span className="text-[0.8125rem] font-semibold text-ink">{d.label}</span>
                <span className="text-[0.8125rem] text-ink-2">{d.title}</span>
              </li>
            ))}
          </ul>
          {dims.judged ? (
            <div>
              <p className="mb-1 text-xs font-medium text-ink-2">Dimension scores across {plural(dims.judged, "paper")}</p>
              <Heatmap
                rows={DIMENSIONS.map((d) => ({ key: d.key, label: d.label, title: d.title }))}
                cols={[0, 1, 2, 3].map((s) => ({ key: String(s), label: String(s) }))}
                value={dimValue}
                label="Distribution of dimension scores D, M and F"
                rowLabelWidth={96}
                cellWidth={48}
                cellTitle={(r, c, v) => `${r.label} = ${c.label}: ${plural(v, "paper")}`}
              />
            </div>
          ) : null}
        </div>
        {kb.meta.topic.rubric ? (
          <details className="mt-5 max-w-4xl rounded-lg border border-line">
            <summary className="cursor-pointer px-4 py-2.5 text-[0.8125rem] font-medium">Read the full rubric given to the judge</summary>
            <pre className="overflow-x-auto whitespace-pre-wrap border-t border-line bg-subtle px-4 py-3 font-sans text-[0.8125rem] leading-relaxed text-ink-2">{kb.meta.topic.rubric}</pre>
          </details>
        ) : null}
        <p className="mt-3 text-xs text-ink-3">How the pipeline gets from the corpus to these scores is described on the <Link className="link" to="/about">About</Link> page.</p>
      </Section>

      <Section id="agreement" title="Pre-screen against final judgment"
        description={`${kb.meta.models.screener} reads only the title and abstract and orders the queue; ${kb.meta.models.judge} gives the final score. Where they differ, the final score counts.`}>
        <AgreementPanel stats={agreement} />
      </Section>
    </div>
  );
}
