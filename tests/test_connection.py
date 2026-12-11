"""Distinguish live electronic supervision from physical fuse ratings."""

from types import SimpleNamespace

import pytest
from dsmr.connection import supervision_limit


@pytest.mark.parametrize("value", [999, 0, False, -1, "nan", None])
def test_inactive_supervision(value: object) -> None:
    telegram = SimpleNamespace(FUSE_THRESHOLD_L1=SimpleNamespace(value=value, unit="A"))
    assert supervision_limit(telegram, "5B", 1) is None


def test_meter_thresholds() -> None:
    telegram = SimpleNamespace(
        FUSE_THRESHOLD_L1=SimpleNamespace(value=25, unit="A"),
        FUSE_THRESHOLD_L2=SimpleNamespace(value=35, unit="A"),
    )
    assert supervision_limit(telegram, "5B", 2) == 25
    assert supervision_limit(telegram, "5EONHU", 2) == 35
    assert supervision_limit(telegram, "5", 1) is None
    assert supervision_limit(None, "5B", 1) is None


def test_pre_warning_boundaries_and_reset() -> None:
    from dsmr.connection import PhaseSample, pre_warning, thresholds

    previous = None
    for current, expected in [(15, False), (20, True), (19, True), (18.75, True), (18.74, False), (26, True), (None, None), (19, False)]:
        phase = PhaseSample(current, 25, "manual")
        previous = pre_warning(phase.load, previous, 80, 5)
        assert previous is expected
        assert phase.headroom == (None if current is None else max(0, 25-current))
    assert thresholds("80", "0") == (80, 0)
    for args in [(0, 0), (101, 1), (80, 80), (80, -1), (True, 0), (80, "nan")]:
        assert thresholds(*args) is None

@pytest.mark.parametrize(("version","ratings","expected"), [
    ("5B", (25, None, None), 75), ("5B", (999, None, None), None),
    ("5EONHU", (25, 35, 40), 100), ("5EONHU", (25, None, 40), None),
])
def test_aggregate_electronic_supervision(version: str, ratings: tuple, expected: float | None) -> None:
    from dsmr.sensor import SUPERVISION_TOTAL_DESCRIPTION, DSMRSupervisionTotal

    telegram = SimpleNamespace(**{f"FUSE_THRESHOLD_L{i}": SimpleNamespace(value=v, unit="A") for i, v in enumerate(ratings, 1)})
    entry = SimpleNamespace(data={"dsmr_version": version, "serial_id": "test"})
    sensor = DSMRSupervisionTotal(SUPERVISION_TOTAL_DESCRIPTION, entry, telegram, None, "A")
    assert sensor.native_value == expected
    assert sensor.extra_state_attributes["limit_source"] == "meter_supervision"
    sensor.update_data(None)
    assert not sensor.available
