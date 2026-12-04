"""``pm live export``: readable Markdown copies of live searches."""
from __future__ import annotations

import pytest

from papermine.live import engine as E
from papermine.live import export as ex
from papermine.live import fake
from papermine.store import db

DIGEST = {
    "tldr": "A tiny verifier that checks claims against tables.",
    "paper_type": "new_method",
    "research_areas": ["fact verification", "tables"],
    "task": {"summary": "Verify a claim against a table.", "input": "claim + table",
             "output": "supported / refuted"},
    "contribution": {"novelty": "First table verifier under 100M parameters.",
                     "items": [{"statement": "A 90M model", "type": "model"}]},
    "results": {"summary": "Beats a 7B baseline.",
                "items": [{"setting": "SciTab", "metric": "F1", "value": "71.2",
                           "best_baseline": "Llama-7B", "baseline_value": "65.0",
                           "outcome": "better"}]},
    "limitations": {"author_stated": ["English only"], "evident": ["one domain"]},
    "key_references": [{"title": "SciTab", "year": 2023, "why": "evaluation data",
                        "intent": "uses_dataset"}],
}


@pytest.fixture
def done_search(pm_env, pm_db):
    pm_env.set(PM_LIVE_BATCH_SIZE="20", PM_LIVE_TITLE_BATCH_SIZE="40", PM_LIVE_QUICK_BATCHES="3",
               PM_LIVE_RANDOM_EVERY="4")
    fake.seed_corpus(pm_db, 120)
    eng = E.Engine(db.connect, None, origin="hub", draft=fake.draft, score=fake.score,
                   rescore=fake.rescore, digest=fake.digest, log=lambda m: None)
    try:
        eng.handle_command({"cmd_id": 1, "kind": "search.create", "search_id": "srchA",
                            "payload": {"query": "scientific claim verification", "mode": "quick"}})
        for _ in range(200):
            eng.run_keyword_jobs()
            if not eng.run_one_glm_task() and not eng.has_fast_work():
                break
        results = eng.results("srchA")
    finally:
        eng.close()
    assert results, "the fake scorer should flag some papers"
    return results


def test_export_writes_spec_results_digest_and_index(done_search, pm_db, tmp_path):
    top = done_search[0]
    pid = top["paper"]["id"]
    db.set_digest(pm_db, pid, version="v3", model="glm-5.3-flash", think="max", level="fulltext",
                  source_chars=42_000, coverage={}, checks={"pass_rate": 0.9}, data=DIGEST,
                  seconds=90.0)
    db.set_summary_v2(pm_db, pid, model="glm-5.3-flash", level="fulltext", source_chars=40_000,
                      data={"tldr": "Curated one-line summary."})
    pm_db.commit()

    out = tmp_path / "exports"
    written, unknown = ex.export(db.connect, ["srchA", "nope"], out)
    assert unknown == ["nope"]
    assert written == [out / "srchA.md"]
    md = (out / "srchA.md").read_text()

    # header, spec, groups
    assert md.startswith("# ")
    assert "“scientific claim verification”" in md
    assert "**Search id:** `srchA`" in md and "the dashboard" in md
    assert "## Topic spec" in md and "**Variants:**" in md and "**Rubric:**" in md
    assert "## Score 3: core" in md or "## Score 2: a variant" in md
    assert "## Score 1: adjacent work" in md
    # every flagged paper is listed once, with its id and glm's reason
    for r in done_search:
        assert md.count(f"`{r['paper']['id']}`") == 1
    assert f"glm: {' '.join(top['why'].split())}" in md or "glm (title only):" in md
    # the digest and the curated summary of the top paper
    assert "Digest (fulltext text, 42,000 characters, 90% of evidence quotes verified)" in md
    assert "**TL;DR:** A tiny verifier that checks claims against tables." in md
    assert "**Results:** Beats a 7B baseline. SciTab F1 71.2 vs Llama-7B 65.0 [better]" in md
    assert "**Key references:** SciTab (2023): evaluation data" in md
    assert f"Curated summary (fulltext): Curated one-line summary. Full summary: `./pm show {pid}`" in md
    # quick search: unread papers are not called irrelevant
    assert "Unread is not irrelevant." in md

    index = (out / "index.md").read_text()
    assert "[srchA.md](srchA.md)" in index
    assert "| quick | done |" in index


def test_min_score_and_abstract_options(done_search):
    md3 = ex.search_markdown(db.connect, "srchA", min_score=3, abstracts="none")
    assert "## Score 1: adjacent work" not in md3 and "## Score 2" not in md3
    assert "this file lists scores 3 to 3" in md3
    assert "\n> " not in md3                     # no abstracts at all

    md_all = ex.search_markdown(db.connect, "srchA", abstracts="all")
    ones = [r for r in done_search if r["score"] == 1 and r["input"] != "title"]
    if ones:                                       # score-1 abstracts only with "all"
        md_strong = ex.search_markdown(db.connect, "srchA")
        assert md_all.count("\n> ") > md_strong.count("\n> ")
    with pytest.raises(ValueError):
        ex.search_markdown(db.connect, "srchA", abstracts="some")


def test_unknown_search_and_empty_index(pm_env, tmp_path):
    assert ex.search_markdown(db.connect, "missing") is None
    written, unknown = ex.export(db.connect, [], tmp_path / "x")
    assert written == [] and unknown == []
    assert "(no live searches yet)" in (tmp_path / "x" / "index.md").read_text()


def test_cli_export_stdout_and_files(done_search, tmp_path, capsys):
    from papermine import cli

    assert cli.main(["live", "export", "srchA", "--stdout", "--min-score", "2"]) == 0
    assert "**Search id:** `srchA`" in capsys.readouterr().out

    out = tmp_path / "cli-out"
    assert cli.main(["live", "export", "--all", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert str(out / "srchA.md") in printed and (out / "srchA.md").exists()

    assert cli.main(["live", "export"]) == 2              # nothing named
    assert cli.main(["live", "export", "a", "b", "--stdout"]) == 2
    assert cli.main(["live", "export", "missing", "--out", str(out)]) == 1
