"""Exercise the voltage phase count through the DSMR reader and Home Assistant."""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import MappingProxyType
from unittest.mock import Mock, patch

import pytest
from dsmr_parser.clients.protocol import DSMRProtocol, create_dsmr_protocol
from dsmr_parser.objects import Telegram
from dsmr_parser.parsers import TelegramParser
from homeassistant import bootstrap, loader
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntries,
    ConfigEntry,
    ConfigEntryState,
)
from homeassistant.const import CONF_PORT, STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_platform
from homeassistant.helpers import entity_registry as er

from custom_components.dsmr import DsmrState, sensor
from custom_components.dsmr.const import (
    CONF_DSMR_VERSION,
    CONF_SERIAL_ID,
    CONF_TIME_BETWEEN_UPDATE,
    DOMAIN,
)

KEY = "electricity_phase_count"
METER = "test-meter"


@asynccontextmanager
async def _meter(
    config_dir: Path, *, version: str = "5", interval: int = 0
) -> AsyncGenerator[
    tuple[HomeAssistant, ConfigEntry[DsmrState], asyncio.Queue[DSMRProtocol]], None
]:
    """Load the custom integration with a real parser and an in-memory serial port."""
    connections: asyncio.Queue[DSMRProtocol] = asyncio.Queue()

    async def open_reader(
        _port: str,
        profile: str,
        receive: Callable[[Telegram], None],
        *,
        loop: asyncio.AbstractEventLoop,
    ) -> tuple[asyncio.Transport, DSMRProtocol]:
        """Expose each connection and unblock the reader when its transport closes."""
        factory, _ = create_dsmr_protocol(profile, receive, loop)
        protocol = factory()
        transport = Mock(spec=asyncio.Transport)
        transport.close.side_effect = lambda: protocol.connection_lost(None)
        protocol.connection_made(transport)
        connections.put_nowait(protocol)
        return transport, protocol

    entry: ConfigEntry[DsmrState] = ConfigEntry(
        domain=DOMAIN,
        title="Synthetic meter",
        version=1,
        minor_version=1,
        source=SOURCE_USER,
        unique_id=None,
        discovery_keys=MappingProxyType({}),
        subentries_data=(),
        data={
            CONF_PORT: "synthetic",
            CONF_SERIAL_ID: METER,
            CONF_DSMR_VERSION: version,
        },
        options={CONF_TIME_BETWEEN_UPDATE: interval},
    )
    # Bootstrap binds both references to the running instance. Restore their
    # previous values before asyncio.run closes this test's event loop.
    with (
        patch("homeassistant.core._hass.hass", None),
        patch("homeassistant.helpers.frame._hass.hass", None),
        patch.object(sensor, "create_dsmr_reader", open_reader),
        patch.object(sensor, "DEFAULT_RECONNECT_INTERVAL", 0),
    ):
        hass = HomeAssistant(str(config_dir))
        loader.async_setup(hass)
        hass.config.skip_pip = True
        hass.config_entries = ConfigEntries(hass, {})
        try:
            assert await bootstrap.async_load_base_functionality(hass)
            await hass.config_entries.async_add(entry)
            assert entry.state is ConfigEntryState.LOADED
            yield hass, entry, connections
        finally:
            try:
                if entry.state is ConfigEntryState.LOADED:
                    assert await hass.config_entries.async_unload(entry.entry_id)
            finally:
                await hass.async_stop(force=True)


async def _connect(connections: asyncio.Queue[DSMRProtocol]) -> DSMRProtocol:
    """Wait for setup, reconnect or reload without a scheduling delay."""
    async with asyncio.timeout(5):
        return await connections.get()


async def _send(
    hass: HomeAssistant, reader: DSMRProtocol, *voltages: int | None
) -> None:
    """Send a checksummed zero-load telegram, omitting absent voltage registers."""
    lines = ["/TEST", "", "1-0:1.7.0(00.000*kW)"]
    lines.extend(f"1-0:{obis}.7.0(000*A)" for obis in (31, 51, 71))
    lines.extend(
        f"1-0:{obis}.7.0({value:03d}.0*V)"
        for obis, value in zip((32, 52, 72), voltages, strict=False)
        if value is not None
    )
    body = "\r\n".join([*lines, "!"])
    reader.data_received(f"{body}{TelegramParser.crc16(body):04X}\r\n".encode())
    await hass.async_block_till_done()


def _entity_id(hass: HomeAssistant, key: str) -> str | None:
    """Look up a sensor by its stable meter ID regardless of display language."""
    return er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{METER}_{key}")


