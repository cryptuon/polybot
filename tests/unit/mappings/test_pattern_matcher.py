"""Tests for threshold parsing in ``PatternMatcher``."""

from __future__ import annotations

from pathlib import Path

import pytest

from polybot.mappings.pattern_matcher import PatternMatcher

CONFIG_DIR = Path(__file__).resolve().parents[3] / "config" / "mappings"


@pytest.fixture(scope="module")
def matcher() -> PatternMatcher:
    return PatternMatcher(
        patterns_file=CONFIG_DIR / "event_patterns.yaml",
        assets_file=CONFIG_DIR / "crypto_assets.yaml",
    )


@pytest.fixture(scope="module")
def default_matcher() -> PatternMatcher:
    return PatternMatcher()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("100,000", 100_000.0),
        ("100,000.50", 100_000.5),
        ("90", 90.0),
        ("150k", 150_000.0),
        ("150K", 150_000.0),
        ("3.5k", 3_500.0),
        ("1.2m", 1_200_000.0),
        ("2B", 2_000_000_000.0),
        ("1.5 million", 1_500_000.0),
        ("2 billion", 2_000_000_000.0),
        ("10 thousand", 10_000.0),
    ],
)
def test_parse_number(matcher: PatternMatcher, text: str, expected: float) -> None:
    assert matcher.parse_number(text) == pytest.approx(expected)


@pytest.mark.parametrize("text", ["", "abc", "k"])
def test_parse_number_invalid(matcher: PatternMatcher, text: str) -> None:
    assert matcher.parse_number(text) is None


@pytest.mark.parametrize(
    ("question", "direction", "expected"),
    [
        ("Will BTC be above $100,000?", "above", 100_000.0),
        ("Will Bitcoin reach $150k by December 31?", "above", 150_000.0),
        ("Will ETH be between $3.5k and $4k?", "between", 3_500.0),
        ("Will SOL fall below $90?", "below", 90.0),
        ("Will SOL fall below $90 by March 1?", "below", 90.0),
        ("Will Bitcoin hit $1.5M?", "above", 1_500_000.0),
    ],
)
@pytest.mark.parametrize("which", ["yaml", "default"])
def test_classify_thresholds(
    matcher: PatternMatcher,
    default_matcher: PatternMatcher,
    which: str,
    question: str,
    direction: str,
    expected: float,
) -> None:
    if which == "default" and direction == "between":
        pytest.skip("default patterns have no 'between' rule")
    m = matcher if which == "yaml" else default_matcher
    result = m.classify(question)
    assert result.threshold == pytest.approx(expected)
    assert result.threshold_direction == direction
