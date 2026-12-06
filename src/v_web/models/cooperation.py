from datetime import datetime

from sqlmodel import Field, SQLModel

from v_web.models import base as _base  # noqa: F401
from v_web.models.client import CooperationStatus
from v_web.models.types import UTCDateTime, string_enum_type


class CooperationTransition(SQLModel, table=True):
    """Private owner action retained only while the client exists."""

    __tablename__ = "cooperation_transition"

    id: int | None = Field(default=None, primary_key=True)
    client_id: int = Field(
        foreign_key="client.id", index=True, ondelete="CASCADE"
    )
    actor_id: int = Field(foreign_key="identity.id")
    previous_status: CooperationStatus = Field(
        sa_type=string_enum_type(CooperationStatus, "previous_cooperation_status")
    )
    new_status: CooperationStatus = Field(
        sa_type=string_enum_type(CooperationStatus, "new_cooperation_status")
    )
    occurred_at: datetime = Field(sa_type=UTCDateTime)
