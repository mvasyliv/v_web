import secrets
import unicodedata
from functools import cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.profiles import RFC_9106_LOW_MEMORY
from pydantic import SecretStr

PASSWORD_MIN_LENGTH = 15
PASSWORD_MAX_LENGTH = 128
ARGON2ID_PREFIX = "$argon2id$"

# Argon2id with the RFC 9106 low-memory parameters (64 MiB, 3 passes, 4 lanes),
# pinned here so a library upgrade cannot silently change them.
_hasher = PasswordHasher.from_parameters(RFC_9106_LOW_MEMORY)


class InvalidPasswordError(ValueError):
    """Raised when a password breaks the length or encoding rules.

    The message never contains the rejected password.
    """


def normalize_password(password: str) -> str:
    """Return the NFKC form used for length checks, hashing, and verification."""
    return unicodedata.normalize("NFKC", password)


def _secret_text(password: str | SecretStr) -> str:
    return password.get_secret_value() if isinstance(password, SecretStr) else password


def validate_password(password: str | SecretStr) -> str:
    """Check the password rules and return the normalized password.

    Length is counted in Unicode code points after NFKC normalization, so the
    value that is hashed is exactly the value that was measured. The password is
    otherwise left unchanged: it is not trimmed and has no composition rules.
    """
    normalized = normalize_password(_secret_text(password))
    if not PASSWORD_MIN_LENGTH <= len(normalized) <= PASSWORD_MAX_LENGTH:
        raise InvalidPasswordError(
            f"Password must be {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters long."
        )
    try:
        normalized.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidPasswordError("Password must be valid Unicode text.") from None
    return normalized


def hash_password(password: str | SecretStr) -> str:
    """Return the Argon2id PHC string for a password that satisfies the rules."""
    return _hasher.hash(validate_password(password))


@cache
def _placeholder_hash() -> str:
    # Hash of a random value nobody knows, used to keep unknown-account checks
    # as expensive as real ones.
    return _hasher.hash(secrets.token_urlsafe(32))


def verify_password(password: str | SecretStr, password_hash: str | None) -> bool:
    """Return whether the password matches a stored Argon2id hash.

    Never raises for bad input: a password outside the rules, a missing or
    malformed stored hash, and a hash of another algorithm (including other
    Argon2 variants) all return False. A missing or unusable hash (unknown
    account or no password set yet) is still verified against a placeholder so
    the response time does not reveal the difference.
    """
    try:
        candidate = validate_password(password)
    except InvalidPasswordError:
        return False
    if not password_hash or not password_hash.startswith(ARGON2ID_PREFIX):
        _verify_quietly(_placeholder_hash(), candidate)
        return False
    return _verify_quietly(password_hash, candidate)


def _verify_quietly(password_hash: str, candidate: str) -> bool:
    try:
        return _hasher.verify(password_hash, candidate)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Return whether a stored hash uses outdated parameters.

    Callers should rehash after a successful login. An unreadable hash also
    reports True so that it is replaced.
    """
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True
