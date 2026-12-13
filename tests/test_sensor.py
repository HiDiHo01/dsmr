"""Tests for DSMR sensor value handling."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from dsmr import sensor as sensor_module
from dsmr.sensor import (
    DSMRConfiguredSensor,
    DSMREntity,
    DSMRSensorEntityDescription,
    DSMRVersionSensor,
    _get_dsmr_device_model,
)
from dsmr_parser.dsmr_versions import DSMR_VERSIONS as PARSER_VERSIONS
from dsmr_parser.objects import Telegram
from dsmr_parser.parsers import TelegramParser
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import EntityCategory


@pytest.mark.parametrize(
    ("telegram", "expected"),
    [
        (SimpleNamespace(), False),
        (SimpleNamespace(GAS_METER_READING=None), False),
        (SimpleNamespace(GAS_METER_READING=SimpleNamespace(value="1.234")), True),
    ],
)
def test_gas_sensor_requires_reported_register(
    telegram: SimpleNamespace,
    expected: bool,
) -> None:
    """Create gas sensors only when the telegram reports a gas register."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == "gas_meter_reading"
    )

    assert sensor_module.is_supported_description(telegram, description, "2.2") is expected


def create_sensor(state_class: SensorStateClass) -> DSMREntity:
    """Create a DSMR sensor with the requested state class."""
    description = DSMRSensorEntityDescription(
        key="electricity_used_tariff_1",
        obis_reference="ELECTRICITY_USED_TARIFF_1",
        device_class=SensorDeviceClass.ENERGY,
        state_class=state_class,
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": "5"},
        entry_id="test-entry",
    )
    return DSMREntity(
        description,
        entry,
        MagicMock(),
        SensorDeviceClass.ENERGY,
        "kWh",
    )


@pytest.mark.parametrize("value", [0, 0.0, "0", "0.000"])
def test_total_increasing_sensor_preserves_zero(
    monkeypatch: pytest.MonkeyPatch,
    value: int | float | str,
) -> None:
    """Keep valid zero readings available for cumulative sensors."""
    sensor = create_sensor(SensorStateClass.TOTAL_INCREASING)
    monkeypatch.setattr(sensor, "get_dsmr_object_attr", lambda _: value)

    assert sensor.native_value == 0.0


@pytest.mark.parametrize(
    "value",
    ["not-a-number", float("nan"), float("inf"), float("-inf")],
)
def test_total_increasing_sensor_rejects_invalid_values(
    monkeypatch: pytest.MonkeyPatch,
    value: str | float,
) -> None:
    """Return unavailable for invalid cumulative readings."""
    sensor = create_sensor(SensorStateClass.TOTAL_INCREASING)
    monkeypatch.setattr(sensor, "get_dsmr_object_attr", lambda _: value)

    assert sensor.native_value is None


def test_total_increasing_sensor_preserves_missing_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return unavailable when the DSMR register has no value."""
    sensor = create_sensor(SensorStateClass.TOTAL_INCREASING)
    monkeypatch.setattr(sensor, "get_dsmr_object_attr", lambda _: None)

    assert sensor.native_value is None


def test_total_increasing_sensor_rounds_valid_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round valid cumulative readings to the integration precision."""
    sensor = create_sensor(SensorStateClass.TOTAL_INCREASING)
    monkeypatch.setattr(sensor, "get_dsmr_object_attr", lambda _: "123.4567")

    assert sensor.native_value == 123.457


