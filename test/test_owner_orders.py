import hmac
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
    OrderTransition,
)
from v_web.owner import create_owner
from v_web.passwords import hash_password
from v_web.sessions import Principal, login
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


def _create_order(web_client, token: str, title: str, description: str):
    path = "/clients/me/orders"
    return web_client.post(
        path,
        json={"title": title, "description": description},
        headers=_headers(web_client, token, "POST", path),
    )


def _action(web_client, token: str, order_id: int, action: str):
    path = f"/owner/orders/{order_id}/{action}"
    return web_client.post(
        path,
        headers=_headers(web_client, token, "POST", path),
    )


def _concurrent_post(
    token: str,
    path: str,
    barrier: Barrier,
    *,
    settings,
    email_sender,
    payload: dict | None = None,
):
    application = create_app(settings=settings, email_sender=email_sender)
    with TestClient(application, follow_redirects=False) as browser:
        page = browser.get("/register")
        assert page.status_code == 200
        csrf_seed = browser.cookies.get("v_web_local_csrf")
        assert csrf_seed is not None
        csrf = hmac.digest(
            csrf_seed.encode("ascii"),
            f"csrf:v1:{token}:POST:{path}".encode(),
            "sha256",
        ).hex()
        barrier.wait(timeout=10)
        headers = {
            "Cookie": f"{COOKIE_NAME}={token}; v_web_local_csrf={csrf_seed}",
            "X-CSRF-Token": csrf,
        }
        response = browser.post(path, json=payload, headers=headers)
        body = (
            response.json()
            if response.headers.get("content-type", "").startswith("application/json")
            else {}
        )
        return response.status_code, body


def test_owner_lists_filters_and_reads_orders_privately(web_client, order_accounts):
    first = _create_order(
        web_client, order_accounts["alice"], "First", "First private request."
    )
    second = _create_order(
        web_client, order_accounts["bob"], "Second", "Second private request."
    )
    assert first.status_code == second.status_code == 201

    listed = web_client.get(
        "/owner/orders?page=1&page_size=1",
        headers={"Cookie": f"{COOKIE_NAME}={order_accounts['owner']}"},
    )
    assert listed.status_code == 200
    assert listed.headers["cache-control"] == "no-store"
    assert listed.json()["total"] == 2
    assert (listed.json()["page"], listed.json()["page_size"]) == (1, 1)
    assert [item["id"] for item in listed.json()["items"]] == [first.json()["id"]]

    filtered = web_client.get(
        "/owner/orders?status=new",
        headers={"Cookie": f"{COOKIE_NAME}={order_accounts['owner']}"},
    )
    assert filtered.status_code == 200
    assert [item["status"] for item in filtered.json()["items"]] == ["new", "new"]

    detail = web_client.get(
        f"/owner/orders/{second.json()['id']}",
        headers={"Cookie": f"{COOKIE_NAME}={order_accounts['owner']}"},
    )
    assert detail.status_code == 200
    assert detail.json()["description"] == "Second private request."
    assert (
        web_client.get(
            "/owner/orders",
            headers={"Cookie": f"{COOKIE_NAME}={order_accounts['alice']}"},
        ).status_code
        == 403
    )
    assert web_client.get("/owner/orders").status_code == 401


@pytest.mark.parametrize(
    ("query", "status"),
    [
        ("page=0", 422),
        ("page_size=101", 422),
        ("status=unknown", 422),
    ],
)
def test_owner_order_list_validates_filters_and_pagination(
    web_client, order_accounts, query, status
):
    response = web_client.get(
        f"/owner/orders?{query}",
        headers={"Cookie": f"{COOKIE_NAME}={order_accounts['owner']}"},
    )
    assert response.status_code == status


