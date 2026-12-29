"""Support for Dutch Smart Meter (also known as Smartmeter or P1 port)."""

from __future__ import annotations

import asyncio
import math
from asyncio import CancelledError
from collections.abc import Callable, Generator, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal
from enum import IntEnum
from functools import partial

import serial
from dsmr_parser.clients.protocol import create_dsmr_reader, create_tcp_dsmr_reader
from dsmr_parser.clients.rfxtrx_protocol import (
    create_rfxtrx_dsmr_reader,
    create_rfxtrx_tcp_dsmr_reader,
)
from dsmr_parser.objects import DSMRObject, MbusDevice, Telegram
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_PROTOCOL,
    EVENT_HOMEASSISTANT_STOP,
    EntityCategory,
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfVolume,
)
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import Throttle

from . import (
    DsmrConfigEntry,
    _device_is_exclusively_owned,
    connection,
    electricity_meter_id,
)
from .connectivity import TelegramWatchdog, has_telegram_data
from .const import (
    CONF_DSMR_VERSION,
    CONF_SERIAL_ID,
    CONF_SERIAL_ID_GAS,
    CONF_TIME_BETWEEN_UPDATE,
    DEFAULT_PRECISION,
    DEFAULT_RECONNECT_INTERVAL,
    DEFAULT_TIME_BETWEEN_UPDATE,
    DEVICE_NAME_ELECTRICITY,
    DEVICE_NAME_GAS,
    DEVICE_NAME_HEAT,
    DEVICE_NAME_WATER,
    DOMAIN,
    DSMR_PROTOCOL,
    DSMR_VERSIONS,
    EVENT_P1_CONNECTIVITY,
    EVENT_TELEGRAM,
    LOGGER,
)
from .effective_limit_sensor import EffectiveLimitMonitor
from .meter_identification import (
    ElectricityMeterIdentification,
    identify_electricity_meter,
    identify_p1_manufacturer,
)
from .physical_connection_sensor import setup_physical_connection_sensors
from .supervision_total import SupervisionMonitor

EVENT_FIRST_TELEGRAM = "dsmr_first_telegram_{}"

_MAX_TEXT_MESSAGE_STATE_LENGTH = 255

UNIT_CONVERSION = {"m3": UnitOfVolume.CUBIC_METERS}
_DSMR_VERSION_CODES = {"22": "2.2", "40": "4.0", "42": "4.2", "50": "5.0"}
_DUTCH_DSMR_VERSIONS = frozenset({"2.2", "4", "5"})

ELECTRICITY_TOTAL_TARIFF_REFERENCES: dict[str, tuple[str, ...]] = {
    "electricity_imported_total": (
        "ELECTRICITY_USED_TARIFF_1",
        "ELECTRICITY_USED_TARIFF_2",
        "ELECTRICITY_USED_TARIFF_3",
        "ELECTRICITY_USED_TARIFF_4",
    ),
    "electricity_exported_total": (
        "ELECTRICITY_DELIVERED_TARIFF_1",
        "ELECTRICITY_DELIVERED_TARIFF_2",
        "ELECTRICITY_DELIVERED_TARIFF_3",
        "ELECTRICITY_DELIVERED_TARIFF_4",
    ),
}
ELECTRICITY_TARIFF_COUNT_BY_DSMR_VERSION: dict[str, int] = {
    "2.2": 2,
    "4": 2,
    "5": 2,
    "5B": 2,
    "5L": 2,
    "5EONHU": 4,
}
ELECTRICITY_TOTAL_KEYS = frozenset(ELECTRICITY_TOTAL_TARIFF_REFERENCES)

CURRENT_PHASES = (1, 2, 3)
_ACTIVITY_NATIVE_ONLY_PROFILES = frozenset({"4", "5EONHU"})
_ACTIVITY_ESTIMATE_PROFILES = frozenset({"5", "5B", "5L", "5S"})
_PHASE_VOLTAGE_KEYS = frozenset(f"instantaneous_voltage_l{phase}" for phase in CURRENT_PHASES)
_PHASE_VOLTAGE_PRECISION_OPTION = "phase_voltage_precision"
_PHASE_POWER_KEYS = frozenset(
    f"instantaneous_active_power_l{phase}_{direction}"
    for phase in CURRENT_PHASES
    for direction in ("positive", "negative")
)
_PHASE_POWER_UNITS: dict[str, dict[str, float]] = {
    "W": {"W": 1, "kW": 1000},
    "kW": {"W": 0.001, "kW": 1},
}
NATIVE_PHASE_KEYS = frozenset(f"instantaneous_current_l{i}" for i in CURRENT_PHASES)
_CALCULATED_PHASE_KEYS = frozenset(
    f"calculated_current_l{phase}" for phase in CURRENT_PHASES
)
CALCULATED_CURRENT_KEYS = _CALCULATED_PHASE_KEYS | frozenset(
    {
        "calculated_current_total",
        "calculated_current_import_total",
        "calculated_current_export_total",
    }
)
NATIVE_CURRENT_TOTAL_KEYS = frozenset(
    {
        "instantaneous_current_total",
        "instantaneous_current_import_total",
        "instantaneous_current_export_total",
    }
)
DERIVED_CURRENT_KEYS = CALCULATED_CURRENT_KEYS | NATIVE_CURRENT_TOTAL_KEYS


def _has_rms_profile(telegram: Telegram, version: str) -> bool:
    """Identify a verified meter or a telegram consistent with the Swedish H1 route."""
    if version == "5S":
        return all(
            getattr(telegram, key, None) is not None
            for key in ("P1_MESSAGE_TIMESTAMP", "ELECTRICITY_REACTIVE_IMPORTED_TOTAL",
                        "ELECTRICITY_REACTIVE_EXPORTED_TOTAL")
        )
    if version not in _DUTCH_DSMR_VERSIONS:
        return False
    meter = identify_electricity_meter(telegram)
    return meter is not None and meter.model == "AM550-TD2.04"


def _detected_dsmr_version(telegram: Telegram | None) -> str | None:
    """Return a recognized protocol version from the telegram alone."""
    version_object = getattr(telegram, "P1_MESSAGE_HEADER", None)
    version_value = getattr(version_object, "value", None)
    return _DSMR_VERSION_CODES.get(version_value) if isinstance(version_value, str) else None


def _get_dsmr_device_model(telegram: Telegram | None, configured_version: str) -> str:
    """Return configured DSMR version and a validated version from the telegram."""
    detected_version = _detected_dsmr_version(telegram)
    if detected_version is not None:
        return (
            f"DSMR {configured_version} (configured; "
            f"telegram reports {detected_version})"
        )

    return f"DSMR {configured_version} (configured)"


@dataclass(frozen=True, kw_only=True)
class DSMRSensorEntityDescription(SensorEntityDescription):
    """Represents an DSMR Sensor."""

    dsmr_versions: set[str] | None = None
    is_gas: bool = False
    is_water: bool = False
    is_heat: bool = False
    obis_reference: str


class MbusDeviceType(IntEnum):
    """Types of mbus devices (13757-3:2013)."""

    GAS = 3
    HEAT = 4
    WATER = 7


