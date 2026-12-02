"""C1: glm batch pre-screen (llm/screening.py) and the LLM stage of pipeline/screen.py.
``ollama.chat_json`` is monkeypatched: no network, no LLM."""

from __future__ import annotations

import json
import re

import pytest

from papermine.config import CFG
from papermine.llm import ollama, screening
from papermine.pipeline import screen
from papermine.store import db
from papermine.topics import claim_verification as cv

TOPIC = "claim-verification"


def _items(n, prefix="acl:p"):
    return [{"id": f"{prefix}{i}", "title": f"Scientific claim verification paper {i}",
             "abstract": f"We verify scientific claims, part {i}.", "venue": "ACL 2026", "year": 2026}
            for i in range(n)]


def _ids_in(prompt: str) -> list[str]:
    return [json.loads(line)["id"] for line in prompt.split("PAPERS (one JSON object per line):\n", 1)[1]
            .splitlines() if line.startswith("{")]


def _answer(pid, score=2, **kw):
    d = {"id": pid, "score": score, "variants": ["V0_core_scv"], "d": 2, "m": 3, "f": 1,
         "datasets": ["SciFact"], "methods": [], "frameworks": [], "evidence_modality": "abstract",
         "domain": "biomed", "rationale": "Verifies scientific claims."}
    d.update(kw)
    return d


@pytest.fixture
def fake_llm(monkeypatch):
    """Records calls; answers every paper with score 2 unless ``behaviour`` overrides."""
    state = {"calls": [], "behaviour": None}

    def chat_json(prompt, *, system=None, expected=None, **kw):
        ids = _ids_in(prompt)
        state["calls"].append({"prompt": prompt, "system": system, "expected": expected, "ids": ids, **kw})
        if state["behaviour"]:
            return state["behaviour"](ids, len(state["calls"]))
        return [_answer(i) for i in ids]

    monkeypatch.setattr(ollama, "chat_json", chat_json)
    return state


# --------------------------------------------------------------------------- prompt / options
def test_prompt_contains_rubric_variants_schema_and_items():
    items = _items(2)
    items[1]["abstract"] = None
    p = screening.build_prompt(cv, items)
    assert cv.RUBRIC.strip().splitlines()[0] in p and "Final score" in p
    for m in cv.VARIANT_META:
        assert f"- {m['key']}: {m['label']}" in p
    for k in ('"score"', '"variants"', '"d"', '"m"', '"f"', '"datasets"', '"methods"', '"frameworks"',
              '"evidence_modality"', '"domain"', '"rationale"'):
        assert k in p
    assert _ids_in(p) == ["acl:p0", "acl:p1"]
    assert '"abstract": null' in p


def test_long_abstract_is_clipped():
    it = _items(1)[0]
    it["abstract"] = "word " * 5000
    payload = json.loads(screening.build_prompt(cv, [it]).splitlines()[-1])
    assert len(payload["abstract"]) <= screening.MAX_ABSTRACT_CHARS


def test_llm_options_use_screen_model_and_high_thinking(pm_env):
    pm_env.set(PM_MODEL_SCREEN="glm-test")
    o = screening.llm_options()
    assert o["model"] == "glm-test"
    assert o["think"] in ("max", "high")            # never lower than high (user requirement)
    assert o["num_predict"] >= 32000 and o["num_ctx"] >= 131072


