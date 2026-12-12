from fastapi import APIRouter, Request
from sqlmodel import select

from v_web.database import SessionDep
from v_web.models import Project, ProjectVisibility
from v_web.web.templating import render

router = APIRouter(tags=["projects"])


@router.get("/projects", name="public_projects")
def list_public_projects(request: Request, session: SessionDep):
    projects = session.exec(
        select(Project)
        .where(Project.visibility == ProjectVisibility.PUBLIC)
        .order_by(Project.id)
    ).all()
    return render(request, "projects.html", {"projects": projects})


@router.get("/projects/{project_id:int}", name="public_project_detail")
def show_public_project(
    project_id: int, request: Request, session: SessionDep
):
    project = session.exec(
        select(Project).where(
            Project.id == project_id,
            Project.visibility == ProjectVisibility.PUBLIC,
        )
    ).one_or_none()
    if project is None:
        return render(
            request,
            "project_not_found.html",
            status_code=404,
        )
    return render(request, "project_detail.html", {"project": project})
