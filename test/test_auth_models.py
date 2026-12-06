from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import CheckConstraint, inspect
from sqlalchemy.dialects import sqlite
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, StatementError
from sqlmodel import Session, select

from v_web.models import (
    AuthSession,
    AuthToken,
    AuthTokenPurpose,
    Client,
    Identity,
    IdentityRole,
    metadata,
)

CREATED = "2026-11-28 12:00:00.000000"
EXPIRES = "2026-11-29 00:00:00.000000"
DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64
PASSWORD_HASH = "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$aGFzaA"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def insert_raw(engine: Engine, table: str, **values: Any) -> int:
    columns = ", ".join(values)
    placeholders = ", ".join(f":{column}" for column in values)
    with engine.begin() as connection:
        result = connection.exec_driver_sql(
            f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", values
        )
        assert result.lastrowid is not None
        return result.lastrowid


def add_client(engine: Engine, email: str = "alice@example.com") -> int:
    return insert_raw(
        engine, "client", name="Alice", email=email, created_at=CREATED, updated_at=CREATED
    )


def add_identity(engine: Engine, **overrides: Any) -> int:
    values: dict[str, Any] = {
        "role": "client",
        "created_at": CREATED,
        "updated_at": CREATED,
    } | overrides
    if values["role"] == "client" and "client_id" not in values:
        values["client_id"] = add_client(engine)
    return insert_raw(engine, "identity", **values)


def add_owner(engine: Engine, **overrides: Any) -> int:
    return add_identity(
        engine,
        **{
            "role": "owner",
            "email": "owner@example.com",
            "password_hash": PASSWORD_HASH,
        }
        | overrides,
    )


def add_session(engine: Engine, identity_id: int, **overrides: Any) -> int:
    values: dict[str, Any] = {
        "identity_id": identity_id,
        "token_digest": DIGEST,
        "session_version": 1,
        "created_at": CREATED,
        "last_activity_at": CREATED,
        "expires_at": EXPIRES,
    } | overrides
    return insert_raw(engine, "auth_session", **values)


def add_token(engine: Engine, identity_id: int, **overrides: Any) -> int:
    values: dict[str, Any] = {
        "identity_id": identity_id,
        "purpose": "invitation",
        "email": "alice@example.com",
        "token_digest": DIGEST,
        "created_at": CREATED,
        "expires_at": EXPIRES,
    } | overrides
    return insert_raw(engine, "auth_token", **values)


