from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from v_web import registration
from v_web.invitation import InvitationRequest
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
from v_web.passwords import hash_password
from v_web.registration import (
    VERIFICATION_TOKEN_LIFETIME,
    InvalidVerificationError,
    register_client,
    verify_registration,
)
from v_web.schemas import ClientRegistration
from v_web.tokens import digest_token

PASSWORD = "a long enough password"
NOW = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


def _registration(**overrides: str) -> ClientRegistration:
    values = {
        "name": "Alice",
        "email": " Alice@Example.COM ",
        "company": "Acme",
        "password": PASSWORD,
    } | overrides
    return ClientRegistration.model_validate(values)


def _client(session: Session, email: str = "alice@example.com") -> Client:
    return session.exec(select(Client).where(Client.email == email)).one()


def _identity(session: Session, client: Client) -> Identity:
    return session.exec(select(Identity).where(Identity.client_id == client.id)).one()


def _tokens(session: Session) -> list[AuthToken]:
    return list(session.exec(select(AuthToken).order_by(AuthToken.id)))  # type: ignore[arg-type]


def test_registration_creates_pending_client_identity_and_token(session: Session) -> None:
    request = register_client(session, _registration(), now=NOW)

    assert request is not None
    assert request.email == "alice@example.com"
    client = _client(session)
    identity = _identity(session, client)
    assert client.name == "Alice"
    assert client.company == "Acme"
    assert client.account_status is AccountStatus.PENDING_ACTIVATION
    assert client.cooperation_status is CooperationStatus.ACTIVE
    assert client.cooperation_ended_at is None
    assert identity.role is IdentityRole.CLIENT
    assert identity.email is None
    assert identity.email_verified_at is None
    assert identity.password_hash is not None
    assert identity.password_hash.startswith("$argon2id$")
    assert PASSWORD not in identity.password_hash

    [token] = _tokens(session)
    assert token.purpose is AuthTokenPurpose.EMAIL_VERIFICATION
    assert token.identity_id == identity.id
    assert token.email == "alice@example.com"
    assert token.token_digest == digest_token(request.token)
    assert token.token_digest != request.token
    assert token.created_at == NOW
    assert token.expires_at == NOW + VERIFICATION_TOKEN_LIFETIME == NOW + timedelta(hours=24)
    assert token.consumed_at is None
    assert token.revoked_at is None
    assert request.token not in repr(request)


def test_registration_never_creates_an_owner(session: Session) -> None:
    register_client(session, _registration(), now=NOW)

    roles = session.exec(select(Identity.role)).all()

    assert roles == [IdentityRole.CLIENT]


def test_owner_email_is_treated_as_a_duplicate(session: Session) -> None:
    create_owner(session, email="owner@example.com", password=PASSWORD)

    request = register_client(session, _registration(email="Owner@Example.com"), now=NOW)

    assert request is None
    assert session.exec(select(Client)).all() == []
    assert _tokens(session) == []


def test_repeated_registration_of_unverified_address_issues_a_new_token(
    session: Session,
) -> None:
    first = register_client(session, _registration(), now=NOW)
    original_hash = _identity(session, _client(session)).password_hash

    second = register_client(
        session,
        _registration(name="Mallory", company="Evil", password="another long password"),
        now=NOW + timedelta(minutes=5),
    )

    assert first is not None and second is not None
    assert first.token != second.token
    client = _client(session)
    assert (client.name, client.company) == ("Alice", "Acme")
    assert _identity(session, client).password_hash == original_hash
    old, new = _tokens(session)
    assert old.revoked_at == NOW + timedelta(minutes=5)
    assert new.revoked_at is None
    assert session.exec(select(Client)).all() == [client]


def test_superseded_token_cannot_be_redeemed(session: Session) -> None:
    first = register_client(session, _registration(), now=NOW)
    second = register_client(session, _registration(), now=NOW + timedelta(minutes=1))
    assert first is not None and second is not None

    with pytest.raises(InvalidVerificationError):
        verify_registration(session, first.token, PASSWORD, now=NOW + timedelta(minutes=2))
    verify_registration(session, second.token, PASSWORD, now=NOW + timedelta(minutes=2))

    assert _client(session).account_status is AccountStatus.ACTIVE


@pytest.mark.parametrize("account_status", [AccountStatus.ACTIVE, AccountStatus.BLOCKED])
def test_registration_ignores_clients_that_are_not_pending(
    session: Session, account_status: AccountStatus
) -> None:
    register_client(session, _registration(), now=NOW)
    client = _client(session)
    client.account_status = account_status
    session.add(client)
    session.commit()

    assert register_client(session, _registration(), now=NOW) is None
    assert len(_tokens(session)) == 1
    assert _client(session).account_status is account_status


def test_registration_ignores_verified_and_ended_clients(session: Session) -> None:
    register_client(session, _registration(), now=NOW)
    identity = _identity(session, _client(session))
    identity.email_verified_at = NOW
    session.add(identity)
    session.commit()
    assert register_client(session, _registration(), now=NOW) is None

    identity.email_verified_at = None
    client = _client(session)
    client.cooperation_status = CooperationStatus.ENDED
    client.cooperation_ended_at = NOW
    session.add_all([identity, client])
    session.commit()
    assert register_client(session, _registration(), now=NOW) is None
    assert len(_tokens(session)) == 1


