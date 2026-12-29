"""Exercise the voltage phase count through the DSMR reader and Home Assistant."""

import asyncio
import json
import logging
import sys
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from unittest.mock import Mock, patch

import pytest
from dsmr_parser.clients.protocol import DSMRProtocol, create_dsmr_protocol
from dsmr_parser.clients.rfxtrx_protocol import create_rfxtrx_dsmr_protocol
from dsmr_parser.dsmr_versions import DSMR_VERSIONS as PARSER_VERSIONS
from dsmr_parser.objects import CosemObject, Telegram
from dsmr_parser.parsers import TelegramParser
from homeassistant import bootstrap, loader
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorStateClass,
    async_rounded_state,
)
from homeassistant.config_entries import (
    HANDLERS,
    SOURCE_USER,
    ConfigEntries,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import (
    ATTR_RESTORED,
    CONF_HOST,
    CONF_PORT,
    CONF_PROTOCOL,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
    UnitOfElectricCurrent,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.data_entry_flow import InvalidData
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_platform
from homeassistant.helpers import entity_registry as er

import custom_components
from custom_components import dsmr
from custom_components.dsmr import DsmrState, config_flow, sensor
from custom_components.dsmr.connectivity import TelegramWatchdog
from custom_components.dsmr.const import (
    CONF_DSMR_VERSION,
    CONF_SERIAL_ID,
    CONF_TIME_BETWEEN_UPDATE,
    DEFAULT_RECONNECT_INTERVAL,
    DOMAIN,
    DSMR_VERSIONS,
    P1_CONNECTIVITY_TIMEOUT,
    RFXTRX_DSMR_PROTOCOL,
)
from custom_components.dsmr.liander_suggestion import CapacitySuggestion
from custom_components.dsmr.physical_connection_sensor import PhysicalConnectionSensor

KEY = "electricity_phase_count"
REPORTED_KEY = "reported_phase_count"
METER = "test-meter"


def _new_meter_entry(
    version: str,
    interval: int,
    physical_options: dict[str, object] | None,
    reader_path: str = "serial",
    serial_id: str | None = METER,
) -> ConfigEntry[DsmrState]:
    """Create the initial meter entry only for a new installation."""
    data: dict[str, object] = {
        CONF_PORT: "synthetic",
        CONF_SERIAL_ID: serial_id,
        CONF_DSMR_VERSION: version,
    }
    if reader_path.endswith("tcp"):
        data.update({CONF_HOST: "127.0.0.1", CONF_PORT: 1234})
    if reader_path.startswith("rfxtrx"):
        data[CONF_PROTOCOL] = RFXTRX_DSMR_PROTOCOL
    return ConfigEntry(
        domain=DOMAIN,
        title="Synthetic meter",
        version=1,
        minor_version=1,
        source=SOURCE_USER,
        unique_id=None,
        discovery_keys=MappingProxyType({}),
        subentries_data=(),
        data=data,
        options={CONF_TIME_BETWEEN_UPDATE: interval, **(physical_options or {})},
    )


@asynccontextmanager
async def _meter(
    config_dir: Path,
    *,
    version: str = "5",
    interval: int = 0,
    physical_options: dict[str, object] | None = None,
    restore: bool = False,
    start_before_setup: bool = False,
    reader_path: str = "serial",
    serial_id: str | None = METER,
) -> AsyncGenerator[
    tuple[HomeAssistant, ConfigEntry[DsmrState], asyncio.Queue[DSMRProtocol]], None
]:
    """Load a new or persisted DSMR entry with a real parser and in-memory port."""
    connections: asyncio.Queue[DSMRProtocol] = asyncio.Queue()

    async def open_reader(
        *args: object,
        loop: asyncio.AbstractEventLoop,
        keep_alive_interval: int | None = None,
    ) -> tuple[asyncio.Transport, DSMRProtocol]:
        """Expose each connection with the matching released protocol factory."""
        # Omit parser keep-alive here to control the integration watchdog alone.
        profile, receive = args[-2:]
        assert isinstance(profile, str) and callable(receive)
        create_protocol = (
            create_rfxtrx_dsmr_protocol
            if reader_path.startswith("rfxtrx")
            else create_dsmr_protocol
        )
        factory, _ = create_protocol(profile, receive, loop)
        protocol = factory()
        transport = Mock(spec=asyncio.Transport)
        transport.close.side_effect = lambda: protocol.connection_lost(None)
        protocol.connection_made(transport)
        connections.put_nowait(protocol)
        return transport, protocol

    # Bootstrap binds both references to the running instance. Restore their
    # previous values before asyncio.run closes this test's event loop.
    with (
        patch("homeassistant.core._hass.hass", None),
        patch("homeassistant.helpers.frame._hass.hass", None),
        patch.object(sensor, "create_dsmr_reader", open_reader),
        patch.object(sensor, "create_tcp_dsmr_reader", open_reader),
        patch.object(sensor, "create_rfxtrx_dsmr_reader", open_reader),
        patch.object(sensor, "create_rfxtrx_tcp_dsmr_reader", open_reader),
        patch.object(sensor, "DEFAULT_RECONNECT_INTERVAL", 0),
    ):
        hass = HomeAssistant(str(config_dir))
        loader.async_setup(hass)
        hass.config.skip_pip = True
        hass.config_entries = ConfigEntries(hass, {})
        entry: ConfigEntry[DsmrState] | None = None
        try:
            assert await bootstrap.async_load_base_functionality(hass)
            if start_before_setup:
                await hass.async_start()
                assert hass.state is CoreState.running
            if restore:
                (entry,) = hass.config_entries.async_entries(DOMAIN)
                assert await hass.config_entries.async_setup(entry.entry_id)
            else:
                entry = _new_meter_entry(
                    version, interval, physical_options, reader_path, serial_id
                )
                await hass.config_entries.async_add(entry)
            assert entry.state is ConfigEntryState.LOADED
            yield hass, entry, connections
        finally:
            try:
                # Running instances exercise DSMR's normal HA stop listeners.
                if (
                    not hass.is_running
                    and entry is not None
                    and entry.state is ConfigEntryState.LOADED
                ):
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
    await _send_lines(hass, reader, *lines[2:])


async def _send_lines(
    hass: HomeAssistant,
    reader: DSMRProtocol,
    *lines: str,
    checksum_support: bool = True,
    header: str = "/TEST",
) -> None:
    """Send measurement registers with the selected profile's framing."""
    body = "\r\n".join([header, "", *lines, "!"])
    checksum = f"{TelegramParser.crc16(body):04X}" if checksum_support else ""
    reader.data_received(f"{body}{checksum}\r\n".encode())
    await hass.async_block_till_done()


def _entity_id(hass: HomeAssistant, key: str) -> str | None:
    """Look up a sensor by its stable meter ID regardless of display language."""
    return er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{METER}_{key}")


def _assert_identity(
    hass: HomeAssistant, entry_id: str, key: str = KEY
) -> er.RegistryEntry:
    """Check the single registered voltage count and its electricity meter."""
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry_id)
    assert device.identifiers == {(DOMAIN, METER)}
    (registered,) = (
        item
        for item in er.async_entries_for_config_entry(er.async_get(hass), entry_id)
        if item.translation_key == key
    )
    assert registered.device_id == device.id
    assert registered.unique_id == f"{METER}_{key}"
    assert registered.disabled_by is None
    assert registered.entity_category == EntityCategory.DIAGNOSTIC
    (entity,) = (
        platform.entities[registered.entity_id]
        for platform in entity_platform.async_get_platforms(hass, DOMAIN)
        if registered.entity_id in platform.entities
    )
    assert isinstance(entity, sensor.DSMRPhaseCountSensor)
    assert entity.entity_description.key == key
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


@pytest.mark.parametrize("version", sorted(DSMR_VERSIONS))
@pytest.mark.parametrize("reader_path", ["serial", "tcp"])
def test_dsmr_smoke(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    version: str,
    reader_path: str,
) -> None:
    """Start Core, load DSMR, read power, reload, read again and stop cleanly."""

    async def scenario() -> None:
        """Exercise real registries and parser callbacks on an in-memory port."""
        checksum = PARSER_VERSIONS[version][0]["checksum_support"]
        async with (
            asyncio.timeout(30),
            _meter(
                tmp_path,
                version=version,
                reader_path=reader_path,
                start_before_setup=True,
            ) as (hass, entry, connections),
        ):
            reader = await _connect(connections)
            task = entry.runtime_data.task
            assert task is not None and not task.done()
            await _send_lines(
                hass, reader, "1-0:1.7.0(00.100*kW)", checksum_support=checksum
            )
            power = _entity_id(hass, "current_electricity_usage")
            assert power is not None and entry.runtime_data.p1_connected
            assert float(hass.states.get(power).state) == pytest.approx(0.1)
            registry = er.async_get(hass)
            original = registry.async_get(power)
            assert original is not None and original.device_id is not None

            assert await hass.config_entries.async_reload(entry.entry_id)
            assert entry.state is ConfigEntryState.LOADED
            assert task.done() and (task.cancelled() or task.exception() is None)
            reader.transport.close.assert_called_once_with()
            reloaded = await _connect(connections)
            new_task = entry.runtime_data.task
            assert new_task is not None and not new_task.done()
            assert not entry.runtime_data.p1_connected
            await _send_lines(
                hass, reloaded, "1-0:1.7.0(00.250*kW)", checksum_support=checksum
            )
            assert entry.runtime_data.p1_connected
            assert float(hass.states.get(power).state) == pytest.approx(0.25)
            current = registry.async_get(power)
            assert current is not None and current.id == original.id
            assert current.device_id == original.device_id

        # The running Core instance dispatches its real stop event on context exit.
        assert hass.state is CoreState.stopped
        assert new_task.done()
        assert new_task.cancelled() or new_task.exception() is None
        reloaded.transport.close.assert_called_once_with()

    asyncio.run(scenario())
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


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
        reported_name = catalog["entity"]["sensor"][REPORTED_KEY]["name"]
        assert reported_name.strip(), path
        assert reported_name != names[path.stem], path
        if path.stem in {"strings", "en", "en-GB"}:
            assert reported_name == "Number of phases present"
        elif path.stem == "nl":
            assert reported_name == "Aantal fasen aanwezig"
    assert names["strings"] == names["en"] == names["en-GB"] == "Number of phases in use"
    assert names["nl"] == "Aantal fasen in gebruik"


@pytest.mark.parametrize(
    ("version", "lines", "expected"),
    [
        ("2.2", ("1-0:31.7.0(000*A)",), None),
        ("4", ("1-0:31.7.0(000*A)",), 1),
        ("5", ("1-0:32.7.0(000.0*V)", "1-0:71.7.0(000*A)"), 2),
        ("5B", ("1-0:51.7.0(000*A)",), 1),
        ("5L", ("1-0:32.7.0(000.0*V)",), 1),
        ("5S", ("1-0:31.7.0(000*A)",), 1),
        ("Q3D", ("1-0:21.7.0(00.000*kW)",), 1),
        ("5EONHU", ("1-0:31.7.0(000*A)",), 1),
    ],
)
def test_reported_phase_parser_profiles(
    version: str, lines: tuple[str, ...], expected: int | None
) -> None:
    """Count only named objects from the actual supported parser maps."""
    specification = dict(PARSER_VERSIONS[version][0])
    # Test the decoded register payload, not the encryption transport.
    if specification.get("general_global_cipher"):
        specification["general_global_cipher"] = False
    body = "\r\n".join(["/TEST", "", *lines, "!"])
    checksum = f"{TelegramParser.crc16(body):04X}" if specification["checksum_support"] else ""
    telegram = TelegramParser(specification).parse(f"{body}{checksum}\r\n")
    assert sensor._reported_phase_count(telegram) == expected


def test_reported_phase_validation() -> None:
    """Reject malformed-only evidence and ignore attributes not added by parsing."""
    telegram = Telegram()
    telegram.add("l1", CosemObject((1, 0), [{"value": 0, "unit": "A"}]),
                 "INSTANTANEOUS_CURRENT_L1")
    telegram.INSTANTANEOUS_CURRENT_L2 = CosemObject(
        (1, 0), [{"value": 0, "unit": "A"}]
    )
    assert sensor._reported_phase_count(telegram) == 1
    telegram.add("l3", CosemObject((1, 0), [{"value": -1, "unit": "A"}]),
                 "INSTANTANEOUS_CURRENT_L3")
    assert sensor._reported_phase_count(telegram) is None
    telegram.add("l3_v", CosemObject((1, 0), [{"value": 0, "unit": "V"}]),
                 "INSTANTANEOUS_VOLTAGE_L3")
    assert sensor._reported_phase_count(telegram) == 2
    assert sensor._reported_phase_count(None) is None
    assert sensor._reported_phase_count(Telegram()) is None


def test_reported_phase_lifecycle(tmp_path: Path) -> None:
    """Keep distinct phase counts, user names and registry identities on reload."""

    async def scenario() -> None:
        """Exercise actual parser delivery, omission, zero and reconnection."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send_lines(hass, reader, "1-0:1.7.0(00.000*kW)")
            assert _entity_id(hass, REPORTED_KEY) is None
            await _send_lines(
                hass, reader, "1-0:71.7.0(000*A)", "1-0:72.7.0(000.0*V)"
            )
            reported = _assert_identity(hass, entry.entry_id, REPORTED_KEY)
            assert hass.states.is_state(reported.entity_id, "1")
            await _send(hass, reader, 230, 231, 0)
            energized = _assert_identity(hass, entry.entry_id)
            assert hass.states.is_state(reported.entity_id, "3")
            assert hass.states.is_state(energized.entity_id, "2")
            await _send(hass, reader, 0, 0, 0)
            assert hass.states.is_state(reported.entity_id, "3")
            assert hass.states.is_state(energized.entity_id, STATE_UNAVAILABLE)
            assert hass.states.is_state(
                _entity_id(hass, "current_carrying_phase_count"), "0"
            )
            await _send_lines(hass, reader, "1-0:1.7.0(00.000*kW)")
            assert hass.states.is_state(reported.entity_id, STATE_UNAVAILABLE)
            registry = er.async_get(hass)
            registry.async_update_entity(energized.entity_id, name="Custom count")
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(reported.entity_id, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, "1-0:31.7.0(000*A)")
            assert hass.states.is_state(reported.entity_id, "1")
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await _send(hass, reader, 230, 231, 229)
            current = _assert_identity(hass, entry.entry_id, REPORTED_KEY)
            assert current.id == reported.id
            assert current.entity_id == reported.entity_id
            assert current.device_id == reported.device_id
            current_energized = _assert_identity(hass, entry.entry_id)
            assert current_energized.id == energized.id
            assert current_energized.entity_id == energized.entity_id
            assert current_energized.name == "Custom count"
            assert hass.states.is_state(current.entity_id, "3")

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("version", "keys", "thresholds"),
    [
        ("5B", ("belgium_max_current_per_phase",), ("1-0:31.4.0(025*A)",)),
        (
            "5EONHU",
            ("fuse_threshold_l1", "fuse_threshold_l2", "fuse_threshold_l3"),
            ("1-0:31.4.0(025*A)", "1-0:51.4.0(035*A)", "1-0:71.4.0(040*A)"),
        ),
    ],
)
@pytest.mark.parametrize(
    "source", [None, "user_configured", "mijn_liander_confirmed"]
)
def test_regional_limit_lifecycle(
    tmp_path: Path,
    version: str,
    keys: tuple[str, ...],
    thresholds: tuple[str, ...],
    source: str | None,
) -> None:
    """Exercise late discovery, registry preferences and live threshold invalidation."""

    async def scenario() -> None:
        """Use actual parsed telegrams and the existing electricity meter device."""
        voltages = ("1-0:32.7.0(230.0*V)", "1-0:52.7.0(231.0*V)", "1-0:72.7.0(000.0*V)")
        expected = (25, 35, 40)[:len(keys)]
        physical_options = (
            {
                "physical_connection": {
                    "ratings": {"L1": 16.0, "L2": 20.0, "L3": 32.0},
                    "source": source,
                }
            }
            if source is not None
            else None
        )
        async with _meter(
            tmp_path, version=version, physical_options=physical_options
        ) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send_lines(hass, reader, *voltages)
            energized = _assert_identity(hass, entry.entry_id)
            assert hass.states.is_state(energized.entity_id, "2")
            assert all(_entity_id(hass, key) is None for key in keys)
            static_id = _entity_id(hass, "main_fuse_rating_l1")
            if source is None:
                assert static_id is None
            else:
                assert static_id is not None
                static_state = hass.states.get(static_id)
                assert static_state is not None and float(static_state.state) == 16
                assert static_state.attributes["source"] == source
            await _send_lines(hass, reader, *voltages, *thresholds)
            registry = er.async_get(hass)
            original = []
            for key in keys:
                entity_id = _entity_id(hass, key)
                assert entity_id is not None
                registered = registry.async_get(entity_id)
                assert registered is not None
                assert registered.unique_id == f"{METER}_{key}"
                assert registered.device_id == energized.device_id
                assert registered.entity_category == EntityCategory.DIAGNOSTIC
                assert registered.disabled_by is er.RegistryEntryDisabler.INTEGRATION
                original.append(registered)
                registry.async_update_entity(entity_id, disabled_by=None, name=f"Custom {key}")

            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await _send_lines(hass, reader, *voltages, *thresholds)
            for registered, key, value in zip(original, keys, expected, strict=True):
                current = registry.async_get(registered.entity_id)
                assert current is not None
                assert current.id == registered.id
                assert current.device_id == registered.device_id
                assert current.name == f"Custom {key}"
                assert current.disabled_by is None
                (entity,) = (
                    platform.entities[current.entity_id]
                    for platform in entity_platform.async_get_platforms(hass, DOMAIN)
                    if current.entity_id in platform.entities
                )
                assert isinstance(entity, sensor.DSMRLimitSensor)
                assert entity.native_value == value
                assert entity.device_class is SensorDeviceClass.CURRENT
                assert entity.native_unit_of_measurement == UnitOfElectricCurrent.AMPERE
                # Preserve the existing description's historical state class.
                assert entity.state_class is SensorStateClass.MEASUREMENT
                assert entity.suggested_display_precision == 0
                assert not entity.should_poll
                state = hass.states.get(current.entity_id)
                assert state is not None
                assert float(state.state) == value
                assert state.attributes["limit_source"] == "meter_supervision"
            _assert_voltage_sensors_disabled(hass)
            assert hass.states.is_state(energized.entity_id, "2")

            # Omission must invalidate live thresholds, not saved ratings.
            await _send_lines(hass, reader, *voltages)
            assert all(hass.states.is_state(item.entity_id, STATE_UNAVAILABLE) for item in original)
            if static_id is not None:
                static_state = hass.states.get(static_id)
                assert static_state is not None and float(static_state.state) == 16
                assert static_state.attributes["source"] == source
            assert hass.states.is_state(energized.entity_id, "2")
            if version == "5B":
                await _send_lines(hass, reader, *voltages, "1-0:31.4.0(999*A)")
                assert hass.states.is_state(original[0].entity_id, STATE_UNAVAILABLE)
            else:
                await _send_lines(hass, reader, *voltages, thresholds[0], thresholds[2])
                assert hass.states.is_state(original[1].entity_id, STATE_UNAVAILABLE)
                assert float(hass.states.get(original[2].entity_id).state) == 40
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert all(hass.states.is_state(item.entity_id, STATE_UNAVAILABLE) for item in original)
            if static_id is not None:
                static_state = hass.states.get(static_id)
                assert static_state is not None and float(static_state.state) == 16
                assert static_state.attributes["source"] == source
            await _send_lines(hass, reader, *voltages, *thresholds)
            for item, value in zip(original, expected, strict=True):
                assert float(hass.states.get(item.entity_id).state) == value
                assert registry.async_get(item.entity_id).id == item.id
            assert hass.states.is_state(energized.entity_id, "2")
            assert _entity_id(hass, "max_current_per_phase") is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("version", "key"),
    [
        ("5B", "belgium_max_current_per_phase"),
        ("5EONHU", "fuse_threshold_l1"),
    ],
)
def test_single_phase_supervision_lifecycle(
    tmp_path: Path, version: str, key: str
) -> None:
    """Discover only the transmitted threshold on a single-phase telegram."""

    async def scenario() -> None:
        """Exercise partial regional register sets through the real reader."""
        # E.ON P1 user guide, p. 5: threshold registers 2/3 are three-phase only.
        # eMUCS P1 1.7.1, pp. 10–11: one shared register, not a phase count.
        measurements = ("1-0:32.7.0(230.0*V)", "1-0:31.7.0(001*A)")
        absent_keys = (
            "fuse_threshold_l2",
            "fuse_threshold_l3",
            "supervision_current_total",
            "max_current_per_phase",
        )
        async with _meter(tmp_path, version=version) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send_lines(hass, reader, *measurements, "1-0:31.4.0(025*A)")
            registry = er.async_get(hass)
            entity_id = _entity_id(hass, key)
            assert entity_id is not None
            original = registry.async_get(entity_id)
            assert original is not None
            assert original.disabled_by is er.RegistryEntryDisabler.INTEGRATION
            assert all(_entity_id(hass, absent) is None for absent in absent_keys)
            registry.async_update_entity(entity_id, disabled_by=None)

            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            for threshold in (25, 35):
                await _send_lines(
                    hass, reader, *measurements, f"1-0:31.4.0({threshold:03d}*A)"
                )
                current = registry.async_get(entity_id)
                assert current is not None
                assert current.id == original.id
                assert current.device_id == original.device_id
                state = hass.states.get(entity_id)
                assert state is not None
                assert float(state.state) == threshold
                assert state.attributes["limit_source"] == "meter_supervision"
                assert all(_entity_id(hass, absent) is None for absent in absent_keys)

            assert entry.runtime_data.observed_phases == {1}
            await _send_lines(hass, reader, *measurements)
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, *measurements, "1-0:31.4.0(025*A)")
            state = hass.states.get(entity_id)
            assert state is not None
            assert float(state.state) == 25
            assert all(_entity_id(hass, absent) is None for absent in absent_keys)

    asyncio.run(scenario())


def test_belgian_emucs_21_threshold_lifecycle(tmp_path: Path) -> None:
    """Keep live sensor identity while applying the reported eMUCS version."""

    async def scenario() -> None:
        """Exercise valid, deactivated and unknown version reports and recovery."""
        async with _meter(tmp_path, version="5B") as (hass, entry, connections):
            reader = await _connect(connections)
            measurements = ("1-0:32.7.0(230.0*V)", "1-0:31.7.0(001*A)")
            await _send_lines(
                hass, reader, *measurements, "0-0:96.1.4(50221)",
                "1-0:31.4.0(025.25*A)",
            )
            registry = er.async_get(hass)
            entity_id = _entity_id(hass, "belgium_max_current_per_phase")
            assert entity_id is not None
            original = registry.async_get(entity_id)
            assert original is not None
            registry.async_update_entity(entity_id, disabled_by=None)

            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            for reported_version, raw, expected in (
                ("50221", "999.98", 999.98),
                ("50221", "999.99", None),
                ("50217", "999", None),
                (None, "999.00", None),
                ("50221", "025.25", 25.25),
            ):
                version_lines = (
                    (f"0-0:96.1.4({reported_version})",)
                    if reported_version is not None else ()
                )
                await _send_lines(
                    hass, reader, *measurements, *version_lines,
                    f"1-0:31.4.0({raw}*A)",
                )
                if expected is None:
                    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
                else:
                    state = hass.states.get(entity_id)
                    assert state is not None
                    assert float(state.state) == expected
                    assert state.attributes["limit_source"] == "meter_supervision"
                current = registry.async_get(entity_id)
                assert current is not None
                assert current.id == original.id
                assert current.device_id == original.device_id
            assert entry.runtime_data.observed_phases == {1}
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
            await _send_lines(
                hass, reader, *measurements, "0-0:96.1.4(50221)",
                "1-0:31.4.0(025.25*A)",
            )
            assert float(hass.states.get(entity_id).state) == 25.25

    asyncio.run(scenario())


@pytest.mark.parametrize("identifier_lines", [(), ("0-1:96.1.0()",)])
def test_gas_discovery_without_identification(
    tmp_path: Path, identifier_lines: tuple[str, ...]
) -> None:
    """Discover gas measurements even for a legacy entry without a gas serial."""

    async def scenario() -> None:
        """Use the real parser, registry and config-entry lifecycle."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            lines = (
                "1-0:1.7.0(00.100*kW)",
                "0-1:24.1.0(003)",
                *identifier_lines,
                "0-1:24.2.1(261212000000W)(00001.234*m3)",
            )
            await _send_lines(hass, reader, *lines)
            registry = er.async_get(hass)
            gas_id = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{entry.entry_id}_1"
            )
            assert gas_id is not None
            original = registry.async_get(gas_id)
            assert original is not None
            state = hass.states.get(gas_id)
            assert state is not None and float(state.state) == pytest.approx(1.234)
            devices = dr.async_get(hass)
            gas_device = devices.async_get(original.device_id)
            assert gas_device is not None
            assert gas_device.identifiers == {(DOMAIN, entry.entry_id)}
            assert gas_device.manufacturer is None
            assert gas_device.model is None
            assert gas_device.serial_number is None
            electricity_id = _entity_id(hass, "current_electricity_usage")
            assert electricity_id is not None
            electricity = registry.async_get(electricity_id)
            assert electricity is not None
            assert electricity.device_id != original.device_id

            assert await hass.config_entries.async_reload(entry.entry_id)
            await _send_lines(hass, await _connect(connections), *lines)
            reloaded = registry.async_get(gas_id)
            assert reloaded is not None
            assert reloaded.id == original.id
            assert reloaded.device_id == original.device_id
            state = hass.states.get(gas_id)
            assert state is not None and float(state.state) == pytest.approx(1.234)

    asyncio.run(scenario())


