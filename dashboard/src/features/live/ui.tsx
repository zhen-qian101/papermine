// Small pieces of the live page: score badge with the live spec's rubric, status chip,
// pulse dot and live-spec variant chips (glyphs.tsx holds the ring and spinner).
import { ScoreMeter } from "../../components/ScoreBadge.tsx";
import { categoricalVar } from "../../lib/colors.ts";
import { cx } from "../../lib/cx.ts";
import { SCORE_LABEL } from "../../lib/labels.ts";
import type { Spec, Status } from "../../../shared/live.ts";
import { StatusGlyph } from "./glyphs.tsx";
import { STATUS_LABEL, variantId } from "./model.ts";

export { ProgressRing, Spinner, StatusGlyph } from "./glyphs.tsx";

type S = 0 | 1 | 2 | 3;

/**
 * glm's score for this search: meter + number (+ label). The tooltip quotes the live
 * spec's rubric, not the dashboard's own topic (ScoreBadge describes that one).
 */
export function LiveScoreBadge({ score, spec, source = "abstract", withLabel = false, className }: {
  score: S; spec: Spec | null; source?: "abstract" | "title" | "digest"; withLabel?: boolean; className?: string;
}) {
  const label = SCORE_LABEL[score];
  const from = source === "digest" ? "from its 8-aspect digest" : source === "title" ? "from the title only" : "from title and abstract";
  const rubric = spec?.rubric?.[String(score) as "0" | "1" | "2" | "3"];
  const text = `Relevance ${score} of 3 (${label}), scored by glm-5.3-flash ${from}`;
  return (
    <span className={cx("inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap text-xs leading-none", className)} role="img" aria-label={text} title={rubric ? `${text}. Rubric: ${rubric}` : text}>
      <ScoreMeter score={score} />
      <span className="tnum font-semibold text-ink">{score}</span>
      {withLabel ? <span className="text-ink-2">{label}</span> : null}
    </span>
  );
}

const STATUS_TONE: Partial<Record<Status, string>> = {
  paused: "border-warn-line text-warn",
  failed: "border-[color:var(--danger)] text-danger",
  done: "text-ink",
};

/** Status as icon + word (colour is never alone). */
export function StatusChip({ status, pct, className }: { status: Status; pct?: number | null; className?: string }) {
  const showPct = pct !== null && pct !== undefined && (status === "scoring" || status === "paused" || status === "stopped");
  return (
    <span className={cx("chip", STATUS_TONE[status], className)}>
      <StatusGlyph status={status} pct={pct ?? null} size={12} />
      <span>{STATUS_LABEL[status]}</span>
      {showPct ? <span className="tnum text-ink-3">{pct}%</span> : null}
    </span>
  );
}

export function PulseDot({ className }: { className?: string }) {
  return <span aria-hidden="true" className={cx("pm-pulse inline-block h-2 w-2 shrink-0 rounded-full bg-accent", className)} />;
}

/** Chips for a result's variants, labelled from the live spec (V0 = core topic). */
export function LiveVariantChips({ ids, spec, className }: { ids: readonly string[]; spec: Spec | null; className?: string }) {
  if (!ids.length) return null;
  const variants = spec?.variants ?? [];
  return (
    <span className={cx("flex flex-wrap gap-1", className)}>
      {ids.map((raw) => {
        const id = variantId(raw);
        const i = variants.findIndex((v) => variantId(v.id) === id);
        const v = i >= 0 ? variants[i] : null;
        return (
          <span key={id} className="chip max-w-[260px]" title={v ? `${id} ${v.label}${v.inclusion ? `: ${v.inclusion}` : ""}` : id}>
            <span aria-hidden="true" className="inline-block h-2 w-2 shrink-0 rounded-[2px]" style={{ background: categoricalVar(i >= 0 ? i : 14) }} />
            <span className="tnum font-medium text-ink">{id}</span>
            {v?.label ? <span className="chip-text">{v.label}</span> : null}
          </span>
        );
      })}
    </span>
  );
}
