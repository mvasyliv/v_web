from datetime import datetime

from sqlmodel import Session, select

from v_web.models import (
    Client,
    CooperationStatus,
    CooperationTransition,
    IdentityRole,
    Order,
    OrderStatus,
)
from v_web.models.types import utc_now
from v_web.sessions import Principal


class OpenOrdersPreventCooperationEnd(Exception):
    """Raised when a client still has orders that are not closed."""


def end_cooperation(
    session: Session,
    actor: Principal,
    client: Client,
    *,
    now: datetime | None = None,
) -> bool:
    """End cooperation inside the authenticated owner's transaction.

    Returns False for an already-ended client without changing timestamps or
    creating duplicate history.
    """
    if actor.role is not IdentityRole.OWNER:
        raise PermissionError("Owner access required.")
    if client.id is None:
        raise ValueError("A persisted client is required.")
    if client.cooperation_status is CooperationStatus.ENDED:
        return False

    open_order = session.exec(
        select(Order.id)
        .where(
            Order.client_id == client.id,
            Order.status.in_((OrderStatus.NEW, OrderStatus.IN_PROGRESS)),
        )
        .limit(1)
    ).first()
    if open_order is not None:
        raise OpenOrdersPreventCooperationEnd

    moment = now or utc_now()
    previous_status = client.cooperation_status
    client.cooperation_status = CooperationStatus.ENDED
    client.cooperation_ended_at = moment
    client.updated_at = moment
    session.add(
        CooperationTransition(
            client_id=client.id,
            actor_id=actor.identity_id,
            previous_status=previous_status,
            new_status=CooperationStatus.ENDED,
            occurred_at=moment,
        )
    )
    session.flush()
    return True


def reactivate_cooperation(
    session: Session,
    actor: Principal,
    client: Client,
    *,
    now: datetime | None = None,
) -> bool:
    """Restore cooperation inside the authenticated owner's transaction.

    Returns False for an already-active client without changing timestamps or
    creating duplicate history.
    """
    if actor.role is not IdentityRole.OWNER:
        raise PermissionError("Owner access required.")
    if client.id is None:
        raise ValueError("A persisted client is required.")
    if client.cooperation_status is CooperationStatus.ACTIVE:
        return False

    moment = now or utc_now()
    client.cooperation_status = CooperationStatus.ACTIVE
    client.cooperation_ended_at = None
    client.updated_at = moment
    session.add(
        CooperationTransition(
            client_id=client.id,
            actor_id=actor.identity_id,
            previous_status=CooperationStatus.ENDED,
            new_status=CooperationStatus.ACTIVE,
            occurred_at=moment,
        )
    )
    session.flush()
    return True
