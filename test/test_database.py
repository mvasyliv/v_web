from pathlib import Path
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session

from v_web.database import SessionDep, create_database_engine, get_database_path
from v_web.main import create_app
from v_web.settings import Settings
import hmac


@pytest.fixture
def application() -> FastAPI:
    return create_app(
        settings=Settings(
            base_url="http://localhost:8000",
            email_backend="file",
            allow_local_http_cookie=True,
        )
    )


def test_default_database_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("V_WEB_DATABASE_PATH", raising=False)

    assert get_database_path() == tmp_path / "data" / "v_web.sqlite3"


@pytest.mark.parametrize("absolute", [False, True])
def test_configured_database_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, absolute: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    relative_path = Path("custom #?% directory") / "test.sqlite3"
    expected_path = tmp_path / relative_path
    value = expected_path if absolute else relative_path
    monkeypatch.setenv("V_WEB_DATABASE_PATH", str(value))

    assert get_database_path() == expected_path
    database_engine = create_database_engine(get_database_path())
    try:
        with database_engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1
        assert expected_path.is_file()
    finally:
        database_engine.dispose()


@pytest.mark.parametrize("value", ["", "   "])
def test_empty_database_path_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("V_WEB_DATABASE_PATH", value)

    with pytest.raises(ValueError, match="V_WEB_DATABASE_PATH must not be empty"):
        get_database_path()


def test_foreign_keys_are_enforced_on_every_connection(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql(
            "CREATE TABLE child (id INTEGER PRIMARY KEY, "
            "parent_id INTEGER NOT NULL REFERENCES parent(id))"
        )
        connection.exec_driver_sql("INSERT INTO parent (id) VALUES (1)")

    with engine.connect() as first, engine.connect() as second:
        assert first.connection.dbapi_connection is not second.connection.dbapi_connection
        for index, connection in enumerate((first, second), start=1):
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
                connection.exec_driver_sql(
                    "INSERT INTO child (id, parent_id) VALUES (?, ?)", (index, 999)
                )
            connection.rollback()
            connection.exec_driver_sql(
                "INSERT INTO child (id, parent_id) VALUES (?, ?)", (index, 1)
            )
            connection.commit()


def test_application_initializes_and_disposes_engine(
    application: FastAPI, database_path: Path
) -> None:
    disposed: list[Engine] = []
    with TestClient(application):
        database_engine = application.state.database_engine
        assert isinstance(database_engine, Engine)
        event.listen(database_engine, "engine_disposed", disposed.append)
        assert database_path.is_file()
        assert inspect(database_engine).get_table_names() == []

    assert disposed == [database_engine]
    assert application.state.database_engine is None


def test_session_is_reused_only_within_one_request(application: FastAPI) -> None:
    sessions: list[Session] = []

    def nested_session(session: SessionDep) -> Session:
        return session

    @application.get("/_test/session")
    def read_session(
        session: SessionDep,
        nested: Annotated[Session, Depends(nested_session)],
    ) -> dict[str, bool]:
        sessions.append(session)
        assert session.connection().exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        return {"same_session": session is nested}

    with TestClient(application) as client:
        for _ in range(2):
            response = client.get("/_test/session")
            assert response.status_code == 200
            assert response.json() == {"same_session": True}
            assert not sessions[-1].in_transaction()

    assert len(sessions) == 2
    assert sessions[0] is not sessions[1]


@pytest.mark.parametrize("outcome", ["commit", "uncommitted", "error"])
def test_session_transaction_cleanup(application: FastAPI, outcome: str) -> None:
    sessions: list[Session] = []

    @application.post("/_test/write")
    def write_record(session: SessionDep) -> dict[str, bool]:
        sessions.append(session)
        session.connection().exec_driver_sql("INSERT INTO probe (id) VALUES (1)")
        if outcome == "error":
            raise RuntimeError("Expected request failure")
        if outcome == "commit":
            session.commit()
        return {"handled": True}

    with TestClient(application) as client:
        database_engine = application.state.database_engine
        assert isinstance(database_engine, Engine)
        with database_engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        client.get("/login")
        seed = client.cookies["v_web_local_csrf"]
        csrf = hmac.digest(
            seed.encode("ascii"),
            b"csrf:v1:anonymous:POST:/_test/write",
            "sha256",
        ).hex()
        headers = {"X-CSRF-Token": csrf}

        if outcome == "error":
            with pytest.raises(RuntimeError, match="Expected request failure"):
                client.post("/_test/write", headers=headers)
        else:
            response = client.post("/_test/write", headers=headers)
            assert response.status_code == 200
            assert response.json() == {"handled": True}

        assert len(sessions) == 1
        assert not sessions[0].in_transaction()
        with database_engine.connect() as connection:
            count = connection.exec_driver_sql("SELECT count(*) FROM probe").scalar_one()
            assert count == (1 if outcome == "commit" else 0)


def test_session_requires_initialized_engine() -> None:
    application = FastAPI()

    @application.get("/_test/session")
    def read_session(session: SessionDep) -> dict[str, bool]:
        return {"in_transaction": session.in_transaction()}

    with TestClient(application) as client:
        with pytest.raises(RuntimeError, match="database engine has not been initialized"):
            client.get("/_test/session")


def test_invalid_database_target_fails_startup(
    application: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("V_WEB_DATABASE_PATH", str(tmp_path))

    with pytest.raises(OperationalError, match="unable to open database file"):
        with TestClient(application):
            pass

    assert application.state.database_engine is None
