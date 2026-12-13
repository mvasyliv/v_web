from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlmodel import Session, select

from v_web.account_profile import update_client_profile
from v_web.database import SessionDep
from v_web.email_change import (
    EmailChangeConflictError,
    InvalidEmailChangeError,
    request_email_change,
    verify_email_change,
)
from v_web.erasure import request_client_erasure
from v_web.mail import send_email_change_email
from v_web.models import Client, ErasureRequest, IdentityRole
from v_web.schemas import ClientRead, ClientUpdate, EmailChangeRequest
from v_web.sessions import AuthenticationDenied, Principal, authenticate_activity
from v_web.tokens import is_well_formed_token
from v_web.web.dependencies import EmailSenderDep, SettingsDep
from v_web.web.security import PRIVATE_HEADERS, PrivateRoute
from v_web.web.sessions import COOKIE_NAME, session_store
from v_web.web.templating import render

router = APIRouter(route_class=PrivateRoute)


@contextmanager
def _client_transaction(session: Session, request: Request) -> Iterator[Principal]:
    token = request.cookies.get(COOKIE_NAME)
    with session_store(), session.begin():
        try:
            principal = authenticate_activity(session, token)
        except AuthenticationDenied:
            raise HTTPException(401, "Please sign in.", headers=PRIVATE_HEADERS) from None
        if principal.role is not IdentityRole.CLIENT or principal.client_id is None:
            raise HTTPException(
                403, "Client access required.", headers=PRIVATE_HEADERS
            )
        yield principal


@router.get("/clients/me", response_model=ClientRead)
def show_own_profile(request: Request, session: SessionDep) -> ClientRead:
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        client = session.get(Client, client_id)
        if client is None:
            raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS)
        return ClientRead.model_validate(client)


@router.get("/profile", response_class=HTMLResponse)
def show_own_profile_page(request: Request, session: SessionDep) -> Response:
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        client = session.get(Client, client_id)
        if client is None:
            raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS)
        return render(request, "client_profile.html", {"client": client})


@router.post("/profile")
async def update_own_profile_page(request: Request, session: SessionDep) -> Response:
    async with request.form() as form:
        values = {
            "name": form.get("name"),
            "phone": form.get("phone"),
            "company": form.get("company"),
        }
    if any(not isinstance(value, str) for value in values.values()):
        raise HTTPException(422, "Enter valid profile information.", headers=PRIVATE_HEADERS)
    try:
        profile_update = ClientUpdate.model_validate(values)
    except ValidationError:
        with _client_transaction(session, request) as principal:
            client_id = principal.client_id
            if client_id is None:
                raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
            client = session.get(Client, client_id)
            if client is None:
                raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS)
            return render(
                request,
                "client_profile.html",
                {
                    "client": client,
                    "error": "Check the profile fields and try again.",
                    "values": {
                        field: value if isinstance(value, str) else ""
                        for field, value in values.items()
                    },
                },
                status_code=422,
            )
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        client = session.get(Client, client_id)
        if client is None:
            raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS)
        update_client_profile(session, client, profile_update)
    return RedirectResponse("/profile", status_code=303)


@router.get("/clients/me/erasure", response_class=HTMLResponse)
def show_own_erasure_request(request: Request, session: SessionDep) -> Response:
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        pending = session.exec(
            select(ErasureRequest).where(ErasureRequest.client_id == client_id)
        ).one_or_none()
        return render(
            request,
            "client_erasure_request.html",
            {"pending": pending is not None},
        )


@router.post("/clients/me/erasure")
def submit_own_erasure_request(request: Request, session: SessionDep) -> Response:
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        try:
            request_client_erasure(session, principal, client_id=client_id)
        except PermissionError:
            raise HTTPException(
                403,
                "A verified client identity is required to request erasure.",
                headers=PRIVATE_HEADERS,
            ) from None
        except LookupError:
            raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS) from None
    return RedirectResponse("/clients/me/erasure", status_code=303)


@router.patch("/clients/me", response_model=ClientRead)
def update_own_profile(
    update: ClientUpdate,
    request: Request,
    session: SessionDep,
) -> ClientRead:
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        client = session.get(Client, client_id)
        if client is None:
            raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS)
        return ClientRead.model_validate(
            update_client_profile(session, client, update)
        )


@router.post("/clients/me/email")
@router.post("/clients/me/email-change")
async def request_own_email_change(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    sender: EmailSenderDep,
    background_tasks: BackgroundTasks,
) -> Response:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    email: str | None = None
    if media_type == "application/json":
        try:
            body = await request.json()
            change = EmailChangeRequest.model_validate(body)
            email = change.email
        except ValidationError:
            raise HTTPException(422, "Enter a valid email address.", headers=PRIVATE_HEADERS)
    else:
        async with request.form() as form:
            form_email = form.get("email")
            email = form_email if isinstance(form_email, str) else None
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        if email is None:
            raise HTTPException(422, "Enter a valid email address.", headers=PRIVATE_HEADERS)
        try:
            request_data = await run_in_threadpool(
                request_email_change,
                session,
                identity_id=principal.identity_id,
                client_id=client_id,
                email=email,
            )
        except EmailChangeConflictError:
            raise HTTPException(409, "The email address is already in use.", headers=PRIVATE_HEADERS)
        except InvalidEmailChangeError:
            raise HTTPException(422, "Enter a valid email address.", headers=PRIVATE_HEADERS)
    background_tasks.add_task(
        send_email_change_email,
        sender,
        settings,
        email=request_data.email,
        token=request_data.token,
    )
    return RedirectResponse("/email-change/check-email", status_code=303)


@router.get("/email-change/check-email", response_class=HTMLResponse)
def show_email_change_acknowledgment(request: Request) -> Response:
    return render(request, "email_change_check_email.html")


@router.get("/email-change/verify", response_class=HTMLResponse)
def show_email_change_verification(request: Request) -> Response:
    token = request.query_params.get("token")
    if not is_well_formed_token(token):
        return render(request, "email_change_invalid.html", status_code=400)
    return render(request, "email_change_verify.html", {"token": token})


@router.post("/email-change/verify")
async def submit_email_change_verification(
    request: Request,
    session: SessionDep,
) -> Response:
    async with request.form() as form:
        token = form.get("token")
    if not isinstance(token, str) or not is_well_formed_token(token):
        return render(request, "email_change_invalid.html", status_code=400)
    try:
        await run_in_threadpool(verify_email_change, session, token)
    except EmailChangeConflictError:
        return render(request, "email_change_invalid.html", status_code=409)
    except InvalidEmailChangeError:
        return render(request, "email_change_invalid.html", status_code=400)
    return RedirectResponse("/email-change/complete", status_code=303)


@router.get("/email-change/complete", response_class=HTMLResponse)
def show_email_change_complete(request: Request) -> Response:
    return render(request, "email_change_complete.html")
