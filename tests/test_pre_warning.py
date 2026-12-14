"""Exercise the early-warning thresholds and load arithmetic."""

from types import SimpleNamespace

import pytest
from dsmr.load_sensor import LoadSensor
from dsmr.phase_monitoring import PhaseSample
from dsmr.pre_warning import pre_warning, thresholds
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfElectricCurrent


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
            (connectivity,) = entities
            assert connectivity.translation_key == "p1_meter_connected"
            assert connectivity.available and not connectivity.is_on
            signal = EVENT_TELEGRAM.format(entry.entry_id)
            async_dispatcher_send(hass, signal, meter._telegram)
            by_key = {entity.translation_key: entity for entity in entities}
            assert by_key["phase_load_l1"].native_value == 80
            assert by_key["available_current_l1"].native_value == 5
            assert by_key["highest_loaded_phase"].native_value == "L1"
            assert by_key["current_limit_pre_warning"].is_on
            assert not by_key["current_limit_exceeded"].is_on
            async_dispatcher_send(hass, signal, None)
            assert all(
                not entity.available for entity in entities if entity is not connectivity
            )
            assert connectivity.available and not connectivity.is_on
            async_dispatcher_send(hass, signal, meter._telegram)
            assert all(entity.available for entity in entities)
            assert len(entities) == len(by_key)
            assert sum(entity is connectivity for entity in entities) == 1
            assert by_key["phase_load_l1"].native_value == 80
        finally:
            await hass.async_stop(force=True)

    with (
        patch("homeassistant.core._hass.hass", None),
        patch("homeassistant.helpers.frame._hass.hass", None),
    ):
        asyncio.run(scenario())


@pytest.mark.parametrize(
    ("activation", "band"),
    [(None, 5), (float("inf"), 5), ("invalid", 5), (80, True), (80, None),
     (80, float("inf")), (80, "invalid"), (80, 81)],
)
def test_invalid_pre_warning_options(activation: object, band: object) -> None:
    """Reject invalid or nonfinite activation and reset settings."""
    assert thresholds(activation, band) is None


@pytest.mark.parametrize("prior", [None, False, True])
def test_zero_hysteresis(prior: bool | None) -> None:
    """The activation and reset boundary coincide when hysteresis is zero."""
    assert pre_warning(80.0, prior, 80, 0) is True
    assert pre_warning(79.999, prior, 80, 0) is False
    assert pre_warning(None, prior, 80, 0) is None


@pytest.mark.parametrize(
    ("currents", "complete", "expected"),
    [
        ((0, 0, 0), True, "L1"),
        ((10, 20, 12.5), True, "L1"),
        ((9.9999, 20, 12.5), True, "L2"),
        ((10, 20.0001, 12.5), True, "L2"),
        ((10, 19, 13), True, "L3"),
        ((None, 20, 12.5), True, None),
        ((10, 20, 12.5), False, None),
    ],
)
def test_load_metadata_and_unrounded_ranking(
    currents: tuple[float | None, float | None, float | None],
    complete: bool,
    expected: str | None,
) -> None:
    """Rank unrounded relative loads, with stable phase order for exact ties."""
    entry = SimpleNamespace(data={"serial_id": "test-meter"}, entry_id="test-entry")
    samples = {
        phase: PhaseSample(current, limit, "user_configured")
        for phase, (current, limit) in reversed(list(enumerate(
            zip(currents, (20, 40, 25), strict=True), start=1
        )))
    }
    highest = LoadSensor(entry, "highest_loaded_phase", None)
    highest.update_samples(samples, complete)
    assert highest.native_value == expected
    assert highest.available is (expected is not None)
    assert highest.device_class is SensorDeviceClass.ENUM
    assert highest.options == ["L1", "L2", "L3"]
    assert highest.state_class is None
    assert highest.native_unit_of_measurement is None
    for phase, sample in samples.items():
        for key, unit, device_class, precision in (
            ("phase_load", "%", None, 1),
            ("available_current", UnitOfElectricCurrent.AMPERE, SensorDeviceClass.CURRENT, 0),
        ):
            entity = LoadSensor(entry, key, phase)
            entity.update_samples(samples, complete)
            assert entity.native_unit_of_measurement == unit
            assert entity.device_class is device_class
            assert entity.suggested_display_precision == precision
            assert entity.state_class is SensorStateClass.MEASUREMENT
            assert entity.entity_category is EntityCategory.DIAGNOSTIC
            assert entity.entity_registry_enabled_default and not entity.should_poll
            assert entity.unique_id == f"test-meter_{key}_l{phase}"
            assert entity.device_info == highest.device_info
            assert entity.available is (sample.current is not None)
            assert entity.extra_state_attributes["limit_source"] == "user_configured"
            if sample.current is not None:
                expected_value = (
                    sample.current / sample.limit * 100
                    if key == "phase_load" else max(0, sample.limit - sample.current)
                )
                assert entity.native_value == expected_value
