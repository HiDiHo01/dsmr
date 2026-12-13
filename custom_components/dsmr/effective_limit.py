"""Resolve informational current limits from separate validated sources."""

from collections.abc import Set
from dataclasses import dataclass

from dsmr_parser.objects import Telegram

from .connection import supervision_limit
from .physical_connection import PhysicalConnection

METER_SOURCE = "meter_supervision"
BOTH_SOURCES = "both"


@dataclass(frozen=True)
class EffectiveLimit:
    """One phase's current limit and the provenance of each contribution."""

    value: float
    source: str
    limiting_source: str
    physical_rating: float | None
    physical_source: str | None
    electronic_threshold: float | None


def resolve_effective_limit(
    physical: PhysicalConnection | None,
    telegram: Telegram | None,
    version: str,
    phase: int,
    observed_phases: Set[int],
) -> EffectiveLimit | None:
    """Resolve one applicable limit without inferring topology or caching data."""
    if type(phase) is not int or phase not in (1, 2, 3):
        return None
    rating = None
    physical_source = None
    if physical is not None:
        rating = dict(physical.ratings).get(f"L{phase}")
        if rating is None:
            # Explicitly confirmed topology takes precedence over observations.
            return None
        physical_source = physical.source

    # A Belgian shared setting has no independent phase assignment. Without
    # confirmed labels, reuse the existing measured-current evidence.
    electronic = (
        supervision_limit(telegram, version, phase)
        if version != "5B" or rating is not None or phase in observed_phases
        else None
    )
    if rating is None and electronic is None:
        return None
    if electronic is None:
        assert rating is not None and physical_source is not None
        return EffectiveLimit(rating, physical_source, physical_source, rating,
                              physical_source, None)
    if rating is None:
        return EffectiveLimit(electronic, METER_SOURCE, METER_SOURCE, None,
                              None, electronic)
    assert physical_source is not None
    limiting_source = BOTH_SOURCES
    if rating < electronic:
        limiting_source = physical_source
    elif electronic < rating:
        limiting_source = METER_SOURCE
    return EffectiveLimit(min(rating, electronic), BOTH_SOURCES, limiting_source,
                          rating, physical_source, electronic)
