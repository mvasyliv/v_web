import hmac
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from v_web.main import create_app
from v_web.models import (
    AccountStatus,
    Client,
    CooperationStatus,
    CooperationTransition,
    Identity,
    IdentityRole,
    Order,
    OrderStatus,
)
from v_web.owner import create_owner
from v_web.passwords import hash_password
from v_web.sessions import login
from v_web.web.sessions import COOKIE_NAME

PASSWORD = "A sufficiently long test password"
OWNER_EMAIL = "owner@example.com"
CLIENT_EMAIL = "client@example.com"
NOW = datetime(2026, 12, 6, tzinfo=UTC)
END_PATH = "/owner/clients/1/cooperation/end"
REACTIVATE_PATH = "/owner/clients/1/cooperation/reactivate"


@pytest.fixture
def cooperation_accounts(session):
    create_owner(session, email=OWNER_EMAIL, password=PASSWORD)
    with session.begin():
        client = Client(
            name="Client",
            email=CLIENT_EMAIL,
            account_status=AccountStatus.ACTIVE,
            cooperation_status=CooperationStatus.ACTIVE,
        )
        session.add(client)
        session.flush()
        identity = Identity(
            role=IdentityRole.CLIENT,
            client_id=client.id,
            email_verified_at=NOW,
            password_hash=hash_password(PASSWORD),
        )
        session.add(identity)
    return {
        "owner": login(session, OWNER_EMAIL, PASSWORD, None),
        "client": login(session, CLIENT_EMAIL, PASSWORD, None),
    }


def _post_action(web_client, session_token: str, path: str, *, csrf: bool = True):
    page = web_client.get(path, headers={"Cookie": f"{COOKIE_NAME}={session_token}"})
    if page.status_code == 200:
        match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', page.text)
        assert match is not None
    else:
        page = web_client.get("/register", headers={"Cookie": f"{COOKIE_NAME}={session_token}"})
        assert page.status_code == 200
    csrf_seed = web_client.cookies.get("v_web_local_csrf")
    assert csrf_seed is not None
    proof = hmac.digest(
        csrf_seed.encode("ascii"),
        f"csrf:v1:{session_token}:POST:{path}".encode(),
        "sha256",
    ).hex()
    cookie = f"{COOKIE_NAME}={session_token}; v_web_local_csrf={csrf_seed}"
    headers = {"Cookie": cookie}
    if csrf:
        headers["X-CSRF-Token"] = proof
    return web_client.post(path, headers=headers)


def _post_end(web_client, session_token: str, *, csrf: bool = True):
    return _post_action(web_client, session_token, END_PATH, csrf=csrf)


def _post_reactivate(web_client, session_token: str, *, csrf: bool = True):
    return _post_action(web_client, session_token, REACTIVATE_PATH, csrf=csrf)


@pytest.mark.parametrize("closed_status", [OrderStatus.COMPLETED, OrderStatus.CANCELLED])
def test_owner_can_end_cooperation_once_and_preserve_order_history(
    web_client, session, cooperation_accounts, closed_status
):
    with session.begin():
        client = session.get(Client, 1)
        order = Order(
            client_id=client.id,
            title="Completed request",
            description="Work already finished",
            status=closed_status,
            created_at=NOW,
            updated_at=NOW,
            closed_at=NOW,
        )
        session.add(order)

    page = web_client.get(
        END_PATH,
        headers={"Cookie": f"{COOKIE_NAME}={cooperation_accounts['owner']}"},
    )
    assert page.status_code == 200
    first = _post_end(web_client, cooperation_accounts["owner"])
    assert first.status_code == 303

    with session.begin():
        client = session.get(Client, 1)
        assert client.cooperation_status is CooperationStatus.ENDED
        assert client.account_status is AccountStatus.ACTIVE
        assert client.cooperation_ended_at is not None
        ended_at = client.cooperation_ended_at
        updated_at = client.updated_at
        transition = session.exec(select(CooperationTransition)).one()
        assert transition.previous_status is CooperationStatus.ACTIVE
        assert transition.new_status is CooperationStatus.ENDED
        assert transition.actor_id == 1
        stored_order = session.get(Order, 1)
        assert stored_order is not None
        assert stored_order.client_id == client.id

    own_profile = web_client.get(
        "/clients/me",
        headers={"Cookie": f"{COOKIE_NAME}={cooperation_accounts['client']}"},
    )
    assert own_profile.status_code == 200

    repeated = _post_end(web_client, cooperation_accounts["owner"])
    assert repeated.status_code == 303
    with session.begin():
        client = session.get(Client, 1)
        assert client.cooperation_ended_at == ended_at
        assert client.updated_at == updated_at
        assert len(session.exec(select(CooperationTransition)).all()) == 1


@pytest.mark.parametrize("open_status", [OrderStatus.NEW, OrderStatus.IN_PROGRESS])
def test_open_orders_prevent_ending_cooperation_without_changes(
    web_client, session, cooperation_accounts, open_status
):
    with session.begin():
        session.add(
            Order(
                client_id=1,
                title="Open request",
                description="Work has not been closed",
                status=open_status,
            )
        )

    response = _post_end(web_client, cooperation_accounts["owner"])
    assert response.status_code == 409
    assert "open orders" in response.json()["detail"].lower()
    with session.begin():
        client = session.get(Client, 1)
        assert client.cooperation_status is CooperationStatus.ACTIVE
        assert client.cooperation_ended_at is None
        assert session.exec(select(CooperationTransition)).all() == []
        assert session.exec(select(Order)).one().status is open_status


