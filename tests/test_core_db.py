"""store/db.py: schema, v0.3 helpers (SPEC §3) and legacy-table fixes."""

from __future__ import annotations

import sqlite3

import pytest

from papermine.config import CFG
from papermine.store import db


def _rec(pid="acl:2026.acl-long.1", **kw):
    r = {"id": pid, "venue_key": "acl-2026", "venue_name": "ACL 2026", "year": 2026,
         "track": "long", "tier": "main", "title": "Scientific claim verification at scale",
         "authors": ["Ada Lovelace", "Alan Turing"],
         "abstract": "We verify scientific claims against retrieved evidence.",
         "ext": {"crc32": "abc"}}
    r.update(kw)
    return r


# --------------------------------------------------------------------------- connection
def test_db_lives_under_temp_root(pm_env):
    assert CFG.db_path == pm_env.root / "papermine.db"
    with db.session() as conn:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == db.BUSY_TIMEOUT_MS
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    for t in ("papers", "edges", "corpus", "corpus_fts", "topic_hits", "judgments",
              "summaries", "works", "refs", "paper_works", "runs"):
        assert t in tables
    assert pm_env.root.joinpath("papermine.db").exists()


def test_init_db_idempotent(pm_db):
    db.init_db()
    db.init_db()
    assert pm_db.execute("SELECT count(*) FROM corpus").fetchone()[0] == 0


