// Runtime checks for the section-5 data contract. Structural problems (wrong file
// shape, unknown schema) abort loading with a DataError; individual malformed rows
// are dropped and reported in `issues` so one bad record cannot blank the app.
// Optional list fields are normalised to [] so the UI can rely on them.
import { canonDomain } from "../lib/labels.ts";
import type { DatasetEntry, Edge, GraphData, Meta, Paper, ScreenRow, Work } from "../types.ts";

export const SUPPORTED_SCHEMA = 1;

export class DataError extends Error {
  readonly file: string;
  readonly hint: string;
  constructor(file: string, message: string, hint = "") {
    super(message);
    this.name = "DataError";
    this.file = file;
    this.hint = hint;
  }
}

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const isStr = (v: unknown): v is string => typeof v === "string";
const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const strOrNull = (v: unknown): string | null => (isStr(v) ? v : null);
/** Same rule as the Worker's /pdf/<key> route (worker/pdf.ts). */
const PDF_KEY = /^[A-Za-z0-9._-]{1,200}\.pdf$/;
const numOrNull = (v: unknown): number | null => (isNum(v) ? v : null);
const strList = (v: unknown): string[] => (Array.isArray(v) ? v.filter(isStr) : []);

export interface Checked<T> { rows: T[]; dropped: string[] }

function rowsOf(file: string, data: unknown): unknown[] {
  if (!Array.isArray(data)) throw new DataError(file, `${file} should contain a JSON array, but it contains ${data === null ? "null" : typeof data}.`);
  return data;
}

function collect<T>(file: string, data: unknown, check: (row: unknown, i: number) => T | string): Checked<T> {
  const rows: T[] = [];
  const dropped: string[] = [];
  rowsOf(file, data).forEach((row, i) => {
    const r = check(row, i);
    if (typeof r === "string") dropped.push(`${file}[${i}]: ${r}`);
    else rows.push(r);
  });
  return { rows, dropped };
}

const SCORES = new Set([0, 1, 2, 3]);

function judgment(v: unknown): Paper["judgment"] | null {
  if (!isObj(v) || !isNum(v.score) || !SCORES.has(v.score)) return null;
  return {
    judge: isStr(v.judge) ? v.judge : "unknown",
    pass: v.pass === "fulltext" ? "fulltext" : "abstract",
    score: v.score as Paper["judgment"]["score"],
    variants: strList(v.variants),
    d: numOrNull(v.d), m: numOrNull(v.m), f: numOrNull(v.f),
    evidence_modality: strOrNull(v.evidence_modality),
    domain: strOrNull(v.domain),
    rationale: isStr(v.rationale) ? v.rationale : "",
    judged_at: isStr(v.judged_at) ? v.judged_at : "",
  };
}

