"""Regression tests for independent, unrounded DSMR 5 current sensors."""

import asyncio
import json
import math
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from dsmr import DsmrState
from dsmr import sensor as sensor_module
from dsmr_parser import telegram_specifications
from dsmr_parser.dsmr_versions import DSMR_VERSIONS as PARSER_VERSIONS
from dsmr_parser.objects import Telegram
from dsmr_parser.parsers import TelegramParser
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfElectricCurrent
from homeassistant.core import CoreState


def _entry(version: str = "5") -> SimpleNamespace:
    """Build a config entry with stable, nonidentifying electricity identity."""
    return SimpleNamespace(
        data={"serial_id": "test-meter", "dsmr_version": version},
        entry_id="test-entry",
    )


def _telegram(
    *,
    voltages: tuple[object, object, object] = (230, 230, 230),
    currents: tuple[object, object, object] = (3, 5, 2),
    imported: tuple[object, object, object] = (690, 0, 460),
    exported: tuple[object, object, object] = (0, 1150, 0),
    power_unit: str = "W",
) -> SimpleNamespace:
    """Create independent phase objects with explicit units in one telegram."""
    values = {}
    for phase in (1, 2, 3):
        index = phase - 1
        values[f"INSTANTANEOUS_VOLTAGE_L{phase}"] = SimpleNamespace(
            value=voltages[index], unit="V"
        )
        values[f"INSTANTANEOUS_CURRENT_L{phase}"] = SimpleNamespace(
            value=currents[index], unit="A"
        )
        for direction, readings in (("POSITIVE", imported), ("NEGATIVE", exported)):
            values[f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_{direction}"] = (
                SimpleNamespace(value=readings[index], unit=power_unit)
            )
    return SimpleNamespace(**values)


def _sensor(
    key: str, telegram: SimpleNamespace | Telegram, version: str = "5"
) -> sensor_module.DSMRDerivedCurrentSensor:
    """Instantiate one derived entity without enabling its source entities."""
    description = next(
        item for item in sensor_module.DERIVED_CURRENT_SENSORS if item.key == key
    )
    return sensor_module.DSMRDerivedCurrentSensor(description, _entry(version), telegram)


def test_current_metadata_and_existing_identity() -> None:
    """Keep old keys and readings while new entities use the same meter device."""
    telegram = _telegram(currents=(Decimal("3.1254"), Decimal("0.2507"), 2))
    for phase in (1, 2, 3):
        old = next(
            item
            for item in sensor_module.SENSORS
            if item.key == f"instantaneous_current_l{phase}"
        )
        assert old.translation_key == old.key
        assert old.entity_category == EntityCategory.DIAGNOSTIC
        assert old.suggested_display_precision == 0
        assert old.entity_registry_enabled_default is False
        assert old.obis_reference == f"INSTANTANEOUS_CURRENT_L{phase}"
    for description in sensor_module.DERIVED_CURRENT_SENSORS:
        entity = _sensor(description.key, telegram)
        assert entity.unique_id == f"test-meter_{description.key}"
        assert entity.device_info.identifiers == {("dsmr", "test-meter")}
        assert entity.native_unit_of_measurement == UnitOfElectricCurrent.AMPERE
        assert description.device_class == SensorDeviceClass.CURRENT
        assert description.state_class == SensorStateClass.MEASUREMENT
        assert description.entity_registry_enabled_default is False
        assert description.suggested_display_precision == 3
        assert description.entity_category == (
            EntityCategory.DIAGNOSTIC
            if description.key in sensor_module.NATIVE_CURRENT_TOTAL_KEYS
            else None
        )
    assert _sensor("instantaneous_current_total", telegram).native_value == math.fsum(
        (3.1254, 0.2507, 2)
    )


def test_native_phase_sensor_keeps_existing_value_and_precision() -> None:
    """The new unrounded total does not change legacy native phase states."""
    telegram = _telegram(currents=(Decimal("3.1254"), 0, 0))
    description = next(
        item for item in sensor_module.SENSORS if item.key == "instantaneous_current_l1"
    )
    entity = sensor_module.DSMREntity(
        description,
        _entry(),
        telegram,
        SensorDeviceClass.CURRENT,
        UnitOfElectricCurrent.AMPERE,
    )
    assert entity.unique_id == "test-meter_instantaneous_current_l1"
    assert entity.native_value == 3.125  # Existing native rounding is unchanged.
    assert description.suggested_display_precision == 0
    assert _sensor("instantaneous_current_total", telegram).native_value == 3.1254


def test_mixed_directions_and_unrounded_phase_calculation() -> None:
    """Sum phase magnitudes without cancellation across import and export."""
    telegram = _telegram(
        voltages=(230, 231, 229),
        imported=(100, 500, 0),
        exported=(0, 0, 750),
    )
    expected_import = 100 / 230 + 500 / 231
    expected_export = 750 / 229
    assert _sensor("calculated_current_l1", telegram).native_value == 100 / 230
    assert _sensor("calculated_current_l2", telegram).native_value == 500 / 231
    assert _sensor("calculated_current_l3", telegram).native_value == 750 / 229
    assert _sensor(
        "calculated_current_import_total", telegram
    ).native_value == pytest.approx(expected_import)
    assert _sensor(
        "calculated_current_export_total", telegram
    ).native_value == pytest.approx(expected_export)
    assert _sensor("calculated_current_total", telegram).native_value == pytest.approx(
        expected_import + expected_export
    )

    native_import = _sensor("instantaneous_current_import_total", telegram)
    native_export = _sensor("instantaneous_current_export_total", telegram)
    native_total = _sensor("instantaneous_current_total", telegram)
    assert (
        native_import.native_value,
        native_export.native_value,
        native_total.native_value,
    ) == (8, 2, 10)
    assert (
        native_total.native_value
        == native_import.native_value + native_export.native_value
    )


def test_explicit_inactive_phases_and_topology_promotion() -> None:
    """Count explicit 0 V phases as inactive, but never downgrade known phases."""
    first = _telegram(
        voltages=(230, 0, 0),
        currents=(3, 0, 0),
        imported=(690, 0, 0),
        exported=(0, 0, 0),
    )
    entity = _sensor("calculated_current_total", first)
    native = _sensor("instantaneous_current_total", first)
    assert entity.native_value == 3
    assert native.native_value == 3

    second = _telegram(
        voltages=(230, 231, 0),
        currents=(3, 2, 0),
        imported=(690, 462, 0),
        exported=(0, 0, 0),
    )
    entity.update_data(second)
    native.update_data(second)
    assert entity.native_value == 5
    assert native.native_value == 5

    third = _telegram(
        voltages=(230, 0, 0),
        currents=(3, 0, 0),
        imported=(690, 0, 0),
        exported=(0, 0, 0),
    )
    entity.update_data(third)
    native.update_data(third)
    assert entity.native_value is None  # Known L2 needs valid voltage.
    assert native.native_value == 3  # Native magnitude needs no live voltage.

    second.INSTANTANEOUS_VOLTAGE_L2 = SimpleNamespace(value=231, unit="V")
    entity.update_data(second)
    assert entity.native_value == 5


@pytest.mark.parametrize(
    ("voltages", "count"),
    [
        ((230, 0, 0), 1), ((230, 0, 229), 2), ((230, 231, 229), 3),
        ((0, 0, 0), None), ((230, None, 229), None), ((230, False, 229), None),
        ((230, -1, 229), None), ((230, "nan", 229), None), ((0, 0, 0.0001), 1),
    ],
)
def test_phase_count(voltages: tuple, count: int | None) -> None:
    """Count unrounded energized phases independently of current sensors."""
    telegram = SimpleNamespace(**{
        f"INSTANTANEOUS_VOLTAGE_L{i}": SimpleNamespace(value=value, unit="V")
        for i, value in enumerate(voltages, 1) if value is not None
    })
    sensor = sensor_module.DSMRPhaseCountSensor(
        sensor_module.PHASE_COUNT_DESCRIPTION, _entry(), telegram, None, None
    )
    assert sensor.native_value == count
    assert sensor.available == (count is not None)
    sensor.update_data(None)
    assert not sensor.available


