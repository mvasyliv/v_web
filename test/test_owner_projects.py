import hmac
import re
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from v_web.models import (
    AccountStatus,
    Client,
    CooperationStatus,
    Identity,
    IdentityRole,
    Project,
    ProjectStatus,
    ProjectVisibility,
)
from v_web.owner import create_owner
from v_web.passwords import hash_password
from v_web.web.sessions import COOKIE_NAME

OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "A sufficiently long owner password"
CLIENT_EMAIL = "client@example.com"
CLIENT_PASSWORD = "A sufficiently long client password"
NOW = datetime(2026, 12, 11, tzinfo=UTC)


def _login(client: TestClient, email: str, password: str) -> None:
    page = client.get("/login")
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', page.text)
    assert page.status_code == 200 and match is not None
    response = client.post(
        "/login",
        data={"email": email, "password": password, "csrf_token": match.group(1)},
    )
    assert response.status_code == 303


def _post(client: TestClient, path: str, data: dict[str, str] | None = None):
    client.get("/login")
    seed = client.cookies.get("v_web_local_csrf")
    session = client.cookies.get(COOKIE_NAME, "anonymous")
    assert seed is not None
    token = hmac.digest(
        seed.encode("ascii"),
        f"csrf:v1:{session}:POST:{path}".encode(),
        "sha256",
    ).hex()
    payload = {} if data is None else data.copy()
    payload["csrf_token"] = token
    return client.post(path, data=payload)


def _seed_owner(web_client: TestClient, session: Session) -> None:
    create_owner(session, email=OWNER_EMAIL, password=OWNER_PASSWORD)
    web_client.base_url = "https://testserver"


def _seed_client(session: Session) -> None:
    with session.begin():
        client = Client(
            name="Client",
            email=CLIENT_EMAIL,
            account_status=AccountStatus.ACTIVE,
            cooperation_status=CooperationStatus.ACTIVE,
        )
        session.add(client)
        session.flush()
        session.add(
            Identity(
                role=IdentityRole.CLIENT,
                client_id=client.id,
                email_verified_at=NOW,
                password_hash=hash_password(CLIENT_PASSWORD),
            )
        )


def test_owner_can_create_edit_and_publish_projects(
    web_client: TestClient, session: Session
) -> None:
    _seed_owner(web_client, session)
    _login(web_client, OWNER_EMAIL, OWNER_PASSWORD)

    account = web_client.get("/account")
    assert 'href="/owner/projects/manage"' in account.text
    listing = web_client.get("/owner/projects/manage")
    assert listing.status_code == 200
    assert "No projects have been added." in listing.text
    new_page = web_client.get("/owner/projects/manage/new")
    assert new_page.status_code == 200
    assert "Choose a status" in new_page.text
    assert "Choose visibility" in new_page.text

    created = _post(
        web_client,
        "/owner/projects/manage/new",
        {
            "title": "  Portfolio project  ",
            "description": "  Project description.  ",
            "status": "ongoing",
            "visibility": "hidden",
        },
    )
    assert created.status_code == 303
    project = session.exec(select(Project)).one()
    assert project.title == "Portfolio project"
    assert project.description == "Project description."
    assert project.status is ProjectStatus.ONGOING
    assert project.visibility is ProjectVisibility.HIDDEN
    project_id = project.id
    session.rollback()

    edit_page = web_client.get(f"/owner/projects/manage/{project_id}")
    assert edit_page.status_code == 200
    assert 'value="Portfolio project"' in edit_page.text
    updated = _post(
        web_client,
        f"/owner/projects/manage/{project_id}",
        {
            "title": "Completed project",
            "description": "Updated description.",
            "status": "completed",
            "visibility": "public",
        },
    )
    assert updated.status_code == 303
    project = session.get(Project, project_id)
    assert project is not None
    assert project.title == "Completed project"
    assert project.description == "Updated description."
    assert project.status is ProjectStatus.COMPLETED
    assert project.visibility is ProjectVisibility.PUBLIC
    session.rollback()

    public_listing = web_client.get("/projects")
    assert "Completed project" in public_listing.text
    assert "Updated description." in public_listing.text

    hidden = _post(
        web_client,
        f"/owner/projects/manage/{project_id}",
        {
            "title": "Completed project",
            "description": "Updated description.",
            "status": "completed",
            "visibility": "hidden",
        },
    )
    assert hidden.status_code == 303
    assert web_client.get(f"/projects/{project_id}").status_code == 404
    assert web_client.get("/owner/projects/manage").status_code == 200


