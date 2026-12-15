"""Regression tests for private Dutch electricity meter identification."""

import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from dsmr import sensor as sensor_module
from dsmr.meter_identification import identify_electricity_meter
from dsmr.sensor import (
    DSMRConfiguredSensor,
    DSMREntity,
    DSMRSensorEntityDescription,
    DSMRVersionSensor,
)
from dsmr_parser import telegram_specifications
from dsmr_parser.objects import P1Identification, Telegram
from dsmr_parser.parsers import TelegramParser
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.helpers.entity_platform import EntityPlatform

_SYNTHETIC_NUMBER = "E0054" + "0" * 12
_SYNTHETIC_HEX = _SYNTHETIC_NUMBER.encode("ascii").hex()


def test_sensor_import_without_typing_undefined() -> None:
    """Start the platform when the Home Assistant typing module lacks Undefined."""
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "import homeassistant.components.sensor; "
            "import homeassistant.helpers.device_registry; "
            "from homeassistant.helpers import typing as ha_typing; "
            "ha_typing.__dict__.pop('Undefined', None); "
            "import dsmr.sensor",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr


def _telegram(encoded: object = None, version: str = "50") -> SimpleNamespace:
    """Return a synthetic P1 telegram with optional meter identification."""
    return SimpleNamespace(
        EQUIPMENT_IDENTIFIER=SimpleNamespace(value=encoded),
        P1_MESSAGE_HEADER=SimpleNamespace(value=version),
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value=1.0, unit="kWh"),
    )


def _electricity_sensor(
    telegram: SimpleNamespace, dsmr_version: str = "5"
) -> DSMREntity:
    """Create a sensor sharing the existing electricity meter identity."""
    description = DSMRSensorEntityDescription(
        key="electricity_used_tariff_1",
        obis_reference="ELECTRICITY_USED_TARIFF_1",
        device_class=SensorDeviceClass.ENERGY,
    )
    entry = SimpleNamespace(
        data={"serial_id": "synthetic-config-id", "dsmr_version": dsmr_version},
        entry_id="synthetic-entry",
    )
    return DSMREntity(
        description, entry, telegram, SensorDeviceClass.ENERGY, "kWh"
    )


class _DeviceRegistry:
    """Simulate a persisted Home Assistant device registry entry."""

    def __init__(
        self,
        *,
        model: str = "DSMR 5 (configured)",
        manufacturer: str | None = None,
        serial_number: str | None = None,
    ) -> None:
        """Create a device whose registry identifier must remain stable."""
        self.device = SimpleNamespace(
            id="synthetic-device", model=model,
            manufacturer=manufacturer, serial_number=serial_number,
        )
        self.updates: list[dict[str, str]] = []
        self.fail_next_update = False

    def async_get_device_by_identifier(
        self, *, identifier: tuple[str, str], config_entry_id: str
    ) -> SimpleNamespace:
        """Require the modern lookup scoped to the owning config entry."""
        assert identifier == ("dsmr", "synthetic-config-id")
        assert config_entry_id == "synthetic-entry"
        return self.device

    def async_get_device(self, **kwargs: object) -> None:
        """Fail if production code calls the deprecated API on a modern registry."""
        raise AssertionError("Deprecated global device lookup must not be used")

    def async_update_device(self, device_id: str, **changes: str) -> None:
        """Record actual metadata writes and update the simulated device."""
        assert device_id == self.device.id
        if self.fail_next_update:
            self.fail_next_update = False
            raise RuntimeError("Synthetic registry update failure")
        self.updates.append(changes)
        for field, value in changes.items():
            setattr(self.device, field, value)


