import re
from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from v_web.cli import main
from v_web.erasure import (
    count_due_clients,
    erase_due_clients,
    request_client_erasure,
    retention_deadline,
)
from v_web.main import create_app
from v_web.models import (
    AccountStatus,
    AuthSession,
    AuthToken,
    Client,
    CooperationStatus,
    CooperationTransition,
    ErasureRequest,
    Identity,
    IdentityRole,
    Order,
    OrderStatus,
)
from v_web.models.client import AccountTransition
from v_web.owner import create_owner
from v_web.passwords import hash_password
from v_web.sessions import Principal, login
from v_web.settings import Settings
from v_web.web.sessions import COOKIE_NAME

PASSWORD = "A sufficiently long test password"
NOW = datetime(2026, 12, 6, tzinfo=UTC)
ENDED_AT = datetime(2024, 12, 6, tzinfo=UTC)


@pytest.mark.parametrize(
    ("ended_at", "expected"),
    [
        (
            datetime(2024, 12, 6, 12, 30, tzinfo=UTC),
            datetime(2026, 12, 6, 12, 30, tzinfo=UTC),
        ),
        (
            datetime(2024, 2, 29, 8, 0, tzinfo=UTC),
            datetime(2026, 2, 28, 8, 0, tzinfo=UTC),
        ),
        (
            datetime(2024, 12, 6, 15, 30, tzinfo=timezone(timedelta(hours=3))),
            datetime(2026, 12, 6, 12, 30, tzinfo=UTC),
        ),
    ],
)
def test_retention_deadline_adds_calendar_months(ended_at, expected):
    assert retention_deadline(ended_at) == expected


def test_retention_deadline_rejects_naive_datetime():
    with pytest.raises(ValueError, match="timezone-aware"):
        retention_deadline(datetime(2024, 1, 1))


def test_erasure_request_requires_verified_owning_identity(session):
    with session.begin():
        client = Client(name="Client", email="unverified@example.com")
        session.add(client)
        session.flush()
        identity = Identity(
            role=IdentityRole.CLIENT,
            client_id=client.id,
            password_hash=hash_password(PASSWORD),
        )
        session.add(identity)
        session.flush()
        principal = Principal(
            identity_id=identity.id,
            role=IdentityRole.CLIENT,
            client_id=client.id,
        )
        client_id = client.id

    with session.begin(), pytest.raises(PermissionError):
        request_client_erasure(session, principal, client_id=client_id)


def test_due_cleanup_retries_when_session_fails_before_commit(session):
    with session.begin():
        client = Client(
            name="Retry",
            email="retry@example.com",
            cooperation_status=CooperationStatus.ENDED,
            cooperation_ended_at=ENDED_AT,
        )
        session.add(client)
        session.flush()
        client_id = client.id

    with pytest.raises(RuntimeError), session.begin():
        assert erase_due_clients(session, now=NOW) == 1
        raise RuntimeError("simulate interrupted cleanup")
    assert session.get(Client, client_id) is not None
    session.rollback()
    with session.begin():
        assert erase_due_clients(session, now=NOW) == 1
    assert session.get(Client, client_id) is None


def test_cleanup_cli_previews_and_requires_explicit_enablement(
    session, database_path, monkeypatch, capsys
):
    with session.begin():
        session.add(
            Client(
                name="Due",
                email="due-cli@example.com",
                cooperation_status=CooperationStatus.ENDED,
                cooperation_ended_at=ENDED_AT,
            )
        )
    monkeypatch.delenv("V_WEB_ERASURE_ENABLED", raising=False)
    assert main(["erase-due-clients"]) == 0
    assert "1 client record(s) are due" in capsys.readouterr().out
    assert main(["erase-due-clients", "--apply"]) == 1
    assert session.exec(
        select(Client).where(Client.email == "due-cli@example.com")
    ).one_or_none()
    session.rollback()

    monkeypatch.setenv("V_WEB_ERASURE_ENABLED", "1")
    assert main(["erase-due-clients", "--apply"]) == 0
    assert "Erased 1 of 1 due client record(s)" in capsys.readouterr().out
    assert session.exec(
        select(Client).where(Client.email == "due-cli@example.com")
    ).one_or_none() is None


def test_due_cleanup_removes_client_and_all_associated_records(session):
    create_owner(session, email="owner@example.com", password=PASSWORD)
    with session.begin():
        client = Client(
            name="Client",
            email="client@example.com",
            account_status=AccountStatus.ACTIVE,
            cooperation_status=CooperationStatus.ENDED,
            cooperation_ended_at=ENDED_AT,
        )
        session.add(client)
        session.flush()
        client_id = client.id
        client_identity = Identity(
            role=IdentityRole.CLIENT,
            client_id=client_id,
            email_verified_at=ENDED_AT,
            password_hash=hash_password(PASSWORD),
        )
        owner_identity = session.exec(
            select(Identity).where(Identity.role == IdentityRole.OWNER)
        ).one()
        session.add_all(
            [
                client_identity,
                Order(
                    client_id=client_id,
                    title="Old order",
                    description="Identifiable order details",
                    status=OrderStatus.COMPLETED,
                    closed_at=ENDED_AT,
                ),
                AccountTransition(
                    client_id=client_id,
                    actor_id=owner_identity.id,
                    previous_status=AccountStatus.PENDING_ACTIVATION,
                    new_status=AccountStatus.ACTIVE,
                    occurred_at=ENDED_AT,
                ),
                CooperationTransition(
                    client_id=client_id,
                    actor_id=owner_identity.id,
                    previous_status=CooperationStatus.ACTIVE,
                    new_status=CooperationStatus.ENDED,
                    occurred_at=ENDED_AT,
                ),
                ErasureRequest(client_id=client_id, requested_at=NOW),
            ]
        )

    with session.begin():
        assert count_due_clients(session, now=NOW) == 1
        assert erase_due_clients(session, now=NOW) == 1

    assert session.get(Client, client_id) is None
    assert session.exec(
        select(Identity).where(Identity.client_id == client_id)
    ).all() == []
    assert session.exec(select(Order).where(Order.client_id == client_id)).all() == []
    assert session.exec(
        select(AccountTransition).where(AccountTransition.client_id == client_id)
    ).all() == []
    assert session.exec(
        select(CooperationTransition).where(
            CooperationTransition.client_id == client_id
        )
    ).all() == []
    assert session.exec(
        select(ErasureRequest).where(ErasureRequest.client_id == client_id)
    ).all() == []


