"""Push-based connectivity and current warnings on the electricity device."""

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
from .const import (
    CONF_SERIAL_ID,
    DEVICE_NAME_ELECTRICITY,
    DOMAIN,
    EVENT_P1_CONNECTIVITY,
    EVENT_TELEGRAM,
)
from .phase_monitoring import (
    UNKNOWN_SAMPLE,
    PhaseSample,
    complete_topology,
    overall,
    phase_samples,
    phase_source_attributes,
    registered_monitoring_keys,
)
from .pre_warning import ACTIVATION, HYSTERESIS, phase_load, pre_warning, thresholds
from .sensor import _current_sum


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DsmrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Subscribe to the existing reader and replay its most recent snapshot."""
    async_add_entities([P1ConnectivitySensor(entry)])
    registered = registered_monitoring_keys(hass, entry, "binary_sensor")
    entities: dict[int | None, CurrentWarning] = {}

    @callback
    def update(telegram: Telegram | None) -> None:
        """Discover applicable or registered warnings and publish one snapshot."""
        samples = phase_samples(entry, telegram)
        additions = []
        for phase in (1, 2, 3):
            key = f"current_limit_exceeded_l{phase}"
            if phase not in entities and (
                samples.get(phase, UNKNOWN_SAMPLE).limit is not None or key in registered
            ):
                entities[phase] = CurrentWarning(entry, phase)
                additions.append(entities[phase])
        if None not in entities and (entities or "current_limit_exceeded" in registered):
            entities[None] = CurrentWarning(entry, None)
            additions.append(entities[None])
        complete = complete_topology(entry)
        for entity in entities.values():
            entity.update_samples(samples, complete)
        if additions:
            async_add_entities(additions)

    entry.async_on_unload(
        async_dispatcher_connect(hass, EVENT_TELEGRAM.format(entry.entry_id), update)
    )
    update(entry.runtime_data.telegram)
    _setup_pre_warnings(hass, entry, async_add_entities, registered)


class P1ConnectivitySensor(BinarySensorEntity):
    """Report recent parser-accepted P1 telegrams, including during failures."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_available = True
    _attr_entity_registry_enabled_default = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "p1_meter_connected"

    def __init__(self, entry: DsmrConfigEntry) -> None:
        """Bind the diagnostic to this entry generation and electricity device."""
        self._entry_id = entry.entry_id
        self._runtime = entry.runtime_data
        serial = entry.data.get(CONF_SERIAL_ID) or entry.entry_id
        self._attr_unique_id = f"{serial}_{self._attr_translation_key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)}, name=DEVICE_NAME_ELECTRICITY
        )

    @property
    def is_on(self) -> bool:
        """Read current liveness even if reception preceded platform setup."""
        return self._runtime.p1_connected

    async def async_added_to_hass(self) -> None:
        """Subscribe only while the entity is registered and enabled."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                EVENT_P1_CONNECTIVITY.format(self._entry_id),
                self._async_connectivity_changed,
            )
        )

    @callback
    def _async_connectivity_changed(self, _connected: bool) -> None:
        """Publish the current entry-owned state after a transition."""
        self.async_write_ha_state()


class CurrentWarning(BinarySensorEntity):
    """An independent phase or overall overload indication."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    _key = "current_limit_exceeded"

    def __init__(self, entry: DsmrConfigEntry, phase: int | None) -> None:
        """Preserve existing entity identity and electricity device association."""
        self.phase = phase
        suffix = "" if phase is None else f"_l{phase}"
        self._attr_translation_key = f"{self._key}{suffix}"
        serial = entry.data.get(CONF_SERIAL_ID) or entry.entry_id
        self._attr_unique_id = f"{serial}_{self._attr_translation_key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)}, name=DEVICE_NAME_ELECTRICITY
        )

    @callback
    def update_samples(
        self, samples: dict[int, PhaseSample], complete: bool | None = None
    ) -> None:
        """Update the warning and diagnostics atomically."""
        if self.phase is not None:
            sample = samples.get(self.phase, UNKNOWN_SAMPLE)
            self._attr_is_on = sample.exceeded
            self._attr_extra_state_attributes = {
                "phase": f"L{self.phase}", **sample.attributes(),
            }
        else:
            self._update_overall(samples, len(samples) == 3 if complete is None else complete)
        self._attr_available = self._attr_is_on is not None
        if self.hass is not None:
            self.async_write_ha_state()

    def _update_overall(self, samples: dict[int, PhaseSample], complete: bool) -> None:
        """Report false only with complete valid comparisons; true wins."""
        currents = [sample.current for sample in samples.values()]
        limits = [sample.limit for sample in samples.values()]
        current = (
            _current_sum(value for value in currents if value is not None)
            if complete and currents and None not in currents else None
        )
        limit = (
            _current_sum(value for value in limits if value is not None)
            if complete and limits and None not in limits else None
        )
        aggregate = current > limit if current is not None and limit is not None else None
        self._attr_is_on = overall([s.exceeded for s in samples.values()] + [aggregate])
        self._attr_extra_state_attributes = {
            "exceeded_phases": [f"L{i}" for i, s in samples.items() if s.exceeded],
            "aggregate_exceeded": aggregate,
            "total_current": current,
            "total_limit": limit,
            "phase_currents": {f"L{i}": s.current for i, s in samples.items()},
            "phase_limits": {f"L{i}": s.limit for i, s in samples.items()},
            **phase_source_attributes(samples),
        }


