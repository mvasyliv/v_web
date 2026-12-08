import hmac
from datetime import UTC, datetime

import pytest
from sqlmodel import select

from v_web.models import (
    AccountStatus,
    Client,
    CooperationStatus,
    Identity,
    IdentityRole,
    Order,
    OrderStatus,
    OrderTransition,
    Project,
    ProjectStatus,
    ProjectVisibility,
)
from v_web.owner import create_owner
from v_web.passwords import hash_password
from v_web.sessions import login
from v_web.web.sessions import COOKIE_NAME

PASSWORD = "A sufficiently long test password"
START = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
CLIENT_EMAILS = ("alice@example.com", "bob@example.com", "ended@example.com")


@pytest.fixture
def order_accounts(session):
    create_owner(session, email="owner@example.com", password=PASSWORD)
    with session.begin():
        clients = [
            Client(
                name=f"Client {index}",
                email=email,
                account_status=AccountStatus.ACTIVE,
                cooperation_status=(
                    CooperationStatus.ENDED if index == 3 else CooperationStatus.ACTIVE
                ),
                cooperation_ended_at=START if index == 3 else None,
            )
            for index, email in enumerate(CLIENT_EMAILS, start=1)
        ]
        session.add_all(clients)
        session.flush()
        for client in clients:
            session.add(
                Identity(
                    role=IdentityRole.CLIENT,
                    client_id=client.id,
                    email_verified_at=START,
                    password_hash=hash_password(PASSWORD),
                )
            )
        session.add_all(
            [
                Project(
                    title="Public project",
                    description="A public portfolio project.",
                    status=ProjectStatus.ONGOING,
                    visibility=ProjectVisibility.PUBLIC,
                ),
                Project(
                    title="Hidden project",
                    description="A hidden portfolio project.",
                    status=ProjectStatus.COMPLETED,
                    visibility=ProjectVisibility.HIDDEN,
                ),
            ]
        )
    return {
        "owner": login(session, "owner@example.com", PASSWORD, None),
        "alice": login(session, CLIENT_EMAILS[0], PASSWORD, None),
        "bob": login(session, CLIENT_EMAILS[1], PASSWORD, None),
        "ended": login(session, CLIENT_EMAILS[2], PASSWORD, None),
    }


def _headers(web_client, token: str, method: str, path: str):
    page = web_client.get("/register")
    assert page.status_code == 200
    csrf_seed = web_client.cookies.get("v_web_local_csrf")
    assert csrf_seed is not None
    proof = hmac.digest(
        csrf_seed.encode("ascii"),
        f"csrf:v1:{token}:{method}:{path}".encode(),
        "sha256",
    ).hex()
    return {
        "Cookie": f"{COOKIE_NAME}={token}; v_web_local_csrf={csrf_seed}",
        "X-CSRF-Token": proof,
    }


def _submit(web_client, token: str, payload: dict):
    path = "/clients/me/orders"
    return web_client.post(
        path,
        json=payload,
        headers=_headers(web_client, token, "POST", path),
    )


