import hmac
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session, select

from v_web import sessions
from v_web.main import create_app
from v_web.models import (
    AccountStatus,
    AuthSession,
    Client,
    CooperationStatus,
    Identity,
    IdentityRole,
)
from v_web.owner import create_owner
from v_web.passwords import hash_password
from v_web.settings import Settings, SettingsError, load_settings
from v_web.tokens import digest_token, generate_token
from v_web.web.sessions import COOKIE_NAME

PASSWORD = "A test-only long password"
EMAIL = "owner@example.com"
FORM = {"email": " Owner@Example.com ", "password": PASSWORD}
START = datetime(2026, 1, 1, tzinfo=UTC)


def login_form(web_client):
    page = web_client.get("/login")
    token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', page.text)[1]
    return {"csrf_token": token}


def logout_form(web_client):
    seed = web_client.cookies.get("v_web_local_csrf")
    if seed is None:
        seed = web_client.cookies.get("__Host-v_web_csrf")
    if seed is None:
        web_client.get("/login")
        seed = web_client.cookies.get("v_web_local_csrf")
        if seed is None:
            seed = web_client.cookies["__Host-v_web_csrf"]
    session = web_client.cookies.get(COOKIE_NAME)
    binding = session if session is not None else "anonymous"
    token = hmac.digest(
        seed.encode("ascii"),
        f"csrf:v1:{binding}:POST:/logout".encode(),
        "sha256",
    ).hex()
    return {"csrf_token": token}


@pytest.fixture
def owner(session):
    create_owner(session, email=EMAIL, password=PASSWORD)


def test_cookie_rotation_logout_and_device_isolation(web_client, session, owner):
    web_client.base_url = "https://testserver"
    assert web_client.get("/account").status_code == 401
    assert web_client.get("/login").status_code == 200
    assert web_client.get("/logout").status_code == 405

    def sign_in():
        response = web_client.post("/login", data=FORM | login_form(web_client))
        assert response.status_code == 303 and response.headers["location"] == "/account"
        set_cookie = next(
            value for value in response.headers.get_list("set-cookie")
            if value.lower().startswith("v_web_session=")
        )
        flags = set_cookie.lower().split("; ")[1:]
        assert set(flags) == {"httponly", "path=/", "samesite=lax"}
        assert response.headers["cache-control"] == "no-store"
        return response.cookies[COOKIE_NAME]

    other_device = sign_in()
    web_client.cookies.clear()
    first = sign_in()
    second = sign_in()
    assert len({first, second, other_device}) == 3
    page = web_client.get("/account")
    assert page.status_code == 200 and "Signed in as owner" in page.text
    assert second not in page.text
    rows = {row.token_digest: row for row in session.exec(select(AuthSession))}
    assert set(rows) == {digest_token(t) for t in (first, second, other_device)}
    assert rows[digest_token(first)].revoked_at is not None
    session.rollback()
    response = web_client.post("/logout", data=logout_form(web_client))
    assert response.status_code == 303 and "Max-Age=0" in response.headers["set-cookie"]
    assert COOKIE_NAME not in web_client.cookies
    for token, status in [(first, 401), (second, 401), (generate_token(), 401), (other_device, 200)]:
        assert web_client.get("/account", headers={"Cookie": f"{COOKIE_NAME}={token}"}).status_code == status


def test_secure_session_cookie_flags(engine, owner, email_sender):
    application = create_app(
        settings=Settings(base_url="https://localhost", email_backend="file"),
        email_sender=email_sender,
    )
    with TestClient(
        application,
        base_url="https://localhost",
        follow_redirects=False,
    ) as client:
        response = client.post("/login", data=FORM | login_form(client))

    assert response.status_code == 303
    session_cookie = next(
        value for value in response.headers.get_list("set-cookie")
        if value.lower().startswith(f"{COOKIE_NAME}=")
    )
    flags = {part.strip().lower() for part in session_cookie.split(";")[1:]}
    assert flags == {"httponly", "secure", "path=/", "samesite=lax"}


@pytest.mark.parametrize("limit", ["absolute", "idle"])
def test_exact_expiration_boundaries(session, owner, monkeypatch, limit):
    now = START
    monkeypatch.setattr(sessions, "utc_now", lambda: now)
    token = sessions.login(session, EMAIL, PASSWORD, None)
    with session.begin():
        row = session.exec(select(AuthSession)).one()
        assert row.created_at == row.last_activity_at == START
        assert row.expires_at == START + timedelta(hours=12)
    deadline = START + (timedelta(hours=12) if limit == "absolute" else timedelta(minutes=30))
    if limit == "absolute":
        while now + timedelta(minutes=29) < deadline:
            now += timedelta(minutes=29)
            with session.begin():
                sessions.authenticate_activity(session, token)
    now = deadline - timedelta(microseconds=1)
    with session.begin():
        sessions.authenticate_activity(session, token)
    if limit == "idle":
        deadline = now + timedelta(minutes=30)
    now = deadline
    with pytest.raises(sessions.AuthenticationDenied), session.begin():
        sessions.authenticate_activity(session, token)


