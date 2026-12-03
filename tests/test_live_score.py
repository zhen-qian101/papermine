"""live/score.py: prompt, reply validation (title echo, integer variant ids, bad
scores), batch splitting on truncation and digest re-scores. LLM mocked."""

from __future__ import annotations

import dataclasses
import hashlib

import pytest

from papermine.config import CFG
from papermine.live import score as SC
from papermine.live.spec import normalize_spec
from papermine.llm import ollama

SPEC = normalize_spec({
    "label": "Claim verification", "rewritten_query": "q", "description": "desc",
    "core_definition": "core", "guard": "Must verify a claim.",
    "variants": [{"label": f"variant {i}", "inclusion": f"inc {i}", "exclusion": f"exc {i}"}
                 for i in range(5)],
    "rubric": {"3": "central", "2": "substantial", "1": "peripheral", "0": "no"},
    "near_misses": ["stance detection"], "keywords": ["claim"],
})


def _items(n=30):
    return [{"title": f"Paper{i} about topic {i}", "abstract": f"abstract {i} " * 200}
            for i in range(n)]


# ------------------------------------------------------------------ prompt
def test_prompt_contents():
    items = _items(3)
    items[1]["title"] = "Multi\nline   title"
    p = SC.build_prompt(SPEC, items, titles_only=False)
    assert "GUARD (necessary for scores 2 and 3): Must verify a claim." in p
    assert "V4 variant 4: inc 4 (Not: exc 4)" in p and "- stance detection" in p
    assert '"t": "<the first 3 words' in p and "<= 20 words" in p
    assert "[1] Multi line title :: abstract 1" in p
    line0 = next(line for line in p.splitlines() if line.startswith("[0] "))
    assert len(line0.split(" :: ", 1)[1]) == CFG.live.abstract_chars
    t = SC.build_prompt(SPEC, items, titles_only=True)
    assert "Only TITLES" in t and " :: " not in t.split("Papers:\n", 1)[1]


def test_prompt_recall_rule_adjacent_work_scores_1_and_2_3_need_the_guard():
    """Full claim-verification run (2026-12-03): 64 of the 74 missed curated 2-3
    papers were adjacent work sent to 0 by the guard or the near misses. The
    guard now gates 2-3 only; adjacent work scores 1; near misses stay 0."""
    p = SC.build_prompt(SPEC, _items(2), titles_only=False)
    flat = " ".join(p.split())
    for rule in ("Give 1 to ADJACENT work even when it fails the guard or fits no variant",
                 "the topic's own task on other content, or in another domain, setting, "
                 "modality or language",
                 "another task on the topic's object of study",
                 "a general method or study whose experiments use the topic's own datasets "
                 "or benchmarks",
                 "not a loose analogy",
                 "or is a near miss. Scores 2 and 3 stay strict: they need the guard."):
        assert rule in flat, rule
    assert "necessary for any score" not in p
    # the rule sits between the rubric and the near misses (which stay score 0)
    assert p.index("0 = no (omit it)") < p.index("Recall first:") < p.index("Near misses (score 0):")
    # the digest re-score judges by the same rules
    d = SC.build_digest_prompt(SPEC, [{"title": "T", "digest": "body"}])
    assert SC.RECALL_RULE in d and "GUARD (necessary for scores 2 and 3)" in d
    # title-only batches: adjacency counts there too, the guard is not required for a 1
    t = SC.build_prompt(SPEC, _items(2), titles_only=True)
    assert "plausibly fits the topic, a variant or adjacent work" in t
    assert "the guard could hold" not in t


def test_prompt_without_guard_does_not_cite_one():
    spec = dict(SPEC, guard="")
    p = SC.build_prompt(spec, _items(1), titles_only=False)
    assert "GUARD" not in p
    assert "Scores 2 and 3 stay strict." in p and "they need the guard" not in p
    assert SC.RECALL_RULE in p


def test_recall_rule_is_topic_neutral():
    low = SC.RECALL_RULE.lower()
    for word in ("claim", "fact", "citation", "scientific", "hallucinat", "verif", "scifact"):
        assert word not in low, word


def test_prompt_abstract_chars_follow_config(pm_env):
    pm_env.set(PM_LIVE_ABSTRACT_CHARS="120")
    p = SC.build_prompt(SPEC, _items(1), titles_only=False)
    line0 = next(line for line in p.splitlines() if line.startswith("[0] "))
    assert len(line0.split(" :: ", 1)[1]) == 120


