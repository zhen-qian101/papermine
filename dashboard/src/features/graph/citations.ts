// Citation helpers shared by Foundations and the citation map (no sigma import).
import type { KB } from "../../data/index.ts";
import type { Edge, Paper, Work } from "../../types.ts";

export const INTENT_ORDER = ["uses_dataset", "extends_method", "compares_against", "background"] as const;

export interface Citer { paper: Paper; edge: Edge | null }

/** The node id edges use for a work: the KB paper id when the work is in the KB. */
export const workTarget = (w: Work): string => w.in_kb ?? w.key;

/** KB papers citing a work, with the edge (intent/stance/key) when there is one. Sorted by score, then date. */
export function citersOf(kb: KB, w: Work): Citer[] {
  const target = workTarget(w);
  const edges = new Map<string, Edge>();
  for (const e of kb.edgesTo.get(target) ?? []) edges.set(e.s, e);
  if (target !== w.key) for (const e of kb.edgesTo.get(w.key) ?? []) if (!edges.has(e.s)) edges.set(e.s, e);
  const ids = new Set<string>([...w.citing, ...edges.keys()]);
  const out: Citer[] = [];
  for (const id of ids) {
    const paper = kb.paperById.get(id);
    if (paper) out.push({ paper, edge: edges.get(id) ?? null });
  }
  return out.sort((a, b) => b.paper.judgment.score - a.paper.judgment.score || (b.paper.pub_date ?? "").localeCompare(a.paper.pub_date ?? "") || a.paper.id.localeCompare(b.paper.id));
}

/** intent -> count (null intents counted under "unknown"). */
export function intentCounts(citers: Citer[]): Map<string, number> {
  const m = new Map<string, number>();
  for (const c of citers) {
    const k = c.edge?.intent || "unknown";
    m.set(k, (m.get(k) ?? 0) + 1);
  }
  return m;
}
