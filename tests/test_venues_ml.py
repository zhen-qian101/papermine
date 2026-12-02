"""ML venues (PMLR, proceedings sites, virtual-site dumps) from trimmed real fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from papermine import net
from papermine.sources import venues
from papermine.sources.venues import ml, pmlr, proceedings, virtual_dump

FIX = Path(__file__).parent / "fixtures" / "venues"

URLS = {
    "https://proceedings.mlr.press/v306/assets/bib/bibliography.bib": "pmlr_v306.bib",
    "https://icml.cc/static/virtual/data/icml-2026-orals-posters.json": "icml-2026-orals-posters.json",
    "https://proceedings.iclr.cc/paper_files/paper/2026": "iclr_2026_list.html",
    "https://iclr.cc/static/virtual/data/iclr-2026-orals-posters.json": "iclr-2026-orals-posters.json",
    "https://proceedings.iclr.cc/paper_files/paper/2026/hash/0021c2cb1b9b6a71ac478ea52a93b25a-Abstract-Conference.html":
        "iclr_2026_abstract.html",
    "https://colmweb.org/2025/AcceptedPapers.html": "colm_2025_accepted.html",
    "https://proceedings.colm.cc/paper_files/paper/2025": "colm_2025_list.html",
    "https://papers.nips.cc/paper_files/paper/2025": "neurips_2025_year.html",
    "https://papers.nips.cc/paper_files/paper/2025/vol38-main-conference": "neurips_2025_main.html",
}


@pytest.fixture()
def fake_net(monkeypatch):
    calls: list[str] = []

    def fake_fetch(url, **kw):
        url = net.with_params(url, kw.get("params"))
        calls.append(url)
        if url in URLS:
            return (FIX / URLS[url]).read_bytes()
        raise net.NetError(f"offline test: {url}")

    monkeypatch.setattr(net, "fetch", fake_fetch)
    return calls


def test_pmlr_bib_parsing():
    es = pmlr.parse_bib((FIX / "pmlr_v306.bib").read_text("utf-8"))
    assert len(es) == 5
    assert es[0]["key"] == "pmlr-v306-abas26a"
    assert es[0]["title"] == "TUR-DPO: Topology- and Uncertainty-Aware Direct Preference Optimization"
    assert es[0]["authors"][0] == "Abdulhady Abas"
    assert es[0]["pdf"].endswith("/abas26a.pdf") and es[0]["abstract"].startswith("Aligning")
    assert "Matéo Mahaut" in es[2]["authors"] and "Emanuele Rodolà" in es[2]["authors"]
    assert es[3]["title"].startswith("OmniAID:")
    assert pmlr.short_key("pmlr-v306-abas26a") == "abas26a"


def test_icml_merge_pmlr_with_dump(fake_net):
    recs = {r["title"]: r for r in venues.iter_records("icml-2026")}
    assert len(recs) == 6                                    # 5 PMLR + 1 dump-only position paper
    tur = recs["TUR-DPO: Topology- and Uncertainty-Aware Direct Preference Optimization"]
    assert tur["id"].startswith("openreview:") and tur["openreview_id"]
    assert tur["abstract"] and tur["pdf_url"].endswith(".pdf")
    assert tur["ext"]["pmlr_key"] == "abas26a" and tur["ext"]["in_proceedings"] is True
    assert tur["pub_date"] == "2026-07" and tur["tier"] == "main"
    pref = next(r for t, r in recs.items() if t.startswith("What Preferences Can"))
    assert pref["ext"]["decision"] == "oral"                 # Oral event row promotes the tier
    omni = next(r for t, r in recs.items() if t.startswith("OmniAID"))
    assert omni["openreview_id"] and omni["ext"]["openreview_title"].startswith("OmniAID: Decoupling Semantic and")
    falling = next(r for t, r in recs.items() if t.startswith("Falling Trees"))
    assert falling["openreview_id"]                          # retitled; matched on identical authors
    pos = next(r for r in recs.values() if r["track"] == "position")
    assert pos["pdf_url"] is None and pos["ext"]["in_proceedings"] is False
    assert pos["landing_url"].startswith("https://openreview.net/forum?id=")
    assert not any(t.startswith("RouteFinder") for t in recs)  # TMLR row dropped


def test_iclr_2026_list_plus_dump(fake_net):
    recs = list(venues.iter_records("iclr-2026"))
    assert venues.get_venue("iclr-2026").has_abstracts is False
    assert len(recs) == 4                                    # 3 camera-ready + 1 oral without proceedings
    by_title = {r["title"]: r for r in recs}
    mag = by_title["MAGREF: Masked Guidance for Any-Reference Video Generation with Subject Disentanglement"]
    assert mag["pdf_url"] == ("https://proceedings.iclr.cc/paper_files/paper/2026/file/"
                              "0021c2cb1b9b6a71ac478ea52a93b25a-Paper-Conference.pdf")
    assert mag["landing_url"].endswith("-Abstract-Conference.html")
    assert mag["ext"]["proc_hash"] == "0021c2cb1b9b6a71ac478ea52a93b25a"
    assert mag["id"] == f"openreview:{mag['openreview_id']}"
    assert mag["abstract"] is None
    oral = [r for r in recs if r["ext"].get("decision") == "oral"]
    assert len(oral) == 1 and oral[0]["ext"]["in_proceedings"] is False
    assert not any("Chicken" in r["title"] for r in recs)    # blog-post row dropped
    # abstract on demand from the proceedings abstract page
    assert venues.fetch_abstract(mag).startswith("We tackle the task of any-reference video generation")


def test_proceedings_parsers():
    items = proceedings.parse_list((FIX / "neurips_2025_main.html").read_text("utf-8"), 2025)
    assert [i["track"] for i in items] == ["Conference", "Datasets_and_Benchmarks_Track", "Position_Paper_Track"]
    assert all(len(i["hash"]) == 32 and i["title"] and i["authors"] for i in items)
    year = (FIX / "neurips_2025_year.html").read_text("utf-8")
    assert proceedings.main_volume_link(year, 2025) == "/paper_files/paper/2025/vol38-main-conference"
    page = proceedings.parse_abstract_page((FIX / "iclr_2026_abstract.html").read_text("utf-8"))
    assert page["abstract"].startswith("We tackle") and "<" not in page["abstract"]
    assert page["pdf_url"].startswith("https://proceedings.iclr.cc/") and page["pub_date"] == "2026-04-20"


def test_neurips_list_follows_main_volume(fake_net):
    items = proceedings.list_papers("neurips", 2025)
    assert len(items) == 3 and items[0]["pdf_url"].startswith("https://papers.nips.cc/")
    assert "https://papers.nips.cc/paper_files/paper/2025/vol38-main-conference" in fake_net


def test_colm_2025_accepted_page_is_authoritative(fake_net):
    recs = list(venues.iter_records("colm-2025"))
    titles = {r["title"] for r in recs}
    assert len(recs) == 3 and not any(t.startswith("Mamba") for t in titles)   # stray 2024 paper dropped
    assert all(r["openreview_id"] for r in recs)
    assert sum(1 for r in recs if r["pdf_url"]) == 2          # one accepted paper missing from proceedings
    spot = next(r for r in recs if r["title"].startswith("Understanding R1-Zero"))
    assert spot["ext"]["decision"] == "spotlight"
    award = next(r for r in recs if r["title"].startswith("Hidden in plain sight"))
    assert "Outstanding" in award["ext"]["award"]


def test_dump_accepted_dedupes_and_filters():
    import json
    rows = json.loads((FIX / "iclr-2026-orals-posters.json").read_text("utf-8"))["results"]
    acc = virtual_dump.accepted(rows, ["ICLR.cc/2026/Conference"])
    assert len(acc) == 4 and all(a["forum"] for a in acc)
    assert virtual_dump.normalize_decision("Accept (spotlight poster)") == "spotlight"
    assert virtual_dump.normalize_decision("Accept (regular)") == "poster"
    assert virtual_dump.normalize_decision("Accept") == "accept"


def _proc(t, a, h=None):
    return {"title": t, "authors": a, "proc_hash": h}


def _dump(t, a, h=None):
    return {"title": t, "authors": a, "proc_hash": h, "forum": "f-" + t[:3]}


def test_merge_passes():
    P, D = _proc, _dump
    procs = [P("Exact Title", ["Ann Lee"]), P("By Hash", ["Bo Chen"], "abc"),
             P("Fuzzy Matching Of Retitled Papers Works", ["Cy Diaz", "Di Eng"]),
             P("Totally New Name", ["Ed Fox", "Fay Gu"]), P("Lonely", ["Zed Q"])]
    dump = [D("exact title", ["Ann Lee"]), D("Something else", ["Bo Chen"], "abc"),
            D("Fuzzy Matching of Retitled Paper Works", ["Cy Diaz", "Di Eng"]),
            D("An Older Working Title", ["Fay Gu", "Ed Fox"]), D("Dump Only", ["Yu R"])]
    pairs = ml.merge(procs, dump)
    got = {(p or {}).get("title"): (d or {}).get("title") for p, d in pairs}
    assert got["Exact Title"] == "exact title"
    assert got["By Hash"] == "Something else"
    assert got["Fuzzy Matching Of Retitled Papers Works"] == "Fuzzy Matching of Retitled Paper Works"
    assert got["Totally New Name"] == "An Older Working Title"
    assert got["Lonely"] is None and got[None] == "Dump Only"
