import hmac
import re
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import select

from v_web.models import (
    AccountStatus,
    AuthSession,
    Client,
    CooperationStatus,
    Identity,
    IdentityRole,
)
from v_web.models.client import AccountTransition
from v_web.owner import create_owner
from v_web.passwords import hash_password
from v_web.sessions import Principal, login
from v_web.web.authorization import (
    require_authenticated,
    require_client_access,
    require_owner,
)
from v_web.web.sessions import COOKIE_NAME

PASSWORD = "Long test-only password"
OWNER = "owner@example.com"
EMAIL = "client@example.com"
ENDED = datetime(2026, 1, 1, tzinfo=UTC)
PAGE = "/owner/clients/1/access"


@pytest.fixture
def accounts(web_client, session):
    create_owner(session, email=OWNER, password=PASSWORD)
    with session.begin():
        client = Client(name="Client", email=EMAIL, account_status=AccountStatus.ACTIVE,
                        cooperation_status=CooperationStatus.ENDED, cooperation_ended_at=ENDED)
        session.add(client)
        session.flush()
        session.add(Identity(role=IdentityRole.CLIENT, client_id=client.id,
                             email_verified_at=ENDED, password_hash=hash_password(PASSWORD)))
    web_client.base_url = "https://testserver"


def sign_in(browser, email):
    page = browser.get("/login")
    token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', page.text)[1]
    assert browser.post(
        "/login",
        data={"email": email, "password": PASSWORD, "csrf_token": token},
    ).status_code == 303


def form(browser):
    response = browser.get(PAGE)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert browser.cookies[COOKIE_NAME] not in response.text
    return {"csrf_token": re.search(r'name="csrf_token" value="([0-9a-f]+)"', response.text)[1]}


def csrf_for(browser, path):
    assert browser.get("/login").status_code == 200
    seed = browser.cookies.get("__Host-v_web_csrf")
    if seed is None:
        seed = browser.cookies.get("v_web_local_csrf")
    assert seed is not None
    session = browser.cookies.get(COOKIE_NAME)
    binding = session if session is not None else "anonymous"
    message = f"csrf:v1:{binding}:POST:{path}".encode()
    return hmac.digest(seed.encode("ascii"), message, "sha256").hex()


@pytest.mark.parametrize("cooperation_status", list(CooperationStatus))
def test_owner_block_and_unblock_preserve_cooperation(
    web_client, session, accounts, cooperation_status
):
    cooperation_ended_at = ENDED if cooperation_status is CooperationStatus.ENDED else None
    with session.begin():
        client = session.get(Client, 1)
        client.cooperation_status = cooperation_status
        client.cooperation_ended_at = cooperation_ended_at

    devices = [login(session, EMAIL, PASSWORD, None) for _ in range(2)]
    sign_in(web_client, OWNER)
    with session.begin():
        identity = session.exec(select(Identity).where(Identity.client_id == 1)).one()
        credentials = (identity.password_hash, identity.email_verified_at)
        version = identity.session_version
    for action, status, count in [("block", AccountStatus.BLOCKED, 1),
                                  ("unblock", AccountStatus.ACTIVE, 2)]:
        data = form(web_client)
        for attempt in range(2):
            response = web_client.post(f"{PAGE}/{action}", data=data)
            assert response.status_code == 303 and response.headers["location"] == PAGE
            with session.begin():
                client = session.get(Client, 1)
                assert client.account_status == status
                assert (client.cooperation_status, client.cooperation_ended_at) == (
                    cooperation_status, cooperation_ended_at
                )
                events = session.exec(select(AccountTransition).order_by(AccountTransition.id)).all()
                assert len(events) == count
                event = events[-1]
                assert event.client_id == client.id and event.new_status == status
                assert event.previous_status == (AccountStatus.ACTIVE if count == 1 else AccountStatus.BLOCKED)
                assert session.get(Identity, event.actor_id).role == IdentityRole.OWNER
                assert event.occurred_at == client.updated_at
                if attempt == 0:
                    changed_at = client.updated_at
                assert client.updated_at == changed_at
                assert credentials == (identity.password_hash, identity.email_verified_at)
                assert identity.session_version == version + 1
                rows = session.exec(select(AuthSession).where(AuthSession.identity_id == identity.id)).all()
                assert len(rows) == 2 and all(row.revoked_at is not None for row in rows)
        for token in devices:
            assert web_client.get("/account", headers={"Cookie": f"{COOKIE_NAME}={token}"}).status_code == 401
        if action == "block":
            login_page = web_client.get("/login")
            csrf = re.search(
                r'name="csrf_token" value="([0-9a-f]+)"', login_page.text
            )[1]
            assert web_client.post(
                "/login",
                data={"email": EMAIL, "password": PASSWORD, "csrf_token": csrf},
            ).status_code == 401
    sign_in(web_client, EMAIL)