export function checkMeta(data: unknown): Meta {
  const file = "meta.json";
  if (!isObj(data)) throw new DataError(file, "meta.json should contain a JSON object.");
  if (data.schema !== SUPPORTED_SCHEMA) {
    throw new DataError(file, `meta.json declares schema ${JSON.stringify(data.schema)}, but this dashboard build reads schema ${SUPPORTED_SCHEMA}.`,
      "Rebuild the dashboard from the same commit as the exporter, or re-export the data with a matching papermine version.");
  }
  const topic = isObj(data.topic) ? data.topic : null;
  if (!topic || !isStr(topic.key) || !isStr(topic.label)) throw new DataError(file, "meta.json is missing topic.key or topic.label.");
  if (!isObj(data.counts)) throw new DataError(file, "meta.json is missing the counts object.");
  const variants = (Array.isArray(topic.variants) ? topic.variants : [])
    .filter((v): v is Obj => isObj(v) && isStr(v.key))
    .map((v) => ({
      key: v.key as string,
      label: isStr(v.label) ? v.label : (v.key as string),
      ring: (v.ring === 1 || v.ring === 2 || v.ring === 3 ? v.ring : 3) as 1 | 2 | 3,
      definition: isStr(v.definition) ? v.definition : "",
      inclusion: isStr(v.inclusion) ? v.inclusion : "",
    }));
  const counts = data.counts as Obj;
  const n = (k: string) => (isNum(counts[k]) ? (counts[k] as number) : 0);
  const models = isObj(data.models) ? data.models : {};
  return {
    schema: 1,
    generated_at: isStr(data.generated_at) ? data.generated_at : "",
    fixture: data.fixture === true,
    topic: {
      key: topic.key, label: topic.label,
      description: isStr(topic.description) ? topic.description : "",
      rubric: isStr(topic.rubric) ? topic.rubric : "",
      variants,
    },
    models: {
      summarizer: isStr(models.summarizer) ? models.summarizer : "unknown",
      screener: isStr(models.screener) ? models.screener : "unknown",
      judge: isStr(models.judge) ? models.judge : "unknown",
    },
    counts: {
      corpus: n("corpus"), venues: n("venues"), candidates: n("candidates"), llm_screened: n("llm_screened"), judged: n("judged"),
      score3: n("score3"), score2: n("score2"), score1: n("score1"), summarized: n("summarized"), core_works: n("core_works"), edges: n("edges"),
    },
    funnel: (Array.isArray(data.funnel) ? data.funnel : [])
      .filter((s): s is Obj => isObj(s) && isStr(s.stage) && isNum(s.count))
      .map((s) => ({ stage: s.stage as string, count: s.count as number, ...(isStr(s.note) ? { note: s.note } : {}) })),
    venues: (Array.isArray(data.venues) ? data.venues : [])
      .filter((v): v is Obj => isObj(v) && isStr(v.key))
      .map((v) => ({
        key: v.key as string,
        label: isStr(v.label) ? v.label : (v.key as string),
        year: isNum(v.year) ? v.year : 0,
        family: v.family === "ml" ? "ml" : "nlp",
        kind: v.kind === "journal" || v.kind === "workshop" ? v.kind : "conference",
        papers: isNum(v.papers) ? v.papers : 0,
        with_abstract: isNum(v.with_abstract) ? v.with_abstract : 0,
        candidates: isNum(v.candidates) ? v.candidates : 0,
        relevant: isNum(v.relevant) ? v.relevant : 0,
        tangential: isNum(v.tangential) ? v.tangential : 0,
      })),
  };
}

const TIERS = new Set(["main", "findings", "demo", "industry", "journal", "workshop", "other"]);
const ROLES = new Set(["new", "existing", "curated", "unknown"]);

export function checkPapers(data: unknown): Checked<Paper> {
  return collect<Paper>("papers.json", data, (row) => {
    if (!isObj(row)) return "not an object";
    if (!isStr(row.id) || !row.id) return "missing id";
    if (!isStr(row.title)) return `${row.id}: missing title`;
    const j = judgment(row.judgment);
    if (!j) return `${row.id}: missing or invalid judgment (score must be 0-3)`;
    const screen = isObj(row.screen) ? row.screen : {};
    const summary = isObj(row.summary) ? (row.summary as unknown as Paper["summary"]) : null;
    if (summary) {
      // lists inside the summary are relied upon by every segment
      summary.pipeline_stages = Array.isArray(summary.pipeline_stages) ? summary.pipeline_stages : [];
      summary.frameworks = strList(summary.frameworks);
      summary.datasets = Array.isArray(summary.datasets) ? summary.datasets.filter((d) => isObj(d) && isStr(d.name)) : [];
      summary.key_references = Array.isArray(summary.key_references) ? summary.key_references.filter((r) => isObj(r) && isStr(r.title)) : [];
    }
    return {
      id: row.id,
      title: row.title,
      authors: strList(row.authors),
      venue_key: isStr(row.venue_key) ? row.venue_key : "unknown",
      venue: isStr(row.venue) ? row.venue : isStr(row.venue_key) ? row.venue_key : "Unknown venue",
      year: isNum(row.year) ? row.year : 0,
      track: strOrNull(row.track),
      tier: (isStr(row.tier) && TIERS.has(row.tier) ? row.tier : "other") as Paper["tier"],
      pub_date: strOrNull(row.pub_date),
      url: strOrNull(row.url),
      pdf_url: strOrNull(row.pdf_url),
      pdf_key: isStr(row.pdf_key) && PDF_KEY.test(row.pdf_key) ? row.pdf_key : null,
      doi: strOrNull(row.doi),
      arxiv: strOrNull(row.arxiv),
      openreview: strOrNull(row.openreview),
      abstract: strOrNull(row.abstract),
      judgment: j,
      llm_judgment: judgment(row.llm_judgment),
      screen: { provisional: isNum(screen.provisional) ? screen.provisional : 0, variant_hits: strList(screen.variant_hits), name_hits: strList(screen.name_hits) },
      summary,
      datasets: (Array.isArray(row.datasets) ? row.datasets : [])
        .filter((d): d is Obj => isObj(d) && isStr(d.name))
        .map((d) => ({ name: d.name as string, role: (isStr(d.role) && ROLES.has(d.role) ? d.role : "unknown") as Paper["datasets"][number]["role"] })),
      methods: strList(row.methods),
      frameworks: strList(row.frameworks),
      cites: strList(row.cites),
      cited_by: strList(row.cited_by),
      core_refs: strList(row.core_refs),
      ref_count: numOrNull(row.ref_count),
      added_at: isStr(row.added_at) ? row.added_at : j.judged_at.slice(0, 10),
    };
  });
}

