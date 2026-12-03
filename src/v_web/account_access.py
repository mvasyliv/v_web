from sqlmodel import Session, select

from v_web.models import AccountStatus, Client, Identity, IdentityRole
from v_web.models.client import AccountTransition
from v_web.models.types import utc_now
from v_web.sessions import Principal, revoke_all


def set_client_block(
    session: Session, actor: Principal, client: Client, *, blocked: bool
) -> None:
    """Use inside the writer transaction that authenticated the owner and loaded the client."""
    if actor.role != IdentityRole.OWNER:
        raise PermissionError("Owner access required.")
    previous = client.account_status
    if (previous == AccountStatus.BLOCKED) == blocked:
        return
    assert client.id is not None
    identity = session.exec(select(Identity).where(Identity.client_id == client.id)).one_or_none()
    if blocked:
        target = AccountStatus.BLOCKED
        if identity is not None:
            assert identity.id is not None
            revoke_all(session, identity.id)
    elif identity and identity.email_verified_at is not None and identity.password_hash is not None:
        target = AccountStatus.ACTIVE
    else:
        target = AccountStatus.PENDING_ACTIVATION
    now = utc_now()
    client.account_status = target
    client.updated_at = now
    session.add(AccountTransition(
        client_id=client.id, actor_id=actor.identity_id, previous_status=previous,
        new_status=target, occurred_at=now,
    ))
