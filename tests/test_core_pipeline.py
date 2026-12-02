"""pipeline/build.py + maintain.py + store/vault.py end-to-end with stubbed
OpenAlex, PDF download and LLM (no network)."""

from __future__ import annotations

import pytest

from papermine.config import CFG
from papermine.llm import ollama, prompts
from papermine.pipeline import build, maintain
from papermine.sources import openalex, pdf as pdfmod
from papermine.store import db, vault


def W(wid, title, year=2020, refs=(), abstract="An abstract.", cited=10):
    return openalex.Work(id=wid, title=title, year=year, authors=["A. Author"], doi=None,
                         venue="Venue", cited_by=cited, abstract=abstract, pdf_url=None,
                         landing_url=None, topics=[], referenced_works=list(refs))


class Stubs:
    def __init__(self, monkeypatch, works):
        self.works = {w.id: w for w in works}
        self.calls = {"summ": [], "sel": 0, "mine": 0, "canon": 0}
        self.select = {}          # paper id -> [(ref id, theme)]
        self.fail_summary = set()
        self.canon_error = None
        self.mp = monkeypatch
        mp = monkeypatch
        mp.setattr(openalex, "resolve_title", self.resolve_title)
        mp.setattr(openalex, "get_works", lambda ids: [self.works[i] for i in ids
                                                       if i in self.works])
        mp.setattr(pdfmod, "download_any", lambda urls, pid: None)
        mp.setattr(prompts, "summarize_paper", self.summarize)
        mp.setattr(prompts, "select_related", self.select_related)
        mp.setattr(prompts, "extract_related_from_text", self.mine)
        mp.setattr(prompts, "canonicalize_themes", self.canon)
        mp.setattr(prompts, "assign_themes", lambda new, canon: {t: t for t in new})

    def resolve_title(self, title, **kw):
        return next((w for w in self.works.values() if w.title == title), None)

    def summarize(self, *, title, abstract, full_text, brief=False):
        self.calls["summ"].append((title, brief))
        if title in self.fail_summary:
            raise ollama.OllamaError("boom")
        if not (full_text or abstract):
            return {k: "" for k in prompts.SUMMARY_FIELDS}
        tag = "BRIEF" if brief else "FULL"
        return {"contribution": f"{tag} {title}", "dataset": "d", "methods": "m",
                "summary": "s"}

    def select_related(self, *, title, summary, related_text, candidates, top_k=8):
        self.calls["sel"] += 1
        pid = next(w.id for w in self.works.values() if w.title == title)
        return [{"id": i, "theme": t, "reason": "r"} for i, t in self.select.get(pid, [])]

    def mine(self, **kw):
        self.calls["mine"] += 1
        return []

    def canon(self, labels):
        self.calls["canon"] += 1
        if self.canon_error:
            raise self.canon_error
        return {t: t for t in labels}


def _paper(pid):
    with db.session() as conn:
        return db.get_paper(conn, pid)


def test_depth_kept_minimal_and_summary_upgraded(monkeypatch):
    s = Stubs(monkeypatch, [W("WA", "Ay Paper", refs=["WC"]), W("WC", "Cee Paper"),
                            W("WB", "Bee Paper", refs=["WA"])])
    s.select = {"WA": [("WC", "Lineage")], "WB": [("WA", "Lineage")]}
    res = build.add_paper("Ay Paper", max_depth=1)
    assert res["papers"] == 2 and isinstance(res["themes"], int)
    assert _paper("WC")["contribution"] == "BRIEF Cee Paper"
    assert _paper("WC")["summary_level"] == "brief"
    # user now asks for C directly -> full summary replaces the brief one
    build.add_paper("Cee Paper", max_depth=0)
    c = _paper("WC")
    assert c["contribution"] == "FULL Cee Paper" and c["depth"] == 0
    # B reaches A at depth 1: A stays a depth-0 root
    build.add_paper("Bee Paper", max_depth=1)
    assert _paper("WA")["depth"] == 0
    assert ("Ay Paper", False) in s.calls["summ"]
    # A's full summary is cached (not redone) when reached as a related work
    assert s.calls["summ"].count(("Ay Paper", True)) == 0


