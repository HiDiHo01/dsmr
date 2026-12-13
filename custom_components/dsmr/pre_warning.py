"""Options and hysteresis for hysteretic current pre-warnings."""

import math

from .connection import positive_number
from .phase_monitoring import PhaseSample


def phase_load(sample: PhaseSample) -> float | None:
    """Return the unrounded percentage of the applicable monitoring limit."""
    if sample.current is None or sample.limit is None:
        return None
    value = sample.current / sample.limit * 100
    return value if math.isfinite(value) else None


def headroom(sample: PhaseSample) -> float | None:
    """Return the nonnegative difference in amperes."""
    if sample.current is None or sample.limit is None:
        return None
    return max(0.0, sample.limit - sample.current)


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


def pre_warning(
    load: float | None, previous: bool | None, high: float, band: float
) -> bool | None:
    """Reset on unknown data and retain an active state at the reset boundary."""
    if load is None:
        return None
    return load >= (high - band if previous else high)
