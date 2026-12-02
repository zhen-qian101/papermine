// The in-memory knowledge base: contract files plus derived lookups, built once.
import type { DatasetEntry, Edge, Meta, Paper, ScreenRow, Variant, VenueStat, Work } from "../types.ts";
import { categoricalVar } from "../lib/colors.ts";

export interface KB {
  meta: Meta;
  papers: Paper[];
  works: Work[];
  edges: Edge[];
  datasets: DatasetEntry[];
  screening: ScreenRow[];

  paperById: Map<string, Paper>;
  workByKey: Map<string, Work>;
  /** KB paper id -> the works.json entry that represents it (in_kb), if any */
  workByPaperId: Map<string, Work>;
  variantByKey: Map<string, Variant>;
  /** variant key -> position in meta.topic.variants (drives its categorical color) */
  variantIndex: Map<string, number>;
  venueByKey: Map<string, VenueStat>;
  /** exact dataset name and every alias -> entry */
  datasetByName: Map<string, DatasetEntry>;
  screeningById: Map<string, ScreenRow>;
  /** citing paper id -> its edges */
  edgesFrom: Map<string, Edge[]>;
  /** cited target (paper id or works key) -> edges pointing at it */
  edgesTo: Map<string, Edge[]>;
  papersByVariant: Map<string, Paper[]>;
  papersByVenue: Map<string, Paper[]>;
  /** distinct years present in papers, ascending */
  years: number[];
  /** rows dropped by validation, shown as a warning in the shell */
  issues: string[];
}

export interface RawKB {
  meta: Meta; papers: Paper[]; works: Work[]; edges: Edge[]; datasets: DatasetEntry[]; screening: ScreenRow[]; issues: string[];
}

function push<K, V>(m: Map<K, V[]>, k: K, v: V) {
  const arr = m.get(k);
  if (arr) arr.push(v);
  else m.set(k, [v]);
}

export const normName = (s: string): string => s.normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");

export function buildKB(raw: RawKB): KB {
  const paperById = new Map(raw.papers.map((p) => [p.id, p]));
  const workByKey = new Map(raw.works.map((w) => [w.key, w]));
  const workByPaperId = new Map(raw.works.filter((w) => w.in_kb).map((w) => [w.in_kb as string, w]));
  const variants = raw.meta.topic.variants;
  const variantByKey = new Map(variants.map((v) => [v.key, v]));
  const variantIndex = new Map(variants.map((v, i) => [v.key, i]));
  // variants used by papers but missing from meta still get a stable slot
  for (const p of raw.papers) for (const v of p.judgment.variants) if (!variantIndex.has(v)) variantIndex.set(v, variantIndex.size);
  const venueByKey = new Map(raw.meta.venues.map((v) => [v.key, v]));
  const datasetByName = new Map<string, DatasetEntry>();
  for (const d of raw.datasets) {
    datasetByName.set(d.name, d);
    for (const a of d.aliases) if (!datasetByName.has(a)) datasetByName.set(a, d);
  }
  const screeningById = new Map(raw.screening.map((r) => [r.id, r]));
  const edgesFrom = new Map<string, Edge[]>();
  const edgesTo = new Map<string, Edge[]>();
  for (const e of raw.edges) { push(edgesFrom, e.s, e); push(edgesTo, e.t, e); }
  const papersByVariant = new Map<string, Paper[]>();
  const papersByVenue = new Map<string, Paper[]>();
  for (const p of raw.papers) {
    for (const v of new Set(p.judgment.variants)) push(papersByVariant, v, p);
    push(papersByVenue, p.venue_key, p);
  }
  const years = [...new Set(raw.papers.map((p) => p.year).filter((y) => y > 0))].sort((a, b) => a - b);
  return {
    ...raw, paperById, workByKey, workByPaperId, variantByKey, variantIndex, venueByKey, datasetByName, screeningById,
    edgesFrom, edgesTo, papersByVariant, papersByVenue, years,
  };
}

// ---------------------------------------------------------------- small derived helpers

/** CSS color for a topic variant (stable per meta order). */
export const variantColor = (kb: KB, key: string): string => categoricalVar(kb.variantIndex.get(key) ?? 14);

/** Find a dataset entry by exact name, alias, or normalised name. */
export function findDataset(kb: KB, name: string): DatasetEntry | undefined {
  const exact = kb.datasetByName.get(name);
  if (exact) return exact;
  const n = normName(name);
  return kb.datasets.find((d) => normName(d.name) === n || d.aliases.some((a) => normName(a) === n));
}

/** Paper ids that use a dataset in any role. */
export const datasetPaperIds = (d: DatasetEntry): string[] => [...new Set([...d.new_in, ...d.existing_in, ...d.curated_in, ...d.unknown_in])];

/** Title for a citation target (KB paper id or works key). */
export function targetTitle(kb: KB, target: string): string {
  return kb.paperById.get(target)?.title ?? kb.workByKey.get(target)?.title ?? target;
}

/** Final score as a number, plus whether glm and the final judge disagree. */
export function agreement(p: Paper): "agree" | "disagree" | "glm-only" | "no-glm" {
  if (!p.llm_judgment) return "no-glm";
  if (/^glm/i.test(p.judgment.judge)) return "glm-only";
  return p.llm_judgment.score === p.judgment.score ? "agree" : "disagree";
}
