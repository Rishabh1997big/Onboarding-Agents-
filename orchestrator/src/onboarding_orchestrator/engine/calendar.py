"""Working-day calendar: weekends (Saturday, Sunday) plus company holidays."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import yaml

_ONE_DAY = timedelta(days=1)
_DEFAULT_PATH = Path(__file__).resolve().parents[4] / "config" / "holidays.yaml"


@dataclass(frozen=True)
class WorkCalendar:
    holidays: frozenset[date] = frozenset()

    @classmethod
    def with_holidays(cls, days: Iterable[date]) -> WorkCalendar:
        return cls(frozenset(days))

    def is_working_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def on_or_before(self, d: date) -> date:
        """The working day on `d`, or the closest one before it."""
        while not self.is_working_day(d):
            d -= _ONE_DAY
        return d

    def on_or_after(self, d: date) -> date:
        """The working day on `d`, or the closest one after it."""
        while not self.is_working_day(d):
            d += _ONE_DAY
        return d

    def working_days_between(self, start: date, end: date) -> int:
        """Working days in (start, end]. 0 when end is on or before start.

        Used for "working days late": due Monday, today Thursday -> 3.
        """
        n, d = 0, start
        while d < end:
            d += _ONE_DAY
            if self.is_working_day(d):
                n += 1
        return n


def load_calendar(path: Path | str | None = None) -> WorkCalendar:
    """Read config/holidays.yaml (or HOLIDAYS_PATH)."""
    p = Path(path or os.environ.get("HOLIDAYS_PATH", _DEFAULT_PATH))
    with p.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    days = []
    for item in data.get("holidays") or []:
        d = item["date"] if isinstance(item, dict) else item
        if not isinstance(d, date):
            raise ValueError(f"holiday date must be YYYY-MM-DD, got {d!r}")
        days.append(d)
    return WorkCalendar.with_holidays(days)