@pytest.mark.parametrize("specification_name", ["V2_2", "V4", "V5"])
def test_pinned_parser_exposes_hex_identifier(specification_name: str) -> None:
    """Use the real pinned parser's EQUIPMENT_IDENTIFIER.value contract."""
    specification_variant = getattr(telegram_specifications, specification_name)
    specification = next(
        item for item in specification_variant["objects"]
        if item.get("value_name") == "EQUIPMENT_IDENTIFIER"
    )
    obis_object = specification["value_parser"].parse(
        f"0-0:96.1.1({_SYNTHETIC_HEX})"
    )
    telegram = Telegram()
    telegram.add(specification["obis_reference"], obis_object, "EQUIPMENT_IDENTIFIER")

    assert telegram.EQUIPMENT_IDENTIFIER.value == _SYNTHETIC_HEX
    assert identify_electricity_meter(telegram).model == "AM550-TD2.04"


def test_full_synthetic_iskra_telegram_is_identified() -> None:
    """Parse the supplied header format with a synthetic meter number."""
    telegram_text = (
        "/ISK5\\2M550T-1013\r\n\r\n"
        "1-3:0.2.8(50)\r\n"
        f"0-0:96.1.1({_SYNTHETIC_HEX})\r\n"
        "1-0:1.8.1(000000.000*kWh)\r\n"
        "!0000\r\n"
    )
    telegram = TelegramParser(
        telegram_specifications.V5, apply_checksum_validation=False
    ).parse(telegram_text)

    identification = identify_electricity_meter(telegram)
    assert identification is not None
    assert identification.manufacturer == "Iskraemeco"
    assert identification.model == "AM550-TD2.04"
    assert telegram.P1_MESSAGE_HEADER.value == "50"


def test_known_meter_populates_device_info_without_changing_identity() -> None:
    """Expose the verified physical model and complete meter number locally."""
    sensor = _electricity_sensor(_telegram(_SYNTHETIC_HEX))
    metadata = sensor.device_info.as_dict()

    assert metadata["identifiers"] == {("dsmr", "synthetic-config-id")}
    assert sensor.unique_id == "synthetic-config-id_electricity_used_tariff_1"
    assert metadata["manufacturer"] == "Iskraemeco"
    assert metadata["model"] == "AM550-TD2.04"
    assert metadata["serial_number"] == _SYNTHETIC_NUMBER
    assert "sw_version" not in metadata and "hw_version" not in metadata


@pytest.mark.parametrize("dsmr_version", ["5B", "5L", "5S", "Q3D", "5EONHU"])
def test_non_dutch_variants_do_not_use_the_mapping(dsmr_version: str) -> None:
    """Reject an E0054-shaped value in a non-Dutch configuration."""
    sensor = _electricity_sensor(_telegram(_SYNTHETIC_HEX), dsmr_version)

    assert sensor.device_info.model.startswith(f"DSMR {dsmr_version} ")
    fields = sensor.device_info.as_dict()
    assert "manufacturer" not in fields
    assert "serial_number" not in fields


@pytest.mark.parametrize(
    "encoded",
    [
        None, "", "0", "z" * 34, _SYNTHETIC_HEX[:-1],
        _SYNTHETIC_HEX + "00", " " + _SYNTHETIC_HEX,
        "４" * 34,
        (b"\xff" * 17).hex(),
        ("E0054" + "0" * 11).encode().hex(),
        ("E0054" + "0" * 11 + "X").encode().hex(),
        ("A0054" + "0" * 12).encode().hex(),
        123,
    ],
)
def test_unrecognized_or_invalid_identifiers_keep_protocol_fallback(
    encoded: object,
) -> None:
    """Reject non-Dutch, malformed, missing and unknown meter identifiers."""
    telegram = _telegram(encoded)
    assert identify_electricity_meter(telegram) is None
    sensor = _electricity_sensor(telegram)
    assert sensor.device_info.model == (
        "DSMR 5 (configured; telegram reports 5.0)"
    )
    fields = sensor.device_info.as_dict()
    assert "manufacturer" not in fields
    assert "serial_number" not in fields


def test_missing_telegram_has_no_identification() -> None:
    """Keep meter setup safe when no telegram has arrived."""
    assert identify_electricity_meter(None) is None


