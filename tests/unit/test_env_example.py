"""Keep .env.example in step with the settings classes in polybot.config."""

import os
from pathlib import Path

import pytest
from pydantic_settings import BaseSettings

from polybot.config import RiskConfig, Settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"

# Top-level Settings fields that are fixed constants, not user configuration.
CONSTANT_FIELDS = {"clob_base_url", "gamma_base_url", "data_base_url", "ws_base_url", "chain_id"}


def _env_name(model: type[BaseSettings], field_name: str) -> str:
    """Return the environment variable a settings field is read from."""
    field = model.model_fields[field_name]
    alias = field.validation_alias or field.alias
    if isinstance(alias, str):
        return alias.upper()
    prefix = model.model_config.get("env_prefix", "")
    return f"{prefix}{field_name}".upper()


def _settings_env_names() -> set[str]:
    """Every environment variable that Settings and its nested sections read."""
    names: set[str] = set()
    for name, field in Settings.model_fields.items():
        section = field.annotation
        if isinstance(section, type) and issubclass(section, BaseSettings):
            names.update(_env_name(section, sub) for sub in section.model_fields)
        elif name not in CONSTANT_FIELDS:
            names.add(_env_name(Settings, name))
    return names


def _env_example_keys() -> list[str]:
    keys = []
    for line in ENV_EXAMPLE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, _ = line.partition("=")
        assert sep, f"not a KEY=value line in .env.example: {line!r}"
        keys.append(key.strip().upper())
    return keys


def test_env_example_keys_are_unique() -> None:
    keys = _env_example_keys()
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    assert not duplicates, f"listed more than once in .env.example: {duplicates}"


def test_every_env_example_key_is_read_by_settings() -> None:
    unknown = sorted(set(_env_example_keys()) - _settings_env_names())
    assert not unknown, f".env.example sets variables that Settings ignores: {unknown}"


def test_every_setting_is_listed_in_env_example() -> None:
    missing = sorted(_settings_env_names() - set(_env_example_keys()))
    assert not missing, f"settings missing from .env.example: {missing}"


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    """Run from an empty directory (no .env) with no risk variables set."""
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.upper().startswith("RISK_") or name.upper() == "MAX_POSITION_SIZE_USD":
            monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_risk_limits_are_read_with_risk_prefix(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("RISK_MAX_POSITION_SIZE_USD", "50")
    assert RiskConfig().max_position_size_usd == 50.0


def test_unprefixed_risk_limit_is_ignored(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("MAX_POSITION_SIZE_USD", "50")
    assert RiskConfig().max_position_size_usd == 1000.0
