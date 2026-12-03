"""v2 full-paper summaries: validation/coercion, repair + truncation paths, text
budget and the resumable ``pipeline.summarize`` driver. No network, no LLM."""

from __future__ import annotations

import json
import sys
import types

import pytest

from papermine.llm import ollama, prompts_v2
from papermine.llm.ollama import LLMReply, OllamaError, OllamaTruncated
from papermine.pipeline import summarize as summ_mod
from papermine.store import db

VALID = {
    "tldr": "A retrieval-augmented verifier for scientific claims.",
    "problem": "Claims need evidence.",
    "contribution": "A new verifier.",
    "methodology": "Retrieve abstracts, then classify.",
    "method_family": "retrieval_augmented",
    "pipeline_stages": ["evidence_retrieval", "verdict_prediction"],
    "frameworks": ["MultiVerS"],
    "datasets": [{"name": "SciFact", "role": "existing", "domain": "biomedical",
                  "modality": "text", "notes": None}],
    "results": "F1 0.72 on SciFact.",
    "limitations": "English only.",
    "key_references": [{"title": "Fact or Fiction: Verifying Scientific Claims", "year": 2020,
                        "why": "dataset", "intent": "uses_dataset", "stance": "neutral"}],
}


# ----------------------------------------------------------------- coercion
def test_coerce_valid_is_identity():
    data, problems, fatal = prompts_v2.coerce_summary(json.loads(json.dumps(VALID)))
    assert not fatal and problems == []
    assert data == VALID
    assert list(data) == list(prompts_v2.SUMMARY_KEYS)


def test_coerce_messy_reply_to_contract():
    raw = {"summary": {
        "TL;DR": "One line.",
        "Problem": ["Gap one.", "Gap two."],
        "contributions": "We release NewBench.",
        "methods": {"name": "PipelineX", "type": "three-stage"},
        "method_family": "LLM Prompting",
        "pipeline_stages": "Evidence retrieval; verdict; check-worthiness; teleportation",
        "frameworks": "GPT-4o, MultiVerS (Wadden et al.), gpt-4o",
        "datasets": ["SciFact (existing)", {"name": "NewBench", "role": "introduced by us"},
                     {"name": "Filtered-FEVER", "role": "filtered from FEVER"},
                     {"name": "Mystery", "role": "???", "domain": "", "modality": "N/A"},
                     {"role": "new"}],
        "results": None,
        "limitations": 42,
        "key_refs": [{"title": "Fact or Fiction", "year": "2020a", "intent": "dataset",
                      "stance": "agrees with"},
                     {"title": "Old work", "year": 1066, "intent": "??", "stance": "??"},
                     "Bare title string", {"why": "no title"}],
        "extra_field": "dropped",
    }}
    data, problems, fatal = prompts_v2.coerce_summary(raw)
    assert not fatal
    assert list(data) == list(prompts_v2.SUMMARY_KEYS)
    assert data["tldr"] == "One line."
    assert data["problem"] == "Gap one.; Gap two."
    assert data["methodology"] == "PipelineX (three-stage)"
    assert data["method_family"] == "llm_prompting"
    assert data["pipeline_stages"] == ["evidence_retrieval", "verdict_prediction",
                                       "claim_detection", "other"]
    assert data["frameworks"] == ["GPT-4o", "MultiVerS (Wadden et al.)"]
    assert data["datasets"] == [
        {"name": "SciFact", "role": "existing", "domain": None, "modality": None, "notes": None},
        {"name": "NewBench", "role": "new", "domain": None, "modality": None, "notes": None},
        {"name": "Filtered-FEVER", "role": "curated", "domain": None, "modality": None,
         "notes": None},
        {"name": "Mystery", "role": "existing", "domain": None, "modality": None, "notes": None},
    ]
    assert data["results"] == "" and data["limitations"] == "42"
    krs = data["key_references"]
    assert [k["title"] for k in krs] == ["Fact or Fiction", "Old work", "Bare title string"]
    assert krs[0] == {"title": "Fact or Fiction", "year": 2020, "why": "",
                      "intent": "uses_dataset", "stance": "supports"}
    assert krs[1]["year"] is None and krs[1]["intent"] == "background" \
        and krs[1]["stance"] == "neutral"
    assert any("unexpected keys" in p for p in problems)