def test_owner_transitions_follow_policy_and_record_private_history(
    web_client, order_accounts, session, monkeypatch
):
    created = _create_order(
        web_client, order_accounts["alice"], "Lifecycle", "Track every transition."
    )
    order_id = created.json()["id"]
    action_times = {
        "start": datetime(2026, 12, 8, 13, 0, tzinfo=UTC),
        "complete": datetime(2026, 12, 8, 14, 0, tzinfo=UTC),
        "reopen": datetime(2026, 12, 8, 15, 0, tzinfo=UTC),
        "cancel": datetime(2026, 12, 8, 16, 0, tzinfo=UTC),
    }

    results = []
    for action, timestamp in action_times.items():
        monkeypatch.setattr("v_web.web.owner_orders.utc_now", lambda now=timestamp: now)
        result = _action(web_client, order_accounts["owner"], order_id, action)
        assert result.status_code == 200
        results.append(result.json())

    assert [result["status"] for result in results] == [
        "in_progress",
        "completed",
        "in_progress",
        "cancelled",
    ]
    assert results[0]["closed_at"] is None
    assert results[1]["closed_at"] == action_times["complete"].isoformat().replace(
        "+00:00", "Z"
    )
    assert results[2]["closed_at"] is None
    assert results[3]["closed_at"] == action_times["cancel"].isoformat().replace(
        "+00:00", "Z"
    )
    with session.begin():
        order = session.get(Order, order_id)
        assert order.status is OrderStatus.CANCELLED
        assert order.closed_at == action_times["cancel"]
        events = session.exec(
            select(OrderTransition).order_by(OrderTransition.id)
        ).all()
        assert [
            (event.previous_status, event.new_status, event.occurred_at)
            for event in events
        ] == [
            (OrderStatus.NEW, OrderStatus.IN_PROGRESS, action_times["start"]),
            (OrderStatus.IN_PROGRESS, OrderStatus.COMPLETED, action_times["complete"]),
            (OrderStatus.COMPLETED, OrderStatus.IN_PROGRESS, action_times["reopen"]),
            (OrderStatus.IN_PROGRESS, OrderStatus.CANCELLED, action_times["cancel"]),
        ]
        assert all(event.actor_id == 1 for event in events)


def test_owner_can_cancel_new_order(web_client, order_accounts, session, monkeypatch):
    created = _create_order(
        web_client,
        order_accounts["alice"],
        "Owner cancel",
        "Cancel before work starts.",
    )
    order_id = created.json()["id"]
    cancelled_at = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)
    monkeypatch.setattr("v_web.web.owner_orders.utc_now", lambda: cancelled_at)

    cancelled = _action(web_client, order_accounts["owner"], order_id, "cancel")

    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["closed_at"] == cancelled_at.isoformat().replace(
        "+00:00", "Z"
    )
    event = session.exec(select(OrderTransition)).one()
    assert (event.previous_status, event.new_status) == (
        OrderStatus.NEW,
        OrderStatus.CANCELLED,
    )


def test_owner_transition_retries_do_not_change_timestamps_or_duplicate_events(
    web_client, order_accounts, session, monkeypatch
):
    created = _create_order(
        web_client, order_accounts["alice"], "Retry", "Retry a completed action."
    )
    order_id = created.json()["id"]
    original_time = datetime(2026, 12, 8, 13, 0, tzinfo=UTC)
    monkeypatch.setattr("v_web.web.owner_orders.utc_now", lambda: original_time)
    first = _action(web_client, order_accounts["owner"], order_id, "start")
    assert first.status_code == 200

    monkeypatch.setattr(
        "v_web.web.owner_orders.utc_now", lambda: datetime(2027, 1, 1, tzinfo=UTC)
    )
    retry = _action(web_client, order_accounts["owner"], order_id, "start")

    assert retry.status_code == 200
    assert retry.json()["updated_at"] == first.json()["updated_at"]
    assert retry.json()["closed_at"] == first.json()["closed_at"]
    assert len(session.exec(select(OrderTransition)).all()) == 1


def test_owner_cannot_reinterpret_start_as_reopen_or_transition_invalid_states(
    web_client, order_accounts, session
):
    created = _create_order(
        web_client, order_accounts["alice"], "Cancelled", "This request was cancelled."
    )
    order_id = created.json()["id"]
    client_cancel_path = f"/clients/me/orders/{order_id}/cancel"
    cancelled = web_client.post(
        client_cancel_path,
        headers=_headers(
            web_client, order_accounts["alice"], "POST", client_cancel_path
        ),
    )
    assert cancelled.status_code == 200

    stale_start = _action(web_client, order_accounts["owner"], order_id, "start")
    reopen = _action(web_client, order_accounts["owner"], order_id, "reopen")
    assert stale_start.status_code == 409
    assert reopen.status_code == 200
    assert reopen.json()["status"] == "in_progress"
    assert (
        _action(web_client, order_accounts["owner"], order_id, "complete").status_code
        == 200
    )
    invalid_cancel = _action(web_client, order_accounts["owner"], order_id, "cancel")
    assert invalid_cancel.status_code == 409

    with session.begin():
        events = session.exec(
            select(OrderTransition).order_by(OrderTransition.id)
        ).all()
        assert [(event.previous_status, event.new_status) for event in events] == [
            (OrderStatus.NEW, OrderStatus.CANCELLED),
            (OrderStatus.CANCELLED, OrderStatus.IN_PROGRESS),
            (OrderStatus.IN_PROGRESS, OrderStatus.COMPLETED),
        ]


