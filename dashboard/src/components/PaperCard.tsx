// Compact "snapshot" card for a paper: relevance, venue, title (opens the drawer),
// authors, TL;DR (AI) or abstract, variant chips.
import { Link } from "react-router";
import { cx } from "../lib/cx.ts";
import { fmtAuthors, fmtDate, truncate } from "../lib/format.ts";
import { usePaperSelection } from "../lib/urlState.ts";
import type { Paper } from "../types.ts";
import { VariantChip, VenueChip } from "./Chips.tsx";
import { PinButton } from "./Layout.tsx";
import { PdfChip } from "./PrivatePdf.tsx";
import { ScoreBadge } from "./ScoreBadge.tsx";

export interface PaperCardProps {
  paper: Paper;
  /** hide the summary line and chips */
  compact?: boolean;
  /** max variant chips (default 3) */
  maxVariants?: number;
  /** extra content under the card body (e.g. "new" badge, reason) */
  footer?: React.ReactNode;
  className?: string;
}

export function PaperCard({ paper: p, compact = false, maxVariants = 3, footer, className }: PaperCardProps) {
  const { hrefFor } = usePaperSelection();
  const blurb = p.summary?.tldr || p.abstract || "";
  return (
    <article className={cx("group relative min-w-0 rounded-lg border border-line bg-surface px-4 py-3 transition-colors hover:border-line-2", className)}>
      <div className="flex items-center gap-2 text-xs text-ink-3">
        <ScoreBadge score={p.judgment.score} judge={p.judgment.judge} />
        <span aria-hidden="true" className="h-3 w-px bg-line" />
        <VenueChip venueKey={p.venue_key} label={p.venue} tier={p.tier} className="h-5" />
        {p.pub_date ? <span className="tnum hidden sm:inline">{fmtDate(p.pub_date)}</span> : null}
        <PdfChip pdfKey={p.pdf_key} className="ml-auto h-5" />
        <span className={cx(!p.pdf_key && "ml-auto", "-mr-2 -mt-1 opacity-60 group-hover:opacity-100 focus-within:opacity-100")}>
          <PinButton id={p.id} />
        </span>
      </div>
      <h3 className="mt-1.5 text-[0.9375rem] font-semibold leading-snug">
        <Link to={hrefFor(p.id)} preventScrollReset className="hover:text-accent focus-visible:text-accent">
          {p.title}
        </Link>
      </h3>
      <p className="mt-0.5 truncate text-xs text-ink-2">{fmtAuthors(p.authors)}</p>
      {!compact && blurb ? (
        <p className="mt-2 text-[0.8125rem] leading-relaxed text-ink-2">
          {p.summary?.tldr ? <span className="mr-1 rounded bg-subtle px-1 py-px text-2xs font-medium text-ink-3" title={`AI-generated TL;DR (${p.summary.model})`}>TL;DR</span> : null}
          {truncate(blurb, 240)}
        </p>
      ) : null}
      {!compact && p.judgment.variants.length ? (
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          {p.judgment.variants.slice(0, maxVariants).map((v) => <VariantChip key={v} variant={v} display="code" />)}
          {p.judgment.variants.length > maxVariants ? <span className="chip">+{p.judgment.variants.length - maxVariants}</span> : null}
        </div>
      ) : null}
      {footer ? <div className="mt-2.5">{footer}</div> : null}
    </article>
  );
}