def count(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return connection.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one()


def normalized(sql: str) -> str:
    return " ".join(sql.split())


def test_tables_and_columns(engine: Engine) -> None:
    inspector = inspect(engine)
    expected = {
        "identity": {
            "id": False,
            "role": False,
            "client_id": True,
            "email": True,
            "password_hash": True,
            "email_verified_at": True,
            "session_version": False,
            "created_at": False,
            "updated_at": False,
        },
        "auth_session": {
            "id": False,
            "identity_id": False,
            "token_digest": False,
            "session_version": False,
            "created_at": False,
            "last_activity_at": False,
            "expires_at": False,
            "revoked_at": True,
        },
        "auth_token": {
            "id": False,
            "identity_id": False,
            "purpose": False,
            "email": False,
            "token_digest": False,
            "created_at": False,
            "expires_at": False,
            "consumed_at": True,
            "revoked_at": True,
        },
    }
    for table, columns in expected.items():
        actual = {c["name"]: c["nullable"] for c in inspector.get_columns(table)}
        assert actual == columns, table


def test_client_field_contract_is_unchanged(engine: Engine) -> None:
    columns = {column["name"] for column in inspect(engine).get_columns("client")}
    assert columns == {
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
    }


def test_keys_and_indexes(engine: Engine) -> None:
    inspector = inspect(engine)

    identity_fks = inspector.get_foreign_keys("identity")
    assert [(fk["constrained_columns"], fk["referred_table"]) for fk in identity_fks] == [
        (["client_id"], "client")
    ]
    assert identity_fks[0]["options"]["ondelete"] == "RESTRICT"
    unique = {u["name"]: u["column_names"] for u in inspector.get_unique_constraints("identity")}
    assert unique == {"uq_identity_client_id": ["client_id"], "uq_identity_email": ["email"]}

    for table in ("auth_session", "auth_token"):
        (fk,) = inspector.get_foreign_keys(table)
        assert fk["constrained_columns"] == ["identity_id"]
        assert fk["referred_table"] == "identity"
        assert fk["options"]["ondelete"] == "CASCADE"
        unique = {u["name"]: u["column_names"] for u in inspector.get_unique_constraints(table)}
        assert unique == {f"uq_{table}_token_digest": ["token_digest"]}
        assert any(i["column_names"] == ["identity_id"] for i in inspector.get_indexes(table))

    with engine.connect() as connection:
        index_sql = {
            name: normalized(sql)
            for name, sql in connection.exec_driver_sql(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
            )
        }
        table_sql = {
            name: sql
            for name, sql in connection.exec_driver_sql(
                "SELECT name, sql FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert index_sql["uq_identity_single_owner"] == (
        "CREATE UNIQUE INDEX uq_identity_single_owner ON identity (role) WHERE role = 'owner'"
    )
    assert "WHERE purpose = 'invitation'" in index_sql["uq_auth_token_active_invitation"]
    for table in ("identity", "auth_session", "auth_token"):
        assert "PRIMARY KEY AUTOINCREMENT" in table_sql[table]


def test_check_constraints_match_the_models(engine: Engine) -> None:
    # Alembic's drift check does not compare CHECK constraints, so compare them here.
    inspector = inspect(engine)
    for table_name in ("client", "identity", "auth_session", "auth_token"):
        model_checks = {
            constraint.name: normalized(
                str(
                    constraint.sqltext.compile(
                        dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
                    )
                ).replace(f"{table_name}.", "")
            )
            for constraint in metadata.tables[table_name].constraints
            if isinstance(constraint, CheckConstraint)
        }
        database_checks = {
            check["name"]: normalized(check["sqltext"])
            for check in inspector.get_check_constraints(table_name)
        }
        assert database_checks == model_checks, table_name


def test_identity_defaults(session: Session, engine: Engine) -> None:
    client = Client(name="Alice", email="alice@example.com")
    session.add(client)
    session.commit()
    before = datetime.now(UTC)
    identity = Identity(role=IdentityRole.CLIENT, client_id=client.id)
    session.add(identity)
    session.commit()
    session.refresh(identity)
    after = datetime.now(UTC)

    assert isinstance(identity.id, int)
    assert identity.role is IdentityRole.CLIENT
    assert identity.client_id == client.id
    assert identity.email is None
    assert identity.password_hash is None
    assert identity.email_verified_at is None
    assert identity.session_version == 1
    for timestamp in (identity.created_at, identity.updated_at):
        assert timestamp.tzinfo is UTC
        assert before <= timestamp <= after
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT role FROM identity").scalar_one() == "client"


def test_database_applies_session_version_default(engine: Engine) -> None:
    identity_id = add_identity(engine)
    with engine.connect() as connection:
        version = connection.exec_driver_sql(
            "SELECT session_version FROM identity WHERE id = ?", (identity_id,)
        ).scalar_one()
    assert version == 1


def test_identity_updated_at_changes_on_update(session: Session, engine: Engine) -> None:
    identity = Identity(
        role=IdentityRole.OWNER, email="owner@example.com", password_hash=PASSWORD_HASH
    )
    session.add(identity)
    session.commit()
    created = identity.updated_at
    identity.session_version = 2
    session.commit()
    session.refresh(identity)
    assert identity.updated_at > created


def test_owner_and_client_identities_round_trip(session: Session) -> None:
    client = Client(name="Alice", email="alice@example.com")
    session.add(client)
    session.commit()
    session.add(
        Identity(
            role=IdentityRole.OWNER, email="owner@example.com", password_hash=PASSWORD_HASH
        )
    )
    session.add(
        Identity(
            role=IdentityRole.CLIENT,
            client_id=client.id,
            password_hash=PASSWORD_HASH,
            email_verified_at=NOW,
        )
    )
    session.commit()

    owner = session.exec(select(Identity).where(Identity.role == IdentityRole.OWNER)).one()
    assert owner.client_id is None
    linked = session.exec(select(Identity).where(Identity.client_id == client.id)).one()
    assert linked.email_verified_at == NOW


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({}, id="unclaimed-client"),
        pytest.param({"password_hash": PASSWORD_HASH}, id="client-with-password"),
    ],
)
def test_valid_client_identity_shapes(engine: Engine, overrides: dict[str, Any]) -> None:
    add_identity(engine, **overrides)
    assert count(engine, "identity") == 1