def test_registration_never_claims_an_owner_created_record(session: Session) -> None:
    session.add(Client(name="Owner Made", email="alice@example.com"))
    session.commit()

    assert register_client(session, _registration(), now=NOW) is None

    client = _client(session)
    assert client.name == "Owner Made"
    assert session.exec(select(Identity)).all() == []
    assert _tokens(session) == []


def test_unclaimed_owner_created_record_gets_an_invitation_not_a_verification(
    session: Session,
) -> None:
    client = Client(name="Owner Made", email="alice@example.com", company="Their Co")
    session.add(client)
    session.flush()
    session.add(Identity(role=IdentityRole.CLIENT, client_id=client.id))
    session.commit()

    request = register_client(session, _registration(), now=NOW)

    assert isinstance(request, InvitationRequest)
    assert request.email == "alice@example.com"
    stored = _client(session)
    assert (stored.name, stored.company) == ("Owner Made", "Their Co")
    identity = _identity(session, stored)
    assert identity.password_hash is None
    assert identity.email_verified_at is None
    [token] = _tokens(session)
    assert token.purpose is AuthTokenPurpose.INVITATION
    assert token.token_digest == digest_token(request.token)


def test_ended_unclaimed_owner_created_record_is_not_invited(session: Session) -> None:
    client = Client(
        name="Owner Made",
        email="alice@example.com",
        cooperation_status=CooperationStatus.ENDED,
        cooperation_ended_at=NOW,
    )
    session.add(client)
    session.flush()
    session.add(Identity(role=IdentityRole.CLIENT, client_id=client.id))
    session.commit()

    assert register_client(session, _registration(), now=NOW) is None
    assert _tokens(session) == []


def test_blocked_unclaimed_owner_created_record_is_not_invited(session: Session) -> None:
    client = Client(
        name="Owner Made", email="alice@example.com", account_status=AccountStatus.BLOCKED
    )
    session.add(client)
    session.flush()
    session.add(Identity(role=IdentityRole.CLIENT, client_id=client.id))
    session.commit()

    assert register_client(session, _registration(), now=NOW) is None
    assert _tokens(session) == []


def test_lost_creation_race_is_reported_as_a_duplicate(session: Session) -> None:
    session.add(Client(name="Winner", email="alice@example.com"))
    session.commit()

    result = registration._create_pending_client(
        session, _registration(), hash_password(PASSWORD), NOW
    )

    assert result is None
    assert [client.name for client in session.exec(select(Client))] == ["Winner"]
    assert session.exec(select(Identity)).all() == []
    assert _tokens(session) == []


def test_verification_activates_the_account(session: Session) -> None:
    request = register_client(session, _registration(), now=NOW)
    assert request is not None
    later = NOW + timedelta(hours=1)

    verify_registration(session, request.token, PASSWORD, now=later)

    client = _client(session)
    identity = _identity(session, client)
    assert client.account_status is AccountStatus.ACTIVE
    assert client.cooperation_status is CooperationStatus.ACTIVE
    assert identity.email_verified_at == later
    assert _tokens(session)[0].consumed_at == later


def test_wrong_password_does_not_consume_the_token(session: Session) -> None:
    request = register_client(session, _registration(), now=NOW)
    assert request is not None

    for attempt in ("wrong password entirely", "", "short"):
        with pytest.raises(InvalidVerificationError):
            verify_registration(session, request.token, attempt, now=NOW)

    assert _client(session).account_status is AccountStatus.PENDING_ACTIVATION
    assert _identity(session, _client(session)).email_verified_at is None
    assert _tokens(session)[0].consumed_at is None
    verify_registration(session, request.token, PASSWORD, now=NOW)
    assert _client(session).account_status is AccountStatus.ACTIVE


@pytest.mark.parametrize("token", ["", "short", "x" * 43, "!" * 43, "A" * 44, "../etc/passwd"])
def test_unknown_or_malformed_tokens_are_rejected(session: Session, token: str) -> None:
    register_client(session, _registration(), now=NOW)

    with pytest.raises(InvalidVerificationError):
        verify_registration(session, token, PASSWORD, now=NOW)

    assert _client(session).account_status is AccountStatus.PENDING_ACTIVATION


def test_token_expires_exactly_at_its_deadline(session: Session) -> None:
    request = register_client(session, _registration(), now=NOW)
    assert request is not None
    deadline = NOW + VERIFICATION_TOKEN_LIFETIME

    with pytest.raises(InvalidVerificationError):
        verify_registration(session, request.token, PASSWORD, now=deadline)
    with pytest.raises(InvalidVerificationError):
        verify_registration(session, request.token, PASSWORD, now=deadline + timedelta(seconds=1))
    assert _client(session).account_status is AccountStatus.PENDING_ACTIVATION

    verify_registration(session, request.token, PASSWORD, now=deadline - timedelta(microseconds=1))
    assert _client(session).account_status is AccountStatus.ACTIVE