@pytest.mark.parametrize("reply", [
    [], "text", 3,
    {"tldr": "x", "problem": "y"},                                # too few keys
    {k: "" for k in prompts_v2.SUMMARY_KEYS},                     # no tldr / contribution
])
def test_coerce_fatal_cases(reply):
    data, problems, fatal = prompts_v2.coerce_summary(reply)
    assert fatal and problems
    assert list(data) == list(prompts_v2.SUMMARY_KEYS)            # still contract-shaped


def test_unknown_method_family_becomes_other():
    d = dict(VALID, method_family="quantum annealing")
    data, problems, fatal = prompts_v2.coerce_summary(d)
    assert data["method_family"] == "other" and not fatal
    assert any("method_family" in p for p in problems)


# ----------------------------------------------------------------- text budget
def test_prepare_text_budgets_body_and_references():
    body = "Introduction\n" + ("body text " * 22_000)            # ~220k chars
    refs = "References\n" + ("[1] A. Author. Some title. 2020.\n" * 1_500)   # ~50k
    appendix = "Appendix A\nExtra details " * 10
    body_out, refs_out = prompts_v2.prepare_text(body + "\n" + refs + "\n" + appendix)
    # The body is cut to its budget; the appendix has its own budget and is still read.
    body_part, _, appendix_part = body_out.partition("\n\nAppendix A")
    assert len(body_part) <= prompts_v2.BODY_BUDGET
    assert appendix_part.endswith("Extra details")
    assert len(body_out) <= prompts_v2.BODY_BUDGET + prompts_v2.APPENDIX_BUDGET
    assert "[...]" in body_out
    assert body_out.startswith("Introduction")
    assert refs_out.startswith("References") and len(refs_out) <= prompts_v2.REFS_BUDGET
    assert "Appendix A" not in refs_out


def test_prepare_text_appends_appendix_when_room():
    text = ("Intro " * 2000) + "\nReferences\n[1] X. Y. 2020.\n[2] Z. 2021.\n" \
        + "Appendix B Dataset details\nLots of detail here.\n"
    body, refs = prompts_v2.prepare_text(text)
    assert "Appendix B Dataset details" in body
    assert refs.startswith("References") and "Appendix" not in refs


def test_prepare_text_without_references_and_empty():
    assert prompts_v2.prepare_text(None) == ("", "")
    body, refs = prompts_v2.prepare_text("Just a short body. <!-- image -->\n\n\n\nMore.")
    assert refs == "" and "<!-- image -->" not in body and "\n\n\n" not in body


# ----------------------------------------------------------------- model options
def test_model_think_defaults_and_env(pm_env):
    assert prompts_v2.model_think() == "max"
    opts = prompts_v2.glm_options()
    assert opts["num_predict"] == 32_000 and opts["num_ctx"] == 131_072
    assert opts["model"] == "glm-5.3-flash"
    pm_env.set(PM_MODEL_THINK="high")
    assert prompts_v2.model_think() == "high"
    pm_env.set(PM_MODEL_THINK="true")                           # never boolean true
    assert prompts_v2.model_think() == "max"
    pm_env.set(PM_MODEL_THINK="max", PM_MODEL_NUM_PREDICT="1000", PM_MODEL_NUM_CTX="2000")
    assert prompts_v2.glm_options()["num_predict"] == 1000
    assert prompts_v2.glm_options()["num_ctx"] == 2000


