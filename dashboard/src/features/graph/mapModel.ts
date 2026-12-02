// Citation-map model: graph.json (positions, communities) joined with the KB, plus
// the color/size encodings and legends. Pure TS, no sigma import, so the list
// fallback and other pages can use it without loading the WebGL chunk.
import type { KB } from "../../data/index.ts";
import { CATEGORICAL, CHROME, SCORE_COLORS, SEQUENTIAL } from "../../lib/colors.ts";
import { SCORE_LABEL, variantCode } from "../../lib/labels.ts";
import type { GraphData, Paper, Work } from "../../types.ts";
import type { LegendItem } from "./ui.tsx";

export type ColorMode = "variant" | "community" | "year" | "score";
export type SizeMode = "citations" | "pagerank";

export interface MapNode {
  id: string;
  kind: "paper" | "work";
  /** full title */
  title: string;
  /** short canvas label */
  label: string;
  x: number;
  y: number;
  /** PageRank-based size from layout.mjs */
  prSize: number;
  community: number;
  score: number | null;
  variant: string | null;
  year: number | null;
  /** citations from KB papers (in-degree inside the knowledge base) */
  inKb: number;
  paper: Paper | null;
  work: Work | null;
}

export interface MapEdge { s: string; t: string; key: boolean }

export interface CommunityInfo { id: number; size: number; papers: number; works: number; dominantVariant: string | null; colored: boolean }

export interface MapModel {
  nodes: MapNode[];
  byId: Map<string, MapNode>;
  edges: MapEdge[];
  /** undirected neighbourhood (citing + cited) */
  neighbors: Map<string, Set<string>>;
  communities: CommunityInfo[];
  /** community id -> categorical slot (only the larger communities get a hue) */
  communitySlot: Map<number, number>;
  yearRange: [number, number] | null;
  maxInKb: number;
  paperCount: number;
  workCount: number;
  keyEdgeCount: number;
}

/** At most this many communities get their own hue; the rest fold into "Other". */
const MAX_COMMUNITY_HUES = 10;

export function shortLabel(title: string, max = 42): string {
  const t = title.replace(/\s+/g, " ").trim();
  return t.length <= max ? t : `${t.slice(0, max - 1).trimEnd()}…`;
}

