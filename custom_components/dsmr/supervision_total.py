"""Aggregate live electronic supervision for confirmed installed phases."""

from collections.abc import Iterable

from dsmr_parser.objects import Telegram
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory, UnitOfElectricCurrent
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DsmrConfigEntry
from .connection import positive_number, supervision_limit
from .const import CONF_DSMR_VERSION, CONF_SERIAL_ID, DEVICE_NAME_ELECTRICITY, DOMAIN


def total_limit(limits: Iterable[float | None]) -> float | None:
    """Sum a complete set of three live electronic supervision thresholds."""
    values = tuple(limits)
    if len(values) != 3 or any(value is None for value in values):
        return None
    return positive_number(sum(value for value in values if value is not None))


class SupervisionMonitor:
    """Discover once and publish transitions from the sensor platform's reader."""

    def __init__(
        self, entry: DsmrConfigEntry, add: AddConfigEntryEntitiesCallback
    ) -> None:
        self._entry = entry
        self._add = add
        self._entity: SupervisionTotal | None = None

    @callback
    def update(self, telegram: Telegram | None) -> None:
        if len(self._entry.runtime_data.observed_phases) != 3:
            return
        limits = {
            f"L{i}": supervision_limit(telegram, self._entry.data[CONF_DSMR_VERSION], i)
            for i in (1, 2, 3)
        }
        total = total_limit(limits.values())
        if self._entity is None:
            if total is None:
                return
            self._entity = SupervisionTotal(self._entry)
            self._entity.update_limits(total, limits)
            self._add([self._entity])
        else:
            self._entity.update_limits(total, limits)


class SupervisionTotal(SensorEntity):
    """Sum of meter supervision settings on the existing electricity device."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "supervision_current_total"
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_suggested_display_precision = 0

    def __init__(self, entry: DsmrConfigEntry) -> None:
        serial = entry.data[CONF_SERIAL_ID] or entry.entry_id
        self._attr_unique_id = f"{serial}_supervision_current_total"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)}, name=DEVICE_NAME_ELECTRICITY
        )

    @callback
    def update_limits(
        self, total: float | None, limits: dict[str, float | None]
    ) -> None:
        self._attr_native_value = total
        self._attr_available = total is not None
        self._attr_extra_state_attributes = {
            "phase_limits": limits,
            "limit_source": "meter_supervision",
        }
        if self.hass is not None:
            self.async_write_ha_state()
