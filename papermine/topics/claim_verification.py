"""Topic: scientific claim verification (SCV).

Recall-oriented FTS5 screening vocabulary, variant metadata, the 0-3 relevance
rubric and OpenReview search terms. Ported from the research notes
(``claim-verification_vocab.py`` + ``claim-verification.md`` §1.2, §5, §6.1).

The FTS5 rules below were verified empirically on SQLite 3.51 with
``tokenize='porter unicode61'`` (the ``corpus_fts`` tokenizer):

* hyphens split tokens: ``"fact-checking"`` == ``"fact checking"``; but
  ``multimodal`` != ``"multi modal"`` -> list both forms;
* porter stems: verify/verifying/verified/verification all match ``verif*``;
  but ``hallucinat*`` / ``exaggerat*`` / ``confabulat*`` match NOTHING (the
  stems are ``hallucin`` / ``exagger`` / ``confabul``) -> use the short prefixes;
* porter can collapse a name onto an ordinary word (``feverous`` -> ``fever``,
  ``rigourate`` -> ``rigour``) -> such names need the claim/fact ``CONTEXT``;
* a ``*`` inside quotes is literal: write ``"not enough info" *``, never
  ``"not enough info*"``;
* ``NEAR(a* b* c*, N)`` is order-free and accepts prefix tokens; a bare
  ``NEAR`` keyword is NOT an operator (silently treated as a word);
* always double-quote multiword phrases and anything containing ``-``, ``:``,
  ``.`` or ``+``.

A topic module is pure data + three small functions (see
:mod:`papermine.topics` for the interface); add a second topic by writing a
sibling module with the same names.
"""

from __future__ import annotations

import re
from typing import Iterable

KEY = "claim-verification"
LABEL = "Scientific claim verification"
DESCRIPTION = (
    "Scientific claim verification (SCV) decides whether a claim about scientific "
    "knowledge is SUPPORTED, REFUTED or NOT ENOUGH INFO, judged against scientific "
    "evidence: abstracts, full text, tables, figures or charts. It usually also "
    "requires retrieving that evidence and selecting rationales (the canonical "
    "formulation is SciFact, Wadden et al., EMNLP 2020). The knowledge base also "
    "tracks 14 adjacent variants: evidence retrieval, biomedical/health, climate, "
    "multimodal (tables/charts/figures) and numerical claims; citation verification "
    "and attribution, scientific hallucination, claim extraction, distortion in "
    "science communication, peer review and integrity, multilingual claims; and the "
    "general LLM fact-checking, NLI and open-domain benchmarks that transfer to SCV."
)

# --------------------------------------------------------------------------- FTS5 vocabulary
SCI = ("(scien* OR scholar* OR biomed* OR medic* OR clinic* OR health* OR climat* OR "
       "\"research paper\" OR \"research papers\" OR literature OR pubmed OR arxiv)")

# Claim/fact context required next to words that are also ordinary English/medical words.
CONTEXT = '(claim* OR "fact check" * OR "fact verification" OR verif* OR factual*)'

# Porter collapses two bare names onto ordinary words (verified with fts5vocab):
# 'feverous' -> 'fever' (the symptom) and 'rigourate' -> 'rigour'. Like the
# AMBIGUOUS names they only count with a claim/fact CONTEXT (deviation from the
# research vocab, which listed them bare; the term count stays 254).
FEVEROUS_TERM = "feverous AND " + CONTEXT
RIGOURATE_TERM = "rigourate AND " + CONTEXT