def test_late_identification_updates_registry_only_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Update the existing device on a later valid telegram, once per change."""
    registry = _DeviceRegistry()
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    first_sensor = _electricity_sensor(_telegram())
    other_sensor = _electricity_sensor(_telegram())
    for entity in (first_sensor, other_sensor):
        entity.hass = SimpleNamespace()
        entity.async_write_ha_state = MagicMock()

    valid_telegram = _telegram(_SYNTHETIC_HEX)
    first_sensor.update_data(valid_telegram)
    other_sensor.update_data(valid_telegram)
    first_sensor.update_data(valid_telegram)

    assert registry.updates == [{
        "manufacturer": "Iskraemeco", "model": "AM550-TD2.04",
        "serial_number": _SYNTHETIC_NUMBER,
    }]
    assert first_sensor.device_info.model == "AM550-TD2.04"


def test_device_info_serialization_updates_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use the supported DeviceInfo serialization when updating metadata."""
    registry = _DeviceRegistry()
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    sensor = _electricity_sensor(_telegram())
    sensor.hass = SimpleNamespace()
    sensor.async_write_ha_state = MagicMock()

    sensor.update_data(_telegram(_SYNTHETIC_HEX))

    assert registry.updates == [{
        "manufacturer": "Iskraemeco", "model": "AM550-TD2.04",
        "serial_number": _SYNTHETIC_NUMBER,
    }]
    assert sensor.device_info.identifiers == {("dsmr", "synthetic-config-id")}


def test_registry_update_retries_after_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retry the same metadata on the next telegram after a registry error."""
    registry = _DeviceRegistry()
    registry.fail_next_update = True
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    sensor = _electricity_sensor(_telegram())
    sensor.hass = SimpleNamespace()
    sensor.async_write_ha_state = MagicMock()
    valid_telegram = _telegram(_SYNTHETIC_HEX)

    sensor.update_data(valid_telegram)
    assert registry.updates == []
    sensor.async_write_ha_state.assert_called_once()
    assert sensor.native_value == 1.0

    sensor.update_data(valid_telegram)
    sensor.update_data(valid_telegram)
    assert len(registry.updates) == 1
    assert registry.device.model == "AM550-TD2.04"
    assert sensor.async_write_ha_state.call_count == 3


def test_missing_identifier_does_not_clear_verified_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retain verified information during missing data and on reload."""
    registry = _DeviceRegistry(
        model="AM550-TD2.04", manufacturer="Iskraemeco",
        serial_number=_SYNTHETIC_NUMBER,
    )
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    sensor = _electricity_sensor(_telegram())
    sensor.hass = SimpleNamespace()
    sensor.async_write_ha_state = MagicMock()

    assert sensor.device_info.model == "AM550-TD2.04"
    sensor.update_data(_telegram())

    assert registry.updates == []
    assert sensor.device_info.serial_number == _SYNTHETIC_NUMBER


@pytest.mark.parametrize(
    ("manufacturer", "model", "serial_number"),
    [
        ("Another maker", "DSMR 5 (configured)", None),
        (None, "Directly reported model", None),
        (None, "DSMR 5 (configured)", "another-meter"),
    ],
)
def test_conflicting_registered_identification_takes_precedence(
    monkeypatch: pytest.MonkeyPatch,
    manufacturer: str | None,
    model: str,
    serial_number: str | None,
) -> None:
    """Avoid replacing direct or previously verified device information."""
    registry = _DeviceRegistry(
        model=model, manufacturer=manufacturer, serial_number=serial_number
    )
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    sensor = _electricity_sensor(_telegram(_SYNTHETIC_HEX))
    sensor.hass = SimpleNamespace()
    sensor.async_write_ha_state = MagicMock()

    assert sensor.device_info.model == model
    sensor.update_data(_telegram(_SYNTHETIC_HEX))
    assert registry.updates == []


