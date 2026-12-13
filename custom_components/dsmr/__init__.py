"""The dsmr component."""

from __future__ import annotations

from asyncio import CancelledError, Task
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from dsmr_parser.objects import Telegram
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntry

from .const import (
    CONF_DSMR_VERSION,
    CONF_SERIAL_ID,
    DEVICE_NAME_ELECTRICITY,
    DEVICE_NAME_GAS,
    DOMAIN,
    PLATFORMS,
)
from .physical_connection import PhysicalConnection, configured_connection


@dataclass
class DsmrState:
    """State of integration."""

    observed_phases: set[int] = field(default_factory=set)
    monitoring_channels: set[int] = field(default_factory=set)
    physical_connection: PhysicalConnection | None = None
    task: Task | None = None
    telegram: Telegram | None = None
    p1_connected: bool = False


type DsmrConfigEntry = ConfigEntry[DsmrState]


def electricity_meter_id(entry: ConfigEntry) -> str:
    """Use one electricity device and entity prefix even without a serial."""
    return entry.data.get(CONF_SERIAL_ID) or entry.entry_id


def _device_is_exclusively_owned(device: DeviceEntry, entry: ConfigEntry) -> bool:
    """Check device ownership without using deprecated APIs on modern Core."""
    if hasattr(device, "config_entry_id"):
        return device.config_entry_id == entry.entry_id

    # Legacy Core (e.g. 2026.7) exposes only the set of owning entries.
    # Remove this branch when the supported baseline guarantees config_entry_id.
    return device.config_entries == {entry.entry_id}


def _is_electricity_record(item: er.RegistryEntry, entry: ConfigEntry) -> bool:
    """Recognize legacy and current electricity IDs, excluding M-Bus channels."""
    suffix = item.unique_id.removeprefix(entry.entry_id)
    return (
        item.config_entry_id == entry.entry_id
        and item.platform == DOMAIN
        and item.domain in {"sensor", "binary_sensor"}
        and suffix.startswith("_")
        and not suffix[1:].isdigit()
        and item.translation_key
        not in {"gas_meter_reading", "heat_meter_reading", "water_meter_reading"}
    )


@callback
def _async_move_electricity_record(
    registry: er.EntityRegistry,
    item: er.RegistryEntry,
    entry_id: str,
    source: DeviceEntry,
    target: DeviceEntry,
) -> None:
    """Keep effective preferences when moving a reading to the fallback meter."""
    updates: dict[str, Any] = {}
    if not item.unique_id.startswith(entry_id):
        new_id = f"{entry_id}{item.unique_id}"
        if registry.async_get_entity_id(item.domain, DOMAIN, new_id) is not None:
            return
        updates["new_unique_id"] = new_id

    if source.id != target.id:
        updates["device_id"] = target.id
        if item.area_id is None and source.area_id and source.area_id != target.area_id:
            updates["area_id"] = source.area_id
        # Core recalculates DEVICE from the destination. Keep the original
        # choice on this entity without disabling unrelated target entities.
        if item.disabled_by is er.RegistryEntryDisabler.DEVICE and not target.disabled:
            updates["disabled_by"] = (
                er.RegistryEntryDisabler.INTEGRATION
                if source.disabled_by is dr.DeviceEntryDisabler.INTEGRATION
                else er.RegistryEntryDisabler.USER
            )
    if updates:
        registry.async_update_entity(item.entity_id, **updates)


@callback
def _async_migrate_blank_serial(hass: HomeAssistant, entry: DsmrConfigEntry) -> None:
    """Reuse the original meter or reunite a split meter on the existing fallback."""
    devices = dr.async_get(hass)
    owned = dr.async_entries_for_config_entry(devices, entry.entry_id)
    source = next((item for item in owned if item.identifiers == {(DOMAIN, "")}), None)
    if source is None:
        return

    registry = er.async_get(hass)
    attached = er.async_entries_for_device(
        registry, source.id, include_disabled_entities=True
    )
    electricity = [item for item in attached if _is_electricity_record(item, entry)]
    if not electricity:
        return

    # Legacy devices can have several owners. Move only this entry's records
    # and reserve device-level changes for an exclusively owned source.
    exclusive = _device_is_exclusively_owned(source, entry)
    fallback = (DOMAIN, entry.entry_id)
    target = next((item for item in owned if fallback in item.identifiers), None)
    if target is None:
        if exclusive and len(electricity) == len(attached):
            devices.async_update_device(source.id, new_identifiers={fallback})
            target = source
        else:
            # Keep unrelated channels on their original device, even when disabled.
            target = devices.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={fallback},
                name=DEVICE_NAME_ELECTRICITY,
            )
    for item in electricity:
        _async_move_electricity_record(registry, item, entry.entry_id, source, target)

    # Only retire an uncustomized, empty duplicate after moving all its records.
    if (
        exclusive
        and target.id != source.id
        and not (
            source.name_by_user or source.area_id or source.labels or source.disabled_by
        )
        and not er.async_entries_for_device(
            registry, source.id, include_disabled_entities=True
        )
    ):
        devices.async_remove_device(source.id)


