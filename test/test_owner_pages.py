import hmac
import re
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from v_web.models import (
    AccountStatus,
    Client,
    CooperationStatus,
    CooperationTransition,
    Identity,
    IdentityRole,
    Order,
    OrderStatus,
    OrderTransition,
    Project,
    ProjectStatus,
    ProjectVisibility,
)
from v_web.owner import create_owner
from v_web.passwords import hash_password
from v_web.web.sessions import COOKIE_NAME

OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "A sufficiently long owner password"
CLIENT_PASSWORD = "A sufficiently long client password"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def _login(client: TestClient, email: str, password: str) -> None:
    page = client.get("/login")
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', page.text)
    assert page.status_code == 200 and match is not None
    response = client.post(
        "/login",
        data={"email": email, "password": password, "csrf_token": match.group(1)},
    )
    assert response.status_code == 303


def _csrf(client: TestClient, path: str) -> str:
    page = client.get("/login")
    assert page.status_code == 200
    seed = client.cookies.get("v_web_local_csrf")
    token = client.cookies.get(COOKIE_NAME)
    assert seed is not None and token is not None
    return hmac.digest(
        seed.encode("ascii"),
        f"csrf:v1:{token}:POST:{path}".encode(),
        "sha256",
    ).hex()


def _post(client: TestClient, path: str, data: dict[str, str] | None = None):
    payload = {} if data is None else data.copy()
    payload["csrf_token"] = _csrf(client, path)
    return client.post(path, data=payload)


def _seed_owner(web_client: TestClient, session: Session) -> None:
    create_owner(session, email=OWNER_EMAIL, password=OWNER_PASSWORD)
    web_client.base_url = "https://testserver"


