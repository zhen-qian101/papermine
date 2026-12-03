"""pipeline/cite.py: OpenAlex resolution (DOI batch, title.search, S2 fallback),
in-degree, metadata fetch policy, key-reference mapping and the core-works rule.
All OpenAlex / Semantic Scholar calls are faked."""

from __future__ import annotations

import pytest

from papermine import net
from papermine.pipeline import cite
from papermine.sources import openalex
from papermine.sources.openalex import Work
from papermine.store import db

TOPIC = "cv"


def W(wid, title, *, refs=(), doi=None, year=2025, cited_by=10, arxiv=None):
    return Work(id=wid, title=title, year=year, authors=[], doi=doi, venue="Venue", cited_by=cited_by,
                abstract=None, pdf_url=None, landing_url=f"https://example.org/{wid}", topics=[],
                referenced_works=list(refs), arxiv_id=arxiv)


def raw(wid, title, *, refs=(), year=2026, cited_by=1):
    """A raw OpenAlex /works result (as returned by raw_get)."""
    return {"id": f"https://openalex.org/{wid}", "title": title, "publication_year": year,
            "cited_by_count": cited_by,
            "referenced_works": [f"https://openalex.org/{r}" for r in refs]}


class FakeOA:
    """Records every call; serves canned works."""

    def __init__(self):
        self.by_doi: dict[str, Work] = {}
        self.title_results: dict[str, list[dict]] = {}
        self.meta: dict[str, Work] = {}
        self.doi_calls: list[list[str]] = []
        self.title_calls: list[str] = []
        self.id_calls: list[list[str]] = []
        self.quota_on_doi = False

    def works_by_dois(self, dois, *, select=None):
        self.doi_calls.append(list(dois))
        if self.quota_on_doi:
            raise openalex.QuotaError("budget gone")
        return {d: self.by_doi[d] for d in dois if d in self.by_doi}

    def raw_get(self, path, params):
        assert path == "/works" and params["filter"].startswith("title.search:")
        assert "search" not in params                         # never the $0.001 search=
        t = params["filter"][len("title.search:"):]
        self.title_calls.append(t)
        return {"results": self.title_results.get(t, [])}

    def works_by_ids(self, ids, *, select=None):
        self.id_calls.append(list(ids))
        return {i: self.meta[i] for i in ids if i in self.meta}


@pytest.fixture
def oa(monkeypatch):
    fake = FakeOA()
    monkeypatch.setattr(openalex, "works_by_dois", fake.works_by_dois)
    monkeypatch.setattr(openalex, "raw_get", fake.raw_get)
    monkeypatch.setattr(openalex, "works_by_ids", fake.works_by_ids)
    return fake


@pytest.fixture
def no_s2(monkeypatch):
    def fail(*a, **k):
        pytest.fail("Semantic Scholar must not be called")
    monkeypatch.setattr(cite.s2, "match_title", fail)
    monkeypatch.setattr(cite.s2, "references", fail)


def add_paper(conn, pid, title, score, *, doi=None, arxiv=None, year=2026):
    db.upsert_corpus(conn, {"id": pid, "venue_key": "acl-2026", "venue_name": "ACL 2026",
                            "year": year, "title": title, "doi": doi, "arxiv_id": arxiv,
                            "landing_url": f"https://aclanthology.org/{pid}"})
    if score is not None:
        db.upsert_judgment(conn, TOPIC, pid, judge="claude-opus-5-5", score=score)