def test_empty_summary_not_stamped_and_retried(monkeypatch):
    s = Stubs(monkeypatch, [W("WN", "New Paper", abstract=None)])
    build.add_paper("New Paper", max_depth=0)
    assert not _paper("WN")["summarized_at"]
    s.works["WN"].abstract = "Now there is an abstract."
    build.add_paper("New Paper", max_depth=0)
    assert _paper("WN")["contribution"] == "FULL New Paper"


def test_mode_a_children_keep_refs_and_mode_b_needs_full_text(monkeypatch):
    s = Stubs(monkeypatch, [W("R", "Root", refs=["C1"]), W("C1", "Child", refs=["G1"]),
                            W("G1", "Grandchild"), W("M", "Modeb Paper")])
    s.select = {"R": [("C1", "T")], "C1": [("G1", "T")]}
    build.add_paper("Root", max_depth=2)
    assert s.calls["sel"] == 2 and s.calls["mine"] == 0
    build.add_paper("Modeb Paper", max_depth=1)      # no refs, no PDF -> no LLM mining
    assert s.calls["mine"] == 0


def test_llm_failure_is_skipped_not_fatal(monkeypatch):
    s = Stubs(monkeypatch, [W("WA", "Ay Paper", refs=["WC"]), W("WC", "Cee Paper")])
    s.select = {"WA": [("WC", "Lineage")]}
    s.fail_summary = {"Cee Paper"}
    res = build.add_paper("Ay Paper", max_depth=1)
    assert res["errors"] == 1 and res["papers"] == 2
    assert not _paper("WC")["summarized_at"]
    assert (CFG.vault_dir / "papers").joinpath(_paper("WC")["note_path"][7:]).exists()


def test_slug_collision_gets_id_suffix(monkeypatch):
    t1 = "FEVER: a Large-scale Dataset for Fact Extraction and VERification"
    t2 = "FEVER: a large-scale dataset for fact extraction and verification"
    s = Stubs(monkeypatch, [W("WD1", t1, year=2018, refs=["WD2"]), W("WD2", t2, year=2018)])
    s.select = {"WD1": [("WD2", "Datasets")]}
    build.add_paper(t1, max_depth=1)
    p1, p2 = _paper("WD1")["note_path"], _paper("WD2")["note_path"]
    assert p1 != p2 and p2.endswith("-wd2.md")
    assert (CFG.vault_dir / p1).exists() and (CFG.vault_dir / p2).exists()


def test_cross_links_both_directions_with_preexisting(monkeypatch):
    Stubs(monkeypatch, [W("WQ", "Queue Paper", refs=["WX"]), W("WX", "Ex Paper"),
                            W("WP", "Pee Paper", refs=["WQ"])])
    build.add_paper("Queue Paper", max_depth=0)          # WQ cites WX (not in base yet)
    build.add_paper("Ex Paper", max_depth=0)             # incoming link WQ -> WX
    build.add_paper("Pee Paper", max_depth=0)            # outgoing link WP -> WQ
    with db.session() as conn:
        edges = {(e["src"], e["dst"], e["theme"]) for e in db.builds_on_edges(conn)}
    assert ("WQ", "WX", None) in edges and ("WP", "WQ", None) in edges
    note = (CFG.vault_dir / _paper("WP")["note_path"]).read_text()
    assert "theme/related" not in note and "[[related|" not in note
    assert "Also cites (in this base)" in note


