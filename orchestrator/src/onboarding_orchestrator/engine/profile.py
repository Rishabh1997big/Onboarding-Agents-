"""The joiner facts the engine needs (a subset of the full joiner record)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class WorkMode(StrEnum):
    WFO = "wfo"  # office joiner
    WFH = "wfh"  # from home (hybrid is treated as WFH until HR answers Open Question #14)


@dataclass(frozen=True)
class JoinerProfile:
    offer_accepted_on: date
    doj: date
    work_mode: WorkMode
    is_vts: bool = False
    is_fresher: bool = False
    # None = Pratishtha has not answered yet. ONB-037 stays applicable while
    # unknown, so the question "is this joiner senior?" is actually asked.
    is_senior: bool | None = None
    is_finance_hr: bool = False

    def __post_init__(self) -> None:
        if self.offer_accepted_on > self.doj:
            raise ValueError("offer accepted date is after the date of joining")
