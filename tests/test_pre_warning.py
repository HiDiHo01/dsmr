"""Exercise the early-warning thresholds and load arithmetic."""


def test_pre_warning_boundaries_and_reset() -> None:
    from dsmr.phase_monitoring import PhaseSample
    from dsmr.pre_warning import headroom, phase_load, pre_warning, thresholds

    previous = None
    for current, expected in [
        (15, False),
        (20, True),
        (19, True),
        (18.75, True),
        (18.74, False),
        (26, True),
        (None, None),
        (19, False),
    ]:
        phase = PhaseSample(current, 25, "meter_supervision")
        previous = pre_warning(phase_load(phase), previous, 80, 5)
        assert previous is expected
        assert headroom(phase) == (None if current is None else max(0, 25 - current))
    assert thresholds("80", "0") == (80, 0)
    for args in [(0, 0), (101, 1), (80, 80), (80, -1), (True, 0), (80, "nan")]:
        assert thresholds(*args) is None


def test_network_meter_load_discovery_and_reconnect(tmp_path):
    """Use the network setup reader and HA dispatcher with a synthetic Belgian meter."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import patch

    from dsmr import DsmrState, binary_sensor
    from dsmr.config_flow import DSMRConnection
    from dsmr.const import DSMR_PROTOCOL, EVENT_TELEGRAM
    from dsmr.load_sensor import setup_load_sensors
    from dsmr_parser.parsers import TelegramParser
    from homeassistant import bootstrap, loader
    from homeassistant.config_entries import ConfigEntries
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.dispatcher import async_dispatcher_send

    async def scenario():
        hass = HomeAssistant(str(tmp_path))
        loader.async_setup(hass)
        hass.config.skip_pip = True
        hass.config_entries = ConfigEntries(hass, {})
        try:
            assert await bootstrap.async_load_base_functionality(hass)
            body = "\r\n".join(
                (
                    "/TEST5",
                    "",
                    "0-0:96.1.1(54455354)",
                    "1-0:31.4.0(025*A)",
                    "1-0:31.7.0(020*A)",
                    "1-0:51.7.0(005*A)",
                    "1-0:71.7.0(002*A)",
                    "!",
                )
            )
            frame = f"{body}{TelegramParser.crc16(body):04X}\r\n".encode()

            async def serve(reader, writer):
                await asyncio.sleep(0.01)
                writer.write(frame)
                await writer.drain()
                await reader.read()
                writer.close()
                await writer.wait_closed()

            async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                meter = DSMRConnection("127.0.0.1", port, "5B", DSMR_PROTOCOL)
                assert await asyncio.wait_for(meter.validate_connect(hass), 5)
                assert meter.equipment_identifier() == "54455354"
            entry = SimpleNamespace(
                entry_id="synthetic",
                data={"serial_id": "synthetic", "dsmr_version": "5B"},
                runtime_data=DsmrState(observed_phases={1, 2, 3}),
                options={},
                async_on_unload=lambda remove: None,
            )
            entities = []
            setup_load_sensors(hass, entry, entities.extend)
            await binary_sensor.async_setup_entry(hass, entry, entities.extend)
            assert not entities
            signal = EVENT_TELEGRAM.format(entry.entry_id)
            async_dispatcher_send(hass, signal, meter._telegram)
            by_key = {entity.translation_key: entity for entity in entities}
            assert by_key["phase_load_l1"].native_value == 80
            assert by_key["available_current_l1"].native_value == 5
            assert by_key["highest_loaded_phase"].native_value == "L1"
            assert by_key["current_limit_pre_warning"].is_on
            assert not by_key["current_limit_exceeded"].is_on
            async_dispatcher_send(hass, signal, None)
            assert all(not entity.available for entity in entities)
            async_dispatcher_send(hass, signal, meter._telegram)
            assert all(entity.available for entity in entities)
            assert len(entities) == len(by_key)
            assert by_key["phase_load_l1"].native_value == 80
        finally:
            await hass.async_stop(force=True)

    with (
        patch("homeassistant.core._hass.hass", None),
        patch("homeassistant.helpers.frame._hass.hass", None),
    ):
        asyncio.run(scenario())