def test_total_increasing_sensor_rejects_float_conversion_overflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return unavailable when converting an oversized integer overflows."""
    sensor = create_sensor(SensorStateClass.TOTAL_INCREASING)
    monkeypatch.setattr(sensor, "get_dsmr_object_attr", lambda _: 10**10000)

    assert sensor.native_value is None


@pytest.mark.parametrize(
    ("version_value", "configured_version", "expected"),
    [
        ("22", "2.2", "DSMR 2.2 (configured; telegram reports 2.2)"),
        ("40", "4", "DSMR 4 (configured; telegram reports 4.0)"),
        ("42", "5", "DSMR 5 (configured; telegram reports 4.2)"),
        ("50", "5B", "DSMR 5B (configured; telegram reports 5.0)"),
    ],
)
def test_device_model_includes_validated_telegram_version(
    version_value: str,
    configured_version: str,
    expected: str,
) -> None:
    """Show the telegram version separately from the configured variant."""
    telegram = SimpleNamespace(
        P1_MESSAGE_HEADER=SimpleNamespace(value=version_value)
    )

    assert _get_dsmr_device_model(telegram, configured_version) == expected


@pytest.mark.parametrize(
    "version_value",
    [None, "", "5", "500", "unknown", "5.0", "99", "５０"],
)
def test_device_model_falls_back_to_configured_version(
    version_value: str | None,
) -> None:
    """Use the configured version when telegram metadata is unavailable or invalid."""
    telegram = SimpleNamespace(
        P1_MESSAGE_HEADER=SimpleNamespace(value=version_value)
    )

    assert _get_dsmr_device_model(telegram, "5B") == "DSMR 5B (configured)"


def test_device_model_falls_back_when_telegram_is_missing() -> None:
    """Use the configured version when no telegram has been received."""
    assert _get_dsmr_device_model(None, "5") == "DSMR 5 (configured)"


def test_electricity_device_info_shows_configured_dsmr_version() -> None:
    """Expose the configured DSMR version as electricity meter metadata."""
    sensor = create_sensor(SensorStateClass.TOTAL_INCREASING)

    assert sensor.device_info["model"] == "DSMR 5 (configured)"


def test_device_model_updates_when_new_telegram_version_arrives() -> None:
    """Refresh device metadata when a later telegram reports a version."""
    sensor = create_sensor(SensorStateClass.TOTAL_INCREASING)
    telegram = SimpleNamespace(
        P1_MESSAGE_HEADER=SimpleNamespace(value="50")
    )

    sensor.update_data(telegram)

    assert sensor.device_info["model"] == (
        "DSMR 5 (configured; telegram reports 5.0)"
    )


TOTAL_KEYS = (
    "electricity_imported_total",
    "electricity_exported_total",
)


@pytest.mark.parametrize("entity_key", TOTAL_KEYS)
def test_canonical_electricity_totals_use_meter_icon(entity_key: str) -> None:
    """Use the electricity meter icon for canonical import and export totals."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == entity_key
    )

    assert description.icon == "mdi:meter-electric"


TARIFF_REFERENCES = {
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


def create_total_sensor(
    entity_key: str,
    dsmr_version: str,
    telegram: SimpleNamespace,
) -> DSMREntity:
    """Create a canonical electricity total sensor for tests."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == entity_key
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": dsmr_version},
        entry_id="test-entry",
    )
    return DSMREntity(
        description,
        entry,
        telegram,
        SensorDeviceClass.ENERGY,
        "kWh",
    )


@pytest.mark.parametrize(
    ("dsmr_version", "tariff_count"),
    [
        ("2.2", 2),
        ("4", 2),
        ("5", 2),
        ("5B", 2),
        ("5L", 2),
        ("5EONHU", 4),
    ],
)
@pytest.mark.parametrize("entity_key", TOTAL_KEYS)
def test_electricity_total_tariff_references_by_version(
    dsmr_version: str,
    tariff_count: int,
    entity_key: str,
) -> None:
    """Select the supported tariff registers for each DSMR variant."""
    assert sensor_module.electricity_total_tariff_references(
        entity_key, dsmr_version
    ) == TARIFF_REFERENCES[entity_key][:tariff_count]


@pytest.mark.parametrize("dsmr_version", ["5S", "Q3D"])
@pytest.mark.parametrize("entity_key", TOTAL_KEYS)
def test_native_only_versions_do_not_define_tariff_fallback(
    dsmr_version: str,
    entity_key: str,
) -> None:
    """Do not calculate totals from tariffs for native-only DSMR variants."""
    assert (
        sensor_module.electricity_total_tariff_references(
            entity_key, dsmr_version
        )
        is None
    )


@pytest.mark.parametrize("dsmr_version", ["2.2", "4", "5", "5B", "5L", "5EONHU"])
def test_create_electricity_total_entities_uses_tariff_fallback(
    monkeypatch: pytest.MonkeyPatch,
    dsmr_version: str,
) -> None:
    """Create both canonical totals when the version supports tariff fallback."""
    monkeypatch.setattr(
        sensor_module,
        "device_class_and_uom",
        lambda *_: (SensorDeviceClass.ENERGY, "kWh"),
    )
    telegram = SimpleNamespace()
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": dsmr_version},
        entry_id="test-entry",
    )

    entities = list(
        sensor_module.create_electricity_total_entities(
            telegram, entry, dsmr_version
        )
    )

    assert [entity.entity_description.key for entity in entities] == list(TOTAL_KEYS)
    assert all(entity.native_value is None for entity in entities)


@pytest.mark.parametrize("dsmr_version", ["5S", "Q3D"])
def test_create_electricity_total_entities_requires_native_register(
    monkeypatch: pytest.MonkeyPatch,
    dsmr_version: str,
) -> None:
    """Create native-only totals only when their native registers are present."""
    monkeypatch.setattr(
        sensor_module,
        "device_class_and_uom",
        lambda *_: (SensorDeviceClass.ENERGY, "kWh"),
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": dsmr_version},
        entry_id="test-entry",
    )
    telegram = SimpleNamespace()

    assert list(
        sensor_module.create_electricity_total_entities(
            telegram, entry, dsmr_version
        )
    ) == []

    telegram.ELECTRICITY_IMPORTED_TOTAL = SimpleNamespace(value="12.5")
    entities = list(
        sensor_module.create_electricity_total_entities(
            telegram, entry, dsmr_version
        )
    )

    assert [entity.entity_description.key for entity in entities] == [
        "electricity_imported_total"
    ]


def test_electricity_total_prefers_native_register(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prefer a present native total over the sum of tariff registers."""
    telegram = SimpleNamespace(
        ELECTRICITY_IMPORTED_TOTAL=SimpleNamespace(value="99.25"),
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value="10"),
        ELECTRICITY_USED_TARIFF_2=SimpleNamespace(value="20"),
    )
    monkeypatch.setattr(
        sensor_module,
        "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None),
    )
    entity = create_total_sensor("electricity_imported_total", "5L", telegram)

    assert entity.native_value == 99.25
    assert entity.available