@pytest.fixture
def world(pm_db, oa):
    """A, B (DOIs), C (arXiv only), D (title only) score >= 2; E score 1; F score 0."""
    c = pm_db
    add_paper(c, "acl:A", "Paper Alpha on Claims", 3, doi="10.18653/v1/2026.acl-long.1")
    add_paper(c, "acl:B", "Paper Beta on Evidence", 2, doi="10.18653/v1/2026.acl-long.2")
    add_paper(c, "acl:C", "Paper Gamma on Tables", 2, arxiv="2601.00001")
    add_paper(c, "iclr:D", "Paper Delta: Numbers, Claims | More", 2)
    add_paper(c, "acl:E", "Paper Epsilon", 1, doi="10.18653/v1/2026.acl-long.5")
    add_paper(c, "acl:F", "Paper Zeta", 0, doi="10.18653/v1/2026.acl-long.6")
    c.commit()
    oa.by_doi = {
        "10.18653/v1/2026.acl-long.1": W("WA", "Paper Alpha on Claims", refs=["W1", "W2", "W3", "WB"]),
        "10.18653/v1/2026.acl-long.2": W("WB", "Paper Beta on Evidence", refs=["W1", "W2", "W3"]),
        "10.48550/arxiv.2601.00001": W("WC", "Paper Gamma on Tables", refs=["W1", "W2", "W5", "WA"]),
        "10.18653/v1/2026.acl-long.5": W("WE", "Paper Epsilon", refs=["W1", "W9"]),
        "10.18653/v1/2026.acl-long.6": W("WF", "Paper Zeta", refs=["W1"]),
    }
    oa.title_results = {"Paper Delta: Numbers  Claims   More": [
        raw("WDx", "Paper Delta: Numbers, Claims | More", refs=["W1"]),          # fewer refs
        raw("WD", "Paper Delta - Numbers, Claims, More", refs=["W1", "W5", "W9"]),
        raw("Wzz", "A totally different paper", refs=["W1"] * 50),
    ]}
    oa.meta = {k: W(k, t, doi=d, year=y, cited_by=cb) for k, t, d, y, cb in [
        ("W1", "SciFact: Fact or Fiction - Verifying Scientific Claims", "10.1/w1", 2020, 900),
        ("W2", "FEVER: a large-scale dataset for Fact Extraction and VERification", None, 2018, 3000),
        ("W3", "MultiVerS: Improving scientific claim verification with weak supervision",
         None, 2022, 150),
        ("W5", "Dense Passage Retrieval for Open-Domain Question Answering", None, 2020, 5000),
    ]}
    return c


def test_resolution_paths_and_refs(world, oa, no_s2):
    stats = cite.cite(TOPIC, log=lambda m: None)
    c = world
    # one DOI batch for all KB papers (score >= 1) incl. the arXiv DOI; score 0 excluded
    assert len(oa.doi_calls) == 1
    assert sorted(oa.doi_calls[0]) == sorted([
        "10.18653/v1/2026.acl-long.1", "10.18653/v1/2026.acl-long.2",
        "10.48550/arxiv.2601.00001", "10.18653/v1/2026.acl-long.5"])
    assert oa.title_calls == ["Paper Delta: Numbers  Claims   More"]      # ',' and '|' removed
    pw = {p: db.get_paper_work(c, p) for p in ("acl:A", "acl:C", "iclr:D", "acl:E")}
    assert pw["acl:A"]["openalex_id"] == "WA" and pw["acl:A"]["resolved_via"] == "doi"
    assert pw["acl:C"]["openalex_id"] == "WC" and pw["acl:C"]["resolved_via"] == "arxiv_doi"
    # two exact normalised-title matches: the version with more references wins
    assert pw["iclr:D"]["openalex_id"] == "WD" and pw["iclr:D"]["resolved_via"] == "title"
    assert pw["acl:A"]["ref_count"] == 4
    assert db.get_paper_work(c, "acl:F") is None
    # the paper's own works row links back to the corpus id
    wa = db.get_work(c, "WA")
    assert wa["paper_id"] == "acl:A" and wa["title"] == "Paper Alpha on Claims"
    assert wa["doi"] == "10.18653/v1/2026.acl-long.1"
    assert {r["dst"] for r in db.refs_of(c, "acl:A")} == {"W1", "W2", "W3", "WB"}
    assert all(r["source"] == "openalex" for r in db.refs_of(c, "acl:A"))
    assert stats["resolved_doi"] == 3 and stats["resolved_title"] == 1