def test_isk_header_before_protocol_version(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Refresh the protocol model after a manufacturer-only header."""

    async def scenario() -> None:
        """Observe the same registered device before and after the late register."""
        async with _meter(tmp_path) as (hass, _entry, connections):
            reader = await _connect(connections)
            power = "1-0:1.7.0(00.100*kW)"
            await _send_lines(hass, reader, power, header="/ISK5synthetic")
            entity_id = _entity_id(hass, "current_electricity_usage")
            assert entity_id is not None
            entities = er.async_get(hass)
            original = entities.async_get(entity_id)
            assert original is not None and original.device_id is not None
            devices = dr.async_get(hass)
            first = devices.async_get(original.device_id)
            assert first is not None and first.manufacturer == "Iskraemeco"
            assert first.model == "DSMR 5 (configured)"
            assert first.serial_number is None

            registers = ("1-3:0.2.8(50)", power)
            await _send_lines(hass, reader, *registers, header="/ISK5synthetic")
            updated = devices.async_get(original.device_id)
            assert updated is not None and updated.manufacturer == "Iskraemeco"
            assert updated.model == "DSMR 5 (configured; telegram reports 5.0)"
            assert updated.serial_number is None
            await _send_lines(hass, reader, *registers, header="/ISK5synthetic")
            assert devices.async_get(original.device_id) is updated
            assert entities.async_get(entity_id).device_id == original.device_id
            assert "DeviceInfo.get(" not in caplog.text

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("header", "manufacturer"), [("/TEST", None), ("/ISK5synthetic", "Iskraemeco")]
)
def test_late_electricity_identification_lifecycle(
    tmp_path: Path,
    header: str,
    manufacturer: str | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retain actual meter metadata, entity identity and measurements on reload."""

    async def scenario() -> None:
        """Exercise missing, unknown-type, known and subsequently omitted IDs."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            registers = ("1-3:0.2.8(50)", "1-0:1.7.0(00.100*kW)")
            await _send_lines(hass, reader, *registers, header=header)
            registry = er.async_get(hass)
            devices = dr.async_get(hass)
            entity_id = _entity_id(hass, "current_electricity_usage")
            assert entity_id is not None
            original = registry.async_get(entity_id)
            assert original is not None
            meter = devices.async_get(original.device_id)
            assert meter is not None
            assert meter.serial_number is None
            assert meter.manufacturer == manufacturer

            unknown = "E9999" + "0" * 12
            await _send_lines(
                hass, reader, *registers, f"0-0:96.1.1({unknown.encode('ascii').hex()})",
                header=header,
            )
            meter = devices.async_get(original.device_id)
            assert meter is not None
            assert meter.serial_number == unknown
            assert meter.manufacturer == manufacturer
            assert meter.model == "DSMR 5 (configured; telegram reports 5.0)"

            known = "E0054" + "0" * 12
            identified = (*registers, f"0-0:96.1.1({known.encode('ascii').hex()})")
            await _send_lines(hass, reader, *identified, header=header)
            meter = devices.async_get(original.device_id)
            assert meter is not None
            assert meter.serial_number == known
            assert meter.manufacturer == "Iskraemeco"
            assert meter.model == "AM550-TD2.04"

            await _send_lines(hass, reader, *identified, header=header)
            assert devices.async_get(original.device_id) is meter
            await _send_lines(hass, reader, *registers)
            assert await hass.config_entries.async_reload(entry.entry_id)
            await _send_lines(hass, await _connect(connections), *registers)
            reloaded = registry.async_get(entity_id)
            assert reloaded is not None
            assert reloaded.id == original.id
            assert reloaded.device_id == original.device_id
            meter = devices.async_get(original.device_id)
            assert meter is not None
            assert meter.serial_number == known
            assert meter.model == "AM550-TD2.04"
            assert meter.manufacturer == "Iskraemeco"
            state = hass.states.get(entity_id)
            assert state is not None and float(state.state) == pytest.approx(0.1)

    asyncio.run(scenario())
    assert "DeviceInfo.get(" not in caplog.text

def test_gas_fallback_migration_lifecycle(tmp_path: Path) -> None:
    """Migrate a late gas identifier without losing the entity or changing its history."""

    async def scenario() -> None:
        """Verify the actual registry and state through repeated reloads."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            gas_lines = (
                "1-0:1.7.0(00.100*kW)",
                "0-1:24.1.0(003)",
                "0-1:24.2.1(261212000000W)(00001.234*m3)",
            )
            await _send_lines(hass, reader, *gas_lines)
            registry = er.async_get(hass)
            fallback = f"{entry.entry_id}_1"
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, fallback)
            assert entity_id is not None
            original = registry.async_get(entity_id)
            assert original is not None
            registry.async_update_entity(entity_id, name="Custom gas meter", icon="mdi:gas-cylinder")
            serial_id = "47" + "30" * 16
            identifier = f"0-1:96.1.0({serial_id})"

            # A reload is the discovery boundary; do not mutate a live platform UID.
            for extra in ((identifier,), (identifier,), ()):
                assert await hass.config_entries.async_reload(entry.entry_id)
                reader = await _connect(connections)
                await _send_lines(hass, reader, *gas_lines, *extra)
                current = registry.async_get(entity_id)
                assert current is not None
                assert current.id == original.id
                assert current.device_id == original.device_id
                assert current.unique_id == serial_id
                assert current.previous_unique_id == fallback
                assert current.name == "Custom gas meter"
                assert current.icon == "mdi:gas-cylinder"
                assert registry.async_get_entity_id("sensor", DOMAIN, fallback) is None
                assert registry.async_get_entity_id("sensor", DOMAIN, serial_id) == entity_id
                state = hass.states.get(entity_id)
                assert state is not None and float(state.state) == pytest.approx(1.234)

            # A different reported identifier must never overwrite cumulative history.
            conflict = "0-1:96.1.0(47474747)"
            await _send_lines(hass, reader, *gas_lines, conflict)
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await _send_lines(hass, reader, *gas_lines, conflict)
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, *gas_lines, identifier)
            state = hass.states.get(entity_id)
            assert state is not None and float(state.state) == pytest.approx(1.234)

    asyncio.run(scenario())


def test_existing_serial_and_fallback_gas_lifecycle(tmp_path: Path) -> None:
    """Reuse the working serial entity if an older registry contains both identities."""

    async def scenario() -> None:
        """Create both registry records through the actual reader and reload."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            gas_lines = (
                "1-0:1.7.0(00.100*kW)",
                "0-1:24.1.0(003)",
                "0-1:24.2.1(261212000000W)(00001.234*m3)",
            )
            serial_id = "47" + "30" * 16
            identifier = f"0-1:96.1.0({serial_id})"
            await _send_lines(hass, reader, *gas_lines, identifier)
            registry = er.async_get(hass)
            serial_entity_id = registry.async_get_entity_id("sensor", DOMAIN, serial_id)
            assert serial_entity_id is not None
            original = registry.async_get(serial_entity_id)
            assert original is not None
            registry.async_update_entity(
                serial_entity_id, name="Existing gas meter", icon="mdi:gas-cylinder"
            )

            # Simulate the pre-existing duplicate: an identifier-less reload.
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await _send_lines(hass, reader, *gas_lines)
            fallback_uid = f"{entry.entry_id}_1"
            fallback_id = registry.async_get_entity_id("sensor", DOMAIN, fallback_uid)
            assert fallback_id is not None and fallback_id != serial_entity_id
            fallback = registry.async_get(fallback_id)
            assert fallback is not None

            for _ in range(2):
                assert await hass.config_entries.async_reload(entry.entry_id)
                reader = await _connect(connections)
                await _send_lines(hass, reader, *gas_lines, identifier)
                current = registry.async_get(serial_entity_id)
                assert current is not None
                assert current.id == original.id
                assert current.device_id == original.device_id
                assert current.unique_id == serial_id
                assert current.name == "Existing gas meter"
                assert current.icon == "mdi:gas-cylinder"
                assert registry.async_get(fallback_id) == fallback
                state = hass.states.get(serial_entity_id)
                assert state is not None and float(state.state) == pytest.approx(1.234)
                assert hass.states.get(fallback_id) is None or hass.states.is_state(
                    fallback_id, STATE_UNAVAILABLE
                )

            # Omission during the same connection retains the identified entity.
            await _send_lines(hass, reader, *gas_lines)
            state = hass.states.get(serial_entity_id)
            assert state is not None and float(state.state) == pytest.approx(1.234)
            await _send_lines(hass, reader, *gas_lines, "0-1:96.1.0(47474747)")
            assert hass.states.is_state(serial_entity_id, STATE_UNAVAILABLE)

    asyncio.run(scenario())


def test_physical_connection_options_lifecycle(tmp_path: Path) -> None:
    """Use the real options flow, preserve options, validate and clear configuration."""

    async def scenario() -> None:
        """Verify atomic configuration and reload without requiring a telegram."""
        async with _meter(tmp_path) as (hass, entry, connections):
            await _connect(connections)
            flow = await hass.config_entries.options.async_init(entry.entry_id)
            flow_id = flow["flow_id"]
            form = await hass.config_entries.options.async_configure(
                flow_id, {
                    "connection_action": "manual", "pre_warning_threshold": "85",
                    "pre_warning_hysteresis": "4", CONF_TIME_BETWEEN_UPDATE: 0,
                },
            )
            assert form["step_id"] == "physical_phases"
            form = await hass.config_entries.options.async_configure(
                flow_id, {"phases": ["L1", "L3"], "rating_mode": "individual"}
            )
            assert form["step_id"] == "physical_ratings"
            form = await hass.config_entries.options.async_configure(
                flow_id, {"L1": "25,125", "L3": "invalid", "confirm": True}
            )
            assert form["errors"]["L3"] == "invalid_connection"
            assert _form_defaults(form) == {
                "L1": "25,125", "L3": "invalid", "confirm": False
            }
            assert "physical_connection" not in entry.options
            form = await hass.config_entries.options.async_configure(
                flow_id, {"L1": "25,125", "L3": "35", "confirm": False}
            )
            assert form["errors"]["confirm"] == "confirmation_required"
            assert _form_defaults(form) == {
                "L1": "25,125", "L3": "35", "confirm": False
            }
            assert "physical_connection" not in entry.options
            result = await hass.config_entries.options.async_configure(
                flow_id, {"L1": "25,125", "L3": "35", "confirm": True}
            )
            assert result["type"] == "create_entry"
            await hass.async_block_till_done()
            assert entry.options["physical_connection"] == {
                "ratings": {"L1": 25.125, "L3": 35.0},
                "source": "user_configured",
            }
            assert entry.options["pre_warning_threshold"] == 85
            assert entry.options["pre_warning_hysteresis"] == 4
            assert entry.options[CONF_TIME_BETWEEN_UPDATE] == 0
            flow = await hass.config_entries.options.async_init(entry.entry_id)
            result = await hass.config_entries.options.async_configure(
                flow["flow_id"], {
                    "connection_action": "clear", "pre_warning_threshold": "85",
                    "pre_warning_hysteresis": "4", CONF_TIME_BETWEEN_UPDATE: 0,
                },
            )
            assert result["type"] == "create_entry"
            await hass.async_block_till_done()
            assert "physical_connection" not in entry.options
            assert entry.options["pre_warning_threshold"] == 85

    asyncio.run(scenario())


def _form_defaults(form: dict) -> dict:
    """Read the actual defaults from the Home Assistant form schema."""
    return {str(marker): marker.default() for marker in form["data_schema"].schema}


@pytest.mark.parametrize("mode", ["common", "individual"])
def test_physical_rating_defaults_round_trip(tmp_path: Path, mode: str) -> None:
    """Reopen and save tiny and fractional ratings without exponent notation."""

    async def scenario() -> None:
        """Exercise the real options flow twice with explicit confirmation."""
        async with _meter(tmp_path) as (hass, entry, connections):
            await _connect(connections)
            phases = ["L1", "L2"]
            ratings = {"rating": "0.00001"} if mode == "common" else {
                "L1": "0.00001", "L2": "25.125"
            }
            for reopening in (False, True):
                flow = await hass.config_entries.options.async_init(entry.entry_id)
                flow_id = flow["flow_id"]
                await hass.config_entries.options.async_configure(
                    flow_id, {"connection_action": "manual", "pre_warning_threshold": "85",
                              "pre_warning_hysteresis": "4", CONF_TIME_BETWEEN_UPDATE: 0},
                )
                form = await hass.config_entries.options.async_configure(
                    flow_id, {"phases": phases, "rating_mode": mode}
                )
                if reopening:
                    defaults = _form_defaults(form)
                    assert defaults == {**ratings, "confirm": False}
                    form = await hass.config_entries.options.async_configure(flow_id, defaults)
                    assert form["errors"]["confirm"] == "confirmation_required"
                result = await hass.config_entries.options.async_configure(
                    flow_id, {**ratings, "confirm": True}
                )
                assert result["type"] == "create_entry"
                await hass.async_block_till_done()
                assert entry.options["physical_connection"]["ratings"] == {
                    "L1": 0.00001, "L2": 0.00001 if mode == "common" else 25.125
                }

    asyncio.run(scenario())


@pytest.mark.parametrize("lost_at", ["init", "liander_source", "liander_confirm"])
def test_liander_recovery_preserves_pending_options(tmp_path: Path, lost_at: str) -> None:
    """Retain staged settings when the last eligible source disappears."""

    async def scenario() -> None:
        """Recover through the real options flow without prematurely saving."""
        async with _meter(tmp_path) as (hass, entry, connections):
            await _connect(connections)
            suggestion = CapacitySuggestion(
                "sensor.capacity", "entry", "device", "3x25A", 3, 25, 3, ""
            )
            suggestions = {suggestion.entity_id: suggestion}
            original = dict(entry.options)
            with patch.object(config_flow, "async_capacity_suggestions", return_value=suggestions):
                flow = await hass.config_entries.options.async_init(entry.entry_id)
                flow_id = flow["flow_id"]
                if lost_at == "init":
                    suggestions.clear()
                form = await hass.config_entries.options.async_configure(
                    flow_id, {"connection_action": "liander", "pre_warning_threshold": "85",
                              "pre_warning_hysteresis": "4", CONF_TIME_BETWEEN_UPDATE: 7},
                )
                if lost_at != "init":
                    assert form["step_id"] == "liander_source"
                    if lost_at == "liander_source":
                        suggestions.clear()
                    form = await hass.config_entries.options.async_configure(
                        flow_id, {"source_entity": suggestion.entity_id}
                    )
                if lost_at == "liander_confirm":
                    assert form["step_id"] == "liander_confirm"
                    suggestions.clear()
                    form = await hass.config_entries.options.async_configure(
                        flow_id, {"source_action": "accept", "phases": ["L1", "L2", "L3"],
                                  "confirm": True},
                    )
                assert form["step_id"] == "init"
                assert form["errors"] == {"connection_action": "source_changed"}
                defaults = _form_defaults(form)
                assert defaults["connection_action"] == "keep"
                assert float(defaults["pre_warning_threshold"]) == 85
                assert float(defaults["pre_warning_hysteresis"]) == 4
                assert defaults[CONF_TIME_BETWEEN_UPDATE] == 7
                action_selector = next(
                    value for marker, value in form["data_schema"].schema.items()
                    if str(marker) == "connection_action"
                )
                assert "liander" not in action_selector.config["options"]
                assert entry.options == original
                result = await hass.config_entries.options.async_configure(flow_id, defaults)
                assert result["type"] == "create_entry"
                await hass.async_block_till_done()
                assert entry.options["pre_warning_threshold"] == 85
                assert entry.options["pre_warning_hysteresis"] == 4
                assert entry.options[CONF_TIME_BETWEEN_UPDATE] == 7
                assert "physical_connection" not in entry.options

    asyncio.run(scenario())


async def _seed_connection(hass: HomeAssistant, entry: ConfigEntry[DsmrState]) -> None:
    """Store an existing single-phase rating and wait for the real entry reload."""
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "physical_connection": {
                "ratings": {"L1": 25.0},
                "source": "user_configured",
            },
        },
    )
    await hass.async_block_till_done()


def test_manual_retry_keeps_edited_rating(tmp_path: Path) -> None:
    """Confirming a retried edit must save the new rating shown to the user."""

    async def scenario() -> None:
        """Retry an unconfirmed change using only the returned form values."""
        async with _meter(tmp_path) as (hass, entry, connections):
            await _connect(connections)
            await _seed_connection(hass, entry)
            options = hass.config_entries.options
            flow = await options.async_init(entry.entry_id)
            flow_id = flow["flow_id"]
            phases = await options.async_configure(
                flow_id, {**_form_defaults(flow), "connection_action": "manual"}
            )
            ratings = await options.async_configure(flow_id, _form_defaults(phases))
            assert _form_defaults(ratings) == {"rating": "25.0", "confirm": False}
            retry = await options.async_configure(
                flow_id, {"rating": "35", "confirm": False}
            )
            assert retry["errors"] == {"confirm": "confirmation_required"}
            assert _form_defaults(retry) == {"rating": "35", "confirm": False}
            assert entry.options["physical_connection"]["ratings"] == {"L1": 25.0}
            result = await options.async_configure(
                flow_id, {**_form_defaults(retry), "confirm": True}
            )
            assert result["type"] == "create_entry"
            await hass.async_block_till_done()
            assert entry.options["physical_connection"]["ratings"] == {"L1": 35.0}

    asyncio.run(scenario())


@pytest.mark.parametrize("edit_interval", [False, True])
def test_liander_decline_preserves_concurrent_clear(
    tmp_path: Path, edit_interval: bool
) -> None:
    """Declining an older proposal must not reinstate a deleted connection."""

    async def scenario() -> None:
        """Open two flows on the same entry and save the second one first."""
        async with _meter(tmp_path) as (hass, entry, connections):
            await _connect(connections)
            await _seed_connection(hass, entry)
            suggestion = CapacitySuggestion(
                "sensor.capacity", "entry", "device", "3x25A", 3, 25, 3, ""
            )
            with patch.object(
                config_flow, "async_capacity_suggestions",
                return_value={suggestion.entity_id: suggestion},
            ):
                options = hass.config_entries.options
                first = await options.async_init(entry.entry_id)
                first_id = first["flow_id"]
                initial = {**_form_defaults(first), "connection_action": "liander"}
                if edit_interval:
                    initial[CONF_TIME_BETWEEN_UPDATE] = 15
                await options.async_configure(first_id, initial)
                confirm = await options.async_configure(
                    first_id, {"source_entity": suggestion.entity_id}
                )
                assert confirm["step_id"] == "liander_confirm"
                second = await options.async_init(entry.entry_id)
                await options.async_configure(
                    second["flow_id"],
                    {
                        "connection_action": "clear",
                        "pre_warning_threshold": "90",
                        "pre_warning_hysteresis": "3",
                        CONF_TIME_BETWEEN_UPDATE: 7,
                    },
                )
                await hass.async_block_till_done()
                latest = dict(entry.options)
                assert "physical_connection" not in latest
                assert latest[CONF_TIME_BETWEEN_UPDATE] == 7
                result = await options.async_configure(
                    first_id, {**_form_defaults(confirm), "source_action": "keep"}
                )
                assert result["type"] == "create_entry"
                await hass.async_block_till_done()
                if edit_interval:
                    latest[CONF_TIME_BETWEEN_UPDATE] = 15
                assert entry.options == latest

    asyncio.run(scenario())


@pytest.mark.parametrize("step", ["liander_source", "liander_confirm"])
@pytest.mark.parametrize("change", ["dsmr", "meter_number", "entry_id", "device_id"])
def test_liander_reselect_on_identity_change(
    tmp_path: Path, step: str, change: str
) -> None:
    """Reject a stale selection even when the source entity ID has stayed the same."""

    async def scenario() -> None:
        """Verify both identity checks, explicit reselection and confirmed import."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            number_a = "E0001" + "0" * 12
            number_b = "E0002" + "0" * 12
            await _send_lines(
                hass, reader, "1-0:1.7.0(00.100*kW)",
                f"0-0:96.1.1({number_a.encode('ascii').hex()})",
            )
            first = CapacitySuggestion(
                "sensor.capacity_a", "entry-a", "device-a", "3x25A", 3, 25, 3, "",
                number_a,
            )
            second = CapacitySuggestion(
                "sensor.capacity_b", "entry-b", "device-b", "3x35A", 3, 35, 3, "",
                number_b,
            )
            sources = {first.entity_id: first, second.entity_id: second}
            with patch.object(
                config_flow, "async_capacity_suggestions", return_value=sources
            ):
                options = hass.config_entries.options
                flow = await options.async_init(entry.entry_id)
                flow_id = flow["flow_id"]
                form = await options.async_configure(
                    flow_id, {**_form_defaults(flow), "connection_action": "liander"}
                )
                assert form["step_id"] == "liander_source"
                assert _form_defaults(form) == {"source_entity": first.entity_id}
                submission = _form_defaults(form)
                if step == "liander_confirm":
                    form = await options.async_configure(flow_id, submission)
                    assert form["step_id"] == "liander_confirm"
                    submission = {**_form_defaults(form), "confirm": True}

                if change == "dsmr":
                    await _send_lines(
                        hass, reader, "1-0:1.7.0(00.100*kW)",
                        f"0-0:96.1.1({number_b.encode('ascii').hex()})",
                    )
                else:
                    sources[first.entity_id] = replace(first, **{change: "changed"})

                retry = await options.async_configure(flow_id, submission)
                assert retry["step_id"] == "liander_source"
                assert retry["errors"] == {"source_entity": "source_changed"}
                with pytest.raises(InvalidData):
                    await options.async_configure(flow_id, {})
                assert "physical_connection" not in entry.options

                proposal = await options.async_configure(
                    flow_id, {"source_entity": second.entity_id}
                )
                assert proposal["step_id"] == "liander_confirm"
                assert proposal["description_placeholders"]["capacity"] == "3x35A"
                assert _form_defaults(proposal)["confirm"] is False
                assert "physical_connection" not in entry.options
                result = await options.async_configure(
                    flow_id, {**_form_defaults(proposal), "confirm": True}
                )
                assert result["type"] == "create_entry"
                await hass.async_block_till_done()
                assert entry.options["physical_connection"] == {
                    "source": "mijn_liander_confirmed",
                    "ratings": {"L1": 35.0, "L2": 35.0, "L3": 35.0},
                }

    asyncio.run(scenario())


