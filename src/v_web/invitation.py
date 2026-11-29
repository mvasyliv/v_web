from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from v_web.email_address import normalize_email
from v_web.models import (
    AccountStatus,
    AuthToken,
    AuthTokenPurpose,
    Client,
    Identity,
    IdentityRole,
)
from v_web.models.types import utc_now
from v_web.passwords import hash_password
from v_web.schemas import ClientCreate
from v_web.tokens import digest_token, generate_token, is_well_formed_token

INVITATION_TOKEN_LIFETIME = timedelta(hours=24)


class ClientInvitationError(Exception):
    """Base class for refusals reported to the authorized owner."""


class ClientEmailInUseError(ClientInvitationError):
    """Raised when the email already belongs to a Client or to the owner."""


class ClientNotFoundError(ClientInvitationError):
    """Raised when no Client has the requested email."""


class AlreadyClaimedError(ClientInvitationError):
    """Raised when the Client already has credentials, so recovery applies instead."""


class InvalidInvitationError(Exception):
    """Raised for every failed redemption, without saying which check failed."""


@dataclass(frozen=True)
class InvitationRequest:
    """A freshly issued invitation token that must be emailed to `email`."""

    email: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class _RedeemableInvitation:
    token_id: int
    identity_id: int
    client_id: int
    email: str


def create_client_by_owner(
    session: Session, data: ClientCreate, *, now: datetime | None = None
) -> InvitationRequest:
    """Create a Client for the owner and issue its invitation.

    The caller must already have established that the actor is the owner or an
    operator with equivalent access; nothing here checks authorization. The
    owner does not choose a password and creating the record verifies nothing:
    the Client gets a credential-less identity, starts in `pending_activation`
    with active cooperation, and claims the account through the invitation.

    Raises ClientEmailInUseError for an email used by any Client, in any state,
    or by the owner. Nothing is stored when an error is raised.
    """
    moment = now or utc_now()
    owner_statement = select(col(Identity.id)).where(Identity.email == data.email)
    if session.exec(owner_statement).first() is not None:
        raise ClientEmailInUseError("The email address is already in use.")
    return _create_pending_client(session, data, moment)


def _create_pending_client(
    session: Session, data: ClientCreate, now: datetime
) -> InvitationRequest:
    client = Client(name=data.name, email=data.email, phone=data.phone, company=data.company)
    session.add(client)
    try:
        session.flush()
        assert client.id is not None
        identity = Identity(role=IdentityRole.CLIENT, client_id=client.id)
        session.add(identity)
        session.flush()
        assert identity.id is not None
        request = issue_invitation(session, identity.id, data.email, now)
        session.commit()
    except IntegrityError as error:
        session.rollback()
        if "client.email" not in str(error.orig):
            raise
        # A concurrent creation of the same canonical email won the race.
        raise ClientEmailInUseError("The email address is already in use.") from error
    return request


def reissue_invitation(
    session: Session, email: str, *, now: datetime | None = None
) -> InvitationRequest:
    """Issue a new invitation for an unclaimed Client, revoking all earlier ones.

    As with creation, the caller is responsible for authorizing the owner.
    Raises ClientNotFoundError when no Client has the email and
    AlreadyClaimedError when the Client already has credentials or a verified
    email; those accounts use password recovery. An account block, cooperation
    state, and profile are never changed.
    """
    moment = now or utc_now()
    canonical_email = normalize_email(email)
    row = session.exec(
        select(Client, Identity)
        .join(Identity, col(Identity.client_id) == Client.id)
        .where(Client.email == canonical_email)
    ).first()
    if row is None:
        raise ClientNotFoundError("No client has this email address.")
    _client, identity = row
    if identity.id is None or not is_unclaimed(identity):
        raise AlreadyClaimedError("The client has already claimed the account.")
    request = issue_invitation(session, identity.id, canonical_email, moment)
    session.commit()
    return request


def is_unclaimed(identity: Identity) -> bool:
    """Whether an owner-created identity still has neither a password nor a verified email."""
    return (
        identity.role is IdentityRole.CLIENT
        and identity.password_hash is None
        and identity.email_verified_at is None
    )


def issue_invitation(
    session: Session, identity_id: int, email: str, now: datetime
) -> InvitationRequest:
    """Revoke earlier invitations and add a new one, without committing.

    Only the latest invitation may be redeemed. The partial unique index would
    reject a second active invitation, so the revocation must run in the same
    transaction as the insert.
    """
    session.exec(
        update(AuthToken)
        .where(
            col(AuthToken.identity_id) == identity_id,
            col(AuthToken.purpose) == AuthTokenPurpose.INVITATION,
            col(AuthToken.consumed_at).is_(None),
            col(AuthToken.revoked_at).is_(None),
        )
        .values(revoked_at=now)
    )
    token = generate_token()
    session.add(
        AuthToken(
            identity_id=identity_id,
            purpose=AuthTokenPurpose.INVITATION,
            email=email,
            token_digest=digest_token(token),
            created_at=now,
            expires_at=now + INVITATION_TOKEN_LIFETIME,
        )
    )
    return InvitationRequest(email=email, token=token)


def accept_invitation(
    session: Session, token: str, password: str | SecretStr, *, now: datetime | None = None
) -> None:
    """Redeem an invitation: store the chosen password and verify the email.

    Raises InvalidInvitationError for an unknown, malformed, expired, used, or
    superseded token, an account that is no longer unclaimed, and any change to
    the bound email since the invitation was issued. Raises InvalidPasswordError
    when the password breaks the length rules. Neither failure consumes the
    token or changes the account, so a recipient can retry with a better
    password. A pending account becomes active; an owner-imposed block and the
    cooperation state are left unchanged.
    """
    moment = now or utc_now()
    stored = _find_redeemable(session, token, moment) if is_well_formed_token(token) else None
    # End the read transaction so the slow hash holds no database lock.
    session.rollback()
    if stored is None:
        raise InvalidInvitationError
    password_hash = hash_password(password)
    _redeem(session, stored, password_hash, moment)


def _find_redeemable(
    session: Session, token: str, now: datetime
) -> _RedeemableInvitation | None:
    statement = (
        select(AuthToken, Identity, Client)
        .join(Identity, col(Identity.id) == AuthToken.identity_id)
        .join(Client, col(Client.id) == Identity.client_id)
        .where(
            AuthToken.token_digest == digest_token(token),
            AuthToken.purpose == AuthTokenPurpose.INVITATION,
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
        or not is_unclaimed(identity)
        or client.email != stored_token.email
    ):
        return None
    assert stored_token.id is not None and identity.id is not None and client.id is not None
    return _RedeemableInvitation(
        token_id=stored_token.id,
        identity_id=identity.id,
        client_id=client.id,
        email=stored_token.email,
    )


def _redeem(
    session: Session, stored: _RedeemableInvitation, password_hash: str, now: datetime
) -> None:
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
        # The guards keep a concurrent claim, reissue, or email change from being overwritten.
        claimed = session.exec(
            update(Identity)
            .where(
                col(Identity.id) == stored.identity_id,
                col(Identity.role) == IdentityRole.CLIENT,
                col(Identity.password_hash).is_(None),
                col(Identity.email_verified_at).is_(None),
            )
            .values(password_hash=password_hash, email_verified_at=now)
        )
        email_still_current = session.exec(
            select(col(Client.id)).where(
                Client.id == stored.client_id, Client.email == stored.email
            )
        ).first()
        if consumed.rowcount != 1 or claimed.rowcount != 1 or email_still_current is None:
            raise InvalidInvitationError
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
