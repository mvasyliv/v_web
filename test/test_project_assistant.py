import hmac

from fastapi.testclient import TestClient
from sqlmodel import Session

from v_web.models import (
    AccountStatus,
    Client,
    CooperationStatus,
    Identity,
    IdentityRole,
    Order,
    OrderStatus,
    Project,
    ProjectStatus,
    ProjectVisibility,
)
from v_web.passwords import hash_password
from v_web.web.sessions import COOKIE_NAME


def _project(
    session: Session,
    *,
    title: str,
    description: str,
    visibility: ProjectVisibility,
    status: ProjectStatus = ProjectStatus.ONGOING,
) -> None:
    session.add(
        Project(
            title=title,
            description=description,
            status=status,
            visibility=visibility,
        )
    )
    session.commit()


def _post_question(
    client: TestClient, question: str, *, path: str = "/assistant"
):
    page = client.get("/assistant")
    assert page.status_code == 200
    seed = client.cookies.get("v_web_local_csrf")
    session = client.cookies.get(COOKIE_NAME, "anonymous")
    assert seed is not None
    csrf = hmac.digest(
        seed.encode("ascii"),
        f"csrf:v1:{session}:POST:{path}".encode(),
        "sha256",
    ).hex()
    return client.post(path, data={"question": question, "csrf_token": csrf})


def test_assistant_matches_only_public_project_records(
    web_client: TestClient, session: Session
) -> None:
    _project(
        session,
        title="Accessible websites",
        description="A responsive website for a local studio.",
        visibility=ProjectVisibility.PUBLIC,
    )
    _project(
        session,
        title="Secret website",
        description="Hidden client work with an unpublished design.",
        visibility=ProjectVisibility.HIDDEN,
    )
    client = Client(
        name="Private client",
        email="private@example.com",
        account_status=AccountStatus.ACTIVE,
        cooperation_status=CooperationStatus.ACTIVE,
    )
    session.add(client)
    session.commit()
    session.refresh(client)
    assert client.id is not None
    session.add(
        Order(
            client_id=client.id,
            title="Confidential website order",
            description="A private order about an unreleased product.",
            status=OrderStatus.NEW,
        )
    )
    session.commit()

    response = _post_question(web_client, "Show me a responsive studio website")

    assert response.status_code == 200
    assert "Accessible websites" in response.text
    assert "A responsive website for a local studio." in response.text
    assert "Secret website" not in response.text
    assert "Hidden client work" not in response.text
    assert "Private client" not in response.text
    assert "private@example.com" not in response.text
    assert "Confidential website order" not in response.text
    assert "unreleased product" not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_assistant_can_find_projects_by_status_and_reports_no_matches(
    web_client: TestClient, session: Session
) -> None:
    _project(
        session,
        title="Current work",
        description="A current public project.",
        visibility=ProjectVisibility.PUBLIC,
        status=ProjectStatus.ONGOING,
    )
    _project(
        session,
        title="Finished work",
        description="A finished public project.",
        visibility=ProjectVisibility.PUBLIC,
        status=ProjectStatus.COMPLETED,
    )

    completed = _post_question(web_client, "Show completed projects")
    missing = _post_question(web_client, "Find a project about underwater farming")

    assert "Finished work" in completed.text
    assert "Current work" not in completed.text
    assert "I couldn&#39;t find a public project matching that." in missing.text
    assert "Find a project" not in missing.text
    assert "/projects" in missing.text


def test_assistant_rejects_invalid_questions_without_echoing_them(
    web_client: TestClient,
) -> None:
    for question in (" ", "x" * 501, "secret\x00question"):
        response = _post_question(web_client, question)
        assert response.status_code == 422
        assert "Enter a question of 1 to 500 characters" in response.text
        if question.strip():
            assert question.strip() not in response.text


def test_assistant_requires_csrf_for_questions(web_client: TestClient) -> None:
    response = web_client.post("/assistant", data={"question": "public projects"})

    assert response.status_code == 403


def test_assistant_rate_limits_question_submissions(web_client: TestClient) -> None:
    responses = [
        _post_question(web_client, "public projects")
        for _ in range(31)
    ]

    assert [response.status_code for response in responses] == [200] * 30 + [429]