export function checkWorks(data: unknown): Checked<Work> {
  return collect<Work>("works.json", data, (row) => {
    if (!isObj(row) || !isStr(row.key)) return "missing key";
    const citing = strList(row.citing);
    return {
      key: row.key, title: isStr(row.title) ? row.title : row.key, year: numOrNull(row.year), venue: strOrNull(row.venue),
      doi: strOrNull(row.doi), arxiv: strOrNull(row.arxiv), url: strOrNull(row.url), cited_by_global: numOrNull(row.cited_by_global),
      kb_in_degree: isNum(row.kb_in_degree) ? row.kb_in_degree : citing.length, citing,
      key_mentions: isNum(row.key_mentions) ? row.key_mentions : 0, in_kb: strOrNull(row.in_kb),
    };
  });
}

export function checkEdges(data: unknown): Checked<Edge> {
  return collect<Edge>("edges.json", data, (row) => {
    if (!isObj(row) || !isStr(row.s) || !isStr(row.t)) return "edge without s/t";
    return { s: row.s, t: row.t, kind: "cites", intent: strOrNull(row.intent), stance: strOrNull(row.stance), key: row.key === true };
  });
}

export function checkDatasets(data: unknown): Checked<DatasetEntry> {
  return collect<DatasetEntry>("datasets.json", data, (row) => {
    if (!isObj(row) || !isStr(row.name)) return "dataset without name";
    return {
      name: row.name, aliases: strList(row.aliases), new_in: strList(row.new_in), existing_in: strList(row.existing_in),
      curated_in: strList(row.curated_in), unknown_in: strList(row.unknown_in), domain: canonDomain(strOrNull(row.domain)), modality: strOrNull(row.modality),
      first_year: numOrNull(row.first_year), core: row.core === true,
    };
  });
}

export function checkScreening(data: unknown): Checked<ScreenRow> {
  return collect<ScreenRow>("screening.json", data, (row) => {
    if (!isObj(row) || !isStr(row.id)) return "row without id";
    return {
      id: row.id, title: isStr(row.title) ? row.title : row.id, venue_key: isStr(row.venue_key) ? row.venue_key : "unknown",
      year: isNum(row.year) ? row.year : 0, provisional: isNum(row.provisional) ? row.provisional : 0, variant_hits: strList(row.variant_hits),
      llm_score: numOrNull(row.llm_score), score: numOrNull(row.score), judge: strOrNull(row.judge), rationale: strOrNull(row.rationale),
    };
  });
}

export function checkGraph(data: unknown): GraphData {
  const file = "graph.json";
  if (!isObj(data) || !Array.isArray(data.nodes) || !Array.isArray(data.edges)) throw new DataError(file, "graph.json should be an object with nodes and edges arrays.", "Run `npm run layout` (or `npm run build`) to regenerate it.");
  return {
    nodes: data.nodes.filter((n): n is Obj => isObj(n) && isStr(n.id) && isNum(n.x) && isNum(n.y)).map((n) => ({
      id: n.id as string, kind: n.kind === "work" ? "work" : "paper", label: isStr(n.label) ? n.label : (n.id as string),
      x: n.x as number, y: n.y as number, size: isNum(n.size) ? n.size : 3, community: isNum(n.community) ? n.community : 0,
      score: numOrNull(n.score), variant: strOrNull(n.variant), year: numOrNull(n.year),
    })),
    edges: data.edges.filter((e): e is Obj => isObj(e) && isStr(e.s) && isStr(e.t)).map((e) => ({ s: e.s as string, t: e.t as string, key: e.key === true })),
  };
}