export function buildMapModel(kb: KB, graph: GraphData): MapModel {
  const nodes: MapNode[] = [];
  const byId = new Map<string, MapNode>();
  for (const g of graph.nodes) {
    if (byId.has(g.id)) continue;
    const paper = kb.paperById.get(g.id) ?? null;
    const work = kb.workByKey.get(g.id) ?? (paper ? kb.workByPaperId.get(paper.id) ?? null : null);
    const citedByPapers = paper ? new Set([...paper.cited_by, ...(kb.edgesTo.get(paper.id) ?? []).map((e) => e.s)]).size : 0;
    const inKb = Math.max(citedByPapers, work?.kb_in_degree ?? 0);
    const title = paper?.title ?? work?.title ?? g.label ?? g.id;
    const n: MapNode = {
      id: g.id,
      kind: g.kind === "work" && !paper ? "work" : "paper",
      title,
      label: shortLabel(title),
      x: g.x,
      y: g.y,
      prSize: g.size,
      community: g.community,
      score: paper ? paper.judgment.score : g.score,
      variant: paper ? paper.judgment.variants[0] ?? null : g.variant,
      year: paper?.year ?? work?.year ?? g.year,
      inKb,
      paper,
      work,
    };
    nodes.push(n);
    byId.set(n.id, n);
  }

  const edges: MapEdge[] = [];
  const seen = new Set<string>();
  const neighbors = new Map<string, Set<string>>();
  const link = (a: string, b: string) => {
    let s = neighbors.get(a);
    if (!s) { s = new Set(); neighbors.set(a, s); }
    s.add(b);
  };
  for (const e of graph.edges) {
    if (e.s === e.t || !byId.has(e.s) || !byId.has(e.t)) continue;
    const k = `${e.s}\u0000${e.t}`;
    if (seen.has(k)) continue;
    seen.add(k);
    edges.push({ s: e.s, t: e.t, key: Boolean(e.key) });
    link(e.s, e.t);
    link(e.t, e.s);
  }

  // communities: size, composition, dominant variant
  const byComm = new Map<number, MapNode[]>();
  for (const n of nodes) {
    const arr = byComm.get(n.community);
    if (arr) arr.push(n); else byComm.set(n.community, [n]);
  }
  const communities: CommunityInfo[] = [...byComm.entries()]
    .map(([id, members]) => {
      const counts = new Map<string, number>();
      for (const m of members) if (m.kind === "paper" && m.variant) counts.set(m.variant, (counts.get(m.variant) ?? 0) + 1);
      const dominant = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0]?.[0] ?? null;
      return { id, size: members.length, papers: members.filter((m) => m.kind === "paper").length, works: members.filter((m) => m.kind === "work").length, dominantVariant: dominant, colored: false };
    })
    .sort((a, b) => b.size - a.size || a.id - b.id);
  const communitySlot = new Map<number, number>();
  communities.forEach((c, i) => {
    if (i < MAX_COMMUNITY_HUES && c.size >= 2) { communitySlot.set(c.id, communitySlot.size); c.colored = true; }
  });

  const years = nodes.map((n) => n.year).filter((y): y is number => typeof y === "number" && y > 1900);
  const yearRange: [number, number] | null = years.length ? [Math.min(...years), Math.max(...years)] : null;

  return {
    nodes, byId, edges, neighbors, communities, communitySlot, yearRange,
    maxInKb: Math.max(0, ...nodes.map((n) => n.inKb)),
    paperCount: nodes.filter((n) => n.kind === "paper").length,
    workCount: nodes.filter((n) => n.kind === "work").length,
    keyEdgeCount: edges.filter((e) => e.key).length,
  };
}

// ---------------------------------------------------------------- encodings

export interface MapPalette {
  theme: "light" | "dark";
  categorical: readonly string[];
  score: readonly string[];
  sequential: readonly string[];
  surface: string;
  ink: string;
  ink2: string;
  ink3: string;
  line: string;
  line2: string;
  accent: string;
}

/** Literal palette for a theme (sigma needs hex values, not CSS variables). */
export function mapPalette(theme: "light" | "dark"): MapPalette {
  const c = CHROME[theme];
  return {
    theme, categorical: CATEGORICAL[theme], score: SCORE_COLORS[theme], sequential: SEQUENTIAL[theme],
    surface: c.surface, ink: c.ink, ink2: c.ink2, ink3: c.ink3, line: c.line, line2: c.line2, accent: c.accent,
  };
}

/** Color for nodes without a value in the current mode (cited works, unknown year). */
export const neutralColor = (pal: MapPalette): string => (pal.theme === "dark" ? "#7b828f" : "#9aa1ad");

function yearStep(year: number, range: [number, number]): number {
  const [lo, hi] = range;
  const t = hi > lo ? (year - lo) / (hi - lo) : 1;
  return 2 + Math.round(Math.max(0, Math.min(1, t)) * 4); // steps 2..6 stay visible on the surface
}

export function nodeColor(n: MapNode, mode: ColorMode, kb: KB, model: MapModel, pal: MapPalette): string {
  switch (mode) {
    case "variant":
      if (n.kind === "paper" && n.variant) return pal.categorical[(kb.variantIndex.get(n.variant) ?? 14) % pal.categorical.length];
      return neutralColor(pal);
    case "community": {
      const slot = model.communitySlot.get(n.community);
      return slot === undefined ? neutralColor(pal) : pal.categorical[slot % pal.categorical.length];
    }
    case "year":
      return n.year && model.yearRange ? pal.sequential[yearStep(n.year, model.yearRange)] : neutralColor(pal);
    case "score":
      return n.kind === "paper" && n.score !== null ? pal.score[Math.max(0, Math.min(3, n.score))] : neutralColor(pal);
  }
}

