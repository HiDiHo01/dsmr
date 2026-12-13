"""Shared native RMS currents and applicable monitoring limits."""

from dataclasses import dataclass

from dsmr_parser.objects import Telegram
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import DsmrConfigEntry, sensor
from .connection import supervision_limit
from .const import CONF_DSMR_VERSION, CONF_SERIAL_ID, DOMAIN
from .effective_limit import EffectiveLimit, resolve_effective_limit


@dataclass(frozen=True)
class PhaseSample:
    """Values from one accepted telegram and its confirmed configuration."""

    current: float | None
    limit: float | None
    source: str | None
    effective: EffectiveLimit | None = None

    @property
    def exceeded(self) -> bool | None:
        """Return strict exceedance only when both inputs are valid."""
        if self.current is None or self.limit is None:
            return None
        return self.current > self.limit

    def attributes(self) -> dict[str, float | str | None]:
        """Expose current, limit and the provenance of the applicable sources."""
        return {
            "current": self.current,
            "current_limit": self.limit,
            "limit_source": self.source,
            "limiting_source": self.effective.limiting_source if self.effective else None,
            "physical_source": self.effective.physical_source if self.effective else None,
            "physical_rating": self.effective.physical_rating if self.effective else None,
            "electronic_threshold": self.effective.electronic_threshold if self.effective else None,
        }


UNKNOWN_SAMPLE = PhaseSample(None, None, None)


def overall(states: list[bool | None]) -> bool | None:
    """An affirmative observation outweighs incomplete measurements."""
    if True in states:
        return True
    return False if states and None not in states else None


def update_monitoring_evidence(
    entry: DsmrConfigEntry, telegram: Telegram | None
) -> None:
    """Track channel evidence once per accepted snapshot, never cache readings."""
    channels = entry.runtime_data.monitoring_channels
    if telegram is None:
        channels.clear()
        return
    version = entry.data[CONF_DSMR_VERSION]
    if version not in {"5B", "5EONHU"}:
        return
    for phase in (1, 2, 3):
        current = sensor.measured_current(telegram, version, phase)
        if current is None:
            continue
        if version == "5EONHU":
            if supervision_limit(telegram, version, phase) is not None:
                channels.add(phase)
            continue
        # A Belgian shared threshold does not identify an idle channel.
        # Positive voltage proves channel evidence, not installed topology.
        voltage = sensor._current_reading(
            telegram, f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1}
        )
        if current > 0 or voltage:
            channels.add(phase)


def monitoring_phases(entry: DsmrConfigEntry) -> set[int]:
    """Combine independent monitoring evidence and positive-current history."""
    return entry.runtime_data.observed_phases | entry.runtime_data.monitoring_channels


def complete_topology(entry: DsmrConfigEntry) -> bool:
    """Require confirmed labels or all three historically current-carrying phases."""
    physical = entry.runtime_data.physical_connection
    observed = entry.runtime_data.observed_phases
    if physical is None:
        return observed == {1, 2, 3}
    configured = {int(label[1]) for label in physical.phases}
    # A positive RMS reading on an explicitly excluded phase contradicts
    # the configured topology. Never report the whole connection as safe.
    return observed.issubset(configured)


def phase_samples(
    entry: DsmrConfigEntry, telegram: Telegram | None
) -> dict[int, PhaseSample]:
    """Build applicable samples, retaining missing readings for confirmed phases."""
    version = entry.data[CONF_DSMR_VERSION]
    physical = entry.runtime_data.physical_connection
    evidence = monitoring_phases(entry)
    phases = (
        {int(label[1]) for label in physical.phases}
        if physical is not None else evidence
    )
    samples = {}
    for phase in sorted(phases):
        effective = resolve_effective_limit(physical, telegram, version, phase, evidence)
        samples[phase] = PhaseSample(
            sensor.measured_current(telegram, version, phase),
            effective.value if effective else None,
            effective.source if effective else None,
            effective,
        )
    return samples


def registered_monitoring_keys(
    hass: HomeAssistant, entry: DsmrConfigEntry, domain: str
) -> set[str]:
    """Restore only identities belonging to the current meter and platform."""
    serial = entry.data.get(CONF_SERIAL_ID) or entry.entry_id
    prefix = f"{serial}_"
    return {
        item.unique_id.removeprefix(prefix)
        for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if item.domain == domain and item.platform == DOMAIN
        and item.unique_id.startswith(prefix)
    }


def phase_source_attributes(
    samples: dict[int, PhaseSample],
) -> dict[str, dict[str, str | None]]:
    """Expose source provenance for all applicable phases in aggregate entities."""
    return {
        "phase_limit_sources": {f"L{i}": sample.source for i, sample in samples.items()},
        "phase_limiting_sources": {
            f"L{i}": sample.effective.limiting_source if sample.effective else None
            for i, sample in samples.items()
        },
        "phase_physical_sources": {
            f"L{i}": sample.effective.physical_source if sample.effective else None
            for i, sample in samples.items()
        },
    }
