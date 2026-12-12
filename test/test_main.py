import hmac
import re

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from v_web.main import create_app
from v_web.settings import Settings


def test_root_returns_welcome_message() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"message": "Welcome to v_web!"}


def test_static_stylesheet_is_served_from_the_application_package() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/static/site.css")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")
    assert ":root" in response.text


def test_csrf_rejects_missing_wrong_and_cross_path_tokens() -> None:
    application = create_app(
        settings=Settings(
            base_url="http://localhost:8000",
            email_backend="file",
            allow_local_http_cookie=True,
        )
    )

    @application.post("/_test/csrf")
    async def csrf_echo(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True})

    with TestClient(application) as client:
        page = client.get("/register")
        register_token = re.search(
            r'name="csrf_token" value="([0-9a-f]+)"', page.text
        ).group(1)

        assert client.post("/_test/csrf", json={"value": 1}).status_code == 403
        assert client.post(
            "/_test/csrf",
            json={"value": 1},
            headers={"X-CSRF-Token": "0" * 64},
        ).status_code == 403
        assert client.post(
            "/_test/csrf",
            json={"value": 1},
            headers={"X-CSRF-Token": register_token},
        ).status_code == 403

        seed = client.cookies["v_web_local_csrf"]
        valid = hmac.digest(
            seed.encode("ascii"),
            b"csrf:v1:anonymous:POST:/_test/csrf",
            "sha256",
        ).hex()
        assert client.post(
            "/_test/csrf",
            json={"value": 1},
            headers={"X-CSRF-Token": valid},
        ).status_code == 200
