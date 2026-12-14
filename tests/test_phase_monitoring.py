"""Exercise native-current monitoring across every supported parser profile."""

from types import SimpleNamespace

import pytest
from dsmr import DsmrState
from dsmr.binary_sensor import CurrentWarning, PreWarning
from dsmr.load_sensor import LoadSensor
from dsmr.phase_monitoring import complete_topology, phase_samples
from dsmr.physical_connection import configured_connection
from dsmr.pre_warning import headroom, phase_load, pre_warning
from dsmr.sensor import DSMRConfiguredSensor, DSMRVersionSensor
from dsmr_parser.dsmr_versions import DSMR_VERSIONS as PARSER_VERSIONS
from dsmr_parser.parsers import TelegramParser


@pytest.mark.parametrize(
    ("version", "has_current", "limits"),
    [
        ("2.2", False, (30, 35)),
        ("4", True, (30, 35)),
        ("5", True, (30, 35)),
        ("5B", True, (25, 25)),
        ("5L", True, (30, 35)),
        ("5S", True, (30, 35)),
        ("Q3D", False, (30, 35)),
        ("5EONHU", True, (25, 35)),
    ],
)
def test_configured_profile(
    version: str, has_current: bool, limits: tuple[int, int]
) -> None:
    """Verify actual parser capability; never substitute directional power."""
    spec = dict(PARSER_VERSIONS[version][0])
    if spec.get("general_global_cipher"):
        spec["general_global_cipher"] = False
    body = "\r\n".join(
        [
            "/TEST", "",
            "1-0:31.7.0(000*A)", "1-0:51.7.0(040*A)",
            "1-0:71.7.0(026*A)", "1-0:31.4.0(025*A)",
            "1-0:51.4.0(035*A)", "1-0:71.4.0(040*A)",
            "1-0:21.7.0(00.100*kW)", "1-0:41.7.0(00.100*kW)",
            "1-0:61.7.0(00.100*kW)", "1-0:32.7.0(230.0*V)",
            "1-0:52.7.0(230.0*V)", "1-0:72.7.0(230.0*V)", "!",
        ]
    )
    checksum = f"{TelegramParser.crc16(body):04X}" if spec["checksum_support"] else ""
    telegram = TelegramParser(spec).parse(f"{body}{checksum}\r\n")
    entry = SimpleNamespace(
        data={"dsmr_version": version, "serial_id": "test-meter"},
        runtime_data=DsmrState(
            observed_phases={2},
            physical_connection=configured_connection({
                "physical_connection": {
                    "ratings": {"L1": 30, "L3": 35}, "source": "user_configured"
                }
            }),
        ),
    )
    samples = phase_samples(entry, telegram)
    assert not complete_topology(entry)  # positive evidence on excluded L2
    assert tuple(samples) == (1, 3)
    assert tuple(sample.limit for sample in samples.values()) == limits
    assert samples[1].current == (0 if has_current else None)
    assert samples[3].current == (26 if has_current else None)
    assert phase_load(samples[1]) == (0 if has_current else None)
    assert headroom(samples[1]) == (limits[0] if has_current else None)
    assert samples[3].exceeded is (26 > limits[1] if has_current else None)
    # Exercise the actual binary entity as well as the shared sampler.
    for phase in (1, 3):
        warning = CurrentWarning(entry, phase)
        warning.update_samples(samples, complete_topology(entry))
        expected = (phase == 3 and version == "5B") if has_current else None
        assert warning.is_on is expected
        assert warning.available is has_current
        assert warning.extra_state_attributes["current_limit"] == samples[phase].limit
    aggregate = CurrentWarning(entry, None)
    aggregate.update_samples(samples, complete_topology(entry))
    assert aggregate.is_on is (True if version == "5B" else None)
    assert aggregate.available is (version == "5B")
    assert aggregate.extra_state_attributes["aggregate_exceeded"] is None
    # Actual load and pre-warning entities consume the same profile-specific data.
    expected_states = {1: False if has_current else None, 3: (26 / limits[1] >= 0.8 if has_current else None)}
    for phase, limit in zip((1, 3), limits, strict=True):
        load = LoadSensor(entry, "phase_load", phase)
        remaining = LoadSensor(entry, "available_current", phase)
        early = PreWarning(entry, phase)
        load.update_samples(samples, False)
        remaining.update_samples(samples, False)
        early._update_warning(samples, expected_states, (80, 5), False)
        expected_current = 0 if phase == 1 else 26
        assert load.native_value == (expected_current / limit * 100 if has_current else None)
        assert remaining.native_value == (max(0, limit - expected_current) if has_current else None)
        assert remaining.suggested_display_precision == 0
        assert load.suggested_display_precision == 1
        assert pre_warning(phase_load(samples[phase]), None, 80, 5) is expected_states[phase]
        assert early.is_on is expected_states[phase]
        assert early.available is load.available is remaining.available is has_current
        assert early.extra_state_attributes["current_limit"] == limit
        assert early.extra_state_attributes["activation_threshold"] == 80
        assert early.extra_state_attributes["reset_threshold"] == 75
    highest = LoadSensor(entry, "highest_loaded_phase", None)
    highest.update_samples(samples, False)
    assert not highest.available
    early_all = PreWarning(entry, None)
    early_all._update_warning(samples, expected_states, (80, 5), False)
    assert early_all.is_on is (True if version == "5B" else None)
    assert entry.runtime_data.observed_phases == {2}
    disconnected = phase_samples(entry, None)
    assert tuple(sample.limit for sample in disconnected.values()) == (30, 35)
    assert all(sample.current is None and sample.exceeded is None for sample in disconnected.values())
    assert all(sample.source == "user_configured" for sample in disconnected.values())


