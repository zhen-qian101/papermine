// Virtualised, sortable paper table (TanStack Table v8 + TanStack Virtual).
// Rows have a fixed height so the virtualiser never has to measure. Keyboard:
// with the table focused, j/k or arrows move, Enter opens the paper, x selects.
import { flexRender, getCoreRowModel, getSortedRowModel, useReactTable, type Table as TTable } from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { Link } from "react-router";
import { TableScroll, Th } from "../../components/index.ts";
import { useData } from "../../data/index.ts";
import { cx } from "../../lib/cx.ts";
import type { Paper } from "../../types.ts";
import { buildColumns, COL_BY_ID, COLS, titleSubline } from "./columns.tsx";
import { DEFAULT_SORT, type SortState } from "./state.ts";

const ROW_H = 52;
const HEAD_H = 34;

export function useLibraryTable(papers: Paper[], sort: SortState, visibility: Record<string, boolean>): TTable<Paper> {
  const kb = useData();
  const columns = useMemo(() => buildColumns(kb), [kb]);
  const valid = COL_BY_ID.get(sort.id)?.sortable ? sort : DEFAULT_SORT;
  const sorting = useMemo(() => [{ id: valid.id, desc: valid.desc }], [valid.id, valid.desc]);
  // The app does not use the React Compiler, so TanStack's mutable table instance is fine here.
  // oxlint-disable-next-line react/incompatible-library
  return useReactTable({
    data: papers,
    columns,
    state: { sorting, columnVisibility: visibility },
    getRowId: (p) => p.id,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    enableSortingRemoval: false,
    manualSorting: false,
  });
}

export interface LibraryTableProps {
  table: TTable<Paper>;
  sort: SortState;
  onSort: (s: SortState) => void;
  selected: ReadonlySet<string>;
  onToggleSelect: (id: string) => void;
  onSelectMany: (ids: string[], on: boolean) => void;
  /** paper open in the drawer */
  openId: string | null;
  onOpen: (id: string) => void;
  hrefFor: (id: string) => string;
}

const INTERACTIVE = "a,button,input,label,select,textarea,[role=link]";

/** Left offsets of the columns that stay visible while the table scrolls sideways (md and up). */
const STICKY: Record<string, string> = {
  select: "md:sticky md:left-0",
  score: "md:sticky md:left-[36px]",
  title: "md:sticky md:left-[100px] md:shadow-[inset_-1px_0_0_var(--line)]",
};

