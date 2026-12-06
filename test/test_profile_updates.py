from datetime import UTC, datetime

from sqlmodel import select

from v_web.account_profile import update_client_profile
from v_web.email_change import (
    EmailChangeConflictError,
    InvalidEmailChangeError,
    request_email_change,
    verify_email_change,
)
from v_web.models import (
    AccountStatus,
    AuthSession,
    AuthToken,
    AuthTokenPurpose,
    Client,
    CooperationStatus,
    Identity,
    IdentityRole,
)
from v_web.passwords import hash_password
from v_web.schemas import ClientUpdate

NOW = datetime(2026, 12, 6, tzinfo=UTC)


def _client(session):
    client = Client(
        name="Old Name",
        email="old@example.com",
        account_status=AccountStatus.ACTIVE,
        cooperation_status=CooperationStatus.ACTIVE,
    )
    session.add(client)
    session.flush()
    identity = Identity(
        role=IdentityRole.CLIENT,
        client_id=client.id,
        password_hash=hash_password("A sufficiently long test password"),
        email_verified_at=NOW,
    )
    session.add(identity)
    session.flush()
    return client, identity


def test_profile_partial_update_preserves_status_fields(session):
    client, _identity = _client(session)
    updated = update_client_profile(
        session,
        client,
        ClientUpdate.model_validate({"name": " New Name ", "phone": "", "company": " Example "}),
        now=NOW,
    )
    assert updated.name == "New Name"
    assert updated.phone is None
    assert updated.company == "Example"
    assert updated.account_status is AccountStatus.ACTIVE
    assert updated.cooperation_status is CooperationStatus.ACTIVE


def test_verified_email_change_changes_address_and_revokes_sessions(session):
    client, identity = _client(session)
    old_session = AuthSession(
        identity_id=identity.id,
        session_version=identity.session_version,
        token_digest="a" * 64,
        created_at=NOW,
        last_activity_at=NOW,
        expires_at=NOW.replace(hour=23),
    )
    session.add(old_session)
    session.flush()

    change = request_email_change(
        session,
        identity_id=identity.id,
        client_id=client.id,
        email="New@Example.com",
        now=NOW,
    )
    assert client.email == "old@example.com"
    verify_email_change(session, change.token, now=NOW)
    session.expire_all()

    client = session.exec(select(Client)).one()
    identity = session.exec(select(Identity)).one()
    old_session = session.exec(select(AuthSession)).one()
    token = session.exec(
        select(AuthToken).where(AuthToken.purpose == AuthTokenPurpose.EMAIL_CHANGE)
    ).one()
    assert client.email == "new@example.com"
    assert identity.email_verified_at == NOW
    assert identity.session_version == 2
    assert old_session.revoked_at is not None
    assert token.consumed_at == NOW


def test_email_change_rejects_duplicate_and_is_single_use(session):
    client, identity = _client(session)
    other = Client(
        name="Other",
        email="taken@example.com",
        account_status=AccountStatus.ACTIVE,
        cooperation_status=CooperationStatus.ACTIVE,
    )
    session.add(other)
    session.flush()

    try:
        request_email_change(
            session,
            identity_id=identity.id,
            client_id=client.id,
            email="taken@example.com",
            now=NOW,
        )
    except EmailChangeConflictError:
        pass
    else:
        raise AssertionError("Duplicate email change was accepted")

    change = request_email_change(
        session,
        identity_id=identity.id,
        client_id=client.id,
        email="new@example.com",
        now=NOW,
    )
    verify_email_change(session, change.token, now=NOW)
    try:
        verify_email_change(session, change.token, now=NOW)
    except InvalidEmailChangeError:
        pass
    else:
        raise AssertionError("Email-change token was reusable")
