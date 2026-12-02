"""Registry API, OpenReview public search, Semantic Scholar client, PDF/abstract
resolution — all offline (net.fetch is monkeypatched)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from papermine import net
from papermine.sources import semanticscholar as s2
from papermine.sources import venues
from papermine.sources.venues import arxiv, openreview_public

FIX = Path(__file__).parent / "fixtures" / "venues"

DEFAULT_KEYS = {
    "acl-2025", "acl-2026", "emnlp-2025", "emnlp-2026", "naacl-2025", "eacl-2026", "aacl-2025",
    "aacl-2026", "coling-2025", "tacl-2025", "tacl-2026", "conll-2025", "conll-2026", "lrec-2026",
    "fever-2025", "fever-2026", "sdp-2025",
    "icml-2025", "icml-2026", "iclr-2025", "iclr-2026", "neurips-2025", "neurips-2026",
    "colm-2025", "colm-2026",
}


def test_registry_contents():
    assert set(venues.default_keys()) == DEFAULT_KEYS
    all_keys = {v.key for v in venues.list_venues()}
    assert all_keys == DEFAULT_KEYS | {"cl-2025", "cl-2026"}
    assert {v.key for v in venues.list_venues(include_optional=False)} == DEFAULT_KEYS
    assert "naacl-2026" not in all_keys and "sdp-2026" not in all_keys
    assert "naacl-2026" in venues.NOTES and "2027" in venues.NOTES["naacl-2026"]
    for v in venues.list_venues():
        assert v.family in ("nlp", "ml") and v.kind in ("conference", "journal", "workshop")
        assert isinstance(v.year, int) and v.label
        if v.family == "ml":
            assert v.openreview_venueid and v.kind == "conference"
    assert venues.get_venue("fever-2025").kind == "workshop"
    assert venues.get_venue("tacl-2026").kind == "journal"
    assert venues.get_venue("cl-2025").default is False
    for k in ("iclr-2026", "neurips-2026", "colm-2025", "colm-2026"):
        assert venues.get_venue(k).has_abstracts is False
    for k in ("icml-2025", "icml-2026", "iclr-2025", "neurips-2025", "acl-2026"):
        assert venues.get_venue(k).has_abstracts is True
    hash(venues.get_venue("acl-2026"))                       # frozen + hashable


def test_get_venue_unknown():
    with pytest.raises(KeyError) as ei:
        venues.get_venue("naacl-2026")
    assert "does not exist" in str(ei.value)
    with pytest.raises(KeyError):
        venues.get_venue("nope-1999")


@pytest.fixture()
def offline(monkeypatch):
    """net.fetch → callable table; records calls. Tests install routes."""
    routes: dict = {}
    calls: list[tuple[str, dict]] = []

    def fake_fetch(url, **kw):
        full = net.with_params(url, kw.get("params"))
        calls.append((full, kw))
        for prefix, handler in routes.items():
            if full.startswith(prefix):
                return handler(full, kw)
        raise net.NetError(f"offline: {full}")

    monkeypatch.setattr(net, "fetch", fake_fetch)
    openreview_public.reset()
    yield routes, calls
    openreview_public.reset()


def test_openreview_search_filters_and_normalises(offline):
    routes, calls = offline
    body = (FIX / "openreview_search.json").read_bytes()
    routes["https://api2.openreview.net/notes/search"] = lambda u, kw: body
    hits = openreview_public.search("claim verification", "NeurIPS.cc/2026/Conference")
    assert len(hits) == 3                                     # ARR submission filtered out
    h = hits[0]
    assert set(h) >= {"forum", "title", "abstract", "authors", "venue", "pdf_url"}
    assert h["forum"] == "jPgQvPpJTX" and h["abstract"] and h["authors"]
    assert h["venue"] == "NeurIPS 2026 poster" and h["pdf_url"] is None
    url = calls[0][0]
    assert "venueid=NeurIPS.cc%2F2026%2FConference" in url and "term=claim+verification" in url


def test_openreview_challenge_gives_up_once(offline, caplog):
    routes, calls = offline

    def challenge(u, kw):
        raise net.ChallengeRequired(403, u)
    routes["https://api2.openreview.net/"] = challenge
    with caplog.at_level(logging.WARNING):
        assert openreview_public.search("fact checking", "ICLR.cc/2026/Conference") == []
        assert openreview_public.search("claim", "ICLR.cc/2026/Conference") == []
    assert len(calls) == 1                                    # blocked for the rest of the run
    assert sum("challenge" in r.message.lower() for r in caplog.records) == 1


def test_openreview_title_lookup(offline):
    routes, calls = offline
    body = (FIX / "openreview_search.json").read_bytes()
    routes["https://api2.openreview.net/notes/search"] = lambda u, kw: body
    hit = openreview_public.title_lookup(
        "DECEIVE-AFC: Adversarial Claim Attacks against Search-Enabled LLM-based Fact-Checking Systems",
        "NeurIPS.cc/2026/Conference")
    assert hit and hit["forum"] == "iB7Jo0DIUm"
    assert "content=title" in calls[0][0]
    assert openreview_public.title_lookup("Completely unrelated title words", "NeurIPS.cc/2026/Conference") is None


def _json(obj):
    return json.dumps(obj).encode()


def test_s2_match_title_verifies(offline, monkeypatch):
    routes, calls = offline
    monkeypatch.setattr(net, "s2_api_key", lambda: "k-test")
    paper = {"paperId": "p1", "title": "Coordinating Search-Informed Reasoning and Reasoning-Guided "
             "Search in Claim Verification", "year": 2025, "externalIds": {"ArXiv": "2506.07528"}}
    routes[s2.API + "/paper/search/match"] = lambda u, kw: _json({"data": [paper]})
    got = s2.match_title(paper["title"])
    assert got["paperId"] == "p1" and s2.arxiv_id(got) == "2506.07528"
    assert calls[0][1]["headers"]["x-api-key"] == "k-test"
    assert s2.match_title("A different paper about something else entirely") is None


def test_s2_references_paginate(offline):
    routes, calls = offline
    pages = {0: {"offset": 0, "next": 2, "data": [{"citedPaper": {"paperId": "a"}},
                                                  {"citedPaper": {"paperId": "b"}}]},
             2: {"offset": 2, "data": [{"citedPaper": {"paperId": "c"}}]}}

    def refs(u, kw):
        off = int(u.split("offset=")[1].split("&")[0]) if "offset=" in u else 0
        return _json(pages[off])
    routes[s2.API + "/paper/ARXIV:2506.07528/references"] = refs
    out = s2.references("ARXIV:2506.07528", page_size=2)
    assert [r["citedPaper"]["paperId"] for r in out] == ["a", "b", "c"]


def test_s2_batch_chunks(offline):
    routes, calls = offline

    def batch(u, kw):
        ids = kw["data"]["ids"]
        assert len(ids) <= 500 and "fields=title" in u
        return _json([{"paperId": i} if not i.endswith("7") else None for i in ids])
    routes[s2.API + "/paper/batch"] = batch
    ids = [f"CorpusId:{i}" for i in range(1203)]
    out = s2.batch(ids, "title")
    assert len(out) == 1203 and len(calls) == 3
    assert out[7] is None and out[8] == {"paperId": "CorpusId:8"}


def test_resolve_pdf_url_chain(offline):
    routes, _ = offline
    assert venues.resolve_pdf_url({"pdf_url": "https://aclanthology.org/x.pdf"}) == "https://aclanthology.org/x.pdf"
    rec = {"venue_key": "iclr-2026", "pdf_url": None, "title": "T",
           "ext": {"proc_hash": "0" * 32, "proc_track": "Conference"}}
    assert venues.resolve_pdf_url(rec).startswith("https://proceedings.iclr.cc/paper_files/paper/2026/file/")
    assert venues.resolve_pdf_url({"pdf_url": None, "arxiv_id": "arXiv:2101.00001v2"}) == \
        "https://arxiv.org/pdf/2101.00001"
    routes[s2.API + "/paper/search/match"] = lambda u, kw: _json(
        {"data": [{"paperId": "x", "title": "DECEIVE-AFC Paper", "externalIds": {"ArXiv": "2602.02569"}}]})
    rec = {"venue_key": "neurips-2026", "title": "DECEIVE-AFC Paper",
           "pdf_url": "https://openreview.net/pdf?id=iB7Jo0DIUm", "ext": {}}
    assert venues.resolve_pdf_url(rec) == "https://arxiv.org/pdf/2602.02569"


def test_resolve_pdf_url_none_when_s2_down(offline):
    rec = {"venue_key": "neurips-2026", "title": "Unknown", "pdf_url": None, "ext": "{}"}
    assert venues.resolve_pdf_url(rec) is None


def test_fetch_abstract_falls_back_to_openreview(offline):
    routes, _ = offline
    body = (FIX / "openreview_search.json").read_bytes()
    routes["https://api2.openreview.net/notes/search"] = lambda u, kw: body
    rec = {"id": "openreview:jPgQvPpJTX", "venue_key": "neurips-2026", "abstract": None,
           "title": "Selective Answering for Medical VQA via Parallel Independent Claim Verification",
           "ext": {"or_venueid": "NeurIPS.cc/2026/Conference"}}
    assert venues.fetch_abstract(rec)
    assert venues.fetch_abstract({"abstract": "already"}) == "already"


def test_fetch_abstract_none_when_everything_fails(offline):
    rec = {"id": "x", "venue_key": "colm-2026", "abstract": None, "title": "Nothing Known",
           "ext": {"proc_hash": "1" * 32}}
    assert venues.fetch_abstract(rec) is None


def test_arxiv_helpers():
    assert arxiv.normalize("https://arxiv.org/abs/2506.07528v3") == "2506.07528"
    assert arxiv.normalize("arXiv:2506.07528v3", keep_version=True) == "2506.07528v3"
    assert arxiv.normalize("hep-th/9901001") == "hep-th/9901001"
    assert arxiv.normalize("not an id") is None
    assert arxiv.pdf_url("2506.07528") == "https://arxiv.org/pdf/2506.07528"
    assert arxiv.abs_url("arXiv:2506.07528") == "https://arxiv.org/abs/2506.07528"
    assert arxiv.find_ids("see arXiv:2101.00001 and https://arxiv.org/abs/2202.12345v2") == \
        ["2101.00001", "2202.12345"]
