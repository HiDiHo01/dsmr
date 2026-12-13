"""Monotonic watchdog for P1 telegrams with decoded data."""

import math
from asyncio import AbstractEventLoop, TimerHandle
from collections.abc import Callable
from decimal import Decimal

from dsmr_parser.objects import MbusDevice, ProfileGenericObject, Telegram

from .const import P1_CONNECTIVITY_TIMEOUT


def _has_register_value(register: object) -> bool:
    """Inspect decoded readings, including M-Bus channels and peak histories."""
    if isinstance(register, MbusDevice):
        return any(_has_register_value(item) for _, item in register)
    if isinstance(register, list):
        return any(_has_register_value(item) for item in register)
    if isinstance(register, ProfileGenericObject):
        # The parser represents an empty () log as a synthetic zero and no type.
        return register.buffer_type is not None or register.buffer_length > 0

    value = getattr(register, "value", None)
    if isinstance(value, Decimal):
        return value.is_finite()
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None


def has_telegram_data(telegram: Telegram) -> bool:
    """Require one populated register, counting valid zero readings."""
    return any(_has_register_value(register) for _, register in telegram)


class TelegramWatchdog:
    """Track freshness independently from transport and measurement throttling."""

    def __init__(
        self, loop: AbstractEventLoop, publish: Callable[[bool], None]
    ) -> None:
        """Initialize an offline watchdog owned by one reader generation."""
        self._loop = loop
        self._publish = publish
        self._timer: TimerHandle | None = None
        self._deadline: float | None = None
        self._generation = 0
        self._connected = False
        self._closed = False

    def received(self) -> None:
        """Renew freshness after a parser-accepted telegram with data."""
        if self._closed:
            return
        self._deadline = self._loop.time() + P1_CONNECTIVITY_TIMEOUT
        # Keep a single scheduled callback; frequent telegrams only move the
        # deadline. The callback will rearm itself when the deadline moved.
        if self._timer is None:
            self._timer = self._loop.call_at(
                self._deadline, self._expire, self._generation
            )
        self._set_connected(True)

    def reset(self) -> None:
        """Invalidate the session and cancel any pending deadline."""
        self._generation += 1
        self._deadline = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._set_connected(False)

    def close(self) -> None:
        """Permanently stop this generation, including late callbacks."""
        self._closed = True
        self.reset()

    def _expire(self, generation: int) -> None:
        """Ignore stale timers and expire only at the current deadline."""
        if self._closed or generation != self._generation:
            return
        self._timer = None
        if self._deadline is not None and self._loop.time() < self._deadline:
            self._timer = self._loop.call_at(
                self._deadline, self._expire, generation
            )
            return
        self.reset()

    def _set_connected(self, connected: bool) -> None:
        """Notify listeners only on a real liveness transition."""
        if self._connected != connected:
            self._connected = connected
            self._publish(connected)
