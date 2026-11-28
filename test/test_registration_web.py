import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI, Form
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from v_web.main import create_app
from v_web.models import (
    AccountStatus,
    AuthToken,
    Client,
    Identity,
    IdentityRole,
)
from v_web.owner import create_owner
from v_web.settings import Settings

if TYPE_CHECKING:
    from .conftest import RecordingEmailSender

PASSWORD = "a long enough password"
FORM = {
    "name": "Alice",
    "email": "Alice@Example.com",
    "phone": "",
    "company": "",
    "password": PASSWORD,
}


def _count(engine: Engine, model: type) -> int:
    with Session(engine) as session:
        return len(session.exec(select(model)).all())


def _client(engine: Engine) -> Client:
    with Session(engine) as session:
        return session.exec(select(Client)).one()


def _assert_private(headers: Mapping[str, str]) -> None:
    assert headers["cache-control"] == "no-store"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in headers["content-security-policy"]


def test_registration_form_is_private_and_has_no_script(web_client: TestClient) -> None:
    response = web_client.get("/register")

    assert response.status_code == 200
    assert 'name="password"' in response.text
    assert 'type="password"' in response.text
    assert "<script" not in response.text
    _assert_private(response.headers)


def test_registration_creates_a_pending_client_and_sends_one_email(
    web_client: TestClient, engine: Engine, email_sender: "RecordingEmailSender"
) -> None:
    response = web_client.post("/register", data=FORM)

    assert response.status_code == 303
    assert response.headers["location"] == "/register/check-email"
    _assert_private(response.headers)
    client = _client(engine)
    assert client.email == "alice@example.com"
    assert client.account_status is AccountStatus.PENDING_ACTIVATION
    [message] = email_sender.messages
    assert message["To"] == "alice@example.com"
    assert email_sender.link().startswith("http://localhost:8000/register/verify?token=")
    assert PASSWORD not in message.get_content()


def test_acknowledgment_page_makes_no_claims_about_the_account(web_client: TestClient) -> None:
    response = web_client.get("/register/check-email")

    assert response.status_code == 200
    assert "If the address can be used" in response.text
    assert "account has been created" not in response.text.lower()
    assert "has been sent" not in response.text
    _assert_private(response.headers)


def test_new_known_and_owner_addresses_get_identical_responses(
    web_client: TestClient, engine: Engine, email_sender: "RecordingEmailSender"
) -> None:
    with Session(engine) as session:
        create_owner(session, email="owner@example.com", password=PASSWORD)
        session.add(Client(name="Owner Made", email="made@example.com"))
        session.commit()

    responses = [
        web_client.post("/register", data=FORM),
        web_client.post("/register", data=FORM),
        web_client.post("/register", data=FORM | {"email": "Owner@Example.com"}),
        web_client.post("/register", data=FORM | {"email": "made@example.com"}),
    ]

    assert {(r.status_code, r.headers["location"], r.content) for r in responses} == {
        (303, "/register/check-email", b"")
    }
    assert len(email_sender.messages) == 2
    assert [message["To"] for message in email_sender.messages] == ["alice@example.com"] * 2
    assert _count(engine, Client) == 2
    with Session(engine) as session:
        assert session.exec(
            select(Client.name).where(Client.email == "made@example.com")
        ).one() == ("Owner Made")


def test_repeated_registration_replaces_the_link_but_not_the_password(
    web_client: TestClient, engine: Engine, email_sender: "RecordingEmailSender"
) -> None:
    web_client.post("/register", data=FORM)
    web_client.post("/register", data=FORM | {"password": "an attacker chosen secret"})

    old_token, new_token = email_sender.token(0), email_sender.token(1)
    assert old_token != new_token
    assert (
        web_client.post(
            "/register/verify", data={"token": old_token, "password": PASSWORD}
        ).status_code
        == 400
    )
    assert (
        web_client.post(
            "/register/verify", data={"token": new_token, "password": "an attacker chosen secret"}
        ).status_code
        == 400
    )
    assert (
        web_client.post(
            "/register/verify", data={"token": new_token, "password": PASSWORD}
        ).status_code
        == 303
    )


