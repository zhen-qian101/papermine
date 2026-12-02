// Small controls and hooks shared by the E2 pages (Relevance, Citation map,
// Foundations, Timeline). Plain HTML controls styled with the app tokens; every
// control has a visible or screen-reader label. Filters sit in one row above
// the content they scope (dataviz rule).
import { useEffect, useId, useState, useSyncExternalStore, type ReactNode, type RefObject } from "react";
import { cx } from "../../lib/cx.ts";
import { IconSearch } from "../../components/index.ts";

/** One left-aligned row of controls above the content they scope. */
export function ControlBar({ children, className, label = "View options" }: { children: ReactNode; className?: string; label?: string }) {
  return (
    <div role="group" aria-label={label} className={cx("mb-4 flex flex-wrap items-end gap-x-4 gap-y-3", className)}>
      {children}
    </div>
  );
}

export interface SegmentedOption<T extends string> { value: T; label: ReactNode; title?: string }

/** Mutually exclusive choice as a compact button group (aria-pressed). */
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

export function SelectField({ label, value, options, onChange, className }: {
  label: string; value: string; options: SelectOption[]; onChange: (v: string) => void; className?: string;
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
      >
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </div>
  );
}

export function CheckField({ label, checked, onChange, hint, disabled }: { label: string; checked: boolean; onChange: (v: boolean) => void; hint?: string; disabled?: boolean }) {
  return (
    <label className={cx("inline-flex h-[30px] select-none items-center gap-2 text-[0.8125rem] text-ink", disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer")} title={hint}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} className="h-3.5 w-3.5 accent-[var(--accent)]" />
      {label}
    </label>
  );
}

export function SearchField({ label, value, onChange, placeholder, pageSearch = false, className }: {
  label: string; value: string; onChange: (v: string) => void; placeholder?: string; pageSearch?: boolean; className?: string;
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

export interface LegendItem { key: string; label: ReactNode; color: string; title?: string; count?: number; shape?: "rect" | "dot" | "line" | "square" | "ring" }

/** Legend: swatch shaped like the mark + text label (text always wears text tokens). */
export function Legend({ items, className, label = "Legend", onItemClick, activeKey }: {
  items: LegendItem[]; className?: string; label?: string;
  /** makes items toggle buttons (e.g. highlight one series) */
  onItemClick?: (key: string) => void; activeKey?: string | null;
}) {
  if (!items.length) return null;
  return (
    <ul aria-label={label} className={cx("flex flex-wrap gap-x-4 gap-y-1.5 text-xs text-ink-2", className)}>
      {items.map((it) => {
        const body = (
          <>
            <Swatch color={it.color} shape={it.shape ?? "rect"} />
            <span className="truncate">{it.label}</span>
            {it.count !== undefined ? <span className="tnum text-ink-3">{it.count}</span> : null}
          </>
        );
        const dim = activeKey && activeKey !== it.key;
        return (
          <li key={it.key} className="min-w-0" title={it.title}>
            {onItemClick ? (
              <button type="button" onClick={() => onItemClick(it.key)} aria-pressed={activeKey === it.key}
                className={cx("inline-flex max-w-[calc(100%+0.5rem)] items-center gap-1.5 rounded px-1 py-0.5 -mx-1 hover:bg-subtle hover:text-ink", dim && "opacity-45", activeKey === it.key && "text-ink")}>
                {body}
              </button>
            ) : <span className="inline-flex max-w-full items-center gap-1.5">{body}</span>}
          </li>
        );
      })}
    </ul>
  );
}

export function Swatch({ color, shape = "rect", size = 10 }: { color: string; shape?: LegendItem["shape"]; size?: number }) {
  if (shape === "line") return <span aria-hidden="true" className="inline-block h-[2px] w-3.5 shrink-0 rounded" style={{ background: color }} />;
  if (shape === "ring") return <span aria-hidden="true" className="inline-block shrink-0 rounded-full border-2" style={{ width: size, height: size, borderColor: color }} />;
  return (
    <span aria-hidden="true" className={cx("inline-block shrink-0", shape === "dot" ? "rounded-full" : shape === "square" ? "rounded-[1px]" : "rounded-[3px]")}
      style={{ width: size, height: size, background: color }} />
  );
}

/** "Show as table" disclosure: the accessible twin of a chart. */
export function TableTwin({ summary = "Show the data as a table", children, defaultOpen = false }: { summary?: string; children: ReactNode; defaultOpen?: boolean }) {
  return (
    <details className="group mt-3" open={defaultOpen || undefined}>
      <summary className="inline-flex cursor-pointer items-center gap-1 text-xs font-medium text-ink-2 hover:text-ink">
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" className="transition-transform group-open:rotate-90"><path d="m3.5 2 3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1.4" /></svg>
        {summary}
      </summary>
      <div className="mt-2">{children}</div>
    </details>
  );
}

// ---------------------------------------------------------------- hooks

/** matchMedia as a hook (SSR-safe; false until mounted in a browser without matchMedia). */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (cb) => {
      if (typeof window === "undefined" || !window.matchMedia) return () => {};
      const mql = window.matchMedia(query);
      mql.addEventListener("change", cb);
      return () => mql.removeEventListener("change", cb);
    },
    () => (typeof window !== "undefined" && window.matchMedia ? window.matchMedia(query).matches : false),
    () => false,
  );
}

/** Content-box width of an element, updated on resize (0 until measured). */
export function useElementWidth(ref: RefObject<HTMLElement | null>): number {
  const [w, setW] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    setW(Math.round(el.getBoundingClientRect().width));
    if (typeof ResizeObserver === "undefined") return;
    let frame = 0;
    const ro = new ResizeObserver((entries) => {
      const next = Math.round(entries[0]?.contentRect.width ?? 0);
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => setW((prev) => (Math.abs(prev - next) >= 1 ? next : prev)));
    });
    ro.observe(el);
    return () => { cancelAnimationFrame(frame); ro.disconnect(); };
  }, [ref]);
  return w;
}

/** Deterministic hash of a string into [0, 1) (FNV-1a), for stable jitter. */
export function hash01(s: string, salt = 0): number {
  let h = 0x811c9dc5 ^ salt;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return (h >>> 0) / 4294967296;
}
