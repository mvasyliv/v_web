from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from v_web.models import Order, OrderStatus
from v_web.schemas import OrderCreate, OrderRead


def valid_order_input(**overrides: Any) -> dict[str, Any]:
    return {
        "title": "Website redesign",
        "description": "Refresh the existing website and improve accessibility.",
    } | overrides


def error_types(error: ValidationError) -> set[str]:
    return {item["type"] for item in error.errors()}


def test_order_schema_fields() -> None:
    assert list(OrderCreate.model_fields) == ["title", "description", "project_id"]
    assert list(OrderRead.model_fields) == [
        "id",
        "client_id",
        "project_id",
        "title",
        "description",
        "status",
        "created_at",
        "updated_at",
        "closed_at",
    ]


def test_order_create_trims_text_and_allows_custom_work() -> None:
    request = OrderCreate.model_validate(
        valid_order_input(
            title="  Website redesign  ",
            description="  Refresh the site.  ",
        )
    )

    assert request.model_dump() == {
        "title": "Website redesign",
        "description": "Refresh the site.",
        "project_id": None,
    }


def test_order_create_accepts_optional_project_reference() -> None:
    assert OrderCreate.model_validate(valid_order_input(project_id=12)).project_id == 12
    assert (
        OrderCreate.model_validate(valid_order_input(project_id=None)).project_id
        is None
    )


def test_order_create_accepts_maximum_text_lengths() -> None:
    request = OrderCreate.model_validate(
        valid_order_input(
            title="t" * 120,
            description="d" * 5000,
        )
    )

    assert len(request.title) == 120
    assert len(request.description) == 5000


@pytest.mark.parametrize(
    "field",
    [
        "id",
        "client_id",
        "status",
        "created_at",
        "updated_at",
        "closed_at",
    ],
)
def test_order_create_rejects_server_managed_fields(field: str) -> None:
    with pytest.raises(ValidationError) as error:
        OrderCreate.model_validate(valid_order_input(**{field: "forged"}))

    assert error_types(error.value) == {"extra_forbidden"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", ""),
        ("title", "   "),
        ("title", "t" * 121),
        ("title", "line\nbreak"),
        ("title", "\ud800"),
        ("description", ""),
        ("description", " \t "),
        ("description", "d" * 5001),
        ("description", "line\rbreak"),
        ("description", "\udfff"),
    ],
)
def test_order_create_rejects_invalid_text(field: str, value: str) -> None:
    with pytest.raises(ValidationError) as error:
        OrderCreate.model_validate(valid_order_input(**{field: value}))

    assert error_types(error.value) == {"value_error"}


@pytest.mark.parametrize("project_id", [0, -1])
def test_order_create_rejects_non_positive_project_ids(project_id: int) -> None:
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(valid_order_input(project_id=project_id))


@pytest.mark.parametrize("project_id", ["12", True, 1.5])
def test_order_create_requires_integer_project_ids(project_id: object) -> None:
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(valid_order_input(project_id=project_id))


def test_order_create_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError) as error:
        OrderCreate.model_validate(valid_order_input(unexpected="value"))

    assert error_types(error.value) == {"extra_forbidden"}


def test_order_validation_errors_do_not_reveal_submitted_text() -> None:
    secret = "private request details"
    with pytest.raises(ValidationError) as error:
        OrderCreate.model_validate(valid_order_input(title="   ", description=secret))

    assert secret not in str(error.value)


def test_order_read_serializes_private_order_fields() -> None:
    timestamp = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    order = Order(
        id=7,
        client_id=3,
        project_id=None,
        title="Website redesign",
        description="Refresh the existing website.",
        status=OrderStatus.NEW,
        created_at=timestamp,
        updated_at=timestamp,
        closed_at=None,
    )

    data = OrderRead.model_validate(order).model_dump(mode="json")

    assert data == {
        "id": 7,
        "client_id": 3,
        "project_id": None,
        "title": "Website redesign",
        "description": "Refresh the existing website.",
        "status": "new",
        "created_at": "2026-12-08T12:00:00Z",
        "updated_at": "2026-12-08T12:00:00Z",
        "closed_at": None,
    }
