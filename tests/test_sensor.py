"""Tests for DSMR sensor value handling."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from dsmr.sensor import (
    DSMREntity,
    DSMRSensorEntityDescription,
    _get_dsmr_device_model,
)
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass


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
