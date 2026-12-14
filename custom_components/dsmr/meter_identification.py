"""Identify supported Dutch electricity meters from validated P1 identifiers."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from dsmr_parser.objects import P1Identification, Telegram

# DSMR equipment ID: five-character type, ten-character serial, two-digit year.
# https://www.netbeheernederland.nl/sites/default/files/2024-02/dsmr_v4.2.3_final_main.pdf
_DUTCH_ELECTRICITY_ID = re.compile(r"E[0-9]{4}[0-9]{12}", re.ASCII)
_HEX_EQUIPMENT_ID = re.compile(r"[0-9a-fA-F]{34}", re.ASCII)

# The Windesheim meter catalogue and survey both associate E0054 with this model:
# https://github.com/energietransitie/dsmr-info/blob/main/dsmr-e-meters.csv
# https://github.com/energietransitie/twomes-windesheim-assendorp2021-dataset/blob/main/data_management/recruitment/QualtricsSurvey_Twomes_v10.qsf
# Iskra is the catalogue's brand; Iskraemeco is the manufacturer's full name.
# https://iskraemeco.com/company/success-stories/fair-and-dual-fuel-solution-for-the-netherlands/
_DUTCH_METER_TYPES: Final[Mapping[str, tuple[str, str]]] = MappingProxyType(
    {"E0054": ("Iskraemeco", "AM550-TD2.04")}
)


@dataclass(frozen=True)
class ElectricityMeterIdentification:
    """Verified physical meter metadata, including its private equipment ID."""

    manufacturer: str | None
    model: str | None
    equipment_identifier: str


def _decoded_equipment_number(telegram: Telegram | None) -> str | None:
    """Identify only a complete, supported Dutch electricity meter number."""
    identifier_object = getattr(telegram, "EQUIPMENT_IDENTIFIER", None)
    encoded = getattr(identifier_object, "value", None)
    if not isinstance(encoded, str) or _HEX_EQUIPMENT_ID.fullmatch(encoded) is None:
        return None
    return normalize_dutch_equipment_number(encoded)


def normalize_dutch_equipment_number(value: object) -> str | None:
    """Normalize only complete Dutch electricity identifiers, never partial serials."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if _DUTCH_ELECTRICITY_ID.fullmatch(value):
        return value
    if _HEX_EQUIPMENT_ID.fullmatch(value) is None:
        return None
    try:
        decoded = bytes.fromhex(value).decode("ascii")
    except (UnicodeDecodeError, ValueError):
        return None

    return decoded if _DUTCH_ELECTRICITY_ID.fullmatch(decoded) else None


def identify_electricity_meter(telegram: Telegram | None) -> ElectricityMeterIdentification | None:
    """Identify a validated serial independently of physical model recognition."""
    decoded = _decoded_equipment_number(telegram)
    if decoded is None:
        return None
    manufacturer, model = _DUTCH_METER_TYPES.get(decoded[:5], (None, None))
    return ElectricityMeterIdentification(manufacturer, model, decoded)


def identify_p1_manufacturer(telegram: Telegram | None) -> str | None:
    """Resolve a documented P1 manufacturer code without interpreting its suffix."""
    header = getattr(telegram, "p1_identification", None)
    if not isinstance(header, P1Identification):
        return None
    code = header.manufacturer_code
    # DLMS UA FLAG IDs are case insensitive:
    # https://www.dlms.com/flag-id/
    # ISK: https://www.dlms.com/DataExchange/certificate/pdf/DLMS-UA-2642-Product-Certificate-AM550-TDy.2.pdf
    if isinstance(code, str) and code.isascii() and code.upper() == "ISK":
        return "Iskraemeco"
    return None