def test_client_submits_standalone_order_owned_by_authenticated_client(
    web_client, order_accounts, session
):
    response = _submit(
        web_client,
        order_accounts["alice"],
        {"title": "Custom work", "description": "Build a tailored feature."},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["client_id"] == 1
    assert body["project_id"] is None
    assert body["title"] == "Custom work"
    assert body["description"] == "Build a tailored feature."
    assert body["status"] == "new"
    assert body["closed_at"] is None
    assert body["created_at"] == body["updated_at"]
    stored = session.exec(select(Order)).one()
    assert stored.client_id == 1
    assert response.headers["cache-control"] == "no-store"


def test_client_can_submit_order_for_public_project(web_client, order_accounts):
    response = _submit(
        web_client,
        order_accounts["alice"],
        {
            "title": "Improve project",
            "description": "Add a new feature to the selected portfolio project.",
            "project_id": 1,
        },
    )

    assert response.status_code == 201
    assert response.json()["project_id"] == 1


@pytest.mark.parametrize("project_id", [2, 999])
def test_client_cannot_submit_order_for_hidden_or_missing_project(
    web_client, order_accounts, session, project_id
):
    response = _submit(
        web_client,
        order_accounts["alice"],
        {
            "title": "Unavailable project",
            "description": "This project is not selectable.",
            "project_id": project_id,
        },
    )

    assert response.status_code == 422
    assert session.exec(select(Order)).all() == []


def test_order_submission_rejects_extra_and_invalid_fields(web_client, order_accounts):
    path = "/clients/me/orders"
    response = web_client.post(
        path,
        json={
            "title": "Forged owner",
            "description": "Try to assign a different client.",
            "client_id": 2,
        },
        headers=_headers(web_client, order_accounts["alice"], "POST", path),
    )

    assert response.status_code == 422
    assert "Try to assign a different client." not in response.text


def test_client_reads_only_their_own_order_list_and_detail(
    web_client, order_accounts, session
):
    first = _submit(
        web_client,
        order_accounts["alice"],
        {"title": "Alice order", "description": "Private details for Alice."},
    )
    second = _submit(
        web_client,
        order_accounts["bob"],
        {"title": "Bob order", "description": "Private details for Bob."},
    )
    assert first.status_code == second.status_code == 201
    alice_order_id = first.json()["id"]
    bob_order_id = second.json()["id"]

    alice_list = web_client.get(
        "/clients/me/orders",
        headers={"Cookie": f"{COOKIE_NAME}={order_accounts['alice']}"},
    )
    assert alice_list.status_code == 200
    assert [item["id"] for item in alice_list.json()] == [alice_order_id]
    assert "Private details for Bob." not in alice_list.text

    own_detail = web_client.get(
        f"/clients/me/orders/{alice_order_id}",
        headers={"Cookie": f"{COOKIE_NAME}={order_accounts['alice']}"},
    )
    foreign_detail = web_client.get(
        f"/clients/me/orders/{bob_order_id}",
        headers={"Cookie": f"{COOKIE_NAME}={order_accounts['alice']}"},
    )
    assert own_detail.status_code == 200
    assert own_detail.json()["description"] == "Private details for Alice."
    assert foreign_detail.status_code == 404
    assert "Private details for Bob." not in foreign_detail.text
    assert len(session.exec(select(Order)).all()) == 2


def test_ended_client_can_read_history_but_cannot_submit(web_client, order_accounts):
    listing = web_client.get(
        "/clients/me/orders",
        headers={"Cookie": f"{COOKIE_NAME}={order_accounts['ended']}"},
    )
    assert listing.status_code == 200

    response = _submit(
        web_client,
        order_accounts["ended"],
        {"title": "New request", "description": "This cooperation has ended."},
    )
    assert response.status_code == 409


def test_order_routes_require_client_authentication(web_client, order_accounts):
    assert web_client.get("/clients/me/orders").status_code == 401
    assert (
        web_client.get(
            "/clients/me/orders",
            headers={"Cookie": f"{COOKIE_NAME}={order_accounts['owner']}"},
        ).status_code
        == 403
    )
    assert (
        web_client.post(
            "/clients/me/orders",
            json={"title": "No auth", "description": "No session."},
        ).status_code
        == 403
    )


def test_order_detail_rejects_invalid_id(web_client, order_accounts):
    response = web_client.get(
        "/clients/me/orders/0",
        headers={"Cookie": f"{COOKIE_NAME}={order_accounts['alice']}"},
    )

    assert response.status_code == 422


def test_client_cancels_own_new_order_and_records_private_transition(
    web_client, order_accounts, session, monkeypatch
):
    response = _submit(
        web_client,
        order_accounts["alice"],
        {"title": "Cancel this", "description": "Work is no longer needed."},
    )
    order_id = response.json()["id"]
    cancelled_at = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
    monkeypatch.setattr("v_web.web.orders.utc_now", lambda: cancelled_at)
    path = f"/clients/me/orders/{order_id}/cancel"

    cancelled = web_client.post(
        path,
        headers=_headers(web_client, order_accounts["alice"], "POST", path),
    )

    assert cancelled.status_code == 200
    data = cancelled.json()
    assert data["status"] == "cancelled"
    assert data["closed_at"] == cancelled_at.isoformat().replace("+00:00", "Z")
    assert data["updated_at"] == data["closed_at"]
    with session.begin():
        order = session.get(Order, order_id)
        assert order.status is OrderStatus.CANCELLED
        assert order.closed_at == cancelled_at
        transition = session.exec(select(OrderTransition)).one()
        assert transition.order_id == order_id
        assert transition.actor_id == 2
        assert transition.previous_status is OrderStatus.NEW
        assert transition.new_status is OrderStatus.CANCELLED
        assert transition.occurred_at == cancelled_at


def test_cancellation_retry_is_noop_without_duplicate_history(
    web_client, order_accounts, session, monkeypatch
):
    response = _submit(
        web_client,
        order_accounts["alice"],
        {"title": "Retry cancel", "description": "Cancel this request once."},
    )
    order_id = response.json()["id"]
    first_time = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
    monkeypatch.setattr("v_web.web.orders.utc_now", lambda: first_time)
    path = f"/clients/me/orders/{order_id}/cancel"
    first = web_client.post(
        path,
        headers=_headers(web_client, order_accounts["alice"], "POST", path),
    )
    assert first.status_code == 200

    monkeypatch.setattr(
        "v_web.web.orders.utc_now", lambda: datetime(2027, 1, 1, tzinfo=UTC)
    )
    retry = web_client.post(
        path,
        headers=_headers(web_client, order_accounts["alice"], "POST", path),
    )

    assert retry.status_code == 200
    assert retry.json()["closed_at"] == first.json()["closed_at"]
    assert retry.json()["updated_at"] == first.json()["updated_at"]
    assert len(session.exec(select(OrderTransition)).all()) == 1


def test_client_cannot_cancel_other_clients_or_non_new_orders(
    web_client, order_accounts, session
):
    own = _submit(
        web_client,
        order_accounts["alice"],
        {"title": "Own", "description": "New request."},
    )
    other = _submit(
        web_client,
        order_accounts["bob"],
        {"title": "Other", "description": "Another client's request."},
    )
    with session.begin():
        other_order = session.get(Order, other.json()["id"])
        other_order.status = OrderStatus.IN_PROGRESS
    foreign_path = f"/clients/me/orders/{other.json()['id']}/cancel"
    foreign = web_client.post(
        foreign_path,
        headers=_headers(web_client, order_accounts["alice"], "POST", foreign_path),
    )
    assert foreign.status_code == 404

    with session.begin():
        own_order = session.get(Order, own.json()["id"])
        own_order.status = OrderStatus.IN_PROGRESS
    own_path = f"/clients/me/orders/{own.json()['id']}/cancel"
    in_progress = web_client.post(
        own_path,
        headers=_headers(web_client, order_accounts["alice"], "POST", own_path),
    )
    assert in_progress.status_code == 409
    with session.begin():
        own_order = session.get(Order, own.json()["id"])
        assert own_order.status is OrderStatus.IN_PROGRESS
        assert own_order.closed_at is None
        assert session.exec(select(OrderTransition)).all() == []


def test_cancel_endpoint_requires_authentication_and_csrf(web_client, order_accounts):
    assert web_client.post("/clients/me/orders/1/cancel").status_code == 403
    assert (
        web_client.post(
            "/clients/me/orders/1/cancel",
            headers={"Cookie": f"{COOKIE_NAME}={order_accounts['owner']}"},
        ).status_code
        == 403
    )
