from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import inspect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, StatementError
from sqlmodel import Session, select

from v_web.models import AccountStatus, Client, CooperationStatus

ENDED_AT = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def insert_raw(engine: Engine, **overrides: Any) -> None:
    values: dict[str, Any] = {
        "name": "Alice",
        "email": "alice@example.com",
        "created_at": "2026-11-27 12:00:00.000000",
        "updated_at": "2026-11-27 12:00:00.000000",
    } | overrides
    columns = ", ".join(values)
    placeholders = ", ".join(f":{column}" for column in values)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            f"INSERT INTO client ({columns}) VALUES ({placeholders})", values
        )


def raw_row(engine: Engine, client_id: int) -> dict[str, Any]:
    with engine.connect() as connection:
        row = connection.exec_driver_sql(
            "SELECT * FROM client WHERE id = ?", (client_id,)
        ).mappings().one()
    return dict(row)


def test_table_structure(engine: Engine) -> None:
    inspector = inspect(engine)
    columns = {column["name"]: column for column in inspector.get_columns("client")}

    assert list(columns) == [
        "id",
        "name",
        "email",
        "phone",
        "company",
        "account_status",
        "cooperation_status",
        "created_at",
        "updated_at",
        "cooperation_ended_at",
    ]
    nullable = {name for name, column in columns.items() if column["nullable"]}
    assert nullable == {"phone", "company", "cooperation_ended_at"}
    assert inspector.get_pk_constraint("client")["constrained_columns"] == ["id"]
    assert inspector.get_unique_constraints("client") == [
        {"name": "uq_client_email", "column_names": ["email"]}
    ]
    checks = {
        check["name"]: " ".join(check["sqltext"].split())
        for check in inspector.get_check_constraints("client")
    }
    assert set(checks) == {
        "ck_client_name_not_blank",
        "ck_client_email_canonical",
        "ck_client_phone_not_blank",
        "ck_client_company_not_blank",
        "ck_client_cooperation_ended_at_matches_status",
        "ck_client_account_status",
        "ck_client_cooperation_status",
    }
    assert checks["ck_client_account_status"] == (
        "account_status IN ('pending_activation', 'active', 'blocked')"
    )
    assert checks["ck_client_cooperation_status"] == (
        "cooperation_status IN ('active', 'ended')"
    )
    with engine.connect() as connection:
        table_sql = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'client'"
        ).scalar_one()
    assert "PRIMARY KEY AUTOINCREMENT" in table_sql


def test_status_enum_values() -> None:
    assert [status.value for status in AccountStatus] == [
        "pending_activation",
        "active",
        "blocked",
    ]
    assert [status.value for status in CooperationStatus] == ["active", "ended"]


def test_model_defaults(session: Session, engine: Engine) -> None:
    before = datetime.now(UTC)
    client = Client(name="Alice", email="alice@example.com")
    session.add(client)
    session.commit()
    session.refresh(client)
    after = datetime.now(UTC)

    assert isinstance(client.id, int)
    assert client.phone is None
    assert client.company is None
    assert client.account_status is AccountStatus.PENDING_ACTIVATION
    assert client.cooperation_status is CooperationStatus.ACTIVE
    assert client.cooperation_ended_at is None
    for timestamp in (client.created_at, client.updated_at):
        assert timestamp.tzinfo is UTC
        assert before <= timestamp <= after
    assert client.created_at <= client.updated_at

    row = raw_row(engine, client.id)
    assert row["account_status"] == "pending_activation"
    assert row["cooperation_status"] == "active"


def test_database_status_defaults(engine: Engine, session: Session) -> None:
    insert_raw(engine)

    client = session.exec(select(Client)).one()
    assert client.account_status is AccountStatus.PENDING_ACTIVATION
    assert client.cooperation_status is CooperationStatus.ACTIVE
    assert client.cooperation_ended_at is None


