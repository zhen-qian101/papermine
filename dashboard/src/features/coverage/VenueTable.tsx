// Per-venue coverage table from meta.venues: corpus size, abstract coverage, keyword
// candidates, relevant (2-3) and tangential (1) papers, with a totals row.
import { Link } from "react-router";
import { EmptyState, IconWarning, MiniBar, Table, TableScroll, Td, Th, THead, Tr, nextSort, type SortDir } from "../../components/index.ts";
import { fmtInt, fmtPct, venueKindLabel } from "../../lib/format.ts";
import { libraryHref } from "../../lib/urlState.ts";
import type { VenueStat } from "../../types.ts";

export type VenueSortKey = "label" | "year" | "papers" | "abstract" | "candidates" | "relevant" | "tangential" | "yield";

const abstractShare = (v: VenueStat) => (v.papers ? v.with_abstract / v.papers : 0);
const yieldOf = (v: VenueStat) => (v.papers ? (1000 * v.relevant) / v.papers : 0);

export function sortVenues(venues: VenueStat[], key: VenueSortKey, dir: "asc" | "desc"): VenueStat[] {
  const s = dir === "asc" ? 1 : -1;
  const val: Record<VenueSortKey, (v: VenueStat) => number | string> = {
    label: (v) => v.label.toLowerCase(), year: (v) => v.year, papers: (v) => v.papers, abstract: abstractShare,
    candidates: (v) => v.candidates, relevant: (v) => v.relevant, tangential: (v) => v.tangential, yield: yieldOf,
  };
  const f = val[key];
  return [...venues].sort((a, b) => {
    const x = f(a), y = f(b);
    const c = typeof x === "string" ? x.localeCompare(y as string) : x - (y as number);
    return s * c || b.year - a.year || a.label.localeCompare(b.label);
  });
}

const COLS: { key: VenueSortKey; label: string; title?: string; align?: "right"; first: "asc" | "desc" }[] = [
  { key: "label", label: "Venue edition", first: "asc" },
  { key: "papers", label: "Papers", align: "right", first: "desc", title: "Papers ingested into the corpus" },
  { key: "abstract", label: "With abstract", first: "desc", title: "Share of papers with an abstract (screening reads it)" },
  { key: "candidates", label: "Candidates", align: "right", first: "desc", title: "Papers flagged by the glm triage or the keyword search" },
  { key: "relevant", label: "Relevant", align: "right", first: "desc", title: "Final score 2 or 3" },
  { key: "tangential", label: "Tangential", align: "right", first: "desc", title: "Final score 1" },
  { key: "yield", label: "Per 1,000", align: "right", first: "desc", title: "Relevant papers per 1,000 papers in the venue" },
];

export function VenueTable({ venues, sortKey, sortDir, onSort, onAudit }: {
  venues: VenueStat[]; sortKey: VenueSortKey; sortDir: "asc" | "desc"; onSort: (k: VenueSortKey, d: SortDir) => void; onAudit: (venueKey: string) => void;
}) {
  if (!venues.length) return <EmptyState title="No venue statistics in this snapshot">Run <code className="font-mono">pm ingest</code> and re-export to list the venues.</EmptyState>;
  const rows = sortVenues(venues, sortKey, sortDir);
  const tot = venues.reduce((a, v) => ({ papers: a.papers + v.papers, with_abstract: a.with_abstract + v.with_abstract, candidates: a.candidates + v.candidates, relevant: a.relevant + v.relevant, tangential: a.tangential + v.tangential }),
    { papers: 0, with_abstract: 0, candidates: 0, relevant: 0, tangential: 0 });
  const maxRel = Math.max(1, ...venues.map((v) => v.relevant));
  return (
    <TableScroll maxHeight="70vh" aria-label="Coverage per venue edition">
      <Table className="min-w-[860px]">
        <THead>
          <tr>
            {COLS.map((c) => (
              <Th key={c.key} align={c.align} title={c.title} sort={c.key === sortKey ? sortDir : null}
                onSort={() => onSort(c.key, nextSort(c.key === sortKey ? sortDir : null, c.first))}>{c.label}</Th>
            ))}
            <Th><span className="sr-only">Screening audit</span></Th>
          </tr>
        </THead>
        <tbody>
          {rows.map((v) => (
            <Tr key={v.key}>
              <Td className="min-w-[170px]">
                <Link to={libraryHref({ venue: [v.key] })} className="font-medium text-ink hover:text-accent hover:underline" title={`Library: papers from ${v.label}`}>{v.label}</Link>
                <p className="text-2xs text-ink-3">{venueKindLabel(v)}</p>
              </Td>
              <Td align="right">{fmtInt(v.papers)}</Td>
              <Td wrap={false}>
                <MiniBar value={v.with_abstract} max={v.papers} width={64} label={fmtPct(v.with_abstract, v.papers)} title={`${fmtInt(v.with_abstract)} of ${fmtInt(v.papers)} papers have an abstract`}
                  color="var(--seq-4)" />
                {v.papers > 0 && abstractShare(v) < 0.5 ? (
                  <p className="mt-0.5 inline-flex items-center gap-1 text-2xs text-warn" title="This venue publishes titles only: glm screens titles first, then reads the abstracts of flagged papers">
                    <IconWarning size={11} /> mostly titles
                  </p>
                ) : null}
              </Td>
              <Td align="right" muted>{fmtInt(v.candidates)}</Td>
              <Td wrap={false} align="right">
                <MiniBar value={v.relevant} max={maxRel} width={56} />
              </Td>
              <Td align="right" muted>{fmtInt(v.tangential)}</Td>
              <Td align="right" muted>{v.papers ? yieldOf(v).toFixed(1) : "—"}</Td>
              <Td align="right" className="px-1.5">
                <button type="button" className="btn btn-ghost h-[26px] px-2 text-xs" onClick={() => onAudit(v.key)} title={`Show the screening audit for ${v.label}`}
                  disabled={v.candidates === 0}>
                  Audit
                </button>
              </Td>
            </Tr>
          ))}
        </tbody>
        <tfoot>
          <tr className="font-medium">
            <td className="sticky bottom-0 border-t border-line-2 bg-subtle px-3 py-2 text-[0.8125rem]">All {fmtInt(venues.length)} editions</td>
            <td className="tnum sticky bottom-0 border-t border-line-2 bg-subtle px-3 py-2 text-right">{fmtInt(tot.papers)}</td>
            <td className="tnum sticky bottom-0 border-t border-line-2 bg-subtle px-3 py-2">{fmtPct(tot.with_abstract, tot.papers, 1)}</td>
            <td className="tnum sticky bottom-0 border-t border-line-2 bg-subtle px-3 py-2 text-right">{fmtInt(tot.candidates)}</td>
            <td className="tnum sticky bottom-0 border-t border-line-2 bg-subtle px-3 py-2 text-right">{fmtInt(tot.relevant)}</td>
            <td className="tnum sticky bottom-0 border-t border-line-2 bg-subtle px-3 py-2 text-right">{fmtInt(tot.tangential)}</td>
            <td className="tnum sticky bottom-0 border-t border-line-2 bg-subtle px-3 py-2 text-right">{tot.papers ? ((1000 * tot.relevant) / tot.papers).toFixed(1) : "—"}</td>
            <td className="sticky bottom-0 border-t border-line-2 bg-subtle" />
          </tr>
        </tfoot>
      </Table>
    </TableScroll>
  );
}
