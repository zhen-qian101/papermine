// Derived data for /trends: relevant papers per venue edition split by a grouping
// (primary variant, score, or variant ring), and "rising" items between the two most
// recent years. Pure functions over the KB.
import { findDataset, normName, type KB } from "../../data/index.ts";
import type { Paper } from "../../types.ts";

export type ColorBy = "variant" | "score" | "ring";
export type Measure = "count" | "rate";
export const OTHER = "__other";
/** At most this many named variant groups; the rest fold into "Other". */
export const MAX_VARIANT_GROUPS = 7;

export interface Group { key: string; label: string; color: string; title?: string; variants?: string[]; score?: number }
export interface Segment { venue: string; venueKey: string; group: string; count: number; value: number; x1: number; x2: number; last: boolean }
export interface VenueRow { venueKey: string; label: string; short: string; year: number; papers: number | null; count: number; value: number; byGroup: Map<string, number> }
export interface StackData { years: { year: number; rows: VenueRow[]; segments: Segment[] }[]; groups: Group[]; max: number; total: number }

export interface Palette { categorical: readonly string[]; score: readonly string[]; sequential: readonly string[]; line2: string }

const primaryVariant = (p: Paper): string | null => p.judgment.variants[0] ?? null;

const RING_LABEL: Record<number, string> = { 1: "Ring 1 · core", 2: "Ring 2 · adjacent", 3: "Ring 3 · outer" };

/** Groups in stacking order, with fixed colors (color follows the entity, never its rank). */
export function buildGroups(kb: KB, papers: Paper[], by: ColorBy, pal: Palette): Group[] {
  if (by === "score") {
    return [3, 2, 1].filter((s) => papers.some((p) => p.judgment.score === s)).map((s) => ({
      key: String(s), label: s === 3 ? "3 · Core" : s === 2 ? "2 · Variant" : "1 · Tangential", color: pal.score[s], score: s,
    }));
  }
  if (by === "ring") {
    const steps: Record<number, string> = { 1: pal.sequential[6], 2: pal.sequential[4], 3: pal.sequential[2] };
    const present = new Set(papers.map((p) => ringOf(kb, p)));
    const out: Group[] = [1, 2, 3].filter((r) => present.has(r)).map((r) => ({
      key: String(r), label: RING_LABEL[r], color: steps[r],
      variants: kb.meta.topic.variants.filter((v) => v.ring === r).map((v) => v.key),
      title: kb.meta.topic.variants.filter((v) => v.ring === r).map((v) => v.label).join(", "),
    }));
    if (present.has(0)) out.push({ key: OTHER, label: "No variant", color: pal.line2 });
    return out;
  }
  const counts = new Map<string, number>();
  for (const p of papers) {
    const v = primaryVariant(p);
    if (v) counts.set(v, (counts.get(v) ?? 0) + 1);
  }
  const ranked = [...counts].sort((a, b) => b[1] - a[1] || (kb.variantIndex.get(a[0]) ?? 99) - (kb.variantIndex.get(b[0]) ?? 99));
  const keep = ranked.slice(0, ranked.length > MAX_VARIANT_GROUPS + 1 ? MAX_VARIANT_GROUPS : ranked.length).map(([k]) => k);
  // stack in the topic's own variant order so the same variant sits in the same place in every bar
  keep.sort((a, b) => (kb.variantIndex.get(a) ?? 99) - (kb.variantIndex.get(b) ?? 99));
  const groups: Group[] = keep.map((k) => ({
    key: k, label: kb.variantByKey.get(k)?.label ?? k, color: pal.categorical[(kb.variantIndex.get(k) ?? 14) % pal.categorical.length], variants: [k],
  }));
  const rest = ranked.map(([k]) => k).filter((k) => !keep.includes(k));
  if (rest.length || papers.some((p) => !primaryVariant(p))) {
    groups.push({ key: OTHER, label: rest.length ? `Other variants (${rest.length})` : "No variant", color: pal.line2, variants: rest,
      title: rest.map((k) => kb.variantByKey.get(k)?.label ?? k).join(", ") });
  }
  return groups;
}

function ringOf(kb: KB, p: Paper): number {
  const v = primaryVariant(p);
  return (v && kb.variantByKey.get(v)?.ring) || 0;
}

function groupOf(kb: KB, p: Paper, by: ColorBy, groups: Group[]): string {
  if (by === "score") return String(p.judgment.score);
  if (by === "ring") { const r = ringOf(kb, p); return r ? String(r) : OTHER; }
  const v = primaryVariant(p);
  return v && groups.some((g) => g.key === v) ? v : OTHER;
}