VARIANTS: dict[str, list[str]] = {
    "V0_core_scv": [
        '"scientific claim verification"', '"scientific fact checking"', '"scientific fact verification"',
        '"science fact checking"', '"scientific fact checker"', '"scientific misinformation"',
        'NEAR(scien* claim* verif*, 6)', 'NEAR(scien* claim* "fact check" *, 6)', 'NEAR(scien* claim* evidence*, 4)',
        '"verifying scientific claims"', '"evidence based fact checking"', '"claim verification" AND ' + SCI,
        'scifact', 'multivers', 'verisci', 'sciver',
    ],
    "V1_evidence_retrieval": [
        '"rationale selection"', '"abstract retrieval"', '"evidence retrieval" AND (claim* OR fact*)',
        '"evidence selection" AND (claim* OR fact*)',
        '"sentence selection" AND (claim* OR fact*)', '"open domain scientific"', '"claim source retrieval"',
        '"scientific web discourse"',
        'NEAR(claim* evidence* retriev*, 5)', 'NEAR(claim* corrobor* refut*, 6)', '"stance detection" AND ' + SCI,
        '"implicit scientific reference"', 'NEAR(claim* "full text", 6)',
    ],
    "V2_biomed_health": [
        '"health claim"', '"health claims"', '"medical claim"', '"medical claims"', '"biomedical claim"',
        '"biomedical claims"',
        '"clinical claim"', '"clinical claims"', '"medical fact checking"', '"health fact checking"',
        '"health misinformation"',
        '"medical misinformation"', '"covid 19 claims"', 'NEAR(covid* claim* verif*, 8)', '"public health claims"',
        'NEAR(medic* "fact verification", 5)', 'healthver', 'pubhealth', 'healthfc', 'clinifact', 'medfact',
        '"covid fact"', '"check covid"',
    ],
    "V3_climate": [
        '"climate claims"', '"climate claim"', '"climate change claims"', '"climate fever"', 'climatecheck',
        'climateviz',
        '"climate misinformation"', '"climate disinformation"', 'NEAR(climat* claim* verif*, 8)',
        'NEAR(climat* "fact check" *, 6)',
        '"environmental claims"', '"greenwashing"',
    ],
    "V4_multimodal_table_chart": [
        '"table based fact verification"', '"table fact verification"', '"tabular fact verification"',
        'NEAR(table* claim* verif*, 6)',
        'NEAR(chart* claim* verif*, 6)', 'NEAR(chart* "fact check" *, 5)', 'NEAR(figure* claim* verif*, 6)',
        '"multimodal scientific claim"', '"multi modal scientific claim"', '"cross modal claim verification"',
        '"multimodal claim verification"', '"multimodal fact checking"', '"multi modal fact checking"',
        'scitab', 'chartcheck', 'musciclaims', 'sciclaimeval', '"m2 verify"', '"sem tab facts"', 'tabfact',
        FEVEROUS_TERM,
    ],
    "V5_numerical": [
        '"numerical claim"', '"numerical claims"', '"numeric claims"', '"quantitative claims"',
        '"statistical claims"',
        '"numerical fact checking"', '"numerical reasoning" AND claim*', 'NEAR(numer* claim* verif*, 6)',
        'NEAR(numer* "fact check" *, 5)',
        '"temporal claims"', 'quantemp', 'numeval', '"numeral aware"', 'numtemp', '"sciclaimhunt num"',
        '"statistical fact checking"',
    ],
    "V6_citation_attribution": [
        '"citation verification"', '"citation faithfulness"', '"citation accuracy"', '"citation hallucination"',
        '"citation hallucinations"',
        '"hallucinated citations"', '"hallucinated references"', '"fabricated references"',
        '"fabricated citations"',
        '"reference hallucination"', '"claim citation"', '"citation text"', 'citanc*', '"attribution evaluation"',
        '"source attribution"',
        '"attributed text generation"', '"generate text with citations"', '"cited evidence"',
        '"unsupported citations"', '"citation fidelity"', '"ghost citations"', '"unsupported claims"',
        '"citation integrity"',
        'NEAR(citation* claim* support*, 6)', 'citeaudit', 'ghostcite', 'citecheck', 'citeguard', 'scicite*',
        'scitance', 'alce',
    ],
    "V7_sci_hallucination_factuality": [
        'NEAR(hallucin* scien*, 4)', '"scientific hallucination"', '"scientific confabulation"',
        'NEAR(confabul* scien*, 5)',
        '"long form factuality"', '"factual precision"', '"atomic facts"', '"atomic claims"',
        '"claim decomposition"',
        '"factuality evaluation"', 'factscore', 'veriscore', 'medscore', 'sciHal*', 'scihallu',
        '"claim smoothing"', 'openscholar', 'paperqa*',
    ],
    "V8_claim_extraction_checkworthiness": [
        '"claim extraction"', '"claim detection"', '"check worthiness"', '"check worthy"', '"cite worthiness"',
        'citeworth',
        '"scientific claims extraction"', 'NEAR(extract* scien* claim*, 6)', '"claim identification"',
        '"claim mining"',
        '"argument mining" AND ' + SCI, '"scientific discourse"', 'scitweets', '"claim relation"', 'claimflow',
        '"nsf scify"',
    ],
    "V9_scicomm_distortion": [
        'exagger*', '"overstatement"', '"overclaiming"', '"spin" AND ' + SCI, '"science communication"',
        '"press release"', '"press releases"',
        '"science journalism"', '"information change"', '"misrepresented science"', 'misrepres* AND ' + SCI,
        'fallac* AND ' + SCI,
        'missci*', RIGOURATE_TERM, 'NEAR(distort* scien*, 6)', '"causal claim strength"',
        '"correlation to causation"',
    ],
    "V10_llm_agentic_factchecking": [
        '"fact checking pipeline"', '"automated fact checking"', '"automatic fact checking"',
        '"retrieval augmented fact checking"',
        '"agentic fact checking"', 'NEAR(agent* "fact check" *, 4)', 'NEAR(agent* claim* verif*, 5)',
        '"claim verification" AND llm*',
        'NEAR(llm* claim* verif*, 5)', '"fact verification" AND (llm* OR "large language model" *)', 'rarr',
        'factool', 'programfc',
        '"program guided"', '"iterative retrieval and verification"', '"veri r1"', 'mermaid AND claim*',
        '"search augmented factuality"',
    ],
    "V11_sci_nli_entailment": [
        'scinli', 'mscinli', '"scientific natural language inference"', '"scientific nli"',
        'NEAR(entail* claim* evidence*, 6)',
        '"factual consistency"', 'minicheck', 'alignscore', '"grounding documents"', '"nli model" *',
        '"support refute"', '"not enough info" *',
    ],
    "V12_peer_review_integrity": [
        'NEAR(peer review* claim*, 6)', 'NEAR(hallucin* "peer review" *, 6)', 'claimcheck', '"claim bench"',
        'factreview', 'peerispect', '"research integrity"',
        '"scientific integrity"', '"error detection" AND (paper* OR scien*)', '"scientific errors"',
        '"faulty reasoning"', 'NEAR(reproduc* claim*, 8)',
        '"reproducibility" AND (paper* OR scien*) AND (verif* OR audit*)',
        '"feasibility" AND claim*', '"matter of fact"', 'sfbench', '"infeasible claims"',
        'NEAR(review* weak* claim*, 8)',
    ],
    "V13_open_domain_transfer": [
        'averitec', 'averimatec', '"fact extraction and verification"', 'NEAR(fever dataset*, 5)',
        'NEAR(fever claim*, 5)',
        '"real world claims"', '"real world claim verification"', 'multifc', 'hover AND claim*',
        'liar AND claim*',
        '"claim verification"', '"fact verification"', '"fact checking"',
    ],
    "V14_multilingual": [
        'NEAR(multilingual claim*, 6)', 'NEAR(cross lingual claim*, 6)', 'NEAR(multilingual "fact check" *, 6)',
        'NEAR(multilingual scien* claim*, 10)', '"low resource" AND "fact check" *', 'checkthat', 'claim2source',
        'hindisciverify',
        '"german" AND "health claims"', '"chinese" AND "fact check" *',
    ],
}

