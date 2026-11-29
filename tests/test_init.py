"""Tests for DSMR config-entry behavior."""

import asyncio
from types import SimpleNamespace
from typing import cast

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from dsmr import async_remove_config_entry_device
from dsmr import DsmrConfigEntry
from dsmr.const import (
    DEVICE_NAME_ELECTRICITY,
    DEVICE_NAME_GAS,
    DEVICE_NAME_HEAT,
    DEVICE_NAME_WATER,
)


@pytest.mark.parametrize(
    ("device_name", "expected"),
    [
        (DEVICE_NAME_GAS, True),
        (DEVICE_NAME_ELECTRICITY, False),
        (DEVICE_NAME_WATER, False),
        (DEVICE_NAME_HEAT, False),
    ],
)
def test_only_gas_meter_device_can_be_removed(
    device_name: str,
    expected: bool,
) -> None:
    """Allow manual removal of gas devices only."""
    device_entry = SimpleNamespace(name=device_name)

    result = asyncio.run(
        async_remove_config_entry_device(
            cast(HomeAssistant, None),
            cast(DsmrConfigEntry, None),
            cast(DeviceEntry, device_entry),
        )
    )

    assert result is expected
