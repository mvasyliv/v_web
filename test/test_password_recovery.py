import re
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlmodel import Session, select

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
from v_web.owner import create_owner
from v_web.password_recovery import (
    InvalidPasswordResetError,
    request_password_reset,
    reset_password,
)
from v_web.passwords import hash_password, verify_password
from v_web.sessions import login

PASSWORD = "A sufficiently long password"
NEW_PASSWORD = "A completely new password"
OWNER = "owner@example.com"
CLIENT = "client@example.com"
NOW = datetime(2026, 12, 3, tzinfo=UTC)


def _csrf(web_client: TestClient, path: str) -> str:
    response = web_client.get(path)
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', response.text)
    assert response.status_code == 200 and match is not None
    return match.group(1)


def test_request_is_neutral_and_does_not_change_sessions(
    web_client: TestClient, session: Session
) -> None:
    create_owner(session, email=OWNER, password=PASSWORD)
    old = login(session, OWNER, PASSWORD, None)

    first = web_client.post(
        "/password-recovery",
        data={"email": OWNER, "csrf_token": _csrf(web_client, "/password-recovery")},
    )
    unknown = web_client.post(
        "/password-recovery",
        data={
            "email": "unknown@example.com",
            "csrf_token": _csrf(web_client, "/password-recovery"),
        },
    )

    assert first.status_code == unknown.status_code == 303
    assert first.headers["location"] == unknown.headers["location"] == (
        "/password-recovery/check-email"
    )
    row = session.exec(select(AuthSession)).one()
    assert row.revoked_at is None
    assert session.exec(select(AuthToken).where(
        AuthToken.purpose == AuthTokenPurpose.PASSWORD_RESET
    )).one().email == OWNER
    session.rollback()
    assert login(session, OWNER, PASSWORD, None) != old


def test_reset_changes_password_and_revokes_every_session(
    web_client: TestClient, session: Session
) -> None:
    create_owner(session, email=OWNER, password=PASSWORD)
    login(session, OWNER, PASSWORD, None)
    login(session, OWNER, PASSWORD, None)
    request = request_password_reset(session, OWNER, now=NOW)
    assert request is not None

    response = web_client.post(
        "/password-recovery/reset",
        data={
            "token": request.token,
            "password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD,
            "csrf_token": _csrf(
                web_client,
                f"/password-recovery/reset?token={request.token}",
            ),
        },
    )
    assert response.status_code == 303

    identity = session.exec(select(Identity)).one()
    assert verify_password(NEW_PASSWORD, identity.password_hash)
    assert not verify_password(PASSWORD, identity.password_hash)
    assert identity.session_version == 2
    assert all(
        row.revoked_at is not None
        for row in session.exec(select(AuthSession)).all()
    )
    token_row = session.exec(select(AuthToken)).one()
    assert token_row.consumed_at is not None


def test_reset_is_single_use_expiring_and_preserves_client_status(
    session: Session,
) -> None:
    with session.begin():
        client = Client(
            name="Client",
            email=CLIENT,
            account_status=AccountStatus.BLOCKED,
            cooperation_status=CooperationStatus.ENDED,
            cooperation_ended_at=NOW,
        )
        session.add(client)
        session.flush()
        identity = Identity(
            role=IdentityRole.CLIENT,
            client_id=client.id,
            password_hash=hash_password(PASSWORD),
            email_verified_at=NOW,
        )
        session.add(identity)
    request = request_password_reset(session, CLIENT, now=NOW)
    assert request is not None

    reset_password(session, request.token, NEW_PASSWORD, now=NOW)
    try:
        reset_password(session, request.token, PASSWORD, now=NOW)
    except InvalidPasswordResetError:
        pass
    else:
        raise AssertionError("The password-reset token was reusable")

    identity = session.exec(select(Identity)).one()
    client = session.exec(select(Client)).one()
    assert identity.session_version == 2
    assert verify_password(NEW_PASSWORD, identity.password_hash)
    assert client.account_status is AccountStatus.BLOCKED
    assert client.cooperation_status is CooperationStatus.ENDED

    expired = request_password_reset(session, CLIENT, now=NOW)
    assert expired is not None
    try:
        reset_password(
            session,
            expired.token,
            NEW_PASSWORD,
            now=NOW + timedelta(hours=24),
        )
    except InvalidPasswordResetError:
        pass
    else:
        raise AssertionError("The password-reset token did not expire")


def test_password_recovery_requests_are_rate_limited_by_ip(
    web_client: TestClient,
) -> None:
    csrf = _csrf(web_client, "/password-recovery")
    responses = [
        web_client.post(
            "/password-recovery",
            data={"email": "unknown@example.com", "csrf_token": csrf},
        )
        for _ in range(6)
    ]
    assert [response.status_code for response in responses] == [303] * 5 + [429]