DATASETS: list[str] = [
    "FEVER", "FEVEROUS", "AVeriTeC", "AVerImaTeC", "TabFact", "MultiFC", "HoVer", "SciFact", "SciFact-Open",
    "SCIVER shared task", "HealthVer", "PUBHEALTH", "PubHealthTab", "COVID-Fact", "CoVERT", "Check-COVID",
    "HealthFC", "CliniFact", "MedFact", "MedSNIP", "Climate-FEVER", "ClimateCheck", "ClimateViz",
    "SEM-TAB-FACTS", "SciTab", "ChartCheck", "SciVer", "MuSciClaims", "SciClaimEval", "M2-Verify", "MSVEC",
    "SciClaimHunt", "SciClaimHunt_Num", "QuanTemp", "QuanTemp++", "CiteWorth", "SciNLI", "MSciNLI",
    "CLAIMCHECK", "CLAIM-BENCH", "Matter-of-Fact", "SFBench", "NSF-SciFy", "Missci", "MissciPlus", "SciHal25",
    "SciHallu", "ReFACT", "CAP", "SciCiteVal", "SCitance", "CiteAudit", "GhostCite", "CoBiT", "ClaimFlow",
    "SCINLP", "InSight", "VERA-13K", "NumEval",
]
METHODS: list[str] = [
    "VeriSci", "ParagraphJoint", "ARSJoint", "KGAT", "VerT5erini", "MultiVerS", "LongChecker", "RARR",
    "FActScore", "SAFE", "FacTool", "FIRE", "ProgramFC", "HiSS", "MiniCheck", "AlignScore", "VeriScore", "ALCE",
    "Chain-of-Verification", "SelfCheckGPT", "CIBER", "VeriRel", "SciTrue", "DeepSciVerify", "SciLens",
    "ToolSciVer", "ScienceJudge", "Veri-R1", "MERMAID", "CoVer", "VerifierFC", "CiteCheck", "CiteGuard",
    "FactReview", "RIGOURATE", "MedRAGChecker", "OpenScholar", "PaperQA2",
]