@pytest.mark.parametrize(
    "invalid_value",
    ["invalid", float("nan"), float("inf"), float("-inf")],
)
def test_invalid_native_total_does_not_fall_back_to_tariffs(
    monkeypatch: pytest.MonkeyPatch,
    invalid_value: str | float,
) -> None:
    """Keep the total unavailable instead of hiding an invalid native register."""
    telegram = SimpleNamespace(
        ELECTRICITY_IMPORTED_TOTAL=SimpleNamespace(value=invalid_value),
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value="10"),
        ELECTRICITY_USED_TARIFF_2=SimpleNamespace(value="20"),
    )
    monkeypatch.setattr(
        sensor_module,
        "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None),
    )
    entity = create_total_sensor("electricity_imported_total", "5L", telegram)

    assert entity.native_value is None
    assert not entity.available


@pytest.mark.parametrize(
    "invalid_value",
    [None, "invalid", float("nan"), float("inf"), float("-inf")],
)
def test_tariff_fallback_requires_every_valid_finite_register(
    monkeypatch: pytest.MonkeyPatch,
    invalid_value: str | float | None,
) -> None:
    """Reject missing, malformed, and non-finite tariff readings."""
    telegram = SimpleNamespace(
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value="10"),
        ELECTRICITY_USED_TARIFF_2=SimpleNamespace(value="20"),
    )
    if invalid_value is not None:
        telegram.ELECTRICITY_USED_TARIFF_2.value = invalid_value
    else:
        del telegram.ELECTRICITY_USED_TARIFF_2
    monkeypatch.setattr(
        sensor_module,
        "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None),
    )
    entity = create_total_sensor("electricity_imported_total", "5L", telegram)

    assert entity.native_value is None
    assert not entity.available


def test_tariff_fallback_preserves_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Treat zero tariff values as valid cumulative readings."""
    telegram = SimpleNamespace(
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value="0"),
        ELECTRICITY_USED_TARIFF_2=SimpleNamespace(value="0.000"),
    )
    monkeypatch.setattr(
        sensor_module,
        "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None),
    )
    entity = create_total_sensor("electricity_imported_total", "5L", telegram)

    assert entity.native_value == 0.0
    assert entity.available


def test_import_and_export_totals_are_calculated_independently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep import and export tariff sums separate."""
    telegram = SimpleNamespace(
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value="10"),
        ELECTRICITY_USED_TARIFF_2=SimpleNamespace(value="20"),
        ELECTRICITY_DELIVERED_TARIFF_1=SimpleNamespace(value="3"),
        ELECTRICITY_DELIVERED_TARIFF_2=SimpleNamespace(value="4"),
    )
    monkeypatch.setattr(
        sensor_module,
        "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None),
    )
    imported = create_total_sensor("electricity_imported_total", "5L", telegram)
    exported = create_total_sensor("electricity_exported_total", "5L", telegram)

    assert imported.native_value == 30.0
    assert exported.native_value == 7.0


@pytest.mark.parametrize("entity_key", TOTAL_KEYS)
def test_electricity_total_unique_id_remains_stable(
    entity_key: str,
) -> None:
    """Preserve the established unique ID for canonical electricity totals."""
    entity = create_total_sensor(entity_key, "5L", SimpleNamespace())

    assert entity.unique_id == f"test-meter_{entity_key}"