def test_cited_works_link_to_corpus_by_doi_and_arxiv(world, oa, no_s2):
    """Cited works that are corpus papers get their corpus id, matched by normalised
    DOI (case and doi.org prefix ignored) or arXiv id, from one read pass."""
    c = world
    add_paper(c, "acl:S", "SciFact: Fact or Fiction", None, doi="https://doi.org/10.1/W1")
    add_paper(c, "or:M", "MultiVerS", None, arxiv="2112.01640")
    c.commit()
    oa.meta["W3"] = W("W3", "MultiVerS: Improving scientific claim verification with weak supervision",
                      year=2022, cited_by=150, arxiv="2112.01640")
    cite.cite(TOPIC, log=lambda m: None)
    assert db.get_work(c, "W1")["paper_id"] == "acl:S"
    assert db.get_work(c, "W3")["paper_id"] == "or:M"
    assert db.get_work(c, "W2")["paper_id"] is None


def test_title_lookup_prefers_exact_match_with_most_refs(oa):
    oa.title_results["Some Title"] = [raw("W1", "Some title", refs=["X"]),
                                      raw("W2", "Some Title!", refs=["X", "Y"]),
                                      raw("W3", "Some Title extended edition", refs=["X"] * 9)]
    assert cite.title_lookup("Some Title").id == "W2"
    oa.title_results["Nothing"] = [raw("W9", "Something else entirely")]
    assert cite.title_lookup("Nothing") is None


def test_in_degree_and_metadata_fetch_policy(world, oa, no_s2):
    cite.cite(TOPIC, log=lambda m: None)
    deg = cite.kb_in_degree(world, {"acl:A", "acl:B", "acl:C", "iclr:D"})
    assert {k: len(v) for k, v in deg.items()} == {
        "W1": 4, "W2": 3, "W3": 2, "W5": 2, "W9": 1, "WB": 1, "WA": 1}
    # metadata only for OpenAlex refs with in-degree >= 2 (KB papers already known);
    # E's refs (score 1) never count: W9 is cited by D and E but has in-degree 1
    assert oa.id_calls == [["W1", "W2", "W3", "W5"]]
    assert db.get_work(world, "W1")["title"].startswith("SciFact")
    assert db.get_work(world, "W1")["doi"] == "10.1/w1"
    assert db.get_work(world, "W9") is None


def test_core_works_rule(world, oa, no_s2):
    cite.cite(TOPIC, log=lambda m: None)
    kb = {"acl:A", "acl:B", "acl:C", "iclr:D"}
    core = cite.core_works(world, kb)
    assert [(w["key"], w["kb_in_degree"]) for w in core] == [("W1", 4), ("W2", 3)]
    # in-degree 2 + flagged key by the LLM -> core
    db.add_ref(world, "acl:B", "W3", source="llm", is_key=True, intent="extends_method")
    world.commit()
    core = cite.core_works(world, kb)
    assert [w["key"] for w in core] == ["W1", "W2", "W3"]
    w3 = core[-1]
    assert w3["citing"] == ["acl:A", "acl:B"] and w3["key_mentions"] == 1
    # a key flag from a paper outside the score>=2 set does not count
    db.add_ref(world, "acl:E", "W5", source="llm", is_key=True)
    world.commit()
    assert "W5" not in [w["key"] for w in cite.core_works(world, kb)]
    assert [w["key"] for w in cite.core_works(world, kb, cap=1)] == ["W1"]


