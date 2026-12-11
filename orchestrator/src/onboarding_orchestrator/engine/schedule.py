"""Which tasks apply to a joiner, and when each is due."""

from __future__ import annotations

import calendar as _cal
from datetime import date, timedelta

from ..catalog.schema import Anchor, AppliesTo, Task
from .calendar import WorkCalendar
from .profile import JoinerProfile, WorkMode


def applies(task: Task, p: JoinerProfile) -> bool:
    if task.placeholder:
        return False
    match task.applies_to:
        case AppliesTo.ALL:
            return True
        case AppliesTo.VTS:
            return p.is_vts
        case AppliesTo.WFO:
            return p.work_mode == WorkMode.WFO
        case AppliesTo.FRESHER:
            return p.is_fresher
        case AppliesTo.SENIOR:
            return p.is_senior is not False  # unknown -> still ask
        case AppliesTo.FINANCE_HR:
            return p.is_finance_hr
    return False


def due_date(task: Task, p: JoinerProfile, cal: WorkCalendar) -> date | None:
    """Due date, or None for event-driven, monthly and placeholder tasks.

    Rules (tracker "Date rules"):
    - Stage 1 counts from the offer date, the rest from the DOJ, in calendar days;
      Day N in the PDF is DOJ + (N-1), already applied in the catalog offsets.
    - A date before the DOJ moves to the working day before; any other date to the
      working day after. A date never moves to before the offer was accepted
      (an offer accepted on a Saturday makes Stage 1 due on Monday, not Friday).
    - day_of_month: the next such day on or after the DOJ, not moved for weekends.
    """
    t = task.timing
    if task.placeholder:
        return None
    match t.anchor:
        case Anchor.OFFER_ACCEPTED | Anchor.DOJ:
            anchor = p.offer_accepted_on if t.anchor == Anchor.OFFER_ACCEPTED else p.doj
            raw = anchor + timedelta(days=t.offset_days or 0)
            if raw < p.doj:
                moved = cal.on_or_before(raw)
                return moved if moved >= p.offer_accepted_on else cal.on_or_after(raw)
            return cal.on_or_after(raw)
        case Anchor.DAY_OF_MONTH:
            return _next_day_of_month(p.doj, t.day or 1)
    return None  # event, monthly, tbc


def _next_day_of_month(start: date, day: int) -> date:
    y, m = start.year, start.month
    while True:
        last = _cal.monthrange(y, m)[1]
        d = date(y, m, min(day, last))
        if d >= start:
            return d
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
