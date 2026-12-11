"""Validated electrical connection settings and live meter limits."""

import math
from dataclasses import dataclass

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


INSTALLED_PHASES = "installed_phase_count"


def installed_phases(raw: object) -> tuple[int, ...]:
    """Return the explicitly configured consecutive phases beginning at L1."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw not in (1, 2, 3):
        return ()
    return tuple(range(1, raw + 1))


def total_limit(limits: list[float | None]) -> float | None:
    """Add complete positive limits without rounding."""
    if not limits or any(value is None for value in limits):
        return None
    return positive_number(sum(value for value in limits if value is not None))


@dataclass(frozen=True)
class PhaseSample:
    """Values from one telegram and its active configuration."""

    current: float | None
    limit: float | None
    source: str | None

    @property
    def exceeded(self) -> bool | None:
        if self.current is None or self.limit is None:
            return None
        return self.current > self.limit


def overall(states: list[bool | None]) -> bool | None:
    """An affirmative observation outweighs incomplete measurements."""
    if True in states:
        return True
    return False if states and None not in states else None
