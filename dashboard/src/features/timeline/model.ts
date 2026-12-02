// Timeline data: one point per KB paper at its publication month (venue-edition
// fallback when pub_date is missing), with deterministic jitter so papers from the
// same month and score do not stack, plus KB->KB citation links.
import type { KB } from "../../data/index.ts";
import type { Paper } from "../../types.ts";
import { hash01 } from "../graph/ui.tsx";

export type YMode = "score" | "citations";

export interface TPoint {
  id: string;
  paper: Paper;
  /** month start + jitter inside the month (UTC) */
  date: Date;
  /** "2026-11" */
  month: string;
  /** true when the month comes from the venue edition, not the paper */
  estimated: boolean;
  score: number;
  /** citations from other KB papers */
  inKb: number;
  /** primary variant key, or "" */
  lane: string;
  laneIndex: number;
  y: number;
}

export interface TLink { s: TPoint; t: TPoint }

export interface TimelineModel {
  points: TPoint[];
  links: TLink[];
  lanes: { key: string; index: number; count: number }[];
  maxInKb: number;
  estimatedCount: number;
}

function monthStart(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const m = /^(\d{4})-(\d{2})/.exec(iso);
  if (!m) return null;
  const y = Number(m[1]), mo = Number(m[2]);
  if (!(y > 1900 && mo >= 1 && mo <= 12)) return null;
  return new Date(Date.UTC(y, mo - 1, 1));
}

/** Month for every paper: its own pub_date, else the median month of its venue edition, else mid-year. */
function resolveMonths(papers: Paper[]): Map<string, { d: Date; estimated: boolean }> {
  const byVenue = new Map<string, number[]>();
  for (const p of papers) {
    const d = monthStart(p.pub_date);
    if (!d) continue;
    const arr = byVenue.get(p.venue_key);
    if (arr) arr.push(d.getTime()); else byVenue.set(p.venue_key, [d.getTime()]);
  }
  const out = new Map<string, { d: Date; estimated: boolean }>();
  for (const p of papers) {
    const own = monthStart(p.pub_date);
    if (own) { out.set(p.id, { d: own, estimated: false }); continue; }
    const v = byVenue.get(p.venue_key);
    if (v?.length) {
      const sorted = [...v].sort((a, b) => a - b);
      out.set(p.id, { d: new Date(sorted[Math.floor(sorted.length / 2)]), estimated: true });
    } else if (p.year > 1900) {
      out.set(p.id, { d: new Date(Date.UTC(p.year, 5, 1)), estimated: true });
    }
  }
  return out;
}

export function buildTimeline(kb: KB, minScore: number): TimelineModel {
  const papers = kb.papers.filter((p) => p.judgment.score >= minScore);
  const months = resolveMonths(kb.papers);
  const laneOrder = [...kb.variantIndex.entries()].sort((a, b) => a[1] - b[1]).map(([k]) => k);
  const laneCounts = new Map<string, number>();
  const base: Omit<TPoint, "laneIndex" | "y">[] = [];
  for (const p of papers) {
    const m = months.get(p.id);
    if (!m) continue;
    const jitterDays = hash01(p.id, 3) * 26;
    const date = new Date(m.d.getTime() + jitterDays * 86_400_000);
    const inKb = new Set([...p.cited_by, ...(kb.edgesTo.get(p.id) ?? []).map((e) => e.s)]).size;
    const lane = p.judgment.variants[0] ?? "";
    laneCounts.set(lane, (laneCounts.get(lane) ?? 0) + 1);
    base.push({ id: p.id, paper: p, date, month: m.d.toISOString().slice(0, 7), estimated: m.estimated, score: p.judgment.score, inKb, lane });
  }
  const lanes = [...laneOrder.filter((k) => laneCounts.has(k)), ...(laneCounts.has("") ? [""] : [])]
    .map((key, index) => ({ key, index, count: laneCounts.get(key) ?? 0 }));
  const laneIndex = new Map(lanes.map((l) => [l.key, l.index]));
  const points: TPoint[] = base.map((b) => ({ ...b, laneIndex: laneIndex.get(b.lane) ?? 0, y: 0 }));
  const byId = new Map(points.map((p) => [p.id, p]));
  const links: TLink[] = [];
  for (const s of points) {
    const targets = new Set([...s.paper.cites, ...(kb.edgesFrom.get(s.id) ?? []).map((e) => e.t)]);
    for (const tId of targets) {
      const t = byId.get(tId);
      if (t && t !== s) links.push({ s, t });
    }
  }
  return {
    points, links, lanes,
    maxInKb: Math.max(0, ...points.map((p) => p.inKb)),
    estimatedCount: points.filter((p) => p.estimated).length,
  };
}

/** Points with y set for the view, and links re-pointed at those copies. */
export function layoutTimeline(model: TimelineModel, mode: YMode, swim: boolean): { points: TPoint[]; links: TLink[] } {
  const byId = new Map<string, TPoint>();
  const points = model.points.map((p) => {
    const q = { ...p, y: yOf(p, mode, swim, model.maxInKb) };
    byId.set(q.id, q);
    return q;
  });
  const links = model.links.map((l) => ({ s: byId.get(l.s.id)!, t: byId.get(l.t.id)! }));
  return { points, links };
}

/** y position for a point in the chosen mode (swimlanes put each variant in its own band). */
export function yOf(p: TPoint, mode: YMode, swim: boolean, maxInKb: number): number {
  const j = hash01(p.id, 11) - 0.5; // [-0.5, 0.5)
  if (!swim) return mode === "score" ? p.score + j * 0.5 : p.inKb + j * 0.36;
  // inside a lane: offset in [-0.34, 0.34] by the measure, plus a little jitter
  const t = mode === "score" ? (p.score - 1) / 2 : maxInKb > 0 ? Math.sqrt(p.inKb / maxInKb) : 0.5;
  return p.laneIndex + (Math.max(0, Math.min(1, t)) - 0.5) * 0.56 + j * 0.14;
}
