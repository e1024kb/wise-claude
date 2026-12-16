from __future__ import annotations

import time


class Clock:
    """Wall time for stored deadlines, monotonic time for sleep detection."""

    def now(self) -> float:
        return time.time()

    def mono(self) -> float:
        return time.monotonic()


class FakeClock(Clock):
    def __init__(self, start: float = 1_000_000.0) -> None:
        self._now = start
        self._mono = 100.0

    def now(self) -> float:
        return self._now

    def mono(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._now += seconds
        self._mono += seconds

    def sleep(self, seconds: float) -> None:
        """The machine sleeps: wall time moves, monotonic time does not."""
        self._now += seconds
