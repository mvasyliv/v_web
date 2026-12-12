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
    Order,
    OrderStatus,
    Project,
    ProjectStatus,
    ProjectVisibility,
)
from v_web.passwords import hash_password
from v_web.web.sessions import COOKIE_NAME

PASSWORD = "A sufficiently long client password"
EMAILS = ("alice@example.com", "bob@example.com", "ended@example.com")
NOW = datetime(2026, 12, 11, tzinfo=UTC)


def _login(client: TestClient, email: str) -> None:
    response = client.get("/login")
    token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', response.text)
    assert response.status_code == 200 and token is not None
    response = client.post(
        "/login",
        data={
            "email": email,
            "password": PASSWORD,
            "csrf_token": token.group(1),
        },
    )
    assert response.status_code == 303
    assert COOKIE_NAME in client.cookies


def _form(client: TestClient, path: str, values: dict[str, str]):
    seed = client.cookies.get("v_web_local_csrf")
    session = client.cookies.get(COOKIE_NAME, "anonymous")
    if seed is None:
        client.get("/profile")
        seed = client.cookies["v_web_local_csrf"]
    csrf = hmac.digest(
        seed.encode("ascii"),
        f"csrf:v1:{session}:POST:{path}".encode(),
        "sha256",
    ).hex()
    return client.post(path, data=values | {"csrf_token": csrf})


def _seed_clients(session: Session) -> None:
    with session.begin():
        clients = [
            Client(
                name=f"Client {index}",
                email=email,
                account_status=AccountStatus.ACTIVE,
                cooperation_status=(
                    CooperationStatus.ENDED if index == 3 else CooperationStatus.ACTIVE
                ),
                cooperation_ended_at=NOW if index == 3 else None,
            )
            for index, email in enumerate(EMAILS, start=1)
        ]
        session.add_all(clients)
        session.flush()
        session.add_all(
            [
                Identity(
                    role=IdentityRole.CLIENT,
                    client_id=client.id,
                    email_verified_at=NOW,
                    password_hash=hash_password(PASSWORD),
                )
                for client in clients
            ]
        )
        session.add_all(
            [
                Project(
                    title="Public project",
                    description="Visible portfolio project.",
                    status=ProjectStatus.ONGOING,
                    visibility=ProjectVisibility.PUBLIC,
                ),
                Project(
                    title="Hidden project",
                    description="Not selectable by clients.",
                    status=ProjectStatus.COMPLETED,
                    visibility=ProjectVisibility.HIDDEN,
                ),
            ]
        )