def test_public_requests_and_failed_logins_do_not_extend_activity(web_client, owner, monkeypatch):
    web_client.base_url = "https://testserver"
    now = START
    monkeypatch.setattr(sessions, "utc_now", lambda: now)
    assert web_client.post("/login", data=FORM | login_form(web_client)).status_code == 303
    now += timedelta(minutes=29)
    assert web_client.get("/login").status_code == 200
    assert web_client.get("/").status_code == 200
    errors = [
                web_client.post(
                    "/login",
                    data={**FORM, **change, **login_form(web_client)},
                )
                for change in ({"email": "absent@example.com"}, {"password": "another wrong password"})
    ]
    assert all(response.status_code == 401 for response in errors)
    assert errors[0].text == errors[1].text
    now += timedelta(minutes=1)
    assert web_client.get("/account").status_code == 401


@pytest.mark.parametrize("change", ["blocked", "pending", "unverified", "no_password", "version", "erase"])
def test_current_client_access_is_checked_on_every_request(web_client, session, change):
    with session.begin():
        client = Client(name="Client", email=EMAIL, account_status=AccountStatus.ACTIVE,
                        cooperation_status=CooperationStatus.ENDED, cooperation_ended_at=START)
        session.add(client)
        session.flush()
        identity = Identity(role=IdentityRole.CLIENT, client_id=client.id, email_verified_at=START,
                            password_hash=hash_password(PASSWORD))
        session.add(identity)
    web_client.base_url = "https://testserver"
    assert web_client.post("/login", data=FORM | login_form(web_client)).status_code == 303
    assert "Signed in as client" in web_client.get("/account").text
    with session.begin():
        if change == "blocked":
            client.account_status = AccountStatus.BLOCKED
        elif change == "pending":
            client.account_status = AccountStatus.PENDING_ACTIVATION
        elif change == "unverified":
            identity.email_verified_at = None
        elif change == "no_password":
            identity.password_hash = None
        elif change == "version":
            identity.session_version += 1
        else:
            session.delete(identity)
    assert web_client.get("/account").status_code == 401
    if change != "version":
        denied = web_client.post("/login", data=FORM | login_form(web_client))
        assert denied.status_code == 401
        assert EMAIL not in denied.text and PASSWORD not in denied.text


@pytest.mark.parametrize("account_status", list(AccountStatus))
@pytest.mark.parametrize("cooperation_status", list(CooperationStatus))
def test_login_eligibility_depends_only_on_account_status(
    web_client, session, account_status, cooperation_status
):
    ended_at = START if cooperation_status is CooperationStatus.ENDED else None
    with session.begin():
        client = Client(
            name="Client",
            email="client@example.com",
            account_status=account_status,
            cooperation_status=cooperation_status,
            cooperation_ended_at=ended_at,
        )
        session.add(client)
        session.flush()
        session.add(
            Identity(
                role=IdentityRole.CLIENT,
                client_id=client.id,
                email_verified_at=START,
                password_hash=hash_password(PASSWORD),
            )
        )

    web_client.base_url = "https://testserver"
    response = web_client.post(
        "/login",
        data={
            "email": "client@example.com",
            "password": PASSWORD,
            **login_form(web_client),
        },
    )
    expected_status = 303 if account_status is AccountStatus.ACTIVE else 401
    assert response.status_code == expected_status
    session.refresh(client)
    assert client.account_status is account_status
    assert client.cooperation_status is cooperation_status
    assert client.cooperation_ended_at == ended_at


def test_stale_login_cannot_rotate_or_issue_after_concurrent_reset(session, engine, owner, monkeypatch):
    old_token = sessions.login(session, EMAIL, PASSWORD, None)
    verify = sessions.verify_password

    def reset_after_read(password, stored):
        with Session(engine) as other, other.begin():
            identity = other.exec(select(Identity)).one()
            sessions.revoke_all(other, identity.id)
        return verify(password, stored)

    monkeypatch.setattr(sessions, "verify_password", reset_after_read)
    with pytest.raises(sessions.AuthenticationDenied):
        sessions.login(session, EMAIL, PASSWORD, old_token)
    with session.begin():
        row = session.exec(select(AuthSession)).one()
        assert row.revoked_at is not None
        assert session.exec(select(Identity)).one().session_version == row.session_version + 1


def test_store_failure_is_not_a_logout_or_authentication(web_client: TestClient, session, owner):
    web_client.base_url = "https://testserver"
    assert web_client.post("/login", data=FORM | login_form(web_client)).status_code == 303
    with session.begin():
        session.execute(text("DROP TABLE auth_session"))
    for response in (
        web_client.get("/account"),
        web_client.post("/logout", data=logout_form(web_client)),
        web_client.post("/login", data=FORM | login_form(web_client)),
    ):
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers


def test_insecure_cookie_requires_explicit_local_http_configuration():
    assert not load_settings({}).allow_local_http_cookie
    assert load_settings({"V_WEB_ALLOW_LOCAL_HTTP_COOKIE": "1"}).allow_local_http_cookie
    for env in ({"V_WEB_BASE_URL": "https://localhost"}, {"V_WEB_BASE_URL": "https://example.com"},
                {"V_WEB_ALLOW_LOCAL_HTTP_COOKIE": "yes"}):
        with pytest.raises(SettingsError):
            load_settings({"V_WEB_ALLOW_LOCAL_HTTP_COOKIE": "1", **env})
