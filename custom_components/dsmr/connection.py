"""Validated electrical connection settings and live meter limits."""

import math

from dsmr_parser.objects import Telegram

MANUAL_LIMIT = "max_current_per_phase"


def positive_number(raw: object) -> float | None:
    """Return a finite positive number, preserving fractional values."""
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def phase_limit(
    telegram: Telegram | None, version: str, manual: object, phase: int
) -> tuple[float | None, str | None]:
    """Prefer a live, applicable meter limit over the configured fallback."""
    if version in {"5B", "5EONHU"}:
        register = 1 if version == "5B" else phase
        reading = getattr(telegram, f"FUSE_THRESHOLD_L{register}", None)
        if getattr(reading, "unit", None) == "A":
            value = positive_number(getattr(reading, "value", None))
            if value is not None and (version != "5B" or value <= 998):
                return value, "meter"
    value = positive_number(manual)
    return (value, "manual") if value is not None else (None, None)
