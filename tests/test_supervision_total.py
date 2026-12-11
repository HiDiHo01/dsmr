"""Discover, invalidate and recover electronic supervision totals."""

from types import SimpleNamespace

import pytest
from dsmr.supervision_total import SupervisionMonitor


@pytest.mark.parametrize(
    ("version", "amps", "expected"),
    [("5B", (25, None, None), 75), ("5EONHU", (25, 35, 40), 100)],
)
def test_total_lifecycle(version: str, amps: tuple, expected: float) -> None:
    entry = SimpleNamespace(
        data={"serial_id": "test", "dsmr_version": version},
        runtime_data=SimpleNamespace(observed_phases={1}),
    )
    entities = []
    monitor = SupervisionMonitor(entry, entities.extend)
    valid = SimpleNamespace(
        **{
            f"FUSE_THRESHOLD_L{i}": SimpleNamespace(value=v, unit="A")
            for i, v in enumerate(amps, 1)
        }
    )
    monitor.update(valid)
    assert not entities
    entry.runtime_data.observed_phases.update((2, 3))
    monitor.update(None)
    assert not entities
    monitor.update(valid)
    assert len(entities) == 1 and entities[0].native_value == expected
    assert entities[0].extra_state_attributes["limit_source"] == "meter_supervision"
    monitor.update(None)
    assert not entities[0].available
    monitor.update(valid)
    assert entities[0].available and len(entities) == 1


@pytest.mark.parametrize(
    ("version", "amps"), [("5B", (999, None, None)), ("5EONHU", (25, None, 40))]
)
def test_incomplete_or_deactivated_thresholds(version: str, amps: tuple) -> None:
    entry = SimpleNamespace(
        data={"serial_id": "test", "dsmr_version": version},
        runtime_data=SimpleNamespace(observed_phases={1, 2, 3}),
    )
    entities = []
    monitor = SupervisionMonitor(entry, entities.extend)
    invalid = SimpleNamespace(
        **{
            f"FUSE_THRESHOLD_L{i}": SimpleNamespace(value=v, unit="A")
            for i, v in enumerate(amps, 1)
        }
    )
    monitor.update(invalid)
    assert not entities
