from sqlmodel import Session

from v_web.models import Project, ProjectStatus, ProjectVisibility


def _add_project(
    session: Session,
    *,
    title: str,
    description: str,
    visibility: ProjectVisibility,
) -> int:
    project = Project(
        title=title,
        description=description,
        status=ProjectStatus.ONGOING,
        visibility=visibility,
    )
    session.add(project)
    session.commit()
    session.refresh(project)
    assert project.id is not None
    return project.id


def test_public_listing_shows_public_projects_and_escapes_content(
    web_client, session: Session
) -> None:
    _add_project(
        session,
        title="<script>alert('title')</script>",
        description="A <script>alert('description')</script> project.",
        visibility=ProjectVisibility.PUBLIC,
    )
    _add_project(
        session,
        title="Private project",
        description="This description is private.",
        visibility=ProjectVisibility.HIDDEN,
    )

    response = web_client.get("/projects")

    assert response.status_code == 200
    assert "&lt;script&gt;alert(&#39;title&#39;)&lt;/script&gt;" in response.text
    assert "A &lt;script&gt;alert(&#39;description&#39;)&lt;/script&gt; project." in response.text
    assert "<script>" not in response.text
    assert "Private project" not in response.text
    assert "This description is private." not in response.text


def test_public_project_detail_is_visible_and_hidden_projects_are_not_found(
    web_client, session: Session
) -> None:
    public_id = _add_project(
        session,
        title="Public project",
        description="Public project description.",
        visibility=ProjectVisibility.PUBLIC,
    )
    hidden_id = _add_project(
        session,
        title="Hidden project",
        description="Hidden project description.",
        visibility=ProjectVisibility.HIDDEN,
    )

    detail = web_client.get(f"/projects/{public_id}")
    hidden = web_client.get(f"/projects/{hidden_id}")
    missing = web_client.get("/projects/999")

    assert detail.status_code == 200
    assert "Public project" in detail.text
    assert "Public project description." in detail.text
    assert hidden.status_code == missing.status_code == 404
    assert hidden.text == missing.text
    assert "Hidden project" not in hidden.text
    assert "Hidden project description." not in hidden.text


def test_public_project_listing_has_an_empty_state(web_client) -> None:
    response = web_client.get("/projects")

    assert response.status_code == 200
    assert "There are no public projects to show yet." in response.text
