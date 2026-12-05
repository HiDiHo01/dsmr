"""Tests for redaction of private meter identification in diagnostics."""

import asyncio
import json
from types import SimpleNamespace
from typing import cast

import pytest
from dsmr.diagnostics import async_get_config_entry_diagnostics
from homeassistant.core import HomeAssistant

_SYNTHETIC_NUMBER = "E0054" + "0" * 12
_SYNTHETIC_HEX = _SYNTHETIC_NUMBER.encode("ascii").hex()


@pytest.mark.parametrize("meter_number", [_SYNTHETIC_HEX, _SYNTHETIC_NUMBER])
def test_nested_equipment_identifier_is_redacted(meter_number: str) -> None:
    """Never include the encoded or decoded meter number in diagnostics."""
    telegram = SimpleNamespace(
        to_json=lambda: json.dumps({
            "EQUIPMENT_IDENTIFIER": {"value": meter_number},
            "MBUS_DEVICES": [{
                "MBUS_EQUIPMENT_IDENTIFIER": {"value": "synthetic-mbus-id"}
            }],
            "P1_MESSAGE_HEADER": {"value": "50"},
        })
    )
    entry = SimpleNamespace(
        data={"serial_id": "synthetic-config-id"},
        unique_id="synthetic-entry-id",
        runtime_data=SimpleNamespace(telegram=telegram),
    )

    result = asyncio.run(
        async_get_config_entry_diagnostics(cast(HomeAssistant, None), entry)
    )
    serialized = json.dumps(result)

    assert _SYNTHETIC_HEX not in serialized
    assert _SYNTHETIC_NUMBER not in serialized
    assert "synthetic-mbus-id" not in serialized
    assert "synthetic-config-id" not in serialized
    assert "synthetic-entry-id" not in serialized
    assert result["data"]["P1_MESSAGE_HEADER"] == {"value": "50"}