@pytest.mark.parametrize(
    ("entity_key", "expected_total"),
    [
        ("electricity_imported_total", 100.0),
        ("electricity_exported_total", 10.0),
    ],
)
def test_eon_hu_total_sums_all_four_tariffs(
    monkeypatch: pytest.MonkeyPatch,
    entity_key: str,
    expected_total: float,
) -> None:
    """Sum all four tariff registers for EON Hungary meters."""
    telegram = SimpleNamespace(
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value="10"),
        ELECTRICITY_USED_TARIFF_2=SimpleNamespace(value="20"),
        ELECTRICITY_USED_TARIFF_3=SimpleNamespace(value="30"),
        ELECTRICITY_USED_TARIFF_4=SimpleNamespace(value="40"),
        ELECTRICITY_DELIVERED_TARIFF_1=SimpleNamespace(value="1"),
        ELECTRICITY_DELIVERED_TARIFF_2=SimpleNamespace(value="2"),
        ELECTRICITY_DELIVERED_TARIFF_3=SimpleNamespace(value="3"),
        ELECTRICITY_DELIVERED_TARIFF_4=SimpleNamespace(value="4"),
    )
    monkeypatch.setattr(
        sensor_module,
        "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None),
    )
    entity = create_total_sensor(entity_key, "5EONHU", telegram)

    assert entity.native_value == expected_total


@pytest.mark.parametrize("dsmr_version", ["2.2", "4", "5", "5B"])
def test_unsupported_native_total_uses_tariff_fallback(
    monkeypatch: pytest.MonkeyPatch,
    dsmr_version: str,
) -> None:
    """Ignore native totals for versions whose descriptions do not support them."""
    telegram = SimpleNamespace(
        ELECTRICITY_IMPORTED_TOTAL=SimpleNamespace(value="999"),
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value="10"),
        ELECTRICITY_USED_TARIFF_2=SimpleNamespace(value="20"),
    )
    monkeypatch.setattr(
        sensor_module,
        "device_class_and_uom",
        lambda *_: (SensorDeviceClass.ENERGY, "kWh"),
    )
    monkeypatch.setattr(
        sensor_module,
        "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None),
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": dsmr_version},
        entry_id="test-entry",
    )

    entities = list(
        sensor_module.create_electricity_total_entities(
            telegram, entry, dsmr_version
        )
    )
    imported = next(
        entity
        for entity in entities
        if entity.entity_description.key == "electricity_imported_total"
    )

    assert imported.native_value == 30.0
    assert imported.available


@pytest.mark.parametrize("dsmr_version", ["2.2", "4", "5", "5B"])
def test_invalid_unsupported_native_total_does_not_block_tariff_fallback(
    monkeypatch: pytest.MonkeyPatch,
    dsmr_version: str,
) -> None:
    """Ignore invalid native totals when the configured version excludes them."""
    telegram = SimpleNamespace(
        ELECTRICITY_IMPORTED_TOTAL=SimpleNamespace(value="invalid"),
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value="10"),
        ELECTRICITY_USED_TARIFF_2=SimpleNamespace(value="20"),
    )
    monkeypatch.setattr(
        sensor_module,
        "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None),
    )
    entity = create_total_sensor("electricity_imported_total", dsmr_version, telegram)

    assert entity.native_value == 30.0
    assert entity.available



@pytest.mark.parametrize("dsmr_version", ["2.2", "4", "5", "5B", "5L", "5EONHU"])
def test_text_message_sensor_is_created_when_register_is_present(
    dsmr_version: str,
) -> None:
    """Expose TEXT_MESSAGE whenever the telegram contains the register."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == "text_message"
    )

    assert description.obis_reference == "TEXT_MESSAGE"
    assert description.icon == "mdi:card-text-outline"
    assert description.entity_category.value == "diagnostic"
    assert description.entity_registry_enabled_default is False
    assert description.state_class is None
    assert sensor_module.is_supported_description(
        SimpleNamespace(TEXT_MESSAGE=SimpleNamespace(value="Meter message")),
        description,
        dsmr_version,
    )


def test_text_message_sensor_is_unavailable_when_value_is_null() -> None:
    """Mark the text message sensor unavailable when the telegram value is null."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == "text_message"
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": "5"},
        entry_id="test-entry",
    )
    entity = DSMREntity(
        description,
        entry,
        SimpleNamespace(TEXT_MESSAGE=SimpleNamespace(value=None)),
        None,
        None,
    )

    assert entity.native_value is None
    assert not entity.available


def test_text_message_sensor_is_available_when_value_is_present() -> None:
    """Keep the text message sensor available when the telegram has text."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == "text_message"
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": "5"},
        entry_id="test-entry",
    )
    entity = DSMREntity(
        description,
        entry,
        SimpleNamespace(TEXT_MESSAGE=SimpleNamespace(value="Meter message")),
        None,
        None,
    )

    assert entity.native_value == "Meter message"
    assert entity.available


def test_text_message_sensor_preserves_text_value() -> None:
    """Return the telegram text without numeric conversion."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == "text_message"
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": "5"},
        entry_id="test-entry",
    )
    entity = DSMREntity(
        description,
        entry,
        SimpleNamespace(TEXT_MESSAGE=SimpleNamespace(value="Meter message")),
        None,
        None,
    )

    assert entity.native_value == "Meter message"