def test_phase_count_publishes_missing_l1(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing primary register must publish unavailable to Home Assistant."""
    entity = sensor_module.DSMRPhaseCountSensor(
        sensor_module.PHASE_COUNT_DESCRIPTION, _entry(), _telegram(), None, None
    )
    entity.hass = MagicMock()
    writes = []
    monkeypatch.setattr(entity, "async_write_ha_state", lambda: writes.append(entity.native_value))
    telegram = _telegram()
    del telegram.INSTANTANEOUS_VOLTAGE_L1
    entity.update_data(telegram)
    entity.update_data(_telegram())
    assert writes == [None, 3]


@pytest.mark.parametrize(("volts", "amps", "expected"), [
    ((230, 230, 230), (7, 0, 0), 1),
    ((230, 0, 230), (3, 2, 1), 3),
    ((230, 0, 230), (3, 0, 1), None),
    ((230, 230, 230), (0, 0, 0), 0),
])
def test_fluvius_current_count(volts: tuple, amps: tuple, expected: int | None) -> None:
    telegram = _telegram(voltages=volts, currents=amps)
    sensor = sensor_module.DSMRCurrentPhaseCount(
        sensor_module.PHASE_COUNT_DESCRIPTION, _entry("5B"), telegram, None, None
    )
    assert sensor.native_value == expected
    del telegram.INSTANTANEOUS_CURRENT_L3
    assert sensor.native_value is None


def test_only_l2_is_connected_and_discovered() -> None:
    """No total requires L1 when another phase is the sole energized phase."""
    telegram = _telegram(
        voltages=(0, 230, 0),
        currents=(0, 2, 0),
        imported=(0, 460, 0),
        exported=(0, 0, 0),
    )
    del telegram.INSTANTANEOUS_CURRENT_L1
    del telegram.INSTANTANEOUS_ACTIVE_POWER_L1_POSITIVE
    del telegram.INSTANTANEOUS_ACTIVE_POWER_L1_NEGATIVE
    entities = list(
        sensor_module.create_derived_current_entities(telegram, _entry(), "5")
    )
    by_key = {entity.entity_description.key: entity for entity in entities}
    assert len(entities) == 8
    assert "calculated_current_l1" not in by_key
    assert not by_key["calculated_current_l3"].available
    assert by_key["calculated_current_l2"].native_value == 2
    assert by_key["calculated_current_total"].native_value == 2
    assert by_key["instantaneous_current_total"].native_value == 2


@pytest.mark.parametrize("inactive_phase", [1, 2, 3])
@pytest.mark.parametrize("verified", [False, True])
def test_zero_voltage_phase_is_discovered_and_recovers(
    inactive_phase: int, verified: bool
) -> None:
    """Discover phases by register presence, independently of live voltage."""
    phases = (1, 2, 3)
    voltages = tuple(0 if phase == inactive_phase else 230 for phase in phases)
    currents = tuple(0 if phase == inactive_phase else 3 for phase in phases)
    imported = tuple(0 if phase == inactive_phase else 690 for phase in phases)
    telegram = _telegram(
        voltages=voltages,
        currents=currents,
        imported=imported,
        exported=(0, 0, 0),
    )
    if verified:
        _identify_am550(telegram)
    entry = _entry()
    entities = list(
        sensor_module.create_derived_current_entities(telegram, entry, "5")
    )
    by_key = {entity.entity_description.key: entity for entity in entities}
    assert by_key.keys() == sensor_module.DERIVED_CURRENT_KEYS
    target = by_key[f"calculated_current_l{inactive_phase}"]
    unique_id = target.unique_id
    assert target.native_value == (0 if verified else None)
    assert target.available is verified
    assert target.entity_description.entity_registry_enabled_default is False
    assert by_key["calculated_current_total"].native_value == 6
    assert by_key["instantaneous_current_total"].native_value == 6

    restored = _telegram(
        imported=(100, 100, 100), exported=(0, 0, 0), currents=(1, 1, 1)
    )
    target.update_data(restored)
    assert target.native_value == 100 / 230
    assert target.available
    assert target.unique_id == unique_id
    assert not list(
        sensor_module.create_derived_current_entities(
            restored, entry, "5", set(by_key)
        )
    )
    target.update_data(telegram)
    assert target.native_value == (0 if verified else None)
    assert target.available is verified


@pytest.mark.parametrize(
    "reference",
    [
        "INSTANTANEOUS_VOLTAGE_L3",
        "INSTANTANEOUS_ACTIVE_POWER_L3_POSITIVE",
        "INSTANTANEOUS_ACTIVE_POWER_L3_NEGATIVE",
    ],
)
def test_zero_voltage_phase_waits_for_missing_register(reference: str) -> None:
    """Do not invent missing registers; discover L3 later even at 0 V."""
    telegram = _telegram(
        voltages=(230, 230, 0),
        currents=(3, 5, 0),
        imported=(690, 0, 0),
        exported=(0, 1150, 0),
    )
    reading = getattr(telegram, reference)
    delattr(telegram, reference)
    entry = _entry()
    entities = list(
        sensor_module.create_derived_current_entities(telegram, entry, "5")
    )
    known_keys = {entity.entity_description.key for entity in entities}
    assert "calculated_current_l3" not in known_keys

    setattr(telegram, reference, reading)
    discovered = {
        entity.entity_description.key: entity
        for entity in sensor_module.create_derived_current_entities(
            telegram, entry, "5", known_keys
        )
    }
    assert "calculated_current_l3" in discovered
    assert not discovered["calculated_current_l3"].available


def test_missing_voltage_cannot_establish_one_phase() -> None:
    """An absent L2 object is not proof of an inactive phase."""
    telegram = _telegram()
    del telegram.INSTANTANEOUS_VOLTAGE_L2
    entity = _sensor("instantaneous_current_total", telegram)
    assert entity.native_value is None
    assert not entity.available

    entity.update_data(_telegram())
    assert entity.native_value == 10
    entity.update_data(None)
    assert not entity.available
    entity.update_data(_telegram())
    assert entity.native_value == 10


def test_native_totals_remain_independent_of_later_voltage_gap() -> None:
    """After topology confirmation, native magnitudes need no live voltage."""
    native = _sensor("instantaneous_current_total", _telegram())
    directional = _sensor("instantaneous_current_import_total", _telegram())
    calculated = _sensor("calculated_current_total", _telegram())
    telegram = _telegram()
    del telegram.INSTANTANEOUS_VOLTAGE_L2
    for entity in (native, directional, calculated):
        entity.update_data(telegram)
    assert native.native_value == 10
    assert directional.native_value == 5
    assert calculated.native_value is None


def test_inactive_phase_requires_explicit_noncontradictory_zero() -> None:
    """A 0 V phase with nonzero current or power is not a valid placeholder."""
    telegram = _telegram(voltages=(230, 0, 0), currents=(3, 5, 0))
    assert _sensor("instantaneous_current_total", telegram).native_value is None
    telegram = _telegram(voltages=(230, 0, 0), currents=(3, 0, 0), imported=(690, 1, 0))
    assert _sensor("calculated_current_total", telegram).native_value is None


@pytest.mark.parametrize("missing_voltage", [False, True])
def test_conflicting_update_invalidates_all_totals(missing_voltage: bool) -> None:
    """Do not reuse cached phases when an inactive phase reports a conflict."""
    valid = _telegram(
        voltages=(230, 0, 0),
        currents=(3, 0, 0),
        imported=(690, 0, 0),
        exported=(0, 0, 0),
    )
    entities = list(sensor_module.create_derived_current_entities(valid, _entry(), "5"))
    totals = [
        entity for entity in entities if entity.entity_description.key.endswith("_total")
    ]
    assert len(totals) == 6

    conflict = _telegram(
        voltages=(230, 0, 0),
        currents=(3, 2, 0),
        imported=(690, 460, 0),
        exported=(0, 0, 0),
    )
    if missing_voltage:
        del conflict.INSTANTANEOUS_VOLTAGE_L3
    for entity in totals:
        entity.update_data(conflict)
        assert not entity.available
        assert entity.native_value is None
        entity.update_data(valid)
        assert entity.available


def test_partial_new_phase_cannot_be_ignored() -> None:
    """Keep totals unavailable until additional energized phases are confirmed."""
    first = _telegram(
        voltages=(230, 0, 0),
        currents=(3, 0, 0),
        imported=(690, 0, 0),
        exported=(0, 0, 0),
    )
    entity = _sensor("instantaneous_current_total", first)
    partial = _telegram()
    del partial.INSTANTANEOUS_VOLTAGE_L3
    entity.update_data(partial)
    assert entity.native_value is None
    entity.update_data(_telegram())
    assert entity.native_value == 10


@pytest.mark.parametrize("disconnect", [False, True])
@pytest.mark.parametrize("confirm_additional_phase", [False, True])
@pytest.mark.parametrize("evidence_from_power_only", [False, True])
def test_unresolved_phase_evidence_survives_incomplete_reports(
    disconnect: bool,
    confirm_additional_phase: bool,
    evidence_from_power_only: bool,
) -> None:
    """Never publish partial totals while additional phase evidence is unresolved."""
    first = _telegram(
        voltages=(230, 0, 0),
        currents=(3, 0, 0),
        imported=(690, 0, 0),
        exported=(0, 0, 0),
    )
    topology = sensor_module._CurrentTopology()
    topology.update(first)
    entry = _entry()
    entities = list(
        sensor_module.create_derived_current_entities(
            first, entry, "5", topology=topology
        )
    )
    totals = [
        entity for entity in entities if entity.entity_description.key.endswith("_total")
    ]
    assert len(totals) == 6

    def update(telegram: SimpleNamespace | None) -> None:
        """Apply one telegram to the shared topology and all existing entities."""
        topology.update(telegram)
        for current_entity in entities:
            current_entity.update_data(telegram)

    partial = _telegram(
        voltages=(230, 230, 0),
        currents=(3, 2, 0),
        imported=(690, 460, 0),
        exported=(0, 0, 0),
    )
    del partial.INSTANTANEOUS_VOLTAGE_L3
    if evidence_from_power_only:
        del partial.INSTANTANEOUS_VOLTAGE_L2
        del partial.INSTANTANEOUS_CURRENT_L2
    update(partial)
    assert all(not entity.available for entity in totals)

    if disconnect:
        update(None)

    incomplete = _telegram(
        voltages=(230, 0, 0),
        currents=(3, 0, 0),
        imported=(690, 0, 0),
        exported=(0, 0, 0),
    )
    for reference in (
        "INSTANTANEOUS_VOLTAGE_L2",
        "INSTANTANEOUS_CURRENT_L2",
        "INSTANTANEOUS_ACTIVE_POWER_L2_POSITIVE",
        "INSTANTANEOUS_ACTIVE_POWER_L2_NEGATIVE",
    ):
        delattr(incomplete, reference)
    update(incomplete)
    assert all(not entity.available for entity in totals)
    assert not any(
        entity.entity_description.key.endswith("_total")
        for entity in sensor_module.create_derived_current_entities(
            incomplete, entry, "5", topology=topology
        )
    )
    conflicting = _telegram(
        voltages=(230, 0, 0),
        currents=(3, 2, 0),
        imported=(690, 460, 0),
        exported=(0, 0, 0),
    )
    update(conflicting)
    assert all(not entity.available for entity in totals)
    update(incomplete)
    assert all(not entity.available for entity in totals)
    # A different meter is unaffected by this entry's pending evidence.
    assert _sensor("instantaneous_current_total", first).native_value == 3

    resolved = (
        _telegram(
            voltages=(230, 230, 0),
            currents=(1, 4, 0),
            imported=(230, 920, 0),
            exported=(0, 0, 0),
        )
        if confirm_additional_phase
        else first
    )
    update(resolved)
    expected = 5 if confirm_additional_phase else 3
    for entity in totals:
        assert entity.available
        assert entity.native_value == (
            0 if entity.entity_description.key.endswith("_export_total") else expected
        )

    # Confirmed phases remain required, and no earlier reading can fill a gap.
    update(incomplete)
    assert all(
        entity.available is not confirm_additional_phase for entity in totals
    )


def test_total_discovery_requires_all_active_phase_inputs() -> None:
    """Inactive objects cannot satisfy discovery of any total."""
    telegram = _telegram(
        voltages=(230, 0, 0),
        currents=(3, 0, 0),
        imported=(690, 0, 0),
        exported=(0, 0, 0),
    )
    del telegram.INSTANTANEOUS_CURRENT_L1
    del telegram.INSTANTANEOUS_ACTIVE_POWER_L1_POSITIVE
    del telegram.INSTANTANEOUS_ACTIVE_POWER_L1_NEGATIVE
    inactive_entities = list(
        sensor_module.create_derived_current_entities(telegram, _entry(), "5")
    )
    assert {entity.entity_description.key for entity in inactive_entities} == {
        "calculated_current_l2",
        "calculated_current_l3",
    }
    assert all(not entity.available for entity in inactive_entities)

    telegram = _telegram()
    del telegram.INSTANTANEOUS_CURRENT_L2
    entities = list(
        sensor_module.create_derived_current_entities(telegram, _entry(), "5")
    )
    keys = {entity.entity_description.key for entity in entities}
    assert not keys & sensor_module.NATIVE_CURRENT_TOTAL_KEYS
    assert keys == sensor_module.CALCULATED_CURRENT_KEYS


def test_late_three_phase_totals_use_meter_topology() -> None:
    """Discover native totals after a voltage gap without borrowing readings."""
    topology = sensor_module._CurrentTopology()
    first = _telegram()
    for phase in (1, 2, 3):
        delattr(first, f"INSTANTANEOUS_CURRENT_L{phase}")
    topology.update(first)
    entry = _entry()
    initial = list(
        sensor_module.create_derived_current_entities(
            first, entry, "5", topology=topology
        )
    )
    known_keys = {entity.entity_description.key for entity in initial}
    assert known_keys == sensor_module.CALCULATED_CURRENT_KEYS

    later = _telegram()
    del later.INSTANTANEOUS_VOLTAGE_L2
    topology.update(later)
    discovered = {
        entity.entity_description.key: entity
        for entity in sensor_module.create_derived_current_entities(
            later, entry, "5", known_keys, topology=topology
        )
    }
    assert discovered.keys() == sensor_module.NATIVE_CURRENT_TOTAL_KEYS
    assert discovered["instantaneous_current_total"].native_value == 10
    assert discovered["instantaneous_current_import_total"].native_value == 5
    assert discovered["instantaneous_current_export_total"].native_value == 5
    for entity in initial:
        entity.update_data(later)
        if entity.entity_description.key not in {
            "calculated_current_l1",
            "calculated_current_l3",
        }:
            assert not entity.available

    # Without the earlier topology, this report must not create totals.
    independent = list(
        sensor_module.create_derived_current_entities(later, _entry(), "5")
    )
    assert all(
        not entity.entity_description.key.endswith("_total")
        for entity in independent
    )


def test_independent_inputs_and_ambiguous_direction() -> None:
    """Bad power cannot spoil the native sum; bad current cannot spoil P/U."""
    telegram = _telegram(imported=(690, 1, 460), exported=(1, 1150, 0))
    assert _sensor("instantaneous_current_total", telegram).native_value == 10
    assert _sensor("instantaneous_current_import_total", telegram).native_value is None
    assert _sensor("instantaneous_current_export_total", telegram).native_value is None
    assert _sensor("calculated_current_total", telegram).native_value is None

    telegram = _telegram(currents=(None, 5, 2))
    assert _sensor("instantaneous_current_total", telegram).native_value is None
    assert _sensor("calculated_current_total", telegram).native_value == 10

    telegram = _telegram(
        currents=(3, 5, 2), imported=(0, 0, 460), exported=(0, 1150, 0)
    )
    assert _sensor("instantaneous_current_total", telegram).native_value == 10
    assert _sensor("instantaneous_current_import_total", telegram).native_value is None
    assert _sensor("instantaneous_current_export_total", telegram).native_value is None


def test_zero_reported_current_at_nonzero_power_stays_zero() -> None:
    """Do not fabricate native RMS current from a power-derived estimate."""
    telegram = _telegram(currents=(0, 0, 0))
    assert _sensor("instantaneous_current_total", telegram).native_value == 0
    assert _sensor("instantaneous_current_import_total", telegram).native_value == 0
    assert _sensor("instantaneous_current_export_total", telegram).native_value == 0
    assert _sensor("calculated_current_total", telegram).native_value == 10


def test_missing_directional_power_invalidates_directional_totals_only() -> None:
    """One absent phase direction is invalid, never implicit zero."""
    telegram = _telegram()
    del telegram.INSTANTANEOUS_ACTIVE_POWER_L2_NEGATIVE
    assert _sensor("instantaneous_current_total", telegram).native_value == 10
    assert _sensor("instantaneous_current_import_total", telegram).native_value is None
    assert _sensor("calculated_current_total", telegram).native_value is None


def test_overflowed_sum_is_unavailable_without_rounding() -> None:
    """Each finite phase can still overflow when aggregated."""
    telegram = _telegram(currents=(1e308, 1e308, 1e308))
    assert _sensor("instantaneous_current_total", telegram).native_value is None
    assert not _sensor("instantaneous_current_total", telegram).available


def test_derived_entities_publish_invalid_and_recovery_transitions() -> None:
    """Synthetic keys write changes despite having no native OBIS object."""
    entity = _sensor("calculated_current_total", _telegram())
    entity.hass = MagicMock()
    entity.async_write_ha_state = MagicMock()
    invalid = _telegram()
    del invalid.INSTANTANEOUS_ACTIVE_POWER_L3_POSITIVE
    entity.update_data(invalid)
    assert entity.native_value is None
    entity.update_data(_telegram())
    assert entity.native_value == 10
    entity.update_data(None)
    assert not entity.available
    assert entity.async_write_ha_state.call_count == 3


def test_disconnect_and_first_reconnected_telegram_bypass_throttle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Publish disconnect and reconnect even inside the normal update interval."""

    async def scenario() -> None:
        """Drive the actual sensor-platform callback through a fake reader."""
        received: dict[str, object] = {}
        listener: dict[str, object] = {}
        reader_wait = asyncio.Event()
        batches: list[list[sensor_module.DSMREntity]] = []

        def capture_batch(items: list[sensor_module.DSMREntity]) -> None:
            """Snapshot submitted entities before the platform mutates its list."""
            batches.append(list(items))

        add_entities = MagicMock(side_effect=capture_batch)

        def listen(_hass: object, _signal: str, handler: object) -> object:
            """Capture first-telegram discovery without a full HA registry."""
            listener[_signal] = handler
            return MagicMock()

        def send(_hass: object, _signal: str, telegram: object) -> None:
            """Deliver a telegram to the captured discovery callback."""
            if _signal in listener:
                listener[_signal](telegram)

        async def fake_reader(*args: object, **_kwargs: object) -> None:
            """Hold the reader open while its callback receives telegrams."""
            received["callback"] = args[3]
            await reader_wait.wait()

        # The isolated reader fixture has no Home Assistant registry.
        # Static diagnostics are covered separately through real HA entries.
        monkeypatch.setattr(
            "dsmr.physical_connection_sensor.er.async_get", MagicMock()
        )
        monkeypatch.setattr(
            "dsmr.physical_connection_sensor.er.async_entries_for_config_entry",
            MagicMock(return_value=[]),
        )
        monkeypatch.setattr("dsmr.load_sensor.async_dispatcher_connect", listen)
        monkeypatch.setattr(sensor_module, "async_dispatcher_connect", listen)
        monkeypatch.setattr(sensor_module, "async_dispatcher_send", send)
        monkeypatch.setattr(sensor_module, "create_tcp_dsmr_reader", fake_reader)
        hass = SimpleNamespace(
            loop=asyncio.get_running_loop(),
            state=CoreState.not_running,
            is_running=False,
            bus=SimpleNamespace(async_listen_once=MagicMock()),
        )
        entry = _entry()
        entry.data.update({"host": "127.0.0.1", "port": 23})
        entry.options = {"time_between_update": 30}
        entry.runtime_data = DsmrState()
        entry.async_on_unload = MagicMock()
        await sensor_module.async_setup_entry(hass, entry, add_entities)
        try:
            # Protocol diagnostics register before the first telegram.
            add_entities.assert_called_once()
            detected, configured = batches[-1]
            assert isinstance(detected, sensor_module.DSMRVersionSensor)
            assert isinstance(configured, sensor_module.DSMRConfiguredSensor)
            assert detected.unique_id == "test-meter_dsmr_version"
            assert configured.unique_id == "test-meter_dsmr_configured"
            assert not detected.available
            assert configured.available
            assert configured.native_value == "5"

            await asyncio.sleep(0)
            await asyncio.sleep(0)
            callback = received["callback"]
            first = _telegram(
                voltages=(230, 0, 0),
                currents=(3, 0, 0),
                imported=(690, 0, 0),
                exported=(0, 0, 0),
            )
            del first.INSTANTANEOUS_CURRENT_L1
            del first.INSTANTANEOUS_ACTIVE_POWER_L2_POSITIVE
            del first.INSTANTANEOUS_ACTIVE_POWER_L3_POSITIVE
            callback(first)
            assert not any(
                isinstance(entity, sensor_module.DSMRDerivedCurrentSensor)
                and entity.entity_description.key
                in sensor_module.NATIVE_CURRENT_TOTAL_KEYS
                for entity in batches[-1]
            )

            # The first later report has no L2 voltage, but supplies the
            # previously missing current input for the confirmed L1 phase.
            later = _telegram(
                voltages=(230, 0, 0),
                currents=(3, 0, 0),
                imported=(690, 0, 0),
                exported=(0, 0, 0),
            )
            del later.INSTANTANEOUS_VOLTAGE_L2
            del later.INSTANTANEOUS_ACTIVE_POWER_L2_POSITIVE
            del later.INSTANTANEOUS_ACTIVE_POWER_L3_POSITIVE
            callback(None)
            callback(later)
            assert add_entities.call_count == 3
            native_totals = {
                entity.entity_description.key: entity
                for entity in batches[-1]
            }
            assert native_totals.keys() == sensor_module.NATIVE_CURRENT_TOTAL_KEYS | {"current_carrying_phase_count"}
            target = native_totals["instantaneous_current_total"]
            assert native_totals["instantaneous_current_import_total"].native_value == 3
            assert native_totals["instantaneous_current_export_total"].native_value == 0
            assert target.native_value == 3
            callback(None)
            assert not target.available
            callback({})
            callback(_telegram())
            assert target.native_value == 10
            assert add_entities.call_count == 4
            late_entities = batches[-1]
            assert {item.entity_description.key for item in late_entities} == {
                "installed_phase_count",
                "current_activity_phase_count",
                "calculated_current_l2",
                "calculated_current_l3",
            }
            activity = next(
                item for item in late_entities
                if item.entity_description.key == "current_activity_phase_count"
            )
            assert activity.native_value == 3
            callback({})
            callback(_telegram())
            assert add_entities.call_count == 4
            assert activity.native_value == 3
            assert sum(
                isinstance(entity, sensor_module.DSMRCurrentActivityPhaseCount)
                for batch in batches
                for entity in batch
            ) == 1

            # Neither first-telegram discovery nor reconnect may add them again.
            protocol_entities = [
                entity
                for batch in batches
                for entity in batch
                if isinstance(
                    entity,
                    (sensor_module.DSMRVersionSensor, sensor_module.DSMRConfiguredSensor),
                )
            ]
            assert protocol_entities == [detected, configured]
            assert configured.available
            assert configured.native_value == "5"
        finally:
            entry.runtime_data.task.cancel()
            await entry.runtime_data.task

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "value", [True, -1, "invalid", float("nan"), float("inf"), 10**400]
)
def test_invalid_readings_invalidate_only_affected_sensors(value: object) -> None:
    """Reject booleans, negatives, malformed values, nonfinite and overflow."""
    telegram = _telegram()
    telegram.INSTANTANEOUS_CURRENT_L1.value = value
    assert _sensor("instantaneous_current_total", telegram).native_value is None
    assert _sensor("calculated_current_total", telegram).native_value == 10

    telegram = _telegram()
    telegram.INSTANTANEOUS_ACTIVE_POWER_L1_POSITIVE.value = value
    assert _sensor("calculated_current_l1", telegram).native_value is None
    assert _sensor("instantaneous_current_total", telegram).native_value == 10
    assert _sensor("instantaneous_current_import_total", telegram).native_value is None


