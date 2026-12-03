"""Topic-neutral 8-aspect digests (digest v3): the deterministic evidence-quote
check, reply coercion, the glm call paths (repair, truncation), the
``pipeline.digest`` driver (cache, PDF fetch, abstract fallback, no transaction
across glm), ``digests`` storage, the re-scoring text and ``pm digest``.
No network and no real LLM: ``ollama._chat_once`` is scripted."""

from __future__ import annotations

import json

import pytest

from papermine import cli
from papermine.llm import digest as dg
from papermine.llm import ollama, prompts_v2
from papermine.llm.ollama import LLMReply, OllamaError, OllamaTruncated
from papermine.pipeline import digest as pd
from papermine.pipeline import fetch as fetch_mod
from papermine.store import db

# A small "paper": body with a results table caption, a reference list and an
# appendix after it. Extraction noise on purpose: ligature, line-break
# hyphenation, curly quotes, an en dash and ragged whitespace.
BODY = (
    "1 Introduction\n"
    "We study scientiﬁc claim verifi-\ncation, the task of deciding whether a claim is "
    "supported by evidence from the literature. " * 3 +
    "\nOur method, “Retrieve-then-Verify”, ﬁrst retrieves abstracts and then "
    "classiﬁes each claim–evidence pair.\n"
    "2 Experiments\nWe evaluate on SciFact and HealthVer and compare against MultiVerS and a "
    "majority-class baseline.  Table 2: Macro-F1 on SciFact; our method reaches 72.4 versus "
    "69.1 for MultiVerS.\n"
    "On HealthVer our method is worse than MultiVerS (61.0 vs 63.5).\n"
    + "Filler sentence about related work and the setup of the experiments. " * 40 +
    "\n6 Limitations\nOur study is limited to English claims and a single run per setting.\n"
)
REFS = ("References\n"
        "David Wadden, Shanchuan Lin, Kyle Lo, et al. 2020. Fact or Fiction: Verifying "
        "Scientific Claims. In Proceedings of EMNLP 2020, pages 7534-7550.\n"
        "David Wadden, Kyle Lo, et al. 2022. MultiVerS: Improving scientific claim "
        "verification with weak supervision. In Findings of NAACL 2022.\n")
APPENDIX = ("A Additional Results\nTable 7: Macro-F1 with a smaller retriever; our method "
            "drops to 66.2 on SciFact.\n")
TEXT = BODY + "\n" + REFS + "\n" + APPENDIX
ABSTRACT = ("We verify scientific claims with a retrieve-then-verify pipeline. "
            "It reaches 72.4 macro-F1 on SciFact.")

VALID = {
    "tldr": "A retrieve-then-verify pipeline for scientific claim verification.",
    "paper_type": "new_method",
    "research_areas": ["fact verification", "scientific NLP"],
    "task": {"summary": "Decide whether a scientific claim is supported by the literature.",
             "input": "a claim", "output": "a verdict", "setting": "supervised",
             "domain": "biomedical",
             "evidence": "the task of deciding whether a claim is supported by evidence from "
                         "the literature"},
    "contribution": {"novelty": "A two-stage retrieve-then-verify method.",
                     "items": [{"statement": "Retrieve-then-Verify pipeline", "type": "method"}],
                     "evidence": "Our method, \"Retrieve-then-Verify\", first retrieves abstracts"},
    "datasets": {"items": [{"name": "SciFact", "role": "existing", "usage": "eval", "size": "",
                            "domain": "biomedical", "notes": ""},
                           {"name": "HealthVer", "role": "existing", "usage": "eval", "size": "",
                            "domain": "health", "notes": ""}],
                 "evidence": "We evaluate on SciFact and HealthVer"},
    "methodology": {"overview": "Retrieve abstracts, then classify claim-evidence pairs.",
                    "steps": ["retrieve abstracts", "classify each claim-evidence pair"],
                    "models": [{"name": "Retrieve-then-Verify", "role": "proposed"}],
                    "evidence": "first retrieves abstracts and then classifies each "
                                "claim-evidence pair"},
    "baselines": {"items": [{"name": "MultiVerS", "kind": "prior_system", "note": ""},
                            {"name": "majority class", "kind": "trivial", "note": ""}],
                  "evidence": "compare against MultiVerS and a majority-class baseline"},
    "metrics": {"items": [{"name": "Macro-F1", "definition": "unweighted mean F1 over labels"}],
                "protocol": "single run", "evidence": "Table 2: Macro-F1 on SciFact"},
    "results": {"summary": "Wins on SciFact, loses on HealthVer.",
                "items": [{"setting": "SciFact", "metric": "Macro-F1", "value": "72.4",
                           "best_baseline": "MultiVerS", "baseline_value": "69.1",
                           "outcome": "win", "source": "Table 2"},
                          {"setting": "HealthVer", "metric": "Macro-F1", "value": "61.0",
                           "best_baseline": "MultiVerS", "baseline_value": "63.5",
                           "outcome": "loss", "source": "Section 2"}],
                "evidence": "our method reaches 72.4 versus 69.1 for MultiVerS"},
    "limitations": {"author_stated": ["English claims only", "single run per setting"],
                    "evident": ["no significance tests"],
                    "evidence": "Our study is limited to English claims and a single run per "
                                "setting."},
    "key_references": [{"title": "Fact or Fiction: Verifying Scientific Claims", "year": 2020,
                        "why": "dataset", "intent": "uses_dataset"}],
}


# ----------------------------------------------------------------- quote checker
@pytest.mark.parametrize("quote, state", [
    ("claim verification, the task", "exact"),                   # "verifi-\ncation"
    ("We study scientific claim", "exact"),                       # ﬁ ligature
    ('Our method, "Retrieve-then-Verify", first', "exact"),       # curly quotes, ﬁ
    ("each claim-evidence pair", "exact"),                        # en dash
    ("Table 2: Macro-F1 on SciFact;  OUR METHOD reaches", "exact"),   # spaces, case
    ("“we study scientific claim verification”.", "exact"),  # edge quotes/punct
    ("our method reaches 72.4 versus 69.1 for MultiVerS on SciFact", "approx"),  # one extra word
    ("our method is worse than MultiVerS (61.0 versus 63.5)", "approx"),    # one word changed?
    ("We evaluate on SciFact ... compare against MultiVerS", "approx"),     # elided
    ("We introduce a new dataset of ten thousand tweets about vaccines", "missing"),
    ("", "empty"), ("   ", "empty"), ("...", "empty"),
])
def test_check_quote_cases(quote, state):
    assert dg.check_quote(quote, TEXT) == state