def test_owner_project_form_rejects_invalid_and_server_managed_fields(
    web_client: TestClient, session: Session
) -> None:
    _seed_owner(web_client, session)
    _login(web_client, OWNER_EMAIL, OWNER_PASSWORD)

    invalid = _post(
        web_client,
        "/owner/projects/manage/new",
        {
            "title": " ",
            "description": "Description",
            "status": "planned",
            "visibility": "public",
        },
    )
    assert invalid.status_code == 422
    assert "Check the project title" in invalid.text
    assert "planned" not in invalid.text
    assert not session.exec(select(Project)).all()
    session.rollback()

    forbidden = _post(
        web_client,
        "/owner/projects/manage/new",
        {
            "title": "Project",
            "description": "Description",
            "status": "ongoing",
            "visibility": "public",
            "id": "42",
        },
    )
    assert forbidden.status_code == 422
    assert not session.exec(select(Project)).all()


def test_owner_project_management_denies_anonymous_and_client_users(
    web_client: TestClient, session: Session
) -> None:
    _seed_owner(web_client, session)
    _seed_client(session)
    with session.begin():
        project = Project(
            title="Existing project",
            description="Project content.",
            status=ProjectStatus.ONGOING,
            visibility=ProjectVisibility.PUBLIC,
        )
        session.add(project)
        session.flush()
        project_id = project.id
    edit_path = f"/owner/projects/manage/{project_id}"
    paths = (
        "/owner/projects/manage",
        "/owner/projects/manage/new",
        edit_path,
    )
    for path in paths:
        assert web_client.get(path).status_code == 401

    web_client.get("/login")
    assert _post(
        web_client,
        "/owner/projects/manage/new",
        {
            "title": "Unauthorized",
            "description": "Must not be created.",
            "status": "ongoing",
            "visibility": "public",
        },
    ).status_code == 401
    assert _post(
        web_client,
        edit_path,
        {
            "title": "Unauthorized edit",
            "description": "Must not be saved.",
            "status": "completed",
            "visibility": "hidden",
        },
    ).status_code == 401

    _login(web_client, CLIENT_EMAIL, CLIENT_PASSWORD)
    for path in paths:
        assert web_client.get(path).status_code == 403
    denied = _post(
        web_client,
        "/owner/projects/manage/new",
        {
            "title": "Unauthorized",
            "description": "Must not be created.",
            "status": "ongoing",
            "visibility": "public",
        },
    )
    assert denied.status_code == 403
    session.rollback()
    denied_edit = _post(
        web_client,
        edit_path,
        {
            "title": "Unauthorized edit",
            "description": "Must not be saved.",
            "status": "completed",
            "visibility": "hidden",
        },
    )
    assert denied_edit.status_code == 403
    session.rollback()
    project = session.get(Project, project_id)
    assert project is not None
    assert project.title == "Existing project"
    assert project.visibility is ProjectVisibility.PUBLIC


def test_owner_project_edit_returns_not_found_for_unknown_project(
    web_client: TestClient, session: Session
) -> None:
    _seed_owner(web_client, session)
    _login(web_client, OWNER_EMAIL, OWNER_PASSWORD)

    assert web_client.get("/owner/projects/manage/123").status_code == 404
    assert _post(
        web_client,
        "/owner/projects/manage/123",
        {
            "title": "Project",
            "description": "Description",
            "status": "ongoing",
            "visibility": "public",
        },
    ).status_code == 404
