import hashlib
import re
import secrets

TOKEN_BYTES = 32
# token_urlsafe(32) always yields 43 URL-safe characters.
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def generate_token() -> str:
    """Return a new random single-use token carrying 256 bits of entropy."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def is_well_formed_token(value: object) -> bool:
    """Cheap shape check that avoids hashing or querying arbitrary input."""
    return isinstance(value, str) and _TOKEN_PATTERN.fullmatch(value) is not None


def digest_token(token: str) -> str:
    """Return the lowercase SHA-256 hex digest that is stored instead of the token."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()