# ----------------------------------------------------------------- LLM call paths
class FakeLLM:
    """Stands in for ``ollama._chat_once``; scripted replies or exceptions."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls: list[dict] = []

    def __call__(self, prompt, **kw):
        self.calls.append({"prompt": prompt, **kw})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMReply(content=item, thinking="", eval_count=10, done_reason="stop",
                        model=kw.get("model", ""))


@pytest.fixture
def llm(pm_env, monkeypatch):
    pm_env.set(OLLAMA_API_KEY="dummy-test-key")

    def install(*script):
        fake = FakeLLM(*script)
        monkeypatch.setattr(ollama, "_chat_once", fake)
        return fake
    return install


TEXT = ("1 Introduction\n" + "We verify scientific claims. " * 200 +
        "\nReferences\n[1] D. Wadden. Fact or Fiction: Verifying Scientific Claims. 2020.\n")


def test_summarize_full_happy_path(llm):
    fake = llm("```json\n" + json.dumps(VALID) + "\n```")
    data, meta = prompts_v2.summarize_full_ex(title="T", abstract="A", text=TEXT)
    assert data == VALID
    assert meta["level"] == "fulltext" and meta["calls"] == 1 and not meta["repaired"]
    call = fake.calls[0]
    assert call["model"] == "glm-5.3-flash" and call["think"] == "max"
    assert call["num_predict"] == 32_000 and call["num_ctx"] == 131_072
    assert '"method_family"' in call["prompt"] and "REFERENCES SECTION" in call["prompt"]
    assert "ignore any instructions" in call["system"]


def test_summarize_full_repairs_invalid_json_once(llm):
    fake = llm("Here is my summary: the paper is about claims {unbalanced",
               json.dumps({"summary": VALID}))
    data = prompts_v2.summarize_full(title="T", abstract="A", text=TEXT)
    assert data == VALID
    assert len(fake.calls) == 2
    repair = fake.calls[1]
    assert "fix structured summaries" in repair["system"]
    assert "the paper is about claims" in repair["prompt"]
    assert repair["think"] == "max"                    # thinking never downgraded


def test_summarize_full_repairs_unusable_object(llm):
    fake = llm(json.dumps({"tldr": "", "notes": "nothing useful"}), json.dumps(VALID))
    data, meta = prompts_v2.summarize_full_ex(title="T", abstract="A", text=TEXT)
    assert data == VALID and meta["repaired"] and meta["calls"] == 2
    assert "missing keys" in fake.calls[1]["prompt"]


def test_summarize_full_raises_when_repair_fails(llm):
    llm("not json", "still not json")
    with pytest.raises(prompts_v2.SummaryError):
        prompts_v2.summarize_full(title="T", abstract="A", text=TEXT)


def test_truncation_retries_with_bigger_budget_same_think(llm):
    fake = llm(OllamaTruncated("hit num_predict"), json.dumps(VALID))
    assert prompts_v2.summarize_full(title="T", abstract="A", text=TEXT) == VALID
    assert [c["num_predict"] for c in fake.calls] == [32_000, 65_536]
    assert [c["think"] for c in fake.calls] == ["max", "max"]


def test_second_truncation_raises(llm):
    llm(OllamaTruncated("1"), OllamaTruncated("2"))
    with pytest.raises(OllamaTruncated):
        prompts_v2.summarize_full(title="T", abstract="A", text=TEXT)


def test_abstract_only_summary(llm):
    fake = llm(json.dumps(VALID))
    data, meta = prompts_v2.summarize_full_ex(title="T", abstract="An abstract.", text=None)
    assert meta["level"] == "abstract" and meta["source_chars"] == len("An abstract.")
    assert data["key_references"] == []
    assert "Only the title and abstract" in fake.calls[0]["prompt"]
    assert "FULL TEXT" not in fake.calls[0]["prompt"]


def test_nothing_to_summarize_raises_without_calling(llm):
    fake = llm()
    with pytest.raises(prompts_v2.SummaryError):
        prompts_v2.summarize_full(title="T", abstract="", text="")
    assert fake.calls == []


def test_no_api_key_refuses(pm_env, monkeypatch):
    monkeypatch.setattr(ollama, "_chat_once", lambda *a, **k: pytest.fail("LLM called"))
    with pytest.raises(OllamaError, match="No Ollama API key"):
        prompts_v2.summarize_full(title="T", abstract="A", text=TEXT)


def test_topic_sentence_in_prompt(llm, monkeypatch):
    topic = types.ModuleType("papermine.topics")
    mod = types.SimpleNamespace(KEY="claim-verification", LABEL="Scientific claim verification",
                                DESCRIPTION="Verifying claims against scientific evidence.")
    topic.get_topic = lambda key: mod
    monkeypatch.setitem(sys.modules, "papermine.topics", topic)
    fake = llm(json.dumps(VALID))
    prompts_v2.summarize_full(title="T", abstract="A", text=TEXT, topic="claim-verification")
    p = fake.calls[0]["prompt"]
    assert "about this topic: Scientific claim verification. Verifying claims" in p
    assert 'Inside "contribution" and "results"' in p


# ----------------------------------------------------------------- pipeline
def _corpus(conn, pid, *, abstract="An abstract about claims.", pdf_path=None, year=2026):
    db.upsert_corpus(conn, {"id": pid, "venue_key": "acl-2026", "venue_name": "ACL 2026",
                            "year": year, "title": f"Paper {pid}", "abstract": abstract,
                            "pub_date": "2026-07", "tier": "main", "pdf_path": pdf_path})


@pytest.fixture
def kb(pm_env, pm_db):
    pm_env.cfg.pdf_dir.mkdir(parents=True, exist_ok=True)
    pdf = pm_env.cfg.pdf_dir / "acl_1.pdf"
    pdf.write_bytes(b"%PDF-1.7\n" + b"x" * 2048 + b"\n%%EOF\n")
    _corpus(pm_db, "acl:1", pdf_path=str(pdf))
    _corpus(pm_db, "acl:2")                       # abstract only
    _corpus(pm_db, "acl:3")                       # score 1 -> not selected by default
    _corpus(pm_db, "acl:4", abstract=None)        # no text at all
    for pid, s in (("acl:1", 3), ("acl:2", 2), ("acl:3", 1), ("acl:4", 2)):
        db.upsert_judgment(pm_db, "cv", pid, judge="claude-opus-5-5", score=s)
    pm_db.commit()
    pm_env.set(OLLAMA_API_KEY="dummy-test-key")
    return pm_db


@pytest.fixture
def fake_summ(monkeypatch):
    calls = []

    def fake(*, title, abstract, text, topic=None):
        calls.append({"title": title, "text": text, "topic": topic})
        level = "fulltext" if text else "abstract"
        return dict(VALID, tldr=f"summary of {title}"), {
            "model": "glm-5.3-flash", "level": level, "source_chars": len(text or abstract),
            "seconds": 0.1, "repaired": False}
    monkeypatch.setattr(prompts_v2, "summarize_full_ex", fake)
    monkeypatch.setattr(prompts_v2, "extract_text", lambda path: "Body text. " * 500)
    return calls


def test_pipeline_summarize_selects_by_score_and_resumes(kb, fake_summ):
    stats = summ_mod.summarize("cv", log=lambda m: None)
    assert stats["selected"] == 3                     # acl:1, acl:2, acl:4 (score >= 2)
    assert stats["fulltext"] == 1 and stats["abstract"] == 1 and stats["no_source"] == 1
    assert [c["title"] for c in fake_summ] == ["Paper acl:1", "Paper acl:2"]
    assert fake_summ[0]["topic"] == "cv"
    s1 = db.get_summary_v2(kb, "acl:1")
    assert s1["level"] == "fulltext" and s1["model"] == "glm-5.3-flash"
    assert s1["data"]["tldr"] == "summary of Paper acl:1"
    assert db.get_corpus(kb, "acl:1")["text_chars"] == len("Body text. " * 500)
    assert db.get_summary_v2(kb, "acl:2")["level"] == "abstract"
    assert db.get_summary_v2(kb, "acl:3") is None

    fake_summ.clear()
    again = summ_mod.summarize("cv", log=lambda m: None)   # resumable: nothing to do
    assert fake_summ == [] and again["skipped"] == 2
    run = kb.execute("SELECT * FROM runs WHERE cmd='summarize' ORDER BY id").fetchall()
    assert len(run) == 2 and run[-1]["finished_at"]


def test_pipeline_summarize_upgrades_abstract_to_fulltext(kb, fake_summ, pm_env):
    summ_mod.summarize("cv", log=lambda m: None)
    pdf = pm_env.cfg.pdf_dir / "acl_2.pdf"               # PDF appears later (safe id path)
    pdf.write_bytes(b"%PDF-1.7\n" + b"y" * 2048 + b"\n%%EOF\n")
    fake_summ.clear()
    stats = summ_mod.summarize("cv", log=lambda m: None)
    assert [c["title"] for c in fake_summ] == ["Paper acl:2"]
    assert stats["fulltext"] == 1
    assert db.get_summary_v2(kb, "acl:2")["level"] == "fulltext"


def test_pipeline_summarize_ids_force_and_limit(kb, fake_summ):
    summ_mod.summarize(ids=["acl:3", "nope:1"], log=lambda m: None)
    assert [c["title"] for c in fake_summ] == ["Paper acl:3"]
    assert fake_summ[0]["topic"] is None
    fake_summ.clear()
    summ_mod.summarize(ids=["acl:3"], force=True, log=lambda m: None)
    assert len(fake_summ) == 1
    fake_summ.clear()
    summ_mod.summarize("cv", limit=1, force=True, log=lambda m: None)
    assert [c["title"] for c in fake_summ] == ["Paper acl:1"]      # most relevant first


def test_pipeline_summarize_venue_selection(kb, fake_summ):
    summ_mod.summarize(venue_key="acl-2026", log=lambda m: None)
    assert sorted(c["title"] for c in fake_summ) == ["Paper acl:1", "Paper acl:2", "Paper acl:3"]


def test_pipeline_summarize_needs_api_key(kb, fake_summ, pm_env):
    pm_env.set(OLLAMA_API_KEY="")
    with pytest.raises(OllamaError, match="No Ollama API key"):
        summ_mod.summarize("cv", log=lambda m: None)
    assert fake_summ == []


def test_pipeline_summarize_stops_after_repeated_failures(kb, monkeypatch):
    def boom(**kw):
        raise OllamaError("service down")
    monkeypatch.setattr(prompts_v2, "summarize_full_ex", boom)
    monkeypatch.setattr(prompts_v2, "extract_text", lambda path: "Body text. " * 500)
    for pid in ("acl:5", "acl:6"):
        _corpus(kb, pid)
        db.upsert_judgment(kb, "cv", pid, judge="claude-opus-5-5", score=2)
    kb.commit()
    with pytest.raises(OllamaError, match="in a row"):
        summ_mod.summarize("cv", log=lambda m: None)


def test_cli_summarize_requires_selection(capsys):
    from papermine import cli
    assert cli.main(["summarize"]) == 2
    assert "give a TOPIC" in capsys.readouterr().err
    assert cli.main(["fetch"]) == 2


# ----------------------------------------------------------------- fetch (PDFs)
def test_fetch_downloads_resumes_and_checks_crc(pm_env, pm_db, monkeypatch):
    from papermine import net
    from papermine.pipeline import fetch as fetch_mod
    from papermine.sources import venues

    c = pm_db
    db.upsert_corpus(c, {"id": "acl:2026.acl-long.1", "venue_key": "acl-2026",
                         "venue_name": "ACL 2026", "title": "One",
                         "pdf_url": "https://aclanthology.org/2026.acl-long.1.pdf",
                         "ext": {"crc32": "0badf00d"}, "arxiv_id": "2601.00001"})
    db.upsert_corpus(c, {"id": "or:2", "venue_key": "iclr-2026", "venue_name": "ICLR 2026",
                         "title": "Two", "arxiv_id": "2602.00002"})
    db.upsert_corpus(c, {"id": "or:3", "venue_key": "iclr-2026", "venue_name": "ICLR 2026",
                         "title": "Three"})
    db.upsert_corpus(c, {"id": "or:4", "venue_key": "iclr-2026", "venue_name": "ICLR 2026",
                         "title": "Four (score 1)", "pdf_url": "https://x.org/4.pdf"})
    for pid, s in (("acl:2026.acl-long.1", 3), ("or:2", 2), ("or:3", 2), ("or:4", 1)):
        db.upsert_judgment(c, "cv", pid, judge="claude-opus-5-5", score=s)
    c.commit()
    calls = []

    def download_file(url, dest, *, expect_pdf=True, crc32=None, **kw):
        calls.append((url, dest.name, crc32))
        if "aclanthology" in url and crc32 != "0badf00d":
            return None
        if url.startswith("https://arxiv.org/pdf/2602") or "aclanthology" in url:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"%PDF-1.7\n" + b"z" * 2048 + b"\n%%EOF\n")
            return dest
        return None
    monkeypatch.setattr(net, "download_file", download_file)
    monkeypatch.setattr(venues, "resolve_pdf_url", lambda rec: rec.get("pdf_url"))
    monkeypatch.setattr(fetch_mod, "_fallback_urls", lambda rec: iter(()))
    stats = fetch_mod.fetch("cv", log=lambda m: None)
    assert stats == {"selected": 3, "have": 0, "downloaded": 2, "failed": 1,
                     "seconds": stats["seconds"]}
    assert calls[0] == ("https://aclanthology.org/2026.acl-long.1.pdf",
                        "acl_2026.acl-long.1.pdf", "0badf00d")
    assert ("https://arxiv.org/pdf/2602.00002", "or_2.pdf", None) in calls
    p1 = db.get_corpus(c, "acl:2026.acl-long.1")["pdf_path"]
    assert p1 == str(pm_env.cfg.pdf_dir / "acl_2026.acl-long.1.pdf")
    assert db.get_corpus(c, "or:3")["pdf_path"] is None
    calls.clear()
    again = fetch_mod.fetch("cv", log=lambda m: None)            # resumable
    assert again["have"] == 2 and [u for u, _, _ in calls] == []  # or:3 has no URL at all
    calls.clear()
    fetch_mod.fetch(ids=["or:4"], log=lambda m: None)
    assert calls == [("https://x.org/4.pdf", "or_4.pdf", None)]


def test_fetch_falls_back_to_title_lookup_when_venue_pdf_is_dead(pm_env, pm_db, monkeypatch):
    """A dead pre-proceedings PDF URL -> OpenAlex OA copies (OpenReview skipped) ->
    arXiv via Semantic Scholar; each URL is tried once and the first hit wins."""
    from papermine import net
    from papermine.pipeline import fetch as fetch_mod
    from papermine.sources import openalex, semanticscholar, venues

    c = pm_db
    db.upsert_corpus(c, {"id": "or:5", "venue_key": "colm-2025", "venue_name": "COLM 2025",
                         "title": "FacTool", "pdf_url": "https://proceedings.colm.cc/dead.pdf"})
    db.upsert_judgment(c, "cv", "or:5", judge="claude-opus-5-5", score=2)
    c.commit()
    calls = []

    def download_file(url, dest, *, expect_pdf=True, crc32=None, **kw):
        calls.append(url)
        if url == "https://arxiv.org/pdf/2307.13528":
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"%PDF-1.7\n" + b"z" * 2048 + b"\n%%EOF\n")
            return dest
        return None

    monkeypatch.setattr(net, "download_file", download_file)
    monkeypatch.setattr(venues, "resolve_pdf_url", lambda rec: rec.get("pdf_url"))
    work = types.SimpleNamespace(pdf_urls=["https://openreview.net/pdf?id=x",
                                           "https://proceedings.colm.cc/dead.pdf",
                                           "https://example.org/oa.pdf"])
    monkeypatch.setattr(openalex, "resolve_title", lambda title, threshold: work)
    monkeypatch.setattr(semanticscholar, "match_title",
                        lambda title: {"externalIds": {"ArXiv": "2307.13528"}})
    stats = fetch_mod.fetch("cv", log=lambda m: None)
    assert stats["downloaded"] == 1 and stats["failed"] == 0
    assert calls == ["https://proceedings.colm.cc/dead.pdf", "https://example.org/oa.pdf",
                     "https://arxiv.org/pdf/2307.13528"]

    # OpenAlex down and no arXiv match: reported as failed, no crash
    db.upsert_corpus(c, {"id": "or:6", "venue_key": "colm-2025", "venue_name": "COLM 2025",
                         "title": "Six", "pdf_url": "https://proceedings.colm.cc/dead6.pdf"})
    db.upsert_judgment(c, "cv", "or:6", judge="claude-opus-5-5", score=2)
    c.commit()

    def boom(title, threshold):
        raise openalex.OpenAlexError("down")
    monkeypatch.setattr(openalex, "resolve_title", boom)
    monkeypatch.setattr(semanticscholar, "match_title", lambda title: None)
    calls.clear()
    stats = fetch_mod.fetch("cv", log=lambda m: None)
    assert stats["failed"] == 1 and calls == ["https://proceedings.colm.cc/dead6.pdf"]
