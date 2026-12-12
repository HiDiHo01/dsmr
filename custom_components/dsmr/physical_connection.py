"""Validated static connection metadata, independent of live telegrams."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from math import fsum, isfinite
from re import fullmatch

from .connection import positive_number

PHYSICAL_CONNECTION = "physical_connection"
PHASES = ("L1", "L2", "L3")
MANUAL_SOURCE = "user_configured"
LIANDER_SOURCE = "mijn_liander_confirmed"


@dataclass(frozen=True)
class PhysicalConnection:
    """Explicitly confirmed installed phases and their physical fuse ratings."""

    ratings: tuple[tuple[str, float], ...]
    source: str

    @property
    def phases(self) -> tuple[str, ...]:
        """Return the confirmed phase labels, not inferred topology."""
        return tuple(phase for phase, _ in self.ratings)

    @property
    def total(self) -> float:
        """Return the aggregate ratings, not a single fuse or neutral rating."""
        return fsum(rating for _, rating in self.ratings)

    def as_options(self) -> dict[str, object]:
        """Serialize only normalized configuration and its provenance."""
        return {"ratings": dict(self.ratings), "source": self.source}


def validate_phases(raw: object) -> tuple[str, ...] | None:
    """Reject missing, duplicate or unrecognized phase labels."""
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    if any(not isinstance(phase, str) or phase not in PHASES for phase in raw):
        return None
    if len(set(raw)) != len(raw):
        return None
    return tuple(phase for phase in PHASES if phase in raw)


def parse_rating(raw: object) -> float | None:
    """Accept positive finite amperage, including an unambiguous decimal comma."""
    if isinstance(raw, str):
        raw = raw.strip()
        if fullmatch(r"[0-9]+(?:[.,][0-9]+)?", raw) is None:
            return None
        raw = raw.replace(",", ".")
    if not isinstance(raw, (str, int, float)):
        return None
    return positive_number(raw)


def format_rating(rating: float) -> str:
    """Return decimal input text that round-trips the validated float."""
    return format(Decimal(str(rating)), "f")


def validate_connection(
    phases: object, ratings: object, source: object
) -> PhysicalConnection | None:
    """Validate the entire configuration atomically, including aggregate overflow."""
    selected = validate_phases(phases)
    if selected is None or not isinstance(ratings, Mapping):
        return None
    if not isinstance(source, str) or source not in (MANUAL_SOURCE, LIANDER_SOURCE):
        return None
    if set(ratings) != set(selected):
        return None
    normalized = []
    for phase in selected:
        value = parse_rating(ratings[phase])
        if value is None:
            return None
        normalized.append((phase, value))
    result = PhysicalConnection(tuple(normalized), source)
    try:
        if not isfinite(result.total):
            return None
    except OverflowError:
        return None
    return result


def configured_connection(options: Mapping[str, object]) -> PhysicalConnection | None:
    """Read normalized options defensively; corrupt or absent options are unknown."""
    raw = options.get(PHYSICAL_CONNECTION)
    if not isinstance(raw, Mapping):
        return None
    ratings = raw.get("ratings")
    if not isinstance(ratings, Mapping):
        return None
    return validate_connection(list(ratings), ratings, raw.get("source"))
