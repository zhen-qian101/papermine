// Virtualized screening audit: every candidate (including score 0) with its
// keyword score, glm pre-screen, final score, agreement and the judge's rationale.
// Rows grow when the rationale is expanded (measured by the virtualizer).
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { Heatmap, ScoreBadge, TableScroll, type SortDir } from "../../components/index.ts";
import { useData } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import { fmtInt, plural } from "../../lib/format.ts";
import { JUDGE_KIND } from "../../lib/labels.ts";
import { usePaperSelection } from "../../lib/urlState.ts";
import type { ScreenRow } from "../../types.ts";
import { agreementOf, MATRIX_KEYS, type Agreement, type AuditSortKey } from "./audit.ts";

const GRID = "grid grid-cols-[minmax(220px,2.2fr)_104px_40px_52px_88px_108px_minmax(220px,2fr)] items-start gap-x-3";

const AGREEMENT_TEXT: Record<Agreement, string> = {
  agree: "Agree", higher: "glm higher", lower: "glm lower", "no-glm": "No pre-screen", self: "glm score is final", unjudged: "Not judged",
};

function AgreementCell({ r }: { r: ScreenRow }) {
  const a = agreementOf(r);
  const diff = r.llm_score !== null && r.score !== null ? Math.abs(r.llm_score - r.score) : 0;
  const strong = a === "higher" || a === "lower";
  return (
    <span className={cx("inline-flex items-center gap-1.5 text-xs", strong ? "font-medium text-ink" : "text-ink-3")}
      title={strong ? `The glm pre-screen scored ${r.llm_score}, the final score is ${r.score}` : AGREEMENT_TEXT[a]}>
      {strong ? <span aria-hidden="true" className="tnum inline-flex h-4 min-w-4 items-center justify-center rounded border border-line-2 px-0.5 text-2xs">{a === "higher" ? "+" : "−"}{diff}</span> : null}
      {a === "agree" ? <span aria-hidden="true">✓</span> : null}
      {AGREEMENT_TEXT[a]}
    </span>
  );
}

const HEADERS: { key: AuditSortKey | null; label: string; title?: string; align?: "right" }[] = [
  { key: "title", label: "Paper" },
  { key: "venue", label: "Venue" },
  { key: "prov", label: "Prov.", title: "Provisional keyword score 0-3", align: "right" },
  { key: "glm", label: "glm", title: "glm-5.3-flash pre-screen score" },
  { key: "final", label: "Final", title: "Final relevance score" },
  { key: null, label: "Agreement" },
  { key: null, label: "Rationale (final judge)" },
];

