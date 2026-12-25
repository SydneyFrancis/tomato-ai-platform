import time

from app.providers.circuit_breaker import (
    STATE_CLOSED,
    STATE_HALF_OPEN,
    STATE_OPEN,
    CircuitBreaker,
)


def test_starts_closed():
    cb = CircuitBreaker("test")
    assert cb.state == STATE_CLOSED
    assert cb.allows is True


def test_opens_after_threshold():
    cb = CircuitBreaker("test", threshold=3, recovery=10)
    cb.record_failure()
    cb.record_failure()
    assert cb.allows is True
    cb.record_failure()
    assert cb.state == STATE_OPEN
    assert cb.allows is False


def test_success_resets():
    cb = CircuitBreaker("test", threshold=2, recovery=10)
    cb.record_failure()
    cb.record_success()
    cb.record_failure()
    assert cb.state == STATE_CLOSED


def test_half_open_after_recovery():
    cb = CircuitBreaker("test", threshold=1, recovery=0.01)
    cb.record_failure()
    assert cb.state == STATE_OPEN
    time.sleep(0.02)
    assert cb.state == STATE_HALF_OPEN
    assert cb.allows is True
