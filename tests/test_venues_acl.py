"""ACL Anthology parser + ACL-family registry records, from trimmed real XML fixtures
(tests/fixtures/venues/2026.{acl,findings,fever}.xml; the FEVER file additionally
carries one legacy ``<url hash>`` copy and one ``<removed>`` copy of a real paper)."""

from __future__ import annotations

from pathlib import Path

import pytest

from papermine import net
from papermine.sources import venues
from papermine.sources.venues import acl_anthology as acl
from papermine.sources.venues.registry import VenueSpec

FIX = Path(__file__).parent / "fixtures" / "venues"
RAW = "https://raw.githubusercontent.com/acl-org/acl-anthology/master/data/xml/"


@pytest.fixture()
def fake_net(monkeypatch):
    """Serve ACL collection URLs from fixtures; any other URL fails loudly."""
    calls: list[str] = []

    def fake_fetch(url, **kw):
        url = net.with_params(url, kw.get("params"))
        calls.append(url)
        if url.startswith(RAW):
            f = FIX / url[len(RAW):]
            return f.read_bytes() if f.exists() else None
        raise AssertionError(f"unexpected network call: {url}")

    monkeypatch.setattr(net, "fetch", fake_fetch)
    acl._PARSED.clear()
    return calls


def test_parse_collection_markup_variants():
    papers = list(acl.parse_collection((FIX / "2026.fever.xml").read_bytes()))
    ids = [p.anthology_id for p in papers]
    assert ids == ["2026.fever-1.1", "2026.fever-1.2", "2026.fever-1.3", "2026.fever-1.90"]
    assert not any(i.endswith(".0") for i in ids)          # frontmatter is never a paper
    new, legacy = papers[0], papers[-1]
    assert new.pdf_url == "https://aclanthology.org/2026.fever-1.1.pdf"
    assert new.pdf_hash == "7df1ab41"
    assert legacy.pdf_url == "https://aclanthology.org/2026.fever-1.90.pdf"
    assert legacy.pdf_hash == "0badf00d"
    withdrawn = list(acl.parse_collection((FIX / "2026.fever.xml").read_bytes(), include_withdrawn=True))
    assert [p.withdrawn for p in withdrawn if p.withdrawn] == ["removed"]


def test_flatten_inline_markup():
    import xml.etree.ElementTree as ET
    el = ET.fromstring("<title><fixed-case>S</fixed-case>ci<fixed-case>F</fixed-case>act and "
                       "<tex-math>\\alpha^2</tex-math> <b>bold</b>\n  text</title>")
    assert acl.flatten(el) == "SciFact and $\\alpha^2$ bold text"
    assert acl.flatten(None) is None


def test_fever_records(fake_net):
    recs = list(venues.iter_records("fever-2026"))
    assert len(recs) == 4
    r = recs[0]
    assert r["id"] == "acl:2026.fever-1.1"
    assert r["venue_key"] == "fever-2026" and r["venue_name"] == "FEVER 2026"
    assert (r["tier"], r["track"], r["year"], r["pub_date"]) == ("workshop", "workshop", 2026, "2026-03")
    assert r["doi"] == "10.18653/v1/2026.fever-1.1"
    assert r["landing_url"] == "https://aclanthology.org/2026.fever-1.1/"
    assert r["ext"]["crc32"] == "7df1ab41" and r["ext"]["anthology_id"] == "2026.fever-1.1"
    assert all(isinstance(a, str) and a for a in r["authors"])
    assert r["abstract"] and r["title"]
    assert set(r) >= {"id", "venue_key", "venue_name", "year", "track", "tier", "title", "authors",
                      "abstract", "pdf_url", "landing_url", "doi", "arxiv_id", "openreview_id",
                      "pub_date", "ext"}
    assert fake_net == [RAW + "2026.fever.xml"]


def test_acl_volume_selection_and_tiers(fake_net):
    recs = list(venues.iter_records("acl-2026"))
    vols = {r["ext"]["volume"] for r in recs}
    assert vols == {"2026.acl-long", "2026.acl-short", "2026.findings-acl", "2026.acl-demo",
                    "2026.acl-industry"}                     # no srw / tutorials / other findings
    tiers = {r["ext"]["volume"]: (r["tier"], r["track"]) for r in recs}
    assert tiers["2026.acl-long"] == ("main", "long")
    assert tiers["2026.acl-short"] == ("main", "short")
    assert tiers["2026.findings-acl"] == ("findings", "findings")
    assert tiers["2026.acl-demo"] == ("demo", "demo")
    assert tiers["2026.acl-industry"] == ("industry", "industry")
    by_id = {r["id"]: r for r in recs}
    assert by_id["acl:2026.acl-long.37"]["title"].startswith("$NavA^3$: Understanding")
    assert by_id["acl:2026.acl-long.1232"]["abstract"] is None
    assert by_id["acl:2026.acl-long.24"]["ext"]["awards"] == ["Outstanding Paper"]
    assert by_id["acl:2026.acl-long.24"]["ext"]["revisions"] >= 1
    assert len(by_id) == len(recs)
    # findings collection parsed once even when shared (cached per process)
    list(venues.iter_records("acl-2026"))
    assert len(acl._PARSED) == 2


def test_missing_volume_raises(fake_net):
    spec = VenueSpec(key="x-2026", label="X", year=2026, family="nlp", kind="conference",
                     default=False, source="acl_anthology",
                     params={"collections": ["2026.fever"], "volumes": ["2026.fever-2"]})
    with pytest.raises(net.NetError):
        list(acl.iter_venue(spec))


def test_missing_collection_raises(fake_net):
    spec = VenueSpec(key="x-2027", label="X", year=2027, family="nlp", kind="conference",
                     default=False, source="acl_anthology",
                     params={"collections": ["2027.naacl"], "all_volumes": True})
    with pytest.raises(net.NetError):
        list(acl.iter_venue(spec))


@pytest.mark.parametrize("vol,kind,expected", [
    ("2026.acl-long", "conference", ("main", "long")),
    ("2026.emnlp-main", "conference", ("main", "main")),
    ("2025.emnlp-demos", "conference", ("demo", "demo")),
    ("2026.findings-emnlp", "conference", ("findings", "findings")),
    ("2025.conll-1", "conference", ("main", "main")),
    ("2026.lrec-1", "conference", ("main", "main")),
    ("2026.tacl-1", "journal", ("journal", "journal")),
    ("2025.sdp-1", "workshop", ("workshop", "workshop")),
    ("2026.acl-srw", "conference", ("other", "srw")),
])
def test_classify_volume(vol, kind, expected):
    assert acl.classify_volume(vol, "proceedings", kind) == expected


def test_month_number():
    assert acl.month_number("July") == 7
    assert acl.month_number("July-August") == 7
    assert acl.month_number("06--11 Jul") == 7
    assert acl.month_number("11") == 11
    assert acl.month_number(None) is None
