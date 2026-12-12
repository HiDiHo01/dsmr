"""Discover optional Mijn Liander capacity suggestions from public HA APIs."""

from dataclasses import dataclass, field
from re import fullmatch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .physical_connection import parse_rating

LIANDER_DOMAIN = "mijn_liander"


@dataclass(frozen=True)
class CapacitySuggestion:
    """A local snapshot; not a verified match to the DSMR installation."""

    entity_id: str
    entry_id: str
    device_id: str
    raw: str
    phase_count: int
    rating: float
    reported_count: int | None
    updated: str = field(compare=False)


def parse_capacity(raw: object) -> tuple[int, float] | None:
    """Accept only explicit count-times-ampere capacity strings."""
    if not isinstance(raw, str):
        return None
    match = fullmatch(r"\s*([123])\s*[xX×]\s*([0-9]+(?:[.,][0-9]+)?)\s*[Aa]\s*", raw)
    if match is None:
        return None
    rating = parse_rating(match[2])
    if rating is None:
        return None
    return int(match[1]), rating


def _eligible_sensor(entity: er.RegistryEntry) -> bool:
    """Require a registered, enabled sensor provided by the expected integration."""
    return (
        entity.platform == LIANDER_DOMAIN
        and entity.domain == "sensor"
        and entity.disabled_by is None
        and entity.device_id is not None
    )


def _available_state(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return a usable state without treating unavailable values as measurements."""
    state = hass.states.get(entity_id)
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return None
    return state.state


def _phase_count(
    hass: HomeAssistant, entities: list[er.RegistryEntry], device_id: str
) -> tuple[bool, int | None]:
    """Cross-check only same-device phase information; reject conflicts/ambiguity."""
    values = [
        value
        for entity in entities
        if entity.device_id == device_id and entity.translation_key == "number_of_phases"
        and (value := _available_state(hass, entity.entity_id)) is not None
    ]
    if not values:
        return True, None
    if len(values) != 1 or values[0] not in ("1", "2", "3"):
        return False, None
    return True, int(values[0])


@callback
def async_capacity_suggestions(hass: HomeAssistant) -> dict[str, CapacitySuggestion]:
    """Read eligible local source states, without polling or importing Mijn Liander."""
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    suggestions = {}
    for entry in hass.config_entries.async_entries(LIANDER_DOMAIN):
        if entry.state is not ConfigEntryState.LOADED or entry.disabled_by is not None:
            continue
        entities = [
            entity for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
            if _eligible_sensor(entity)
        ]
        capacities = [entity for entity in entities if entity.translation_key == "connection_capacity"]
        for entity in capacities:
            if entity.device_id is None or sum(
                candidate.device_id == entity.device_id for candidate in capacities
            ) != 1:
                continue
            device = devices.async_get(entity.device_id)
            if device is None or (LIANDER_DOMAIN, entry.entry_id) not in device.identifiers:
                continue
            state = hass.states.get(entity.entity_id)
            if state is None or (parsed := parse_capacity(state.state)) is None:
                continue
            count, rating = parsed
            consistent, reported = _phase_count(hass, entities, entity.device_id)
            if not consistent or (reported is not None and reported != count):
                continue
            suggestions[entity.entity_id] = CapacitySuggestion(
                entity.entity_id, entry.entry_id, entity.device_id, state.state,
                count, rating, reported, state.last_updated.isoformat(),
            )
    return suggestions
