// Human-readable labels for contract enums. Unknown values fall back to a
// humanised version of the raw string, so new enum values never crash the UI.
import type { DatasetRole, MethodFamily, PipelineStage, Score, Tier } from "../types.ts";

// Short codes the rubric and the summariser use for domains and evidence modalities.
const TERM_LABEL: Record<string, string> = {
  biomed: "Biomedical", cs: "Computer science", ml: "Machine learning", nlp: "NLP", multi: "Multi-domain",
  "multi domain": "Multi-domain", kb: "Knowledge base", fulltext: "Full text", "full text": "Full text",
};

export const humanize = (s: string | null | undefined): string => {
  if (!s) return "";
  const plain = s.replace(/[_-]+/g, " ").replace(/\s+/g, " ").trim();
  return TERM_LABEL[plain.toLowerCase()] ?? plain.replace(/^./, (c) => c.toUpperCase());
};

// Synonymous domain codes, merged at load time so filters do not list "biomed" and "biomedical" twice.
const DOMAIN_CANON: Record<string, string> = { biomed: "biomedical", cs: "computer science", ml: "machine learning", multi: "multi-domain", "multi domain": "multi-domain" };
export const canonDomain = (s: string | null): string | null => {
  if (!s) return s;
  const k = s.replace(/[_-]+/g, " ").replace(/\s+/g, " ").trim().toLowerCase();
  return DOMAIN_CANON[k] ?? s;
};

export const SCORE_LABEL: Record<Score, string> = { 3: "Core", 2: "Variant", 1: "Tangential", 0: "Not relevant" };
export const SCORE_DESCRIPTION: Record<Score, string> = {
  3: "Directly on scientific claim verification, with scientific evidence.",
  2: "A variant: an adjacent task with scientific content, or a general method evaluated on a scientific claim verification dataset.",
  1: "Tangential: general-domain fact-checking or factuality with a method that could transfer.",
  0: "Not relevant.",
};
export const scoreLabel = (s: number | null | undefined): string =>
  s === null || s === undefined ? "Unjudged" : SCORE_LABEL[(Math.max(0, Math.min(3, Math.round(s))) as Score)];

export const TIER_LABEL: Record<Tier, string> = {
  main: "Main", findings: "Findings", demo: "Demo", industry: "Industry", journal: "Journal", workshop: "Workshop", other: "Other",
};

export const ROLE_LABEL: Record<DatasetRole, string> = { new: "New", existing: "Existing", curated: "Curated", unknown: "Role unknown" };
export const ROLE_DESCRIPTION: Record<DatasetRole, string> = {
  new: "Introduced by this paper",
  existing: "Used as published",
  curated: "Re-annotated, filtered or extended by this paper",
  unknown: "Mentioned in the relevance judgment; role not extracted",
};

export const METHOD_FAMILY_LABEL: Record<MethodFamily, string> = {
  pipeline_classifier: "Pipeline classifier",
  joint_model: "Joint model",
  llm_prompting: "LLM prompting",
  llm_finetuning: "LLM fine-tuning",
  retrieval_augmented: "Retrieval-augmented",
  agentic: "Agentic",
  nli_entailment: "NLI / entailment",
  multimodal_model: "Multimodal model",
  dataset_benchmark: "Dataset / benchmark",
  evaluation_metric: "Evaluation metric",
  survey_position: "Survey / position",
  other: "Other",
};
export const METHOD_FAMILIES = Object.keys(METHOD_FAMILY_LABEL) as MethodFamily[];

export const PIPELINE_STAGE_LABEL: Record<PipelineStage, string> = {
  claim_detection: "Claim detection",
  claim_extraction: "Claim extraction",
  claim_decomposition: "Claim decomposition",
  evidence_retrieval: "Evidence retrieval",
  rationale_selection: "Rationale selection",
  verdict_prediction: "Verdict prediction",
  explanation: "Explanation",
  correction_revision: "Correction / revision",
  citation_verification: "Citation verification",
  attribution: "Attribution",
  dataset_construction: "Dataset construction",
  evaluation: "Evaluation",
  other: "Other",
};
export const PIPELINE_STAGES = Object.keys(PIPELINE_STAGE_LABEL) as PipelineStage[];

export const INTENT_LABEL: Record<string, string> = {
  uses_dataset: "Uses dataset", extends_method: "Extends method", compares_against: "Compares against", background: "Background",
};
export const STANCE_LABEL: Record<string, string> = { supports: "Supports", contrasts: "Contrasts", neutral: "Neutral" };

export const label = (table: Record<string, string>, key: string | null | undefined): string =>
  !key ? "" : table[key] ?? humanize(key);

/** "V4_multimodal_table_chart" -> "V4" */
export const variantCode = (key: string): string => key.match(/^V\d+/)?.[0] ?? key;

export const JUDGE_KIND = (judge: string | null | undefined): "claude" | "glm" | "other" | null =>
  !judge ? null : /^claude/i.test(judge) ? "claude" : /^glm/i.test(judge) ? "glm" : "other";
