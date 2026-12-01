from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from v_web import invitation
from v_web.invitation import (
    INVITATION_TOKEN_LIFETIME,
    AlreadyClaimedError,
    ClientEmailInUseError,
    ClientNotFoundError,
    InvalidInvitationError,
    accept_invitation,
    create_client_by_owner,
    reissue_invitation,
)
from v_web.models import (
    AccountStatus,
    AuthToken,
    AuthTokenPurpose,
    Client,
    CooperationStatus,
    Identity,
    IdentityRole,
)
from v_web.owner import create_owner
from v_web.passwords import InvalidPasswordError, hash_password, verify_password
from v_web.schemas import ClientCreate
from v_web.tokens import digest_token

PASSWORD = "a long enough password"
NOW = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


def _data(**overrides: str) -> ClientCreate:
    values = {"name": "Alice", "email": " Alice@Example.COM ", "company": "Acme"} | overrides
    return ClientCreate.model_validate(values)


def _client(session: Session, email: str = "alice@example.com") -> Client:
    session.expire_all()
    return session.exec(select(Client).where(Client.email == email)).one()


def _identity(session: Session, client: Client) -> Identity:
    return session.exec(select(Identity).where(Identity.client_id == client.id)).one()


def _tokens(session: Session) -> list[AuthToken]:
    session.expire_all()
    return list(session.exec(select(AuthToken).order_by(AuthToken.id)))  # type: ignore[arg-type]


def test_creation_stores_a_pending_client_without_credentials(session: Session) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)

    assert request.email == "alice@example.com"
    client = _client(session)
    assert (client.name, client.company) == ("Alice", "Acme")
    assert client.account_status is AccountStatus.PENDING_ACTIVATION
    assert client.cooperation_status is CooperationStatus.ACTIVE
    assert client.cooperation_ended_at is None
    identity = _identity(session, client)
    assert identity.role is IdentityRole.CLIENT
    assert identity.password_hash is None
    assert identity.email is None
    assert identity.email_verified_at is None


def test_the_invitation_token_is_stored_only_as_a_digest(session: Session) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)

    [token] = _tokens(session)
    assert token.purpose is AuthTokenPurpose.INVITATION
    assert token.email == "alice@example.com"
    assert token.token_digest == digest_token(request.token)
    assert request.token not in repr(token)
    assert request.token not in repr(request)
    assert token.created_at == NOW
    assert token.expires_at == NOW + INVITATION_TOKEN_LIFETIME
    assert INVITATION_TOKEN_LIFETIME == timedelta(hours=24)
    assert token.consumed_at is None
    assert token.revoked_at is None


@pytest.mark.parametrize("existing_state", ["pending", "ended", "blocked"])
def test_an_existing_client_email_is_refused_in_any_state(
    session: Session, existing_state: str
) -> None:
    client = Client(name="Existing", email="alice@example.com")
    if existing_state == "ended":
        client.cooperation_status = CooperationStatus.ENDED
        client.cooperation_ended_at = NOW
    if existing_state == "blocked":
        client.account_status = AccountStatus.BLOCKED
    session.add(client)
    session.commit()

    with pytest.raises(ClientEmailInUseError):
        create_client_by_owner(session, _data(email="ALICE@example.com"), now=NOW)

    assert [item.name for item in session.exec(select(Client))] == ["Existing"]
    assert session.exec(select(Identity)).all() == []
    assert _tokens(session) == []


def test_the_owner_email_is_refused(session: Session) -> None:
    create_owner(session, email="alice@example.com", password=PASSWORD)

    with pytest.raises(ClientEmailInUseError):
        create_client_by_owner(session, _data(), now=NOW)

    assert session.exec(select(Client)).all() == []
    assert _tokens(session) == []


def test_a_lost_creation_race_is_reported_as_a_conflict(session: Session) -> None:
    session.add(Client(name="Winner", email="alice@example.com"))
    session.commit()

    with pytest.raises(ClientEmailInUseError):
        invitation._create_pending_client(session, _data(), NOW)

    assert [item.name for item in session.exec(select(Client))] == ["Winner"]
    assert session.exec(select(Identity)).all() == []
    assert _tokens(session) == []


