"""[live] config section: defaults, env overrides, think restricted to high/max,
in-place reload, and the runner token kept out of reprs. No LLM, no network."""

from __future__ import annotations

import dataclasses

import pytest

from papermine import config


def test_defaults_match_the_contract():
    live = config.CFG.live
    assert (live.hub_url, live.runner_token, live.think) == ("", "", "max")
    assert (live.batch_size, live.title_batch_size, live.abstract_chars) == (60, 120, 700)
    assert (live.head_fraction, live.random_every, live.quick_batches) == (0.5, 10, 12)
    assert (live.poll_ms_min, live.poll_ms_max) == (1000, 30000)


def test_env_overrides_and_reload_in_place(pm_env):
    cfg_obj = config.CFG
    pm_env.set(PM_LIVE_HUB="https://hub.example.org/", PM_LIVE_TOKEN="tok-123",
               PM_LIVE_THINK="HIGH", PM_LIVE_BATCH_SIZE="30", PM_LIVE_TITLE_BATCH_SIZE="90",
               PM_LIVE_ABSTRACT_CHARS="500", PM_LIVE_HEAD_FRACTION="0.25",
               PM_LIVE_RANDOM_EVERY="0", PM_LIVE_QUICK_BATCHES="4",
               PM_LIVE_POLL_MS_MIN="1500", PM_LIVE_POLL_MS_MAX="9000")
    assert config.CFG is cfg_obj                       # same object, updated in place
    live = config.CFG.live
    assert live.hub_url == "https://hub.example.org"   # trailing slash dropped
    assert live.runner_token == "tok-123"
    assert live.think == "high"
    assert (live.batch_size, live.title_batch_size, live.abstract_chars) == (30, 90, 500)
    assert (live.head_fraction, live.random_every, live.quick_batches) == (0.25, 0, 4)
    assert (live.poll_ms_min, live.poll_ms_max) == (1500, 9000)


def test_toml_section_is_read(pm_env, tmp_path):
    toml = tmp_path / "cfg.toml"
    toml.write_text('[live]\nhub_url = "https://h.example"\nquick_batches = 7\nthink = "high"\n')
    pm_env.set(PM_CONFIG=str(toml))
    assert config.CFG.live.hub_url == "https://h.example"
    assert config.CFG.live.quick_batches == 7
    assert config.CFG.live.think == "high"


@pytest.mark.parametrize("bad", ["low", "medium", "xhigh", "true", "false", "1", "maximum"])
def test_think_only_high_or_max(pm_env, bad):
    pm_env.set(PM_LIVE_THINK="max")
    with pytest.raises(ValueError, match="live"):
        pm_env.set(PM_LIVE_THINK=bad)
    assert config.CFG.live.think == "max"              # a failed reload changes nothing


def test_parse_live_think_rejects_booleans():
    assert config.parse_live_think(" Max ") == "max"
    for v in (True, False, None, 1):
        with pytest.raises(ValueError):
            config.parse_live_think(v)


@pytest.mark.parametrize("env", [{"PM_LIVE_BATCH_SIZE": "0"}, {"PM_LIVE_HEAD_FRACTION": "1.5"},
                                 {"PM_LIVE_QUICK_BATCHES": "0"}, {"PM_LIVE_RANDOM_EVERY": "-1"},
                                 {"PM_LIVE_POLL_MS_MIN": "5000", "PM_LIVE_POLL_MS_MAX": "1000"}])
def test_invalid_numbers_are_rejected(pm_env, env):
    with pytest.raises(ValueError, match="live"):
        pm_env.set(**env)


def test_runner_token_not_in_repr(pm_env):
    pm_env.set(PM_LIVE_TOKEN="very-secret-token")
    assert "very-secret-token" not in repr(config.CFG.live)
    assert "very-secret-token" not in repr(config.CFG)


def test_example_config_has_documented_live_section():
    text = (config.ROOT / "config.example.toml").read_text()
    assert "[live]" in text and "PM_LIVE_TOKEN" in text and "PM_LIVE_HUB" in text
    assert "max | high" in text and "max | xhigh" not in text
    import tomllib
    live = tomllib.loads(text)["live"]
    assert live["runner_token"] == "" and live["think"] == "max"
    # every LiveCfg field is documented in the example
    assert set(live) == {f.name for f in dataclasses.fields(config.LiveCfg)}


def test_toml_boolean_think_is_rejected(pm_env, tmp_path):
    toml = tmp_path / "cfg.toml"
    toml.write_text("[live]\nthink = false\n")
    with pytest.raises(ValueError, match="live"):
        pm_env.set(PM_CONFIG=str(toml))
    pm_env.set(PM_LIVE_THINK="")                       # empty env = default
    assert config.CFG.live.think == "max"
