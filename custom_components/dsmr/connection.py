"""Validated electrical connection settings and live meter limits."""

import math
from dataclasses import dataclass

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


def supervision_limit(telegram: Telegram | None, version: str, phase: int) -> float | None:
    """Return the electronic supervision threshold in A for its supported variant."""
    if version not in {"5B", "5EONHU"}:
        return None
    register = 1 if version == "5B" else phase
    reading = getattr(telegram, f"FUSE_THRESHOLD_L{register}", None)
    if getattr(reading, "unit", None) != "A":
        return None
    value = positive_number(getattr(reading, "value", None))
    if version == "5B" and value is not None and value > 998:
        return None
    return value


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

    @property
    def load(self) -> float | None:
        """Return unrounded utilization, including overload above 100%."""
        if self.current is None or self.limit is None:
            return None
        value = self.current / self.limit * 100
        return value if math.isfinite(value) else None

    @property
    def headroom(self) -> float | None:
        if self.current is None or self.limit is None:
            return None
        return max(0.0, self.limit - self.current)


def overall(states: list[bool | None]) -> bool | None:
    """An affirmative observation outweighs incomplete measurements."""
    if True in states:
        return True
    return False if states and None not in states else None

ACTIVATION = "pre_warning_threshold"
HYSTERESIS = "pre_warning_hysteresis"


def thresholds(activation: object, hysteresis: object) -> tuple[float, float] | None:
    """Validate the activation percentage and reset band."""
    high = positive_number(activation)
    if isinstance(hysteresis, bool) or high is None or high > 100:
        return None
    try:
        band = float(hysteresis)
    except (TypeError, ValueError, OverflowError):
        return None
    return (high, band) if 0 <= band < high else None


def pre_warning(load: float | None, previous: bool | None, high: float, band: float) -> bool | None:
    """Reset on unknown data and retain an active state at the reset boundary."""
    if load is None:
        return None
    return load >= (high - band if previous else high)
