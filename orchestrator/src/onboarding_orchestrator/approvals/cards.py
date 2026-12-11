"""Chat cards (cardsV2) with buttons, sent as the shared HR Assistant app.

Clicks go to the shared 1:1 router (CHAT_ROUTER_URL), which forwards those with
``app=onboarding`` and an ``fn`` from ACTIONS to our POST /chat/actions. The set
must match the router's allowlist for this app (CHAT_ACTION_NAMES); a button whose
``fn`` the router does not know is never delivered.
"""

from __future__ import annotations

from typing import Any

APPROVE, HOLD, REJECT, EDIT = "ob_approve", "ob_hold", "ob_reject", "ob_edit"
YES, NO, MATCH, MISMATCH, DONE = "ob_yes", "ob_no", "ob_match", "ob_mismatch", "ob_done"
ACTIONS = frozenset({APPROVE, HOLD, REJECT, EDIT, YES, NO, MATCH, MISMATCH, DONE})
DECISIONS = {APPROVE: "approve", HOLD: "hold", REJECT: "reject"}
ANSWERS = {YES: "yes", NO: "no", MATCH: "match", MISMATCH: "mismatch"}


def button(label: str, fn: str, router_url: str, app_id: str, **params: Any) -> dict[str, Any]:
    pairs = [{"key": "app", "value": app_id}, {"key": "fn", "value": fn}]
    pairs += [{"key": k, "value": str(v)} for k, v in params.items()]
    return {"text": label, "onClick": {"action": {"function": router_url, "parameters": pairs}}}


def review_card(
    approval_id: int,
    *,
    title: str,
    joiner: str,
    subject: str,
    body: str,
    router_url: str,
    app_id: str,
) -> list[dict[str, Any]]:
    def b(label: str, fn: str) -> dict[str, Any]:
        return button(label, fn, router_url, app_id, approval=approval_id)

    return [
        {
            "cardId": f"ob-approval-{approval_id}",
            "card": {
                "header": {"title": f"Please review: {title}", "subtitle": f"For {joiner}"},
                "sections": [
                    {
                        "widgets": [
                            {"decoratedText": {"topLabel": "Subject", "text": subject}},
                            {"textParagraph": {"text": body.replace("\n", "<br>")}},
                            {
                                "buttonList": {
                                    "buttons": [
                                        b("Approve", APPROVE),
                                        b("Hold", HOLD),
                                        b("Reject", REJECT),
                                    ]
                                }
                            },
                        ]
                    }
                ],
            },
        }
    ]


# An answer's button: the router knows only these fn names, so other answers ride on
# ob_yes / ob_no with the real answer in the `answer` parameter (e.g. happy / unhappy).
ANSWER_FN = {
    "yes": YES,
    "no": NO,
    "match": MATCH,
    "mismatch": MISMATCH,
    "approve": APPROVE,
    "hold": HOLD,
    "reject": REJECT,
}


def answer_fn(answer: str, index: int) -> str:
    return ANSWER_FN.get(answer, YES if index == 0 else NO)


def question_card(
    task_instance_id: int,
    *,
    card_id: str,
    title: str,
    text: str,
    answers: list[str],
    router_url: str,
    app_id: str,
) -> list[dict[str, Any]]:
    """A message with one button per answer; a click records the answer on the task."""
    buttons = [
        button(
            a.replace("_", " ").capitalize(),
            answer_fn(a, i),
            router_url,
            app_id,
            task=task_instance_id,
            answer=a,
        )
        for i, a in enumerate(answers)
    ]
    return _text_card(card_id, title, text, buttons)


def done_button_card(
    task_instance_id: int,
    *,
    card_id: str,
    title: str,
    text: str,
    label: str,
    router_url: str,
    app_id: str,
) -> list[dict[str, Any]]:
    """A message with one Done (or Signed) button that completes the task."""
    b = button(label, DONE, router_url, app_id, task=task_instance_id)
    return _text_card(card_id, title, text, [b])


def _text_card(card_id: str, title: str, text: str, buttons: list[dict]) -> list[dict[str, Any]]:
    return [
        {
            "cardId": card_id,
            "card": {
                "header": {"title": title},
                "sections": [
                    {
                        "widgets": [
                            {"textParagraph": {"text": text.replace("\n", "<br>")}},
                            {"buttonList": {"buttons": buttons}},
                        ]
                    }
                ],
            },
        }
    ]


def done_card(title: str, rows: list[tuple[str, str]] = ()) -> list[dict[str, Any]]:
    widgets = [{"decoratedText": {"topLabel": k, "text": v}} for k, v in rows if v]
    card: dict[str, Any] = {"header": {"title": title}}
    if widgets:
        card["sections"] = [{"widgets": widgets}]
    return [{"cardId": "ob-done", "card": card}]


def update_response(cards_v2: list[dict[str, Any]]) -> dict[str, Any]:
    """Add-on click answer: replace the clicked card in place."""
    return {
        "hostAppDataAction": {
            "chatDataAction": {"updateMessageAction": {"message": {"cardsV2": cards_v2}}}
        }
    }