def fts_query(variant: str) -> str:
    """One FTS5 MATCH expression for a variant: its terms OR-ed together."""
    return " OR ".join(f"({t})" for t in VARIANTS[variant])


# Names that are ordinary English/medical words -> only count them when a
# claim/fact context co-occurs (FEVER is a medical symptom; SAFE/FIRE/CAP are words).
# FEVEROUS / RIGOURATE: porter-stem collisions (see FEVEROUS_TERM), added here.
AMBIGUOUS = {"FEVER", "SAFE", "FIRE", "CAP", "CoVer", "MERMAID", "InSight", "HoVer", "CoVERT", "Matter-of-Fact",
             "SciLens", "CIBER", "ALCE", "RARR", "HiSS", "KGAT", "CoBiT", "LongChecker",
             "FEVEROUS", "RIGOURATE"}


def name_term(n: str) -> str:
    """FTS5 term for a dataset/method name (quoted when it contains separators;
    AMBIGUOUS names additionally require a claim/fact CONTEXT)."""
    t = n.replace("_", " ").replace("++", "").strip()
    t = f'"{t}"' if any(ch in t for ch in " -.:+") else t.lower()
    return f"({t} AND {CONTEXT})" if n in AMBIGUOUS else t


# FTS5 matching is case-insensitive, so over ABSTRACTS (not just titles, which the
# research vocab was tested on) the CONTEXT guard is not enough: "insight", "cover"
# and "safe" co-occur with claim*/verif* all the time. Measured on the 57.9k-paper
# corpus (2026-12-02): InSight 382 / CoVer 223 / SAFE 86 FTS hits, of which 1 / 2 / 4
# actually name the benchmark or method. ``pipeline/screen.py`` therefore confirms
# AMBIGUOUS names -- and the two stem-colliding variant terms in CONFIRM_TERMS --
# against the raw title + abstract with :func:`confirm_name`.
CONFIRM_TERMS: dict[str, str] = {FEVEROUS_TERM: "FEVEROUS", RIGOURATE_TERM: "RIGOURATE"}


def _name_rx(form: str) -> "re.Pattern[str]":
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(form) + r"(?![A-Za-z0-9])")


_CONFIRM_RX = {n: [_name_rx(f) for f in dict.fromkeys((n, n.upper()))] for n in AMBIGUOUS}


def confirm_name(name: str, text: str) -> bool:
    """Is an FTS hit for ``name`` real? AMBIGUOUS names must appear in ``text``
    (title + abstract) as written (``CoVer``, ``FEVER``) or in all caps
    (``HOVER``), as a whole word; other names are always confirmed."""
    rxs = _CONFIRM_RX.get(name)
    return True if rxs is None else any(rx.search(text or "") for rx in rxs)


CORE_DATASETS = {"SciFact", "SciFact-Open", "HealthVer", "COVID-Fact", "Check-COVID", "PUBHEALTH", "CoVERT",
                 "HealthFC", "CliniFact", "Climate-FEVER", "ClimateCheck", "SciTab", "SEM-TAB-FACTS", "SciVer",
                 "MuSciClaims", "SciClaimEval", "M2-Verify", "MSVEC", "SciClaimHunt", "ClimateViz"}
