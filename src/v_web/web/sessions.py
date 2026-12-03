from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from v_web.database import SessionDep
from v_web.sessions import AuthenticationDenied, authenticate_activity, login, logout
from v_web.web.csrf import SESSION_COOKIE as COOKIE_NAME
from v_web.web.csrf import clear_form_cookie
from v_web.web.dependencies import SettingsDep
from v_web.web.security import PRIVATE_HEADERS, PrivateRoute
from v_web.web.templating import render

router = APIRouter(route_class=PrivateRoute)


@contextmanager
def session_store() -> Iterator[None]:
    try:
        yield
    except SQLAlchemyError:
        raise HTTPException(
            status_code=503, detail="Session storage is unavailable.", headers=PRIVATE_HEADERS
        ) from None


@router.get("/login", response_class=HTMLResponse)
def show_login(request: Request) -> Response:
    return render(request, "login.html")


@router.post("/login")
async def submit_login(request: Request, session: SessionDep, settings: SettingsDep) -> Response:
    async with request.form() as form:
        email, password = form.get("email"), form.get("password")
    try:
        if not isinstance(email, str) or not isinstance(password, str):
            raise AuthenticationDenied
        with session_store():
            token = await run_in_threadpool(
                login, session, email, password, request.cookies.get(COOKIE_NAME)
            )
    except AuthenticationDenied:
        return render(
            request, "login.html", {"error": "Invalid email or password."}, status_code=401
        )
    response = RedirectResponse("/account", status_code=303)
    clear_form_cookie(request, response)
    response.set_cookie(
        COOKIE_NAME, token, httponly=True, secure=not settings.allow_local_http_cookie,
        samesite="lax", path="/",
    )
    return response


@router.get("/account", response_class=HTMLResponse)
def show_account(request: Request, session: SessionDep) -> Response:
    try:
        with session_store(), session.begin():
            principal = authenticate_activity(session, request.cookies.get(COOKIE_NAME))
    except AuthenticationDenied:
        return render(request, "login.html", {"error": "Please sign in."}, status_code=401)
    return render(request, "account.html", {"role": principal.role.value})


@router.post("/logout")
def submit_logout(request: Request, session: SessionDep, settings: SettingsDep) -> Response:
    with session_store():
        logout(session, request.cookies.get(COOKIE_NAME))
    response = RedirectResponse("/login", status_code=303)
    clear_form_cookie(request, response)
    response.delete_cookie(
        COOKIE_NAME, httponly=True, secure=not settings.allow_local_http_cookie,
        samesite="lax", path="/",
    )
    return response
