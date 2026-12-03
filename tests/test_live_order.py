"""live/order.py: instant keyword search, reading order (complete, deterministic,
matched-first) and PaperMeta. Synthetic corpus in the temp DB; no LLM."""

from __future__ import annotations

import pytest

from papermine.live import fake, order
from papermine.store import db


@pytest.fixture
def corpus(pm_db):
    ids = fake.seed_corpus(pm_db, 300)
    return pm_db, ids


def _spec(**over):
    spec, _ = fake.draft("scientific claim verification")
    spec.update(over)
    return spec


# ------------------------------------------------------------------ keyword search
@pytest.mark.parametrize("q", ['"claim', 'claim"', "NOT", "AND (", "claim*", "title: claim",
                               "-claim", "C++", "NEAR(a b)", "^x {y}", "a OR", "'; DROP TABLE x",
                               "vérification", "π-Bench", "\\", "\x00claim", "claim " * 300])
def test_keyword_search_never_raises_on_fts_syntax(corpus, q):
    conn, _ = corpus
    papers, total = order.keyword_search(conn, q)
    assert isinstance(papers, list) and total >= len(papers)


def test_keyword_search_ranks_and_counts(corpus):
    conn, _ = corpus
    papers, total = order.keyword_search(conn, "scientific claim verification", limit=10)
    # 50 papers of the topic (+ 'vérification' titles: unicode61 folds diacritics)
    assert len(papers) == 10 and total >= 50
    assert all("claim" in (p["title"] + (p["abstract"] or "")).lower() for p in papers)
    assert order.keyword_search(conn, "", limit=10) == ([], 0)
    assert order.keyword_search(conn, "zzzqqq unknownword") == ([], 0)


def test_keyword_search_stopword_only_query_falls_back(corpus):
    conn, _ = corpus
    papers, total = order.keyword_search(conn, "the of")
    assert total > 0 and papers                        # stopwords kept when nothing else is left


def test_keyword_search_weights_titles(pm_db):
    db.upsert_corpus(pm_db, {"id": "a", "venue_key": "v", "venue_name": "V", "title": "Unrelated",
                             "abstract": "zebra " + "filler words here " * 3})
    db.upsert_corpus(pm_db, {"id": "b", "venue_key": "v", "venue_name": "V", "title": "Zebra study",
                             "abstract": "filler words here " * 3})
    pm_db.commit()
    papers, total = order.keyword_search(pm_db, "zebra")
    assert [p["id"] for p in papers] == ["b", "a"] and total == 2


def test_paper_meta_shape(corpus):
    conn, ids = corpus
    long_abs = "word " * 1000
    db.set_corpus_fields(conn, ids[0], abstract=long_abs,
                         authors=[f"A{i}" for i in range(10)], landing_url=None)
    conn.commit()
    metas = order.paper_meta(conn, [ids[4], "missing", ids[0], ids[4]])
    assert [m["id"] for m in metas] == [ids[4], ids[0]]
    m4, m0 = metas
    assert set(m0) == {"id", "title", "authors", "venue", "year", "url", "abstract", "title_only"}
    assert len(m0["authors"]) == 6 and len(m0["abstract"]) <= 1200
    assert m0["url"].endswith(".pdf")                  # no landing_url -> pdf_url
    assert m4["title_only"] is True and m4["abstract"] is None   # every 5th has no abstract
    assert m0["venue"] == "ACL 2026" and isinstance(m0["year"], int)


# ------------------------------------------------------------------ reading order
def test_build_order_is_complete_and_split(corpus):
    conn, ids = corpus
    abs_ids, title_ids = order.build_order(conn, _spec(), seed=1)
    assert sorted(abs_ids + title_ids) == sorted(ids)
    assert len(set(abs_ids)) == len(abs_ids) and not set(abs_ids) & set(title_ids)
    metas = {m["id"]: m for m in order.paper_meta(conn, ids)}
    assert all(not metas[i]["title_only"] for i in abs_ids)
    assert all(metas[i]["title_only"] for i in title_ids)


def test_build_order_matched_first_and_deterministic(corpus):
    conn, _ = corpus
    spec = _spec(keywords=["claim verification", "scientific claims"],
                 variants=[{"id": "V0", "label": "claim verification", "inclusion": "claims",
                            "exclusion": ""}], rewritten_query="claim verification",
                 label="claim verification")
    a1, t1 = order.build_order(conn, spec, seed=1)
    a2, t2 = order.build_order(conn, spec, seed=1)
    a3, _ = order.build_order(conn, spec, seed=2)
    assert (a1, t1) == (a2, t2)
    fused = order.rrf(order._ranked(conn, q) for q in order.spec_queries(spec).values())
    n_matched = sum(1 for i in a1 if i in fused)
    assert all(i in fused for i in a1[:n_matched])     # matched papers form the head
    assert a1[:n_matched] == a3[:n_matched]            # head does not depend on the seed
    assert a1[n_matched:] != a3[n_matched:]            # the unmatched tail is shuffled by seed
    head = order.paper_meta(conn, a1[:10])
    assert all("claim" in (m["title"] + (m["abstract"] or "")).lower() for m in head)


def test_build_order_with_hostile_spec(corpus):
    conn, ids = corpus
    spec = _spec(keywords=['"', "NOT AND", "*", "()"], label='"', rewritten_query="NEAR(",
                 variants=[{"id": "V0", "label": "-", "inclusion": ":", "exclusion": ""}])
    a, t = order.build_order(conn, spec, seed=3)
    assert sorted(a + t) == sorted(ids)                # nothing matched: all in seeded order


def test_rrf_and_terms():
    s = order.rrf([["a", "b"], ["b", "c"]], k=60)
    assert s["b"] > s["a"] > s["c"] > 0
    assert order.terms(["The LLM-based agents, for the agents!"]) == ["llm", "agents"]
    assert order.or_query(["a\"b", "c"]) == '"a""b" OR "c"'
    assert order.phrase_query(["single", "two words", "Two  Words"]) == '"two words"'