def test_valid_owner_identity_shape(engine: Engine) -> None:
    add_owner(engine)
    assert count(engine, "identity") == 1


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"role": "client", "client_id": None}, id="client-without-client"),
        pytest.param({"email": "alice@example.com"}, id="client-with-own-email"),
        pytest.param({"role": "owner", "client_id": None, "email": None}, id="owner-no-email"),
        pytest.param(
            {"role": "owner", "client_id": None, "email": "o@example.com", "password_hash": None},
            id="owner-no-password",
        ),
    ],
)
def test_invalid_identity_shapes_are_rejected(
    engine: Engine, overrides: dict[str, Any]
) -> None:
    with pytest.raises(IntegrityError, match="ck_identity_role_shape"):
        add_identity(engine, **overrides)
    assert count(engine, "identity") == 0


def test_owner_cannot_be_linked_to_a_client(engine: Engine) -> None:
    client_id = add_client(engine)
    with pytest.raises(IntegrityError, match="ck_identity_role_shape"):
        add_owner(engine, client_id=client_id)


def test_unknown_role_is_rejected(engine: Engine) -> None:
    with pytest.raises(IntegrityError, match="ck_identity_role"):
        add_identity(engine, role="admin", client_id=None, email="a@example.com")


def test_unknown_role_is_rejected_by_the_model(session: Session) -> None:
    session.add(Identity(role="admin"))  # type: ignore[arg-type]
    with pytest.raises(StatementError, match="is not among the defined enum values"):
        session.commit()


def test_only_one_owner_is_allowed(engine: Engine) -> None:
    add_owner(engine)
    with pytest.raises(IntegrityError, match="identity.role"):
        add_owner(engine, email="second-owner@example.com")
    assert count(engine, "identity") == 1


def test_a_client_has_at_most_one_identity(engine: Engine) -> None:
    client_id = add_client(engine)
    add_identity(engine, client_id=client_id)
    with pytest.raises(IntegrityError, match="uq_identity_client_id|identity.client_id"):
        add_identity(engine, client_id=client_id)


def test_many_clients_can_have_identities(engine: Engine) -> None:
    for index in range(3):
        add_identity(engine, client_id=add_client(engine, f"client{index}@example.com"))
    assert count(engine, "identity") == 3


def test_identity_requires_an_existing_client(engine: Engine) -> None:
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        add_identity(engine, client_id=999)


@pytest.mark.parametrize(
    "email", ["", " owner@example.com", "Owner@Example.com", "owner@example.com "]
)
def test_owner_email_must_be_canonical(engine: Engine, email: str) -> None:
    with pytest.raises(IntegrityError, match="ck_identity_email_canonical"):
        add_owner(engine, email=email)


@pytest.mark.parametrize(
    "password_hash",
    ["correct horse battery staple", "$argon2i$v=19$m=1$x$y", "$2b$12$abcdefghijk", "", "argon2id"],
)
def test_password_hash_must_be_argon2id(engine: Engine, password_hash: str) -> None:
    with pytest.raises(IntegrityError, match="ck_identity_password_hash_argon2id"):
        add_identity(engine, password_hash=password_hash)


@pytest.mark.parametrize("version", [0, -1])
def test_session_version_must_be_positive(engine: Engine, version: int) -> None:
    with pytest.raises(IntegrityError, match="ck_identity_session_version_positive"):
        add_identity(engine, session_version=version)


def test_identity_timestamps_reject_naive_values(session: Session) -> None:
    session.add(
        Identity(
            role=IdentityRole.OWNER,
            email="owner@example.com",
            password_hash=PASSWORD_HASH,
            email_verified_at=datetime(2026, 11, 28, 12, 0),
        )
    )
    with pytest.raises(StatementError, match="Naive datetimes"):
        session.commit()


