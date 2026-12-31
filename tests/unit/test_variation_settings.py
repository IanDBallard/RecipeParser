"""recipeparser/config.py - the settings of variations, place references and the full recipe, and two overrides."""

from __future__ import annotations

import runpy
from typing import Any

import pytest

from recipeparser import config

_OVERRIDES = ("FULL_RECIPE_MODEL", "VARIATIONS_TIMEOUT_SECS")


def _fresh_config() -> dict[str, Any]:
    """config.py run again under the environment as it stands; the imported module is left alone."""
    return runpy.run_path(config.__file__)


def test_the_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _OVERRIDES:
        monkeypatch.delenv(name, raising=False)
    settings = _fresh_config()
    assert settings["FULL_RECIPE_MODEL"] == "claude-opus-5-5"
    assert settings["FULL_RECIPE_TIMEOUT_SECS"] == 120
    assert settings["VARIATIONS_TIMEOUT_SECS"] == 30.0
    assert settings["VARIATIONS_TIME_SECS"] == 60.0
    assert settings["VARIATIONS_WORKERS"] == 8
    assert settings["REFERENCES_AFTER_DELIVERY_SECS"] == 30.0


def test_the_environment_overrides_the_model_and_the_finders_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FULL_RECIPE_MODEL", "another-model")
    monkeypatch.setenv("VARIATIONS_TIMEOUT_SECS", "12.5")
    settings = _fresh_config()
    assert settings["FULL_RECIPE_MODEL"] == "another-model"
    assert settings["VARIATIONS_TIMEOUT_SECS"] == 12.5