def test_key_reference_mapping(world, oa, no_s2):
    db.set_summary_v2(world, "acl:A", model="glm-5.3-flash", level="fulltext", source_chars=1,
                      data={"key_references": [
                          {"title": "SciFact: Fact or Fiction? Verifying Scientific Claims",
                           "year": 2020, "why": "dataset", "intent": "uses_dataset",
                           "stance": "neutral"},
                          {"title": "Multivers: improving scientific claims verification "
                                    "with weak supervision",
                           "year": 2022, "why": "baseline", "intent": "compares_against",
                           "stance": "contrasts"},
                          {"title": "Unrelated Work About Graphs", "year": 2019, "why": "",
                           "intent": "background", "stance": "neutral"}]})
    # B never cites W5, but its key reference matches the fetched W5 work globally
    db.set_summary_v2(world, "acl:B", model="glm-5.3-flash", level="fulltext", source_chars=1,
                      data={"key_references": [
                          {"title": "Dense Passage Retrieval for Open Domain Question Answering",
                           "year": 2020, "why": "retriever", "intent": "extends_method",
                           "stance": "supports"}]})
    world.commit()
    stats = cite.cite(TOPIC, log=lambda m: None)
    refs = {r["dst"]: r for r in db.refs_of(world, "acl:A")}
    assert refs["W1"]["is_key"] and refs["W1"]["intent"] == "uses_dataset"
    assert refs["W1"]["source"] == "openalex"                 # first source kept
    assert refs["W1"]["note"].startswith("key_ref:scifact fact or fiction")
    assert refs["W3"]["is_key"] and refs["W3"]["stance"] == "contrasts"
    assert not refs["W2"]["is_key"]
    b = {r["dst"]: r for r in db.refs_of(world, "acl:B")}
    assert b["W5"]["source"] == "llm" and b["W5"]["is_key"]
    assert stats["key_ref_links"] == 3 and stats["key_refs_named"] == 4
    # W3 (in-degree 2) is now core because it is a key reference
    assert "W3" in [w["key"] for w in cite.core_works(world, {"acl:A", "acl:B", "acl:C", "iclr:D"})]
    # a new summary replaces the old links (no stale key flags / LLM-only refs)
    db.set_summary_v2(world, "acl:B", model="glm-5.3-flash", level="fulltext", source_chars=1,
                      data={"key_references": []})
    db.set_summary_v2(world, "acl:A", model="glm-5.3-flash", level="fulltext", source_chars=1,
                      data={"key_references": [{"title": "FEVER: a large-scale dataset for "
                                                "Fact Extraction and VERification",
                                                "intent": "uses_dataset", "stance": "neutral"}]})
    world.commit()
    cite.cite(TOPIC, log=lambda m: None)
    refs = {r["dst"]: r for r in db.refs_of(world, "acl:A")}
    assert refs["W2"]["is_key"] and not refs["W1"]["is_key"] and refs["W1"]["note"] is None
    assert not refs["W3"]["is_key"] and refs["W3"]["source"] == "openalex"
    assert "W5" not in {r["dst"] for r in db.refs_of(world, "acl:B")}


@pytest.mark.parametrize("exact_first", [True, False])
def test_key_references_link_a_work_once_per_paper(world, oa, no_s2, exact_first):
    # The real case: "SemEval-2025 Task 3: Mu-SHROOM ..." fuzzy-matched the
    # SemEval-2024 SHROOM work that the next key reference names exactly. That
    # counted 2 links for 1 stored row and let the later title's note win.
    exact = {"title": "SciFact: Fact or Fiction - Verifying Scientific Claims", "year": 2020,
             "why": "dataset", "intent": "uses_dataset", "stance": "neutral"}
    near = {"title": "SciFact-Open: Fact or Fiction - Verifying Scientific Claims", "year": 2021,
            "why": "follow-up", "intent": "extends_method", "stance": "supports"}
    krefs = [exact, near] if exact_first else [near, exact]
    db.set_summary_v2(world, "acl:A", model="glm-5.3-flash", level="fulltext", source_chars=1,
                      data={"key_references": krefs})
    world.commit()
    msgs: list[str] = []
    stats = cite.cite(TOPIC, log=msgs.append)
    w1 = {r["dst"]: r for r in db.refs_of(world, "acl:A")}["W1"]
    assert w1["is_key"] and w1["note"] == "key_ref:scifact fact or fiction verifying scientific claims"
    assert (w1["intent"], w1["stance"]) == ("uses_dataset", "neutral")
    stored = world.execute("SELECT count(*) FROM refs WHERE is_key = 1").fetchone()[0]
    assert stats["key_ref_links"] == stored == 1
    assert stats["key_refs_named"] == 2
    assert ("  key references: 1 of 2 named in 1 summary are linked to a work (a total for "
            "these papers, not new links: each run replaces their earlier links)") in msgs


