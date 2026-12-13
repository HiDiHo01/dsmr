"""Verify the entry-local P1 freshness watchdog without real time delays."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from dsmr import DsmrState
from dsmr.binary_sensor import P1ConnectivitySensor
from dsmr.connectivity import TelegramWatchdog, has_telegram_data
from dsmr.const import P1_CONNECTIVITY_TIMEOUT
from dsmr_parser.clients.protocol import DSMR_VERSIONS as PARSER_VERSIONS
from dsmr_parser.parsers import TelegramParser
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.const import EntityCategory


@pytest.mark.parametrize(
    ("profile", "line", "expected"),
    [
        ("5", "1-0:1.7.0(NaN*kW)", False),
        ("5", "1-0:1.7.0(Inf*kW)", False),
        ("5", "0-0:96.13.0()", False),
        ("5", "1-3:0.2.8(50)", True),
        ("5", "1-0:99.97.0()", False),
        ("5", "1-0:99.97.0(0)(0-0:96.7.19)", True),
        ("5", "0-1:24.2.1(261212000000W)()", False),
        ("5", "0-1:24.2.1(261212000000W)(00000.000*m3)", True),
        ("5B", "0-0:98.1.0(0)", False),
        (
            "5B",
            "0-0:98.1.0(1)(1-0:1.6.0)(1-0:1.6.0)"
            "(261201000000W)(261111000000W)(00.000*kW)",
            True,
        ),
    ],
)
def test_p1_decoded_registers(profile: str, line: str, expected: bool) -> None:
    """Check scalar, event, M-Bus and peak values through the released parser."""
    parser = TelegramParser(PARSER_VERSIONS[profile][0])
    body = f"/TST5LOCAL\r\n\r\n{line}\r\n!"
    telegram = parser.parse(f"{body}{parser.crc16(body):04X}\r\n", throw_ex=True)
    assert len(list(telegram)) == 1
    assert has_telegram_data(telegram) is expected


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