def test_check_quote_normalisation_details():
    src = "The Factorfiction base-\nline under­performs (see Table 3 )."
    assert dg.check_quote("baseline underperforms (see Table 3).", src) == "exact"
    assert dg.check_quote("The Fact or fiction baseline underperforms", src) == "approx"
    assert dg.normalize_for_match("scientiﬁc ﬂow ‘a’ “b” A—B") \
        == "scientific flow 'a' \"b\" ab"
    # a different word in a short quote is not tolerated
    assert dg.check_quote("the baseline overperforms", src) == "missing"


NUMBERS = ("Our method reaches an accuracy of 72.45 on FEVER and improves F1 by 31.2 points "
           "over the baseline. Gains range 2-3 points on GPT-4 and 1,234 claims were "
           "checked by annotators online3 in total.")


@pytest.mark.parametrize("quote, state", [
    # a partial number or word at the quote's edge is not the paper's text
    ("accuracy of 72.4", "missing"),
    ("improves F1 by 3", "missing"),
    ("Gains range 23 points", "missing"),              # "2-3" is not "23"
    ("checked by annot", "missing"),
    ("Our method reaches an accuracy of 72.4", "missing"),       # spaceless path too
    ("accuracy of 72.4 ... improves F1 by 31.2", "missing"),     # elided parts too
    # whole words and numbers still match
    ("accuracy of 72.45", "exact"),
    ("improves F1 by 31.2 points", "exact"),
    ("Gains range 2–3 points", "exact"),               # en dash
    ("range 2 - 3 points", "exact"),
    ("on GPT-4 and 1,234 claims", "exact"),
    ("checked by annotators online", "exact"),         # a glued footnote marker "online3"
    ("Our method reaches an accuracy of 72.45 on FEVER", "exact"),
    ("accuracy of 72.45 ... improves F1 by 31.2", "approx"),
])
def test_check_quote_respects_word_and_number_boundaries(quote, state):
    assert dg.check_quote(quote, NUMBERS) == state


LONG = ("Our method reaches an accuracy of 72.45 on FEVER and improves F1 by 31.2 points "
        "over the baseline")


@pytest.mark.parametrize("quote", [
    "an accuracy of 72", "45 on FEVER and improves",       # cut at the decimal point
    "improves F1 by 31", "1 claims were checked",           # ... or the thousands separator
    "Our method reaches an accuracy of 72",                 # spaceless path
    "234 claims were checked by annotators online",         # spaceless path, start
    LONG.replace("72.45", "72"),                            # one cut number in a long quote
    LONG.replace("72.45", "75.3"),                          # one changed number
    LONG.replace("31.2", "31.02"),
    LONG.replace("31.2", "312"),                            # spaceless path: point dropped
    LONG.replace("72.45", "7245"),
])
def test_check_quote_number_cut_or_changed_is_missing(quote):
    """The token alignment tolerates a changed word, never a changed number: "72.45"
    and "1,234" are kept whole, so a quote that cuts them is not the paper's text."""
    assert dg.check_quote(quote, NUMBERS) == "missing"


@pytest.mark.parametrize("quote", [
    LONG.replace("points", "point"),                        # one changed word
    LONG.replace("on FEVER", "on the FEVER"),               # one extra word
    "our method reaches 72.45 accuracy on FEVER and improves F1 by 31.2",   # word order
])
def test_check_quote_tolerates_a_changed_word_around_whole_numbers(quote):
    assert dg.check_quote(quote, NUMBERS) == "approx"


@pytest.mark.parametrize("quote, src, state", [
    # the alignment may skip source words, never the number the quote cuts
    ("lengths over the 1", "Thinking lengths over the 1858 items in Figure 1. We", "missing"),
    ("lengths over the 1", "Thinking lengths over the 1,858 items in Figure 1. We", "missing"),
    ("Activist Report 17,869 1", "Activist Report 17,869 1,169 Table 1: News", "missing"),
    ("Activist Report 17869 1", "Activist Report 17,869 1,169 Table 1: News", "missing"),
    # a skipped number that is not cut is still a tolerated gap
    ("Accuracy of 72.45 and 81.2 on dev", "Accuracy of 72.45 (0.3) and 81.2 on dev", "approx"),
    ("accuracy 72.45 72.45 on test", "accuracy 72.45 (x) 72.45 on test", "approx"),
    ("model scores 0.74 0.81 0.79 0.90 and 0.66 on the five splits",       # a cell left out
     "The model scores 0.74 0.78 0.81 0.79 0.90 and 0.66 on the five splits.", "approx"),
])
def test_check_quote_number_is_not_aligned_past_the_number_it_cuts(quote, src, state):
    assert dg.check_quote(quote, src) == state


REFORMAT = ("We annotate 1,234 claims and 5000 tweets; the threshold is .5 and the margin 0.25. "
            "Recall rises to 0.50 with 12% of the labels, a gain of 3 % over Llama 3.1 and "
            "F1 of 72.45 on the 4.0 split.")


@pytest.mark.parametrize("quote, state", [
    # a number written differently, same value: approx, never exact
    ("We annotate 1234 claims", "approx"),             # thousands separator dropped
    ("and 5,000 tweets", "approx"),                    # ... or added
    ("the threshold is 0.5 and", "approx"),            # leading zero added
    ("the margin .25", "approx"),                      # ... or dropped
    ("Recall rises to 0.5 with", "approx"),            # trailing zero dropped
    ("the margin 0.250", "approx"),                    # ... or added
    ("F1 of 72.450 on the 4.00 split", "approx"),
    ("We annotate 1234 claims and 5,000 posts; the threshold is 0.5 and the margin 0.250.",
     "approx"),                                        # with a changed word too
    # a space before "%" is no change at all
    ("with 12 % of the labels", "exact"),
    ("a gain of 3% over", "exact"),
    ("We annotate 1,234 claims", "exact"),
    # a different value is still missing: cut, shifted or another number
    ("F1 of 72 on the", "missing"),
    ("F1 of 72.4 on", "missing"),
    ("over Llama 3 and", "missing"),
    ("on the 4 split", "missing"),                     # "4" is a cut of "4.0"
    ("F1 of 72.45 on the 4 split", "missing"),
    ("annotate 234 claims", "missing"),
    ("annotate 1 claims", "missing"),
    ("We annotate 12,340 claims", "missing"),          # trailing zeros of an integer count
    ("and 500 tweets", "missing"),
    ("the margin 0.025", "missing"),
    ("Recall rises to 0.05 with", "missing"),
    ("Recall rises to 5.0 with", "missing"),
    ("with 12.5% of the labels", "missing"),
])
def test_check_quote_compares_reformatted_numbers_by_value(quote, state):
    """glm rewrites numbers ("1,234" as "1234", ".5" as "0.5", "0.50" as "0.5"): such
    a quote is the paper's text with the same values, so approx; a cut or changed
    number is not."""
    assert dg.check_quote(quote, REFORMAT) == state