def test_client_profile_page_updates_only_editable_fields(
    web_client: TestClient, session: Session
) -> None:
    _seed_clients(session)
    _login(web_client, EMAILS[0])

    account = web_client.get("/account")
    assert 'href="/profile"' in account.text
    assert 'href="/orders"' in account.text
    page = web_client.get("/profile")
    assert page.status_code == 200
    assert 'action="/profile"' in page.text
    assert 'action="/clients/me/email-change"' in page.text
    assert EMAILS[1] not in page.text

    response = _form(
        web_client,
        "/profile",
        {"name": "  Alice Updated  ", "phone": "+1 555 123 4567", "company": "Studio"},
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/profile"
    client = session.exec(select(Client).where(Client.email == EMAILS[0])).one()
    assert (client.name, client.phone, client.company) == (
        "Alice Updated",
        "+1 555 123 4567",
        "Studio",
    )
    assert client.account_status is AccountStatus.ACTIVE
    assert client.cooperation_status is CooperationStatus.ACTIVE


def test_profile_page_rejects_invalid_input_without_changing_client(
    web_client: TestClient, session: Session
) -> None:
    _seed_clients(session)
    _login(web_client, EMAILS[0])

    response = _form(
        web_client,
        "/profile",
        {"name": "   ", "phone": "", "company": ""},
    )

    assert response.status_code == 422
    assert "Check the profile fields" in response.text
    client = session.exec(select(Client).where(Client.email == EMAILS[0])).one()
    assert client.name == "Client 1"


def test_profile_and_order_pages_require_client_authentication(
    web_client: TestClient,
) -> None:
    assert web_client.get("/profile").status_code == 401
    assert web_client.get("/orders").status_code == 401
    assert web_client.get("/orders/new").status_code == 401


def test_order_pages_list_only_own_orders_and_show_public_project(
    web_client: TestClient, session: Session
) -> None:
    _seed_clients(session)
    with session.begin():
        session.add_all(
            [
                Order(
                    client_id=1,
                    project_id=1,
                    title="Alice request",
                    description="A private <script>alert(1)</script> request.",
                    status=OrderStatus.NEW,
                    created_at=NOW,
                    updated_at=NOW,
                ),
                Order(
                    client_id=2,
                    title="Bob secret",
                    description="Another client's private request.",
                    status=OrderStatus.NEW,
                    created_at=NOW,
                    updated_at=NOW,
                ),
            ]
        )
    _login(web_client, EMAILS[0])

    page = web_client.get("/orders")

    assert page.status_code == 200
    assert "Alice request" in page.text
    assert "A private &lt;script&gt;alert(1)&lt;/script&gt; request." in page.text
    assert "<script>alert(1)</script>" not in page.text
    assert "Public project" in page.text
    assert "Bob secret" not in page.text
    assert "Another client's private request." not in page.text


def test_client_can_submit_custom_or_public_project_order(
    web_client: TestClient, session: Session
) -> None:
    _seed_clients(session)
    _login(web_client, EMAILS[0])

    page = web_client.get("/orders/new")
    assert page.status_code == 200
    assert "Public project" in page.text
    assert "Hidden project" not in page.text

    response = _form(
        web_client,
        "/orders/new",
        {
            "title": "New request",
            "description": "Detailed request description.",
            "project_id": "1",
        },
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/orders"
    order = session.exec(select(Order)).one()
    assert order.client_id == 1
    assert order.project_id == 1
    assert order.status is OrderStatus.NEW
    session.rollback()
    assert "New request" in web_client.get("/orders").text


def test_client_order_form_rejects_invalid_or_hidden_project(
    web_client: TestClient, session: Session
) -> None:
    _seed_clients(session)
    _login(web_client, EMAILS[0])

    response = _form(
        web_client,
        "/orders/new",
        {
            "title": "New request",
            "description": "Detailed request description.",
            "project_id": "2",
        },
    )

    assert response.status_code == 422
    assert "selected project is not available" in response.text
    assert not session.exec(select(Order)).all()


def test_client_can_cancel_only_own_new_order_from_history(
    web_client: TestClient, session: Session
) -> None:
    _seed_clients(session)
    with session.begin():
        own = Order(
            client_id=1,
            title="Cancelable",
            description="A new request.",
            status=OrderStatus.NEW,
            created_at=NOW,
            updated_at=NOW,
        )
        foreign = Order(
            client_id=2,
            title="Foreign",
            description="Not accessible to Alice.",
            status=OrderStatus.NEW,
            created_at=NOW,
            updated_at=NOW,
        )
        session.add_all([own, foreign])
        session.flush()
        own_id = own.id
        foreign_id = foreign.id
    _login(web_client, EMAILS[0])

    page = web_client.get("/orders")
    assert f'action="/orders/{own_id}/cancel"' in page.text
    assert "Foreign" not in page.text
    response = _form(web_client, f"/orders/{own_id}/cancel", {})
    assert response.status_code == 303
    own_after = session.get(Order, own_id)
    assert own_after is not None and own_after.status is OrderStatus.CANCELLED
    assert own_after.closed_at is not None
    session.rollback()

    response = _form(web_client, f"/orders/{foreign_id}/cancel", {})
    assert response.status_code == 404
    foreign_after = session.get(Order, foreign_id)
    assert foreign_after is not None and foreign_after.status is OrderStatus.NEW


def test_ended_client_can_view_orders_but_cannot_submit(
    web_client: TestClient, session: Session
) -> None:
    _seed_clients(session)
    _login(web_client, EMAILS[2])

    history = web_client.get("/orders")
    form = web_client.get("/orders/new")
    response = _form(
        web_client,
        "/orders/new",
        {
            "title": "Rejected request",
            "description": "Cooperation is ended.",
            "project_id": "",
        },
    )

    assert history.status_code == 200
    assert form.status_code == 200
    assert "only while cooperation is active" in form.text
    assert "name=\"title\"" not in form.text
    assert response.status_code == 409
    assert not session.exec(select(Order)).all()
