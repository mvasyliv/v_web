import unicodedata
from typing import Annotated

from pydantic import AfterValidator, ConfigDict
from sqlmodel import SQLModel

from v_web.models import ProjectStatus, ProjectVisibility

_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cs"})


def _validate_project_text(value: str) -> str:
    text = value.strip()
    if not text:
        raise ValueError("Project text must not be blank.")
    if any(unicodedata.category(char) in _FORBIDDEN_CATEGORIES for char in text):
        raise ValueError("Project text must not contain control characters.")
    return text


ProjectText = Annotated[str, AfterValidator(_validate_project_text)]


class ProjectInput(SQLModel):
    """Owner-managed project content and its explicitly selected public state."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    title: ProjectText
    description: ProjectText
    status: ProjectStatus
    visibility: ProjectVisibility
