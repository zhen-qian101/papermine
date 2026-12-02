// Relations of one paper inside the KB: similar papers (weighted Jaccard over
// shared variants, datasets, foundations and method family), the 1-hop citation
// neighbourhood for the mini graph, and resolved key references.
import type { KB } from "../../data/index.ts";
import { firstAuthorShort, truncate } from "../../lib/format.ts";
import type { Paper, Work } from "../../types.ts";
import { canonDataset } from "../library/facets.ts";

/** Safe text from an untrusted JSON field. */
export const txt = (v: unknown): string => (typeof v === "string" ? v.trim() : "");

// ---------------------------------------------------------------- similar papers
const WEIGHT = { v: 1, d: 2, r: 1.5, f: 0.5 } as const;
const featCache = new WeakMap<KB, Map<string, Map<string, number>>>();

function features(kb: KB, p: Paper): Map<string, number> {
  let byId = featCache.get(kb);
  if (!byId) { byId = new Map(); featCache.set(kb, byId); }
  const hit = byId.get(p.id);
  if (hit) return hit;
  const m = new Map<string, number>();
  for (const v of p.judgment.variants) m.set(`v:${v}`, WEIGHT.v);
  for (const d of p.datasets) m.set(`d:${canonDataset(kb, d.name)}`, WEIGHT.d);
  for (const r of p.core_refs) m.set(`r:${r}`, WEIGHT.r);
  const fam = txt(p.summary?.method_family);
  if (fam && fam !== "other") m.set(`f:${fam}`, WEIGHT.f);
  byId.set(p.id, m);
  return m;
}

export interface SimilarHit {
  paper: Paper;
  /** weighted Jaccard, 0-1 */
  score: number;
  shared: { variants: string[]; datasets: string[]; refs: string[]; family: boolean };
}

export function similarPapers(kb: KB, p: Paper, k = 6): SimilarHit[] {
  const a = features(kb, p);
  if (!a.size) return [];
  let sumA = 0;
  for (const w of a.values()) sumA += w;
  const hits: SimilarHit[] = [];
  for (const q of kb.papers) {
    if (q.id === p.id) continue;
    const b = features(kb, q);
    let inter = 0, sumB = 0;
    const shared: SimilarHit["shared"] = { variants: [], datasets: [], refs: [], family: false };
    for (const [key, w] of b) {
      sumB += w;
      if (!a.has(key)) continue;
      inter += w;
      const val = key.slice(2);
      if (key[0] === "v") shared.variants.push(val);
      else if (key[0] === "d") shared.datasets.push(val);
      else if (key[0] === "r") shared.refs.push(val);
      else shared.family = true;
    }
    // a shared variant alone is too weak a signal (many papers share the core variant)
    if (!shared.datasets.length && !shared.refs.length && shared.variants.length < 2) continue;
    const union = sumA + sumB - inter;
    if (union > 0 && inter > 0) hits.push({ paper: q, score: inter / union, shared });
  }
  hits.sort((x, y) => y.score - x.score || y.paper.judgment.score - x.paper.judgment.score || x.paper.id.localeCompare(y.paper.id));
  return hits.slice(0, k);
}

// ---------------------------------------------------------------- 1-hop neighbourhood
export interface Neighbor {
  id: string;
  kind: "paper" | "work";
  /** out = this paper cites it; in = it cites this paper */
  dir: "out" | "in" | "both";
  key: boolean;
  label: string;
  title: string;
  score: number | null;
  year: number | null;
  /** works only: how many KB papers cite it */
  inDegree: number | null;
}

/** A works key that is really a KB paper resolves to the paper id. */
export function resolveTarget(kb: KB, target: string): { kind: "paper"; id: string } | { kind: "work"; key: string; work: Work } | null {
  if (kb.paperById.has(target)) return { kind: "paper", id: target };
  const w = kb.workByKey.get(target);
  if (!w) return null;
  if (w.in_kb && kb.paperById.has(w.in_kb)) return { kind: "paper", id: w.in_kb };
  return { kind: "work", key: w.key, work: w };
}

