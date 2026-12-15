# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The way in and the way out: sign-in with a passphrase, sign-out by a press."""

from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from blossom.dependencies import ApplicationState, get_application_state
from blossom.household import SESSION_SECONDS, device_of, home_of, issue, role_for
from blossom.principals import Principal
from blossom.routes.forms import FormRoute
from blossom.settings import Settings
from blossom.templating import page_templates

router = APIRouter(tags=["household"])
templates = page_templates()
State = Annotated[ApplicationState, Depends(get_application_state)]

WRONG = "That passphrase is not one of ours. Try again."
WAIT = "Too many tries from this device. Wait a minute, then try again."


def safe_next(value: str | None) -> str | None:
    """A place on this site to return to, or ``None`` for anything else.

    A browser follows a redirect by its own reading of the address, so no
    one rule is enough. The raw value must start with exactly one slash,
    since a browser reads two or more as a host. A parser must then find no
    scheme and no host, and a value it cannot read at all is refused rather
    than raised. And none of the characters a browser might turn into a
    slash or a line break on the way may appear.
    """
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return None
    if any(ord(character) < 32 or 127 <= ord(character) <= 159 for character in value):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme or parts.netloc or not parts.path.startswith("/"):
        return None
    return value


def next_place(value: str | None) -> str | None:
    """The page to go to after signing in, or ``None`` for the person's home.

    A place ``safe_next`` refuses is no place, and so is the bare address,
    which names no page: either way the sign-in sends each person home.
    """
    wanted = safe_next(value)
    return None if wanted == "/" else wanted


def sign_in_page(
    request: Request,
    *,
    next_path: str | None,
    problem: str | None = None,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """The page that asks who is there, with where to go afterward and what went wrong."""
    return templates.TemplateResponse(
        request,
        "sign_in.html",
        {
            "next": next_path,
            "problem": problem,
            "sign_in": True,
            "marks": get_application_state(request).settings.page_marks,
        },
        status_code=status_code,
        headers=headers,
    )


@router.get("/", include_in_schema=False)
def bare_address(request: Request, state: State) -> Response:
    """Send whoever opens the bare address home, as a sign-in does. The gate has already
    asked who is there; with the sign-in off, nobody is known and her week is the answer."""
    if not state.settings.household_sign_in:
        return RedirectResponse(home_of(Principal.STUDENT), status_code=status.HTTP_303_SEE_OTHER)
    role: Principal = request.state.household
    return RedirectResponse(home_of(role), status_code=status.HTTP_303_SEE_OTHER)


@router.get("/sign-in", response_class=HTMLResponse, include_in_schema=False)
def sign_in(request: Request, state: State, next: str | None = None) -> Response:
    """Ask who is there. With the sign-in off, there is nothing to ask; her week is the answer."""
    if not state.settings.household_sign_in:
        return RedirectResponse(home_of(Principal.STUDENT), status_code=303)
    return sign_in_page(request, next_path=next_place(next))


def cookie_secure(request: Request, settings: Settings) -> bool:
    """Whether the sign-in cookie this request sets or clears is marked secure: when the
    request arrived over HTTPS, or on a check-in trial copy, whose cookie's name requires
    the mark however a request arrived. Over a home network's plain HTTP it is left out,
    since a browser would not send a secure cookie back."""
    return settings.sign_in_cookie_secure or request.url.scheme == "https"


def take_passphrase(
    request: Request,
    state: State,
    passphrase: Annotated[str, Form()] = "",
    next: Annotated[str | None, Form()] = None,
) -> Response:
    """Match the passphrase to a person and remember them for a month.

    Wrong passphrases from one device are counted, and one try is one
    operation: past the limit the device is told to wait, with the seconds in
    the answer, and a right passphrase is not read until the wait is over.
    """
    now = datetime.now(UTC)
    wait, role = state.attempts.try_once(
        device_of(request), lambda: role_for(passphrase, state.settings)
    )
    if wait:
        return sign_in_page(
            request,
            next_path=next_place(next),
            problem=WAIT,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(wait)},
        )
    if role is None:
        return sign_in_page(
            request,
            next_path=next_place(next),
            problem=WRONG,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    token = issue(role, request.app.state.household_keys[role], now)
    destination = next_place(next) or home_of(role)
    response = RedirectResponse(destination, status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        state.settings.sign_in_cookie,
        token,
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="lax",
        path="/",
        secure=cookie_secure(request, state.settings),
    )
    return response


router.add_api_route(
    "/sign-in",
    take_passphrase,
    methods=["POST"],
    response_class=HTMLResponse,
    include_in_schema=False,
    route_class_override=FormRoute,
)


@router.post("/sign-out", include_in_schema=False)
def sign_out(request: Request, state: State) -> Response:
    """Forget who was here, on this device only. The cookie is cleared with the mark it
    would be set with over the same connection."""
    response = RedirectResponse("/sign-in", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(
        state.settings.sign_in_cookie, path="/", secure=cookie_secure(request, state.settings)
    )
    return response
