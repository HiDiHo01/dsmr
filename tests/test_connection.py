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