def test_text_message_sensor_preserves_numeric_looking_text() -> None:
    """Preserve numeric-looking text and leading zeroes."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == "text_message"
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": "5"},
        entry_id="test-entry",
    )
    entity = DSMREntity(
        description,
        entry,
        SimpleNamespace(TEXT_MESSAGE=SimpleNamespace(value="00123")),
        None,
        None,
    )

    assert entity.native_value == "00123"


def test_text_message_sensor_limits_state_and_preserves_full_attribute() -> None:
    """Limit the state to 255 characters while retaining the complete message."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == "text_message"
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": "5"},
        entry_id="test-entry",
    )
    message = "A" * 1024
    entity = DSMREntity(
        description,
        entry,
        SimpleNamespace(TEXT_MESSAGE=SimpleNamespace(value=message)),
        None,
        None,
    )

    assert entity.native_value == message[:255]
    assert entity.extra_state_attributes == {"text_message": message}


@pytest.mark.parametrize(
    ("imported", "exported", "expected"),
    [(100.0, 20.0, 80.0), (20.0, 100.0, -80.0), (20.0, 20.0, 0.0)],
)
def test_net_electricity_balance_from_native_totals(
    monkeypatch: pytest.MonkeyPatch,
    imported: float,
    exported: float,
    expected: float,
) -> None:
    """Calculate positive, negative, and zero balances from canonical totals."""
    telegram = SimpleNamespace(
        ELECTRICITY_IMPORTED_TOTAL=SimpleNamespace(value=str(imported)),
        ELECTRICITY_EXPORTED_TOTAL=SimpleNamespace(value=str(exported)),
    )
    monkeypatch.setattr(
        sensor_module, "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None),
    )
    monkeypatch.setattr(sensor_module, "device_class_and_uom",
        lambda *_: (SensorDeviceClass.ENERGY, "kWh"))
    description = next(item for item in sensor_module.SENSORS
        if item.key == "net_electricity_balance")
    entry = SimpleNamespace(data={"serial_id": "test-meter", "dsmr_version": "5L"},
        entry_id="test-entry")
    entity = DSMREntity(description, entry, telegram, SensorDeviceClass.ENERGY, "kWh")

    assert entity.native_value == expected
    assert entity.available


def test_net_balance_unavailable_when_export_total_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return unavailable if either canonical input is missing."""
    telegram = SimpleNamespace(ELECTRICITY_IMPORTED_TOTAL=SimpleNamespace(value="12"))
    monkeypatch.setattr(sensor_module, "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None))
    monkeypatch.setattr(sensor_module, "device_class_and_uom",
        lambda *_: (SensorDeviceClass.ENERGY, "kWh"))
    description = next(item for item in sensor_module.SENSORS
        if item.key == "net_electricity_balance")
    entry = SimpleNamespace(data={"serial_id": "test-meter", "dsmr_version": "5L"},
        entry_id="test-entry")
    entity = DSMREntity(description, entry, telegram, SensorDeviceClass.ENERGY, "kWh")

    assert entity.native_value is None
    assert not entity.available


def test_net_balance_metadata_and_default_disabled() -> None:
    """Verify net balance sensor metadata and disabled-by-default registry setting."""
    description = next(item for item in sensor_module.SENSORS
        if item.key == "net_electricity_balance")
    assert description.device_class == SensorDeviceClass.ENERGY
    assert description.state_class == SensorStateClass.TOTAL
    assert description.entity_registry_enabled_default is False
    assert description.icon == "mdi:meter-electric"


def test_net_balance_from_tariff_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Calculate net balance through the canonical tariff-fallback totals."""
    telegram = SimpleNamespace(
        ELECTRICITY_USED_TARIFF_1=SimpleNamespace(value="30"),
        ELECTRICITY_USED_TARIFF_2=SimpleNamespace(value="20"),
        ELECTRICITY_DELIVERED_TARIFF_1=SimpleNamespace(value="10"),
        ELECTRICITY_DELIVERED_TARIFF_2=SimpleNamespace(value="5"),
    )
    monkeypatch.setattr(sensor_module, "get_dsmr_object",
        lambda data, _mbus_id, reference: getattr(data, reference, None))
    description = next(item for item in sensor_module.SENSORS
        if item.key == "net_electricity_balance")
    entry = SimpleNamespace(data={"serial_id": "test-meter", "dsmr_version": "5"},
        entry_id="test-entry")
    entity = DSMREntity(description, entry, telegram, SensorDeviceClass.ENERGY, "kWh")

    assert entity.native_value == 35.0
    assert entity.available



