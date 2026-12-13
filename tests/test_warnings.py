"""Verify informational warnings at the Home Assistant entity boundary."""

from types import SimpleNamespace

import pytest
from dsmr.binary_sensor import CurrentWarning
from dsmr.phase_monitoring import PhaseSample


@pytest.mark.parametrize(
    ("currents", "expected_phases", "expected_overall", "expected_aggregate"),
    [
        ((20, 20, 20), (False, False, False), False, False),
        ((25, 25, 25), (False, False, False), False, False),
        ((26, 10, 10), (True, False, False), True, False),
        ((10, 26, 10), (False, True, False), True, False),
        ((10, 10, 26), (False, False, True), True, False),
        ((28, 26, 25), (True, True, False), True, True),
        ((0, 0, 0), (False, False, False), False, False),
        ((26, None, 10), (True, None, False), True, None),
        ((20, None, 10), (False, None, False), None, None),
        ((None, None, None), (None, None, None), None, None),
    ],
)
def test_current_warnings(
    currents: tuple[int | None, ...],
    expected_phases: tuple[bool | None, ...],
    expected_overall: bool | None,
    expected_aggregate: bool | None,
) -> None:
    """Check independent states and aggregate diagnostics against explicit expectations."""
    entry = SimpleNamespace(data={"serial_id": "test"})
    samples = {
        index: PhaseSample(current, 25, "user_configured")
        for index, current in enumerate(currents, 1)
    }
    for index, expected in enumerate(expected_phases, 1):
        entity = CurrentWarning(entry, index)
        entity.update_samples(samples, True)
        assert entity.is_on is expected
        assert entity.available is (expected is not None)
        assert entity.extra_state_attributes["phase"] == f"L{index}"
        assert entity.extra_state_attributes["current"] == currents[index - 1]
        assert entity.extra_state_attributes["current_limit"] == 25
        assert entity.extra_state_attributes["limit_source"] == "user_configured"

    warning = CurrentWarning(entry, None)
    warning.update_samples(samples, True)
    assert warning.is_on is expected_overall
    assert warning.available is (expected_overall is not None)
    attributes = warning.extra_state_attributes
    assert attributes["aggregate_exceeded"] is expected_aggregate
    assert attributes["total_current"] == (
        sum(value for value in currents if value is not None)
        if None not in currents else None
    )
    assert attributes["total_limit"] == 75
    assert attributes["exceeded_phases"] == [
        f"L{index}" for index, expected in enumerate(expected_phases, 1)
        if expected is True
    ]
    assert attributes["phase_currents"] == {
        f"L{index}": value for index, value in enumerate(currents, 1)
    }
    assert attributes["phase_limits"] == {"L1": 25, "L2": 25, "L3": 25}
    assert attributes["phase_limit_sources"] == dict.fromkeys(
        ("L1", "L2", "L3"), "user_configured"
    )


@pytest.mark.parametrize("complete", [False, True])
def test_fractional_unequal_limits(complete: bool) -> None:
    """Preserve native precision and distinguish unknown aggregate topology."""
    warning = CurrentWarning(SimpleNamespace(data={"serial_id": "test"}), None)
    samples = {
        1: PhaseSample(25.0001, 25.0, "user_configured"),
        3: PhaseSample(34.0, 35.5, "meter_supervision"),
    }
    warning.update_samples(samples, complete)
    assert warning.is_on is True
    attributes = warning.extra_state_attributes
    assert attributes["exceeded_phases"] == ["L1"]
    assert attributes["aggregate_exceeded"] is (False if complete else None)
    assert attributes["total_limit"] == (60.5 if complete else None)
    assert attributes["phase_currents"]["L1"] == 25.0001

    samples[1] = PhaseSample(25.0, 25.0, "user_configured")
    warning.update_samples(samples, complete)
    assert warning.is_on is (False if complete else None)
    assert warning.extra_state_attributes["exceeded_phases"] == []
