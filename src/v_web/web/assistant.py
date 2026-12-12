from typing import Any

from fastapi import APIRouter, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, Response
from sqlmodel import select

from v_web.database import SessionDep
from v_web.models import Project, ProjectVisibility
from v_web.project_assistant import (
    MAX_QUESTION_LENGTH,
    InvalidProjectQuestion,
    answer_project_question,
    validate_question,
)
from v_web.web.security import PrivateRoute
from v_web.web.templating import render

router = APIRouter(route_class=PrivateRoute)
_FORM_ERROR = "Enter a question of 1 to 500 characters without control characters."


def _question_field(form: FormData) -> str | None:
    fields: dict[str, Any] = {}
    for key, value in form.multi_items():
        if key == "csrf_token":
            continue
        if key in fields:
            return None
        fields[key] = value
    if set(fields) != {"question"}:
        return None
    value = fields["question"]
    return value if isinstance(value, str) else None


@router.get("/assistant", response_class=HTMLResponse)
def show_assistant(request: Request) -> Response:
    return render(request, "assistant.html")


@router.post("/assistant", response_class=HTMLResponse)
async def ask_assistant(request: Request, session: SessionDep) -> Response:
    async with request.form() as form:
        raw_question = _question_field(form)
    try:
        question = validate_question(raw_question)
    except InvalidProjectQuestion:
        return render(
            request,
            "assistant.html",
            {"error": _FORM_ERROR},
            status_code=422,
        )

    public_projects = session.exec(
        select(Project)
        .where(Project.visibility == ProjectVisibility.PUBLIC)
        .order_by(Project.id)
    ).all()
    answer = answer_project_question(question, public_projects)
    return render(
        request,
        "assistant.html",
        {
            "answer": answer,
            "max_question_length": MAX_QUESTION_LENGTH,
        },
    )
