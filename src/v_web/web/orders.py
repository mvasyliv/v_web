from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlmodel import Session, col, select, update

from v_web.database import SessionDep
from v_web.models import (
    Client,
    CooperationStatus,
    IdentityRole,
    Order,
    OrderStatus,
    OrderTransition,
    Project,
    ProjectVisibility,
)
from v_web.models.types import utc_now
from v_web.schemas import OrderCreate, OrderRead
from v_web.sessions import AuthenticationDenied, Principal, authenticate_activity
from v_web.web.security import PRIVATE_HEADERS, PrivateRoute
from v_web.web.sessions import COOKIE_NAME, session_store
from v_web.web.templating import render

router = APIRouter(route_class=PrivateRoute)

_ORDER_FORM_ERROR = "Check the title, description, and selected project, then try again."


@contextmanager
def _client_transaction(session: Session, request: Request) -> Iterator[Principal]:
    token = request.cookies.get(COOKIE_NAME)
    with session_store(), session.begin():
        try:
            principal = authenticate_activity(session, token)
        except AuthenticationDenied:
            raise HTTPException(
                401, "Please sign in.", headers=PRIVATE_HEADERS
            ) from None
        if principal.role is not IdentityRole.CLIENT or principal.client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        yield principal


@router.post("/clients/me/orders", response_model=OrderRead, status_code=201)
def submit_own_order(
    order_data: OrderCreate,
    request: Request,
    session: SessionDep,
) -> OrderRead:
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        return _create_order(session, client_id, order_data)


def _create_order(session: Session, client_id: int, order_data: OrderCreate) -> OrderRead:
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS)
    if client.cooperation_status is not CooperationStatus.ACTIVE:
        raise HTTPException(
            409,
            "Active cooperation is required to submit an order.",
            headers=PRIVATE_HEADERS,
        )
    if order_data.project_id is not None:
        project = session.exec(
            select(Project).where(
                Project.id == order_data.project_id,
                Project.visibility == ProjectVisibility.PUBLIC,
            )
        ).one_or_none()
        if project is None:
            raise HTTPException(
                422,
                "The selected project is not available.",
                headers=PRIVATE_HEADERS,
            )
    now = utc_now()
    order = Order(
        client_id=client_id,
        project_id=order_data.project_id,
        title=order_data.title,
        description=order_data.description,
        status=OrderStatus.NEW,
        created_at=now,
        updated_at=now,
        closed_at=None,
    )
    session.add(order)
    session.flush()
    return OrderRead.model_validate(order)


@router.get("/clients/me/orders", response_model=list[OrderRead])
def list_own_orders(request: Request, session: SessionDep) -> list[OrderRead]:
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        orders = session.exec(
            select(Order).where(Order.client_id == client_id).order_by(Order.id)
        ).all()
        return [OrderRead.model_validate(order) for order in orders]


@router.get("/clients/me/orders/{order_id}", response_model=OrderRead)
def show_own_order(
    order_id: Annotated[int, Path(ge=1)],
    request: Request,
    session: SessionDep,
) -> OrderRead:
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        order = session.exec(
            select(Order).where(
                Order.id == order_id,
                Order.client_id == client_id,
            )
        ).one_or_none()
        if order is None:
            raise HTTPException(404, "Order not found.", headers=PRIVATE_HEADERS)
        return OrderRead.model_validate(order)


@router.post("/clients/me/orders/{order_id}/cancel", response_model=OrderRead)
def cancel_own_order(
    order_id: Annotated[int, Path(ge=1)],
    request: Request,
    session: SessionDep,
) -> OrderRead:
    with _client_transaction(session, request) as principal:
        client_id = principal.client_id
        if client_id is None:
            raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
        return _cancel_order(session, principal, order_id)