@pytest.mark.parametrize("verified,has_password", [(False, False), (True, False), (False, True), (True, True)])
def test_unblock_uses_current_readiness(web_client, session, accounts, verified, has_password):
    with session.begin():
        client = session.get(Client, 1)
        identity = session.exec(select(Identity).where(Identity.client_id == 1)).one()
        client.account_status = AccountStatus.PENDING_ACTIVATION
        stored = identity.password_hash
        identity.password_hash = identity.email_verified_at = None
    sign_in(web_client, OWNER)
    assert web_client.post(f"{PAGE}/block", data=form(web_client)).status_code == 303
    with session.begin():
        identity.email_verified_at = ENDED if verified else None
        identity.password_hash = stored if has_password else None
    assert web_client.post(f"{PAGE}/unblock", data=form(web_client)).status_code == 303
    assert client.account_status == (
        AccountStatus.ACTIVE if verified and has_password else AccountStatus.PENDING_ACTIVATION
    )


def test_authorization_and_csrf(web_client, session, accounts):
    for email, expected in [(None, 401), (EMAIL, 403)]:
        if email:
            sign_in(web_client, email)
        for path in (PAGE, "/owner/clients/999/access"):
            assert web_client.get(path).status_code == expected
            for action in ("block", "unblock"):
                action_path = f"{path}/{action}"
                assert web_client.post(
                    action_path,
                    data={"csrf_token": csrf_for(web_client, action_path)},
                ).status_code == expected
    sign_in(web_client, OWNER)
    data = form(web_client)
    assert web_client.get("/owner/clients/999/access").status_code == 404
    assert web_client.get(f"{PAGE}/block").status_code == 405
    assert web_client.post(f"{PAGE}/block").status_code == 403
    assert web_client.post(f"{PAGE}/unblock", data=data).status_code == 403
    assert web_client.post("/owner/clients/999/access/block", data=data).status_code == 403
    sign_in(web_client, OWNER)
    assert web_client.post(f"{PAGE}/block", data=data).status_code == 403
    assert session.get(Client, 1).account_status == AccountStatus.ACTIVE
    assert not session.exec(select(AccountTransition)).all()


def test_history_failure_rolls_back_block_and_revocation(web_client, session, accounts):
    token = login(session, EMAIL, PASSWORD, None)
    sign_in(web_client, OWNER)
    with session.begin():
        session.execute(text("DROP TABLE account_transition"))
    assert web_client.post(f"{PAGE}/block", data=form(web_client)).status_code == 503
    with session.begin():
        assert session.get(Client, 1).account_status == AccountStatus.ACTIVE
    assert web_client.get("/account", headers={"Cookie": f"{COOKIE_NAME}={token}"}).status_code == 200


def test_authorization_helpers_cover_owner_and_client_ownership():
    owner = Principal(identity_id=1, role=IdentityRole.OWNER, client_id=None)
    own_client = Principal(identity_id=2, role=IdentityRole.CLIENT, client_id=1)
    other_client = Principal(identity_id=3, role=IdentityRole.CLIENT, client_id=2)

    require_authenticated(owner)
    require_owner(owner)
    require_client_access(owner, client_id=999)
    require_client_access(own_client, client_id=1)

    with pytest.raises(HTTPException) as owner_error:
        require_owner(other_client)
    assert owner_error.value.status_code == 403

    with pytest.raises(HTTPException) as cross_client_error:
        require_client_access(other_client, client_id=1)
    assert cross_client_error.value.status_code == 403
