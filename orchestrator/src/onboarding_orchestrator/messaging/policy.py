"""RULE-01 for messages to a new joiner: none in quiet hours, at most N a day.

Pure functions on aware datetimes; the day and the clock are India time.
Messages to staff (HR, managers, buddies) are not limited here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class Rules:
    quiet_start: time = time(20, 0)
    quiet_end: time = time(9, 0)
    max_per_day: int = 3


@dataclass(frozen=True)
class Verdict:
    send_now: bool
    not_before: datetime | None = None  # set when send_now is False
    reason: str = ""


def _local(t: datetime) -> datetime:
    if t.tzinfo is None:
        raise ValueError("naive datetime")
    return t.astimezone(IST)


def in_quiet_hours(t: datetime, rules: Rules) -> bool:
    now = _local(t).time()
    start, end = rules.quiet_start, rules.quiet_end
    if start <= end:  # e.g. 13:00-14:00, same day
        return start <= now < end
    return now >= start or now < end  # wraps midnight, e.g. 20:00-09:00


def quiet_end_after(t: datetime, rules: Rules) -> datetime:
    """The first end of quiet hours at or after t."""
    local = _local(t)
    candidate = datetime.combine(local.date(), rules.quiet_end, IST)
    if candidate < local:
        candidate += timedelta(days=1)
    return candidate


def day_window(t: datetime) -> tuple[datetime, datetime]:
    """Start and end of t's India calendar day."""
    start = datetime.combine(_local(t).date(), time(0), IST)
    return start, start + timedelta(days=1)


def check_joiner_message(now: datetime, sent_today: int, rules: Rules) -> Verdict:
    if in_quiet_hours(now, rules):
        return Verdict(False, quiet_end_after(now, rules), "quiet_hours")
    if sent_today >= rules.max_per_day:
        _, tomorrow = day_window(now)
        return Verdict(False, quiet_end_after(tomorrow, rules), "daily_cap")
    return Verdict(True)