def test_accepting_sets_the_password_verifies_the_email_and_activates(
    session: Session,
) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)
    later = NOW + timedelta(hours=1)

    accept_invitation(session, request.token, PASSWORD, now=later)

    client = _client(session)
    identity = _identity(session, client)
    assert verify_password(PASSWORD, identity.password_hash)
    assert identity.email_verified_at == later
    assert client.account_status is AccountStatus.ACTIVE
    assert client.cooperation_status is CooperationStatus.ACTIVE
    assert identity.role is IdentityRole.CLIENT
    assert _tokens(session)[0].consumed_at == later


def test_a_token_is_single_use(session: Session) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)
    accept_invitation(session, request.token, PASSWORD, now=NOW)
    stored_hash = _identity(session, _client(session)).password_hash

    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, request.token, "another long password", now=NOW)

    assert _identity(session, _client(session)).password_hash == stored_hash


def test_the_token_expires_exactly_after_24_hours(session: Session) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)

    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, request.token, PASSWORD, now=NOW + INVITATION_TOKEN_LIFETIME)

    accept_invitation(
        session, request.token, PASSWORD, now=NOW + INVITATION_TOKEN_LIFETIME - timedelta(seconds=1)
    )
    assert _identity(session, _client(session)).password_hash is not None


@pytest.mark.parametrize("token", ["", "short", "!" * 43, "A" * 43, "A" * 500])
def test_unknown_or_malformed_tokens_change_nothing(session: Session, token: str) -> None:
    create_client_by_owner(session, _data(), now=NOW)

    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, token, PASSWORD, now=NOW)

    assert _identity(session, _client(session)).password_hash is None
    assert _tokens(session)[0].consumed_at is None


def test_a_verification_token_cannot_redeem_an_invitation(session: Session) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)
    [token] = _tokens(session)
    token.purpose = AuthTokenPurpose.EMAIL_VERIFICATION
    session.add(token)
    session.commit()

    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, request.token, PASSWORD, now=NOW)

    assert _identity(session, _client(session)).password_hash is None


@pytest.mark.parametrize("password", ["", "short", "x" * 129])
def test_a_rejected_password_does_not_consume_the_token(session: Session, password: str) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)

    with pytest.raises(InvalidPasswordError):
        accept_invitation(session, request.token, password, now=NOW)

    assert _identity(session, _client(session)).password_hash is None
    assert _tokens(session)[0].consumed_at is None
    accept_invitation(session, request.token, PASSWORD, now=NOW)
    assert _identity(session, _client(session)).password_hash is not None


def test_reissuing_revokes_earlier_invitations(session: Session) -> None:
    first = create_client_by_owner(session, _data(), now=NOW)
    later = NOW + timedelta(hours=2)

    second = reissue_invitation(session, " ALICE@example.com ", now=later)

    assert second.email == "alice@example.com"
    assert second.token != first.token
    tokens = _tokens(session)
    assert [token.revoked_at for token in tokens] == [later, None]
    assert tokens[1].expires_at == later + INVITATION_TOKEN_LIFETIME
    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, first.token, PASSWORD, now=later)
    accept_invitation(session, second.token, PASSWORD, now=later)
    assert _identity(session, _client(session)).password_hash is not None


def test_an_expired_invitation_can_be_reissued(session: Session) -> None:
    first = create_client_by_owner(session, _data(), now=NOW)
    later = NOW + timedelta(days=3)

    second = reissue_invitation(session, "alice@example.com", now=later)

    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, first.token, PASSWORD, now=later)
    accept_invitation(session, second.token, PASSWORD, now=later)


def test_reissuing_for_an_unknown_email_is_reported(session: Session) -> None:
    with pytest.raises(ClientNotFoundError):
        reissue_invitation(session, "nobody@example.com", now=NOW)


def test_reissuing_for_a_client_without_an_identity_is_reported(session: Session) -> None:
    session.add(Client(name="Legacy", email="alice@example.com"))
    session.commit()

    with pytest.raises(ClientNotFoundError):
        reissue_invitation(session, "alice@example.com", now=NOW)

    assert _tokens(session) == []


def test_an_invalid_email_is_reported_before_any_lookup(session: Session) -> None:
    with pytest.raises(ValueError, match="@-sign"):
        reissue_invitation(session, "not-an-email", now=NOW)