SENSORS: tuple[DSMRSensorEntityDescription, ...] = (
    DSMRSensorEntityDescription(
        key="timestamp",
        obis_reference="P1_MESSAGE_TIMESTAMP",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="current_electricity_usage",
        translation_key="current_electricity_usage",
        obis_reference="CURRENT_ELECTRICITY_USAGE",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="current_electricity_delivery",
        translation_key="current_electricity_delivery",
        obis_reference="CURRENT_ELECTRICITY_DELIVERY",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="electricity_active_tariff",
        translation_key="electricity_active_tariff",
        obis_reference="ELECTRICITY_ACTIVE_TARIFF",
        dsmr_versions={"2.2", "4", "5", "5B", "5L", "5EONHU"},
        device_class=SensorDeviceClass.ENUM,
        options=["low", "normal"],
    ),
    DSMRSensorEntityDescription(
        key="electricity_used_tariff_1",
        translation_key="electricity_used_tariff_1",
        obis_reference="ELECTRICITY_USED_TARIFF_1",
        dsmr_versions={"2.2", "4", "5", "5B", "5L", "5EONHU"},
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="electricity_used_tariff_2",
        translation_key="electricity_used_tariff_2",
        obis_reference="ELECTRICITY_USED_TARIFF_2",
        dsmr_versions={"2.2", "4", "5", "5B", "5L", "5EONHU"},
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="electricity_used_tariff_3",
        translation_key="electricity_used_tariff_3",
        obis_reference="ELECTRICITY_USED_TARIFF_3",
        dsmr_versions={"5EONHU"},
        force_update=True,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="electricity_used_tariff_4",
        translation_key="electricity_used_tariff_4",
        obis_reference="ELECTRICITY_USED_TARIFF_4",
        dsmr_versions={"5EONHU"},
        force_update=True,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="electricity_delivered_tariff_1",
        translation_key="electricity_delivered_tariff_1",
        obis_reference="ELECTRICITY_DELIVERED_TARIFF_1",
        dsmr_versions={"2.2", "4", "5", "5B", "5L", "5EONHU"},
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="electricity_delivered_tariff_2",
        translation_key="electricity_delivered_tariff_2",
        obis_reference="ELECTRICITY_DELIVERED_TARIFF_2",
        dsmr_versions={"2.2", "4", "5", "5B", "5L", "5EONHU"},
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="electricity_delivered_tariff_3",
        translation_key="electricity_delivered_tariff_3",
        obis_reference="ELECTRICITY_DELIVERED_TARIFF_3",
        dsmr_versions={"5EONHU"},
        force_update=True,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="electricity_delivered_tariff_4",
        translation_key="electricity_delivered_tariff_4",
        obis_reference="ELECTRICITY_DELIVERED_TARIFF_4",
        dsmr_versions={"5EONHU"},
        force_update=True,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l1_positive",
        translation_key="instantaneous_active_power_l1_positive",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L1_POSITIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l2_positive",
        translation_key="instantaneous_active_power_l2_positive",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L2_POSITIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l3_positive",
        translation_key="instantaneous_active_power_l3_positive",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L3_POSITIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l1_negative",
        translation_key="instantaneous_active_power_l1_negative",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L1_NEGATIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l2_negative",
        translation_key="instantaneous_active_power_l2_negative",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L2_NEGATIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l3_negative",
        translation_key="instantaneous_active_power_l3_negative",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L3_NEGATIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="short_power_failure_count",
        translation_key="short_power_failure_count",
        obis_reference="SHORT_POWER_FAILURE_COUNT",
        dsmr_versions={"2.2", "4", "5", "5L"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="long_power_failure_count",
        translation_key="long_power_failure_count",
        obis_reference="LONG_POWER_FAILURE_COUNT",
        dsmr_versions={"2.2", "4", "5", "5L"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_sag_l1_count",
        translation_key="voltage_sag_l1_count",
        obis_reference="VOLTAGE_SAG_L1_COUNT",
        dsmr_versions={"2.2", "4", "5", "5L"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_sag_l2_count",
        translation_key="voltage_sag_l2_count",
        obis_reference="VOLTAGE_SAG_L2_COUNT",
        dsmr_versions={"2.2", "4", "5", "5L"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_sag_l3_count",
        translation_key="voltage_sag_l3_count",
        obis_reference="VOLTAGE_SAG_L3_COUNT",
        dsmr_versions={"2.2", "4", "5", "5L"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_swell_l1_count",
        translation_key="voltage_swell_l1_count",
        obis_reference="VOLTAGE_SWELL_L1_COUNT",
        dsmr_versions={"2.2", "4", "5", "5L"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_swell_l2_count",
        translation_key="voltage_swell_l2_count",
        obis_reference="VOLTAGE_SWELL_L2_COUNT",
        dsmr_versions={"2.2", "4", "5", "5L"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_swell_l3_count",
        translation_key="voltage_swell_l3_count",
        obis_reference="VOLTAGE_SWELL_L3_COUNT",
        dsmr_versions={"2.2", "4", "5", "5L"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_voltage_l1",
        translation_key="instantaneous_voltage_l1",
        obis_reference="INSTANTANEOUS_VOLTAGE_L1",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_voltage_l2",
        translation_key="instantaneous_voltage_l2",
        obis_reference="INSTANTANEOUS_VOLTAGE_L2",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_voltage_l3",
        translation_key="instantaneous_voltage_l3",
        obis_reference="INSTANTANEOUS_VOLTAGE_L3",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_current_l1",
        translation_key="instantaneous_current_l1",
        obis_reference="INSTANTANEOUS_CURRENT_L1",
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_current_l2",
        translation_key="instantaneous_current_l2",
        obis_reference="INSTANTANEOUS_CURRENT_L2",
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_current_l3",
        translation_key="instantaneous_current_l3",
        obis_reference="INSTANTANEOUS_CURRENT_L3",
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="belgium_max_power_per_phase",
        translation_key="max_power_per_phase",
        obis_reference="ACTUAL_TRESHOLD_ELECTRICITY",
        dsmr_versions={"5B"},
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="belgium_max_current_per_phase",
        translation_key="max_current_per_phase",
        obis_reference="FUSE_THRESHOLD_L1",
        dsmr_versions={"5B"},
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="electricity_imported_total",
        translation_key="electricity_imported_total",
        obis_reference="ELECTRICITY_IMPORTED_TOTAL",
        dsmr_versions={"5L", "5S", "Q3D", "5EONHU"},
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
        icon="mdi:meter-electric",
    ),
    DSMRSensorEntityDescription(
        key="net_electricity_balance",
        translation_key="net_electricity_balance",
        obis_reference="NET_ELECTRICITY_BALANCE",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        entity_registry_enabled_default=False,
        icon="mdi:meter-electric",
    ),
    DSMRSensorEntityDescription(
        key="electricity_exported_total",
        translation_key="electricity_exported_total",
        obis_reference="ELECTRICITY_EXPORTED_TOTAL",
        dsmr_versions={"5L", "5S", "Q3D", "5EONHU"},
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
        icon="mdi:meter-electric",
    ),
    DSMRSensorEntityDescription(
        key="belgium_current_average_demand",
        translation_key="current_average_demand",
        obis_reference="BELGIUM_CURRENT_AVERAGE_DEMAND",
        dsmr_versions={"5B"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="belgium_maximum_demand_current_month",
        translation_key="maximum_demand_current_month",
        obis_reference="BELGIUM_MAXIMUM_DEMAND_MONTH",
        dsmr_versions={"5B"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="hourly_gas_meter_reading",
        translation_key="gas_meter_reading",
        obis_reference="HOURLY_GAS_METER_READING",
        dsmr_versions={"4", "5", "5L"},
        is_gas=True,
        device_class=SensorDeviceClass.GAS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="gas_meter_reading",
        translation_key="gas_meter_reading",
        obis_reference="GAS_METER_READING",
        dsmr_versions={"2.2"},
        is_gas=True,
        device_class=SensorDeviceClass.GAS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="actual_threshold_electricity",
        translation_key="actual_threshold_electricity",
        obis_reference="ACTUAL_TRESHOLD_ELECTRICITY",  # Misspelled in external tool
        dsmr_versions={"5EONHU"},
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_electricity_combined",
        translation_key="electricity_combined",
        obis_reference="EON_HU_ELECTRICITY_COMBINED",
        dsmr_versions={"5EONHU"},
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_instantaneous_power_factor_total",
        translation_key="instantaneous_power_factor_total",
        obis_reference="EON_HU_INSTANTANEOUS_POWER_FACTOR_TOTAL",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_instantaneous_power_factor_l1",
        translation_key="instantaneous_power_factor_l1",
        obis_reference="EON_HU_INSTANTANEOUS_POWER_FACTOR_L1",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_instantaneous_power_factor_l2",
        translation_key="instantaneous_power_factor_l2",
        obis_reference="EON_HU_INSTANTANEOUS_POWER_FACTOR_L2",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_instantaneous_power_factor_l3",
        translation_key="instantaneous_power_factor_l3",
        obis_reference="EON_HU_INSTANTANEOUS_POWER_FACTOR_L3",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_frequency",
        translation_key="frequency",
        obis_reference="EON_HU_FREQUENCY",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="fuse_threshold_l1",
        translation_key="fuse_threshold_l1",
        obis_reference="FUSE_THRESHOLD_L1",
        dsmr_versions={"5EONHU"},
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="fuse_threshold_l2",
        translation_key="fuse_threshold_l2",
        obis_reference="FUSE_THRESHOLD_L2",
        dsmr_versions={"5EONHU"},
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="fuse_threshold_l3",
        translation_key="fuse_threshold_l3",
        obis_reference="FUSE_THRESHOLD_L3",
        dsmr_versions={"5EONHU"},        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="text_message",
        translation_key="text_message",
        obis_reference="TEXT_MESSAGE",
        icon="mdi:card-text-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


def _derived_current_description(
    key: str, *, diagnostic: bool = False
) -> DSMRSensorEntityDescription:
    """Describe a derived current without pretending it has a native OBIS key."""
    return DSMRSensorEntityDescription(
        key=key,
        translation_key=key,
        obis_reference="",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
        suggested_display_precision=3,
    )


DERIVED_CURRENT_SENSORS: tuple[DSMRSensorEntityDescription, ...] = (
    *(
        _derived_current_description(f"calculated_current_l{phase}")
        for phase in CURRENT_PHASES
    ),
    _derived_current_description("calculated_current_total"),
    _derived_current_description("calculated_current_import_total"),
    _derived_current_description("calculated_current_export_total"),
    _derived_current_description("instantaneous_current_total", diagnostic=True),
    _derived_current_description(
        "instantaneous_current_import_total", diagnostic=True
    ),
    _derived_current_description(
        "instantaneous_current_export_total", diagnostic=True
    ),
)

APPARENT_POWER_SENSORS: tuple[DSMRSensorEntityDescription, ...] = tuple(
    DSMRSensorEntityDescription(
        key=f"apparent_power_{suffix}",
        translation_key=f"apparent_power_{suffix}",
        obis_reference="",
        device_class=SensorDeviceClass.APPARENT_POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    )
    for suffix in ("l1", "l2", "l3", "total")
)


SENSORS_MBUS_DEVICE_TYPE: dict[int, tuple[DSMRSensorEntityDescription, ...]] = {
    MbusDeviceType.GAS: (
        DSMRSensorEntityDescription(
            key="gas_reading",
            translation_key="gas_meter_reading",
            obis_reference="MBUS_METER_READING",
            is_gas=True,
            device_class=SensorDeviceClass.GAS,
            state_class=SensorStateClass.TOTAL_INCREASING,
            suggested_display_precision=3,
        ),
    ),
    MbusDeviceType.HEAT: (
        DSMRSensorEntityDescription(
            key="heat_reading",
            translation_key="heat_meter_reading",
            obis_reference="MBUS_METER_READING",
            is_heat=True,
            device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
            suggested_display_precision=3,
        ),
    ),
    MbusDeviceType.WATER: (
        DSMRSensorEntityDescription(
            key="water_reading",
            translation_key="water_meter_reading",
            obis_reference="MBUS_METER_READING",
            is_water=True,
            device_class=SensorDeviceClass.WATER,
            state_class=SensorStateClass.TOTAL_INCREASING,
            suggested_display_precision=3,
        ),
    ),
}


def device_class_and_uom(
    data: Telegram | MbusDevice,
    entity_description: DSMRSensorEntityDescription,
) -> tuple[SensorDeviceClass | None, str | None]:
    """Get native unit of measurement from telegram,."""
    dsmr_object = getattr(data, entity_description.obis_reference)
    uom: str | None = dsmr_object.unit or None
    if entity_description.key in _PHASE_POWER_KEYS:
        # Keep a supported native power unit even on an invalid first sample.
        return (entity_description.device_class, uom if uom in _PHASE_POWER_UNITS else "kW")
    with suppress(ValueError):
        if entity_description.device_class == SensorDeviceClass.GAS and (
            enery_uom := UnitOfEnergy(str(uom))
        ):
            return (SensorDeviceClass.ENERGY, enery_uom)
    if uom in UNIT_CONVERSION:
        return (entity_description.device_class, UNIT_CONVERSION[uom])
    return (entity_description.device_class, uom)


@callback
def _get_entry_device(
    registry: dr.DeviceRegistry, entry: ConfigEntry, device_serial: str
) -> dr.DeviceEntry | None:
    """Find a main device in its owning config entry."""
    return registry.async_get_device_by_identifier(
        identifier=(DOMAIN, device_serial), config_entry_id=entry.entry_id
    )


def rename_old_gas_to_mbus(
    hass: HomeAssistant, entry: ConfigEntry, mbus_device_id: str
) -> None:
    """Rename old gas sensor to mbus variant."""
    dev_reg = dr.async_get(hass)
    for dev_id in (mbus_device_id, entry.entry_id):
        device_entry_v1 = _get_entry_device(dev_reg, entry, dev_id)
        if device_entry_v1 is not None:
            device_id = device_entry_v1.id

            ent_reg = er.async_get(hass)
            entries = er.async_entries_for_device(ent_reg, device_id)

            for entity in entries:
                if entity.unique_id.endswith(
                    "belgium_5min_gas_meter_reading"
                ) or entity.unique_id.endswith("hourly_gas_meter_reading"):
                    if ent_reg.async_get_entity_id(
                        SENSOR_DOMAIN, DOMAIN, mbus_device_id
                    ):
                        LOGGER.debug(
                            "Skip migration of %s because it already exists",
                            entity.entity_id,
                        )
                        continue
                    new_device = dev_reg.async_get_or_create(
                        config_entry_id=entry.entry_id,
                        identifiers={(DOMAIN, mbus_device_id)},
                    )
                    ent_reg.async_update_entity(
                        entity.entity_id,
                        new_unique_id=mbus_device_id,
                        device_id=new_device.id,
                    )
                    LOGGER.debug(
                        "Migrated gas entity registry entry %s",
                        entity.id,
                    )
            # Cleanup old device
            dev_entities = er.async_entries_for_device(
                ent_reg, device_id, include_disabled_entities=True
            )
            if not dev_entities:
                dev_reg.async_remove_device(device_id)


def is_supported_description(
    data: Telegram | MbusDevice,
    description: DSMRSensorEntityDescription,
    dsmr_version: str,
) -> bool:
    """Check if this is a supported description for this telegram."""
    return getattr(data, description.obis_reference, None) is not None and (
        description.dsmr_versions is None or dsmr_version in description.dsmr_versions
    )


def electricity_total_tariff_references(
    entity_key: str, dsmr_version: str
) -> tuple[str, ...] | None:
    """Return the tariff registers used when a native total is absent."""
    tariff_references = ELECTRICITY_TOTAL_TARIFF_REFERENCES.get(entity_key)
    tariff_count = ELECTRICITY_TARIFF_COUNT_BY_DSMR_VERSION.get(dsmr_version)
    if tariff_references is None or tariff_count is None:
        return None
    return tariff_references[:tariff_count]


def create_electricity_total_entities(
    telegram: Telegram, entry: DsmrConfigEntry, dsmr_version: str
) -> Generator[DSMREntity]:
    """Create one canonical import and export total for the meter."""
    for description in SENSORS:
        if description.key not in ELECTRICITY_TOTAL_KEYS:
            continue

        native_total_supported = (
            description.dsmr_versions is None
            or dsmr_version in description.dsmr_versions
        )
        native_total = (
            getattr(telegram, description.obis_reference, None)
            if native_total_supported
            else None
        )
        tariff_references = electricity_total_tariff_references(
            description.key, dsmr_version
        )
        if native_total is None and tariff_references is None:
            continue

        if native_total is None:
            device_class = SensorDeviceClass.ENERGY
            native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        else:
            device_class, native_unit_of_measurement = device_class_and_uom(
                telegram, description
            )

        yield DSMREntity(
            description,
            entry,
            telegram,
            device_class or SensorDeviceClass.ENERGY,
            native_unit_of_measurement,
        )


def _mbus_identifier(device: MbusDevice | None) -> str:
    """Return a nonblank identifier without changing its transport representation."""
    identifier = getattr(device, "MBUS_EQUIPMENT_IDENTIFIER", None)
    value = getattr(identifier, "value", None)
    return value if isinstance(value, str) and value.strip() else ""


def _is_entry_gas_entity(entity: er.RegistryEntry, entry: ConfigEntry) -> bool:
    """Require the registry entry to represent this integration's gas reading."""
    return (
        entity.config_entry_id == entry.entry_id
        and entity.domain == SENSOR_DOMAIN
        and entity.platform == DOMAIN
        and entity.translation_key == "gas_meter_reading"
    )


def _migrate_gas_fallback(
    hass: HomeAssistant, entry: ConfigEntry, entity: er.RegistryEntry, serial_id: str
) -> bool:
    """Migrate an exact fallback without replacing another registered entity."""
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    source = _get_entry_device(devices, entry, entry.entry_id)
    if (
        source is None
        or source.id != entity.device_id
        or registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, serial_id) is not None
        or _get_entry_device(devices, entry, serial_id) is not None
    ):
        return False

    associated = er.async_entries_for_device(
        registry, source.id, include_disabled_entities=True
    )
    if (
        source.identifiers == {(DOMAIN, entry.entry_id)}
        and electricity_meter_id(entry) != entry.entry_id
        and _device_is_exclusively_owned(source, entry)
        and len(associated) == 1
        and associated[0].entity_id == entity.entity_id
    ):
        # Keep the device ID and its user settings when the fallback is exclusive.
        devices.async_update_device(source.id, new_identifiers={(DOMAIN, serial_id)})
        target_id = source.id
    else:
        # A shared fallback device must not be renamed or removed.
        target = devices.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, serial_id)}
        )
        target_id = target.id
    registry.async_update_entity(
        entity.entity_id, new_unique_id=serial_id, device_id=target_id
    )
    return True


def _matches_gas_target(
    target: er.RegistryEntry | None, entry: ConfigEntry, fallback_id: str
) -> bool:
    """Check ownership, medium and any recorded fallback-channel association."""
    if target is None or not _is_entry_gas_entity(target, entry):
        return False

    previous = target.previous_unique_id
    return not (
        previous
        and previous != fallback_id
        and previous.startswith(f"{entry.entry_id}_")
    )


def _reuse_existing_gas_target(
    hass: HomeAssistant, entry: ConfigEntry, target_id: str,
    serial_id: str, fallback_id: str,
) -> bool:
    """Reuse an identified gas entity without rewriting either registry entry."""
    target = er.async_get(hass).async_get(target_id)
    if not _matches_gas_target(target, entry, fallback_id) or target is None:
        return False

    device = _get_entry_device(dr.async_get(hass), entry, serial_id)
    return (
        device is not None
        and device.id == target.device_id
        and _device_is_exclusively_owned(device, entry)
    )


def _resolve_gas_fallback(
    hass: HomeAssistant, entry: ConfigEntry, fallback_id: str, serial_id: str,
    existing: er.RegistryEntry | None,
) -> str | None:
    """Prefer a matching registered serial target over an unmigrated fallback."""
    if existing is None or not _is_entry_gas_entity(existing, entry):
        return None
    if not serial_id:
        return ""
    if serial_id in (entry.entry_id, entry.data.get(CONF_SERIAL_ID)):
        return None

    registry = er.async_get(hass)
    target_id = registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, serial_id)
    if target_id is not None:
        return (
            serial_id
            if _reuse_existing_gas_target(hass, entry, target_id, serial_id, fallback_id)
            else None
        )
    return serial_id if _migrate_gas_fallback(hass, entry, existing, serial_id) else None


def _resolve_legacy_gas_serial(
    hass: HomeAssistant, entry: ConfigEntry, channel: int, serial_id: str
) -> str | None:
    """Resolve an identifier-less gas channel at discovery without losing its history."""
    registry = er.async_get(hass)
    fallback_id = f"{entry.entry_id}_{channel}"
    migrated = [
        entity
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
        if _is_entry_gas_entity(entity, entry)
        and entity.previous_unique_id == fallback_id
    ]
    if len(migrated) == 1:
        # Preserve the binding even on omission or a conflicting reported identifier.
        # The entity checks the current channel's identity before publishing readings.
        return migrated[0].unique_id
    if migrated:
        return None

    existing_id = registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, fallback_id)
    if existing_id is not None:
        return _resolve_gas_fallback(
            hass, entry, fallback_id, serial_id, registry.async_get(existing_id)
        )

    if serial_id:
        if serial_id in (entry.entry_id, entry.data.get(CONF_SERIAL_ID)):
            return None
        target_id = registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, serial_id)
        if target_id is not None and not _matches_gas_target(
            registry.async_get(target_id), entry, fallback_id
        ):
            return None
        rename_old_gas_to_mbus(hass, entry, serial_id)
    return serial_id


def create_mbus_entities(
    hass: HomeAssistant, telegram: Telegram, entry: ConfigEntry, dsmr_version: str
) -> Generator[DSMREntity]:
    """Create MBUS Entities."""
    mbus_devices: list[MbusDevice] = getattr(telegram, "MBUS_DEVICES", [])
    for device in mbus_devices:
        if (device_type := getattr(device, "MBUS_DEVICE_TYPE", None)) is None:
            continue
        type_ = int(device_type.value)

        if type_ not in SENSORS_MBUS_DEVICE_TYPE:
            LOGGER.warning("Unsupported MBUS_DEVICE_TYPE (%d)", type_)
            continue

        serial_ = _mbus_identifier(device)
        if type_ == MbusDeviceType.GAS and entry.data.get(CONF_SERIAL_ID_GAS) is None:
            if not any(
                is_supported_description(device, description, dsmr_version)
                for description in SENSORS_MBUS_DEVICE_TYPE[type_]
            ):
                continue
            serial_ = _resolve_legacy_gas_serial(hass, entry, device.channel_id, serial_)
            if serial_ is None:
                continue
        elif serial_:
            rename_old_gas_to_mbus(hass, entry, serial_)

        for description in SENSORS_MBUS_DEVICE_TYPE.get(type_, ()):
            if not is_supported_description(device, description, dsmr_version):
                continue
            yield DSMREntity(
                description,
                entry,
                telegram,
                *device_class_and_uom(device, description),  # type: ignore[arg-type]
                serial_,
                device.channel_id,
            )


def get_dsmr_object(
    telegram: Telegram | None, mbus_id: int, obis_reference: str
) -> DSMRObject | None:
    """Extract DSMR object from telegram."""
    if not telegram:
        return None

    telegram_or_device: Telegram | MbusDevice | None = telegram
    if mbus_id:
        telegram_or_device = telegram.get_mbus_device_by_channel(mbus_id)
        if telegram_or_device is None:
            return None

    return getattr(telegram_or_device, obis_reference, None)


def _current_reading(
    telegram: Telegram | None, reference: str, units: dict[str, float]
) -> float | None:
    """Read a nonnegative, finite phase value in the requested base unit."""
    dsmr_object = get_dsmr_object(telegram, 0, reference)
    if dsmr_object is None or isinstance(getattr(dsmr_object, "value", None), bool):
        return None
    unit = getattr(dsmr_object, "unit", None)
    if not isinstance(unit, str) or unit not in units:
        return None
    try:
        value = float(dsmr_object.value) * units[unit]
    except (OverflowError, TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _reported_phase_count(telegram: Telegram | None) -> int | None:
    """Count distinct valid phase channels actually returned by the parser."""
    if not isinstance(telegram, Telegram):
        return None

    # The named iterator contains successfully parsed objects, not arbitrary
    # attributes or deprecated dict-style register access.
    reported_names = {name for name, _ in telegram}
    count = 0
    for phase in CURRENT_PHASES:
        references = (
            (f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1}),
            (f"INSTANTANEOUS_CURRENT_L{phase}", {"A": 1}),
            (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE", {"W": 1, "kW": 1000}),
            (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE", {"W": 1, "kW": 1000}),
        )
        present = [
            (reference, units)
            for reference, units in references
            if reference in reported_names
        ]
        if not present:
            continue
        if not any(
            _current_reading(telegram, reference, units) is not None
            for reference, units in present
        ):
            return None
        count += 1
    return count or None


def _phase_power(telegram: Telegram | None, phase: int) -> tuple[float, float] | None:
    """Return mutually exclusive import and export active power in watts."""
    imported = _current_reading(
        telegram, f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE", {"W": 1, "kW": 1000}
    )
    exported = _current_reading(
        telegram, f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE", {"W": 1, "kW": 1000}
    )
    if imported is None or exported is None or (imported > 0 and exported > 0):
        return None
    return imported, exported


def _phase_has_nonzero_or_invalid_reading(
    telegram: Telegram | None, phase: int
) -> bool:
    """Check whether reported current or power contradicts an inactive phase."""
    for reference, units in (
        (f"INSTANTANEOUS_CURRENT_L{phase}", {"A": 1}),
        (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE", {"W": 1, "kW": 1000}),
        (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE", {"W": 1, "kW": 1000}),
    ):
        if get_dsmr_object(telegram, 0, reference) is not None and (
            _current_reading(telegram, reference, units) != 0
        ):
            return True
    return False


_NATIVE_RESOLUTION_OPTION = "native_current_resolution"
_DECIMAL_REQUIRED = "decimal_required"


def _contradicts_whole_ampere(telegram: Telegram, phase: int) -> bool:
    """Check original numeric format before any lossy float conversion."""
    register = get_dsmr_object(telegram, 0, f"INSTANTANEOUS_CURRENT_L{phase}")
    if getattr(register, "unit", None) != "A":
        return False
    value = getattr(register, "value", None)
    if isinstance(value, bool):
        return False
    if not isinstance(value, (Decimal, int, float)):
        # Existing current arithmetic also accepts numeric strings. Their
        # decoded format is not verified, so retain decimal precision.
        return _native_phase_current(telegram, phase) is not None
    number = Decimal.from_float(value) if isinstance(value, float) else Decimal(value)
    if not number.is_finite() or number < 0:
        return False
    # DSMR 5.0.2 section 6.12, p. 21 specifies F3(0,0), in amperes.
    # A decoded decimal format, even if currently integral, is not that format.
    return (
        number != number.to_integral_value()
        or number > 999
        or (isinstance(value, Decimal) and value.as_tuple().exponent < 0)
    )


@dataclass
class _NativeCurrentResolution:
    """Retain meter-specific resolution evidence, never old live measurements."""

    verified_identifier: str | None = None
    decimal_required: bool = False

    @property
    def state(self) -> str:
        """Return the conservative resolution classification."""
        if self.decimal_required:
            return _DECIMAL_REQUIRED
        return "whole" if self.verified_identifier is not None else "unknown"

    def update(self, telegram: Telegram | None, version: str) -> None:
        """Establish whole-ampere capability or retain contrary evidence."""
        if not telegram or version != "5" or self.decimal_required:
            return
        meter = identify_electricity_meter(telegram)
        if meter is not None:
            if (
                self.verified_identifier is not None
                and self.verified_identifier != meter.equipment_identifier
            ):
                self.decimal_required = True
                return
            if meter.model == "AM550-TD2.04":
                self.verified_identifier = meter.equipment_identifier
        detected = _detected_dsmr_version(telegram)
        if (detected is not None and detected != "5.0") or any(
            _contradicts_whole_ampere(telegram, phase) for phase in CURRENT_PHASES
        ):
            self.decimal_required = True


def _native_total_registry_entries(
    registry: er.EntityRegistry, entry: ConfigEntry
) -> Generator[er.RegistryEntry]:
    """Limit capability metadata to the three existing entry-owned totals."""
    prefix = electricity_meter_id(entry)
    unique_ids = {f"{prefix}_{key}" for key in NATIVE_CURRENT_TOTAL_KEYS}
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (
            item.domain == SENSOR_DOMAIN
            and item.platform == DOMAIN
            and item.unique_id in unique_ids
        ):
            yield item


@callback
def _sync_precision_marker(
    registry: er.EntityRegistry, item: er.RegistryEntry, key: str, value: str | int
) -> None:
    """Notify Core of changed precision evidence without modifying user options."""
    options = dict(item.options.get(DOMAIN, {}))
    if options.get(key) == value:
        return
    options[key] = value
    # Core recalculates its unit-adjusted suggestion on registry updates.
    registry.async_update_entity_options(item.entity_id, DOMAIN, options)


@callback
def _sync_native_current_resolution(
    registry: er.EntityRegistry, entry: ConfigEntry, resolution: _NativeCurrentResolution
) -> None:
    """Persist classification and let Core refresh its suggested precision."""
    for item in _native_total_registry_entries(registry, entry):
        _sync_precision_marker(registry, item, _NATIVE_RESOLUTION_OPTION, resolution.state)


def _phase_voltage_precision(telegram: Telegram | None, key: str) -> int:
    """Suggest zero decimals only for exact decoded voltage zero in V."""
    return (
        0
        if telegram is not None and _is_exact_zero_register(telegram, key.upper(), ("V",))
        else 1
    )


@callback
def _sync_phase_voltage_precision(
    registry: er.EntityRegistry, entry: ConfigEntry, telegram: Telegram | None
) -> None:
    """Reconcile existing phase voltage records without creating new entities."""
    prefix = electricity_meter_id(entry)
    for key in _PHASE_VOLTAGE_KEYS:
        entity_id = registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, f"{prefix}_{key}")
        if entity_id is None:
            continue
        item = registry.async_get(entity_id)
        if item is not None and item.config_entry_id == entry.entry_id:
            _sync_precision_marker(
                registry, item, _PHASE_VOLTAGE_PRECISION_OPTION,
                _phase_voltage_precision(telegram, key),
            )


@dataclass
class _CurrentTopology:
    """Track confirmed phases and usable topology for the current meter report."""

    confirmed_phases: tuple[int, ...] | None = None
    phases: tuple[int, ...] | None = None
    unresolved_phase_evidence: bool = False
    three_current_channels_proven: bool = False
    native_resolution: _NativeCurrentResolution = field(
        default_factory=_NativeCurrentResolution
    )

    def update(self, telegram: Telegram | None) -> None:
        """Retain unresolved phase evidence until a complete consistent report."""
        self.phases = None
        if not telegram:
            return

        if not self.three_current_channels_proven:
            self.three_current_channels_proven = all(
                (current := _native_phase_current(telegram, i)) is not None and current > 0
                for i in CURRENT_PHASES
            )
        voltages = {
            phase: _current_reading(
                telegram, f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1}
            )
            for phase in CURRENT_PHASES
        }
        conflicting = any(
            voltage == 0 and _phase_has_nonzero_or_invalid_reading(telegram, phase)
            for phase, voltage in voltages.items()
        )

        active = {
            phase
            for phase, voltage in voltages.items()
            if voltage is not None and voltage > 0
        }
        confirmed = set(self.confirmed_phases or ())
        if not conflicting and all(
            voltage is not None for voltage in voltages.values()
        ):
            confirmed.update(active)
            self.confirmed_phases = tuple(sorted(confirmed)) or None
            self.unresolved_phase_evidence = False
        elif self._has_unconfirmed_phase_evidence(telegram, voltages, confirmed):
            self.unresolved_phase_evidence = True

        # A later incomplete report (or reconnect) must not erase evidence
        # of an additional phase or allow a partial total.
        if not conflicting and not self.unresolved_phase_evidence:
            self.phases = self.confirmed_phases

    @staticmethod
    def _has_unconfirmed_phase_evidence(
        telegram: Telegram, voltages: dict[int, float | None], confirmed: set[int]
    ) -> bool:
        """Detect evidence of phases not yet confirmed by a complete report."""
        for phase, voltage in voltages.items():
            if phase in confirmed:
                continue
            if voltage is not None and voltage > 0:
                return True
            if _phase_has_nonzero_or_invalid_reading(telegram, phase):
                return True
        return False


def _is_exact_zero_register(
    telegram: Telegram, reference: str, units: tuple[str, ...]
) -> bool:
    """Check a decoded numeric zero without rounding or float underflow."""
    register = get_dsmr_object(telegram, 0, reference)
    if getattr(register, "unit", None) not in units:
        return False
    value = getattr(register, "value", None)
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, float)):
        return False
    # from_float avoids the Decimal context's FloatOperation trap.
    number = Decimal.from_float(value) if isinstance(value, float) else Decimal(value)
    return number.is_zero()


def _has_verified_zero_phase(
    telegram: Telegram | None, version: str, phase: int
) -> bool:
    """Allow corroborated zero only for verified independent phase registers."""
    if telegram is None or version != "5":
        return False

    # Limit the exception to the documented Dutch AM550-TD2.04 mapping.
    # Do not interpret regional or unidentified meter placeholders as zero.
    meter = identify_electricity_meter(telegram)
    if meter is None or meter.model != "AM550-TD2.04":
        return False

    return all(
        _is_exact_zero_register(telegram, reference, units)
        for reference, units in (
            (f"INSTANTANEOUS_VOLTAGE_L{phase}", ("V",)),
            (f"INSTANTANEOUS_CURRENT_L{phase}", ("A",)),
            (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE", ("W", "kW")),
            (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE", ("W", "kW")),
        )
    )


def _calculated_phase_currents(
    telegram: Telegram | None, phase: int
) -> tuple[float, float] | None:
    """Estimate import and export active current for one phase without rounding."""
    voltage = _current_reading(telegram, f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1})
    power = _phase_power(telegram, phase)
    if voltage is None or voltage <= 0 or power is None:
        return None
    currents = (power[0] / voltage, power[1] / voltage)
    return currents if all(math.isfinite(value) for value in currents) else None


def _native_phase_current(telegram: Telegram | None, phase: int) -> float | None:
    """Read the reported phase-current magnitude without display rounding."""
    return _current_reading(telegram, f"INSTANTANEOUS_CURRENT_L{phase}", {"A": 1})


def _directional_native_currents(
    telegram: Telegram | None, phase: int
) -> tuple[float, float] | None:
    """Classify one reported current magnitude by the phase's power direction."""
    current = _native_phase_current(telegram, phase)
    power = _phase_power(telegram, phase)
    if current is None or power is None:
        return None
    if power == (0, 0):
        return (0.0, 0.0) if current == 0 else None
    return (current, 0.0) if power[0] > 0 else (0.0, current)


def _current_sum(values: Iterable[float]) -> float | None:
    """Add unrounded nonnegative readings, rejecting an overflowing total."""
    try:
        total = math.fsum(values)
    except OverflowError:
        return None
    return total if math.isfinite(total) else None


def _derived_current_value(
    telegram: Telegram | None, key: str, phases: tuple[int, ...] | None
) -> float | None:
    """Calculate an independent P/U or native-current entity from one telegram."""
    if key in _CALCULATED_PHASE_KEYS:
        components = _calculated_phase_currents(telegram, int(key[-1]))
        return _current_sum(iter(components)) if components is not None else None
    if phases is None or telegram is None:
        return None

    if key == "instantaneous_current_total":
        currents = [_native_phase_current(telegram, phase) for phase in phases]
        return (
            _current_sum(iter(currents))
            if all(value is not None for value in currents)
            else None
        )

    calculate = (
        _calculated_phase_currents
        if key in CALCULATED_CURRENT_KEYS
        else _directional_native_currents
    )
    components = [calculate(telegram, phase) for phase in phases]
    if any(item is None for item in components):
        return None
    if key.endswith("_import_total"):
        return _current_sum(item[0] for item in components)
    if key.endswith("_export_total"):
        return _current_sum(item[1] for item in components)
    return _current_sum(value for item in components for value in item)


def _has_current_references(telegram: Telegram, key: str, phase: int) -> bool:
    """Check the input objects required by one current sensor on one phase."""
    references = (
        (f"INSTANTANEOUS_VOLTAGE_L{phase}",)
        if key in CALCULATED_CURRENT_KEYS
        else (f"INSTANTANEOUS_CURRENT_L{phase}",)
    )
    if key != "instantaneous_current_total":
        references += (
            f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE",
            f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE",
        )
    return all(get_dsmr_object(telegram, 0, ref) is not None for ref in references)


def _profile_phases(telegram: Telegram | None, version: str, key: str,
                    topology: _CurrentTopology) -> tuple[int, ...] | None:
    """Select only phase inputs with a supported measurement interpretation."""
    if version == "5B":
        voltages = [_current_reading(telegram, f"INSTANTANEOUS_VOLTAGE_L{i}", {"V": 1}) for i in CURRENT_PHASES]
        if all(v is not None and v > 0 for v in voltages):
            return CURRENT_PHASES
        # A positive L2 magnitude is real even on a two-wattmeter connection.
        # A zero can be an E360 placeholder. Aron powers cannot attribute
        # individual phase direction or be divided by line-to-line voltage.
        l2 = _native_phase_current(telegram, 2)
        if key == "instantaneous_current_total" and l2 is not None and l2 > 0:
            return CURRENT_PHASES
        return None
    if version == "4" and key in NATIVE_CURRENT_TOTAL_KEYS:
        return CURRENT_PHASES if topology.three_current_channels_proven else None
    return topology.phases


def create_derived_current_entities(
    telegram: Telegram,
    entry: DsmrConfigEntry,
    dsmr_version: str,
    known_keys: set[str] | None = None,
    *,
    topology: _CurrentTopology | None = None,
) -> Generator[DSMRDerivedCurrentSensor]:
    """Discover current sensors only when all their required objects exist."""
    if topology is None:
        current_topology = _CurrentTopology()
        current_topology.update(telegram)
    else:
        current_topology = topology

    for description in DERIVED_CURRENT_SENSORS:
        key = description.key
        if known_keys is not None and key in known_keys:
            continue
        profile_phases = _profile_phases(telegram, dsmr_version, key, current_topology)
        if dsmr_version == "5B" and profile_phases is None:
            continue
        if key.startswith("calculated_current_l"):
            candidate_phases = (int(key[-1]),)
        else:
            candidate_phases = profile_phases
        if candidate_phases and all(
            _has_current_references(telegram, key, phase)
            for phase in candidate_phases
        ):
            yield DSMRDerivedCurrentSensor(
                description, entry, telegram, topology=topology
            )


def _phase_apparent_power(
    telegram: Telegram | None, version: str, phase: int
) -> float | None:
    """Multiply independent reported RMS magnitudes, never P/U current."""
    voltage = _current_reading(telegram, f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1})
    current = _native_phase_current(telegram, phase)
    if voltage is None or current is None:
        return None
    if voltage == 0:
        return 0.0 if _has_verified_zero_phase(telegram, version, phase) else None
    if current == 0 and not _is_exact_zero_register(
        telegram, f"INSTANTANEOUS_CURRENT_L{phase}", ("A",)
    ):
        return None
    result = voltage * current
    if not math.isfinite(result) or (result == 0 and current != 0):
        return None
    return result


def _apparent_power_value(
    telegram: Telegram | None, version: str, key: str
) -> float | None:
    """Compute VA only on a documented RMS voltage/current profile."""
    # AM550 manual §7.2 and Swedish H1 recommendation Annex 3.
    # DSMR 4's supported parser has no voltage objects; other profiles lack
    # verified independent RMS phase-pair semantics (notably Belgian Aron).
    if telegram is None or version not in {"5", "5S"}:
        return None
    if not _has_rms_profile(telegram, version):
        return None
    if key != "apparent_power_total":
        return _phase_apparent_power(telegram, version, int(key[-1]))
    # An explicit, corroborated zero can contribute zero, but a missing phase
    # cannot. Do not infer the physical connection from momentary readings.
    values: list[float] = []
    for phase in CURRENT_PHASES:
        value = _phase_apparent_power(telegram, version, phase)
        if value is None:
            return None
        values.append(value)
    return _current_sum(values)


def create_apparent_power_entities(
    telegram: Telegram, entry: DsmrConfigEntry, known_keys: set[str]
) -> Generator[DSMRApparentPowerSensor]:
    """Discover VA only on the first usable value of each independent sensor."""
    for description in APPARENT_POWER_SENSORS:
        if description.key in known_keys:
            continue
        if _apparent_power_value(
            telegram, entry.data[CONF_DSMR_VERSION], description.key
        ) is not None:
            yield DSMRApparentPowerSensor(description, entry, telegram)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DsmrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the DSMR sensor."""
    from .phase_monitoring import update_monitoring_evidence

    setup_physical_connection_sensors(hass, entry, async_add_entities)
    dsmr_version = entry.data[CONF_DSMR_VERSION]
    entities: list[DSMREntity] = []
    detected_version = DSMRVersionSensor(entry, entry.runtime_data.telegram)
    async_add_entities([detected_version, DSMRConfiguredSensor(entry)])
    initialized: bool = False
    force_next_telegram = False
    voltage_seen = False
    current_topology = _CurrentTopology()
    registry = er.async_get(hass)
    current_topology.native_resolution.decimal_required = any(
        item.options.get(DOMAIN, {}).get(_NATIVE_RESOLUTION_OPTION) == _DECIMAL_REQUIRED
        for item in _native_total_registry_entries(registry, entry)
    )
    # Positive capability must be established again for this setup. Reconcile
    # the saved marker so a later unknown-to-whole transition notifies Core.
    _sync_native_current_resolution(registry, entry, current_topology.native_resolution)
    _sync_phase_voltage_precision(registry, entry, None)
    add_entities_handler: Callable[[], None] | None

    count_keys: set[str] = set()
    apparent_power_keys: set[str] = set()

    def discover_apparent_power(telegram: Telegram) -> list[DSMREntity]:
        """Discover supported VA entities once per entry setup generation."""
        discovered = list(
            create_apparent_power_entities(telegram, entry, apparent_power_keys)
        )
        apparent_power_keys.update(entity.entity_description.key for entity in discovered)
        return discovered

    def discover_phase_count(telegram: Telegram) -> list[DSMREntity]:
        """Register each diagnostic once the meter demonstrates its capability."""
        candidates = []
        if voltage_seen:
            candidates.append(("electricity_phase_count", DSMRPhaseCountSensor))
        if "reported_phase_count" not in count_keys and _reported_phase_count(telegram) is not None:
            candidates.append(("reported_phase_count", DSMRReportedPhaseCount))
        if all(get_dsmr_object(telegram, 0, f"INSTANTANEOUS_CURRENT_L{i}") is not None for i in CURRENT_PHASES):
            candidates.append(("current_carrying_phase_count", DSMRCurrentPhaseCount))
        if (
            "current_activity_phase_count" not in count_keys
            and _current_activity_phase_count(telegram, dsmr_version) is not None
        ):
            candidates.append(("current_activity_phase_count", DSMRCurrentActivityPhaseCount))
        if len(entry.runtime_data.observed_phases) == 3:
            candidates.append(("installed_phase_count", DSMRInstalledPhaseCount))
        result = []
        for key, cls in candidates:
            if key not in count_keys:
                count_keys.add(key)
                desc = replace(PHASE_COUNT_DESCRIPTION, key=key, translation_key=key)
                result.append(cls(desc, entry, telegram, None, None))
        return result

    @callback
    def init_async_add_entities(telegram: Telegram) -> None:
        """Add the sensor entities after the first telegram was received."""
        nonlocal add_entities_handler
        assert add_entities_handler is not None
        add_entities_handler()
        add_entities_handler = None

        entities.extend(create_limit_entities(entry, telegram))
        entities.extend(discover_phase_count(telegram))
        entities.extend(discover_apparent_power(telegram))
        entities.extend(create_mbus_entities(hass, telegram, entry, dsmr_version))
        entities.extend(create_electricity_total_entities(telegram, entry, dsmr_version))
        entities.extend(
            create_derived_current_entities(
                telegram, entry, dsmr_version, topology=current_topology
            )
        )
        balance_description = next(
            description for description in SENSORS
            if description.key == "net_electricity_balance"
        )
        entities.append(DSMREntity(
            balance_description, entry, telegram, SensorDeviceClass.ENERGY,
            UnitOfEnergy.KILO_WATT_HOUR,
        ))

        entities.extend(
            [
                (
                    DSMRPhaseVoltageSensor
                    if description.key in _PHASE_VOLTAGE_KEYS
                    else DSMREntity
                )(
                    description,
                    entry,
                    telegram,
                    *device_class_and_uom(telegram, description),  # type: ignore[arg-type]
                )
                for description in SENSORS
                if description.key not in LIMIT_KEYS
                and description.key not in ELECTRICITY_TOTAL_KEYS
                and is_supported_description(telegram, description, dsmr_version)
                and (
                    (not description.is_gas and not description.is_heat)
                    or CONF_SERIAL_ID_GAS in entry.data
                )
            ]
        )
        async_add_entities(entities)

    add_entities_handler = async_dispatcher_connect(
        hass, EVENT_FIRST_TELEGRAM.format(entry.entry_id), init_async_add_entities
    )
    @callback
    def cancel_pending_discovery() -> None:
        """Remove the first-telegram subscription even when unloaded before discovery."""
        nonlocal add_entities_handler
        if add_entities_handler is not None:
            add_entities_handler()
            add_entities_handler = None

    entry.async_on_unload(cancel_pending_discovery)
    min_time_between_updates = timedelta(
        seconds=entry.options.get(CONF_TIME_BETWEEN_UPDATE, DEFAULT_TIME_BETWEEN_UPDATE)
    )

    @callback
    def _apply_telegram(telegram: Telegram | None) -> None:
        """Apply an accepted telegram or connection transition immediately."""
        nonlocal initialized
        current_topology.update(telegram)
        resolution = current_topology.native_resolution
        previous_resolution = resolution.state
        resolution.update(telegram, dsmr_version)
        # Make all device entities aware of new telegram
        detected_version.update_data(telegram)
        for entity in entities:
            entity.update_data(telegram)
        if resolution.state != previous_resolution:
            _sync_native_current_resolution(registry, entry, resolution)
        # Reconcile before discovery as well as after updating existing entities.
        _sync_phase_voltage_precision(registry, entry, telegram)

        if telegram is not None:
            for i in CURRENT_PHASES:
                current = measured_current(telegram, dsmr_version, i)
                if current is not None and current > 0:
                    entry.runtime_data.observed_phases.add(i)
        update_monitoring_evidence(entry, telegram)
        entry.runtime_data.telegram = telegram
        async_dispatcher_send(hass, EVENT_TELEGRAM.format(entry.entry_id), telegram)

        if not initialized and telegram:
            initialized = True
            async_dispatcher_send(
                hass, EVENT_FIRST_TELEGRAM.format(entry.entry_id), telegram
            )
        elif telegram:
            known_keys = {
                entity.entity_description.key
                for entity in entities
                if isinstance(entity, DSMRDerivedCurrentSensor)
            }
            discovered = list(
                create_derived_current_entities(
                    telegram,
                    entry,
                    dsmr_version,
                    known_keys,
                    topology=current_topology,
                )
            )
            discovered.extend(discover_phase_count(telegram))
            discovered.extend(discover_apparent_power(telegram))
            limit_keys = {e.entity_description.key for e in entities if isinstance(e, DSMRLimitSensor)}
            discovered.extend(create_limit_entities(entry, telegram, limit_keys))
            if discovered:
                entities.extend(discovered)
                async_add_entities(discovered)

        supervision.update(telegram)
        effective_limits.update(telegram)

    @Throttle(min_time_between_updates)
    def _update_throttled(telegram: Telegram) -> None:
        """Rate-limit normal telegrams without delaying connection transitions."""
        _apply_telegram(telegram)

    runtime = entry.runtime_data

    @callback
    def publish_connectivity(connected: bool) -> None:
        """Publish only liveness transitions, independently of measurements."""
        runtime.p1_connected = connected
        async_dispatcher_send(
            hass, EVENT_P1_CONNECTIVITY.format(entry.entry_id), connected
        )

    watchdog = TelegramWatchdog(hass.loop, publish_connectivity)
    entry.async_on_unload(watchdog.close)

    @callback
    def update_entities_telegram(telegram: Telegram | None) -> None:
        """Refresh entities; disconnects and reconnects bypass the throttle."""
        nonlocal force_next_telegram, voltage_seen
        # Null-only frames neither renew nor reset the previous valid deadline.
        # Measurement throttling and invalidation still see the original telegram.
        if isinstance(telegram, Telegram):
            if has_telegram_data(telegram):
                watchdog.received()
        elif not telegram:
            watchdog.reset()

        if telegram:
            if not voltage_seen:
                voltage_seen = any(
                    get_dsmr_object(telegram, 0, f"INSTANTANEOUS_VOLTAGE_L{i}") is not None
                    for i in CURRENT_PHASES
                )
            _update_throttled(telegram, no_throttle=force_next_telegram)
            force_next_telegram = False
        else:
            force_next_telegram = True
            _apply_telegram(telegram)

    supervision = SupervisionMonitor(entry, async_add_entities)
    effective_limits = EffectiveLimitMonitor(hass, entry, async_add_entities)

    # Creates an asyncio.Protocol factory for reading DSMR telegrams from
    # serial and calls update_entities_telegram to update entities on arrival
    protocol = entry.data.get(CONF_PROTOCOL, DSMR_PROTOCOL)
    if CONF_HOST in entry.data:
        if protocol == DSMR_PROTOCOL:
            create_reader = create_tcp_dsmr_reader
        else:
            create_reader = create_rfxtrx_tcp_dsmr_reader
        reader_factory = partial(
            create_reader,
            entry.data[CONF_HOST],
            entry.data[CONF_PORT],
            dsmr_version,
            update_entities_telegram,
            loop=hass.loop,
            keep_alive_interval=60,
        )
    else:
        if protocol == DSMR_PROTOCOL:
            create_reader = create_dsmr_reader
        else:
            create_reader = create_rfxtrx_dsmr_reader
        reader_factory = partial(
            create_reader,
            entry.data[CONF_PORT],
            dsmr_version,
            update_entities_telegram,
            loop=hass.loop,
        )

    async def read_connection() -> None:
        """Scope the transport and stop subscription to one connection."""
        transport, reader = await hass.loop.create_task(reader_factory())
        if not transport:
            return

        @callback
        def close_transport(_event: Event) -> None:
            """Core has already removed the one-time listener before calling us."""
            nonlocal unsubscribe
            unsubscribe = None
            transport.close()

        unsubscribe: Callable[[], None] | None = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, close_transport
        )
        try:
            await reader.wait_closed()
        except CancelledError:
            if unsubscribe is not None:
                # Unload must detach the listener before yielding to shutdown.
                unsubscribe()
                unsubscribe = None
                transport.close()
            await reader.wait_closed()
            raise
        finally:
            if unsubscribe is not None:
                unsubscribe()
                unsubscribe = None

    async def connect_and_reconnect() -> None:
        """Connect to DSMR and keep reconnecting until Home Assistant stops."""
        while hass.state is CoreState.not_running or hass.is_running:
            # Start DSMR asyncio.Protocol reader

            # Reflect connected state in devices state by setting an
            # empty telegram resulting in `unknown` states
            update_entities_telegram({})

            try:
                await read_connection()

                # Reflect disconnect state in devices state by setting an
                # None telegram resulting in `unavailable` states
                update_entities_telegram(None)

                # throttle reconnect attempts
                await asyncio.sleep(DEFAULT_RECONNECT_INTERVAL)

            except (serial.SerialException, OSError):
                # Log any error while establishing connection and drop to retry
                # connection wait
                LOGGER.exception("Error connecting to DSMR")
                # Reflect disconnect state in devices state by setting an
                # None telegram resulting in `unavailable` states
                update_entities_telegram(None)

                # throttle reconnect attempts
                await asyncio.sleep(DEFAULT_RECONNECT_INTERVAL)
            except CancelledError:
                # Reflect disconnect state in devices state by setting an
                # None telegram resulting in `unavailable` states
                update_entities_telegram(None)

                return

    # Can't be hass.async_add_job because job runs forever
    task = asyncio.create_task(connect_and_reconnect())

    @callback
    def reader_finished(_task: asyncio.Task[None]) -> None:
        """Cancel liveness even when the reader stops during retry sleep."""
        watchdog.close()

    task.add_done_callback(reader_finished)

    @callback
    def _async_stop(_: Event) -> None:
        watchdog.close()
        cancel_pending_discovery()
        task.cancel()

    # Make sure task is cancelled on shutdown (or tests complete)
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )

    from .load_sensor import setup_load_sensors

    setup_load_sensors(hass, entry, async_add_entities)

    # Save the task to be able to cancel it when unloading
    entry.runtime_data.task = task


class _DSMRProtocolSensor(SensorEntity):
    """Share diagnostic metadata and the existing electricity meter identity."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry) -> None:
        """Associate this diagnostic with the existing electricity device."""
        device_serial = electricity_meter_id(entry)
        self._attr_unique_id = f"{device_serial}_{self.translation_key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_serial)}, name=DEVICE_NAME_ELECTRICITY
        )


class DSMRVersionSensor(_DSMRProtocolSensor):
    """Expose the recognized protocol version reported by the accepted telegram."""

    _attr_translation_key = "dsmr_version"

    def __init__(self, entry: ConfigEntry, telegram: Telegram | None) -> None:
        """Initialize the detected version without falling back to configuration."""
        super().__init__(entry)
        self._telegram = telegram

    @property
    def native_value(self) -> str | None:
        """Return the validated telegram version, or no value."""
        return _detected_dsmr_version(self._telegram)

    @property
    def available(self) -> bool:
        """Require a recognized version in the current accepted telegram."""
        return self.native_value is not None

    @callback
    def update_data(self, telegram: Telegram | None) -> None:
        """Refresh the reported protocol version after each accepted telegram."""
        self._telegram = telegram
        if self.hass is not None:
            self.async_write_ha_state()


class DSMRConfiguredSensor(_DSMRProtocolSensor):
    """Expose the persisted parser profile for this setup generation."""

    _attr_translation_key = "dsmr_configured"

    def __init__(self, entry: ConfigEntry) -> None:
        """Capture a valid configured profile independently of the reader."""
        super().__init__(entry)
        version = entry.data.get(CONF_DSMR_VERSION)
        self._attr_native_value = (
            version if isinstance(version, str) and version in DSMR_VERSIONS else None
        )
        self._attr_available = self._attr_native_value is not None


class DSMREntity(SensorEntity):
    """Entity reading values from DSMR telegram."""

    _publish_every_telegram = False
    entity_description: DSMRSensorEntityDescription
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        entity_description: DSMRSensorEntityDescription,
        entry: ConfigEntry,
        telegram: Telegram,
        device_class: SensorDeviceClass | None,
        native_unit_of_measurement: str | None,
        serial_id: str = "",
        mbus_id: int = 0,
    ) -> None:
        """Initialize entity."""
        key = entity_description.key
        if key in NATIVE_PHASE_KEYS or key in NATIVE_CURRENT_TOTAL_KEYS:
            designation = ""
            if _has_rms_profile(telegram, entry.data[CONF_DSMR_VERSION]):
                designation = " (RMS)" if key in NATIVE_PHASE_KEYS else " (Σ RMS)"
            self._attr_translation_placeholders = {"measurement_type": designation}
        self.entity_description = entity_description
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = native_unit_of_measurement
        self._entry = entry
        self.telegram: Telegram | None = telegram

        device_serial = (
            entry.data.get(CONF_SERIAL_ID) if mbus_id else electricity_meter_id(entry)
        )
        device_name = DEVICE_NAME_ELECTRICITY
        if entity_description.is_gas:
            if serial_id:
                device_serial = serial_id
            else:
                device_serial = entry.data.get(CONF_SERIAL_ID_GAS)
            device_name = DEVICE_NAME_GAS
        if entity_description.is_water:
            if serial_id:
                device_serial = serial_id
            device_name = DEVICE_NAME_WATER
        if entity_description.is_heat:
            if serial_id:
                device_serial = serial_id
            device_name = DEVICE_NAME_HEAT
        if device_serial is None:
            device_serial = entry.entry_id

        self._device_serial = device_serial
        self._device_name = device_name
        self._dutch_electricity_meter = (
            not (
                entity_description.is_gas
                or entity_description.is_water
                or entity_description.is_heat
            )
            and entry.data[CONF_DSMR_VERSION] in _DUTCH_DSMR_VERSIONS
        )
        self._device_model = (
            _get_dsmr_device_model(telegram, entry.data[CONF_DSMR_VERSION])
            if not (
                entity_description.is_gas
                or entity_description.is_water
                or entity_description.is_heat
            )
            else None
        )
        self._superseded_serial: str | None = None
        self._identified_meter: ElectricityMeterIdentification | None = (
            identify_electricity_meter(telegram)
            if self._dutch_electricity_meter
            else None
        )
        self._p1_manufacturer = (
            identify_p1_manufacturer(telegram) if self._device_model is not None else None
        )
        self._attr_device_info = self._build_device_info()
        self._device_info_needs_sync = False
        self._mbus_id = mbus_id
        self._bound_gas_serial = (
            serial_id if mbus_id and entity_description.is_gas
            and entry.data.get(CONF_SERIAL_ID_GAS) is None else ""
        )
        dsmr_version = entry.data.get(CONF_DSMR_VERSION, "")
        self._native_electricity_total_supported = (
            entity_description.dsmr_versions is None
            or dsmr_version in entity_description.dsmr_versions
        )
        self._electricity_total_tariff_references = electricity_total_tariff_references(
            entity_description.key, dsmr_version
        )
        if mbus_id != 0:
            if serial_id:
                self._attr_unique_id = f"{device_serial}"
            else:
                self._attr_unique_id = f"{device_serial}_{mbus_id}"
        else:
            self._attr_unique_id = f"{device_serial}_{entity_description.key}"

    def _build_device_info(self) -> DeviceInfo:
        """Build meter metadata without changing its registry identifier."""
        if self._identified_meter is not None:
            info = dict(
                identifiers={(DOMAIN, self._device_serial)},
                name=self._device_name,
                model=self._identified_meter.model or self._device_model,
                serial_number=self._identified_meter.equipment_identifier,
            )
            if self._identified_meter.manufacturer is not None:
                info["manufacturer"] = self._identified_meter.manufacturer
            return DeviceInfo(**info)
        if self._device_model is not None:
            return DeviceInfo(
                identifiers={(DOMAIN, self._device_serial)},
                name=self._device_name,
                model=self._device_model,
            )
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_serial)}, name=self._device_name
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Add documented header manufacturer only to unambiguous metadata."""
        info = self._verified_device_info()
        if self._p1_manufacturer is None:
            return info
        fields = info.as_dict()
        model = fields.get("model") or ""
        if fields.get("manufacturer") is not None or not model.startswith("DSMR "):
            return info
        candidate = self._identified_meter
        if (
            candidate is not None
            and fields.get("serial_number") != candidate.equipment_identifier
        ):
            return info
        fields["manufacturer"] = self._p1_manufacturer
        return DeviceInfo(**fields)

    def _can_apply_meter(
        self,
        existing: dr.DeviceEntry,
        candidate: ElectricityMeterIdentification,
    ) -> bool:
        """Allow a serial change only for this reader's provisional identity."""
        if existing.manufacturer not in (None, candidate.manufacturer):
            return False
        model = existing.model
        physical_model = model is not None and not model.startswith("DSMR ")
        if physical_model and model != candidate.model:
            return False
        if existing.serial_number in (None, candidate.equipment_identifier):
            return True
        return (
            candidate.model is not None
            and not physical_model
            and existing.serial_number == self._superseded_serial
            and existing.manufacturer in (None, self._p1_manufacturer)
        )

    def _verified_device_info(self) -> DeviceInfo:
        """Preserve verified registry metadata across reloads or conflicting data."""
        if self._device_model is None or self.hass is None:
            return self._attr_device_info

        registry = dr.async_get(self.hass)
        existing = _get_entry_device(registry, self._entry, self._device_serial)
        if existing is None:
            return self._attr_device_info

        candidate = self._identified_meter
        if candidate is None:
            # A matching header alone must not freeze the protocol model.
            if (
                existing.serial_number is None
                and existing.manufacturer in (None, self._p1_manufacturer)
                and (existing.model is None or existing.model.startswith("DSMR "))
            ):
                return self._attr_device_info
        elif candidate.model is None and existing.serial_number in (
            None,
            candidate.equipment_identifier,
        ):
            info = self._attr_device_info.as_dict()
            if existing.manufacturer:
                info["manufacturer"] = existing.manufacturer
            if existing.model and not existing.model.startswith("DSMR "):
                info["model"] = existing.model
            return DeviceInfo(**info)
        elif self._can_apply_meter(existing, candidate):
            return self._attr_device_info

        return DeviceInfo(
            identifiers={(DOMAIN, self._device_serial)},
            name=self._device_name,
            manufacturer=existing.manufacturer,
            model=existing.model,
            serial_number=existing.serial_number,
        )

    @callback
    def _sync_device_info(self) -> bool:
        """Apply changed metadata, returning whether the device was found."""
        assert self.hass is not None
        device_registry = dr.async_get(self.hass)
        device = _get_entry_device(device_registry, self._entry, self._device_serial)
        if device is None:
            return False

        device_fields = self.device_info.as_dict()
        changes = {
            field: device_fields[field]
            for field in ("manufacturer", "model", "serial_number")
            if field in device_fields
            and getattr(device, field) != device_fields[field]
        }
        if changes:
            device_registry.async_update_device(device.id, **changes)
        return True

    @callback
    def update_data(self, telegram: Telegram | None) -> None:
        """Refresh version and verified meter metadata without redundant writes."""
        self.telegram = telegram
        if telegram is not None and self._device_model is not None:
            self._device_model = _get_dsmr_device_model(
                telegram, self._entry.data[CONF_DSMR_VERSION]
            )
            identification = (
                identify_electricity_meter(telegram)
                if self._dutch_electricity_meter
                else None
            )
            previous = self._identified_meter
            if identification is not None:
                if previous is None or previous.equipment_identifier == identification.equipment_identifier:
                    self._identified_meter = identification
                elif previous.model is None and identification.model is not None:
                    self._superseded_serial = previous.equipment_identifier
                    self._identified_meter = identification
            manufacturer = identify_p1_manufacturer(telegram)
            if self._p1_manufacturer is None and manufacturer is not None:
                self._p1_manufacturer = manufacturer
                self._device_info_needs_sync = True
            new_device_info = self._build_device_info()
            if new_device_info != self._attr_device_info:
                self._attr_device_info = new_device_info
                self._device_info_needs_sync = True
            if self.hass is not None and self._device_info_needs_sync:
                try:
                    self._device_info_needs_sync = not self._sync_device_info()
                except (HomeAssistantError, RuntimeError):
                    LOGGER.warning(
                        "Unable to synchronize DSMR device metadata; "
                        "will retry on the next telegram"
                    )

        if self.hass and (
            telegram is None
            or self.entity_description.key in ELECTRICITY_TOTAL_KEYS
            or self._publish_every_telegram
            # A missing phase power sample must replace the previous state.
            or self.entity_description.key in _PHASE_POWER_KEYS
            or self._bound_gas_serial
            or self.entity_description.key in DERIVED_CURRENT_KEYS
            or self.entity_description.key == "net_electricity_balance"
            or get_dsmr_object(
                telegram, self._mbus_id, self.entity_description.obis_reference
            )
        ):
            self.async_write_ha_state()


    def _matches_bound_gas_meter(self) -> bool:
        """Reject conflicting meter or medium reports for an identified gas channel."""
        if not self._bound_gas_serial:
            return True
        if not self.telegram:
            return False
        device = self.telegram.get_mbus_device_by_channel(self._mbus_id)
        medium = getattr(getattr(device, "MBUS_DEVICE_TYPE", None), "value", None)
        return medium == MbusDeviceType.GAS and _mbus_identifier(device) in (
            "", self._bound_gas_serial
        )

    def get_dsmr_object_attr(self, attribute: str) -> str | None:
        """Read attribute from last received telegram for this DSMR object."""
        if not self._matches_bound_gas_meter():
            return None
        # Get the object
        dsmr_object = get_dsmr_object(
            self.telegram, self._mbus_id, self.entity_description.obis_reference
        )
        if dsmr_object is None:
            return None

        # Get the attribute value if the object has it
        attr: str | None = getattr(dsmr_object, attribute)
        return attr

    @staticmethod
    def _finite_number(value: object) -> float | None:
        """Return a finite numeric reading, or None for invalid data."""
        try:
            numeric_value = float(value)
        except (OverflowError, TypeError, ValueError):
            return None
        return numeric_value if math.isfinite(numeric_value) else None

    def _electricity_total_value(self) -> float | None:
        """Read a native total or sum every required tariff register."""
        native_total = (
            get_dsmr_object(
                self.telegram, self._mbus_id, self.entity_description.obis_reference
            )
            if self._native_electricity_total_supported
            else None
        )
        if native_total is not None:
            value = self._finite_number(getattr(native_total, "value", None))
            return round(value, DEFAULT_PRECISION) if value is not None else None

        if self._electricity_total_tariff_references is None:
            return None

        total = 0.0
        for obis_reference in self._electricity_total_tariff_references:
            tariff = get_dsmr_object(self.telegram, self._mbus_id, obis_reference)
            if tariff is None:
                return None
            value = self._finite_number(getattr(tariff, "value", None))
            if value is None:
                return None
            total += value
            if not math.isfinite(total):
                return None

        return round(total, DEFAULT_PRECISION)

    def _net_electricity_balance(self) -> float | None:
        """Calculate net energy from the canonical import and export totals."""
        totals = {
            entity.entity_description.key: entity.native_value
            for entity in create_electricity_total_entities(
                self.telegram, self._entry, self._entry.data[CONF_DSMR_VERSION]
            )
        }
        imported = totals.get("electricity_imported_total")
        exported = totals.get("electricity_exported_total")
        if imported is None or exported is None:
            return None
        balance = imported - exported
        return round(balance, DEFAULT_PRECISION) if math.isfinite(balance) else None

    @property
    def available(self) -> bool:
        """Return whether the entity has usable data."""
        if self.telegram is None or not self._matches_bound_gas_meter():
            return False
        if self.entity_description.key in _PHASE_POWER_KEYS:
            # Distinguish an accepted (possibly empty) telegram from the
            # reader's empty reconnect placeholder.
            return isinstance(self.telegram, Telegram) or bool(self.telegram)
        if self.entity_description.key in ELECTRICITY_TOTAL_KEYS:
            return self._electricity_total_value() is not None
        if self.entity_description.key == "net_electricity_balance":
            return self._net_electricity_balance() is not None
        if self.entity_description.obis_reference == "TEXT_MESSAGE":
            return self.get_dsmr_object_attr("value") is not None
        return True

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        """Return the complete text message without the entity-state length limit."""
        if self.entity_description.obis_reference != "TEXT_MESSAGE":
            return None

        value = self.get_dsmr_object_attr("value")
        return {"text_message": value} if value is not None else None

    @property
    def native_value(self) -> StateType:
        """Return the state of sensor, if available, translate if needed."""
        if self.entity_description.key in _PHASE_POWER_KEYS:
            return self._directional_power_value()
        if self.entity_description.key in ELECTRICITY_TOTAL_KEYS:
            return self._electricity_total_value()
        if self.entity_description.key == "net_electricity_balance":
            return self._net_electricity_balance()

        if self.entity_description.obis_reference == "TEXT_MESSAGE":
            value = self.get_dsmr_object_attr("value")
            return value[:_MAX_TEXT_MESSAGE_STATE_LENGTH] if value is not None else None

        value: StateType
        if (value := self.get_dsmr_object_attr("value")) is None:
            return None

        if self.entity_description.obis_reference == "ELECTRICITY_ACTIVE_TARIFF":
            return self.translate_tariff(value, self._entry.data[CONF_DSMR_VERSION])

        try:
            value = round(float(value), DEFAULT_PRECISION)
        except (OverflowError, TypeError, ValueError):
            if self.state_class == SensorStateClass.TOTAL_INCREASING:
                return None
        else:
            if (
                self.state_class == SensorStateClass.TOTAL_INCREASING
                and not math.isfinite(value)
            ):
                return None

        return value

    def _directional_power_value(self) -> float | None:
        """Read the current directional register in its registered power unit."""
        unit = self.native_unit_of_measurement
        if unit is None or unit not in _PHASE_POWER_UNITS:
            return None
        value = _current_reading(
            self.telegram,
            self.entity_description.obis_reference,
            _PHASE_POWER_UNITS[unit],
        )
        return round(value, DEFAULT_PRECISION) if value is not None else None

    @staticmethod
    def translate_tariff(value: str, dsmr_version: str) -> str | None:
        """Convert 2/1 to normal/low depending on DSMR version."""
        # DSMR V5B: Note: In Belgium values are swapped:
        # DSMR V5EONHU: Note: In EON HUngary values are swapped:
        # Rate code 2 is used for low rate and rate code 1 is used for normal rate.
        if dsmr_version in ("5B", "5EONHU"):
            if value == "0001":
                value = "0002"
            elif value == "0002":
                value = "0001"
        # DSMR V2.2: Note: Rate code 1 is used for low rate and rate code 2 is
        # used for normal rate.
        if value == "0002":
            return "normal"
        if value == "0001":
            return "low"

        return None


class DSMRPhaseVoltageSensor(DSMREntity):
    """Adapt only the default display precision of an existing phase voltage."""

    @property
    def suggested_display_precision(self) -> int:
        """Use the original register rather than the rounded native value."""
        return _phase_voltage_precision(self.telegram, self.entity_description.key)

    def get_initial_entity_options(self) -> er.EntityOptionsType | None:
        """Initialize the integration-owned marker for a newly registered voltage."""
        options = super().get_initial_entity_options()
        return {
            **(options or {}),
            DOMAIN: {_PHASE_VOLTAGE_PRECISION_OPTION: self.suggested_display_precision},
        }


LIMIT_KEYS = {"belgium_max_current_per_phase", *(f"fuse_threshold_l{i}" for i in CURRENT_PHASES)}


def create_limit_entities(
    entry: ConfigEntry, telegram: Telegram, known: set[str] | None = None
) -> list[DSMREntity]:
    """Discover regional supervision only when the meter supplies its register."""
    version = entry.data[CONF_DSMR_VERSION]
    return [
        DSMRLimitSensor(d, entry, telegram, SensorDeviceClass.CURRENT, UnitOfElectricCurrent.AMPERE)
        for d in SENSORS
        if d.key in LIMIT_KEYS and version in d.dsmr_versions
        and (not known or d.key not in known)
        and get_dsmr_object(telegram, 0, d.obis_reference) is not None
    ]


class DSMRLimitSensor(DSMREntity):
    """Display the live supervision threshold or unavailable."""

    _publish_every_telegram = True

    @property
    def suggested_display_precision(self) -> int | None:
        """Use whole-ampere presentation only for whole-ampere readings."""
        value = self.native_value
        return 0 if value is not None and value.is_integer() else None

    @property
    def _limit(self) -> tuple[float | None, str | None]:
        """Return the threshold and its provenance from the accepted telegram."""
        key = self.entity_description.key
        phase = int(key[-1]) if key.startswith("fuse_threshold_l") else 1
        value = connection.supervision_limit(self.telegram, self._entry.data[CONF_DSMR_VERSION], phase)
        return (value, "meter_supervision") if value is not None else (None, None)

    @property
    def native_value(self) -> float | None:
        """Expose the unrounded live threshold in amperes."""
        return self._limit[0]

    @property
    def available(self) -> bool:
        """Require a valid active supervision threshold."""
        return self.native_value is not None

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Expose supervision provenance only while the threshold is valid."""
        return {"limit_source": self._limit[1]}


class DSMRApparentPowerSensor(DSMREntity):
    """Expose apparent power derived from one accepted meter telegram."""

    _publish_every_telegram = True

    def __init__(
        self, description: DSMRSensorEntityDescription, entry: ConfigEntry, telegram: Telegram
    ) -> None:
        """Keep the new VA sensors on the existing electricity meter device."""
        super().__init__(
            description, entry, telegram, SensorDeviceClass.APPARENT_POWER,
            UnitOfApparentPower.VOLT_AMPERE,
        )

    @property
    def native_value(self) -> StateType:
        """Return the unrounded VA magnitude or withhold invalid data."""
        return _apparent_power_value(
            self.telegram, self._entry.data[CONF_DSMR_VERSION], self.entity_description.key
        )

    @property
    def available(self) -> bool:
        """Require usable contemporaneous source data."""
        return self.native_value is not None


class DSMRDerivedCurrentSensor(DSMREntity):
    """Publish current derived from one accepted telegram on the meter device."""

    def __init__(
        self,
        description: DSMRSensorEntityDescription,
        entry: ConfigEntry,
        telegram: Telegram,
        *,
        topology: _CurrentTopology | None = None,
    ) -> None:
        """Use the meter's topology, including phases confirmed before discovery."""
        super().__init__(
            description,
            entry,
            telegram,
            SensorDeviceClass.CURRENT,
            UnitOfElectricCurrent.AMPERE,
        )
        self._owns_topology = topology is None
        self._topology = topology if topology is not None else _CurrentTopology()
        if self._owns_topology:
            self._topology.update(telegram)
            self._topology.native_resolution.update(
                telegram, entry.data[CONF_DSMR_VERSION]
            )

    @property
    def suggested_display_precision(self) -> int:
        """Suggest whole amperes only for established native-total capability."""
        if (
            self.entity_description.key in NATIVE_CURRENT_TOTAL_KEYS
            and self._topology.native_resolution.state == "whole"
        ):
            return 0
        return 3

    def get_initial_entity_options(self) -> er.EntityOptionsType | None:
        """Store only nonidentifying resolution evidence on native totals."""
        options = super().get_initial_entity_options()
        if self.entity_description.key not in NATIVE_CURRENT_TOTAL_KEYS:
            return options
        return {
            **(options or {}),
            DOMAIN: {_NATIVE_RESOLUTION_OPTION: self._topology.native_resolution.state},
        }

    @callback
    def update_data(self, telegram: Telegram | None) -> None:
        """Update standalone topology and publish the current telegram."""
        if self._owns_topology:
            self._topology.update(telegram)
            self._topology.native_resolution.update(
                telegram, self._entry.data[CONF_DSMR_VERSION]
            )
        super().update_data(telegram)

    @property
    def native_value(self) -> StateType:
        """Return the unrounded estimate or scalar sum for this telegram."""
        key = self.entity_description.key
        version = self._entry.data[CONF_DSMR_VERSION]
        phases = _profile_phases(self.telegram, version, key, self._topology)
        if version == "5B" and phases is None:
            return None
        result = _derived_current_value(self.telegram, key, phases)
        # Keep the aggregate P/U and topology contracts strictly unchanged.
        if (
            result is None
            and key in _CALCULATED_PHASE_KEYS
            and _has_verified_zero_phase(self.telegram, version, int(key[-1]))
        ):
            return 0.0
        if (
            result is not None
            and key in NATIVE_CURRENT_TOTAL_KEYS
            and self._topology.native_resolution.state == "whole"
            and result.is_integer()
        ):
            return int(result)
        return result

    @property
    def available(self) -> bool:
        """Invalidate missing, ambiguous or malformed current readings."""
        return self.native_value is not None

PHASE_COUNT_DESCRIPTION = DSMRSensorEntityDescription(
    key="electricity_phase_count",
    translation_key="electricity_phase_count",
    obis_reference="INSTANTANEOUS_VOLTAGE_L1",
    entity_category=EntityCategory.DIAGNOSTIC,
    suggested_display_precision=0,
    icon="mdi:transmission-tower",
)


class DSMRPhaseCountSensor(DSMREntity):
    """Count energized phases in a complete voltage report."""

    _publish_every_telegram = True

    @property
    def native_value(self) -> int | None:
        """Return the number of positive readings from the current telegram."""
        count = 0
        for phase in CURRENT_PHASES:
            voltage = _current_reading(
                self.telegram, f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1}
            )
            if voltage is None:
                return None
            count += voltage > 0
        return count or None

    @property
    def available(self) -> bool:
        """Require a complete valid report with an energized phase."""
        return self.native_value is not None

