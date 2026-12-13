"""Test atomic connection metadata validation and explicit capacity parsing."""

import pytest
from dsmr.liander_suggestion import parse_capacity
from dsmr.physical_connection import (
    LIANDER_SOURCE,
    MANUAL_SOURCE,
    PHYSICAL_CONNECTION,
    configured_connection,
    format_rating,
    parse_rating,
    validate_connection,
    validate_phases,
)


@pytest.mark.parametrize(
    ("phases", "ratings", "total"),
    [
        (["L1"], {"L1": 25}, 25),
        (["L2"], {"L2": 35}, 35),
        (["L1", "L2", "L3"], {"L1": 35, "L2": 35, "L3": 35}, 105),
        (["L1", "L2", "L3"], {"L1": 40, "L2": 40, "L3": 40}, 120),
        (["L1", "L2", "L3"], {"L1": 63, "L2": 63, "L3": 63}, 189),
        (["L1", "L2", "L3"], {"L1": 80, "L2": 80, "L3": 80}, 240),
        (["L3", "L1", "L2"], {"L1": 25, "L2": 25, "L3": 25}, 75),
        (["L1", "L2", "L3"], {"L1": 25, "L2": 35, "L3": 40}, 100),
        (["L1", "L3"], {"L1": "25,125", "L3": "35.25"}, 60.375),
    ],
)
@pytest.mark.parametrize("source", [MANUAL_SOURCE, LIANDER_SOURCE])
def test_configuration_round_trip(
    phases: list[str], ratings: dict[str, object], total: float, source: str
) -> None:
    """Preserve exact selected labels and fractions without storing source IDs."""
    result = validate_connection(phases, ratings, source)
    assert result is not None
    assert result.total == total
    assert result.phases == tuple(sorted(phases))
    options = {PHYSICAL_CONNECTION: result.as_options()}
    assert configured_connection(options) == result
    assert set(result.as_options()) == {"ratings", "source"}


@pytest.mark.parametrize("phases", [None, "", [], ["L1", "L1"], ["L4"], [True], [["L1"]]])
def test_invalid_phases(phases: object) -> None:
    """Reject ambiguous or malformed phase selections."""
    assert validate_phases(phases) is None


@pytest.mark.parametrize("rating", [True, False, 0, -1, "invalid", "nan", float("inf"), None, "1,2.3", []])
def test_invalid_rating(rating: object) -> None:
    """Reject malformed or nonpositive ratings atomically."""
    assert validate_connection(["L1"], {"L1": rating}, MANUAL_SOURCE) is None


@pytest.mark.parametrize(
    ("ratings", "source"),
    [
        ({"L1": 25}, MANUAL_SOURCE),
        ({"L1": 25, "L2": 25, "L3": 25}, MANUAL_SOURCE),
        ({"L1": 25, "L2": 25}, "meter_supervision"),
        ({"L1": 25, "L2": 25}, None),
        ({"L1": 1e308, "L2": 1e308}, MANUAL_SOURCE),
    ],
)
def test_incomplete_or_inconsistent_configuration(ratings: dict, source: object) -> None:
    """Reject missing/excess ratings, unsupported provenance and aggregate overflow."""
    assert validate_connection(["L1", "L2"], ratings, source) is None
    assert configured_connection({}) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("3x25A", (3, 25)),
        (" 3 X 25 A ", (3, 25)),
        ("1 × 35 A", (1, 35)),
        ("2x25,125a", (2, 25.125)),
        ("3x25.25A", (3, 25.25)),
        ("G6", None),
        ("3x25-35A", None),
        ("3x25A / 1x35A", None),
        ("4x25A", None),
        ("0x25A", None),
        ("3x0A", None),
        ("3x-25A", None),
        ("3xnanA", None),
        ("3xinfA", None),
        ("3x1,2.3A", None),
        ("unavailable", None),
        ("unknown", None),
        (None, None),
        (True, None),
    ],
)
def test_explicit_capacity(raw: object, expected: tuple[int, float] | None) -> None:
    """Accept only a complete explicit supported capacity."""
    assert parse_capacity(raw) == expected


def test_liander_provenance_round_trip() -> None:
    """Distinguish confirmed external data from manual configuration."""
    connection = validate_connection(["L3"], {"L3": 35}, LIANDER_SOURCE)
    assert connection is not None
    assert configured_connection({PHYSICAL_CONNECTION: connection.as_options()}) == connection


@pytest.mark.parametrize("rating", [0.00001, 25.125, 1e-300, 1e300, 5e-324])
def test_rating_text_round_trip(rating: float) -> None:
    """Preserve valid float ratings using only accepted decimal syntax."""
    text = format_rating(rating)
    assert "e" not in text.lower()
    assert parse_rating(text) == rating
