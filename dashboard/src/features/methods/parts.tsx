// /methods building blocks: family x stage heatmap with marginal totals, and the
// usage leaderboard (frameworks/models or named methods).
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import { EmptyState, Heatmap, MiniBar, Table, TableNote, TableScroll, Td, Th, THead, Tr } from "../../components/index.ts";
import { fmtInt, plural } from "../../lib/format.ts";
import { label, METHOD_FAMILY_LABEL, PIPELINE_STAGE_LABEL } from "../../lib/labels.ts";
import { libraryHref, type LibraryFilters } from "../../lib/urlState.ts";
import { NO_STAGE, type Matrix, type UsageRow } from "./model.ts";

const famLabel = (k: string) => label(METHOD_FAMILY_LABEL, k);
const stageLabel = (k: string) => (k === NO_STAGE ? "No stage listed" : label(PIPELINE_STAGE_LABEL, k));
/** Short column heads so the grid fits without rotated labels; the full name is in the tooltip. */
const STAGE_SHORT: Record<string, string> = {
  claim_detection: "Detect", claim_extraction: "Extract", claim_decomposition: "Decompose", evidence_retrieval: "Retrieve",
  rationale_selection: "Rationale", verdict_prediction: "Verdict", explanation: "Explain", correction_revision: "Correct",
  citation_verification: "Citations", attribution: "Attribute", dataset_construction: "Dataset", evaluation: "Evaluate", other: "Other", [NO_STAGE]: "None",
};
const stageShort = (k: string) => STAGE_SHORT[k] ?? (stageLabel(k).length > 9 ? `${stageLabel(k).slice(0, 8)}…` : stageLabel(k));

export function FamilyStageHeatmap({ m, score }: { m: Matrix; score: number[] }) {
  const navigate = useNavigate();
  const rows = m.families.map((f) => ({ key: f.key, label: `${famLabel(f.key)} (${fmtInt(f.count)})`, title: `${famLabel(f.key)}: ${plural(f.count, "summarized paper")}` }));
  const cols = m.stages.map((s) => ({ key: s.key, label: stageShort(s.key), title: `${stageLabel(s.key)}: ${plural(s.count, "paper")}` }));
  const href = (fam: string, stage: string): string => {
    const f: LibraryFilters = { family: [fam], score };
    if (stage !== NO_STAGE) f.stage = [stage];
    return libraryHref(f);
  };
  return (
    <Heatmap
      label="Summarized papers by method family and pipeline stage"
      rows={rows}
      cols={cols}
      value={(f, s) => m.cells.get(`${f}|${s}`) ?? 0}
      cellWidth={60}
      cellHeight={28}
      rowLabelWidth={176}
      cellTitle={(r, c, v) => `${famLabel(r.key)} × ${stageLabel(c.key)}: ${plural(v, "paper")}`}
      onCellClick={(f, s) => navigate(href(f, s))}
    />
  );
}

/** Ranked totals beside the matrix (family or stage), each a link into the Library. */
export function Marginal({ title, items, kind, score }: { title: string; items: { key: string; count: number }[]; kind: "family" | "stage"; score: number[] }) {
  const sorted = [...items].sort((a, b) => b.count - a.count || a.key.localeCompare(b.key));
  const max = Math.max(1, ...sorted.map((i) => i.count));
  return (
    <div className="min-w-0 max-w-[440px]">
      <h3 className="mb-2 text-xs font-medium text-ink-3">{title}</h3>
      <ul className="grid grid-cols-1 gap-1">
        {sorted.map((i) => {
          const name = kind === "family" ? famLabel(i.key) : stageLabel(i.key);
          const to = i.key === NO_STAGE ? null : libraryHref(kind === "family" ? { family: [i.key], score } : { stage: [i.key], score });
          return (
            <li key={i.key} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 text-[0.8125rem]">
              {to ? <Link to={to} className="truncate text-ink hover:text-accent hover:underline" title={`Open ${name} in the Library`}>{name}</Link> : <span className="truncate text-ink-2">{name}</span>}
              <MiniBar value={i.count} max={max} width={72} />
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export function Leaderboard({ rows, kind, years, score, query, limit = 25 }: {
  rows: UsageRow[]; kind: "framework" | "method"; years: number[]; score: number[]; query: string; limit?: number;
}) {
  const [all, setAll] = useState(false);
  const q = query.trim().toLowerCase();
  const filtered = useMemo(() => (q ? rows.filter((r) => r.name.toLowerCase().includes(q)) : rows), [rows, q]);
  const shown = all || q ? filtered : filtered.slice(0, limit);
  const max = Math.max(1, ...rows.map((r) => r.papers.length));
  const ranks = useMemo(() => new Map(rows.map((r, i) => [r.name, i + 1])), [rows]);
  if (!rows.length) {
    return (
      <EmptyState title={kind === "framework" ? "No frameworks or models recorded" : "No named methods recorded"}>
        These come from the full-paper summaries and the relevance judgments. Summarize more papers to fill this list.
      </EmptyState>
    );
  }
  const hrefFor = (name: string) => (kind === "framework" ? libraryHref({ framework: [name], score }) : libraryHref({ q: name, score }));
  return (
    <>
      <TableScroll maxHeight="70vh" aria-label={kind === "framework" ? "Frameworks and models by usage" : "Named methods by usage"}>
        <Table className="min-w-[560px]">
          <THead>
            <tr>
              <Th align="right" className="w-12">#</Th>
              <Th>{kind === "framework" ? "Framework or model" : "Method"}</Th>
              <Th>Papers</Th>
              {years.map((y) => <Th key={y} align="right">{y}</Th>)}
              <Th align="right" title="Papers scored 2 or 3">Relevant</Th>
              <Th>Most common family</Th>
            </tr>
          </THead>
          <tbody>
            {shown.map((r) => (
              <Tr key={r.name}>
                <Td align="right" muted className="w-12">{ranks.get(r.name)}</Td>
                <Td className="min-w-[180px]">
                  <Link to={hrefFor(r.name)} className="font-medium text-ink hover:text-accent hover:underline"
                    title={kind === "framework" ? `Library: papers using ${r.name}` : `Library: search for ${r.name}`}>
                    {r.name}
                  </Link>
                </Td>
                <Td wrap={false}><MiniBar value={r.papers.length} max={max} width={96} /></Td>
                {years.map((y) => <Td key={y} align="right" muted>{fmtInt(r.byYear.get(y) ?? 0)}</Td>)}
                <Td align="right" muted>{fmtInt(r.relevant)}</Td>
                <Td muted>{r.topFamily ? famLabel(r.topFamily) : <span className="text-ink-3">—</span>}</Td>
              </Tr>
            ))}
            {!shown.length ? <tr><td colSpan={5 + years.length} className="px-3 py-6 text-center text-[0.8125rem] text-ink-2">Nothing matches “{query}”.</td></tr> : null}
          </tbody>
        </Table>
      </TableScroll>
      <TableNote>
        {q ? `${fmtInt(filtered.length)} of ${fmtInt(rows.length)} match.` : `Showing ${fmtInt(shown.length)} of ${fmtInt(rows.length)}.`}{" "}
        {!q && rows.length > limit ? <button type="button" className="link" onClick={() => setAll((a) => !a)}>{all ? `Show the top ${limit}` : "Show all"}</button> : null}
        {kind === "method" ? " Method names open a Library search, since methods are free text." : null}
      </TableNote>
    </>
  );
}