@pytest.mark.parametrize("account_status", list(AccountStatus))
@pytest.mark.parametrize("cooperation_status", list(CooperationStatus))
def test_all_status_combinations_are_valid(
    session: Session,
    account_status: AccountStatus,
    cooperation_status: CooperationStatus,
) -> None:
    ended_at = ENDED_AT if cooperation_status is CooperationStatus.ENDED else None
    client = Client(
        name="Alice",
        email="alice@example.com",
        account_status=account_status,
        cooperation_status=cooperation_status,
        cooperation_ended_at=ended_at,
    )
    session.add(client)
    session.commit()
    session.refresh(client)

    assert client.account_status is account_status
    assert client.cooperation_status is cooperation_status
    assert client.cooperation_ended_at == ended_at


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("account_status", "ended"),
        ("account_status", "ACTIVE"),
        ("account_status", "invited"),
        ("account_status", "deleted"),
        ("account_status", ""),
        ("cooperation_status", "blocked"),
        ("cooperation_status", "pending_approval"),
        ("cooperation_status", "ENDED"),
    ],
)
def test_database_rejects_invalid_status_values(
    engine: Engine, column: str, value: str
) -> None:
    # SQLite reports the first failing CHECK; the end-time rule also lists valid cooperation values.
    expected = f"ck_client_{column}|ck_client_cooperation_ended_at_matches_status"
    with pytest.raises(IntegrityError, match=f"CHECK constraint failed: ({expected})"):
        insert_raw(engine, **{column: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [("account_status", "ended"), ("cooperation_status", "blocked")],
)
def test_model_rejects_invalid_status_values(
    session: Session, field: str, value: str
) -> None:
    client = Client(name="Alice", email="alice@example.com")
    setattr(client, field, value)
    session.add(client)

    with pytest.raises(StatementError, match="is not among the defined enum values"):
        session.commit()


@pytest.mark.parametrize(
    "column",
    ["name", "email", "account_status", "cooperation_status", "created_at", "updated_at"],
)
def test_required_columns_reject_null(engine: Engine, column: str) -> None:
    with pytest.raises(IntegrityError, match=f"NOT NULL constraint failed: client.{column}"):
        insert_raw(engine, **{column: None})


@pytest.mark.parametrize("name", ["", "   "])
def test_blank_name_is_rejected(engine: Engine, name: str) -> None:
    with pytest.raises(IntegrityError, match="ck_client_name_not_blank"):
        insert_raw(engine, name=name)


@pytest.mark.parametrize(
    "email",
    ["", "Alice@example.com", "alice@EXAMPLE.COM", " alice@example.com", "alice@example.com "],
)
def test_non_canonical_email_is_rejected(engine: Engine, email: str) -> None:
    with pytest.raises(IntegrityError, match="ck_client_email_canonical"):
        insert_raw(engine, email=email)


def test_email_is_unique_across_statuses(engine: Engine) -> None:
    insert_raw(
        engine,
        account_status="blocked",
        cooperation_status="ended",
        cooperation_ended_at="2026-11-27 12:00:00.000000",
    )

    with pytest.raises(IntegrityError, match="UNIQUE constraint failed: client.email"):
        insert_raw(engine, name="Another Alice")


def test_email_dots_and_tags_remain_distinct(session: Session) -> None:
    session.add_all(
        [
            Client(name="A", email="first.last@example.com"),
            Client(name="B", email="firstlast@example.com"),
            Client(name="C", email="firstlast+work@example.com"),
        ]
    )
    session.commit()

    assert len(session.exec(select(Client)).all()) == 3


@pytest.mark.parametrize("column", ["phone", "company"])
@pytest.mark.parametrize("value", ["", "   "])
def test_blank_optional_text_is_rejected(engine: Engine, column: str, value: str) -> None:
    with pytest.raises(IntegrityError, match=f"ck_client_{column}_not_blank"):
        insert_raw(engine, **{column: value})


def test_optional_text_is_preserved(session: Session) -> None:
    client = Client(
        name="Alice",
        email="alice@example.com",
        phone="+380 044 000 0001",
        company="0042 Studio",
    )
    session.add(client)
    session.commit()
    session.refresh(client)

    assert client.phone == "+380 044 000 0001"
    assert client.company == "0042 Studio"


@pytest.mark.parametrize(
    ("cooperation_status", "cooperation_ended_at"),
    [("active", "2026-11-27 12:00:00.000000"), ("ended", None)],
)
def test_cooperation_end_must_match_status(
    engine: Engine, cooperation_status: str, cooperation_ended_at: str | None
) -> None:
    with pytest.raises(IntegrityError, match="ck_client_cooperation_ended_at_matches_status"):
        insert_raw(
            engine,
            cooperation_status=cooperation_status,
            cooperation_ended_at=cooperation_ended_at,
        )


def test_end_and_restore_cooperation(session: Session) -> None:
    client = Client(name="Alice", email="alice@example.com")
    session.add(client)
    session.commit()

    client.cooperation_status = CooperationStatus.ENDED
    client.cooperation_ended_at = ENDED_AT
    session.commit()
    session.refresh(client)
    assert client.cooperation_ended_at == ENDED_AT

    client.cooperation_status = CooperationStatus.ACTIVE
    client.cooperation_ended_at = None
    session.commit()
    session.refresh(client)
    assert client.cooperation_status is CooperationStatus.ACTIVE
    assert client.cooperation_ended_at is None


def test_timestamps_are_stored_as_utc(session: Session, engine: Engine) -> None:
    kyiv_winter = timezone(timedelta(hours=2))
    client = Client(
        name="Alice",
        email="alice@example.com",
        cooperation_status=CooperationStatus.ENDED,
        cooperation_ended_at=datetime(2026, 11, 27, 14, 30, tzinfo=kyiv_winter),
    )
    session.add(client)
    session.commit()
    assert client.id is not None

    assert raw_row(engine, client.id)["cooperation_ended_at"] == "2026-11-27 12:30:00.000000"
    session.refresh(client)
    assert client.cooperation_ended_at == datetime(2026, 11, 27, 12, 30, tzinfo=UTC)
    assert client.cooperation_ended_at.tzinfo is UTC


@pytest.mark.parametrize("field", ["created_at", "updated_at", "cooperation_ended_at"])
def test_naive_datetimes_are_rejected(session: Session, field: str) -> None:
    client = Client(
        name="Alice",
        email="alice@example.com",
        cooperation_status=CooperationStatus.ENDED,
        cooperation_ended_at=ENDED_AT,
    )
    setattr(client, field, datetime(2026, 11, 27, 12, 0))
    session.add(client)

    with pytest.raises(StatementError, match="Naive datetimes are not allowed"):
        session.commit()


def test_updated_at_changes_only_when_record_changes(
    session: Session, engine: Engine
) -> None:
    insert_raw(engine)
    client = session.exec(select(Client)).one()
    original = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    assert client.created_at == original
    assert client.updated_at == original

    session.commit()
    session.refresh(client)
    assert client.updated_at == original

    before = datetime.now(UTC)
    client.name = "Alice Smith"
    session.commit()
    session.refresh(client)

    assert client.created_at == original
    assert before <= client.updated_at <= datetime.now(UTC)


def test_deleted_ids_are_not_reused(session: Session) -> None:
    first = Client(name="A", email="a@example.com")
    second = Client(name="B", email="b@example.com")
    session.add_all([first, second])
    session.commit()
    assert (first.id, second.id) == (1, 2)

    session.delete(second)
    session.commit()
    third = Client(name="C", email="c@example.com")
    session.add(third)
    session.commit()

    assert third.id == 3
