// Page-level layout primitives: PageHeader, Section, StatTile, EmptyState, ExternalLink, PinButton.
import type { ReactNode } from "react";
import { Link } from "react-router";
import { cx } from "../lib/cx.ts";
import { safeUrl } from "../lib/format.ts";
import { usePins } from "../lib/storage.ts";
import { IconExternal, IconStar } from "./icons.tsx";

export function PageHeader({ title, lede, actions, children }: { title: ReactNode; lede?: ReactNode; actions?: ReactNode; children?: ReactNode }) {
  return (
    <header className="mb-7">
      <div className="flex flex-wrap items-start gap-3">
        <h1 className="page-title min-w-0 flex-1">{title}</h1>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
      {lede ? <p className="page-lede">{lede}</p> : null}
      {children}
    </header>
  );
}

export interface SectionProps {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  id?: string;
  className?: string;
  children: ReactNode;
}

export function Section({ title, description, actions, id, className, children }: SectionProps) {
  return (
    <section id={id} className={cx("mb-10 scroll-mt-20", className)} aria-labelledby={id ? `${id}-h` : undefined}>
      <div className="mb-3 flex flex-wrap items-end gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1">
          <h2 id={id ? `${id}-h` : undefined} className="text-[1.0625rem] font-semibold leading-snug tracking-[-0.005em]">{title}</h2>
          {description ? <p className="mt-0.5 max-w-[72ch] text-[0.8125rem] text-ink-2">{description}</p> : null}
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
      {children}
    </section>
  );
}

export interface StatTileProps {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  /** internal link (e.g. a pre-filtered library view) */
  to?: string;
  className?: string;
}

export function StatTile({ label, value, hint, to, className }: StatTileProps) {
  const body = (
    <>
      <div className="tnum text-[1.625rem] font-semibold leading-none tracking-[-0.02em] text-ink">{value}</div>
      <div className="mt-2 text-[0.8125rem] font-medium text-ink">{label}</div>
      {hint ? <div className="mt-0.5 text-xs text-ink-3">{hint}</div> : null}
    </>
  );
  const cls = cx("block rounded-lg border border-line bg-surface px-4 py-3.5", to && "transition-colors hover:border-line-2 hover:bg-subtle", className);
  return to ? <Link to={to} className={cls}>{body}</Link> : <div className={cls}>{body}</div>;
}

export function EmptyState({ title, children, action, className }: { title: ReactNode; children?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cx("rounded-lg border border-dashed border-line-2 px-6 py-10 text-center", className)}>
      <p className="text-sm font-semibold text-ink">{title}</p>
      {children ? <div className="mx-auto mt-1 max-w-[56ch] text-[0.8125rem] text-ink-2">{children}</div> : null}
      {action ? <div className="mt-4 flex justify-center gap-2">{action}</div> : null}
    </div>
  );
}

/** Outbound link to a source. Untrusted URLs are sanitised; unsafe ones render as plain text. */
export function ExternalLink({ href, children, className, icon = true }: { href: string | null | undefined; children: ReactNode; className?: string; icon?: boolean }) {
  const url = safeUrl(href);
  if (!url) return <span className={className}>{children}</span>;
  return (
    <a href={url} target="_blank" rel="noopener noreferrer nofollow" className={cx("link inline-flex items-center gap-1", className)}>
      {children}
      {icon ? <IconExternal size={12} className="opacity-70" /> : null}
      <span className="sr-only"> (opens in a new tab)</span>
    </a>
  );
}

/** Star toggle for a paper (persisted in localStorage when available). */
export function PinButton({ id, className, withLabel = false }: { id: string; className?: string; withLabel?: boolean }) {
  const { isPinned, toggle } = usePins();
  const on = isPinned(id);
  return (
    <button
      type="button"
      className={cx("btn btn-ghost", !withLabel && "btn-icon", on && "text-accent", className)}
      aria-pressed={on}
      aria-label={on ? "Unpin paper" : "Pin paper"}
      title={on ? "Pinned. Click to unpin" : "Pin this paper (saved in this browser)"}
      onClick={(e) => { e.preventDefault(); e.stopPropagation(); toggle(id); }}
    >
      <IconStar filled={on} />
      {withLabel ? <span>{on ? "Pinned" : "Pin"}</span> : null}
    </button>
  );
}