def _setup_pre_warnings(
    hass: HomeAssistant,
    entry: DsmrConfigEntry,
    add: AddConfigEntryEntitiesCallback,
    registered: set[str],
) -> None:
    """Reset latches on missing inputs or changed effective limits."""
    settings = thresholds(entry.options.get(ACTIVATION, 80), entry.options.get(HYSTERESIS, 5))
    previous: dict[int, bool | None] = {}
    previous_limits: dict[int, float | None] = {}
    entities: dict[int | None, PreWarning] = {}

    @callback
    def update(telegram: Telegram | None) -> None:
        """Update independent phase latches before publishing aggregate state."""
        samples = phase_samples(entry, telegram)
        states = {}
        additions = []
        for phase in (1, 2, 3):
            sample = samples.get(phase, UNKNOWN_SAMPLE)
            load = phase_load(sample)
            prior = previous.get(phase) if previous_limits.get(phase) == sample.limit else None
            previous[phase] = pre_warning(load, prior, *settings) if settings else None
            previous_limits[phase] = sample.limit if load is not None else None
            if phase in samples:
                states[phase] = previous[phase]
            key = f"current_limit_pre_warning_l{phase}"
            if phase not in entities and (sample.limit is not None or key in registered):
                entities[phase] = PreWarning(entry, phase)
                additions.append(entities[phase])
        if None not in entities and (entities or "current_limit_pre_warning" in registered):
            entities[None] = PreWarning(entry, None)
            additions.append(entities[None])
        complete = complete_topology(entry)
        for entity in entities.values():
            entity._update_warning(samples, states, settings, complete)
        if additions:
            add(additions)

    entry.async_on_unload(async_dispatcher_connect(hass, EVENT_TELEGRAM.format(entry.entry_id), update))
    update(entry.runtime_data.telegram)


class PreWarning(CurrentWarning):
    """Report the independently latched warning state of an applicable phase."""

    _key = "current_limit_pre_warning"

    @callback
    def _update_warning(
        self, samples: dict[int, PhaseSample], states: dict[int, bool | None],
        settings: tuple[float, float] | None, complete: bool,
    ) -> None:
        """Expose the current warning and provenance, including incomplete states."""
        self._attr_is_on = (
            overall(list(states.values()) + ([] if complete else [None]))
            if self.phase is None else states.get(self.phase)
        )
        self._attr_available = self._attr_is_on is not None
        attributes: dict[str, object] = {
            "activation_threshold": settings[0] if settings else None,
            "reset_threshold": settings[0] - settings[1] if settings else None,
        }
        if self.phase is not None:
            sample = samples.get(self.phase, UNKNOWN_SAMPLE)
            attributes.update(sample.attributes())
            attributes.update(phase=f"L{self.phase}", load=phase_load(sample))
        else:
            attributes.update(phase_source_attributes(samples))
        self._attr_extra_state_attributes = attributes
        if self.hass is not None:
            self.async_write_ha_state()
