import pytest
from argon2 import PasswordHasher, Type
from pydantic import SecretStr

from v_web import passwords
from v_web.passwords import (
    InvalidPasswordError,
    hash_password,
    needs_rehash,
    normalize_password,
    validate_password,
    verify_password,
)

PASSWORD = "correct horse battery staple"


def test_hash_is_argon2id_with_pinned_parameters() -> None:
    assert hash_password(PASSWORD).startswith("$argon2id$v=19$m=65536,t=3,p=4$")


def test_hash_is_salted_and_never_contains_the_password() -> None:
    first = hash_password(PASSWORD)
    second = hash_password(PASSWORD)

    assert first != second
    assert PASSWORD not in first
    assert verify_password(PASSWORD, first)
    assert verify_password(PASSWORD, second)


def test_secret_str_and_plain_str_are_equivalent() -> None:
    assert verify_password(SecretStr(PASSWORD), hash_password(PASSWORD))
    assert verify_password(PASSWORD, hash_password(SecretStr(PASSWORD)))


@pytest.mark.parametrize("candidate", [PASSWORD + " ", " " + PASSWORD, PASSWORD.upper(), ""])
def test_wrong_passwords_do_not_verify(candidate: str) -> None:
    assert not verify_password(candidate, hash_password(PASSWORD))


def test_surrounding_whitespace_is_part_of_the_password() -> None:
    padded = f"  {PASSWORD}  "

    password_hash = hash_password(padded)

    assert verify_password(padded, password_hash)
    assert not verify_password(PASSWORD, password_hash)


def test_equivalent_unicode_forms_verify_each_other() -> None:
    composed = "pa\u00e9ss word with accents!"
    decomposed = "pae\u0301ss word with accents!"
    fullwidth = "\uff50\uff41\u00e9\uff53\uff53 word with accents!"

    password_hash = hash_password(composed)

    assert verify_password(decomposed, password_hash)
    assert verify_password(fullwidth, password_hash)
    assert normalize_password(decomposed) == composed


@pytest.mark.parametrize("length", [15, 128])
def test_boundary_lengths_are_accepted(length: int) -> None:
    password = "x" * length

    assert validate_password(password) == password
    assert verify_password(password, hash_password(password))


@pytest.mark.parametrize("length", [0, 14, 129])
def test_lengths_outside_the_limits_are_rejected(length: int) -> None:
    with pytest.raises(InvalidPasswordError, match="15 to 128 characters"):
        hash_password("x" * length)


def test_length_is_counted_after_normalization() -> None:
    shrinking = "e\u0301" * 8
    assert len(shrinking) == 16

    with pytest.raises(InvalidPasswordError):
        validate_password(shrinking)
    assert validate_password("e\u0301" * 15) == "\u00e9" * 15


def test_lone_surrogates_are_rejected() -> None:
    with pytest.raises(InvalidPasswordError, match="valid Unicode"):
        hash_password("\ud800" * 15)


def test_error_messages_never_contain_the_password() -> None:
    secret = "tiny-secret"

    with pytest.raises(InvalidPasswordError) as error:
        hash_password(secret)

    assert secret not in str(error.value)


@pytest.mark.parametrize("password", ["x" * 14, "x" * 129, "\ud800" * 15])
def test_verify_does_not_raise_for_passwords_outside_the_rules(password: str) -> None:
    assert not verify_password(password, hash_password(PASSWORD))


@pytest.mark.parametrize(
    "stored",
    [
        None,
        "",
        PASSWORD,
        "$argon2id$garbage",
        "$2b$12$abcdefghijklmnopqrstuuabcdefghijklmnopqrstuvwxyz01234",
    ],
)
def test_unusable_stored_hashes_never_verify(stored: str | None) -> None:
    assert not verify_password(PASSWORD, stored)


def test_other_argon2_variants_are_not_accepted() -> None:
    argon2i_hash = PasswordHasher(type=Type.I).hash(PASSWORD)

    assert not verify_password(PASSWORD, argon2i_hash)


class _CountingHasher:
    def __init__(self, hasher: PasswordHasher) -> None:
        self.hasher = hasher
        self.verified: list[str] = []

    def verify(self, password_hash: str, password: str) -> bool:
        self.verified.append(password_hash)
        return self.hasher.verify(password_hash, password)

    def hash(self, password: str) -> str:
        return self.hasher.hash(password)


def test_missing_hash_still_costs_one_argon2_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _CountingHasher(passwords._hasher)
    monkeypatch.setattr(passwords, "_hasher", spy)

    assert not verify_password(PASSWORD, None)

    assert len(spy.verified) == 1
    assert spy.verified[0].startswith("$argon2id$")


def test_needs_rehash_detects_outdated_parameters() -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)

    assert not needs_rehash(hash_password(PASSWORD))
    assert needs_rehash(weak)
    assert needs_rehash("not a hash")