CORE_METHODS = {"VeriSci", "ParagraphJoint", "ARSJoint", "VerT5erini", "MultiVerS", "LongChecker", "CIBER",
                "VeriRel", "SciTrue", "DeepSciVerify", "SciLens", "ToolSciVer", "ScienceJudge"}

# Variants that alone only make a paper tangential (outer ring).
OUTER_VARIANTS = {"V13_open_domain_transfer", "V10_llm_agentic_factchecking", "V11_sci_nli_entailment"}


def provisional_score(variant_hits: Iterable[str], name_hits: Iterable[str]) -> int:
    """Pre-score before the final (Claude/LLM) judgment.

    ``variant_hits``: variant keys matched by FTS; ``name_hits``: matched
    DATASETS/METHODS names. 3 = V0 or a core dataset/method name; 2 = any
    other variant except V10/V11/V13, or any name; 1 = only V10/V11/V13; 0 = none.
    """
    variant_hits, name_hits = set(variant_hits), set(name_hits)
    if "V0_core_scv" in variant_hits or name_hits & (CORE_DATASETS | CORE_METHODS):
        return 3
    if variant_hits - OUTER_VARIANTS or name_hits:
        return 2
    if variant_hits:
        return 1
    return 0


# --------------------------------------------------------------------------- variant metadata (§1.2)
# ring 1 = inner (score 3 if the scientific evidence is central), 2 = middle
# (score 2), 3 = outer (score 1 unless a scientific dataset is used).
VARIANT_META: list[dict] = [
    {"key": "V0_core_scv", "label": "Core scientific claim verification", "ring": 1,
     "definition": "Verifying a claim about scientific knowledge (SUPPORTED / REFUTED / NOT ENOUGH INFO) "
                   "against scientific evidence such as abstracts, full text, tables or figures, usually "
                   "with evidence retrieval and rationale selection.",
     "inclusion": "Verifies claims against scientific literature (any domain or modality), or introduces "
                  "or evaluates on a core SCV dataset. Default score 3."},
    {"key": "V1_evidence_retrieval", "label": "Evidence retrieval & rationale selection", "ring": 1,
     "definition": "Retrieving, re-ranking or selecting the evidence (abstracts, sentences, papers) that a "
                   "claim is checked against, including claim-to-source retrieval.",
     "inclusion": "Retrieves, re-ranks or selects evidence for claims, including CheckThat! claim-source "
                  "retrieval and open-domain SciFact-Open settings. Score 3 if the corpus is scientific, "
                  "else 1."},
    {"key": "V2_biomed_health", "label": "Biomedical, health & clinical claims", "ring": 1,
     "definition": "Verification of health, medical or clinical claims against biomedical literature or "
                   "clinical trials.",
     "inclusion": "Verifies health, medical or clinical claims against biomedical literature or trials "
                  "(HealthVer, PubHealth, COVID-Fact, Check-COVID, HealthFC, CliniFact, MedFact, MedSNIP). "
                  "Default score 3."},
    {"key": "V3_climate", "label": "Climate & environmental claims", "ring": 1,
     "definition": "Verification of climate-change and environmental claims against scientific evidence.",
     "inclusion": "Verifies climate or environmental claims against scientific evidence (Climate-FEVER, "
                  "ClimateCheck 2025/2026, ClimateViz). Default score 3."},
    {"key": "V4_multimodal_table_chart", "label": "Multimodal: tables, charts & figures", "ring": 1,
     "definition": "Claim verification whose evidence is a table, chart or figure, especially from "
                   "scientific papers.",
     "inclusion": "Verifies claims against tables, charts or figures (SEM-TAB-FACTS, SciTab, SciVer, "
                  "MuSciClaims, SciClaimEval, M2-Verify, ClimateViz). Wikipedia or news charts (ChartCheck) "
                  "and generic TabFact count at 2. Score 3 if scientific, else 2."},
    {"key": "V5_numerical", "label": "Numerical & statistical claims", "ring": 1,
     "definition": "Verification of claims whose truth depends on numbers, comparisons, intervals, "
                   "statistics or temporal quantities.",
     "inclusion": "Verifies numerical, quantitative, statistical or temporal claims (QuanTemp, QuanTemp++, "
                  "SciClaimHunt_Num, VerifierFC, CheckThat! numerical tasks, NumEval-style numeral NLI). "
                  "Score 3 with scientific evidence, 2 otherwise (user-priority variant)."},
    {"key": "V6_citation_attribution", "label": "Citation verification & attribution", "ring": 2,
     "definition": "Checking that a cited source supports the sentence citing it, detecting fabricated or "
                   "corrupted references, and evaluating attribution of generated text to sources.",
     "inclusion": "Checks claim-citation support, detects hallucinated references or evaluates attribution "
                  "(SciCiteVal, SCitance, DeepSciVerify, CiteAudit, GhostCite, CiteCheck, CiteGuard, ALCE). "
                  "Score 2; 3 if the claim-citation pairs are scientific."},
    {"key": "V7_sci_hallucination_factuality", "label": "Scientific hallucination & factuality", "ring": 2,
     "definition": "Detecting hallucinated or unsupported claims in LLM-generated scientific or medical text, "
                   "including atomic-claim factuality scoring.",
     "inclusion": "Detects hallucinated or unsupported claims in generated scientific/medical text (SciHal25, "
                  "SciHallu, ReFACT, CAP, MedScore, FActScore-style verification, claim smoothing). Score 2; "
                  "1 if general domain."},
    {"key": "V8_claim_extraction_checkworthiness", "label": "Claim extraction & check-worthiness", "ring": 2,
     "definition": "Extracting or detecting claims (and judging their check- or cite-worthiness) in papers, "
                   "abstracts or science discourse.",
     "inclusion": "Extracts or detects claims from scholarly text or science discourse (CiteWorth, NSF-SciFy, "
                  "SciTweets, ClaimFlow, COCOA). Score 2."},
    {"key": "V9_scicomm_distortion", "label": "Exaggeration & distortion in science communication", "ring": 2,
     "definition": "Detecting overstatement, causal or certainty exaggeration, spin and fallacious "
                   "misrepresentation of scientific findings.",
     "inclusion": "Detects exaggeration, spin, distortion or fallacious misrepresentation of studies (Wright & "
                  "Augenstein 2021, SPICED, Missci/MissciPlus, RIGOURATE). Score 2."},
    {"key": "V10_llm_agentic_factchecking", "label": "LLM & agentic fact-checking pipelines", "ring": 3,
     "definition": "LLM or agent verification pipelines that decompose, retrieve, verify and aggregate, "
                   "usually evaluated on general-domain claims.",
     "inclusion": "Proposes LLM or agentic verification pipelines (RARR, FacTool, FIRE, SAFE, ProgramFC, HiSS, "
                  "Veri-R1, MERMAID, CoVer). Score 1; 2 if evaluated on any SCV dataset."},
    {"key": "V11_sci_nli_entailment", "label": "Scientific NLI & claim-evidence entailment", "ring": 3,
     "definition": "Natural language inference or entailment models and datasets over scientific text, and "
                   "general grounding checkers used as verifiers.",
     "inclusion": "Builds NLI/entailment models or datasets over scientific text, or grounding checkers used "
                  "as SCV verifiers (SciNLI, MSciNLI, MiniCheck, AlignScore). Score 2 for scientific NLI, 1 for "
                  "generic checkers."},
    {"key": "V12_peer_review_integrity", "label": "Peer review, integrity & claim feasibility", "ring": 2,
     "definition": "Checking the claims of papers during review, detecting errors or faulty reasoning in "
                   "papers, and judging the feasibility of scientific claims.",
     "inclusion": "Checks paper claims in review, detects errors in papers or judges claim feasibility "
                  "(CLAIMCHECK, CLAIM-BENCH, FactReview, Peerispect, VERA-RL, HalluPeer, Matter-of-Fact, "
                  "SFBench). Score 2; 3 if explicitly framed as claim verification."},
    {"key": "V13_open_domain_transfer", "label": "Open-domain benchmarks (transfer)", "ring": 3,
     "definition": "General fact-checking and claim-verification benchmarks without scientific evidence, "
                   "used as transfer or comparison settings.",
     "inclusion": "Proposes or uses general fact-checking benchmarks (FEVER, FEVEROUS, HoVer, MultiFC, "
                  "AVeriTeC, AVerImaTeC, TabFact) without scientific evidence. Score 1."},
    {"key": "V14_multilingual", "label": "Multilingual & cross-lingual claims", "ring": 2,
     "definition": "Non-English scientific or health claims and cross-lingual claim-source retrieval.",
     "inclusion": "Handles non-English scientific or health claims, or cross-lingual claim-source retrieval "
                  "(HealthFC DE/EN, CheckThat! 2026 Task 1, CAP, MedFact (zh), HindiSciVerify). Score 2; 3 "
                  "with scientific evidence."},
]

