import re
import unicodedata
from datetime import datetime
from typing import Annotated

from pydantic import (
    AfterValidator,
    BeforeValidator,
    ConfigDict,
    SecretStr,
    field_validator,
)
from sqlmodel import SQLModel

from v_web.email_address import normalize_email
from v_web.models.client import AccountStatus, CooperationStatus
from v_web.passwords import validate_password

NAME_MAX_LENGTH = 100
COMPANY_MAX_LENGTH = 200
PHONE_MAX_LENGTH = 32

_PHONE_PATTERN = re.compile(r"[0-9 +().\-]+")
# Control characters and lone surrogates (which cannot be stored as UTF-8).
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cs"})


def _clean_text(value: str, *, max_length: int) -> str:
    text = value.strip()
    if not text:
        raise ValueError("Value must not be blank.")
    if len(text) > max_length:
        raise ValueError(f"Value must be at most {max_length} characters long.")
    if any(unicodedata.category(char) in _FORBIDDEN_CATEGORIES for char in text):
        raise ValueError("Value must not contain control characters.")
    return text


def _blank_to_none(value: object) -> object:
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _validate_name(value: str) -> str:
    return _clean_text(value, max_length=NAME_MAX_LENGTH)


def _validate_company(value: str) -> str:
    return _clean_text(value, max_length=COMPANY_MAX_LENGTH)


def _validate_phone(value: str) -> str:
    phone = _clean_text(value, max_length=PHONE_MAX_LENGTH)
    if _PHONE_PATTERN.fullmatch(phone) is None or not any(char.isdigit() for char in phone):
        raise ValueError(
            "Phone must contain at least one digit and only digits, spaces, "
            "and the characters + ( ) - ."
        )
    return phone


def _validate_password(value: SecretStr) -> SecretStr:
    # The value stays unchanged; only the rules shared with hashing are applied.
    validate_password(value)
    return value


ClientName = Annotated[str, AfterValidator(_validate_name)]
ClientEmail = Annotated[str, AfterValidator(normalize_email)]
OptionalPhone = Annotated[
    Annotated[str, AfterValidator(_validate_phone)] | None, BeforeValidator(_blank_to_none)
]
OptionalCompany = Annotated[
    Annotated[str, AfterValidator(_validate_company)] | None, BeforeValidator(_blank_to_none)
]
# Passwords are never trimmed or otherwise altered here.
Password = Annotated[SecretStr, AfterValidator(_validate_password)]


class _ClientInput(SQLModel):
    # Reject server-managed fields such as IDs or statuses, and keep personal
    # data and passwords out of validation error messages.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class _ClientProfileInput(_ClientInput):
    name: ClientName
    email: ClientEmail
    phone: OptionalPhone = None
    company: OptionalCompany = None


class ClientRegistration(_ClientProfileInput):
    """Public self-registration request, including the client's chosen password."""

    password: Password


class ClientCreate(_ClientProfileInput):
    """Owner request to create a client; the client sets a password via invitation."""


class ClientUpdate(_ClientInput):
    """Partial profile update; omitted fields stay unchanged.

    Email changes require the separate verified email-change flow, and
    statuses change only through dedicated lifecycle operations.
    """

    name: ClientName | None = None
    phone: OptionalPhone = None
    company: OptionalCompany = None

    @field_validator("name", mode="before")
    @classmethod
    def _reject_null_name(cls, value: object) -> object:
        if value is None:
            raise ValueError("Name is required and cannot be removed.")
        return value


class EmailChangeRequest(_ClientInput):
    """A request to replace a client's verified email address."""

    email: ClientEmail


class ClientRead(SQLModel):
    """Client data returned to authorized readers; contains no credentials."""

    id: int
    name: str
    email: str
    phone: str | None
    company: str | None
    account_status: AccountStatus
    cooperation_status: CooperationStatus
    created_at: datetime
    updated_at: datetime
    cooperation_ended_at: datetime | None


class ClientPage(SQLModel):
    """A page of client records and the total matching record count."""

    items: list[ClientRead]
    total: int
    page: int
    page_size: int