def _assert_identity(hass: HomeAssistant, entry_id: str) -> er.RegistryEntry:
    """Check the single registered voltage count and its electricity meter."""
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry_id)
    assert device.identifiers == {(DOMAIN, METER)}
    (registered,) = (
        item
        for item in er.async_entries_for_config_entry(er.async_get(hass), entry_id)
        if item.translation_key == KEY
    )
    assert registered.device_id == device.id
    assert registered.unique_id == f"{METER}_{KEY}"
    assert registered.disabled_by is None
    assert registered.entity_category == EntityCategory.DIAGNOSTIC
    (entity,) = (
        platform.entities[registered.entity_id]
        for platform in entity_platform.async_get_platforms(hass, DOMAIN)
        if registered.entity_id in platform.entities
    )
    assert isinstance(entity, sensor.DSMRPhaseCountSensor)
    assert entity.entity_description.key == KEY
    if entity.available:
        assert type(entity.native_value) is int
    assert entity.entity_registry_enabled_default
    assert entity.suggested_display_precision == 0
    assert entity.icon == "mdi:transmission-tower"
    assert entity.native_unit_of_measurement is None
    assert entity.device_class is None
    assert entity.state_class is None
    assert not entity.should_poll
    return registered


def _assert_voltage_sensors_disabled(hass: HomeAssistant) -> None:
    """Confirm all three raw voltage sensors exist but publish no states."""
    for phase in (1, 2, 3):
        voltage_id = _entity_id(hass, f"instantaneous_voltage_l{phase}")
        assert voltage_id is not None
        voltage = er.async_get(hass).async_get(voltage_id)
        assert voltage is not None
        assert voltage.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(voltage_id) is None


def test_phase_count_lifecycle(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep one count and device through late discovery, outages and reload."""

    async def scenario() -> None:
        """Verify the states Home Assistant actually publishes for the meter."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send(hass, reader)
            assert _entity_id(hass, KEY) is None
            (meter,) = dr.async_entries_for_config_entry(
                dr.async_get(hass), entry.entry_id
            )

            await _send(hass, reader, None, 231)
            original = _assert_identity(hass, entry.entry_id)
            assert original.device_id == meter.id
            assert hass.states.is_state(original.entity_id, STATE_UNAVAILABLE)
            for voltages, count in [
                ((230, 231, 229), "3"),
                ((230, 0, 229), "2"),
                ((230, 231, 229), "3"),
            ]:
                await _send(hass, reader, *voltages)
                assert hass.states.is_state(original.entity_id, count)

            reader.connection_lost(None)
            reconnected = await _connect(connections)
            assert hass.states.is_state(original.entity_id, STATE_UNAVAILABLE)
            await _send(hass, reconnected, 230, 0, 0)
            assert hass.states.is_state(original.entity_id, "1")

            task = entry.runtime_data.task
            assert await hass.config_entries.async_reload(entry.entry_id)
            assert task is not None and task.done()
            reloaded = await _connect(connections)
            await _send(hass, reloaded, 230, 231, 229)
            current = _assert_identity(hass, entry.entry_id)
            assert current.id == original.id
            assert current.entity_id == original.entity_id
            assert current.device_id == original.device_id
            assert hass.states.is_state(current.entity_id, "3")
            _assert_voltage_sensors_disabled(hass)
            await _send(hass, reloaded, 0, 231, 229)
            assert hass.states.is_state(current.entity_id, "2")

    asyncio.run(scenario())
    # Home Assistant rejects duplicate additions before they reach the registry.
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


def test_throttled_voltage_discovery(tmp_path: Path) -> None:
    """Retain the voltage capability but discard values from a throttled report."""

    async def scenario() -> None:
        """Use reconnect to accept the next telegram inside the update interval."""
        async with _meter(tmp_path, interval=3600) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send(hass, reader)
            await _send(hass, reader, 230, 231, 229)
            assert _entity_id(hass, KEY) is None
            reader.connection_lost(None)
            await _send(hass, await _connect(connections))
            registered = _assert_identity(hass, entry.entry_id)
            assert hass.states.is_state(registered.entity_id, STATE_UNAVAILABLE)

    asyncio.run(scenario())


def test_dsmr4_without_voltage_registers(tmp_path: Path) -> None:
    """Discover the current count independently on a voltage-free profile."""

    async def scenario() -> None:
        """Prove that a parsed telegram reached Home Assistant without voltages."""
        async with _meter(tmp_path, version="4") as (hass, _, connections):
            await _send(hass, await _connect(connections))
            current_id = _entity_id(hass, "current_carrying_phase_count")
            assert current_id is not None and hass.states.is_state(current_id, "0")
            assert _entity_id(hass, KEY) is None

    asyncio.run(scenario())


def test_phase_count_translations() -> None:
    """Require the voltage count name in source strings and every catalog."""
    source = Path(sensor.__file__).parent
    names: dict[str, str] = {}
    for path in (source / "strings.json", *(source / "translations").glob("*.json")):
        catalog = json.loads(path.read_text(encoding="utf-8"))
        names[path.stem] = catalog["entity"]["sensor"][KEY]["name"]
        assert names[path.stem].strip(), path
    assert names["strings"] == names["en"] == names["en-GB"] == "Number of phases"
    assert names["nl"] == "Aantal fasen"
