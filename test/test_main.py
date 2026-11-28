from fastapi.testclient import TestClient

from v_web.main import create_app


def test_root_returns_welcome_message() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"message": "Welcome to v_web!"}
