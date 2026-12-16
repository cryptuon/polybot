"""Keep the sample environment file aligned with actual settings fields."""

from pathlib import Path

from pydantic_settings import BaseSettings

from polybot.config import RiskConfig, Settings


def test_every_sample_key_is_a_setting() -> None:
    sample = Path(__file__).resolve().parents[2] / ".env.example"
    keys = [
        line.split("=", 1)[0]
        for line in sample.read_text().splitlines()
        if line and not line.startswith("#") and "=" in line
    ]

    recognized: set[str] = set()
    for name, field in Settings.model_fields.items():
        nested = field.annotation
        if isinstance(nested, type) and issubclass(nested, BaseSettings):
            prefix = nested.model_config.get("env_prefix", "")
            recognized.update(
                child_field.alias or f"{prefix}{child_name.upper()}"
                for child_name, child_field in nested.model_fields.items()
            )
        else:
            recognized.add(field.alias or name.upper())

    assert len(keys) == len(set(keys)), "Duplicate environment keys in .env.example"
    assert set(keys) == recognized


def test_documented_risk_limit_is_applied(monkeypatch) -> None:
    monkeypatch.setenv("RISK_MAX_POSITION_SIZE_USD", "50")
    assert RiskConfig(_env_file=None).max_position_size_usd == 50
