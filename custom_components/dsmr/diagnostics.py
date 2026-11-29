"""Diagnostics support for DSMR."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.util.json import json_loads

from . import DsmrConfigEntry
from .const import CONF_SERIAL_ID, CONF_SERIAL_ID_GAS

TO_REDACT = {
    CONF_HOST,
    CONF_PORT,
    CONF_SERIAL_ID,
    CONF_SERIAL_ID_GAS,
    "EQUIPMENT_IDENTIFIER",
    "EQUIPMENT_IDENTIFIER_GAS",
    "BELGIUM_EQUIPMENT_IDENTIFIER",
    "LUXEMBOURG_EQUIPMENT_IDENTIFIER",
    "Q3D_EQUIPMENT_IDENTIFIER",
    "Q3D_EQUIPMENT_SERIALNUMBER",
    "COSEM_LOGICAL_DEVICE_NAME",
    "EQUIPMENT_SERIAL_NUMBER",
    "MBUS_EQUIPMENT_IDENTIFIER",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: DsmrConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics for a config entry."""

    telegram = config_entry.runtime_data.telegram
    telegram_data = json_loads(telegram.to_json()) if telegram else None

    return {
        "entry": {
            "data": async_redact_data(config_entry.data, TO_REDACT),
            "unique_id": "**REDACTED**",
        },
        "data": async_redact_data(telegram_data, TO_REDACT),
    }