class DSMRReportedPhaseCount(DSMRPhaseCountSensor):
    """Count reported phase channels, independently of physical topology."""

    @property
    def native_value(self) -> int | None:
        """Return the number of valid reported phases in the latest snapshot."""
        return _reported_phase_count(self.telegram)


def measured_current(telegram: Telegram | None, version: str, phase: int) -> float | None:
    """Exclude the ambiguous forced-zero L2 channel on Fluvius 3×230 V."""
    current = _native_phase_current(telegram, phase)
    if version == "5B" and phase == 2 and current == 0:
        voltage = _current_reading(telegram, "INSTANTANEOUS_VOLTAGE_L2", {"V": 1})
        if not voltage:
            return None
    return current


class DSMRCurrentPhaseCount(DSMRPhaseCountSensor):
    """Count nonzero measured currents irrespective of flow direction."""

    @property
    def native_value(self) -> int | None:
        readings = [measured_current(self.telegram, self._entry.data[CONF_DSMR_VERSION], i) for i in CURRENT_PHASES]
        if None in readings:
            return None
        return sum(value > 0 for value in readings if value is not None)


def _activity_sign(
    telegram: Telegram | None, reference: str, units: dict[str, float]
) -> bool | None:
    """Distinguish positive, exact zero and invalid decoded measurements."""
    register = get_dsmr_object(telegram, 0, reference)
    try:
        value = getattr(register, "value", None)
        if isinstance(value, bool) or not isinstance(value, (Decimal, int, float)):
            return None
        number = Decimal.from_float(value) if isinstance(value, float) else Decimal(value)
        if not number.is_finite() or (number.is_signed() and not number.is_zero()):
            return None
        if _current_reading(telegram, reference, units) is None:
            return None
    except (AttributeError, IndexError, KeyError):
        return None
    return not number.is_zero()


