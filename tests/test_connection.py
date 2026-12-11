"""Regression tests for connection limit source selection."""

from types import SimpleNamespace

import pytest
from dsmr.connection import phase_limit


@pytest.mark.parametrize("invalid", [0, -1, False, True, "nan", "inf", "bad", None])
def test_invalid_manual(invalid: object) -> None:
    assert phase_limit(None, "5", invalid, 1) == (None, None)


def test_limit_precedence_and_disconnect() -> None:
    telegram = SimpleNamespace(
        FUSE_THRESHOLD_L1=SimpleNamespace(value=25, unit="A"),
        FUSE_THRESHOLD_L2=SimpleNamespace(value=35, unit="A"),
    )
    assert phase_limit(telegram, "5B", 40, 2) == (25, "meter")
    assert phase_limit(telegram, "5EONHU", 40, 2) == (35, "meter")
    telegram.FUSE_THRESHOLD_L1.value = 999
    assert phase_limit(telegram, "5B", 40, 2) == (40, "manual")
    assert phase_limit(None, "5B", 40, 2) == (40, "manual")
