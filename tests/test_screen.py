"""C1: topic vocabulary, FTS recall, provisional scores, abstract channel (pipeline/screen.py)."""

from __future__ import annotations

import pytest

from papermine import topics
from papermine.pipeline import screen
from papermine.sources import venues
from papermine.sources.venues import openreview_public
from papermine.store import db
from papermine.topics import claim_verification as cv

TOPIC = "claim-verification"


def _rec(pid, title, abstract=None, *, venue_key="acl-2026", **kw):
    spec = venues.get_venue(venue_key)
    r = {"id": pid, "venue_key": venue_key, "venue_name": spec.label, "year": spec.year,
         "track": "long", "tier": "main", "title": title, "abstract": abstract, "authors": ["A. Author"]}
    r.update(kw)
    return r


# A tiny corpus exercising the tested FTS5 pitfalls (hyphens, porter stems, quote-star,
# ambiguous names) plus negatives.
CORPUS = [
    _rec("acl:core", "SciFact-Open: Towards Open-Domain Scientific Claim Verification",
         "We extend SciFact to a corpus of 500K abstracts."),
    _rec("acl:hyphen", "Automated Fact-Checking of Real-World Claims",
         "We check viral posts against web search results."),
    _rec("acl:stem", "Detecting Hallucinations in Scientific Summaries",
         "LLM-written summaries of papers contain unsupported statements."),
    _rec("acl:multimodal", "Multi-Modal Fact-Checking over Scientific Charts",
         "We release a benchmark of chart images paired with claims."),
    _rec("acl:fever-med", "Fever Prediction in Pediatric Patients",
         "We predict fever onset from vitals recorded in hospital wards."),
    _rec("acl:safe-rl", "Safe Reinforcement Learning for Robot Navigation",
         "Constrained policy optimisation keeps the robot within safety limits."),
    _rec("acl:fever-ctx", "Revisiting FEVER: Claim Verification with Dense Retrieval",
         "We revisit the FEVER benchmark."),
    _rec("acl:quantemp", "QuanTemp++: Numerical Claims in the Wild",
         "A benchmark of real-world numerical claims."),
    _rec("acl:nli", "Three-Way Entailment for Grounded Generation",
         "Labels are supported, refuted or not enough information."),
    _rec("acl:camel", "MuSciClaims: Multimodal Scientific Claim Verification Benchmark", None),
    _rec("acl:mt", "Efficient Transformers for Machine Translation",
         "We speed up decoding by 2x."),
    # title-only venue (has_abstracts=False in the registry)
    _rec("openreview:aaa", "Scaling Laws for Language Model Pretraining", None,
         venue_key="iclr-2026", openreview_id="aaa"),
    _rec("openreview:bbb", "Verifying Scientific Claims with LLM Agents", None,
         venue_key="iclr-2026", openreview_id="bbb"),
]


@pytest.fixture
def corpus(pm_db):
    for r in CORPUS:
        db.upsert_corpus(pm_db, r)
    pm_db.commit()
    return pm_db


def _hits(conn):
    return {h["paper_id"]: h for h in db.get_topic_hits(conn, TOPIC)}


# --------------------------------------------------------------------------- topic module
def test_topic_registry_and_interface():
    mod = topics.get_topic(TOPIC)
    assert mod is cv and topics.get_topic("claim_verification") is cv
    assert TOPIC in topics.TOPICS and topics.list_topics() == sorted(topics.TOPICS)
    assert topics.missing_names(cv) == []
    with pytest.raises(KeyError, match="known topics"):
        topics.get_topic("nope")
    assert topics.resolve(cv) is cv


