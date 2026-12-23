from __future__ import annotations

import time

from ..config import BREAKER_FAILURE_THRESHOLD, BREAKER_RECOVERY_SECONDS

STATE_CLOSED = "closed"
STATE_OPEN = "open"
STATE_HALF_OPEN = "half_open"


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        threshold: int = BREAKER_FAILURE_THRESHOLD,
        recovery: float = BREAKER_RECOVERY_SECONDS,
    ):
        self.name = name
        self._threshold = threshold
        self._recovery = recovery
        self._failures = 0
        self._rate_limited = 0
        self._opened_at: float = 0
        self._state = STATE_CLOSED

    @property
    def state(self) -> str:
        if self._state == STATE_OPEN:
            if time.monotonic() - self._opened_at >= self._recovery:
                self._state = STATE_HALF_OPEN
        return self._state

    @property
    def allows(self) -> bool:
        return self.state != STATE_OPEN

    def record_success(self) -> None:
        self._failures = 0
        self._rate_limited = 0
        self._state = STATE_CLOSED

    def record_failure(self) -> None:
        self._failures += 1
        if self._failures >= self._threshold:
            self._state = STATE_OPEN
            self._opened_at = time.monotonic()

    def record_rate_limit(self) -> None:
        self._rate_limited += 1

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "state": self.state,
            "failures": self._failures,
            "rate_limited": self._rate_limited,
            "threshold": self._threshold,
        }
