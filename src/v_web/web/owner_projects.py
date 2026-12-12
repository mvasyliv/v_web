from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlmodel import Session, select

from v_web.database import SessionDep
from v_web.models import Project, ProjectStatus, ProjectVisibility
from v_web.schemas import ProjectInput
from v_web.sessions import AuthenticationDenied, Principal, authenticate_activity
from v_web.web.authorization import require_owner
from v_web.web.security import PRIVATE_HEADERS, PrivateRoute
from v_web.web.sessions import COOKIE_NAME, session_store
from v_web.web.templating import render

router = APIRouter(prefix="/owner/projects/manage", route_class=PrivateRoute)
ProjectId = Annotated[int, Path(ge=1)]
_FORM_ERROR = "Check the project title, description, status, and visibility."


@contextmanager
def _owner_transaction(session: Session, request: Request) -> Iterator[Principal]:
    with session_store(), session.begin():
        try:
            principal = authenticate_activity(
                session, request.cookies.get(COOKIE_NAME)
            )
        except AuthenticationDenied:
            raise HTTPException(
                401, "Please sign in.", headers=PRIVATE_HEADERS
            ) from None
        require_owner(principal)
        yield principal


def _fields(form: FormData) -> dict[str, Any] | None:
    values: dict[str, Any] = {}
    for key, value in form.multi_items():
        if key == "csrf_token":
            continue
        if key in values:
            return None
        values[key] = value
    return values


def _project(session: Session, project_id: int) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "Project not found.", headers=PRIVATE_HEADERS)
    return project


def _form_context(
    *,
    project: Project | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "project": project,
        "error": error,
        "statuses": list(ProjectStatus),
        "visibilities": list(ProjectVisibility),
    }


@router.get("", response_class=HTMLResponse)
def manage_projects(request: Request, session: SessionDep) -> Response:
    with _owner_transaction(session, request):
        projects = session.exec(select(Project).order_by(Project.id)).all()
        return render(request, "owner_projects.html", {"projects": projects})


@router.get("/new", response_class=HTMLResponse)
def new_project_form(request: Request, session: SessionDep) -> Response:
    with _owner_transaction(session, request):
        return render(request, "owner_project_form.html", _form_context())


@router.post("/new")
async def create_project(request: Request, session: SessionDep) -> Response:
    async with request.form() as form:
        values = _fields(form)
    with _owner_transaction(session, request):
        if values is None:
            return render(
                request,
                "owner_project_form.html",
                _form_context(
                    error="The form could not be processed. Reload and try again."
                ),
                status_code=422,
            )
        try:
            project_input = ProjectInput.model_validate(values)
        except ValidationError:
            return render(
                request,
                "owner_project_form.html",
                _form_context(error=_FORM_ERROR),
                status_code=422,
            )
        project = Project(**project_input.model_dump())
        session.add(project)
        session.flush()
        project_id = project.id
    return RedirectResponse(
        f"/owner/projects/manage/{project_id}", status_code=303
    )


@router.get("/{project_id:int}", response_class=HTMLResponse)
def edit_project_form(
    project_id: ProjectId, request: Request, session: SessionDep
) -> Response:
    with _owner_transaction(session, request):
        project = _project(session, project_id)
        return render(
            request,
            "owner_project_form.html",
            _form_context(project=project),
        )


@router.post("/{project_id:int}")
async def update_project(
    project_id: ProjectId, request: Request, session: SessionDep
) -> Response:
    async with request.form() as form:
        values = _fields(form)
    with _owner_transaction(session, request):
        project = _project(session, project_id)
        if values is None:
            return render(
                request,
                "owner_project_form.html",
                _form_context(
                    project=project,
                    error="The form could not be processed. Reload and try again.",
                ),
                status_code=422,
            )
        try:
            project_input = ProjectInput.model_validate(values)
        except ValidationError:
            return render(
                request,
                "owner_project_form.html",
                _form_context(project=project, error=_FORM_ERROR),
                status_code=422,
            )
        for field, value in project_input.model_dump().items():
            setattr(project, field, value)
        session.flush()
    return RedirectResponse(f"/owner/projects/manage/{project_id}", status_code=303)