def test_units_zero_load_and_fractional_native_current() -> None:
    """Normalize kW, accept zero and preserve fractional native readings."""
    telegram = _telegram(
        currents=(Decimal("3.1254"), Decimal("0.2507"), Decimal("2.0001")),
        imported=(Decimal("0.690"), Decimal("0"), Decimal("0.460")),
        exported=(Decimal("0"), Decimal("1.150"), Decimal("0")),
        power_unit="kW",
    )
    assert _sensor("calculated_current_total", telegram).native_value == 10
    assert _sensor("instantaneous_current_total", telegram).native_value == math.fsum(
        (3.1254, 0.2507, 2.0001)
    )
    assert _sensor(
        "instantaneous_current_import_total", telegram
    ).native_value == math.fsum((3.1254, 2.0001))
    assert (
        _sensor("instantaneous_current_export_total", telegram).native_value == 0.2507
    )

    empty = _telegram(currents=(0, 0, 0), imported=(0, 0, 0), exported=(0, 0, 0))
    assert _sensor("calculated_current_total", empty).native_value == 0
    assert _sensor("instantaneous_current_import_total", empty).native_value == 0


@pytest.mark.parametrize(
    "ref,unit",
    [
        ("INSTANTANEOUS_VOLTAGE_L1", "kV"),
        ("INSTANTANEOUS_CURRENT_L1", "mA"),
        ("INSTANTANEOUS_ACTIVE_POWER_L1_POSITIVE", "VA"),
    ],
)
def test_unsupported_units_reject_relevant_measurements(ref: str, unit: str) -> None:
    """Do not silently re-label unsupported units as V, A or W."""
    telegram = _telegram()
    getattr(telegram, ref).unit = unit
    calculated = _sensor("calculated_current_total", telegram).native_value
    native_entity = _sensor("instantaneous_current_total", _telegram())
    native_entity.update_data(telegram)
    native = native_entity.native_value
    if "CURRENT" in ref:
        assert calculated == 10
        assert native is None
    else:
        assert calculated is None
        assert native == 10


