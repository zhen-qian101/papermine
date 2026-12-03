"""Text budget of the full-paper prompts: where the reference list ends
(``sources/pdf.appendix_start``), LREC reference headings
(``sources/pdf.references_section``) and ``prompts_v2.prepare_text_ex`` with its
coverage report. No LLM, no network.

The heading fixtures are short synthetic strings modelled on headings measured
in the corpus (pypdf extraction of 311 PDFs, 2026-12-03): lettered ACL/COLM/ICLR
appendix headings, pypdf small caps ("A L IMIT GEN ..."), ICML "A. ...", docling
"## A ...", and reference lines that start with the article "A".
"""

from __future__ import annotations

import pytest

from papermine.llm import prompts_v2
from papermine.sources import pdf

COVERAGE_KEYS = {
    "total_chars", "body_chars_total", "body_chars_kept", "appendix_detected",
    "appendix_chars_total", "appendix_chars_kept", "refs_detected", "refs_chars_total",
    "refs_chars_kept", "body_truncated", "appendix_partially_read",
}


# ----------------------------------------------------------------- synthetic text
def _entry(i: int) -> str:
    """One ACL-style reference entry, wrapped like pypdf's two-column output."""
    return (f"Alex Author{i}, Bea Builder, and Chris Coder. 20{10 + i % 15}.\n"
            f"Measuring things number {i} with small models.\n"
            f"In Proceedings of the Example Meeting, pages\n{i}0–{i}9.")


def _refs(n: int = 12, heading: str = "References") -> str:
    return heading + "\n" + "\n".join(_entry(i) for i in range(n))


def _prose(n: int = 40) -> str:
    return "\n".join(f"Appendix prose line {i} explains the setup in detail." for i in range(n))


BODY = "Title\nAbstract\n" + "\n".join(f"Body sentence {i} of the paper." for i in range(300))


def _tail(refs: str, appendix: str) -> str:
    return refs + "\n" + appendix


# ----------------------------------------------------------------- appendix headings found
@pytest.mark.parametrize("appendix", [
    # lettered heading followed by its first subsection (ACL)
    "A Detailed Implementation\nA.1 Hyperparameters\n" + _prose(),
    # lettered heading, next letter later
    "A Prompt Template\n" + _prose() + "\nB Additional Results\n" + _prose(),
    # pypdf small caps
    "A L IMIT GEN Benchmark\nA.1 L IMIT GEN-Syn\n" + _prose(),
    "A E XAMPLES OF COLLECTED DATA\n" + _prose() + "\nB M ORE RESULTS\n" + _prose(),
    # ICML style with a period after the letter
    "A. SOTA Mention Analysis\n" + _prose() + "\nB. Datasheet\n" + _prose(),
    # commas and ampersand in a heading
    "A Code, Data, and Artifact Availability\n" + _prose() + "\nB Dataset Details\n" + _prose(),
    # heading wrapped over two lines (trailing comma / trailing "and")
    "A RAGAS definitions: Context Relevance,\nFaithfulness\n" + _prose()
    + "\nB Examples of limitation of current\nmetrics\n" + _prose(),
    # mixed-case first word
    "A RankGPT prompting details\n" + _prose() + "\nB Full retrieval ablations\n" + _prose(),
    # the "A" heading line is missing; the appendix starts at A.1
    "A.1 Additional Annotation Details\n" + _prose() + "\nA.2 Agreement\n" + _prose(),
    # a single-section appendix (no B, no A.1): no reference entries follow it
    "A Limitations\n" + _prose(60),
    "A Ethics and Broader Impact Statements\n" + _prose(60),
    # docling markdown heading
    "## A Details\n" + _prose(),
    # Appendix / Supplementary in any form
    "Appendix\n" + _prose(),
    "A Appendix\n" + _prose(),
    "APPENDIX\n" + _prose(),
    "A PPENDIX\n" + _prose(),
    "Appendices\n" + _prose(),
    "10 Appendix\n" + _prose(),
    "Appendix A: Prompt for topic labelling\n" + _prose(),
    "A Supplementary Results\n" + _prose(),
    "B Supplementary: Experimental design\n" + _prose(),
    "A SUPPLEMENTARY TABLES AND FIGURES\n" + _prose(),
    "A S UPPLEMENTARY FIGURES\n" + _prose(),
    "Supplementary Contents\n" + _prose(),
    "Supplementary materials\n" + _prose(),
    "## Appendix\n" + _prose(),
])
def test_appendix_heading_ends_the_reference_list(appendix):
    refs = _refs()
    tail = _tail(refs, appendix)
    assert pdf.appendix_start(tail) == len(refs) + 1


