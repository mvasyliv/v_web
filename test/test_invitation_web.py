import hmac
from collections.abc import Mapping
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from v_web.invitation import create_client_by_owner
from v_web.models import AccountStatus, AuthToken, Client, Identity
from v_web.passwords import verify_password
from v_web.schemas import ClientCreate

from .conftest import csrf_token

if TYPE_CHECKING:
    from .conftest import RecordingEmailSender

PASSWORD = "a long enough password"


def _invite(engine: Engine) -> str:
    with Session(engine) as session:
        data = ClientCreate.model_validate({"name": "Alice", "email": "alice@example.com"})
        return create_client_by_owner(session, data).token


def _identity(engine: Engine) -> Identity:
    with Session(engine) as session:
        return session.exec(select(Identity)).one()


def _form(web_client: TestClient, token: str, **overrides: str) -> dict[str, str]:
    csrf = csrf_token(web_client, f"/invitation/accept?token={token}")
    return {
        "token": token,
        "password": PASSWORD,
        "password_confirmation": PASSWORD,
        "csrf_token": csrf,
    } | overrides


def _assert_private(headers: Mapping[str, str]) -> None:
    assert headers["cache-control"] == "no-store"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in headers["content-security-policy"]


def test_opening_the_link_shows_the_form_without_consuming_the_token(
    web_client: TestClient, engine: Engine
) -> None:
    token = _invite(engine)

    for _ in range(2):
        response = web_client.get("/invitation/accept", params={"token": token})
        assert response.status_code == 200
        assert 'type="password"' in response.text
        assert 'name="password_confirmation"' in response.text
        assert "<script" not in response.text
        _assert_private(response.headers)

    assert _identity(engine).password_hash is None
    with Session(engine) as session:
        assert session.exec(select(AuthToken)).one().consumed_at is None


@pytest.mark.parametrize("token", [None, "", "short", "!" * 43, "A" * 500])
def test_a_missing_or_malformed_link_is_reported_without_a_form(
    web_client: TestClient, token: str | None
) -> None:
    params = {} if token is None else {"token": token}

    response = web_client.get("/invitation/accept", params=params)

    assert response.status_code == 400
    assert "<form" not in response.text
    _assert_private(response.headers)


def test_submitting_a_password_claims_the_account(web_client: TestClient, engine: Engine) -> None:
    token = _invite(engine)

    response = web_client.post("/invitation/accept", data=_form(web_client, token))

    assert response.status_code == 303
    assert response.headers["location"] == "/invitation/complete"
    _assert_private(response.headers)
    identity = _identity(engine)
    assert verify_password(PASSWORD, identity.password_hash)
    assert identity.email_verified_at is not None
    with Session(engine) as session:
        assert session.exec(select(Client)).one().account_status is AccountStatus.ACTIVE


def test_the_completion_page_is_private(web_client: TestClient) -> None:
    response = web_client.get("/invitation/complete")

    assert response.status_code == 200
    assert "<script" not in response.text
    _assert_private(response.headers)


def test_the_link_cannot_be_used_twice(web_client: TestClient, engine: Engine) -> None:
    token = _invite(engine)
    web_client.post("/invitation/accept", data=_form(web_client, token))

    response = web_client.post(
        "/invitation/accept",
        data=_form(
            web_client,
            token,
            password="an attacker chosen secret",
            password_confirmation="an attacker chosen secret",
        ),
    )
    assert response.status_code == 400
    assert verify_password(PASSWORD, _identity(engine).password_hash)
    assert not verify_password("an attacker chosen secret", _identity(engine).password_hash)


def test_a_wrong_but_well_formed_token_gets_the_generic_page(
    web_client: TestClient, engine: Engine
) -> None:
    _invite(engine)

    response = web_client.post("/invitation/accept", data=_form(web_client, "A" * 43))

    assert response.status_code == 400
    assert "has expired" in response.text
    _assert_private(response.headers)
    assert _identity(engine).password_hash is None


@pytest.mark.parametrize(
    ("overrides", "expected_text"),
    [
        ({"password_confirmation": PASSWORD + "!"}, "do not match"),
        ({"password": "too short", "password_confirmation": "too short"}, "15 to 128 characters"),
        ({"password": "p" * 129, "password_confirmation": "p" * 129}, "15 to 128 characters"),
    ],
)
def test_a_bad_password_keeps_the_token_and_never_echoes_input(
    web_client: TestClient, engine: Engine, overrides: dict[str, str], expected_text: str
) -> None:
    token = _invite(engine)
    submitted = _form(web_client, token, **overrides)

    submitted["csrf_token"] = csrf_token(
        web_client, f"/invitation/accept?token={token}"
    )
    response = web_client.post("/invitation/accept", data=submitted)

    assert response.status_code == 422
    assert expected_text in response.text
    assert submitted["password"] not in response.text
    assert PASSWORD not in response.text
    _assert_private(response.headers)
    assert _identity(engine).password_hash is None
    retry = web_client.post("/invitation/accept", data=_form(web_client, token))
    assert retry.status_code == 303


def test_missing_fields_do_not_consume_the_token(web_client: TestClient, engine: Engine) -> None:
    token = _invite(engine)

    response = web_client.post(
        "/invitation/accept",
        data={
            "token": token,
            "csrf_token": csrf_token(
                web_client, f"/invitation/accept?token={token}"
            ),
        },
    )

    assert response.status_code == 422
    assert _identity(engine).password_hash is None
    assert web_client.post(
        "/invitation/accept", data=_form(web_client, token)
    ).status_code == 303


def test_a_missing_token_field_is_reported_as_invalid(
    web_client: TestClient, engine: Engine
) -> None:
    token = _invite(engine)
    assert web_client.get(
        "/invitation/accept", params={"token": token}
    ).status_code == 200

    seed = web_client.cookies["v_web_local_csrf"]
    csrf = hmac.digest(
        seed.encode("ascii"),
        b"csrf:v1:anonymous:POST:/invitation/accept",
        "sha256",
    ).hex()
    response = web_client.post(
        "/invitation/accept",
        data={
            "password": PASSWORD,
            "password_confirmation": PASSWORD,
            "csrf_token": csrf,
        },
    )

    assert response.status_code == 400
    assert _identity(engine).password_hash is None


def test_registering_with_an_unclaimed_address_sends_an_invitation_only(
    web_client: TestClient, engine: Engine, email_sender: "RecordingEmailSender"
) -> None:
    first = _invite(engine)

    response = web_client.post(
        "/register",
        data={
            "name": "Attacker",
            "email": "Alice@Example.com",
            "phone": "",
            "company": "",
            "password": "an attacker chosen secret",
            "csrf_token": csrf_token(web_client, "/register"),
        },
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/register/check-email"
    [message] = email_sender.messages
    assert message["To"] == "alice@example.com"
    assert "/invitation/accept?token=" in email_sender.link()
    with Session(engine) as session:
        assert session.exec(select(Client)).one().name == "Alice"
    assert _identity(engine).password_hash is None
    assert (
        web_client.post(
            "/invitation/accept", data=_form(web_client, first)
        ).status_code == 400
    ), "the earlier invitation must be superseded"
    claimed = web_client.post(
        "/invitation/accept",
        data=_form(web_client, email_sender.token()),
    )
    assert claimed.status_code == 303
    assert verify_password(PASSWORD, _identity(engine).password_hash)