@pytest.mark.parametrize("version", ["2.2", "4", "5", "5B", "5L", "5S", "Q3D", "5EONHU"])
def test_static_connection_without_telegram(tmp_path: Path, version: str) -> None:
    """Expose confirmed ratings without requiring any protocol registers."""

    async def scenario() -> None:
        """Verify actual HA states, metadata and registry device association."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 25.125, "L3": 35.0},
                "source": "mijn_liander_confirmed",
            }
        }
        async with _meter(
            tmp_path, version=version, physical_options=options
        ) as (hass, entry, connections):
            await _connect(connections)
            await hass.async_block_till_done()
            registry = er.async_get(hass)
            (device,) = dr.async_entries_for_config_entry(
                dr.async_get(hass), entry.entry_id
            )
            expected = {
                "configured_phase_count": 2,
                "main_fuse_rating_l1": 25.125,
                "main_fuse_rating_l3": 35.0,
                "main_fuse_rating_total": 60.125,
                "main_fuse_configuration": "L1 25.125 A, L3 35 A",
            }
            assert _entity_id(hass, "main_fuse_rating_l2") is None
            assert _entity_id(hass, "effective_current_limit_l2") is None
            for phase, rating in (("l1", 25.125), ("l3", 35.0)):
                effective_id = _entity_id(hass, f"effective_current_limit_{phase}")
                assert effective_id is not None
                effective = hass.states.get(effective_id)
                assert effective is not None and float(effective.state) == rating
                assert effective.attributes["source"] == "mijn_liander_confirmed"
                assert effective.attributes["physical_source"] == "mijn_liander_confirmed"
                assert effective.attributes["electronic_threshold"] is None
            for key, value in expected.items():
                entity_id = _entity_id(hass, key)
                assert entity_id is not None
                registered = registry.async_get(entity_id)
                assert registered is not None
                assert registered.device_id == device.id
                assert registered.entity_category == EntityCategory.DIAGNOSTIC
                assert registered.disabled_by is None
                (entity,) = (
                    platform.entities[entity_id]
                    for platform in entity_platform.async_get_platforms(hass, DOMAIN)
                    if entity_id in platform.entities
                )
                assert isinstance(entity, PhysicalConnectionSensor)
                assert entity.available
                assert not entity.should_poll
                assert entity.state_class is None
                assert entity.native_value == value
                state = hass.states.get(entity_id)
                assert state is not None and state.state != STATE_UNAVAILABLE
                assert state.attributes["source"] == "mijn_liander_confirmed"
                if key.startswith("main_fuse_rating"):
                    assert entity.device_class == SensorDeviceClass.CURRENT
                    assert entity.native_unit_of_measurement == UnitOfElectricCurrent.AMPERE
                if key == "main_fuse_rating_l3":
                    assert entity.suggested_display_precision == 0
                if key == "main_fuse_rating_total":
                    assert entity.icon == "mdi:fuse"
                    assert state.attributes["installed_phase_count"] == 2
                    assert state.attributes["phase_ratings"] == {"L1": 25.125, "L3": 35.0}
            assert _entity_id(hass, "max_current_total") is None
            assert _entity_id(hass, "supervision_current_total") is None
            configured_id = _entity_id(hass, "dsmr_configured")
            detected_id = _entity_id(hass, "dsmr_version")
            assert configured_id and detected_id
            assert hass.states.is_state(configured_id, version)
            assert hass.states.is_state(detected_id, STATE_UNAVAILABLE)
            assert registry.async_get(configured_id).device_id == device.id
            assert registry.async_get(detected_id).device_id == device.id

    asyncio.run(scenario())


def test_static_connection_lifecycle(tmp_path: Path) -> None:
    """Retain registry identity through disconnect, clearing and reconfiguration."""

    async def scenario() -> None:
        """Exercise the real config-entry options listener and independent reader."""
        async with _meter(tmp_path) as (hass, entry, connections):
            await _connect(connections)
            assert _entity_id(hass, "configured_phase_count") is None
            hass.config_entries.async_update_entry(
                entry,
                options={
                    **entry.options,
                    "physical_connection": {
                        "ratings": {"L1": 25.0, "L2": 25.0, "L3": 25.0},
                        "source": "user_configured",
                    },
                },
            )
            await hass.async_block_till_done()
            reader = await _connect(connections)
            await hass.async_block_till_done()
            registry = er.async_get(hass)
            total = _entity_id(hass, "main_fuse_rating_total")
            phase = _entity_id(hass, "main_fuse_rating_l3")
            assert total is not None and phase is not None
            original = registry.async_get(phase)
            original_total = registry.async_get(total)
            assert original is not None and original_total is not None
            registry.async_update_entity(phase, name="Custom fuse")
            registry.async_update_entity(total, name="Custom total fuse")
            assert float(hass.states.get(total).state) == 75
            assert hass.states.get(total).attributes["installed_phase_count"] == 3
            assert hass.states.get(total).attributes["phase_ratings"] == {
                "L1": 25.0, "L2": 25.0, "L3": 25.0
            }
            await _send(hass, reader, 230, 0, 0)
            assert float(hass.states.get(total).state) == 75
            reader.connection_lost(None)
            await _connect(connections)
            assert float(hass.states.get(total).state) == 75
            hass.config_entries.async_update_entry(
                entry, options={CONF_TIME_BETWEEN_UPDATE: 0}
            )
            await hass.async_block_till_done()
            await _connect(connections)
            await hass.async_block_till_done()
            assert hass.states.is_state(total, STATE_UNAVAILABLE)
            assert "installed_phase_count" not in hass.states.get(total).attributes
            assert "phase_ratings" not in hass.states.get(total).attributes
            assert "source" not in hass.states.get(total).attributes
            assert hass.states.is_state(phase, STATE_UNAVAILABLE)
            assert "source" not in hass.states.get(phase).attributes
            hass.config_entries.async_update_entry(
                entry,
                options={
                    **entry.options,
                    "physical_connection": {
                        "ratings": {"L3": 35.0},
                        "source": "user_configured",
                    },
                },
            )
            await hass.async_block_till_done()
            await _connect(connections)
            await hass.async_block_till_done()
            assert float(hass.states.get(total).state) == 35
            assert hass.states.get(total).attributes["installed_phase_count"] == 1
            assert hass.states.get(total).attributes["phase_ratings"] == {"L3": 35.0}
            current_total = registry.async_get(total)
            assert current_total is not None
            assert current_total.id == original_total.id
            assert current_total.device_id == original_total.device_id
            assert current_total.name == "Custom total fuse"
            assert float(hass.states.get(phase).state) == 35
            current = registry.async_get(phase)
            assert current is not None
            assert current.id == original.id
            assert current.device_id == original.device_id
            assert current.name == "Custom fuse"
            assert hass.states.is_state(
                _entity_id(hass, "main_fuse_rating_l1"), STATE_UNAVAILABLE
            )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("version", "thresholds", "expected", "updated_thresholds", "updated_total"),
    [
        ("5B", ("1-0:31.4.0(025*A)",), 75, ("1-0:31.4.0(035*A)",), 105),
        (
            "5EONHU",
            ("1-0:31.4.0(025*A)", "1-0:51.4.0(035*A)", "1-0:71.4.0(040*A)"),
            100,
            ("1-0:31.4.0(020*A)", "1-0:51.4.0(030*A)", "1-0:71.4.0(040*A)"),
            90,
        ),
    ],
)
@pytest.mark.parametrize("source", ["user_configured", "mijn_liander_confirmed"])
def test_separate_current_totals(
    tmp_path: Path,
    version: str,
    thresholds: tuple[str, ...],
    expected: int,
    updated_thresholds: tuple[str, ...],
    updated_total: int,
    source: str,
) -> None:
    """Keep live electronic and saved physical totals independent."""

    async def scenario() -> None:
        """Exercise actual parser, registry, reload and connection transitions."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 16.0, "L2": 20.0, "L3": 32.0},
                "source": source,
            }
        }
        currents = ("1-0:31.7.0(001*A)", "1-0:51.7.0(001*A)", "1-0:71.7.0(001*A)")
        voltages = ("1-0:32.7.0(230.0*V)", "1-0:52.7.0(231.0*V)", "1-0:72.7.0(232.0*V)")
        async with _meter(
            tmp_path, version=version, physical_options=options
        ) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send_lines(hass, reader, *voltages, *thresholds)
            physical_id = _entity_id(hass, "main_fuse_rating_total")
            assert physical_id is not None
            assert float(hass.states.get(physical_id).state) == 68
            assert _entity_id(hass, "supervision_current_total") is None
            await _send_lines(hass, reader, *voltages, *currents, *thresholds)
            electronic_id = _entity_id(hass, "supervision_current_total")
            assert electronic_id is not None and electronic_id != physical_id
            registry = er.async_get(hass)
            original = registry.async_get(electronic_id)
            assert original is not None
            assert original.unique_id == f"{METER}_supervision_current_total"
            assert original.device_id == registry.async_get(physical_id).device_id
            assert float(hass.states.get(electronic_id).state) == expected
            assert hass.states.get(electronic_id).attributes["limit_source"] == "meter_supervision"
            registry.async_update_entity(electronic_id, name="Custom electronic total")
            # Disable source entities: calculations depend on telegrams, not entity states.
            for phase in (1, 2, 3):
                current_id = _entity_id(hass, f"instantaneous_current_l{phase}")
                if current_id is not None:
                    registry.async_update_entity(
                        current_id, disabled_by=er.RegistryEntryDisabler.USER
                    )
            _assert_voltage_sensors_disabled(hass)
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await _send_lines(hass, reader, *voltages, *currents, *thresholds)
            assert float(hass.states.get(electronic_id).state) == expected
            restored = registry.async_get(electronic_id)
            assert restored is not None and restored.id == original.id
            assert restored.name == "Custom electronic total"
            # Loss of live voltage does not reduce a saved physical rating.
            await _send_lines(hass, reader, voltages[0], *updated_thresholds)
            assert float(hass.states.get(electronic_id).state) == updated_total
            assert float(hass.states.get(physical_id).state) == 68
            await _send_lines(hass, reader, voltages[0])
            assert hass.states.is_state(electronic_id, STATE_UNAVAILABLE)
            assert float(hass.states.get(physical_id).state) == 68
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(electronic_id, STATE_UNAVAILABLE)
            assert float(hass.states.get(physical_id).state) == 68
            await _send_lines(hass, reader, *voltages, *currents, *thresholds)
            assert float(hass.states.get(electronic_id).state) == expected
            physical_state = hass.states.get(physical_id)
            assert float(physical_state.state) == 68
            assert physical_state.attributes["source"] == source
            assert physical_state.attributes["installed_phase_count"] == 3
            assert physical_state.attributes["phase_ratings"] == {
                "L1": 16.0, "L2": 20.0, "L3": 32.0
            }
            assert _entity_id(hass, "max_current_total") is None

    asyncio.run(scenario())


def test_static_connection_entry_isolation(tmp_path: Path) -> None:
    """Keep distinct meter configurations and registry preferences independent."""

    async def scenario() -> None:
        """Exercise two real config entries and an explicitly disabled sensor."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 25.0, "L2": 35.0, "L3": 40.0},
                "source": "user_configured",
            }
        }
        async with _meter(
            tmp_path, physical_options=options
        ) as (hass, first, connections):
            await _connect(connections)
            second: ConfigEntry[DsmrState] = ConfigEntry(
                domain=DOMAIN,
                title="Second synthetic meter",
                version=1,
                minor_version=1,
                source=SOURCE_USER,
                unique_id=None,
                discovery_keys=MappingProxyType({}),
                subentries_data=(),
                data={
                    CONF_PORT: "synthetic-second",
                    CONF_SERIAL_ID: "test-meter-second",
                    CONF_DSMR_VERSION: "5",
                },
                options={
                    CONF_TIME_BETWEEN_UPDATE: 0,
                    "physical_connection": {
                        "ratings": {"L2": 35.0},
                        "source": "mijn_liander_confirmed",
                    },
                },
            )
            await hass.config_entries.async_add(second)
            try:
                assert second.state is ConfigEntryState.LOADED
                await _connect(connections)
                await hass.async_block_till_done()
                registry = er.async_get(hass)
                first_total = _entity_id(hass, "main_fuse_rating_total")
                second_total = registry.async_get_entity_id(
                    "sensor", DOMAIN, "test-meter-second_main_fuse_rating_total"
                )
                assert first_total is not None and second_total is not None
                assert float(hass.states.get(first_total).state) == 100
                assert float(hass.states.get(second_total).state) == 35
                assert hass.states.get(second_total).attributes["source"] == (
                    "mijn_liander_confirmed"
                )
                first_registered = registry.async_get(first_total)
                second_registered = registry.async_get(second_total)
                assert first_registered is not None and second_registered is not None
                assert first_registered.device_id != second_registered.device_id
                assert first_registered.config_entry_id == first.entry_id
                assert second_registered.config_entry_id == second.entry_id
                first_load = _entity_id(hass, "phase_load_l2")
                second_load = registry.async_get_entity_id(
                    "sensor", DOMAIN, "test-meter-second_phase_load_l2"
                )
                assert first_load is not None and second_load is not None
                assert hass.states.is_state(first_load, STATE_UNAVAILABLE)
                assert hass.states.is_state(second_load, STATE_UNAVAILABLE)
                second_load_registered = registry.async_get(second_load)
                assert second_load_registered is not None

                first_effective = _entity_id(hass, "effective_current_limit_l2")
                second_effective = registry.async_get_entity_id(
                    "sensor", DOMAIN, "test-meter-second_effective_current_limit_l2"
                )
                assert first_effective is not None and second_effective is not None
                assert float(hass.states.get(first_effective).state) == 35
                assert float(hass.states.get(second_effective).state) == 35
                assert hass.states.get(first_effective).attributes["source"] == (
                    "user_configured"
                )
                assert hass.states.get(second_effective).attributes["source"] == (
                    "mijn_liander_confirmed"
                )

                assert await hass.config_entries.async_unload(second.entry_id)
                registry.async_update_entity(
                    second_total, disabled_by=er.RegistryEntryDisabler.USER
                )
                registry.async_update_entity(
                    second_load, disabled_by=er.RegistryEntryDisabler.USER
                )
                assert await hass.config_entries.async_setup(second.entry_id)
                await _connect(connections)
                await hass.async_block_till_done()
                assert hass.states.get(second_total) is None
                hass.config_entries.async_update_entry(
                    second, options={CONF_TIME_BETWEEN_UPDATE: 0}
                )
                await hass.async_block_till_done()
                await _connect(connections)
                await hass.async_block_till_done()
                current = registry.async_get(second_total)
                assert current is not None
                assert current.id == second_registered.id
                assert current.disabled_by is er.RegistryEntryDisabler.USER
                assert hass.states.get(second_total) is None
                assert float(hass.states.get(first_total).state) == 100
                assert float(hass.states.get(first_effective).state) == 35
                assert hass.states.is_state(second_effective, STATE_UNAVAILABLE)
                load_registration = registry.async_get(second_load)
                assert load_registration is not None
                assert load_registration.id == second_load_registered.id
                assert load_registration.disabled_by is er.RegistryEntryDisabler.USER
                assert hass.states.get(second_load) is None
                assert hass.states.is_state(first_load, STATE_UNAVAILABLE)
            finally:
                if second.state is ConfigEntryState.LOADED:
                    assert await hass.config_entries.async_unload(second.entry_id)

    asyncio.run(scenario())


@pytest.mark.parametrize("version", ["5B", "5EONHU"])
def test_effective_limit_lifecycle(tmp_path: Path, version: str) -> None:
    """Publish source transitions through real telegrams and option reloads."""

    async def scenario() -> None:
        """Check static fallback, missing register, disconnect and registry identity."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 35.0, "L3": 25.125},
                "source": "mijn_liander_confirmed",
            }
        }
        async with _meter(
            tmp_path, version=version, physical_options=options
        ) as (hass, entry, connections):
            reader = await _connect(connections)
            await hass.async_block_till_done()
            key = "effective_current_limit_l1"
            entity_id = _entity_id(hass, key)
            assert entity_id is not None
            registry = er.async_get(hass)
            original = registry.async_get(entity_id)
            assert original is not None
            assert _entity_id(hass, "effective_current_limit_l2") is None
            assert float(hass.states.get(entity_id).state) == 35
            registry.async_update_entity(entity_id, name="Custom monitoring limit")
            await _send_lines(
                hass, reader, "1-0:31.7.0(001*A)", "1-0:31.4.0(025*A)",
                "1-0:51.4.0(035*A)", "1-0:71.4.0(040*A)",
            )
            state = hass.states.get(entity_id)
            assert state is not None and float(state.state) == 25
            assert state.attributes["source"] == "both"
            assert state.attributes["limiting_source"] == "meter_supervision"
            assert state.attributes["physical_rating"] == 35
            assert state.attributes["electronic_threshold"] == 25
            assert _entity_id(hass, "effective_current_limit_l2") is None
            await _send_lines(hass, reader, "1-0:31.7.0(001*A)")
            state = hass.states.get(entity_id)
            assert state is not None and float(state.state) == 35
            assert state.attributes["electronic_threshold"] is None
            assert state.attributes["source"] == "mijn_liander_confirmed"
            await _send_lines(
                hass, reader, "1-0:31.7.0(001*A)", "1-0:31.4.0(025*A)"
            )
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert float(hass.states.get(entity_id).state) == 35
            assert hass.states.get(entity_id).attributes["electronic_threshold"] is None
            await _send_lines(
                hass, reader, "1-0:31.7.0(001*A)", "1-0:31.4.0(035*A)"
            )
            assert hass.states.get(entity_id).attributes["limiting_source"] == "both"
            hass.config_entries.async_update_entry(
                entry, options={CONF_TIME_BETWEEN_UPDATE: 0}
            )
            await hass.async_block_till_done()
            reader = await _connect(connections)
            await hass.async_block_till_done()
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
            assert "source" not in hass.states.get(entity_id).attributes
            await _send_lines(
                hass, reader, "1-0:31.7.0(001*A)", "1-0:31.4.0(025*A)"
            )
            assert float(hass.states.get(entity_id).state) == 25
            assert hass.states.get(entity_id).attributes["source"] == "meter_supervision"
            current = registry.async_get(entity_id)
            assert current is not None
            assert current.id == original.id and current.device_id == original.device_id
            assert current.name == "Custom monitoring limit"
            reader.connection_lost(None)
            await _connect(connections)
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    asyncio.run(scenario())


