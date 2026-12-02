#!/usr/bin/env node
// Deterministic, contract-valid DEMO data for the dashboard (SPEC section 5).
//
//   node scripts/make-fixture.mjs [outDir=public/data]
//
// Writes meta/papers/works/edges/datasets/screening.json with meta.fixture = true.
// The real exporter (`pm dashboard <topic>`) overwrites these files. graph.json is
// produced separately by scripts/layout.mjs (`npm run fixture` runs both).
//
// Everything here is synthetic: paper titles, authors, ids, links (example.org,
// DOI test prefix 10.5555) and numbers are invented. Only the "foundations" works
// are real, well-known papers (titles, years, venues), with made-up counts.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const OUT = path.resolve(process.argv[2] ?? path.join(HERE, "..", "public", "data"));

// ---------------------------------------------------------------- PRNG
function mulberry32(a) {
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const rnd = mulberry32(20261202);
const randint = (lo, hi) => lo + Math.floor(rnd() * (hi - lo + 1));
const pick = (arr) => arr[Math.floor(rnd() * arr.length)];
const chance = (p) => rnd() < p;
function sample(arr, n) {
  const a = [...arr];
  for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(rnd() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
  return a.slice(0, Math.max(0, Math.min(n, a.length)));
}
function weighted(entries) { // [[value, weight], ...]
  const total = entries.reduce((s, [, w]) => s + w, 0);
  let r = rnd() * total;
  for (const [v, w] of entries) { r -= w; if (r <= 0) return v; }
  return entries[entries.length - 1][0];
}
function hashHex(s, len = 8) {
  let h1 = 0x811c9dc5, h2 = 0x01000193;
  for (let i = 0; i < s.length; i++) { h1 = Math.imul(h1 ^ s.charCodeAt(i), 16777619); h2 = Math.imul(h2 + s.charCodeAt(i), 2246822519); }
  return ((h1 >>> 0).toString(16).padStart(8, "0") + (h2 >>> 0).toString(16).padStart(8, "0")).slice(0, len);
}
const uniq = (arr) => [...new Set(arr)];
const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 48);

// ---------------------------------------------------------------- topic
const VARIANTS = [
  { key: "V0_core_scv", label: "Core scientific claim verification", ring: 1,
    definition: "Verify a claim about scientific knowledge against scientific evidence: retrieve documents, select rationales, predict SUPPORTS / REFUTES / NOT ENOUGH INFO, optionally explain.",
    inclusion: "Verifies claims against scientific literature (any domain or modality), or introduces or evaluates on a core SCV dataset." },
  { key: "V1_evidence_retrieval", label: "Evidence retrieval and rationale selection", ring: 1,
    definition: "Retrieving, re-ranking or selecting evidence (abstracts, sentences, papers) for a claim, including claim-to-source retrieval.",
    inclusion: "Retrieves, re-ranks or selects evidence for claims; 3 if the corpus is scientific, else 1." },
  { key: "V2_biomed_health", label: "Biomedical and health claims", ring: 1,
    definition: "Verification of health, medical or clinical claims against biomedical literature or trials.",
    inclusion: "Verifies health, medical or clinical claims against biomedical literature or trials (HealthVer, PUBHEALTH, COVID-Fact, HealthFC, CliniFact)." },
  { key: "V3_climate", label: "Climate and environmental claims", ring: 1,
    definition: "Verification of climate or environmental claims against scientific evidence.",
    inclusion: "Verifies climate or environmental claims against scientific evidence (Climate-FEVER, ClimateCheck, ClimateViz)." },
  { key: "V4_multimodal_table_chart", label: "Tables, charts and figures", ring: 1,
    definition: "Claims checked against tables, charts or figures, especially those inside scientific papers.",
    inclusion: "Verifies claims against tables, charts or figures (SciTab, SciVer, MuSciClaims, SciClaimEval); 2 for generic tables or news charts." },
  { key: "V5_numerical", label: "Numerical and statistical claims", ring: 2,
    definition: "Claims whose truth depends on numbers, comparisons, intervals, statistics or temporal quantities.",
    inclusion: "Verifies numerical, quantitative or temporal claims (QuanTemp, SciClaimHunt_Num, NumEval-style numeral NLI); at least 2 even outside science." },
  { key: "V6_citation_attribution", label: "Citation verification and attribution", ring: 2,
    definition: "Whether a cited source supports the sentence that cites it; fabricated references; attribution of generated text to sources.",
    inclusion: "Checks citation support, detects fabricated references, or evaluates attribution; 3 if the claim-citation pairs are scientific." },
  { key: "V7_sci_hallucination_factuality", label: "Scientific hallucination and factuality", ring: 2,
    definition: "Detecting hallucinated or unsupported claims in generated scientific or medical text, often via atomic-claim verification.",
    inclusion: "Detects hallucinated or unsupported claims in LLM-generated scientific or medical text; 1 if general domain." },
  { key: "V8_claim_extraction_checkworthiness", label: "Claim extraction and check-worthiness", ring: 2,
    definition: "Extracting or detecting claims from papers, abstracts or science discourse, and deciding which are worth checking.",
    inclusion: "Extracts or detects claims from scholarly text (CiteWorth, NSF-SciFy, SciTweets, ClaimFlow)." },
  { key: "V9_scicomm_distortion", label: "Exaggeration and distortion in science communication", ring: 2,
    definition: "Overstatement, causal or certainty exaggeration, spin, or fallacious misrepresentation of studies.",
    inclusion: "Detects exaggeration, distortion or misrepresentation of scientific findings (SPICED, Missci, RIGOURATE)." },
  { key: "V10_llm_agentic_factchecking", label: "LLM and agentic fact-checking pipelines", ring: 3,
    definition: "Decompose, retrieve, verify and aggregate pipelines built on LLMs or agents.",
    inclusion: "Proposes an LLM or agent verification pipeline; 2 if evaluated on any SCV dataset, else 1." },
  { key: "V11_sci_nli_entailment", label: "Scientific NLI and entailment", ring: 2,
    definition: "Natural language inference and claim-evidence entailment over scientific text, plus grounding checkers used as verifiers.",
    inclusion: "Builds scientific NLI models or datasets (SciNLI, MSciNLI); 1 for generic grounding checkers (MiniCheck, AlignScore)." },
  { key: "V12_peer_review_integrity", label: "Peer review and research integrity", ring: 2,
    definition: "Checking paper claims during review, detecting errors or faulty reasoning in papers, judging claim feasibility.",
    inclusion: "Checks claims in peer review, detects scientific errors, or judges feasibility (CLAIMCHECK, CLAIM-BENCH, Matter-of-Fact); 3 if framed as claim verification." },
  { key: "V13_open_domain_transfer", label: "Open-domain benchmarks used as transfer", ring: 3,
    definition: "General fact-checking benchmarks without scientific evidence, used for transfer or comparison.",
    inclusion: "Proposes or uses FEVER, FEVEROUS, HoVer, MultiFC, AVeriTeC or TabFact without scientific evidence." },
  { key: "V14_multilingual", label: "Multilingual and cross-lingual claims", ring: 2,
    definition: "Non-English scientific or health claims, and cross-lingual claim-to-source retrieval.",
    inclusion: "Handles non-English scientific or health claims or cross-lingual retrieval; 3 if the evidence is scientific." },
];
const VKEYS = VARIANTS.map((v) => v.key);
const V = Object.fromEntries(VKEYS.map((k) => [k.split("_")[0], k])); // V.V0 -> "V0_core_scv"

const RUBRIC = `Score each candidate on three dimensions (0-3 each), then assign a final score.

D, dataset relevance
  3: introduces, or primarily evaluates on, a scientific claim verification dataset (SciFact, HealthVer, SciTab, ClimateCheck, ...).
  2: introduces or uses a variant dataset (citation verification, scientific hallucination, scientific NLI, exaggeration, peer-review claims).
  1: uses only open-domain fact-checking or factuality datasets (FEVER, AVeriTeC, TabFact, ...).
  0: none of these.

M, methodology relevance
  3: the method's task is claim -> evidence -> verdict over scientific evidence.
  2: a method for a variant task (citation checking, atomic-claim factuality in scientific or medical text, claim extraction, distortion detection).
  1: a general fact-checking, attribution or RAG-factuality method that would plausibly transfer.
  0: none of these.

F, framework/system relevance
  3: an end-to-end scientific claim verification system, agent or benchmark harness.
  2: a system for a variant task.
  1: a general fact-checking pipeline or agent.
  0: none of these.

Final score
  3 Directly on scientific claim verification: max(D, M, F) = 3 and the evidence is scientific or scholarly.
  2 Variant: sits in V1-V12 or V14 with scientific content, or a general method that reports results on at least one SCV dataset. Numerical claim verification (V5) is at least 2.
  1 Tangential: general-domain fact-checking, hallucination, attribution or NLI with a transferable method, or scientific QA/RAG without a verification step.
  0 Not relevant, including false positives on words like fever, safe, fire, cover or reproducibility.

Recency, venue tier and citing two or more core works break ties in ranking but do not change the score.`;

// ---------------------------------------------------------------- venues
// prefix = id scheme; vol = ACL Anthology volume stem; date = proceedings date
const VENUES = [
  { key: "coling-2025", label: "COLING 2025", year: 2025, family: "nlp", kind: "conference", corpus: 1610, abs: 0.99, scheme: "acl", vol: "coling", date: "2025-01-19", w: 3 },
  { key: "naacl-2025", label: "NAACL 2025", year: 2025, family: "nlp", kind: "conference", corpus: 1930, abs: 0.99, scheme: "acl", vol: "naacl", date: "2025-04-29", w: 6 },
  { key: "icml-2025", label: "ICML 2025", year: 2025, family: "ml", kind: "conference", corpus: 3340, abs: 1.0, scheme: "pmlr", pmlr: "v267", date: "2025-07-13", w: 3 },
  { key: "acl-2025", label: "ACL 2025", year: 2025, family: "nlp", kind: "conference", corpus: 3270, abs: 0.99, scheme: "acl", vol: "acl", date: "2025-07-27", w: 11 },
  { key: "sdp-2025", label: "SDP 2025", year: 2025, family: "nlp", kind: "workshop", corpus: 48, abs: 0.98, scheme: "acl", vol: "sdp", date: "2025-07-31", w: 4 },
  { key: "fever-2025", label: "FEVER 2025", year: 2025, family: "nlp", kind: "workshop", corpus: 31, abs: 1.0, scheme: "acl", vol: "fever", date: "2025-07-31", w: 3 },
  { key: "tacl-2025", label: "TACL 2025", year: 2025, family: "nlp", kind: "journal", corpus: 128, abs: 1.0, scheme: "acl", vol: "tacl", date: "2025-06-15", w: 2 },
  { key: "colm-2025", label: "COLM 2025", year: 2025, family: "ml", kind: "conference", corpus: 418, abs: 0.96, scheme: "colm", date: "2025-10-07", w: 3 },
  { key: "emnlp-2025", label: "EMNLP 2025", year: 2025, family: "nlp", kind: "conference", corpus: 3490, abs: 0.99, scheme: "acl", vol: "emnlp", date: "2025-11-04", w: 13 },
  { key: "neurips-2025", label: "NeurIPS 2025", year: 2025, family: "ml", kind: "conference", corpus: 5290, abs: 1.0, scheme: "nips", date: "2025-12-02", w: 5 },
  { key: "eacl-2026", label: "EACL 2026", year: 2026, family: "nlp", kind: "conference", corpus: 1120, abs: 0.99, scheme: "acl", vol: "eacl", date: "2026-03-24", w: 6 },
  { key: "iclr-2026", label: "ICLR 2026", year: 2026, family: "ml", kind: "conference", corpus: 4820, abs: 1.0, scheme: "iclr", date: "2026-04-23", w: 4 },
  { key: "lrec-2026", label: "LREC 2026", year: 2026, family: "nlp", kind: "conference", corpus: 1260, abs: 0.97, scheme: "acl", vol: "lrec", date: "2026-05-11", w: 6 },
  { key: "acl-2026", label: "ACL 2026", year: 2026, family: "nlp", kind: "conference", corpus: 3610, abs: 0.99, scheme: "acl", vol: "acl", date: "2026-07-05", w: 13 },
  { key: "icml-2026", label: "ICML 2026", year: 2026, family: "ml", kind: "conference", corpus: 3720, abs: 1.0, scheme: "pmlr", pmlr: "v306", date: "2026-07-12", w: 3 },
  { key: "bionlp-2026", label: "BioNLP 2026", year: 2026, family: "nlp", kind: "workshop", corpus: 74, abs: 0.97, scheme: "acl", vol: "bionlp", date: "2026-07-30", w: 3 },
  { key: "fever-2026", label: "FEVER 2026", year: 2026, family: "nlp", kind: "workshop", corpus: 36, abs: 1.0, scheme: "acl", vol: "fever", date: "2026-07-30", w: 3 },
  { key: "tacl-2026", label: "TACL 2026", year: 2026, family: "nlp", kind: "journal", corpus: 117, abs: 1.0, scheme: "acl", vol: "tacl", date: "2026-08-20", w: 2 },
  { key: "colm-2026", label: "COLM 2026", year: 2026, family: "ml", kind: "conference", corpus: 512, abs: 0.58, scheme: "colm", date: "2026-10-06", w: 3 },
  { key: "emnlp-2026", label: "EMNLP 2026", year: 2026, family: "nlp", kind: "conference", corpus: 3880, abs: 0.99, scheme: "acl", vol: "emnlp", date: "2026-11-08", w: 14 },
];
// when each venue entered the knowledge base (drives added_at / "what's new")
const INGEST_BATCH = {
  2025: ["2026-10-14", "2026-10-21"],
  2026: ["2026-10-28", "2026-11-12", "2026-11-26", "2026-12-01"],
};
function addedAtFor(v) {
  if (v.key === "emnlp-2026") return pick(["2026-11-26", "2026-12-01"]);
  if (v.key === "colm-2026") return "2026-11-12";
  return pick(INGEST_BATCH[v.year]);
}

// ---------------------------------------------------------------- vocab
const SYSTEM_NAMES = uniq(("VeriLens ClaimScope EviTrace SciProbe FactWeave ProofLine Veritas-Sci CiteSure TabTruth ChartAudit " +
  "NumCheck ClaimForge EvidenceMesh SciJudge-R AnchorCheck ReVeal-Sci MedVerity ClimaProof GridClaim PaperProbe " +
  "TraceCite FigCheck StatSense QuantiCheck AtomVerify HalluScope DistortNet SpinDetect ReviewLens IntegriCheck " +
  "PolyClaim XLingVerify SourceHop ClaimRank RationaleNet ProbeChain VeriAgent DebateCheck PlanVerify ToolCheck " +
  "SciNLI-X EntailSci ClaimGraph EviDecomp StepVerify ClaimPilot MedTrial-V ChartSleuth TableSage CiteMap").split(" "));
const NEW_DATASET_NAMES = uniq(("SciVerify-Bench ClaimProbe-Sci EviSci-2K MedClaimTrial HealthQA-Verify ClimaClaims-26 ChartClaims-Sci " +
  "TabCheck-Bio FigVerify NumSci-Claims StatClaim-1K CiteSupport-25 GhostRef-Bench SciHallu-Atoms MedAtomFact ClaimMine-NLP " +
  "CheckWorthy-Sci SpinBench-Med OverClaim-26 AgentVerify-Sci SciEntail-2 ReviewClaims-ML FeasiClaim PolySciClaims " +
  "XL-HealthClaims EviRank-Open").split(" "));

const DATASET_META = {
  // name: [domain, modality, introduced_year, aliases]
  "SciFact": ["biomedical", "text", 2020, ["SCIFACT"]],
  "SciFact-Open": ["biomedical", "text", 2022, []],
  "HealthVer": ["health", "text", 2021, []],
  "PUBHEALTH": ["health", "text", 2020, ["PubHealth"]],
  "COVID-Fact": ["health", "text", 2021, ["CovidFact"]],
  "Check-COVID": ["health", "text", 2023, []],
  "HealthFC": ["health", "text", 2024, []],
  "CliniFact": ["clinical", "text", 2025, []],
  "MedFact": ["medical", "text", 2025, []],
  "Climate-FEVER": ["climate", "text", 2020, ["CLIMATE-FEVER", "ClimateFEVER"]],
  "ClimateCheck": ["climate", "text", 2025, []],
  "ClimateViz": ["climate", "chart", 2025, []],
  "SciTab": ["computer science", "table", 2023, []],
  "SEM-TAB-FACTS": ["biomedical", "table", 2021, []],
  "ChartCheck": ["general", "chart", 2024, []],
  "SciVer": ["multi-domain", "figure", 2025, []],
  "MuSciClaims": ["multi-domain", "figure", 2025, []],
  "SciClaimEval": ["multi-domain", "table", 2026, []],
  "QuanTemp": ["general", "text", 2024, []],
  "NumEval": ["general", "text", 2024, []],
  "SciClaimHunt_Num": ["multi-domain", "text", 2025, []],
  "CiteWorth": ["multi-domain", "text", 2021, []],
  "SciCiteVal": ["multi-domain", "text", 2026, []],
  "SciHal25": ["multi-domain", "text", 2025, []],
  "SciNLI": ["computer science", "text", 2022, []],
  "MSciNLI": ["multi-domain", "text", 2024, []],
  "Missci": ["health", "text", 2024, ["MISSCI"]],
  "CLAIMCHECK": ["machine learning", "text", 2025, []],
  "Matter-of-Fact": ["materials", "text", 2025, []],
  "FEVER": ["general", "text", 2018, []],
  "FEVEROUS": ["general", "table", 2021, []],
  "AVeriTeC": ["general", "web", 2023, []],
  "HoVer": ["general", "text", 2020, []],
  "TabFact": ["general", "table", 2020, []],
  "MultiFC": ["general", "web", 2019, []],
};
const CORE_DATASETS = new Set(["SciFact", "SciFact-Open", "HealthVer", "COVID-Fact", "Check-COVID", "PUBHEALTH", "HealthFC", "CliniFact", "Climate-FEVER",
  "ClimateCheck", "SciTab", "SEM-TAB-FACTS", "SciVer", "MuSciClaims", "SciClaimEval", "ClimateViz"]);

const BY_VARIANT = {
  V0: { ds: ["SciFact", "SciFact-Open", "HealthVer", "SciVer", "Check-COVID"], methods: ["MultiVerS", "VeriSci", "ARSJoint", "VerT5erini", "ParagraphJoint"],
        family: [["llm_prompting", 3], ["joint_model", 2], ["retrieval_augmented", 3], ["dataset_benchmark", 3], ["llm_finetuning", 2]],
        stages: ["evidence_retrieval", "rationale_selection", "verdict_prediction", "explanation"], domain: ["biomed", "cs", "multi"], modality: ["abstract", "fulltext"] },
  V1: { ds: ["SciFact-Open", "SciFact", "ClimateCheck", "HealthVer"], methods: ["MultiVerS", "VerT5erini"],
        family: [["retrieval_augmented", 5], ["pipeline_classifier", 2], ["llm_prompting", 1]],
        stages: ["evidence_retrieval", "rationale_selection", "verdict_prediction"], domain: ["biomed", "climate", "multi"], modality: ["abstract", "fulltext"] },
  V2: { ds: ["HealthVer", "PUBHEALTH", "COVID-Fact", "HealthFC", "CliniFact", "MedFact", "Check-COVID"], methods: ["MultiVerS", "MiniCheck", "FActScore"],
        family: [["llm_prompting", 3], ["retrieval_augmented", 3], ["llm_finetuning", 2], ["dataset_benchmark", 2]],
        stages: ["claim_extraction", "evidence_retrieval", "verdict_prediction", "explanation"], domain: ["biomed"], modality: ["abstract", "fulltext", "kb"] },
  V3: { ds: ["Climate-FEVER", "ClimateCheck", "ClimateViz"], methods: ["MultiVerS", "RARR"],
        family: [["retrieval_augmented", 3], ["llm_prompting", 2], ["dataset_benchmark", 2]],
        stages: ["evidence_retrieval", "verdict_prediction", "explanation"], domain: ["climate"], modality: ["abstract", "chart"] },
  V4: { ds: ["SciTab", "SciVer", "MuSciClaims", "SciClaimEval", "ChartCheck", "SEM-TAB-FACTS", "ClimateViz"], methods: ["ProgramFC"],
        family: [["multimodal_model", 5], ["dataset_benchmark", 3], ["llm_prompting", 1]],
        stages: ["evidence_retrieval", "verdict_prediction", "explanation"], domain: ["cs", "multi", "biomed"], modality: ["table", "figure", "chart"] },
  V5: { ds: ["QuanTemp", "NumEval", "SciClaimHunt_Num", "SciTab"], methods: ["ProgramFC", "HiSS"],
        family: [["llm_finetuning", 3], ["llm_prompting", 3], ["dataset_benchmark", 2]],
        stages: ["claim_decomposition", "evidence_retrieval", "verdict_prediction"], domain: ["general", "multi"], modality: ["web", "table", "fulltext"] },
  V6: { ds: ["SciCiteVal", "CiteWorth", "SciFact"], methods: ["ALCE", "CiteCheck", "CiteGuard"],
        family: [["llm_prompting", 3], ["retrieval_augmented", 2], ["dataset_benchmark", 2], ["evaluation_metric", 2]],
        stages: ["citation_verification", "attribution", "evidence_retrieval"], domain: ["multi", "cs", "biomed"], modality: ["fulltext", "abstract"] },
  V7: { ds: ["SciHal25", "SciFact"], methods: ["FActScore", "VeriScore", "SAFE", "SelfCheckGPT"],
        family: [["evaluation_metric", 4], ["llm_finetuning", 2], ["llm_prompting", 2]],
        stages: ["claim_decomposition", "evidence_retrieval", "verdict_prediction", "evaluation"], domain: ["multi", "biomed"], modality: ["fulltext", "kb"] },
  V8: { ds: ["CiteWorth", "SciFact"], methods: ["ClaimFlow"],
        family: [["pipeline_classifier", 3], ["llm_prompting", 2], ["dataset_benchmark", 2]],
        stages: ["claim_detection", "claim_extraction"], domain: ["cs", "multi"], modality: ["fulltext", "abstract"] },
  V9: { ds: ["Missci", "SciFact"], methods: ["RIGOURATE"],
        family: [["llm_prompting", 3], ["dataset_benchmark", 2], ["pipeline_classifier", 1]],
        stages: ["claim_detection", "verdict_prediction", "explanation"], domain: ["biomed", "multi"], modality: ["web", "abstract"] },
  V10: { ds: ["FEVER", "AVeriTeC", "HoVer", "SciFact"], methods: ["RARR", "FacTool", "ProgramFC", "HiSS", "SAFE"],
        family: [["agentic", 5], ["retrieval_augmented", 3], ["llm_prompting", 2]],
        stages: ["claim_decomposition", "evidence_retrieval", "verdict_prediction", "correction_revision"], domain: ["general", "multi"], modality: ["web", "kb"] },
  V11: { ds: ["SciNLI", "MSciNLI", "SciFact"], methods: ["MiniCheck", "AlignScore"],
        family: [["nli_entailment", 6], ["llm_finetuning", 1]],
        stages: ["verdict_prediction", "evaluation"], domain: ["cs", "multi"], modality: ["abstract", "fulltext"] },
  V12: { ds: ["CLAIMCHECK", "Matter-of-Fact"], methods: ["FactReview"],
        family: [["llm_prompting", 3], ["agentic", 2], ["dataset_benchmark", 2]],
        stages: ["claim_extraction", "verdict_prediction", "explanation"], domain: ["cs", "materials"], modality: ["fulltext"] },
  V13: { ds: ["FEVER", "FEVEROUS", "AVeriTeC", "HoVer", "TabFact", "MultiFC"], methods: ["ProgramFC", "HiSS", "KGAT"],
        family: [["llm_prompting", 2], ["retrieval_augmented", 2], ["joint_model", 1], ["agentic", 2], ["dataset_benchmark", 1]],
        stages: ["evidence_retrieval", "verdict_prediction"], domain: ["general"], modality: ["web", "kb", "table"] },
  V14: { ds: ["HealthFC", "MedFact", "SciFact"], methods: ["MultiVerS"],
        family: [["llm_prompting", 2], ["retrieval_augmented", 2], ["dataset_benchmark", 2]],
        stages: ["evidence_retrieval", "verdict_prediction"], domain: ["biomed", "multi"], modality: ["abstract", "web"] },
};

const TITLE_TEMPLATES = {
  V0: ["{N}: Evidence-Grounded Verification of Scientific Claims", "Verifying Scientific Claims with Full-Text Evidence", "{N}: Rationale-Aware Scientific Claim Verification at Corpus Scale",
       "When Abstracts Are Not Enough: Full-Paper Scientific Fact-Checking", "Calibrated Verdicts for Scientific Claim Verification", "{N}: A Benchmark for Open-Corpus Scientific Claim Verification",
       "Do Language Models Read the Evidence? Probing Scientific Claim Verifiers", "Contrastive Claim Generation for Scientific Fact Verification", "{N}: Small Verifiers for Scientific Claims",
       "Scientific Claim Verification under Retrieval Noise", "Revisiting SciFact: Label Noise and Annotation Artefacts in Scientific Claim Verification", "{N}: Explaining Verdicts on Scientific Claims"],
  V1: ["{N}: Dense Retrieval of Scientific Evidence for Claims", "Rationale Selection with Late-Interaction Retrievers", "Claim-to-Source Retrieval across Half a Million Abstracts",
       "{N}: Re-ranking Scientific Evidence with Claim Decomposition", "Query Rewriting for Open-Domain Scientific Fact-Checking", "Evidence Sufficiency Estimation for Scientific Claims"],
  V2: ["{N}: Verifying Clinical Claims against Trial Registries", "Health Claim Verification with Retrieval-Augmented Small Models", "{N}: Fact-Checking Medical Answers of Chat Assistants",
       "Evidence-Based Verification of Public Health Claims in Social Media", "Biomedical Claim Verification with Structured Trial Evidence", "{N}: Snippet-Level Medical Fact Verification",
       "Patient Questions, Expert Evidence: Verifying Consumer Health Claims"],
  V3: ["{N}: Verifying Climate Claims against IPCC Assessment Reports", "Climate Claim Verification with Scientific Abstracts", "{N}: Detecting Misleading Climate Statistics",
       "Environmental Claim Verification for Corporate Sustainability Reports"],
  V4: ["{N}: Verifying Claims against Tables in Scientific Papers", "Chart-Grounded Scientific Claim Verification with Vision-Language Models", "{N}: Cross-Modal Claim Verification over Figures and Text",
       "Cell-Level Rationales for Table-Based Scientific Fact-Checking", "{N}: Multimodal Evidence Selection for Scientific Claims", "Program-Guided Reasoning over Scientific Tables",
       "Can Vision-Language Models Check Claims in Scientific Figures?"],
  V5: ["{N}: Numerical Claim Verification with Program Execution", "Verifying Statistical Claims in Scientific Abstracts", "{N}: Temporal and Quantitative Claim Decomposition",
       "Test-Time Reasoning for Numerical Fact-Checking", "Numeral-Aware Entailment for Quantitative Claims"],
  V6: ["{N}: Does the Cited Paper Support the Claim?", "Detecting Fabricated References in LLM-Written Literature Reviews", "{N}: Citation Faithfulness for Retrieval-Augmented Scientific Writing",
       "Auditing Citation Accuracy in Generated Related-Work Sections", "{N}: Sentence-Level Attribution for Scientific Question Answering", "Measuring Citation Hallucination across Language Models"],
  V7: ["{N}: Atomic-Claim Factuality for Scientific Summaries", "Detecting Confabulated Findings in Generated Scientific Text", "{N}: Factual Precision of Medical Long-Form Answers",
       "Hallucination Detection in Scientific Question Answering", "{N}: Claim-Level Verification for Biomedical RAG"],
  V8: ["{N}: Extracting Verifiable Claims from Research Abstracts", "Check-Worthiness Detection for Scientific Discourse", "{N}: Tracing Claims across a Research Field",
       "Claim Mining from Grant Abstracts at Scale"],
  V9: ["{N}: Detecting Exaggeration in Health Press Releases", "Fallacies That Misrepresent Scientific Studies", "{N}: Quantifying Overclaiming in Science Communication",
       "Causal Claim Strength in News about Research"],
  V10: ["{N}: An Agentic Pipeline for Claim Verification", "Planning, Searching and Verifying: Tool-Using Agents for Fact-Checking", "{N}: Reinforcement Learning for Faithful Claim Verification",
        "Decompose-then-Verify with Search-Augmented Language Models", "{N}: Multi-Agent Debate for Fact Verification", "Cost-Aware Retrieval for LLM Fact-Checkers"],
  V11: ["{N}: Natural Language Inference for Scientific Text", "Grounding Checkers as Scientific Claim Verifiers", "{N}: Robust Entailment over Long Scientific Documents"],
  V12: ["{N}: Checking Paper Claims during Peer Review", "Are LLM Reviews Grounded in the Paper?", "{N}: Detecting Errors in Published Scientific Papers",
        "Feasibility of Literature-Supported Scientific Claims", "{N}: Verifying Experimental Claims in Machine Learning Papers"],
  V13: ["{N}: Real-World Claim Verification with Web Evidence", "Revisiting FEVER: What Transfers to Real-World Claims?", "{N}: Multi-Hop Fact Verification with Question Generation",
        "Open-Weight Systems for the AVeriTeC Shared Task", "Table-Text Fact Verification with Compact Models", "{N}: Image-Text Claim Verification in the Wild"],
  V14: ["{N}: Multilingual Health Claim Verification", "Cross-Lingual Retrieval of Scientific Sources for Claims", "{N}: Verifying Scientific Claims in Low-Resource Languages"],
};

const OFFTOPIC_TITLES = [
  "Fever Onset Prediction from Wearable Sensor Streams", "Fever Phenotypes in Electronic Health Records with Temporal Transformers", "SAFE: Constrained Policy Optimization for Safe Exploration",
  "Safe Reinforcement Learning with Learned Shields", "Fire Spread Forecasting with Graph Neural Operators", "Wildfire Risk Mapping from Satellite Time Series",
  "Reproducibility of Hyperparameter Search in Deep Learning", "A Reproducibility Study of Prompt Sensitivity", "Cover Song Identification with Contrastive Audio Embeddings",
  "Mermaid: Diagram Generation from Natural Language", "Insight Extraction from Business Dashboards", "Verifying Neural Network Robustness with Branch-and-Bound",
  "Formal Verification of Smart Contracts with LLMs", "Program Verification with Language Model Invariants", "Speaker Verification under Domain Shift",
  "Claims Processing Automation for Insurance Documents", "Patent Claim Generation with Structured Decoding", "Legal Claim Classification in Court Decisions",
  "Scientific Figure Captioning with Layout-Aware Decoders", "Citation Recommendation with Graph Contrastive Learning", "Scientific Document Summarization with Discourse Graphs",
  "Retrieval-Augmented Generation for Scientific Question Answering", "Evaluating LLMs as Research Assistants", "Medical Visual Question Answering with Knowledge Graphs",
  "Clinical Note Generation from Doctor-Patient Dialogue", "Climate Downscaling with Diffusion Models", "Carbon-Aware Scheduling of Training Jobs",
  "Table Question Answering with Execution-Guided Decoding", "Chart Summarization for Accessibility", "Numerical Reasoning in Math Word Problems",
  "Long-Context Retrieval Benchmarks for LLMs", "Peer Review Score Prediction from Paper Text", "Argument Mining in Online Debates",
  "Stance Detection on Social Media with Prompted LLMs", "Hallucination Mitigation in Image Captioning", "Multilingual Machine Translation for African Languages",
  "Knowledge Editing in Large Language Models", "Instruction Tuning with Synthetic Data", "Efficient Attention for Long Sequences", "Uncertainty Calibration of LLM Answers",
];
const OFFTOPIC_SUFFIX = ["", ": A Large-Scale Study", " at Scale", " without Labels", ": Lessons from Deployment", " with Small Models", " in Low-Resource Settings"];

const FIRST = ["Amara", "Bo", "Chiara", "Dmitri", "Elif", "Farid", "Greta", "Hiro", "Ines", "Jae-won", "Kofi", "Lena", "Mateo", "Nadia", "Oskar", "Priya",
  "Quang", "Rosa", "Samir", "Tomasz", "Uma", "Vikram", "Wen", "Ximena", "Yusuf", "Zofia", "Aiko", "Bruno", "Carmen", "Dev", "Esther", "Felix",
  "Gaurav", "Hana", "Ivo", "Jonas", "Kirra", "Luca", "Maya", "Noor", "Ola", "Pavel", "Rhea", "Sven", "Tariq", "Vera", "Yara", "Ziad"];
const LAST = ["Abara", "Bergstrom", "Castellanos", "Dimitriou", "Eklund", "Fontaine", "Gruber", "Haddad", "Ishikawa", "Jovanovic", "Kowalczyk", "Lindqvist",
  "Moreau", "Nakamura", "Okafor", "Petrov", "Quintero", "Rahman", "Santos", "Tanaka", "Ueda", "Varga", "Wojcik", "Xu", "Yilmaz", "Zhou",
  "Achterberg", "Brennan", "Chaudhary", "Delacroix", "Ferreira", "Gallo", "Hoang", "Iyer", "Keller", "Lombardi", "Mensah", "Novak", "Osei",
  "Park", "Rossi", "Sato", "Tran", "Vasquez", "Weber", "Zanetti", "Mbeki", "Larsen"];
const authors = () => Array.from({ length: randint(2, 7) }, () => `${pick(FIRST)} ${pick(LAST)}`).filter((a, i, arr) => arr.indexOf(a) === i);

const FRAMEWORKS = {
  llm: ["Llama 3.1 8B", "Llama 3.3 70B", "Qwen2.5 7B", "Qwen3 32B", "GPT-4o", "GPT-4.1", "Gemma 3 27B", "Mistral 7B", "DeepSeek-R1"],
  enc: ["DeBERTa-v3-large", "RoBERTa-large", "T5-3B", "SciBERT", "PubMedBERT"],
  ret: ["BM25", "Contriever", "ColBERTv2", "SPLADE", "bge-m3", "E5-large"],
  vlm: ["Qwen2.5-VL 7B", "InternVL 2.5", "LLaVA-OneVision"],
  tool: ["LangGraph", "DSPy", "vLLM", "LoRA", "GRPO", "Pyserini"],
};

// ---------------------------------------------------------------- foundations (real works, synthetic counts)
// [key, title, year, venue, arxiv, acl_id, popularity weight, cited_by_global]
const WORKS_SRC = [
  ["W3099878876", "Fact or Fiction: Verifying Scientific Claims", 2020, "EMNLP", "2004.14974", "2020.emnlp-main.609", 19, 910],
  ["W4385573182", "SciFact-Open: Towards open-domain scientific claim verification", 2022, "Findings of EMNLP", "2210.13777", "2022.findings-emnlp.347", 16, 120],
  ["W2789566302", "FEVER: a Large-scale Dataset for Fact Extraction and VERification", 2018, "NAACL", "1803.05355", "N18-1074", 16, 3300],
  ["W4389519015", "SciTab: A Challenging Benchmark for Compositional Reasoning and Claim Verification on Scientific Tables", 2023, "EMNLP", "2305.13186", "2023.emnlp-main.483", 8, 95],
  ["W4411370230", "SciVer: Evaluating Foundation Models for Multimodal Scientific Claim Verification", 2025, "ACL", "2506.15569", "2025.acl-long.420", 8, 31],
  ["W4392903740", "ChartCheck: Explainable Fact-Checking over Real-World Chart Images", 2024, "Findings of ACL", "2311.07453", "2024.findings-acl.828", 7, 58],
  ["W4225591000", "A Survey on Automated Fact-Checking", 2022, "TACL", "2108.11896", "2022.tacl-1.11", 7, 720],
  ["W4385571124", "Scientific Fact-Checking: A Survey of Resources and Approaches", 2023, "Findings of ACL", "2305.16859", "2023.findings-acl.387", 7, 64],
  ["W3027879771", "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks", 2020, "NeurIPS", "2005.11401", null, 7, 9800],
  ["W3176913594", "COVID-Fact: Fact Extraction and Verification of Real-World Claims on COVID-19 Pandemic", 2021, "ACL", "2106.03794", "2021.acl-long.165", 6, 150],
  ["W3101449015", "Explainable Automated Fact-Checking for Public Health Claims", 2020, "EMNLP", "2010.09926", "2020.emnlp-main.623", 6, 290],
  ["W2970155530", "MultiFC: A Real-World Multi-Domain Dataset for Evidence-Based Fact Checking of Claims", 2019, "EMNLP", "1909.03242", "D19-1475", 6, 330],
  ["W3173554271", "FEVEROUS: Fact Extraction and VERification Over Unstructured and Structured information", 2021, "NeurIPS Datasets and Benchmarks", "2106.05707", null, 5, 210],
  ["W2994915912", "TabFact: A Large-scale Dataset for Table-based Fact Verification", 2020, "ICLR", "1909.02164", null, 5, 560],
  ["W4411370781", "MuSciClaims: Multimodal Scientific Claim Verification", 2025, "IJCNLP-AACL", "2506.04585", "2025.ijcnlp-long.175", 5, 12],
  ["W3183421557", "Overview and Insights from the SciVer Shared Task on Scientific Claim Verification", 2021, "SDP Workshop", "2107.08188", "2021.sdp-1.16", 4, 40],
  ["W3168090480", "SemEval-2021 Task 9: Fact Verification and Evidence Finding for Tabular Data in Scientific Documents (SEM-TAB-FACTS)", 2021, "SemEval", "2105.13995", "2021.semeval-1.39", 4, 55],
  ["W3213062150", "Evidence-based Fact-Checking of Health-related Claims", 2021, "Findings of EMNLP", null, "2021.findings-emnlp.297", 4, 95],
  ["W3103721796", "HoVer: A Dataset for Many-Hop Fact Extraction And Claim Verification", 2020, "Findings of EMNLP", "2011.03088", "2020.findings-emnlp.309", 4, 230],
  ["W4402683901", "Zero-shot Scientific Claim Verification Using LLMs and Citation Text", 2024, "SDP Workshop", null, "2024.sdp-1.25", 4, 18],
  ["W4385570882", "Check-COVID: Fact-Checking COVID-19 News Claims with Scientific Evidence", 2023, "Findings of ACL", "2305.18265", "2023.findings-acl.888", 3, 30],
  ["W4285193571", "CoVERT: A Corpus of Fact-checked Biomedical COVID-19 Tweets", 2022, "LREC", "2204.12164", "2022.lrec-1.26", 3, 35],
  ["W4392903902", "HealthFC: Verifying Health Claims with Evidence-Based Medical Fact-Checking", 2024, "LREC-COLING", "2309.08503", "2024.lrec-main.709", 3, 28],
  ["W3112213290", "CLIMATE-FEVER: A Dataset for Verification of Real-World Climate Claims", 2020, "NeurIPS Workshop (CCAI)", "2012.00614", null, 3, 260],
  ["W4404783050", "MiniCheck: Efficient Fact-Checking of LLMs on Grounding Documents", 2024, "EMNLP", "2404.10774", "2024.emnlp-main.499", 3, 140],
  ["W4389520748", "FActScore: Fine-grained Atomic Evaluation of Factual Precision in Long Form Text Generation", 2023, "EMNLP", "2305.14251", "2023.emnlp-main.741", 3, 690],
  ["W4378770560", "AVeriTeC: A Dataset for Real-world Claim Verification with Evidence from the Web", 2023, "NeurIPS Datasets and Benchmarks", "2305.13117", null, 3, 120],
  ["W4401990000", "Claim Verification in the Age of Large Language Models: A Survey", 2026, "ACL Student Research Workshop", "2408.14317", "2026.acl-srw.2", 3, 26],
  ["W4407500000", "SciClaimEval: Cross-modal Claim Verification in Scientific Papers", 2026, "LREC", "2602.07621", "2026.lrec-1.864", 3, 6],
  ["W4205530000", "MultiVerS: Improving scientific claim verification with weak supervision and full-document context", 2022, "Findings of NAACL", "2112.01640", "2022.findings-naacl.6", 3, 105],
  ["W4306820000", "ReAct: Synergizing Reasoning and Acting in Language Models", 2023, "ICLR", "2210.03629", null, 3, 4100],
  ["W3138461000", "Get Your Vitamin C! Robust Fact Verification with Contrastive Evidence", 2021, "NAACL", "2103.08541", "2021.naacl-main.52", 3, 240],
  ["W3099700000", "Dense Passage Retrieval for Open-Domain Question Answering", 2020, "EMNLP", "2004.04906", "2020.emnlp-main.550", 3, 4700],
  ["W2971000000", "Sentence-BERT: Sentence Embeddings using Siamese BERT-Networks", 2019, "EMNLP-IJCNLP", "1908.10084", "D19-1410", 3, 13000],
  ["W3206000000", "Abstract, Rationale, Stance: A Joint Model for Scientific Claim Verification", 2021, "EMNLP", "2110.15116", "2021.emnlp-main.290", 2, 60],
  ["W3095000000", "Scientific Claim Verification with VerT5erini", 2021, "LOUHI Workshop", "2010.11930", null, 2, 70],
  ["W3117000000", "A Paragraph-level Multi-task Learning Model for Scientific Fact-Verification", 2021, "SDU Workshop", "2012.14500", null, 2, 55],
  ["W4385245000", "RARR: Researching and Revising What Language Models Say, Using Language Models", 2023, "ACL", "2210.08726", "2023.acl-long.910", 2, 290],
  ["W4385570000", "Fact-Checking Complex Claims with Program-Guided Reasoning", 2023, "ACL", "2305.12744", "2023.acl-long.386", 2, 160],
  ["W4389000000", "SelfCheckGPT: Zero-Resource Black-Box Hallucination Detection for Generative Large Language Models", 2023, "EMNLP", "2303.08896", "2023.emnlp-main.557", 2, 610],
  ["W4389001000", "Enabling Large Language Models to Generate Text with Citations", 2023, "EMNLP", "2305.14627", "2023.emnlp-main.398", 2, 420],
  ["W4385571000", "AlignScore: Evaluating Factual Consistency with A Unified Alignment Function", 2023, "ACL", "2305.16739", "2023.acl-long.634", 2, 300],
  ["W4402000000", "Long-form factuality in large language models", 2024, "NeurIPS", "2403.18802", null, 2, 180],
  ["W4402001000", "The Llama 3 Herd of Models", 2024, "arXiv", "2407.21783", null, 2, 5200],
  ["W4220000000", "SciNLI: A Corpus for Natural Language Inference on Scientific Text", 2022, "ACL", "2203.06728", "2022.acl-long.511", 2, 70],
  ["W4402002000", "Missci: Reconstructing Fallacies in Misrepresented Science", 2024, "ACL", "2406.03181", "2024.acl-long.240", 2, 20],
  ["W4392000000", "QuanTemp: A real-world open-domain benchmark for fact-checking numerical claims", 2024, "SIGIR", "2403.17169", null, 2, 25],
  ["W4410000000", "CLAIMCHECK: How Grounded are LLM Critiques of Scientific Papers?", 2025, "Findings of EMNLP", "2503.21717", "2025.findings-emnlp.1185", 2, 9],
  ["W3200000000", "CiteWorth: Cite-Worthiness Detection for Improved Scientific Document Understanding", 2021, "Findings of ACL", "2105.10912", "2021.findings-acl.157", 2, 40],
  ["W4410001000", "Matter-of-Fact: A Benchmark for Verifying the Feasibility of Literature-Supported Claims in Materials Science", 2025, "EMNLP", "2506.04410", "2025.emnlp-main.203", 2, 7],
  ["W4410002000", "ClimateViz: A Benchmark for Statistical Reasoning and Fact Verification on Scientific Charts", 2025, "EMNLP", null, "2025.emnlp-main.1196", 2, 5],
  ["W4410003000", "Overview of the ClimateCheck 2025 Shared Task on Scientific Fact-Checking of Social Media Posts", 2025, "SDP Workshop", null, "2025.sdp-1.24", 2, 4],
];

// ---------------------------------------------------------------- build papers
const allIds = new Set();
const usedTitles = new Set();
const sysNames = sample(SYSTEM_NAMES, SYSTEM_NAMES.length);
let sysIdx = 0;
const nextSystem = () => sysNames[sysIdx++ % sysNames.length] + (sysIdx > sysNames.length ? `-${Math.ceil(sysIdx / sysNames.length)}` : "");
const newDatasets = sample(NEW_DATASET_NAMES, NEW_DATASET_NAMES.length);
let dsIdx = 0;

function makeId(v, tier, n, title) {
  const yy = String(v.year).slice(2);
  switch (v.scheme) {
    case "acl": {
      const vol = v.vol === "tacl" ? "tacl-1" : v.kind === "workshop" ? `${v.vol}-1` : v.vol === "lrec" ? "lrec-1"
        : tier === "findings" ? `findings-${v.vol}` : tier === "demo" ? `${v.vol}-demo` : tier === "industry" ? `${v.vol}-industry`
        : v.vol === "emnlp" || v.vol === "coling" ? `${v.vol}-main` : `${v.vol}-long`;
      return `acl:${v.year}.${vol}.${n}`;
    }
    case "pmlr": return `pmlr:${v.pmlr}/${slug(pick(LAST)).replace(/-/g, "")}${yy}${"abcdef"[n % 6]}`;
    case "nips": return `nips:${v.year}/${hashHex(title + n, 32)}`;
    case "iclr": return `iclr:${v.year}/${hashHex(title + n, 16)}`;
    case "colm": return `colm:${v.year}/${slug(title).slice(0, 40)}`;
    default: return `x:${n}`;
  }
}
function tierFor(v) {
  if (v.kind === "journal") return "journal";
  if (v.kind === "workshop") return "workshop";
  if (v.scheme !== "acl" || v.vol === "lrec" || v.vol === "coling") return "main";
  return weighted([["main", 55], ["findings", 35], ["demo", 6], ["industry", 4]]);
}
function trackFor(v, tier) {
  if (v.key.startsWith("neurips")) return pick(["Main track", "Main track", "Datasets and Benchmarks"]);
  if (v.key.startsWith("iclr") || v.key.startsWith("icml")) return pick(["Poster", "Poster", "Poster", "Oral", "Spotlight"]);
  if (v.scheme === "acl" && v.kind === "conference" && v.vol !== "lrec" && v.vol !== "coling")
    return tier === "main" ? pick(["Long Papers", "Long Papers", "Short Papers"]) : tier === "findings" ? "Findings" : tier === "demo" ? "System Demonstrations" : "Industry Track";
  return null;
}
function dateFor(v) {
  if (v.kind === "journal") return `${v.year}-${String(randint(1, v.year === 2026 ? 10 : 12)).padStart(2, "0")}-${String(randint(1, 28)).padStart(2, "0")}`;
  if (v.key === "colm-2026" && chance(0.3)) return null;
  return v.date;
}
function pickVenue(filter = () => true) {
  return weighted(VENUES.filter(filter).map((v) => [v, v.w]));
}
function titleFor(vshort) {
  for (let tries = 0; tries < 50; tries++) {
    const t = pick(TITLE_TEMPLATES[vshort]);
    const sys = t.includes("{N}") ? nextSystem() : null;
    let title = sys ? t.replace("{N}", sys) : t;
    if (usedTitles.has(title)) title = `${title}${pick([" Revisited", ": A Closer Look", " in Practice", " beyond English", " with Weak Supervision", " at Scale"])}`;
    if (!usedTitles.has(title)) { usedTitles.add(title); return { title, sys }; }
  }
  const title = `${nextSystem()}: ${VARIANTS[VKEYS.findIndex((k) => k.startsWith(vshort + "_"))].label}`;
  usedTitles.add(title);
  return { title, sys: null };
}

const SCORE_BY_VARIANT = {
  V0: [[3, 85], [2, 15]], V1: [[3, 45], [2, 45], [1, 10]], V2: [[3, 70], [2, 25], [1, 5]], V3: [[3, 70], [2, 30]], V4: [[3, 60], [2, 35], [1, 5]],
  V5: [[3, 15], [2, 75], [1, 10]], V6: [[3, 20], [2, 70], [1, 10]], V7: [[3, 10], [2, 60], [1, 30]], V8: [[2, 80], [1, 20]], V9: [[2, 85], [1, 15]],
  V10: [[2, 35], [1, 65]], V11: [[2, 50], [1, 50]], V12: [[3, 15], [2, 70], [1, 15]], V13: [[1, 90], [2, 10]], V14: [[3, 30], [2, 60], [1, 10]],
};
const PRIMARY_WEIGHTS = [["V0", 18], ["V1", 9], ["V2", 14], ["V3", 7], ["V4", 14], ["V5", 9], ["V6", 12], ["V7", 10], ["V8", 7], ["V9", 6],
  ["V10", 14], ["V11", 6], ["V12", 8], ["V13", 13], ["V14", 5]];
const RELATED = { V0: ["V1", "V4", "V2", "V10"], V1: ["V0", "V10"], V2: ["V0", "V7", "V14"], V3: ["V0", "V4", "V1"], V4: ["V0", "V5"], V5: ["V4", "V13", "V10"],
  V6: ["V7", "V12"], V7: ["V6", "V2", "V11"], V8: ["V12", "V9"], V9: ["V2", "V8"], V10: ["V13", "V1", "V0"], V11: ["V0", "V7"], V12: ["V8", "V6"],
  V13: ["V10", "V5"], V14: ["V2", "V1"] };

/** First n words of a phrase, without a dangling preposition/conjunction at the end. */
function shortPhrase(text, n) {
  const words = text.split(" ").slice(0, n);
  while (words.length > 1 && /^(a|an|and|before|by|for|in|of|on|or|over|that|the|to|with)$/.test(words.at(-1))) words.pop();
  return words.join(" ").replace(/[,;:]$/, "");
}

const FAMILY_TEXT = {
  pipeline_classifier: "a staged pipeline of fine-tuned encoders for retrieval, rationale selection and labelling",
  joint_model: "a joint encoder that predicts rationales and the verdict in a single pass over the document",
  llm_prompting: "structured prompting of instruction-tuned language models with retrieved evidence in context",
  llm_finetuning: "parameter-efficient fine-tuning of an open-weight language model on verification traces",
  retrieval_augmented: "a retrieval-augmented verifier that re-ranks candidate evidence before predicting a verdict",
  agentic: "a tool-using agent that plans sub-questions, searches, reads evidence and aggregates verdicts",
  nli_entailment: "an entailment model trained to score whether evidence sentences support or refute the claim",
  multimodal_model: "a vision-language model that reads tables and figures alongside the paper text",
  dataset_benchmark: "a new annotated benchmark with expert-written claims, evidence links and labels",
  evaluation_metric: "an evaluation protocol that decomposes text into atomic claims and verifies each one",
  survey_position: "a structured survey of datasets, methods and open problems",
  other: "a combination of retrieval, reasoning and verification components",
};
const PROBLEMS = {
  V0: "Scientific claims are often verified against a small closed corpus of abstracts, which hides how systems behave when evidence is spread across full papers.",
  V1: "Verification quality is capped by evidence retrieval: relevant abstracts are frequently missed when claims paraphrase findings or omit key entities.",
  V2: "Health claims circulating online are rarely checked against the clinical literature, and general fact-checkers mislabel claims that need trial-level evidence.",
  V3: "Climate claims mix statistics, projections and policy statements, so verifying them needs scientific sources rather than news articles.",
  V4: "Many scientific claims are supported only by tables or figures, which text-only verifiers cannot read.",
  V5: "Claims that hinge on numbers, ranges or comparisons are mislabelled by verifiers that treat them like ordinary text.",
  V6: "Generated and human-written papers cite sources that do not support the cited sentence, and such errors are hard to detect at scale.",
  V7: "Language models produce fluent scientific text that contains unsupported or invented findings.",
  V8: "Before claims can be verified they have to be found: scholarly text mixes claims with background, methods and hedging.",
  V9: "Science communication often overstates findings, turning correlations into causal claims or preliminary results into certainties.",
  V10: "Single-pass verifiers struggle with complex claims that need several retrieval steps and intermediate reasoning.",
  V11: "Entailment models trained on general text transfer poorly to scientific language and long evidence documents.",
  V12: "Reviewers and readers cannot check every claim in a paper, and automated critiques are often not grounded in the paper itself.",
  V13: "Real-world claims come with noisy web evidence, and it is unclear which techniques transfer between open-domain and scientific settings.",
  V14: "Most verification resources are English-only, leaving health and science claims in other languages unchecked.",
};
const LIMITATIONS = [
  "Evaluation is limited to English abstracts; full-text and non-English evidence are not covered.",
  "The benchmark is small, so differences of one or two points between systems are within noise.",
  "Claims were written by annotators and may be easier than claims found in the wild.",
  "Results depend on a proprietary model whose behaviour may change over time.",
  "The retrieval corpus is fixed; new publications after the snapshot date are not searchable.",
  "Label distribution is skewed towards SUPPORTS, which inflates accuracy for majority-class baselines.",
  "Figures are processed as images without access to the underlying data.",
  "Only one domain is evaluated, so generalisation to other sciences is untested.",
];
const RATIONALE = {
  3: (vl, ds) => `Directly verifies scientific claims against scientific evidence (${vl.toLowerCase()})${ds ? `, evaluated on ${ds}` : ""}.`,
  2: (vl, ds) => `Variant of scientific claim verification: ${vl.toLowerCase()}${ds ? ` with ${ds}` : ""}; scientific content but not the core claim-evidence-verdict task.`,
  1: (vl, ds) => `Tangential: ${vl.toLowerCase()} in a general domain${ds ? ` (${ds})` : ""}; the method could transfer to scientific claims.`,
  0: () => "Not about claim verification; matched the vocabulary on an unrelated sense of a keyword.",
};

const papers = [];
const tierCounter = {};
function nextNumber(v, tier) {
  const k = `${v.key}:${tier}`;
  tierCounter[k] = (tierCounter[k] ?? randint(20, 120)) + randint(3, 60);
  return tierCounter[k];
}

function judgeDims(score) {
  const top = score;
  const dims = [randint(Math.max(0, top - 2), top), randint(Math.max(0, top - 2), top), randint(Math.max(0, top - 3), top)];
  dims[randint(0, 2)] = top;
  return dims;
}

function makeKbPaper(i) {
  const prim = weighted(PRIMARY_WEIGHTS);
  const meta = BY_VARIANT[prim];
  const extra = sample(RELATED[prim], weighted([[0, 4], [1, 5], [2, 2]]));
  const vshorts = uniq([prim, ...extra]);
  const variants = vshorts.map((s) => V[s]);
  let score = weighted(SCORE_BY_VARIANT[prim]);
  const venue = pickVenue(prim === "V13" || prim === "V10" ? () => true : (v) => !(v.family === "ml" && chance(0.4)));
  const tier = tierFor(venue);
  const { title, sys } = titleFor(prim);
  const n = nextNumber(venue, tier);
  const id = makeId(venue, tier, n, title);
  if (allIds.has(id)) return null;
  allIds.add(id);
  const family = weighted(meta.family);
  const existing = sample(meta.ds, weighted([[1, 3], [2, 4], [3, 2]]));
  const introducesDataset = family === "dataset_benchmark" || chance(0.12);
  const newDs = introducesDataset && dsIdx < newDatasets.length ? newDatasets[dsIdx++] : null;
  const curated = !newDs && chance(0.15) ? pick(existing) : null;
  const sumDatasets = [
    ...(newDs ? [{ name: newDs, role: "new" }] : []),
    ...existing.filter((d) => d !== curated).map((d) => ({ name: d, role: "existing" })),
    ...(curated ? [{ name: curated, role: "curated" }] : []),
  ];
  const methods = uniq([...sample(meta.methods, randint(0, 2)), ...(sys && chance(0.6) ? [sys.replace(/-\d+$/, "")] : [])]);
  const fw = uniq([
    ...sample(FRAMEWORKS.llm, randint(family === "pipeline_classifier" || family === "joint_model" ? 0 : 1, 3)),
    ...(family === "multimodal_model" || prim === "V4" ? sample(FRAMEWORKS.vlm, randint(1, 2)) : []),
    ...(["retrieval_augmented", "agentic"].includes(family) || prim === "V1" ? sample(FRAMEWORKS.ret, randint(1, 2)) : []),
    ...(["pipeline_classifier", "joint_model", "nli_entailment"].includes(family) ? sample(FRAMEWORKS.enc, randint(1, 2)) : []),
    ...(chance(0.45) ? sample(FRAMEWORKS.tool, 1) : []),
  ]);
  const pub = dateFor(venue);
  const added = addedAtFor(venue);
  const domain = pick(meta.domain);
  const modality = pick(meta.modality);
  const vlabel = VARIANTS[VKEYS.indexOf(V[prim])].label;
  const dsText = existing.slice(0, 2).join(" and ");
  const [d, m, f] = judgeDims(score);
  const claudeJudged = chance(0.92);
  const glmScreened = chance(0.8) || !claudeJudged;
  let llmScore = null;
  if (glmScreened) {
    llmScore = chance(0.72) ? score : Math.max(0, Math.min(3, score + (chance(0.5) ? 1 : -1) * (chance(0.85) ? 1 : 2)));
  }
  if (!claudeJudged && llmScore === 0) llmScore = 1;
  if (!claudeJudged) score = llmScore;
  const finalVariants = score >= 2 ? variants : variants.slice(0, 2);
  const judgedAt = `${added}T${String(randint(8, 21)).padStart(2, "0")}:${String(randint(0, 59)).padStart(2, "0")}:00Z`;
  const glmAt = `${added}T0${randint(1, 6)}:${String(randint(10, 59)).padStart(2, "0")}:00Z`;
  const rationale = RATIONALE[score](vlabel, dsText);
  const judgment = claudeJudged
    ? { judge: "claude-opus-5-5", pass: score >= 2 && chance(0.35) ? "fulltext" : "abstract", score, variants: finalVariants, d, m, f,
        evidence_modality: modality, domain, rationale, judged_at: judgedAt }
    : { judge: "glm-5.3-flash", pass: "abstract", score, variants: finalVariants.slice(0, 1), d: null, m: null, f: null,
        evidence_modality: modality, domain, rationale: `${rationale} (pre-screen only; awaiting curated judgment)`, judged_at: glmAt };
  const llm = glmScreened
    ? { judge: "glm-5.3-flash", pass: "abstract", score: llmScore, variants: llmScore >= 1 ? sample(variants, randint(1, variants.length)) : [],
        d: null, m: null, f: null, evidence_modality: null, domain: null,
        rationale: llmScore === score ? `Matches the topic: ${vlabel.toLowerCase()}.` : llmScore > score
          ? `Looks central to claim verification (${vlabel.toLowerCase()}); scored generously from the abstract.`
          : `Mentions verification only in passing; treated as ${llmScore === 0 ? "off-topic" : "peripheral"}.`,
        judged_at: glmAt }
    : null;
  const hasSummary = score >= 2 ? chance(0.82) : chance(0.22);
  const level = score >= 2 && (venue.abs > 0.9) ? (chance(0.9) ? "fulltext" : "abstract") : "abstract";
  const abstractText = chance(venue.abs) ? buildAbstract(prim, title, sys, family, existing, newDs) : null;
  const p = {
    id, title, authors: authors(), venue_key: venue.key, venue: venue.label, year: venue.year,
    track: trackFor(venue, tier), tier, pub_date: pub,
    url: `https://example.org/papermine-fixture/${encodeURIComponent(id)}`,
    pdf_url: chance(0.85) ? `https://example.org/papermine-fixture/${encodeURIComponent(id)}.pdf` : null,
    pdf_key: chance(0.6) ? `${id.replace(/[^A-Za-z0-9._-]/g, "_")}.pdf` : null,
    doi: venue.scheme === "acl" ? `10.5555/fixture.${hashHex(id, 10)}` : null,
    arxiv: chance(0.3) ? `2699.${String(randint(10000, 99999))}` : null,
    openreview: ["iclr", "nips", "colm"].includes(venue.scheme) ? `fx${hashHex(id, 8)}` : null,
    abstract: abstractText,
    judgment, llm_judgment: llm,
    screen: {
      provisional: Math.max(1, Math.min(3, score + (chance(0.2) ? (chance(0.5) ? 1 : -1) : 0))),
      variant_hits: uniq([...variants, ...(chance(0.3) ? [pick(VKEYS)] : [])]).sort((a, b) => VKEYS.indexOf(a) - VKEYS.indexOf(b)),
      name_hits: uniq([...existing.filter(() => chance(0.7)), ...methods.filter((x) => BY_VARIANT[prim].methods.includes(x))]).sort(),
    },
    summary: null,
    datasets: [], methods, frameworks: [],
    cites: [], cited_by: [], core_refs: [],
    ref_count: chance(0.88) ? randint(18, 85) : null,
    added_at: added,
    // internal (stripped before writing)
    _prim: prim, _family: family, _sumDatasets: sumDatasets, _fw: fw, _sys: sys, _hasSummary: hasSummary, _level: level,
    _existing: existing, _newDs: newDs, _vlabel: vlabel, _i: i,
  };
  // judgment-level dataset/method mentions that the summary does not list -> role 'unknown'
  p._judgeDatasets = uniq([...existing.slice(0, 2), ...(chance(0.15) ? [pick(Object.keys(DATASET_META))] : [])]);
  return p;
}

function buildAbstract(prim, title, sys, family, existing, newDs) {
  const name = sys ?? "our approach";
  const ds = existing.join(", ");
  const s1 = PROBLEMS[prim];
  const s2 = newDs
    ? `We introduce ${newDs}, a dataset of expert-annotated claims paired with evidence, and ${sys ? `${sys}, ` : ""}a baseline built on ${FAMILY_TEXT[family]}.`
    : `We present ${name}, ${FAMILY_TEXT[family]}.`;
  const s3 = `Experiments on ${ds || "standard benchmarks"} show gains of ${randint(2, 14)}.${randint(0, 9)} points in macro-F1 over strong baselines, while ${pick([
    "using a fraction of the compute", "producing rationales that annotators prefer", "remaining robust to retrieval noise", "generalising to unseen domains",
    "halving the rate of unsupported verdicts"])}.`;
  const s4 = pick(["We release code and data.", "Our analysis shows where current models still fail.", "Error analysis points to retrieval as the main bottleneck.",
    "We discuss implications for building trustworthy verification tools.", ""]);
  return [s1, s2, s3, s4].filter(Boolean).join(" ");
}

// ~152 KB papers
for (let i = 0; papers.length < 152 && i < 400; i++) {
  const p = makeKbPaper(i);
  if (p) papers.push(p);
}

// datasets introduced in 2025 get picked up by later papers (the "rising datasets" story)
for (const intro of papers.filter((p) => p._newDs && p.year === 2025)) {
  const later = papers.filter((q) => q.year === 2026 && q !== intro && (q._prim === intro._prim || RELATED[intro._prim].includes(q._prim)));
  for (const q of sample(later, randint(1, 3))) {
    q._sumDatasets.push({ name: intro._newDs, role: "existing" });
    q._judgeDatasets.push(intro._newDs);
  }
}

// ---------------------------------------------------------------- citations
const byId = new Map(papers.map((p) => [p.id, p]));
const dateKey = (p) => p.pub_date ?? `${p.year}-12-31`;
const works = WORKS_SRC.map(([key, title, year, venue, arxiv, acl, w, gcites]) => ({
  key, title, year, venue, doi: acl ? `10.18653/v1/${acl}` : null, arxiv,
  url: arxiv ? `https://arxiv.org/abs/${arxiv}` : acl ? `https://aclanthology.org/${acl}/` : null,
  cited_by_global: gcites, kb_in_degree: 0, citing: [], key_mentions: 0, in_kb: null, _w: w,
}));
const workByKey = new Map(works.map((w) => [w.key, w]));
const WORK_AFFINITY = {
  V0: ["W3099878876", "W4385573182", "W4205530000", "W3206000000", "W3095000000", "W3117000000", "W3183421557", "W4385571124"],
  V1: ["W3099878876", "W4385573182", "W3099700000", "W2971000000", "W3027879771"],
  V2: ["W3213062150", "W3101449015", "W3176913594", "W4385570882", "W4285193571", "W4392903902"],
  V3: ["W3112213290", "W4410003000", "W4410002000"],
  V4: ["W4389519015", "W4411370230", "W4392903740", "W2994915912", "W3168090480", "W4411370781", "W4407500000"],
  V5: ["W4392000000", "W4389519015", "W4385570000"],
  V6: ["W4389001000", "W3200000000", "W4402683901"],
  V7: ["W4389520748", "W4389000000", "W4402000000", "W4404783050"],
  V8: ["W3200000000", "W4385571124"],
  V9: ["W4402002000", "W3101449015"],
  V10: ["W4385245000", "W4385570000", "W4306820000", "W4402000000", "W4402001000", "W3027879771"],
  V11: ["W4220000000", "W4404783050", "W4385571000", "W3138461000"],
  V12: ["W4410000000", "W4410001000"],
  V13: ["W2789566302", "W3173554271", "W3103721796", "W4378770560", "W2970155530", "W3138461000"],
  V14: ["W4392903902", "W3099878876"],
};
const GENERIC = ["W2789566302", "W4225591000", "W4385571124", "W3027879771", "W3099878876", "W4401990000", "W2971000000", "W4402001000"];

const refEdges = new Map(); // `${s}\u0000${t}` -> edge
function addEdge(s, t) {
  const k = `${s}\u0000${t}`;
  if (!refEdges.has(k)) refEdges.set(k, { s, t, kind: "cites", intent: null, stance: null, key: false });
  return refEdges.get(k);
}
for (const p of papers) {
  const aff = WORK_AFFINITY[p._prim];
  const n = p.judgment.score >= 2 ? randint(3, 8) : randint(0, 3);
  const pool = uniq([...aff, ...aff, ...sample(GENERIC, 2)]);
  const chosen = uniq(sample(pool, n).concat(p.judgment.score === 3 && chance(0.7) ? ["W3099878876"] : []));
  for (const key of chosen) {
    const w = workByKey.get(key);
    if (!w || (w.year ?? 0) > p.year) continue;
    p.core_refs.push(key);
  }
}
// KB -> KB citations: later papers cite earlier ones, preferring shared variants
const sortedByDate = [...papers].sort((a, b) => dateKey(a).localeCompare(dateKey(b)) || a.id.localeCompare(b.id));
for (let i = 0; i < sortedByDate.length; i++) {
  const p = sortedByDate[i];
  const earlier = sortedByDate.slice(0, i).filter((q) => dateKey(q) < dateKey(p) && q.judgment.score >= 1);
  if (!earlier.length) continue;
  const related = earlier.filter((q) => q.judgment.variants.some((v) => p.judgment.variants.includes(v)));
  const want = p.judgment.score >= 2 ? weighted([[0, 2], [1, 3], [2, 3], [3, 2], [4, 1]]) : weighted([[0, 6], [1, 2]]);
  const picks = uniq([...sample(related, Math.ceil(want * 0.8)), ...sample(earlier, want > 2 ? 1 : 0)]).slice(0, want);
  for (const q of picks) { p.cites.push(q.id); q.cited_by.push(p.id); }
}
// a few highly cited early KB papers -> "in_kb" works (they are their own foundations)
const kbWorks = papers
  .filter((p) => p.cited_by.filter((c) => byId.get(c).judgment.score >= 2).length >= 3 && p.judgment.score >= 2)
  .sort((a, b) => b.cited_by.length - a.cited_by.length || a.id.localeCompare(b.id))
  .slice(0, 8);
for (const p of kbWorks) {
  const key = `W46${String(parseInt(hashHex(p.id, 8), 16) % 1e8).padStart(8, "0")}`;
  const w = { key, title: p.title, year: p.year, venue: p.venue, doi: p.doi, arxiv: p.arxiv, url: p.url, cited_by_global: randint(3, 40),
    kb_in_degree: 0, citing: [], key_mentions: 0, in_kb: p.id, _w: 0 };
  works.push(w); workByKey.set(key, w);
  for (const c of p.cited_by) byId.get(c).core_refs.push(key);
}

// ---------------------------------------------------------------- summaries + key references
const INTENT_WHY = {
  uses_dataset: (t) => `Uses its data for evaluation (${t}).`,
  extends_method: (t) => `Builds directly on its method (${t}).`,
  compares_against: (t) => `Main baseline the paper compares against (${t}).`,
  background: (t) => `Cited as background for the task definition (${t}).`,
};
const shortTitle = (t) => (t.length > 60 ? `${t.slice(0, 57).trimEnd()}...` : t);
for (const p of papers) {
  // key references: subset of core refs + cited KB papers
  const refCands = [
    ...p.core_refs.map((k) => ({ work: workByKey.get(k) })),
    ...p.cites.filter((c) => !kbWorks.some((kw) => kw.id === c)).map((c) => ({ paper: byId.get(c) })),
  ];
  const keyRefs = p._hasSummary ? sample(refCands, Math.min(refCands.length, randint(2, 6))) : [];
  const key_references = keyRefs.map((r) => {
    const intent = r.work && Object.keys(DATASET_META).some((d) => r.work.title.includes(d.split("-")[0]) && chance(0.5)) ? "uses_dataset"
      : weighted([["extends_method", 3], ["compares_against", 3], ["background", 3], ["uses_dataset", 2]]);
    const stance = weighted([["supports", 4], ["neutral", 5], ["contrasts", 2]]);
    const target = r.work ?? r.paper;
    const workKey = r.work ? r.work.key : null;
    const paperId = r.paper ? r.paper.id : r.work?.in_kb ?? null;
    // the exporter maps key references onto edges: flag them
    const t = paperId ?? workKey;
    const e = addEdge(p.id, t);
    e.key = true; e.intent = intent; e.stance = stance;
    if (r.work) r.work.key_mentions += 1;
    return { title: target.title, year: target.year ?? null, why: INTENT_WHY[intent](shortTitle(target.title)), intent, stance, work_key: workKey, paper_id: paperId };
  });
  if (p._hasSummary) {
    const name = p._sys ?? "The proposed system";
    const stages = uniq(sample(BY_VARIANT[p._prim].stages, randint(1, 3)).concat(p._newDs ? ["dataset_construction"] : []).concat(p._family === "evaluation_metric" ? ["evaluation"] : []));
    const ds0 = p._existing[0] ?? "the benchmark";
    const delta = `${randint(2, 15)}.${randint(0, 9)}`;
    p.summary = {
      model: "glm-5.3-flash", level: p._level,
      created_at: `${p.added_at}T${String(randint(10, 23)).padStart(2, "0")}:${String(randint(0, 59)).padStart(2, "0")}:00Z`,
      tldr: `${name.replace(/^The proposed system$/, "This paper")} ${p._newDs ? `introduces ${p._newDs} and` : "uses"} ${shortPhrase(FAMILY_TEXT[p._family], 7)} for ${p._vlabel.toLowerCase()}, improving over prior work on ${ds0}.`,
      problem: PROBLEMS[p._prim],
      contribution: `${p._newDs ? `A new dataset, ${p._newDs}, with claim-level evidence annotations. ` : ""}${p._sys ? `${p._sys}, ` : "A method based on "}${FAMILY_TEXT[p._family]}. An analysis of where verification fails, relating the work to ${p._vlabel.toLowerCase()}.`,
      methodology: `The approach uses ${FAMILY_TEXT[p._family]}. ${p._fw.length ? `Experiments use ${p._fw.slice(0, 3).join(", ")}.` : ""} Evaluation follows the standard ${p._existing.join(", ") || "benchmark"} protocol with label accuracy and macro-F1${p._prim === "V1" ? ", plus recall@k for retrieval" : ""}.`,
      method_family: p._family, pipeline_stages: stages, frameworks: p._fw,
      datasets: p._sumDatasets.map((d) => ({ name: d.name, role: d.role,
        domain: DATASET_META[d.name]?.[0] ?? (d.role === "new" ? p.judgment.domain : null),
        modality: DATASET_META[d.name]?.[1] ?? (d.role === "new" ? p.judgment.evidence_modality : null),
        notes: d.role === "new" ? `${randint(1, 40) * 100} claims; ${pick(["expert", "crowd", "LLM-assisted, expert-checked"])} annotation.` : d.role === "curated" ? "Re-annotated subset with corrected labels." : null })),
      results: `On ${ds0}, ${p._sys ?? "the method"} improves macro-F1 by ${delta} points over the strongest baseline; ${pick(["gains are largest for REFUTES claims", "errors concentrate on claims that need several evidence sentences", "smaller open models close most of the gap to proprietary ones", "rationale quality improves alongside verdict accuracy"])}.`,
      limitations: sample(LIMITATIONS, 2).join(" "),
      key_references,
    };
  }
}
// plain citation edges (no key flag) for everything not already a key reference
for (const p of papers) {
  for (const k of p.core_refs) { const w = workByKey.get(k); addEdge(p.id, w.in_kb ?? w.key); }
  for (const c of p.cites) addEdge(p.id, c);
}
// work in-degree / citing
for (const e of refEdges.values()) {
  const w = workByKey.get(e.t) ?? works.find((x) => x.in_kb === e.t);
  if (w && !w.citing.includes(e.s)) w.citing.push(e.s);
}
for (const w of works) { w.citing.sort(); w.kb_in_degree = w.citing.length; }
// keep "core" works only (in-degree >= 3, or >= 2 with a key mention), cap 200
const coreWorks = works
  .filter((w) => w.kb_in_degree >= 3 || (w.kb_in_degree >= 2 && w.key_mentions > 0))
  .sort((a, b) => b.kb_in_degree - a.kb_in_degree || (b.cited_by_global ?? 0) - (a.cited_by_global ?? 0) || a.key.localeCompare(b.key))
  .slice(0, 200);
const coreKeys = new Set(coreWorks.map((w) => w.key));
const coreKbTargets = new Set(coreWorks.filter((w) => w.in_kb).map((w) => w.in_kb));
const paperIds = new Set(papers.map((p) => p.id));
const edges = [...refEdges.values()]
  .filter((e) => paperIds.has(e.s) && (paperIds.has(e.t) || coreKeys.has(e.t)))
  .sort((a, b) => a.s.localeCompare(b.s) || a.t.localeCompare(b.t));
for (const p of papers) {
  p.core_refs = uniq(p.core_refs.filter((k) => coreKeys.has(k))).sort();
  p.cites = uniq(p.cites).sort();
  p.cited_by = uniq(p.cited_by).sort();
  if (p.summary) for (const r of p.summary.key_references) if (r.work_key && !coreKeys.has(r.work_key)) r.work_key = null;
}
void coreKbTargets;

// ---------------------------------------------------------------- datasets per paper + registry
for (const p of papers) {
  const uses = new Map();
  if (p.summary) for (const d of p.summary.datasets) uses.set(d.name, d.role);
  for (const n of p._judgeDatasets) if (!uses.has(n)) uses.set(n, "unknown");
  p.datasets = [...uses].map(([name, role]) => ({ name, role }));
  p.frameworks = uniq([...(p.summary?.frameworks ?? []), ...(p.judgment.judge.startsWith("claude") && chance(0.3) ? sample(FRAMEWORKS.llm, 1) : [])]);
}
const registry = new Map();
for (const p of papers) {
  for (const d of p.datasets) {
    if (!registry.has(d.name)) {
      const m = DATASET_META[d.name];
      registry.set(d.name, { name: d.name, aliases: m?.[3] ?? [], new_in: [], existing_in: [], curated_in: [], unknown_in: [],
        domain: m?.[0] ?? null, modality: m?.[1] ?? null, first_year: m?.[2] ?? null, core: CORE_DATASETS.has(d.name) });
    }
    registry.get(d.name)[`${d.role}_in`].push(p.id);
  }
}
for (const e of registry.values()) {
  for (const k of ["new_in", "existing_in", "curated_in", "unknown_in"]) e[k] = uniq(e[k]).sort();
  if (e.first_year === null) {
    const yrs = [...e.new_in, ...e.existing_in, ...e.curated_in, ...e.unknown_in].map((id) => byId.get(id).year);
    e.first_year = yrs.length ? Math.min(...yrs) : null;
    const intro = e.new_in.map((id) => byId.get(id))[0];
    if (intro?.summary) { const sd = intro.summary.datasets.find((x) => x.name === e.name); e.domain = sd?.domain ?? null; e.modality = sd?.modality ?? null; }
  }
}
const usage = (e) => e.new_in.length + e.existing_in.length + e.curated_in.length + e.unknown_in.length;
const datasets = [...registry.values()].sort((a, b) => usage(b) - usage(a) || a.name.localeCompare(b.name));

// ---------------------------------------------------------------- screening rows (incl. score 0 and unjudged)
const screening = papers.map((p) => ({
  id: p.id, title: p.title, venue_key: p.venue_key, year: p.year, provisional: p.screen.provisional, variant_hits: p.screen.variant_hits,
  llm_score: p.llm_judgment?.score ?? null, score: p.judgment.score, judge: p.judgment.judge, rationale: p.judgment.rationale,
}));
const usedOff = new Set();
function offTitle() {
  for (;;) {
    const t = `${pick(OFFTOPIC_TITLES)}${pick(OFFTOPIC_SUFFIX)}`;
    if (!usedOff.has(t) && !usedTitles.has(t)) { usedOff.add(t); return t; }
  }
}
const FALSE_HITS = [["V2_biomed_health"], ["V13_open_domain_transfer"], ["V12_peer_review_integrity"], ["V10_llm_agentic_factchecking"], ["V4_multimodal_table_chart"],
  ["V9_scicomm_distortion"], ["V6_citation_attribution"], ["V7_sci_hallucination_factuality"], ["V1_evidence_retrieval"]];
for (let i = 0; i < 150; i++) {
  const v = pickVenue();
  const tier = tierFor(v);
  const title = offTitle();
  const id = makeId(v, tier, nextNumber(v, tier), title);
  if (allIds.has(id)) continue;
  allIds.add(id);
  const kind = weighted([["zero", 70], ["unjudged", 20], ["glm-zero", 10]]);
  const hits = pick(FALSE_HITS);
  const prov = chance(0.75) ? 1 : 2;
  if (kind === "zero") {
    const llm = chance(0.7) ? (chance(0.8) ? 0 : 1) : null;
    screening.push({ id, title, venue_key: v.key, year: v.year, provisional: prov, variant_hits: hits, llm_score: llm, score: 0, judge: "claude-opus-5-5",
      rationale: pick(["Not about claim verification; matched the vocabulary on an unrelated sense of a keyword.",
        `Uses "${pick(["fever", "safe", "fire", "cover", "verification", "reproducibility", "insight"])}" in an unrelated sense; no claims are verified against evidence.`,
        "Scientific QA or summarisation without any verification step.", "Verification of programs or models, not of claims."]) });
  } else if (kind === "glm-zero") {
    screening.push({ id, title, venue_key: v.key, year: v.year, provisional: prov, variant_hits: hits, llm_score: 0, score: 0, judge: "glm-5.3-flash",
      rationale: "Pre-screen: unrelated to claim verification." });
  } else {
    screening.push({ id, title, venue_key: v.key, year: v.year, provisional: prov, variant_hits: hits, llm_score: null, score: null, judge: null, rationale: null });
  }
}
screening.sort((a, b) => (b.score ?? -1) - (a.score ?? -1) || b.provisional - a.provisional || a.id.localeCompare(b.id));

// ---------------------------------------------------------------- order + strip internals
papers.sort((a, b) => b.judgment.score - a.judgment.score || (b.pub_date ?? "").localeCompare(a.pub_date ?? "") || a.id.localeCompare(b.id));
const PAPER_KEYS = ["id", "title", "authors", "venue_key", "venue", "year", "track", "tier", "pub_date", "url", "pdf_url", "pdf_key", "doi", "arxiv", "openreview",
  "abstract", "judgment", "llm_judgment", "screen", "summary", "datasets", "methods", "frameworks", "cites", "cited_by", "core_refs", "ref_count", "added_at"];
const outPapers = papers.map((p) => Object.fromEntries(PAPER_KEYS.map((k) => [k, p[k]])));
const WORK_KEYS = ["key", "title", "year", "venue", "doi", "arxiv", "url", "cited_by_global", "kb_in_degree", "citing", "key_mentions", "in_kb"];
const outWorks = coreWorks.map((w) => Object.fromEntries(WORK_KEYS.map((k) => [k, w[k]])));

// ---------------------------------------------------------------- meta
const count = (s) => papers.filter((p) => p.judgment.score === s).length;
const venuesStats = VENUES.map((v) => {
  const rows = screening.filter((r) => r.venue_key === v.key);
  return { key: v.key, label: v.label, year: v.year, family: v.family, kind: v.kind, papers: v.corpus, with_abstract: Math.round(v.corpus * v.abs),
    candidates: rows.length, relevant: rows.filter((r) => (r.score ?? 0) >= 2).length, tangential: rows.filter((r) => r.score === 1).length };
}).sort((a, b) => a.year - b.year || a.label.localeCompare(b.label));
const corpus = VENUES.reduce((s, v) => s + v.corpus, 0);
const relevant = count(3) + count(2);
const summarized = papers.filter((p) => p.summary).length;
const meta = {
  schema: 1,
  generated_at: "2026-12-02T09:00:00Z",
  fixture: true,
  topic: {
    key: "claim-verification",
    label: "Scientific claim verification",
    description: "Checking claims about scientific knowledge against scientific evidence: retrieve papers or passages, select rationales, predict SUPPORTS, REFUTES or NOT ENOUGH INFO, and explain the verdict. Includes 14 adjacent variants, from tables and charts to citation faithfulness.",
    rubric: RUBRIC,
    variants: VARIANTS,
  },
  models: { summarizer: "glm-5.3-flash", screener: "glm-5.3-flash", judge: "claude-opus-5-5" },
  counts: {
    corpus, venues: VENUES.length, candidates: screening.length,
    llm_screened: screening.filter((r) => r.llm_score !== null).length,
    judged: screening.filter((r) => r.score !== null).length,
    score3: count(3), score2: count(2), score1: count(1), summarized, core_works: outWorks.length, edges: edges.length,
  },
  funnel: [
    { stage: "Corpus", count: corpus, note: `${VENUES.length} venue editions, 2025-2026` },
    { stage: "Keyword candidates", count: screening.length, note: "FTS5 recall over titles and abstracts, 15 variant vocabularies" },
    { stage: "glm pre-screened", count: screening.filter((r) => r.llm_score !== null).length, note: "glm-5.3-flash, abstract only" },
    { stage: "Judged", count: screening.filter((r) => r.score !== null).length, note: "Final relevance score 0-3" },
    { stage: "Relevant (score 2-3)", count: relevant },
    { stage: "PDF fetched", count: relevant - randint(2, 6), note: "From the venue; not re-hosted" },
    { stage: "Summarized", count: summarized, note: "Full-paper structured summary" },
    { stage: "Citations resolved", count: relevant - randint(5, 12), note: "OpenAlex, Semantic Scholar fallback" },
  ],
  venues: venuesStats,
};

// ---------------------------------------------------------------- write
fs.mkdirSync(OUT, { recursive: true });
const write = (name, obj) => fs.writeFileSync(path.join(OUT, name), JSON.stringify(obj) + "\n");
write("meta.json", meta);
write("papers.json", outPapers);
write("works.json", outWorks);
write("edges.json", edges);
write("datasets.json", datasets);
write("screening.json", screening);
console.log(`fixture -> ${path.relative(process.cwd(), OUT) || "."}:`, JSON.stringify({ papers: outPapers.length, score3: meta.counts.score3, score2: meta.counts.score2,
  score1: meta.counts.score1, summarized, works: outWorks.length, edges: edges.length, datasets: datasets.length, screening: screening.length }));
