"""Identify supported Dutch electricity meters from validated P1 identifiers."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from dsmr_parser.objects import Telegram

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

    manufacturer: str
    model: str
    equipment_identifier: str


def identify_electricity_meter(
    telegram: Telegram | None,
) -> ElectricityMeterIdentification | None:
    """Identify only a complete, supported Dutch electricity meter number."""
    identifier_object = getattr(telegram, "EQUIPMENT_IDENTIFIER", None)
    encoded = getattr(identifier_object, "value", None)
    if not isinstance(encoded, str) or _HEX_EQUIPMENT_ID.fullmatch(encoded) is None:
        return None

    try:
        decoded = bytes.fromhex(encoded).decode("ascii")
    except (UnicodeDecodeError, ValueError):
        return None

    if _DUTCH_ELECTRICITY_ID.fullmatch(decoded) is None:
        return None

    meter_type = _DUTCH_METER_TYPES.get(decoded[:5])
    if meter_type is None:
        return None

    return ElectricityMeterIdentification(*meter_type, equipment_identifier=decoded)
