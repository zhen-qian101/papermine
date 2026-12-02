// Generic SVG cell grid (variant x score, dataset x variant, family x stage, ...).
// Color = sequential ramp of the cell value; every non-zero cell also prints its
// count, so values never depend on color alone. Cells can be clickable/keyboard
// focusable; hover shows a tooltip. Wide grids scroll horizontally inside their box.
import { useId, useMemo, useState, type ReactNode } from "react";
import { seqInkVar, seqVar } from "../lib/colors.ts";
import { cx } from "../lib/cx.ts";
import { fmtInt } from "../lib/format.ts";

export interface HeatmapAxisItem { key: string; label: string; /** optional small swatch color (CSS) */ color?: string; title?: string }

export interface HeatmapProps {
  rows: HeatmapAxisItem[];
  cols: HeatmapAxisItem[];
  /** value for a cell; return 0/null for empty */
  value: (rowKey: string, colKey: string) => number | null | undefined;
  /** color domain max (default: max cell value) */
  max?: number;
  onCellClick?: (rowKey: string, colKey: string) => void;
  /** tooltip text; defaults to "row · col: n" */
  cellTitle?: (row: HeatmapAxisItem, col: HeatmapAxisItem, v: number) => string;
  /** number shown in the cell; defaults to the integer value (hidden for 0) */
  formatValue?: (v: number) => string;
  /** accessible name of the grid */
  label: string;
  /** width reserved for row labels in px (default 200) */
  rowLabelWidth?: number;
  cellWidth?: number;
  cellHeight?: number;
  /** rotate column labels (for many/long columns) */
  rotateColumnLabels?: boolean;
  /** currently highlighted cell */
  selected?: { row: string; col: string } | null;
  /** extra content below (legend notes) */
  footer?: ReactNode;
  className?: string;
}

export function Heatmap({
  rows, cols, value, max, onCellClick, cellTitle, formatValue, label, rowLabelWidth = 200, cellWidth = 56, cellHeight = 28,
  rotateColumnLabels = false, selected, footer, className,
}: HeatmapProps) {
  const uid = useId();
  const [hover, setHover] = useState<{ r: number; c: number } | null>(null);
  const grid = useMemo(() => rows.map((r) => cols.map((c) => Number(value(r.key, c.key) ?? 0) || 0)), [rows, cols, value]);
  const domainMax = max ?? Math.max(0, ...grid.flat());
  const headerH = rotateColumnLabels ? Math.min(140, 16 + 6.2 * Math.max(...cols.map((c) => c.label.length), 4)) : 34;
  const width = rowLabelWidth + cols.length * cellWidth;
  const height = headerH + rows.length * cellHeight;
  const fmt = formatValue ?? ((v: number) => (v === 0 ? "" : fmtInt(Math.round(v))));
  const titleFor = (ri: number, ci: number) => {
    const v = grid[ri][ci];
    return cellTitle ? cellTitle(rows[ri], cols[ci], v) : `${rows[ri].label} · ${cols[ci].label}: ${fmtInt(v)}`;
  };

  if (!rows.length || !cols.length) return <p className="text-sm text-ink-2">Nothing to show yet.</p>;

  return (
    <div className={cx("relative", className)}>
      <div className="overflow-x-auto">
        <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="grid" aria-label={label} className="block text-[11px]">
          <g role="row">
            {cols.map((c, ci) => (
              <g key={c.key} role="columnheader" aria-label={c.label}
                transform={rotateColumnLabels
                  ? `translate(${rowLabelWidth + ci * cellWidth + cellWidth / 2}, ${headerH - 6}) rotate(-40)`
                  : `translate(${rowLabelWidth + ci * cellWidth + cellWidth / 2}, ${headerH - 10})`}>
                <title>{c.title ?? c.label}</title>
                <text textAnchor={rotateColumnLabels ? "start" : "middle"} fill={hover?.c === ci ? "var(--ink)" : "var(--ink-2)"} fontWeight={hover?.c === ci ? 600 : 400}>
                  {c.label}
                </text>
              </g>
            ))}
          </g>
          {rows.map((r, ri) => (
            <g key={r.key} role="row" transform={`translate(0, ${headerH + ri * cellHeight})`}>
              <g role="rowheader" aria-label={r.label}>
                <title>{r.title ?? r.label}</title>
                {r.color ? <rect x={0} y={cellHeight / 2 - 4} width={8} height={8} rx={2} fill={r.color} /> : null}
                <text x={r.color ? 14 : 0} y={cellHeight / 2} dominantBaseline="central" fill={hover?.r === ri ? "var(--ink)" : "var(--ink-2)"}
                  fontWeight={hover?.r === ri ? 600 : 400}>
                  {clip(r.label, Math.floor((rowLabelWidth - (r.color ? 20 : 6)) / 6.4))}
                </text>
              </g>
              {cols.map((c, ci) => {
                const v = grid[ri][ci];
                const t = domainMax > 0 ? v / domainMax : 0;
                const isSel = selected?.row === r.key && selected?.col === c.key;
                const isHover = hover?.r === ri && hover?.c === ci;
                const clickable = Boolean(onCellClick) && v > 0;
                return (
                  <g
                    key={c.key}
                    role="gridcell"
                    aria-label={titleFor(ri, ci)}
                    aria-selected={isSel || undefined}
                    tabIndex={clickable ? 0 : undefined}
                    transform={`translate(${rowLabelWidth + ci * cellWidth}, 0)`}
                    className={clickable ? "cursor-pointer outline-none" : undefined}
                    onMouseEnter={() => setHover({ r: ri, c: ci })}
                    onMouseLeave={() => setHover(null)}
                    onFocus={() => setHover({ r: ri, c: ci })}
                    onBlur={() => setHover(null)}
                    onClick={clickable ? () => onCellClick?.(r.key, c.key) : undefined}
                    onKeyDown={clickable ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onCellClick?.(r.key, c.key); } } : undefined}
                  >
                    <title>{titleFor(ri, ci)}</title>
                    <rect x={1} y={1} width={cellWidth - 2} height={cellHeight - 2} rx={3}
                      fill={v > 0 ? seqVar(t) : "var(--subtle)"}
                      stroke={isSel || isHover ? "var(--ink)" : "none"} strokeWidth={isSel ? 2 : 1.25} />
                    <text x={cellWidth / 2} y={cellHeight / 2} textAnchor="middle" dominantBaseline="central" className="tnum"
                      fill={v > 0 ? seqInkVar(t) : "var(--ink-3)"} fontWeight={500} pointerEvents="none">
                      {fmt(v)}
                    </text>
                  </g>
                );
              })}
            </g>
          ))}
        </svg>
      </div>
      <HeatmapLegend max={domainMax} id={uid} />
      {footer}
    </div>
  );
}

function clip(s: string, n: number) {
  return s.length > n ? `${s.slice(0, Math.max(1, n - 1))}…` : s;
}

function HeatmapLegend({ max, id }: { max: number; id: string }) {
  if (max <= 0) return null;
  const steps = [1, 2, 3, 4, 5, 6];
  return (
    <div className="mt-2 flex items-center gap-2 text-2xs text-ink-3" aria-hidden="true" id={id}>
      <span>Fewer</span>
      <span className="flex">
        {steps.map((s) => <span key={s} className="h-2.5 w-5 first:rounded-l last:rounded-r" style={{ background: `var(--seq-${s})` }} />)}
      </span>
      <span>More (max {fmtInt(Math.round(max))})</span>
    </div>
  );
}
