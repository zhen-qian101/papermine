"""llm/ollama.py: robust JSON extraction, repair call, truncation, retries,
host safety and config think parsing. No network: transport is monkeypatched."""

from __future__ import annotations

import http.client
import io
import json
import urllib.error

import pytest

from papermine import config
from papermine.llm import ollama, prompts
from papermine.llm.ollama import OllamaError, OllamaJSONError, OllamaTruncated, _extract_json


# --------------------------------------------------------------------------- _extract_json
@pytest.mark.parametrize("text,expected,want", [
    ('{"a": 1}', None, {"a": 1}),
    ('[1, 2]', None, [1, 2]),
    ('```json\n{"a": 1}\n```', dict, {"a": 1}),
    ('Here you go:\n```\n[{"id": "W1"}]\n```\nThanks!', list, [{"id": "W1"}]),
    ('Sure! {"a": 1} Hope this helps.', dict, {"a": 1}),
    # one-element array must stay a list (old code returned the inner dict)
    ('[{"id":"W1","theme":"A","reason":"r"}]', None, [{"id": "W1", "theme": "A", "reason": "r"}]),
    ('[{"id":"W1","theme":"A","reason":"r"}]', list, [{"id": "W1", "theme": "A", "reason": "r"}]),
    ('[{"id":"W1"}] (see [1])', list, [{"id": "W1"}]),
    # prose braces before / after the JSON
    ('Sure {note}: {"a": 1}', dict, {"a": 1}),
    ('{"a": 1}\nNote: {braces}', dict, {"a": 1}),
    # unbalanced bracket in prose before the JSON
    ('(see [1) here: {"a": 1}. Bye', dict, {"a": 1}),
    # common wrapper shapes are unwrapped to the expected type
    ('{"items": [{"id": "W1"}]}', list, [{"id": "W1"}]),
    ('[{"contribution": "c"}]', dict, {"contribution": "c"}),
    # thinking leaked into content
    ('<think>maybe {x}</think>{"ok": true}', dict, {"ok": True}),
    ('"just a string"', None, "just a string"),
])
def test_extract_json_ok(text, expected, want):
    assert _extract_json(text, expected) == want


@pytest.mark.parametrize("text,expected", [
    ('[{"id": "W1", "theme": "A"}, {"id": "W2", "the', list),   # truncated array
    ('{"contribution": "abc", "dataset": "de', dict),           # truncated object
    # truncated outer object must NOT yield its complete inner object
    ('{"a": {"b": 1}, "c": "trunc', dict),
    ('no json here at all', None),
    ('{"a": 1}', list),                                          # wrong type
    ('', dict),
])
def test_extract_json_fails_cleanly(text, expected):
    with pytest.raises(OllamaJSONError) as ei:
        _extract_json(text, expected)
    assert isinstance(ei.value, OllamaError)


def test_extract_json_expected_aliases():
    assert _extract_json('[1]', "array") == [1]
    assert _extract_json('{"a": 1}', "object") == {"a": 1}
    with pytest.raises(ValueError):
        _extract_json('{}', int)