def test_owner_cannot_start_or_reopen_after_cooperation_ended(
    web_client, order_accounts, session
):
    with session.begin():
        session.add(
            Order(
                client_id=3,
                title="Ended client",
                description="Cannot reopen after cooperation ended.",
                status=OrderStatus.CANCELLED,
                created_at=START,
                updated_at=START,
                closed_at=START,
            )
        )

    start = _action(web_client, order_accounts["owner"], 1, "start")
    reopen = _action(web_client, order_accounts["owner"], 1, "reopen")

    assert start.status_code == 409
    assert reopen.status_code == 409
    with session.begin():
        order = session.get(Order, 1)
        assert order.status is OrderStatus.CANCELLED
        assert order.closed_at == START
        assert session.exec(select(OrderTransition)).all() == []


def test_owner_actions_require_owner_authentication_and_csrf(
    web_client, order_accounts
):
    assert web_client.post("/owner/orders/1/start").status_code == 403
    assert (
        web_client.post(
            "/owner/orders/1/start",
            headers={"Cookie": f"{COOKIE_NAME}={order_accounts['alice']}"},
        ).status_code
        == 403
    )
    assert (
        web_client.post(
            "/owner/orders/1/start",
            headers=_headers(
                web_client, order_accounts["owner"], "POST", "/other-path"
            ),
        ).status_code
        == 403
    )
    assert _action(web_client, order_accounts["owner"], 99, "start").status_code == 404


@pytest.mark.parametrize(
    ("initial_status", "action"),
    [
        (OrderStatus.NEW, "complete"),
        (OrderStatus.NEW, "reopen"),
        (OrderStatus.COMPLETED, "start"),
        (OrderStatus.COMPLETED, "cancel"),
        (OrderStatus.CANCELLED, "start"),
        (OrderStatus.CANCELLED, "complete"),
    ],
)
def test_owner_rejects_every_unlisted_status_transition_without_changes(
    web_client, order_accounts, session, initial_status, action
):
    with session.begin():
        order = Order(
            client_id=1,
            title="Invalid transition",
            description="This status/action pair is not allowed.",
            status=initial_status,
            created_at=START,
            updated_at=START,
            closed_at=(
                START
                if initial_status in (OrderStatus.COMPLETED, OrderStatus.CANCELLED)
                else None
            ),
        )
        session.add(order)
        session.flush()
        order_id = order.id

    response = _action(web_client, order_accounts["owner"], order_id, action)

    assert response.status_code == 409
    with session.begin():
        order = session.get(Order, order_id)
        assert order.status is initial_status
        assert order.updated_at == START
        assert order.closed_at == (
            START
            if initial_status in (OrderStatus.COMPLETED, OrderStatus.CANCELLED)
            else None
        )
        assert session.exec(select(OrderTransition)).all() == []


@pytest.mark.parametrize(
    ("current_status", "action", "previous_status"),
    [
        (OrderStatus.IN_PROGRESS, "start", OrderStatus.NEW),
        (OrderStatus.COMPLETED, "complete", OrderStatus.IN_PROGRESS),
        (OrderStatus.CANCELLED, "cancel", OrderStatus.NEW),
        (OrderStatus.IN_PROGRESS, "reopen", OrderStatus.COMPLETED),
    ],
)
def test_owner_same_result_retries_preserve_timestamp_and_history(
    web_client,
    order_accounts,
    session,
    current_status,
    action,
    previous_status,
):
    with session.begin():
        order = Order(
            client_id=1,
            title="Retry transition",
            description="A repeated action must not change history.",
            status=current_status,
            created_at=START,
            updated_at=START,
            closed_at=(
                START
                if current_status in (OrderStatus.COMPLETED, OrderStatus.CANCELLED)
                else None
            ),
        )
        session.add(order)
        session.flush()
        order_id = order.id
        session.add(
            OrderTransition(
                order_id=order_id,
                actor_id=1,
                previous_status=previous_status,
                new_status=current_status,
                occurred_at=START,
            )
        )

    response = _action(web_client, order_accounts["owner"], order_id, action)

    assert response.status_code == 200
    with session.begin():
        order = session.get(Order, order_id)
        assert order.status is current_status
        assert order.updated_at == START
        assert order.closed_at == (
            START
            if current_status in (OrderStatus.COMPLETED, OrderStatus.CANCELLED)
            else None
        )
        assert len(session.exec(select(OrderTransition)).all()) == 1