@pytest.mark.parametrize(
    ("entity_key", "expected_precision"),
    [
        (
            description.key,
            1
            if description.device_class == SensorDeviceClass.VOLTAGE
            else 3
            if description.device_class == SensorDeviceClass.POWER_FACTOR
            else 0,
        )
        for description in sensor_module.SENSORS
        if description.entity_category == EntityCategory.DIAGNOSTIC
        and description.key not in {"timestamp", "text_message"}
    ],
)
def test_diagnostic_sensor_display_precision(
    entity_key: str,
    expected_precision: int,
) -> None:
    """Preserve precision for voltage and power factor diagnostic sensors."""
    description = next(
        item for item in sensor_module.SENSORS if item.key == entity_key
    )

    assert description.suggested_display_precision == expected_precision


@pytest.mark.parametrize(
    ("code", "profile", "expected"),
    [("22", "2.2", "2.2"), ("40", "4", "4.0"), ("42", "5", "4.2"), ("50", "5B", "5.0")],
)
def test_protocol_version_diagnostics(code: str, profile: str, expected: str) -> None:
    """Keep actual protocol state and configured profile independent."""
    entry = SimpleNamespace(data={"serial_id": "test-meter", "dsmr_version": profile})
    telegram = SimpleNamespace(P1_MESSAGE_HEADER=SimpleNamespace(value=code))
    detected = DSMRVersionSensor(entry, None)
    configured = DSMRConfiguredSensor(entry)
    assert detected.native_value is None and not detected.available
    assert configured.native_value == profile and configured.available
    detected.update_data(telegram)
    assert detected.native_value == expected and detected.available
    for missing in (None, SimpleNamespace(), SimpleNamespace(P1_MESSAGE_HEADER=None)):
        detected.update_data(missing)
        assert detected.native_value is None and not detected.available
        assert configured.native_value == profile and configured.available
    detected.update_data(telegram)
    assert detected.native_value == expected and detected.available
    assert entry.data["dsmr_version"] == profile
    for entity, key in ((detected, "dsmr_version"), (configured, "dsmr_configured")):
        assert entity.unique_id == f"test-meter_{key}"
        assert entity.translation_key == key
        assert entity.device_info["identifiers"] == {("dsmr", "test-meter")}
        assert entity.entity_category is EntityCategory.DIAGNOSTIC
        assert entity.entity_registry_enabled_default
        assert not entity.should_poll
        assert entity.native_unit_of_measurement is None
        assert entity.device_class is None
        assert entity.state_class is None
        assert entity.suggested_display_precision is None


@pytest.mark.parametrize("value", [None, "", "5", "500", "5.0", "99", "５０", "50221", 50, True, []])
def test_unrecognized_protocol_version(value: object) -> None:
    """Reject malformed or unverified version values without using the profile."""
    entry = SimpleNamespace(data={"serial_id": "test-meter", "dsmr_version": "5B"})
    telegram = SimpleNamespace(P1_MESSAGE_HEADER=SimpleNamespace(value=value))
    entity = DSMRVersionSensor(entry, telegram)
    assert entity.native_value is None
    assert not entity.available


@pytest.mark.parametrize("profile", sorted(sensor_module.DSMR_VERSIONS))
def test_configured_protocol_profile(profile: str) -> None:
    """Preserve every supported profile and the existing entry-ID fallback."""
    entry = SimpleNamespace(data={"serial_id": None, "dsmr_version": profile}, entry_id="test-entry")
    configured = DSMRConfiguredSensor(entry)
    detected = DSMRVersionSensor(entry, None)
    assert configured.native_value == profile and configured.available
    assert configured.unique_id == "test-entry_dsmr_configured"
    assert detected.unique_id == "test-entry_dsmr_version"
    assert configured.device_info == detected.device_info


@pytest.mark.parametrize("profile", [None, "", "invalid", 5, True, []])
def test_invalid_configured_protocol_profile(profile: object) -> None:
    """An invalid stored value must not be presented as a supported profile."""
    entry = SimpleNamespace(data={"serial_id": "test-meter", "dsmr_version": profile})
    entity = DSMRConfiguredSensor(entry)
    assert entity.native_value is None and not entity.available


def _phase_power_entity(
    phase: int, direction: str, telegram: SimpleNamespace | Telegram, version: str = "5"
) -> DSMREntity:
    """Instantiate an existing power description without voltage entity dependencies."""
    key = f"instantaneous_active_power_l{phase}_{direction}"
    description = next(item for item in sensor_module.SENSORS if item.key == key)
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": version},
        entry_id="test-entry",
    )
    return DSMREntity(description, entry, telegram, SensorDeviceClass.POWER, "kW")