def test_variant_meta_matches_variants():
    keys = [m["key"] for m in cv.VARIANT_META]
    assert keys == list(cv.VARIANTS)
    assert "V13_open_domain_transfer" in keys
    for m in cv.VARIANT_META:
        assert set(m) == {"key", "label", "ring", "definition", "inclusion"}
        assert m["ring"] in (1, 2, 3) and m["label"] and m["definition"] and m["inclusion"]
    rings = {m["key"]: m["ring"] for m in cv.VARIANT_META}
    assert rings["V0_core_scv"] == 1 and rings["V6_citation_attribution"] == 2
    assert rings["V13_open_domain_transfer"] == 3


def test_topic_text_and_venues():
    assert cv.KEY == TOPIC and cv.LABEL == "Scientific claim verification"
    for s in ("D - dataset relevance", "Final score", "Numerical claim verification (V5)"):
        assert s in cv.RUBRIC
    assert 10 <= len(cv.OPENREVIEW_TERMS) <= 15
    assert all('"' not in t for t in cv.OPENREVIEW_TERMS)   # quoted phrases return 0 on OpenReview
    for k in cv.EXTRA_VENUES:
        assert venues.get_venue(k).kind == "workshop"


def test_variant_key_normalisation():
    assert topics.variant_key(cv, "V4") == "V4_multimodal_table_chart"
    assert topics.variant_key(cv, "v10_whatever") == "V10_llm_agentic_factchecking"
    assert topics.variant_key(cv, "V1") == "V1_evidence_retrieval"
    assert topics.variant_key(cv, "V99") is None and topics.variant_key(cv, 99) is None
    assert topics.variant_key(cv, 3) == "V3_climate"      # integer ids (glm sends them)
    assert topics.normalize_variants(cv, ["V0", "V0_core_scv", "bogus", "v5"]) == \
        ["V0_core_scv", "V5_numerical"]


def test_vocab_counts_and_name_terms():
    assert sum(len(t) for t in cv.VARIANTS.values()) == 254
    assert cv.name_term("SciFact-Open") == '"SciFact-Open"'
    assert cv.name_term("MuSciClaims") == "musciclaims"
    assert cv.name_term("QuanTemp++") == "quantemp"
    assert cv.name_term("SciClaimHunt_Num") == '"SciClaimHunt Num"'
    assert cv.name_term("FEVER").startswith("(fever AND (claim*")
    assert cv.name_term("SciFact") == "scifact"


def test_every_fts_term_is_valid_fts5(corpus):
    bad = []
    for v, terms in cv.VARIANTS.items():
        for t in terms + [cv.fts_query(v)]:
            try:
                db.fts_corpus_ids(corpus, t)
            except Exception as e:  # noqa: BLE001
                bad.append((v, t, str(e)))
    for n in cv.DATASETS + cv.METHODS:
        try:
            db.fts_corpus_ids(corpus, cv.name_term(n))
        except Exception as e:  # noqa: BLE001
            bad.append(("name", n, str(e)))
    assert bad == []


def test_fts5_pitfalls_hold(corpus):
    ids = lambda q: set(db.fts_corpus_ids(corpus, q))  # noqa: E731
    assert "acl:stem" in ids("hallucin*") and ids("hallucinat*") == set()   # porter stem
    assert "acl:hyphen" in ids('"fact checking"')                            # hyphen splits
    assert "acl:multimodal" in ids('"multi modal"') and "acl:multimodal" not in ids("multimodal")
    assert ids('"not enough info*"') == set() and "acl:nli" in ids('"not enough info" *')


def test_porter_stem_collisions_are_guarded(pm_db):
    """'feverous' stems to 'fever' and 'rigourate' to 'rigour': both need a claim context."""
    for pid, title in (("a", "Fever and cough in children"), ("b", "Methodological rigour in trials"),
                       ("c", "FEVEROUS: verifying claims over tables and text")):
        db.upsert_corpus(pm_db, _rec(pid, title))
    pm_db.commit()
    assert set(db.fts_corpus_ids(pm_db, "feverous")) == {"a", "c"}       # the raw collision
    hits, _ = screen.recall(pm_db, cv)
    assert set(hits) == {"c"} and "FEVEROUS" in hits["c"][1]
    assert "V4_multimodal_table_chart" in hits["c"][0]


