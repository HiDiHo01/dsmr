"""Shared measured currents and meter supervision from one telegram."""

from dataclasses import dataclass

from dsmr_parser.objects import Telegram

from . import DsmrConfigEntry, sensor
from .connection import supervision_limit
from .const import CONF_DSMR_VERSION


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


def phase_samples(
    entry: DsmrConfigEntry, telegram: Telegram | None
) -> dict[int, PhaseSample]:
    """Build one snapshot for every configured phase, including unknown readings."""
    version = entry.data[CONF_DSMR_VERSION]
    samples = {}
    for i in sorted(entry.runtime_data.observed_phases):
        limit = supervision_limit(telegram, version, i)
        current = sensor.measured_current(telegram, version, i)
        samples[i] = PhaseSample(current, limit, "meter_supervision" if limit else None)
    return samples
