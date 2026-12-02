// glm pre-screen vs final judgment: pairs, confusion matrix and agreement stats.
// Sources: screening.json (every candidate, including score 0) and
// papers.json llm_judgment (rationales). Rows whose final judge IS the glm model
// are excluded from agreement (they would agree with themselves).
import type { KB } from "../../data/index.ts";
import { JUDGE_KIND } from "../../lib/labels.ts";

export interface JudgePair {
  id: string;
  title: string;
  venueKey: string;
  venue: string;
  year: number | null;
  glm: number;
  final: number;
  finalJudge: string;
  glmRationale: string | null;
  finalRationale: string | null;
  /** present in papers.json (final score >= 1), so it can open the drawer */
  inKb: boolean;
}

export interface AgreementStats {
  pairs: JudgePair[];
  /** matrix[glm][final] = count, scores 0..3 */
  matrix: number[][];
  n: number;
  exact: number;
  withinOne: number;
  glmHigher: number;
  glmLower: number;
  kappa: number | null;
  weightedKappa: number | null;
  /** candidates pre-screened by glm that have no final judgment yet */
  glmOnly: number;
  /** final judgments without a glm pre-screen */
  finalOnly: number;
  /** papers whose final judge is the glm model itself (not counted) */
  selfJudged: number;
  glmModel: string;
  judgeModel: string;
}

const clampScore = (s: number) => Math.max(0, Math.min(3, Math.round(s)));

export function buildAgreement(kb: KB): AgreementStats {
  const pairs = new Map<string, JudgePair>();
  let glmOnly = 0, finalOnly = 0, selfJudged = 0;
  const seen = new Set<string>();

  for (const r of kb.screening) {
    seen.add(r.id);
    const p = kb.paperById.get(r.id);
    if (r.llm_score === null && r.score === null) continue;
    if (r.llm_score !== null && r.score === null) { glmOnly++; continue; }
    if (r.llm_score === null) { finalOnly++; continue; }
    if (JUDGE_KIND(r.judge ?? p?.judgment.judge) === "glm") { selfJudged++; continue; }
    pairs.set(r.id, {
      id: r.id, title: p?.title ?? r.title, venueKey: r.venue_key, venue: p?.venue ?? kb.venueByKey.get(r.venue_key)?.label ?? r.venue_key,
      year: p?.year ?? r.year ?? null, glm: clampScore(r.llm_score), final: clampScore(r.score as number), finalJudge: r.judge ?? p?.judgment.judge ?? "final judge",
      glmRationale: p?.llm_judgment?.rationale || null, finalRationale: r.rationale || p?.judgment.rationale || null, inKb: Boolean(p),
    });
  }
  // papers whose glm pre-screen is only in papers.json
  for (const p of kb.papers) {
    if (seen.has(p.id)) continue;
    if (!p.llm_judgment) { finalOnly++; continue; }
    if (JUDGE_KIND(p.judgment.judge) === "glm") { selfJudged++; continue; }
    pairs.set(p.id, {
      id: p.id, title: p.title, venueKey: p.venue_key, venue: p.venue, year: p.year, glm: clampScore(p.llm_judgment.score), final: p.judgment.score,
      finalJudge: p.judgment.judge, glmRationale: p.llm_judgment.rationale || null, finalRationale: p.judgment.rationale || null, inKb: true,
    });
  }

  const list = [...pairs.values()];
  const matrix = [0, 1, 2, 3].map(() => [0, 0, 0, 0]);
  for (const x of list) matrix[x.glm][x.final]++;
  const n = list.length;
  const exact = list.filter((x) => x.glm === x.final).length;
  const withinOne = list.filter((x) => Math.abs(x.glm - x.final) <= 1).length;
  const glmHigher = list.filter((x) => x.glm > x.final).length;
  const glmLower = list.filter((x) => x.glm < x.final).length;

  let kappa: number | null = null, weightedKappa: number | null = null;
  if (n > 0) {
    const rows = matrix.map((r) => r.reduce((a, b) => a + b, 0));
    const cols = [0, 1, 2, 3].map((j) => matrix.reduce((a, r) => a + r[j], 0));
    const po = exact / n;
    const pe = rows.reduce((a, r, i) => a + (r / n) * (cols[i] / n), 0);
    kappa = pe < 1 ? (po - pe) / (1 - pe) : null;
    let ow = 0, ew = 0;
    for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) {
      const w = 1 - ((i - j) ** 2) / 9;
      ow += w * matrix[i][j];
      ew += w * (rows[i] * cols[j]) / n;
    }
    weightedKappa = n - ew > 0 ? (ow - ew) / (n - ew) : null;
  }

  const judgeModel = kb.meta.models.judge || list[0]?.finalJudge || "final judge";
  return { pairs: list, matrix, n, exact, withinOne, glmHigher, glmLower, kappa, weightedKappa, glmOnly, finalOnly, selfJudged, glmModel: kb.meta.models.screener || "glm", judgeModel };
}

/** Landis & Koch wording for a kappa value. */
export function kappaWords(k: number | null): string {
  if (k === null || Number.isNaN(k)) return "not enough data";
  if (k < 0) return "worse than chance";
  if (k < 0.2) return "slight";
  if (k < 0.4) return "fair";
  if (k < 0.6) return "moderate";
  if (k < 0.8) return "substantial";
  return "almost perfect";
}
