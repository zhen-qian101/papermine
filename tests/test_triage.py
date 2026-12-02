"""glm semantic triage of the whole corpus (llm/triage.py + pipeline/triage.py)."""

from __future__ import annotations

import re

import pytest

from papermine import cli
from papermine.llm import ollama
from papermine.llm import triage as tllm
from papermine.pipeline import screen
from papermine.pipeline import triage
from papermine.sources import venues
from papermine.store import db
from papermine.topics import claim_verification as cv

TOPIC = "claim-verification"


def _rec(pid, title, abstract=None, *, venue_key="acl-2026"):
    spec = venues.get_venue(venue_key)
    return {"id": pid, "venue_key": venue_key, "venue_name": spec.label, "year": spec.year,
            "track": "long", "tier": "main", "title": title, "abstract": abstract,
            "authors": ["A. Author"]}


CORPUS = [
    _rec("acl:core", "SciFact-Open: Open-Domain Scientific Claim Verification",
         "We extend SciFact to a corpus of 500K abstracts."),
    _rec("acl:cite", "Do Citations Support the Sentences that Cite Them?",
         "We check whether cited papers back up citing statements."),
    _rec("acl:mt", "Efficient Transformers for Machine Translation", "We speed up decoding."),
    _rec("icml:rl", "Safe Reinforcement Learning for Robots", "Constrained policies.",
         venue_key="icml-2026"),
    _rec("iclr:scale", "Scaling Laws for Language Model Pretraining", None, venue_key="iclr-2026"),
    _rec("iclr:agent", "Verifying Scientific Claims with LLM Agents", None, venue_key="iclr-2026"),
    _rec("iclr:bench", "A Benchmark of Claims", None, venue_key="iclr-2026"),
]

# what the fake glm "believes" about each title (by a distinctive word)
OPINION = {"SciFact-Open": (3, ["V0"]), "Citations": (2, ["V6", "bogus"]),
           "Verifying": (2, ["V10"]), "Benchmark of Claims": (1, ["V13"])}


@pytest.fixture
def corpus(pm_db):
    for r in CORPUS:
        db.upsert_corpus(pm_db, r)
    pm_db.commit()
    return pm_db


class FakeGlm:
    """Stands in for ollama.chat_json: flags titles found in OPINION."""

    def __init__(self, opinion=None, fail=0):
        self.opinion = OPINION if opinion is None else opinion
        self.calls: list[dict] = []
        self.fail = fail

    def __call__(self, prompt, *, system=None, expected=None, model=None, **kw):
        titles_only = "Only TITLES" in prompt
        items = re.findall(r"^\[(\d+)\] (.*)$", prompt.split("Papers:\n", 1)[1], re.M)
        self.calls.append({"n": len(items), "titles_only": titles_only, "model": model,
                           "expected": expected, "system": system})
        if self.fail:
            self.fail -= 1
            raise ollama.OllamaError("cloud hiccup")
        out = []
        for i, line in items:
            for word, (s, v) in self.opinion.items():
                if word in line:
                    out.append({"i": int(i), "s": s, "v": v, "why": f"about {word}"})
        return out


@pytest.fixture
def glm(monkeypatch):
    fake = FakeGlm()
    monkeypatch.setattr(ollama, "chat_json", fake)
    return fake


# --------------------------------------------------------------------------- prompt / parse
def test_build_prompt_modes():
    items = [{"title": "T0", "abstract": "x" * 2000}, {"title": "T1", "abstract": None}]
    p = tllm.build_prompt(cv, items, titles_only=False)
    assert "[0] T0 :: " + "x" * tllm.ABSTRACT_SNIPPET + "\n" in p
    assert "x" * (tllm.ABSTRACT_SNIPPET + 1) not in p
    assert "V0 Core scientific claim verification" in p and cv.LABEL in p
    assert "Only TITLES" not in p
    t = tllm.build_prompt(cv, items, titles_only=True)
    assert "Only TITLES" in t and "[1] T1\n" in t and "xxx" not in t


def test_parse_validates_and_normalizes():
    raw = [{"i": 0, "s": 3, "v": ["V0", "nope"], "why": "core " * 50},
           {"i": 1, "s": 0},                       # score 0 = not flagged
           {"i": 2, "s": "2", "v": "V6"},          # string score, scalar variant
           {"i": 2, "s": 1},                       # duplicate: keep the higher score
           {"i": 9, "s": 3}, {"i": -1, "s": 2},    # out-of-range indices
           {"i": 3, "s": 5}, "junk", {"index": 4, "score": 1, "variants": ["v14"]}]
    out = tllm.parse(cv, 5, raw)
    assert sorted(out) == [0, 2, 4]
    assert out[0]["score"] == 3 and out[0]["variants"] == ["V0_core_scv"]
    assert len(out[0]["why"].split()) == tllm.WHY_WORDS * 2
    assert out[2] == {"score": 2, "variants": ["V6_citation_attribution"], "why": ""}
    assert out[4]["variants"] == ["V14_multilingual"]
    assert tllm.parse(cv, 3, {"papers": [{"i": 1, "s": 1}]}) == {
        1: {"score": 1, "variants": [], "why": ""}}
    assert tllm.parse(cv, 3, "nonsense") == {}


