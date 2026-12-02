// Derived data for /methods: method family x pipeline stage counts (from summaries)
// and usage leaderboards for frameworks/models and named methods. Pure functions.
import { normName } from "../../data/index.ts";
import { METHOD_FAMILIES, PIPELINE_STAGES } from "../../lib/labels.ts";
import type { Paper } from "../../types.ts";

export type Scope = "all" | "relevant" | "core";
export const SCOPE_SCORES: Record<Scope, number[]> = { all: [], relevant: [3, 2], core: [3] };
export const scopeMin = (s: Scope): number => (s === "core" ? 3 : s === "relevant" ? 2 : 1);
export const parseScope = (raw: string | null): Scope => (raw === "relevant" || raw === "core" ? raw : "all");

export const NO_STAGE = "__none";

export interface Matrix {
  families: { key: string; count: number }[];
  stages: { key: string; count: number }[];
  cells: Map<string, number>;   // `${family}|${stage}` -> papers
  summarized: number;
  unsummarized: number;
  inScope: number;
}

export function familyStageMatrix(papers: Paper[]): Matrix {
  const famCount = new Map<string, number>();
  const stageCount = new Map<string, number>();
  const cells = new Map<string, number>();
  let summarized = 0;
  for (const p of papers) {
    const s = p.summary;
    if (!s) continue;
    summarized += 1;
    const fam = s.method_family || "other";
    famCount.set(fam, (famCount.get(fam) ?? 0) + 1);
    const stages: string[] = [...new Set(s.pipeline_stages)];
    if (!stages.length) stages.push(NO_STAGE);
    for (const st of stages) {
      stageCount.set(st, (stageCount.get(st) ?? 0) + 1);
      const k = `${fam}|${st}`;
      cells.set(k, (cells.get(k) ?? 0) + 1);
    }
  }
  const order = (known: readonly string[], key: string) => { const i = known.indexOf(key); return i === -1 ? known.length + (key === NO_STAGE ? 1 : 0) : i; };
  const families = [...famCount].map(([key, count]) => ({ key, count }))
    .sort((a, b) => order(METHOD_FAMILIES, a.key) - order(METHOD_FAMILIES, b.key) || a.key.localeCompare(b.key));
  const stages = [...stageCount].map(([key, count]) => ({ key, count }))
    .sort((a, b) => order(PIPELINE_STAGES, a.key) - order(PIPELINE_STAGES, b.key) || a.key.localeCompare(b.key));
  return { families, stages, cells, summarized, unsummarized: papers.length - summarized, inScope: papers.length };
}

export interface UsageRow {
  name: string;          // most frequent spelling
  papers: Paper[];
  byYear: Map<number, number>;
  relevant: number;      // papers scored 2-3
  topFamily: string | null;
}

/** Group strings across papers (case/punctuation-insensitive) and count distinct papers. */
export function usageLeaderboard(papers: Paper[], pick: (p: Paper) => string[]): UsageRow[] {
  const groups = new Map<string, { spellings: Map<string, number>; papers: Paper[] }>();
  for (const p of papers) {
    const seen = new Set<string>();
    for (const raw of pick(p)) {
      const name = raw.trim();
      const key = normName(name);
      if (!key || seen.has(key)) continue;
      seen.add(key);
      let g = groups.get(key);
      if (!g) { g = { spellings: new Map(), papers: [] }; groups.set(key, g); }
      g.spellings.set(name, (g.spellings.get(name) ?? 0) + 1);
      g.papers.push(p);
    }
  }
  const rows: UsageRow[] = [];
  for (const g of groups.values()) {
    const name = [...g.spellings].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0][0];
    const byYear = new Map<number, number>();
    const fams = new Map<string, number>();
    let relevant = 0;
    for (const p of g.papers) {
      byYear.set(p.year, (byYear.get(p.year) ?? 0) + 1);
      if (p.judgment.score >= 2) relevant += 1;
      const f = p.summary?.method_family;
      if (f) fams.set(f, (fams.get(f) ?? 0) + 1);
    }
    const topFamily = [...fams].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0]?.[0] ?? null;
    rows.push({ name, papers: g.papers, byYear, relevant, topFamily });
  }
  return rows.sort((a, b) => b.papers.length - a.papers.length || b.relevant - a.relevant || a.name.localeCompare(b.name));
}
