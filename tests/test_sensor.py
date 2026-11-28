"""Tests for DSMR sensor value handling."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
import pytest

from dsmr.sensor import DSMREntity, DSMRSensorEntityDescription


def create_sensor(state_class: SensorStateClass) -> DSMREntity:
    """Create a DSMR sensor with the requested state class."""
    description = DSMRSensorEntityDescription(
        key="electricity_used_tariff_1",
        obis_reference="ELECTRICITY_USED_TARIFF_1",
        device_class=SensorDeviceClass.ENERGY,
        state_class=state_class,
    )
    entry = SimpleNamespace(
        data={"serial_id": "test-meter"},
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