def _cancel_order(session: Session, principal: Principal, order_id: int) -> OrderRead:
    client_id = principal.client_id
    if client_id is None:
        raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
    order = session.exec(
        select(Order).where(
            Order.id == order_id,
            Order.client_id == client_id,
        )
    ).one_or_none()
    if order is None:
        raise HTTPException(404, "Order not found.", headers=PRIVATE_HEADERS)
    if order.status is OrderStatus.CANCELLED:
        return OrderRead.model_validate(order)
    if order.status is not OrderStatus.NEW:
        raise HTTPException(
            409,
            "Only new orders can be cancelled by a client.",
            headers=PRIVATE_HEADERS,
        )

    now = utc_now()
    changed = session.exec(
        update(Order)
        .where(
            col(Order.id) == order_id,
            col(Order.client_id) == client_id,
            col(Order.status) == OrderStatus.NEW,
        )
        .values(
            status=OrderStatus.CANCELLED,
            updated_at=now,
            closed_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        raise HTTPException(
            409,
            "The order is no longer new and cannot be cancelled by a client.",
            headers=PRIVATE_HEADERS,
        )
    session.add(
        OrderTransition(
            order_id=order_id,
            actor_id=principal.identity_id,
            previous_status=OrderStatus.NEW,
            new_status=OrderStatus.CANCELLED,
            occurred_at=now,
        )
    )
    session.flush()
    session.refresh(order)
    return OrderRead.model_validate(order)


def _client_id(principal: Principal) -> int:
    if principal.role is not IdentityRole.CLIENT or principal.client_id is None:
        raise HTTPException(403, "Client access required.", headers=PRIVATE_HEADERS)
    return principal.client_id


def _order_history(session: Session, client_id: int) -> tuple[list[Order], dict[int, str]]:
    orders = session.exec(
        select(Order)
        .where(Order.client_id == client_id)
        .order_by(Order.created_at.desc(), Order.id.desc())
    ).all()
    project_ids = {order.project_id for order in orders if order.project_id is not None}
    projects = (
        session.exec(
            select(Project).where(
                Project.id.in_(project_ids),
                Project.visibility == ProjectVisibility.PUBLIC,
            )
        ).all()
        if project_ids
        else []
    )
    titles = {project.id: project.title for project in projects if project.id is not None}
    return orders, titles


@router.get("/orders", response_class=HTMLResponse)
def show_own_order_history(request: Request, session: SessionDep) -> Response:
    with _client_transaction(session, request) as principal:
        orders, project_titles = _order_history(session, _client_id(principal))
        return render(
            request,
            "client_orders.html",
            {"orders": orders, "project_titles": project_titles},
        )


@router.get("/orders/new", response_class=HTMLResponse)
def show_order_form(request: Request, session: SessionDep) -> Response:
    with _client_transaction(session, request) as principal:
        client_id = _client_id(principal)
        client = session.get(Client, client_id)
        if client is None:
            raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS)
        projects = session.exec(
            select(Project)
            .where(Project.visibility == ProjectVisibility.PUBLIC)
            .order_by(Project.title)
        ).all()
        return render(
            request,
            "client_order_new.html",
            {
                "projects": projects,
                "can_order": client.cooperation_status is CooperationStatus.ACTIVE,
            },
        )


@router.post("/orders/new")
async def submit_order_form(request: Request, session: SessionDep) -> Response:
    async with request.form() as form:
        title = form.get("title")
        description = form.get("description")
        raw_project_id = form.get("project_id")
    values = {"title": title, "description": description}
    if raw_project_id not in (None, ""):
        if not isinstance(raw_project_id, str):
            values["project_id"] = raw_project_id
        else:
            try:
                values["project_id"] = int(raw_project_id)
            except ValueError:
                values["project_id"] = raw_project_id
    else:
        values["project_id"] = None
    try:
        order_data = OrderCreate.model_validate(values)
    except ValidationError:
        with _client_transaction(session, request) as principal:
            client_id = _client_id(principal)
            projects = session.exec(
                select(Project)
                .where(Project.visibility == ProjectVisibility.PUBLIC)
                .order_by(Project.title)
            ).all()
            client = session.get(Client, client_id)
            if client is None:
                raise HTTPException(404, "Client profile not found.", headers=PRIVATE_HEADERS)
            return render(
                request,
                "client_order_new.html",
                {
                    "projects": projects,
                    "can_order": client.cooperation_status is CooperationStatus.ACTIVE,
                    "error": _ORDER_FORM_ERROR,
                    "title": title if isinstance(title, str) else "",
                    "description": description if isinstance(description, str) else "",
                    "selected_project": (
                        raw_project_id if isinstance(raw_project_id, str) else ""
                    ),
                },
                status_code=422,
            )
    try:
        with _client_transaction(session, request) as principal:
            _create_order(session, _client_id(principal), order_data)
    except HTTPException as error:
        if error.status_code != 422 and error.status_code != 409:
            raise
        with _client_transaction(session, request):
            projects = session.exec(
                select(Project)
                .where(Project.visibility == ProjectVisibility.PUBLIC)
                .order_by(Project.title)
            ).all()
            return render(
                request,
                "client_order_new.html",
                {
                    "projects": projects,
                    "can_order": error.status_code != 409,
                    "error": error.detail,
                    "title": title if isinstance(title, str) else "",
                    "description": (
                        description if isinstance(description, str) else ""
                    ),
                    "selected_project": (
                        raw_project_id if isinstance(raw_project_id, str) else ""
                    ),
                },
                status_code=error.status_code,
            )
    return RedirectResponse("/orders", status_code=303)


@router.post("/orders/{order_id}/cancel")
def cancel_order_form(
    order_id: Annotated[int, Path(ge=1)],
    request: Request,
    session: SessionDep,
) -> Response:
    try:
        with _client_transaction(session, request) as principal:
            _cancel_order(session, principal, order_id)
    except HTTPException as error:
        if error.status_code not in {404, 409}:
            raise
        with _client_transaction(session, request) as principal:
            orders, project_titles = _order_history(session, _client_id(principal))
            return render(
                request,
                "client_orders.html",
                {
                    "orders": orders,
                    "project_titles": project_titles,
                    "error": error.detail,
                },
                status_code=error.status_code,
            )
    return RedirectResponse("/orders", status_code=303)