def _seed_client(session: Session, *, email: str = "client@example.com") -> int:
    with session.begin():
        client = Client(
            name="Existing Client",
            email=email,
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
        return client.id


def test_owner_client_pages_create_invitation_and_edit_client(
    web_client: TestClient, session: Session, email_sender
) -> None:
    _seed_owner(web_client, session)
    _seed_client(session)
    _login(web_client, OWNER_EMAIL, OWNER_PASSWORD)

    listing = web_client.get("/owner/clients/manage")
    assert listing.status_code == 200
    assert "Existing Client" in listing.text
    assert "Manage clients" in web_client.get("/account").text

    detail = web_client.get("/owner/clients/manage/1")
    assert detail.status_code == 200
    assert 'action="/owner/clients/manage/1/email-change"' in detail.text

    response = _post(
        web_client,
        "/owner/clients/manage/1",
        {"name": "Updated Name", "phone": "+1 555 123 4567", "company": "Studio"},
    )
    assert response.status_code == 303
    record = session.get(Client, 1)
    assert record is not None
    assert (record.name, record.phone, record.company) == (
        "Updated Name",
        "+1 555 123 4567",
        "Studio",
    )
    assert record.account_status is AccountStatus.ACTIVE
    assert record.cooperation_status is CooperationStatus.ACTIVE
    session.rollback()

    invalid_update = _post(
        web_client,
        "/owner/clients/manage/1",
        {
            "name": "Changed status attempt",
            "phone": "",
            "company": "",
            "account_status": "blocked",
        },
    )
    assert invalid_update.status_code == 422
    assert "account_status" not in invalid_update.text
    record = session.get(Client, 1)
    assert record is not None
    assert record.name == "Updated Name"
    assert record.account_status is AccountStatus.ACTIVE
    session.rollback()

    create_page = web_client.get("/owner/clients/manage/new")
    assert create_page.status_code == 200
    assert 'name="password"' not in create_page.text.lower()
    response = _post(
        web_client,
        "/owner/clients/manage/new",
        {
            "name": "Invited Client",
            "email": "invited@example.com",
            "phone": "",
            "company": "",
        },
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/owner/clients/manage?notice=")
    invited = session.exec(
        select(Client).where(Client.email == "invited@example.com")
    ).one()
    invited_id = invited.id
    identity = session.exec(
        select(Identity).where(Identity.client_id == invited_id)
    ).one()
    assert invited.account_status is AccountStatus.PENDING_ACTIVATION
    assert identity.password_hash is None
    assert email_sender.messages
    assert "invitation/accept?token=" in email_sender.link()
    session.rollback()
    detail = web_client.get(f"/owner/clients/manage/{invited_id}")
    assert 'name="password"' not in detail.text
    resend = _post(
        web_client,
        f"/owner/clients/manage/{invited_id}/invitation/resend",
    )
    assert resend.status_code == 303, resend.text
    assert len(email_sender.messages) == 2


def test_owner_client_pages_reject_invalid_or_duplicate_creation(
    web_client: TestClient, session: Session
) -> None:
    _seed_owner(web_client, session)
    _seed_client(session)
    _login(web_client, OWNER_EMAIL, OWNER_PASSWORD)

    invalid = _post(
        web_client,
        "/owner/clients/manage/new",
        {"name": " ", "email": "not-an-email", "phone": "", "company": ""},
    )
    assert invalid.status_code == 422
    assert "not-an-email" not in invalid.text
    duplicate = _post(
        web_client,
        "/owner/clients/manage/new",
        {
            "name": "Duplicate",
            "email": "CLIENT@example.com",
            "phone": "",
            "company": "",
        },
    )
    assert duplicate.status_code == 409
    assert "already uses that email" in duplicate.text
    assert len(session.exec(select(Client)).all()) == 1


def test_owner_page_requests_verified_email_change(
    web_client: TestClient, session: Session, email_sender
) -> None:
    _seed_owner(web_client, session)
    _seed_client(session)
    _login(web_client, OWNER_EMAIL, OWNER_PASSWORD)

    path = "/owner/clients/manage/1/email-change"
    response = _post(web_client, path, {"email": "new-address@example.com"})

    assert response.status_code == 303
    assert response.headers["location"] == "/owner/clients/manage/1"
    assert "email-change/verify?token=" in email_sender.link()
    assert session.get(Client, 1).email == "client@example.com"


def test_owner_can_block_unblock_and_restore_cooperation_from_client_page(
    web_client: TestClient, session: Session
) -> None:
    _seed_owner(web_client, session)
    client_id = _seed_client(session)
    _login(web_client, OWNER_EMAIL, OWNER_PASSWORD)

    access_path = f"/owner/clients/{client_id}/access"
    access = web_client.get(access_path)
    assert access.status_code == 200
    assert "Block account" in access.text
    response = _post(web_client, f"{access_path}/block")
    assert response.status_code == 303
    assert response.headers["location"] == access_path
    assert session.get(Client, client_id).account_status is AccountStatus.BLOCKED
    session.rollback()

    response = _post(web_client, f"{access_path}/unblock")
    assert response.status_code == 303
    assert session.get(Client, client_id).account_status is AccountStatus.ACTIVE
    session.rollback()

    end_path = f"/owner/clients/manage/{client_id}/cooperation/end"
    end_page = web_client.get(end_path)
    assert end_page.status_code == 200
    response = _post(web_client, end_path)
    assert response.status_code == 303
    assert session.get(Client, client_id).cooperation_status is CooperationStatus.ENDED
    session.rollback()
    reactivate_path = f"/owner/clients/manage/{client_id}/cooperation/reactivate"
    assert web_client.get(reactivate_path).status_code == 200
    response = _post(web_client, reactivate_path)
    assert response.status_code == 303
    assert session.get(Client, client_id).cooperation_status is CooperationStatus.ACTIVE
    assert len(session.exec(select(CooperationTransition)).all()) == 2


def test_end_cooperation_page_reports_open_orders_without_mutation(
    web_client: TestClient, session: Session
) -> None:
    _seed_owner(web_client, session)
    client_id = _seed_client(session)
    with session.begin():
        session.add(
            Order(
                client_id=client_id,
                title="Open request",
                description="Work remains.",
                status=OrderStatus.NEW,
            )
        )
    _login(web_client, OWNER_EMAIL, OWNER_PASSWORD)

    response = _post(
        web_client,
        f"/owner/clients/manage/{client_id}/cooperation/end",
    )

    assert response.status_code == 409
    assert "open orders" in response.text
    assert session.get(Client, client_id).cooperation_status is CooperationStatus.ACTIVE


def test_owner_order_pages_manage_transitions_and_private_history(
    web_client: TestClient, session: Session
) -> None:
    _seed_owner(web_client, session)
    client_id = _seed_client(session)
    with session.begin():
        project = Project(
            title="Public project",
            description="Project description.",
            status=ProjectStatus.ONGOING,
            visibility=ProjectVisibility.PUBLIC,
        )
        session.add(project)
        session.flush()
        order = Order(
            client_id=client_id,
            project_id=project.id,
            title="Order title",
            description="Private order description.",
            status=OrderStatus.NEW,
        )
        session.add(order)
        session.flush()
        order_id = order.id
    _login(web_client, OWNER_EMAIL, OWNER_PASSWORD)

    listing = web_client.get("/owner/orders/manage")
    assert listing.status_code == 200
    assert "Order title" in listing.text
    detail_path = f"/owner/orders/manage/{order_id}"
    detail = web_client.get(detail_path)
    assert detail.status_code == 200
    assert "Private order description." in detail.text
    assert "Start work" in detail.text

    response = _post(web_client, f"{detail_path}/start")
    assert response.status_code == 303
    assert session.get(Order, order_id).status is OrderStatus.IN_PROGRESS
    session.rollback()
    response = _post(web_client, f"{detail_path}/complete")
    assert response.status_code == 303
    assert session.get(Order, order_id).status is OrderStatus.COMPLETED
    session.rollback()
    response = _post(web_client, f"{detail_path}/reopen")
    assert response.status_code == 303
    assert session.get(Order, order_id).status is OrderStatus.IN_PROGRESS
    session.rollback()
    assert len(session.exec(select(OrderTransition)).all()) == 3


def test_owner_pages_deny_anonymous_and_client_principals(
    web_client: TestClient, session: Session
) -> None:
    _seed_owner(web_client, session)
    _seed_client(session)

    paths = (
        "/owner/clients/manage",
        "/owner/clients/manage/new",
        "/owner/clients/manage/1",
        "/owner/orders/manage",
    )
    for path in paths:
        assert web_client.get(path).status_code == 401

    _login(web_client, "client@example.com", CLIENT_PASSWORD)
    for path in paths:
        assert web_client.get(path).status_code == 403
    denied = _post(
        web_client,
        "/owner/clients/manage/new",
        {
            "name": "Unauthorized",
            "email": "unauthorized@example.com",
            "phone": "",
            "company": "",
        },
    )
    assert denied.status_code == 403
