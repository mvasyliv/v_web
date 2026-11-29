from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from v_web.invitation import InvitationRequest, is_unclaimed, issue_invitation
from v_web.models import (
    AccountStatus,
    AuthToken,
    AuthTokenPurpose,
    Client,
    CooperationStatus,
    Identity,
    IdentityRole,
)
from v_web.models.types import utc_now
from v_web.passwords import hash_password, verify_password
from v_web.schemas import ClientRegistration
from v_web.tokens import digest_token, generate_token, is_well_formed_token

VERIFICATION_TOKEN_LIFETIME = timedelta(hours=24)


class InvalidVerificationError(Exception):
    """Raised for every failed verification, without saying which check failed."""


@dataclass(frozen=True)
class VerificationRequest:
    """A freshly issued verification token that must be emailed to `email`."""

    email: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class _RedeemableToken:
    token_id: int
    identity_id: int
    client_id: int
    email: str
    password_hash: str = field(repr=False)


def register_client(
    session: Session, registration: ClientRegistration, *, now: datetime | None = None
) -> VerificationRequest | InvitationRequest | None:
    """Start self-registration and return the message to email, if one is due.

    Every outcome looks the same to the caller's visitor, so the result must never
    be used to tell them whether the address was already known. `None` means that
    nothing is to be sent: the email belongs to the owner, to a Client that is not
    an unverified self-registration or an unclaimed owner-created record, or to a
    registration that just won a race.
    A repeated registration of a still-unverified address keeps the stored
    profile and password and only issues a fresh verification token. A
    registration for an unclaimed owner-created record issues a fresh invitation
    instead: the submitted profile and password are ignored, so the requester
    can neither overwrite the record nor choose its credentials.
    """
    moment = now or utc_now()
    # Hash before touching the database so no write lock is held meanwhile, and
    # so new and duplicate registrations cost the same.
    password_hash = hash_password(registration.password)

    owner_statement = select(col(Identity.id)).where(Identity.email == registration.email)
    if session.exec(owner_statement).first() is not None:
        return None
    client = session.exec(select(Client).where(Client.email == registration.email)).first()
    if client is None:
        return _create_pending_client(session, registration, password_hash, moment)
    return _reissue_verification(session, client, moment)


def _create_pending_client(
    session: Session, registration: ClientRegistration, password_hash: str, now: datetime
) -> VerificationRequest | None:
    client = Client(
        name=registration.name,
        email=registration.email,
        phone=registration.phone,
        company=registration.company,
    )
    session.add(client)
    try:
        session.flush()
        assert client.id is not None
        identity = Identity(
            role=IdentityRole.CLIENT, client_id=client.id, password_hash=password_hash
        )
        session.add(identity)
        session.flush()
        assert identity.id is not None
        request = _issue_token(session, identity.id, registration.email, now)
        session.commit()
    except IntegrityError as error:
        session.rollback()
        if "client.email" not in str(error.orig):
            raise
        # A concurrent registration of the same canonical email won the race.
        return None
    return request


def _reissue_verification(
    session: Session, client: Client, now: datetime
) -> VerificationRequest | InvitationRequest | None:
    if (
        client.account_status is not AccountStatus.PENDING_ACTIVATION
        or client.cooperation_status is not CooperationStatus.ACTIVE
    ):
        return None
    identity = session.exec(select(Identity).where(Identity.client_id == client.id)).first()
    if identity is None or identity.id is None or identity.email_verified_at is not None:
        return None
    if is_unclaimed(identity):
        # An owner-created record is claimed only through its invitation, sent to the
        # address on record. The submitted profile and password are discarded.
        invitation = issue_invitation(session, identity.id, client.email, now)
        session.commit()
        return invitation
    if identity.password_hash is None:
        return None
    request = _issue_token(session, identity.id, client.email, now)
    session.commit()
    return request


