"""live/spec.py: prompt, normalisation of glm output and user edits, hashing,
and the draft call with an injected fake LLM (no network, no glm)."""

from __future__ import annotations

import json

import pytest

from papermine.config import CFG
from papermine.live import spec as S


def _raw(**over):
    d = {
        "label": "Scientific claim verification",
        "rewritten_query": "Verifying scientific claims against evidence.",
        "description": "Papers that verify claims.",
        "core_definition": "Check a claim against scholarly evidence.",
        "guard": "Must verify a claim against evidence.",
        "interpretation_notes": ["'claim' means a factual statement"],
        "variants": [{"id": "V0", "label": "core", "inclusion": "claim verification",
                      "exclusion": "opinion mining"},
                     {"id": "V7", "label": "datasets", "inclusion": "benchmarks", "exclusion": ""}],
        "rubric": {"3": "central", "2": "substantial", "1": "peripheral", "0": "unrelated"},
        "near_misses": ["stance detection"],
        "keywords": ["claim verification", "SciFact", "fact checking"],
    }
    d.update(over)
    return d


# ------------------------------------------------------------------ prompt
def test_prompt_is_generic_and_keeps_calibration_rules():
    p = S.build_prompt('graph "neural" nets\nfor chemistry')
    assert 'USER QUERY (verbatim): "graph \\"neural\\" nets for chemistry"' in p
    for rule in ("6 to 14 variants", "single necessary condition", "must NOT require a conjunction",
                 "No contradictions", "could transfer", "15-30 search phrases",
                 "Recall comes first", "ADJACENT problems", "Never list an adjacent problem"):
        assert rule in p
    # the agent-topic examples of the prototype are gone (they would bias other topics)
    for leak in ("multi-agent", "harness", "LLM agent", "tools or other agents"):
        assert leak not in p
    for field in S.SPEC_FIELDS:
        assert f'"{field}"' in p


def test_prompt_is_recall_first_with_strict_2_and_3():
    """Full claim-verification run (2026-12-03): 64 of the 74 missed curated 2-3
    papers were adjacent work that the spec's guard or near misses sent to 0
    (the same task outside the query's qualifier, another task on the same
    object, general methods run on the topic's datasets). The guard now gates
    2-3 only, adjacent work scores 1, and near misses may not list it."""
    flat = " ".join(S.build_prompt("anything").split())
    for rule in (
            "the necessary condition for a score of 2 or 3",
            "A paper failing it scores 1 when it is adjacent work, else 0.",
            "Score 1 is for ADJACENT work and does not need the guard.",
            "When the query narrows a task with a qualifier, the same task without it is "
            "adjacent, never a near miss",
            "another task on the topic's object of study",
            "a general method or study whose experiments use the topic's own datasets or "
            "benchmarks",
            "not a loose analogy",
            "Rubric 1 names the concrete adjacent kinds for this topic.",
            "Scores 2 and 3 stay strict: both need the guard.",
            "The guard is a single necessary condition for scores 2 and 3",
            "neither the topic's object of study nor its task",
            "nor the topic's own task in another domain, setting or kind of content"):
        assert rule in flat, rule
    # the old wording that made every paper failing the guard a 0 is gone
    for old in ("Papers failing the guard score 0", "necessary condition every relevant paper",
                "score 1 still requires the guard", "<fails the guard, or is a near miss>"):
        assert old not in flat


def test_prompt_rules_are_topic_neutral():
    """The rules must not steer every topic towards the topic they were tuned on."""
    p = S.build_prompt("x").lower()
    for word in ("claim", "fact", "citation", "scientific", "hallucinat", "evidence", "verif",
                 "scifact", "fever"):
        assert word not in p, word


# ------------------------------------------------------------------ normalize
def test_normalize_renumbers_dedupes_and_clips():
    raw = _raw(variants=[{"id": "V5", "label": "Core", "inclusion": "a"},
                         {"id": "V9", "label": "core", "inclusion": "dup by label"},
                         "Datasets",
                         {"label": "", "inclusion": ""},
                         {"label": "x" * 500, "inclusion": "y" * 2000}],
               keywords="claim verification, SciFact,\nscifact ; fact checking",
               near_misses=["a", "A", " a "], extra_field="dropped",
               label="  Scientific \n claim   verification ")
    out = S.normalize_spec(raw)
    assert [v["id"] for v in out["variants"]] == ["V0", "V1", "V2"]
    assert [v["label"] for v in out["variants"]][:2] == ["Core", "Datasets"]
    assert len(out["variants"][2]["label"]) <= 100 and len(out["variants"][2]["inclusion"]) <= 600
    assert out["keywords"] == ["claim verification", "SciFact", "fact checking"]
    assert out["near_misses"] == ["a"]
    assert out["label"] == "Scientific claim verification"
    assert list(out) == list(S.SPEC_FIELDS)


