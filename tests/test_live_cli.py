"""`pm live search` / `pm live status` smoke tests on the temp DB with --dry-llm
(deterministic fake glm; no network)."""

from __future__ import annotations

import io
import time
import types

import pytest

from papermine import cli
from papermine.commands import live as live_cmd
from papermine.live import engine as E
from papermine.live import fake, store
from papermine.store import db


@pytest.fixture
def corpus(pm_env, pm_db):
    pm_env.set(PM_LIVE_BATCH_SIZE="20", PM_LIVE_TITLE_BATCH_SIZE="40", PM_LIVE_QUICK_BATCHES="3")
    return fake.seed_corpus(pm_db, 200)


def _only_search_id(capsys_out: str) -> str:
    line = next(x for x in capsys_out.splitlines() if x.startswith("Search "))
    return line.split()[1]


def test_quick_search_dry_llm_and_status(corpus, capsys):
    assert cli.main(["live", "search", "scientific claim verification", "--dry-llm",
                     "--quick-batches", "2"]) == 0
    out = capsys.readouterr().out
    assert "--dry-llm" in out and "Keyword matches:" in out and "NOT read by glm" in out
    assert "Spec: [fake] scientific claim verification" in out and " V0 " in out
    assert "Plan: 9 batches / 200 papers" in out and "quick search = first 2 batches" in out
    assert out.count("batch ") >= 2 and "Top results" in out
    assert "pm live search --resume" in out and "--full" in out      # can continue
    sid = _only_search_id(out)

    assert cli.main(["live", "status"]) == 0
    st = capsys.readouterr().out
    assert sid in st and "done+" in st and "2/2" in st and "local" in st

    assert cli.main(["live", "search", "--resume", sid, "--full", "--dry-llm"]) == 0
    out = capsys.readouterr().out
    assert "continuing with the full screening" in out
    assert cli.main(["live", "status"]) == 0
    st = capsys.readouterr().out
    assert "9/9" in st and "200/200" in st and "done+" not in st


def test_full_search_needs_confirmation(corpus, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))           # not a terminal
    assert cli.main(["live", "search", "claim verification", "--full", "--dry-llm"]) == 0
    out = capsys.readouterr()
    assert "Full screening: glm reads all 200 papers" in out.out
    assert "pass --yes" in out.err and "Spec saved" in out.out
    sid = _only_search_id(out.out)
    assert cli.main(["live", "search", "--resume", sid, "--dry-llm", "--yes"]) == 0
    assert "full screening done" in capsys.readouterr().out


def test_full_search_interactive_yes(corpus, capsys, monkeypatch):
    class TTY(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdin", TTY("y\n"))
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert cli.main(["live", "search", "claim verification", "--full", "--dry-llm"]) == 0
    assert "full screening done" in capsys.readouterr().out


def test_ctrl_c_pauses_and_resume_finishes(corpus, capsys, monkeypatch):
    real = E.Engine.run_one_glm_task
    calls = {"n": 0}

    def flaky(self):
        calls["n"] += 1
        if calls["n"] == 3:
            raise KeyboardInterrupt
        return real(self)

    monkeypatch.setattr(E.Engine, "run_one_glm_task", flaky)
    assert cli.main(["live", "search", "speech recognition", "--dry-llm"]) == 130
    out = capsys.readouterr()
    assert "Interrupted" in out.err and "is paused" in out.err
    sid = _only_search_id(out.out)
    assert cli.main(["live", "status"]) == 0
    assert "paused" in capsys.readouterr().out
    assert cli.main(["live", "search", "--resume", sid, "--dry-llm"]) == 0
    assert "quick search done" in capsys.readouterr().out


def test_argument_errors(corpus, capsys):
    assert cli.main(["live", "search", "--dry-llm"]) == 2
    assert cli.main(["live", "search", "q", "--resume", "x", "--dry-llm"]) == 2
    assert cli.main(["live", "search", "q", "--quick-batches", "0", "--dry-llm"]) == 2
    assert cli.main(["live", "search", "--resume", "unknown", "--dry-llm"]) == 1
    assert "no local search" in capsys.readouterr().err


def test_status_empty(pm_env, capsys):
    assert cli.main(["live", "status"]) == 0
    assert "No live searches yet" in capsys.readouterr().out


def test_real_glm_errors_are_reported_without_network(corpus, capsys):
    # No --dry-llm and no API key (conftest blanks it): the draft fails 3x, cleanly.
    assert cli.main(["live", "search", "claim verification"]) == 1
    err = capsys.readouterr().err
    assert "spec draft failed 3x" in err and "No Ollama API key" in err


def test_full_screening_plan_line_has_no_quick_clause(corpus, capsys):
    assert cli.main(["live", "search", "claim verification", "--full", "--dry-llm", "--yes"]) == 0
    out = capsys.readouterr().out
    plan = next(x for x in out.splitlines() if x.startswith("Plan: "))
    assert plan.startswith("Plan: 9 batches / 200 papers (") and "quick search" not in plan


def test_resume_picks_up_a_search_left_in_planning(corpus, capsys, monkeypatch):
    """The process died while building the plan (closed terminal, kill): --resume
    plans it again instead of finding "no work left"."""
    eng = E.Engine(db.connect, None, origin="local", **fake.functions())
    sid = eng.create_search("scientific claim verification", "quick")
    eng.run_keyword_jobs()
    eng.run_one_glm_task()                                  # spec drafted: queued
    conn = eng._conn()
    store.update_search(conn, sid, status="planning")
    conn.commit()
    eng.close()
    monkeypatch.setattr(live_cmd, "time", types.SimpleNamespace(
        sleep=lambda s: None, monotonic=time.monotonic))    # no 10 s idle wait on failure
    assert cli.main(["live", "search", "--resume", sid, "--dry-llm"]) == 0
    out = capsys.readouterr().out
    assert "resuming an interrupted run" in out and "quick search done" in out