def test_parser_v5_exposes_source_units_and_values() -> None:
    """Use actual parser telegram objects rather than HA source entity state."""
    prefix = (
        "/TEST\\2M550T-1013\r\n"
        + "".join(
            f"1-0:{obis}.7.0({value}*{unit})\r\n"
            for obis, value, unit in (
                (32, "230.0", "V"),
                (52, "230.0", "V"),
                (72, "230.0", "V"),
                (31, "003", "A"),
                (51, "005", "A"),
                (71, "002", "A"),
                (21, "00.690", "kW"),
                (41, "00.000", "kW"),
                (61, "00.460", "kW"),
                (22, "00.000", "kW"),
                (42, "01.150", "kW"),
                (62, "00.000", "kW"),
            )
        )
        + "!"
    )
    crc = TelegramParser.crc16(prefix)
    telegram = TelegramParser(telegram_specifications.V5).parse(
        f"{prefix}{crc:04X}\r\n"
    )
    entities = list(
        sensor_module.create_derived_current_entities(telegram, _entry(), "5")
    )
    assert len(entities) == 9
    assert len({entity.unique_id for entity in entities}) == 9
    by_key = {entity.entity_description.key: entity for entity in entities}
    assert by_key["calculated_current_total"].native_value == 10
    assert by_key["instantaneous_current_total"].native_value == 10
    assert by_key["instantaneous_current_import_total"].native_value == 5