@pytest.mark.parametrize(
    ("overrides", "expected_text"),
    [
        ({"email": "not an address"}, "Enter a valid email address."),
        ({"email": ""}, "Enter a valid email address."),
        ({"name": "   "}, "Enter your name"),
        ({"name": "x" * 101}, "Enter your name"),
        ({"phone": "call me maybe"}, "Enter a valid phone number"),
        ({"company": "c" * 201}, "company name of at most"),
        ({"password": "too short"}, "Choose a password of 15 to 128 characters."),
        ({"password": "p" * 129}, "Choose a password of 15 to 128 characters."),
    ],
)
def test_invalid_input_is_rejected_without_echoing_values(
    web_client: TestClient,
    engine: Engine,
    email_sender: "RecordingEmailSender",
    overrides: dict[str, str],
    expected_text: str,
) -> None:
    submitted = FORM | overrides

    response = web_client.post("/register", data=submitted)

    assert response.status_code == 422
    assert expected_text in response.text
    for value in submitted.values():
        if len(value.strip()) > 3:
            assert value not in response.text
    assert PASSWORD not in response.text
    assert _count(engine, Client) == 0
    assert _count(engine, Identity) == 0
    assert email_sender.messages == []
    _assert_private(response.headers)


def test_missing_fields_are_rejected(web_client: TestClient, engine: Engine) -> None:
    response = web_client.post("/register", data={"name": "Alice"})

    assert response.status_code == 422
    assert "Enter a valid email address." in response.text
    assert "Choose a password" in response.text
    assert _count(engine, Client) == 0


@pytest.mark.parametrize(
    "extra",
    [
        {"role": "owner"},
        {"account_status": "active"},
        {"cooperation_status": "ended"},
        {"id": "1"},
        {"email_verified": "true"},
        {"email_verified_at": "2026-01-01T00:00:00Z"},
    ],
)
def test_server_managed_fields_are_rejected(
    web_client: TestClient, engine: Engine, extra: dict[str, str]
) -> None:
    response = web_client.post("/register", data=FORM | extra)

    assert response.status_code == 422
    assert "The form could not be processed" in response.text
    for value in extra.values():
        assert f">{value}<" not in response.text
    assert _count(engine, Client) == 0
    assert _count(engine, Identity) == 0


def test_repeated_form_fields_are_rejected(web_client: TestClient, engine: Engine) -> None:
    response = web_client.post(
        "/register",
        content=(
            "name=Alice&email=a@example.com&email=b@example.com&password=" + PASSWORD
        ).encode(),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )

    assert response.status_code == 422
    assert _count(engine, Client) == 0


def test_file_uploads_are_rejected_as_values(web_client: TestClient, engine: Engine) -> None:
    response = web_client.post(
        "/register",
        data={"name": "Alice", "password": PASSWORD},
        files={"email": ("email.txt", b"alice@example.com")},
    )

    assert response.status_code == 422
    assert "alice@example.com" not in response.text
    assert _count(engine, Client) == 0


def test_public_registration_cannot_create_an_owner(web_client: TestClient, engine: Engine) -> None:
    web_client.post("/register", data=FORM | {"role": "owner"})
    web_client.post("/register", data=FORM)

    with Session(engine) as session:
        assert session.exec(select(Identity.role)).all() == [IdentityRole.CLIENT]


def test_opening_the_link_does_not_consume_the_token(
    web_client: TestClient, engine: Engine, email_sender: "RecordingEmailSender"
) -> None:
    web_client.post("/register", data=FORM)
    token = email_sender.token()

    for _ in range(2):
        response = web_client.get("/register/verify", params={"token": token})
        assert response.status_code == 200
        assert f'value="{token}"' in response.text
        assert 'type="password"' in response.text
        _assert_private(response.headers)

    with Session(engine) as session:
        assert session.exec(select(AuthToken.consumed_at)).one() is None
    assert _client(engine).account_status is AccountStatus.PENDING_ACTIVATION


@pytest.mark.parametrize("token", [None, "", "short", "<script>alert(1)</script>" + "a" * 20])
def test_opening_a_malformed_link_shows_an_invalid_page(
    web_client: TestClient, token: str | None
) -> None:
    params = {} if token is None else {"token": token}

    response = web_client.get("/register/verify", params=params)

    assert response.status_code == 400
    assert "not valid" in response.text
    assert "<script>alert" not in response.text
    _assert_private(response.headers)


