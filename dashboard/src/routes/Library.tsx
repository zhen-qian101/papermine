// /library: every paper in the snapshot (final score 1-3) as a faceted,
// virtualised, sortable table. All filter and sort state is in the URL:
//   ?q= &score= &variant= &venue= &year= &tier= &dataset= &role= &family= &stage= &framework= &summary= &sort=col[:asc|desc]
// Row click (or Enter) opens the paper drawer via ?sel=<id>.
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { EmptyState, IconDownload, IconSearch, PageHeader, TableNote } from "../components/index.ts";
import { useData } from "../data/index.ts";
import { cx } from "../lib/cx.ts";
import { downloadBibtex, downloadCSV } from "../lib/export.ts";
import { fmtInt, plural } from "../lib/format.ts";
import { compareHref, usePaperSelection } from "../lib/urlState.ts";
import type { Paper } from "../types.ts";
import { ColumnPicker, useColumnVisibility } from "../features/library/ColumnPicker.tsx";
import { FacetRail } from "../features/library/FacetRail.tsx";
import { FilterChips } from "../features/library/FilterChips.tsx";
import { activeCount, filterPapers } from "../features/library/facets.ts";
import { LibraryTable, useLibraryTable } from "../features/library/LibraryTable.tsx";
import { useLibraryState } from "../features/library/state.ts";

const MAX_COMPARE = 6;

