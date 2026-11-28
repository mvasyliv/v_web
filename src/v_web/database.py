import os
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from sqlite3 import Connection as SQLiteConnection
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import event
from sqlalchemy.engine import URL, Engine
from sqlalchemy.pool import ConnectionPoolEntry
from sqlmodel import Session, create_engine


def get_database_path() -> Path:
    value = os.environ.get("V_WEB_DATABASE_PATH", "data/v_web.sqlite3")
    if not value.strip():
        raise ValueError("V_WEB_DATABASE_PATH must not be empty.")
    return Path(value).expanduser().resolve()


def _enable_foreign_keys(
    connection: SQLiteConnection, _connection_record: ConnectionPoolEntry
) -> None:
    # SQLite ignores foreign_keys changes inside an active transaction.
    previous_autocommit = connection.autocommit
    connection.autocommit = True
    try:
        with closing(connection.cursor()) as cursor:
            cursor.execute("PRAGMA foreign_keys = ON")
            if cursor.execute("PRAGMA foreign_keys").fetchone() != (1,):
                raise RuntimeError("SQLite foreign-key enforcement could not be enabled.")
    finally:
        connection.autocommit = previous_autocommit


def create_database_engine(database_path: Path) -> Engine:
    database_path = database_path.expanduser().resolve()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        URL.create("sqlite+pysqlite", database=str(database_path)),
        connect_args={"check_same_thread": False, "autocommit": False},
        # Failed statements must not put password hashes or token digests in logs.
        hide_parameters=True,
    )
    event.listen(engine, "connect", _enable_foreign_keys)
    return engine


def get_session(request: Request) -> Iterator[Session]:
    engine = getattr(request.app.state, "database_engine", None)
    if engine is None:
        raise RuntimeError("The database engine has not been initialized.")
    with Session(engine) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]
