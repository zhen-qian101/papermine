// Small form controls shared by the E3 pages (Datasets, Methods, Trends, What's new,
// Coverage). Plain HTML controls styled with the app tokens; every control has a
// visible or screen-reader label. Filters sit in one row above what they scope.
import { useCallback, useId, type ReactNode } from "react";
import { useSearchParams, type NavigateOptions } from "react-router";
import { cx } from "../../lib/cx.ts";
import { IconSearch } from "../../components/index.ts";

/** One left-aligned row of filters above the content they scope. */
export function ControlBar({ children, className, label = "Filters" }: { children: ReactNode; className?: string; label?: string }) {
  return (
    <div role="group" aria-label={label} className={cx("mb-4 flex flex-wrap items-end gap-x-4 gap-y-3", className)}>
      {children}
    </div>
  );
}

export interface SegmentedOption<T extends string> { value: T; label: ReactNode; title?: string }

/** Mutually exclusive choice rendered as a compact button group (aria-pressed). */
export function Segmented<T extends string>({ label, value, options, onChange, hideLabel = false, className }: {
  label: string; value: T; options: SegmentedOption<T>[]; onChange: (v: T) => void; hideLabel?: boolean; className?: string;
}) {
  const id = useId();
  return (
    <div className={cx("flex min-w-0 flex-col gap-1", className)}>
      <span id={id} className={cx("text-2xs font-medium text-ink-3", hideLabel && "sr-only")}>{label}</span>
      <div role="group" aria-labelledby={id} className="inline-flex max-w-full flex-wrap rounded-md border border-line-2 bg-subtle p-0.5">
        {options.map((o) => {
          const on = o.value === value;
          return (
            <button
              key={o.value}
              type="button"
              aria-pressed={on}
              title={o.title}
              onClick={() => onChange(o.value)}
              className={cx(
                "h-[26px] whitespace-nowrap rounded px-2.5 text-[0.8125rem] font-medium transition-colors",
                on ? "bg-surface text-ink shadow-[0_0_0_1px_var(--line-2)]" : "text-ink-2 hover:text-ink",
              )}
            >
              {o.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}

export interface SelectOption { value: string; label: string }

export function SelectField({ label, value, options, onChange, className, width }: {
  label: string; value: string; options: SelectOption[]; onChange: (v: string) => void; className?: string; width?: number;
}) {
  const id = useId();
  return (
    <div className={cx("flex min-w-0 flex-col gap-1", className)}>
      <label htmlFor={id} className="text-2xs font-medium text-ink-3">{label}</label>
      <select
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="h-[30px] max-w-full rounded-md border border-line-2 bg-surface px-2 text-[0.8125rem] text-ink"
        style={width ? { width } : undefined}
      >
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </div>
  );
}

export function SearchField({ label, value, onChange, placeholder, pageSearch = false, className }: {
  label: string; value: string; onChange: (v: string) => void; placeholder?: string;
  /** mark as the page's main search box (the "/" shortcut focuses it) */
  pageSearch?: boolean; className?: string;
}) {
  const id = useId();
  return (
    <div className={cx("flex min-w-0 flex-col gap-1", className)}>
      <label htmlFor={id} className="text-2xs font-medium text-ink-3">{label}</label>
      <div className="relative">
        <IconSearch size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-3" />
        <input
          id={id}
          type="search"
          value={value}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Escape" && value) { e.stopPropagation(); onChange(""); } }}
          data-page-search={pageSearch ? "" : undefined}
          autoComplete="off"
          spellCheck={false}
          className="h-[30px] w-full rounded-md border border-line-2 bg-surface pl-8 pr-2 text-[0.8125rem] text-ink placeholder:text-ink-3"
        />
      </div>
    </div>
  );
}

export function CheckField({ label, checked, onChange, hint }: { label: string; checked: boolean; onChange: (v: boolean) => void; hint?: string }) {
  return (
    <label className="inline-flex h-[30px] cursor-pointer select-none items-center gap-2 text-[0.8125rem] text-ink" title={hint}>
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="h-3.5 w-3.5 accent-[var(--accent)]" />
      {label}
    </label>
  );
}

/** Legend row: swatch (rect for bars) + text label. Text always wears text tokens. */
export function Legend({ items, className, label = "Legend" }: { items: { key: string; label: ReactNode; color: string; title?: string }[]; className?: string; label?: string }) {
  if (!items.length) return null;
  return (
    <ul aria-label={label} className={cx("flex flex-wrap gap-x-4 gap-y-1.5 text-xs text-ink-2", className)}>
      {items.map((it) => (
        <li key={it.key} className="inline-flex min-w-0 items-center gap-1.5" title={it.title}>
          <span aria-hidden="true" className="inline-block h-2.5 w-2.5 shrink-0 rounded-[3px]" style={{ background: it.color }} />
          <span className="truncate">{it.label}</span>
        </li>
      ))}
    </ul>
  );
}

/** Small "New" badge (text + accent outline; never color alone). */
export function NewBadge({ className, title = "Added since your last visit" }: { className?: string; title?: string }) {
  return (
    <span title={title} className={cx("inline-flex h-[18px] items-center rounded border border-[color:var(--accent)] bg-accent-soft px-1.5 text-2xs font-semibold uppercase tracking-wide text-accent", className)}>
      New
    </span>
  );
}

/** "Show as table" disclosure: the accessible twin of a chart. */
export function TableTwin({ summary = "Show the numbers as a table", children }: { summary?: string; children: ReactNode }) {
  return (
    <details className="mt-3 group">
      <summary className="inline-flex cursor-pointer items-center gap-1 text-xs font-medium text-ink-2 hover:text-ink">
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" className="transition-transform group-open:rotate-90"><path d="m3.5 2 3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1.4" /></svg>
        {summary}
      </summary>
      <div className="mt-2">{children}</div>
    </details>
  );
}

/** A name (not a number) as a StatTile value: smaller, wraps cleanly, proportional figures. */
export function TextValue({ children }: { children: ReactNode }) {
  return <span className="block text-[1.125rem] leading-snug tracking-[-0.01em] [overflow-wrap:anywhere]">{children}</span>;
}

/** Parse "1"/"true" style flags from a URL param. */
export const isOn = (raw: string | null): boolean => raw === "1" || raw === "true" || raw === "yes";

/** Set several search params in ONE navigation. (Calling several useParam setters in the
 *  same handler loses all but the last: each one starts from the params of the render.) */
export function useSetParams(): (updates: Record<string, string | null>, opts?: NavigateOptions) => void {
  const [, setSp] = useSearchParams();
  return useCallback((updates, opts) => {
    setSp((prev) => {
      const next = new URLSearchParams(prev);
      for (const [k, v] of Object.entries(updates)) {
        if (v === null || v === "") next.delete(k);
        else next.set(k, v);
      }
      return next;
    }, { replace: true, preventScrollReset: true, ...opts });
  }, [setSp]);
}
