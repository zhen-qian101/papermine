// Variant cards grouped by ring: definition, inclusion criterion, counts by
// score, top papers and a link into the filtered Library.
import { useEffect, useRef } from "react";
import { Link } from "react-router";
import { MiniBar, ScoreBadge } from "../../components/index.ts";
import { variantColor, type KB } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import { scoreVar } from "../../lib/colors.ts";
import { fmtInt, plural, truncate } from "../../lib/format.ts";
import { SCORE_LABEL, variantCode } from "../../lib/labels.ts";
import { libraryHref, usePaperSelection } from "../../lib/urlState.ts";
import type { Paper, Variant } from "../../types.ts";

export const RING_TEXT: Record<1 | 2 | 3, { title: string; blurb: string }> = {
  1: { title: "Inner ring", blurb: "Scientific claim verification proper. Papers here usually score 3 when the evidence is scientific." },
  2: { title: "Middle ring", blurb: "Adjacent tasks with scientific content. Papers here usually score 2." },
  3: { title: "Outer ring", blurb: "General methods and open-domain benchmarks. Papers here score 1 unless they use a scientific dataset." },
};

export interface VariantRow { variant: Variant; papers: Paper[]; byScore: [number, number, number, number]; known: boolean }

export function variantRows(kb: KB): VariantRow[] {
  const rows: VariantRow[] = kb.meta.topic.variants.map((v) => ({ variant: v, papers: kb.papersByVariant.get(v.key) ?? [], byScore: [0, 0, 0, 0], known: true }));
  // variants used by papers but missing from meta.json still get a card
  for (const [key, papers] of kb.papersByVariant) {
    if (!kb.variantByKey.has(key)) rows.push({ variant: { key, label: key, ring: 3, definition: "", inclusion: "" }, papers, byScore: [0, 0, 0, 0], known: false });
  }
  for (const r of rows) for (const p of r.papers) r.byScore[p.judgment.score]++;
  return rows;
}

export function VariantCards({ kb, rows, highlighted }: { kb: KB; rows: VariantRow[]; highlighted: string | null }) {
  const maxCount = Math.max(1, ...rows.map((r) => r.papers.length));
  return (
    <div className="grid gap-8">
      {([1, 2, 3] as const).map((ring) => {
        const inRing = rows.filter((r) => r.variant.ring === ring);
        if (!inRing.length) return null;
        return (
          <div key={ring}>
            <div className="mb-3 flex flex-wrap items-baseline gap-x-3">
              <h3 className="text-sm font-semibold">{RING_TEXT[ring].title}</h3>
              <p className="text-xs text-ink-2">{RING_TEXT[ring].blurb}</p>
            </div>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {inRing.map((r) => <VariantCard key={r.variant.key} kb={kb} row={r} maxCount={maxCount} highlighted={highlighted === r.variant.key} />)}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function VariantCard({ kb, row, maxCount, highlighted }: { kb: KB; row: VariantRow; maxCount: number; highlighted: boolean }) {
  const { variant: v, papers, byScore } = row;
  const ref = useRef<HTMLElement>(null);
  const { hrefFor } = usePaperSelection();
  useEffect(() => {
    if (highlighted) ref.current?.scrollIntoView({ block: "center", behavior: "auto" });
  }, [highlighted]);
  const top = papers.slice(0, 3); // papers.json is sorted by score, then date
  return (
    <article
      ref={ref}
      id={`variant-${v.key}`}
      className={cx("flex scroll-mt-24 flex-col rounded-lg border bg-surface px-4 py-3.5", highlighted ? "border-accent shadow-[0_0_0_1px_var(--accent)]" : "border-line")}
      aria-label={`${variantCode(v.key)} ${v.label}`}
    >
      <header className="flex items-start gap-2">
        <span aria-hidden="true" className="mt-[5px] inline-block h-2.5 w-2.5 shrink-0 rounded-[3px]" style={{ background: variantColor(kb, v.key) }} />
        <h4 className="min-w-0 flex-1 text-[0.9375rem] font-semibold leading-snug">
          <span className="tnum mr-1.5 text-ink-3">{variantCode(v.key)}</span>{v.label}
        </h4>
        <span className="shrink-0 rounded border border-line px-1.5 py-px text-2xs text-ink-3" title={RING_TEXT[v.ring].blurb}>Ring {v.ring}</span>
      </header>
      {v.definition ? <p className="mt-1.5 text-[0.8125rem] leading-relaxed text-ink-2">{v.definition}</p> : null}
      {v.inclusion ? (
        <p className="mt-1.5 text-xs leading-relaxed text-ink-2"><span className="font-medium text-ink">Inclusion: </span>{v.inclusion}</p>
      ) : !row.known ? <p className="mt-1.5 text-xs text-ink-3">This variant is used by judgments but is not described in meta.json.</p> : null}

      <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1">
        <MiniBar
          value={papers.length}
          max={maxCount}
          width={110}
          segments={([3, 2, 1] as const).map((s) => ({ value: byScore[s], color: scoreVar(s), label: `Score ${s} ${SCORE_LABEL[s]}` }))}
          label={null}
        />
        <p className="text-xs text-ink-2">
          <span className="tnum font-semibold text-ink">{fmtInt(papers.length)}</span> {papers.length === 1 ? "paper" : "papers"}
          {papers.length ? <span className="text-ink-3"> · {byScore[3]} core · {byScore[2]} variant · {byScore[1]} tangential</span> : null}
        </p>
      </div>

      {top.length ? (
        <ol className="mt-2.5 grid gap-1.5 border-t border-line pt-2.5">
          {top.map((p) => (
            <li key={p.id} className="flex items-start gap-2 text-[0.8125rem]">
              <ScoreBadge score={p.judgment.score} variant="meter" size="sm" className="mt-1" />
              <Link to={hrefFor(p.id)} preventScrollReset className="min-w-0 flex-1 leading-snug text-ink hover:text-accent" title={p.title}>
                {truncate(p.title, 96)} <span className="text-2xs text-ink-3">{p.venue}</span>
              </Link>
            </li>
          ))}
        </ol>
      ) : <p className="mt-2.5 border-t border-line pt-2.5 text-xs text-ink-3">No paper in this snapshot is assigned to this variant.</p>}

      {papers.length ? (
        <Link to={libraryHref({ variant: [v.key] })} className="link mt-auto self-start pt-2.5 text-xs">
          {papers.length > 3 ? `All ${plural(papers.length, "paper")} in the Library` : "Open in the Library"}
        </Link>
      ) : null}
    </article>
  );
}