def test_ambiguous_names_need_case_sensitive_confirmation(pm_db):
    """Over abstracts the claim CONTEXT is everywhere: 'insight'/'cover'/'safe'/'fever'
    in ordinary use must not count as the InSight/CoVer/SAFE/FEVER(OUS) names."""
    recs = [
        ("n1", "Probing Representations",
         "We provide insights into how models verify claims and cover many domains; "
         "safe defaults and a fever-like spike in loss."),
        ("y1", "InSight: A Benchmark for Agentic Claim Verification", "We verify claims."),
        ("y2", "Graph Reasoning for Claim Verification",
         "Experiments on FEVEROUS and HOVER show that the verifier improves."),
        ("y3", "Factuality at Scale", "We compare against SAFE when verifying long-form claims."),
    ]
    for pid, title, abstract in recs:
        db.upsert_corpus(pm_db, _rec(pid, title, abstract))
    pm_db.commit()
    assert cv.confirm_name("HoVer", "on HOVER") and not cv.confirm_name("HoVer", "hover over")
    assert cv.confirm_name("SciFact", "scifact")          # non-ambiguous: always confirmed
    hits, _ = screen.recall(pm_db, cv)
    names = {pid: h[1] for pid, h in hits.items()}
    assert not (names.get("n1", set()) & cv.AMBIGUOUS)
    assert "V4_multimodal_table_chart" not in hits.get("n1", (set(), set()))[0]
    assert "InSight" in names["y1"]
    assert {"FEVEROUS", "HoVer"} <= names["y2"] and "V4_multimodal_table_chart" in hits["y2"][0]
    assert "SAFE" in names["y3"]


@pytest.mark.parametrize("variants,names,expected", [
    ({"V0_core_scv"}, set(), 3),
    (set(), {"SciFact"}, 3),
    ({"V13_open_domain_transfer"}, {"MuSciClaims"}, 3),
    ({"V7_sci_hallucination_factuality"}, set(), 2),
    ({"V13_open_domain_transfer"}, {"FEVER"}, 2),
    ({"V10_llm_agentic_factchecking", "V11_sci_nli_entailment", "V13_open_domain_transfer"}, set(), 1),
    (set(), set(), 0),
    (["V2_biomed_health"], [], 2),          # any iterable is accepted
])
def test_provisional_score(variants, names, expected):
    assert cv.provisional_score(variants, names) == expected


# --------------------------------------------------------------------------- FTS recall
def test_recall_on_tiny_corpus(corpus):
    hits, per_variant = screen.recall(corpus, cv)
    assert set(per_variant) == set(cv.VARIANTS)
    v = {pid: h[0] for pid, h in hits.items()}
    n = {pid: h[1] for pid, h in hits.items()}
    assert "V0_core_scv" in v["acl:core"] and {"SciFact", "SciFact-Open"} <= n["acl:core"]
    assert v["acl:hyphen"] == {"V10_llm_agentic_factchecking", "V13_open_domain_transfer"}
    assert "V7_sci_hallucination_factuality" in v["acl:stem"]
    assert "V4_multimodal_table_chart" in v["acl:multimodal"]
    assert "FEVER" in n["acl:fever-ctx"]                        # ambiguous name WITH claim context
    assert {"QuanTemp", "QuanTemp++"} <= n["acl:quantemp"] and "V5_numerical" in v["acl:quantemp"]
    assert "V11_sci_nli_entailment" in v["acl:nli"]
    assert "MuSciClaims" in n["acl:camel"]                      # CamelCase name, title only
    assert "V0_core_scv" in v["openreview:bbb"]                 # "verifying scientific claims"
    for neg in ("acl:fever-med", "acl:safe-rl", "acl:mt", "openreview:aaa"):
        assert neg not in hits, neg                             # FEVER/SAFE without context


