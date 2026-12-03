import hmac
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, Path, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlmodel import Session

from v_web.account_access import set_client_block
from v_web.database import SessionDep
from v_web.models import AccountStatus, Client, IdentityRole
from v_web.sessions import AuthenticationDenied, Principal, authenticate_activity
from v_web.web.security import PRIVATE_HEADERS, PrivateRoute
from v_web.web.sessions import COOKIE_NAME, session_store
from v_web.web.templating import render

router = APIRouter(prefix="/owner/clients", route_class=PrivateRoute)
ClientId = Annotated[int, Path(gt=0, le=2**63 - 1)]
Action = Literal["block", "unblock"]


@contextmanager
def _owner_transaction(session: Session, request: Request) -> Iterator[tuple[Principal, str]]:
    token = request.cookies.get(COOKIE_NAME)
    with session_store(), session.begin():
        try:
            actor = authenticate_activity(session, token)
        except AuthenticationDenied:
            raise HTTPException(401, "Please sign in.", headers=PRIVATE_HEADERS) from None
        if actor.role != IdentityRole.OWNER:
            raise HTTPException(403, "Owner access required.", headers=PRIVATE_HEADERS)
        assert token is not None
        yield actor, token


def _client(session: Session, client_id: int) -> Client:
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(404, "Client not found.", headers=PRIVATE_HEADERS)
    return client


def _csrf(token: str, client_id: int, action: Action) -> str:
    message = f"csrf:owner:client:{client_id}:{action}".encode("ascii")
    return hmac.digest(token.encode("ascii"), message, "sha256").hex()


@router.get("/{client_id}/access", response_class=HTMLResponse)
def show_access(request: Request, session: SessionDep, client_id: ClientId) -> Response:
    with _owner_transaction(session, request) as (_, token):
        client = _client(session, client_id)
        action: Action = "unblock" if client.account_status == AccountStatus.BLOCKED else "block"
        return render(request, "client_access.html", {
            "client": client, "action": action, "csrf_token": _csrf(token, client_id, action),
        })


@router.post("/{client_id}/access/{action}")
def change_access(
    request: Request, session: SessionDep, client_id: ClientId, action: Action,
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    with _owner_transaction(session, request) as (actor, token):
        if not csrf_token.isascii() or not hmac.compare_digest(csrf_token, _csrf(token, client_id, action)):
            raise HTTPException(403, "Invalid form token.", headers=PRIVATE_HEADERS)
        set_client_block(session, actor, _client(session, client_id), blocked=action == "block")
    return RedirectResponse(f"/owner/clients/{client_id}/access", status_code=303)