def test_failed_history_insert_rolls_back_order_transition(
    web_client, order_accounts, session, monkeypatch
):
    with session.begin():
        order = Order(
            client_id=1,
            title="Atomic transition",
            description="Status and event must commit together.",
            status=OrderStatus.NEW,
            created_at=START,
            updated_at=START,
        )
        session.add(order)
        session.flush()
        order_id = order.id

    monkeypatch.setattr(
        "v_web.web.owner_orders.authenticate_activity",
        lambda _session, _token: Principal(
            identity_id=999,
            role=IdentityRole.OWNER,
            client_id=None,
        ),
    )
    response = _action(web_client, order_accounts["owner"], order_id, "start")

    assert response.status_code == 503
    with session.begin():
        order = session.get(Order, order_id)
        assert order.status is OrderStatus.NEW
        assert order.updated_at == START
        assert order.closed_at is None
        assert session.exec(select(OrderTransition)).all() == []


def test_concurrent_client_cancel_and_owner_start_apply_only_one_transition(
    web_client,
    session,
    order_accounts,
    settings,
    email_sender,
):
    created = _create_order(
        web_client, order_accounts["alice"], "Competing actions", "One wins."
    )
    order_id = created.json()["id"]
    barrier = Barrier(2)
    paths = [
        (order_accounts["alice"], f"/clients/me/orders/{order_id}/cancel"),
        (order_accounts["owner"], f"/owner/orders/{order_id}/start"),
    ]

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda args: _concurrent_post(
                    args[0],
                    args[1],
                    barrier,
                    settings=settings,
                    email_sender=email_sender,
                ),
                paths,
            )
        )

    assert sorted(status for status, _ in results) == [200, 409]
    with session.begin():
        order = session.get(Order, order_id)
        events = session.exec(select(OrderTransition)).all()
        assert len(events) == 1
        assert events[0].previous_status is OrderStatus.NEW
        assert events[0].new_status is order.status
        assert order.status in (OrderStatus.IN_PROGRESS, OrderStatus.CANCELLED)
        if order.status is OrderStatus.IN_PROGRESS:
            assert order.closed_at is None
            assert events[0].actor_id == 1
        else:
            assert order.closed_at is not None
            assert events[0].actor_id == 2


def test_concurrent_order_submission_and_cooperation_end_are_serialized(
    web_client,
    session,
    order_accounts,
    settings,
    email_sender,
):
    barrier = Barrier(2)
    order_path = "/clients/me/orders"
    end_path = "/owner/clients/1/cooperation/end"
    operations = [
        (
            order_accounts["alice"],
            order_path,
            {
                "title": "Concurrent request",
                "description": "Submit while cooperation may end.",
            },
        ),
        (order_accounts["owner"], end_path, None),
    ]

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda args: _concurrent_post(
                    args[0],
                    args[1],
                    barrier,
                    settings=settings,
                    email_sender=email_sender,
                    payload=args[2],
                ),
                operations,
            )
        )

    submit_status, end_status = results[0][0], results[1][0]
    assert (submit_status, end_status) in ((201, 409), (409, 303))
    with session.begin():
        client = session.get(Client, 1)
        orders = session.exec(select(Order).where(Order.client_id == 1)).all()
        transitions = session.exec(
            select(CooperationTransition).where(CooperationTransition.client_id == 1)
        ).all()
        if submit_status == 201:
            assert client.cooperation_status is CooperationStatus.ACTIVE
            assert len(orders) == 1
            assert orders[0].status is OrderStatus.NEW
            assert transitions == []
        else:
            assert client.cooperation_status is CooperationStatus.ENDED
            assert orders == []
            assert len(transitions) == 1