def test_recall_respects_venue_scope(corpus):
    hits, _ = screen.recall(corpus, cv, venue_keys=["iclr-2026"])
    assert set(hits) == {"openreview:bbb"}


def test_screen_writes_hits_and_provisional_scores(corpus):
    st = screen.screen(TOPIC, abstracts=False)
    h = _hits(corpus)
    prov = {pid: x["provisional"] for pid, x in h.items()}
    assert prov["acl:core"] == 3 and prov["acl:camel"] == 3 and prov["openreview:bbb"] == 3
    assert prov["acl:stem"] == 2 and prov["acl:multimodal"] == 2 and prov["acl:quantemp"] == 2
    assert prov["acl:fever-ctx"] == 2                    # a name hit lifts V13-only to 2
    assert prov["acl:hyphen"] == 1 and prov["acl:nli"] == 1
    assert h["acl:core"]["variant_hits"][0] == "V0_core_scv"
    assert h["acl:core"]["channel"] == "fts"
    assert st["candidates"] == len(h) and st["corpus"] == len(CORPUS)
    assert st["by_provisional"]["3"] == 3 and st["llm"] is None and st["new"] == len(h)
    run = corpus.execute("SELECT * FROM runs WHERE cmd = 'screen'").fetchone()
    assert run["finished_at"]


def test_screen_is_idempotent_and_drops_stale_hits(corpus):
    db.set_topic_hit(corpus, TOPIC, "acl:mt", variant_hits=["V0_core_scv"], name_hits=[],
                     provisional=3)
    corpus.commit()
    st1 = screen.screen(TOPIC, abstracts=False)
    assert st1["dropped"] == 1 and "acl:mt" not in _hits(corpus)
    before = {k: (v["variant_hits"], v["provisional"]) for k, v in _hits(corpus).items()}
    st2 = screen.screen(TOPIC, abstracts=False)
    assert st2["new"] == 0 and st2["dropped"] == 0
    assert {k: (v["variant_hits"], v["provisional"]) for k, v in _hits(corpus).items()} == before


def test_scoped_screen_keeps_other_venues(corpus):
    screen.screen(TOPIC, abstracts=False)
    n = len(_hits(corpus))
    st = screen.screen(TOPIC, venue_keys=["iclr-2026"], abstracts=False)
    assert st["candidates"] == 1 and st["dropped"] == 0 and len(_hits(corpus)) == n


def test_unknown_venue_or_topic(corpus):
    with pytest.raises(KeyError):
        screen.screen(TOPIC, venue_keys=["naacl-2026"], abstracts=False)
    with pytest.raises(KeyError):
        screen.screen("nope", abstracts=False)


# --------------------------------------------------------------------------- abstract channel
@pytest.fixture
def fake_sources(monkeypatch):
    calls = {"search": [], "fetch": []}

    def search(term, venueid, **kw):
        calls["search"].append((term, venueid))
        return [
            {"forum": "aaa", "title": "Scaling Laws for Language Model Pretraining",
             "abstract": "We verify scientific claims about scaling against SciFact evidence."},
            {"forum": "zzz", "title": "Some Other Paper", "abstract": "Not in the corpus."},
        ]

    def fetch_abstract(rec):
        calls["fetch"].append(rec["id"])
        if rec["id"] == "openreview:bbb":
            return "Agents retrieve papers and verify scientific claims."
        return None

    monkeypatch.setattr(openreview_public, "search", search)
    monkeypatch.setattr(venues, "fetch_abstract", fetch_abstract)
    return calls


