// Relevance score 0-3. Encoded three ways so it never relies on color alone:
// number of filled bars, ink density of the accent hue, and a text label.
import { cx } from "../lib/cx.ts";
import { scoreVar } from "../lib/colors.ts";
import { SCORE_DESCRIPTION, scoreLabel } from "../lib/labels.ts";
import type { Score } from "../types.ts";

export interface ScoreMeterProps { score: number | null | undefined; size?: "sm" | "md" | "lg"; className?: string }

/** Just the three-bar meter (decorative unless given a title by the parent). */
export function ScoreMeter({ score, size = "md", className }: ScoreMeterProps) {
  const s = score === null || score === undefined ? null : Math.max(0, Math.min(3, Math.round(score)));
  const dims = size === "sm" ? { w: 3, gap: 1.5, h: [5, 8, 11] } : size === "lg" ? { w: 5, gap: 2.5, h: [8, 13, 18] } : { w: 4, gap: 2, h: [6, 9, 12] };
  const width = dims.w * 3 + dims.gap * 2;
  const height = dims.h[2];
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true" className={cx("shrink-0", className)}>
      {dims.h.map((h, i) => {
        const filled = s !== null && i < s;
        return (
          <rect key={i} x={i * (dims.w + dims.gap)} y={height - h} width={dims.w} height={h} rx={1}
            fill={filled ? scoreVar(s) : "none"} stroke={filled ? "none" : "var(--line-2)"} strokeWidth={1}
            strokeDasharray={s === null ? "2 1.5" : undefined} />
        );
      })}
    </svg>
  );
}

export interface ScoreBadgeProps {
  score: number | null | undefined;
  /** "full" = meter + number + label; "number" = meter + number; "meter" = meter only */
  variant?: "full" | "number" | "meter";
  size?: "sm" | "md" | "lg";
  /** optional judge name for the tooltip, e.g. "claude-opus-5-5" */
  judge?: string | null;
  className?: string;
}

export function ScoreBadge({ score, variant = "full", size = "md", judge, className }: ScoreBadgeProps) {
  const s = score === null || score === undefined ? null : (Math.max(0, Math.min(3, Math.round(score))) as Score);
  const text = s === null ? "Unjudged" : `Relevance ${s} of 3: ${scoreLabel(s)}`;
  const title = s === null ? "Not judged yet" : `${text}. ${SCORE_DESCRIPTION[s]}${judge ? ` Judged by ${judge}.` : ""}`;
  return (
    <span
      className={cx("inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap leading-none", size === "lg" ? "text-sm" : "text-xs", className)}
      title={title}
      aria-label={text}
      role="img"
    >
      <ScoreMeter score={s} size={size} />
      {variant !== "meter" ? <span className="tnum font-semibold text-ink">{s ?? "–"}</span> : null}
      {variant === "full" ? <span className="text-ink-2">{scoreLabel(s)}</span> : null}
    </span>
  );
}