@pytest.mark.parametrize("invalid", [True, -1, float("inf"), float("nan"), "invalid", None])
def test_invalid_measured_current(invalid: object) -> None:
    """Reject malformed readings without discarding the configured rating."""
    telegram = SimpleNamespace(
        INSTANTANEOUS_CURRENT_L1=SimpleNamespace(value=invalid, unit="A")
    )
    entry = SimpleNamespace(
        data={"dsmr_version": "5"},
        runtime_data=DsmrState(
            observed_phases=set(),
            physical_connection=configured_connection({
                "physical_connection": {
                    "ratings": {"L1": 25}, "source": "mijn_liander_confirmed"
                }
            }),
        ),
    )
    sample = phase_samples(entry, telegram)[1]
    assert sample.current is None and sample.limit == 25
    assert phase_load(sample) is None and headroom(sample) is None
    assert sample.exceeded is None


def test_confirmed_topology_and_contradiction() -> None:
    """Completeness requires confirmed labels without contradictory evidence."""
    entry = SimpleNamespace(
        runtime_data=DsmrState(
            observed_phases=set(),
            physical_connection=configured_connection({
                "physical_connection": {
                    "ratings": {"L2": 35}, "source": "user_configured"
                }
            }),
        ),
    )
    assert complete_topology(entry)
    entry.runtime_data.observed_phases.add(2)
    assert complete_topology(entry)
    entry.runtime_data.observed_phases.add(1)
    assert not complete_topology(entry)
    entry.runtime_data.physical_connection = None
    assert not complete_topology(entry)
    entry.runtime_data.observed_phases.add(3)
    assert complete_topology(entry)


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        ("2.2", None), ("4", "5.0"), ("5", "5.0"), ("5B", None),
        ("5L", "5.0"), ("5S", "5.0"), ("Q3D", None), ("5EONHU", None),
    ],
)
def test_protocol_version_parser_profiles(profile: str, expected: str | None) -> None:
    """Verify which released parser maps expose the recognized version register."""
    spec = dict(PARSER_VERSIONS[profile][0])
    if spec.get("general_global_cipher"):
        spec["general_global_cipher"] = False
    body = "\r\n".join(["/TEST", "", "1-3:0.2.8(50)", "1-0:1.7.0(00.100*kW)", "!"])
    checksum = f"{TelegramParser.crc16(body):04X}" if spec["checksum_support"] else ""
    telegram = TelegramParser(spec).parse(f"{body}{checksum}\r\n")
    entry = SimpleNamespace(data={"serial_id": "test-meter", "dsmr_version": profile})
    detected = DSMRVersionSensor(entry, telegram)
    configured = DSMRConfiguredSensor(entry)
    assert detected.native_value == expected
    assert detected.available is (expected is not None)
    assert configured.native_value == profile and configured.available