# ------------------------------------------------------------------ parse
def test_parse_valid_and_variant_forms():
    items = _items(5)
    raw = [{"i": 0, "t": "Paper0 about topic", "s": 3, "v": ["V1", "v2", 3, "4", "V0_core", "V9"],
            "why": "w " * 100},
           {"i": "1", "t": "paper1 ABOUT", "s": "2", "v": 2},
           {"i": 2, "t": "Paper2 about topic", "s": 0, "v": []},
           {"i": 3, "s": 1, "v": "V1, V3"}]                    # no echo: index trusted
    out, warns = SC.parse(SPEC, items, raw)
    assert set(out) == {0, 1, 3} and not warns
    assert out[0]["variants"] == ["V1", "V2", "V3", "V4", "V0"]
    assert len(out[0]["why"].split()) == SC.WHY_WORDS * 2
    assert out[1] == {"score": 2, "variants": ["V2"], "why": ""}
    assert out[3]["variants"] == ["V1", "V3"]


def test_parse_remaps_misindexed_reason():
    """The prototype's failure: paper [22]'s reason attached to index [2]."""
    items = _items(30)
    items[22]["title"] = "ContextLens: Modeling Long Contexts"
    raw = [{"i": 2, "t": "ContextLens: Modeling Long", "s": 3, "v": ["V0"], "why": "about 22"}]
    out, warns = SC.parse(SPEC, items, raw)
    assert list(out) == [22] and out[22]["why"] == "about 22"
    assert len(warns) == 1 and "re-mapped index 2 to 22" in warns[0]


def test_parse_drops_unmatched_or_ambiguous_echo():
    items = _items(5) + [{"title": "Same start here"}, {"title": "Same start there"}]
    raw = [{"i": 0, "t": "Completely different words", "s": 2},
           {"i": 1, "t": "Same start", "s": 2}]
    out, warns = SC.parse(SPEC, items, raw)
    assert out == {} and len(warns) == 2
    assert "matches no batch papers" in warns[0] and "several" in warns[1]


def test_parse_fuzzy_echo_for_latex_titles():
    items = [{"title": "$\\pi$-Bench: Evaluating Proactive Agents"}, {"title": "Other paper"}]
    out, warns = SC.parse(SPEC, items, [{"i": 0, "t": "π-Bench: Evaluating", "s": 2}])
    assert list(out) == [0] and not warns
    out, warns = SC.parse(SPEC, items, [{"i": 1, "t": "π-Bench: Evaluating", "s": 2}])
    assert list(out) == [0] and "closest" in warns[0]


def test_parse_fuzzy_tie_keeps_the_given_index():
    """glm cannot copy a LaTeX title and its echo ties with another title: the
    index glm gave is one of the best matches, so it is kept (not dropped)."""
    items = [{"title": "P$^2$ Law: Scaling Law for Post-Training After Model Pruning"},
             {"title": "Scaling Law for Language Model Training"},
             {"title": "Attention Is All You Need"}]
    out, warns = SC.parse(SPEC, items, [{"i": 0, "t": "P² Law: Scaling", "s": 3, "why": "w"}])
    assert out == {0: {"score": 3, "variants": [], "why": "w"}} and not warns
    # the tie does not name the paper at index 2: still dropped
    out, warns = SC.parse(SPEC, items, [{"i": 2, "t": "P² Law: Scaling", "s": 3}])
    assert out == {} and "matches no batch papers" in warns[0]


def test_parse_index_out_of_range():
    items = _items(3)
    out, warns = SC.parse(SPEC, items, [{"i": 7, "s": 2}, {"i": 9, "t": "Paper2 about", "s": 1}])
    assert list(out) == [2] and len(warns) == 2


@pytest.mark.parametrize("bad", ["high", 5, -1, 2.5, True, None, [2]])
def test_parse_rejects_bad_scores(bad):
    out, warns = SC.parse(SPEC, _items(2), [{"i": 0, "t": "Paper0", "s": bad}])
    assert out == {} and "not an integer 0..3" in warns[0]