def test_vault_rebuilt_even_if_consolidation_fails(monkeypatch):
    s = Stubs(monkeypatch, [W("WA", "Ay Paper", refs=["WC", "WE"]), W("WC", "Cee Paper"),
                            W("WE", "Ee Paper")])
    s.select = {"WA": [("WC", "Theme One"), ("WE", "Theme Two")]}
    s.canon_error = ollama.OllamaJSONError("bad json")
    res = build.add_paper("Ay Paper", max_depth=1)
    assert s.calls["canon"] == 1 and res["themes"] == 2
    papers = sorted(p.name for p in (CFG.vault_dir / "papers").glob("*.md"))
    assert len(papers) == 3
    hubs = sorted(p.stem for p in (CFG.vault_dir / "themes").glob("*.md"))
    assert hubs == ["theme-one", "theme-two"]


def test_bfs_failure_still_rebuilds_vault(monkeypatch):
    s = Stubs(monkeypatch, [W("WA", "Ay Paper", refs=["WC"]), W("WC", "Cee Paper")])

    def quota(ids):
        raise openalex.QuotaError("out of budget")

    monkeypatch.setattr(openalex, "get_works", quota)
    with pytest.raises(openalex.QuotaError):
        build.add_paper("Ay Paper", max_depth=1)
    assert (CFG.vault_dir / _paper("WA")["note_path"]).exists()
    assert s.calls["canon"] == 0


def test_vault_preserves_user_content(monkeypatch):
    s = Stubs(monkeypatch, [W("WA", "Ay Paper", refs=["WC"]), W("WC", "Cee Paper")])
    s.select = {"WA": [("WC", "Lineage")]}
    build.add_paper("Ay Paper", max_depth=1)
    papers_dir = CFG.vault_dir / "papers"
    note = CFG.vault_dir / _paper("WA")["note_path"]
    note.write_text(note.read_text() + "\nMY PERSONAL NOTE\n")
    (papers_dir / "my-reading-list.md").write_text("# mine\n")
    (CFG.vault_dir / "themes" / "custom-hub.md").write_text("# my hub\n")
    (papers_dir / "orphan.md").write_text(
        "---\ntitle: \"x\"\ngenerated_by: papermine\n---\n\nold\n")
    maintain.consolidate_themes(use_llm=False)
    assert "MY PERSONAL NOTE" in note.read_text()
    assert "generated_by: papermine" in note.read_text()
    assert (papers_dir / "my-reading-list.md").exists()
    assert (CFG.vault_dir / "themes" / "custom-hub.md").exists()
    assert not (papers_dir / "orphan.md").exists()


def test_incremental_consolidation_only_sends_new_labels(monkeypatch):
    s = Stubs(monkeypatch, [W("WA", "Ay Paper", refs=["WC", "WE"]), W("WC", "Cee Paper"),
                            W("WE", "Ee Paper"), W("WB", "Bee Paper", refs=["WC"])])
    s.select = {"WA": [("WC", "Dyn Bench"), ("WE", "Static Bench")],
                "WB": [("WC", "Bench New")]}
    monkeypatch.setattr(prompts, "canonicalize_themes",
                        lambda labels: {t: "Benchmarking" for t in labels})
    seen = {}

    def assign(new, canon):
        seen["new"], seen["canon"] = list(new), list(canon)
        return {t: "Benchmarking" for t in new}

    monkeypatch.setattr(prompts, "assign_themes", assign)
    build.add_paper("Ay Paper", max_depth=1)
    with db.session() as conn:
        assert db.all_themes(conn) == ["Benchmarking"]
    build.add_paper("Bee Paper", max_depth=1)
    assert seen == {"new": ["Bench New"], "canon": ["Benchmarking"]}
    with db.session() as conn:
        assert db.all_themes(conn) == ["Benchmarking"]
        assert set(db.theme_labels(conn, raw=True)) == {"Dyn Bench", "Static Bench",
                                                         "Bench New"}


def test_md_text_neutralises_injection():
    s = vault.md_text("![](https://evil/p.png) <iframe src=x> [[other-note]]")
    assert "![" not in s and "<iframe" not in s and "[[" not in s
    assert vault._alias("a|b]] [[c") == "a/b)) ((c"
