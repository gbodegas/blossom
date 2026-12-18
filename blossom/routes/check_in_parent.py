# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The parent's page of the check-in's reminders: whether they are on, and Turn off.

These routes are mounted only where the check-in is served: on a household's server
started with ``BLOSSOM_CHECK_IN`` on, or on a check-in trial copy. Anywhere else neither
address answers, and the parent's home draws no link here. They sit in the family's tree,
so the gate keeps them to a parent and refuses a press from another origin.

The page says only whether reminders are on for a phone. Nothing of the enrolled device is
handed to the template: no address, no key, no id and no time.

Its one press, "Turn off reminders", is a plain form. Under the application's decision
lock it removes the enrolled device, whichever device presses it, and answers with a
redirect back to the page. It touches nothing else: no check-in, no save, no reminder mark
and no sign-in. The page is read afresh after it, so it says reminders are off only while
no device is enrolled. Nothing here logs.
"""

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from blossom.agent.runs import worker_to_the_end
from blossom.dependencies import ApplicationState, get_application_state
from blossom.routes.check_in import STYLE, kept
from blossom.routes.navigation import address
from blossom.templating import page_templates

templates = page_templates()

State = Annotated[ApplicationState, Depends(get_application_state)]

TEMPLATE: Final = "parent_check_in.html"
PAGE: Final = "/parent/check-in"
"""The page's address, which the parent's home links to where the check-in is served."""
TURN_OFF: Final = f"{PAGE}/turn-off"
"""Where the page's one form sends its press."""
OFF_WORD: Final = "off"
"""The word the redirect after a press carries, for the page to say what the press did."""
DONE: Final = address(PAGE, reminders=OFF_WORD)
"""Where a press is answered to."""
LINK_WORDS: Final = "Check-in reminders"
"""The words of the link on the parent's home and of the page's title. The page's
heading writes the same words, with a soft hyphen at the natural break of "reminders"."""
ON_FOR_A_PHONE: Final = "Reminders are on for a phone."
OFF_NOW: Final = "Reminders are off."
TURNED_OFF: Final = "Reminders were turned off."
"""What the page says after a press, while no device is enrolled."""
TURN_OFF_WORDS: Final = "Turn off reminders"
WHAT_IT_DOES: Final = (
    "Turning them off stops the homework check-in reminders. "
    "She can turn them on again on her phone, under Reminders on My week."
)
HOW_TO_TURN_ON: Final = "She can turn them on from her phone, under Reminders on My week."

router = APIRouter(prefix=PAGE, tags=["check-in"])


def link(state: ApplicationState) -> dict[str, str] | None:
    """The link the parent's home draws to this page, or ``None`` where the check-in is not
    served."""
    if not state.settings.check_in_served:
        return None
    return {"href": PAGE, "words": LINK_WORDS}


@router.get("", response_class=HTMLResponse, include_in_schema=False)
async def reminders(request: Request, state: State, reminders: str | None = None) -> Response:
    """The page: whether reminders are on for a phone, and the form that turns them off
    while they are. ``reminders`` is the word a press's redirect carried; the page says
    they were turned off only for that word and only while no device is enrolled."""
    async with state.decision_lock:
        enrolled = await worker_to_the_end(lambda: kept(state).device() is not None)
    return templates.TemplateResponse(
        request,
        TEMPLATE,
        {
            "page": "parent",
            "marks": state.settings.page_marks,
            "style": STYLE,
            "heading": LINK_WORDS,
            "on": enrolled,
            "said": TURNED_OFF if reminders == OFF_WORD and not enrolled else None,
            "stands": ON_FOR_A_PHONE if enrolled else OFF_NOW,
            "more": WHAT_IT_DOES if enrolled else HOW_TO_TURN_ON,
            "turn_off": TURN_OFF,
            "turn_off_words": TURN_OFF_WORDS,
            "home": "/parent",
        },
    )


@router.post("/turn-off", response_class=HTMLResponse, include_in_schema=False)
async def turn_off(state: State) -> Response:
    """The "Turn off reminders" press: remove the enrolled device, whichever it is, under
    the decision lock, and go back to the page. With none enrolled nothing is changed and
    the page says reminders are off, which is so."""
    async with state.decision_lock:
        await worker_to_the_end(kept(state).stop)
    return RedirectResponse(DONE, status_code=status.HTTP_303_SEE_OTHER)
