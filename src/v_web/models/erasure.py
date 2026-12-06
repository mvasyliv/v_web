from datetime import datetime

from sqlmodel import Field, SQLModel

from v_web.models import base as _base  # noqa: F401
from v_web.models.types import UTCDateTime, utc_now


class ErasureRequest(SQLModel, table=True):
    """Pending client request; removed with the Client after approval."""

    __tablename__ = "erasure_request"

    id: int | None = Field(default=None, primary_key=True)
    client_id: int = Field(
        foreign_key="client.id", unique=True, ondelete="CASCADE"
    )
    requested_at: datetime = Field(default_factory=utc_now, sa_type=UTCDateTime)
