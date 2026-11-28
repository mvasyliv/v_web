from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Engine
from sqlmodel import Session

from v_web.database import create_database_engine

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