export function neighborhood(kb: KB, p: Paper, cap = 24): { nodes: Neighbor[]; hidden: number } {
  const keyTargets = new Set<string>();
  for (const e of kb.edgesFrom.get(p.id) ?? []) if (e.key) keyTargets.add(e.t);
  const papers = new Map<string, { dir: Neighbor["dir"]; key: boolean }>();
  const works = new Map<string, Work>();
  const addPaper = (id: string, dir: "out" | "in", key = false) => {
    if (id === p.id || !kb.paperById.has(id)) return;
    const cur = papers.get(id);
    if (!cur) papers.set(id, { dir, key });
    else papers.set(id, { dir: cur.dir === dir ? dir : "both", key: cur.key || key });
  };
  const outTargets = [...p.cites, ...p.core_refs, ...(kb.edgesFrom.get(p.id) ?? []).map((e) => e.t)];
  for (const t of outTargets) {
    const r = resolveTarget(kb, t);
    if (!r) continue;
    if (r.kind === "paper") addPaper(r.id, "out", keyTargets.has(t));
    else works.set(r.key, r.work);
  }
  const selfWork = kb.workByPaperId.get(p.id)?.key;
  const inSources = [...p.cited_by, ...(kb.edgesTo.get(p.id) ?? []).map((e) => e.s), ...(selfWork ? (kb.edgesTo.get(selfWork) ?? []).map((e) => e.s) : [])];
  for (const s of inSources) {
    const keyEdge = (kb.edgesFrom.get(s) ?? []).some((e) => e.key && (e.t === p.id || e.t === selfWork));
    addPaper(s, "in", keyEdge);
  }

  const dirRank = { both: 0, out: 1, in: 2 } as const;
  const paperNodes: Neighbor[] = [...papers.entries()]
    .map(([id, v]) => {
      const q = kb.paperById.get(id) as Paper;
      return {
        id, kind: "paper" as const, dir: v.dir, key: v.key,
        label: `${firstAuthorShort(q.authors).replace(/ et al\.$/, "")} ${q.year || ""}`.trim(),
        title: q.title, score: q.judgment.score, year: q.year || null, inDegree: null,
      };
    })
    .sort((x, y) => dirRank[x.dir] - dirRank[y.dir] || (y.score ?? 0) - (x.score ?? 0) || x.id.localeCompare(y.id));
  const workNodes: Neighbor[] = [...works.values()]
    .map((w) => ({
      id: w.key, kind: "work" as const, dir: "out" as const, key: keyTargets.has(w.key),
      label: truncate(w.title.replace(/[:?].*$/, ""), 18), title: w.title, score: null, year: w.year, inDegree: w.kb_in_degree,
    }))
    .sort((x, y) => Number(y.key) - Number(x.key) || (y.inDegree ?? 0) - (x.inDegree ?? 0) || x.id.localeCompare(y.id));
  const all = [...paperNodes, ...workNodes];
  const nodes = [...paperNodes.slice(0, cap), ...workNodes.slice(0, Math.max(0, cap - Math.min(cap, paperNodes.length)))];
  return { nodes, hidden: all.length - nodes.length };
}

// ---------------------------------------------------------------- key references
export interface RefRow {
  title: string;
  year: number | null;
  why: string;
  intent: string | null;
  stance: string | null;
  target: { kind: "paper"; id: string } | { kind: "work"; key: string } | null;
}

/** Key references from the AI summary; without a summary, the citations flagged as key. */
export function keyReferences(kb: KB, p: Paper): { rows: RefRow[]; fromSummary: boolean } {
  const refs = p.summary?.key_references ?? [];
  if (refs.length) {
    return {
      fromSummary: true,
      rows: refs.map((r) => {
        let target: RefRow["target"] = null;
        const pid = txt(r.paper_id);
        const wk = txt(r.work_key);
        if (pid && kb.paperById.has(pid)) target = { kind: "paper", id: pid };
        else if (wk) {
          const t = resolveTarget(kb, wk);
          if (t) target = t.kind === "paper" ? t : { kind: "work", key: t.key };
        }
        return { title: txt(r.title), year: typeof r.year === "number" ? r.year : null, why: txt(r.why), intent: txt(r.intent) || null, stance: txt(r.stance) || null, target };
      }),
    };
  }
  const rows: RefRow[] = [];
  for (const e of kb.edgesFrom.get(p.id) ?? []) {
    if (!e.key) continue;
    const t = resolveTarget(kb, e.t);
    if (!t) continue;
    const title = t.kind === "paper" ? (kb.paperById.get(t.id) as Paper).title : t.work.title;
    const year = t.kind === "paper" ? (kb.paperById.get(t.id) as Paper).year || null : t.work.year;
    rows.push({ title, year, why: "", intent: e.intent, stance: e.stance, target: t.kind === "paper" ? t : { kind: "work", key: t.key } });
  }
  return { rows, fromSummary: false };
}

/** Foundations (works.json) this paper cites, most-cited-in-KB first, with edge intent/stance. */
export function foundationsCited(kb: KB, p: Paper): { work: Work; intent: string | null; stance: string | null; key: boolean }[] {
  const edgeByT = new Map((kb.edgesFrom.get(p.id) ?? []).map((e) => [e.t, e]));
  const out: { work: Work; intent: string | null; stance: string | null; key: boolean }[] = [];
  for (const k of new Set(p.core_refs)) {
    const w = kb.workByKey.get(k);
    if (!w) continue;
    const e = edgeByT.get(k) ?? (w.in_kb ? edgeByT.get(w.in_kb) : undefined);
    out.push({ work: w, intent: e?.intent ?? null, stance: e?.stance ?? null, key: Boolean(e?.key) });
  }
  return out.sort((a, b) => b.work.kb_in_degree - a.work.kb_in_degree || a.work.key.localeCompare(b.work.key));
}
