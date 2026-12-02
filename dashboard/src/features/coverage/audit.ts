// Screening audit over screening.json: filters, agreement between the glm pre-screen and
// the final score, sorting and CSV export. Pure functions.
import { normName } from "../../data/index.ts";
import { toCSV } from "../../lib/export.ts";
import { JUDGE_KIND } from "../../lib/labels.ts";
import type { ScreenRow } from "../../types.ts";

/** "any" | "none" (no score) | "0".."3" */
export type ScoreFilter = "any" | "none" | "0" | "1" | "2" | "3";
export const SCORE_FILTERS: ScoreFilter[] = ["any", "none", "3", "2", "1", "0"];
export const parseScoreFilter = (raw: string | null): ScoreFilter => (SCORE_FILTERS as string[]).includes(raw ?? "") ? (raw as ScoreFilter) : "any";

export interface AuditFilters { venue: string; prov: number; glm: ScoreFilter; final: ScoreFilter; dis: boolean; q: string }

/** "self": the final score IS the glm pre-screen (no curated judgment yet), so it cannot disagree. */
export type Agreement = "agree" | "higher" | "lower" | "no-glm" | "self" | "unjudged";

export function agreementOf(r: ScreenRow): Agreement {
  if (r.score === null) return "unjudged";
  if (r.llm_score === null) return "no-glm";
  if (JUDGE_KIND(r.judge) === "glm") return "self";
  return r.llm_score === r.score ? "agree" : r.llm_score > r.score ? "higher" : "lower";
}

const matchScore = (v: number | null, f: ScoreFilter) => f === "any" || (f === "none" ? v === null : v === Number(f));

export function filterAudit(rows: ScreenRow[], f: AuditFilters, venueLabel: (key: string) => string): ScreenRow[] {
  const terms = f.q.split(/\s+/).map(normName).filter(Boolean);
  return rows.filter((r) => {
    if (f.venue && r.venue_key !== f.venue) return false;
    if (r.provisional < f.prov) return false;
    if (!matchScore(r.llm_score, f.glm) || !matchScore(r.score, f.final)) return false;
    if (f.dis) { const a = agreementOf(r); if (a !== "higher" && a !== "lower") return false; }
    if (terms.length) {
      const hay = normName(`${r.title} ${r.rationale ?? ""} ${venueLabel(r.venue_key)} ${r.id}`);
      if (!terms.every((t) => hay.includes(t))) return false;
    }
    return true;
  });
}

export type AuditSortKey = "final" | "glm" | "prov" | "venue" | "title";
export const AUDIT_SORT_KEYS: AuditSortKey[] = ["final", "glm", "prov", "venue", "title"];

export function sortAudit(rows: ScreenRow[], key: AuditSortKey, dir: "asc" | "desc", venueLabel: (key: string) => string): ScreenRow[] {
  const s = dir === "asc" ? 1 : -1;
  // missing scores sort last in either direction
  const num = (a: number | null, b: number | null) => (a === null && b === null ? 0 : a === null ? 1 : b === null ? -1 : s * (a - b));
  const tie = (a: ScreenRow, b: ScreenRow) => num(a.score, b.score) || b.provisional - a.provisional || a.title.localeCompare(b.title);
  const cmp: Record<AuditSortKey, (a: ScreenRow, b: ScreenRow) => number> = {
    final: (a, b) => num(a.score, b.score) || (b.llm_score ?? -1) - (a.llm_score ?? -1) || b.provisional - a.provisional || a.title.localeCompare(b.title),
    glm: (a, b) => num(a.llm_score, b.llm_score) || tie(a, b),
    prov: (a, b) => s * (a.provisional - b.provisional) || tie(a, b),
    venue: (a, b) => s * venueLabel(a.venue_key).localeCompare(venueLabel(b.venue_key)) || tie(a, b),
    title: (a, b) => s * a.title.localeCompare(b.title, undefined, { sensitivity: "base" }),
  };
  return [...rows].sort(cmp[key]);
}

/** glm score x final score counts, including the "no score" buckets. */
export const MATRIX_KEYS = ["3", "2", "1", "0", "none"] as const;
export function agreementMatrix(rows: ScreenRow[]): Map<string, number> {
  const m = new Map<string, number>();
  for (const r of rows) {
    const k = `${r.llm_score ?? "none"}|${r.score ?? "none"}`;
    m.set(k, (m.get(k) ?? 0) + 1);
  }
  return m;
}

export function agreementStats(rows: ScreenRow[]) {
  // same population as the Relevance page's agreement panel: rows whose final judge is glm itself are left out
  let both = 0, agree = 0, higher = 0, lower = 0, within1 = 0, self = 0;
  for (const r of rows) {
    const a = agreementOf(r);
    if (a === "self") self += 1;
    if (a === "agree" || a === "higher" || a === "lower") {
      both += 1;
      if (a === "agree") agree += 1; else if (a === "higher") higher += 1; else lower += 1;
      if (Math.abs((r.llm_score as number) - (r.score as number)) <= 1) within1 += 1;
    }
  }
  return { both, agree, higher, lower, within1, self };
}

export function auditCSV(rows: ScreenRow[], venueLabel: (key: string) => string): string {
  return toCSV(rows, [
    { header: "id", value: (r) => r.id },
    { header: "title", value: (r) => r.title },
    { header: "venue", value: (r) => venueLabel(r.venue_key) },
    { header: "year", value: (r) => r.year },
    { header: "provisional", value: (r) => r.provisional },
    { header: "variant_hits", value: (r) => r.variant_hits.join("; ") },
    { header: "glm_score", value: (r) => r.llm_score },
    { header: "final_score", value: (r) => r.score },
    { header: "judge", value: (r) => r.judge },
    { header: "rationale", value: (r) => r.rationale },
  ]);
}
