from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel

from v_web.models import base as _base  # noqa: F401
from v_web.models.types import UTCDateTime, string_enum_type, utc_now


class OrderStatus(StrEnum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class Order(SQLModel, table=True):
    __tablename__ = "order"
    __table_args__ = (
        CheckConstraint("length(trim(title)) > 0", name="title_not_blank"),
        CheckConstraint("length(trim(description)) > 0", name="description_not_blank"),
        CheckConstraint(
            "(status IN ('new', 'in_progress') AND closed_at IS NULL) OR "
            "(status IN ('completed', 'cancelled') AND closed_at IS NOT NULL)",
            name="closed_at_matches_status",
        ),
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    client_id: int = Field(
        nullable=False,
        foreign_key="client.id",
        index=True,
        ondelete="RESTRICT",
    )
    project_id: int | None = Field(
        default=None,
        foreign_key="project.id",
        index=True,
        ondelete="RESTRICT",
    )
    title: str = Field(nullable=False)
    description: str = Field(nullable=False)
    status: OrderStatus = Field(
        default=OrderStatus.NEW,
        nullable=False,
        sa_type=string_enum_type(OrderStatus, "order_status"),
        sa_column_kwargs={"server_default": OrderStatus.NEW.value},
    )
    created_at: datetime = Field(
        default_factory=utc_now, nullable=False, sa_type=UTCDateTime
    )
    updated_at: datetime = Field(
        default_factory=utc_now,
        nullable=False,
        sa_type=UTCDateTime,
        sa_column_kwargs={"onupdate": utc_now},
    )
    closed_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
