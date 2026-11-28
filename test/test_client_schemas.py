from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from v_web.models import AccountStatus, Client, CooperationStatus
from v_web.schemas import ClientCreate, ClientRead, ClientRegistration, ClientUpdate

PASSWORD = "correct horse battery staple"
PROFILE: dict[str, Any] = {"name": "Alice", "email": "alice@example.com"}
REQUEST_SCHEMAS = [ClientRegistration, ClientCreate, ClientUpdate]
SERVER_MANAGED_FIELDS = [
    "id",
    "account_status",
    "cooperation_status",
    "created_at",
    "updated_at",
    "cooperation_ended_at",
    "email_verified",
    "role",
    "password_hash",
]


def registration(**overrides: Any) -> ClientRegistration:
    return ClientRegistration.model_validate(PROFILE | {"password": PASSWORD} | overrides)


def create(**overrides: Any) -> ClientCreate:
    return ClientCreate.model_validate(PROFILE | overrides)


def error_types(error: ValidationError) -> set[str]:
    return {item["type"] for item in error.errors()}


def valid_input(schema: type) -> dict[str, Any]:
    if schema is ClientRegistration:
        return PROFILE | {"password": PASSWORD}
    if schema is ClientCreate:
        return dict(PROFILE)
    return {}


def test_schema_fields() -> None:
    assert list(ClientRegistration.model_fields) == [
        "name",
        "email",
        "phone",
        "company",
        "password",
    ]
    assert list(ClientCreate.model_fields) == ["name", "email", "phone", "company"]
    assert list(ClientUpdate.model_fields) == ["name", "phone", "company"]
    assert list(ClientRead.model_fields) == [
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
    assert ClientCreate not in ClientRegistration.__mro__
    assert ClientRegistration not in ClientCreate.__mro__


def test_registration_normalizes_profile_and_keeps_password_secret() -> None:
    data = registration(
        name="  Alice Smith ",
        email=" Alice@Example.COM ",
        phone=" +380 (44) 123-45-67 ",
        company=" Example Ltd ",
    )

    assert data.name == "Alice Smith"
    assert data.email == "alice@example.com"
    assert data.phone == "+380 (44) 123-45-67"
    assert data.company == "Example Ltd"
    assert isinstance(data.password, SecretStr)
    assert data.password.get_secret_value() == PASSWORD
    assert PASSWORD not in repr(data)
    assert PASSWORD not in data.model_dump_json()


def test_owner_creation_has_no_password() -> None:
    data = create(email="Bob@Example.com", phone="", company="   ")

    assert data.model_dump() == {
        "name": "Alice",
        "email": "bob@example.com",
        "phone": None,
        "company": None,
    }
    with pytest.raises(ValidationError) as error:
        create(password=PASSWORD)
    assert error_types(error.value) == {"extra_forbidden"}


@pytest.mark.parametrize("schema", REQUEST_SCHEMAS)
@pytest.mark.parametrize("field", SERVER_MANAGED_FIELDS)
def test_request_schemas_reject_server_managed_fields(schema: type, field: str) -> None:
    with pytest.raises(ValidationError) as error:
        schema.model_validate(valid_input(schema) | {field: "active"})
    assert error_types(error.value) == {"extra_forbidden"}


@pytest.mark.parametrize("schema", [ClientRegistration, ClientCreate])
@pytest.mark.parametrize("field", ["name", "email"])
def test_creation_schemas_require_name_and_email(schema: type, field: str) -> None:
    payload = valid_input(schema)
    del payload[field]
    with pytest.raises(ValidationError) as error:
        schema.model_validate(payload)
    assert error_types(error.value) == {"missing"}


def test_registration_requires_password() -> None:
    with pytest.raises(ValidationError) as error:
        ClientRegistration.model_validate(PROFILE)
    assert error_types(error.value) == {"missing"}


@pytest.mark.parametrize("email", ["", "alice", "alice @example.com", "Alice <alice@example.com>"])
def test_invalid_email_is_rejected(email: str) -> None:
    with pytest.raises(ValidationError) as error:
        create(email=email)
    assert error_types(error.value) == {"value_error"}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("  Alice  ", "Alice"),
        ("Олена Петренко", "Олена Петренко"),
        ("a" * 100, "a" * 100),
        ("  " + "a" * 100 + "  ", "a" * 100),
    ],
)
def test_valid_names(name: str, expected: str) -> None:
    assert create(name=name).name == expected


@pytest.mark.parametrize("name", ["", "   ", "a" * 101, "Ali\nce", "Ali\tce", "Alice\x00", "\ud800"])
def test_invalid_names_are_rejected(name: str) -> None:
    with pytest.raises(ValidationError) as error:
        create(name=name)
    assert error_types(error.value) == {"value_error"}


@pytest.mark.parametrize("value", [None, 5, ["Alice"]])
def test_name_must_be_a_string(value: object) -> None:
    with pytest.raises(ValidationError):
        create(name=value)