def test_parse_tolerates_wrappers_and_duplicates():
    items = _items(3)
    raw = {"papers": [{"i": 0, "s": 1, "why": "low"}, {"i": 0, "s": 3, "why": "high"},
                      {"i": 0, "s": 2}, "junk", {"index": 1, "score": 2.0}]}
    out, warns = SC.parse(SPEC, items, raw)
    assert out[0]["score"] == 3 and out[0]["why"] == "high" and out[1]["score"] == 2
    assert warns == ["dropped a non-object entry"]
    assert SC.parse(SPEC, items, None) == ({}, [])
    assert SC.parse(SPEC, items, "not json")[0] == {}


def test_variant_ids_helper():
    assert SC.variant_ids(SPEC, [True, 1.0, "  v 2", "V02", None]) == ["V1", "V2"]
    assert SC.variant_ids(SPEC, 7) == []


# ------------------------------------------------------------------ score_batch
def test_score_batch_uses_live_think_and_screen_model(pm_env):
    pm_env.set(PM_MODEL_SCREEN="glm-test", PM_LIVE_THINK="high")
    seen = []

    def llm(prompt, **kw):
        seen.append(kw)
        return [{"i": 1, "t": "Paper1 about topic", "s": 2, "v": [1], "why": "ok"}]

    res, meta = SC.score_batch(SPEC, _items(4), titles_only=False, llm=llm)
    assert res == {1: {"score": 2, "variants": ["V1"], "why": "ok"}}
    assert seen[0]["think"] == "high" and seen[0]["model"] == "glm-test"
    assert seen[0]["expected"] is list and seen[0]["num_predict"] >= 32000
    assert meta["calls"] == 1 and meta["splits"] == 0 and meta["think"] == "high"


def test_score_batch_splits_on_truncation_with_offsets():
    items = _items(24)
    calls, splits = [], []

    def llm(prompt, **kw):
        listing = prompt.split("Papers:\n", 1)[1].strip().splitlines()
        calls.append(len(listing))
        if len(listing) > 12:
            raise ollama.OllamaTruncated("too long")
        last = len(listing) - 1
        title = listing[last].split("] ", 1)[1].split(" :: ")[0]
        return [{"i": last, "t": " ".join(title.split()[:3]), "s": 2}]

    res, meta = SC.score_batch(SPEC, items, titles_only=False, llm=llm,
                               on_split=lambda n, why: splits.append(n))
    assert calls == [24, 12, 12] and splits == [24]
    assert set(res) == {11, 23} and meta["splits"] == 1 and meta["calls"] == 3


def test_score_batch_small_truncated_batch_raises():
    calls = []

    def llm(prompt, **kw):
        calls.append(len(_listing(prompt)))
        raise ollama.OllamaTruncated("too long")
    with pytest.raises(ollama.OllamaTruncated):
        SC.score_batch(SPEC, _items(5), titles_only=False, llm=llm)
    assert calls == [5, 1]           # one paper at a time; a single paper that truncates ends it


def _listing(prompt: str) -> list[str]:
    return prompt.split("Papers:\n", 1)[1].strip().splitlines()


def _echo_all(prompt: str) -> list[dict]:
    """A reply that scores every listed paper 2 (with a correct title echo)."""
    out = []
    for k, line in enumerate(_listing(prompt)):
        title = line.split("] ", 1)[1].split(" :: ")[0]
        out.append({"i": k, "t": " ".join(title.split()[:3]), "s": 2})
    return out


def test_score_batch_scores_one_at_a_time_before_giving_up():
    """A paper that makes glm run out of output tokens in any group: the split
    stops at MIN_SPLIT and the last group is read one paper at a time, so the
    halves already scored are kept and the batch completes."""
    items = _items(24)
    calls, splits = [], []

    def llm(prompt, **kw):
        listing = _listing(prompt)
        calls.append(len(listing))
        if len(listing) > 1 and any("] Paper23 about" in line for line in listing):
            raise ollama.OllamaTruncated("runaway")
        return _echo_all(prompt)

    res, meta = SC.score_batch(SPEC, items, titles_only=False, llm=llm,
                               on_split=lambda n, why: splits.append((n, why)))
    assert set(res) == set(range(24)) and all(r["score"] == 2 for r in res.values())
    assert calls == [24, 12, 12, 6, 6, 3, 3, 1, 1, 1]
    assert [n for n, _ in splits] == [24, 12, 6, 3] and "one at a time" in splits[-1][1]
    assert meta["calls"] == 10 and meta["splits"] == 4