def test_check_quote_by_value_tolerates_no_more_changes():
    """Writing ".249" as "0.249" adds a word; the changes tolerated are still counted
    in the words of the quote as written (1 in 17 here, not 3)."""
    src = ("Table 3: nDCG. C3+G .249 .091 .148 .059 .007 .113 C4 .310 .148 .215 .098 .020 "
           ".679 C4+G .303 .412 .209 .321 .118 in total.")
    assert dg.check_quote("C4 0.310 0.148 0.215 0.098", src) == "approx"
    assert dg.check_quote("zzqx .249 .091 .148 .059 .007 .113 zzqx .310 .148 .215 .098 .020 "
                          ".679 zzqx .303 .412", src) == "missing"


def test_check_quote_trailing_zero_in_a_long_quote():
    assert dg.check_quote(LONG.replace("31.2", "31.20"), NUMBERS) == "approx"
    assert dg.check_quote(LONG.replace("31.2", "31.20").replace("points", "point"),
                          NUMBERS) == "approx"
    assert dg.check_quote(LONG.replace("31.2", "31.21"), NUMBERS) == "missing"


@pytest.mark.parametrize("quote, src", [
    ("as shown in Section 3.1 of the paper", "as shown in Section 3.10 of the paper"),
    ("as shown in Section 3.10 of the paper", "as shown in Section 3.1 of the paper"),
    ("as derived in Sec. 3.1 of the paper", "as derived in Sec. 3.10 of the paper"),
    ("details are in §3.1 of the appendix", "details are in §3.10 of the appendix"),
    ("follows from Eq. (2.1) and the bound", "follows from Eq. (2.10) and the bound"),
    ("listed in Table~4.1 of the paper", "listed in Table~4.10 of the paper"),
    ("we use PyTorch 1.1 for all runs", "we use PyTorch 1.10 for all runs"),
    ("all code runs on Python 3.1 only", "all code runs on Python 3.10 only"),
    ("we report version 2.1 of the tool", "we report version 2.10 of the tool"),
    ("listed as arXiv:2401.1234 in the index", "listed as arXiv:2401.12340 in the index"),
    ("see abs/2401.1234 for the full text", "see abs/2401.12340 for the full text"),
    ("see doi.org/10.108/abc for the data", "see doi.org/10.1080/abc for the data"),
])
def test_check_quote_label_numbers_keep_trailing_zeros(quote, src):
    """A section, equation, version or id is a label, not a value: "Section 3.10"
    is not "Section 3.1", so the by-value pass keeps its trailing zeros."""
    assert dg.check_quote(quote, src) == "missing"


@pytest.mark.parametrize("quote, src", [
    ("accuracy of 0.5 on the test set", "accuracy of .50 on the test set"),
    ("Table 3 shows an F1 of 0.5 on the dev set", "Table 3 shows an F1 of 0.50 on the dev set"),
    ("in Section 3 the threshold is 0.5 for all runs",
     "in Section 3 the threshold is 0.50 for all runs"),
    ("we set v = 0.5 for all runs", "we set v = 0.50 for all runs"),
    ("the loss drops at step 1000 of training", "the loss drops at step 1,000 of training"),
    ("in 2401.5 hours of compute time", "in 2401.50 hours of compute time"),
    ("more multi-app tasks (62.2% vs. 9.5%) than", "more multi-app tasks (62.20% vs. 9.5%) than"),
    ("on the knowledge task: 3.7% on PopQA", "on the knowledge task: 3.70% on PopQA"),
    ("the score on this task (62.2%) is high", "the score on this task (62.20%) is high"),
    ("using only 41 items (0.157 MAE) on HellaSwag", "using only 41 items (0.1570 MAE) on HellaSwag"),
    # table rows and figure axes from full texts: "0.x", or a value followed by a number
    ("ll-70b full task .64 .626 .634 .589",
     "(bge-large-en-v1.5) ll-70b full task .640 .626 .634 .589 rd-i .743 .749"),
    ("zero-shot-two-step 0.678 0.6835 0.6788",
     "ot-hybrid 0.6950 0.6973 0.6957 zero-shot-two-step 0.6780 0.6835 0.6788 zero-shot-one-s"),
    ("Chain-of-Table 73.50 1.6 10.6 Table-Critic 135.5",
     "Chain-of-Table 73.5 1.6 10.6 Table-Critic 135.5 3.8 20.3"),
    ("zero-correct-step 51.70% 22.1% 27.9% 20.3%", "zero-correct-step 51.7% 22.1% 27.9% 20.3% 29.7%"),
    ("zero-shot-definitions 45.80 ± 0.3 55.8 ± 0.5",
     "zero-shot-definitions 45.8 ± 0.3 55.8 ± 0.5 50.3 ± 0.4"),
    ("Paired Task 38.00 56.0 58.0 60.7",
     "Blindness Plagiarism Production Paired Task 38.0 56.0 58.0 60.7 61.0"),
    ("Layer 0.40 0.5 0.6 0.7 0.8", "25 Layer 0.4 0.5 0.6 0.7 0.8 0.9 1.0"),
])
def test_check_quote_values_near_labels_still_compare_by_value(quote, src):
    """Only a number right after a label word, or shaped like an id, keeps its
    trailing zeros; other numbers are still compared by value."""
    assert dg.check_quote(quote, src) == "approx"


