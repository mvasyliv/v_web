from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.engine import Engine


def current_heads(engine: Engine) -> tuple[str, ...]:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_heads()


def test_migration_round_trip(engine: Engine, alembic_config: Config) -> None:
    heads = tuple(ScriptDirectory.from_config(alembic_config).get_heads())
    assert current_heads(engine) == heads
    assert inspect(engine).has_table("client")

    command.downgrade(alembic_config, "base")
    assert current_heads(engine) == ()
    assert inspect(engine).get_table_names() == ["alembic_version"]

    command.upgrade(alembic_config, "head")
    assert current_heads(engine) == heads
    assert inspect(engine).has_table("client")
    command.check(alembic_config)
