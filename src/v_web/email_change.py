from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from v_web.email_address import InvalidEmailError, normalize_email
from v_web.models import AuthToken, AuthTokenPurpose, Client, Identity, IdentityRole
from v_web.models.types import utc_now
from v_web.sessions import revoke_all
from v_web.tokens import digest_token, generate_token, is_well_formed_token

EMAIL_CHANGE_TOKEN_LIFETIME = timedelta(hours=24)


class InvalidEmailChangeError(Exception):
    pass


class EmailChangeConflictError(Exception):
    pass


@dataclass(frozen=True)
class EmailChangeRequest:
    email: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class _RedeemableEmailChange:
    token_id: int
    identity_id: int
    client_id: int
    old_email: str
    new_email: str


def request_email_change(
    session: Session,
    *,
    identity_id: int,
    client_id: int,
    email: str,
    now: datetime | None = None,
) -> EmailChangeRequest:
    moment = now or utc_now()
    try:
        new_email = normalize_email(email)
    except InvalidEmailError as error:
        raise InvalidEmailChangeError from error

    row = session.exec(
        select(Identity, Client)
        .join(Client, col(Client.id) == Identity.client_id)
        .where(
            Identity.id == identity_id,
            Identity.client_id == client_id,
            Identity.role == IdentityRole.CLIENT,
        )
    ).one_or_none()
    if row is None:
        raise InvalidEmailChangeError
    identity, client = row
    if identity.password_hash is None or client.email == new_email:
        raise InvalidEmailChangeError
    if session.exec(
        select(Client.id).where(Client.email == new_email)
    ).first() is not None:
        raise EmailChangeConflictError("The email address is already in use.")
    owner_email = session.exec(
        select(Identity.id).where(Identity.email == new_email)
    ).first()
    if owner_email is not None:
        raise EmailChangeConflictError("The email address is already in use.")

    session.exec(
        update(AuthToken)
        .where(
            col(AuthToken.identity_id) == identity_id,
            col(AuthToken.purpose) == AuthTokenPurpose.EMAIL_CHANGE,
            col(AuthToken.consumed_at).is_(None),
            col(AuthToken.revoked_at).is_(None),
        )
        .values(revoked_at=moment)
    )
    token = generate_token()
    session.add(
        AuthToken(
            identity_id=identity_id,
            purpose=AuthTokenPurpose.EMAIL_CHANGE,
            email=new_email,
            token_digest=digest_token(token),
            created_at=moment,
            expires_at=moment + EMAIL_CHANGE_TOKEN_LIFETIME,
        )
    )
    session.flush()
    return EmailChangeRequest(email=new_email, token=token)


def verify_email_change(
    session: Session, token: str, *, now: datetime | None = None
) -> None:
    moment = now or utc_now()
    stored = (
        _find_redeemable(session, token, moment)
        if is_well_formed_token(token)
        else None
    )
    if stored is None:
        raise InvalidEmailChangeError
    try:
        consumed = session.exec(
            update(AuthToken)
            .where(
                col(AuthToken.id) == stored.token_id,
                col(AuthToken.purpose) == AuthTokenPurpose.EMAIL_CHANGE,
                col(AuthToken.identity_id) == stored.identity_id,
                col(AuthToken.email) == stored.new_email,
                col(AuthToken.consumed_at).is_(None),
                col(AuthToken.revoked_at).is_(None),
                col(AuthToken.expires_at) > moment,
            )
            .values(consumed_at=moment)
        )
        changed = session.exec(
            update(Client)
            .where(
                col(Client.id) == stored.client_id,
                col(Client.email) == stored.old_email,
            )
            .values(email=stored.new_email, updated_at=moment)
        )
        identity_changed = session.exec(
            update(Identity)
            .where(
                col(Identity.id) == stored.identity_id,
                col(Identity.client_id) == stored.client_id,
                col(Identity.role) == IdentityRole.CLIENT,
            )
            .values(email_verified_at=moment)
        )
        if (
            consumed.rowcount != 1
            or changed.rowcount != 1
            or identity_changed.rowcount != 1
        ):
            raise InvalidEmailChangeError
        revoke_all(session, stored.identity_id)
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise EmailChangeConflictError("The email address is already in use.") from error
    except BaseException:
        session.rollback()
        raise


def _find_redeemable(
    session: Session, token: str, now: datetime
) -> _RedeemableEmailChange | None:
    row = session.exec(
        select(AuthToken, Identity, Client)
        .join(Identity, col(Identity.id) == AuthToken.identity_id)
        .join(Client, col(Client.id) == Identity.client_id)
        .where(
            AuthToken.token_digest == digest_token(token),
            AuthToken.purpose == AuthTokenPurpose.EMAIL_CHANGE,
        )
    ).first()
    if row is None:
        return None
    auth_token, identity, client = row
    token_id = auth_token.id
    identity_id = identity.id
    client_id = client.id
    if (
        auth_token.consumed_at is not None
        or auth_token.revoked_at is not None
        or auth_token.expires_at <= now
        or identity.role is not IdentityRole.CLIENT
        or identity.password_hash is None
        or identity.email_verified_at is None
        or client.email == auth_token.email
        or token_id is None
        or identity_id is None
        or client_id is None
    ):
        return None
    return _RedeemableEmailChange(
        token_id=token_id,
        identity_id=identity_id,
        client_id=client_id,
        old_email=client.email,
        new_email=auth_token.email,
    )
