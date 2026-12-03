"""glm thinking-effort enforcement (``ollama.chat`` / ``prompts_v2.model_think``)
and integer variant ids (``topics.variant_key``). No network: the transport is
monkeypatched and every refused call is checked to send nothing."""

from __future__ import annotations

import dataclasses

import pytest

from papermine import config, topics
from papermine.llm import ollama, prompts_v2
from papermine.llm.ollama import OllamaError
from papermine.topics import claim_verification as cv


class FakeTransport:
    """Records payloads; answers every request with a short valid reply."""

    def __init__(self):
        self.payloads = []

    def __call__(self, path, payload, *, timeout, retries=3):
        self.payloads.append(payload)
        return {"message": {"content": '{"ok": true}', "thinking": ""},
                "done_reason": "stop", "eval_count": 3}


@pytest.fixture
def fake(pm_env, monkeypatch):
    pm_env.set(OLLAMA_API_KEY="dummy-test-key")
    t = FakeTransport()
    monkeypatch.setattr(ollama, "_post", t)
    return t


def _set_models_think(value):
    """CFG.models.think = value, bypassing config parsing. CFG is frozen, so this
    sets it like ``config.reload()`` does; the autouse pm_env fixture reloads CFG
    at teardown."""
    object.__setattr__(config.CFG, "models", dataclasses.replace(config.CFG.models, think=value))


# ----------------------------------------------------------------- ollama.chat
@pytest.mark.parametrize("think", ["max", "high", "HIGH", " Max "])
def test_glm_models_accept_high_and_max(fake, think):
    ollama.chat("q", model=config.CFG.models.summarize, think=think)
    assert fake.payloads[-1]["think"] == think.strip().lower()


@pytest.mark.parametrize("think", [True, False, "true", "false", "xhigh", "medium", "low", 1, 0])
def test_glm_models_refuse_other_think_levels_and_send_nothing(fake, think):
    with pytest.raises(OllamaError, match="max.*high|high.*max"):
        ollama.chat("q", model="glm-5.3-flash", think=think)
    assert fake.payloads == []


def test_invalid_think_word_is_an_ollama_error(fake):
    with pytest.raises(OllamaError, match="Invalid think setting"):
        ollama.chat("q", model="glm-5.3-flash", think="maximum")
    assert fake.payloads == []


@pytest.mark.parametrize("value", [True, False, None, "xhigh", "medium", "low"])
def test_glm_default_think_is_checked_too(fake, value):
    _set_models_think(value)
    with pytest.raises(OllamaError, match="PM_MODEL_THINK"):
        ollama.chat("q", model=config.CFG.models.screen)          # think=None -> default
    assert fake.payloads == []


def test_glm_default_think_from_env(fake, pm_env):
    pm_env.set(PM_MODEL_THINK="true")
    with pytest.raises(OllamaError):
        ollama.chat("q", model=config.CFG.models.summarize)
    pm_env.set(PM_MODEL_THINK="high")
    ollama.chat("q", model=config.CFG.models.summarize)
    assert [p["think"] for p in fake.payloads] == ["high"]


def test_screen_model_with_its_own_name_is_guarded(fake, pm_env):
    pm_env.set(PM_MODEL_SCREEN="glm-screen-test")
    with pytest.raises(OllamaError):
        ollama.chat("q", model="glm-screen-test", think="low")
    ollama.chat("q", model="glm-screen-test")                      # default "max"
    assert [p["think"] for p in fake.payloads] == ["max"]


def test_other_models_keep_their_think_settings(fake):
    ollama.chat("q", model="gemma4:31b", think=False)
    ollama.chat("q", model="gemma4:31b", think="low")
    assert [p["think"] for p in fake.payloads] == [False, "low"]


def test_chat_json_repair_and_payload_builder_are_guarded(fake):
    assert ollama.chat_json("q", expected=dict, model="glm-5.3-flash", think="max") == {"ok": True}
    with pytest.raises(OllamaError):
        ollama.chat_json("q", expected=dict, model="glm-5.3-flash", think="xhigh")
    # _chat_once builds the payload: it refuses on its own as the last line of defence.
    with pytest.raises(OllamaError):
        ollama._chat_once("q", system=None, model="glm-5.3-flash", think=True,
                          num_predict=10, num_ctx=10, timeout=5)
    assert [p["think"] for p in fake.payloads] == ["max"]


def test_check_think_public_helper(pm_env):
    ollama.check_think("glm-5.3-flash", "max")
    ollama.check_think("some-other-model", True)
    with pytest.raises(OllamaError):
        ollama.check_think("glm-5.3-flash", None)
    assert ollama.GLM_THINK == ("max", "high")


# ----------------------------------------------------------------- prompts_v2.model_think
def test_model_think_default_and_valid_levels(pm_env):
    assert prompts_v2.model_think() == "max"
    pm_env.set(PM_MODEL_THINK="HIGH")
    assert prompts_v2.model_think() == "high"
    pm_env.set(PM_MODEL_THINK="max")
    assert prompts_v2.model_think() == "max"


@pytest.mark.parametrize("env", ["true", "false", "1", "0", "yes", ""])
def test_model_think_booleans_and_empty_mean_max(pm_env, env):
    pm_env.set(PM_MODEL_THINK=env)
    assert prompts_v2.model_think() == "max"


@pytest.mark.parametrize("env", ["xhigh", "medium", "low"])
def test_model_think_refuses_levels_below_high(pm_env, env):
    pm_env.set(PM_MODEL_THINK=env)
    with pytest.raises(OllamaError, match=r"PM_MODEL_THINK / \[models\]\.think"):
        prompts_v2.model_think()


@pytest.mark.parametrize("value", [True, False, None, ""])
def test_model_think_bool_or_unset_cfg_means_max(pm_env, value):
    _set_models_think(value)
    assert prompts_v2.model_think() == "max"


def test_model_think_unknown_word_raises(pm_env):
    _set_models_think("maximum")
    with pytest.raises(OllamaError, match="maximum"):
        prompts_v2.model_think()


def test_glm_options_use_model_think(pm_env):
    pm_env.set(PM_MODEL_THINK="high")
    assert prompts_v2.glm_options()["think"] == "high"
    pm_env.set(PM_MODEL_THINK="low")
    with pytest.raises(OllamaError):
        prompts_v2.glm_options()


# ----------------------------------------------------------------- variant ids
@pytest.mark.parametrize("raw,want", [
    (3, "V3_climate"), ("3", "V3_climate"), (" 3 ", "V3_climate"), ("03", "V3_climate"),
    (0, "V0_core_scv"), ("0", "V0_core_scv"), (1, "V1_evidence_retrieval"),
    (10, "V10_llm_agentic_factchecking"), ("14", "V14_multilingual"),
    ("V3", "V3_climate"), ("v3", "V3_climate"), ("V3_climate", "V3_climate"),
])
def test_variant_key_accepts_integer_ids(raw, want):
    assert topics.variant_key(cv, raw) == want


@pytest.mark.parametrize("raw", [99, "99", -1, "-1", True, False, 3.0, "3.5", "", None, "V99"])
def test_variant_key_rejects_unknown_ids(raw):
    assert topics.variant_key(cv, raw) is None


def test_normalize_variants_accepts_ints():
    assert topics.normalize_variants(cv, [3, "4", "V5", 3, "V3", "bogus", True, 99]) == \
        ["V3_climate", "V4_multimodal_table_chart", "V5_numerical"]
    assert topics.normalize_variants(cv, 2) == ["V2_biomed_health"]
    assert topics.normalize_variants(cv, True) == []
    assert topics.normalize_variants(cv, None) == []
