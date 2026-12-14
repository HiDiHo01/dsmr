"""Push-based phase utilization diagnostics for applicable current limits."""

from dsmr_parser.objects import Telegram
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DsmrConfigEntry, electricity_meter_id
from .const import DEVICE_NAME_ELECTRICITY, DOMAIN, EVENT_TELEGRAM
from .phase_monitoring import (
    UNKNOWN_SAMPLE,
    PhaseSample,
    complete_topology,
    phase_samples,
    phase_source_attributes,
    registered_monitoring_keys,
)
from .pre_warning import headroom, phase_load


def setup_load_sensors(
    hass: HomeAssistant, entry: DsmrConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    """Discover applicable or registered load entities for this meter."""
    registered = registered_monitoring_keys(hass, entry, "sensor")
    entities: dict[tuple[str, int | None], LoadSensor] = {}

    @callback
    def update(telegram: Telegram | None) -> None:
        samples = phase_samples(entry, telegram)
        complete = complete_topology(entry)
        keys = [
            (key, phase)
            for phase in (1, 2, 3)
            for key in ("phase_load", "available_current")
            if samples.get(phase, UNKNOWN_SAMPLE).limit is not None
            or f"{key}_l{phase}" in registered
        ]
        if (complete and samples and all(s.limit is not None for s in samples.values())
            or "highest_loaded_phase" in registered):
            keys.append(("highest_loaded_phase", None))
        additions = []
        for key in keys:
            if key not in entities:
                entities[key] = LoadSensor(entry, *key)
                additions.append(entities[key])
        for entity in entities.values():
            entity.update_samples(samples, complete)
        if additions:
            add(additions)

    entry.async_on_unload(
        async_dispatcher_connect(hass, EVENT_TELEGRAM.format(entry.entry_id), update)
    )
    update(entry.runtime_data.telegram)


class LoadSensor(SensorEntity):
    """Measure one phase or report the highest relative load for a complete set."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: DsmrConfigEntry, kind: str, phase: int | None) -> None:
        """Set stable identity and presentation metadata for a load diagnostic."""
        self._kind = kind
        self._phase = phase
        self._attr_translation_key = kind if phase is None else f"{kind}_l{phase}"
        serial = electricity_meter_id(entry)
        self._attr_unique_id = f"{serial}_{self._attr_translation_key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)}, name=DEVICE_NAME_ELECTRICITY
        )
        if phase is None:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = ["L1", "L2", "L3"]
        else:
            self._attr_state_class = SensorStateClass.MEASUREMENT
            if kind == "available_current":
                self._attr_device_class = SensorDeviceClass.CURRENT
                self._attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
                self._attr_suggested_display_precision = 0
            else:
                self._attr_native_unit_of_measurement = "%"
                self._attr_suggested_display_precision = 1

    @callback
    def update_samples(
        self, samples: dict[int, PhaseSample], complete: bool | None = None
    ) -> None:
        """Publish relative load or headroom without inventing missing readings."""
        value = None
        if self._phase is None:
            loads = [(phase_load(samples[i]), i) for i in sorted(samples)]
            if (len(samples) == 3 if complete is None else complete) and loads and all(
                load is not None for load, _ in loads
            ):
                value = f"L{max(loads, key=lambda pair: pair[0])[1]}"
            self._attr_extra_state_attributes = phase_source_attributes(samples)
        else:
            sample = samples.get(self._phase, UNKNOWN_SAMPLE)
            self._attr_extra_state_attributes = sample.attributes()
            value = (
                headroom(sample)
                if self._kind == "available_current"
                else phase_load(sample)
            )
        self._attr_native_value = value
        self._attr_available = value is not None
        if self.hass is not None:
            self.async_write_ha_state()