def test_score_batch_retry_reuses_the_parts_already_scored(pm_env):
    """When the batch still fails (a single paper truncates), the engine retries
    it later: the retry pays only for the part that failed, and once it succeeds
    the kept parts are forgotten."""
    items = [{"title": f"Retry{i} paper about topic", "abstract": f"abstract {i}"} for i in range(12)]
    calls, state = [], {"bad": True}

    def llm(prompt, **kw):
        listing = _listing(prompt)
        calls.append(len(listing))
        if any("Retry11 " in line for line in listing) and (len(listing) > 1 or state["bad"]):
            raise ollama.OllamaTruncated("runaway")
        return _echo_all(prompt)

    with pytest.raises(ollama.OllamaTruncated):
        SC.score_batch(SPEC, items, titles_only=False, llm=llm)
    assert calls == [12, 6, 6, 3, 3, 1, 1, 1]
    calls.clear()
    with pytest.raises(ollama.OllamaTruncated):               # retry: only the failing paper
        SC.score_batch(SPEC, items, titles_only=False, llm=llm)
    assert calls == [1]
    calls.clear()
    state["bad"] = False
    res, meta = SC.score_batch(SPEC, items, titles_only=False, llm=llm)
    assert calls == [1] and set(res) == set(range(12)) and meta["calls"] == 1
    calls.clear()
    res, _ = SC.score_batch(SPEC, items, titles_only=False, llm=llm)     # nothing kept now
    assert calls == [12, 6, 6, 3, 3, 1, 1, 1] and set(res) == set(range(12))
    # another model or think level is another request: nothing is reused
    state["bad"] = True
    calls.clear()
    with pytest.raises(ollama.OllamaTruncated):
        SC.score_batch(SPEC, items, titles_only=False, llm=llm)
    calls.clear()
    pm_env.set(PM_MODEL_SCREEN="other-model")
    with pytest.raises(ollama.OllamaTruncated):
        SC.score_batch(SPEC, items, titles_only=False, llm=llm)
    assert calls[0] == 12
    SC._PARTS.clear()


def test_score_batch_tells_a_split_only_before_a_glm_call(pm_env):
    """The engine turns each on_split into a batch_retry event ("try N"). A retry
    that reuses a truncation kept from the failed attempt, or whose parts are all
    kept, makes no glm call for it and must not tell it again."""
    items = [{"title": f"Retry{i} paper about topic", "abstract": f"abstract {i}"} for i in range(12)]
    events, state = [], {"bad": True}

    def llm(prompt, **kw):
        listing = _listing(prompt)
        events.append(("call", len(listing)))
        if any("Retry11 " in line for line in listing) and (len(listing) > 1 or state["bad"]):
            raise ollama.OllamaTruncated("runaway")
        return _echo_all(prompt)

    def told(n, why):
        events.append(("split", n))

    with pytest.raises(ollama.OllamaTruncated):
        SC.score_batch(SPEC, items, titles_only=False, llm=llm, on_split=told)
    assert events == [("call", 12), ("split", 12), ("call", 6), ("call", 6), ("split", 6),
                      ("call", 3), ("call", 3), ("split", 3), ("call", 1), ("call", 1),
                      ("call", 1)]
    events.clear()
    with pytest.raises(ollama.OllamaTruncated):      # retry: kept truncations are not told
        SC.score_batch(SPEC, items, titles_only=False, llm=llm, on_split=told)
    assert events == [("call", 1)]
    events.clear()
    state["bad"] = False
    res, meta = SC.score_batch(SPEC, items, titles_only=False, llm=llm, on_split=told)
    assert events == [("call", 1)] and set(res) == set(range(12)) and meta["calls"] == 1
    SC._PARTS.clear()


def test_score_batch_split_whose_parts_are_all_kept_is_not_told(pm_env):
    items = [{"title": f"Kept{i} paper about topic", "abstract": f"abstract {i}"} for i in range(12)]
    calls, splits, state = [], [], {"down": True}

    def llm(prompt, **kw):
        listing = _listing(prompt)
        calls.append(len(listing))
        if len(listing) == 12 or (len(listing) == 6 and "] Kept0 " in listing[0]):
            raise ollama.OllamaTruncated("too long")
        if any("] Kept6 " in line for line in listing) and state["down"]:
            raise ollama.OllamaError("Ollama 503: down")
        return _echo_all(prompt)

    def told(n, why):
        splits.append(n)

    with pytest.raises(ollama.OllamaError):
        SC.score_batch(SPEC, items, titles_only=False, llm=llm, on_split=told)
    assert calls == [12, 6, 3, 3, 6] and splits == [12, 6]
    # the kept "truncated" mark of the first half is gone (bounded store): asked again,
    # it truncates again, but both its parts are kept, so no glm call follows the split
    left = SC.build_prompt(SPEC, items[:6], titles_only=False)
    SC._PARTS.pop((CFG.models.screen, SC.live_think(), llm,
                   hashlib.sha256(left.encode("utf-8")).hexdigest()))
    calls.clear()
    splits.clear()
    state["down"] = False
    res, meta = SC.score_batch(SPEC, items, titles_only=False, llm=llm, on_split=told)
    assert calls == [6, 6] and splits == [] and set(res) == set(range(12))
    SC._PARTS.clear()