def test_key_reference_counts_are_totals_not_new_links(world, oa, no_s2):
    db.set_summary_v2(world, "acl:A", model="glm-5.3-flash", level="fulltext", source_chars=1,
                      data={"key_references": [
                          {"title": "FEVER: a large-scale dataset for Fact Extraction and "
                                    "VERification", "intent": "uses_dataset"},
                          {"title": "Unrelated Work About Graphs"}, "not a dict", {"why": "no title"}]})
    world.commit()
    first = cite.cite(TOPIC, log=lambda m: None)
    again = cite.cite(TOPIC, log=lambda m: None)       # nothing new, same totals
    assert (first["key_ref_links"], first["key_refs_named"]) == (1, 2)
    assert (again["key_ref_links"], again["key_refs_named"]) == (1, 2)


def test_rerun_is_cheap(world, oa, no_s2):
    cite.cite(TOPIC, log=lambda m: None)
    n_doi, n_title, n_ids = len(oa.doi_calls), len(oa.title_calls), len(oa.id_calls)
    stats = cite.cite(TOPIC, log=lambda m: None)
    assert (len(oa.doi_calls), len(oa.title_calls), len(oa.id_calls)) == (n_doi, n_title, n_ids)
    assert stats["already_resolved"] == 5


def test_quota_does_not_mark_unresolved(world, oa, no_s2):
    oa.quota_on_doi = True
    stats = cite.cite(TOPIC, log=lambda m: None)
    assert oa.title_calls == []                       # OpenAlex switched off for the run
    assert db.get_paper_work(world, "acl:A") is None  # retried next run, not 'unresolved'
    assert stats.get("unresolved", 0) == 0 and stats["title_skipped"] == 4
    oa.quota_on_doi = False                           # next day: everything resolves
    cite.cite(TOPIC, log=lambda m: None)
    assert db.get_paper_work(world, "acl:A")["openalex_id"] == "WA"


def test_title_budget_cap(world, oa, no_s2):
    oa.by_doi = {}
    stats = cite.cite(TOPIC, max_title_searches=2, s2_fallback=False, log=lambda m: None)
    assert stats["title_searches"] == 2 and stats["title_skipped"] == 2
    assert stats["unresolved"] == 2                    # A, B: looked up and not found
    assert db.get_paper_work(world, "acl:C") is None   # skipped by the budget: retried later



def test_unresolved_marked_and_skipped(pm_db, oa, no_s2):
    add_paper(pm_db, "x:1", "Unknown Paper Nobody Indexed", 2)
    pm_db.commit()
    cite.cite(TOPIC, s2_fallback=False, log=lambda m: None)
    assert db.get_paper_work(pm_db, "x:1")["resolved_via"] == "unresolved"
    assert len(oa.title_calls) == 1
    cite.cite(TOPIC, s2_fallback=False, log=lambda m: None)
    assert len(oa.title_calls) == 1                   # not retried within 7 days
    cite.cite(TOPIC, s2_fallback=False, force=True, log=lambda m: None)
    assert len(oa.title_calls) == 2