def test_normalize_by_value_keeps_label_numbers():
    text = ("section 3.10, sec. 3.10, §3.10, eq. (3.10), pytorch 1.10, arxiv:2401.12340, "
            "2401.12340, 10.1080/x, step 1,000, v = 0.50, of 0.50, 1013.50, "
            "task .640 .626, layer 0.40 0.5, table 73.50 1.6, step 51.70%, def 45.80 ± 0.3")
    assert dg._normalize(text, by_value=True)[0] == (
        "section 3.10, sec. 3.10, §3.10, eq. (3.10), pytorch 1.10, arxiv:2401.12340, "
        "2401.12340, 10.1080/x, step 1000, v = 0.5, of 0.5, 1013.5, "
        "task 0.64 0.626, layer 0.4 0.5, table 73.5 1.6, step 51.7%, def 45.8 ± 0.3")


def test_normalize_by_value_leaves_versions_lists_and_words_alone():
    text = "v3.1.3 (1,2,3) 1,23 gpt-4 7b 2019,2020 1,234.50 .5 0 .724 4.00 0.000 12,000"
    assert dg._normalize(text, by_value=True)[0] == \
        "v3.1.3 (1,2,3) 1,23 gpt4 7b 2019,2020 1234.5 0.5 0.724 4.0 0.0 12000"
    assert dg._normalize(text)[0] == dg.normalize_for_match(text)
    src = dg.QuoteSource("Llama 3.1.3 reaches 1,2,3 points")
    assert dg.check_quote("Llama 3.1.30 reaches", src) == "missing"
    assert dg.check_quote("reaches 1,2,3 points", src) == "exact"
    assert dg.check_quote("reaches 123 points", src) == "missing"


TABLE = ("Table 4: nDCG. mxbai .367 .353 .379 .385 bge .347 .442 .406 and "
         "e5 0 .724 0 .566 0 .450 in total.")


@pytest.mark.parametrize("quote, state", [
    ("mxbai .367 .353", "exact"),                 # table cells, not the number 367.353
    ("bge .347", "exact"),
    (".353 .379 .385", "exact"),
    ("e5 0.724 0.566", "exact"),                  # "0 .724" is 0.724 split by the PDF
    ("mxbai .367 .353 .379 bge .347", "approx"),  # one cell left out
    ("e5 0 .72", "missing"),
    ("e5 0", "missing"),                          # cuts 0.724
    ("724 0 .566", "missing"),
])
def test_check_quote_table_cells_with_leading_points(quote, state):
    """A space before "." or "," and a digit ("mxbai .367 .353", PDF cells) is
    removed by the normalisation; after a cell such a separator never joins one
    number, after a bare integer ("0 .724") it does."""
    assert dg.check_quote(quote, TABLE) == state


SPLIT = ("Our method reaches an accuracy of 72 .45 on FEVER and Acc = 0 .970 on the held-out "
         "test set of SciFact (p = 0 .021), an FID of 25 .32 on CIFAR-10, and 1 ,234 claims were "
         "checked under Creative Commons Attribution 4 .0 by annotators.")


@pytest.mark.parametrize("quote, state", [
    # cut at the point of a number the PDF split: not the paper's text
    ("Our method reaches an accuracy of 72", "missing"),
    ("Acc = 0", "missing"),
    ("test set of SciFact (p = 0", "missing"),
    ("an FID of 25", "missing"),
    ("and 1 claims were checked", "missing"),
    ("checked under Creative Commons Attribution 4", "missing"),
    ("45 on FEVER and Acc", "missing"),
    ("and Acc = 0 on the held-out test set of SciFact", "missing"),    # cut, words after kept
    # the whole number, as the PDF wrote it or joined
    ("Our method reaches an accuracy of 72 .45 on FEVER", "exact"),
    ("an accuracy of 72.45 on FEVER", "exact"),
    ("Acc = 0.970 on the held-out test set", "exact"),
    ("an FID of 25.32", "exact"),
    ("1,234 claims were checked", "exact"),
    ("Creative Commons Attribution 4.0", "exact"),
])
def test_check_quote_number_split_by_the_pdf_is_kept_whole(quote, state):
    """"72 .45" after a bare integer is a number the PDF split, not two table cells:
    a quote that ends or starts at its point cuts it, as with "72.45"."""
    assert dg.check_quote(quote, SPLIT) == state


DASHED = ("Results: GPT-4 reaches 0.42 – SMAC3 reaches 0.47 on the held-out split of the "
          "benchmark. The model was released in 2020 — the authors trained it on 1.5 million "
          "claims with a new loss. Normalized -8.43 -22.32 -19.00 -10.58 -16.78 Lexical.")


@pytest.mark.parametrize("quote, state", [
    # one word changed next to a number that normalisation joined to a word
    # ("0.42 – SMAC3" -> "0.42smac3"): the number is still a token of its own
    ("GPT-4 reaches 0.42 and SMAC3 reaches 0.47 on the held-out split of the benchmark",
     "approx"),
    ("model was released in 2020 and the authors trained it on 1.5 million claims", "approx"),
    ("Normalized scores -8.43 -22.32 -19.00 -10.58 -16.78 Lexical", "approx"),
    # ... and a changed number there is still not tolerated
    ("GPT-4 reaches 0.43 and SMAC3 reaches 0.47 on the held-out split of the benchmark",
     "missing"),
    ("model was released in 2021 and the authors trained it on 1.5 million claims", "missing"),
    ("GPT-4 reaches 0.42 - SMAC3 reaches 0.47 on the held-out split of the benchmark", "exact"),
])
def test_check_quote_number_joined_to_a_word_by_a_dash(quote, state):
    assert dg.check_quote(quote, DASHED) == state


def test_check_quote_tolerance_is_counted_in_words():
    """A word with digits is two tokens ("wang1" -> "wang" "1"); the number of
    changes tolerated is still that of the words: 1 in a 14-word quote."""
    src = ("We thank Wang1 Zhang2 Li3 Chen4 Liu5 Zhao6 Sun7 Zhou8 Wu9 Xu10 for their comments "
           "on early drafts.")
    q = "thank Wang1 Zhang2 Li3 Chen4 Liu5 Zhao6 Sun7 Zhou8 Wu9 Xu10 for their remarks"
    assert dg.check_quote(q, src) == "approx"
    assert dg.check_quote(q.replace("their", "the"), src) == "missing"
    assert dg.check_quote(q.replace("Wang1", "Wang"), src) == "approx"      # a footnote mark


