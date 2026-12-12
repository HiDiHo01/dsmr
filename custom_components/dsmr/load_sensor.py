"""Push-based phase utilization diagnostics for supported meter supervision."""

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

from . import DsmrConfigEntry
from .const import CONF_SERIAL_ID, DEVICE_NAME_ELECTRICITY, DOMAIN, EVENT_TELEGRAM
from .phase_monitoring import PhaseSample, phase_samples
from .pre_warning import headroom, phase_load


def setup_load_sensors(
    hass: HomeAssistant, entry: DsmrConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    """Discover load entities only after receiving the relevant supervision threshold."""
    entities: dict[tuple[str, int | None], LoadSensor] = {}

    @callback
    def update(telegram: Telegram | None) -> None:
        samples = phase_samples(entry, telegram)
        phases = [i for i, value in samples.items() if value.limit is not None]
        keys = [(key, i) for i in phases for key in ("phase_load", "available_current")]
        if len(phases) == 3:
            keys.append(("highest_loaded_phase", None))
        additions = []
        for key in keys:
            if key not in entities:
                entities[key] = LoadSensor(entry, *key)
                additions.append(entities[key])
        for entity in entities.values():
            entity.update_samples(samples)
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
        self._kind = kind
        self._phase = phase
        self._attr_translation_key = kind if phase is None else f"{kind}_l{phase}"
        serial = entry.data[CONF_SERIAL_ID] or entry.entry_id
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
                self._attr_suggested_display_precision = 3
            else:
                self._attr_native_unit_of_measurement = "%"
                self._attr_suggested_display_precision = 1

    @callback
    def update_samples(self, samples: dict[int, PhaseSample]) -> None:
        value = None
        if self._phase is None:
            loads = [(phase_load(samples[i]), i) for i in sorted(samples)]
            if len(loads) == 3 and all(load is not None for load, _ in loads):
                value = f"L{max(loads, key=lambda pair: pair[0])[1]}"
        elif (sample := samples.get(self._phase)) is not None:
            value = (
                headroom(sample)
                if self._kind == "available_current"
                else phase_load(sample)
            )
        self._attr_native_value = value
        self._attr_available = value is not None
        if self.hass is not None:
            self.async_write_ha_state()