def test_conflicting_later_identifier_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not swap a known meter number on a contradictory telegram."""
    registry = _DeviceRegistry(
        model="AM550-TD2.04", manufacturer="Iskraemeco",
        serial_number=_SYNTHETIC_NUMBER,
    )
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    sensor = _electricity_sensor(_telegram(_SYNTHETIC_HEX))
    sensor.hass = SimpleNamespace()
    sensor.async_write_ha_state = MagicMock()
    different_number = ("E0054" + "1" * 12).encode().hex()

    sensor.update_data(_telegram(different_number))

    assert registry.updates == []
    assert sensor.device_info.serial_number == _SYNTHETIC_NUMBER


def test_protocol_version_remains_on_existing_electricity_device() -> None:
    """Keep the DSMR version accessible without misusing hardware or firmware."""
    entry = SimpleNamespace(
        data={"serial_id": "synthetic-config-id", "dsmr_version": "5"},
        entry_id="synthetic-entry",
    )
    version_sensor = DSMRVersionSensor(entry, _telegram(_SYNTHETIC_HEX))

    assert version_sensor.entity_category == EntityCategory.DIAGNOSTIC
    assert version_sensor.device_info.identifiers == {
        ("dsmr", "synthetic-config-id")
    }
    assert version_sensor.unique_id == "synthetic-config-id_dsmr_version"
    assert version_sensor.native_value == "5.0"
    configured = DSMRConfiguredSensor(entry)
    assert configured.native_value == "5"
    assert configured.device_info == version_sensor.device_info
    version_sensor.update_data(_telegram(version="42"))
    assert version_sensor.native_value == "4.2"
    assert configured.native_value == "5"


@pytest.mark.parametrize("meter_type", ["is_gas", "is_water", "is_heat"])
def test_mbus_devices_are_untouched_by_electricity_mapping(meter_type: str) -> None:
    """Keep each M-Bus meter's unique ID and metadata separate."""
    description = DSMRSensorEntityDescription(
        key="mbus_reading", obis_reference="MBUS_METER_READING",
        device_class=SensorDeviceClass.GAS,
        **{meter_type: True},
    )
    entry = SimpleNamespace(
        data={"serial_id": "synthetic-config-id", "dsmr_version": "5",
              "serial_id_gas": "synthetic-gas-id"},
        entry_id="synthetic-entry",
    )
    sensor = DSMREntity(
        description, entry, _telegram(_SYNTHETIC_HEX), SensorDeviceClass.GAS,
        "m³", serial_id="synthetic-mbus-id", mbus_id=1,
    )

    assert sensor.unique_id == "synthetic-mbus-id"
    assert sensor.device_info.identifiers == {("dsmr", "synthetic-mbus-id")}
    fields = sensor.device_info.as_dict()
    assert "manufacturer" not in fields
    assert "model" not in fields
    assert "serial_number" not in fields