def test_client_cannot_be_deleted_while_an_identity_references_it(engine: Engine) -> None:
    client_id = add_client(engine)
    identity_id = add_identity(engine, client_id=client_id)
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        with engine.begin() as connection:
            connection.exec_driver_sql("DELETE FROM client WHERE id = ?", (client_id,))
    assert count(engine, "client") == 1

    with engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM identity WHERE id = ?", (identity_id,))
        connection.exec_driver_sql("DELETE FROM client WHERE id = ?", (client_id,))
    assert count(engine, "client") == 0


def test_deleting_an_identity_removes_its_sessions_and_tokens(engine: Engine) -> None:
    kept = add_owner(engine)
    removed = add_identity(engine)
    add_session(engine, kept, token_digest=OTHER_DIGEST)
    add_session(engine, removed)
    add_token(engine, removed)
    add_token(engine, removed, purpose="password_reset", token_digest=OTHER_DIGEST)

    with engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM identity WHERE id = ?", (removed,))

    assert count(engine, "identity") == 1
    assert count(engine, "auth_session") == 1
    assert count(engine, "auth_token") == 0


def test_session_requires_an_existing_identity(engine: Engine) -> None:
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        add_session(engine, 999)


def test_session_model_defaults_and_round_trip(session: Session, engine: Engine) -> None:
    identity_id = add_owner(engine)
    before = datetime.now(UTC)
    auth_session = AuthSession(
        identity_id=identity_id,
        token_digest=DIGEST,
        session_version=1,
        expires_at=before + timedelta(hours=12),
    )
    session.add(auth_session)
    session.commit()
    session.refresh(auth_session)

    assert auth_session.created_at.tzinfo is UTC
    assert before <= auth_session.created_at <= datetime.now(UTC)
    assert auth_session.last_activity_at >= auth_session.created_at
    assert auth_session.revoked_at is None
    assert auth_session.expires_at == auth_session.expires_at.astimezone(UTC)

    auth_session.revoked_at = NOW
    session.commit()
    session.refresh(auth_session)
    assert auth_session.revoked_at == NOW


@pytest.mark.parametrize(
    "digest",
    [
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "g" * 64,
        "a" * 63 + "-",
        "x" * 43,
        "",
    ],
)
def test_session_stores_only_sha256_hex_digests(engine: Engine, digest: str) -> None:
    identity_id = add_owner(engine)
    with pytest.raises(IntegrityError, match="ck_auth_session_token_digest_sha256"):
        add_session(engine, identity_id, token_digest=digest)


def test_session_digest_is_unique(engine: Engine) -> None:
    identity_id = add_owner(engine)
    add_session(engine, identity_id)
    with pytest.raises(IntegrityError, match="auth_session.token_digest"):
        add_session(engine, identity_id)


def test_one_identity_may_have_several_sessions(engine: Engine) -> None:
    identity_id = add_owner(engine)
    add_session(engine, identity_id)
    add_session(engine, identity_id, token_digest=OTHER_DIGEST, revoked_at=EXPIRES)
    assert count(engine, "auth_session") == 2


def test_session_time_ordering(engine: Engine) -> None:
    identity_id = add_owner(engine)
    with pytest.raises(IntegrityError, match="ck_auth_session_expires_after_creation"):
        add_session(engine, identity_id, expires_at=CREATED)
    with pytest.raises(IntegrityError, match="ck_auth_session_activity_not_before_creation"):
        add_session(engine, identity_id, last_activity_at="2026-11-28 11:59:59.999999")
    add_session(engine, identity_id, last_activity_at=CREATED)


def test_session_version_must_be_positive_on_sessions(engine: Engine) -> None:
    identity_id = add_owner(engine)
    with pytest.raises(IntegrityError, match="ck_auth_session_session_version_positive"):
        add_session(engine, identity_id, session_version=0)


