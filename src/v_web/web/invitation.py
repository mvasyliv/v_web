from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from v_web.database import SessionDep
from v_web.invitation import InvalidInvitationError, accept_invitation
from v_web.passwords import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    InvalidPasswordError,
)
from v_web.tokens import is_well_formed_token
from v_web.web.security import PrivateRoute
from v_web.web.templating import render

router = APIRouter(route_class=PrivateRoute)

# Fixed messages: nothing the visitor typed is ever shown again.
_MISMATCH_MESSAGE = "The two passwords do not match."
_PASSWORD_MESSAGE = (
    f"Choose a password of {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters."
)


def _text_field(value: object) -> str:
    # Form values may also be uploaded files, which are never valid here.
    return value if isinstance(value, str) else ""


@router.get("/invitation/accept", response_class=HTMLResponse)
def show_invitation_form(request: Request) -> Response:
    # Opening the link only shows a form; the token is consumed by the POST, so mail
    # scanners that follow links cannot use up the invitation.
    token = request.query_params.get("token")
    if not is_well_formed_token(token):
        return render(request, "invitation_invalid.html", status_code=400)
    return render(request, "invitation_accept.html", {"token": token})


@router.post("/invitation/accept")
async def submit_invitation(request: Request, session: SessionDep) -> Response:
    async with request.form() as form:
        token = _text_field(form.get("token"))
        password = _text_field(form.get("password"))
        confirmation = _text_field(form.get("password_confirmation"))
    if not is_well_formed_token(token):
        return render(request, "invitation_invalid.html", status_code=400)
    if not password or not confirmation:
        return render(
            request,
            "invitation_accept.html",
            {"token": token, "error": _PASSWORD_MESSAGE},
            status_code=422,
        )
    if password != confirmation:
        return render(
            request,
            "invitation_accept.html",
            {"token": token, "error": _MISMATCH_MESSAGE},
            status_code=422,
        )
    try:
        await run_in_threadpool(accept_invitation, session, token, password)
    except InvalidPasswordError:
        return render(
            request,
            "invitation_accept.html",
            {"token": token, "error": _PASSWORD_MESSAGE},
            status_code=422,
        )
    except InvalidInvitationError:
        return render(request, "invitation_invalid.html", status_code=400)
    return RedirectResponse("/invitation/complete", status_code=303)


@router.get("/invitation/complete", response_class=HTMLResponse)
def show_invitation_result(request: Request) -> Response:
    return render(request, "invitation_done.html")
