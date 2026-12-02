"""Integration: the corpus → screen → kb → dashboard modules work together on one
temp DB (real topic module, real venue registry, no network, no LLM)."""

from __future__ import annotations

import json

from papermine import cli
from papermine.llm import ollama
from papermine.pipeline import contract, screen
from papermine.sources import venues
from papermine.store import db
from papermine.topics import claim_verification as cv

TOPIC = "claim-verification"


def _rec(pid, title, abstract, venue_key="acl-2026"):
    spec = venues.get_venue(venue_key)
    return {"id": pid, "venue_key": venue_key, "venue_name": spec.label, "year": spec.year,
            "track": "long", "tier": "main", "title": title, "abstract": abstract,
            "authors": ["A. Author"], "pub_date": f"{spec.year}-07",
            "landing_url": f"https://example.org/{pid}"}


CORPUS = [
    _rec("acl:sv", "SciVer: Multimodal Scientific Claim Verification",
         "We verify scientific claims over tables and charts against SciFact baselines."),
    _rec("acl:fc", "Automated Fact-Checking of Viral Posts", "We check claims with web search."),
    # ordinary words that FTS5 (case-insensitive) confuses with InSight / CoVer / SAFE
    _rec("acl:noise", "Probing Representations",
         "We give insights and cover safe defaults while verifying that claims hold."),
    _rec("acl:mt", "Efficient Transformers for Machine Translation", "We speed up decoding."),
]


def _seed(pm_db):
    for r in CORPUS:
        db.upsert_corpus(pm_db, r)
    pm_db.commit()


def test_screen_to_dashboard_pipeline(pm_db, tmp_path):
    _seed(pm_db)
    st = screen.screen(TOPIC, abstracts=False)
    hits = {h["paper_id"]: h for h in db.get_topic_hits(pm_db, TOPIC)}
    assert st["candidates"] == len(hits) == 2
    assert hits["acl:sv"]["provisional"] == 3 and hits["acl:fc"]["provisional"] == 1
    assert "acl:noise" not in hits            # case-sensitive name confirmation
    db.upsert_judgment(pm_db, TOPIC, "acl:sv", judge="claude-opus-5-5", score=3,
                       variants=["V0_core_scv"], rationale="core")
    db.upsert_judgment(pm_db, TOPIC, "acl:fc", judge="glm-5.3-flash", score=1,
                       variants=["V13_open_domain_transfer"], rationale="general")
    pm_db.commit()
    out = tmp_path / "data"
    assert cli.main(["dashboard", "claim_verification", "--out", str(out)]) == 0
    assert contract.validate_dashboard_dir(out) == []
    papers = json.loads((out / "papers.json").read_text())
    assert [p["id"] for p in papers] == ["acl:sv", "acl:fc"]
    assert papers[0]["judgment"]["judge"] == "claude-opus-5-5"
    meta = json.loads((out / "meta.json").read_text())
    assert meta["topic"]["key"] == TOPIC and meta["counts"]["candidates"] == 2
    assert len(meta["topic"]["variants"]) == len(cv.VARIANT_META)


def test_kb_commands_canonicalise_topic(pm_db, tmp_path, capsys):
    _seed(pm_db)
    assert cli.main(["dashboard", "no-such-topic", "--out", str(tmp_path / "x")]) == 2
    assert "unknown topic" in capsys.readouterr().err
    # fetch/summarize/cite accept unregistered keys (judgments are stored by key) with a warning
    assert cli.main(["fetch", "no-such-topic"]) == 0
    assert "warning: unknown topic" in capsys.readouterr().err


def test_summary_calls_go_through_chat_with_same_think(pm_env, monkeypatch):
    """prompts_v2 uses ollama.chat: on truncation it retries once with a bigger
    num_predict at the SAME think level (never downgraded)."""
    from papermine.llm import prompts_v2

    pm_env.set(OLLAMA_API_KEY="test-key")
    calls = []

    def fake(prompt, *, think, num_predict, **kw):
        calls.append((think, num_predict))
        if len(calls) == 1:
            raise ollama.OllamaTruncated("cut", content="")
        return ollama.LLMReply(content="{}", thinking="", eval_count=1, done_reason="stop")

    monkeypatch.setattr(ollama, "_chat_once", fake)
    assert prompts_v2._complete("p", system="s") == "{}"
    assert calls == [("max", 32000), ("max", 65536)]
