from sqlalchemy import update
from sqlmodel import Session, col, select

from v_web.models import AccountStatus, Client, Identity, IdentityRole
from v_web.schemas import ClientCreate, ClientRegistration


def add_pending_client(
    session: Session, profile: ClientCreate | ClientRegistration, *, password_hash: str | None
) -> int:
    """Add the profile with Client's status defaults and return its new identity ID."""
    client = Client(
        name=profile.name, email=profile.email, phone=profile.phone, company=profile.company
    )
    session.add(client)
    session.flush()
    assert client.id is not None
    identity = Identity(role=IdentityRole.CLIENT, client_id=client.id, password_hash=password_hash)
    session.add(identity)
    session.flush()
    assert identity.id is not None
    return identity.id


def finish_client_activation(
    session: Session, *, client_id: int, identity_id: int, verified_email: str
) -> bool:
    """Activate a ready pending client, or honor its block, without committing.

    False means the token redemption must roll back, including its identity writes.
    """
    ready_identity = (
        select(col(Identity.id))
        .where(
            col(Identity.id) == identity_id,
            col(Identity.client_id) == col(Client.id),
            col(Identity.role) == IdentityRole.CLIENT,
            col(Identity.email_verified_at).is_not(None),
            col(Identity.password_hash).is_not(None),
        )
        .exists()
    )
    ready_client = (
        col(Client.id) == client_id, col(Client.email) == verified_email, ready_identity
    )
    activated = session.exec(
        update(Client)
        .where(*ready_client, col(Client.account_status) == AccountStatus.PENDING_ACTIVATION)
        .values(account_status=AccountStatus.ACTIVE)
    )
    if activated.rowcount == 1:
        return True
    # A block prevents the transition, not the client from completing onboarding.
    blocked_client = select(col(Client.id)).where(
        *ready_client, col(Client.account_status) == AccountStatus.BLOCKED
    )
    return session.exec(blocked_client).first() is not None