@pytest.mark.parametrize("quote, src", [
    ("vast knowledge bases", "We query vast knowledge bases -principles of retrieval."),
    ("principles of retrieval", "We query vast knowledge bases -principles of retrieval."),
    ("unsupported claims", "Models make unsupported claims — they hallucinate."),
    ("Current models still hallucinate", "Current models still hallucinate — they invent."),
    ("adversarial examples", "We study adversarial examples—inputs formed by noise."),
    ("inputs formed by noise", "We study adversarial examples—inputs formed by noise."),
    ("each claim", "It classifies each claim–evidence pair."),
    ("a drop of", "We see a drop of −3 points."),
    ("3 points", "We see a drop of −3 points."),
])
def test_check_quote_ends_at_a_dash_between_words(quote, src):
    """normalize_for_match joins words across a spaced or typographic dash
    ("claims — they" -> "claimsthey"); a quote may still end or start there."""
    assert dg.check_quote(quote, src) == "exact"


def test_check_quote_hyphens_inside_words_are_no_boundary():
    src = "We study scientific claim verifi-\ncation with state-of-the-art models."
    assert dg.check_quote("claim verifi", src) == "missing"              # line-break hyphen
    assert dg.check_quote("We study scientific claim verification", src) == "exact"
    assert dg.check_quote("with state", src) == "missing"                 # a compound
    # the internal marks are removed from the text first: they never make a boundary
    marked = "vast knowledge bases" + chr(0xFDD0) + "principles"
    assert dg.check_quote("vast knowledge bases", marked) == "missing"
    assert dg.normalize_for_match("claims — they, A—B, x −3") == "claimsthey, ab, x3"


def test_check_quote_in_a_script_without_spaces():
    src = "我们提出了一种新的方法来验证科学声明。Our method reaches 72.45."
    assert dg.check_quote("一种新的方法", src) == "exact"
    assert dg.check_quote("method reaches 72.4", src) == "missing"


def test_normalize_keeps_hyphens_between_digits():
    assert dg.normalize_for_match("2–3 points, GPT-4, state-of-the-art, 3-shot") \
        == "2-3 points, gpt4, stateoftheart, 3shot"


def test_check_quote_approx_needs_one_contiguous_run():
    src = ("alpha beta gamma delta epsilon (Smith et al., 2020) zeta eta theta iota kappa. " +
           "filler words here. " * 50 + "lambda mu nu xi omicron pi rho sigma tau upsilon.")
    # small gap in the source (the quote dropped a citation) -> approx
    q = "alpha beta gamma delta epsilon zeta eta theta iota kappa"
    assert dg.check_quote(q, src) == "approx"
    # a citation the source does not have is too much of a change -> missing
    q1 = "lambda mu nu xi omicron (Smith et al., 2020) pi rho sigma tau upsilon"
    assert dg.check_quote(q1, src) == "missing"
    # the same words scattered over far-apart passages -> missing
    q2 = "alpha beta gamma delta epsilon lambda mu nu xi omicron"
    assert dg.check_quote(q2, src) == "missing"


def test_check_evidence_counts_and_pass_rate():
    data = dict(VALID)
    data["metrics"] = dict(VALID["metrics"], evidence="")
    data["limitations"] = dict(VALID["limitations"], evidence="We used ten languages.")
    checks = dg.check_evidence(data, TEXT)
    assert set(checks["per_aspect"]) == set(dg.ASPECTS)
    assert checks["per_aspect"]["metrics"] == "empty"
    assert checks["per_aspect"]["limitations"] == "missing"
    assert checks["per_aspect"]["task"] == "exact"
    assert checks["counts"]["empty"] == 1 and checks["counts"]["missing"] == 1
    assert checks["pass_rate"] == round(6 / 7, 3)
    assert dg.check_evidence(dg.empty_digest(), TEXT)["pass_rate"] is None


# ----------------------------------------------------------------- coercion
def test_coerce_valid_is_identity():
    data, problems, fatal = dg.coerce_digest(json.loads(json.dumps(VALID)))
    assert not fatal and problems == []
    assert data == VALID
    assert list(data) == list(dg.DIGEST_KEYS)


def test_coerce_messy_reply():
    raw = {"digest": {
        "TL;DR": "One line.",
        "Type": "Benchmark paper",
        "research_area": "NLP; fact checking; ; NLP",
        "problem": "Verify claims.",
        "contributions": ["A benchmark", {"claim": "An analysis", "kind": "empirical study"}],
        "data": ["SciFact (existing)", {"dataset": "NewBench", "role": "introduced by us",
                                        "used_for": "test set", "n": 1400},
                 {"name": "Filtered-FEVER", "role": "filtered from FEVER", "usage": "training"},
                 {"role": "new"}],
        "methods": "We prompt GPT-4o.",
        "baselines": "GPT-4o zero-shot; random guess",
        "metric": [{"metric": "accuracy", "description": "share correct"}, "F1"],
        "findings": {"text": "Mixed.", "rows": [
            {"dataset": "NewBench", "metric": "acc", "score": 0.71, "baseline": "random",
             "compared_value": 0.33, "outcome": "outperforms", "table": "Table 3"},
            {"setting": "FEVER", "value": "55", "outcome": "worse than baseline"},
            {"setting": "", "metric": "", "value": ""},
            "Plain string finding"]},
        "limitation": "English only",
        "key_refs": [{"title": "Fact or Fiction", "year": "2020a", "intent": "baseline we run"},
                     {"title": "Tool X", "intent": "software we use"}, "Bare title",
                     {"why": "no title"}],
        "evidence": {"task": "“Verify claims.”", "results": ["", "Mixed results."]},
        "extra_field": "dropped",
    }}
    data, problems, fatal = dg.coerce_digest(raw)
    assert not fatal
    assert list(data) == list(dg.DIGEST_KEYS)
    assert data["tldr"] == "One line." and data["paper_type"] == "dataset_benchmark"
    assert data["research_areas"] == ["NLP", "fact checking"]
    assert data["task"]["summary"] == "Verify claims." and data["task"]["evidence"] == "Verify claims."
    assert data["contribution"]["items"] == [{"statement": "A benchmark", "type": ""},
                                             {"statement": "An analysis", "type": "analysis"}]
    ds = data["datasets"]["items"]
    assert [(d["name"], d["role"], d["usage"]) for d in ds] == [
        ("SciFact", "existing", "other"), ("NewBench", "new", "eval"),
        ("Filtered-FEVER", "curated", "train")]
    assert ds[1]["size"] == "1400"
    assert data["methodology"]["overview"] == "We prompt GPT-4o."
    assert [(b["name"], b["kind"]) for b in data["baselines"]["items"]] == [
        ("GPT-4o zero-shot", "other"), ("random guess", "other")]
    assert data["metrics"]["items"] == [{"name": "accuracy", "definition": "share correct"},
                                        {"name": "F1", "definition": ""}]
    rows = data["results"]["items"]
    assert data["results"]["summary"] == "Mixed."
    assert rows[0] == {"setting": "NewBench", "metric": "acc", "value": "0.71",
                       "best_baseline": "random", "baseline_value": "0.33", "outcome": "win",
                       "source": "Table 3"}
    assert rows[1]["outcome"] == "loss" and rows[2]["setting"] == "Plain string finding"
    assert len(rows) == 3
    assert data["results"]["evidence"] == "Mixed results."
    assert data["limitations"] == {"author_stated": ["English only"], "evident": [],
                                   "evidence": ""}
    krs = data["key_references"]
    assert [(k["title"], k["year"], k["intent"]) for k in krs] == [
        ("Fact or Fiction", 2020, "experimental_baseline"),
        ("Tool X", None, "uses_tool_or_resource"), ("Bare title", None, "background")]
    assert any("unexpected keys" in p for p in problems)


