"""What each agent takes and must return. Every field is capped; unknown fields
are refused. The model's answer is parsed into the *Out model, then checked
again by agents.py (links, numbers, intents) before anything leaves the service."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


def _text(n: int, min_length: int = 0):
    return Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=min_length, max_length=n)
    ]


class Scope(StrEnum):
    IN_SCOPE = "IN_SCOPE"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"
    PROMPT_INJECTION = "PROMPT_INJECTION"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


Facts = Annotated[dict[_text(40, 1), _text(300)], Field(max_length=40)]


# ---- drafter: rewrites a message HR's template produced, keeping every fact ----------


class DraftIn(_Strict):
    task_code: Annotated[str, StringConstraints(pattern=r"^ONB-\d{3}$")]
    task_name: _text(200)
    subject: _text(200, 1)
    body: _text(4000, 1)
    tone: Literal["friendly", "formal"] = "friendly"
    facts: Facts = Field(default_factory=dict)


class DraftOut(_Strict):
    scope: Scope
    subject: _text(200)
    body: _text(4000)


# ---- reply: answers a joiner's message, or routes it -------------------------------


class Intent(_Strict):
    name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.]{0,40}$")]
    meaning: _text(200, 1)


class ReplyIn(_Strict):
    message: _text(2000, 1)
    joiner_first: _text(100, 1)
    facts: Facts = Field(default_factory=dict)
    intents: Annotated[list[Intent], Field(max_length=20)] = Field(default_factory=list)


class ReplyOut(_Strict):
    scope: Scope
    intent: _text(41)  # one of the given intents, or "" for none
    reply: _text(1000)


# ---- summarizer: a short summary on top of a report ---------------------------------


class SummaryIn(_Strict):
    kind: Literal["daily", "readiness", "weekly", "monthly"]
    subject: _text(200, 1)
    body: _text(20000, 1)


class SummaryOut(_Strict):
    scope: Scope
    headline: _text(200)
    body: _text(3000)


AGENTS: dict[str, tuple[type[BaseModel], type[BaseModel]]] = {
    "drafter": (DraftIn, DraftOut),
    "reply": (ReplyIn, ReplyOut),
    "summarizer": (SummaryIn, SummaryOut),
}


class InvokeRequest(_Strict):
    agent: Literal["drafter", "reply", "summarizer"]
    input: dict[str, Any]


class InvokeResponse(BaseModel):
    ok: bool  # False: use your fixed text (reason says why)
    agent: str
    output: dict[str, Any] | None = None
    scope: Scope | None = None
    reason: str = ""
    attempts: int = 0