export function nodeSize(n: MapNode, mode: SizeMode, model: MapModel): number {
  if (mode === "pagerank") return n.prSize;
  const max = Math.max(1, model.maxInKb);
  return 1.8 + 7.5 * Math.sqrt(n.inKb / max);
}

export function legendFor(mode: ColorMode, kb: KB, model: MapModel, pal: MapPalette, visible: MapNode[]): LegendItem[] {
  const hasWorks = visible.some((n) => n.kind === "work");
  const workItem: LegendItem = { key: "__work", label: "Cited work (no score)", color: neutralColor(pal), shape: "square", count: visible.filter((n) => n.kind === "work").length };
  if (mode === "variant") {
    const counts = new Map<string, number>();
    for (const n of visible) if (n.kind === "paper") { const k = n.variant ?? "__none"; counts.set(k, (counts.get(k) ?? 0) + 1); }
    const order = [...kb.variantIndex.entries()].sort((a, b) => a[1] - b[1]).map(([k]) => k);
    const items: LegendItem[] = order.filter((k) => counts.has(k)).map((k) => ({
      key: k, label: `${variantCode(k)} ${kb.variantByKey.get(k)?.label ?? k}`, color: nodeColor({ kind: "paper", variant: k } as MapNode, "variant", kb, model, pal),
      shape: "dot", count: counts.get(k), title: kb.variantByKey.get(k)?.definition,
    }));
    if (counts.has("__none")) items.push({ key: "__none", label: "No variant", color: neutralColor(pal), shape: "dot", count: counts.get("__none") });
    if (hasWorks) items.push(workItem);
    return items;
  }
  if (mode === "community") {
    const counts = new Map<number, number>();
    for (const n of visible) counts.set(n.community, (counts.get(n.community) ?? 0) + 1);
    const items: LegendItem[] = [];
    let other = 0, otherGroups = 0;
    model.communities.forEach((c, i) => {
      const cnt = counts.get(c.id) ?? 0;
      if (!cnt) return;
      if (!c.colored) { other += cnt; otherGroups += 1; return; }
      const dom = c.dominantVariant ? kb.variantByKey.get(c.dominantVariant)?.label ?? c.dominantVariant : null;
      items.push({
        key: `c${c.id}`, label: dom ? `Cluster ${i + 1}: mostly ${variantCode(c.dominantVariant ?? "")} ${dom}` : `Cluster ${i + 1}: cited works`,
        color: pal.categorical[(model.communitySlot.get(c.id) ?? 0) % pal.categorical.length], shape: "dot", count: cnt,
        title: `${c.papers} papers and ${c.works} cited works grouped by citation links (Louvain communities)`,
      });
    });
    if (other) items.push({ key: "__other", label: `Other (${otherGroups} small cluster${otherGroups === 1 ? "" : "s"})`, color: neutralColor(pal), shape: "dot", count: other });
    return items;
  }
  if (mode === "score") {
    const counts = new Map<number, number>();
    for (const n of visible) if (n.kind === "paper" && n.score !== null) counts.set(n.score, (counts.get(n.score) ?? 0) + 1);
    const items: LegendItem[] = [3, 2, 1, 0].filter((s) => counts.has(s)).map((s) => ({
      key: `s${s}`, label: `${s} ${SCORE_LABEL[s as 0 | 1 | 2 | 3]}`, color: pal.score[s], shape: "dot" as const, count: counts.get(s),
    }));
    if (hasWorks) items.push(workItem);
    return items;
  }
  // year: a few labelled steps of the sequential ramp
  if (!model.yearRange) return [];
  const [lo, hi] = model.yearRange;
  const present = [...new Set(visible.map((n) => n.year).filter((y): y is number => typeof y === "number"))].sort((a, b) => a - b);
  if (!present.length) return [];
  const pick = present.length <= 5 ? present : [present[0], present[Math.floor(present.length / 4)], present[Math.floor(present.length / 2)], present[Math.floor((3 * present.length) / 4)], present[present.length - 1]];
  return [...new Set(pick)].map((y) => ({ key: `y${y}`, label: String(y), color: pal.sequential[yearStep(y, [lo, hi])], shape: "dot" as const }));
}
