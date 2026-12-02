// Table primitives: a scroll container (tables scroll inside it, never the page),
// sticky header cells, sortable header buttons with aria-sort, dense rows.
// Works with plain <table> markup and with TanStack Table/Virtual.
import { forwardRef, type HTMLAttributes, type ReactNode, type TdHTMLAttributes, type ThHTMLAttributes } from "react";
import { cx } from "../lib/cx.ts";

export interface TableScrollProps extends HTMLAttributes<HTMLDivElement> {
  /** CSS max-height of the scroll area, e.g. "70vh" or 480. Omit for natural height. */
  maxHeight?: string | number;
}

/** Bordered scroll container. Forward the ref to use it as a virtualizer scroll element. */
export const TableScroll = forwardRef<HTMLDivElement, TableScrollProps>(function TableScroll({ maxHeight, className, style, children, ...rest }, ref) {
  return (
    <div
      ref={ref}
      className={cx("relative overflow-auto rounded-lg border border-line bg-surface", className)}
      style={{ maxHeight, ...style }}
      tabIndex={0}
      {...rest}
    >
      {children}
    </div>
  );
});

export function Table({ className, children, ...rest }: HTMLAttributes<HTMLTableElement>) {
  return <table className={cx("w-full border-separate border-spacing-0 text-[0.8125rem]", className)} {...rest}>{children}</table>;
}

export function THead({ className, children, ...rest }: HTMLAttributes<HTMLTableSectionElement>) {
  return <thead className={className} {...rest}>{children}</thead>;
}

export type SortDir = "asc" | "desc" | null;

export interface ThProps extends ThHTMLAttributes<HTMLTableCellElement> {
  /** current sort direction for this column (null = unsorted) */
  sort?: SortDir;
  /** makes the header a button that cycles sorting */
  onSort?: () => void;
  align?: "left" | "right" | "center";
  /** keep the header row stuck to the top of TableScroll (default true) */
  sticky?: boolean;
}

export function Th({ sort = null, onSort, align = "left", sticky = true, className, children, ...rest }: ThProps) {
  const content = onSort ? (
    <button type="button" onClick={onSort} className={cx("inline-flex items-center gap-1 rounded hover:text-ink", align === "right" && "flex-row-reverse")}>
      <span>{children}</span>
      <SortGlyph dir={sort} />
    </button>
  ) : children;
  return (
    <th
      scope="col"
      aria-sort={sort === "asc" ? "ascending" : sort === "desc" ? "descending" : onSort ? "none" : undefined}
      className={cx(
        "z-10 whitespace-nowrap border-b border-line bg-subtle px-3 py-2 text-xs font-medium text-ink-2",
        sticky && "sticky top-0",
        align === "right" ? "text-right" : align === "center" ? "text-center" : "text-left",
        className,
      )}
      {...rest}
    >
      {content}
    </th>
  );
}

function SortGlyph({ dir }: { dir: SortDir }) {
  return (
    <svg width="8" height="10" viewBox="0 0 8 10" aria-hidden="true" className="shrink-0">
      <path d="M4 1 7 4H1z" fill={dir === "asc" ? "currentColor" : "var(--line-2)"} />
      <path d="M4 9 1 6h6z" fill={dir === "desc" ? "currentColor" : "var(--line-2)"} />
    </svg>
  );
}

export interface TrProps extends HTMLAttributes<HTMLTableRowElement> {
  selected?: boolean;
  /** hover/click affordance */
  interactive?: boolean;
}

export function Tr({ selected, interactive, className, children, ...rest }: TrProps) {
  return (
    <tr
      aria-selected={selected || undefined}
      className={cx(interactive && "cursor-pointer hover:bg-subtle", selected && "bg-accent-soft hover:bg-accent-soft", className)}
      {...rest}
    >
      {children}
    </tr>
  );
}

export interface TdProps extends TdHTMLAttributes<HTMLTableCellElement> {
  align?: "left" | "right" | "center";
  /** allow wrapping (default: true for text, set false for nowrap) */
  wrap?: boolean;
  muted?: boolean;
}

export function Td({ align = "left", wrap = true, muted, className, children, ...rest }: TdProps) {
  return (
    <td
      className={cx(
        "border-b border-line px-3 py-2 align-top",
        align === "right" ? "tnum text-right" : align === "center" ? "text-center" : "text-left",
        !wrap && "whitespace-nowrap",
        muted ? "text-ink-2" : "text-ink",
        className,
      )}
      {...rest}
    >
      {children}
    </td>
  );
}

/** Caption-like line under a table ("Showing 40 of 152"). */
export function TableNote({ children }: { children: ReactNode }) {
  return <p className="mt-2 text-xs text-ink-3">{children}</p>;
}

/** Cycle helper for sortable headers: null -> desc -> asc -> null (numbers usually want desc first). */
export function nextSort(cur: SortDir, firstDir: "asc" | "desc" = "desc"): SortDir {
  if (cur === null) return firstDir;
  if (cur === firstDir) return firstDir === "desc" ? "asc" : "desc";
  return null;
}
