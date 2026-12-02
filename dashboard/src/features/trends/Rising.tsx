// Delta table: share of each year's papers using an item, and the change between the
// two most recent years in percentage points, drawn as a diverging bar (blue = rising,
// orange = falling, neutral axis at zero; the signed number is always printed).
import { Fragment, useState } from "react";
import { Link } from "react-router";
import { EmptyState, Table, TableNote, TableScroll, Td, Th, THead, Tr } from "../../components/index.ts";
import { fmtInt, plural } from "../../lib/format.ts";
import type { RiseData, RiseRow } from "./model.ts";

const pct = (s: number) => `${(100 * s).toFixed(s > 0 && s < 0.1 ? 1 : 0)}%`;
const pp = (d: number) => `${d > 0 ? "+" : d < 0 ? "−" : "±"}${Math.abs(100 * d).toFixed(1)} pp`;

export function RisingTable({ data, itemLabel, hrefFor, display, edge = 10 }: {
  data: RiseData; itemLabel: string; hrefFor: (row: RiseRow) => string | null;
  /** display name for a row (defaults to its most common spelling) */
  display?: (row: RiseRow) => string; edge?: number;
}) {
  const [all, setAll] = useState(false);
  const { rows, y1, y2, n1, n2 } = data;
  if (!n1 || !n2) {
    return (
      <EmptyState title={`Not enough papers from ${n1 ? y2 : y1} to compare`}>
        Rising and falling items need papers from both {y1} and {y2} in this scope.
      </EmptyState>
    );
  }
  if (!rows.length) return <EmptyState title={`No ${itemLabel.toLowerCase()} appear in at least two papers`}>Widen the scope or pick another category.</EmptyState>;
  const maxAbs = Math.max(0.0001, ...rows.map((r) => Math.abs(r.delta)));
  const truncated = !all && rows.length > edge * 2 + 2;
  const head = truncated ? rows.slice(0, edge) : rows;
  const tail = truncated ? rows.slice(-edge) : [];
  const hidden = rows.length - head.length - tail.length;
  const renderRow = (r: RiseRow) => {
    const to = hrefFor(r);
    const name = display ? display(r) : r.name;
    const w = (Math.abs(r.delta) / maxAbs) * 50;
    return (
      <Tr key={r.key}>
        <Td className="min-w-[180px]">
          {to ? <Link to={to} className="font-medium text-ink hover:text-accent hover:underline">{name}</Link> : <span className="font-medium">{name}</span>}
          {r.isNew ? <span className="ml-2 rounded border border-line-2 px-1 py-px text-2xs font-medium text-ink-2" title={`Not used by any ${y1} paper in this scope`}>new in {y2}</span> : null}
        </Td>
        <Td align="right" muted wrap={false}>{fmtInt(r.c1)} <span className="text-ink-3">· {pct(r.s1)}</span></Td>
        <Td align="right" muted wrap={false}>{fmtInt(r.c2)} <span className="text-ink-3">· {pct(r.s2)}</span></Td>
        <Td wrap={false} className="w-[220px]">
          <span className="flex items-center gap-2" title={`${name}: ${pct(r.s1)} of ${y1} papers → ${pct(r.s2)} of ${y2} papers`}>
            <span className="relative block h-2.5 w-[120px] shrink-0" aria-hidden="true">
              <span className="absolute inset-y-[-3px] left-1/2 w-px bg-line-2" />
              {r.delta !== 0 ? (
                <span className="absolute inset-y-0"
                  style={r.delta > 0
                    ? { left: "50%", width: `${w}%`, background: "var(--cat-1)", borderRadius: "0 3px 3px 0" }
                    : { right: "50%", width: `${w}%`, background: "var(--cat-2)", borderRadius: "3px 0 0 3px" }} />
              ) : null}
            </span>
            <span className="tnum text-xs font-medium text-ink">{pp(r.delta)}</span>
          </span>
        </Td>
      </Tr>
    );
  };
  return (
    <>
      <TableScroll maxHeight="70vh" aria-label={`${itemLabel}: change in share between ${y1} and ${y2}`}>
        <Table className="min-w-[620px]">
          <THead>
            <tr>
              <Th>{itemLabel}</Th>
              <Th align="right" title={`Papers from ${y1} using it, and their share of ${plural(n1, "paper")}`}>{y1} <span className="font-normal text-ink-3">of {fmtInt(n1)}</span></Th>
              <Th align="right" title={`Papers from ${y2} using it, and their share of ${plural(n2, "paper")}`}>{y2} <span className="font-normal text-ink-3">of {fmtInt(n2)}</span></Th>
              <Th title="Change in the share of papers, in percentage points">Change</Th>
            </tr>
          </THead>
          <tbody>
            {head.map(renderRow)}
            {truncated ? (
              <Fragment>
                <tr>
                  <td colSpan={4} className="border-b border-line bg-subtle px-3 py-1.5 text-center text-xs text-ink-3">
                    {plural(hidden, "item")} with smaller changes · <button type="button" className="link" onClick={() => setAll(true)}>show all</button>
                  </td>
                </tr>
                {tail.map(renderRow)}
              </Fragment>
            ) : null}
          </tbody>
        </Table>
      </TableScroll>
      <TableNote>
        Share = papers from that year using the item, divided by all papers from that year in this scope; items need at least two papers in total.
        {all && rows.length > edge * 2 + 2 ? <> <button type="button" className="link" onClick={() => setAll(false)}>Show only the largest changes</button></> : null}
      </TableNote>
    </>
  );
}

export function DivergingLegend() {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2" aria-label="Change legend">
      <li className="inline-flex items-center gap-1.5"><span aria-hidden="true" className="inline-block h-2.5 w-2.5 rounded-[3px]" style={{ background: "var(--cat-1)" }} />Larger share in the later year</li>
      <li className="inline-flex items-center gap-1.5"><span aria-hidden="true" className="inline-block h-2.5 w-2.5 rounded-[3px]" style={{ background: "var(--cat-2)" }} />Smaller share</li>
    </ul>
  );
}