def _issue_token(
    session: Session, identity_id: int, email: str, now: datetime
) -> VerificationRequest:
    # Only the latest verification token may be redeemed.
    session.exec(
        update(AuthToken)
        .where(
            col(AuthToken.identity_id) == identity_id,
            col(AuthToken.purpose) == AuthTokenPurpose.EMAIL_VERIFICATION,
            col(AuthToken.consumed_at).is_(None),
            col(AuthToken.revoked_at).is_(None),
        )
        .values(revoked_at=now)
    )
    token = generate_token()
    session.add(
        AuthToken(
            identity_id=identity_id,
            purpose=AuthTokenPurpose.EMAIL_VERIFICATION,
            email=email,
            token_digest=digest_token(token),
            created_at=now,
            expires_at=now + VERIFICATION_TOKEN_LIFETIME,
        )
    )
    return VerificationRequest(email=email, token=token)


def verify_registration(
    session: Session, token: str, password: str | SecretStr, *, now: datetime | None = None
) -> None:
    """Confirm email ownership and activate the account if nothing blocks it.

    Raises InvalidVerificationError for an unknown, malformed, expired, used, or
    superseded token, a wrong registration password, and any state change since
    the token was issued. A failed attempt never consumes the token or changes
    the account. Re-entering the registration password stops a link sent to a
    mailbox owner from verifying an account whose credentials someone else chose.
    """
    moment = now or utc_now()
    stored = _find_redeemable(session, token, moment) if is_well_formed_token(token) else None
    # End the read transaction so the slow hash check holds no database lock.
    session.rollback()
    # A missing record is verified against a placeholder to keep timing uniform.
    if not verify_password(password, stored.password_hash if stored else None) or not stored:
        raise InvalidVerificationError
    _redeem(session, stored, moment)


def _find_redeemable(session: Session, token: str, now: datetime) -> _RedeemableToken | None:
    statement = (
        select(AuthToken, Identity, Client)
        .join(Identity, col(Identity.id) == AuthToken.identity_id)
        .join(Client, col(Client.id) == Identity.client_id)
        .where(
            AuthToken.token_digest == digest_token(token),
            AuthToken.purpose == AuthTokenPurpose.EMAIL_VERIFICATION,
        )
    )
    row = session.exec(statement).first()
    if row is None:
        return None
    stored_token, identity, client = row
    if (
        stored_token.consumed_at is not None
        or stored_token.revoked_at is not None
        or stored_token.expires_at <= now
        or identity.role is not IdentityRole.CLIENT
        or identity.password_hash is None
        or identity.email_verified_at is not None
        or client.email != stored_token.email
    ):
        return None
    assert stored_token.id is not None and identity.id is not None and client.id is not None
    return _RedeemableToken(
        token_id=stored_token.id,
        identity_id=identity.id,
        client_id=client.id,
        email=stored_token.email,
        password_hash=identity.password_hash,
    )


def _redeem(session: Session, stored: _RedeemableToken, now: datetime) -> None:
    try:
        consumed = session.exec(
            update(AuthToken)
            .where(
                col(AuthToken.id) == stored.token_id,
                col(AuthToken.consumed_at).is_(None),
                col(AuthToken.revoked_at).is_(None),
                col(AuthToken.expires_at) > now,
            )
            .values(consumed_at=now)
        )
        # Each guard compares against what the password check saw, so a change made
        # since then makes the redemption fail instead of verifying a different state.
        verified = session.exec(
            update(Identity)
            .where(
                col(Identity.id) == stored.identity_id,
                col(Identity.role) == IdentityRole.CLIENT,
                col(Identity.email_verified_at).is_(None),
                col(Identity.password_hash) == stored.password_hash,
            )
            .values(email_verified_at=now)
        )
        email_still_current = session.exec(
            select(col(Client.id)).where(
                Client.id == stored.client_id, Client.email == stored.email
            )
        ).first()
        if consumed.rowcount != 1 or verified.rowcount != 1 or email_still_current is None:
            raise InvalidVerificationError
        # Activation never overrides a block imposed by the owner in the meantime.
        session.exec(
            update(Client)
            .where(
                col(Client.id) == stored.client_id,
                col(Client.account_status) == AccountStatus.PENDING_ACTIVATION,
            )
            .values(account_status=AccountStatus.ACTIVE)
        )
        session.commit()
    except BaseException:
        session.rollback()
        raise