async def async_setup_entry(hass: HomeAssistant, entry: DsmrConfigEntry) -> bool:
    """Set up DSMR from a config entry."""

    @callback
    def _async_migrate_entity_entry(
        entity_entry: er.RegistryEntry,
    ) -> dict[str, Any] | None:
        """Migrate DSMR entity entry."""
        return async_migrate_entity_entry(entry, entity_entry)

    await er.async_migrate_entries(hass, entry.entry_id, _async_migrate_entity_entry)
    if entry.data.get(CONF_SERIAL_ID) == "":
        _async_migrate_blank_serial(hass, entry)

    entry.runtime_data = DsmrState(
        physical_connection=configured_connection(entry.options)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_update_options))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: DsmrConfigEntry) -> bool:
    """Unload a config entry."""

    # Cancel the reconnect task
    if task := entry.runtime_data.task:
        task.cancel()
        with suppress(CancelledError):
            await task

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_update_options(hass: HomeAssistant, entry: DsmrConfigEntry) -> None:
    """Update options."""
    await hass.config_entries.async_reload(entry.entry_id)


@callback
def async_migrate_entity_entry(
    config_entry: ConfigEntry, entity_entry: er.RegistryEntry
) -> dict[str, Any] | None:
    """Migrate DSMR entity entries.

    - Migrates unique ID for sensors based on entity description name to key.
    """

    # Replace names with keys in unique ID
    for old, new in (
        ("Power_Consumption", "current_electricity_usage"),
        ("Power_Production", "current_electricity_delivery"),
        ("Power_Tariff", "electricity_active_tariff"),
        ("Energy_Consumption_(tarif_1)", "electricity_used_tariff_1"),
        ("Energy_Consumption_(tarif_2)", "electricity_used_tariff_2"),
        ("Energy_Production_(tarif_1)", "electricity_delivered_tariff_1"),
        ("Energy_Production_(tarif_2)", "electricity_delivered_tariff_2"),
        ("Power_Consumption_Phase_L1", "instantaneous_active_power_l1_positive"),
        ("Power_Consumption_Phase_L3", "instantaneous_active_power_l3_positive"),
        ("Power_Consumption_Phase_L2", "instantaneous_active_power_l2_positive"),
        ("Power_Production_Phase_L1", "instantaneous_active_power_l1_negative"),
        ("Power_Production_Phase_L2", "instantaneous_active_power_l2_negative"),
        ("Power_Production_Phase_L3", "instantaneous_active_power_l3_negative"),
        ("Short_Power_Failure_Count", "short_power_failure_count"),
        ("Long_Power_Failure_Count", "long_power_failure_count"),
        ("Voltage_Sags_Phase_L1", "voltage_sag_l1_count"),
        ("Voltage_Sags_Phase_L2", "voltage_sag_l2_count"),
        ("Voltage_Sags_Phase_L3", "voltage_sag_l3_count"),
        ("Voltage_Swells_Phase_L1", "voltage_swell_l1_count"),
        ("Voltage_Swells_Phase_L2", "voltage_swell_l2_count"),
        ("Voltage_Swells_Phase_L3", "voltage_swell_l3_count"),
        ("Voltage_Phase_L1", "instantaneous_voltage_l1"),
        ("Voltage_Phase_L2", "instantaneous_voltage_l2"),
        ("Voltage_Phase_L3", "instantaneous_voltage_l3"),
        ("Current_Phase_L1", "instantaneous_current_l1"),
        ("Current_Phase_L2", "instantaneous_current_l2"),
        ("Current_Phase_L3", "instantaneous_current_l3"),
        ("Max_power_per_phase", "belgium_max_power_per_phase"),
        ("Max_current_per_phase", "belgium_max_current_per_phase"),
        ("Energy_Consumption_(total)", "electricity_imported_total"),
        ("Energy_Production_(total)", "electricity_exported_total"),
    ):
        if entity_entry.unique_id.endswith(old):
            return {"new_unique_id": entity_entry.unique_id.replace(old, new)}

    # Replace unique ID for gas sensors, based on DSMR version
    old = "Gas_Consumption"
    if entity_entry.unique_id.endswith(old):
        dsmr_version = config_entry.data[CONF_DSMR_VERSION]
        if dsmr_version in {"4", "5", "5L"}:
            return {
                "new_unique_id": entity_entry.unique_id.replace(
                    old, "hourly_gas_meter_reading"
                )
            }
        if dsmr_version == "5B":
            return {
                "new_unique_id": entity_entry.unique_id.replace(
                    old, "belgium_5min_gas_meter_reading"
                )
            }
        if dsmr_version == "2.2":
            return {
                "new_unique_id": entity_entry.unique_id.replace(
                    old, "gas_meter_reading"
                )
            }

    # No migration needed
    return None


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: DsmrConfigEntry,
    device_entry: DeviceEntry,
) -> bool:
    """Allow users to remove a gas meter device from Home Assistant."""
    return device_entry.name == DEVICE_NAME_GAS
