from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal, cast

from fastapi import APIRouter, BackgroundTasks, HTTPException, Path, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import func
from sqlmodel import Session, select

from v_web.account_access import set_client_block
from v_web.account_profile import update_client_profile
from v_web.cooperation import (
    OpenOrdersPreventCooperationEnd,
    end_cooperation,
    reactivate_cooperation,
)
from v_web.database import SessionDep
from v_web.email_change import (
    EmailChangeConflictError,
    InvalidEmailChangeError,
    request_email_change,
)
from v_web.erasure import (
    ErasureRequestNotFound,
    approve_client_erasure,
    pending_erasure_request,
)
from v_web.invitation import (
    AlreadyClaimedError,
    ClientEmailInUseError,
    ClientNotFoundError,
    create_client_by_owner,
    reissue_invitation,
)
from v_web.mail import send_email_change_email, send_invitation_email
from v_web.models import (
    AccountStatus,
    Client,
    CooperationStatus,
    ErasureRequest,
    Identity,
    Order,
    OrderStatus,
)
from v_web.schemas import (
    ClientCreate,
    ClientPage,
    ClientRead,
    ClientUpdate,
    EmailChangeRequest,
)
from v_web.sessions import AuthenticationDenied, Principal, authenticate_activity
from v_web.web.authorization import require_owner
from v_web.web.dependencies import EmailSenderDep, SettingsDep
from v_web.web.security import PRIVATE_HEADERS, PrivateRoute
from v_web.web.sessions import COOKIE_NAME, session_store
from v_web.web.templating import render

router = APIRouter(prefix="/owner/clients", route_class=PrivateRoute)
ClientId = Annotated[int, Path(gt=0, le=2**63 - 1)]
Action = Literal["block", "unblock"]


@contextmanager
def _owner_transaction(session: Session, request: Request) -> Iterator[Principal]:
    token = request.cookies.get(COOKIE_NAME)
    with session_store(), session.begin():
        try:
            actor = authenticate_activity(session, token)
        except AuthenticationDenied:
            raise HTTPException(
                401, "Please sign in.", headers=PRIVATE_HEADERS
            ) from None
        require_owner(actor)
        yield actor


def _client(session: Session, client_id: int) -> Client:
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(404, "Client not found.", headers=PRIVATE_HEADERS)
    return client