# --------------------------------------------------------------------------- parsing
def test_parse_results_validates_and_coerces():
    items = _items(6)
    raw = {"results": [
        _answer("acl:p0", score="3", variants=["V0", "V4_multimodal_table_chart", "bogus"],
                datasets="SciFact, SciTab", rationale=" ".join(["w"] * 80)),
        {"id": "acl:p1", "score": 5},                                   # out of range -> dropped
        {"id": "unknown", "score": 2},                                  # unknown id -> dropped
        {"id": " ACL:P2 ", "score": 1.0, "D": "2", "M": 1, "F": None,
         "methods": ["MultiVerS", "multivers", ""], "evidence_modality": "Table"},
        {"n": 4, "score": 0, "variants": "V13"},                        # id missing: use "n"
        _answer("acl:p0", score=0),                                     # duplicate -> first wins
        "not a dict",
        {"id": "acl:p5", "score": True},                                # bool is not a score
    ]}
    out = screening.parse_results(cv, items, raw)
    assert [r["id"] for r in out] == ["acl:p0", "acl:p2", "acl:p3"]
    a, b, c = out
    assert a["score"] == 3 and a["variants"] == ["V0_core_scv", "V4_multimodal_table_chart"]
    assert a["datasets"] == ["SciFact", "SciTab"]
    assert len(a["rationale"].split()) <= screening.MAX_RATIONALE_WORDS + 1
    assert (b["score"], b["d"], b["m"], b["f"]) == (1, 2, 1, None)
    assert b["methods"] == ["MultiVerS"] and b["evidence_modality"] == "table"
    assert c["score"] == 0 and c["variants"] == ["V13_open_domain_transfer"]
    for r in out:
        assert set(r) == {"id", "score", "variants", "d", "m", "f", "datasets", "methods",
                          "frameworks", "evidence_modality", "domain", "rationale"}


def test_parse_results_tolerates_garbage():
    assert screening.parse_results(cv, _items(2), None) == []
    assert screening.parse_results(cv, _items(2), "oops") == []
    assert screening.parse_results(cv, _items(2), [{"id": ["x"], "score": 1}]) == []
    one = screening.parse_results(cv, _items(2), _answer("acl:p1"))     # a bare object
    assert [r["id"] for r in one] == ["acl:p1"]


# --------------------------------------------------------------------------- screen_batch
def test_screen_batch_calls_model_with_list_schema(fake_llm, pm_env):
    pm_env.set(PM_MODEL_SCREEN="glm-x")
    out = screening.screen_batch(cv, _items(3))
    assert [r["id"] for r in out] == ["acl:p0", "acl:p1", "acl:p2"]
    (call,) = fake_llm["calls"]
    assert call["expected"] is list and call["model"] == "glm-x"
    assert call["system"] == screening.SYSTEM and call["think"] in ("max", "high")


def test_screen_batch_retries_missing_once(fake_llm):
    fake_llm["behaviour"] = lambda ids, n: [_answer(i) for i in ids if n > 1 or i != "acl:p1"]
    out = screening.screen_batch(TOPIC, _items(3))
    assert [r["id"] for r in out] == ["acl:p0", "acl:p1", "acl:p2"]
    assert [c["ids"] for c in fake_llm["calls"]] == [["acl:p0", "acl:p1", "acl:p2"], ["acl:p1"]]


def test_screen_batch_missing_twice_is_omitted(fake_llm):
    fake_llm["behaviour"] = lambda ids, n: [_answer(i) for i in ids if i != "acl:p1"]
    out = screening.screen_batch(cv, _items(3))
    assert [r["id"] for r in out] == ["acl:p0", "acl:p2"] and len(fake_llm["calls"]) == 2


def test_screen_batch_splits_on_truncation(fake_llm):
    def behaviour(ids, n):
        if len(ids) > 2:
            raise ollama.OllamaTruncated("too long")
        return [_answer(i) for i in ids]
    fake_llm["behaviour"] = behaviour
    out = screening.screen_batch(cv, _items(5))
    assert [r["id"] for r in out] == [f"acl:p{i}" for i in range(5)]
    assert [len(c["ids"]) for c in fake_llm["calls"]] == [5, 2, 3, 1, 2]   # halves until it fits


def test_screen_batch_empty(fake_llm):
    assert screening.screen_batch(cv, []) == [] and fake_llm["calls"] == []


# --------------------------------------------------------------------------- pipeline LLM stage
@pytest.fixture
def candidates(pm_db):
    """23 papers that all hit V0 (provisional 3) + one V13-only paper (provisional 1)."""
    for i in range(23):
        db.upsert_corpus(pm_db, {"id": f"acl:p{i:02d}", "venue_key": "acl-2026", "venue_name": "ACL 2026",
                                 "year": 2026, "title": f"Scientific claim verification study {i}",
                                 "abstract": "We study SciFact."})
    db.upsert_corpus(pm_db, {"id": "acl:fc", "venue_key": "acl-2026", "venue_name": "ACL 2026",
                             "year": 2026, "title": "Fact checking social media posts"})
    pm_db.commit()
    return pm_db