export function LibraryTable({ table, sort, onSort, selected, onToggleSelect, onSelectMany, openId, onOpen, hrefFor }: LibraryTableProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const rows = table.getRowModel().rows;
  const effective = COL_BY_ID.get(sort.id)?.sortable ? sort : DEFAULT_SORT;
  const [active, setActive] = useState(-1);
  // oxlint-disable-next-line react/incompatible-library -- no React Compiler in this app
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_H,
    overscan: 12,
    scrollPaddingStart: HEAD_H,
    useFlushSync: false,
  });
  // keep the keyboard cursor in range when the filtered set shrinks
  const activeIdx = active >= rows.length ? rows.length - 1 : active;

  // scroll back to the top when the result set changes
  const firstId = rows[0]?.id;
  useEffect(() => {
    scrollRef.current?.scrollTo({ top: 0 });
  }, [rows.length, firstId]);

  const items = virtualizer.getVirtualItems();
  const padTop = items.length ? items[0].start : 0;
  const padBottom = items.length ? virtualizer.getTotalSize() - items[items.length - 1].end : 0;
  const visibleCols = table.getVisibleLeafColumns();
  const width = visibleCols.reduce((w, c) => w + (COL_BY_ID.get(c.id)?.width ?? 120), 0);

  const ids = rows.map((r) => r.id);
  const nSel = ids.reduce((n, id) => n + (selected.has(id) ? 1 : 0), 0);
  const allOn = nSel > 0 && nSel === ids.length;

  const move = (to: number) => {
    const i = Math.max(0, Math.min(rows.length - 1, to));
    setActive(i);
    virtualizer.scrollToIndex(i, { align: "auto" });
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.target !== e.currentTarget || e.metaKey || e.ctrlKey || e.altKey || !rows.length) return;
    const k = e.key;
    if (k === "ArrowDown" || k === "j") { e.preventDefault(); move(activeIdx + 1); }
    else if (k === "ArrowUp" || k === "k") { e.preventDefault(); move(activeIdx - 1); }
    else if (k === "Home") { e.preventDefault(); move(0); }
    else if (k === "End") { e.preventDefault(); move(rows.length - 1); }
    else if ((k === "Enter" || k === "o") && activeIdx >= 0) { e.preventDefault(); onOpen(rows[activeIdx].id); }
    else if ((k === "x" || k === " ") && activeIdx >= 0) { e.preventDefault(); onToggleSelect(rows[activeIdx].id); }
  };
  const onRowClick = (e: MouseEvent<HTMLTableRowElement>, id: string, i: number) => {
    if ((e.target as HTMLElement).closest(INTERACTIVE)) return;
    setActive(i);
    onOpen(id);
  };

  const total = virtualizer.getTotalSize();
  return (
    <TableScroll
      ref={scrollRef}
      onKeyDown={onKeyDown}
      aria-label="Papers. Use j and k or the arrow keys to move, Enter to open, x to select."
      className="focus-visible:outline-offset-0"
      style={{ height: `min(${total + HEAD_H + 2}px, max(360px, calc(100dvh - 150px)))` }}
    >
      <table className="w-full table-fixed border-separate border-spacing-0 text-[0.8125rem]" style={{ minWidth: width }} aria-rowcount={rows.length + 1}>
        <colgroup>
          {visibleCols.map((c) => <col key={c.id} style={{ width: COL_BY_ID.get(c.id)?.width ?? 120 }} />)}
        </colgroup>
        <thead>
          <tr style={{ height: HEAD_H }}>
            {visibleCols.map((c) => {
              const meta = COL_BY_ID.get(c.id);
              if (c.id === "select") {
                return (
                  <Th key={c.id} className={cx("px-0! text-center md:z-20", STICKY.select)} aria-label="Select">
                    <input
                      type="checkbox"
                      className="h-3.5 w-3.5 accent-[var(--accent)] align-middle"
                      aria-label={allOn ? "Deselect all shown papers" : "Select all shown papers"}
                      checked={allOn}
                      ref={(el) => { if (el) el.indeterminate = nSel > 0 && !allOn; }}
                      onChange={() => onSelectMany(ids, !allOn)}
                      disabled={!ids.length}
                    />
                  </Th>
                );
              }
              const isSorted = effective.id === c.id;
              const dir = isSorted ? (effective.desc ? "desc" : "asc") : null;
              return (
                <Th
                  key={c.id}
                  className={STICKY[c.id] ? cx("md:z-20", STICKY[c.id]) : undefined}
                  align={meta?.align ?? "left"}
                  sort={meta?.sortable ? dir : undefined}
                  onSort={meta?.sortable ? () => onSort(isSorted ? { id: c.id, desc: dir !== "desc" } : { id: c.id, desc: meta.firstDesc }) : undefined}
                >
                  {meta?.label ?? c.id}
                </Th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {padTop > 0 ? <tr aria-hidden="true" style={{ height: padTop }}><td colSpan={visibleCols.length} /></tr> : null}
          {items.map((vi) => {
            const row = rows[vi.index];
            const p = row.original;
            const isOpen = openId === p.id;
            const isSel = selected.has(p.id);
            const isActive = vi.index === activeIdx;
            return (
              <tr
                key={row.id}
                aria-rowindex={vi.index + 2}
                data-selected={isSel || undefined}
                className={cx(
                  "cursor-pointer",
                  isOpen ? "bg-accent-soft" : isSel ? "bg-subtle" : "bg-surface hover:bg-subtle",
                )}
                style={{ height: ROW_H }}
                onClick={(e) => onRowClick(e, p.id, vi.index)}
              >
                {row.getVisibleCells().map((cell) => {
                  const id = cell.column.id;
                  const meta = COL_BY_ID.get(id);
                  const base = cx(
                    "overflow-hidden whitespace-nowrap border-b border-line px-3 align-middle",
                    meta?.align === "right" ? "tnum text-right" : meta?.align === "center" ? "text-center" : "text-left",
                    STICKY[id] && cx("bg-inherit md:z-[1]", STICKY[id]),
                  );
                  if (id === "select") {
                    return (
                      <td key={cell.id} className={cx(base, "px-0! text-center", isActive && "shadow-[inset_3px_0_0_var(--accent)]")}>
                        <input
                          type="checkbox"
                          className="h-3.5 w-3.5 accent-[var(--accent)] align-middle"
                          checked={isSel}
                          onChange={() => onToggleSelect(p.id)}
                          aria-label={`Select “${p.title}”`}
                        />
                      </td>
                    );
                  }
                  if (id === "title") {
                    return (
                      <td key={cell.id} className={base}>
                        <Link to={hrefFor(p.id)} preventScrollReset className="block truncate font-medium text-ink hover:text-accent" title={p.title}>
                          {p.title}
                        </Link>
                        <span className="block truncate text-xs text-ink-3">{titleSubline(p)}</span>
                      </td>
                    );
                  }
                  return <td key={cell.id} className={base}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</td>;
                })}
              </tr>
            );
          })}
          {padBottom > 0 ? <tr aria-hidden="true" style={{ height: padBottom }}><td colSpan={visibleCols.length} /></tr> : null}
        </tbody>
      </table>
    </TableScroll>
  );
}

export const PICKABLE_COLUMNS = COLS.filter((c) => c.hideable);