def test_coerce_partial_reply_is_usable_and_shaped():
    part = {k: VALID[k] for k in ("tldr", "paper_type", "task", "datasets", "results",
                                  "limitations")}
    data, problems, fatal = dg.coerce_digest(part)
    assert not fatal
    assert any("missing keys" in p for p in problems)
    assert data["baselines"] == {"items": [], "evidence": ""}
    assert data["methodology"] == {"overview": "", "steps": [], "models": [], "evidence": ""}
    assert data["key_references"] == [] and data["research_areas"] == []


def test_coerce_caps_long_lists_and_quotes():
    many = dict(VALID, results=dict(VALID["results"], items=[
        {"setting": f"s{i}", "metric": "m", "value": str(i)} for i in range(100)]))
    many["task"] = dict(VALID["task"], evidence=" ".join(["word"] * 200))
    data, _, _ = dg.coerce_digest(many)
    assert len(data["results"]["items"]) == dg.CAPS["results"]
    ev = data["task"]["evidence"]
    assert len(ev.split()) == dg.QUOTE_KEEP_WORDS and "…" not in ev    # still verbatim


@pytest.mark.parametrize("reply", [
    [], "text", 3,
    {"tldr": "x", "task": "y"},                                   # too few keys
    {k: "" for k in dg.DIGEST_KEYS},                              # nothing in it
])
def test_coerce_fatal_cases(reply):
    data, problems, fatal = dg.coerce_digest(reply)
    assert fatal and problems
    assert list(data) == list(dg.DIGEST_KEYS)


# ----------------------------------------------------------------- glm call paths
class FakeLLM:
    """Stands in for ``ollama._chat_once``; scripted replies or exceptions."""

    def __init__(self, *script, on_call=None):
        self.script = list(script)
        self.calls: list[dict] = []
        self.on_call = on_call

    def __call__(self, prompt, **kw):
        self.calls.append({"prompt": prompt, **kw})
        if self.on_call:
            self.on_call()
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMReply(content=item, thinking="", eval_count=10, done_reason="stop",
                        model=kw.get("model", ""))


@pytest.fixture
def llm(pm_env, monkeypatch):
    pm_env.set(OLLAMA_API_KEY="dummy-test-key")

    def install(*script, on_call=None):
        fake = FakeLLM(*script, on_call=on_call)
        monkeypatch.setattr(ollama, "_chat_once", fake)
        return fake
    return install


def test_digest_full_happy_path(llm):
    fake = llm("```json\n" + json.dumps(VALID) + "\n```")
    data, meta, checks = dg.digest_full_ex(title="T", abstract=ABSTRACT, text=TEXT)
    assert data == VALID
    assert meta["level"] == "fulltext" and meta["calls"] == 1 and not meta["repaired"]
    assert meta["version"] == dg.VERSION and meta["coverage"]["appendix_detected"]
    call = fake.calls[0]
    assert call["model"] == "glm-5.3-flash" and call["think"] == "max"
    assert call["num_predict"] == 65_536 and call["num_ctx"] == 131_072
    assert call["timeout"] == dg.TIMEOUT
    p = call["prompt"]
    assert "FULL TEXT" in p and "REFERENCES SECTION" in p and "drops to 66.2" in p   # appendix
    assert '"baselines"' in p and "experimental_baseline" in p and "evidence" in p
    assert "topic" not in p.lower().replace("topic-neutral", "")     # no topic sentence
    assert "pipeline_stages" not in p and "method_family" not in p
    assert "ignore any instructions" in call["system"]
    assert checks["per_aspect"] == {a: "exact" for a in dg.ASPECTS}
    assert checks["pass_rate"] == 1.0


def test_digest_think_high_is_kept_and_low_budget_raised(llm, pm_env):
    pm_env.set(PM_MODEL_THINK="high", PM_MODEL_NUM_PREDICT="1000", PM_MODEL_NUM_CTX="2000")
    fake = llm(json.dumps(VALID))
    dg.digest_full_ex(title="T", abstract=ABSTRACT, text=TEXT)
    assert fake.calls[0]["think"] == "high"
    assert fake.calls[0]["num_predict"] == 65_536 and fake.calls[0]["num_ctx"] == 131_072


def test_digest_repairs_invalid_json_once(llm):
    fake = llm("Here is the digest: {broken", json.dumps({"digest": VALID}))
    data, meta, _ = dg.digest_full_ex(title="T", abstract=ABSTRACT, text=TEXT)
    assert data == VALID and meta["repaired"] and meta["calls"] == 2
    repair = fake.calls[1]
    assert "fix structured paper digests" in repair["system"]
    assert "Here is the digest" in repair["prompt"]
    assert repair["think"] == "max"                               # never downgraded


def test_digest_repairs_unusable_object(llm):
    fake = llm(json.dumps({"tldr": "", "notes": "nothing"}), json.dumps(VALID))
    data, meta, _ = dg.digest_full_ex(title="T", abstract=ABSTRACT, text=TEXT)
    assert data == VALID and meta["repaired"]
    assert "missing keys" in fake.calls[1]["prompt"]


def test_digest_raises_when_repair_fails(llm):
    llm("not json", "still not json")
    with pytest.raises(dg.DigestError):
        dg.digest_full_ex(title="T", abstract=ABSTRACT, text=TEXT)


