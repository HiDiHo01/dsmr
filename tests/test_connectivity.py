"""Verify the entry-local P1 freshness watchdog without real time delays."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from dsmr import DsmrState
from dsmr.binary_sensor import P1ConnectivitySensor
from dsmr.connectivity import TelegramWatchdog
from dsmr.const import P1_CONNECTIVITY_TIMEOUT
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.const import EntityCategory


def test_watchdog_deadlines_and_cleanup() -> None:
    """Extend deadlines, expire on silence, and reject stale session callbacks."""
    loop = Mock(spec=asyncio.AbstractEventLoop)
    loop.time.return_value = 0.0
    handles: list[Mock] = []

    def schedule(*_args: object) -> Mock:
        """Capture scheduled handles for cancellation assertions."""
        handle = Mock(spec=asyncio.TimerHandle)
        handles.append(handle)
        return handle

    loop.call_at.side_effect = schedule
    changes: list[bool] = []
    watchdog = TelegramWatchdog(loop, changes.append)
    other_changes: list[bool] = []
    other = TelegramWatchdog(loop, other_changes.append)
    watchdog.reset()
    assert changes == []
    watchdog.received()
    assert changes == [True]
    deadline, expire, generation = loop.call_at.call_args.args
    assert deadline == P1_CONNECTIVITY_TIMEOUT
    loop.time.return_value = 100.0
    watchdog.received()
    assert loop.call_at.call_count == 1
    loop.time.return_value = 120.0
    expire(generation)
    deadline, expire, generation = loop.call_at.call_args.args
    assert deadline == 220.0
    loop.time.return_value = 220.0
    expire(generation)
    assert changes == [True, False]
    watchdog.received()
    assert changes == [True, False, True]
    expire(generation)
    assert changes == [True, False, True]
    _, late_expire, late_generation = loop.call_at.call_args.args
    other.received()
    watchdog.reset()
    handles[-2].cancel.assert_called_once()
    assert changes[-1] is False and other_changes == [True]
    watchdog.received()
    late_expire(late_generation)
    assert changes[-1] is True
    watchdog.close()
    handles[-1].cancel.assert_called_once()
    watchdog.received()
    assert changes[-1] is False
    assert other_changes == [True]
    other.close()
    assert other_changes == [True, False]


@pytest.mark.parametrize("serial", ["test-meter", None, ""])
def test_connectivity_metadata_and_late_setup(serial: str | None) -> None:
    """Use the electricity identity fallback and replay the current generation."""
    runtime = DsmrState()
    entry = SimpleNamespace(
        entry_id="test-entry", data={"serial_id": serial}, runtime_data=runtime
    )
    entity = P1ConnectivitySensor(entry)
    identity = serial or entry.entry_id
    assert entity.unique_id == f"{identity}_p1_meter_connected"
    assert entity.device_info["identifiers"] == {("dsmr", identity)}
    assert entity.device_class is BinarySensorDeviceClass.CONNECTIVITY
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.available and entity.entity_registry_enabled_default
    assert not entity.should_poll and not entity.is_on
    runtime.p1_connected = True
    assert entity.is_on
    assert P1ConnectivitySensor(entry).is_on
    entry.runtime_data = DsmrState()
    assert not P1ConnectivitySensor(entry).is_on