def test_a_claimed_account_cannot_be_reissued_or_reset(session: Session) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)
    accept_invitation(session, request.token, PASSWORD, now=NOW)
    stored_hash = _identity(session, _client(session)).password_hash

    with pytest.raises(AlreadyClaimedError):
        reissue_invitation(session, "alice@example.com", now=NOW)

    assert len(_tokens(session)) == 1
    assert _identity(session, _client(session)).password_hash == stored_hash


def test_a_self_registered_account_cannot_be_reissued(session: Session) -> None:
    client = Client(name="Self", email="alice@example.com")
    session.add(client)
    session.flush()
    session.add(
        Identity(
            role=IdentityRole.CLIENT, client_id=client.id, password_hash=hash_password(PASSWORD)
        )
    )
    session.commit()

    with pytest.raises(AlreadyClaimedError):
        reissue_invitation(session, "alice@example.com", now=NOW)


def test_accepting_never_removes_a_block(
    session: Session, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)

    def block_during_hash(password: str) -> str:
        with Session(engine) as other:
            client = _client(other)
            client.account_status = AccountStatus.BLOCKED
            client.updated_at = NOW
            other.commit()
        return hash_password(password)

    monkeypatch.setattr(invitation, "hash_password", block_during_hash)
    accept_invitation(session, request.token, PASSWORD, now=NOW)

    client = _client(session)
    assert client.account_status is AccountStatus.BLOCKED
    assert client.updated_at == NOW
    identity = _identity(session, client)
    assert identity.password_hash is not None
    assert identity.email_verified_at == NOW
    assert _tokens(session)[0].consumed_at == NOW


def test_accepting_never_changes_cooperation(session: Session) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)
    client = _client(session)
    client.cooperation_status = CooperationStatus.ENDED
    client.cooperation_ended_at = NOW
    session.add(client)
    session.commit()

    accept_invitation(session, request.token, PASSWORD, now=NOW)

    client = _client(session)
    assert client.cooperation_status is CooperationStatus.ENDED
    assert client.cooperation_ended_at == NOW
    assert client.account_status is AccountStatus.ACTIVE


def test_a_changed_email_invalidates_the_outstanding_invitation(session: Session) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)
    client = _client(session)
    client.email = "changed@example.com"
    session.add(client)
    session.commit()

    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, request.token, PASSWORD, now=NOW)

    assert _identity(session, _client(session, "changed@example.com")).password_hash is None


def test_a_claim_by_another_request_is_never_overwritten(
    session: Session, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)
    other_hash = hash_password("somebody else's password")

    def claim_meanwhile(password: str, *args: object) -> str:
        with Session(engine) as other:
            identity = other.exec(select(Identity)).one()
            identity.password_hash = other_hash
            identity.email_verified_at = NOW
            other.add(identity)
            other.commit()
        return hash_password(password)

    monkeypatch.setattr(invitation, "hash_password", claim_meanwhile)

    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, request.token, PASSWORD, now=NOW)

    assert _identity(session, _client(session)).password_hash == other_hash
    assert _tokens(session)[0].consumed_at is None


def test_a_reissue_during_hashing_stops_the_old_token(
    session: Session, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = create_client_by_owner(session, _data(), now=NOW)

    def reissue_meanwhile(password: str, *args: object) -> str:
        with Session(engine) as other:
            reissue_invitation(other, "alice@example.com", now=NOW)
        return hash_password(password)

    monkeypatch.setattr(invitation, "hash_password", reissue_meanwhile)

    with pytest.raises(InvalidInvitationError):
        accept_invitation(session, request.token, PASSWORD, now=NOW)

    assert _identity(session, _client(session)).password_hash is None
    assert [token.consumed_at for token in _tokens(session)] == [None, None]


def test_the_creation_path_does_not_touch_owner_privileges(session: Session) -> None:
    owner = create_owner(session, email="owner@example.com", password=PASSWORD)

    create_client_by_owner(session, _data(), now=NOW)

    roles = sorted(identity.role.value for identity in session.exec(select(Identity)))
    assert roles == [IdentityRole.CLIENT.value, IdentityRole.OWNER.value]
    session.refresh(owner)
    assert owner.role is IdentityRole.OWNER