def test_optional_liander_effective_limit_import(tmp_path: Path) -> None:
    """Use only the explicitly accepted local suggestion, including reimport."""

    async def scenario() -> None:
        """Exercise the real options flow with synthetic provider snapshots."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            options = hass.config_entries.options
            suggestion = CapacitySuggestion(
                "sensor.capacity", "provider-entry", "provider-device",
                "3x25A", 3, 25.0, 3, "",
            )
            sources = {suggestion.entity_id: suggestion}
            with patch.object(
                config_flow, "async_capacity_suggestions", return_value=sources
            ) as discover:
                for rating, phase_labels in ((25.0, ["L1", "L2", "L3"]), (35.0, ["L2"])):
                    flow = await options.async_init(entry.entry_id)
                    flow_id = flow["flow_id"]
                    form = await options.async_configure(
                        flow_id, {**_form_defaults(flow), "connection_action": "liander"}
                    )
                    assert form["step_id"] == "liander_source"
                    proposal = await options.async_configure(
                        flow_id, {"source_entity": suggestion.entity_id}
                    )
                    assert proposal["step_id"] == "liander_confirm"
                    assert _form_defaults(proposal)["confirm"] is False
                    previous = dict(entry.options)
                    retry = await options.async_configure(
                        flow_id, {"source_action": "accept", "phases": phase_labels,
                                  "confirm": False}
                    )
                    assert retry["errors"] == {"confirm": "confirmation_required"}
                    assert dict(entry.options) == previous
                    result = await options.async_configure(
                        flow_id, {"source_action": "accept", "phases": phase_labels,
                                  "confirm": True}
                    )
                    assert result["type"] == "create_entry"
                    await hass.async_block_till_done()
                    reader = await _connect(connections)
                    await hass.async_block_till_done()
                    assert entry.options["physical_connection"] == {
                        "ratings": dict.fromkeys(phase_labels, rating),
                        "source": "mijn_liander_confirmed",
                    }
                    entity_id = _entity_id(hass, "effective_current_limit_l2")
                    assert entity_id is not None
                    state = hass.states.get(entity_id)
                    assert state is not None and float(state.state) == rating
                    assert state.attributes["source"] == "mijn_liander_confirmed"
                    assert state.attributes["physical_source"] == "mijn_liander_confirmed"
                    # Change/disappearance of the provider never changes a saved rating.
                    sources.clear()
                    discovery_calls = discover.call_count
                    await _send_lines(hass, reader, "1-0:1.7.0(00.100*kW)")
                    assert float(hass.states.get(entity_id).state) == rating
                    assert discover.call_count == discovery_calls
                    if rating == 25.0:
                        suggestion = replace(
                            suggestion, raw="1x35A", phase_count=1,
                            rating=35.0, reported_count=1
                        )
                        sources[suggestion.entity_id] = suggestion

                # Removed phases retain their registry IDs but no stale limits.
                assert hass.states.is_state(
                    _entity_id(hass, "effective_current_limit_l1"), STATE_UNAVAILABLE
                )
                assert hass.states.is_state(
                    _entity_id(hass, "effective_current_limit_l3"), STATE_UNAVAILABLE
                )
                discovery_calls = discover.call_count
                assert await hass.config_entries.async_reload(entry.entry_id)
                await _connect(connections)
                await hass.async_block_till_done()
                assert float(hass.states.get(entity_id).state) == 35
                assert discover.call_count == discovery_calls

                # With no eligible source, keep the manual action usable.
                flow = await options.async_init(entry.entry_id)
                action_selector = next(
                    value for marker, value in flow["data_schema"].schema.items()
                    if str(marker) == "connection_action"
                )
                assert "liander" not in action_selector.config["options"]
                assert "manual" in action_selector.config["options"]
                result = await options.async_configure(
                    flow["flow_id"], {**_form_defaults(flow), "connection_action": "clear"}
                )
                assert result["type"] == "create_entry"
                await hass.async_block_till_done()
                await hass.async_block_till_done()
                assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    asyncio.run(scenario())


def _warning_id(hass: HomeAssistant, key: str) -> str:
    """Resolve the actual warning identity without depending on translations."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{METER}_{key}"
    )
    assert entity_id is not None
    return entity_id


@pytest.mark.parametrize("version", ["5", "5B", "5EONHU"])
def test_configured_monitoring_lifecycle(tmp_path: Path, version: str) -> None:
    """Monitor configured phases at idle, partial data, overload and reconnect."""

    async def scenario() -> None:
        """Drive the real reader and HA entity platforms with confirmed ratings."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 25.0, "L3": 40.0},
                "source": "mijn_liander_confirmed",
            }
        }
        async with _meter(
            tmp_path, version=version, physical_options=options
        ) as (hass, entry, connections):
            reader = await _connect(connections)
            await hass.async_block_till_done()
            warning = _warning_id(hass, "current_limit_exceeded")
            phase = _warning_id(hass, "current_limit_exceeded_l1")
            early = _warning_id(hass, "current_limit_pre_warning_l1")
            early_all = _warning_id(hass, "current_limit_pre_warning")
            load = _entity_id(hass, "phase_load_l1")
            headroom = _entity_id(hass, "available_current_l1")
            highest = _entity_id(hass, "highest_loaded_phase")
            assert load and headroom and highest
            registry = er.async_get(hass)
            original = registry.async_get(phase)
            assert original is not None
            registry.async_update_entity(phase, name="Custom overload")
            assert hass.states.is_state(warning, STATE_UNAVAILABLE)
            assert hass.states.is_state(load, STATE_UNAVAILABLE)
            assert _entity_id(hass, "phase_load_l2") is None
            assert registry.async_get_entity_id(
                "binary_sensor", DOMAIN, f"{METER}_current_limit_exceeded_l2"
            ) is None

            # No electronic limit: a confirmed rating works on every supported
            # profile that reports native current, including a valid idle sample.
            await _send_lines(hass, reader, "1-0:31.7.0(000*A)", "1-0:71.7.0(000*A)")
            assert hass.states.is_state(warning, "off")
            assert hass.states.is_state(early_all, "off")
            assert float(hass.states.get(load).state) == 0
            assert float(hass.states.get(headroom).state) == 25
            assert hass.states.is_state(highest, "L1")
            assert hass.states.get(phase).attributes["limit_source"] == "mijn_liander_confirmed"
            assert entry.runtime_data.observed_phases == set()

            # Missing L3 must not make the overall warning falsely safe.
            await _send_lines(hass, reader, "1-0:31.7.0(025*A)")
            assert hass.states.is_state(phase, "off")
            assert hass.states.is_state(early, "on")
            assert hass.states.is_state(warning, STATE_UNAVAILABLE)
            assert hass.states.is_state(highest, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, "1-0:31.7.0(026*A)")
            assert hass.states.is_state(warning, "on")
            assert float(hass.states.get(load).state) == 104
            assert float(hass.states.get(headroom).state) == 0

            # Independent relative load, not absolute current.
            await _send_lines(hass, reader, "1-0:31.7.0(020*A)", "1-0:71.7.0(030*A)")
            assert hass.states.is_state(warning, "off")
            assert hass.states.is_state(highest, "L1")
            assert hass.states.get(warning).attributes["total_limit"] == 65

            # Keep hysteresis when provenance changes but the effective
            # numerical limit stays 25 A, then reset on a genuine limit change.
            if version in {"5B", "5EONHU"}:
                for threshold in (30, 35):
                    await _send_lines(
                        hass, reader, "1-0:31.7.0(019*A)", "1-0:71.7.0(010*A)",
                        f"1-0:31.4.0({threshold:03d}*A)",
                        "1-0:71.4.0(040*A)",
                    )
                    assert hass.states.is_state(early, "on")
                    assert hass.states.get(phase).attributes["electronic_threshold"] == threshold
                    assert hass.states.get(phase).attributes["current_limit"] == 25
                await _send_lines(
                    hass, reader, "1-0:31.7.0(019*A)", "1-0:71.7.0(010*A)"
                )
                assert hass.states.is_state(early, "on")
                await _send_lines(
                    hass, reader, "1-0:31.7.0(019*A)", "1-0:71.7.0(010*A)",
                    "1-0:31.4.0(020*A)", "1-0:71.4.0(040*A)",
                )
                assert hass.states.is_state(early, "on")
                attrs = hass.states.get(phase).attributes
                assert attrs["limit_source"] == "both"
                assert attrs["limiting_source"] == "meter_supervision"
                assert attrs["physical_source"] == "mijn_liander_confirmed"
                assert float(hass.states.get(headroom).state) == 1
                await _send_lines(
                    hass, reader, "1-0:31.7.0(019*A)", "1-0:71.7.0(010*A)"
                )
                assert hass.states.is_state(early, "off")
                assert hass.states.get(phase).attributes["limit_source"] == "mijn_liander_confirmed"

            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(warning, STATE_UNAVAILABLE)
            assert hass.states.is_state(early, STATE_UNAVAILABLE)
            assert hass.states.is_state(load, STATE_UNAVAILABLE)
            assert float(hass.states.get(_entity_id(hass, "effective_current_limit_l1")).state) == 25
            await _send_lines(hass, reader, "1-0:31.7.0(019*A)", "1-0:71.7.0(000*A)")
            assert hass.states.is_state(early, "off")

            # Clearing the configuration restores meter-only behavior and the
            # existing registry identity rather than deleting an entity.
            hass.config_entries.async_update_entry(
                entry, options={CONF_TIME_BETWEEN_UPDATE: 0}
            )
            await hass.async_block_till_done()
            await _connect(connections)
            await hass.async_block_till_done()
            assert hass.states.is_state(phase, STATE_UNAVAILABLE)
            assert hass.states.is_state(load, STATE_UNAVAILABLE)
            current = registry.async_get(phase)
            assert current is not None and current.id == original.id
            assert current.name == "Custom overload"

    asyncio.run(scenario())


@pytest.mark.parametrize("version", ["5B", "5EONHU"])
def test_unconfigured_idle_monitoring(tmp_path: Path, version: str) -> None:
    """Allow an evidenced idle channel without claiming complete topology."""

    async def scenario() -> None:
        """Verify unknown aggregate and Belgian ambiguous forced-zero L2."""
        async with _meter(tmp_path, version=version) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send_lines(
                hass, reader, "1-0:31.4.0(025*A)", "1-0:51.4.0(025*A)",
                "1-0:31.7.0(000*A)", "1-0:32.7.0(230.0*V)",
                "1-0:51.7.0(000*A)", "1-0:52.7.0(000.0*V)",
            )
            phase = _warning_id(hass, "current_limit_exceeded_l1")
            warning = _warning_id(hass, "current_limit_exceeded")
            load = _entity_id(hass, "phase_load_l1")
            assert load is not None
            assert hass.states.is_state(phase, "off")
            assert float(hass.states.get(load).state) == 0
            assert hass.states.is_state(warning, STATE_UNAVAILABLE)
            assert entry.runtime_data.observed_phases == set()
            assert _entity_id(hass, "highest_loaded_phase") is None
            if version == "5B":
                assert _entity_id(hass, "phase_load_l2") is None
            else:
                assert float(hass.states.get(_entity_id(hass, "phase_load_l2")).state) == 0
            # A partial report retains evidence, but never caches the RMS
            # current or threshold. The ambiguous Belgian L2 stays excluded.
            await _send_lines(hass, reader, "1-0:31.4.0(025*A)", "1-0:31.7.0(000*A)")
            assert hass.states.is_state(phase, "off")
            assert float(hass.states.get(load).state) == 0
            assert hass.states.is_state(warning, STATE_UNAVAILABLE)
            assert entry.runtime_data.observed_phases == set()
            await _send_lines(hass, reader, "1-0:31.7.0(000*A)")
            assert hass.states.is_state(phase, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, "1-0:31.4.0(025*A)")
            assert hass.states.is_state(load, STATE_UNAVAILABLE)
            if version == "5B":
                await _send_lines(
                    hass, reader, "1-0:31.4.0(999*A)", "1-0:31.7.0(000*A)"
                )
                assert hass.states.is_state(phase, STATE_UNAVAILABLE)
            await _send_lines(
                hass, reader, "1-0:31.4.0(025*A)", "1-0:31.7.0(000*A)",
                "1-0:32.7.0(230.0*V)",
            )
            assert hass.states.is_state(phase, "off")
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert not entry.runtime_data.monitoring_channels
            assert hass.states.is_state(phase, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, "1-0:31.4.0(025*A)", "1-0:31.7.0(000*A)")
            assert hass.states.is_state(
                phase, STATE_UNAVAILABLE if version == "5B" else "off"
            )
            await _send_lines(hass, reader, "1-0:31.4.0(025*A)", "1-0:31.7.0(026*A)")
            assert hass.states.is_state(warning, "on")
            await _send_lines(hass, reader, "1-0:31.4.0(025*A)")
            assert hass.states.is_state(warning, STATE_UNAVAILABLE)
            assert hass.states.is_state(phase, STATE_UNAVAILABLE)

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["rating", "topology", "clear"])
def test_monitoring_configuration_generation(tmp_path: Path, change: str) -> None:
    """Keep all monitoring consumers on one configuration until entry reload."""

    async def scenario() -> None:
        """Deliver accepted telegrams between option mutation and actual reload."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 25}, "source": "user_configured"
            }
        }
        async with _meter(
            tmp_path, physical_options=options
        ) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send_lines(hass, reader, "1-0:31.7.0(030*A)")
            warning = _warning_id(hass, "current_limit_exceeded_l1")
            overall = _warning_id(hass, "current_limit_exceeded")
            effective = _entity_id(hass, "effective_current_limit_l1")
            physical = _entity_id(hass, "main_fuse_rating_l1")
            load = _entity_id(hass, "phase_load_l1")
            assert effective and physical and load
            assert hass.states.is_state(warning, "on")
            assert hass.states.is_state(overall, "on")
            assert float(hass.states.get(effective).state) == 25
            assert float(hass.states.get(physical).state) == 25
            assert float(hass.states.get(load).state) == 120
            updated = {CONF_TIME_BETWEEN_UPDATE: 0}
            if change != "clear":
                updated["physical_connection"] = {
                    "ratings": {"L1" if change == "rating" else "L3": 35},
                    "source": "mijn_liander_confirmed",
                }
            # Delay only the reload, not Home Assistant's actual option update
            # or the reader. Verify old-generation entities before real reload.
            with patch.object(hass.config_entries, "async_reload", return_value=True):
                assert hass.config_entries.async_update_entry(entry, options=updated)
                await _send_lines(hass, reader, "1-0:31.7.0(030*A)")
                assert hass.states.is_state(warning, "on")
                assert hass.states.is_state(overall, "on")
                assert float(hass.states.get(effective).state) == 25
                assert float(hass.states.get(physical).state) == 25
                assert float(hass.states.get(load).state) == 120
                assert hass.states.get(warning).attributes["limit_source"] == "user_configured"
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            if change == "rating":
                await _send_lines(hass, reader, "1-0:31.7.0(030*A)")
                assert hass.states.is_state(warning, "off")
                assert hass.states.is_state(overall, "off")
                assert float(hass.states.get(effective).state) == 35
                assert float(hass.states.get(physical).state) == 35
                assert float(hass.states.get(load).state) == pytest.approx(30 / 35 * 100)
                assert hass.states.get(warning).attributes["limit_source"] == "mijn_liander_confirmed"
            else:
                await _send_lines(hass, reader, "1-0:71.7.0(030*A)")
                for entity_id in (warning, effective, physical, load):
                    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
                if change == "topology":
                    assert hass.states.is_state(overall, "off")
                    assert hass.states.is_state(
                        _warning_id(hass, "current_limit_exceeded_l3"), "off"
                    )
                    assert float(hass.states.get(
                        _entity_id(hass, "effective_current_limit_l3")
                    ).state) == 35
                else:
                    assert hass.states.is_state(overall, STATE_UNAVAILABLE)

    asyncio.run(scenario())

def test_three_phase_overload_warning_transitions(tmp_path: Path) -> None:
    """Exercise all warning transitions independently of enabled RMS entities."""

    async def scenario() -> None:
        """Drive the real DSMR 5 parser, registry and dispatcher."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 25, "L2": 25, "L3": 25},
                "source": "user_configured",
            }
        }
        async with _meter(tmp_path, physical_options=options) as (
            hass, entry, connections
        ):
            reader = await _connect(connections)
            await _send_lines(
                hass, reader, "1-0:31.7.0(000*A)", "1-0:51.7.0(000*A)",
                "1-0:71.7.0(000*A)",
            )
            registry = er.async_get(hass)
            overall_id = _warning_id(hass, "current_limit_exceeded")
            phase_ids = tuple(
                _warning_id(hass, f"current_limit_exceeded_l{phase}")
                for phase in (1, 2, 3)
            )
            (device,) = dr.async_entries_for_config_entry(
                dr.async_get(hass), entry.entry_id
            )
            identities = {}
            for warning_id in (*phase_ids, overall_id):
                registered = registry.async_get(warning_id)
                assert registered is not None
                assert registered.device_id == device.id
                assert registered.entity_category == EntityCategory.DIAGNOSTIC
                assert registered.disabled_by is None
                assert hass.states.get(warning_id).attributes["device_class"] == "problem"
                assert hass.states.is_state(warning_id, "off")
                identities[warning_id] = registered.id

            # Registry preferences cannot affect the underlying telegram calculation.
            for phase in (1, 2, 3):
                current_id = _entity_id(hass, f"instantaneous_current_l{phase}")
                assert current_id is not None
                registry.async_update_entity(
                    current_id, disabled_by=er.RegistryEntryDisabler.USER
                )
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await hass.async_block_till_done()
            for warning_id in (*phase_ids, overall_id):
                assert hass.states.is_state(warning_id, STATE_UNAVAILABLE)
                assert registry.async_get(warning_id).id == identities[warning_id]

            cases = (
                ((0, 0, 0), ("off", "off", "off"), "off", False),
                ((25, 25, 25), ("off", "off", "off"), "off", False),
                ((26, 10, 10), ("on", "off", "off"), "on", False),
                ((10, 26, 10), ("off", "on", "off"), "on", False),
                ((10, 10, 26), ("off", "off", "on"), "on", False),
                ((28, 26, 25), ("on", "on", "off"), "on", True),
                ((26, None, 10), ("on", STATE_UNAVAILABLE, "off"), "on", None),
                ((20, None, 10), ("off", STATE_UNAVAILABLE, "off"), STATE_UNAVAILABLE, None),
                ((0, 0, 0), ("off", "off", "off"), "off", False),
            )
            for currents, expected, overall_state, aggregate in cases:
                lines = [
                    f"1-0:{obis}.7.0({value:03d}*A)"
                    for obis, value in zip((31, 51, 71), currents, strict=True)
                    if value is not None
                ]
                # Opposing directional power must never replace native RMS
                # or cancel it. Alternate cases already exercise each phase.
                await _send_lines(
                    hass, reader, *lines, "1-0:21.7.0(00.100*kW)",
                    "1-0:22.7.0(00.100*kW)", "1-0:32.7.0(230.0*V)",
                )
                for warning_id, state in zip(phase_ids, expected, strict=True):
                    assert hass.states.is_state(warning_id, state)
                assert hass.states.is_state(overall_id, overall_state)
                if overall_state != STATE_UNAVAILABLE:
                    attrs = hass.states.get(overall_id).attributes
                    assert attrs["aggregate_exceeded"] is aggregate
                    assert attrs["exceeded_phases"] == [
                        f"L{phase}" for phase, state in enumerate(expected, 1)
                        if state == "on"
                    ]
                    assert attrs["total_limit"] == 75
                for phase in (1, 2, 3):
                    current_id = _entity_id(hass, f"instantaneous_current_l{phase}")
                    assert hass.states.get(current_id) is None

            reader.connection_lost(None)
            reader = await _connect(connections)
            for warning_id in (*phase_ids, overall_id):
                assert hass.states.is_state(warning_id, STATE_UNAVAILABLE)
            await _send_lines(
                hass, reader, "1-0:31.7.0(000*A)", "1-0:51.7.0(000*A)",
                "1-0:71.7.0(000*A)",
            )
            assert hass.states.is_state(overall_id, "off")

    asyncio.run(scenario())


def test_available_current_display_precision(tmp_path: Path) -> None:
    """Refresh old suggestions without rounding headroom or changing user options."""

    async def scenario() -> None:
        """Check new and restored registrations for all three phases."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 25.125, "L2": 25.25, "L3": 25.375},
                "source": "user_configured",
            },
        }
        async with _meter(tmp_path, physical_options=options) as (hass, entry, connections):
            reader = await _connect(connections)
            await hass.async_block_till_done()
            registry = er.async_get(hass)
            (device,) = dr.async_entries_for_config_entry(
                dr.async_get(hass), entry.entry_id
            )
            originals: list[er.RegistryEntry] = []
            for phase in (1, 2, 3):
                key = f"available_current_l{phase}"
                entity_id = _entity_id(hass, key)
                assert entity_id is not None
                original = registry.async_get(entity_id)
                assert original is not None
                assert original.device_id == device.id
                assert original.config_entry_id == entry.entry_id
                assert original.unique_id == f"{METER}_{key}"
                assert original.entity_category == EntityCategory.DIAGNOSTIC
                assert original.disabled_by is None
                originals.append(original)
            lines = (
                "1-0:31.7.0(021*A)",
                "1-0:51.7.0(022*A)",
                "1-0:71.7.0(023*A)",
            )

            def assert_values(displays: tuple[str, str, str]) -> None:
                """Compare unrounded live values and Core's presentation separately."""
                for original, value, display in zip(
                    originals, (4.125, 3.25, 2.375), displays, strict=True
                ):
                    entity_id = original.entity_id
                    registered = registry.async_get(entity_id)
                    assert registered is not None
                    assert registered.id == original.id
                    assert registered.unique_id == original.unique_id
                    assert registered.device_id == original.device_id
                    assert registered.options["sensor"]["suggested_display_precision"] == 0
                    (entity,) = (
                        platform.entities[entity_id]
                        for platform in entity_platform.async_get_platforms(hass, DOMAIN)
                        if entity_id in platform.entities
                    )
                    assert entity.suggested_display_precision == 0
                    assert entity.native_value == value
                    assert entity.native_unit_of_measurement == UnitOfElectricCurrent.AMPERE
                    state = hass.states.get(entity_id)
                    assert state is not None and float(state.state) == value
                    assert async_rounded_state(hass, entity_id, state) == display

            await _send_lines(hass, reader, *lines)
            assert_values(("4", "3", "2"))

            # Simulate the previous integration's stored suggestion while
            # unloaded so a running sensor cannot immediately refresh it.
            assert await hass.config_entries.async_unload(entry.entry_id)
            custom = originals[1].entity_id
            for original in originals:
                sensor_options = {"suggested_display_precision": 3}
                if original.entity_id == custom:
                    sensor_options["display_precision"] = 2
                registry.async_update_entity_options(
                    original.entity_id, "sensor", sensor_options
                )
            registry.async_update_entity(custom, name="Custom headroom")
            registry.async_update_entity_options(custom, DOMAIN, {"unrelated": "keep"})

            assert await hass.config_entries.async_setup(entry.entry_id)
            reader = await _connect(connections)
            await hass.async_block_till_done()
            for original in originals:
                assert hass.states.is_state(original.entity_id, STATE_UNAVAILABLE)
                assert registry.async_get(original.entity_id).options["sensor"]["suggested_display_precision"] == 0
            await _send_lines(hass, reader, *lines)
            assert_values(("4", "3.25", "2"))
            updated = registry.async_get(custom)
            assert updated is not None and updated.name == "Custom headroom"
            assert updated.options["sensor"]["display_precision"] == 2
            assert updated.options[DOMAIN]["unrelated"] == "keep"
            for phase in (1, 2, 3):
                load_id = _entity_id(hass, f"phase_load_l{phase}")
                assert load_id is not None
                assert registry.async_get(load_id).options["sensor"]["suggested_display_precision"] == 1
            stable = [registry.async_get(item.entity_id) for item in originals]
            await _send_lines(hass, reader, *lines)
            for original, registered in zip(originals, stable, strict=True):
                assert registry.async_get(original.entity_id) is registered

    asyncio.run(scenario())