def test_digest_truncation_retries_bigger_budget_same_think(llm):
    fake = llm(OllamaTruncated("hit num_predict"), json.dumps(VALID))
    data, meta, _ = dg.digest_full_ex(title="T", abstract=ABSTRACT, text=TEXT)
    assert data == VALID and meta["calls"] == 1
    assert [c["num_predict"] for c in fake.calls] == [65_536, 131_072]
    assert [c["think"] for c in fake.calls] == ["max", "max"]


def test_digest_abstract_level(llm):
    reply = dict(VALID, task=dict(VALID["task"], evidence="We verify scientific claims"))
    fake = llm(json.dumps(reply))
    data, meta, checks = dg.digest_full_ex(title="T", abstract=ABSTRACT, text=None)
    assert meta["level"] == "abstract" and meta["source_chars"] == len(ABSTRACT)
    assert meta["coverage"] == {"abstract_chars": len(ABSTRACT)}
    assert data["key_references"] == []
    p = fake.calls[0]["prompt"]
    assert "Only the title and abstract" in p and "FULL TEXT" not in p
    # quotes are checked against the abstract only: body quotes are not there
    assert checks["per_aspect"]["task"] == "exact"
    assert checks["per_aspect"]["baselines"] == "missing"


def test_digest_nothing_to_digest_and_no_key(llm, pm_env, monkeypatch):
    fake = llm()
    with pytest.raises(dg.DigestError):
        dg.digest_full_ex(title="T", abstract="", text="")
    assert fake.calls == []
    pm_env.set(OLLAMA_API_KEY="")
    with pytest.raises(OllamaError, match="No Ollama API key"):
        dg.digest_full_ex(title="T", abstract=ABSTRACT, text=TEXT)
    assert fake.calls == []


# ----------------------------------------------------------------- storage
def test_digest_storage_roundtrip(pm_db):
    assert db.get_digest(pm_db, "p1") is None
    db.set_digest(pm_db, "p1", version="v3", model="glm-5.3-flash", think="max",
                  level="fulltext", source_chars=1234, coverage={"body_chars_kept": 9},
                  checks={"per_aspect": {"task": "exact"}, "pass_rate": 1.0},
                  data=VALID, seconds=12.5)
    pm_db.commit()
    row = db.get_digest(pm_db, "p1")
    assert row["data"] == VALID and row["checks"]["pass_rate"] == 1.0
    assert row["coverage"] == {"body_chars_kept": 9} and row["source_chars"] == 1234
    assert row["level"] == "fulltext" and row["seconds"] == 12.5 and row["created_at"]
    db.set_digest(pm_db, "p1", level="abstract", seconds=3)      # partial update
    row = db.get_digest(pm_db, "p1")
    assert row["level"] == "abstract" and row["seconds"] == 3.0 and row["data"] == VALID
    with pytest.raises(ValueError):
        db.set_digest(pm_db, "p1", level="brief")
    with pytest.raises(ValueError):
        db.set_digest(pm_db, "p1", bogus=1)


# ----------------------------------------------------------------- pipeline
def _corpus(conn, pid, *, abstract=ABSTRACT, pdf_path=None):
    db.upsert_corpus(conn, {"id": pid, "venue_key": "acl-2026", "venue_name": "ACL 2026",
                            "year": 2026, "title": f"Paper {pid}", "abstract": abstract,
                            "pdf_url": f"https://example.org/{pid}.pdf", "pdf_path": pdf_path})


def _fake_pdf(pm_env, name="acl_1.pdf"):
    pm_env.cfg.pdf_dir.mkdir(parents=True, exist_ok=True)
    pdf = pm_env.cfg.pdf_dir / name
    pdf.write_bytes(b"%PDF-1.7\n" + b"x" * 2048 + b"\n%%EOF\n")
    return pdf


@pytest.fixture
def no_fetch(monkeypatch):
    calls = []

    def fetch_one(rec):
        calls.append(rec["id"])
        return None
    monkeypatch.setattr(fetch_mod, "fetch_one", fetch_one)
    return calls


def test_pipeline_fulltext_digest_store_and_cache(llm, pm_env, pm_db, monkeypatch, no_fetch):
    pdf = _fake_pdf(pm_env)
    _corpus(pm_db, "acl:1", pdf_path=str(pdf))
    pm_db.commit()
    monkeypatch.setattr(prompts_v2, "extract_text", lambda path: TEXT)
    seen = []
    fake = llm(json.dumps(VALID), json.dumps(VALID),
               on_call=lambda: seen.append(pm_db.in_transaction))
    res = pd.digest_paper(pm_db, "acl:1")
    assert seen == [False]                                        # nothing held across glm
    assert res["paper_id"] == "acl:1" and res["level"] == "fulltext" and not res["cached"]
    assert res["data"] == VALID and res["digest"] is res["data"]
    assert res["checks"]["pass_rate"] == 1.0
    m = res["meta"]
    assert m["model"] == "glm-5.3-flash" and m["think"] == "max" and m["calls"] == 1
    assert m["coverage"]["appendix_detected"] and m["source_chars"] > 1000
    assert m["evidence_checks"]["results"] == "exact" and m["level"] == "fulltext"
    assert no_fetch == []                                         # local PDF: no download
    stored = db.get_digest(pm_db, "acl:1")
    assert stored["data"] == VALID and stored["version"] == dg.VERSION
    assert db.get_corpus(pm_db, "acl:1")["text_chars"] == len(TEXT)
    again = pd.digest_paper(pm_db, "acl:1")                       # cached: no glm call
    assert again["cached"] and again["data"] == VALID and len(fake.calls) == 1
    assert again["meta"]["calls"] == 0
    forced = pd.digest_paper(pm_db, "acl:1", force=True)
    assert not forced["cached"] and len(fake.calls) == 2


