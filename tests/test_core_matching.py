from __future__ import annotations

from app.core.matching import event_matches, is_valid_event_pattern, is_valid_event_type


def test_catch_all_pattern_matches_everything():
    assert event_matches(["*"], "invoice.paid")
    assert event_matches(["*"], "anything_at_all")


def test_prefix_wildcard_pattern():
    assert event_matches(["invoice.*"], "invoice.paid")
    assert event_matches(["invoice.*"], "invoice.payment_failed")
    assert event_matches(["invoice.*"], "invoice.paid.extra")
    assert not event_matches(["invoice.*"], "invoice")
    assert not event_matches(["invoice.*"], "order.created")


def test_exact_pattern():
    assert event_matches(["order.created"], "order.created")
    assert not event_matches(["order.created"], "order.created.extra")
    assert not event_matches(["order.created"], "order.updated")


def test_multiple_patterns_any_match():
    assert event_matches(["order.created", "invoice.*"], "invoice.paid")
    assert event_matches(["order.created", "invoice.*"], "order.created")
    assert not event_matches(["order.created", "invoice.*"], "user.signup")


def test_empty_or_missing_patterns_match_nothing():
    assert not event_matches([], "invoice.paid")
    assert not event_matches(None, "invoice.paid")


def test_event_type_validation():
    for value in ("invoice.paid", "user_created", "a-b.c.d1", "endpoint.ping", "A" * 100):
        assert is_valid_event_type(value), value
    for value in ("", "has space", "star*", "?query", ".leading", "-leading", "a" * 101, "кириллица"):
        assert not is_valid_event_type(value), value


def test_event_pattern_validation():
    for value in ("*", "invoice.*", "order.created", "a_b-c.d", "*.*", "x" * 100):
        assert is_valid_event_pattern(value), value
    for value in ("", "has space", "a?b", "a[b]", "a/b", "x" * 101):
        assert not is_valid_event_pattern(value), value
