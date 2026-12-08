from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.engine import Engine


def current_heads(engine: Engine) -> tuple[str, ...]:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_heads()


APPLICATION_TABLES = {
    "client",
    "identity",
    "auth_session",
    "auth_token",
    "account_transition",
    "project",
    "order",
    "order_transition",
    "cooperation_transition",
    "erasure_request",
}


def application_tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) - {"alembic_version"}


def test_migration_round_trip(engine: Engine, alembic_config: Config) -> None:
    heads = tuple(ScriptDirectory.from_config(alembic_config).get_heads())
    assert current_heads(engine) == heads
    assert application_tables(engine) == APPLICATION_TABLES

    command.downgrade(alembic_config, "base")
    assert current_heads(engine) == ()
    assert inspect(engine).get_table_names() == ["alembic_version"]

    command.upgrade(alembic_config, "head")
    assert current_heads(engine) == heads
    assert application_tables(engine) == APPLICATION_TABLES
    command.check(alembic_config)


def test_authentication_downgrade_preserves_clients(
    engine: Engine, alembic_config: Config
) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO client (name, email, created_at, updated_at)"
            " VALUES ('Alice', 'alice@example.com',"
            " '2026-11-28 12:00:00.000000', '2026-11-28 12:00:00.000000')"
        )
        connection.exec_driver_sql(
            "INSERT INTO identity (role, client_id, created_at, updated_at)"
            " VALUES ('client', 1, '2026-11-28 12:00:00.000000',"
            " '2026-11-28 12:00:00.000000')"
        )

    command.downgrade(alembic_config, "0001_client")
    assert current_heads(engine) == ("0001_client",)
    assert application_tables(engine) == {"client"}
    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql("SELECT count(*) FROM client").scalar_one() == 1
        )
