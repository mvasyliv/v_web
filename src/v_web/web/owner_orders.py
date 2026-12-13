from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal, cast

from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func
from sqlmodel import Session, col, select, update

from v_web.database import SessionDep
from v_web.models import (
    Client,
    CooperationStatus,
    Order,
    OrderStatus,
    OrderTransition,
)
from v_web.models.types import utc_now
from v_web.schemas import OrderPage, OrderRead
from v_web.sessions import AuthenticationDenied, Principal, authenticate_activity
from v_web.web.authorization import require_owner
from v_web.web.security import PRIVATE_HEADERS, PrivateRoute
from v_web.web.sessions import COOKIE_NAME, session_store
from v_web.web.templating import render

router = APIRouter(prefix="/owner/orders", route_class=PrivateRoute)
OrderId = Annotated[int, Path(ge=1)]
OrderAction = Literal["start", "complete", "cancel", "reopen"]


@contextmanager
def _owner_transaction(session: Session, request: Request) -> Iterator[Principal]:
    token = request.cookies.get(COOKIE_NAME)
    with session_store(), session.begin():
        try:
            principal = authenticate_activity(session, token)
        except AuthenticationDenied:
            raise HTTPException(
                401, "Please sign in.", headers=PRIVATE_HEADERS
            ) from None
        require_owner(principal)
        yield principal


def _get_order(session: Session, order_id: int) -> Order:
    order = session.get(Order, order_id)
    if order is None:
        raise HTTPException(404, "Order not found.", headers=PRIVATE_HEADERS)
    return order


