"""What /api/people accepts. Unknown fields are rejected."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict

from ..joiners.schemas import Email, Text
from .roles import JOINER_PEOPLE, STAFF_ROLES


def _roles(v: list[str]) -> list[str]:
    v = list(dict.fromkeys(r.strip().lower() for r in v))
    per_joiner = sorted(set(v) & set(JOINER_PEOPLE))
    if per_joiner:
        raise ValueError(
            f"{per_joiner} are set on each joiner (e.g. manager_id), not on the person"
        )
    unknown = sorted(set(v) - STAFF_ROLES)
    if unknown:
        raise ValueError(f"unknown roles {unknown}; allowed: {sorted(STAFF_ROLES)}")
    return v


Roles = Annotated[list[str], AfterValidator(_roles)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PersonCreate(_Strict):
    name: Text
    email: Email
    chat_user_id: Text | None = None  # e.g. users/1234567890; then Chat instead of email
    phone: Text | None = None  # shared with the joiner, e.g. when introducing a buddy
    roles: Roles = []


class PersonUpdate(_Strict):
    """Send only the fields that change; chat_user_id: null clears it."""

    name: Text | None = None
    email: Email | None = None
    chat_user_id: Text | None = None
    phone: Text | None = None
    roles: Roles | None = None