def test_pre_warning_independent_latches_and_options_reload(tmp_path: Path) -> None:
    """Verify relative load, independent latches and persisted threshold edits."""

    async def scenario() -> None:
        """Exercise the real parser, options flow and HA entity registry."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 20, "L2": 40, "L3": 25},
                "source": "user_configured",
            },
        }
        async with _meter(tmp_path, physical_options=options) as (hass, entry, connections):
            reader = await _connect(connections)
            await hass.async_block_till_done()
            registry = er.async_get(hass)
            warnings = [
                _warning_id(hass, f"current_limit_pre_warning_l{phase}")
                for phase in (1, 2, 3)
            ]
            aggregate = _warning_id(hass, "current_limit_pre_warning")
            highest = _entity_id(hass, "highest_loaded_phase")
            load_ids = [_entity_id(hass, f"phase_load_l{phase}") for phase in (1, 2, 3)]
            headroom_ids = [
                _entity_id(hass, f"available_current_l{phase}") for phase in (1, 2, 3)
            ]
            assert highest is not None and all(load_ids) and all(headroom_ids)
            all_ids = [*warnings, aggregate, highest, *load_ids, *headroom_ids]
            originals = {entity_id: registry.async_get(entity_id) for entity_id in all_ids}
            (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
            for registered in originals.values():
                assert registered is not None and registered.device_id == device.id
                assert registered.entity_category == EntityCategory.DIAGNOSTIC
                assert registered.disabled_by is None
            assert all(hass.states.is_state(entity_id, STATE_UNAVAILABLE) for entity_id in all_ids)
            registry.async_update_entity(warnings[0], name="Custom pre-warning")

            async def send_currents(values: tuple[int | None, int | None, int | None]) -> None:
                """Deliver native RMS values independently of directional power."""
                lines = [
                    f"1-0:{obis}.7.0({value:03d}*A)"
                    for obis, value in zip((31, 51, 71), values, strict=True)
                    if value is not None
                ]
                await _send_lines(hass, reader, *lines)

            await send_currents((0, 0, 0))
            for phase in (1, 2, 3):
                raw_id = _entity_id(hass, f"instantaneous_current_l{phase}")
                assert raw_id is not None
                registry.async_update_entity(raw_id, disabled_by=er.RegistryEntryDisabler.USER)
            await hass.async_block_till_done()
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await hass.async_block_till_done()

            cases = [
                ((0, 0, 0), ("off", "off", "off"), "off", "L1"),
                ((16, 31, 0), ("on", "off", "off"), "on", "L1"),
                ((15, 32, 0), ("on", "on", "off"), "on", "L2"),
                ((14, 30, 0), ("off", "on", "off"), "on", "L2"),
                ((15, 29, 20), ("off", "off", "on"), "on", "L3"),
                ((15, 29, None), ("off", "off", STATE_UNAVAILABLE), STATE_UNAVAILABLE, STATE_UNAVAILABLE),
                ((15, 29, 19), ("off", "off", "off"), "off", "L3"),
                ((16, 32, 20), ("on", "on", "on"), "on", "L1"),
                ((None, 32, 20), (STATE_UNAVAILABLE, "on", "on"), "on", STATE_UNAVAILABLE),
                ((15, 29, 0), ("off", "off", "off"), "off", "L1"),
                ((21, 40, 25), ("on", "on", "on"), "on", "L1"),
            ]
            for currents, expected, overall_state, highest_state in cases:
                await send_currents(currents)
                assert [hass.states.get(entity_id).state for entity_id in warnings] == list(expected)
                assert hass.states.is_state(aggregate, overall_state)
                assert hass.states.is_state(highest, highest_state)
                for index, (current, limit) in enumerate(zip(currents, (20, 40, 25), strict=True)):
                    warning_state = hass.states.get(warnings[index])
                    assert warning_state is not None
                    if current is None:
                        assert warning_state.state == STATE_UNAVAILABLE
                        assert hass.states.is_state(load_ids[index], STATE_UNAVAILABLE)
                        assert hass.states.is_state(headroom_ids[index], STATE_UNAVAILABLE)
                        # HA omits extra state attributes when unavailable. Verify
                        # the retained limit on the actual live entity instead.
                        (warning_entity,) = (
                            platform.entities[warnings[index]]
                            for platform in entity_platform.async_get_platforms(hass, DOMAIN)
                            if warnings[index] in platform.entities
                        )
                        assert not warning_entity.available
                        attributes = warning_entity.extra_state_attributes
                        assert attributes is not None
                        assert attributes["current_limit"] == limit
                        assert attributes["current"] is None
                        assert attributes["load"] is None
                    else:
                        assert warning_state.state != STATE_UNAVAILABLE
                        assert warning_state.attributes["current_limit"] == limit
                        assert float(hass.states.get(load_ids[index]).state) == pytest.approx(current / limit * 100)
                        assert float(hass.states.get(headroom_ids[index]).state) == max(0, limit - current)
                        assert warning_state.attributes["load"] == pytest.approx(current / limit * 100)

            # A disconnect resets all latches, including values within the reset band.
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert all(hass.states.is_state(entity_id, STATE_UNAVAILABLE) for entity_id in all_ids)
            await send_currents((15, 30, 19))
            assert all(hass.states.is_state(entity_id, "off") for entity_id in [*warnings, aggregate])

            # Swap import/export on each phase without changing measured RMS.
            # Both directional registers are present, including explicit zeros.
            for reverse in (False, True):
                power_lines = []
                for phase, watts in enumerate((3680, 7360, 4600), start=1):
                    exporting = (phase == 2) != reverse
                    imported = 0 if exporting else watts
                    exported = watts if exporting else 0
                    power_lines.extend((
                        f"1-0:{phase * 20 + 1}.7.0({imported / 1000:06.3f}*kW)",
                        f"1-0:{phase * 20 + 2}.7.0({exported / 1000:06.3f}*kW)",
                    ))
                await _send_lines(
                    hass, reader, "1-0:31.7.0(016*A)", "1-0:51.7.0(032*A)",
                    "1-0:71.7.0(020*A)", *power_lines,
                )
                telegram = entry.runtime_data.telegram
                assert telegram is not None
                for phase, watts in enumerate((3680, 7360, 4600), start=1):
                    exporting = (phase == 2) != reverse
                    imported = getattr(
                        telegram, f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_POSITIVE"
                    )
                    exported = getattr(
                        telegram, f"INSTANTANEOUS_ACTIVE_POWER_L{phase}_NEGATIVE"
                    )
                    assert float(imported.value) == pytest.approx(
                        0 if exporting else watts / 1000
                    )
                    assert float(exported.value) == pytest.approx(
                        watts / 1000 if exporting else 0
                    )
                assert all(
                    hass.states.is_state(entity_id, "on")
                    for entity_id in [*warnings, aggregate]
                )
                assert hass.states.is_state(highest, "L1")
                for index, remaining in enumerate((4, 8, 5)):
                    assert float(hass.states.get(load_ids[index]).state) == 80
                    assert float(hass.states.get(headroom_ids[index]).state) == remaining
                assert hass.states.is_state(
                    _warning_id(hass, "current_limit_exceeded"), "off"
                )

            # Establish active latches within the old 75–80% hysteresis band.
            await send_currents((15, 30, 19))
            assert all(
                hass.states.is_state(entity_id, "on")
                for entity_id in [*warnings, aggregate]
            )

            # Persist a new threshold pair through the actual options flow.
            flow = await hass.config_entries.options.async_init(entry.entry_id)
            result = await hass.config_entries.options.async_configure(
                flow["flow_id"], {
                    "connection_action": "keep", "pre_warning_threshold": "90",
                    "pre_warning_hysteresis": "90", CONF_TIME_BETWEEN_UPDATE: 0,
                },
            )
            assert result["errors"] == {"pre_warning_hysteresis": "invalid_thresholds"}
            assert "pre_warning_threshold" not in entry.options
            assert all(
                hass.states.is_state(entity_id, "on")
                for entity_id in [*warnings, aggregate]
            )
            result = await hass.config_entries.options.async_configure(
                flow["flow_id"], {
                    "connection_action": "keep", "pre_warning_threshold": "90",
                    "pre_warning_hysteresis": "0", CONF_TIME_BETWEEN_UPDATE: 0,
                },
            )
            assert result["type"] == "create_entry"
            await hass.async_block_till_done()
            reader = await _connect(connections)
            await hass.async_block_till_done()
            assert entry.options["pre_warning_threshold"] == 90
            assert entry.options["pre_warning_hysteresis"] == 0
            assert entry.options["physical_connection"] == options["physical_connection"]
            assert all(
                hass.states.is_state(entity_id, STATE_UNAVAILABLE)
                for entity_id in [*warnings, aggregate]
            )
            # The same old-band readings must now evaluate as fresh OFF states.
            await send_currents((15, 30, 19))
            assert all(
                hass.states.is_state(entity_id, "off")
                for entity_id in [*warnings, aggregate]
            )
            await send_currents((18, 36, 23))
            assert all(hass.states.is_state(entity_id, "on") for entity_id in [*warnings, aggregate])
            await send_currents((17, 35, 22))
            assert all(hass.states.is_state(entity_id, "off") for entity_id in [*warnings, aggregate])
            for entity_id in warnings:
                attrs = hass.states.get(entity_id).attributes
                assert attrs["activation_threshold"] == attrs["reset_threshold"] == 90
            for entity_id, original in originals.items():
                current_entry = registry.async_get(entity_id)
                assert current_entry.id == original.id and current_entry.device_id == device.id
            assert registry.async_get(warnings[0]).name == "Custom pre-warning"
            for phase in (1, 2, 3):
                raw_id = _entity_id(hass, f"instantaneous_current_l{phase}")
                assert registry.async_get(raw_id).disabled_by is er.RegistryEntryDisabler.USER
                assert hass.states.get(raw_id) is None
            assert len(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("version", "has_current"),
    [
        ("2.2", False), ("4", True), ("5", True), ("5B", True),
        ("5L", True), ("5S", True), ("Q3D", False), ("5EONHU", True),
    ],
)
def test_pre_warning_reader_profiles(
    tmp_path: Path, version: str, has_current: bool
) -> None:
    """Exercise all eight released reader maps and real HA warning callbacks."""

    async def scenario() -> None:
        """Check startup, idle, latch, missing data and reconnect per profile."""
        specification = PARSER_VERSIONS[version][0]
        options = {
            "physical_connection": {
                "ratings": {"L1": 25}, "source": "user_configured"
            }
        }
        async with _meter(
            tmp_path, version=version, physical_options=options
        ) as (hass, entry, connections):
            reader = await _connect(connections)
            await hass.async_block_till_done()
            warning = _warning_id(hass, "current_limit_pre_warning_l1")
            aggregate = _warning_id(hass, "current_limit_pre_warning")
            load = _entity_id(hass, "phase_load_l1")
            headroom = _entity_id(hass, "available_current_l1")
            highest = _entity_id(hass, "highest_loaded_phase")
            limit = _entity_id(hass, "effective_current_limit_l1")
            assert load and headroom and highest and limit
            live_ids = [warning, aggregate, load, headroom, highest]
            registry = er.async_get(hass)
            original_ids = {entity_id: registry.async_get(entity_id).id for entity_id in live_ids}
            assert all(
                hass.states.is_state(entity_id, STATE_UNAVAILABLE)
                for entity_id in live_ids
            )
            assert _entity_id(hass, "phase_load_l2") is None
            assert registry.async_get_entity_id(
                "binary_sensor", DOMAIN, f"{METER}_current_limit_pre_warning_l2"
            ) is None

            async def send_and_assert(current: int | None, expected: str) -> None:
                """Send an accepted nonempty profile-framed telegram and check HA states."""
                lines = ["1-0:1.7.0(00.100*kW)"]
                if current is not None:
                    lines.append(f"1-0:31.7.0({current:03d}*A)")
                previous_telegram = entry.runtime_data.telegram
                await _send_lines(
                    hass, reader, *lines,
                    checksum_support=specification["checksum_support"],
                )
                telegram = entry.runtime_data.telegram
                assert telegram is not None and telegram is not previous_telegram
                # Unsupported profiles must still have accepted a real telegram,
                # not merely remained unavailable because parsing failed.
                if not has_current:
                    assert getattr(telegram, "INSTANTANEOUS_CURRENT_L1", None) is None
                assert hass.states.is_state(warning, expected)
                assert hass.states.is_state(aggregate, expected)
                assert float(hass.states.get(limit).state) == 25
                if expected == STATE_UNAVAILABLE:
                    assert all(
                        hass.states.is_state(entity_id, STATE_UNAVAILABLE)
                        for entity_id in live_ids
                    )
                else:
                    assert current is not None
                    assert float(hass.states.get(load).state) == current / 25 * 100
                    assert float(hass.states.get(headroom).state) == max(0, 25 - current)
                    assert hass.states.is_state(highest, "L1")
                    assert hass.states.get(warning).attributes["current"] == current

            for current, expected in (
                (0, "off"), (20, "on"), (19, "on"), (None, STATE_UNAVAILABLE),
                (19, "off"), (20, "on"),
            ):
                await send_and_assert(
                    current, expected if has_current else STATE_UNAVAILABLE
                )
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert all(
                hass.states.is_state(entity_id, STATE_UNAVAILABLE)
                for entity_id in live_ids
            )
            await send_and_assert(19, "off" if has_current else STATE_UNAVAILABLE)
            assert {
                entity_id: registry.async_get(entity_id).id for entity_id in live_ids
            } == original_ids

    asyncio.run(scenario())


async def _register_liander_source(
    hass: HomeAssistant,
    label: str,
    capacity: str,
    meter_number: str,
    phase_count: str,
) -> tuple[ConfigEntry, dict[str, str]]:
    """Register a synthetic provider entry and real local device/entity states."""
    provider = ConfigEntry(
        domain="mijn_liander",
        title=f"Synthetic provider {label}",
        version=1,
        minor_version=1,
        source=SOURCE_USER,
        unique_id=f"provider-{label}",
        discovery_keys=MappingProxyType({}),
        subentries_data=(),
        data={},
        options={},
    )
    await hass.config_entries.async_add(provider)
    assert provider.state is ConfigEntryState.LOADED
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=provider.entry_id,
        identifiers={("mijn_liander", provider.entry_id)},
        name=f"Synthetic electricity {label}",
    )
    registry = er.async_get(hass)
    entities: dict[str, str] = {}
    for key, value in (
        ("connection_capacity", capacity),
        ("meter_number", meter_number),
        ("number_of_phases", phase_count),
    ):
        registered = registry.async_get_or_create(
            "sensor", "mijn_liander", f"{label}_{key}",
            config_entry=provider,
            device_id=device.id,
            translation_key=key,
            suggested_object_id=f"synthetic_{label}_{key}",
        )
        entities[key] = registered.entity_id
        hass.states.async_set(registered.entity_id, value)
    return provider, entities


@pytest.fixture(name="liander_config_dir")
def _liander_config_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """Expose a synthetic provider to the real HA loader for one test."""
    provider_dir = tmp_path / "custom_components" / "mijn_liander"
    provider_dir.mkdir(parents=True)
    (provider_dir / "manifest.json").write_text(
        json.dumps({
            "domain": "mijn_liander",
            "name": "Synthetic Mijn Liander",
            "version": "1.0.0",
            "config_flow": True,
            "documentation": "https://github.com/HiDiHo01/mijn-liander",
            "codeowners": [],
            "dependencies": [],
            "requirements": [],
            "iot_class": "cloud_polling",
        }),
        encoding="utf-8",
    )
    (provider_dir / "__init__.py").write_text(
        '"""Synthetic Mijn Liander provider without network access."""\n\n'
        "from homeassistant.config_entries import ConfigEntry\n"
        "from homeassistant.core import HomeAssistant\n\n\n"
        "async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:\n"
        '    """Load a synthetic provider entry."""\n'
        "    return True\n\n\n"
        "async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:\n"
        '    """Unload a synthetic provider entry."""\n'
        "    return True\n",
        encoding="utf-8",
    )
    # Core imports the config flow and checks its version even for prebuilt entries.
    (provider_dir / "config_flow.py").write_text(
        '"""Register the synthetic provider configuration version."""\n\n'
        "from homeassistant.config_entries import ConfigFlow\n\n\n"
        'class SyntheticLianderFlow(ConfigFlow, domain="mijn_liander"):\n'
        '    """Match the version of the synthetic entries."""\n',
        encoding="utf-8",
    )

    # HA scans the already imported custom_components namespace after mounting.
    monkeypatch.syspath_prepend(str(tmp_path))
    with ExitStack() as cleanup:
        # Remove new bindings before monkeypatch restores any previous provider.
        for namespace, key in (
            (sys.path_importer_cache, str(tmp_path)),
            (sys.path_importer_cache, str(provider_dir.parent)),
            (sys.path_importer_cache, str(provider_dir)),
            (sys.modules, "custom_components.mijn_liander"),
            (sys.modules, "custom_components.mijn_liander.config_flow"),
            (vars(custom_components), "mijn_liander"),
            (HANDLERS, "mijn_liander"),
        ):
            monkeypatch.delitem(namespace, key, raising=False)
            cleanup.callback(namespace.pop, key, None)
        yield tmp_path


def test_liander_registry_selection_and_confirmation(liander_config_dir: Path) -> None:
    """Discover and revalidate real HA registry-backed provider entries."""

    async def scenario() -> None:
        """Exercise explicit selection, cancellation, revalidation and persistence."""
        number_a = "E0001000000000126"
        number_b = "E0001000000000226"
        async with _meter(liander_config_dir) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send_lines(
                hass, reader, "1-0:1.7.0(00.100*kW)",
                f"0-0:96.1.1({number_a.encode('ascii').hex()})",
            )
            first, first_ids = await _register_liander_source(
                hass, "a", "3x25A", number_a, "3"
            )
            second, second_ids = await _register_liander_source(
                hass, "b", "1x35A", number_b, "1"
            )
            registry = er.async_get(hass)
            original_capacity = first_ids["connection_capacity"]
            renamed_capacity = "sensor.custom_grid_capacity"
            registry.async_update_entity(
                original_capacity, new_entity_id=renamed_capacity, name="Custom capacity"
            )
            hass.states.async_remove(original_capacity)
            hass.states.async_set(renamed_capacity, "3x25A")
            capacity_b = second_ids["connection_capacity"]
            number_b_id = second_ids["meter_number"]
            assert set(config_flow.async_capacity_suggestions(hass)) == {
                renamed_capacity, capacity_b
            }

            # A similarly named unrelated entity is not a provider source.
            hass.states.async_set("sensor.connection_capacity", "3x80A")
            assert set(config_flow.async_capacity_suggestions(hass)) == {
                renamed_capacity, capacity_b
            }
            options = hass.config_entries.options
            initial = dict(entry.options)

            async def select_form() -> tuple[str, ConfigFlowResult]:
                """Open the actual source selector without saving any suggestion."""
                settings = await options.async_init(entry.entry_id)
                selection = await options.async_configure(
                    settings["flow_id"],
                    {**_form_defaults(settings), "connection_action": "liander"},
                )
                assert selection["step_id"] == "liander_source"
                return settings["flow_id"], selection

            # Exact unique match is only a default, not an accepted rating.
            flow_id, form = await select_form()
            assert _form_defaults(form) == {"source_entity": renamed_capacity}
            proposal = await options.async_configure(
                flow_id, {"source_entity": renamed_capacity}
            )
            assert proposal["step_id"] == "liander_confirm"
            assert not _form_defaults(proposal)["confirm"]
            options.async_abort(flow_id)
            assert dict(entry.options) == initial

            # An ambiguous complete match must remove the default.
            hass.states.async_set(number_b_id, number_a.encode("ascii").hex())
            flow_id, form = await select_form()
            with pytest.raises(InvalidData):
                await options.async_configure(flow_id, {})
            options.async_abort(flow_id)
            assert dict(entry.options) == initial
            hass.states.async_set(number_b_id, number_b)

            # A disabled source and a conflicting same-device count are ineligible.
            registry.async_update_entity(
                capacity_b, disabled_by=er.RegistryEntryDisabler.USER
            )
            assert set(config_flow.async_capacity_suggestions(hass)) == {renamed_capacity}
            registry.async_update_entity(capacity_b, disabled_by=None)
            hass.states.async_set(capacity_b, "1x35A")
            hass.states.async_set(second_ids["number_of_phases"], "3")
            assert set(config_flow.async_capacity_suggestions(hass)) == {renamed_capacity}
            hass.states.async_set(second_ids["number_of_phases"], "1")

            # Explicitly choose the nonmatching second source and require
            # renewed consent when its capacity changes at confirmation.
            flow_id, form = await select_form()
            assert _form_defaults(form)["source_entity"] == renamed_capacity
            proposal = await options.async_configure(
                flow_id, {"source_entity": capacity_b}
            )
            assert proposal["step_id"] == "liander_confirm"
            assert proposal["description_placeholders"]["capacity"] == "1x35A"
            assert _form_defaults(proposal)["phases"] == []
            hass.states.async_set(capacity_b, "1x40A")
            refreshed = await options.async_configure(
                flow_id, {"source_action": "accept", "phases": ["L2"], "confirm": True}
            )
            assert refreshed["errors"] == {"base": "source_changed"}
            assert refreshed["description_placeholders"]["capacity"] == "1x40A"
            assert not _form_defaults(refreshed)["confirm"]
            assert dict(entry.options) == initial

            # A changed meter identity requires source reselection, not
            # acceptance of the former proposal.
            hass.states.async_set(number_b_id, "E0001000000000326")
            retry = await options.async_configure(
                flow_id, {"source_action": "accept", "phases": ["L2"], "confirm": True}
            )
            assert retry["step_id"] == "liander_source"
            assert retry["errors"] == {"source_entity": "source_changed"}
            with pytest.raises(InvalidData):
                await options.async_configure(flow_id, {})
            proposal = await options.async_configure(
                flow_id, {"source_entity": capacity_b}
            )
            assert proposal["step_id"] == "liander_confirm"
            assert proposal["description_placeholders"]["capacity"] == "1x40A"
            assert _form_defaults(proposal)["confirm"] is False
            assert dict(entry.options) == initial
            result = await options.async_configure(
                flow_id, {"source_action": "accept", "phases": ["L2"], "confirm": True}
            )
            assert result["type"] == "create_entry"
            await hass.async_block_till_done()
            await _connect(connections)
            await hass.async_block_till_done()
            confirmed = {
                "source": "mijn_liander_confirmed",
                "ratings": {"L2": 40.0},
            }
            assert entry.options["physical_connection"] == confirmed
            assert set(entry.options) == set(initial) | {"physical_connection"}
            effective = _entity_id(hass, "effective_current_limit_l2")
            assert effective is not None
            assert float(hass.states.get(effective).state) == 40
            assert hass.states.get(effective).attributes["source"] == "mijn_liander_confirmed"

            # Provider changes/unload cannot silently change the saved snapshot.
            hass.states.async_set(capacity_b, "1x63A")
            await hass.async_block_till_done()
            updated = config_flow.async_capacity_suggestions(hass)[capacity_b]
            assert updated.raw == "1x63A"
            assert float(hass.states.get(effective).state) == 40
            assert await hass.config_entries.async_unload(second.entry_id)
            assert await hass.config_entries.async_unload(first.entry_id)
            assert config_flow.async_capacity_suggestions(hass) == {}
            assert await hass.config_entries.async_reload(entry.entry_id)
            await _connect(connections)
            await hass.async_block_till_done()
            assert float(hass.states.get(effective).state) == 40
            assert dict(entry.options) == {**initial, "physical_connection": confirmed}
            form = await options.async_init(entry.entry_id)
            action_selector = next(
                value for marker, value in form["data_schema"].schema.items()
                if str(marker) == "connection_action"
            )
            assert "liander" not in action_selector.config["options"]
            assert "manual" in action_selector.config["options"]
            options.async_abort(form["flow_id"])

    asyncio.run(scenario())


async def _configure_restart_meter(
    hass: HomeAssistant, entry: ConfigEntry[DsmrState], action: str
) -> None:
    """Confirm a fractional rating through the real flow, then remove the source."""
    if action == "liander":
        provider, sources = await _register_liander_source(
            hass, "restart", "1x25,125A", "E0001000000000126", "1"
        )
    else:
        provider, sources = None, {}
    options = hass.config_entries.options
    flow = await options.async_init(entry.entry_id)
    flow_id = flow["flow_id"]
    form = await options.async_configure(
        flow_id,
        {
            "connection_action": action,
            "pre_warning_threshold": "90",
            "pre_warning_hysteresis": "10",
            CONF_TIME_BETWEEN_UPDATE: 7,
        },
    )
    if provider is not None:
        assert form["step_id"] == "liander_source"
        proposal = await options.async_configure(
            flow_id, {"source_entity": sources["connection_capacity"]}
        )
        assert proposal["step_id"] == "liander_confirm"
        choice = {"source_action": "accept", "phases": ["L1"]}
    else:
        assert form["step_id"] == "physical_phases"
        proposal = await options.async_configure(
            flow_id, {"phases": ["L1"], "rating_mode": "common"}
        )
        assert proposal["step_id"] == "physical_ratings"
        choice = {"rating": "25.125"}
    unconfirmed = await options.async_configure(flow_id, choice)
    assert unconfirmed["errors"] == {"confirm": "confirmation_required"}
    assert dict(entry.options) == {CONF_TIME_BETWEEN_UPDATE: 0}
    result = await options.async_configure(flow_id, {**choice, "confirm": True})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    if provider is not None:
        removed = await hass.config_entries.async_remove(provider.entry_id)
        assert not removed["require_restart"]


type _MeterIdentities = dict[str, tuple[str, str, str | None]]


def _registry_ids(hass: HomeAssistant, entry_id: str) -> _MeterIdentities:
    """Capture only scalar identities so no HA object crosses the restart."""
    return {
        item.id: (item.unique_id, item.entity_id, item.device_id)
        for item in er.async_entries_for_config_entry(er.async_get(hass), entry_id)
    }


def _assert_restored_meter(hass: HomeAssistant, entry_id: str, source: str) -> None:
    """Check user preferences and physical-only limits without provider data."""
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry_id)
    assert device.name_by_user == "Custom meter"
    registry = er.async_get(hass)
    limit = _entity_id(hass, "effective_current_limit_l1")
    total = _entity_id(hass, "main_fuse_rating_total")
    rating = _entity_id(hass, "main_fuse_rating_l1")
    assert limit == "sensor.user_l1_limit"
    assert total and rating
    registered = registry.async_get(limit)
    assert registered is not None and registered.device_id == device.id
    assert registered.name == "Custom L1 limit"
    assert registered.options["sensor"]["display_precision"] == 2
    disabled = registry.async_get(total)
    assert (
        disabled is not None and disabled.disabled_by is er.RegistryEntryDisabler.USER
    )
    assert hass.states.get(total) is None
    for entity_id in (limit, rating):
        state = hass.states.get(entity_id)
        assert state is not None and float(state.state) == 25.125
        assert state.attributes["source"] == source
    assert hass.states.get(limit).attributes["electronic_threshold"] is None


@pytest.mark.parametrize("version", sorted(DSMR_VERSIONS))
@pytest.mark.parametrize(
    ("action", "source"),
    [("manual", "user_configured"), ("liander", "mijn_liander_confirmed")],
)
def test_persisted_meter_restart(
    liander_config_dir: Path, version: str, action: str, source: str
) -> None:
    """Restore a confirmed limit from disk before any new meter or provider data."""
    has_current = version not in {"2.2", "Q3D"}
    has_threshold = version in {"5B", "5EONHU"}
    checksum = PARSER_VERSIONS[version][0]["checksum_support"]
    expected_options = {
        CONF_TIME_BETWEEN_UPDATE: 7,
        "pre_warning_threshold": 90.0,
        "pre_warning_hysteresis": 10.0,
        "physical_connection": {"source": source, "ratings": {"L1": 25.125}},
    }

    async def first_start() -> tuple[str, _MeterIdentities]:
        """Customize the meter and shut down while live warnings are active."""
        async with _meter(liander_config_dir, version=version) as (
            hass,
            entry,
            connections,
        ):
            await _connect(connections)
            await hass.async_start()
            await _configure_restart_meter(hass, entry, action)
            reader = await _connect(connections)
            assert dict(entry.options) == expected_options
            lines = ["1-0:1.7.0(00.100*kW)", "1-0:31.7.0(026*A)"]
            if has_threshold:
                lines.append("1-0:31.4.0(020*A)")
            await _send_lines(hass, reader, *lines, checksum_support=checksum)
            power = _entity_id(hass, "current_electricity_usage")
            limit = _entity_id(hass, "effective_current_limit_l1")
            total = _entity_id(hass, "main_fuse_rating_total")
            assert power and limit and total
            assert float(hass.states.get(power).state) == pytest.approx(0.1)
            assert float(hass.states.get(limit).state) == (
                20 if has_threshold else 25.125
            )
            for key in ("current_limit_exceeded_l1", "current_limit_pre_warning_l1"):
                assert hass.states.is_state(
                    _warning_id(hass, key), "on" if has_current else STATE_UNAVAILABLE
                )

            devices = dr.async_get(hass)
            (device,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
            devices.async_update_device(device.id, name_by_user="Custom meter")
            registry = er.async_get(hass)
            renamed = registry.async_update_entity(
                limit, new_entity_id="sensor.user_l1_limit", name="Custom L1 limit"
            )
            registry.async_update_entity_options(
                renamed.entity_id, "sensor", {"display_precision": 2}
            )
            registry.async_update_entity(
                total, disabled_by=er.RegistryEntryDisabler.USER
            )
            if has_current:
                current = _entity_id(hass, "instantaneous_current_l1")
                assert current is not None
                raw = registry.async_get(current)
                assert (
                    raw is not None
                    and raw.disabled_by is er.RegistryEntryDisabler.INTEGRATION
                )
                registry.async_update_entity(current, disabled_by=None)
            await hass.async_block_till_done()
            return entry.entry_id, _registry_ids(hass, entry.entry_id)

    async def second_start() -> None:
        """Check storage before the first telegram and reevaluate the old warning band."""
        async with _meter(liander_config_dir, restore=True) as (
            hass,
            entry,
            connections,
        ):
            reader = await _connect(connections)
            await hass.async_start()
            await hass.async_block_till_done()
            assert entry.entry_id == saved_entry_id
            assert dict(entry.data) == {
                CONF_PORT: "synthetic",
                CONF_SERIAL_ID: METER,
                CONF_DSMR_VERSION: version,
            }
            assert dict(entry.options) == expected_options
            assert not hass.config_entries.async_entries("mijn_liander")
            assert _registry_ids(hass, entry.entry_id) == saved_ids
            _assert_restored_meter(hass, entry.entry_id, source)
            power = _entity_id(hass, "current_electricity_usage")
            assert power and hass.states.is_state(power, STATE_UNAVAILABLE)
            current = _entity_id(hass, "instantaneous_current_l1")
            if has_current:
                assert current and hass.states.is_state(current, STATE_UNAVAILABLE)
            else:
                assert current is None
            assert not entry.runtime_data.telegram
            assert not entry.runtime_data.observed_phases
            load = _entity_id(hass, "phase_load_l1")
            headroom = _entity_id(hass, "available_current_l1")
            highest = _entity_id(hass, "highest_loaded_phase")
            assert load and headroom and highest
            warnings = [
                _warning_id(hass, key)
                for key in (
                    "current_limit_exceeded_l1",
                    "current_limit_exceeded",
                    "current_limit_pre_warning_l1",
                    "current_limit_pre_warning",
                )
            ]
            live = [load, headroom, highest, *warnings]
            for entity_id in live:
                state = hass.states.get(entity_id)
                assert state is not None and state.state == STATE_UNAVAILABLE
                assert not state.attributes.get(EntityStateAttribute.RESTORED)

            # 21 A lies between the 80% reset and 90% activation thresholds.
            await _send_lines(
                hass,
                reader,
                "1-0:1.7.0(00.200*kW)",
                "1-0:31.7.0(021*A)",
                checksum_support=checksum,
            )
            assert float(hass.states.get(power).state) == pytest.approx(0.2)
            assert _registry_ids(hass, entry.entry_id) == saved_ids
            _assert_restored_meter(hass, entry.entry_id, source)
            if has_current:
                assert current and float(hass.states.get(current).state) == 21
                assert all(hass.states.is_state(item, "off") for item in warnings)
                assert float(hass.states.get(load).state) == pytest.approx(
                    21 / 25.125 * 100
                )
                assert float(hass.states.get(headroom).state) == 4.125
                assert hass.states.is_state(highest, "L1")
            else:
                assert _entity_id(hass, "instantaneous_current_l1") is None
                assert all(
                    hass.states.is_state(item, STATE_UNAVAILABLE) for item in live
                )

    saved_entry_id, saved_ids = asyncio.run(first_start())
    asyncio.run(second_start())


def test_reader_stop_listener_during_retry(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Reload a disconnected entry while its reader is waiting to retry."""

    async def scenario() -> None:
        """Observe real Core listeners across reconnect, reload and shutdown."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            await hass.async_start()
            other = _new_meter_entry("5", 0, None, serial_id="other-synthetic")
            await hass.config_entries.async_add(other)
            other_reader = await _connect(connections)
            await _send(hass, other_reader, 230)
            await _send(hass, reader, 230)

            def stop_count() -> int:
                """Count stop subscriptions without inspecting Core internals."""
                return hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)

            power = _entity_id(hass, "current_electricity_usage")
            assert power and float(hass.states.get(power).state) == 0
            connected = stop_count()
            for _ in range(2):
                reader.connection_lost(None)
                reader = await _connect(connections)
                await _send(hass, reader, 230)
                assert stop_count() == connected

            task = entry.runtime_data.task
            assert task and entry.runtime_data.p1_connected
            # Restore the real delay for the final disconnect only.
            with patch.object(
                sensor, "DEFAULT_RECONNECT_INTERVAL", DEFAULT_RECONNECT_INTERVAL
            ):
                reader.connection_lost(None)
                async with asyncio.timeout(5):
                    while entry.runtime_data.p1_connected:
                        await asyncio.sleep(0)
                await hass.async_block_till_done()
                assert hass.states.is_state(power, STATE_UNAVAILABLE)
                assert stop_count() == connected - 1
                assert not task.done() and connections.empty()
                assert await hass.config_entries.async_reload(entry.entry_id)

            assert task.done()
            assert "Unable to remove unknown job listener" not in caplog.text
            restored = await _connect(connections)
            await _send(hass, restored, 230)
            assert entry.runtime_data.p1_connected
            assert float(hass.states.get(power).state) == 0
            assert stop_count() == connected
            assert other.runtime_data.p1_connected
            other_reader.transport.close.assert_not_called()

            # Unload one active reader and let Core stop the other.
            assert await hass.config_entries.async_unload(entry.entry_id)
            restored.transport.close.assert_called_once_with()
            other_task = other.runtime_data.task
            assert other_task and not other_task.done()

        assert other_task.done()
        other_reader.transport.close.assert_called_once_with()
        assert "Unable to remove unknown job listener" not in caplog.text

    asyncio.run(scenario())


def test_protocol_version_lifecycle(tmp_path: Path) -> None:
    """Verify version diagnostics through accepted telegrams, reload and disconnect."""

    async def scenario() -> None:
        """Use the real DSMR 5 parser and Home Assistant registry."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            await hass.async_block_till_done()
            detected = _entity_id(hass, "dsmr_version")
            configured = _entity_id(hass, "dsmr_configured")
            assert detected and configured
            assert hass.states.is_state(detected, STATE_UNAVAILABLE)
            assert hass.states.is_state(configured, "5")
            registry = er.async_get(hass)
            original = {key: registry.async_get(key) for key in (detected, configured)}
            (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
            for registered in original.values():
                assert registered is not None and registered.device_id == device.id
            for code, expected in (("42", "4.2"), (None, STATE_UNAVAILABLE), ("50", "5.0")):
                lines = ["1-0:1.7.0(00.100*kW)"]
                if code is not None:
                    lines.append(f"1-3:0.2.8({code})")
                await _send_lines(hass, reader, *lines)
                assert hass.states.is_state(detected, expected)
                assert hass.states.is_state(configured, "5")
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(detected, STATE_UNAVAILABLE)
            assert hass.states.is_state(configured, "5")
            await _send_lines(hass, reader, "1-3:0.2.8(50)")
            assert hass.states.is_state(detected, "5.0")

            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await hass.async_block_till_done()
            assert hass.states.is_state(detected, STATE_UNAVAILABLE)
            assert hass.states.is_state(configured, "5")
            for key, registered in original.items():
                assert registry.async_get(key).id == registered.id
                assert registry.async_get(key).device_id == device.id
            assert len(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)) == 1
            await _send_lines(hass, reader, "1-3:0.2.8(50)")
            assert hass.states.is_state(detected, "5.0")

            assert hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_DSMR_VERSION: "4"}
            )
            await hass.async_block_till_done()
            reader = await _connect(connections)
            await hass.async_block_till_done()
            assert hass.states.is_state(configured, "4")
            assert hass.states.is_state(detected, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, "1-3:0.2.8(40)")
            assert hass.states.is_state(detected, "4.0")
            for key, registered in original.items():
                assert registry.async_get(key).id == registered.id

    asyncio.run(scenario())


