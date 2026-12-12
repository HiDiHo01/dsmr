"""Validated electrical connection settings and live meter limits."""

import math

from dsmr_parser.objects import Telegram


def positive_number(raw: object) -> float | None:
    """Return a finite positive number, preserving fractional values."""
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def _belgian_supervision_maximum(telegram: Telegram | None) -> float:
    """Select the documented threshold range from the reported interface version."""
    version_info = getattr(telegram, "BELGIUM_VERSION_INFORMATION", None)
    # eMUCS-P1 2.1.1, tables 8 and 9: 50221 uses 999.99 as deactivated.
    # Preserve the conservative 1.7.1 contract for missing or unknown versions.
    return 999.98 if getattr(version_info, "value", None) == "50221" else 998.0


def supervision_limit(
    telegram: Telegram | None, version: str, phase: int
) -> float | None:
    """Return a live electronic threshold for a valid phase, never a fuse rating."""
    if type(phase) is not int or phase not in (1, 2, 3):
        return None
    if version not in {"5B", "5EONHU"}:
        return None
    register = 1 if version == "5B" else phase
    reading = getattr(telegram, f"FUSE_THRESHOLD_L{register}", None)
    if getattr(reading, "unit", None) != "A":
        return None
    value = positive_number(getattr(reading, "value", None))
    if (
        version == "5B"
        and value is not None
        and value > _belgian_supervision_maximum(telegram)
    ):
        return None
    return value
