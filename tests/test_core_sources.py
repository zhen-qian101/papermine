"""sources/openalex.py + sources/pdf.py fixes (no network: urlopen is faked)."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from papermine.config import CFG
from papermine.sources import openalex, pdf


def _raw(wid, title, cited=0, year=2022, **kw):
    d = {"id": f"https://openalex.org/{wid}", "title": title, "publication_year": year,
         "cited_by_count": cited, "authorships": [], "topics": []}
    d.update(kw)
    return d


class FakeResp(io.BytesIO):
    def __init__(self, data: bytes, headers=None):
        super().__init__(data)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# --------------------------------------------------------------------------- openalex
def test_rank_prefers_similarity_over_citations():
    target = openalex._norm("Large Language Models are Zero Shot Reasoner")
    cands = [_raw("W1", "Language Models are Few-Shot Learners", cited=30000),
             _raw("W2", "Large Language Models are Zero-Shot Reasoners.", cited=3000)]
    best, _ = openalex._rank(cands, target, 0.75)
    assert best.id == "W2"


def test_rank_exact_duplicates_pick_most_cited():
    target = openalex._norm("FEVER: a Large-scale Dataset")
    cands = [_raw("W1", "FEVER: a large-scale dataset", cited=5),
             _raw("W2", "FEVER - a Large-scale Dataset", cited=500),
             _raw("W3", "FEVER: a Large-scale Dataset for X", cited=9000)]
    best, key = openalex._rank(cands, target, 0.75)
    assert best.id == "W2" and key[0] is True


def test_get_works_selects_referenced_works(monkeypatch):
    seen = []

    def fake_get(path, params, **kw):
        seen.append(params)
        assert "referenced_works" in params["select"]
        return {"results": [_raw("W1", "T", referenced_works=["https://openalex.org/W9"])]}

    monkeypatch.setattr(openalex, "_get", fake_get)
    works = openalex.get_works(["W1"])
    assert works[0].referenced_works == ["W9"]
    assert openalex.works_by_ids(["https://openalex.org/W1"])["W1"].title == "T"


def test_works_by_dois_normalises(monkeypatch):
    monkeypatch.setattr(openalex, "_get", lambda path, params, **kw: {"results": [
        _raw("W1", "T", doi="https://doi.org/10.18653/V1/2026.ACL-LONG.1")]})
    got = openalex.works_by_dois(["https://doi.org/10.18653/v1/2026.acl-long.1"])
    assert list(got) == ["10.18653/v1/2026.acl-long.1"]


def test_resolve_title_skips_search_on_exact_match(monkeypatch):
    calls = []

    def fake_get(path, params, **kw):
        calls.append(params)
        return {"results": [_raw("W1", "Attention Is All You Need", cited=1)]}

    monkeypatch.setattr(openalex, "_get", fake_get)
    assert openalex.resolve_title("Attention is all you need").id == "W1"
    assert len(calls) == 1 and "filter" in calls[0]


def test_resolve_title_surfaces_quota(monkeypatch):
    def fake_get(path, params, **kw):
        raise openalex.QuotaError("budget")

    monkeypatch.setattr(openalex, "_get", fake_get)
    with pytest.raises(openalex.QuotaError):
        openalex.resolve_title("Anything")


def test_get_sends_key_not_email_and_caches(pm_env, monkeypatch):
    pm_env.set(OPENALEX_API_KEY="oa-test-key")
    urls = []

    def urlopen(req, timeout):
        urls.append(req.full_url)
        assert "papermine/0.3" in req.get_header("User-agent")
        return FakeResp(json.dumps({"results": []}).encode())

    monkeypatch.setattr(openalex.urllib.request, "urlopen", urlopen)
    openalex._get("/works", {"search": "x"})
    openalex._get("/works", {"search": "x"})               # disk cache hit
    assert len(urls) == 1
    assert "api_key=oa-test-key" in urls[0] and "mailto" not in urls[0]
    cached = list((CFG.cache_dir / "openalex").rglob("*.json"))
    assert cached and "oa-test-key" not in cached[0].read_text()


def test_get_429_raises_quota_without_long_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(openalex.time, "sleep", sleeps.append)

    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 429, "x", {"Retry-After": "44586"},
                                     io.BytesIO(b""))

    monkeypatch.setattr(openalex.urllib.request, "urlopen", urlopen)
    with pytest.raises(openalex.QuotaError, match="12.4 h"):
        openalex._get("/works", {"search": "x"}, cache=False)
    assert all(s < 1 for s in sleeps)


def test_get_4xx_not_retried(monkeypatch):
    calls = []

    def urlopen(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(b""))

    monkeypatch.setattr(openalex.urllib.request, "urlopen", urlopen)
    with pytest.raises(openalex.OpenAlexError):
        openalex._get("/works", {"filter": "bad"}, cache=False)
    assert len(calls) == 1


def test_slug_transliterates():
    assert openalex._slug("Über alles", 2020) == "uber-alles-2020"
    assert openalex._slug("大規模言語モデル", 2024) == "untitled-2024"


def test_pdf_candidates_include_locations_and_arxiv():
    w = openalex._to_work(_raw(
        "W1", "T", best_oa_location={"pdf_url": None, "landing_page_url": "https://x.org/p"},
        primary_location={"pdf_url": "https://aclanthology.org/a.pdf"},
        locations=[{"landing_page_url": "https://arxiv.org/abs/2401.01234v2"},
                   {"pdf_url": "https://aclanthology.org/a.pdf"}]))
    assert w.pdf_urls == ["https://aclanthology.org/a.pdf", "https://arxiv.org/pdf/2401.01234"]
    assert w.arxiv_id == "2401.01234" and w.pdf_url == "https://aclanthology.org/a.pdf"


# --------------------------------------------------------------------------- pdf
_PDF = b"%PDF-1.7\n" + b"x" * 3000 + b"\n%%EOF\n"


def test_download_retries_truncated_then_succeeds(monkeypatch):
    monkeypatch.setattr(pdf.time, "sleep", lambda s: None)
    bodies = [_PDF[:2000], _PDF]

    def urlopen(req, timeout):
        return FakeResp(bodies.pop(0))

    monkeypatch.setattr(pdf.urllib.request, "urlopen", urlopen)
    p = pdf.download("https://example.org/a.pdf", "acl:2026.acl-long.1")
    assert p is not None and p.name == "acl_2026.acl-long.1.pdf"
    assert p.read_bytes() == _PDF
    assert not list(CFG.pdf_dir.glob("*.part"))
    # cached complete file -> no network
    monkeypatch.setattr(pdf.urllib.request, "urlopen", lambda *a, **k: pytest.fail("net"))
    assert pdf.download("https://example.org/a.pdf", "acl:2026.acl-long.1") == p


def test_download_rejects_html_and_bad_schemes(monkeypatch):
    monkeypatch.setattr(pdf.urllib.request, "urlopen",
                        lambda req, timeout: FakeResp(b"<html>bot wall</html>" * 100))
    assert pdf.download("https://example.org/a.pdf", "W1") is None
    assert pdf.download("file:///etc/passwd", "W2") is None
    assert not list(CFG.pdf_dir.glob("*"))


def test_download_retries_503_and_gives_up_on_404(monkeypatch):
    sleeps = []
    monkeypatch.setattr(pdf.time, "sleep", sleeps.append)
    calls = []

    def urlopen(req, timeout):
        calls.append(1)
        code = 503 if len(calls) == 1 else 404
        raise urllib.error.HTTPError(req.full_url, code, "x", {"Retry-After": "2"},
                                     io.BytesIO(b""))

    monkeypatch.setattr(pdf.urllib.request, "urlopen", urlopen)
    assert pdf.download("https://example.org/a.pdf", "W1") is None
    assert len(calls) == 2 and sleeps == [2.0]


def test_download_size_cap(monkeypatch):
    monkeypatch.setattr(pdf.urllib.request, "urlopen", lambda req, timeout: FakeResp(_PDF))
    assert pdf.download("https://example.org/a.pdf", "W1", max_bytes=1500) is None
    assert not list(CFG.pdf_dir.glob("*"))


def test_download_any_tries_next_url(monkeypatch):
    def urlopen(req, timeout):
        if "bad" in req.full_url:
            return FakeResp(b"<html>" * 300)
        return FakeResp(_PDF)

    monkeypatch.setattr(pdf.urllib.request, "urlopen", urlopen)
    assert pdf.download_any(["https://bad.example/x", None, "https://ok.example/y"], "W1")


def test_references_section_uses_heading_lines():
    body = "Intro. " * 500
    text = (body + "\nReferences\n[1] Thorne et al. FEVER.\n[2] Wadden. SciFact.\n"
            "A Appendix\nWe align with human preferences\nusing DPO. y y y\n")
    assert pdf.references_section(text).startswith("References\n[1] Thorne")
    assert pdf.references_section(body + "\nno bibliography here\n") == ""
    md = body + "\n## 7 References\n- Smith 2020\n"
    assert pdf.references_section(md).startswith("References\n- Smith")


def test_related_work_section_skips_intro_mentions():
    text = ("1 Introduction\nWe discuss related work in Section 6.\n" + "x " * 4000 +
            "\n6 Related Work\nPrior fact-checking systems ...\n")
    out = pdf.related_work_section(text)
    assert "Prior fact-checking systems" in out[:400]
    alt = "abc\n2 Background and Related Literature\nfoo"
    assert "Background and Related Literature" in pdf.related_work_section(alt)