def test_s2_fallback(pm_db, oa, monkeypatch):
    add_paper(pm_db, "x:G", "Paper Gee Without Ids", 2)
    add_paper(pm_db, "x:H", "Paper Aitch With Arxiv", 2, arxiv="2602.00002")
    db.upsert_work(pm_db, {"key": "W1", "title": "SciFact", "doi": "10.1/w1"})
    pm_db.commit()
    seen = []

    def match_title(title, **kw):
        return {"paperId": "s2g", "title": title}

    def references(ref, **kw):
        seen.append(ref)
        return [{"citedPaper": {"paperId": "p1", "title": "SciFact", "externalIds": {"DOI": "10.1/W1"}}},
                {"citedPaper": {"paperId": "p2", "title": "Another Work", "year": 2021,
                                "citationCount": 5, "externalIds": {"ArXiv": "2101.00001"}}},
                {"citedPaper": {"paperId": None, "title": "Unresolved Ref, Title"}}]
    monkeypatch.setattr(cite.s2, "match_title", match_title)
    monkeypatch.setattr(cite.s2, "references", references)
    stats = cite.cite(TOPIC, log=lambda m: None)
    assert sorted(seen) == ["ARXIV:2602.00002", "s2g"]
    dsts = {r["dst"] for r in db.refs_of(pm_db, "x:G")}
    assert dsts == {"W1", "s2:p2", "t:unresolved ref title"}     # DOI mapped onto W1
    assert all(r["source"] == "s2" for r in db.refs_of(pm_db, "x:G"))
    assert db.get_work(pm_db, "s2:p2")["arxiv_id"] == "2101.00001"
    pw = db.get_paper_work(pm_db, "x:G")
    assert pw["s2_id"] == "s2g" and pw["resolved_via"] == "s2" and pw["ref_count"] == 3
    assert db.get_work(pm_db, "s2:s2g")["paper_id"] == "x:G"
    assert stats["resolved_s2"] == 2


def test_s2_disabled_after_repeated_failures(pm_db, oa, monkeypatch):
    for i in range(4):
        add_paper(pm_db, f"x:{i}", f"Unindexed paper number {i}", 2)
    pm_db.commit()
    calls = []

    def match_title(title, **kw):
        calls.append(title)
        raise net.NetError("429 storm")
    monkeypatch.setattr(cite.s2, "match_title", match_title)
    stats = cite.cite(TOPIC, log=lambda m: None)
    assert len(calls) == cite.S2_MAX_FAILURES
    assert stats["s2_errors"] == cite.S2_MAX_FAILURES


def test_ids_restrict_resolution(world, oa, no_s2):
    cite.cite(TOPIC, ids=["acl:B"], log=lambda m: None)
    assert oa.doi_calls == [["10.18653/v1/2026.acl-long.2"]]
    assert db.get_paper_work(world, "acl:A") is None


def test_cli_cite(world, oa, no_s2, capsys):
    from papermine import cli
    assert cli.main(["cite", TOPIC, "--no-s2"]) == 0
    assert "core works" in capsys.readouterr().out


def test_duplicate_identities_of_a_paper_are_merged(pm_db):
    for i in range(1, 5):
        add_paper(pm_db, f"p:{i}", f"Paper number {i}", 2)
    db.set_paper_work(pm_db, "p:1", openalex_id="WT")
    for key in ("WT", "WTarxiv", "s2:abc"):          # venue record, arXiv duplicate, S2 key
        db.upsert_work(pm_db, {"key": key, "title": "Paper number 1", "paper_id": "p:1"})
    for src, dst in (("p:2", "WT"), ("p:3", "WTarxiv"), ("p:4", "s2:abc"), ("p:1", "WTarxiv")):
        db.add_ref(pm_db, src, dst, source="openalex")
    db.add_ref(pm_db, "p:3", "WTarxiv", source="llm", is_key=True)
    pm_db.commit()
    km = cite.KeyMap(pm_db)
    assert km.canon("WTarxiv") == km.canon("s2:abc") == "WT" and km.canon("W999") == "W999"
    deg = cite.kb_in_degree(pm_db, {"p:1", "p:2", "p:3", "p:4"})
    assert deg == {"WT": {"p:2", "p:3", "p:4"}}            # self-citation of p:1 excluded
    core = cite.core_works(pm_db, {"p:1", "p:2", "p:3", "p:4"})
    assert core == [{"key": "WT", "citing": ["p:2", "p:3", "p:4"], "kb_in_degree": 3,
                     "key_mentions": 1}]
