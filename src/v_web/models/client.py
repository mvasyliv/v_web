from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel

from v_web.models import base as _base  # noqa: F401  # Applies naming conventions first.
from v_web.models.types import UTCDateTime, string_enum_type, utc_now


class AccountStatus(StrEnum):
    PENDING_ACTIVATION = "pending_activation"
    ACTIVE = "active"
    BLOCKED = "blocked"


class CooperationStatus(StrEnum):
    ACTIVE = "active"
    ENDED = "ended"


class Client(SQLModel, table=True):
    __tablename__ = "client"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="name_not_blank"),
        CheckConstraint(
            "length(email) > 0 AND email = lower(trim(email))",
            name="email_canonical",
        ),
        CheckConstraint("phone IS NULL OR length(trim(phone)) > 0", name="phone_not_blank"),
        CheckConstraint(
            "company IS NULL OR length(trim(company)) > 0", name="company_not_blank"
        ),
        CheckConstraint(
            f"(cooperation_status = '{CooperationStatus.ACTIVE.value}'"
            " AND cooperation_ended_at IS NULL)"
            f" OR (cooperation_status = '{CooperationStatus.ENDED.value}'"
            " AND cooperation_ended_at IS NOT NULL)",
            name="cooperation_ended_at_matches_status",
        ),
        # Never reuse IDs of erased clients.
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(nullable=False)
    email: str = Field(nullable=False, unique=True)
    phone: str | None = Field(default=None)
    company: str | None = Field(default=None)
    account_status: AccountStatus = Field(
        default=AccountStatus.PENDING_ACTIVATION,
        nullable=False,
        sa_type=string_enum_type(AccountStatus, "account_status"),
        sa_column_kwargs={"server_default": AccountStatus.PENDING_ACTIVATION.value},
    )
    cooperation_status: CooperationStatus = Field(
        default=CooperationStatus.ACTIVE,
        nullable=False,
        sa_type=string_enum_type(CooperationStatus, "cooperation_status"),
        sa_column_kwargs={"server_default": CooperationStatus.ACTIVE.value},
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
    cooperation_ended_at: datetime | None = Field(default=None, sa_type=UTCDateTime)


class AccountTransition(SQLModel, table=True):
    """Private owner action; retained only while the client exists."""

    __tablename__ = "account_transition"

    id: int | None = Field(default=None, primary_key=True)
    client_id: int = Field(foreign_key="client.id", ondelete="CASCADE", index=True)
    actor_id: int = Field(foreign_key="identity.id")
    previous_status: AccountStatus = Field(sa_type=string_enum_type(AccountStatus, "previous_status"))
    new_status: AccountStatus = Field(sa_type=string_enum_type(AccountStatus, "new_status"))
    occurred_at: datetime = Field(sa_type=UTCDateTime)
