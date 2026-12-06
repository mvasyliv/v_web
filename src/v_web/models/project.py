from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel

from v_web.models import base as _base  # noqa: F401
from v_web.models.types import UTCDateTime, string_enum_type, utc_now


class ProjectStatus(StrEnum):
    ONGOING = "ongoing"
    COMPLETED = "completed"


class ProjectVisibility(StrEnum):
    PUBLIC = "public"
    HIDDEN = "hidden"


class Project(SQLModel, table=True):
    __tablename__ = "project"
    __table_args__ = (
        CheckConstraint("length(trim(title)) > 0", name="title_not_blank"),
        CheckConstraint("length(trim(description)) > 0", name="description_not_blank"),
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    title: str = Field(nullable=False)
    description: str = Field(nullable=False)
    status: ProjectStatus = Field(
        nullable=False,
        sa_type=string_enum_type(ProjectStatus, "project_status"),
    )
    visibility: ProjectVisibility = Field(
        nullable=False,
        sa_type=string_enum_type(ProjectVisibility, "project_visibility"),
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
