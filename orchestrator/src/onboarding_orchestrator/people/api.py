"""/api/people: the staff the agent messages, and who looks after each joiner.

Like /api/joiners there is no sign-in yet (step 5); the actor is "api".
"""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from ..db import Person, get_session
from ..joiners.api import ACTOR, _errors, get_planner
from ..joiners.service import Conflict, Invalid, NotFound, Planner, get_joiner, today_ist
from ..settings import Settings, get_settings
from . import service
from .roles import JOINER_PEOPLE, STAFF_ROLES
from .schemas import PersonCreate, PersonUpdate

router = APIRouter(tags=["people"])


def _person(p: Person) -> dict[str, Any]:
    return {
        "id": p.id,
        "name": p.name,
        "email": p.email,
        "chat_user_id": p.chat_user_id,
        "phone": p.phone,
        "roles": p.roles,
        "channel": "chat" if p.chat_user_id else "email",
    }


@router.get("/api/people/roles")
def roles() -> dict[str, Any]:
    """Roles a person can hold, and the per-joiner ones set on each joiner."""
    return {"staff_roles": sorted(STAFF_ROLES), "per_joiner": JOINER_PEOPLE}


@router.post("/api/people", status_code=status.HTTP_201_CREATED)
def create(body: PersonCreate, s: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        return _person(service.create_person(s, body, ACTOR))
    except Conflict as e:
        raise _errors(e) from e


@router.get("/api/people")
def list_(
    role: str | None = Query(default=None), s: Session = Depends(get_session)
) -> list[dict[str, Any]]:
    return [_person(p) for p in service.list_people(s, role)]


@router.get("/api/people/{person_id}")
def detail(person_id: int, s: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        p = service.get_person(s, person_id)
    except NotFound as e:
        raise _errors(e) from e
    looks_after = [
        {
            "id": j.id,
            "name": j.name,
            "doj": j.doj,
            "as": [role for role, col in JOINER_PEOPLE.items() if getattr(j, col) == p.id],
        }
        for j in service.joiners_of(s, p.id)
    ]
    return _person(p) | {"joiners": looks_after}


@router.patch("/api/people/{person_id}")
def update(person_id: int, body: PersonUpdate, s: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        return _person(service.update_person(s, person_id, body, ACTOR))
    except (NotFound, Conflict, Invalid) as e:
        raise _errors(e) from e


@router.get("/api/joiners/{joiner_id}/people")
def joiner_people(
    joiner_id: int,
    today: date | None = None,
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Who gets this joiner's messages, role by role; `missing` is what HR must fill."""
    try:
        j = get_joiner(s, joiner_id)
    except NotFound as e:
        raise _errors(e) from e
    rows = service.coverage(s, j, planner.catalog, settings, today or today_ist())
    return {
        "joiner_id": j.id,
        "missing": [r["role"] for r in rows if r["source"] is None],
        "roles": rows,
    }