# --------------------------------------------------------------------------- chat_json / chat
class FakeTransport:
    """Records payloads; returns queued Ollama /api/chat responses."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.payloads = []

    def __call__(self, path, payload, *, timeout, retries=3):
        self.payloads.append(payload)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _resp(content, done_reason="stop", thinking=""):
    return {"message": {"content": content, "thinking": thinking}, "done_reason": done_reason,
            "eval_count": 7}


@pytest.fixture
def keyed(pm_env):
    pm_env.set(OLLAMA_API_KEY="dummy-test-key")
    return pm_env


def test_chat_requires_key():
    assert config.CFG.ollama.api_key == ""
    with pytest.raises(OllamaError, match="No Ollama API key"):
        ollama.chat("hi")


def test_chat_json_repairs_once(keyed, monkeypatch):
    fake = FakeTransport(_resp("{'a': 1,}"), _resp('{"a": 1}'))
    monkeypatch.setattr(ollama, "_post", fake)
    assert ollama.chat_json("q", expected=dict, model="glm-5.3-flash") == {"a": 1}
    assert len(fake.payloads) == 2
    assert fake.payloads[1]["model"] == "glm-5.3-flash"          # same model
    assert "JSON object" in fake.payloads[1]["messages"][-1]["content"]


def test_chat_json_repair_disabled_or_failing(keyed, monkeypatch):
    monkeypatch.setattr(ollama, "_post", FakeTransport(_resp("nope")))
    with pytest.raises(OllamaJSONError):
        ollama.chat_json("q", expected=list, repair=False)
    monkeypatch.setattr(ollama, "_post", FakeTransport(_resp("nope"), _resp("still nope")))
    with pytest.raises(OllamaJSONError):
        ollama.chat_json("q", expected=list)


def test_chat_sends_explicit_think_and_model(keyed, monkeypatch):
    fake = FakeTransport(_resp("ok"), _resp("ok"))
    monkeypatch.setattr(ollama, "_post", fake)
    ollama.chat("q", think=False)
    ollama.chat("q", model="glm-5.3-flash", num_predict=123, num_ctx=456)
    assert fake.payloads[0]["think"] is False
    assert fake.payloads[0]["model"] == config.CFG.ollama.model
    assert fake.payloads[1]["think"] == "max"        # glm pipeline model default
    assert fake.payloads[1]["model"] == "glm-5.3-flash"
    assert fake.payloads[1]["options"] == {"num_ctx": 456, "num_predict": 123}


def test_glm_models_default_to_max_think_and_big_budget(keyed, monkeypatch):
    fake = FakeTransport(_resp("ok"), _resp("ok"))
    monkeypatch.setattr(ollama, "_post", fake)
    ollama.chat("q", model=config.CFG.models.summarize)
    ollama.chat("q")                                  # legacy model keeps [ollama] settings
    assert fake.payloads[0]["think"] == "max"
    assert fake.payloads[0]["options"] == {"num_ctx": 131072, "num_predict": 32000}
    assert fake.payloads[1]["think"] == config.CFG.ollama.think


def test_truncation_retries_same_think_bigger_budget(keyed, monkeypatch):
    fake = FakeTransport(_resp('{"a": "tru', done_reason="length"), _resp('{"a": 1}'))
    monkeypatch.setattr(ollama, "_post", fake)
    assert ollama.chat_json("q", expected=dict, model="glm-5.3-flash") == {"a": 1}
    assert [p["think"] for p in fake.payloads] == ["max", "max"]       # never lowered
    assert [p["options"]["num_predict"] for p in fake.payloads] == [32000, 65536]


def test_truncation_raises_after_one_retry_without_lowering_think(keyed, monkeypatch):
    fake = FakeTransport(_resp("partial", done_reason="length"),
                         _resp("partial2", done_reason="length"))
    monkeypatch.setattr(ollama, "_post", fake)
    with pytest.raises(OllamaTruncated) as ei:
        ollama.chat("q", think="high", num_predict=1000)
    assert ei.value.content == "partial2" and isinstance(ei.value, OllamaError)
    assert [p["think"] for p in fake.payloads] == ["high", "high"]
    assert [p["options"]["num_predict"] for p in fake.payloads] == [1000, 65536]


def test_repair_call_keeps_think_level(keyed, monkeypatch):
    fake = FakeTransport(_resp("{'a': 1,}"), _resp('{"a": 1}'))
    monkeypatch.setattr(ollama, "_post", fake)
    assert ollama.chat_json("q", expected=dict, model="glm-5.3-flash", think="max") == {"a": 1}
    assert [p["think"] for p in fake.payloads] == ["max", "max"]


# --------------------------------------------------------------------------- transport retries
def test_post_retries_dropped_connections(keyed, monkeypatch):
    sleeps = []
    monkeypatch.setattr(ollama.time, "sleep", sleeps.append)
    calls = []

    def urlopen(req, timeout):
        calls.append(req)
        errs = [http.client.RemoteDisconnected("closed"), ConnectionResetError("reset"),
                http.client.IncompleteRead(b"x")]
        raise errs[len(calls) - 1]

    monkeypatch.setattr(ollama.urllib.request, "urlopen", urlopen)
    with pytest.raises(OllamaError, match="IncompleteRead"):
        ollama._post("/api/chat", {}, timeout=5)
    assert len(calls) == 3 and len(sleeps) == 2          # no sleep after the last attempt
    assert "dummy-test-key" not in str(sleeps)


def test_post_honours_retry_after_and_recovers(keyed, monkeypatch):
    sleeps = []
    monkeypatch.setattr(ollama.time, "sleep", sleeps.append)
    state = {"n": 0}

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout):
        state["n"] += 1
        if state["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "slow down",
                                         {"Retry-After": "7"}, io.BytesIO(b"busy"))
        return Resp(json.dumps(_resp("ok")).encode())

    monkeypatch.setattr(ollama.urllib.request, "urlopen", urlopen)
    assert ollama._post("/api/chat", {}, timeout=5)["message"]["content"] == "ok"
    assert sleeps == [7.0]


def test_post_auth_error_not_retried(keyed, monkeypatch):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b""))

    monkeypatch.setattr(ollama.urllib.request, "urlopen", urlopen)
    with pytest.raises(OllamaError, match="auth failed"):
        ollama._post("/api/chat", {}, timeout=5)


@pytest.mark.parametrize("host,ok", [
    ("https://ollama.com", True),
    ("http://127.0.0.1:11434", True),
    ("http://localhost:11434", True),
    ("http://gpu-box.lab:11434", False),    # key would travel in clear text
    ("127.0.0.1:11434", False),             # schemeless
    ("0.0.0.0", False),
])
def test_host_validation(keyed, host, ok):
    keyed.set(PM_OLLAMA_HOST=host)
    if ok:
        assert ollama._endpoint("/api/chat").endswith("/api/chat")
    else:
        with pytest.raises(OllamaError):
            ollama._endpoint("/api/chat")


def test_ollama_host_env_is_ignored(pm_env):
    pm_env.set(OLLAMA_HOST="http://gpu-box.lab:11434")
    assert config.CFG.ollama.host == "https://ollama.com"


# --------------------------------------------------------------------------- config parsing
@pytest.mark.parametrize("raw,want", [
    ("true", True), ("1", True), ("YES", True), ("on", True),
    ("false", False), ("0", False), ("no", False), ("", False),
    ("high", "high"), ("Medium", "medium"), ("low", "low"), (True, True), (False, False),
    ("max", "max"), ("XHIGH", "xhigh"),
])
def test_parse_think(raw, want):
    assert config.parse_think(raw) == want


def test_parse_think_rejects_garbage():
    with pytest.raises(ValueError):
        config.parse_think("maximum")


def test_config_env_overrides(pm_env):
    pm_env.set(OLLAMA_THINK="", PM_FAN_OUT="3", PM_MODEL_SUMMARIZE="glm-x",
               OLLAMA_NUM_PREDICT="")
    c = config.CFG
    assert c.ollama.think is False and c.fan_out == [3] and c.fanout_at(5) == 3
    assert c.models.summarize == "glm-x" and c.models.screen == "glm-5.3-flash"
    assert c.ollama.num_predict == 16000 and c.ollama.num_ctx == 65536
    assert c.cache_dir == pm_env.root / "cache" and c.export_dir == pm_env.root / "exports"
    assert "@" not in c.user_agent and c.user_agent.startswith("papermine/0.3")
    assert c.contact_email == "" and c.openalex_api_key == "" and c.s2_api_key == ""


def test_config_placeholder_key_is_missing(pm_env, tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text('[ollama]\napi_key = "PUT-YOUR-OLLAMA-KEY-HERE"\n'
                   '[recursion]\nfan_out = 4\n[storage]\nroot = "~/x"\n')
    pm_env.unset("OLLAMA_API_KEY", "PM_STORAGE_ROOT")
    pm_env.set(PM_CONFIG=str(cfg))
    assert config.CFG.ollama.api_key == ""
    assert config.CFG.fan_out == [4]                       # scalar fan_out accepted
    assert "~" not in str(config.CFG.storage_root)


def test_reload_keeps_identity(pm_env):
    before = config.CFG
    pm_env.set(PM_MODEL_SCREEN="other")
    assert config.CFG is before and before.models.screen == "other"


# --------------------------------------------------------------------------- prompt coercion
def test_as_text_coercion():
    assert prompts.as_text(None) == ""
    assert prompts.as_text([{"name": "FEVER", "type": "EXISTING"}, "SciFact"]) == \
        "FEVER (EXISTING); SciFact"
    assert prompts.as_text({"a": 1, "b": None}) == "a: 1"
    assert prompts.as_text("  x ") == "x"


def test_summarize_paper_coerces_and_uses_summarize_model(keyed, monkeypatch):
    seen = {}

    def fake_chat_json(prompt, **kw):
        seen.update(kw)
        return {"contribution": "c", "dataset": [{"name": "FEVER", "type": "EXISTING"}],
                "methods": None, "summary": ["s1", "s2"]}

    monkeypatch.setattr(ollama, "chat_json", fake_chat_json)
    out = prompts.summarize_paper(title="T", abstract="abs", full_text=None)
    assert out == {"contribution": "c", "dataset": "FEVER (EXISTING)", "methods": "",
                   "summary": "s1; s2"}
    assert seen["model"] == config.CFG.models.summarize and seen["expected"] is dict


def test_summarize_paper_no_text_skips_llm(monkeypatch):
    monkeypatch.setattr(ollama, "chat_json", lambda *a, **k: pytest.fail("LLM called"))
    assert prompts.summarize_paper(title="T", abstract=None, full_text=None) == \
        {"contribution": "", "dataset": "", "methods": "", "summary": ""}


def test_canonicalize_themes_rejects_bad_values(monkeypatch):
    monkeypatch.setattr(ollama, "chat_json", lambda *a, **k: {
        "Dynamic Benchmarking": "Benchmarking", "Noise": None, "Static": ["x"], "Other": 3})
    out = prompts.canonicalize_themes(["Dynamic Benchmarking", "Noise", "Static", "Other"])
    assert out == {"Dynamic Benchmarking": "Benchmarking", "Noise": "Noise",
                   "Static": "Static", "Other": "Other"}


def test_canonicalize_themes_inverted_shape(monkeypatch):
    monkeypatch.setattr(ollama, "chat_json", lambda *a, **k: {
        "Benchmarking": ["Dynamic Benchmarking", "Static Benchmarking"], "Noise": ["Noise"]})
    out = prompts.canonicalize_themes(["Dynamic Benchmarking", "Static Benchmarking", "Noise"])
    assert out == {"Dynamic Benchmarking": "Benchmarking",
                   "Static Benchmarking": "Benchmarking", "Noise": "Noise"}


# ---------------------------------------------------------------- glm quirks (2026-12-03)
def test_missing_commas_between_objects_are_repaired():
    # glm at think=max sometimes writes "}\n{" inside an array
    text = '[{"i": 0, "s": 2, "v": ["V1"]}\n{"i": 3, "s": 1, "v": []}]'
    assert _extract_json(text, list) == [{"i": 0, "s": 2, "v": ["V1"]},
                                         {"i": 3, "s": 1, "v": []}]
    # a bare sequence of objects becomes an array
    assert _extract_json('{"i": 0, "s": 2}\n{"i": 1, "s": 3}', list) == \
        [{"i": 0, "s": 2}, {"i": 1, "s": 3}]
    # valid JSON is untouched by the fallback (strings with "}{" are kept)
    assert _extract_json('[{"why": "a}{b"}]', list) == [{"why": "a}{b"}]


def test_single_record_is_not_unwrapped_into_its_own_list_field():
    # old behaviour returned ["V1"] (the variant ids) for a lone scoring object
    with pytest.raises(OllamaJSONError):
        _extract_json('{"i": 5, "s": 2, "v": ["V1"], "why": "x"}', list)
    with pytest.raises(OllamaJSONError):
        _extract_json('{"i": 5, "s": 2, "v": []}', list)
    assert _extract_json('{"papers": []}', list) == []
    assert _extract_json('{"papers": [{"i": 1}]}', list) == [{"i": 1}]


# ------------------------------------------- prose with bracketed indices (2026-12-03)
@pytest.mark.parametrize("text, want", [
    ('Papers [1] and [3] fit the topic.\n[{"i": 1, "s": 2}, {"i": 3, "s": 1}]',
     [{"i": 1, "s": 2}, {"i": 3, "s": 1}]),
    ('Relevant: [0], [2]-[4] (see [2]).\n\n[{"i": 0, "s": 3}]', [{"i": 0, "s": 3}]),
    # indices in prose, then an array whose commas glm left out
    ('Papers [1] fit.\n[{"i": 1, "s": 2}\n{"i": 3, "s": 1}]',
     [{"i": 1, "s": 2}, {"i": 3, "s": 1}]),
    # a fenced "[1]" before the fenced answer
    ('Index ```[1]``` looks best.\n```json\n[{"i": 1, "s": 2}]\n```', [{"i": 1, "s": 2}]),
])
def test_extract_json_list_prefers_an_array_of_objects(text, want):
    """When a list is expected, bracketed indices in prose before the real array
    ("Papers [1] and [3] fit") are not the answer: [1] made the batch fail."""
    assert _extract_json(text, list) == want


@pytest.mark.parametrize("text, want", [
    # an empty array that comes first is the answer, not a format example after it
    ('```json\n[]\n```\nExample: [{"i": 0, "s": 3}]', []),
    ('[]\nFormat was [{"i": 0}]', []),
    ('{"papers": []} then [{"i": 1}]', []),
    # after indices in prose it is not: prose and array may disagree, so the bare
    # indices are returned (score.check_reply rejects them and the batch is asked again)
    ('Relevant papers: [2], [5]\n\n[]', [2]),
    ('Papers [0]-[59] reviewed, none relevant.\n[]', [0]),
    ('Index ```[1]``` and ```[]``` here', [1]),
])
def test_extract_json_list_an_empty_array_is_never_beaten_or_promoted(text, want):
    assert _extract_json(text, list) == want


def test_extract_json_list_falls_back_to_bare_values():
    # no array of objects anywhere: the first array is still returned (score.check_reply
    # rejects it), and other expected types are unchanged
    assert _extract_json("Relevant: [1] and [2].", list) == [1]
    assert _extract_json('[1, 2]', list) == [1, 2]
    assert _extract_json('Papers [1] fit. {"a": 1}', None) == [1]
    assert _extract_json('Papers [1] fit. {"a": 1}', dict) == {"a": 1}


def test_chat_json_takes_the_array_after_bracketed_indices(keyed, monkeypatch):
    calls = []

    def chat(prompt, **kw):
        calls.append(prompt)
        return ollama.LLMReply('Papers [0] and [2] fit.\n[{"i": 0}, {"i": 2}]', "", 1, "stop")
    monkeypatch.setattr(ollama, "chat", chat)
    assert ollama.chat_json("p", expected=list) == [{"i": 0}, {"i": 2}]
    assert len(calls) == 1                              # no repair call
