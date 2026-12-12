"""Verify optional source discovery, association and validation."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from dsmr import liander_suggestion as source
from homeassistant.config_entries import ConfigEntryState


def _entity(entity_id: str, device_id: str, key: str, platform: str = "mijn_liander") -> SimpleNamespace:
    """Construct a synthetic registry record without a real installation identity."""
    return SimpleNamespace(
        entity_id=entity_id, device_id=device_id, translation_key=key,
        platform=platform, domain="sensor", disabled_by=None,
    )


@pytest.mark.parametrize(
    ("available", "count", "expected"),
    [
        (True, "3", True),
        (True, None, True),
        (True, "1", False),
        (True, "invalid", False),
        (False, "3", False),
    ],
)
def test_discovery_validates_local_source(
    monkeypatch: pytest.MonkeyPatch, available: bool, count: str | None, expected: bool
) -> None:
    """Discover renamed sources only for their loaded entry and electricity device."""
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = [
        SimpleNamespace(entry_id="entry-a", state=ConfigEntryState.LOADED, disabled_by=None),
        SimpleNamespace(entry_id="entry-b", state=ConfigEntryState.NOT_LOADED, disabled_by=None),
    ]
    capacity = _entity("sensor.renamed", "device-a", "connection_capacity")
    count_entity = _entity("sensor.count", "device-a", "number_of_phases")
    unrelated = _entity("sensor.unrelated", "device-a", "connection_capacity", "template")
    wrong_device = _entity("sensor.wrong", "device-b", "connection_capacity")
    registry = MagicMock()
    devices = MagicMock()
    devices.async_get.side_effect = lambda device_id: SimpleNamespace(
        identifiers={("mijn_liander", "entry-a" if device_id == "device-a" else "entry-b")}
    )
    monkeypatch.setattr(source.er, "async_get", lambda _: registry)
    monkeypatch.setattr(source.dr, "async_get", lambda _: devices)
    monkeypatch.setattr(
        source.er, "async_entries_for_config_entry",
        lambda *_: [capacity, count_entity, unrelated, wrong_device],
    )
    updated = datetime(2026, 12, 12, tzinfo=timezone.utc)
    values = {"sensor.renamed": "3x25A" if available else "unavailable", "sensor.count": count}
    hass.states.get.side_effect = lambda entity_id: (
        SimpleNamespace(state=values[entity_id], last_updated=updated)
        if values.get(entity_id) is not None else None
    )
    result = source.async_capacity_suggestions(hass)
    assert set(result) == ({"sensor.renamed"} if expected else set())
    if expected:
        suggestion = result["sensor.renamed"]
        assert (suggestion.phase_count, suggestion.rating) == (3, 25)
        assert suggestion.entry_id == "entry-a"
    hass.config_entries.async_entries.assert_called_once_with("mijn_liander")


def test_no_liander_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    """An absent integration does not block the manual flow."""
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = []
    monkeypatch.setattr(source.er, "async_get", lambda _: MagicMock())
    monkeypatch.setattr(source.dr, "async_get", lambda _: MagicMock())
    assert source.async_capacity_suggestions(hass) == {}


@pytest.mark.parametrize(
    ("meter_numbers", "expected"),
    [
        (["E0001000000000126", "E0001000000000226"], "sensor.source_0"),
        (["E0001000000000126".encode().hex()], "sensor.source_0"),
        (["E0001000000000126", "E0001000000000126"], None),
        (["000000000126", None], None),
        (["E0001000000000226", "unavailable"], None),
    ],
)
def test_unique_full_meter_match(
    meter_numbers: list[str | None], expected: str | None
) -> None:
    """Suggest only a unique complete identifier without partial matching."""
    suggestions = {
        f"sensor.source_{index}": source.CapacitySuggestion(
            f"sensor.source_{index}", f"entry-{index}", f"device-{index}",
            "3x25A", 3, 25, 3, "", number,
        )
        for index, number in enumerate(meter_numbers)
    }
    assert source.matching_source(suggestions, "E0001000000000126") == expected
    assert source.matching_source(suggestions, None) is None


def test_meter_number_is_not_exposed_in_repr() -> None:
    """Keep transient meter identity out of suggestion representations."""
    suggestion = source.CapacitySuggestion(
        "sensor.capacity", "entry-a", "device-a", "3x25A", 3, 25, 3, "",
        "E0001000000000126",
    )
    assert "E0001000000000126" not in repr(suggestion)
