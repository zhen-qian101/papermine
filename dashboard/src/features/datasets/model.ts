// Derived rows for the Datasets atlas. Pure functions over the KB; no React.
import { normName, type KB } from "../../data/index.ts";
import type { DatasetEntry, DatasetRole, Paper } from "../../types.ts";

/** Strongest role first: a paper that both curates and reuses a dataset counts as curating it. */
export const ROLE_ORDER: DatasetRole[] = ["new", "curated", "existing", "unknown"];

/** Bar colours per role. Three validated categorical slots + a neutral for "unknown"
 *  (unknown is missing information, so it is grey on purpose). */
export const ROLE_COLOR: Record<DatasetRole, string> = {
  new: "var(--cat-2)",
  curated: "var(--cat-3)",
  existing: "var(--cat-1)",
  unknown: "color-mix(in oklab, var(--ink-3) 55%, transparent)",
};

export const ROLE_SHORT: Record<DatasetRole, string> = { new: "new", curated: "curated", existing: "reused", unknown: "unknown" };

export interface DatasetRow {
  entry: DatasetEntry;
  name: string;
  /** distinct papers per strongest role (sums to total) */
  byRole: Record<DatasetRole, number>;
  /** distinct papers using it in any role */
  total: number;
  /** papers present in papers.json, each with its strongest role */
  papers: { paper: Paper; role: DatasetRole }[];
  /** number of papers using it, per variant key */
  variants: Map<string, number>;
  /** normalised text for search */
  haystack: string;
}

export function buildDatasetRows(kb: KB): DatasetRow[] {
  const rows: DatasetRow[] = [];
  for (const d of kb.datasets) {
    const roleOf = new Map<string, DatasetRole>();
    const lists: Record<DatasetRole, string[]> = { new: d.new_in, curated: d.curated_in, existing: d.existing_in, unknown: d.unknown_in };
    for (const role of ROLE_ORDER) for (const id of lists[role] ?? []) if (!roleOf.has(id)) roleOf.set(id, role);
    const byRole: Record<DatasetRole, number> = { new: 0, curated: 0, existing: 0, unknown: 0 };
    for (const role of roleOf.values()) byRole[role] += 1;
    const papers: DatasetRow["papers"] = [];
    const variants = new Map<string, number>();
    for (const [id, role] of roleOf) {
      const p = kb.paperById.get(id);
      if (!p) continue;
      papers.push({ paper: p, role });
      for (const v of new Set(p.judgment.variants)) variants.set(v, (variants.get(v) ?? 0) + 1);
    }
    papers.sort((a, b) => ROLE_ORDER.indexOf(a.role) - ROLE_ORDER.indexOf(b.role) || b.paper.judgment.score - a.paper.judgment.score
      || (b.paper.pub_date ?? "").localeCompare(a.paper.pub_date ?? "") || a.paper.id.localeCompare(b.paper.id));
    rows.push({
      entry: d, name: d.name, byRole, total: roleOf.size, papers, variants,
      haystack: [d.name, ...d.aliases, d.domain ?? "", d.modality ?? ""].map(normName).join(" "),
    });
  }
  return rows;
}

export type DatasetSortKey = "total" | "name" | "year" | "new" | "domain";

export function sortDatasetRows(rows: DatasetRow[], key: DatasetSortKey, dir: "asc" | "desc"): DatasetRow[] {
  const s = dir === "asc" ? 1 : -1;
  const byName = (a: DatasetRow, b: DatasetRow) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });
  // missing values always sort last, whatever the direction
  const nullsLast = <T,>(va: T | null, vb: T | null, f: (x: T, y: T) => number): number | null =>
    va === null && vb === null ? null : va === null ? 1 : vb === null ? -1 : s * f(va, vb);
  const cmp: Record<DatasetSortKey, (a: DatasetRow, b: DatasetRow) => number> = {
    total: (a, b) => s * (a.total - b.total) || byName(a, b),
    name: (a, b) => s * byName(a, b),
    year: (a, b) => nullsLast(a.entry.first_year, b.entry.first_year, (x, y) => x - y) || byName(a, b),
    new: (a, b) => s * (a.byRole.new - b.byRole.new) || b.total - a.total || byName(a, b),
    domain: (a, b) => nullsLast(a.entry.domain || null, b.entry.domain || null, (x, y) => x.localeCompare(y)) || b.total - a.total || byName(a, b),
  };
  return [...rows].sort(cmp[key]);
}

export interface DatasetFilters { q: string; domain: string; modality: string; role: string; core: boolean }

export function filterDatasetRows(rows: DatasetRow[], f: DatasetFilters): DatasetRow[] {
  const terms = f.q.split(/\s+/).map(normName).filter(Boolean);
  return rows.filter((r) => {
    if (f.core && !r.entry.core) return false;
    if (f.domain && (r.entry.domain ?? "") !== f.domain) return false;
    if (f.modality && (r.entry.modality ?? "") !== f.modality) return false;
    if (f.role && !(r.byRole[f.role as DatasetRole] > 0)) return false;
    return terms.every((t) => r.haystack.includes(t));
  });
}

/** Distinct non-empty values of a dataset field, sorted by how many datasets have them. */
export function distinctValues(rows: DatasetRow[], field: "domain" | "modality"): { value: string; count: number }[] {
  const m = new Map<string, number>();
  for (const r of rows) {
    const v = r.entry[field];
    if (v) m.set(v, (m.get(v) ?? 0) + 1);
  }
  return [...m].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));
}
