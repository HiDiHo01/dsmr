"""Distinguish live electronic supervision from physical fuse ratings."""

from types import SimpleNamespace

import pytest
from dsmr.connection import supervision_limit
from dsmr_parser.dsmr_versions import DSMR_VERSIONS as PARSER_VERSIONS
from dsmr_parser.parsers import TelegramParser


@pytest.mark.parametrize(
    "value", [999, 0, False, True, -1, "nan", float("inf"), "invalid", None]
)
def test_inactive_supervision(value: object) -> None:
    """Reject invalid or deactivated Belgian thresholds."""
    telegram = SimpleNamespace(FUSE_THRESHOLD_L1=SimpleNamespace(value=value, unit="A"))
    assert supervision_limit(telegram, "5B", 1) is None


@pytest.mark.parametrize("phase", [0, 4, -1, True, 1.0, "1"])
def test_invalid_phase(phase: object) -> None:
    """Never use a shared limit for an invalid phase index."""
    telegram = SimpleNamespace(FUSE_THRESHOLD_L1=SimpleNamespace(value=25, unit="A"))
    assert supervision_limit(telegram, "5B", phase) is None
    assert supervision_limit(telegram, "5EONHU", phase) is None


def test_meter_thresholds() -> None:
    """Keep distinct regional semantics, units and fractional native values."""
    telegram = SimpleNamespace(
        FUSE_THRESHOLD_L1=SimpleNamespace(value=25, unit="A"),
        FUSE_THRESHOLD_L2=SimpleNamespace(value=35.125, unit="A"),
        FUSE_THRESHOLD_L3=SimpleNamespace(value=40, unit="mA"),
    )
    assert supervision_limit(telegram, "5B", 2) == 25
    assert supervision_limit(telegram, "5EONHU", 2) == 35.125
    assert supervision_limit(telegram, "5EONHU", 3) is None
    assert supervision_limit(telegram, "5", 1) is None
    assert supervision_limit(None, "5B", 1) is None


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("2.2", (None, None, None)),
        ("4", (None, None, None)),
        ("5", (None, None, None)),
        ("5B", (25, 25, 25)),
        ("5L", (None, None, None)),
        ("5S", (None, None, None)),
        ("Q3D", (None, None, None)),
        ("5EONHU", (25, 35, 40)),
    ],
)
def test_supervision_parser_profiles(
    version: str, expected: tuple[int | None, int | None, int | None]
) -> None:
    """Verify all supported parser maps without inventing a physical rating."""
    specification = dict(PARSER_VERSIONS[version][0])
    # Decoded payload for the encrypted profile; transport is unchanged.
    if specification.get("general_global_cipher"):
        specification["general_global_cipher"] = False
    body = "\r\n".join(
        [
            "/TEST", "", "1-0:31.4.0(025*A)", "1-0:51.4.0(035*A)",
            "1-0:71.4.0(040*A)", "!",
        ]
    )
    checksum = f"{TelegramParser.crc16(body):04X}" if specification["checksum_support"] else ""
    telegram = TelegramParser(specification).parse(f"{body}{checksum}\r\n")
    assert tuple(supervision_limit(telegram, version, phase) for phase in (1, 2, 3)) == expected