def test_only_owner_can_end_cooperation_and_csrf_is_required(
    web_client, cooperation_accounts, session
):
    client_response = _post_end(web_client, cooperation_accounts["client"])
    assert client_response.status_code == 403

    page = web_client.get(
        END_PATH,
        headers={"Cookie": f"{COOKIE_NAME}={cooperation_accounts['owner']}"},
    )
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', page.text)
    assert match is not None
    csrf_seed = web_client.cookies.get("v_web_local_csrf")
    assert csrf_seed is not None
    cookie = (
        f"{COOKIE_NAME}={cooperation_accounts['owner']}; "
        f"v_web_local_csrf={csrf_seed}"
    )
    missing_csrf = web_client.post(
        END_PATH,
        headers={"Cookie": cookie},
    )
    assert missing_csrf.status_code == 403

    with session.begin():
        client = session.get(Client, 1)
        assert client.cooperation_status is CooperationStatus.ACTIVE
        assert session.exec(select(CooperationTransition)).all() == []


def test_owner_can_reactivate_retained_client_and_repeat_safely(
    web_client, session, cooperation_accounts
):
    with session.begin():
        client = session.get(Client, 1)
        client.account_status = AccountStatus.BLOCKED
        client.cooperation_status = CooperationStatus.ENDED
        client.cooperation_ended_at = NOW
        client.updated_at = NOW
        session.add(
            CooperationTransition(
                client_id=client.id,
                actor_id=1,
                previous_status=CooperationStatus.ACTIVE,
                new_status=CooperationStatus.ENDED,
                occurred_at=NOW,
            )
        )
        identity = session.exec(select(Identity).where(Identity.client_id == 1)).one()
        identity_state = (identity.password_hash, identity.email_verified_at, identity.session_version)

    page = web_client.get(
        REACTIVATE_PATH,
        headers={"Cookie": f"{COOKIE_NAME}={cooperation_accounts['owner']}"},
    )
    assert page.status_code == 200
    assert "Reactivate cooperation" in page.text

    first = _post_reactivate(web_client, cooperation_accounts["owner"])
    assert first.status_code == 303
    with session.begin():
        client = session.get(Client, 1)
        assert client.cooperation_status is CooperationStatus.ACTIVE
        assert client.cooperation_ended_at is None
        assert client.account_status is AccountStatus.BLOCKED
        updated_at = client.updated_at
        transitions = session.exec(
            select(CooperationTransition).order_by(CooperationTransition.id)
        ).all()
        assert len(transitions) == 2
        event = transitions[-1]
        assert event.previous_status is CooperationStatus.ENDED
        assert event.new_status is CooperationStatus.ACTIVE
        assert event.actor_id == 1
        assert event.occurred_at == updated_at
        identity = session.exec(select(Identity).where(Identity.client_id == 1)).one()
        assert (identity.password_hash, identity.email_verified_at, identity.session_version) == (
            identity_state
        )

    repeated = _post_reactivate(web_client, cooperation_accounts["owner"])
    assert repeated.status_code == 303
    with session.begin():
        client = session.get(Client, 1)
        assert client.updated_at == updated_at
        assert len(session.exec(select(CooperationTransition)).all()) == 2


def test_only_owner_can_reactivate_cooperation_and_csrf_is_required(
    web_client, session, cooperation_accounts
):
    with session.begin():
        client = session.get(Client, 1)
        client.cooperation_status = CooperationStatus.ENDED
        client.cooperation_ended_at = NOW

    client_response = _post_reactivate(web_client, cooperation_accounts["client"])
    assert client_response.status_code == 403
    missing_csrf = _post_reactivate(
        web_client, cooperation_accounts["owner"], csrf=False
    )
    assert missing_csrf.status_code == 403
    with session.begin():
        client = session.get(Client, 1)
        assert client.cooperation_status is CooperationStatus.ENDED
        assert client.cooperation_ended_at == NOW
        assert session.exec(select(CooperationTransition)).all() == []


def test_concurrent_end_requests_create_one_transition(
    session, engine, cooperation_accounts, settings, email_sender
):
    tokens = [
        login(session, OWNER_EMAIL, PASSWORD, None),
        login(session, OWNER_EMAIL, PASSWORD, None),
    ]
    barrier = Barrier(2)

    def submit_end(token: str) -> int:
        application = create_app(settings=settings, email_sender=email_sender)
        with TestClient(application, follow_redirects=False) as browser:
            page = browser.get(
                END_PATH, headers={"Cookie": f"{COOKIE_NAME}={token}"}
            )
            assert page.status_code == 200
            form_token = re.search(
                r'name="csrf_token" value="([0-9a-f]+)"', page.text
            )[1]
            csrf_seed = browser.cookies.get("v_web_local_csrf")
            assert csrf_seed is not None
            barrier.wait(timeout=10)
            response = browser.post(
                END_PATH,
                headers={
                    "Cookie": (
                        f"{COOKIE_NAME}={token}; v_web_local_csrf={csrf_seed}"
                    )
                },
                data={"csrf_token": form_token},
            )
            return response.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(submit_end, tokens))

    assert responses == [303, 303]
    with session.begin():
        client = session.get(Client, 1)
        assert client.cooperation_status is CooperationStatus.ENDED
        assert client.cooperation_ended_at is not None
        transitions = session.exec(select(CooperationTransition)).all()
        assert len(transitions) == 1
        assert transitions[0].new_status is CooperationStatus.ENDED
