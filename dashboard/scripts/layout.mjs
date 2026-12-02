#!/usr/bin/env node
// Build-time citation-map layout: public/data/{papers,works,edges}.json -> public/data/graph.json
//
//   node scripts/layout.mjs [dataDir=public/data]
//
// Nodes: KB papers with final score >= 2, plus the core works from works.json (a work
// that IS a KB paper is represented by the paper node, because edges point to the
// paper id). Edges: edges.json rows whose endpoints are both nodes.
// Communities: Louvain (seeded RNG). Positions: ForceAtlas2 from seeded initial
// positions (hash of the id), fixed iteration count. Size: PageRank, sqrt-scaled.
// Output is deterministic: same input -> byte-identical graph.json.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import Graph from "graphology";
import louvain from "graphology-communities-louvain";
import forceAtlas2 from "graphology-layout-forceatlas2";
import pagerank from "graphology-metrics/centrality/pagerank.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DIR = path.resolve(process.argv[2] ?? path.join(HERE, "..", "public", "data"));
const ITERATIONS = 600;
const MIN_SIZE = 3;
const MAX_SIZE = 14;
const EXTENT = 100; // coordinates are normalised into [-EXTENT, EXTENT]

function readJson(name, { required }) {
  const file = path.join(DIR, name);
  if (!fs.existsSync(file)) {
    if (required) {
      console.error(`layout: ${file} is missing. Run \`npm run fixture\` (demo data) or \`pm dashboard <topic>\` (real export) first.`);
      process.exit(1);
    }
    console.warn(`layout: ${name} not found, treating it as empty`);
    return [];
  }
  const data = JSON.parse(fs.readFileSync(file, "utf8"));
  if (!Array.isArray(data)) {
    console.error(`layout: ${name} must be a JSON array`);
    process.exit(1);
  }
  return data;
}

function mulberry32(a) {
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
// FNV-1a -> [0, 1)
function hash01(s, salt) {
  let h = 0x811c9dc5 ^ salt;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return (h >>> 0) / 4294967296;
}
const byStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const round = (x) => Math.round(x * 100) / 100;

const papers = readJson("papers.json", { required: true });
const works = readJson("works.json", { required: false });
const edges = readJson("edges.json", { required: false });

const paperById = new Map(papers.map((p) => [p.id, p]));
const nodes = new Map(); // id -> node attrs (without x/y)
for (const p of papers) {
  if ((p?.judgment?.score ?? 0) < 2) continue;
  nodes.set(p.id, { kind: "paper", label: p.title, score: p.judgment.score, variant: p.judgment.variants?.[0] ?? null, year: p.year ?? null });
}
for (const w of works) {
  if (w.in_kb) {
    // edges point at the KB paper; keep it on the map even when its score is < 2
    const p = paperById.get(w.in_kb);
    if (p && !nodes.has(p.id)) nodes.set(p.id, { kind: "paper", label: p.title, score: p.judgment?.score ?? null, variant: p.judgment?.variants?.[0] ?? null, year: p.year ?? null });
    continue;
  }
  if (!nodes.has(w.key)) nodes.set(w.key, { kind: "work", label: w.title ?? w.key, score: null, variant: null, year: w.year ?? null });
}

const g = new Graph({ type: "directed", multi: false, allowSelfLoops: false });
for (const id of [...nodes.keys()].sort(byStr)) {
  const r = 1 + hash01(id, 7) * 9;
  const a = 2 * Math.PI * hash01(id, 13);
  g.addNode(id, { x: r * Math.cos(a), y: r * Math.sin(a) });
}
const outEdges = new Map(); // "s\0t" -> key flag
for (const e of [...edges].sort((a, b) => byStr(a.s, b.s) || byStr(a.t, b.t))) {
  if (!e || e.s === e.t || !g.hasNode(e.s) || !g.hasNode(e.t)) continue;
  const k = `${e.s}\u0000${e.t}`;
  outEdges.set(k, Boolean(outEdges.get(k)) || Boolean(e.key));
  if (!g.hasEdge(e.s, e.t)) g.addEdge(e.s, e.t, { weight: e.key ? 2 : 1 });
  else if (e.key) g.setEdgeAttribute(e.s, e.t, "weight", 2);
}

let communities = {};
let pr = {};
if (g.order > 0) {
  if (g.size > 0) {
    communities = louvain(g, { getEdgeWeight: "weight", rng: mulberry32(42) });
    pr = pagerank(g, { getEdgeWeight: "weight" });
  }
  forceAtlas2.assign(g, {
    iterations: ITERATIONS,
    getEdgeWeight: "weight",
    settings: { ...forceAtlas2.inferSettings(g), barnesHutOptimize: g.order > 300, strongGravityMode: true, gravity: 0.6, adjustSizes: false },
  });
}

// renumber communities: largest first, ties by smallest member id -> stable ids across runs
const members = new Map();
for (const id of g.nodes()) {
  const c = communities[id] ?? -1;
  if (!members.has(c)) members.set(c, []);
  members.get(c).push(id);
}
const order = [...members.entries()]
  .map(([c, ids]) => ({ c, n: ids.length, first: ids.sort(byStr)[0] }))
  .sort((a, b) => b.n - a.n || byStr(a.first, b.first));
const renum = new Map(order.map((o, i) => [o.c, i]));

// normalise coordinates into [-EXTENT, EXTENT], keeping the aspect ratio
let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
g.forEachNode((_, a) => { minX = Math.min(minX, a.x); maxX = Math.max(maxX, a.x); minY = Math.min(minY, a.y); maxY = Math.max(maxY, a.y); });
const span = Math.max(maxX - minX, maxY - minY) || 1;
const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
const maxPr = Math.max(0, ...Object.values(pr));

const out = {
  nodes: [...nodes.keys()].sort(byStr).map((id) => {
    const a = g.getNodeAttributes(id);
    const n = nodes.get(id);
    const rel = maxPr > 0 ? Math.sqrt((pr[id] ?? 0) / maxPr) : 0;
    return {
      id, kind: n.kind, label: n.label,
      x: round(((a.x - cx) / span) * 2 * EXTENT), y: round(((a.y - cy) / span) * 2 * EXTENT),
      size: round(MIN_SIZE + (MAX_SIZE - MIN_SIZE) * rel),
      community: renum.get(communities[id] ?? -1) ?? 0,
      score: n.score, variant: n.variant, year: n.year,
    };
  }),
  edges: [...outEdges.entries()].sort((a, b) => byStr(a[0], b[0])).map(([k, key]) => {
    const [s, t] = k.split("\u0000");
    return { s, t, key };
  }),
};
fs.writeFileSync(path.join(DIR, "graph.json"), JSON.stringify(out) + "\n");
console.log(`graph.json: ${out.nodes.length} nodes (${out.nodes.filter((n) => n.kind === "paper").length} papers), ${out.edges.length} edges, ${order.length} communities`);