def test_discovery_and_translation_coverage() -> None:
    """Reject unsupported versions and keep every maintained translation key."""
    telegram = _telegram()
    assert not list(
        sensor_module.create_derived_current_entities(SimpleNamespace(), _entry("4"), "4")
    )
    assert (
        len(
            list(sensor_module.create_derived_current_entities(telegram, _entry(), "5"))
        )
        == 9
    )
    source = Path(__file__).parents[1] / "custom_components" / "dsmr"
    names = {item.key for item in sensor_module.DERIVED_CURRENT_SENSORS}
    names.update(f"instantaneous_current_l{phase}" for phase in (1, 2, 3))
    for path in (source / "strings.json", *(source / "translations").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]
        assert names <= data.keys(), path


def test_current_sensor_names_are_localized() -> None:
    """Reject English placeholders in non-English current sensor catalogs."""
    source = Path(__file__).parents[1] / "custom_components" / "dsmr"
    english = json.loads((source / "strings.json").read_text(encoding="utf-8"))[
        "entity"
    ]["sensor"]
    names = set(sensor_module.DERIVED_CURRENT_KEYS)
    native_keys = sensor_module.NATIVE_CURRENT_TOTAL_KEYS | {
        f"instantaneous_current_l{phase}" for phase in (1, 2, 3)
    }
    names.update(native_keys)
    for path in (source / "translations").glob("*.json"):
        sensors = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]
        for key in names:
            name = sensors[key]["name"]
            assert name.strip(), (path, key)
            if path.stem not in {"en", "en-GB"}:
                assert name != english[key]["name"], (path, key)
            if key in native_keys:
                assert "(RMS)" not in name, (path, key)
                assert name.endswith("{measurement_type}")

@pytest.mark.parametrize(("model_code", "suffix"), [("E0054", " (RMS)"), ("E9999", "")])
def test_rms_designation_requires_verified_meter(model_code: str, suffix: str) -> None:
    telegram = _telegram()
    telegram.EQUIPMENT_IDENTIFIER = SimpleNamespace(value=(model_code + "0" * 12).encode().hex())
    key = "instantaneous_current_l1"
    description = next(d for d in sensor_module.SENSORS if d.key == key)
    entity = sensor_module.DSMREntity(description, _entry(), telegram, SensorDeviceClass.CURRENT, "A")
    assert entity.translation_key == key
    assert entity.translation_placeholders == {"measurement_type": suffix}
    assert entity.unique_id == "test-meter_" + key
    assert entity.native_value == 3

def test_supported_profiles_keep_native_measurements_independent() -> None:
    telegram = _telegram(voltages=(230, 0, 230), currents=(3, 2, 1))
    def entities(version: str):
        return {e.entity_description.key: e for e in sensor_module.create_derived_current_entities(telegram, _entry(version), version)}
    assert entities("5B")["instantaneous_current_total"].native_value == 6
    assert "calculated_current_l2" not in entities("5B")
    telegram.INSTANTANEOUS_CURRENT_L2.value = 0
    assert "instantaneous_current_total" not in entities("5B")
    for i in (1, 2, 3):
        delattr(telegram, f"INSTANTANEOUS_VOLTAGE_L{i}")
    assert "instantaneous_current_total" not in entities("4")
    telegram.INSTANTANEOUS_CURRENT_L2.value = 2
    native_total = entities("4")["instantaneous_current_total"]
    assert native_total.native_value == 6
    telegram.INSTANTANEOUS_CURRENT_L2.value = 0
    native_total.update_data(telegram)
    assert native_total.native_value == 4
    del telegram.INSTANTANEOUS_CURRENT_L2
    native_total.update_data(telegram)
    assert not native_total.available


def test_swedish_rms_requires_matching_telegram_profile() -> None:
    telegram = _telegram()
    assert not sensor_module._has_rms_profile(telegram, "5S")
    for key in ("P1_MESSAGE_TIMESTAMP", "ELECTRICITY_REACTIVE_IMPORTED_TOTAL", "ELECTRICITY_REACTIVE_EXPORTED_TOTAL"):
        setattr(telegram, key, SimpleNamespace(value=0))
    assert sensor_module._has_rms_profile(telegram, "5S")
    assert not sensor_module._has_rms_profile(telegram, "5")


def _identify_am550(telegram: SimpleNamespace) -> None:
    """Attach the verified meter type with a wholly synthetic identifier."""
    telegram.EQUIPMENT_IDENTIFIER = SimpleNamespace(
        value=("E0054" + "0" * 12).encode("ascii").hex()
    )


@pytest.mark.parametrize("phase", [1, 2, 3])
@pytest.mark.parametrize("power_unit", ["W", "kW"])
@pytest.mark.parametrize("zero", [0, -0.0, Decimal("-0.000")])
def test_verified_phase_zero(phase: int, power_unit: str, zero: object) -> None:
    """Corroborated zero is valid without rounding or changing other phases."""
    telegram = _telegram(
        voltages=(zero, zero, zero),
        currents=(zero, zero, zero),
        imported=(zero, zero, zero),
        exported=(zero, zero, zero),
        power_unit=power_unit,
    )
    _identify_am550(telegram)
    entity = _sensor(f"calculated_current_l{phase}", telegram)
    assert entity.native_value == 0
    assert entity.available
    assert entity.unique_id == f"test-meter_calculated_current_l{phase}"
    assert entity.suggested_display_precision == 3
    assert entity.native_unit_of_measurement == UnitOfElectricCurrent.AMPERE
    assert entity.device_class is SensorDeviceClass.CURRENT
    assert entity.state_class is SensorStateClass.MEASUREMENT


@pytest.mark.parametrize("phase", [1, 2, 3])
@pytest.mark.parametrize(
    ("reference", "unit"),
    [
        ("INSTANTANEOUS_VOLTAGE_L{}", "V"),
        ("INSTANTANEOUS_CURRENT_L{}", "A"),
        ("INSTANTANEOUS_ACTIVE_POWER_L{}_POSITIVE", "kW"),
        ("INSTANTANEOUS_ACTIVE_POWER_L{}_NEGATIVE", "kW"),
    ],
)
@pytest.mark.parametrize(
    "invalid",
    [
        "absent", None, False, "invalid", "0", Decimal("NaN"), Decimal("sNaN"),
        Decimal("Infinity"), Decimal("-1"), Decimal("-1e-1000"), Decimal("1e-1000"),
        "wrong-unit",
    ],
)
def test_verified_phase_zero_requires_exact_registers(
    phase: int, reference: str, unit: str, invalid: object
) -> None:
    """Reject missing, malformed, contradictory or underflowing zero evidence."""
    telegram = _telegram(
        voltages=(0, 0, 0), currents=(0, 0, 0),
        imported=(0, 0, 0), exported=(0, 0, 0), power_unit="kW",
    )
    _identify_am550(telegram)
    ref = reference.format(phase)
    entity = _sensor(f"calculated_current_l{phase}", telegram)
    assert entity.native_value == 0
    if isinstance(invalid, str) and invalid == "absent":
        delattr(telegram, ref)
    else:
        wrong_unit = isinstance(invalid, str) and invalid == "wrong-unit"
        setattr(
            telegram, ref,
            SimpleNamespace(
                value=0 if wrong_unit else invalid,
                unit="invalid" if wrong_unit else unit,
            ),
        )
    entity.update_data(telegram)
    assert entity.native_value is None
    assert not entity.available
    for other in (1, 2, 3):
        if other != phase:
            assert _sensor(f"calculated_current_l{other}", telegram).native_value == 0