@pytest.mark.parametrize("appendix", [
    # a year-like number, a URL or a venue word in the heading itself
    "Appendix A: Results on the 2024 test split\n" + _prose() + "\nAppendix B: Prompts\n" + _prose(),
    "Appendix A: Scaling to 2048 tokens\n" + _prose(),
    "Appendix C: Code (https://github.com/example/repo)\n" + _prose(),
    "Appendix A: Conference statistics\n" + _prose(),
    "A Results on the 2024 split\n" + _prose() + "\nB Prompts\n" + _prose(),
    "A Results on the 2024 split\n" + _prose(60),                   # single section
    "A.1 TREC 2022 Clinical Trials Track\n" + _prose() + "\nA.2 Agreement\n" + _prose(),
    "## A Results on WMT 2024\n" + _prose(),
], ids=lambda a: a.split("\n", 1)[0])
def test_appendix_heading_with_a_year_or_url_ends_the_reference_list(appendix):
    refs = _refs()
    tail = _tail(refs, appendix)
    assert pdf.appendix_start(tail) == len(refs) + 1


def test_appendix_with_a_year_in_its_heading_reaches_the_prompt():
    """The appendix is read as appendix, not cut with the reference list."""
    refs = _refs(300)                                        # longer than refs_budget
    appendix = ("Appendix A: Results on the 2024 test split\n" + _prose()
                + "\nAppendix B: Prompts\n" + _prose())
    body, refs_out, cov = prompts_v2.prepare_text_ex(BODY + "\n" + refs + "\n" + appendix,
                                                     refs_budget=5_000)
    assert cov["appendix_detected"] and cov["appendix_chars_total"] == len(appendix)
    assert body.endswith(appendix) and "Results on the 2024" not in refs_out


@pytest.mark.parametrize("line", [
    # a year, URL or venue word that only the relaxed check lets through: what
    # follows is the reference list, so the line is not an appendix heading
    "A Shared Task on Fact Checking at CLEF 2021",
    "A Benchmark for Claim Verification 2023 Edition",
    "Appendix A: 2021 Data Release",
    "Supplementary material at https://example.org/data",
    "Appendix to the Journal of Example Studies",
    # reference-entry markers on the line itself
    "Appendix B. In Proceedings of ACL 2020",
    "Supplementary Materials. arXiv preprint",
    "A Survey (2020)",
    "A Benchmark, 2021",
])
def test_reference_lines_with_years_or_urls_are_not_headings(line):
    refs = _refs(6) + "\n" + line + "\n" + "\n".join(_entry(i) for i in range(6, 14))
    assert pdf.appendix_start(refs) is None
    tail = _tail(refs, "A Prompts\n" + _prose() + "\nB Results\n" + _prose())
    assert pdf.appendix_start(tail) == len(refs) + 1


def test_appendix_after_a_page_number_and_running_header():
    refs = _refs() + "\n20663\nPublished as a conference paper at ICLR 2026"
    tail = _tail(refs, "A Samples\nA.1 More samples\n" + _prose())
    assert pdf.appendix_start(tail) == len(refs) + 1


# ----------------------------------------------------------------- reference lines kept
@pytest.mark.parametrize("line", [
    "A survey on hallucination in large language models:",        # lowercase: a title
    "A New Benchmark Dataset for Fake News Detection.",            # ends like a sentence
    "A Graph RAG Approach to Query-Focused Summa-",                # hyphenated wrap
    "A review. arXiv:1807.05511.",
    "A. Smith, B. Jones, and C. Lee. 2020.",                       # initials
    "A Two-Wing Optimization Strategy for Evidential",             # title case, wrapped
    "A University-Level Benchmark for Evaluating",
    "A B C D",                                                     # table row
    "A 0.94 0.93 0.95",
])
def test_reference_lines_starting_with_a_are_not_headings(line):
    refs = _refs(6) + "\n" + line + "\n" + "\n".join(_entry(i) for i in range(6, 14))
    assert pdf.appendix_start(refs) is None
    # ...and they do not hide the real appendix after the list
    tail = _tail(refs, "A Prompts\n" + _prose() + "\nB Results\n" + _prose())
    assert pdf.appendix_start(tail) == len(refs) + 1


def test_title_case_reference_line_is_not_confirmed_by_the_real_appendix():
    """A reference title "A Xxx Yyy" followed (much later) by the real appendix's
    "B" heading must not end the list: the entries after it read as references."""
    refs = (_refs(4) + "\nA Multimodal Dataset for Intent-Aware Synthetic\n"
            + "\n".join(_entry(i) for i in range(4, 16)))
    tail = _tail(refs, "A Evaluation Metrics\n" + _prose(10)
                 + "\nA VeriTeC Hungarian METEOR.A VeriTeC\n" + _prose(10)
                 + "\nB Annotation\n" + _prose())
    assert pdf.appendix_start(tail) == len(refs) + 1


def test_lowercase_appendix_prose_is_not_a_heading():
    refs = _refs()
    tail = refs + "\nappendix F.2, and we thank the reviewer for it.\n" + _prose(5)
    assert pdf.appendix_start(tail) is None
    assert pdf.appendix_start("") is None


def test_heading_at_offset_zero_is_skipped():
    # The tail starts at the References heading; pos=1 skips it.
    assert pdf.appendix_start("Appendix\n" + _prose()) is None
    assert pdf.appendix_start("Appendix\n" + _prose(), 0) == 0