def test_entity_platform_device_registration_uses_scoped_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise the actual HA device-registration hook for both sensor classes."""
    registry = _DeviceRegistry()
    register_device = MagicMock(return_value=registry.device)
    registry.async_get_or_create_from_info = register_device
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    hass = SimpleNamespace()
    platform = SimpleNamespace(hass=hass)
    telegram = _telegram(_SYNTHETIC_HEX)
    entry = SimpleNamespace(
        data={"serial_id": "synthetic-config-id", "dsmr_version": "5"},
        entry_id="synthetic-entry",
    )
    entities = [
        DSMREntity(description, entry, telegram, description.device_class, None)
        for description in sensor_module.SENSORS
        if not (description.is_gas or description.is_water or description.is_heat)
    ]
    entities.extend([DSMRVersionSensor(entry, telegram), DSMRConfiguredSensor(entry)])
    assert len(entities) > 1

    for entity in entities:
        entity.hass = hass
        device = EntityPlatform._async_get_entity_device(
            platform, entity, entry.entry_id, None
        )
        assert device is registry.device
        assert entity.device_info.identifiers == {("dsmr", "synthetic-config-id")}
        assert entity.unique_id.startswith("synthetic-config-id_")

    assert register_device.call_count == len(entities)


def test_scoped_lookup_does_not_fall_back_for_missing_device() -> None:
    """A missing entry-owned device must not match another config entry."""
    lookup = MagicMock(return_value=None)
    legacy_lookup = MagicMock(side_effect=AssertionError("Deprecated lookup"))
    registry = SimpleNamespace(
        async_get_device_by_identifier=lookup, async_get_device=legacy_lookup
    )
    entry = SimpleNamespace(entry_id="synthetic-entry")

    assert sensor_module._get_entry_device(registry, entry, "shared-id") is None
    lookup.assert_called_once_with(
        identifier=("dsmr", "shared-id"), config_entry_id="synthetic-entry"
    )
    legacy_lookup.assert_not_called()


def test_scoped_lookup_returns_entry_owned_device() -> None:
    """Return a device only through the supported entry-scoped lookup."""
    entry = SimpleNamespace(entry_id="synthetic-entry")
    device = _ModernOwnedDevice(entry.entry_id)
    lookup = MagicMock(return_value=device)
    registry = SimpleNamespace(async_get_device_by_identifier=lookup)

    assert sensor_module._get_entry_device(registry, entry, "shared-id") is device
    lookup.assert_called_once_with(
        identifier=("dsmr", "shared-id"), config_entry_id=entry.entry_id
    )


def test_mbus_migration_uses_entry_scoped_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The migration must not use a deprecated or cross-entry device lookup."""
    lookup = MagicMock(return_value=None)
    registry = SimpleNamespace(
        async_get_device_by_identifier=lookup,
        async_get_device=MagicMock(side_effect=AssertionError("Deprecated lookup")),
    )
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    entry = SimpleNamespace(entry_id="synthetic-entry")

    sensor_module.rename_old_gas_to_mbus(SimpleNamespace(), entry, "synthetic-mbus")

    assert [call.kwargs for call in lookup.call_args_list] == [
        {"identifier": ("dsmr", "synthetic-mbus"), "config_entry_id": entry.entry_id},
        {"identifier": ("dsmr", entry.entry_id), "config_entry_id": entry.entry_id},
    ]
    registry.async_get_device.assert_not_called()


