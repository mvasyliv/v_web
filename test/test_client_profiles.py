from datetime import UTC, datetime

import pytest

from v_web.models import (
    AccountStatus,
    Client,
    CooperationStatus,
    Identity,
    IdentityRole,
)
from v_web.owner import create_owner
from v_web.passwords import hash_password
from v_web.sessions import login
from v_web.web.sessions import COOKIE_NAME

PASSWORD = "A sufficiently long test password"
OWNER_EMAIL = "owner@example.com"
CLIENT_EMAILS = ("client1@example.com", "client2@example.com", "client3@example.com")
VERIFIED_AT = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def principals(session):
    create_owner(session, email=OWNER_EMAIL, password=PASSWORD)
    with session.begin():
        clients = [
            Client(
                name=f"Client {index}",
                email=email,
                account_status=AccountStatus.ACTIVE,
                cooperation_status=(
                    CooperationStatus.ENDED if index == 2 else CooperationStatus.ACTIVE
                ),
                cooperation_ended_at=VERIFIED_AT if index == 2 else None,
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
                    email_verified_at=VERIFIED_AT,
                    password_hash=hash_password(PASSWORD),
                )
            )
    return {
        "owner": login(session, OWNER_EMAIL, PASSWORD, None),
        "client1": login(session, CLIENT_EMAILS[0], PASSWORD, None),
        "client2": login(session, CLIENT_EMAILS[1], PASSWORD, None),
    }


def _request_with_token(web_client, path: str, token: str):
    return web_client.get(path, headers={"Cookie": f"{COOKIE_NAME}={token}"})


def test_owner_can_list_clients_with_pagination_and_cooperation_filter(
    web_client, principals
):
    response = _request_with_token(
        web_client, "/owner/clients?page=1&page_size=1", principals["owner"]
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["total"] == 3
    assert (data["page"], data["page_size"]) == (1, 1)
    first_client = data["items"][0]
    assert isinstance(first_client["created_at"], str)
    assert isinstance(first_client["updated_at"], str)
    assert {
        key: value
        for key, value in first_client.items()
        if key not in {"created_at", "updated_at"}
    } == {
        "id": 1,
        "name": "Client 1",
        "email": CLIENT_EMAILS[0],
        "phone": None,
        "company": None,
        "account_status": "active",
        "cooperation_status": "active",
        "cooperation_ended_at": None,
    }
    assert "password_hash" not in response.text

    ended = _request_with_token(
        web_client,
        "/owner/clients?cooperation_status=ended",
        principals["owner"],
    )
    assert ended.status_code == 200
    assert ended.json()["total"] == 1
    assert [item["email"] for item in ended.json()["items"]] == [CLIENT_EMAILS[1]]

    second_page = _request_with_token(
        web_client, "/owner/clients?page=2&page_size=2", principals["owner"]
    )
    assert [item["email"] for item in second_page.json()["items"]] == list(CLIENT_EMAILS[2:])

    beyond_end = _request_with_token(
        web_client, "/owner/clients?page=5&page_size=2", principals["owner"]
    )
    assert beyond_end.json()["items"] == []
    assert beyond_end.json()["total"] == 3


@pytest.mark.parametrize(
    ("query", "status"),
    [
        ("page=0", 422),
        ("page_size=0", 422),
        ("page_size=101", 422),
        ("cooperation_status=blocked", 422),
    ],
)
def test_owner_list_rejects_invalid_pagination_and_filter(
    web_client, principals, query, status
):
    response = _request_with_token(
        web_client, f"/owner/clients?{query}", principals["owner"]
    )
    assert response.status_code == status


def test_owner_can_read_client_details_but_other_roles_cannot(
    web_client, principals
):
    assert web_client.get("/owner/clients/1").status_code == 401
    assert _request_with_token(
        web_client, "/owner/clients/1", principals["client1"]
    ).status_code == 403

    response = _request_with_token(web_client, "/owner/clients/1", principals["owner"])
    assert response.status_code == 200
    assert response.json()["email"] == CLIENT_EMAILS[0]
    assert "password_hash" not in response.text
    assert _request_with_token(
        web_client, "/owner/clients/999", principals["owner"]
    ).status_code == 404


def test_client_can_read_only_own_profile(web_client, principals):
    response = _request_with_token(web_client, "/clients/me", principals["client1"])

    assert response.status_code == 200
    assert response.json()["email"] == CLIENT_EMAILS[0]
    assert response.json()["id"] == 1
    assert response.headers["cache-control"] == "no-store"
    assert "password_hash" not in response.text
    assert _request_with_token(
        web_client, "/clients/me", principals["client2"]
    ).json()["email"] == CLIENT_EMAILS[1]
    assert _request_with_token(web_client, "/clients/me", principals["owner"]).status_code == 403