@pytest.mark.parametrize("version", sorted(DSMR_VERSIONS))
def test_p1_requires_a_populated_register(tmp_path: Path, version: str) -> None:
    """Distinguish a decoded null register from a valid zero in a later field."""

    async def scenario() -> None:
        """Exercise the real parser and the state published before throttling."""
        checksum = PARSER_VERSIONS[version][0]["checksum_support"]
        async with _meter(tmp_path, version=version, interval=300) as (
            hass,
            entry,
            connections,
        ):
            reader = await _connect(connections)
            await hass.async_block_till_done()
            entity_id = _warning_id(hass, "p1_meter_connected")
            await _send_lines(hass, reader, "1-0:1.7.0()", checksum_support=checksum)
            snapshot = entry.runtime_data.telegram
            assert snapshot is not None
            assert snapshot.CURRENT_ELECTRICITY_USAGE.value is None
            assert hass.states.is_state(entity_id, "off")
            await _send_lines(
                hass,
                reader,
                "1-0:1.7.0()",
                "1-0:2.7.0(00.000*kW)",
                checksum_support=checksum,
            )
            assert hass.states.is_state(entity_id, "on")
            assert entry.runtime_data.telegram is snapshot

    asyncio.run(scenario())


@pytest.mark.parametrize("serial_id", [METER, None, ""])
def test_p1_electricity_device_identity(tmp_path: Path, serial_id: str | None) -> None:
    """Share one meter across setup, first measurements and reload on DSMR 5S."""

    async def scenario() -> None:
        """Check the real device and entity registries, including optional limits."""
        options = {
            "physical_connection": {
                "ratings": {"L1": 25.0},
                "source": "user_configured",
            }
        }
        async with _meter(
            tmp_path, version="5S", serial_id=serial_id, physical_options=options
        ) as (hass, entry, connections):
            identity = serial_id or entry.entry_id
            registry = er.async_get(hass)
            devices = dr.async_get(hass)

            async def check_meter() -> tuple[str, dict[str, str]]:
                """Verify one device and return registry IDs for comparison."""
                reader = await _connect(connections)
                await hass.async_block_till_done()
                (meter,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
                assert meter.identifiers == {(DOMAIN, identity)}
                diagnostic = registry.async_get_entity_id(
                    "binary_sensor", DOMAIN, f"{identity}_p1_meter_connected"
                )
                assert diagnostic and hass.states.is_state(diagnostic, "off")
                await _send_lines(hass, reader, "1-0:1.7.0(00.000*kW)")
                assert hass.states.is_state(diagnostic, "on")
                (updated,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
                assert updated.id == meter.id
                entities = er.async_entries_for_config_entry(registry, entry.entry_id)
                assert {item.device_id for item in entities} == {meter.id}
                ids = {item.unique_id: item.id for item in entities}
                for key in (
                    "p1_meter_connected",
                    "dsmr_configured",
                    "dsmr_version",
                    "current_electricity_usage",
                    "main_fuse_rating_l1",
                    "effective_current_limit_l1",
                ):
                    assert f"{identity}_{key}" in ids
                return meter.id, ids

            original = await check_meter()
            assert await hass.config_entries.async_reload(entry.entry_id)
            assert await check_meter() == original

    asyncio.run(scenario())


def _assert_protocol_activity(
    hass: HomeAssistant, entity_id: str, *, enabled: bool
) -> None:
    """Distinguish a live sensor from a restored state placeholder."""
    active = any(
        entity_id in platform.entities
        for platform in entity_platform.async_get_platforms(hass, DOMAIN)
    )
    assert active == enabled
    state = hass.states.get(entity_id)
    if enabled:
        assert state is not None and not state.attributes.get(ATTR_RESTORED)
    elif state is not None:
        assert state.state == STATE_UNAVAILABLE
        assert state.attributes.get(ATTR_RESTORED) is True


@pytest.mark.parametrize("with_diagnostic", [False, True])
def test_p1_legacy_blank_serial_migration(
    tmp_path: Path, with_diagnostic: bool
) -> None:
    """Keep the original device, custom name and disabled state after migration."""

    async def scenario() -> None:
        """Recreate the pre-connectivity registry while the platforms are unloaded."""
        async with _meter(tmp_path, version="5S", serial_id="") as (
            hass,
            entry,
            connections,
        ):
            await _send_lines(hass, await _connect(connections), "1-0:1.7.0(00.000*kW)")
            assert await hass.config_entries.async_unload(entry.entry_id)
            registry = er.async_get(hass)
            devices = dr.async_get(hass)
            (meter,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
            devices.async_update_device(
                meter.id, new_identifiers={(DOMAIN, "")}, name_by_user="My meter"
            )
            if not with_diagnostic:
                # The original installation predates the connectivity diagnostic.
                diagnostic = registry.async_get_entity_id(
                    "binary_sensor", DOMAIN, f"{entry.entry_id}_p1_meter_connected"
                )
                assert diagnostic
                registry.async_remove(diagnostic)
            original = er.async_entries_for_config_entry(registry, entry.entry_id)
            for item in original:
                if item.domain == "sensor":
                    registry.async_update_entity(
                        item.entity_id,
                        new_unique_id=item.unique_id.removeprefix(entry.entry_id),
                    )
            power = registry.async_get_entity_id(
                "sensor", DOMAIN, "_current_electricity_usage"
            )
            detected = registry.async_get_entity_id("sensor", DOMAIN, "_dsmr_version")
            assert power and detected
            registry.async_update_entity(power, name="Custom power")
            registry.async_update_entity(
                detected, disabled_by=er.RegistryEntryDisabler.USER
            )

            for _ in range(2):
                assert await hass.config_entries.async_setup(entry.entry_id)
                await _send_lines(
                    hass, await _connect(connections), "1-0:1.7.0(00.000*kW)"
                )
                (current,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
                assert current.id == meter.id
                assert current.name_by_user == "My meter"
                assert current.identifiers == {(DOMAIN, entry.entry_id)}
                restored = er.async_entries_for_config_entry(registry, entry.entry_id)
                assert len(restored) == len(original) + int(not with_diagnostic)
                assert {item.device_id for item in restored} == {meter.id}
                for item in original:
                    migrated = registry.async_get(item.entity_id)
                    assert migrated.id == item.id
                    assert migrated.device_id == meter.id
                    assert migrated.unique_id == item.unique_id
                assert registry.async_get(power).name == "Custom power"
                assert (
                    registry.async_get(detected).disabled_by
                    is er.RegistryEntryDisabler.USER
                )
                _assert_protocol_activity(hass, detected, enabled=False)
                assert await hass.config_entries.async_unload(entry.entry_id)

    asyncio.run(scenario())


@pytest.mark.parametrize("canonical", [False, True])
@pytest.mark.parametrize("preference", ["device", "integration", "area", "explicit"])
def test_p1_move_preferences(tmp_path: Path, canonical: bool, preference: str) -> None:
    """Keep effective settings when moving a legacy or already prefixed entity."""

    async def scenario() -> None:
        """Check the registry and published states across two setup cycles."""
        async with _meter(tmp_path, serial_id="") as (hass, entry, connections):
            await _connect(connections)
            await hass.async_block_till_done()
            assert await hass.config_entries.async_unload(entry.entry_id)
            devices = dr.async_get(hass)
            registry = er.async_get(hass)
            (target,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
            source = devices.async_get_or_create(
                config_entry_id=entry.entry_id, identifiers={(DOMAIN, "")}
            )
            area = ar.async_get(hass).async_get_or_create("Source area")
            override = ar.async_get(hass).async_get_or_create("Entity area")
            devices.async_update_device(source.id, area_id=area.id)
            key = f"{entry.entry_id}_dsmr_version"
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, key)
            assert entity_id
            previous = registry.async_update_entity(entity_id, device_id=source.id)
            if not canonical:
                registry.async_update_entity(entity_id, new_unique_id="_dsmr_version")
            if preference in {"device", "integration"}:
                disabler = (
                    dr.DeviceEntryDisabler.USER
                    if preference == "device"
                    else dr.DeviceEntryDisabler.INTEGRATION
                )
                devices.async_update_device(source.id, disabled_by=disabler)
                await hass.async_block_till_done()
                assert (
                    registry.async_get(entity_id).disabled_by
                    is er.RegistryEntryDisabler.DEVICE
                )
            if preference == "explicit":
                registry.async_update_entity(
                    entity_id,
                    area_id=override.id,
                    name="Custom protocol",
                    disabled_by=er.RegistryEntryDisabler.USER,
                )

            for _ in range(2):
                assert await hass.config_entries.async_setup(entry.entry_id)
                await _connect(connections)
                await hass.async_block_till_done()
                current = registry.async_get(entity_id)
                assert current.id == previous.id and current.unique_id == key
                assert current.device_id == target.id
                expected_disabler = {
                    "area": None,
                    "device": er.RegistryEntryDisabler.USER,
                    "integration": er.RegistryEntryDisabler.INTEGRATION,
                    "explicit": er.RegistryEntryDisabler.USER,
                }[preference]
                assert current.disabled_by is expected_disabler
                _assert_protocol_activity(hass, entity_id, enabled=preference == "area")
                expected_area = override.id if preference == "explicit" else area.id
                assert current.area_id == expected_area
                assert er.async_get_effective_area_id(hass, current) == expected_area
                if preference == "explicit":
                    assert current.name == "Custom protocol"
                assert devices.async_get(target.id).area_id is None
                assert not devices.async_get(target.id).disabled
                diagnostic = registry.async_get_entity_id(
                    "binary_sensor", DOMAIN, f"{entry.entry_id}_p1_meter_connected"
                )
                assert diagnostic and hass.states.is_state(diagnostic, "off")
                assert await hass.config_entries.async_unload(entry.entry_id)

    asyncio.run(scenario())


@pytest.mark.parametrize("existing_target", [False, True])
def test_p1_shared_source_owners(tmp_path: Path, existing_target: bool) -> None:
    """Move this entry's reading without renaming or deleting a shared device."""

    async def scenario() -> None:
        """Exercise defensive migration and real isolation of two entry-owned devices."""
        async with _meter(tmp_path, serial_id="") as (hass, entry, connections):
            await _send_lines(hass, await _connect(connections), "1-0:1.7.0(00.001*kW)")
            assert await hass.config_entries.async_unload(entry.entry_id)
            devices = dr.async_get(hass)
            registry = er.async_get(hass)
            (meter,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
            blank = {(DOMAIN, "")}
            if existing_target:
                source = devices.async_get_or_create(
                    config_entry_id=entry.entry_id, identifiers=blank
                )
            else:
                devices.async_update_device(meter.id, new_identifiers=blank)
                source = devices.async_get(meter.id)
            key = f"{entry.entry_id}_current_electricity_usage"
            power = registry.async_get_entity_id("sensor", DOMAIN, key)
            assert power
            original = registry.async_update_entity(
                power,
                new_unique_id="_current_electricity_usage",
                device_id=source.id,
                name="Original power",
            )
            other = _new_meter_entry("5", 0, None, serial_id="other-synthetic")
            await hass.config_entries.async_add(other)
            try:
                await _connect(connections)
                await hass.async_block_till_done()
                other_device = devices.async_get_or_create(
                    config_entry_id=other.entry_id, identifiers=blank
                )
                assert other_device.id != source.id
                assert other_device.config_entry_id == other.entry_id
                # A nonexclusive source is defensive only on single-owner Core.
                # Preserve the migration safety regression without a legacy API.
                with patch.object(
                    dsmr, "_device_is_exclusively_owned", return_value=False
                ):
                    assert await hass.config_entries.async_setup(entry.entry_id)
                await _send_lines(
                    hass, await _connect(connections), "1-0:1.7.0(00.124*kW)"
                )
                assert registry.async_get_entity_id("sensor", DOMAIN, key) == power
                current = registry.async_get(power)
                assert current.id == original.id and current.name == "Original power"
                assert hass.states.is_state(power, "0.124")
                assert current.device_id != source.id
                assert devices.async_get(current.device_id).identifiers == {
                    (DOMAIN, entry.entry_id)
                }
                preserved = devices.async_get(source.id)
                assert preserved and preserved.identifiers == blank
                assert preserved.config_entry_id == entry.entry_id
                other_preserved = devices.async_get(other_device.id)
                assert other_preserved is not None
                assert other_preserved.config_entry_id == other.entry_id
                assert other_preserved.identifiers == blank
            finally:
                assert await hass.config_entries.async_unload(other.entry_id)

    asyncio.run(scenario())


@pytest.mark.parametrize("legacy_state", ["empty", "shared", "customized"])
def test_p1_existing_fallback(tmp_path: Path, legacy_state: str) -> None:
    """Reunite split meters without overwriting existing IDs or M-Bus channels."""

    async def scenario() -> None:
        """Move a legacy sensor to the meter already hosting P1 connectivity."""
        async with _meter(tmp_path, serial_id="") as (hass, entry, connections):
            await _connect(connections)
            await hass.async_block_till_done()
            assert await hass.config_entries.async_unload(entry.entry_id)
            devices = dr.async_get(hass)
            registry = er.async_get(hass)
            (meter,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
            legacy = devices.async_get_or_create(
                config_entry_id=entry.entry_id, identifiers={(DOMAIN, "")}
            )
            unique_id = f"{entry.entry_id}_dsmr_version"
            detected = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
            assert detected
            previous = registry.async_update_entity(
                detected, new_unique_id="_dsmr_version", device_id=legacy.id
            )
            retained: list[er.RegistryEntry] = []
            if legacy_state == "customized":
                devices.async_update_device(legacy.id, name_by_user="Kept meter")
            if legacy_state == "shared":
                for key in ("_1", "_dsmr_configured"):
                    retained.append(
                        registry.async_get_or_create(
                            "sensor",
                            DOMAIN,
                            key,
                            config_entry=entry,
                            suggested_object_id=f"synthetic{key}",
                            device_id=legacy.id,
                        )
                    )

            assert await hass.config_entries.async_setup(entry.entry_id)
            await _connect(connections)
            await hass.async_block_till_done()
            current = registry.async_get(detected)
            assert current.id == previous.id
            assert current.unique_id == unique_id
            assert current.device_id == meter.id
            for item in retained:
                assert registry.async_get(item.entity_id) == item
            preserved = devices.async_get(legacy.id)
            assert (preserved is None) == (legacy_state == "empty")
            if legacy_state == "customized":
                assert preserved and preserved.name_by_user == "Kept meter"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("version", "reader_path"),
    [(version, "serial") for version in sorted(DSMR_VERSIONS)]
    + [("5", path) for path in ("tcp", "rfxtrx_serial", "rfxtrx_tcp")],
)
def test_p1_connectivity_lifecycle(tmp_path: Path, version: str, reader_path: str) -> None:
    """Use actual parser/reader framing and a controlled monotonic watchdog."""

    async def scenario() -> None:
        """Verify freshness, throttling, silence, reconnect and reload."""
        clock = Mock(spec=asyncio.AbstractEventLoop)
        clock.time.return_value = 0.0
        clock.call_at.side_effect = lambda *_args: Mock(spec=asyncio.TimerHandle)

        def create_watchdog(
            _loop: asyncio.AbstractEventLoop, publish: Callable[[bool], None]
        ) -> TelegramWatchdog:
            """Replace only the watchdog clock, not HA or reader scheduling."""
            return TelegramWatchdog(clock, publish)

        checksum_support = PARSER_VERSIONS[version][0]["checksum_support"]

        async def send_frame(
            reader: DSMRProtocol, *lines: str, bad_crc: bool = False
        ) -> None:
            """Send a framed telegram through the selected protocol."""
            body = "\r\n".join(["/TEST", "", *lines, "!"])
            crc = TelegramParser.crc16(body)
            checksum = f"{crc ^ int(bad_crc):04X}" if checksum_support else ""
            payload = f"{body}{checksum}\r\n".encode()
            if reader_path.startswith("rfxtrx"):
                payload = bytes((len(payload) + 3, 0x62, 0x01, 0)) + payload
            reader.data_received(payload)
            await hass.async_block_till_done()

        with patch.object(sensor, "TelegramWatchdog", create_watchdog):
            async with _meter(
                tmp_path, version=version, interval=300, reader_path=reader_path
            ) as (hass, entry, connections):
                reader = await _connect(connections)
                await hass.async_block_till_done()
                registry = er.async_get(hass)
                entity_id = registry.async_get_entity_id(
                    "binary_sensor", DOMAIN, f"{METER}_p1_meter_connected"
                )
                assert entity_id and hass.states.is_state(entity_id, "off")
                original = registry.async_get(entity_id)
                assert original is not None
                assert original.entity_category == EntityCategory.DIAGNOSTIC
                assert original.disabled_by is None
                (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
                assert original.device_id == device.id
                assert hass.states.get(entity_id).attributes["device_class"] == (
                    BinarySensorDeviceClass.CONNECTIVITY
                )
                # An empty accepted frame cannot establish liveness.
                await send_frame(reader)
                assert hass.states.is_state(entity_id, "off")
                await send_frame(reader, "1-0:1.7.0(00.000*kW)")
                assert hass.states.is_state(entity_id, "on")
                power = _entity_id(hass, "current_electricity_usage")
                assert power and float(hass.states.get(power).state) == 0
                first_deadline, expire, generation = clock.call_at.call_args.args
                assert first_deadline == P1_CONNECTIVITY_TIMEOUT

                clock.time.return_value = 100.0
                await send_frame(reader, "1-0:1.7.0(00.100*kW)")
                assert hass.states.is_state(entity_id, "on")
                assert float(hass.states.get(power).state) == 0
                clock.time.return_value = 120.0
                expire(generation)
                deadline, expire, generation = clock.call_at.call_args.args
                assert deadline == 220.0

                clock.time.return_value = 200.0
                # A parsed but missing value must neither reset nor renew the timer.
                await send_frame(reader, "1-0:1.7.0()")
                assert hass.states.is_state(entity_id, "on")
                if checksum_support:
                    await send_frame(reader, "1-0:1.7.0(00.900*kW)", bad_crc=True)
                    assert hass.states.is_state(entity_id, "on")
                # Silence does not need another reader event to turn OFF.
                clock.time.return_value = 220.0
                expire(generation)
                await hass.async_block_till_done()
                assert hass.states.is_state(entity_id, "off")
                assert float(hass.states.get(power).state) == 0
                await send_frame(reader, "1-0:1.7.0(00.200*kW)")
                assert hass.states.is_state(entity_id, "on")
                assert float(hass.states.get(power).state) == 0
                expire(generation)  # Old callback cannot invalidate new reception.
                await hass.async_block_till_done()
                assert hass.states.is_state(entity_id, "on")

                reader.connection_lost(None)
                reader = await _connect(connections)
                await hass.async_block_till_done()
                assert hass.states.is_state(entity_id, "off")
                await send_frame(reader, "1-0:1.7.0(00.300*kW)")
                assert hass.states.is_state(entity_id, "on")
                assert float(hass.states.get(power).state) == pytest.approx(0.3)
                assert await hass.config_entries.async_reload(entry.entry_id)
                reader = await _connect(connections)
                await hass.async_block_till_done()
                assert hass.states.is_state(entity_id, "off")
                assert registry.async_get(entity_id).id == original.id
                await send_frame(reader, "1-0:1.7.0(00.000*kW)")
                assert hass.states.is_state(entity_id, "on")
                assert await hass.config_entries.async_unload(entry.entry_id)
                assert entry.state is ConfigEntryState.NOT_LOADED

    asyncio.run(scenario())


@pytest.mark.parametrize("reader_path", ["serial", "tcp", "rfxtrx_serial", "rfxtrx_tcp"])
def test_directional_phase_power_lifecycle(tmp_path: Path, reader_path: str) -> None:
    """Publish numeric, unknown and unavailable states with stable identities."""

    async def scenario() -> None:
        """Exercise actual parser delivery, partial snapshots, reconnect and reload."""
        async with _meter(tmp_path, reader_path=reader_path) as (hass, entry, connections):
            reader = await _connect(connections)
            registry = er.async_get(hass)
            keys = {
                (phase, direction): f"instantaneous_active_power_l{phase}_{direction}"
                for phase in (1, 2, 3)
                for direction in ("positive", "negative")
            }
            originals: dict[tuple[int, str], er.RegistryEntry] = {}

            async def send(
                voltages: tuple[int | None, int | None, int | None],
                *,
                missing: set[tuple[int, str]] | None = None,
                idle: bool = False,
                invalid: tuple[int, str] | None = None,
                invalid_sample: str = "NaN*kW",
            ) -> None:
                """Deliver one CRC-valid snapshot through the selected reader."""
                lines = [
                    f"1-0:{20 * phase + 12}.7.0({voltage:03d}.0*V)"
                    for phase, voltage in enumerate(voltages, start=1)
                    if voltage is not None
                ]
                for phase, direction in keys:
                    if missing and (phase, direction) in missing:
                        continue
                    offset = 1 if direction == "positive" else 2
                    sample = (
                        "00.000*kW" if idle or direction == "negative" else "00.123*kW"
                    )
                    if invalid == (phase, direction):
                        sample = invalid_sample
                    lines.append(f"1-0:{20 * phase + offset}.7.0({sample})")
                body = "\r\n".join(["/TEST", "", *lines, "!"])
                payload = f"{body}{TelegramParser.crc16(body):04X}\r\n".encode()
                if reader_path.startswith("rfxtrx"):
                    payload = bytes((len(payload) + 3, 0x62, 0x01, 0)) + payload
                reader.data_received(payload)
                await hass.async_block_till_done()

            def assert_states(
                *, unknown: set[tuple[int, str]] | None = None,
                disconnected: bool = False, idle: bool = False,
            ) -> None:
                """Verify real HA states and unchanged registry identity."""
                for identity, original in originals.items():
                    current = registry.async_get(original.entity_id)
                    assert current is not None
                    assert current.id == original.id
                    assert current.device_id == original.device_id
                    assert current.unique_id == original.unique_id
                    assert current.name == f"Custom {keys[identity]}"
                    state = hass.states.get(original.entity_id)
                    assert state is not None
                    if disconnected:
                        assert state.state == STATE_UNAVAILABLE
                    elif unknown and identity in unknown:
                        assert state.state == STATE_UNKNOWN
                    else:
                        expected = 0 if idle or identity[1] == "negative" else 0.123
                        assert float(state.state) == pytest.approx(expected)
                        assert state.attributes["device_class"] == SensorDeviceClass.POWER
                        assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT

            await send((230, 0, 0), idle=True)
            for identity, key in keys.items():
                entity_id = _entity_id(hass, key)
                assert entity_id is not None
                original = registry.async_get(entity_id)
                assert original is not None
                assert original.disabled_by is er.RegistryEntryDisabler.INTEGRATION
                originals[identity] = original
                registry.async_update_entity(entity_id, disabled_by=None, name=f"Custom {key}")

            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await send((230, 0, 0), idle=True)
            assert_states(idle=True)
            _assert_voltage_sensors_disabled(hass)
            await send((0, 0, 0))
            assert_states()
            await send((230, 231, 229), missing=set(keys))
            assert_states(unknown=set(keys))
            await send((230, 231, 229), idle=True)
            assert_states(idle=True)
            for identity in keys:
                await send((230, 0, None), missing={identity})
                assert_states(unknown={identity})
                await send((230, 0, None))
                assert_states()
                await send((230, 0, None), invalid=identity)
                assert_states(unknown={identity})
                await send((230, 0, None), invalid=identity, invalid_sample="00.000*A")
                assert_states(unknown={identity})
                await send((230, 0, None))
                assert_states()

            reader.connection_lost(None)
            reader = await _connect(connections)
            assert_states(disconnected=True)
            await send((230, 231, 0), idle=True)
            assert_states(idle=True)
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await send((230, 231, 229))
            assert_states()
            assert len([
                item for item in er.async_entries_for_config_entry(registry, entry.entry_id)
                if item.unique_id in {original.unique_id for original in originals.values()}
            ]) == 6

    asyncio.run(scenario())


def test_directional_phase_power_throttling(tmp_path: Path) -> None:
    """Preserve the measurement interval and the voltage sensor's zero."""

    async def scenario() -> None:
        """Verify missing values after reconnect and valid zero power at 0 V."""
        async with _meter(tmp_path, interval=3600) as (hass, entry, connections):
            reader = await _connect(connections)
            registry = er.async_get(hass)
            keys = (
                "instantaneous_active_power_l3_positive",
                "instantaneous_active_power_l3_negative",
                "instantaneous_voltage_l3",
            )
            power_lines = ("1-0:61.7.0(00.123*kW)", "1-0:62.7.0(00.000*kW)")
            await _send_lines(hass, reader, "1-0:72.7.0(230.0*V)", *power_lines)
            entity_ids = [_entity_id(hass, key) for key in keys]
            for entity_id in entity_ids:
                assert entity_id is not None
                registry.async_update_entity(entity_id, disabled_by=None)

            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            imported, exported, voltage = entity_ids
            assert imported and exported and voltage
            await _send_lines(hass, reader, "1-0:72.7.0(230.0*V)", *power_lines)
            assert float(hass.states.get(imported).state) == pytest.approx(0.123)
            assert float(hass.states.get(exported).state) == 0
            await _send_lines(hass, reader, "1-0:72.7.0(000.0*V)")
            assert float(hass.states.get(voltage).state) == 230
            assert float(hass.states.get(imported).state) == pytest.approx(0.123)

            reader.connection_lost(None)
            reader = await _connect(connections)
            await _send_lines(hass, reader, "1-0:72.7.0(000.0*V)", *power_lines)
            assert float(hass.states.get(voltage).state) == 0
            assert float(hass.states.get(imported).state) == pytest.approx(0.123)
            assert float(hass.states.get(exported).state) == 0

            reader.connection_lost(None)
            reader = await _connect(connections)
            await _send_lines(hass, reader, "1-0:72.7.0(230.0*V)")
            assert hass.states.is_state(imported, STATE_UNKNOWN)
            assert hass.states.is_state(exported, STATE_UNKNOWN)

    asyncio.run(scenario())


@pytest.mark.parametrize("reader_path", ["serial", "tcp", "rfxtrx_serial", "rfxtrx_tcp"])
def test_verified_zero_calculated_current_lifecycle(tmp_path: Path, reader_path: str) -> None:
    """Verify the three published zero estimates, recovery and registry identity."""

    async def scenario() -> None:
        """Use actual reader framing, while source entities remain disabled."""
        async with _meter(tmp_path, reader_path=reader_path) as (hass, entry, connections):
            reader = await _connect(connections)
            registry = er.async_get(hass)
            originals: dict[int, er.RegistryEntry] = {}
            meter_code = ("E0054" + "0" * 12).encode("ascii").hex()

            async def send(
                voltages: tuple[int, int, int], *, missing_current: int | None = None,
                known: bool = True,
            ) -> None:
                """Deliver independent voltage, current and directional power."""
                lines = [f"0-0:96.1.1({meter_code})"] if known else []
                for phase, voltage in enumerate(voltages, 1):
                    lines.append(f"1-0:{20 * phase + 12}.7.0({voltage:03d}.0*V)")
                    if phase != missing_current:
                        lines.append(f"1-0:{20 * phase + 11}.7.0({'003' if voltage else '000'}*A)")
                    power = "00.690" if voltage else "00.000"
                    lines.extend((
                        f"1-0:{20 * phase + 1}.7.0({power}*kW)",
                        f"1-0:{20 * phase + 2}.7.0(00.000*kW)",
                    ))
                body = "\r\n".join(["/TEST", "", *lines, "!"])
                payload = f"{body}{TelegramParser.crc16(body):04X}\r\n".encode()
                if reader_path.startswith("rfxtrx"):
                    # RFXtrx frames have a one-byte length. The released reader
                    # forwards each fragment to the same DSMR stream parser.
                    for offset in range(0, len(payload), 252):
                        chunk = payload[offset:offset + 252]
                        reader.data_received(bytes((len(chunk) + 3, 0x62, 0x01, 0)) + chunk)
                else:
                    reader.data_received(payload)
                await hass.async_block_till_done()

            def assert_values(expected: tuple[int | None, int | None, int | None]) -> None:
                """Assert published state and stable registry identity."""
                for phase, value in enumerate(expected, 1):
                    original = originals[phase]
                    registered = registry.async_get(original.entity_id)
                    assert registered is not None
                    assert registered.id == original.id
                    assert registered.unique_id == original.unique_id
                    assert registered.device_id == original.device_id
                    state = hass.states.get(original.entity_id)
                    assert state is not None
                    if value is None:
                        assert state.state == STATE_UNAVAILABLE
                    else:
                        assert float(state.state) == pytest.approx(value)
                        assert state.attributes["unit_of_measurement"] == "A"
                        assert state.attributes["device_class"] == SensorDeviceClass.CURRENT

            await send((230, 0, 0))
            for phase in (1, 2, 3):
                entity_id = _entity_id(hass, f"calculated_current_l{phase}")
                assert entity_id is not None
                original = registry.async_get(entity_id)
                assert original is not None
                originals[phase] = original
                assert original.disabled_by is er.RegistryEntryDisabler.INTEGRATION
                registry.async_update_entity(entity_id, disabled_by=None)
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await send((230, 0, 0))
            assert_values((3, 0, 0))
            _assert_voltage_sensors_disabled(hass)
            await send((230, 230, 0))
            assert_values((3, 3, 0))
            await send((230, 230, 230))
            assert_values((3, 3, 3))
            for phase in (1, 2, 3):
                voltages = tuple(0 if index == phase else 230 for index in (1, 2, 3))
                expected = tuple(0 if index == phase else 3 for index in (1, 2, 3))
                await send(voltages)
                assert_values(expected)
                await send(voltages, missing_current=phase)
                assert_values(tuple(None if index == phase else 3 for index in (1, 2, 3)))
                await send(voltages)
                assert_values(expected)
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert_values((None, None, None))
            await send((0, 0, 0))
            assert_values((0, 0, 0))
            await send((0, 0, 0), known=False)
            assert_values((None, None, None))
            await send((0, 0, 0))
            assert_values((0, 0, 0))
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await send((0, 230, 0))
            assert_values((0, 3, 0))
            assert len([
                item for item in er.async_entries_for_config_entry(registry, entry.entry_id)
                if item.unique_id in {original.unique_id for original in originals.values()}
            ]) == 3

    asyncio.run(scenario())


def test_verified_zero_calculated_current_throttling(tmp_path: Path) -> None:
    """Keep normal throttling and invalidate a reconnect without measurements."""

    async def scenario() -> None:
        """Publish the zero convention only at the accepted snapshot boundary."""
        async with _meter(tmp_path, interval=3600) as (hass, entry, connections):
            reader = await _connect(connections)
            registry = er.async_get(hass)
            identifier = f"0-0:96.1.1({('E0054' + '0' * 12).encode('ascii').hex()})"
            zero = (
                identifier, "1-0:72.7.0(000.0*V)", "1-0:71.7.0(000*A)",
                "1-0:61.7.0(00.000*kW)", "1-0:62.7.0(00.000*kW)",
            )
            positive = (
                identifier, "1-0:72.7.0(230.0*V)", "1-0:71.7.0(003*A)",
                "1-0:61.7.0(00.690*kW)", "1-0:62.7.0(00.000*kW)",
            )
            await _send_lines(hass, reader, *zero)
            entity_id = _entity_id(hass, "calculated_current_l3")
            assert entity_id is not None
            registry.async_update_entity(entity_id, disabled_by=None)
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await _send_lines(hass, reader, *zero)
            assert float(hass.states.get(entity_id).state) == 0
            await _send_lines(hass, reader, *positive)
            assert float(hass.states.get(entity_id).state) == 0

            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, *positive)
            assert float(hass.states.get(entity_id).state) == 3
            await _send_lines(hass, reader, *zero)
            assert float(hass.states.get(entity_id).state) == 3

            reader.connection_lost(None)
            reader = await _connect(connections)
            await _send_lines(hass, reader, *zero)
            assert float(hass.states.get(entity_id).state) == 0

    asyncio.run(scenario())


def test_native_total_resolution_registry_lifecycle(tmp_path: Path) -> None:
    """Keep actual registry suggestions and user preferences through recovery."""

    async def scenario() -> None:
        """Use the accepted reader snapshots and persisted registry options."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            registry = er.async_get(hass)
            identifier = f"0-0:96.1.1({('E0054' + '0' * 12).encode('ascii').hex()})"
            keys = (
                "instantaneous_current_total",
                "instantaneous_current_import_total",
                "instantaneous_current_export_total",
            )

            async def send(current: str = "003", *, identified: bool = True) -> None:
                """Send three complete phases with opposite flow on L2."""
                lines = [identifier] if identified else []
                for phase, amps in enumerate((current, "005", "002"), 1):
                    lines.extend((
                        f"1-0:{20 * phase + 12}.7.0(230.0*V)",
                        f"1-0:{20 * phase + 11}.7.0({amps}*A)",
                        f"1-0:{20 * phase + 1}.7.0({'00.000' if phase == 2 else '00.460'}*kW)",
                        f"1-0:{20 * phase + 2}.7.0({'01.150' if phase == 2 else '00.000'}*kW)",
                    ))
                await _send_lines(hass, reader, *lines)

            await send(identified=False)
            originals: dict[str, er.RegistryEntry] = {}
            for key in keys:
                entity_id = _entity_id(hass, key)
                assert entity_id is not None
                original = registry.async_get(entity_id)
                assert original is not None
                originals[key] = original
                registry.async_update_entity(entity_id, disabled_by=None)
            custom = originals[keys[1]].entity_id
            registry.async_update_entity_options(custom, "sensor", {"display_precision": 2})
            registry.async_update_entity_options(custom, DOMAIN, {"unrelated": "keep"})
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)

            def assert_precision(precision: int, values: tuple[float, ...]) -> None:
                """Check the actual registered suggestion and unrounded native values."""
                for key, value in zip(keys, values, strict=True):
                    original = originals[key]
                    registered = registry.async_get(original.entity_id)
                    assert registered is not None
                    assert registered.id == original.id
                    assert registered.unique_id == original.unique_id
                    assert registered.device_id == original.device_id
                    assert registered.options["sensor"]["suggested_display_precision"] == precision
                    (entity,) = (
                        platform.entities[original.entity_id]
                        for platform in entity_platform.async_get_platforms(hass, DOMAIN)
                        if original.entity_id in platform.entities
                    )
                    assert entity.suggested_display_precision == precision
                    assert type(entity.native_value) is (int if precision == 0 else float)
                    assert entity.native_value == pytest.approx(value)
                    assert float(hass.states.get(original.entity_id).state) == pytest.approx(value)
                assert registry.async_get(custom).options["sensor"]["display_precision"] == 2
                assert registry.async_get(custom).options[DOMAIN]["unrelated"] == "keep"

            await send(identified=False)
            assert_precision(3, (10, 5, 5))
            await send()
            assert_precision(0, (10, 5, 5))
            await send(identified=False)
            assert_precision(0, (10, 5, 5))
            reader.connection_lost(None)
            reader = await _connect(connections)
            for original in originals.values():
                assert hass.states.is_state(original.entity_id, STATE_UNAVAILABLE)
            await send()
            assert_precision(0, (10, 5, 5))
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            # The prior setup saved "whole". The fresh setup must reset it
            # before an unidentified first telegram is accepted.
            for original in originals.values():
                registered = registry.async_get(original.entity_id)
                assert registered.options[DOMAIN]["native_current_resolution"] == "unknown"
            await send(identified=False)
            assert_precision(3, (10, 5, 5))
            await send()
            assert_precision(0, (10, 5, 5))
            for original in originals.values():
                registered = registry.async_get(original.entity_id)
                assert registered.options[DOMAIN]["native_current_resolution"] == "whole"

            # Repeated unchanged evidence must not mutate registry entries.
            stable_entries = {
                key: registry.async_get(original.entity_id)
                for key, original in originals.items()
            }
            await send()
            assert_precision(0, (10, 5, 5))
            for key, original in originals.items():
                assert registry.async_get(original.entity_id) is stable_entries[key]

            await send("003.1254")
            assert_precision(3, (10.1254, 5.1254, 5))
            await send()
            assert_precision(3, (10, 5, 5))
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            await send()
            assert_precision(3, (10, 5, 5))
            for original in originals.values():
                registered = registry.async_get(original.entity_id)
                assert registered.options[DOMAIN]["native_current_resolution"] == "decimal_required"

    asyncio.run(scenario())


def test_phase_voltage_precision_registry_lifecycle(tmp_path: Path) -> None:
    """Check actual stored HA suggestions, identity and preferences through reload."""

    async def scenario() -> None:
        """Exercise mixed phases using the accepted telegram/registry lifecycle."""
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            registry = er.async_get(hass)
            keys = tuple(f"instantaneous_voltage_l{phase}" for phase in (1, 2, 3))

            async def send(values: tuple[str | None, ...]) -> None:
                """Send explicit voltage objects without fabricating missing ones."""
                lines = [
                    f"1-0:{20 * phase + 12}.7.0({value}*V)"
                    for phase, value in enumerate(values, 1)
                    if value is not None
                ]
                await _send_lines(hass, reader, *lines, "1-0:1.7.0(00.001*kW)")

            # Initial zeros must be discoverable without enabling diagnostics.
            await send(("000.0", "230.5", "000.0"))
            originals: dict[str, er.RegistryEntry] = {}
            for key in keys:
                entity_id = _entity_id(hass, key)
                assert entity_id is not None
                original = registry.async_get(entity_id)
                assert original is not None
                assert original.disabled_by == er.RegistryEntryDisabler.INTEGRATION
                assert original.entity_category == EntityCategory.DIAGNOSTIC
                originals[key] = original
                registry.async_update_entity(entity_id, disabled_by=None)

            custom = originals[keys[1]].entity_id
            registry.async_update_entity_options(custom, "sensor", {"display_precision": 2})
            options = dict(registry.async_get(custom).options.get(DOMAIN, {}))
            options["unrelated"] = "keep"
            registry.async_update_entity_options(custom, DOMAIN, options)
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)

            def assert_precision(
                precisions: tuple[int, ...], values: tuple[float | None, ...]
            ) -> None:
                """Inspect both registered suggestion and unchanged native data."""
                for key, precision, value in zip(keys, precisions, values, strict=True):
                    original = originals[key]
                    registered = registry.async_get(original.entity_id)
                    assert registered is not None
                    assert registered.id == original.id
                    assert registered.unique_id == original.unique_id
                    assert registered.device_id == original.device_id
                    assert registered.entity_category == original.entity_category
                    assert registered.options["sensor"]["suggested_display_precision"] == precision
                    assert registered.options[DOMAIN]["phase_voltage_precision"] == precision
                    (entity,) = (
                        platform.entities[original.entity_id]
                        for platform in entity_platform.async_get_platforms(hass, DOMAIN)
                        if original.entity_id in platform.entities
                    )
                    assert isinstance(entity, sensor.DSMRPhaseVoltageSensor)
                    assert entity.suggested_display_precision == precision
                    assert entity.native_value == value
                    if value is not None:
                        assert float(hass.states.get(original.entity_id).state) == value
                    assert entity.native_unit_of_measurement == "V"
                    assert entity.state_class is SensorStateClass.MEASUREMENT
                assert registry.async_get(custom).options["sensor"]["display_precision"] == 2
                assert registry.async_get(custom).options[DOMAIN]["unrelated"] == "keep"

            await send(("000.0", "230.5", "000.0"))
            assert_precision((0, 1, 0), (0, 230.5, 0))
            await send(("230.5", "000.0", "231.2"))
            assert_precision((1, 0, 1), (230.5, 0, 231.2))
            await send(("000.0", "231.2", "000.0"))
            assert_precision((0, 1, 0), (0, 231.2, 0))
            stable_entries = {
                key: registry.async_get(original.entity_id)
                for key, original in originals.items()
            }
            await send(("000.0", "230.0", "000.0"))
            assert_precision((0, 1, 0), (0, 230, 0))
            for key, original in originals.items():
                assert registry.async_get(original.entity_id) is stable_entries[key]
            await send((None, "000.0", "231.2"))
            assert_precision((1, 0, 1), (None, 0, 231.2))
            reader.connection_lost(None)
            reader = await _connect(connections)
            for original in originals.values():
                assert hass.states.is_state(original.entity_id, STATE_UNAVAILABLE)
            await send(("231.2", "000.0", "230.5"))
            assert_precision((1, 0, 1), (231.2, 0, 230.5))
            assert await hass.config_entries.async_reload(entry.entry_id)
            reader = await _connect(connections)
            for original in originals.values():
                assert registry.async_get(original.entity_id).options[DOMAIN]["phase_voltage_precision"] == 1
            await send(("000.0", "231.2", "000.0"))
            assert_precision((0, 1, 0), (0, 231.2, 0))
            await send(("231.2", "000.0", "230.5"))
            assert_precision((1, 0, 1), (231.2, 0, 230.5))

    asyncio.run(scenario())


def _activity_lines(*, idle: bool = False) -> tuple[str, ...]:
    """Build complete synthetic activity evidence, including identified zero L3."""
    identifier = ("E0054" + "0" * 12).encode("ascii").hex()
    lines = [f"0-0:96.1.1({identifier})"]
    for phase, voltage, current, power in (
        (1, "230.0", "000" if idle else "001", "00.000" if idle else "00.230"),
        (2, "229.0", "000", "00.000" if idle else "00.067"),
        (3, "000.0", "000", "00.000"),
    ):
        lines.extend((
            f"1-0:{20 * phase + 12}.7.0({voltage}*V)",
            f"1-0:{20 * phase + 11}.7.0({current}*A)",
            f"1-0:{20 * phase + 1}.7.0({power}*kW)",
            f"1-0:{20 * phase + 2}.7.0(00.000*kW)",
        ))
    return tuple(lines)


@pytest.mark.parametrize("reader_path", ["serial", "tcp", "rfxtrx_serial", "rfxtrx_tcp"])
def test_current_activity_phase_count_lifecycle(tmp_path: Path, reader_path: str) -> None:
    """Publish complete counts without requiring enabled measurement entities."""

    async def scenario() -> None:
        """Exercise late discovery, invalidation, recovery and registry identity."""
        async with _meter(tmp_path, reader_path=reader_path) as (hass, entry, connections):
            reader = await _connect(connections)
            key = "current_activity_phase_count"

            async def send(*lines: str) -> None:
                """Deliver the same telegram over the configured reader framing."""
                if not reader_path.startswith("rfxtrx"):
                    await _send_lines(hass, reader, *lines)
                    return
                body = "\r\n".join(["/TEST", "", *lines, "!"])
                payload = f"{body}{TelegramParser.crc16(body):04X}\r\n".encode()
                for offset in range(0, len(payload), 252):
                    chunk = payload[offset:offset + 252]
                    reader.data_received(bytes((len(chunk) + 3, 0x62, 0x01, 0)) + chunk)
                await hass.async_block_till_done()

            await send("1-0:1.7.0(00.000*kW)", "1-0:51.7.0(000*A)")
            assert _entity_id(hass, key) is None
            await send(*_activity_lines())
            original = _assert_identity(hass, entry.entry_id, key)
            measured = _entity_id(hass, "current_carrying_phase_count")
            assert measured is not None
            assert hass.states.is_state(measured, "1")
            assert hass.states.is_state(original.entity_id, "2")
            registry = er.async_get(hass)
            for source_key in ("instantaneous_current_l2", "calculated_current_l2"):
                source_id = _entity_id(hass, source_key)
                assert source_id is not None
                assert registry.async_get(source_id).disabled_by is not None
            registry.async_update_entity(original.entity_id, name="Custom activity")
            await send("1-0:31.7.0(001*A)")
            assert hass.states.is_state(original.entity_id, STATE_UNAVAILABLE)
            await send(*_activity_lines(idle=True))
            assert hass.states.is_state(original.entity_id, "0")
            assert hass.states.is_state(measured, "0")
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(original.entity_id, STATE_UNAVAILABLE)
            await send(*_activity_lines())
            assert hass.states.is_state(original.entity_id, "2")
            old_task = entry.runtime_data.task
            assert await hass.config_entries.async_reload(entry.entry_id)
            assert old_task is not None and old_task.done()
            reader = await _connect(connections)
            await send(*_activity_lines())
            current = _assert_identity(hass, entry.entry_id, key)
            assert current.id == original.id and current.device_id == original.device_id
            assert current.entity_id == original.entity_id
            assert current.name == "Custom activity"
            assert hass.states.is_state(current.entity_id, "2")
            assert hass.states.is_state(measured, "1")

    asyncio.run(scenario())


def test_current_activity_phase_count_throttling(tmp_path: Path) -> None:
    """Keep normal throttling and invalidate immediately on disconnect."""

    async def scenario() -> None:
        """Apply the next accepted reconnect snapshot independently of the interval."""
        async with _meter(tmp_path, interval=3600) as (hass, entry, connections):
            reader = await _connect(connections)
            await _send_lines(hass, reader, *_activity_lines())
            registered = _assert_identity(hass, entry.entry_id, "current_activity_phase_count")
            assert hass.states.is_state(registered.entity_id, "2")
            await _send_lines(hass, reader, *_activity_lines(idle=True))
            assert hass.states.is_state(registered.entity_id, "2")
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(registered.entity_id, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, *_activity_lines(idle=True))
            assert hass.states.is_state(registered.entity_id, "0")

    asyncio.run(scenario())


def test_current_activity_phase_count_entry_isolation(tmp_path: Path) -> None:
    """Keep live activity and registry preferences independent across entries."""

    async def scenario() -> None:
        """Combine a hybrid meter with a separate native-only meter."""
        async with _meter(tmp_path) as (hass, first, connections):
            first_reader = await _connect(connections)
            await _send_lines(hass, first_reader, *_activity_lines())
            key = "current_activity_phase_count"
            first_registration = _assert_identity(hass, first.entry_id, key)
            second = _new_meter_entry("4", 0, None, serial_id="test-meter-second")
            await hass.config_entries.async_add(second)
            try:
                assert second.state is ConfigEntryState.LOADED
                second_reader = await _connect(connections)
                await _send_lines(
                    hass, second_reader,
                    "1-0:31.7.0(001*A)", "1-0:51.7.0(002*A)", "1-0:71.7.0(003*A)",
                )
                registry = er.async_get(hass)
                second_id = registry.async_get_entity_id(
                    "sensor", DOMAIN, f"test-meter-second_{key}"
                )
                assert second_id is not None
                second_registration = registry.async_get(second_id)
                assert second_registration is not None
                assert second_registration.config_entry_id == second.entry_id
                assert second_registration.device_id != first_registration.device_id
                assert hass.states.is_state(second_id, "3")
                assert hass.states.is_state(first_registration.entity_id, "2")
                await _send_lines(hass, first_reader, *_activity_lines(idle=True))
                assert hass.states.is_state(first_registration.entity_id, "0")
                assert hass.states.is_state(second_id, "3")
                assert await hass.config_entries.async_unload(second.entry_id)
                registry.async_update_entity(
                    second_id, disabled_by=er.RegistryEntryDisabler.USER
                )
                assert await hass.config_entries.async_setup(second.entry_id)
                second_reader = await _connect(connections)
                await _send_lines(
                    hass, second_reader,
                    "1-0:31.7.0(000*A)", "1-0:51.7.0(000*A)", "1-0:71.7.0(000*A)",
                )
                reloaded = registry.async_get(second_id)
                assert reloaded is not None and reloaded.id == second_registration.id
                assert reloaded.disabled_by is er.RegistryEntryDisabler.USER
                assert hass.states.get(second_id) is None
                assert hass.states.is_state(first_registration.entity_id, "0")
            finally:
                if second.state is ConfigEntryState.LOADED:
                    assert await hass.config_entries.async_unload(second.entry_id)

    asyncio.run(scenario())


def test_apparent_power_entry_lifecycle(tmp_path: Path) -> None:
    """Discover VA late, update despite disabled sources, recover and retain identity."""
    async def scenario() -> None:
        async with _meter(tmp_path) as (hass, entry, connections):
            reader = await _connect(connections)
            key = "apparent_power_total"
            await _send_lines(hass, reader, "1-0:31.7.0(001*A)", "1-0:32.7.0(230.0*V)")
            assert _entity_id(hass, key) is None
            await _send_lines(hass, reader, *_activity_lines())
            registry = er.async_get(hass)
            entity_id = _entity_id(hass, key)
            assert entity_id is not None
            original = registry.async_get(entity_id)
            assert original is not None
            assert original.unique_id == f"{METER}_{key}"
            assert float(hass.states.get(entity_id).state) == 230
            for source in ("instantaneous_current_l1", "instantaneous_voltage_l1"):
                assert registry.async_get(_entity_id(hass, source)).disabled_by is not None
            registry.async_update_entity(entity_id, name="Custom VA")
            await _send_lines(hass, reader, "1-0:31.7.0(001*A)")
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, *_activity_lines(idle=True))
            assert float(hass.states.get(entity_id).state) == 0
            reader.connection_lost(None)
            reader = await _connect(connections)
            assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
            await _send_lines(hass, reader, *_activity_lines())
            assert float(hass.states.get(entity_id).state) == 230
            old_task = entry.runtime_data.task
            assert await hass.config_entries.async_reload(entry.entry_id)
            assert old_task is not None and old_task.done()
            reader = await _connect(connections)
            await _send_lines(hass, reader, *_activity_lines())
            current = registry.async_get(entity_id)
            assert current.id == original.id and current.device_id == original.device_id
            assert current.name == "Custom VA"
            assert float(hass.states.get(entity_id).state) == 230
            # An independently configured meter must not borrow this one's evidence.
            second = _new_meter_entry("5", 0, None, serial_id="test-meter-va-second")
            await hass.config_entries.async_add(second)
            try:
                second_reader = await _connect(connections)
                await _send_lines(hass, second_reader, "1-0:31.7.0(002*A)")
                assert registry.async_get_entity_id(
                    "sensor", DOMAIN, f"test-meter-va-second_{key}"
                ) is None
                assert float(hass.states.get(entity_id).state) == 230
            finally:
                await hass.config_entries.async_remove(second.entry_id)

    asyncio.run(scenario())
