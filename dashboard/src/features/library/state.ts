// Library state lives in the URL (?q=&score=&variant=...&sort=), so every view is
// shareable and the browser Back button undoes a filter change.
import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router";
import type { KB } from "../../data/index.ts";
import { splitList } from "../../lib/urlState.ts";
import { canonDataset, emptyFilters, FACET_KEYS, type FacetKey, type Filters } from "./facets.ts";

export interface SortState { id: string; desc: boolean }
export const DEFAULT_SORT: SortState = { id: "score", desc: true };

export function parseSort(raw: string | null): SortState {
  if (!raw) return DEFAULT_SORT;
  const [id, dir] = raw.split(":");
  if (!id) return DEFAULT_SORT;
  return { id, desc: dir !== "asc" };
}
export const formatSort = (s: SortState): string | null =>
  s.id === DEFAULT_SORT.id && s.desc === DEFAULT_SORT.desc ? null : `${s.id}:${s.desc ? "desc" : "asc"}`;

export function parseFilters(kb: KB, sp: URLSearchParams): Filters {
  const f = emptyFilters();
  for (const k of FACET_KEYS) {
    let vals = splitList(sp.get(k));
    if (k === "dataset") vals = vals.map((v) => canonDataset(kb, v));
    if (k === "score") vals = vals.filter((v) => /^[0-3]$/.test(v));
    f[k] = [...new Set(vals)];
  }
  return f;
}

export interface LibraryState {
  q: string;
  filters: Filters;
  sort: SortState;
  setQ: (q: string) => void;
  toggle: (key: FacetKey, value: string) => void;
  setFacet: (key: FacetKey, values: string[]) => void;
  clearAll: () => void;
  setSort: (s: SortState) => void;
}

export function useLibraryState(kb: KB): LibraryState {
  const [sp, setSp] = useSearchParams();
  // memo keys cover only the library params, so opening the drawer (?sel=) does not refilter
  const facetKey = FACET_KEYS.map((k) => sp.get(k) ?? "").join("\u0001");
  const filters = useMemo(() => parseFilters(kb, new URLSearchParams(FACET_KEYS.map((k, i) => [k, facetKey.split("\u0001")[i]]))), [kb, facetKey]);
  const q = sp.get("q") ?? "";
  const rawSort = sp.get("sort");
  const sort = useMemo(() => parseSort(rawSort), [rawSort]);

  const update = useCallback(
    (mutate: (next: URLSearchParams) => void, replace: boolean) =>
      setSp((prev) => {
        const next = new URLSearchParams(prev);
        mutate(next);
        return next;
      }, { replace, preventScrollReset: true }),
    [setSp],
  );

  const setQ = useCallback((value: string) => update((n) => (value.trim() ? n.set("q", value) : n.delete("q")), true), [update]);
  const setFacet = useCallback(
    (key: FacetKey, values: string[]) => update((n) => (values.length ? n.set(key, [...new Set(values)].join(",")) : n.delete(key)), false),
    [update],
  );
  const toggle = useCallback(
    (key: FacetKey, value: string) => {
      const cur = filters[key];
      setFacet(key, cur.includes(value) ? cur.filter((v) => v !== value) : [...cur, value]);
    },
    [filters, setFacet],
  );
  const clearAll = useCallback(() => update((n) => { for (const k of FACET_KEYS) n.delete(k); n.delete("q"); }, false), [update]);
  const setSort = useCallback((s: SortState) => update((n) => { const v = formatSort(s); if (v) n.set("sort", v); else n.delete("sort"); }, true), [update]);

  return { q, filters, sort, setQ, toggle, setFacet, clearAll, setSort };
}
