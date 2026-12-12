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
