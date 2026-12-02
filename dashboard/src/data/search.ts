// MiniSearch index over papers, works and datasets (command palette; reusable by pages).
import MiniSearch from "minisearch";
import type { KB } from "./kb.ts";
import { datasetPaperIds } from "./kb.ts";
import { fmtAuthors } from "../lib/format.ts";

export type SearchKind = "paper" | "work" | "dataset";
/** rel = final relevance score 0-3 for papers (null otherwise) */
export interface SearchDoc { id: string; kind: SearchKind; ref: string; title: string; sub: string; text: string; rel: number | null }
/** match = MiniSearch match score (higher is better) */
export interface SearchHit { id: string; kind: SearchKind; ref: string; title: string; sub: string; rel: number | null; match: number }

const cache = new WeakMap<KB, MiniSearch<SearchDoc>>();

export function buildSearchIndex(kb: KB): MiniSearch<SearchDoc> {
  const cached = cache.get(kb);
  if (cached) return cached;
  const docs: SearchDoc[] = [];
  for (const p of kb.papers) {
    docs.push({
      id: `p:${p.id}`, kind: "paper", ref: p.id, title: p.title,
      sub: `${p.venue} · ${fmtAuthors(p.authors, 2)}`,
      text: [p.authors.join(" "), p.venue, p.summary?.tldr ?? "", p.datasets.map((d) => d.name).join(" "), p.methods.join(" "),
        p.frameworks.join(" "), p.judgment.variants.map((v) => kb.variantByKey.get(v)?.label ?? v).join(" ")].join(" "),
      rel: p.judgment.score,
    });
  }
  for (const w of kb.works) {
    if (w.in_kb && kb.paperById.has(w.in_kb)) continue; // already indexed as a paper
    docs.push({ id: `w:${w.key}`, kind: "work", ref: w.key, title: w.title, sub: [w.venue, w.year].filter(Boolean).join(" "), text: [w.venue ?? "", w.arxiv ?? ""].join(" "), rel: null });
  }
  for (const d of kb.datasets) {
    docs.push({ id: `d:${d.name}`, kind: "dataset", ref: d.name, title: d.name, sub: `Dataset · used by ${datasetPaperIds(d).length}`,
      text: [d.aliases.join(" "), d.domain ?? "", d.modality ?? ""].join(" "), rel: null });
  }
  const ms = new MiniSearch<SearchDoc>({
    idField: "id",
    fields: ["title", "text"],
    storeFields: ["kind", "ref", "title", "sub", "rel"],
    searchOptions: { boost: { title: 3 }, prefix: true, fuzzy: 0.2, combineWith: "AND" },
  });
  ms.addAll(docs);
  cache.set(kb, ms);
  return ms;
}

/** Search; falls back to OR matching when an AND query finds nothing. */
export function searchKB(kb: KB, query: string, limit = 30): SearchHit[] {
  const q = query.trim();
  if (!q) return [];
  const ms = buildSearchIndex(kb);
  let res = ms.search(q);
  if (!res.length) res = ms.search(q, { combineWith: "OR" });
  return res.slice(0, limit).map((r) => ({ id: r.id as string, kind: r.kind as SearchKind, ref: r.ref as string, title: r.title as string, sub: r.sub as string, rel: (r.rel as number | null) ?? null, match: r.score }));
}