def test_due_cleanup_ignores_not_due_or_reactivated_clients(session):
    with session.begin():
        session.add_all(
            [
                Client(
                    name="Not due",
                    email="not-due@example.com",
                    cooperation_status=CooperationStatus.ENDED,
                    cooperation_ended_at=datetime(2025, 1, 1, tzinfo=UTC),
                ),
                Client(
                    name="Reactivated",
                    email="reactivated@example.com",
                    cooperation_status=CooperationStatus.ACTIVE,
                ),
                Client(
                    name="Unexpected open order",
                    email="open-order@example.com",
                    cooperation_status=CooperationStatus.ENDED,
                    cooperation_ended_at=ENDED_AT,
                ),
            ]
        )
        session.flush()
        open_client_id = session.exec(
            select(Client.id).where(Client.email == "open-order@example.com")
        ).one()
        session.add(
            Order(
                client_id=open_client_id,
                title="Unresolved",
                description="Must not be erased automatically",
            )
        )
    with session.begin():
        assert count_due_clients(session, now=NOW) == 1
        assert erase_due_clients(session, now=NOW) == 0
    assert len(session.exec(select(Client)).all()) == 3


@pytest.fixture
def erasure_fixture(session):
    create_owner(session, email="owner@example.com", password=PASSWORD)
    with session.begin():
        client = Client(
            name="Client",
            email="client@example.com",
            account_status=AccountStatus.ACTIVE,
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
        session.flush()
        client_id = client.id
        client_identity_id = identity.id
    return {
        "owner_token": login(session, "owner@example.com", PASSWORD, None),
        "client_token": login(session, "client@example.com", PASSWORD, None),
        "client_id": client_id,
        "client_identity_id": client_identity_id,
    }


def _configured_client(engine, email_sender):
    settings = Settings(
        base_url="http://localhost:8000",
        email_backend="file",
        allow_local_http_cookie=True,
        erasure_enabled=True,
    )
    return TestClient(
        create_app(settings=settings, email_sender=email_sender),
        follow_redirects=False,
    )


def test_verified_client_request_waits_for_owner_review_and_erasure(
    session, engine, email_sender, erasure_fixture
):
    with _configured_client(engine, email_sender) as browser:
        browser.cookies.set(COOKIE_NAME, erasure_fixture["client_token"])
        form = browser.get("/clients/me/erasure")
        assert form.status_code == 200
        token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', form.text)[1]
        requested = browser.post("/clients/me/erasure", data={"csrf_token": token})
        assert requested.status_code == 303
        assert session.exec(select(ErasureRequest)).one()
        assert session.get(Client, erasure_fixture["client_id"]) is not None
        session.rollback()
        duplicate = browser.post(
            "/clients/me/erasure", data={"csrf_token": token}
        )
        assert duplicate.status_code == 303
        session.rollback()

        browser.cookies.set(COOKIE_NAME, erasure_fixture["owner_token"])
        queue = browser.get("/owner/clients/erasure-requests")
        assert queue.status_code == 200, queue.text
        assert "client@example.com" in queue.text
        review = browser.get(
            f"/owner/clients/erasure-requests/{erasure_fixture['client_id']}"
        )
        assert review.status_code == 200
        token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', review.text)[1]
        approved = browser.post(
            f"/owner/clients/erasure-requests/{erasure_fixture['client_id']}/approve",
            data={"csrf_token": token},
        )
        assert approved.status_code == 303
        session.rollback()
        browser.cookies.set(COOKIE_NAME, erasure_fixture["client_token"])
        assert browser.get("/account").status_code == 401

    assert session.get(Client, erasure_fixture["client_id"]) is None
    assert session.exec(select(ErasureRequest)).all() == []
    assert session.exec(
        select(AuthSession).where(
            AuthSession.identity_id == erasure_fixture["client_identity_id"]
        )
    ).all() == []
    assert session.exec(
        select(AuthToken).where(
            AuthToken.identity_id == erasure_fixture["client_identity_id"]
        )
    ).all() == []


def test_erasure_execution_is_disabled_by_default(
    web_client, session, erasure_fixture
):
    with session.begin():
        session.add(ErasureRequest(client_id=erasure_fixture["client_id"]))
    web_client.cookies.set(COOKIE_NAME, erasure_fixture["owner_token"])
    path = f"/owner/clients/erasure-requests/{erasure_fixture['client_id']}/approve"
    page = web_client.get(
        f"/owner/clients/erasure-requests/{erasure_fixture['client_id']}"
    )
    assert page.status_code == 200
    token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', page.text)[1]
    response = web_client.post(path, data={"csrf_token": token})
    assert response.status_code == 503
    assert session.get(Client, erasure_fixture["client_id"]) is not None