# --------------------------------------------------------------------------- rubric (§6.1)
RUBRIC = """\
Score each paper on three sub-dimensions (each 0-3), then give one final score (0-3).

D - dataset relevance
  3 = introduces, or primarily evaluates on, a scientific claim verification (SCV) dataset
      (e.g. SciFact, SciFact-Open, HealthVer, COVID-Fact, Check-COVID, PUBHEALTH, HealthFC, CliniFact,
      Climate-FEVER, ClimateCheck, ClimateViz, SciTab, SEM-TAB-FACTS, SciVer, MuSciClaims, SciClaimEval,
      M2-Verify, SciClaimHunt, QuanTemp-style numerical claims).
  2 = introduces or uses a variant dataset: citation verification, scientific hallucination, scientific NLI,
      exaggeration/distortion or peer-review claims (e.g. SciCiteVal, SCitance, CiteAudit, SciHal25, SciNLI,
      Missci, CLAIMCHECK).
  1 = uses only open-domain fact-checking or factuality datasets (FEVER, FEVEROUS, HoVer, MultiFC, AVeriTeC,
      TabFact).
  0 = none of these.
M - methodology relevance
  3 = the method's task is claim -> evidence -> verdict over scientific evidence.
  2 = a method for a variant task: citation checking, atomic-claim factuality in scientific or medical text,
      claim extraction from papers, or distortion detection.
  1 = a general fact-checking, attribution or RAG-factuality method that would plausibly transfer.
  0 = none of these.
F - framework/system relevance
  3 = an end-to-end SCV system, agent or benchmark harness (e.g. SciTrue, DeepSciVerify, ToolSciVer).
  2 = a system for a variant task (e.g. CiteAudit, FactReview).
  1 = a general fact-checking pipeline or agent.
  0 = none of these.

Final score
  3 = Directly on SCV: max(D, M, F) = 3 AND the evidence is scientific or scholarly (papers, abstracts,
      clinical trials, scientific tables or figures).
  2 = Variant: the paper sits in a variant V1-V12 or V14 with scientific or scholarly content, OR it is a
      general method that reports results on at least one SCV dataset (SciFact, HealthVer, Climate-FEVER,
      SciTab, ...). Numerical claim verification (V5) is at least 2, even outside science.
  1 = Tangential: general-domain fact-checking, hallucination, attribution or NLI with a transferable
      method (FEVER, AVeriTeC, FActScore, MiniCheck), multimodal misinformation, or scientific QA/RAG that
      has no verification step.
  0 = Not relevant: everything else, including false positives on the words fever, safe, fire, cover or
      reproducibility.

Rules
  - Score 3 only if the evidence is scientific or scholarly.
  - Treat numerical-claim verification as at least 2.
  - Recency, venue tier and citing core SCV works affect ranking only, never the score.
"""

# --------------------------------------------------------------------------- discovery helpers
# Short OpenReview /notes/search terms (fuzzy multi-term; quoted phrases return
# nothing there) used to fetch abstracts for venues whose bulk metadata has none.
OPENREVIEW_TERMS: tuple[str, ...] = (
    "claim verification",
    "fact checking",
    "fact verification",
    "scientific claims",
    "SciFact",
    "misinformation",
    "factuality",
    "hallucinated citations",
    "citation attribution",
    "evidence retrieval claims",
    "numerical claims",
    "health claims",
    "atomic facts",
)

# Topic workshops (venue registry keys) worth ingesting for this topic.
EXTRA_VENUES: tuple[str, ...] = ("fever-2025", "fever-2026", "sdp-2025")
