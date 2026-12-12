import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from v_web.models import Project, ProjectStatus, ProjectVisibility

MAX_QUESTION_LENGTH = 500
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cs"})
_TOKEN_PATTERN = re.compile(r"[^\W_]+", re.UNICODE)
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "about",
        "and",
        "are",
        "can",
        "completed",
        "current",
        "find",
        "for",
        "from",
        "ongoing",
        "project",
        "projects",
        "show",
        "tell",
        "the",
        "what",
        "which",
        "with",
        "work",
    }
)
_STATUS_TERMS = {
    "completed": ProjectStatus.COMPLETED,
    "complete": ProjectStatus.COMPLETED,
    "finished": ProjectStatus.COMPLETED,
    "ongoing": ProjectStatus.ONGOING,
    "current": ProjectStatus.ONGOING,
    "active": ProjectStatus.ONGOING,
}


class InvalidProjectQuestion(ValueError):
    """Raised when a visitor question cannot be safely processed."""


@dataclass(frozen=True)
class ProjectAnswer:
    message: str
    projects: tuple[Project, ...]


def validate_question(question: object) -> str:
    if not isinstance(question, str):
        raise InvalidProjectQuestion
    cleaned = question.strip()
    if (
        not cleaned
        or len(cleaned) > MAX_QUESTION_LENGTH
        or any(
            unicodedata.category(char) in _FORBIDDEN_CATEGORIES
            for char in cleaned
        )
    ):
        raise InvalidProjectQuestion
    return cleaned


def answer_project_question(
    question: str, public_projects: Sequence[Project]
) -> ProjectAnswer:
    """Find relevant projects using only the public records supplied by the caller."""
    words = {word.casefold() for word in _TOKEN_PATTERN.findall(question)}
    requested_statuses = {
        _STATUS_TERMS[word] for word in words if word in _STATUS_TERMS
    }
    status = (
        next(iter(requested_statuses))
        if len(requested_statuses) == 1
        else None
    )
    candidates = [
        project
        for project in public_projects
        if project.visibility is ProjectVisibility.PUBLIC
        and (status is None or project.status is status)
    ]

    terms = words - _STOP_WORDS - set(_STATUS_TERMS)
    if terms:
        ranked = [
            (
                len(terms & _project_words(project)),
                project,
            )
            for project in candidates
        ]
        best_score = max((score for score, _ in ranked), default=0)
        matches = tuple(
            project for score, project in ranked if score == best_score and score > 0
        )
    else:
        matches = tuple(candidates)

    if not matches:
        return ProjectAnswer(
            "I couldn't find a public project matching that. Try different keywords or browse all public projects.",
            (),
        )
    if status is not None and not terms:
        label = "completed" if status is ProjectStatus.COMPLETED else "ongoing"
        message = f"Here are the public {label} projects."
    else:
        message = "Here are the public projects that best match your question."
    return ProjectAnswer(message, matches)


def _project_words(project: Project) -> set[str]:
    return {
        word.casefold()
        for word in _TOKEN_PATTERN.findall(f"{project.title} {project.description}")
    }
