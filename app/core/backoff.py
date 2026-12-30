from __future__ import annotations

import random
from collections.abc import Callable

_MAX_EXPONENT = 64


def compute_backoff_seconds(
    attempt: int,
    *,
    base_seconds: float,
    factor: float,
    max_seconds: float,
    jitter: float = 0.0,
    rng: Callable[[], float] = random.random,
) -> float:
    """Exponential backoff with proportional jitter.

    ``attempt`` is the number of attempts already made (1 after the first
    failure). The raw delay is ``min(max_seconds, base_seconds * factor ** (attempt - 1))``.
    Jitter scales the delay into ``[raw * (1 - jitter), raw]``.
    """
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    if base_seconds < 0 or max_seconds < 0:
        raise ValueError("backoff durations must be non-negative")
    if factor < 1:
        raise ValueError("factor must be >= 1")
    if not 0.0 <= jitter <= 1.0:
        raise ValueError("jitter must be between 0 and 1")

    exponent = min(attempt - 1, _MAX_EXPONENT)
    raw = min(max_seconds, base_seconds * (factor**exponent))
    if jitter > 0:
        raw = raw * (1.0 - jitter) + raw * jitter * rng()
    return max(0.0, raw)
