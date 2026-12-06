import calendar
from datetime import UTC, datetime

from sqlalchemy import delete, update
from sqlmodel import Session, select

from v_web.models import (
    Client,
    CooperationStatus,
    CooperationTransition,
    ErasureRequest,
    Identity,
    IdentityRole,
    Order,
    OrderStatus,
)
from v_web.models.client import AccountTransition
from v_web.models.types import utc_now
from v_web.sessions import Principal


class ErasureRequestNotFound(Exception):
    """Raised when an owner reviews a request that is no longer pending."""


def retention_deadline(cooperation_ended_at: datetime) -> datetime:
    """Return the end timestamp plus 24 calendar months, clamped to month end."""
    if cooperation_ended_at.utcoffset() is None:
        raise ValueError("A timezone-aware cooperation end timestamp is required.")
    ended_at_utc = cooperation_ended_at.astimezone(UTC)
    month_index = ended_at_utc.year * 12 + ended_at_utc.month - 1 + 24
    year, month_zero_based = divmod(month_index, 12)
    month = month_zero_based + 1
    day = min(ended_at_utc.day, calendar.monthrange(year, month)[1])
    return ended_at_utc.replace(year=year, month=month, day=day)


def request_client_erasure(
    session: Session, actor: Principal, *, client_id: int
) -> bool:
    """Create one pending erasure request for the verified client's own record."""
    if actor.role is not IdentityRole.CLIENT or actor.client_id != client_id:
        raise PermissionError("Client access required.")
    identity = session.get(Identity, actor.identity_id)
    if (
        identity is None
        or identity.role is not IdentityRole.CLIENT
        or identity.client_id != client_id
        or identity.email_verified_at is None
    ):
        raise PermissionError("A verified client identity is required.")
    if session.get(Client, client_id) is None:
        raise LookupError("Client not found.")
    if session.exec(
        select(ErasureRequest.id).where(ErasureRequest.client_id == client_id)
    ).first() is not None:
        return False
    session.add(ErasureRequest(client_id=client_id))
    session.flush()
    return True


def pending_erasure_request(session: Session, client_id: int) -> ErasureRequest:
    request = session.exec(
        select(ErasureRequest).where(ErasureRequest.client_id == client_id)
    ).one_or_none()
    if request is None:
        raise ErasureRequestNotFound
    return request


def _delete_client_data(session: Session, client: Client) -> None:
    client_id = client.id
    if client_id is None:
        raise ValueError("A persisted client is required.")

    session.exec(delete(AccountTransition).where(AccountTransition.client_id == client_id))
    session.exec(
        delete(CooperationTransition).where(
            CooperationTransition.client_id == client_id
        )
    )
    session.exec(delete(Order).where(Order.client_id == client_id))
    session.exec(
        delete(ErasureRequest).where(ErasureRequest.client_id == client_id)
    )

    identity = session.exec(
        select(Identity).where(
            Identity.role == IdentityRole.CLIENT,
            Identity.client_id == client_id,
        )
    ).one_or_none()
    if identity is not None:
        session.delete(identity)
    session.flush()
    session.delete(client)
    session.flush()


def approve_client_erasure(session: Session, client_id: int) -> None:
    """Erase a client only after an owner has reviewed its pending request."""
    pending_erasure_request(session, client_id)
    client = session.get(Client, client_id)
    if client is None:
        raise ErasureRequestNotFound
    _delete_client_data(session, client)


def erase_due_clients(session: Session, *, now: datetime | None = None) -> int:
    """Atomically erase clients whose current ended period passed 24 months."""
    moment = now or utc_now()
    if moment.utcoffset() is None:
        raise ValueError("A timezone-aware cleanup time is required.")

    candidates = session.exec(
        select(Client.id, Client.cooperation_ended_at).where(
            Client.cooperation_status == CooperationStatus.ENDED,
            Client.cooperation_ended_at.is_not(None),
        )
    ).all()
    erased = 0
    for client_id, ended_at in candidates:
        if client_id is None or ended_at is None or retention_deadline(ended_at) > moment:
            continue

        # The conditional write serializes this recheck with owner reactivation
        # on SQLite; a reactivated or re-ended client no longer matches.
        locked = session.exec(
            update(Client)
            .where(
                Client.id == client_id,
                Client.cooperation_status == CooperationStatus.ENDED,
                Client.cooperation_ended_at == ended_at,
            )
            .values(updated_at=Client.updated_at)
        )
        if locked.rowcount != 1:
            continue
        client = session.get(Client, client_id)
        if client is not None:
            session.refresh(client)
        if (
            client is None
            or client.cooperation_status is not CooperationStatus.ENDED
            or client.cooperation_ended_at != ended_at
            or retention_deadline(ended_at) > moment
        ):
            continue
        if session.exec(
            select(Order.id)
            .where(
                Order.client_id == client_id,
                Order.status.in_((OrderStatus.NEW, OrderStatus.IN_PROGRESS)),
            )
            .limit(1)
        ).first() is not None:
            continue
        _delete_client_data(session, client)
        erased += 1
    return erased


def count_due_clients(session: Session, *, now: datetime | None = None) -> int:
    moment = now or utc_now()
    if moment.utcoffset() is None:
        raise ValueError("A timezone-aware cleanup time is required.")
    candidates = session.exec(
        select(Client.cooperation_ended_at).where(
            Client.cooperation_status == CooperationStatus.ENDED,
            Client.cooperation_ended_at.is_not(None),
        )
    ).all()
    return sum(
        1
        for ended_at in candidates
        if ended_at is not None and retention_deadline(ended_at) <= moment
    )