def _apply_action(
    session: Session,
    order: Order,
    *,
    actor_id: int,
    action: OrderAction,
) -> Order:
    order_id = order.id
    if order_id is None:
        raise ValueError("A persisted order is required.")

    target_status = {
        "start": OrderStatus.IN_PROGRESS,
        "complete": OrderStatus.COMPLETED,
        "cancel": OrderStatus.CANCELLED,
        "reopen": OrderStatus.IN_PROGRESS,
    }[action]

    if order.status is target_status:
        return order

    source_statuses: dict[OrderAction, tuple[OrderStatus, ...]] = {
        "start": (OrderStatus.NEW,),
        "complete": (OrderStatus.IN_PROGRESS,),
        "cancel": (OrderStatus.NEW, OrderStatus.IN_PROGRESS),
        "reopen": (OrderStatus.COMPLETED, OrderStatus.CANCELLED),
    }
    if order.status not in source_statuses[action]:
        raise HTTPException(
            409,
            f"Action '{action}' is not allowed for an order in status "
            f"'{order.status.value}'.",
            headers=PRIVATE_HEADERS,
        )

    if target_status is OrderStatus.IN_PROGRESS:
        client = session.get(Client, order.client_id)
        if client is None:
            raise HTTPException(404, "Client not found.", headers=PRIVATE_HEADERS)
        if client.cooperation_status is not CooperationStatus.ACTIVE:
            raise HTTPException(
                409,
                "Active cooperation is required to start or reopen an order.",
                headers=PRIVATE_HEADERS,
            )

    now = utc_now()
    changed = session.exec(
        update(Order)
        .where(
            col(Order.id) == order_id,
            col(Order.status).in_(source_statuses[action]),
        )
        .values(
            status=target_status,
            updated_at=now,
            closed_at=now
            if target_status in (OrderStatus.COMPLETED, OrderStatus.CANCELLED)
            else None,
        )
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        session.refresh(order)
        if order.status is target_status:
            return order
        raise HTTPException(
            409,
            "The order changed before this action could be applied.",
            headers=PRIVATE_HEADERS,
        )

    previous_status = order.status
    session.add(
        OrderTransition(
            order_id=order_id,
            actor_id=actor_id,
            previous_status=previous_status,
            new_status=target_status,
            occurred_at=now,
        )
    )
    session.flush()
    session.refresh(order)
    return order


@router.get("", response_model=OrderPage)
def list_orders(
    request: Request,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    status: OrderStatus | None = None,
) -> OrderPage:
    with _owner_transaction(session, request):
        filters = [Order.status == status] if status is not None else []
        total = cast(
            int,
            session.exec(select(func.count()).select_from(Order).where(*filters)).one(),
        )
        orders = session.exec(
            select(Order)
            .where(*filters)
            .order_by(Order.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return OrderPage(
            items=[OrderRead.model_validate(order) for order in orders],
            total=total,
            page=page,
            page_size=page_size,
        )


@router.get("/{order_id:int}", response_model=OrderRead)
def show_order(request: Request, session: SessionDep, order_id: OrderId) -> OrderRead:
    with _owner_transaction(session, request):
        return OrderRead.model_validate(_get_order(session, order_id))


def _action_response(
    request: Request,
    session: Session,
    order_id: int,
    action: OrderAction,
) -> OrderRead:
    with _owner_transaction(session, request) as principal:
        order = _get_order(session, order_id)
        return OrderRead.model_validate(
            _apply_action(
                session,
                order,
                actor_id=principal.identity_id,
                action=action,
            )
        )


def _order_page_context(session: Session, order: Order) -> dict:
    client = session.get(Client, order.client_id)
    if client is None:
        raise HTTPException(404, "Client not found.", headers=PRIVATE_HEADERS)
    history = session.exec(
        select(OrderTransition)
        .where(OrderTransition.order_id == order.id)
        .order_by(OrderTransition.occurred_at, OrderTransition.id)
    ).all()
    return {"order": order, "client": client, "history": history}


@router.get("/manage", response_class=HTMLResponse)
def manage_orders(
    request: Request,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    status: OrderStatus | None = None,
) -> Response:
    with _owner_transaction(session, request):
        page_size = 20
        filters = [Order.status == status] if status is not None else []
        total = cast(
            int,
            session.exec(select(func.count()).select_from(Order).where(*filters)).one(),
        )
        orders = session.exec(
            select(Order, Client)
            .join(Client, Client.id == Order.client_id)
            .where(*filters)
            .order_by(Order.created_at.desc(), Order.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return render(
            request,
            "owner_orders.html",
            {
                "orders": orders,
                "page": page,
                "page_size": page_size,
                "total": total,
                "status": status.value if status else "",
                "statuses": list(OrderStatus),
            },
        )


@router.get("/manage/{order_id}", response_class=HTMLResponse)
def manage_order_detail(
    request: Request, session: SessionDep, order_id: OrderId
) -> Response:
    with _owner_transaction(session, request):
        order = _get_order(session, order_id)
        return render(
            request,
            "owner_order_detail.html",
            _order_page_context(session, order),
        )


@router.post("/manage/{order_id}/{action}")
def manage_order_action(
    request: Request,
    session: SessionDep,
    order_id: OrderId,
    action: OrderAction,
) -> Response:
    try:
        with _owner_transaction(session, request) as principal:
            order = _get_order(session, order_id)
            _apply_action(
                session,
                order,
                actor_id=principal.identity_id,
                action=action,
            )
    except HTTPException as error:
        if error.status_code != 409:
            raise
        with _owner_transaction(session, request):
            order = _get_order(session, order_id)
            context = _order_page_context(session, order)
            context["error"] = error.detail
            return render(
                request,
                "owner_order_detail.html",
                context,
                status_code=error.status_code,
            )
    return RedirectResponse(f"/owner/orders/manage/{order_id}", status_code=303)


@router.post("/{order_id}/start", response_model=OrderRead)
def start_order(request: Request, session: SessionDep, order_id: OrderId) -> OrderRead:
    return _action_response(request, session, order_id, "start")


@router.post("/{order_id}/complete", response_model=OrderRead)
def complete_order(
    request: Request, session: SessionDep, order_id: OrderId
) -> OrderRead:
    return _action_response(request, session, order_id, "complete")


@router.post("/{order_id}/cancel", response_model=OrderRead)
def cancel_order(request: Request, session: SessionDep, order_id: OrderId) -> OrderRead:
    return _action_response(request, session, order_id, "cancel")


@router.post("/{order_id}/reopen", response_model=OrderRead)
def reopen_order(request: Request, session: SessionDep, order_id: OrderId) -> OrderRead:
    return _action_response(request, session, order_id, "reopen")