def test_llm_stage_batches_commits_and_resumes(candidates, fake_llm, pm_env):
    pm_env.set(OLLAMA_API_KEY="dummy-key-for-tests")
    st = screen.screen(TOPIC, llm=True, abstracts=False, llm_min_provisional=2)
    llm = st["llm"]
    assert [len(c["ids"]) for c in fake_llm["calls"]] == [10, 10, 3]
    assert llm["screened"] == 23 and llm["candidates"] == 23 and llm["scores"]["2"] == 23
    js = db.get_judgments(candidates, TOPIC)
    assert len(js) == 23 and {j["judge"] for j in js} == {CFG.models.screen}
    assert {j["pass"] for j in js} == {"abstract"} and js[0]["datasets"] == ["SciFact"]
    assert "acl:fc" not in {j["paper_id"] for j in js}          # provisional 1 < 2
    # resumable: a second run only sends what is still unjudged
    fake_llm["calls"].clear()
    st2 = screen.screen(TOPIC, llm=True, abstracts=False)
    assert [c["ids"] for c in fake_llm["calls"]] == [["acl:fc"]]
    assert st2["llm"]["already_judged"] == 23


def test_llm_stage_limit(candidates, fake_llm, pm_env):
    pm_env.set(OLLAMA_API_KEY="dummy-key-for-tests")
    st = screen.screen(TOPIC, llm=True, abstracts=False, limit=4)
    assert st["llm"]["screened"] == 4 and sum(len(c["ids"]) for c in fake_llm["calls"]) == 4


def test_llm_stage_without_key_does_not_call(candidates, fake_llm):
    st = screen.screen(TOPIC, llm=True, abstracts=False)
    assert fake_llm["calls"] == [] and "key" in st["llm"]["error"]
    assert st["candidates"] == 24                                    # FTS stage still ran


def test_llm_stage_aborts_after_repeated_failures(candidates, fake_llm, pm_env):
    pm_env.set(OLLAMA_API_KEY="dummy-key-for-tests")

    def boom(ids, n):
        raise ollama.OllamaError("HTTP 503")
    fake_llm["behaviour"] = boom
    st = screen.screen(TOPIC, llm=True, abstracts=False)
    assert len(fake_llm["calls"]) == screen.MAX_CONSECUTIVE_LLM_FAILURES
    assert st["llm"]["failed_batches"] == 3 and "aborted" in st["llm"]["error"]
    assert db.get_judgments(candidates, TOPIC) == []


def test_targeted_ids_rejudge(candidates, fake_llm, pm_env):
    pm_env.set(OLLAMA_API_KEY="dummy-key-for-tests")
    db.upsert_judgment(candidates, TOPIC, "acl:p01", judge=CFG.models.screen, score=0)
    candidates.commit()
    st = screen.screen(TOPIC, llm=True, ids=["acl:p01", "acl:fc"], abstracts=False)
    assert [c["ids"] for c in fake_llm["calls"]] == [["acl:p01", "acl:fc"]]
    assert st["llm"]["screened"] == 2 and "candidates" not in st      # corpus-wide stages skipped
    assert db.final_judgment(candidates, TOPIC, "acl:p01")["score"] == 2
    with pytest.raises(KeyError, match="not in corpus"):
        screen.screen(TOPIC, llm=True, ids=["acl:nope"], abstracts=False)


def test_rationale_never_contains_prompt_injection_ids(fake_llm, pm_env):
    """Answers for ids outside the batch are ignored (no writes for unknown papers)."""
    fake_llm["behaviour"] = lambda ids, n: [_answer("acl:other")] + [_answer(i) for i in ids]
    out = screening.screen_batch(cv, _items(2))
    assert {r["id"] for r in out} == {"acl:p0", "acl:p1"}
    assert all(re.match(r"acl:p\d", r["id"]) for r in out)