def test_unknown_dutch_meter_exposes_serial_independently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A validated unknown type supplies a serial without guessing a model."""
    number = "E9999" + "0" * 12
    telegram = _telegram(number.encode("ascii").hex())
    sensor = _electricity_sensor(_telegram())
    sensor.update_data(telegram)
    assert sensor.device_info.serial_number == number
    assert "manufacturer" not in sensor.device_info.as_dict()
    assert sensor.device_info.model == "DSMR 5 (configured; telegram reports 5.0)"
    registry = _DeviceRegistry(model="Previously verified", manufacturer="Example")
    sensor.hass = object()
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    assert sensor.device_info.model == "Previously verified"
    assert sensor.device_info.manufacturer == "Example"
    assert sensor.device_info.serial_number == number


@pytest.mark.parametrize("with_header", [False, True])
@pytest.mark.parametrize("verified", [False, True])
def test_serial_only_then_recognized_meter(
    monkeypatch: pytest.MonkeyPatch, verified: bool, with_header: bool
) -> None:
    """Replace our observed provisional serial only on a protocol-only device."""
    number = "E9999" + "1" * 12
    registry = _DeviceRegistry()
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    entity = _electricity_sensor(_telegram())
    entity.hass = SimpleNamespace()
    entity.async_write_ha_state = MagicMock()
    provisional = _telegram(number.encode().hex())
    if with_header:
        provisional.p1_identification = P1Identification(
            "ISK", "5", "opaque", "/synthetic"
        )
    entity.update_data(provisional)
    assert registry.device.serial_number == number
    assert registry.device.manufacturer == ("Iskraemeco" if with_header else None)
    if verified:
        registry.device.manufacturer = "Synthetic maker"
        registry.device.model = "Verified device"
    entity.update_data(_telegram(_SYNTHETIC_HEX))
    if verified:
        assert registry.device.serial_number == number
        assert registry.device.manufacturer == "Synthetic maker"
        assert registry.device.model == "Verified device"
    else:
        assert registry.device.serial_number == _SYNTHETIC_NUMBER
        assert registry.device.manufacturer == "Iskraemeco"
        assert registry.device.model == "AM550-TD2.04"

    writes = len(registry.updates)
    entity.update_data(_telegram(_SYNTHETIC_HEX))
    assert len(registry.updates) == writes


@pytest.mark.parametrize(
    ("with_header", "field", "value"),
    [
        (True, "manufacturer", "Unrelated maker"),
        (True, "model", "Verified physical model"),
        (True, "serial_number", "another-meter"),
        (False, "manufacturer", "Iskraemeco"),
    ],
)
def test_isk_provisional_conflict(
    monkeypatch: pytest.MonkeyPatch, with_header: bool, field: str, value: str
) -> None:
    """Require matching header evidence and protect each registry conflict."""
    registry = _DeviceRegistry()
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    entity = _electricity_sensor(_telegram())
    entity.hass = SimpleNamespace()
    entity.async_write_ha_state = MagicMock()
    provisional = _telegram(("E9999" + "0" * 12).encode().hex())
    if with_header:
        provisional.p1_identification = P1Identification(
            "ISK", "5", "opaque", "/synthetic"
        )
    entity.update_data(provisional)
    assert registry.device.manufacturer == ("Iskraemeco" if with_header else None)
    setattr(registry.device, field, value)
    registry.updates.clear()
    entity.update_data(_telegram(_SYNTHETIC_HEX))
    assert registry.updates == []
    assert getattr(registry.device, field) == value


@pytest.mark.parametrize("medium", [3, 4, 7])
@pytest.mark.parametrize("identifier", [None, "", " ", 123, "SYNTHETIC"])
def test_mbus_identification_is_optional(
    monkeypatch: pytest.MonkeyPatch, medium: int, identifier: object
) -> None:
    """Keep media measurements separate and migrate only usable identifier strings."""
    migration = MagicMock()
    monkeypatch.setattr(sensor_module, "rename_old_gas_to_mbus", migration)
    channel = SimpleNamespace(
        channel_id=1,
        MBUS_DEVICE_TYPE=SimpleNamespace(value=medium),
        MBUS_EQUIPMENT_IDENTIFIER=SimpleNamespace(value=identifier),
        MBUS_METER_READING=SimpleNamespace(
            value=1.234, unit="kWh" if medium == 4 else "m3"
        ),
    )
    telegram = SimpleNamespace(MBUS_DEVICES=[channel])
    entry = SimpleNamespace(
        data={"serial_id": "synthetic-config-id", "dsmr_version": "5"},
        entry_id="synthetic-entry",
    )
    hass = SimpleNamespace()
    registry = MagicMock()
    registry.async_get_entity_id.return_value = None
    monkeypatch.setattr(sensor_module.er, "async_get", lambda _: registry)
    monkeypatch.setattr(sensor_module.er, "async_entries_for_config_entry", lambda *_: [])
    (entity,) = sensor_module.create_mbus_entities(hass, telegram, entry, "5")
    if identifier == "SYNTHETIC":
        migration.assert_called_once_with(
            hass, entry, "SYNTHETIC"
        )
        assert entity.unique_id == "SYNTHETIC"
    else:
        migration.assert_not_called()
        fallback = entry.entry_id if medium == 3 else entry.data["serial_id"]
        assert entity.unique_id == f"{fallback}_1"

    fields = entity.device_info.as_dict()
    assert "manufacturer" not in fields
    assert "model" not in fields
    assert "serial_number" not in fields


@pytest.mark.parametrize(
    ("owner", "medium", "previous"),
    [
        ("other-entry", "gas_meter_reading", None),
        ("synthetic-entry", "water_meter_reading", None),
        ("synthetic-entry", "gas_meter_reading", "synthetic-entry_2"),
    ],
)
def test_gas_fallback_target_collision(
    monkeypatch: pytest.MonkeyPatch, owner: str, medium: str, previous: str | None
) -> None:
    """Do not reuse a target belonging to another entry, medium or channel."""
    entry = SimpleNamespace(
        entry_id="synthetic-entry", data={"serial_id": "electricity"}
    )
    target = SimpleNamespace(
        config_entry_id=owner, domain="sensor", platform="dsmr",
        translation_key=medium, previous_unique_id=previous,
    )
    registry = MagicMock()
    registry.async_get_entity_id.side_effect = lambda _, __, uid: (
        "sensor.other" if uid == "SYNTHETIC" else None
    )
    registry.async_get.return_value = target
    monkeypatch.setattr(sensor_module.er, "async_get", lambda _: registry)
    monkeypatch.setattr(sensor_module.er, "async_entries_for_config_entry", lambda *_: [])
    migration = MagicMock()
    monkeypatch.setattr(sensor_module, "rename_old_gas_to_mbus", migration)
    assert sensor_module._resolve_legacy_gas_serial(
        SimpleNamespace(), entry, 1, "SYNTHETIC"
    ) is None
    migration.assert_not_called()
    registry.async_update_entity.assert_not_called()


def test_gas_fallback_other_medium_is_not_migrated(monkeypatch: pytest.MonkeyPatch) -> None:
    """An exact fallback UID alone does not prove a gas meter association."""
    entry = SimpleNamespace(entry_id="synthetic-entry", data={"serial_id": "electricity"})
    registry = MagicMock()
    registry.async_get_entity_id.return_value = "sensor.water"
    registry.async_get.return_value = SimpleNamespace(
        config_entry_id=entry.entry_id, domain="sensor", platform="dsmr",
        translation_key="water_meter_reading",
    )
    monkeypatch.setattr(sensor_module.er, "async_get", lambda _: registry)
    monkeypatch.setattr(sensor_module.er, "async_entries_for_config_entry", lambda *_: [])
    assert sensor_module._resolve_legacy_gas_serial(
        SimpleNamespace(), entry, 1, "SYNTHETIC"
    ) is None
    registry.async_update_entity.assert_not_called()

class _ModernOwnedDevice:
    """Simulate a modern device that rejects deprecated ownership reads."""

    def __init__(self, owner: str | None) -> None:
        """Store only the current config-entry owner."""
        self.config_entry_id = owner

    @property
    def config_entries(self) -> set[str]:
        """Fail if the deprecated compatibility property is accessed."""
        raise AssertionError("Deprecated config_entries accessed")


@pytest.mark.parametrize(
    ("owner", "expected"), [("synthetic-entry", True), ("other-entry", False), (None, False)]
)
def test_modern_exclusive_device_ownership(owner: str | None, expected: bool) -> None:
    """Prefer the singular config-entry owner even when it is absent or different."""
    entry = SimpleNamespace(entry_id="synthetic-entry")
    assert sensor_module._device_is_exclusively_owned(
        _ModernOwnedDevice(owner), entry
    ) is expected


@pytest.mark.parametrize(
    ("owner", "medium", "previous", "device_owner", "device_matches", "expected"),
    [
        ("synthetic-entry", "gas_meter_reading", None, "synthetic-entry", True, "SYNTHETIC"),
        ("synthetic-entry", "gas_meter_reading", "synthetic-entry_1", "synthetic-entry", True, "SYNTHETIC"),
        ("other-entry", "gas_meter_reading", None, "synthetic-entry", True, None),
        ("synthetic-entry", "water_meter_reading", None, "synthetic-entry", True, None),
        ("synthetic-entry", "gas_meter_reading", "synthetic-entry_2", "synthetic-entry", True, None),
        ("synthetic-entry", "gas_meter_reading", None, "other-entry", True, None),
        ("synthetic-entry", "gas_meter_reading", None, "synthetic-entry", False, None),
    ],
)
def test_existing_gas_target_with_fallback(
    monkeypatch: pytest.MonkeyPatch,
    owner: str,
    medium: str,
    previous: str | None,
    device_owner: str,
    device_matches: bool,
    expected: str | None,
) -> None:
    """Prefer an established matching target without mutating either registry entry."""
    entry = SimpleNamespace(entry_id="synthetic-entry", data={"serial_id": "electricity"})
    fallback = SimpleNamespace(
        config_entry_id=entry.entry_id, domain="sensor", platform="dsmr",
        translation_key="gas_meter_reading", previous_unique_id=None,
    )
    target = SimpleNamespace(
        config_entry_id=owner, domain="sensor", platform="dsmr",
        translation_key=medium, previous_unique_id=previous, device_id="serial-device",
    )
    registry = MagicMock()
    registry.async_get_entity_id.side_effect = lambda _, __, uid: {
        "synthetic-entry_1": "sensor.fallback", "SYNTHETIC": "sensor.serial"
    }.get(uid)
    registry.async_get.side_effect = {
        "sensor.fallback": fallback, "sensor.serial": target
    }.__getitem__
    devices = MagicMock()
    devices.async_get_device_by_identifier.return_value = SimpleNamespace(
        id="serial-device" if device_matches else "unrelated-device",
        config_entry_id=device_owner,
    )
    monkeypatch.setattr(sensor_module.er, "async_get", lambda _: registry)
    monkeypatch.setattr(sensor_module.er, "async_entries_for_config_entry", lambda *_: [])
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: devices)
    migrate = MagicMock()
    monkeypatch.setattr(sensor_module, "_migrate_gas_fallback", migrate)
    assert sensor_module._resolve_legacy_gas_serial(
        SimpleNamespace(), entry, 1, "SYNTHETIC"
    ) == expected
    migrate.assert_not_called()
    registry.async_update_entity.assert_not_called()
    registry.async_remove.assert_not_called()
    devices.async_update_device.assert_not_called()
    devices.async_remove_device.assert_not_called()


@pytest.mark.parametrize("profile", ["2.2", "4", "5", "5B", "5L", "5S", "Q3D", "5EONHU"])
@pytest.mark.parametrize("code", ["ISK", "ISk", "XYZ", "", "ISK "])
def test_p1_manufacturer_without_serial(profile: str, code: str) -> None:
    """Resolve only documented manufacturer codes without inventing model or serial."""
    telegram = _telegram()
    telegram.p1_identification = P1Identification(code, "5", "opaque", "/synthetic")
    entity = _electricity_sensor(telegram, profile)
    info = entity.device_info.as_dict()
    assert info.get("manufacturer") == (
        "Iskraemeco" if code in ("ISK", "ISk") else None
    )
    assert info["model"].startswith(f"DSMR {profile} ")
    assert "serial_number" not in info
    assert entity.unique_id == "synthetic-config-id_electricity_used_tariff_1"


@pytest.mark.parametrize("existing", [None, "Other maker"])
def test_late_p1_manufacturer_registry(
    monkeypatch: pytest.MonkeyPatch, existing: str | None
) -> None:
    """Apply late manufacturer evidence once and preserve conflicting metadata."""
    registry = _DeviceRegistry(
        model="DSMR 5 (configured; telegram reports 5.0)", manufacturer=existing
    )
    monkeypatch.setattr(sensor_module.dr, "async_get", lambda _: registry)
    entity = _electricity_sensor(_telegram())
    entity.hass = SimpleNamespace()
    entity.async_write_ha_state = MagicMock()
    telegram = _telegram()
    telegram.p1_identification = P1Identification("ISK", "5", "opaque", "/synthetic")
    entity.update_data(telegram)
    entity.update_data(telegram)
    entity.update_data(_telegram())
    expected = [{"manufacturer": "Iskraemeco"}] if existing is None else []
    assert registry.updates == expected
    assert entity.device_info.manufacturer == (existing or "Iskraemeco")
    assert registry.device.serial_number is None


def test_p1_manufacturer_does_not_replace_verified_model() -> None:
    """Keep the equipment-type mapping independent of the opaque header."""
    telegram = _telegram(_SYNTHETIC_HEX)
    telegram.p1_identification = P1Identification("XYZ", "5", "opaque", "/synthetic")
    info = _electricity_sensor(telegram).device_info.as_dict()
    assert info["manufacturer"] == "Iskraemeco"
    assert info["model"] == "AM550-TD2.04"
    assert info["serial_number"] == _SYNTHETIC_NUMBER