@pytest.mark.parametrize("phase", [1, 2, 3])
@pytest.mark.parametrize("version", ["2.2", "4", "5", "5B", "5L", "5S", "Q3D", "5EONHU"])
@pytest.mark.parametrize("model_code", ["E0054", "E9999", None])
def test_zero_phase_requires_verified_meter_and_profile(
    phase: int, version: str, model_code: str | None
) -> None:
    """Do not enable the convention from a configured profile or zero alone."""
    telegram = _telegram(
        voltages=(0, 0, 0), currents=(0, 0, 0),
        imported=(0, 0, 0), exported=(0, 0, 0),
    )
    if model_code is not None:
        telegram.EQUIPMENT_IDENTIFIER = SimpleNamespace(
            value=(model_code + "0" * 12).encode("ascii").hex()
        )
    entity = _sensor(f"calculated_current_l{phase}", telegram, version)
    expected = 0 if version == "5" and model_code == "E0054" else None
    assert entity.native_value == expected
    assert entity.available is (expected is not None)
    entity.update_data(None)
    assert not entity.available


@pytest.mark.parametrize("version", ["2.2", "4", "5", "5B", "5L", "5S", "Q3D", "5EONHU"])
def test_zero_phase_released_parser_profiles(version: str) -> None:
    """Use only the registers supported by each released parser specification."""
    spec = PARSER_VERSIONS[version][0]
    names = {item["value_name"] for item in spec["objects"]}
    lines = []
    if "EQUIPMENT_IDENTIFIER" in names:
        lines.append(f"0-0:96.1.1({('E0054' + '0' * 12).encode('ascii').hex()})")
    for phase in (1, 2, 3):
        for reference, offset, reading in (
            (f"INSTANTANEOUS_VOLTAGE_L{phase}", 12, "000.0*V"),
            (f"INSTANTANEOUS_CURRENT_L{phase}", 11, "000*A"),
            (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE", 1, "00.000*kW"),
            (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE", 2, "00.000*kW"),
        ):
            if reference in names:
                lines.append(f"1-0:{20 * phase + offset}.7.0({reading})")
    body = "\r\n".join(["/TEST", "", *lines, "!"])
    parser = TelegramParser(spec)
    checksum = f"{parser.crc16(body):04X}" if spec["checksum_support"] else ""
    telegram = parser.parse(f"{body}{checksum}\r\n")
    entities = {
        entity.entity_description.key: entity
        for entity in sensor_module.create_derived_current_entities(
            telegram, _entry(version), version
        )
    }
    for phase in (1, 2, 3):
        key = f"calculated_current_l{phase}"
        if version in ("5", "5L", "5S"):
            assert key in entities
            assert entities[key].native_value == (0 if version == "5" else None)
        else:
            assert key not in entities


def test_verified_zero_phase_does_not_change_aggregate_outage() -> None:
    """A previously active phase remains required by all P/U aggregates."""
    active = _telegram()
    _identify_am550(active)
    keys = (
        "calculated_current_l3", "calculated_current_total",
        "calculated_current_import_total", "calculated_current_export_total",
        "instantaneous_current_total",
    )
    entities = {key: _sensor(key, active) for key in keys}
    outage = _telegram(
        voltages=(230, 230, 0), currents=(3, 5, 0),
        imported=(690, 0, 0), exported=(0, 1150, 0),
    )
    _identify_am550(outage)
    for entity in entities.values():
        entity.update_data(outage)
    assert entities["calculated_current_l3"].native_value == 0
    for key in keys[1:4]:
        assert not entities[key].available
    assert entities["instantaneous_current_total"].native_value == 8
    for entity in entities.values():
        entity.update_data(active)
    assert entities["calculated_current_total"].native_value == 10


def test_verified_zero_phase_keeps_normal_positive_voltage_calculation() -> None:
    """Never require a native-current measurement when P/U is computable."""
    telegram = _telegram(
        voltages=(Decimal("0.001"), 230, 230),
        imported=(Decimal("0.001"), 0, 460),
    )
    _identify_am550(telegram)
    del telegram.INSTANTANEOUS_CURRENT_L1
    assert _sensor("calculated_current_l1", telegram).native_value == 1


@pytest.mark.parametrize("phase", [1, 2, 3])
@pytest.mark.parametrize(
    "reference",
    ["INSTANTANEOUS_CURRENT_L{}", "INSTANTANEOUS_ACTIVE_POWER_L{}_POSITIVE",
     "INSTANTANEOUS_ACTIVE_POWER_L{}_NEGATIVE"],
)
def test_verified_phase_zero_rejects_nonzero_measurements(
    phase: int, reference: str
) -> None:
    """Reject ordinary nonzero readings as well as tiny values."""
    telegram = _telegram(
        voltages=(0, 0, 0), currents=(0, 0, 0),
        imported=(0, 0, 0), exported=(0, 0, 0),
    )
    _identify_am550(telegram)
    getattr(telegram, reference.format(phase)).value = Decimal("1")
    assert _sensor(f"calculated_current_l{phase}", telegram).native_value is None


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("instantaneous_current_total", 10),
        ("instantaneous_current_import_total", 5),
        ("instantaneous_current_export_total", 5),
    ],
)
def test_whole_ampere_native_total(key: str, expected: int) -> None:
    """Only verified whole-ampere sources get integer totals and zero decimals."""
    telegram = _telegram()
    _identify_am550(telegram)
    entity = _sensor(key, telegram)
    assert type(entity.native_value) is int
    assert entity.native_value == expected
    assert entity.suggested_display_precision == 0
    entity.update_data(None)
    assert not entity.available
    assert entity.suggested_display_precision == 0
    entity.update_data(_telegram())
    assert type(entity.native_value) is int
    assert entity.native_value == expected
    assert entity.suggested_display_precision == 0


@pytest.mark.parametrize("version", ["2.2", "4", "5", "5B", "5L", "5S", "Q3D", "5EONHU"])
@pytest.mark.parametrize("identified", [False, True])
def test_native_total_precision_requires_verified_profile(
    version: str, identified: bool
) -> None:
    """Integral observations alone do not establish whole-ampere capability."""
    telegram = _telegram()
    if identified:
        _identify_am550(telegram)
    for key in sensor_module.NATIVE_CURRENT_TOTAL_KEYS:
        entity = _sensor(key, telegram, version)
        assert entity.suggested_display_precision == (0 if version == "5" and identified else 3)
        if entity.native_value is not None:
            assert type(entity.native_value) is (int if version == "5" and identified else float)
    for key in sensor_module.CALCULATED_CURRENT_KEYS:
        assert _sensor(key, telegram, version).suggested_display_precision == 3


@pytest.mark.parametrize(
    "sample",
    [Decimal("3.1254"), Decimal("3.000"), Decimal("3.00000000000000000001"),
     Decimal("1e-1000"), 3.1254, 1000, "3.1254", "3"],
)
def test_native_total_resolution_contradiction_is_sticky(sample: object) -> None:
    """Never infer precision from a float-rounded or a later integral sample."""
    initial = _telegram()
    _identify_am550(initial)
    entities = [_sensor(key, initial) for key in sensor_module.NATIVE_CURRENT_TOTAL_KEYS]
    contradictory = _telegram(currents=(sample, 5, 2))
    _identify_am550(contradictory)
    for entity in entities:
        entity.update_data(contradictory)
        assert entity.suggested_display_precision == 3
        assert type(entity.native_value) is float
        reference = _sensor(entity.entity_description.key, contradictory)
        assert entity.native_value == reference.native_value
        entity.update_data(None)
        assert entity.native_value is None
        entity.update_data(initial)
        assert type(entity.native_value) is float
        assert entity.suggested_display_precision == 3