def _estimated_phase_activity(telegram: Telegram, phase: int) -> bool | None:
    """Classify a supported P/U estimate without losing tiny positive evidence."""
    voltage = _activity_sign(telegram, f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1})
    if voltage is not True:
        return None
    imported, exported = (
        _activity_sign(
            telegram, f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_{direction}",
            {"W": 1, "kW": 1000},
        )
        for direction in ("POSITIVE", "NEGATIVE")
    )
    if imported is None or exported is None or (imported and exported):
        return None
    if _calculated_phase_currents(telegram, phase) is None:
        return None
    # Positive power / positive voltage is positive even if float underflows.
    return imported or exported


def _verified_idle_activity(telegram: Telegram, version: str, phase: int) -> bool:
    """Require the existing exact-zero exception, with all raw objects valid."""
    if version != "5":
        return False
    references = (
        (f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1}),
        (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE", {"W": 1, "kW": 1000}),
        (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE", {"W": 1, "kW": 1000}),
    )
    return all(
        _activity_sign(telegram, reference, units) is False
        for reference, units in references
    ) and _has_verified_zero_phase(telegram, version, phase)


def _phase_current_activity(
    telegram: Telegram, version: str, phase: int, *, estimate_supported: bool
) -> bool | None:
    """Combine valid independent evidence without equating unknown with idle."""
    measured = _activity_sign(telegram, f"INSTANTANEOUS_CURRENT_L{phase}", {"A": 1})
    if measured is True:
        return True
    if version in _ACTIVITY_NATIVE_ONLY_PROFILES:
        return measured
    if not estimate_supported:
        return None
    estimate = _estimated_phase_activity(telegram, phase)
    if estimate is True:
        return True
    if measured is False and estimate is False:
        return False
    if measured is False and _verified_idle_activity(telegram, version, phase):
        return False
    return None


def _current_activity_phase_count(
    telegram: Telegram | None, version: str
) -> int | None:
    """Count all three classifiable channels from the current accepted snapshot."""
    if not telegram or version not in (
        _ACTIVITY_NATIVE_ONLY_PROFILES | _ACTIVITY_ESTIMATE_PROFILES
    ):
        return None
    # Match the existing per-phase P/U restriction for Belgian Aron wiring.
    estimate_supported = version in _ACTIVITY_ESTIMATE_PROFILES and (
        version != "5B"
        or all(
            _activity_sign(telegram, f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1})
            is True
            and (_current_reading(telegram, f"INSTANTANEOUS_VOLTAGE_L{phase}", {"V": 1}) or 0) > 0
            for phase in CURRENT_PHASES
        )
    )
    readings = [
        _phase_current_activity(
            telegram, version, phase, estimate_supported=estimate_supported
        )
        for phase in CURRENT_PHASES
    ]
    if None in readings:
        return None
    return sum(value is True for value in readings)


class DSMRCurrentActivityPhaseCount(DSMRPhaseCountSensor):
    """Count current activity without changing measured RMS or protection logic."""

    @property
    def native_value(self) -> int | None:
        """Return the number of channels with current evidence in this telegram."""
        return _current_activity_phase_count(
            self.telegram, self._entry.data[CONF_DSMR_VERSION]
        )


class DSMRInstalledPhaseCount(DSMRPhaseCountSensor):
    """Three independently measured current-carrying phases prove membership."""

    @property
    def native_value(self) -> int | None:
        return 3 if len(self._entry.runtime_data.observed_phases) == 3 else None