export default function Library() {
  const kb = useData();
  const st = useLibraryState(kb);
  const { selected: openId, open, hrefFor } = usePaperSelection();
  const result = useMemo(() => filterPapers(kb, st.q, st.filters), [kb, st.q, st.filters]);
  const [visibility, setColumn, resetColumns] = useColumnVisibility();
  const table = useLibraryTable(result.papers, st.sort, visibility);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [filtersOpen, setFiltersOpen] = useState(false);

  // search box: local draft, written to the URL after a short pause
  const [draft, setDraft] = useState(st.q);
  const [syncedQ, setSyncedQ] = useState(st.q);
  if (st.q !== syncedQ) {
    setSyncedQ(st.q);
    if (st.q !== draft) setDraft(st.q);
  }
  const { q, setQ } = st;
  useEffect(() => {
    if (draft === q) return;
    const t = window.setTimeout(() => setQ(draft), 200);
    return () => window.clearTimeout(t);
  }, [draft, q, setQ]);

  const nFilters = activeCount(st.filters);
  const shown = table.getRowModel().rows.map((r) => r.original);
  const shownIds = new Set(shown.map((p) => p.id));
  const selectedPapers: Paper[] = [
    ...shown.filter((p) => selected.has(p.id)),
    ...[...selected].filter((id) => !shownIds.has(id)).map((id) => kb.paperById.get(id)).filter((p): p is Paper => Boolean(p)),
  ];
  const hiddenSel = selectedPapers.filter((p) => !shownIds.has(p.id)).length;
  const exportSet = selectedPapers.length ? selectedPapers : shown;
  const exportWhat = selectedPapers.length ? plural(selectedPapers.length, "selected paper") : plural(shown.length, "shown paper");
  const canCompare = selectedPapers.length >= 2 && selectedPapers.length <= MAX_COMPARE;

  const toggleSelect = (id: string) => setSelected((cur) => {
    const next = new Set(cur);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const selectMany = (ids: string[], on: boolean) => setSelected((cur) => {
    const next = new Set(cur);
    for (const id of ids) { if (on) next.add(id); else next.delete(id); }
    return next;
  });

  const total = kb.papers.length;
  if (!total) {
    return (
      <div className="page">
        <PageHeader title="Library" />
        <EmptyState title="No relevant papers in this snapshot yet" action={<Link className="btn" to="/coverage">See screening coverage</Link>}>
          The library lists every paper with a final relevance score of 1 to 3. None have been judged relevant in the current export.
        </EmptyState>
      </div>
    );
  }

  return (
    <div className="page max-w-[1480px]">
      <PageHeader
        title="Library"
        lede={`${plural(total, "paper")} judged relevant to ${kb.meta.topic.label.toLowerCase()} (score 1 to 3). Filter on the left, sort by any column, and click a row to read its summary.`}
      />
      <div className="lg:grid lg:grid-cols-[232px_minmax(0,1fr)] lg:gap-6">
        <aside
          id="library-filters"
          className={cx(
            "mb-4 rounded-lg border border-line bg-surface px-3 pb-2 lg:mb-0 lg:block lg:self-start lg:rounded-none lg:border-0 lg:bg-transparent lg:px-0",
            "lg:sticky lg:top-[calc(var(--topbar-h)+12px)] lg:max-h-[calc(100dvh-var(--topbar-h)-24px)] lg:overflow-y-auto lg:pr-1",
            filtersOpen ? "block" : "hidden",
          )}
          aria-label="Library filters"
        >
          <FacetRail filters={st.filters} counts={result.counts} onToggle={st.toggle} onClearFacet={(k) => st.setFacet(k, [])} />
        </aside>

        <div className="min-w-0">
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn lg:hidden"
              aria-expanded={filtersOpen}
              aria-controls="library-filters"
              onClick={() => setFiltersOpen((o) => !o)}
            >
              Filters{nFilters ? <span className="tnum rounded bg-accent-soft px-1 text-2xs font-semibold text-accent">{nFilters}</span> : null}
            </button>
            <label className="relative flex min-w-[180px] flex-1 items-center sm:max-w-[420px]">
              <span className="sr-only">Search the library</span>
              <IconSearch className="pointer-events-none absolute left-2.5 text-ink-3" />
              <input
                type="search"
                data-page-search
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Escape" && draft) { e.preventDefault(); setDraft(""); } }}
                placeholder="Search titles, authors, datasets…"
                className="h-[30px] w-full rounded-md border border-line-2 bg-surface pl-8 pr-2 text-[0.8125rem] text-ink placeholder:text-ink-3"
                autoComplete="off"
                spellCheck={false}
              />
            </label>
            <p className="tnum text-xs text-ink-2" aria-live="polite">
              {result.papers.length === total ? `${fmtInt(total)} papers` : `${fmtInt(result.papers.length)} of ${fmtInt(total)} papers`}
            </p>
            <div className="ml-auto flex flex-wrap items-center gap-2">
              {selectedPapers.length ? (
                <span className="tnum text-xs text-ink-2">
                  {fmtInt(selectedPapers.length)} selected{hiddenSel ? ` (${fmtInt(hiddenSel)} hidden by filters)` : ""}
                  <button type="button" className="ml-1.5 text-accent hover:underline" onClick={() => setSelected(new Set())}>Clear</button>
                </span>
              ) : null}
              {canCompare ? (
                <Link className="btn btn-primary" to={compareHref(selectedPapers.map((p) => p.id))}>Compare {selectedPapers.length}</Link>
              ) : (
                <button type="button" className="btn" disabled title={`Select 2 to ${MAX_COMPARE} papers with the checkboxes to compare them`}>
                  Compare{selectedPapers.length > MAX_COMPARE ? ` (max ${MAX_COMPARE})` : ""}
                </button>
              )}
              <button type="button" className="btn" disabled={!exportSet.length} onClick={() => downloadBibtex(exportSet, "papermine-library")} title={`Download BibTeX for ${exportWhat}`}>
                <IconDownload size={14} /> BibTeX
              </button>
              <button type="button" className="btn" disabled={!exportSet.length} onClick={() => downloadCSV(exportSet, "papermine-library")} title={`Download CSV for ${exportWhat}`}>
                <IconDownload size={14} /> CSV
              </button>
              <ColumnPicker visibility={visibility} onChange={setColumn} onReset={resetColumns} />
            </div>
          </div>

          <div className="mb-3">
            <FilterChips q={st.q} filters={st.filters} onRemove={st.toggle} onClearQ={() => { setDraft(""); st.setQ(""); }} onClearAll={() => { setDraft(""); st.clearAll(); }} />
          </div>

          {result.papers.length ? (
            <>
              <LibraryTable
                table={table}
                sort={st.sort}
                onSort={st.setSort}
                selected={selected}
                onToggleSelect={toggleSelect}
                onSelectMany={selectMany}
                openId={openId}
                onOpen={open}
                hrefFor={hrefFor}
              />
              <TableNote>
                Exports and Compare use the checked rows; with nothing checked, exports cover the {fmtInt(shown.length)} shown papers in table order.
                Datasets marked <span className="font-medium text-accent">*</span> are introduced by the paper. “glm pre-screen” compares the glm-5.3-flash abstract screen with the final score.
              </TableNote>
            </>
          ) : (
            <EmptyState
              title="No papers match"
              action={
                <>
                  {nFilters ? <button type="button" className="btn" onClick={() => st.clearAll()}>Clear all filters</button> : null}
                  {st.q ? <button type="button" className="btn" onClick={() => { setDraft(""); st.setQ(""); }}>Clear the search</button> : null}
                </>
              }
            >
              {st.q && result.searchMatched === 0
                ? <>Nothing in the library mentions “{st.q.trim()}”. Try a shorter word, or press <span className="kbd">Ctrl</span> <span className="kbd">K</span> to search foundations and datasets too.</>
                : "Try removing a filter. The numbers next to each filter value show how many papers you would get by adding it."}
            </EmptyState>
          )}
        </div>
      </div>
    </div>
  );
}