def test_token_is_single_use(session: Session) -> None:
    request = register_client(session, _registration(), now=NOW)
    assert request is not None
    verify_registration(session, request.token, PASSWORD, now=NOW)

    with pytest.raises(InvalidVerificationError):
        verify_registration(session, request.token, PASSWORD, now=NOW)


def test_verification_never_removes_an_owner_block(
    session: Session, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = register_client(session, _registration(), now=NOW)
    assert request is not None
    real_verify = registration.verify_password

    def block_during_verification(password: str, password_hash: str | None) -> bool:
        with Session(engine) as other:
            client = _client(other)
            client.account_status = AccountStatus.BLOCKED
            client.updated_at = NOW
            other.commit()
        return real_verify(password, password_hash)

    monkeypatch.setattr(registration, "verify_password", block_during_verification)
    verify_registration(session, request.token, PASSWORD, now=NOW)

    client = _client(session)
    assert client.account_status is AccountStatus.BLOCKED
    assert client.updated_at == NOW
    assert _identity(session, client).email_verified_at == NOW
    assert _tokens(session)[0].consumed_at == NOW


def test_activation_leaves_ended_cooperation_unchanged(session: Session) -> None:
    request = register_client(session, _registration(), now=NOW)
    assert request is not None
    client = _client(session)
    client.cooperation_status = CooperationStatus.ENDED
    client.cooperation_ended_at = NOW
    session.add(client)
    session.commit()

    verify_registration(session, request.token, PASSWORD, now=NOW)

    client = _client(session)
    assert client.account_status is AccountStatus.ACTIVE
    assert client.cooperation_status is CooperationStatus.ENDED
    assert client.cooperation_ended_at == NOW


def test_token_bound_to_another_email_is_rejected(session: Session) -> None:
    request = register_client(session, _registration(), now=NOW)
    assert request is not None
    client = _client(session)
    client.email = "changed@example.com"
    session.add(client)
    session.commit()

    with pytest.raises(InvalidVerificationError):
        verify_registration(session, request.token, PASSWORD, now=NOW)

    client = _client(session, "changed@example.com")
    assert client.account_status is AccountStatus.PENDING_ACTIVATION
    assert _identity(session, client).email_verified_at is None
    assert _tokens(session)[0].consumed_at is None


def test_credential_change_during_the_password_check_aborts_redemption(
    session: Session, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = register_client(session, _registration(), now=NOW)
    assert request is not None
    real_verify = registration.verify_password

    def verify_after_concurrent_change(password: object, password_hash: str | None) -> bool:
        result = real_verify(password, password_hash)  # type: ignore[arg-type]
        with Session(engine) as other:
            identity = other.exec(select(Identity)).one()
            identity.password_hash = hash_password("a replaced password")
            other.add(identity)
            other.commit()
        return result

    monkeypatch.setattr(registration, "verify_password", verify_after_concurrent_change)

    with pytest.raises(InvalidVerificationError):
        verify_registration(session, request.token, PASSWORD, now=NOW)

    session.expire_all()
    assert _client(session).account_status is AccountStatus.PENDING_ACTIVATION
    assert _identity(session, _client(session)).email_verified_at is None
    assert _tokens(session)[0].consumed_at is None


def test_token_revoked_during_the_password_check_aborts_redemption(
    session: Session, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = register_client(session, _registration(), now=NOW)
    assert request is not None
    real_verify = registration.verify_password

    def verify_after_reissue(password: object, password_hash: str | None) -> bool:
        result = real_verify(password, password_hash)  # type: ignore[arg-type]
        with Session(engine) as other:
            register_client(other, _registration(), now=NOW)
        return result

    monkeypatch.setattr(registration, "verify_password", verify_after_reissue)

    with pytest.raises(InvalidVerificationError):
        verify_registration(session, request.token, PASSWORD, now=NOW)

    session.expire_all()
    assert _client(session).account_status is AccountStatus.PENDING_ACTIVATION
    assert _identity(session, _client(session)).email_verified_at is None


def test_unknown_token_still_runs_a_password_check(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str | None] = []
    real_verify = registration.verify_password

    def recording_verify(password: object, password_hash: str | None) -> bool:
        calls.append(password_hash)
        return real_verify(password, password_hash)  # type: ignore[arg-type]

    monkeypatch.setattr(registration, "verify_password", recording_verify)

    for token in ("A" * 43, "malformed"):
        with pytest.raises(InvalidVerificationError):
            verify_registration(session, token, PASSWORD, now=NOW)

    # The missing record is checked against the placeholder, so timing stays uniform.
    assert calls == [None, None]


def test_failed_statements_do_not_leak_credentials(session: Session) -> None:
    session.add(Identity(role=IdentityRole.CLIENT, password_hash="$argon2id$leak-marker"))

    with pytest.raises(IntegrityError) as failure:
        session.commit()

    assert "leak-marker" not in str(failure.value)
