// Faceted filtering for the Library (pure functions, no React).
//
// Semantics: OR within a facet, AND across facets. Facet counts are computed with
// every OTHER active filter applied but ignoring the facet's own selection, so a
// count says how many papers you would see by adding that value (no dead ends).
// `dataset` and `role` are coupled: with both set, a paper needs ONE dataset use
// that matches both (e.g. dataset=SciFact&role=new = papers that introduced SciFact).
import { findDataset, type KB } from "../../data/index.ts";
import { scoreLabel, label, METHOD_FAMILY_LABEL, PIPELINE_STAGE_LABEL, ROLE_LABEL, TIER_LABEL, variantCode } from "../../lib/labels.ts";
import type { DatasetRole, Paper } from "../../types.ts";

export const FACET_KEYS = ["score", "variant", "venue", "year", "tier", "dataset", "role", "family", "stage", "framework", "summary"] as const;
export type FacetKey = (typeof FACET_KEYS)[number];
export type Filters = Record<FacetKey, string[]>;

export const emptyFilters = (): Filters =>
  Object.fromEntries(FACET_KEYS.map((k) => [k, [] as string[]])) as unknown as Filters;

export const activeCount = (f: Filters): number => FACET_KEYS.reduce((n, k) => n + f[k].length, 0);

// ---------------------------------------------------------------- per-paper index
interface DatasetUseC { name: string; role: DatasetRole }
export interface PaperRec {
  paper: Paper;
  /** facet values except dataset/role (which come from `uses`) */
  vals: Record<Exclude<FacetKey, "dataset" | "role">, string[]>;
  uses: DatasetUseC[];
  /** normalised search haystack */
  hay: string;
}

/** Lower-case, strip diacritics, collapse whitespace. */
export const fold = (s: string): string =>
  s.normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/\s+/g, " ");

const str = (v: unknown): string => (typeof v === "string" ? v : "");
const uniq = <T,>(xs: T[]): T[] => [...new Set(xs)];

const canonCache = new WeakMap<KB, Map<string, string>>();
/** Canonical dataset name (datasets.json entry name), resolving aliases; unknown names pass through. */
export function canonDataset(kb: KB, name: string): string {
  let m = canonCache.get(kb);
  if (!m) { m = new Map(); canonCache.set(kb, m); }
  const hit = m.get(name);
  if (hit !== undefined) return hit;
  const c = findDataset(kb, name)?.name ?? name;
  m.set(name, c);
  return c;
}

const recCache = new WeakMap<KB, PaperRec[]>();

export function paperRecs(kb: KB): PaperRec[] {
  const cached = recCache.get(kb);
  if (cached) return cached;
  const recs = kb.papers.map((p): PaperRec => {
    const s = p.summary;
    const family = s && str(s.method_family) ? [s.method_family as string] : [];
    const stages: string[] = s ? uniq((s.pipeline_stages as unknown[]).filter((x): x is string => typeof x === "string")) : [];
    const uses = uniq(p.datasets.map((d) => `${canonDataset(kb, d.name)}\u0000${d.role}`)).map((k) => {
      const [name, role] = k.split("\u0000");
      return { name, role: role as DatasetRole };
    });
    const variantText = p.judgment.variants.map((v) => `${variantCode(v)} ${kb.variantByKey.get(v)?.label ?? v}`);
    const hay = fold([
      p.title, p.id, p.authors.join(" "), p.venue, String(p.year || ""), p.track ?? "",
      s ? [str(s.tldr), str(s.problem), str(s.contribution), str(s.methodology)].join(" ") : "",
      p.abstract ?? "", p.datasets.map((d) => d.name).join(" "), p.methods.join(" "), p.frameworks.join(" "),
      variantText.join(" "), family.map((f) => label(METHOD_FAMILY_LABEL, f)).join(" "),
      p.doi ?? "", p.arxiv ?? "",
    ].join(" \u0001 "));
    return {
      paper: p,
      vals: {
        score: [String(p.judgment.score)],
        variant: uniq(p.judgment.variants),
        venue: [p.venue_key],
        year: p.year ? [String(p.year)] : [],
        tier: [p.tier],
        family,
        stage: stages,
        framework: uniq(p.frameworks),
        summary: [s ? "yes" : "no"],
      },
      uses,
      hay,
    };
  });
  recCache.set(kb, recs);
  return recs;
}

// ---------------------------------------------------------------- matching
/** Every whitespace-separated token must occur in the haystack (substring, case/diacritic-insensitive). */
export function tokens(q: string): string[] {
  return fold(q).trim().split(" ").filter(Boolean);
}
export const matchesQuery = (rec: PaperRec, toks: string[]): boolean => toks.every((t) => rec.hay.includes(t));

function valuesOf(rec: PaperRec, key: FacetKey, f: Filters): string[] {
  if (key === "dataset") return uniq(rec.uses.filter((u) => !f.role.length || f.role.includes(u.role)).map((u) => u.name));
  if (key === "role") return uniq(rec.uses.filter((u) => !f.dataset.length || f.dataset.includes(u.name)).map((u) => u.role));
  return rec.vals[key];
}

