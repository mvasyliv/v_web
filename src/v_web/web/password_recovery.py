from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from v_web.database import SessionDep
from v_web.mail import send_password_reset_email
from v_web.password_recovery import (
    InvalidPasswordResetError,
    request_password_reset,
    reset_password,
)
from v_web.passwords import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    InvalidPasswordError,
)
from v_web.tokens import is_well_formed_token
from v_web.web.dependencies import EmailSenderDep, SettingsDep
from v_web.web.security import PrivateRoute
from v_web.web.templating import render

router = APIRouter(route_class=PrivateRoute)

MISMATCH_MESSAGE = "The two passwords do not match."
PASSWORD_MESSAGE = (
    f"Choose a password of {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters."
)


@router.get("/password-recovery", response_class=HTMLResponse)
def show_password_recovery(request: Request) -> Response:
    return render(request, "password_recovery.html")


@router.post("/password-recovery")
async def submit_password_recovery(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    sender: EmailSenderDep,
    background_tasks: BackgroundTasks,
) -> Response:
    async with request.form() as form:
        email = form.get("email")
    if isinstance(email, str):
        reset = await run_in_threadpool(request_password_reset, session, email)
        if reset is not None:
            background_tasks.add_task(
                send_password_reset_email,
                sender,
                settings,
                email=reset.email,
                token=reset.token,
            )
    return RedirectResponse("/password-recovery/check-email", status_code=303)


@router.get("/password-recovery/check-email", response_class=HTMLResponse)
def show_password_recovery_acknowledgment(request: Request) -> Response:
    return render(request, "password_recovery_check_email.html")


@router.get("/password-recovery/reset", response_class=HTMLResponse)
def show_password_reset(request: Request) -> Response:
    token = request.query_params.get("token")
    if not is_well_formed_token(token):
        return render(request, "password_reset_invalid.html", status_code=400)
    return render(request, "password_reset.html", {"token": token})


@router.post("/password-recovery/reset")
async def submit_password_reset(request: Request, session: SessionDep) -> Response:
    async with request.form() as form:
        token = form.get("token")
        password = form.get("password")
        confirmation = form.get("password_confirmation")
    if not isinstance(token, str) or not is_well_formed_token(token):
        return render(request, "password_reset_invalid.html", status_code=400)
    if not isinstance(password, str) or not isinstance(confirmation, str):
        return render(
            request,
            "password_reset.html",
            {"token": token, "error": PASSWORD_MESSAGE},
            status_code=422,
        )
    password_text: str = password
    confirmation_text: str = confirmation
    if password_text != confirmation_text:
        return render(
            request,
            "password_reset.html",
            {"token": token, "error": MISMATCH_MESSAGE},
            status_code=422,
        )
    try:
        await run_in_threadpool(reset_password, session, token, password_text)
    except InvalidPasswordError:
        return render(
            request,
            "password_reset.html",
            {"token": token, "error": PASSWORD_MESSAGE},
            status_code=422,
        )
    except InvalidPasswordResetError:
        return render(request, "password_reset_invalid.html", status_code=400)
    return RedirectResponse("/password-recovery/complete", status_code=303)


@router.get("/password-recovery/complete", response_class=HTMLResponse)
def show_password_reset_complete(request: Request) -> Response:
    return render(request, "password_reset_complete.html")