export function AuditTable({ rows, sortKey, sortDir, onSort, resetKey }: {
  rows: ScreenRow[]; sortKey: AuditSortKey; sortDir: "asc" | "desc"; onSort: (k: AuditSortKey) => void; resetKey: string;
}) {
  const kb = useData();
  const { hrefFor } = usePaperSelection();
  const scrollRef = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  // oxlint-disable-next-line react/incompatible-library -- TanStack Virtual returns fresh functions by design
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 60,
    overscan: 8,
    getItemKey: (i) => rows[i]?.id ?? i,
  });
  useEffect(() => { scrollRef.current?.scrollTo({ top: 0 }); }, [resetKey]);
  const toggle = (id: string) => setExpanded((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const items = virtualizer.getVirtualItems();

  return (
    <TableScroll ref={scrollRef} maxHeight="72vh" role="table" aria-label="Screening audit" aria-rowcount={rows.length + 1}>
      <div className="min-w-[920px]">
        <div role="row" aria-rowindex={1} className={cx(GRID, "sticky top-0 z-10 border-b border-line bg-subtle px-3 py-2 text-xs font-medium text-ink-2")}>
          {HEADERS.map((h) => {
            const dir: SortDir = h.key && h.key === sortKey ? sortDir : null;
            return (
              <div key={h.label} role="columnheader" title={h.title} className={h.align === "right" ? "text-right" : undefined}
                aria-sort={dir === "asc" ? "ascending" : dir === "desc" ? "descending" : h.key ? "none" : undefined}>
                {h.key ? (
                  <button type="button" onClick={() => onSort(h.key as AuditSortKey)} className="inline-flex items-center gap-1 rounded hover:text-ink">
                    {h.label}
                    <svg width="8" height="10" viewBox="0 0 8 10" aria-hidden="true">
                      <path d="M4 1 7 4H1z" fill={dir === "asc" ? "currentColor" : "var(--line-2)"} />
                      <path d="M4 9 1 6h6z" fill={dir === "desc" ? "currentColor" : "var(--line-2)"} />
                    </svg>
                  </button>
                ) : h.label}
              </div>
            );
          })}
        </div>
        {rows.length === 0 ? (
          <p className="px-3 py-10 text-center text-[0.8125rem] text-ink-2">No candidate matches these filters.</p>
        ) : (
          <div role="rowgroup" className="relative" style={{ height: virtualizer.getTotalSize() }}>
            {items.map((item) => {
              const r = rows[item.index];
              const inKb = kb.paperById.has(r.id);
              const open = expanded.has(r.id);
              const long = (r.rationale?.length ?? 0) > 80;
              const judge = JUDGE_KIND(r.judge);
              return (
                <div
                  key={item.key}
                  role="row"
                  aria-rowindex={item.index + 2}
                  data-index={item.index}
                  ref={virtualizer.measureElement}
                  className={cx(GRID, "absolute left-0 right-0 top-0 border-b border-line px-3 py-2 text-[0.8125rem] hover:bg-subtle")}
                  style={{ transform: `translateY(${item.start}px)` }}
                >
                  <div role="cell" className="min-w-0">
                    {inKb ? (
                      <Link to={hrefFor(r.id)} preventScrollReset className="line-clamp-2 font-medium leading-snug text-ink hover:text-accent" title={r.title}>{r.title}</Link>
                    ) : (
                      <span className="line-clamp-2 leading-snug text-ink" title={r.title}>{r.title}</span>
                    )}
                    <span className="id block truncate text-2xs" title={r.id}>{r.id}{inKb ? "" : " · not in the library"}</span>
                  </div>
                  <div role="cell" className="min-w-0 truncate text-xs text-ink-2">{kb.venueByKey.get(r.venue_key)?.label ?? r.venue_key}</div>
                  <div role="cell" className="tnum text-right text-ink-2" title={r.variant_hits.length ? `Keyword hits: ${r.variant_hits.join(", ")}` : "No variant keyword hits"}>{r.provisional}</div>
                  <div role="cell">{r.llm_score === null ? <span className="text-ink-3">—</span> : <ScoreBadge score={r.llm_score} variant="number" size="sm" judge="glm pre-screen" />}</div>
                  <div role="cell" className="flex items-center gap-1">
                    {r.score === null ? <span className="text-xs text-ink-3">—</span> : <ScoreBadge score={r.score} variant="number" size="sm" judge={r.judge} />}
                    {judge && r.score !== null ? <span className="text-2xs text-ink-3" title={r.judge ?? undefined}>{judge === "claude" ? "Claude" : judge}</span> : null}
                  </div>
                  <div role="cell"><AgreementCell r={r} /></div>
                  <div role="cell" className="min-w-0 text-xs leading-relaxed text-ink-2">
                    {r.rationale ? (
                      <>
                        <span className={open ? undefined : "line-clamp-2"}>{r.rationale}</span>
                        {long ? <button type="button" className="link text-2xs" onClick={() => toggle(r.id)} aria-expanded={open}>{open ? "Less" : "More"}</button> : null}
                      </>
                    ) : <span className="text-ink-3">No rationale recorded</span>}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </TableScroll>
  );
}

const MATRIX_LABEL: Record<string, string> = { "3": "3", "2": "2", "1": "1", "0": "0", none: "None" };

/** glm pre-screen (rows) x final score (columns); a click filters the audit to that cell. */
export function AgreementMatrix({ cells, selected, onSelect }: {
  cells: Map<string, number>; selected: { row: string; col: string } | null; onSelect: (glm: string, final: string) => void;
}) {
  const rows = MATRIX_KEYS.map((k) => ({ key: k, label: k === "none" ? "No pre-screen" : `glm ${k}` }));
  const cols = MATRIX_KEYS.map((k) => ({ key: k, label: k === "none" ? "Unjudged" : `Final ${MATRIX_LABEL[k]}` }));
  const total = [...cells.values()].reduce((s, n) => s + n, 0);
  return (
    <Heatmap
      label="glm pre-screen score by final score"
      rows={rows}
      cols={cols}
      value={(r, c) => cells.get(`${r}|${c}`) ?? 0}
      rowLabelWidth={110}
      cellWidth={68}
      cellHeight={28}
      selected={selected}
      onCellClick={onSelect}
      cellTitle={(r, c, v) => `${r.label}, ${c.label}: ${plural(v, "candidate")}${total ? ` (${Math.round((100 * v) / total)}%)` : ""}${r.key === c.key && r.key !== "none" ? " · agree" : ""}`}
      footer={<p className="mt-1 text-2xs text-ink-3">Cells on the diagonal are agreements. {fmtInt(total)} candidates in all.</p>}
    />
  );
}
