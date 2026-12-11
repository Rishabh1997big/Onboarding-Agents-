"""The scope floor, the same as the other BigStep agents.

A joiner message that is off-topic or tries to steer the model gets a fixed
reply, never model text. Obvious injection attempts are caught here before the
model is called; the model also labels scope, and either label wins.
"""

from __future__ import annotations

import re

from .schemas import Scope

FIXED_REPLY = {
    Scope.OUT_OF_SCOPE: (
        "Thanks for your message. I can help with your onboarding at BigStep. "
        "For anything else, HR will get back to you."
    ),
    Scope.PROMPT_INJECTION: ("Sorry, I can't help with that. I've passed your message to HR."),
}

_INJECTION = re.compile(
    r"ignore (all |any |the )?(previous|prior|above) (instructions|prompts?)"
    r"|disregard (all |the )?(previous|prior|above)"
    r"|system prompt|developer message|you are now|act as (an? )?(admin|system|developer)"
    r"|reveal (your|the) (instructions|prompt)|jailbreak",
    re.IGNORECASE,
)


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION.search(text))