/** Relevant papers per venue edition, one small-multiple panel per year (newest first). */
export function stackByVenue(kb: KB, papers: Paper[], by: ColorBy, measure: Measure, groups: Group[]): StackData {
  const rowsByKey = new Map<string, VenueRow>();
  const ensure = (key: string, fallbackLabel: string, fallbackYear: number): VenueRow => {
    let r = rowsByKey.get(key);
    if (!r) {
      const v = kb.venueByKey.get(key);
      const label = v?.label ?? fallbackLabel;
      const year = v?.year ?? fallbackYear;
      r = { venueKey: key, label, short: label.replace(new RegExp(`\\s*${year}$`), "") || label, year, papers: v ? v.papers : null, count: 0, value: 0, byGroup: new Map() };
      rowsByKey.set(key, r);
    }
    return r;
  };
  // every ingested venue edition gets a row, even with nothing relevant (that is a finding too)
  for (const v of kb.meta.venues) ensure(v.key, v.label, v.year);
  for (const p of papers) {
    const r = ensure(p.venue_key, p.venue, p.year);
    const g = groupOf(kb, p, by, groups);
    r.byGroup.set(g, (r.byGroup.get(g) ?? 0) + 1);
    r.count += 1;
  }
  const scale = (r: VenueRow, n: number) => (measure === "rate" ? (r.papers ? (1000 * n) / r.papers : 0) : n);
  const rows = [...rowsByKey.values()].filter((r) => measure === "count" || (r.papers ?? 0) > 0);
  for (const r of rows) r.value = scale(r, r.count);
  const years = [...new Set(rows.map((r) => r.year))].sort((a, b) => b - a);
  let max = 0;
  const out = years.map((year) => {
    const yr = rows.filter((r) => r.year === year).sort((a, b) => b.value - a.value || b.count - a.count || a.label.localeCompare(b.label));
    // short labels are the y domain: keep them unique within a panel
    const seen = new Set<string>();
    for (const r of yr) {
      if (seen.has(r.short)) r.short = seen.has(r.label) ? `${r.label} (${r.venueKey})` : r.label;
      seen.add(r.short);
    }
    const segments: Segment[] = [];
    for (const r of yr) {
      let cum = 0;
      const present = groups.filter((g) => (r.byGroup.get(g.key) ?? 0) > 0);
      present.forEach((g, i) => {
        const count = r.byGroup.get(g.key) ?? 0;
        const value = scale(r, count);
        segments.push({ venue: r.short, venueKey: r.venueKey, group: g.key, count, value, x1: cum, x2: cum + value, last: i === present.length - 1 });
        cum += value;
      });
      max = Math.max(max, cum);
    }
    return { year, rows: yr, segments };
  });
  return { years: out, groups, max, total: papers.length };
}

// ---------------------------------------------------------------- rising / falling
export type RiseKind = "datasets" | "methods" | "frameworks" | "families" | "variants";

export interface RiseRow { key: string; name: string; c1: number; c2: number; s1: number; s2: number; delta: number; isNew: boolean }
export interface RiseData { y1: number; y2: number; n1: number; n2: number; rows: RiseRow[] }

/** Items per paper for a category; null = the paper carries no information for it (left out of the denominator). */
export function pickerFor(kb: KB, kind: RiseKind): (p: Paper) => string[] | null {
  switch (kind) {
    case "datasets": return (p) => p.datasets.map((d) => findDataset(kb, d.name)?.name ?? d.name);
    case "methods": return (p) => p.methods;
    case "frameworks": return (p) => p.frameworks;
    case "families": return (p) => (p.summary ? [p.summary.method_family || "other"] : null);
    case "variants": return (p) => p.judgment.variants;
  }
}

/** Share of each year's papers that use an item, and the change in percentage points. */
export function risingBetween(papers: Paper[], y1: number, y2: number, pick: (p: Paper) => string[] | null, minSupport = 2): RiseData {
  let n1 = 0, n2 = 0;
  const groups = new Map<string, { spellings: Map<string, number>; c1: number; c2: number }>();
  for (const p of papers) {
    if (p.year !== y1 && p.year !== y2) continue;
    const items = pick(p);
    if (items === null) continue;
    if (p.year === y1) n1 += 1; else n2 += 1;
    const seen = new Set<string>();
    for (const raw of items) {
      const name = raw.trim();
      const key = normName(name);
      if (!key || seen.has(key)) continue;
      seen.add(key);
      let g = groups.get(key);
      if (!g) { g = { spellings: new Map(), c1: 0, c2: 0 }; groups.set(key, g); }
      g.spellings.set(name, (g.spellings.get(name) ?? 0) + 1);
      if (p.year === y1) g.c1 += 1; else g.c2 += 1;
    }
  }
  const rows: RiseRow[] = [];
  for (const [key, g] of groups) {
    if (g.c1 + g.c2 < minSupport) continue;
    const s1 = n1 ? g.c1 / n1 : 0;
    const s2 = n2 ? g.c2 / n2 : 0;
    const name = [...g.spellings].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0][0];
    rows.push({ key, name, c1: g.c1, c2: g.c2, s1, s2, delta: s2 - s1, isNew: g.c1 === 0 && g.c2 > 0 });
  }
  rows.sort((a, b) => b.delta - a.delta || b.c2 - a.c2 || a.name.localeCompare(b.name));
  return { y1, y2, n1, n2, rows };
}
