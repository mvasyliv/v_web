from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Request
from sqlmodel import Session

from v_web.database import SessionDep
from v_web.models import Client, IdentityRole
from v_web.schemas import ClientRead
from v_web.sessions import AuthenticationDenied, Principal, authenticate_activity
from v_web.web.security import PRIVATE_HEADERS, PrivateRoute
from v_web.web.sessions import COOKIE_NAME, session_store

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
        client = session.get(Client, principal.client_id)
        if client is None:
            raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS)
        return ClientRead.model_validate(client)