@pytest.mark.parametrize("reply", [
    [1], [0, 5], ["V0"],                                   # bare indices / a stray inner list
    {"note": "nothing"},                                   # an object without a list
    {"i": 0, "t": "Paper0 about topic", "s": 2, "v": ["V0"]},   # a lone object
    "no json", None, 3,
])
def test_score_batch_rejects_a_reply_without_paper_objects(reply):
    """Prose before an unfenced array ("Relevant: [1] and [2].") made the JSON
    extraction return [1]: the batch was saved as read with every paper 0."""
    with pytest.raises(ollama.OllamaJSONError):
        SC.score_batch(SPEC, _items(3), titles_only=False, llm=lambda p, **k: reply)
    items = [{"title": "Paper0 x", "digest": "d"}]
    with pytest.raises(ollama.OllamaJSONError):
        SC.score_digests(SPEC, items, llm=lambda p, **k: reply)


@pytest.mark.parametrize("reply", [[], {"papers": []}])
def test_score_batch_accepts_an_empty_reply(reply):
    """[] is glm's normal answer when no paper in the batch is relevant."""
    res, meta = SC.score_batch(SPEC, _items(3), titles_only=False, llm=lambda p, **k: reply)
    assert res == {} and meta["calls"] == 1 and not meta["warnings"]


def test_score_batch_refuses_low_think(pm_env):
    object.__setattr__(CFG, "live", type("L", (), {"think": "low", "abstract_chars": 700})())
    try:
        with pytest.raises(ValueError):
            SC.score_batch(SPEC, _items(2), titles_only=False, llm=lambda *a, **k: [])
    finally:
        pm_env.set()


def test_score_batch_default_llm(monkeypatch):
    monkeypatch.setattr(ollama, "chat_json", lambda prompt, **kw: [{"i": 0, "s": 1}])
    res, _ = SC.score_batch(SPEC, _items(2), titles_only=True)
    assert res[0]["score"] == 1


def test_score_digests_reports_what_glm_scored():
    items = [{"title": f"Paper{i} x", "digest": "task: t\nresults: r"} for i in range(3)]
    prompts = []

    def llm(prompt, **kw):
        prompts.append(prompt)
        return [{"i": 0, "t": "Paper0 x", "s": 0, "why": "not relevant"},
                {"i": 2, "t": "Paper2 x", "s": 3, "v": ["V0"], "why": "core"}]

    res, meta = SC.score_digests(SPEC, items, llm=llm)
    assert res[0] == {"score": 0, "variants": [], "why": "not relevant"}    # glm said 0
    assert res[2]["score"] == 3
    assert 1 not in res                                   # glm gave no score: none invented
    assert any("index 1" in w for w in meta["warnings"])
    assert "including score 0" in prompts[0] and "FULL TEXT" in prompts[0]
    assert SC.score_digests(SPEC, [], llm=llm)[0] == {}
    with pytest.raises(ValueError):
        SC.score_digests(SPEC, items * 3, llm=llm)


def test_score_digests_leaves_dropped_scores_unscored():
    """An object parse() drops (echo of another title, a score that is not an
    integer 0..3) is not turned into "0, not judged relevant from the digest"."""
    items = [{"title": "P$^2$ Law: Scaling Law for Post-Training", "digest": "d"},
             {"title": "Scaling Law for Language Model Training", "digest": "d"},
             {"title": "Paper2 x", "digest": "d"},
             {"title": "Paper3 x", "digest": "d"}]

    def llm(prompt, **kw):
        return [{"i": 0, "t": "P² Law: Scaling", "s": 3, "why": "central"},
                {"i": 1, "t": "Totally Different Paper", "s": 3, "why": "x"},
                {"i": 2, "t": "Paper2 x", "s": 2.5, "why": "partly"},
                {"i": 3, "t": "Paper3 x", "s": 0}]

    res, meta = SC.score_digests(SPEC, items, llm=llm)
    assert res == {0: {"score": 3, "variants": [], "why": "central"},
                   3: {"score": 0, "variants": [], "why": ""}}
    assert all(r["why"] != "not judged relevant from the digest" for r in res.values())


