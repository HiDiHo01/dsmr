"""Static connection diagnostics independent of the P1 reader."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from . import DsmrConfigEntry
from .const import CONF_SERIAL_ID, DEVICE_NAME_ELECTRICITY, DOMAIN
from .physical_connection import PHASES, PhysicalConnection

_PHASE_KEYS = {f"main_fuse_rating_{phase.lower()}": phase for phase in PHASES}
_STATIC_KEYS = (
    "configured_phase_count",
    *_PHASE_KEYS,
    "main_fuse_configuration",
    "main_fuse_rating_total",
)


def _connection_value(
    connection: PhysicalConnection | None, key: str
) -> StateType:
    """Return a static value only for a valid applicable configuration."""
    if connection is None:
        return None
    if key == "configured_phase_count":
        return len(connection.phases)
    if key == "main_fuse_rating_total":
        return connection.total
    if key == "main_fuse_configuration":
        # Compact float representation keeps even extreme valid ratings below
        # Home Assistant's 255-character state limit, without rounding.
        return ", ".join(
            f"{phase} {str(rating).removesuffix('.0')} A"
            for phase, rating in connection.ratings
        )
    return dict(connection.ratings).get(_PHASE_KEYS[key])


def setup_physical_connection_sensors(
    hass: HomeAssistant,
    entry: DsmrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Discover configured and previously registered static sensors on setup."""
    serial = entry.data[CONF_SERIAL_ID]
    if serial is None:
        serial = entry.entry_id
    connection = entry.runtime_data.physical_connection
    registry = er.async_get(hass)
    registered = {
        item.unique_id
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
        if item.domain == "sensor" and item.platform == DOMAIN
    }
    entities = []
    for key in _STATIC_KEYS:
        value = _connection_value(connection, key)
        if value is not None or f"{serial}_{key}" in registered:
            entities.append(PhysicalConnectionSensor(serial, key, value, connection))
    if entities:
        async_add_entities(entities)


class PhysicalConnectionSensor(SensorEntity):
    """Expose saved connection metadata rather than a meter measurement."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        serial: str,
        key: str,
        value: StateType,
        connection: PhysicalConnection | None,
    ) -> None:
        """Publish the immutable configuration snapshot for this entry lifecycle."""
        self._attr_unique_id = f"{serial}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)}, name=DEVICE_NAME_ELECTRICITY
        )
        self._attr_native_value = value
        self._attr_available = value is not None
        if key in _PHASE_KEYS or key == "main_fuse_rating_total":
            self._attr_device_class = SensorDeviceClass.CURRENT
            self._attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
            if key == "main_fuse_rating_total":
                self._attr_icon = "mdi:fuse"
            if isinstance(value, float) and value.is_integer():
                self._attr_suggested_display_precision = 0
        elif key == "configured_phase_count":
            self._attr_suggested_display_precision = 0
            self._attr_icon = "mdi:transmission-tower"
        else:
            self._attr_icon = "mdi:current-ac"
        if value is not None and connection is not None:
            self._attr_extra_state_attributes = {"source": connection.source}
            if key == "main_fuse_rating_total":
                self._attr_extra_state_attributes.update(
                    installed_phase_count=len(connection.phases),
                    phase_ratings=dict(connection.ratings),
                )