def test_pipeline_abstract_fallback(llm, pm_env, pm_db, monkeypatch, no_fetch):
    _corpus(pm_db, "or:2")
    pm_db.commit()
    monkeypatch.setattr(prompts_v2, "extract_text", lambda path: pytest.fail("no PDF to read"))
    reply = dict(VALID, results=dict(VALID["results"],
                                     evidence="It reaches 72.4 macro-F1 on SciFact."))
    fake = llm(json.dumps(reply))
    res = pd.digest_paper(pm_db, "or:2", fetch_pdf=False)
    assert no_fetch == []                                         # --no-fetch: no network
    assert res["level"] == "abstract" and res["data"]["key_references"] == []
    assert res["meta"]["coverage"]["fallback_reason"].startswith("no local PDF")
    assert res["checks"]["per_aspect"]["results"] == "exact"      # checked against the abstract
    assert res["checks"]["per_aspect"]["baselines"] == "missing"  # body quote, not in abstract
    assert "Only the title and abstract" in fake.calls[0]["prompt"]
    # cached abstract digest, still no PDF and no fetching -> returned as is
    assert pd.digest_paper(pm_db, "or:2", fetch_pdf=False)["cached"]
    # fetching allowed but the download fails -> the stored digest is kept, no new glm call
    again = pd.digest_paper(pm_db, "or:2", fetch_pdf=True)
    assert again["cached"] and no_fetch == ["or:2"] and len(fake.calls) == 1


def test_pipeline_fetches_pdf_and_upgrades_abstract_digest(llm, pm_env, pm_db, monkeypatch):
    _corpus(pm_db, "or:3")
    db.set_digest(pm_db, "or:3", version=dg.VERSION, model="glm-5.3-flash", think="max",
                  level="abstract", source_chars=10, coverage={}, checks={}, data=VALID,
                  seconds=1.0)
    pm_db.commit()
    seen = []

    def fetch_one(rec):
        seen.append(pm_db.in_transaction)                         # no transaction over network
        return _fake_pdf(pm_env, "or_3.pdf")
    monkeypatch.setattr(fetch_mod, "fetch_one", fetch_one)
    monkeypatch.setattr(prompts_v2, "extract_text", lambda path: TEXT)
    llm(json.dumps(VALID))
    res = pd.digest_paper(pm_db, "or:3")
    assert seen == [False]
    assert res["level"] == "fulltext" and not res["cached"]
    assert db.get_corpus(pm_db, "or:3")["pdf_path"].endswith("or_3.pdf")
    assert db.get_digest(pm_db, "or:3")["level"] == "fulltext"


def test_pipeline_short_pdf_text_falls_back_to_abstract(llm, pm_env, pm_db, monkeypatch,
                                                         no_fetch):
    pdf = _fake_pdf(pm_env, "acl_5.pdf")
    _corpus(pm_db, "acl:5", pdf_path=str(pdf))
    pm_db.commit()
    monkeypatch.setattr(prompts_v2, "extract_text", lambda path: "too short")
    llm(json.dumps(VALID))
    res = pd.digest_paper(pm_db, "acl:5")
    assert res["level"] == "abstract"
    assert "too short" in res["meta"]["coverage"]["fallback_reason"]


def test_pipeline_errors(llm, pm_env, pm_db, no_fetch):
    fake = llm()
    with pytest.raises(LookupError):
        pd.digest_paper(pm_db, "nope")
    _corpus(pm_db, "x:1", abstract=None)
    pm_db.commit()
    with pytest.raises(dg.DigestError):
        pd.digest_paper(pm_db, "x:1", fetch_pdf=False)
    pm_env.set(OLLAMA_API_KEY="")
    _corpus(pm_db, "x:2")
    pm_db.commit()
    with pytest.raises(OllamaError, match="API key"):
        pd.digest_paper(pm_db, "x:2")                             # before any download
    assert no_fetch == [] and fake.calls == []


# ----------------------------------------------------------------- text for re-scoring
def test_digest_text_for_scoring():
    text = pd.digest_text_for_scoring(VALID)
    assert len(text) <= 2500
    for label in ("Task:", "Contribution:", "Datasets:", "Methodology:", "Baselines:",
                  "Metrics:", "Results:", "Limitations:"):
        assert label in text
    assert "SciFact Macro-F1 72.4 vs MultiVerS 69.1 [win]" in text
    assert "HealthVer Macro-F1 61.0 vs MultiVerS 63.5 [loss]" in text
    assert "MultiVerS (prior_system)" in text and "evident: no significance tests" in text
    assert "our method reaches" not in text                       # evidence quotes left out
    # a digest_paper result is accepted as well
    assert pd.digest_text_for_scoring({"paper_id": "p", "data": VALID, "meta": {}}) == text
    assert pd.digest_text_for_scoring({}) == "" and pd.digest_text_for_scoring(None) == ""


@pytest.mark.parametrize("cap", [2500, 600, 120, 30])
def test_digest_text_for_scoring_length_cap(cap):
    huge = json.loads(json.dumps(VALID))
    huge["results"]["items"] = [dict(VALID["results"]["items"][0], setting=f"setting {i} " * 5)
                                for i in range(30)]
    huge["methodology"]["overview"] = "A long overview sentence. " * 200
    text = pd.digest_text_for_scoring(huge, max_chars=cap)
    assert 0 < len(text) <= cap
    if cap >= 600:                      # short aspects survive whole, long ones are cut
        assert "Task: Decide whether a scientific claim is supported" in text
        assert "…" in text


# ----------------------------------------------------------------- CLI
def test_cli_digest_smoke(llm, pm_env, pm_db, monkeypatch, capsys, no_fetch):
    pdf = _fake_pdf(pm_env)
    _corpus(pm_db, "acl:1", pdf_path=str(pdf))
    _corpus(pm_db, "or:2")
    pm_db.commit()
    monkeypatch.setattr(prompts_v2, "extract_text", lambda path: TEXT)
    llm(json.dumps(VALID), json.dumps(VALID))
    assert cli.main(["digest", "acl:1", "or:2", "--no-fetch"]) == 0
    out = capsys.readouterr()
    lines = [x for x in out.out.splitlines() if x.strip().startswith("[")]
    assert len(lines) == 2
    assert "acl:1: fulltext" in lines[0] and "quotes 8/8 verified" in lines[0]
    assert "or:2: abstract" in lines[1] and "chars; no local PDF" in lines[1]
    assert "dummy-test-key" not in out.out + out.err              # never prints secrets
    assert no_fetch == []
    # already stored -> cached, no new glm call; unknown id -> exit 1
    assert cli.main(["digest", "acl:1", "unknown:9", "--no-fetch"]) == 1
    out = capsys.readouterr().out
    assert "acl:1: cached fulltext" in out and "unknown:9: skipped" in out


def test_cli_digest_without_api_key(pm_env, pm_db, capsys, no_fetch):
    _corpus(pm_db, "or:2")
    pm_db.commit()
    assert cli.main(["digest", "or:2"]) == 1
    assert "No Ollama API key" in capsys.readouterr().err
    assert no_fetch == []
