// Inline horizontal bar for table cells: value relative to a max, with the number
// printed beside it. Optional segments for a small stacked breakdown.
import { cx } from "../lib/cx.ts";
import { fmtInt } from "../lib/format.ts";

export interface MiniBarSegment { value: number; color: string; label: string }

export interface MiniBarProps {
  value: number;
  max: number;
  /** stacked segments that sum to value (each needs a label for the tooltip) */
  segments?: MiniBarSegment[];
  /** bar color when no segments (default accent) */
  color?: string;
  /** track width in px (default 80) */
  width?: number;
  /** text after the bar; defaults to the formatted value; pass null to hide */
  label?: React.ReactNode | null;
  title?: string;
  className?: string;
}

export function MiniBar({ value, max, segments, color = "var(--accent)", width = 80, label, title, className }: MiniBarProps) {
  const frac = max > 0 ? Math.max(0, Math.min(1, value / max)) : 0;
  const tip = title ?? (segments?.length ? segments.filter((s) => s.value > 0).map((s) => `${s.label}: ${fmtInt(s.value)}`).join(", ") : `${fmtInt(value)} of ${fmtInt(max)}`);
  return (
    <span className={cx("inline-flex items-center gap-2 align-middle", className)} title={tip}>
      <span className="relative inline-flex h-2 overflow-hidden rounded-sm bg-subtle" style={{ width }} aria-hidden="true">
        {segments?.length ? (
          <span className="flex h-full gap-px" style={{ width: `${frac * 100}%` }}>
            {segments.filter((s) => s.value > 0).map((s) => (
              <span key={s.label} className="h-full first:rounded-l-sm last:rounded-r-sm" style={{ width: `${(s.value / Math.max(1, value)) * 100}%`, background: s.color }} />
            ))}
          </span>
        ) : (
          <span className="h-full rounded-sm" style={{ width: `${frac * 100}%`, background: color }} />
        )}
      </span>
      {label === null ? null : <span className="tnum text-xs text-ink-2">{label ?? fmtInt(value)}</span>}
    </span>
  );
}