@pytest.mark.parametrize(
    ("phone", "expected"),
    [
        ("+380 (44) 123-45-67", "+380 (44) 123-45-67"),
        (" 044.123.4567 ", "044.123.4567"),
        ("1", "1"),
        ("1" * 32, "1" * 32),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_valid_phones(phone: str | None, expected: str | None) -> None:
    assert create(phone=phone).phone == expected


@pytest.mark.parametrize(
    "phone", ["+", "() -", "call me", "123 ext 4", "123#4", "١٢٣", "1" * 33, "12\n34"]
)
def test_invalid_phones_are_rejected(phone: str) -> None:
    with pytest.raises(ValidationError) as error:
        create(phone=phone)
    assert error_types(error.value) == {"value_error"}


@pytest.mark.parametrize(
    ("company", "expected"),
    [
        (" Example Ltd ", "Example Ltd"),
        ("ТОВ «Приклад»", "ТОВ «Приклад»"),
        ("c" * 200, "c" * 200),
        ("", None),
        (" \t ", None),
        (None, None),
    ],
)
def test_valid_companies(company: str | None, expected: str | None) -> None:
    assert create(company=company).company == expected


@pytest.mark.parametrize("company", ["c" * 201, "Example\nLtd"])
def test_invalid_companies_are_rejected(company: str) -> None:
    with pytest.raises(ValidationError) as error:
        create(company=company)
    assert error_types(error.value) == {"value_error"}


@pytest.mark.parametrize(
    "password",
    ["x" * 15, "x" * 128, "  spaces kept  !", "пароль-пароль-пароль", " " * 15],
)
def test_valid_passwords_are_kept_unchanged(password: str) -> None:
    assert registration(password=password).password.get_secret_value() == password


@pytest.mark.parametrize("password", ["", "x" * 14, "x" * 129])
def test_password_length_is_enforced(password: str) -> None:
    with pytest.raises(ValidationError) as error:
        registration(password=password)
    assert error_types(error.value) == {"value_error"}


def test_password_length_is_counted_after_unicode_normalization() -> None:
    decomposed = "e\u0301" * 15

    assert registration(password=decomposed).password.get_secret_value() == decomposed
    with pytest.raises(ValidationError) as error:
        registration(password="e\u0301" * 8)
    assert error_types(error.value) == {"value_error"}


def test_password_with_lone_surrogates_is_rejected() -> None:
    with pytest.raises(ValidationError) as error:
        registration(password="\ud800" * 15)
    assert error_types(error.value) == {"value_error"}


def test_validation_errors_do_not_reveal_submitted_values() -> None:
    secret = "my secret value"
    with pytest.raises(ValidationError) as error:
        ClientRegistration.model_validate(
            {"name": "  ", "email": "private@example.com", "password": secret}
        )

    message = str(error.value)
    assert secret not in message
    assert "private@example.com" not in message


def test_update_tracks_only_submitted_fields() -> None:
    assert ClientUpdate.model_validate({}).model_dump(exclude_unset=True) == {}
    assert ClientUpdate.model_validate({"name": " Alice B. "}).model_dump(
        exclude_unset=True
    ) == {"name": "Alice B."}
    assert ClientUpdate.model_validate({"phone": "", "company": None}).model_dump(
        exclude_unset=True
    ) == {"phone": None, "company": None}


@pytest.mark.parametrize("name", [None, "", "   "])
def test_update_cannot_remove_name(name: str | None) -> None:
    with pytest.raises(ValidationError) as error:
        ClientUpdate.model_validate({"name": name})
    assert error_types(error.value) == {"value_error"}


def test_update_rejects_email_changes() -> None:
    with pytest.raises(ValidationError) as error:
        ClientUpdate.model_validate({"email": "new@example.com"})
    assert error_types(error.value) == {"extra_forbidden"}


def test_read_schema_ignores_credential_attributes() -> None:
    class StoredClient:
        id = 1
        name = "Alice"
        email = "alice@example.com"
        phone = None
        company = None
        account_status = AccountStatus.ACTIVE
        cooperation_status = CooperationStatus.ACTIVE
        created_at = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
        updated_at = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
        cooperation_ended_at = None
        password = PASSWORD
        password_hash = "$argon2id$secret"

    dumped = ClientRead.model_validate(StoredClient()).model_dump()

    assert "password" not in dumped
    assert "password_hash" not in dumped
    assert PASSWORD not in str(dumped)


def test_registration_and_creation_produce_storable_clients(session: Session) -> None:
    registered = registration(
        email=" Alice@Bücher.DE ", phone=" 044 123 45 67 ", company=""
    )
    created = create(name=" Bob ", email="BOB@example.com")

    session.add(Client.model_validate(registered.model_dump(exclude={"password"})))
    session.add(Client.model_validate(created))
    session.commit()

    clients = session.exec(select(Client).order_by(Client.id)).all()
    assert [(client.name, client.email, client.phone, client.company) for client in clients] == [
        ("Alice", "alice@bücher.de", "044 123 45 67", None),
        ("Bob", "bob@example.com", None, None),
    ]


def test_canonical_emails_collide_in_the_database(session: Session) -> None:
    session.add(Client.model_validate(create(email="alice@example.com")))
    session.commit()

    session.add(Client.model_validate(create(email=" ALICE@Example.com ")))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed: client.email"):
        session.commit()


def test_update_applies_only_submitted_fields(session: Session) -> None:
    client = Client.model_validate(create(phone="123", company="Example Ltd"))
    session.add(client)
    session.commit()

    update = ClientUpdate.model_validate({"name": "Alice Smith", "company": ""})
    client.sqlmodel_update(update.model_dump(exclude_unset=True))
    session.commit()
    session.refresh(client)

    assert (client.name, client.email, client.phone, client.company) == (
        "Alice Smith",
        "alice@example.com",
        "123",
        None,
    )


def test_read_schema_serializes_stored_client(session: Session) -> None:
    client = Client.model_validate(create(phone="123"))
    session.add(client)
    session.commit()
    session.refresh(client)

    data = ClientRead.model_validate(client).model_dump(mode="json")

    assert data == {
        "id": 1,
        "name": "Alice",
        "email": "alice@example.com",
        "phone": "123",
        "company": None,
        "account_status": "pending_activation",
        "cooperation_status": "active",
        "created_at": client.created_at.isoformat().replace("+00:00", "Z"),
        "updated_at": client.updated_at.isoformat().replace("+00:00", "Z"),
        "cooperation_ended_at": None,
    }
    assert data["created_at"].endswith("Z")
