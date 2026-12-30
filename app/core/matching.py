from __future__ import annotations

import fnmatch
import re
from collections.abc import Sequence

EVENT_TYPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
EVENT_PATTERN_RE = re.compile(r"^[A-Za-z0-9_.*-]{1,100}$")


def is_valid_event_type(value: str) -> bool:
    return bool(EVENT_TYPE_RE.fullmatch(value))


def is_valid_event_pattern(value: str) -> bool:
    return bool(EVENT_PATTERN_RE.fullmatch(value))


def event_matches(patterns: Sequence[str] | None, event_type: str) -> bool:
    """Return True when the event type matches any of the endpoint patterns.

    Supported patterns: exact names (``invoice.paid``), prefix wildcards
    (``invoice.*``) and the catch-all ``*``.
    """
    if not patterns:
        return False
    return any(fnmatch.fnmatchcase(event_type, pattern) for pattern in patterns)