def test_abstract_channel(corpus, fake_sources):
    st = screen.screen(TOPIC)
    groups = venues.get_venue("iclr-2026").params["groups"]
    assert len(fake_sources["search"]) == len(cv.OPENREVIEW_TERMS) * len(groups)
    assert {v for _, v in fake_sources["search"]} == set(groups)
    # (a) OpenReview search filled a title-only paper, which now matches via its abstract
    rec = db.get_corpus(corpus, "openreview:aaa")
    assert rec["abstract"].startswith("We verify") and rec["ext"]["abstract_source"] == "openreview_search"
    h = _hits(corpus)
    assert h["openreview:aaa"]["channel"] == "abstract" and h["openreview:aaa"]["provisional"] == 3
    # (b) title-only FTS hits got fetch_abstract (ACL acl:camel has no abstract either)
    assert set(fake_sources["fetch"]) == {"openreview:bbb", "acl:camel"}
    assert db.get_corpus(corpus, "openreview:bbb")["ext"]["abstract_source"] == "fetch_abstract"
    assert db.get_corpus(corpus, "acl:camel")["ext"]["abstract_tried"]
    ab = st["abstracts"]
    assert ab["openreview"]["filled"] == 1 and ab["openreview"]["unmatched"] >= 1
    assert ab["fetch"]["fetched"] == 1 and ab["fetch"]["not_found"] == 1 and ab["filled"] == 2
    # second run: nothing left to fill; the failed paper is not retried
    fake_sources["fetch"].clear()
    st2 = screen.screen(TOPIC)
    assert fake_sources["fetch"] == [] and st2["abstracts"]["fetch"]["skipped_tried"] == 1


def test_abstract_fetch_cap(corpus, fake_sources):
    st = screen.screen(TOPIC, abstract_cap=1)
    f = st["abstracts"]["fetch"]
    assert f["wanted"] == 2 and f["capped"] == 1 and len(fake_sources["fetch"]) == 1
    assert fake_sources["fetch"] == ["acl:camel"]          # highest provisional first (3, then id)


def test_openreview_title_match_needs_same_forum(corpus, monkeypatch):
    monkeypatch.setattr(openreview_public, "search", lambda term, venueid, **kw: [
        {"forum": "other", "title": "Scaling Laws for Language Model Pretraining", "abstract": "X"}])
    st = screen.openreview_enrich(corpus, cv, [venues.get_venue("iclr-2026")])
    assert st["filled"] == 0 and db.get_corpus(corpus, "openreview:aaa")["abstract"] is None


def test_openreview_title_match_sets_forum(pm_db, monkeypatch):
    db.upsert_corpus(pm_db, _rec("colm:2026/x", "When Verification Fails", None, venue_key="colm-2026"))
    pm_db.commit()
    monkeypatch.setattr(openreview_public, "search", lambda term, venueid, **kw: [
        {"forum": "GS0", "title": "When verification fails", "abstract": "Infeasible claims."}])
    st = screen.openreview_enrich(pm_db, cv, [venues.get_venue("colm-2026")])
    rec = db.get_corpus(pm_db, "colm:2026/x")
    assert st["filled"] == 1 and rec["openreview_id"] == "GS0" and rec["abstract"] == "Infeasible claims."


# --------------------------------------------------------------------------- funnel
def test_funnel(corpus):
    screen.screen(TOPIC, abstracts=False)
    db.upsert_judgment(corpus, TOPIC, "acl:core", judge="glm-5.3-flash", score=3)
    db.upsert_judgment(corpus, TOPIC, "acl:core", judge="claude-opus-5-5", score=3)
    db.upsert_judgment(corpus, TOPIC, "acl:stem", judge="claude-opus-5-5", score=2)
    db.set_corpus_fields(corpus, "acl:core", pdf_path="/x.pdf")
    corpus.commit()
    f = {s["stage"]: s["count"] for s in screen.funnel(corpus, TOPIC)}
    assert f["corpus"] == len(CORPUS) and f["fts hits"] == len(_hits(corpus))
    assert f["glm-screened"] == 1 and f["judged"] == 2 and f["score>=2"] == 2 and f["pdf"] == 1
    assert f["summarized"] == 0 and f["refs"] == 0
