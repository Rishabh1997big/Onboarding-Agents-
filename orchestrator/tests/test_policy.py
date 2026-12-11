"""RULE-01: quiet hours 8 PM to 9 AM (India time), at most 3 joiner messages a day."""

from __future__ import annotations

from datetime import UTC, datetime, time

import pytest

from onboarding_orchestrator.messaging.policy import (
    IST,
    Rules,
    check_joiner_message,
    day_window,
    in_quiet_hours,
    quiet_end_after,
)

R = Rules()


def at(h: int, m: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=IST)


@pytest.mark.parametrize(
    ("t", "quiet"),
    [
        (at(8, 59), True),
        (at(9, 0), False),
        (at(13, 0), False),
        (at(19, 59), False),
        (at(20, 0), True),
        (at(23, 59), True),
        (at(0, 0), True),
    ],
)
def test_quiet_hours_boundaries(t, quiet):
    assert in_quiet_hours(t, R) is quiet


def test_uses_india_time_not_utc():
    # 15:00 UTC is 20:30 in India: quiet.
    assert in_quiet_hours(datetime(2026, 12, 14, 15, 0, tzinfo=UTC), R)
    assert not in_quiet_hours(datetime(2026, 12, 14, 5, 0, tzinfo=UTC), R)  # 10:30 IST


def test_naive_datetime_is_refused():
    with pytest.raises(ValueError):
        in_quiet_hours(datetime(2026, 12, 14, 10, 0), R)


def test_evening_waits_for_next_morning():
    v = check_joiner_message(at(20, 0), 0, R)
    assert not v.send_now and v.reason == "quiet_hours"
    assert v.not_before == at(9, 0, day=15)


def test_early_morning_waits_for_same_morning():
    assert check_joiner_message(at(8, 59), 0, R).not_before == at(9, 0)


def test_cap_allows_three_then_waits_for_tomorrow():
    assert check_joiner_message(at(10), 2, R).send_now
    v = check_joiner_message(at(10), 3, R)
    assert not v.send_now and v.reason == "daily_cap"
    assert v.not_before == at(9, 0, day=15)


def test_quiet_hours_that_do_not_wrap_midnight():
    lunch = Rules(quiet_start=time(13), quiet_end=time(14))
    assert in_quiet_hours(at(13, 30), lunch) and not in_quiet_hours(at(20), lunch)
    assert quiet_end_after(at(13, 30), lunch) == at(14)


def test_day_window_is_india_day():
    start, end = day_window(datetime(2026, 12, 14, 19, 0, tzinfo=UTC))  # 00:30 IST on the 15th
    assert start == at(0, 0, day=15) and end == at(0, 0, day=16)