def test_triage_batch_uses_screen_model_and_list(glm, pm_env):
    items = [{"title": "SciFact-Open x", "abstract": "a"}, {"title": "MT", "abstract": "b"}]
    out = tllm.triage_batch(cv, items, titles_only=False)
    assert out == {0: {"score": 3, "variants": ["V0_core_scv"], "why": "about SciFact-Open"}}
    c = glm.calls[0]
    assert c["model"] == pm_env.cfg.models.screen and c["expected"] is list
    assert "keywords" in c["system"]
    assert tllm.triage_batch(cv, [], titles_only=False) == {}


def test_triage_batch_splits_on_truncation(monkeypatch):
    calls = []

    def fake(prompt, **kw):
        n = len(re.findall(r"^\[\d+\]", prompt, re.M))
        calls.append(n)
        if n > 6:
            raise ollama.OllamaTruncated("too long")
        return [{"i": n - 1, "s": 1}]          # flag the last paper of each chunk

    monkeypatch.setattr(ollama, "chat_json", fake)
    items = [{"title": f"t{i}", "abstract": "a"} for i in range(20)]
    out = tllm.triage_batch(cv, items, titles_only=False)
    assert calls[0] == 20 and max(calls[1:]) <= 10
    # chunks of 5 -> last index of each chunk, offsets restored
    assert sorted(out) == [4, 9, 14, 19]

    monkeypatch.setattr(ollama, "chat_json",
                        lambda *a, **k: (_ for _ in ()).throw(ollama.OllamaTruncated("x")))
    with pytest.raises(ollama.OllamaTruncated):
        tllm.triage_batch(cv, items[:5], titles_only=False)


# --------------------------------------------------------------------------- pipeline
def test_triage_whole_corpus_resumable(corpus, glm, monkeypatch, pm_env):
    fetched = []

    def fake_fetch(rec):
        fetched.append(rec["id"])
        return {"iclr:agent": "Agents verify claims in scientific papers against evidence."}.get(
            rec["id"])

    monkeypatch.setattr(venues, "fetch_abstract", fake_fetch)
    # after the abstract arrives, glm keeps iclr:agent; the bench paper never gets one
    st = triage.triage(TOPIC, abstract_batch=2, title_batch=10)
    assert st["abstract"]["papers"] == 4 and st["abstract"]["batches"] == 2
    assert st["title"]["papers"] == 3 and st["title"]["flagged"] == 2
    assert sorted(fetched) == ["iclr:agent", "iclr:bench"]
    assert st["refine_fetch"]["fetched"] == 1 and st["refine"]["papers"] == 1
    # NLP venues go first: the first abstract batch holds only ACL papers
    assert [c["titles_only"] for c in glm.calls] == [False, False, True, False]

    tri = {t["paper_id"]: t for t in db.get_triage(corpus, TOPIC)}
    assert set(tri) == {r["id"] for r in CORPUS}
    assert tri["acl:core"]["score"] == 3 and tri["acl:core"]["input"] == "abstract"
    assert tri["acl:mt"]["score"] == 0 and tri["icml:rl"]["score"] == 0
    assert tri["iclr:agent"]["input"] == "abstract" and tri["iclr:agent"]["score"] == 2
    assert tri["iclr:bench"]["input"] == "title" and tri["iclr:bench"]["score"] == 1
    assert tri["acl:cite"]["variants"] == ["V6_citation_attribution"]

    js = {j["paper_id"]: j for j in db.get_judgments(corpus, TOPIC)}
    assert set(js) == {"acl:core", "acl:cite", "iclr:agent", "iclr:bench"}
    assert all(j["judge"] == pm_env.cfg.models.screen and j["pass"] == "abstract"
               for j in js.values())
    assert js["iclr:bench"]["rationale"].startswith("[title only] ")
    assert js["iclr:agent"]["rationale"] == "about Verifying"
    assert db.triage_counts(corpus, TOPIC) == {
        "total": 7, "by_score": {0: 3, 1: 1, 2: 2, 3: 1}, "title_only": 2}

    # resumable: a second run sends nothing to glm and re-fetches nothing
    n = len(glm.calls)
    st2 = triage.triage(TOPIC)
    assert len(glm.calls) == n and st2["abstract"]["papers"] == 0
    assert st2["refine_fetch"]["skipped_tried"] == 1 and len(fetched) == 2

    f = {s["stage"]: s for s in screen.funnel(corpus, TOPIC)}
    assert f["glm triage"]["count"] == 7 and "2 from title only" in f["glm triage"]["note"]


