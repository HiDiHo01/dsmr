"""Verify informational warnings at the Home Assistant entity boundary."""

from types import SimpleNamespace

import pytest
from dsmr.binary_sensor import CurrentWarning
from dsmr.phase_monitoring import PhaseSample


@pytest.mark.parametrize(
    ("currents", "expected"),
    [
        ((20, 20, 20), False),
        ((25, 25, 25), False),
        ((26, 10, 10), True),
        ((10, 26, 10), True),
        ((10, 10, 26), True),
        ((28, 26, 25), True),
        ((0, 0, 0), False),
        ((26, None, 10), True),
        ((20, None, 10), None),
        ((None, None, None), None),
    ],
)
def test_current_warnings(currents: tuple, expected: bool | None) -> None:
    entry = SimpleNamespace(data={"serial_id": "test"})
    samples = {i: PhaseSample(c, 25, "manual") for i, c in enumerate(currents, 1)}
    for i in (*samples, None):
        entity = CurrentWarning(entry, i)
        entity.update_samples(samples)
        assert entity.is_on is (expected if i is None else samples[i].exceeded)
        assert entity.available is (entity.is_on is not None)
