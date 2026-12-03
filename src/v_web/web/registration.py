from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from v_web.database import SessionDep
from v_web.invitation import InvitationRequest
from v_web.mail import send_invitation_email, send_verification_email
from v_web.passwords import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH
from v_web.registration import (
    InvalidVerificationError,
    register_client,
    verify_registration,
)
from v_web.schemas import ClientRegistration
from v_web.schemas.client import COMPANY_MAX_LENGTH, NAME_MAX_LENGTH
from v_web.tokens import is_well_formed_token
from v_web.web.dependencies import EmailSenderDep, SettingsDep
from v_web.web.security import PrivateRoute
from v_web.web.templating import render

router = APIRouter(route_class=PrivateRoute)

# Fixed messages per field: validator messages can quote the rejected input.
_FIELD_MESSAGES = {
    "name": f"Enter your name using at most {NAME_MAX_LENGTH} characters.",
    "email": "Enter a valid email address.",
    "phone": "Enter a valid phone number or leave the field empty.",
    "company": (
        f"Enter a company name of at most {COMPANY_MAX_LENGTH} characters or leave it empty."
    ),
    "password": (
        f"Choose a password of {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters."
    ),
}
_GENERAL_MESSAGE = "The form could not be processed. Reload the page and try again."


def _form_fields(form: FormData) -> dict[str, Any] | None:
    fields: dict[str, Any] = {}
    for key, value in form.multi_items():
        if key == "csrf_token":
            continue
        if key in fields:
            return None
        fields[key] = value
    return fields


def _error_messages(error: ValidationError) -> list[str]:
    messages: list[str] = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        location = item["loc"][0] if item["loc"] else None
        message = (
            _FIELD_MESSAGES.get(location, _GENERAL_MESSAGE)
            if isinstance(location, str)
            else _GENERAL_MESSAGE
        )
        if message not in messages:
            messages.append(message)
    return messages


@router.get("/register", response_class=HTMLResponse)
def show_registration_form(request: Request) -> Response:
    return render(request, "register.html")


@router.post("/register")
async def submit_registration(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    sender: EmailSenderDep,
    background_tasks: BackgroundTasks,
) -> Response:
    async with request.form() as form:
        fields = _form_fields(form)
    if fields is None:
        return render(request, "register.html", {"errors": [_GENERAL_MESSAGE]}, status_code=422)
    try:
        registration = ClientRegistration.model_validate(fields)
    except ValidationError as error:
        # Submitted values are deliberately not shown again.
        return render(request, "register.html", {"errors": _error_messages(error)}, status_code=422)

    pending = await run_in_threadpool(register_client, session, registration)
    if pending is not None:
        # Owner-created, unclaimed records receive an invitation instead of a verification.
        send = (
            send_invitation_email
            if isinstance(pending, InvitationRequest)
            else send_verification_email
        )
        background_tasks.add_task(
            send,
            sender,
            settings,
            email=pending.email,
            token=pending.token,
        )
    # The same response for new, repeated, and unusable addresses.
    return RedirectResponse("/register/check-email", status_code=303)


@router.get("/register/check-email", response_class=HTMLResponse)
def show_registration_acknowledgment(request: Request) -> Response:
    return render(request, "register_check_email.html")


@router.get("/register/verify", response_class=HTMLResponse)
def show_verification_form(request: Request) -> Response:
    # Opening the link only shows a form; the token is consumed by the POST.
    token = request.query_params.get("token")
    if not is_well_formed_token(token):
        return render(request, "verify_invalid.html", status_code=400)
    return render(request, "verify.html", {"token": token})


@router.post("/register/verify")
async def submit_verification(request: Request, session: SessionDep) -> Response:
    async with request.form() as form:
        token = form.get("token")
        password = form.get("password")
    if not isinstance(token, str) or not is_well_formed_token(token):
        return render(request, "verify_invalid.html", status_code=400)
    try:
        await run_in_threadpool(
            verify_registration, session, token, password if isinstance(password, str) else ""
        )
    except InvalidVerificationError:
        return render(request, "verify.html", {"token": token, "failed": True}, status_code=400)
    return RedirectResponse("/register/verified", status_code=303)


@router.get("/register/verified", response_class=HTMLResponse)
def show_verification_result(request: Request) -> Response:
    return render(request, "verify_done.html")