@pytest.mark.parametrize("content, want", [
    ('Papers [0] and [2] fit the topic.\n[{"i": 0, "t": "Paper0 about topic", "s": 3, '
     '"why": "core"}, {"i": 2, "t": "Paper2 about topic", "s": 1, "why": "side"}]', {0, 2}),
    ('[]\nFormat: [{"i": 0, "t": "Paper0 about topic", "s": 3, "why": "core"}]', set()),
])
def test_score_batch_reads_the_array_after_indices_in_prose(monkeypatch, content, want):
    """glm sometimes names indices in prose before the array. The JSON extraction
    returned [0], which check_reply rejects, so the batch failed and was retried."""
    calls = []

    def chat(prompt, **kw):
        calls.append(prompt)
        return ollama.LLMReply(content, "", 1, "stop")

    monkeypatch.setattr(ollama, "chat", chat)
    res, meta = SC.score_batch(SPEC, _items(3), titles_only=False)
    assert set(res) == want and meta["calls"] == 1 and len(calls) == 1     # no repair call
    items = [{"title": f"Paper{i} about topic", "digest": "d"} for i in range(3)]
    res, _ = SC.score_digests(SPEC, items)
    assert set(res) == want


def test_score_batch_rejects_an_empty_array_after_indices_in_prose(monkeypatch):
    """Prose that names papers and an empty array disagree: the batch is not saved
    as "nothing relevant" but fails (the engine asks again)."""
    calls = []

    def chat(prompt, **kw):
        calls.append(prompt)
        return ollama.LLMReply("Relevant papers: [0], [2]\n\n[]", "", 1, "stop")

    monkeypatch.setattr(ollama, "chat", chat)
    with pytest.raises(ollama.OllamaJSONError):
        SC.score_batch(SPEC, _items(3), titles_only=False)
    with pytest.raises(ollama.OllamaJSONError):
        SC.score_digests(SPEC, [{"title": f"Paper{i} about topic", "digest": "d"}
                                for i in range(3)])
    assert len(calls) == 2                              # no repair call


def test_score_digests_again_with_the_papers_glm_left_out():
    """The engine asks once more, in one call, for just the papers glm left out:
    the indices of that call refer to the subset it was given."""
    items = [{"title": f"Paper{i} x", "digest": f"digest of paper {i}"} for i in range(4)]
    res, _ = SC.score_digests(SPEC, items, llm=lambda p, **k: [
        {"i": 0, "t": "Paper0 x", "s": 1, "why": "w0"}, {"i": 2, "t": "Paper2 x", "s": 3}])
    left = [i for i in range(len(items)) if i not in res]
    assert left == [1, 3]
    prompts = []

    def again(prompt, **kw):
        prompts.append(prompt)
        # one subset index, and one index of the first call (its title echo still fits)
        return [{"i": 0, "t": "Paper1 x", "s": 2, "why": "w1"},
                {"i": 3, "t": "Paper3 x", "s": 0, "why": "w3"}]

    res2, meta2 = SC.score_digests(SPEC, [items[i] for i in left], llm=again)
    assert res2 == {0: {"score": 2, "variants": [], "why": "w1"},
                    1: {"score": 0, "variants": [], "why": "w3"}}
    assert "[0] Paper1 x\ndigest of paper 1" in prompts[0]
    assert "[1] Paper3 x\ndigest of paper 3" in prompts[0] and "Paper0 x" not in prompts[0]
    assert meta2["calls"] == 1 and any("re-mapped" in w for w in meta2["warnings"])
    # a paper left out again stays unscored
    res3, meta3 = SC.score_digests(SPEC, [items[3]], llm=lambda p, **k: [])
    assert res3 == {} and meta3["warnings"] == ["no usable score for index 0: left unscored"]


def test_live_cfg_is_frozen_dataclass():
    assert dataclasses.is_dataclass(CFG.live)
