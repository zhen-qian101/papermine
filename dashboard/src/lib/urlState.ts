// URL-addressable state over React Router search params, plus canonical hrefs.
//
// Shared parameter names (other segments link INTO these, so keep them stable):
//   any page   ?sel=<paper id>                 opens the paper drawer (PaperDrawerHost)
//   /library   ?q= &score=3,2 &variant=V0_core_scv,V4_... &venue=acl-2026 &year=2026
//              &tier=main &dataset=SciFact &role=new &family=agentic &stage=evidence_retrieval
//              &framework=GPT-4o &summary=yes|no &sort=<col>[:asc|desc]
//   /compare   ?ids=a,b,c
//   /foundations ?work=<works key>   /datasets ?ds=<dataset name>   /relevance ?variant=<key>
// List values are comma-separated; values containing commas are not supported.
import { useCallback, useMemo } from "react";
import { useLocation, useNavigate, useSearchParams, type NavigateOptions } from "react-router";

export type ParamValue = string | number | boolean | null | undefined | readonly (string | number)[];

/** Build "?a=1&b=x,y" (empty -> ""). null/undefined/""/[]/false are dropped. */
export function buildSearch(params: Record<string, ParamValue>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === false || v === "") continue;
    if (Array.isArray(v)) { if (v.length) sp.set(k, v.join(",")); continue; }
    sp.set(k, v === true ? "1" : String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export const splitList = (raw: string | null | undefined): string[] =>
  !raw ? [] : raw.split(",").map((s) => s.trim()).filter(Boolean);

/** One string param. Setting null/"" removes it. Other params are preserved. */
export function useParam(name: string): [string | null, (value: string | null, opts?: NavigateOptions) => void] {
  const [sp, setSp] = useSearchParams();
  const value = sp.get(name);
  const set = useCallback(
    (v: string | null, opts?: NavigateOptions) => {
      setSp((prev) => {
        const next = new URLSearchParams(prev);
        if (v === null || v === "") next.delete(name);
        else next.set(name, v);
        return next;
      }, { replace: true, preventScrollReset: true, ...opts });
    },
    [name, setSp],
  );
  return [value, set];
}

/** Comma-separated list param (facet selections). */
export function useListParam(name: string): [string[], (values: string[], opts?: NavigateOptions) => void] {
  const [raw, setRaw] = useParam(name);
  const values = useMemo(() => splitList(raw), [raw]);
  const set = useCallback((vals: string[], opts?: NavigateOptions) => setRaw(vals.length ? [...new Set(vals)].join(",") : null, opts), [setRaw]);
  return [values, set];
}

/** Numeric param with a fallback. */
export function useNumberParam(name: string, fallback: number): [number, (n: number | null, opts?: NavigateOptions) => void] {
  const [raw, setRaw] = useParam(name);
  const n = raw === null ? fallback : Number(raw);
  const set = useCallback((v: number | null, opts?: NavigateOptions) => setRaw(v === null ? null : String(v), opts), [setRaw]);
  return [Number.isFinite(n) ? n : fallback, set];
}

/** Toggle a value inside a list param. */
export function toggleIn(list: readonly string[], value: string): string[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

// ---------------------------------------------------------------- paper selection (drawer)
export const SEL_PARAM = "sel";

/** Open/close the paper drawer on the current page (keeps the other params). */
export function usePaperSelection(): { selected: string | null; open: (id: string) => void; close: () => void; hrefFor: (id: string) => string } {
  const [sp] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const selected = sp.get(SEL_PARAM);
  const hrefFor = useCallback((id: string) => {
    const next = new URLSearchParams(location.search);
    next.set(SEL_PARAM, id);
    return `${location.pathname}?${next.toString()}`;
  }, [location.pathname, location.search]);
  const open = useCallback((id: string) => navigate(hrefFor(id), { preventScrollReset: true }), [navigate, hrefFor]);
  const close = useCallback(() => {
    const next = new URLSearchParams(location.search);
    next.delete(SEL_PARAM);
    const s = next.toString();
    navigate(`${location.pathname}${s ? `?${s}` : ""}`, { replace: true, preventScrollReset: true });
  }, [navigate, location.pathname, location.search]);
  return { selected, open, close, hrefFor };
}

// ---------------------------------------------------------------- canonical hrefs
export interface LibraryFilters {
  q?: string;
  score?: readonly (number | string)[];
  variant?: readonly string[];
  venue?: readonly string[];
  year?: readonly (number | string)[];
  tier?: readonly string[];
  dataset?: readonly string[];
  role?: readonly string[];
  family?: readonly string[];
  stage?: readonly string[];
  framework?: readonly string[];
  summary?: "yes" | "no";
  sort?: string;
}
export const LIBRARY_PARAMS = ["q", "score", "variant", "venue", "year", "tier", "dataset", "role", "family", "stage", "framework", "summary", "sort"] as const;

export const libraryHref = (f: LibraryFilters = {}): string => `/library${buildSearch({ ...f })}`;
export const paperHref = (id: string): string => `/paper/${encodeURIComponent(id)}`;
export const compareHref = (ids: readonly string[]): string => `/compare${buildSearch({ ids })}`;
export const workHref = (key: string): string => `/foundations${buildSearch({ work: key })}`;
export const datasetHref = (name: string): string => `/datasets${buildSearch({ ds: name })}`;
export const variantHref = (key: string): string => `/relevance${buildSearch({ variant: key })}`;