/** Does the paper pass every filter (optionally ignoring one facet)? */
export function passes(rec: PaperRec, f: Filters, skip?: FacetKey): boolean {
  for (const k of FACET_KEYS) {
    if (k === skip || k === "dataset" || k === "role") continue;
    const sel = f[k];
    if (sel.length && !rec.vals[k].some((v) => sel.includes(v))) return false;
  }
  const D = skip === "dataset" ? [] : f.dataset;
  const R = skip === "role" ? [] : f.role;
  if (D.length || R.length) {
    return rec.uses.some((u) => (!D.length || D.includes(u.name)) && (!R.length || R.includes(u.role)));
  }
  return true;
}

export interface FilterResult {
  papers: Paper[];
  counts: Record<FacetKey, Map<string, number>>;
  /** papers matching the search box alone (before facets) */
  searchMatched: number;
}

export function filterPapers(kb: KB, q: string, f: Filters): FilterResult {
  const toks = tokens(q);
  const base = toks.length ? paperRecs(kb).filter((r) => matchesQuery(r, toks)) : paperRecs(kb);
  const papers = base.filter((r) => passes(r, f)).map((r) => r.paper);
  const counts = {} as Record<FacetKey, Map<string, number>>;
  for (const k of FACET_KEYS) {
    const m = new Map<string, number>();
    for (const r of base) {
      if (!passes(r, f, k)) continue;
      for (const v of valuesOf(r, k, f)) m.set(v, (m.get(v) ?? 0) + 1);
    }
    counts[k] = m;
  }
  return { papers, counts, searchMatched: base.length };
}

// ---------------------------------------------------------------- facet presentation
export interface FacetDef {
  key: FacetKey;
  label: string;
  /** natural value order; values not listed follow, by count */
  order?: (kb: KB) => string[];
  /** how many values to show before "Show all" */
  initial: number;
  valueLabel: (kb: KB, v: string) => string;
  /** CSS color for a small swatch */
  swatch?: (kb: KB, v: string) => string | undefined;
  /** shown under the facet title */
  hint?: string;
}

export const FACETS: FacetDef[] = [
  { key: "score", label: "Relevance", initial: 4, order: () => ["3", "2", "1", "0"], valueLabel: (_kb, v) => `${v} · ${scoreLabel(Number(v))}`, swatch: (_kb, v) => `var(--score-${v})` },
  {
    key: "variant", label: "Topic variant", initial: 8,
    order: (kb) => [...kb.variantIndex.entries()].sort((a, b) => a[1] - b[1]).map(([k]) => k),
    valueLabel: (kb, v) => `${variantCode(v)} ${kb.variantByKey.get(v)?.label ?? v}`,
  },
  { key: "venue", label: "Venue", initial: 8, valueLabel: (kb, v) => kb.venueByKey.get(v)?.label ?? kb.papersByVenue.get(v)?.[0]?.venue ?? v },
  { key: "year", label: "Year", initial: 6, order: (kb) => [...kb.years].reverse().map(String), valueLabel: (_kb, v) => v },
  { key: "tier", label: "Track type", initial: 7, order: () => Object.keys(TIER_LABEL), valueLabel: (_kb, v) => label(TIER_LABEL, v) },
  { key: "dataset", label: "Dataset", initial: 8, valueLabel: (_kb, v) => v },
  { key: "role", label: "Dataset role", initial: 4, order: () => ["new", "existing", "curated", "unknown"], valueLabel: (_kb, v) => label(ROLE_LABEL, v), hint: "Combined with Dataset when both are set" },
  { key: "family", label: "Method family", initial: 6, valueLabel: (_kb, v) => label(METHOD_FAMILY_LABEL, v) },
  { key: "stage", label: "Pipeline stage", initial: 6, valueLabel: (_kb, v) => label(PIPELINE_STAGE_LABEL, v) },
  { key: "framework", label: "Framework / model", initial: 6, valueLabel: (_kb, v) => v },
  { key: "summary", label: "Summary", initial: 2, order: () => ["yes", "no"], valueLabel: (_kb, v) => (v === "yes" ? "Has AI summary" : v === "no" ? "No summary yet" : v) },
];
export const FACET_BY_KEY = new Map(FACETS.map((f) => [f.key, f]));

/** Values to list for a facet: natural order (or count desc), keeping selected values even at zero. */
export function facetValues(kb: KB, def: FacetDef, counts: Map<string, number>, selected: string[]): { value: string; count: number }[] {
  const present = new Set<string>([...counts.keys(), ...selected]);
  let ordered: string[];
  if (def.order) {
    const nat = def.order(kb);
    const natSet = new Set(nat);
    const rest = [...present].filter((v) => !natSet.has(v)).sort((a, b) => (counts.get(b) ?? 0) - (counts.get(a) ?? 0) || a.localeCompare(b));
    ordered = [...nat.filter((v) => present.has(v)), ...rest];
  } else {
    ordered = [...present].sort((a, b) => (counts.get(b) ?? 0) - (counts.get(a) ?? 0) || def.valueLabel(kb, a).localeCompare(def.valueLabel(kb, b)));
  }
  return ordered.map((value) => ({ value, count: counts.get(value) ?? 0 }));
}
