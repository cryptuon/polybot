"""Nano (XNO): the ticker resolves to its Binance spot hedge, the bare word "nano" does not."""

from __future__ import annotations

from pathlib import Path

import pytest

from polybot.mappings.pattern_matcher import PatternMatcher
from polybot.mappings.service import MappingService

CONFIG_DIR = Path(__file__).resolve().parents[3] / "config" / "mappings"


@pytest.fixture(scope="module")
def matcher() -> PatternMatcher:
    return PatternMatcher(
        patterns_file=CONFIG_DIR / "event_patterns.yaml",
        assets_file=CONFIG_DIR / "crypto_assets.yaml",
    )


@pytest.fixture(scope="module")
def service() -> MappingService:
    svc = MappingService()
    svc._load_hedge_instruments(CONFIG_DIR / "crypto_assets.yaml")
    return svc


@pytest.mark.parametrize("raw", ["xno", "XNO", "Xno"])
def test_xno_ticker_normalizes(matcher: PatternMatcher, raw: str) -> None:
    assert matcher.normalize_asset(raw) == "XNO"


def test_xno_question_resolves_to_binance_spot(
    matcher: PatternMatcher, service: MappingService
) -> None:
    result = matcher.classify("Will XNO be above $2 by December 31?")
    assert result.base_asset == "XNO"
    assert result.threshold == pytest.approx(2.0)

    instruments = service.get_hedge_instruments(result.base_asset)
    assert [(i.venue, i.symbol, i.instrument_type.value, i.weight) for i in instruments] == [
        ("binance", "XNOUSDT", "spot", 1.0)
    ]


@pytest.mark.parametrize(
    "question",
    [
        "Will Gemini Nano reach 1,000 apps by June 30?",
        "Will nano be above 50 on the leaderboard?",
    ],
)
def test_bare_word_nano_is_not_xno(matcher: PatternMatcher, question: str) -> None:
    assert matcher.normalize_asset("nano") != "XNO"
    assert matcher.classify(question).base_asset != "XNO"