def test_legacy_db_is_migrated(pm_env):
    pm_env.root.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(CFG.db_path)
    raw.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT NOT NULL, year INTEGER,
          authors TEXT DEFAULT '[]', venue TEXT, doi TEXT, cited_by INTEGER DEFAULT 0,
          abstract TEXT, pdf_path TEXT, note_path TEXT, depth INTEGER DEFAULT 0,
          contribution TEXT, dataset TEXT, methods TEXT, summary TEXT,
          topics TEXT DEFAULT '[]', added_at TEXT DEFAULT (datetime('now')), summarized_at TEXT);
        CREATE TABLE edges (src TEXT NOT NULL, dst TEXT NOT NULL, rel TEXT NOT NULL,
          theme TEXT, note TEXT, PRIMARY KEY (src, dst, rel));
        INSERT INTO papers (id, title, depth, pdf_path, contribution, summarized_at)
          VALUES ('W1', 'Old', 0, '/x.pdf', 'c', datetime('now')),
                 ('W2', 'Older', 1, NULL, 'c', datetime('now'));
        INSERT INTO edges VALUES ('W1', 'W2', 'builds_on', 'Theme A', NULL);
    """)
    raw.commit()
    raw.close()
    db.init_db()
    with db.session() as conn:
        rows = {r["id"]: r for r in conn.execute("SELECT * FROM papers")}
        assert (rows["W1"]["summary_level"], rows["W1"]["summary_source"]) == ("full", "fulltext")
        assert (rows["W2"]["summary_level"], rows["W2"]["summary_source"]) == ("brief", "abstract")
        e = conn.execute("SELECT * FROM edges").fetchone()
        assert e["raw_theme"] == "Theme A" and e["consolidated"] == 0


# --------------------------------------------------------------------------- corpus
def test_upsert_get_corpus_roundtrip(pm_db):
    db.upsert_corpus(pm_db, _rec())
    got = db.get_corpus(pm_db, "acl:2026.acl-long.1")
    assert got["authors"] == ["Ada Lovelace", "Alan Turing"]
    assert got["ext"] == {"crc32": "abc"}
    assert got["venue_key"] == "acl-2026" and got["year"] == 2026
    assert got["updated_at"] and got["ingested_at"]
    assert db.get_corpus(pm_db, "nope") is None


def test_upsert_corpus_coalesces_and_merges_ext(pm_db):
    db.upsert_corpus(pm_db, _rec())
    db.upsert_corpus(pm_db, {"id": "acl:2026.acl-long.1", "abstract": None, "authors": [],
                             "doi": "10.1/x", "ext": {"decision": "oral"}, "bogus": 1})
    got = db.get_corpus(pm_db, "acl:2026.acl-long.1")
    assert got["abstract"].startswith("We verify")          # None keeps stored value
    assert got["authors"] == ["Ada Lovelace", "Alan Turing"]  # empty list keeps stored
    assert got["doi"] == "10.1/x"
    assert got["ext"] == {"crc32": "abc", "decision": "oral"}


def test_upsert_corpus_new_record_requires_core_fields(pm_db):
    with pytest.raises(ValueError):
        db.upsert_corpus(pm_db, {"id": "x:1", "title": "T"})


def test_iter_corpus_and_counts(pm_db):
    db.upsert_corpus(pm_db, _rec("acl:1"))
    db.upsert_corpus(pm_db, _rec("acl:2", abstract=None))
    db.upsert_corpus(pm_db, _rec("pmlr:v1/a", venue_key="icml-2026", venue_name="ICML 2026"))
    assert [r["id"] for r in db.iter_corpus(pm_db)] == ["acl:1", "acl:2", "pmlr:v1/a"]
    only = list(db.iter_corpus(pm_db, venue_keys=["icml-2026"]))
    assert [r["id"] for r in only] == ["pmlr:v1/a"] and only[0]["ext"] == {"crc32": "abc"}
    assert db.corpus_counts(pm_db) == {
        "acl-2026": {"papers": 2, "with_abstract": 1},
        "icml-2026": {"papers": 1, "with_abstract": 1},
    }


def test_set_corpus_fields(pm_db):
    db.upsert_corpus(pm_db, _rec())
    db.set_corpus_fields(pm_db, "acl:2026.acl-long.1", pdf_path="/p.pdf", text_chars=1234,
                         ext={"k": 1})
    got = db.get_corpus(pm_db, "acl:2026.acl-long.1")
    assert (got["pdf_path"], got["text_chars"], got["ext"]) == ("/p.pdf", 1234, {"k": 1})
    with pytest.raises(ValueError):
        db.set_corpus_fields(pm_db, "acl:2026.acl-long.1", nope=1)
    with pytest.raises(ValueError):
        db.set_corpus_fields(pm_db, "acl:2026.acl-long.1", **{"id": "x; DROP TABLE corpus"})


def test_corpus_fts_triggers(pm_db):
    db.upsert_corpus(pm_db, _rec("acl:1", abstract="retrieval augmented fact checking"))
    db.upsert_corpus(pm_db, _rec("pmlr:2", venue_key="icml-2026", venue_name="ICML 2026",
                                 title="Other", abstract="diffusion models for images"))
    assert db.fts_corpus_ids(pm_db, "checking") == ["acl:1"]       # insert trigger (+porter)
    assert db.fts_corpus_ids(pm_db, "diffusion") == ["pmlr:2"]
    db.set_corpus_fields(pm_db, "acl:1", abstract="entailment based verification")
    assert db.fts_corpus_ids(pm_db, "checking") == []               # update trigger: old gone
    assert db.fts_corpus_ids(pm_db, "entailment") == ["acl:1"]
    db.upsert_corpus(pm_db, {"id": "pmlr:2", "abstract": "claim verification benchmark"})
    assert db.fts_corpus_ids(pm_db, "verification") == ["acl:1", "pmlr:2"] or \
        set(db.fts_corpus_ids(pm_db, "verification")) == {"acl:1", "pmlr:2"}
    assert db.fts_corpus_ids(pm_db, "verification", venue_keys=["icml-2026"]) == ["pmlr:2"]
    db.set_corpus_fields(pm_db, "acl:1", pdf_path="/x.pdf")         # non-text column update
    assert db.fts_corpus_ids(pm_db, "entailment") == ["acl:1"]
    pm_db.execute("DELETE FROM corpus WHERE id = 'acl:1'")           # delete trigger
    assert db.fts_corpus_ids(pm_db, "entailment") == []
    db.rebuild_corpus_fts(pm_db)
    assert db.fts_corpus_ids(pm_db, "benchmark") == ["pmlr:2"]
    # FTS integrity check passes for the external-content index
    pm_db.execute("INSERT INTO corpus_fts(corpus_fts) VALUES ('integrity-check')")


# --------------------------------------------------------------------------- topic hits
def test_topic_hits(pm_db):
    db.set_topic_hit(pm_db, "cv", "a", variant_hits=["scv"], name_hits=["SciFact"], provisional=3)
    db.set_topic_hit(pm_db, "cv", "b", variant_hits=[], name_hits=[], provisional=0,
                     channel="openreview")
    db.set_topic_hit(pm_db, "other", "a", variant_hits=["x"], name_hits=[], provisional=1)
    hits = db.get_topic_hits(pm_db, "cv")
    assert [h["paper_id"] for h in hits] == ["a", "b"]
    assert hits[0]["variant_hits"] == ["scv"] and hits[0]["name_hits"] == ["SciFact"]
    assert hits[1]["channel"] == "openreview"
    assert [h["paper_id"] for h in db.get_topic_hits(pm_db, "cv", min_provisional=1)] == ["a"]
    db.set_topic_hit(pm_db, "cv", "a", variant_hits=["afc"], name_hits=[], provisional=1)
    assert db.get_topic_hits(pm_db, "cv")[0]["variant_hits"] == ["afc"]


# --------------------------------------------------------------------------- judgments
def _judge(conn, pid, judge, pass_, score, ts, **kw):
    db.upsert_judgment(conn, "cv", pid, judge=judge, pass_=pass_, score=score,
                       judged_at=ts, **kw)


def test_upsert_and_get_judgments(pm_db):
    db.upsert_judgment(pm_db, "cv", "p1", judge="glm-5.3-flash", score=2, variants=["scv"],
                       d=1, m=2, f=0, datasets=["SciFact"], methods=["NLI"],
                       frameworks=["DSPy"], evidence_modality="text", domain="biomed",
                       rationale="r")
    js = db.get_judgments(pm_db, "cv", "p1")
    assert len(js) == 1
    j = js[0]
    assert (j["score"], j["pass"], j["variants"], j["datasets"], j["methods"],
            j["frameworks"]) == (2, "abstract", ["scv"], ["SciFact"], ["NLI"], ["DSPy"])
    assert (j["d"], j["m"], j["f"], j["domain"], j["rationale"]) == (1, 2, 0, "biomed", "r")
    assert j["judged_at"]
    # same key -> replaced, not duplicated
    db.upsert_judgment(pm_db, "cv", "p1", judge="glm-5.3-flash", score=1)
    js = db.get_judgments(pm_db, "cv")
    assert len(js) == 1 and js[0]["score"] == 1 and js[0]["variants"] == []
    with pytest.raises(ValueError):
        db.upsert_judgment(pm_db, "cv", "p1", judge="x", score=4)
    with pytest.raises(ValueError):
        db.upsert_judgment(pm_db, "cv", "p1", judge="x", score=1, pass_="title")


def test_judged_at_iso_is_normalised(pm_db):
    _judge(pm_db, "p", "claude-opus-5-5", "abstract", 3, "2026-12-01T10:00:00Z")
    assert db.get_judgments(pm_db, "cv", "p")[0]["judged_at"] == "2026-12-01 10:00:00"


def test_final_judgment_precedence(pm_db):
    # glm full-text and newest, but a curated (non-glm) judgment exists -> curated wins
    _judge(pm_db, "p", "glm-5.3-flash", "fulltext", 0, "2026-12-02 00:00:00")
    _judge(pm_db, "p", "claude-opus-5-5", "abstract", 3, "2026-11-01 00:00:00")
    assert db.final_judgment(pm_db, "cv", "p")["judge"] == "claude-opus-5-5"
    # among curated: fulltext beats a NEWER abstract judgment
    _judge(pm_db, "p", "claude-opus-5-5", "fulltext", 2, "2026-11-05 00:00:00")
    _judge(pm_db, "p", "claude-sonnet", "abstract", 1, "2026-11-30 00:00:00")
    fj = db.final_judgment(pm_db, "cv", "p")
    assert (fj["judge"], fj["pass"], fj["score"]) == ("claude-opus-5-5", "fulltext", 2)
    # same class and pass -> latest judged_at wins
    _judge(pm_db, "p", "human", "fulltext", 1, "2026-11-20 00:00:00")
    assert db.final_judgment(pm_db, "cv", "p")["judge"] == "human"
    # glm only: fulltext over abstract, then latest
    _judge(pm_db, "q", "glm-5.3-flash", "abstract", 3, "2026-12-01 00:00:00")
    _judge(pm_db, "q", "glm-5.3-flash", "fulltext", 1, "2026-10-01 00:00:00")
    assert db.final_judgment(pm_db, "cv", "q")["score"] == 1
    assert db.final_judgment(pm_db, "cv", "nobody") is None


def test_final_judgment_treats_configured_screen_model_as_auto(pm_env, pm_db):
    pm_env.set(PM_MODEL_SCREEN="qwen-screener")
    _judge(pm_db, "p", "qwen-screener", "fulltext", 3, "2026-12-02 00:00:00")
    _judge(pm_db, "p", "claude-opus-5-5", "abstract", 0, "2026-01-01 00:00:00")
    assert db.final_judgment(pm_db, "cv", "p")["judge"] == "claude-opus-5-5"


def test_final_scores(pm_db):
    _judge(pm_db, "b", "glm-5.3-flash", "abstract", 2, "2026-12-01 00:00:00")
    _judge(pm_db, "a", "glm-5.3-flash", "abstract", 1, "2026-12-01 00:00:00")
    _judge(pm_db, "a", "claude-opus-5-5", "abstract", 3, "2026-11-01 00:00:00")
    db.upsert_judgment(pm_db, "other-topic", "c", judge="glm-5.3-flash", score=3)
    fs = db.final_scores(pm_db, "cv")
    assert list(fs) == ["a", "b"]
    assert fs["a"]["score"] == 3 and fs["a"]["judge"] == "claude-opus-5-5"
    assert fs["b"]["score"] == 2


# --------------------------------------------------------------------------- summaries v2
def test_summary_v2(pm_db):
    assert db.get_summary_v2(pm_db, "p") is None
    db.set_summary_v2(pm_db, "p", model="glm-5.3-flash", level="abstract", source_chars=900,
                      data={"tldr": "t", "datasets": [{"name": "SciFact", "role": "existing"}]})
    s = db.get_summary_v2(pm_db, "p")
    assert (s["model"], s["level"], s["source_chars"]) == ("glm-5.3-flash", "abstract", 900)
    assert s["data"]["datasets"][0]["name"] == "SciFact" and s["created_at"]
    db.set_summary_v2(pm_db, "p", model="glm-5.3-flash", level="fulltext", source_chars=90000,
                      data={"tldr": "u"})
    s = db.get_summary_v2(pm_db, "p")
    assert (s["level"], s["data"]) == ("fulltext", {"tldr": "u"})
    with pytest.raises(ValueError):
        db.set_summary_v2(pm_db, "p", model="m", level="brief", source_chars=1, data={})


# --------------------------------------------------------------------------- works / refs
def test_works_upsert_coalesce(pm_db):
    db.upsert_work(pm_db, {"key": "W1", "title": "FEVER", "year": 2018, "cited_by": 10})
    db.upsert_work(pm_db, {"key": "W1", "title": None, "doi": "10.18653/v1/N18-1074",
                           "cited_by": 12})
    w = db.get_work(pm_db, "W1")
    assert (w["title"], w["year"], w["doi"], w["cited_by"]) == \
        ("FEVER", 2018, "10.18653/v1/N18-1074", 12)
    assert db.get_work(pm_db, "W2") is None


def test_add_ref_upsert_semantics(pm_db):
    db.add_ref(pm_db, "p", "W1", source="openalex")
    db.add_ref(pm_db, "p", "W1", source="llm", is_key=True, intent="uses_dataset",
               stance="neutral")
    db.add_ref(pm_db, "p", "W1", source="llm", is_key=False, intent=None, note="n")
    db.add_ref(pm_db, "p", "W0", source="s2")
    refs = db.refs_of(pm_db, "p")
    assert [r["dst"] for r in refs] == ["W0", "W1"]
    r = refs[1]
    assert r["is_key"] is True                       # OR-ed
    assert (r["intent"], r["stance"], r["note"]) == ("uses_dataset", "neutral", "n")
    assert r["source"] == "openalex"                 # first source kept
    assert refs[0]["is_key"] is False


def test_paper_works(pm_db):
    db.set_paper_work(pm_db, "p", openalex_id="W9", ref_count=42, resolved_via="doi")
    db.set_paper_work(pm_db, "p", s2_id="abc")
    pw = db.get_paper_work(pm_db, "p")
    assert (pw["openalex_id"], pw["s2_id"], pw["ref_count"], pw["resolved_via"]) == \
        ("W9", "abc", 42, "doi")
    assert db.get_paper_work(pm_db, "q") is None


def test_runs(pm_db):
    rid = db.start_run(pm_db, "screen", {"topic": "cv"})
    db.finish_run(pm_db, rid, {"hits": 3})
    row = pm_db.execute("SELECT * FROM runs WHERE id = ?", (rid,)).fetchone()
    assert row["cmd"] == "screen" and row["finished_at"]
    assert '"hits": 3' in row["stats"] and '"topic": "cv"' in row["args"]


# --------------------------------------------------------------------------- legacy fixes
def test_upsert_paper_keeps_min_depth_and_note_path(pm_db):
    db.upsert_paper(pm_db, {"id": "WA", "title": "A", "depth": 0, "note_path": "papers/a.md",
                            "refs": ["W1", "W2"]})
    db.upsert_paper(pm_db, {"id": "WA", "title": "A", "depth": 2, "note_path": "papers/b.md"})
    row = db.get_paper(pm_db, "WA")
    assert row["depth"] == 0 and row["note_path"] == "papers/a.md"
    db.upsert_paper(pm_db, {"id": "WB", "title": "B", "depth": 2})
    db.upsert_paper(pm_db, {"id": "WB", "title": "B", "depth": 1})
    assert db.get_paper(pm_db, "WB")["depth"] == 1
    assert db.paper_refs(pm_db)["WA"] == {"W1", "W2"}
    assert db.note_path_owner(pm_db, "papers/a.md") == "WA"


def test_set_summary_does_not_stamp_empty(pm_db):
    db.upsert_paper(pm_db, {"id": "W1", "title": "T"})
    assert db.set_summary(pm_db, "W1", contribution="", dataset="", methods="", summary="") \
        is False
    assert not db.is_summarized(pm_db, "W1")
    assert db.set_summary(pm_db, "W1", contribution="c", dataset="", methods="", summary="",
                          level="full", source="abstract")
    row = db.get_paper(pm_db, "W1")
    assert row["summarized_at"] and row["summary_level"] == "full"


def test_add_edge_theme_tracking(pm_db):
    db.add_edge(pm_db, "a", "b", "builds_on", theme="Dynamic Benchmarking", note="r")
    db.apply_theme_mapping(pm_db, {"Dynamic Benchmarking": "Benchmarking"})
    e = pm_db.execute("SELECT * FROM edges").fetchone()
    assert (e["theme"], e["raw_theme"], e["consolidated"]) == \
        ("Benchmarking", "Dynamic Benchmarking", 1)
    # same raw label again -> canonical kept
    db.add_edge(pm_db, "a", "b", "builds_on", theme="Dynamic Benchmarking")
    e = pm_db.execute("SELECT * FROM edges").fetchone()
    assert (e["theme"], e["consolidated"], e["note"]) == ("Benchmarking", 1, "r")
    # a different raw label -> needs re-consolidation
    db.add_edge(pm_db, "a", "b", "builds_on", theme="Leaderboards")
    e = pm_db.execute("SELECT * FROM edges").fetchone()
    assert (e["theme"], e["raw_theme"], e["consolidated"]) == ("Leaderboards", "Leaderboards", 0)
    # theme-less re-add keeps everything
    db.add_edge(pm_db, "a", "b", "builds_on")
    assert pm_db.execute("SELECT theme FROM edges").fetchone()[0] == "Leaderboards"


def test_apply_theme_mapping_is_single_step(pm_db):
    db.add_edge(pm_db, "a", "b", "builds_on", theme="Alpha")
    db.add_edge(pm_db, "c", "d", "builds_on", theme="Zeta")
    changed = db.apply_theme_mapping(pm_db, {"Alpha": "Zeta", "Zeta": "Beta"})
    themes = dict(pm_db.execute("SELECT src, theme FROM edges").fetchall())
    assert themes == {"a": "Zeta", "c": "Beta"}      # no chained Alpha -> Zeta -> Beta
    assert changed == 2 and db.count_themes(pm_db) == 2
    assert db.theme_labels(pm_db, consolidated=False) == []
    # full re-grouping works from the raw labels
    db.apply_theme_mapping(pm_db, {"Alpha": "Greek", "Zeta": "Greek"}, full=True)
    assert db.all_themes(pm_db) == ["Greek"]
    assert db.theme_labels(pm_db, raw=True) == ["Alpha", "Zeta"]


def test_safe_fts_query():
    assert db.safe_fts_query('zero-shot "x" AND') == '"zero-shot" """x""" "AND"'
    assert db.safe_fts_query("   ") == ""
