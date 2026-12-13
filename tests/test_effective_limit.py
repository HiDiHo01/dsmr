"""Verify effective source resolution without changing meter-only thresholds."""

from types import SimpleNamespace

import pytest
from dsmr.effective_limit import resolve_effective_limit
from dsmr.physical_connection import validate_connection
from dsmr_parser.dsmr_versions import DSMR_VERSIONS as PARSER_VERSIONS
from dsmr_parser.parsers import TelegramParser


@pytest.mark.parametrize(
    ("physical_rating", "electronic", "expected", "source", "limiting"),
    [
        (25.125, None, 25.125, "user_configured", "user_configured"),
        (None, 35, 35, "meter_supervision", "meter_supervision"),
        (25.125, 35, 25.125, "both", "user_configured"),
        (35, 25.125, 25.125, "both", "meter_supervision"),
        (25, 25, 25, "both", "both"),
        (None, None, None, None, None),
    ],
)
def test_sources(
    physical_rating: float | None,
    electronic: float | None,
    expected: float | None,
    source: str | None,
    limiting: str | None,
) -> None:
    """Preserve native precision and distinguish equality from a sole source."""
    physical = (
        validate_connection(["L1"], {"L1": physical_rating}, "user_configured")
        if physical_rating is not None else None
    )
    telegram = SimpleNamespace(
        FUSE_THRESHOLD_L1=SimpleNamespace(value=electronic, unit="A")
    )
    result = resolve_effective_limit(physical, telegram, "5B", 1, {1})
    if expected is None:
        assert result is None
        return
    assert result is not None
    assert (result.value, result.source, result.limiting_source) == (
        expected, source, limiting
    )
    assert result.physical_rating == physical_rating
    assert result.electronic_threshold == electronic
    assert result.physical_source == (
        "user_configured" if physical_rating is not None else None
    )


@pytest.mark.parametrize(
    ("version", "raw", "unit", "expected"),
    [
        ("50221", 999.98, "A", 999.98),
        ("50221", 999.99, "A", None),
        ("50217", 999, "A", None),
        (None, 999, "A", None),
        (None, 25, "mA", None),
        (None, 0, "A", None),
        (None, True, "A", None),
        (None, float("nan"), "A", None),
        (None, float("inf"), "A", None),
        (None, -1, "A", None),
        (None, "invalid", "A", None),
    ],
)
def test_belgian_fallback(
    version: str | None, raw: object, unit: str, expected: float | None
) -> None:
    """Drop invalid and deactivated electronic contributions, not physical ratings."""
    physical = validate_connection(["L3"], {"L3": 35.0}, "mijn_liander_confirmed")
    telegram = SimpleNamespace(
        BELGIUM_VERSION_INFORMATION=SimpleNamespace(value=version),
        FUSE_THRESHOLD_L1=SimpleNamespace(value=raw, unit=unit),
    )
    result = resolve_effective_limit(physical, telegram, "5B", 3, set())
    assert result is not None and result.value == 35
    assert result.electronic_threshold == expected
    assert result.source == ("both" if expected else "mijn_liander_confirmed")
    assert result.limiting_source == "mijn_liander_confirmed"
    assert resolve_effective_limit(physical, telegram, "5B", 1, {1}) is None
    assert resolve_effective_limit(None, telegram, "5B", 3, set()) is None
    fallback = resolve_effective_limit(physical, None, "5B", 3, set())
    assert fallback is not None and fallback.electronic_threshold is None


@pytest.mark.parametrize("phase", [0, 4, -1, True, "1", 1.0])
def test_invalid_phase(phase: object) -> None:
    """Never expose a setting on an invalid phase label."""
    assert resolve_effective_limit(None, None, "5B", phase, {1}) is None


@pytest.mark.parametrize("version", ["2.2", "4", "5", "5B", "5L", "5S", "Q3D", "5EONHU"])
def test_profile_limits(version: str) -> None:
    """Reuse the actual parser maps and keep explicit phase labels authoritative."""
    spec = dict(PARSER_VERSIONS[version][0])
    if spec.get("general_global_cipher"):
        spec["general_global_cipher"] = False
    body = "\r\n".join(
        ["/TEST", "", "1-0:31.4.0(025*A)", "1-0:51.4.0(035*A)",
         "1-0:71.4.0(040*A)", "!"]
    )
    checksum = f"{TelegramParser.crc16(body):04X}" if spec["checksum_support"] else ""
    telegram = TelegramParser(spec).parse(f"{body}{checksum}\r\n")
    physical = validate_connection(["L1", "L3"], {"L1": 30, "L3": 35}, "user_configured")
    results = [
        resolve_effective_limit(physical, telegram, version, phase, {1, 2, 3})
        for phase in (1, 2, 3)
    ]
    assert results[1] is None
    assert results[0] is not None and results[2] is not None
    assert (results[0].value, results[2].value) == (
        (25, 25) if version == "5B" else
        (25, 35) if version == "5EONHU" else (30, 35)
    )
    electronic = [
        resolve_effective_limit(None, telegram, version, phase, {1})
        for phase in (1, 2, 3)
    ]
    assert tuple(item.value if item else None for item in electronic) == (
        (25, None, None) if version == "5B" else
        (25, 35, 40) if version == "5EONHU" else (None, None, None)
    )