def test_refine_drops_title_flag_when_abstract_says_no(corpus, monkeypatch):
    fake = FakeGlm(opinion={"Benchmark of Claims": (1, [])})
    monkeypatch.setattr(ollama, "chat_json", fake)
    monkeypatch.setattr(venues, "fetch_abstract",
                        lambda rec: "A benchmark of claims about sports results."
                        if rec["id"] == "iclr:bench" else None)
    # the abstract-mode fake only matches the title text, so make it say no on abstracts
    orig = fake.__call__

    def no_on_abstract(prompt, **kw):
        out = orig(prompt, **kw)
        return out if "Only TITLES" in prompt else []

    monkeypatch.setattr(ollama, "chat_json", no_on_abstract)
    triage.triage(TOPIC, ids=["iclr:bench"])
    t = db.get_triage(corpus, TOPIC)[0]
    assert t["input"] == "abstract" and t["score"] == 0
    j = db.get_judgments(corpus, TOPIC, "iclr:bench")
    assert len(j) == 1 and j[0]["score"] == 0


def test_triage_keeps_richer_glm_judgment(corpus, glm, pm_env):
    db.upsert_judgment(corpus, TOPIC, "acl:core", judge=pm_env.cfg.models.screen, score=2,
                       d=2, m=1, f=0, rationale="detailed pre-screen")
    corpus.commit()
    triage.triage(TOPIC, ids=["acl:core"], refine=False)
    j = db.get_judgments(corpus, TOPIC, "acl:core")
    assert len(j) == 1 and j[0]["rationale"] == "detailed pre-screen" and j[0]["score"] == 2
    assert db.get_triage(corpus, TOPIC)[0]["score"] == 3


def test_triage_limit_venue_and_force(corpus, glm):
    st = triage.triage(TOPIC, venue_keys=["acl-2026"], limit=2, refine=False)
    assert st["abstract"]["papers"] == 2 and st["title"]["papers"] == 0
    assert db.triaged_ids(corpus, TOPIC) == {"acl:cite", "acl:core"}
    st = triage.triage(TOPIC, venue_keys=["acl-2026"], refine=False)
    assert st["abstract"]["papers"] == 1
    st = triage.triage(TOPIC, venue_keys=["acl-2026"], force=True, refine=False)
    assert st["abstract"]["papers"] == 3


def test_failed_batches_stay_pending_and_abort(corpus, monkeypatch):
    fake = FakeGlm(fail=1)
    monkeypatch.setattr(ollama, "chat_json", fake)
    st = triage.triage(TOPIC, abstract_batch=1, refine=False, venue_keys=["acl-2026"])
    assert st["abstract"]["failed_batches"] == 1 and st["abstract"]["batches"] == 3
    assert len(db.triaged_ids(corpus, TOPIC)) == 2

    always = FakeGlm(fail=10**6)
    monkeypatch.setattr(ollama, "chat_json", always)
    db.upsert_corpus(corpus, _rec("acl:x1", "x1", "a"))
    for k in range(8):
        db.upsert_corpus(corpus, _rec(f"acl:y{k}", f"y{k}", "a"))
    corpus.commit()
    st = triage.triage(TOPIC, abstract_batch=1, refine=False, venue_keys=["acl-2026"])
    assert st["abstract"]["failed_batches"] == triage.MAX_CONSECUTIVE_FAILURES
    assert len(always.calls) <= triage.MAX_CONSECUTIVE_FAILURES + 1


def test_workers_run_in_parallel_threads(corpus, glm):
    st = triage.triage(TOPIC, abstract_batch=1, workers=3, refine=False)
    assert st["abstract"]["batches"] == 4 and st["abstract"]["flagged"] == 2
    assert len(db.triaged_ids(corpus, TOPIC)) == 7


def test_audit_lists_keyword_hits_glm_rejected(corpus, glm):
    db.set_topic_hit(corpus, TOPIC, "acl:mt", variant_hits=["V0_core_scv"], name_hits=[],
                        provisional=3)
    db.set_topic_hit(corpus, TOPIC, "acl:core", variant_hits=["V0_core_scv"], name_hits=[],
                        provisional=3)
    corpus.commit()
    assert triage.audit(TOPIC) == []          # nothing triaged yet
    triage.triage(TOPIC, refine=False)
    rows = triage.audit(TOPIC)
    assert [r["id"] for r in rows] == ["acl:mt"] and rows[0]["provisional"] == 3


# --------------------------------------------------------------------------- CLI
def test_cli_triage(corpus, glm, monkeypatch, capsys):
    monkeypatch.setattr(venues, "fetch_abstract", lambda rec: None)
    assert cli.main(["triage", TOPIC, "--batch", "3"]) == 0
    out = capsys.readouterr().out
    assert "7 paper(s) triaged" in out and "score 3: 1, 2: 2, 1: 1, 0: 3" in out
    assert "Next: pm judge export" in out
    assert cli.main(["triage", TOPIC, "--audit"]) == 0
    assert "0 keyword hit(s)" in capsys.readouterr().err
    assert cli.main(["triage", "nope"]) == 2
    assert cli.main(["triage", TOPIC, "--venue", "no-such-venue"]) in (0, 2)
