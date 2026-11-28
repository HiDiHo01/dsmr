"""Tests for DSMR config flow validation."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from dsmr import config_flow
from dsmr.const import CONF_DSMR_VERSION, DSMR_PROTOCOL
from dsmr_parser import obis_references as obis_ref
from homeassistant.const import CONF_PORT
from homeassistant.core import HomeAssistant


def test_validate_dsmr_5s_accepts_timestamp_without_equipment_identifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Accept a valid DSMR 5S telegram without an equipment identifier."""
    telegram = {
        obis_ref.P1_MESSAGE_TIMESTAMP: SimpleNamespace(
            value=datetime(2026, 1, 1, tzinfo=timezone.utc)
        )
    }

    async def validate_connect(
        connection: config_flow.DSMRConnection, hass: HomeAssistant
    ) -> bool:
        """Simulate receiving a valid DSMR 5S telegram."""
        connection._telegram = telegram
        return True

    monkeypatch.setattr(
        config_flow.DSMRConnection, "validate_connect", validate_connect
    )

    result = asyncio.run(
        config_flow._validate_dsmr_connection(
            MagicMock(),
            {CONF_PORT: "/dev/ttyUSB0", CONF_DSMR_VERSION: "5S"},
            DSMR_PROTOCOL,
        )
    )

    assert result[config_flow.CONF_SERIAL_ID] is None


@pytest.mark.parametrize(
    "telegram",
    [
        {},
        {obis_ref.P1_MESSAGE_TIMESTAMP: SimpleNamespace(value=None)},
        {obis_ref.P1_MESSAGE_TIMESTAMP: SimpleNamespace(value="")},
        {obis_ref.P1_MESSAGE_TIMESTAMP: SimpleNamespace(value="not-a-timestamp")},
    ],
    ids=[
        "missing-timestamp",
        "null-timestamp",
        "empty-timestamp",
        "malformed-timestamp",
    ],
)
def test_validate_dsmr_5s_rejects_missing_or_invalid_telegram(
    monkeypatch: pytest.MonkeyPatch,
    telegram: dict[str, Any],
) -> None:
    """Reject DSMR 5S connections without a usable message timestamp."""

    async def validate_connect(
        connection: config_flow.DSMRConnection, hass: HomeAssistant
    ) -> bool:
        """Simulate a connection timeout without a valid telegram."""
        connection._telegram = telegram
        return True

    monkeypatch.setattr(
        config_flow.DSMRConnection, "validate_connect", validate_connect
    )

    with pytest.raises(config_flow.CannotCommunicate):
        asyncio.run(
            config_flow._validate_dsmr_connection(
                MagicMock(),
                {CONF_PORT: "/dev/ttyUSB0", CONF_DSMR_VERSION: "5S"},
                DSMR_PROTOCOL,
            )
        )