@pytest.mark.parametrize("phase", [1, 2, 3])
@pytest.mark.parametrize("direction", ["positive", "negative"])
@pytest.mark.parametrize("voltage", [0, 230, None, "invalid", Decimal("0.00001")])
@pytest.mark.parametrize("power", [0, Decimal("0.123")])
def test_directional_phase_power_preserves_valid_values(
    phase: int, direction: str, voltage: object, power: int | Decimal
) -> None:
    """Preserve measured power irrespective of the corresponding voltage."""
    reference = f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_{direction.upper()}"
    readings = {reference: SimpleNamespace(value=power, unit="kW")}
    if voltage is not None:
        readings[f"INSTANTANEOUS_VOLTAGE_L{phase}"] = SimpleNamespace(
            value=voltage, unit="V"
        )
    entity = _phase_power_entity(phase, direction, SimpleNamespace(**readings))
    assert entity.available
    assert entity.native_value == float(power)
    assert entity.unique_id == f"test-meter_instantaneous_active_power_l{phase}_{direction}"
    assert entity.device_class is SensorDeviceClass.POWER
    assert entity.state_class is SensorStateClass.MEASUREMENT
    assert entity.native_unit_of_measurement == "kW"


@pytest.mark.parametrize("phase", [1, 2, 3])
@pytest.mark.parametrize("direction", ["positive", "negative"])
@pytest.mark.parametrize(
    ("power", "unit", "expected"),
    [
        (None, "kW", None),
        (False, "kW", None),
        ("invalid", "kW", None),
        (Decimal("-1"), "kW", None),
        (Decimal("NaN"), "kW", None),
        (Decimal("sNaN"), "kW", None),
        (float("inf"), "kW", None),
        (0, "A", None),
        (0, None, None),
        (123, "W", 0.123),
        (0, "W", 0),
    ],
)
def test_directional_phase_power_unknown_and_recovery(
    phase: int, direction: str, power: object, unit: str | None,
    expected: float | None,
) -> None:
    """Replace invalid samples with unknown and recover without a voltage gate."""
    reference = f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_{direction.upper()}"
    original = SimpleNamespace(**{reference: SimpleNamespace(value=1, unit="kW")})
    entity = _phase_power_entity(phase, direction, original)
    assert entity.available and entity.native_value == 1
    entity.update_data(SimpleNamespace(**{reference: SimpleNamespace(value=power, unit=unit)}))
    assert entity.available
    assert entity.native_value == expected
    entity.update_data(Telegram())
    assert entity.available and entity.native_value is None
    entity.update_data(None)
    assert not entity.available and entity.native_value is None
    entity.update_data({})
    assert not entity.available and entity.native_value is None
    entity.update_data(SimpleNamespace(**{reference: SimpleNamespace(value=0, unit="kW")}))
    assert entity.available and entity.native_value == 0


@pytest.mark.parametrize("unit", ["W", "kW", "A", None])
def test_phase_power_initial_unit(unit: str | None) -> None:
    """Use a valid power unit at discovery even when the first unit is invalid."""
    key = "instantaneous_active_power_l1_positive"
    description = next(item for item in sensor_module.SENSORS if item.key == key)
    telegram = SimpleNamespace(
        INSTANTANEOUS_ACTIVE_POWER_L1_POSITIVE=SimpleNamespace(value=1, unit=unit)
    )
    device_class, native_unit = sensor_module.device_class_and_uom(telegram, description)
    assert device_class is SensorDeviceClass.POWER
    assert native_unit == ("W" if unit == "W" else "kW")


@pytest.mark.parametrize(
    ("version", "has_voltage", "directions"),
    [
        ("2.2", False, ()),
        ("4", False, ("positive", "negative")),
        ("5", True, ("positive", "negative")),
        ("5B", True, ("positive", "negative")),
        ("5L", True, ("positive", "negative")),
        ("5S", True, ("positive", "negative")),
        ("Q3D", False, ("positive",)),
        ("5EONHU", True, ()),
    ],
)
@pytest.mark.parametrize("phase", [1, 2, 3])
def test_directional_power_parser_profiles(
    version: str, has_voltage: bool, directions: tuple[str, ...], phase: int
) -> None:
    """Respect actual parser capabilities and keep reported zeros for every profile."""
    specification = PARSER_VERSIONS[version][0]
    names = {item["value_name"] for item in specification["objects"]}
    voltage_ref = f"INSTANTANEOUS_VOLTAGE_L{phase}"
    assert (voltage_ref in names) is has_voltage
    for voltage in ("000.0", "230.0", None):
        lines = []
        if has_voltage and voltage is not None:
            lines.append(f"1-0:{20 * phase + 12}.7.0({voltage}*V)")
        for direction, offset in (("positive", 1), ("negative", 2)):
            key = f"instantaneous_active_power_l{phase}_{direction}"
            assert (key.upper() in names) is (direction in directions)
            if direction in directions:
                lines.append(f"1-0:{20 * phase + offset}.7.0(00.000*kW)")
        body = "\r\n".join(["/TEST", "", *lines, "!"])
        parser = TelegramParser(specification)
        checksum = f"{parser.crc16(body):04X}" if specification["checksum_support"] else ""
        telegram = parser.parse(f"{body}{checksum}\r\n")
        for direction in ("positive", "negative"):
            key = f"instantaneous_active_power_l{phase}_{direction}"
            description = next(item for item in sensor_module.SENSORS if item.key == key)
            supported = sensor_module.is_supported_description(telegram, description, version)
            assert supported is (direction in directions)
            if supported:
                entity = _phase_power_entity(phase, direction, telegram, version)
                assert entity.available
                assert entity.native_value == 0


