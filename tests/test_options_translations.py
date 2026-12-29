"""Check physical-connection option and selector translation parity."""

import json
from pathlib import Path
from string import Formatter

import pytest

_COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "dsmr"
_LOCALES = sorted((_COMPONENT / "translations").glob("*.json"))


def _flatten(data: dict[str, object], prefix: str = "") -> dict[str, str]:
    """Collect leaf strings under their complete translation keys."""
    leaves: dict[str, str] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            leaves.update(_flatten(value, path))
        else:
            assert isinstance(value, str), path
            leaves[path] = value
    return leaves


def _placeholders(value: str) -> set[str]:
    """Return all named format placeholders without translating them."""
    return {field for _, field, _, _ in Formatter().parse(value) if field is not None}


@pytest.mark.parametrize("locale", _LOCALES, ids=lambda path: path.stem)
def test_physical_connection_translations(locale: Path) -> None:
    """Require every new flow key and its exact placeholders in every locale."""
    source = json.loads((_COMPONENT / "strings.json").read_text(encoding="utf-8"))
    target = json.loads(locale.read_text(encoding="utf-8"))
    source_leaves = _flatten({"options": source["options"], "selector": source["selector"]})
    target_leaves = _flatten({
        "options": target.get("options", {}),
        "selector": target.get("selector", {}),
    })
    for key, text in source_leaves.items():
        assert key in target_leaves, f"{locale.name}: missing {key}"
        assert target_leaves[key].strip(), f"{locale.name}: empty {key}"
        assert _placeholders(text) == _placeholders(target_leaves[key]), (
            f"{locale.name}: placeholder mismatch for {key}"
        )


@pytest.mark.parametrize("locale", _LOCALES, ids=lambda path: path.stem)
def test_static_connection_sensor_translations(locale: Path) -> None:
    """Ensure every static sensor and provenance label is translated."""
    source = json.loads((_COMPONENT / "strings.json").read_text(encoding="utf-8"))
    target = json.loads(locale.read_text(encoding="utf-8"))
    for key in (
        "configured_phase_count",
        "main_fuse_rating_l1",
        "main_fuse_rating_l2",
        "main_fuse_rating_l3",
        "main_fuse_configuration",
        "main_fuse_rating_total",
    ):
        source_leaves = _flatten(source["entity"]["sensor"][key])
        target_leaves = _flatten(target["entity"]["sensor"][key])
        assert source_leaves.keys() == target_leaves.keys()
        for name, value in target_leaves.items():
            assert value.strip(), f"{locale.name}: empty {key}.{name}"
            if name.startswith("state_attributes.") and name.endswith(".name"):
                assert not _placeholders(source_leaves[name]), f"strings.json: {key}.{name}"
                assert not _placeholders(value), f"{locale.name}: {key}.{name}"
    total_attributes = target["entity"]["sensor"]["main_fuse_rating_total"]["state_attributes"]
    assert total_attributes["installed_phase_count"]["name"] == target["entity"]["sensor"]["configured_phase_count"]["name"]
    assert total_attributes["phase_ratings"]["name"] == target["options"]["step"]["physical_ratings"]["title"]


@pytest.mark.parametrize("locale", _LOCALES, ids=lambda path: path.stem)
def test_effective_limit_translations(locale: Path) -> None:
    """Require every effective limit name and source attribute translation."""
    source = json.loads((_COMPONENT / "strings.json").read_text(encoding="utf-8"))
    target = json.loads(locale.read_text(encoding="utf-8"))
    for phase in (1, 2, 3):
        key = f"effective_current_limit_l{phase}"
        source_leaves = _flatten(source["entity"]["sensor"][key])
        target_leaves = _flatten(target["entity"]["sensor"][key])
        assert source_leaves.keys() == target_leaves.keys()
        assert all(value.strip() for value in target_leaves.values())


