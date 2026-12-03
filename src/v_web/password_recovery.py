from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pydantic import SecretStr
from sqlalchemy import update
from sqlmodel import Session, col, select

from v_web.email_address import InvalidEmailError, normalize_email
from v_web.models import AuthToken, AuthTokenPurpose, Client, Identity, IdentityRole
from v_web.models.types import utc_now
from v_web.passwords import hash_password
from v_web.sessions import revoke_all
from v_web.tokens import digest_token, generate_token, is_well_formed_token

PASSWORD_RESET_TOKEN_LIFETIME = timedelta(hours=24)


class InvalidPasswordResetError(Exception):
    """Raised for every failed password-reset redemption."""


@dataclass(frozen=True)
class PasswordResetRequest:
    email: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class _RedeemableReset:
    token_id: int
    identity_id: int
    role: IdentityRole
    client_id: int | None
    email: str


def request_password_reset(
    session: Session, email: str, *, now: datetime | None = None
) -> PasswordResetRequest | None:
    """Issue a reset for a known recoverable identity, or return None neutrally.

    Requesting reset never changes credentials or sessions.
    """
    moment = now or utc_now()
    try:
        canonical = normalize_email(email)
    except InvalidEmailError:
        return None

    row = session.exec(
        select(Identity, Client)
        .outerjoin(Client, col(Client.id) == Identity.client_id)
        .where(
            (col(Identity.email) == canonical)
            | (col(Client.email) == canonical)
        )
    ).first()
    if row is None:
        return None
    identity, client = row
    if identity.id is None or identity.password_hash is None:
        return None
    if identity.role is IdentityRole.OWNER:
        bound_email = identity.email
    else:
        if (
            client is None
            or identity.email_verified_at is None
            or client.email != canonical
        ):
            return None
        bound_email = client.email
    if bound_email is None:
        return None

    session.exec(
        update(AuthToken)
        .where(
            col(AuthToken.identity_id) == identity.id,
            col(AuthToken.purpose) == AuthTokenPurpose.PASSWORD_RESET,
            col(AuthToken.consumed_at).is_(None),
            col(AuthToken.revoked_at).is_(None),
        )
        .values(revoked_at=moment)
    )
    token = generate_token()
    session.add(
        AuthToken(
            identity_id=identity.id,
            purpose=AuthTokenPurpose.PASSWORD_RESET,
            email=bound_email,
            token_digest=digest_token(token),
            created_at=moment,
            expires_at=moment + PASSWORD_RESET_TOKEN_LIFETIME,
        )
    )
    session.commit()
    return PasswordResetRequest(email=bound_email, token=token)


def reset_password(
    session: Session,
    token: str,
    password: str | SecretStr,
    *,
    now: datetime | None = None,
) -> None:
    """Redeem a reset, replace the password, and revoke every existing session."""
    moment = now or utc_now()
    stored = (
        _find_redeemable(session, token, moment)
        if is_well_formed_token(token)
        else None
    )
    session.rollback()
    if stored is None:
        raise InvalidPasswordResetError

    password_hash = hash_password(password)
    try:
        consumed = session.exec(
            update(AuthToken)
            .where(
                col(AuthToken.id) == stored.token_id,
                col(AuthToken.purpose) == AuthTokenPurpose.PASSWORD_RESET,
                col(AuthToken.identity_id) == stored.identity_id,
                col(AuthToken.email) == stored.email,
                col(AuthToken.consumed_at).is_(None),
                col(AuthToken.revoked_at).is_(None),
                col(AuthToken.expires_at) > moment,
            )
            .values(consumed_at=moment)
        )
        identity_where = (
            col(Identity.id) == stored.identity_id,
            col(Identity.role) == stored.role,
            col(Identity.password_hash).is_not(None),
        )
        if stored.role is IdentityRole.CLIENT:
            identity_where += (col(Identity.client_id) == stored.client_id,)
        changed = session.exec(
            update(Identity)
            .where(*identity_where)
            .values(password_hash=password_hash)
        )
        if consumed.rowcount != 1 or changed.rowcount != 1:
            raise InvalidPasswordResetError
        revoke_all(session, stored.identity_id)
        session.commit()
    except BaseException:
        session.rollback()
        raise


def _find_redeemable(
    session: Session, token: str, now: datetime
) -> _RedeemableReset | None:
    row = session.exec(
        select(AuthToken, Identity, Client)
        .join(Identity, col(Identity.id) == AuthToken.identity_id)
        .outerjoin(Client, col(Client.id) == Identity.client_id)
        .where(
            AuthToken.token_digest == digest_token(token),
            AuthToken.purpose == AuthTokenPurpose.PASSWORD_RESET,
        )
    ).first()
    if row is None:
        return None
    auth_token, identity, client = row
    if (
        auth_token.consumed_at is not None
        or auth_token.revoked_at is not None
        or auth_token.expires_at <= now
        or identity.password_hash is None
    ):
        return None
    if identity.role is IdentityRole.OWNER:
        if identity.client_id is not None or identity.email != auth_token.email:
            return None
        client_id = None
    else:
        if (
            client is None
            or identity.client_id != client.id
            or identity.email_verified_at is None
            or client.email != auth_token.email
        ):
            return None
        client_id = client.id
    assert auth_token.id is not None and identity.id is not None
    return _RedeemableReset(
        token_id=auth_token.id,
        identity_id=identity.id,
        role=identity.role,
        client_id=client_id,
        email=auth_token.email,
    )
