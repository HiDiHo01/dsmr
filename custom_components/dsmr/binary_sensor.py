"""Push-based current warnings on the existing electricity device."""

from dsmr_parser.objects import Telegram
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DsmrConfigEntry
from .connection import (
    ACTIVATION,
    HYSTERESIS,
    PhaseSample,
    overall,
    pre_warning,
    thresholds,
    total_limit,
)
from .const import (
    CONF_SERIAL_ID,
    DEVICE_NAME_ELECTRICITY,
    DOMAIN,
    EVENT_TELEGRAM,
)
from .sensor import _current_sum, phase_samples


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DsmrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Subscribe to the existing reader and replay its most recent snapshot."""
    entities = []
    discovered: set[int] = set()
    settings = thresholds(entry.options.get(ACTIVATION, 80), entry.options.get(HYSTERESIS, 5))
    early = []
    previous: dict[int, bool | None] = {}

    @callback
    def update(telegram: Telegram | None) -> None:
        samples = phase_samples(entry, telegram)
        new = sorted(i for i, sample in samples.items() if sample.limit is not None and i not in discovered)
        discovered.update(new)
        additions = [CurrentWarning(entry, i) for i in new]
        if additions and not entities:
            additions.append(CurrentWarning(entry, None))
        entities.extend(additions)
        extra = [PreWarning(entry, i) for i in new]
        if extra and not early:
            extra.append(PreWarning(entry, None))
        early.extend(extra)
        additions.extend(extra)
        if additions:
            async_add_entities(additions)
        for phase, sample in samples.items():
            previous[phase] = pre_warning(sample.load, previous.get(phase), *settings) if settings else None
        for entity in early:
            entity._update_warning(samples, previous, settings)
        for entity in entities:
            entity.update_samples(samples)

    entry.async_on_unload(
        async_dispatcher_connect(hass, EVENT_TELEGRAM.format(entry.entry_id), update)
    )
    update(entry.runtime_data.telegram)


class CurrentWarning(BinarySensorEntity):
    """An independent phase or overall overload indication."""

    _key = "current_limit_exceeded"
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: DsmrConfigEntry, phase: int | None) -> None:
        self.phase = phase
        suffix = "" if phase is None else f"_l{phase}"
        self._attr_translation_key = f"{self._key}{suffix}"
        serial = entry.data.get(CONF_SERIAL_ID) or entry.entry_id
        self._attr_unique_id = f"{serial}_{self._attr_translation_key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)}, name=DEVICE_NAME_ELECTRICITY
        )

    @callback
    def update_samples(self, samples: dict[int, PhaseSample]) -> None:
        """Update the warning and diagnostics atomically."""
        if self.phase is not None:
            sample = samples[self.phase]
            self._attr_is_on = sample.exceeded
            self._attr_extra_state_attributes = {
                "phase": f"L{self.phase}",
                "current": sample.current,
                "current_limit": sample.limit,
                "limit_source": sample.source,
            }
        else:
            currents = [s.current for s in samples.values()]
            current = (
                _current_sum(c for c in currents if c is not None)
                if len(currents) == 3 and None not in currents
                else None
            )
            limit = total_limit([s.limit for s in samples.values()]) if len(samples) == 3 else None
            aggregate = (
                current > limit if current is not None and limit is not None else None
            )
            self._attr_is_on = overall([s.exceeded for s in samples.values()] + [aggregate] + ([None] if len(samples) < 3 else []))
            self._attr_extra_state_attributes = {
                "exceeded_phases": [f"L{i}" for i, s in samples.items() if s.exceeded],
                "aggregate_exceeded": aggregate,
                "total_current": current,
                "total_limit": limit,
                "phase_currents": {f"L{i}": s.current for i, s in samples.items()},
                "phase_limits": {f"L{i}": s.limit for i, s in samples.items()},
            }
        self._attr_available = self._attr_is_on is not None
        if self.hass is not None:
            self.async_write_ha_state()

class PreWarning(CurrentWarning):
    """Report the independently latched warning state of an installed phase."""

    _key = "current_limit_pre_warning"

    @callback
    def _update_warning(self, samples: dict[int, PhaseSample], states: dict[int, bool | None],
                       settings: tuple[float, float] | None) -> None:
        self._attr_is_on = overall(list(states.values()) + ([None] if len(states) < 3 else [])) if self.phase is None else states[self.phase]
        self._attr_available = self._attr_is_on is not None
        attributes = {
            "activation_threshold": settings[0] if settings else None,
            "reset_threshold": settings[0] - settings[1] if settings else None,
        }
        if self.phase is not None:
            sample = samples[self.phase]
            attributes.update(current=sample.current, current_limit=sample.limit, load=sample.load)
        self._attr_extra_state_attributes = attributes
        if self.hass is not None:
            self.async_write_ha_state()