def test_native_total_fractional_values_and_independent_meter() -> None:
    """Preserve fractional sums and do not share evidence between meters."""
    initial = _telegram()
    _identify_am550(initial)
    first = _sensor("instantaneous_current_total", initial)
    second = _sensor("instantaneous_current_total", initial)
    decimal = _telegram(currents=(Decimal("3.1254"), Decimal("0.2507"), 2))
    _identify_am550(decimal)
    expected = {
        "instantaneous_current_total": 5.3761,
        "instantaneous_current_import_total": 5.1254,
        "instantaneous_current_export_total": 0.2507,
    }
    for key, value in expected.items():
        entity = _sensor(key, decimal)
        assert entity.native_value == pytest.approx(value)
        assert entity.suggested_display_precision == 3
    first.update_data(decimal)
    assert first.suggested_display_precision == 3
    assert second.suggested_display_precision == 0


@pytest.mark.parametrize("version", ["2.2", "4", "5", "5B", "5L", "5S", "Q3D", "5EONHU"])
@pytest.mark.parametrize("decimal_format", [False, True])
def test_native_total_resolution_released_parser(version: str, decimal_format: bool) -> None:
    """Inspect actual decoded Decimal values, not fabricated unsupported OBIS fields."""
    spec = PARSER_VERSIONS[version][0]
    names = {item["value_name"] for item in spec["objects"]}
    lines = []
    if "EQUIPMENT_IDENTIFIER" in names:
        lines.append(f"0-0:96.1.1({('E0054' + '0' * 12).encode('ascii').hex()})")
    for phase in (1, 2, 3):
        current = "003.000*A" if decimal_format else "003*A"
        for reference, offset, reading in (
            (f"INSTANTANEOUS_VOLTAGE_L{phase}", 12, "230.0*V"),
            (f"INSTANTANEOUS_CURRENT_L{phase}", 11, current),
            (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE", 1, "00.690*kW"),
            (f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE", 2, "00.000*kW"),
        ):
            if reference in names:
                lines.append(f"1-0:{20 * phase + offset}.7.0({reading})")
    body = "\r\n".join(["/TEST", "", *lines, "!"])
    parser = TelegramParser(spec)
    checksum = f"{parser.crc16(body):04X}" if spec["checksum_support"] else ""
    telegram = parser.parse(f"{body}{checksum}\r\n")
    entities = {
        entity.entity_description.key: entity
        for entity in sensor_module.create_derived_current_entities(
            telegram, _entry(version), version
        )
    }
    if version in ("2.2", "Q3D"):
        assert not sensor_module.NATIVE_CURRENT_TOTAL_KEYS.intersection(entities)
    else:
        entity = entities["instantaneous_current_total"]
        assert isinstance(telegram.INSTANTANEOUS_CURRENT_L1.value, Decimal)
        whole = version == "5" and not decimal_format
        assert entity.native_value == 9
        assert type(entity.native_value) is (int if whole else float)
        assert entity.suggested_display_precision == (0 if whole else 3)


@pytest.mark.parametrize("identified", [False, True])
def test_native_total_precision_zero_and_single_phase(identified: bool) -> None:
    """An idle directional total follows capability, not its zero value."""
    telegram = _telegram(
        voltages=(0, 230, 0), currents=(0, 5, 0),
        imported=(0, 1150, 0), exported=(0, 0, 0),
    )
    if identified:
        _identify_am550(telegram)
    for key, expected in (
        ("instantaneous_current_total", 5),
        ("instantaneous_current_import_total", 5),
        ("instantaneous_current_export_total", 0),
    ):
        entity = _sensor(key, telegram)
        assert entity.native_value == expected
        assert type(entity.native_value) is (int if identified else float)
        assert entity.suggested_display_precision == (0 if identified else 3)


@pytest.mark.parametrize("sample", [None, False, "invalid", Decimal("NaN"), Decimal("Infinity"), -1])
def test_whole_ampere_native_total_invalid_and_recovery(sample: object) -> None:
    """Missing and invalid required inputs cannot become invented integer zero."""
    initial = _telegram()
    _identify_am550(initial)
    invalid = _telegram(currents=(sample, 5, 2))
    _identify_am550(invalid)
    for key in sensor_module.NATIVE_CURRENT_TOTAL_KEYS:
        entity = _sensor(key, initial)
        entity.update_data(invalid)
        assert entity.native_value is None
        assert not entity.available
        assert entity.suggested_display_precision == 0
        entity.update_data(initial)
        assert entity.available
        assert type(entity.native_value) is int


def test_native_total_resolution_conflicting_identity() -> None:
    """A changed meter identifier cannot inherit the prior integer assumption."""
    initial = _telegram()
    _identify_am550(initial)
    entity = _sensor("instantaneous_current_total", initial)
    other = _telegram()
    other.EQUIPMENT_IDENTIFIER = SimpleNamespace(
        value=("E9999" + "0" * 12).encode("ascii").hex()
    )
    entity.update_data(other)
    assert entity.native_value == 10
    assert type(entity.native_value) is float
    assert entity.suggested_display_precision == 3
    entity.update_data(initial)
    assert entity.suggested_display_precision == 3


@pytest.mark.parametrize(
    ("currents", "imported", "exported", "expected"),
    [
        ((0, 0, 0), (0, 0, 0), (0, 0, 0), 0),
        ((1, 0, 0), (200, 0, 0), (0, 0, 0), 1),
        ((1, 0, 0), (200, Decimal("58.6"), 0), (0, 0, 0), 2),
        ((1, 0, 0), (200, 0, 0), (0, Decimal("58.6"), 0), 2),
        ((1, 0, Decimal("0.001")), (200, 1, 0), (0, 0, 0), 3),
        ((Decimal("1e-1000"), 0, 0), (0, 0, 0), (0, 0, 0), 1),
        ((0, 0, 0), (0, Decimal("1e-1000"), 0), (0, 0, 0), 1),
        ((Decimal("-0.000"), 0, 0), (0, 0, 0), (0, 0, 0), 0),
        ((1, None, 0), (None, 1, 0), (None, 0, 0), 2),
    ],
)
def test_current_activity_phase_count(
    currents: tuple[object, object, object],
    imported: tuple[object, object, object],
    exported: tuple[object, object, object],
    expected: int,
) -> None:
    """Count positive RMS or active-current evidence once per channel."""
    telegram = _telegram(
        voltages=(200, 200, 200), currents=currents,
        imported=imported, exported=exported,
    )
    assert sensor_module._current_activity_phase_count(telegram, "5") == expected


@pytest.mark.parametrize(
    "reference",
    [
        "INSTANTANEOUS_CURRENT_L2",
        "INSTANTANEOUS_VOLTAGE_L2",
        "INSTANTANEOUS_ACTIVE_POWER_L2_POSITIVE",
        "INSTANTANEOUS_ACTIVE_POWER_L2_NEGATIVE",
    ],
)
@pytest.mark.parametrize(
    "value",
    [None, False, "invalid", "0", -1, Decimal("-1e-1000"),
     Decimal("NaN"), Decimal("sNaN"), float("inf")],
)
def test_current_activity_invalid_idle_evidence(reference: str, value: object) -> None:
    """Missing or invalid inputs cannot prove an idle applicable channel."""
    telegram = _telegram(currents=(1, 0, 0), imported=(200, 0, 0), exported=(0, 0, 0))
    register = getattr(telegram, reference)
    register.value = value
    assert sensor_module._current_activity_phase_count(telegram, "5") is None
    register.value = 230 if "VOLTAGE" in reference else 0
    assert sensor_module._current_activity_phase_count(telegram, "5") == 1
    register.unit = "invalid"
    assert sensor_module._current_activity_phase_count(telegram, "5") is None
    delattr(telegram, reference)
    assert sensor_module._current_activity_phase_count(telegram, "5") is None


def test_current_activity_conflicting_power_and_verified_idle() -> None:
    """Require valid directional evidence and verified four-zero exceptions."""
    telegram = _telegram(
        voltages=(230, 200, 0), currents=(1, 0, 0),
        imported=(230, Decimal("58.6"), 0), exported=(0, 0, 0),
    )
    assert sensor_module._current_activity_phase_count(telegram, "5") is None
    _identify_am550(telegram)
    assert sensor_module._current_activity_phase_count(telegram, "5") == 2
    measured = sensor_module.DSMRCurrentPhaseCount(
        sensor_module.PHASE_COUNT_DESCRIPTION, _entry(), telegram, None, None
    )
    assert measured.native_value == 1
    assert _sensor("calculated_current_l2", telegram).native_value == pytest.approx(0.293)
    telegram.INSTANTANEOUS_ACTIVE_POWER_L2_NEGATIVE.value = Decimal("1e-1000")
    assert sensor_module._current_activity_phase_count(telegram, "5") is None
    telegram.INSTANTANEOUS_CURRENT_L2.value = Decimal("0.25")
    assert sensor_module._current_activity_phase_count(telegram, "5") == 2
    telegram.INSTANTANEOUS_ACTIVE_POWER_L3_POSITIVE.value = Decimal("1e-1000")
    assert sensor_module._current_activity_phase_count(telegram, "5") is None
    assert sensor_module._current_activity_phase_count(None, "5") is None
    assert sensor_module._current_activity_phase_count({}, "5") is None


@pytest.mark.parametrize(
    ("version", "native_supported", "estimate_supported"),
    [
        ("2.2", False, False), ("4", True, False), ("5", True, True),
        ("5B", True, True), ("5L", True, True), ("5S", True, True),
        ("Q3D", False, False), ("5EONHU", True, False),
    ],
)
def test_current_activity_released_profiles(
    version: str, native_supported: bool, estimate_supported: bool
) -> None:
    """Exercise released maps, including native-only and unsupported profiles."""
    spec = dict(PARSER_VERSIONS[version][0])
    spec["general_global_cipher"] = False
    names = {item["value_name"] for item in spec["objects"]}
    lines = []
    for phase in (1, 2, 3):
        prefix = 20 * phase
        current = f"INSTANTANEOUS_CURRENT_L{phase}"
        voltage = f"INSTANTANEOUS_VOLTAGE_L{phase}"
        positive = f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE"
        negative = f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE"
        assert (current in names) is native_supported
        assert ({voltage, positive, negative} <= names) is estimate_supported
        for reference, line in (
            (current, f"1-0:{prefix + 11}.7.0({'001' if phase == 1 else '000'}*A)"),
            (voltage, f"1-0:{prefix + 12}.7.0(229.0*V)"),
            (positive, f"1-0:{prefix + 1}.7.0({'00.067' if phase == 2 else '00.000'}*kW)"),
            (negative, f"1-0:{prefix + 2}.7.0(00.000*kW)"),
        ):
            if reference in names:
                lines.append(line)
    body = "\r\n".join(["/TEST", "", *lines, "!"])
    parser = TelegramParser(spec)
    checksum = f"{parser.crc16(body):04X}" if spec["checksum_support"] else ""
    telegram = parser.parse(f"{body}{checksum}\r\n")
    expected = 2 if estimate_supported else 1 if native_supported else None
    assert sensor_module._current_activity_phase_count(telegram, version) == expected
    # Even manually attached unsupported register objects must not create capability.
    if not native_supported:
        assert sensor_module._current_activity_phase_count(_telegram(), version) is None


def test_current_activity_belgian_ambiguity() -> None:
    """Never use reference-phase placeholders to infer inactivity."""
    telegram = _telegram(
        voltages=(230, 0, 230), currents=(1, 0, 1),
        imported=(0, 0, 0), exported=(0, 0, 0),
    )
    assert sensor_module._current_activity_phase_count(telegram, "5B") is None
    telegram.INSTANTANEOUS_CURRENT_L2.value = 1
    assert sensor_module._current_activity_phase_count(telegram, "5B") == 3
    telegram.INSTANTANEOUS_CURRENT_L3.value = 0
    assert sensor_module._current_activity_phase_count(telegram, "5B") is None
    telegram.INSTANTANEOUS_VOLTAGE_L2.value = 230
    assert sensor_module._current_activity_phase_count(telegram, "5B") == 2


def _va_entities(
    telegram: SimpleNamespace | Telegram, version: str = "5"
) -> dict[str, sensor_module.DSMRApparentPowerSensor]:
    """Build a snapshot's newly supported apparent power entities."""
    return {
        item.entity_description.key: item
        for item in sensor_module.create_apparent_power_entities(
            telegram, _entry(version), set()
        )
    }


@pytest.mark.parametrize("version", sorted(sensor_module.DSMR_VERSIONS))
def test_apparent_power_released_parser(version: str) -> None:
    """Use real parser objects; unknown and unsupported profiles discover no VA."""
    spec = PARSER_VERSIONS[version][0]
    names = {item["value_name"] for item in spec["objects"]}
    identifier = ("E0054" + "0" * 12).encode("ascii").hex()
    lines = [f"0-0:96.1.1({identifier})"]
    if version == "5S":
        lines.extend((
            "0-0:1.0.0(261229120000W)",
            "1-0:3.8.0(000001.000*kvarh)",
            "1-0:4.8.0(000001.000*kvarh)",
        ))
    for phase, volts, amps in ((1, 230, 2), (2, 232, 1), (3, 228, 3)):
        for name, offset, reading in (
            ("VOLTAGE", 12, f"{volts}.0*V"), ("CURRENT", 11, f"{amps:03d}*A"),
        ):
            if f"INSTANTANEOUS_{name}_L{phase}" in names:
                lines.append(f"1-0:{20 * phase + offset}.7.0({reading})")
    body = "\r\n".join(["/TEST", "", *lines, "!"])
    parser = TelegramParser(spec)
    checksum = f"{parser.crc16(body):04X}" if spec["checksum_support"] else ""
    telegram = parser.parse(f"{body}{checksum}\r\n")
    entities = _va_entities(telegram, version)
    if version not in {"5", "5S"}:
        assert not entities
        return
    assert {key: item.native_value for key, item in entities.items()} == {
        "apparent_power_l1": 460, "apparent_power_l2": 232,
        "apparent_power_l3": 684, "apparent_power_total": 1376,
    }
    for key, item in entities.items():
        assert item.unique_id == f"test-meter_{key}"
        assert item.device_info.identifiers == {("dsmr", "test-meter")}
        assert item.native_unit_of_measurement == "VA"
        assert item.device_class == SensorDeviceClass.APPARENT_POWER
        assert item.state_class == SensorStateClass.MEASUREMENT


@pytest.mark.parametrize("volts,amps,total", [
    ((230, 0, 0), (2, 0, 0), 460),
    ((230, 0, 228), (2, 0, 3), 1144),
    ((230, 232, 228), (0, 0, 0), 0),
    ((230, 232, 228), (Decimal("0.293"), 1, 3), 983.39),
])
def test_apparent_power_complete_and_verified_zero(
    volts: tuple[int, int, int], amps: tuple[int | Decimal, int, int], total: float
) -> None:
    """Sum only complete independent phase magnitudes without P/U fallback."""
    telegram = _telegram(voltages=volts, currents=amps, imported=(0, 0, 0), exported=(0, 0, 0))
    _identify_am550(telegram)
    entities = _va_entities(telegram)
    assert entities["apparent_power_total"].native_value == pytest.approx(total)
    assert entities["apparent_power_l1"].native_value == pytest.approx(float(volts[0] * amps[0]))
    assert not list(sensor_module.create_apparent_power_entities(telegram, _entry(), set(entities)))
    del telegram.INSTANTANEOUS_VOLTAGE_L2
    for entity in entities.values():
        entity.update_data(telegram)
    assert entities["apparent_power_l1"].available
    assert not entities["apparent_power_l2"].available
    assert not entities["apparent_power_total"].available
    entities["apparent_power_l1"].update_data(None)
    assert not entities["apparent_power_l1"].available


@pytest.mark.parametrize("reference", ["VOLTAGE", "CURRENT"])
@pytest.mark.parametrize("value", [None, True, "bad", -1, math.inf, math.nan, Decimal("-1e-999")])
def test_apparent_power_rejects_bad_inputs(reference: str, value: object) -> None:
    """Invalid source values neither become zero nor poison independent phases."""
    telegram = _telegram()
    _identify_am550(telegram)
    getattr(telegram, f"INSTANTANEOUS_{reference}_L2").value = value
    assert set(_va_entities(telegram)) == {"apparent_power_l1", "apparent_power_l3"}


def test_apparent_power_unqualified_and_conflicting_data() -> None:
    """Don't infer RMS from protocol number or accept contradictory zero/wrong units."""
    telegram = _telegram(voltages=(230, 0, 228), currents=(3, 1, 2))
    assert not _va_entities(telegram)
    _identify_am550(telegram)
    assert set(_va_entities(telegram)) == {"apparent_power_l1", "apparent_power_l3"}
    telegram.INSTANTANEOUS_VOLTAGE_L1.unit = "kV"
    assert set(_va_entities(telegram)) == {"apparent_power_l3"}
    telegram.INSTANTANEOUS_CURRENT_L3.value = 1e308
    assert not _va_entities(telegram)
    _identify_am550(telegram)
    assert not _va_entities(telegram, "5B")