# ----------------------------------------------------------------- LREC references
def test_lrec_bibliographical_and_language_resource_references():
    body = BODY + "\n7. Conclusion\nWe conclude.\n"
    refs = (_refs(8, "8. Bibliographical References") + "\n"
            + _refs(3, "9. Language Resource References"))
    text = body + refs + "\nA. Appendix A\n" + _prose()
    sec = pdf.references_section(text, window=len(text))
    assert sec.startswith("Bibliographical References")
    assert "Language Resource References" in sec                 # both lists
    a = pdf.appendix_start(sec)
    assert sec[a:].startswith("A. Appendix A")
    # Only the language-resource list (unnumbered heading) is enough too.
    only = body + "Language Resource References\n" + "\n".join(_entry(i) for i in range(5))
    assert pdf.references_section(only).startswith("Language Resource References")
    # Prose mentioning the words is not a heading.
    assert pdf.references_section(BODY + "\nWe list bibliographical references below.\n") == ""


def test_lrec_prepare_text_ex_finds_both_reference_lists():
    refs = (_refs(8, "8. Bibliographical References") + "\n"
            + _refs(3, "9. Language Resource References"))
    body, refs_out, cov = prompts_v2.prepare_text_ex(BODY + "\n" + refs)
    assert cov["refs_detected"] and not cov["appendix_detected"]
    assert refs_out.startswith("Bibliographical References")
    assert "Language Resource References" in refs_out
    assert "Bibliographical References" not in body


# ----------------------------------------------------------------- prepare_text_ex
def test_prepare_text_ex_splits_body_references_appendix():
    refs = _refs()
    appendix = "A Detailed Implementation\nA.1 Hyperparameters\n" + _prose()
    body, refs_out, cov = prompts_v2.prepare_text_ex(BODY + "\n" + refs + "\n" + appendix)
    assert set(cov) == COVERAGE_KEYS
    assert refs_out == refs
    assert "A Detailed Implementation" not in refs_out
    assert body.startswith("Title") and body.endswith(appendix)
    assert cov["refs_detected"] and cov["appendix_detected"]
    assert cov["body_chars_total"] == cov["body_chars_kept"] == len(BODY)
    assert cov["appendix_chars_total"] == cov["appendix_chars_kept"] == len(appendix)
    assert cov["refs_chars_total"] == cov["refs_chars_kept"] == len(refs)
    assert not cov["body_truncated"] and not cov["appendix_partially_read"]
    assert cov["total_chars"] == len(BODY) + len(refs) + len(appendix) + 2


def test_appendix_has_its_own_budget_when_the_body_is_cut():
    body_in = "Introduction\n" + ("body text " * 20_000)            # ~200k chars
    appendix = "A Prompt Template\n" + ("prompt detail " * 10_000)  # ~140k chars
    text = body_in + "\n" + _refs(80) + "\n" + appendix           # refs ~12k chars
    body, refs, cov = prompts_v2.prepare_text_ex(text, body_budget=50_000,
                                                 refs_budget=5_000, appendix_budget=30_000)
    head, sep, app = body.partition("\n\nA Prompt Template")
    assert sep and len(head) == 50_000 and "[...]" in head    # body cut to its budget
    assert len(sep + app) <= 30_000 + 2 and app.endswith("[...]")
    assert len(refs) == 5_000
    assert cov["body_truncated"] and cov["appendix_partially_read"]
    assert cov["body_chars_kept"] == 50_000 - len("\n\n[...]\n\n")
    assert cov["appendix_chars_kept"] < cov["appendix_chars_total"]
    assert cov["refs_chars_kept"] == 5_000 < cov["refs_chars_total"]


def test_appendix_uses_room_left_by_body_and_references():
    # Short body + short references: the appendix may use what they leave of
    # body_budget + refs_budget, beyond its own budget (never less than before).
    appendix = "A Prompt Template\n" + ("prompt detail " * 5_000).strip()   # ~70k chars
    text = BODY + "\n" + _refs() + "\n" + appendix
    body, refs, cov = prompts_v2.prepare_text_ex(text, appendix_budget=10_000)
    assert cov["appendix_chars_kept"] == cov["appendix_chars_total"]
    assert body.endswith(appendix)


def test_prepare_text_ex_without_references_and_empty():
    body, refs, cov = prompts_v2.prepare_text_ex(None)
    assert (body, refs) == ("", "") and set(cov) == COVERAGE_KEYS
    assert cov["total_chars"] == 0 and not cov["refs_detected"]
    body, refs, cov = prompts_v2.prepare_text_ex("Just a body.\nA Limitations\nNone here.")
    assert refs == "" and body.endswith("None here.")
    assert not cov["refs_detected"] and not cov["appendix_detected"]   # only after references
    assert cov["body_chars_kept"] == cov["body_chars_total"] == len(body)


def test_prepare_text_is_the_thin_wrapper():
    text = BODY + "\n" + _refs() + "\nA Prompts\nA.1 Judge\n" + _prose()
    body, refs, _ = prompts_v2.prepare_text_ex(text)
    assert prompts_v2.prepare_text(text) == (body, refs)
    assert prompts_v2.APPENDIX_BUDGET == 60_000