def test_token_model_round_trip(session: Session, engine: Engine) -> None:
    identity_id = add_identity(engine)
    token = AuthToken(
        identity_id=identity_id,
        purpose=AuthTokenPurpose.INVITATION,
        email="alice@example.com",
        token_digest=DIGEST,
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    session.add(token)
    session.commit()
    session.refresh(token)

    assert token.purpose is AuthTokenPurpose.INVITATION
    assert token.created_at.tzinfo is UTC
    assert token.consumed_at is None
    assert token.revoked_at is None
    with engine.connect() as connection:
        assert (
            connection.exec_driver_sql("SELECT purpose FROM auth_token").scalar_one()
            == "invitation"
        )


def test_token_purpose_values() -> None:
    assert [purpose.value for purpose in AuthTokenPurpose] == [
        "invitation",
        "email_verification",
        "email_change",
        "password_reset",
    ]


def test_unknown_token_purpose_is_rejected(engine: Engine) -> None:
    identity_id = add_identity(engine)
    with pytest.raises(IntegrityError, match="ck_auth_token_purpose"):
        add_token(engine, identity_id, purpose="unsupported")


def test_token_requires_an_existing_identity(engine: Engine) -> None:
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        add_token(engine, 999)


@pytest.mark.parametrize("digest", ["a" * 63, "A" * 64, "z" * 64, "raw-token-value", ""])
def test_token_stores_only_sha256_hex_digests(engine: Engine, digest: str) -> None:
    identity_id = add_identity(engine)
    with pytest.raises(IntegrityError, match="ck_auth_token_token_digest_sha256"):
        add_token(engine, identity_id, token_digest=digest)


def test_token_digest_is_unique(engine: Engine) -> None:
    identity_id = add_identity(engine)
    add_token(engine, identity_id)
    with pytest.raises(IntegrityError, match="auth_token.token_digest"):
        add_token(engine, identity_id, purpose="password_reset")


@pytest.mark.parametrize("email", ["", " alice@example.com", "Alice@example.com"])
def test_token_email_must_be_canonical(engine: Engine, email: str) -> None:
    identity_id = add_identity(engine)
    with pytest.raises(IntegrityError, match="ck_auth_token_email_canonical"):
        add_token(engine, identity_id, email=email)


def test_token_must_expire_after_creation(engine: Engine) -> None:
    identity_id = add_identity(engine)
    with pytest.raises(IntegrityError, match="ck_auth_token_expires_after_creation"):
        add_token(engine, identity_id, expires_at=CREATED)


def test_token_cannot_be_consumed_and_revoked(engine: Engine) -> None:
    identity_id = add_identity(engine)
    with pytest.raises(IntegrityError, match="ck_auth_token_not_consumed_and_revoked"):
        add_token(engine, identity_id, consumed_at=CREATED, revoked_at=CREATED)
    add_token(engine, identity_id, consumed_at=CREATED)
    add_token(engine, identity_id, token_digest=OTHER_DIGEST, revoked_at=CREATED)


def test_only_one_active_invitation_per_identity(engine: Engine) -> None:
    identity_id = add_identity(engine)
    add_token(engine, identity_id)
    with pytest.raises(IntegrityError, match="auth_token.identity_id"):
        add_token(engine, identity_id, token_digest=OTHER_DIGEST)
    assert count(engine, "auth_token") == 1


def test_expired_unrevoked_invitation_still_blocks_a_new_one(engine: Engine) -> None:
    # The issuing service must explicitly revoke the earlier invitation first.
    identity_id = add_identity(engine)
    add_token(engine, identity_id, expires_at="2026-11-28 12:00:00.000001")
    with pytest.raises(IntegrityError):
        add_token(engine, identity_id, token_digest=OTHER_DIGEST)


def test_reissuing_after_revocation_or_consumption_is_allowed(engine: Engine) -> None:
    identity_id = add_identity(engine)
    first = add_token(engine, identity_id)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE auth_token SET revoked_at = ? WHERE id = ?", (CREATED, first)
        )
    second = add_token(engine, identity_id, token_digest=OTHER_DIGEST)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE auth_token SET consumed_at = ? WHERE id = ?", (CREATED, second)
        )
    add_token(engine, identity_id, token_digest="c" * 64)
    assert count(engine, "auth_token") == 3


def test_other_purposes_and_identities_do_not_conflict_with_invitations(
    engine: Engine,
) -> None:
    first = add_identity(engine)
    second = add_identity(engine, client_id=add_client(engine, "bob@example.com"))
    add_token(engine, first)
    add_token(engine, second, token_digest="1" * 64)
    add_token(engine, first, purpose="email_verification", token_digest="2" * 64)
    add_token(engine, first, purpose="password_reset", token_digest="3" * 64)
    add_token(engine, first, purpose="password_reset", token_digest="4" * 64)
    assert count(engine, "auth_token") == 5