@pytest.mark.parametrize("phase", [1, 2, 3])
@pytest.mark.parametrize(
    ("value", "unit", "precision"),
    [
        (0, "V", 0), (0.0, "V", 0), (Decimal("-0.000"), "V", 0),
        (Decimal("230.0"), "V", 1), (Decimal("230.5"), "V", 1),
        (Decimal("0.00001"), "V", 1), (Decimal("1e-1000"), "V", 1),
        (-1, "V", 1), (False, "V", 1), ("0", "V", 1),
        (None, "V", 1), ("invalid", "V", 1), (Decimal("NaN"), "V", 1),
        (Decimal("sNaN"), "V", 1), (float("inf"), "V", 1),
        (0, "A", 1), (0, None, 1),
    ],
)
def test_phase_voltage_precision_exact_sample(
    phase: int, value: object, unit: str | None, precision: int
) -> None:
    """Classify raw numeric zero without changing inherited native semantics."""
    key = f"instantaneous_voltage_l{phase}"
    description = next(item for item in sensor_module.SENSORS if item.key == key)
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": "5"},
        entry_id="test-entry",
    )
    telegram = SimpleNamespace(**{
        key.upper(): SimpleNamespace(value=value, unit=unit)
    })
    entity = sensor_module.DSMRPhaseVoltageSensor(
        description, entry, telegram, SensorDeviceClass.VOLTAGE, "V"
    )
    legacy = DSMREntity(description, entry, telegram, SensorDeviceClass.VOLTAGE, "V")
    assert description.suggested_display_precision == 1
    assert entity.suggested_display_precision == precision
    assert entity.available == legacy.available
    assert entity.unique_id == legacy.unique_id
    assert entity.state_class == legacy.state_class
    assert entity.entity_category == legacy.entity_category
    assert entity.native_unit_of_measurement == legacy.native_unit_of_measurement
    if isinstance(value, (int, float, Decimal)) and (
        not isinstance(value, Decimal) or value.is_finite()
    ) and value != float("inf"):
        assert entity.native_value == legacy.native_value
    entity.update_data(SimpleNamespace())
    assert entity.native_value is None
    assert entity.suggested_display_precision == 1
    entity.update_data(None)
    assert not entity.available
    assert entity.suggested_display_precision == 1
    entity.update_data(telegram)
    assert entity.suggested_display_precision == precision


@pytest.mark.parametrize(
    ("version", "supported"),
    [
        ("2.2", False), ("4", False), ("5", True), ("5B", True),
        ("5L", True), ("5S", True), ("Q3D", False), ("5EONHU", True),
    ],
)
@pytest.mark.parametrize("phase", [1, 2, 3])
def test_phase_voltage_precision_parser_profiles(
    version: str, supported: bool, phase: int
) -> None:
    """Only existing phase-voltage capability participates in dynamic precision."""
    spec = PARSER_VERSIONS[version][0]
    key = f"instantaneous_voltage_l{phase}"
    description = next(item for item in sensor_module.SENSORS if item.key == key)
    names = {item["value_name"] for item in spec["objects"]}
    assert (key.upper() in names) is supported
    entry = SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": version},
        entry_id="test-entry",
    )
    for sample, precision in (("000.0", 0), ("230.0", 1), ("231.2", 1)):
        lines = [f"1-0:{20 * phase + 12}.7.0({sample}*V)"] if supported else []
        body = "\r\n".join(["/TEST", "", *lines, "!"])
        parser = TelegramParser(spec)
        checksum = f"{parser.crc16(body):04X}" if spec["checksum_support"] else ""
        telegram = parser.parse(f"{body}{checksum}\r\n")
        assert sensor_module.is_supported_description(telegram, description, version) is supported
        if supported:
            entity = sensor_module.DSMRPhaseVoltageSensor(
                description, entry, telegram, SensorDeviceClass.VOLTAGE, "V"
            )
            assert entity.native_value == float(sample)
            assert entity.suggested_display_precision == precision
