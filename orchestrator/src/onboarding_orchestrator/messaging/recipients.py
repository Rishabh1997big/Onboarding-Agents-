"""Where a role's message goes for one joiner (docs/ARCHITECTURE.md, flow B).

- new_joiner: email; personal address before the joining date, work address from it.
- manager, mentor ...: the person set on the joiner (manager_id ...).
- fixed staff (pratishtha ...): people with that role, else EMAIL_<ROLE>.
Staff with a chat_user_id get Chat, others email.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import Audience, Channel, Joiner, Person
from ..people.roles import JOINER_PEOPLE
from ..settings import Settings


@dataclass(frozen=True)
class Recipient:
    channel: Channel
    audience: Audience
    address: str


def recipients(s: Session, j: Joiner, role: str, today: date, settings: Settings):
    """Where a role's message goes for this joiner; [] if nobody is set up for it."""
    if role == "new_joiner":
        email = j.work_email if j.work_email and today >= j.doj else j.personal_email
        return [Recipient(Channel.EMAIL, Audience.JOINER, email)]
    if role in JOINER_PEOPLE:
        pid = getattr(j, JOINER_PEOPLE[role])
        people = [p for p in [s.get(Person, pid) if pid else None] if p is not None]
    else:
        people = list(
            s.scalars(select(Person).where(Person.roles.contains([role])).order_by(Person.id))
        )
    if people:
        return [
            Recipient(Channel.CHAT, Audience.STAFF, p.chat_user_id)
            if p.chat_user_id
            else Recipient(Channel.EMAIL, Audience.STAFF, p.email)
            for p in people
        ]
    email = dict(settings.staff_emails).get(role)
    return [Recipient(Channel.EMAIL, Audience.STAFF, email)] if email else []
