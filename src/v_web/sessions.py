import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import or_
from sqlmodel import Session, col, select, update

from v_web.email_address import InvalidEmailError, normalize_email
from v_web.models.auth import AuthSession, Identity, IdentityRole
from v_web.models.client import AccountStatus, Client
from v_web.models.types import utc_now
from v_web.passwords import hash_password, needs_rehash, verify_password
from v_web.tokens import digest_token, generate_token, is_well_formed_token

ABSOLUTE_LIMIT = timedelta(hours=12)
IDLE_LIMIT = timedelta(minutes=30)
logger = logging.getLogger(__name__)


class AuthenticationDenied(Exception):
    pass


@dataclass(frozen=True)
class Principal:
    identity_id: int
    role: IdentityRole
    client_id: int | None


def _eligible(identity: Identity, client: Client | None) -> bool:
    if identity.role == IdentityRole.OWNER:
        return identity.password_hash is not None
    if client is None or client.account_status != AccountStatus.ACTIVE:
        return False
    if identity.email_verified_at is None or identity.password_hash is None:
        logger.error("Active client identity %s lacks activation evidence.", identity.id)
        return False
    return True


def _digest(token: str | None) -> str | None:
    return digest_token(token) if token is not None and is_well_formed_token(token) else None


def _revoke_current(session: Session, token: str | None) -> None:
    session.exec(
        update(AuthSession)
        .where(
            col(AuthSession.token_digest) == _digest(token),
            col(AuthSession.revoked_at).is_(None),
        )
        .values(revoked_at=utc_now())
    )


def login(session: Session, email: str, password: str, previous_token: str | None) -> str:
    try:
        canonical = normalize_email(email)
    except InvalidEmailError:
        raise AuthenticationDenied from None
    lookup = (
        select(Identity, Client)
        .outerjoin(Client, col(Client.id) == Identity.client_id)
        .where(or_(col(Identity.email) == canonical, col(Client.email) == canonical))
    )
    with session.begin():
        row = session.exec(lookup).one_or_none()
        eligible = row is not None and _eligible(*row)
        stored = row[0].password_hash if row else None
        snapshot = (row[0].id, row[0].client_id, row[0].session_version) if row else None
    if not verify_password(password, stored) or not eligible or not stored:
        raise AuthenticationDenied
    upgraded = hash_password(password) if needs_rehash(stored) else None
    with session.begin():
        # First statement is a write, even without a previous cookie. SQLite now
        # serializes rotation and the credential/version recheck with reset/block.
        _revoke_current(session, previous_token)
        current = session.exec(lookup.execution_options(populate_existing=True)).one_or_none()
        if current is None or not _eligible(*current):
            raise AuthenticationDenied
        identity = current[0]
        if (
            (identity.id, identity.client_id, identity.session_version) != snapshot
            or identity.password_hash != stored
        ):
            raise AuthenticationDenied
        if upgraded is not None:
            identity.password_hash = upgraded
        token = generate_token()
        now = utc_now()
        assert identity.id is not None
        session.add(
            AuthSession(
                identity_id=identity.id,
                session_version=identity.session_version,
                token_digest=digest_token(token),
                created_at=now,
                last_activity_at=now,
                expires_at=now + ABSOLUTE_LIMIT,
            )
        )
    return token


def authenticate_activity(session: Session, token: str | None) -> Principal:
    """Validate and touch inside the caller's transaction; roll back on denial."""
    digest = _digest(token)
    if digest is None:
        raise AuthenticationDenied
    # Reserve the SQLite writer before sampling the clock or reading permissions.
    # This does not advance activity, even when the request waited for the lock.
    matched = session.exec(
        update(AuthSession)
        .where(col(AuthSession.token_digest) == digest, col(AuthSession.revoked_at).is_(None))
        .values(last_activity_at=AuthSession.last_activity_at)
    )
    if matched.rowcount != 1:
        raise AuthenticationDenied
    row = session.exec(
        select(AuthSession, Identity, Client)
        .join(Identity, col(Identity.id) == AuthSession.identity_id)
        .outerjoin(Client, col(Client.id) == Identity.client_id)
        .where(
            AuthSession.token_digest == digest,
            AuthSession.session_version == Identity.session_version,
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    now = utc_now()
    if row is None:
        raise AuthenticationDenied
    auth, identity, client = row
    if (
        now >= auth.expires_at
        or now >= auth.last_activity_at + IDLE_LIMIT
        or not _eligible(identity, client)
    ):
        raise AuthenticationDenied
    auth.last_activity_at = max(now, auth.last_activity_at)
    return Principal(auth.identity_id, identity.role, identity.client_id)


def logout(session: Session, token: str | None) -> None:
    with session.begin():
        _revoke_current(session, token)


def revoke_all(session: Session, identity_id: int) -> None:
    """Call inside the transaction that changes credentials or blocks the account."""
    session.exec(
        update(Identity).where(col(Identity.id) == identity_id)
        .values(session_version=Identity.session_version + 1)
    )
    session.exec(
        update(AuthSession)
        .where(col(AuthSession.identity_id) == identity_id, col(AuthSession.revoked_at).is_(None))
        .values(revoked_at=utc_now())
    )
