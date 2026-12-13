"""Push-based effective monitoring limit diagnostics for each applicable phase."""

from dsmr_parser.objects import Telegram
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DsmrConfigEntry
from .const import CONF_DSMR_VERSION, CONF_SERIAL_ID, DEVICE_NAME_ELECTRICITY, DOMAIN
from .effective_limit import EffectiveLimit, resolve_effective_limit
from .physical_connection import configured_connection


class EffectiveLimitMonitor:
    """Discover and update effective limits independently of measured current."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DsmrConfigEntry,
        add: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Restore existing registry identities and publish configured limits."""
        self._entry = entry
        self._add = add
        self._physical = configured_connection(entry.options)
        self._serial = entry.data[CONF_SERIAL_ID]
        if self._serial is None:
            self._serial = entry.entry_id
        self._entities: dict[int, EffectiveLimitSensor] = {}
        registered = {
            item.unique_id
            for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
            if item.domain == "sensor" and item.platform == DOMAIN
        }
        self._registered = registered
        self.update(None)

    @callback
    def update(self, telegram: Telegram | None) -> None:
        """Resolve from the accepted snapshot, dropping invalid electronic data."""
        # Import lazily because phase monitoring uses the sensor platform's
        # validated RMS reader; the monitor itself is imported by that platform.
        from .phase_monitoring import monitoring_phases

        evidence = monitoring_phases(self._entry, telegram)
        additions = []
        for phase in (1, 2, 3):
            limit = resolve_effective_limit(
                self._physical,
                telegram,
                self._entry.data[CONF_DSMR_VERSION],
                phase,
                evidence,
            )
            entity = self._entities.get(phase)
            if entity is None:
                key = f"effective_current_limit_l{phase}"
                if limit is None and f"{self._serial}_{key}" not in self._registered:
                    continue
                entity = self._entities[phase] = EffectiveLimitSensor(self._serial, key)
                additions.append(entity)
            entity.update_limit(limit)
        if additions:
            self._add(additions)


class EffectiveLimitSensor(SensorEntity):
    """Expose an informational limit, never a measured current or fuse capacity."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE

    def __init__(self, serial: str, key: str) -> None:
        """Associate the diagnostic with the existing electricity meter."""
        self._attr_unique_id = f"{serial}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)}, name=DEVICE_NAME_ELECTRICITY
        )
        self._limit: EffectiveLimit | None = None

    @property
    def native_value(self) -> float | None:
        """Return the unrounded applicable monitoring limit."""
        return self._limit.value if self._limit is not None else None

    @property
    def available(self) -> bool:
        """Require at least one currently applicable source."""
        return self._limit is not None

    @property
    def suggested_display_precision(self) -> int | None:
        """Suggest integer display only for whole-ampere values."""
        value = self.native_value
        return 0 if value is not None and value.is_integer() else None

    @property
    def extra_state_attributes(self) -> dict[str, str | float | None]:
        """Expose current contributions and provenance without stale attributes."""
        if self._limit is None:
            return {}
        return {
            "source": self._limit.source,
            "limiting_source": self._limit.limiting_source,
            "physical_rating": self._limit.physical_rating,
            "physical_source": self._limit.physical_source,
            "electronic_threshold": self._limit.electronic_threshold,
        }

    @callback
    def update_limit(self, limit: EffectiveLimit | None) -> None:
        """Publish changes including source changes at an unchanged value."""
        if limit == self._limit:
            return
        self._limit = limit
        if self.hass is not None:
            self.async_write_ha_state()
