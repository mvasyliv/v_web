import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from v_web import owner as owner_module
from v_web.email_address import InvalidEmailError
from v_web.models import Client, Identity, IdentityRole
from v_web.owner import (
    OwnerAlreadyExistsError,
    OwnerEmailInUseError,
    create_owner,
)
from v_web.passwords import InvalidPasswordError, verify_password

PASSWORD = "correct horse battery staple"


def identities(session: Session) -> list[Identity]:
    return list(session.exec(select(Identity)).all())


def test_creates_the_owner_with_a_canonical_email_and_hashed_password(
    session: Session,
) -> None:
    owner = create_owner(session, email="  Owner@Example.COM ", password=PASSWORD)

    stored = identities(session)
    assert stored == [owner]
    assert owner.role is IdentityRole.OWNER
    assert owner.client_id is None
    assert owner.email == "owner@example.com"
    assert owner.password_hash is not None
    assert owner.password_hash.startswith("$argon2id$")
    assert PASSWORD not in owner.password_hash
    assert verify_password(PASSWORD, owner.password_hash)
    assert owner.email_verified_at is not None
    assert owner.session_version == 1


def test_a_second_owner_is_refused_and_the_first_is_unchanged(session: Session) -> None:
    first = create_owner(session, email="owner@example.com", password=PASSWORD)
    first_hash = first.password_hash

    with pytest.raises(OwnerAlreadyExistsError):
        create_owner(session, email="other@example.com", password="another long password!")

    (stored,) = identities(session)
    assert stored.email == "owner@example.com"
    assert stored.password_hash == first_hash


def test_losing_a_race_for_the_owner_is_reported_cleanly(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_owner(session, email="owner@example.com", password=PASSWORD)
    monkeypatch.setattr(owner_module, "_owner_exists", lambda _session: False)

    with pytest.raises(OwnerAlreadyExistsError):
        create_owner(session, email="other@example.com", password=PASSWORD)

    assert len(identities(session)) == 1


def test_database_rejects_a_second_owner_even_without_the_service_check(
    session: Session,
) -> None:
    create_owner(session, email="owner@example.com", password=PASSWORD)
    session.add(
        Identity(
            role=IdentityRole.OWNER,
            email="other@example.com",
            password_hash="$argon2id$placeholder",
        )
    )

    with pytest.raises(IntegrityError):
        session.commit()


def test_an_email_used_by_a_client_is_refused(session: Session) -> None:
    session.add(Client(name="Alice", email="shared@example.com"))
    session.commit()

    with pytest.raises(OwnerEmailInUseError):
        create_owner(session, email="Shared@Example.com", password=PASSWORD)

    assert identities(session) == []


def test_invalid_email_stores_nothing(session: Session) -> None:
    with pytest.raises(InvalidEmailError):
        create_owner(session, email="not-an-email", password=PASSWORD)

    assert identities(session) == []


@pytest.mark.parametrize("password", ["x" * 14, "x" * 129, ""])
def test_invalid_password_stores_nothing(session: Session, password: str) -> None:
    with pytest.raises(InvalidPasswordError):
        create_owner(session, email="owner@example.com", password=password)

    assert identities(session) == []