def test_normalize_caps_variants_and_fills_rubric():
    raw = _raw(variants=[{"label": f"v{i}", "inclusion": "x"} for i in range(30)],
               rubric={3: "central only", "1": ""})
    out = S.normalize_spec(raw)
    assert len(out["variants"]) == S.MAX_VARIANTS and out["variants"][-1]["id"] == "V15"
    assert out["rubric"]["3"] == "central only"
    assert out["rubric"]["2"] == S.DEFAULT_RUBRIC["2"]
    assert out["rubric"]["1"] == S.DEFAULT_RUBRIC["1"]
    assert set(out["rubric"]) == {"0", "1", "2", "3"}


def test_normalize_fills_missing_rubric_levels_recall_first():
    """A missing level 1 describes adjacent work (not 'satisfies the guard'), and a
    missing level 0 no longer sends every paper failing the guard to 0."""
    out = S.normalize_spec(_raw(rubric={"3": "c", "2": "s"}))
    one, zero = out["rubric"]["1"], out["rubric"]["0"]
    assert one == S.DEFAULT_RUBRIC["1"] and zero == S.DEFAULT_RUBRIC["0"]
    assert one.startswith("adjacent or peripheral:")
    for kind in ("the topic's own task on other content or in another setting",
                 "another task on the topic's object of study",
                 "a general method evaluated on the topic's own datasets"):
        assert kind in one
    assert "guard" not in one and "guard" not in zero
    assert zero.startswith("shares only vocabulary") and zero.endswith("or is a near miss")


def test_normalize_derives_missing_text_fields():
    out = S.normalize_spec({"variants": [{"label": "core"}], "rewritten_query": "Find X."})
    assert out["label"] == "Find X." and out["description"] == "Find X."
    assert out["guard"] == "" and out["keywords"] == []


@pytest.mark.parametrize("bad", [None, [], "text", {"label": "x", "variants": []},
                                 {"label": "x", "variants": [{"label": "", "inclusion": ""}]},
                                 {"variants": [{"label": "v"}]}])
def test_normalize_rejects_unusable(bad):
    with pytest.raises(ValueError):
        S.normalize_spec(bad)


def test_normalize_is_idempotent_and_hash_stable():
    once = S.normalize_spec(_raw(label="L" * 400))
    assert S.normalize_spec(once) == once
    assert S.spec_hash(once) == S.spec_hash(json.loads(json.dumps(once)))
    other = dict(once, guard="different guard")
    assert S.spec_hash(other) != S.spec_hash(once)
    assert len(S.spec_hash(once)) == 16


# ------------------------------------------------------------------ draft
def test_draft_calls_glm_with_live_think_and_normalizes(pm_env):
    pm_env.set(PM_MODEL_SCREEN="glm-test", PM_LIVE_THINK="high")
    calls = []

    def llm(prompt, **kw):
        calls.append((prompt, kw))
        return _raw(variants=[{"id": "V3", "label": "core", "inclusion": "x"}])

    spec, meta = S.draft_spec("  claim   verification ", llm=llm)
    (prompt, kw), = calls
    assert '"claim verification"' in prompt
    assert kw["model"] == "glm-test" and kw["think"] == "high" and kw["expected"] is dict
    assert kw["system"] == S.SYSTEM and kw["num_predict"] >= 32000
    assert spec["variants"][0]["id"] == "V0"
    assert meta["model"] == "glm-test" and meta["think"] == "high" and meta["seconds"] >= 0


def test_draft_rejects_empty_query_and_garbage():
    with pytest.raises(ValueError):
        S.draft_spec("   ", llm=lambda *a, **k: _raw())
    with pytest.raises(ValueError):
        S.draft_spec("q", llm=lambda *a, **k: {"nonsense": True})


def test_live_think_guard(pm_env):
    assert S.live_think() == CFG.live.think == "max"
    import dataclasses
    object.__setattr__(CFG, "live", dataclasses.replace(CFG.live))   # same values: fine
    assert S.live_think() == "max"
    bad = type("L", (), {"think": "low"})()
    object.__setattr__(CFG, "live", bad)              # bypass config validation on purpose
    try:
        with pytest.raises(ValueError):
            S.live_think()
    finally:
        pm_env.set()                                  # reload restores CFG.live


def test_default_llm_is_ollama_chat_json(monkeypatch):
    from papermine.llm import ollama

    seen = {}

    def chat_json(prompt, **kw):
        seen.update(kw)
        return _raw()

    monkeypatch.setattr(ollama, "chat_json", chat_json)
    spec, _ = S.draft_spec("claim verification")
    assert seen["think"] == "max" and spec["label"]


def test_fake_spec_rubric_is_recall_first():
    """`pm live serve --dry-llm` shows the fake spec on the page: its rubric must say what
    the scoring prompt says (the guard gates 2-3 only; adjacent work scores 1)."""
    from papermine.live import fake

    rubric = fake.draft("claim verification")[0]["rubric"]
    assert "satisfies the guard" not in rubric["1"].lower()
    assert "fails the guard" not in rubric["0"].lower()
    assert "adjacent" in rubric["1"].lower() and "near miss" in rubric["0"].lower()
