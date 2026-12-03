from collections.abc import Iterator
from email.message import EmailMessage
from pathlib import Path
import re

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlmodel import Session

from v_web.database import create_database_engine
from v_web.main import create_app
from v_web.settings import Settings

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture(autouse=True)
def database_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Keep even the relative default inside tmp_path if a test unsets the override.
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "test.sqlite3"
    monkeypatch.setenv("V_WEB_DATABASE_PATH", str(path))
    return path


@pytest.fixture
def alembic_config(database_path: Path) -> Config:
    return Config(ALEMBIC_INI, attributes={"configure_logger": False})


@pytest.fixture
def engine(database_path: Path, alembic_config: Config) -> Iterator[Engine]:
    command.upgrade(alembic_config, "head")
    database_engine = create_database_engine(database_path)
    try:
        yield database_engine
    finally:
        database_engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as database_session:
        yield database_session


class RecordingEmailSender:
    """In-memory sender that keeps messages so tests can read verification links."""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []

    def send(self, message: EmailMessage) -> None:
        self.messages.append(message)

    def link(self, index: int = -1) -> str:
        body = self.messages[index].get_content()
        return next(line for line in body.splitlines() if "?token=" in line)

    def token(self, index: int = -1) -> str:
        return self.link(index).split("token=", 1)[1]


@pytest.fixture
def email_sender() -> RecordingEmailSender:
    return RecordingEmailSender()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        base_url="http://localhost:8000",
        email_backend="file",
        allow_local_http_cookie=True,
    )


@pytest.fixture
def web_client(
    engine: Engine, settings: Settings, email_sender: RecordingEmailSender
) -> Iterator[TestClient]:
    application = create_app(settings=settings, email_sender=email_sender)
    with TestClient(application, follow_redirects=False) as client:
        yield client


def csrf_token(web_client: TestClient, path: str) -> str:
    response = web_client.get(path)
    assert response.status_code == 200
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', response.text)
    assert match is not None
    return match.group(1)
