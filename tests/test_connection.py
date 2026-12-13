"""Distinguish live electronic supervision from physical fuse ratings."""

from decimal import InvalidOperation
from types import SimpleNamespace

import pytest
from dsmr.connection import supervision_limit
from dsmr.sensor import create_limit_entities
from dsmr.supervision_total import SupervisionMonitor
from dsmr_parser.dsmr_versions import DSMR_VERSIONS as PARSER_VERSIONS
from dsmr_parser.objects import Telegram
from dsmr_parser.parsers import TelegramParser
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfElectricCurrent


@pytest.mark.parametrize(
    "value", [999, 0, False, True, -1, "nan", float("inf"), "invalid", None]
)
def test_inactive_supervision(value: object) -> None:
    """Reject invalid or deactivated Belgian thresholds."""
    telegram = SimpleNamespace(FUSE_THRESHOLD_L1=SimpleNamespace(value=value, unit="A"))
    assert supervision_limit(telegram, "5B", 1) is None


@pytest.mark.parametrize("phase", [0, 4, -1, True, 1.0, "1"])
def test_invalid_phase(phase: object) -> None:
    """Never use a shared limit for an invalid phase index."""
    telegram = SimpleNamespace(FUSE_THRESHOLD_L1=SimpleNamespace(value=25, unit="A"))
    assert supervision_limit(telegram, "5B", phase) is None
    assert supervision_limit(telegram, "5EONHU", phase) is None


def test_meter_thresholds() -> None:
    """Keep distinct regional semantics, units and fractional native values."""
    telegram = SimpleNamespace(
        FUSE_THRESHOLD_L1=SimpleNamespace(value=25, unit="A"),
        FUSE_THRESHOLD_L2=SimpleNamespace(value=35.125, unit="A"),
        FUSE_THRESHOLD_L3=SimpleNamespace(value=40, unit="mA"),
    )
    assert supervision_limit(telegram, "5B", 2) == 25
    assert supervision_limit(telegram, "5EONHU", 2) == 35.125
    assert supervision_limit(telegram, "5EONHU", 3) is None
    assert supervision_limit(telegram, "5", 1) is None
    assert supervision_limit(None, "5B", 1) is None


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("2.2", (None, None, None)),
        ("4", (None, None, None)),
        ("5", (None, None, None)),
        ("5B", (25, 25, 25)),
        ("5L", (None, None, None)),
        ("5S", (None, None, None)),
        ("Q3D", (None, None, None)),
        ("5EONHU", (25, 35, 40)),
    ],
)
@pytest.mark.parametrize(
    "source", [None, "user_configured", "mijn_liander_confirmed"]
)
def test_supervision_parser_profiles(
    version: str,
    expected: tuple[int | None, int | None, int | None],
    source: str | None,
) -> None:
    """Keep meter register discovery independent of confirmed physical ratings."""
    specification = dict(PARSER_VERSIONS[version][0])
    # Decoded payload for the encrypted profile; transport is unchanged.
    if specification.get("general_global_cipher"):
        specification["general_global_cipher"] = False
    body = "\r\n".join(
        [
            "/TEST", "", "1-0:31.4.0(025*A)", "1-0:51.4.0(035*A)",
            "1-0:71.4.0(040*A)", "!",
        ]
    )
    checksum = f"{TelegramParser.crc16(body):04X}" if specification["checksum_support"] else ""
    telegram = TelegramParser(specification).parse(f"{body}{checksum}\r\n")
    assert tuple(supervision_limit(telegram, version, phase) for phase in (1, 2, 3)) == expected

    entry = SimpleNamespace(
        entry_id="synthetic-entry",
        data={"dsmr_version": version, "serial_id": "synthetic-meter"},
    )
    entry.options = (
        {
            "physical_connection": {
                "ratings": {"L1": 16.0, "L2": 20.0, "L3": 32.0},
                "source": source,
            }
        }
        if source is not None
        else {}
    )
    keys = {
        "5B": ("belgium_max_current_per_phase",),
        "5EONHU": ("fuse_threshold_l1", "fuse_threshold_l2", "fuse_threshold_l3"),
    }.get(version, ())
    entities = create_limit_entities(entry, telegram)
    assert tuple(entity.entity_description.key for entity in entities) == keys
    assert tuple(entity.native_value for entity in entities) == expected[:len(keys)]
    for entity in entities:
        key = entity.entity_description.key
        assert entity.unique_id == f"synthetic-meter_{key}"
        assert entity.device_info["identifiers"] == {("dsmr", "synthetic-meter")}
        assert entity.available
        assert entity.device_class is SensorDeviceClass.CURRENT
        assert entity.native_unit_of_measurement == UnitOfElectricCurrent.AMPERE
        assert entity.entity_category is EntityCategory.DIAGNOSTIC
        assert entity.state_class is SensorStateClass.MEASUREMENT
        assert not entity.entity_registry_enabled_default
        assert not entity.should_poll
        assert entity.suggested_display_precision == 0
        assert entity.extra_state_attributes == {"limit_source": "meter_supervision"}
    assert create_limit_entities(entry, telegram, known=set(keys)) == []
    assert create_limit_entities(entry, Telegram()) == []
    for entity in entities:
        entity.telegram = Telegram()
        assert entity.native_value is None
        assert not entity.available
        assert entity.extra_state_attributes == {"limit_source": None}

    # The electronic aggregate has the same capability boundary, even with
    # a confirmed physical configuration and evidence of all three phases.
    entry.runtime_data = SimpleNamespace(observed_phases={1, 2, 3})
    totals = []
    monitor = SupervisionMonitor(entry, totals.extend)
    monitor.update(telegram)
    if keys:
        assert len(totals) == 1
        assert totals[0].native_value == sum(value for value in expected if value is not None)
        assert totals[0].extra_state_attributes["limit_source"] == "meter_supervision"
        assert totals[0].unique_id == "synthetic-meter_supervision_current_total"
        monitor.update(Telegram())
        assert not totals[0].available
        monitor.update(None)
        assert not totals[0].available
        monitor.update(telegram)
        assert totals[0].available and len(totals) == 1
    else:
        assert not totals

    # Even explicitly supplied threshold attributes cannot authorize an
    # unsupported profile to register an equivalent or physical-fuse entity.
    if not keys:
        unexpected = SimpleNamespace(
            FUSE_THRESHOLD_L1=SimpleNamespace(value=25, unit="A"),
            FUSE_THRESHOLD_L2=SimpleNamespace(value=35, unit="A"),
            FUSE_THRESHOLD_L3=SimpleNamespace(value=40, unit="A"),
        )
        assert create_limit_entities(entry, unexpected) == []


