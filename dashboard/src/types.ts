// Dashboard data contract (SPEC section 5). Files live in public/data/*.json and are
// written by `pm dashboard <topic>` (Python exporter) except graph.json, which
// scripts/layout.mjs builds at build time. Keep these types in lockstep with the spec.

// meta.json
export interface Meta {
  schema: 1; generated_at: string; fixture?: boolean;
  topic: { key: string; label: string; description: string; rubric: string; variants: Variant[] };
  models: { summarizer: string; screener: string; judge: string };
  counts: { corpus: number; venues: number; candidates: number; llm_screened: number; judged: number;
            score3: number; score2: number; score1: number; summarized: number; core_works: number; edges: number };
  funnel: { stage: string; count: number; note?: string }[];
  venues: VenueStat[];
}
export interface Variant { key: string; label: string; ring: 1 | 2 | 3; definition: string; inclusion: string }
export interface VenueStat { key: string; label: string; year: number; family: 'nlp' | 'ml'; kind: 'conference' | 'journal' | 'workshop';
  papers: number; with_abstract: number; candidates: number; relevant: number; tangential: number }

// papers.json : Paper[]  — every paper whose FINAL score >= 1, sorted by score desc, then pub_date desc, then id
export interface Paper {
  id: string; title: string; authors: string[]; venue_key: string; venue: string; year: number;
  track: string | null; tier: 'main' | 'findings' | 'demo' | 'industry' | 'journal' | 'workshop' | 'other';
  pub_date: string | null; url: string | null; pdf_url: string | null; pdf_key: string | null; doi: string | null; arxiv: string | null; openreview: string | null;
  abstract: string | null;
  judgment: Judgment;                 // final (Claude if present)
  llm_judgment: Judgment | null;      // glm pre-screen, if any
  screen: { provisional: number; variant_hits: string[]; name_hits: string[] };
  summary: Summary | null;
  datasets: DatasetUse[]; methods: string[]; frameworks: string[];   // normalized union of summary + judgment
  cites: string[]; cited_by: string[];   // KB paper ids (score >= 1) linked by citation
  core_refs: string[];                   // works.json keys this paper cites
  ref_count: number | null;
  added_at: string;                      // ISO date the paper was first judged
}
export interface Judgment { judge: string; pass: 'abstract' | 'fulltext'; score: 0 | 1 | 2 | 3; variants: string[];
  d: number | null; m: number | null; f: number | null; evidence_modality: string | null; domain: string | null; rationale: string; judged_at: string }
export interface DatasetUse { name: string; role: 'new' | 'existing' | 'curated' | 'unknown' }
export interface Summary { model: string; level: 'fulltext' | 'abstract'; created_at: string;
  tldr: string; problem: string; contribution: string; methodology: string;
  method_family: MethodFamily; pipeline_stages: PipelineStage[]; frameworks: string[];
  datasets: { name: string; role: 'new' | 'existing' | 'curated'; domain: string | null; modality: string | null; notes: string | null }[];
  results: string; limitations: string;
  key_references: { title: string; year: number | null; why: string;
    intent: 'uses_dataset' | 'extends_method' | 'compares_against' | 'background'; stance: 'supports' | 'contrasts' | 'neutral';
    work_key: string | null; paper_id: string | null }[] }
export type MethodFamily = 'pipeline_classifier' | 'joint_model' | 'llm_prompting' | 'llm_finetuning' | 'retrieval_augmented' | 'agentic' |
  'nli_entailment' | 'multimodal_model' | 'dataset_benchmark' | 'evaluation_metric' | 'survey_position' | 'other';
export type PipelineStage = 'claim_detection' | 'claim_extraction' | 'claim_decomposition' | 'evidence_retrieval' | 'rationale_selection' |
  'verdict_prediction' | 'explanation' | 'correction_revision' | 'citation_verification' | 'attribution' | 'dataset_construction' | 'evaluation' | 'other';

// works.json : Work[] — "core citations" (foundations), sorted by kb_in_degree desc
export interface Work { key: string; title: string; year: number | null; venue: string | null; doi: string | null; arxiv: string | null;
  url: string | null; cited_by_global: number | null; kb_in_degree: number; citing: string[]; key_mentions: number; in_kb: string | null }

// edges.json : Edge[]  (s = citing KB paper id; t = KB paper id or works key)
export interface Edge { s: string; t: string; kind: 'cites'; intent: string | null; stance: string | null; key: boolean }

// datasets.json : DatasetEntry[] sorted by total usage desc
export interface DatasetEntry { name: string; aliases: string[]; new_in: string[]; existing_in: string[]; curated_in: string[]; unknown_in: string[];
  domain: string | null; modality: string | null; first_year: number | null; core: boolean }

// screening.json : ScreenRow[] — EVERY candidate incl. score 0 (audit trail)
export interface ScreenRow { id: string; title: string; venue_key: string; year: number; provisional: number; variant_hits: string[];
  llm_score: number | null; score: number | null; judge: string | null; rationale: string | null }

// graph.json — built by dashboard/scripts/layout.mjs (NOT by Python) from papers(score>=2) + works + edges
export interface GraphData { nodes: { id: string; kind: 'paper' | 'work'; label: string; x: number; y: number; size: number; community: number;
  score: number | null; variant: string | null; year: number | null }[]; edges: { s: string; t: string; key: boolean }[] }

// ---- convenience aliases (not part of the wire format) ----
export type Score = Judgment['score'];
export type Tier = Paper['tier'];
export type DatasetRole = DatasetUse['role'];
export type KeyReference = Summary['key_references'][number];
export type SummaryDataset = Summary['datasets'][number];
export type GraphNode = GraphData['nodes'][number];
export type GraphEdge = GraphData['edges'][number];
export type FunnelStage = Meta['funnel'][number];
