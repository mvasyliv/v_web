import unicodedata
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, ConfigDict, Field
from sqlmodel import SQLModel

from v_web.models.order import OrderStatus

ORDER_TITLE_MAX_LENGTH = 120
ORDER_DESCRIPTION_MAX_LENGTH = 5000

_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cs"})


def _validate_text(value: str, *, field_name: str, max_length: int) -> str:
    text = value.strip()
    if not text:
        raise ValueError(f"{field_name} must not be blank.")
    if len(text) > max_length:
        raise ValueError(f"{field_name} must be at most {max_length} characters long.")
    if any(unicodedata.category(char) in _FORBIDDEN_CATEGORIES for char in text):
        raise ValueError(f"{field_name} must not contain control characters.")
    return text


def _validate_title(value: str) -> str:
    return _validate_text(value, field_name="Title", max_length=ORDER_TITLE_MAX_LENGTH)


def _validate_description(value: str) -> str:
    return _validate_text(
        value, field_name="Description", max_length=ORDER_DESCRIPTION_MAX_LENGTH
    )


OrderTitle = Annotated[str, AfterValidator(_validate_title)]
OrderDescription = Annotated[str, AfterValidator(_validate_description)]


class _OrderInput(SQLModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class OrderCreate(_OrderInput):
    """Client-submitted order content; ownership and lifecycle fields are server-set."""

    title: OrderTitle
    description: OrderDescription
    project_id: Annotated[int, Field(gt=0, strict=True)] | None = None


class OrderRead(SQLModel):
    """Private order data returned to its owning client or the authorized site owner."""

    id: int
    client_id: int
    project_id: int | None
    title: str
    description: str
    status: OrderStatus
    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None


class OrderPage(SQLModel):
    """A page of private order records and its matching result count."""

    items: list[OrderRead]
    total: int
    page: int
    page_size: int