@pytest.mark.parametrize(
    ("version", "raw", "expected", "precision"),
    [
        ("5B", 998, 998.0, 0),
        ("5B", 999, None, None),
        ("5B", 999.99, None, None),
        ("5B", 0, None, None),
        ("5EONHU", 35.125, 35.125, None),
        ("5EONHU", 999, 999.0, 0),
        ("5EONHU", float("inf"), None, None),
    ],
)
def test_supervision_entity_value_contract(
    version: str, raw: float, expected: float | None, precision: int | None
) -> None:
    """Preserve native precision and apply the Belgian sentinel only to Belgium."""
    entry = SimpleNamespace(
        entry_id="synthetic-entry",
        data={"dsmr_version": version, "serial_id": "synthetic-meter"},
    )
    telegram = SimpleNamespace(
        FUSE_THRESHOLD_L1=SimpleNamespace(value=raw, unit="A"),
    )
    (entity,) = create_limit_entities(entry, telegram)
    assert entity.native_value == expected
    assert entity.available is (expected is not None)
    assert entity.suggested_display_precision == precision
    assert entity.extra_state_attributes == {
        "limit_source": "meter_supervision" if expected is not None else None
    }
    # Discovery from present but invalid data is unavailable, not a default.
    entity.telegram = None
    assert entity.native_value is None
    assert not entity.available
    assert entity.suggested_display_precision is None
    assert entity.extra_state_attributes == {"limit_source": None}


@pytest.mark.parametrize(
    ("reported_version", "raw", "expected"),
    [
        ("50217", "998", 998.0),
        ("50217", "998.01", None),
        ("50217", "999", None),
        ("50217", "999.99", None),
        ("50221", "025.25", 25.25),
        ("50221", "998.01", 998.01),
        ("50221", "999.00", 999.0),
        ("50221", "999.98", 999.98),
        ("50221", "999.99", None),
        ("50221", "1000.00", None),
        ("50221", "000.00", None),
        ("50221", "nan", None),
        ("50299", "999.00", None),
        ("invalid", "999.00", None),
        (None, "998.00", 998.0),
        (None, "999.00", None),
    ],
)
def test_belgian_supervision_reported_version(
    reported_version: str | None, raw: str, expected: float | None
) -> None:
    """Use actual parsed version information without treating unknown codes as 2.1."""
    specification = PARSER_VERSIONS["5B"][0]
    version_lines = (
        (f"0-0:96.1.4({reported_version})",) if reported_version is not None else ()
    )
    body = "\r\n".join(
        ("/TEST", "", *version_lines, f"1-0:31.4.0({raw}*A)", "!")
    )
    checksum = f"{TelegramParser.crc16(body):04X}"
    telegram = TelegramParser(specification).parse(f"{body}{checksum}\r\n")
    for phase in (1, 2, 3):
        assert supervision_limit(telegram, "5B", phase) == expected

    entry = SimpleNamespace(
        entry_id="synthetic-entry",
        data={"dsmr_version": "5B", "serial_id": "synthetic-meter"},
    )
    entities = create_limit_entities(entry, telegram)
    if getattr(telegram, "FUSE_THRESHOLD_L1", None) is None:
        assert expected is None
        assert entities == []
        return
    (entity,) = entities
    assert entity.native_value == expected
    assert entity.available is (expected is not None)
    assert entity.extra_state_attributes == {
        "limit_source": "meter_supervision" if expected is not None else None
    }
    assert entity.suggested_display_precision == (
        0 if expected is not None and expected.is_integer() else None
    )


def test_belgian_supervision_malformed_threshold_rejected() -> None:
    """Verify that the parser rejects a malformed decimal before entity validation."""
    specification = PARSER_VERSIONS["5B"][0]
    body = "\r\n".join(
        ("/TEST", "", "0-0:96.1.4(50221)", "1-0:31.4.0(invalid*A)", "!")
    )
    checksum = f"{TelegramParser.crc16(body):04X}"
    with pytest.raises(InvalidOperation):
        TelegramParser(specification).parse(f"{body}{checksum}\r\n")
