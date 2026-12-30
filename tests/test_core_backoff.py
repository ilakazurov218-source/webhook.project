from __future__ import annotations

import pytest

from app.core.backoff import compute_backoff_seconds


def test_exponential_schedule_without_jitter():
    kwargs = dict(base_seconds=10.0, factor=2.0, max_seconds=3600.0, jitter=0.0)
    assert compute_backoff_seconds(1, **kwargs) == 10.0
    assert compute_backoff_seconds(2, **kwargs) == 20.0
    assert compute_backoff_seconds(3, **kwargs) == 40.0
    assert compute_backoff_seconds(4, **kwargs) == 80.0


def test_schedule_is_capped():
    kwargs = dict(base_seconds=10.0, factor=2.0, max_seconds=100.0, jitter=0.0)
    assert compute_backoff_seconds(4, **kwargs) == 80.0
    assert compute_backoff_seconds(5, **kwargs) == 100.0
    assert compute_backoff_seconds(500, **kwargs) == 100.0
    assert compute_backoff_seconds(10_000, **kwargs) == 100.0


def test_jitter_is_proportional():
    kwargs = dict(base_seconds=10.0, factor=2.0, max_seconds=3600.0, jitter=0.25)
    assert compute_backoff_seconds(1, rng=lambda: 1.0, **kwargs) == 10.0
    assert compute_backoff_seconds(1, rng=lambda: 0.0, **kwargs) == pytest.approx(7.5)
    assert compute_backoff_seconds(2, rng=lambda: 0.5, **kwargs) == pytest.approx(17.5)
    low = compute_backoff_seconds(3, rng=lambda: 0.123, **kwargs)
    assert 30.0 <= low <= 40.0


def test_zero_base_gives_zero_delay():
    kwargs = dict(base_seconds=0.0, factor=2.0, max_seconds=60.0, jitter=0.0)
    assert compute_backoff_seconds(1, **kwargs) == 0.0
    assert compute_backoff_seconds(10, **kwargs) == 0.0


def test_invalid_inputs_raise():
    base = dict(base_seconds=10.0, factor=2.0, max_seconds=3600.0, jitter=0.0)
    with pytest.raises(ValueError):
        compute_backoff_seconds(0, **base)
    with pytest.raises(ValueError):
        compute_backoff_seconds(1, **{**base, "factor": 0.5})
    with pytest.raises(ValueError):
        compute_backoff_seconds(1, **{**base, "jitter": 1.5})
    with pytest.raises(ValueError):
        compute_backoff_seconds(1, **{**base, "base_seconds": -1.0})