@router.get("", response_model=ClientPage)
def list_clients(
    request: Request,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    cooperation_status: CooperationStatus | None = None,
) -> ClientPage:
    with _owner_transaction(session, request):
        filters = (
            [Client.cooperation_status == cooperation_status]
            if cooperation_status is not None
            else []
        )
        total = cast(
            int,
            session.exec(
                select(func.count()).select_from(Client).where(*filters)
            ).one(),
        )
        clients = session.exec(
            select(Client)
            .where(*filters)
            .order_by(Client.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return ClientPage(
            items=[ClientRead.model_validate(client) for client in clients],
            total=total,
            page=page,
            page_size=page_size,
        )


@router.get("/erasure-requests", response_class=HTMLResponse)
def list_erasure_requests(request: Request, session: SessionDep) -> Response:
    with _owner_transaction(session, request):
        requests = session.exec(
            select(ErasureRequest, Client)
            .join(Client, Client.id == ErasureRequest.client_id)
            .order_by(ErasureRequest.requested_at, ErasureRequest.id)
        ).all()
        return render(request, "owner_erasure_requests.html", {"requests": requests})


@router.get("/erasure-requests/{client_id}", response_class=HTMLResponse)
def review_erasure_request(
    request: Request, session: SessionDep, client_id: ClientId, settings: SettingsDep
) -> Response:
    with _owner_transaction(session, request):
        try:
            erasure_request = pending_erasure_request(session, client_id)
        except ErasureRequestNotFound:
            raise HTTPException(
                404, "Erasure request not found.", headers=PRIVATE_HEADERS
            ) from None
        client = _client(session, client_id)
        order_count = cast(
            int,
            session.exec(
                select(func.count())
                .select_from(Order)
                .where(Order.client_id == client_id)
            ).one(),
        )
        open_order_count = cast(
            int,
            session.exec(
                select(func.count())
                .select_from(Order)
                .where(
                    Order.client_id == client_id,
                    Order.status.in_((OrderStatus.NEW, OrderStatus.IN_PROGRESS)),
                )
            ).one(),
        )
        return render(
            request,
            "owner_erasure_review.html",
            {
                "client": client,
                "erasure_request": erasure_request,
                "order_count": order_count,
                "open_order_count": open_order_count,
                "settings": settings,
            },
        )


@router.post("/erasure-requests/{client_id}/approve")
def approve_erasure_request(
    request: Request, session: SessionDep, client_id: ClientId, settings: SettingsDep
) -> Response:
    try:
        with _owner_transaction(session, request):
            if not settings.erasure_enabled:
                raise HTTPException(
                    503,
                    "Client erasure is disabled until retention and backup safeguards are configured.",
                    headers=PRIVATE_HEADERS,
                )
            approve_client_erasure(session, client_id)
    except ErasureRequestNotFound:
        raise HTTPException(
            404, "Erasure request not found.", headers=PRIVATE_HEADERS
        ) from None
    return RedirectResponse("/owner/clients/erasure-requests", status_code=303)


@router.get("/manage", response_class=HTMLResponse)
def manage_clients(
    request: Request,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    cooperation_status: CooperationStatus | None = None,
    notice: str | None = None,
) -> Response:
    with _owner_transaction(session, request):
        page_size = 20
        filters = (
            [Client.cooperation_status == cooperation_status]
            if cooperation_status is not None
            else []
        )
        total = cast(
            int,
            session.exec(
                select(func.count()).select_from(Client).where(*filters)
            ).one(),
        )
        clients = session.exec(
            select(Client)
            .where(*filters)
            .order_by(Client.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return render(
            request,
            "owner_clients.html",
            {
                "clients": clients,
                "page": page,
                "page_size": page_size,
                "total": total,
                "cooperation_status": cooperation_status.value
                if cooperation_status
                else "",
                "notice": notice,
            },
        )


@router.get("/manage/new", response_class=HTMLResponse)
def show_create_client(request: Request, session: SessionDep) -> Response:
    with _owner_transaction(session, request):
        return render(request, "owner_client_new.html")


@router.post("/manage/new")
async def create_client_page(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    sender: EmailSenderDep,
    background_tasks: BackgroundTasks,
) -> Response:
    async with request.form() as form:
        entries = [
            (key, value) for key, value in form.multi_items() if key != "csrf_token"
        ]
    with _owner_transaction(session, request):
        fields = {key for key, _value in entries}
        if (
            fields - {"name", "email", "phone", "company"}
            or len(fields) != len(entries)
            or any(not isinstance(value, str) for _key, value in entries)
        ):
            return render(
                request,
                "owner_client_new.html",
                {"error": "Check the client details and try again."},
                status_code=422,
            )
        values = dict(entries)
        try:
            data = ClientCreate.model_validate(values)
        except ValidationError:
            return render(
                request,
                "owner_client_new.html",
                {"error": "Check the client details and try again."},
                status_code=422,
            )
    try:
        invitation = await run_in_threadpool(create_client_by_owner, session, data)
    except ClientEmailInUseError:
        return render(
            request,
            "owner_client_new.html",
            {"error": "A client already uses that email address."},
            status_code=409,
        )
    background_tasks.add_task(
        send_invitation_email,
        sender,
        settings,
        email=invitation.email,
        token=invitation.token,
    )
    return RedirectResponse(
        "/owner/clients/manage?notice=invitation-created", status_code=303
    )


@router.get("/manage/{client_id}", response_class=HTMLResponse)
def show_client_page(
    request: Request,
    session: SessionDep,
    client_id: ClientId,
    notice: str | None = None,
) -> Response:
    with _owner_transaction(session, request):
        client = _client(session, client_id)
        identity = session.exec(
            select(Identity).where(Identity.client_id == client_id)
        ).one_or_none()
        return render(
            request,
            "owner_client_detail.html",
            {
                "client": client,
                "identity": identity,
                "end_path": f"/owner/clients/{client_id}/cooperation/end",
                "reactivate_path": (
                    f"/owner/clients/{client_id}/cooperation/reactivate"
                ),
                "access_path": f"/owner/clients/{client_id}/access",
                "end_page_path": (f"/owner/clients/manage/{client_id}/cooperation/end"),
                "reactivate_page_path": (
                    f"/owner/clients/manage/{client_id}/cooperation/reactivate"
                ),
                "notice": notice,
            },
        )


@router.post("/manage/{client_id}/invitation/resend")
async def resend_client_invitation_page(
    request: Request,
    session: SessionDep,
    client_id: ClientId,
    settings: SettingsDep,
    sender: EmailSenderDep,
    background_tasks: BackgroundTasks,
) -> Response:
    with _owner_transaction(session, request):
        client = _client(session, client_id)
        email = client.email
    try:
        invitation = await run_in_threadpool(reissue_invitation, session, email)
    except AlreadyClaimedError, ClientNotFoundError:
        raise HTTPException(
            409,
            "This client no longer needs an account invitation.",
            headers=PRIVATE_HEADERS,
        ) from None
    background_tasks.add_task(
        send_invitation_email,
        sender,
        settings,
        email=invitation.email,
        token=invitation.token,
    )
    return RedirectResponse(
        f"/owner/clients/manage/{client_id}?notice=invitation-resent",
        status_code=303,
    )


@router.get("/manage/{client_id}/cooperation/end", response_class=HTMLResponse)
def show_end_cooperation_page(
    request: Request, session: SessionDep, client_id: ClientId
) -> Response:
    with _owner_transaction(session, request):
        return render(
            request,
            "client_cooperation_end.html",
            {"client": _client(session, client_id), "page_form": True},
        )


@router.get("/manage/{client_id}/cooperation/reactivate", response_class=HTMLResponse)
def show_reactivate_cooperation_page(
    request: Request, session: SessionDep, client_id: ClientId
) -> Response:
    with _owner_transaction(session, request):
        return render(
            request,
            "client_cooperation_reactivate.html",
            {"client": _client(session, client_id), "page_form": True},
        )


@router.post("/manage/{client_id}/cooperation/end")
def end_cooperation_from_page(
    request: Request, session: SessionDep, client_id: ClientId
) -> Response:
    try:
        with _owner_transaction(session, request) as actor:
            end_cooperation(session, actor, _client(session, client_id))
    except OpenOrdersPreventCooperationEnd:
        with _owner_transaction(session, request):
            client = _client(session, client_id)
            identity = session.exec(
                select(Identity).where(Identity.client_id == client_id)
            ).one_or_none()
            return render(
                request,
                "owner_client_detail.html",
                {
                    "client": client,
                    "identity": identity,
                    "error": (
                        "Cooperation cannot end while this client has open orders. "
                        "Complete or cancel them first."
                    ),
                    "end_path": f"/owner/clients/{client_id}/cooperation/end",
                    "reactivate_path": (
                        f"/owner/clients/{client_id}/cooperation/reactivate"
                    ),
                    "access_path": f"/owner/clients/{client_id}/access",
                    "end_page_path": (
                        f"/owner/clients/manage/{client_id}/cooperation/end"
                    ),
                    "reactivate_page_path": (
                        f"/owner/clients/manage/{client_id}/cooperation/reactivate"
                    ),
                },
                status_code=409,
            )
    return RedirectResponse(f"/owner/clients/manage/{client_id}", status_code=303)


@router.post("/manage/{client_id}/cooperation/reactivate")
def reactivate_cooperation_from_page(
    request: Request, session: SessionDep, client_id: ClientId
) -> Response:
    with _owner_transaction(session, request) as actor:
        reactivate_cooperation(session, actor, _client(session, client_id))
    return RedirectResponse(f"/owner/clients/manage/{client_id}", status_code=303)


@router.post("/manage/{client_id}")
async def update_client_page(
    request: Request, session: SessionDep, client_id: ClientId
) -> Response:
    async with request.form() as form:
        entries = [
            (key, value) for key, value in form.multi_items() if key != "csrf_token"
        ]
    with _owner_transaction(session, request):
        fields = {key for key, _value in entries}
        if (
            fields - {"name", "phone", "company"}
            or len(fields) != len(entries)
            or any(not isinstance(value, str) for _key, value in entries)
        ):
            client = _client(session, client_id)
            identity = session.exec(
                select(Identity).where(Identity.client_id == client_id)
            ).one_or_none()
            return render(
                request,
                "owner_client_detail.html",
                {
                    "client": client,
                    "identity": identity,
                    "error": "Check the profile fields and try again.",
                    "end_path": f"/owner/clients/{client_id}/cooperation/end",
                    "reactivate_path": (
                        f"/owner/clients/{client_id}/cooperation/reactivate"
                    ),
                    "access_path": f"/owner/clients/{client_id}/access",
                    "end_page_path": (
                        f"/owner/clients/manage/{client_id}/cooperation/end"
                    ),
                    "reactivate_page_path": (
                        f"/owner/clients/manage/{client_id}/cooperation/reactivate"
                    ),
                },
                status_code=422,
            )
        values = dict(entries)
        try:
            profile_update = ClientUpdate.model_validate(values)
        except ValidationError:
            client = _client(session, client_id)
            identity = session.exec(
                select(Identity).where(Identity.client_id == client_id)
            ).one_or_none()
            return render(
                request,
                "owner_client_detail.html",
                {
                    "client": client,
                    "identity": identity,
                    "error": "Check the profile fields and try again.",
                    "values": {
                        field: value if isinstance(value, str) else ""
                        for field, value in values.items()
                    },
                    "end_path": f"/owner/clients/{client_id}/cooperation/end",
                    "reactivate_path": (
                        f"/owner/clients/{client_id}/cooperation/reactivate"
                    ),
                    "access_path": f"/owner/clients/{client_id}/access",
                    "end_page_path": (
                        f"/owner/clients/manage/{client_id}/cooperation/end"
                    ),
                    "reactivate_page_path": (
                        f"/owner/clients/manage/{client_id}/cooperation/reactivate"
                    ),
                },
                status_code=422,
            )
        client = _client(session, client_id)
        update_client_profile(session, client, profile_update)
    return RedirectResponse(f"/owner/clients/manage/{client_id}", status_code=303)


@router.get("/{client_id}", response_model=ClientRead)
def show_client(
    request: Request, session: SessionDep, client_id: ClientId
) -> ClientRead:
    with _owner_transaction(session, request):
        return ClientRead.model_validate(_client(session, client_id))


@router.patch("/{client_id}", response_model=ClientRead)
def update_client(
    update: ClientUpdate,
    request: Request,
    session: SessionDep,
    client_id: ClientId,
) -> ClientRead:
    with _owner_transaction(session, request):
        client = _client(session, client_id)
        return ClientRead.model_validate(update_client_profile(session, client, update))


@router.post("/{client_id}/email")
@router.post("/{client_id}/email-change")
@router.post("/manage/{client_id}/email-change")
async def request_client_email_change(
    request: Request,
    session: SessionDep,
    client_id: ClientId,
    settings: SettingsDep,
    sender: EmailSenderDep,
    background_tasks: BackgroundTasks,
) -> Response:
    media_type = (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
    )
    email: str | None = None
    if media_type == "application/json":
        try:
            body = await request.json()
            email = EmailChangeRequest.model_validate(body).email
        except ValidationError:
            raise HTTPException(
                422, "Enter a valid email address.", headers=PRIVATE_HEADERS
            )
    else:
        async with request.form() as form:
            form_email = form.get("email")
            email = form_email if isinstance(form_email, str) else None
    with _owner_transaction(session, request):
        _client(session, client_id)
        identity = session.exec(
            select(Identity).where(Identity.client_id == client_id)
        ).one_or_none()
        if identity is None or email is None:
            raise HTTPException(
                422, "Enter a valid email address.", headers=PRIVATE_HEADERS
            )
        identity_id = identity.id
        if identity_id is None:
            raise HTTPException(
                422, "Enter a valid email address.", headers=PRIVATE_HEADERS
            )
        try:
            change = await run_in_threadpool(
                request_email_change,
                session,
                identity_id=identity_id,
                client_id=client_id,
                email=email,
            )
        except EmailChangeConflictError:
            raise HTTPException(
                409, "The email address is already in use.", headers=PRIVATE_HEADERS
            )
        except InvalidEmailChangeError:
            raise HTTPException(
                422, "Enter a valid email address.", headers=PRIVATE_HEADERS
            )
    background_tasks.add_task(
        send_email_change_email,
        sender,
        settings,
        email=change.email,
        token=change.token,
    )
    target = (
        f"/owner/clients/manage/{client_id}"
        if request.url.path.startswith("/owner/clients/manage/")
        else f"/owner/clients/{client_id}"
    )
    return RedirectResponse(target, status_code=303)


@router.get("/{client_id}/access", response_class=HTMLResponse)
def show_access(request: Request, session: SessionDep, client_id: ClientId) -> Response:
    with _owner_transaction(session, request):
        client = _client(session, client_id)
        action: Action = (
            "unblock" if client.account_status == AccountStatus.BLOCKED else "block"
        )
        return render(
            request,
            "client_access.html",
            {
                "client": client,
                "action": action,
            },
        )


@router.post("/{client_id}/access/{action}")
def change_access(
    request: Request,
    session: SessionDep,
    client_id: ClientId,
    action: Action,
) -> Response:
    with _owner_transaction(session, request) as actor:
        set_client_block(
            session, actor, _client(session, client_id), blocked=action == "block"
        )
    return RedirectResponse(f"/owner/clients/{client_id}/access", status_code=303)


@router.get("/{client_id}/cooperation/end", response_class=HTMLResponse)
def show_end_cooperation(
    request: Request, session: SessionDep, client_id: ClientId
) -> Response:
    with _owner_transaction(session, request):
        client = _client(session, client_id)
        return render(request, "client_cooperation_end.html", {"client": client})


@router.post("/{client_id}/cooperation/end")
def submit_end_cooperation(
    request: Request, session: SessionDep, client_id: ClientId
) -> Response:
    try:
        with _owner_transaction(session, request) as actor:
            end_cooperation(session, actor, _client(session, client_id))
    except OpenOrdersPreventCooperationEnd:
        raise HTTPException(
            409,
            "Cooperation cannot end while this client has open orders. "
            "Complete or cancel them first.",
            headers=PRIVATE_HEADERS,
        ) from None
    return RedirectResponse(f"/owner/clients/{client_id}", status_code=303)


@router.get("/{client_id}/cooperation/reactivate", response_class=HTMLResponse)
def show_reactivate_cooperation(
    request: Request, session: SessionDep, client_id: ClientId
) -> Response:
    with _owner_transaction(session, request):
        client = _client(session, client_id)
        return render(request, "client_cooperation_reactivate.html", {"client": client})


@router.post("/{client_id}/cooperation/reactivate")
def submit_reactivate_cooperation(
    request: Request, session: SessionDep, client_id: ClientId
) -> Response:
    with _owner_transaction(session, request) as actor:
        reactivate_cooperation(session, actor, _client(session, client_id))
    return RedirectResponse(f"/owner/clients/{client_id}", status_code=303)