@pytest.mark.parametrize("locale", _LOCALES, ids=lambda path: path.stem)
def test_monitoring_source_translations(locale: Path) -> None:
    """Keep provenance attributes and all source enum labels synchronized."""
    source = json.loads((_COMPONENT / "strings.json").read_text(encoding="utf-8"))
    target = json.loads(locale.read_text(encoding="utf-8"))
    keys = [
        (domain, f"{kind}_l{phase}")
        for phase in (1, 2, 3)
        for domain, kind in (
            ("sensor", "phase_load"),
            ("sensor", "available_current"),
            ("binary_sensor", "current_limit_exceeded"),
            ("binary_sensor", "current_limit_pre_warning"),
        )
    ]
    keys.extend([
        ("sensor", "highest_loaded_phase"),
        ("binary_sensor", "current_limit_exceeded"),
        ("binary_sensor", "current_limit_pre_warning"),
    ])
    for domain, key in keys:
        expected = _flatten(source["entity"][domain][key]["state_attributes"])
        actual = _flatten(target["entity"][domain][key]["state_attributes"])
        assert expected.keys() == actual.keys()
        for name, value in actual.items():
            assert value.strip(), f"{locale.name}: empty {key}.{name}"
            if name.endswith(".name"):
                assert not _placeholders(expected[name]), f"strings.json: {key}.{name}"
                assert not _placeholders(value), f"{locale.name}: {key}.{name}"


@pytest.mark.parametrize("locale", _LOCALES, ids=lambda path: path.stem)
def test_protocol_version_translations(locale: Path) -> None:
    """Require distinct static labels for detected and configured versions."""
    source = json.loads((_COMPONENT / "strings.json").read_text(encoding="utf-8"))
    target = json.loads(locale.read_text(encoding="utf-8"))
    names = []
    for key in ("dsmr_version", "dsmr_configured"):
        expected = source["entity"]["sensor"][key]
        actual = target["entity"]["sensor"][key]
        assert expected.keys() == actual.keys()
        assert actual["name"].strip()
        assert not _placeholders(actual["name"])
        names.append(actual["name"])
    assert names[0] != names[1]
    if locale.stem == "nl":
        assert names == ["DSMR-protocolversie", "DSMR geconfigureerd"]
    elif locale.stem in {"en", "en-GB"}:
        assert names == ["DSMR protocol version", "DSMR configured"]



@pytest.mark.parametrize("locale", _LOCALES, ids=lambda path: path.stem)
def test_p1_connectivity_translations(locale: Path) -> None:
    """Require a nonempty static connectivity label in every maintained locale."""
    source = json.loads((_COMPONENT / "strings.json").read_text(encoding="utf-8"))
    target = json.loads(locale.read_text(encoding="utf-8"))
    expected = source["entity"]["binary_sensor"]["p1_meter_connected"]
    actual = target["entity"]["binary_sensor"]["p1_meter_connected"]
    assert expected.keys() == actual.keys() == {"name"}
    assert actual["name"].strip() and not _placeholders(actual["name"])
    if locale.stem == "nl":
        assert actual["name"] == "P1 meter verbonden"
    elif locale.stem in {"en", "en-GB"}:
        assert actual["name"] == "P1 meter connected"


@pytest.mark.parametrize("locale", _LOCALES, ids=lambda path: path.stem)
def test_current_activity_phase_count_translations(locale: Path) -> None:
    """Require a distinct localized activity label and source parity."""
    source = json.loads((_COMPONENT / "strings.json").read_text(encoding="utf-8"))
    target = json.loads(locale.read_text(encoding="utf-8"))
    key = "current_activity_phase_count"
    expected = source["entity"]["sensor"][key]
    actual = target["entity"]["sensor"][key]
    assert expected.keys() == actual.keys() == {"name"}
    assert actual["name"].strip() and not _placeholders(actual["name"])
    assert actual["name"] != target["entity"]["sensor"]["current_carrying_phase_count"]["name"]
    if locale.stem == "nl":
        assert actual["name"] == "Fasen met stroomactiviteit"
    elif locale.stem in {"en", "en-GB"}:
        assert actual["name"] == "Phases with current activity"


@pytest.mark.parametrize("locale", _LOCALES, ids=lambda path: path.stem)
def test_apparent_power_translations(locale: Path) -> None:
    """Require four distinct, translated VA entity names in each catalog."""
    source = json.loads((_COMPONENT / "strings.json").read_text(encoding="utf-8"))
    target = json.loads(locale.read_text(encoding="utf-8"))
    names = set()
    for suffix in ("l1", "l2", "l3", "total"):
        key = f"apparent_power_{suffix}"
        expected = source["entity"]["sensor"][key]
        actual = target["entity"]["sensor"][key]
        assert expected.keys() == actual.keys() == {"name"}
        assert actual["name"].strip() and not _placeholders(actual["name"])
        if suffix != "total":
            assert suffix.upper() in actual["name"]
        names.add(actual["name"])
    assert len(names) == 4
    if locale.stem == "nl":
        assert target["entity"]["sensor"]["apparent_power_total"]["name"] == (
            "Schijnbaar vermogen totaal"
        )
