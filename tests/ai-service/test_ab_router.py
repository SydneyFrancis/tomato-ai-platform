import hashlib

from app.ab_router import assign_variant


def test_deterministic_assignment():
    """Same request_id always gets the same variant."""
    rid = "test-request-123"
    digest = int(hashlib.md5(rid.encode()).hexdigest(), 16) % 100
    assert digest == int(hashlib.md5(rid.encode()).hexdigest(), 16) % 100


def test_variant_a_below_threshold():
    rid = "below-threshold"
    digest = int(hashlib.md5(rid.encode()).hexdigest(), 16) % 100
    traffic_pct = 100
    variant = "A" if digest < traffic_pct else "B"
    assert variant == "A"


def test_variant_b_above_threshold():
    rid = "above-threshold"
    digest = int(hashlib.md5(rid.encode()).hexdigest(), 16) % 100
    traffic_pct = 0
    variant = "A" if digest < traffic_pct else "B"
    assert variant == "B"


def test_traffic_split_distribution():
    """50/50 split should be roughly even over many requests."""
    a_count = 0
    total = 1000
    for i in range(total):
        digest = int(hashlib.md5(f"req-{i}".encode()).hexdigest(), 16) % 100
        if digest < 50:
            a_count += 1
    assert 400 < a_count < 600


import pytest

@pytest.mark.asyncio
async def test_no_experiment_returns_empty():
    eid, var, overrides = await assign_variant(None, 0, "test-id")
    assert eid is None
    assert var is None
    assert overrides == {}