def test_verification_with_the_registration_password_activates_the_account(
    web_client: TestClient, engine: Engine, email_sender: "RecordingEmailSender"
) -> None:
    web_client.post("/register", data=FORM)
    token = email_sender.token()

    response = web_client.post("/register/verify", data={"token": token, "password": PASSWORD})

    assert response.status_code == 303
    assert response.headers["location"] == "/register/verified"
    _assert_private(response.headers)
    assert _client(engine).account_status is AccountStatus.ACTIVE
    page = web_client.get("/register/verified")
    assert page.status_code == 200
    assert "confirmed" in page.text
    _assert_private(page.headers)


def test_wrong_password_keeps_the_token_usable_and_is_not_echoed(
    web_client: TestClient, engine: Engine, email_sender: "RecordingEmailSender"
) -> None:
    web_client.post("/register", data=FORM)
    token = email_sender.token()
    wrong = "definitely not the password"

    response = web_client.post("/register/verify", data={"token": token, "password": wrong})

    assert response.status_code == 400
    assert wrong not in response.text
    assert PASSWORD not in response.text
    assert "invalid or has expired, or the password is incorrect" in response.text
    assert f'value="{token}"' in response.text
    _assert_private(response.headers)
    assert _client(engine).account_status is AccountStatus.PENDING_ACTIVATION
    retry = web_client.post("/register/verify", data={"token": token, "password": PASSWORD})
    assert retry.status_code == 303


def test_unknown_missing_and_reused_tokens_are_rejected(
    web_client: TestClient, email_sender: "RecordingEmailSender"
) -> None:
    web_client.post("/register", data=FORM)
    token = email_sender.token()
    assert (
        web_client.post("/register/verify", data={"token": token, "password": PASSWORD}).status_code
        == 303
    )

    reused = web_client.post("/register/verify", data={"token": token, "password": PASSWORD})
    unknown = web_client.post("/register/verify", data={"token": "A" * 43, "password": PASSWORD})
    no_token = web_client.post("/register/verify", data={"password": PASSWORD})
    no_password = web_client.post("/register/verify", data={"token": token})

    assert [reused.status_code, unknown.status_code] == [400, 400]
    assert no_token.status_code == 400
    assert no_password.status_code == 400
    assert reused.text.replace(token, "TOKEN") == unknown.text.replace("A" * 43, "TOKEN")


def test_email_failure_does_not_change_the_response_or_log_secrets(
    engine: Engine, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    class FailingSender:
        def send(self, message: object) -> None:
            raise OSError("connection to alice@example.com refused")

    with TestClient(
        create_app(settings=settings, email_sender=FailingSender()), follow_redirects=False
    ) as client:
        with caplog.at_level(logging.INFO):
            response = client.post("/register", data=FORM)

    assert response.status_code == 303
    assert response.headers["location"] == "/register/check-email"
    assert _count(engine, Client) == 1
    assert "Verification email could not be sent (OSError)" in caplog.text
    assert "alice@example.com" not in caplog.text
    assert PASSWORD not in caplog.text
    assert "token=" not in caplog.text


def test_registration_does_not_log_secrets(
    web_client: TestClient, email_sender: "RecordingEmailSender", caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        web_client.post("/register", data=FORM)
        web_client.post("/register/verify", data={"token": email_sender.token(), "password": "x"})

    assert PASSWORD not in caplog.text
    assert email_sender.token() not in caplog.text


def test_framework_validation_errors_do_not_echo_input(
    engine: Engine, settings: Settings, email_sender: "RecordingEmailSender"
) -> None:
    application: FastAPI = create_app(settings=settings, email_sender=email_sender)

    def typed_form(secret_number: int = Form(), password: str = Form()) -> dict[str, str]:
        return {}

    application.add_api_route("/typed", typed_form, methods=["POST"])
    with TestClient(application) as client:
        response = client.post(
            "/typed", data={"secret_number": "not-a-number-secret", "password": PASSWORD}
        )
        missing = client.post("/typed", data={"password": PASSWORD})

    assert response.status_code == 422
    assert "not-a-number-secret" not in response.text
    assert PASSWORD not in response.text
    assert response.json() == {
        "detail": [{"loc": ["body", "secret_number"], "type": "int_parsing"}]
    }
    assert missing.json() == {"detail": [{"loc": ["body", "secret_number"], "type": "missing"}]}


def test_startup_fails_for_unsafe_settings(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("V_WEB_BASE_URL", "http://example.com")

    with pytest.raises(ValueError, match="https"), TestClient(create_app()):
        pass
