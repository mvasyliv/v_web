from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from v_web import invitation, registration
from v_web.models import AccountStatus, AuthToken, Client, Identity, IdentityRole
from v_web.onboarding import finish_client_activation
from v_web.passwords import hash_password
from v_web.schemas import ClientCreate, ClientRegistration

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
PASSWORD = "a long enough password"


@pytest.mark.parametrize(
    ("verified", "has_password"), [(False, False), (False, True), (True, False)]
)
def test_activation_refuses_incomplete_identity(
    session: Session, verified: bool, has_password: bool
) -> None:
    client = Client(name="Alice", email="alice@example.com")
    session.add(client)
    session.flush()
    identity = Identity(
        role=IdentityRole.CLIENT,
        client_id=client.id,
        password_hash=hash_password(PASSWORD) if has_password else None,
        email_verified_at=NOW if verified else None,
    )
    session.add(identity)
    session.flush()
    assert client.id is not None and identity.id is not None
    updated_at = client.updated_at

    assert not finish_client_activation(
        session, client_id=client.id, identity_id=identity.id, verified_email=client.email
    )
    session.refresh(client)
    assert client.account_status is AccountStatus.PENDING_ACTIVATION
    assert client.updated_at == updated_at


@pytest.mark.parametrize("flow", ["self", "invitation"])
@pytest.mark.parametrize("change", ["email", "mapping", "expiry", "already_active"])
def test_stale_redemption_rolls_back_all_onboarding_writes(
    session: Session, engine: Engine, monkeypatch: pytest.MonkeyPatch, flow: str, change: str
) -> None:
    profile = {"name": "Alice", "email": "alice@example.com"}
    if flow == "self":
        request = registration.register_client(
            session, ClientRegistration.model_validate(profile | {"password": PASSWORD}), now=NOW
        )
        assert isinstance(request, registration.VerificationRequest)
        service = registration
        redeem = registration.verify_registration
        error = registration.InvalidVerificationError
    else:
        request = invitation.create_client_by_owner(
            session, ClientCreate.model_validate(profile), now=NOW
        )
        service = invitation
        redeem = invitation.accept_invitation
        error = invitation.InvalidInvitationError
    initial_hash = session.exec(select(Identity.password_hash)).one()
    session.rollback()

    def redemption_times() -> Iterator[datetime]:
        yield NOW  # Initial token lookup.
        if change == "expiry":
            yield NOW + timedelta(days=1)
            return
        # Interleave a committed change between the lookup and the guarded writes.
        with Session(engine) as other:
            if change == "email":
                other.exec(select(Client)).one().email = "new@example.com"
            elif change == "mapping":
                another = Client(name="Another", email="other@example.com")
                other.add(another)
                other.flush()
                other.exec(select(Identity)).one().client_id = another.id
            elif change == "already_active":
                other.exec(select(Client)).one().account_status = AccountStatus.ACTIVE
            other.commit()
        yield NOW

    clock = redemption_times()
    monkeypatch.setattr(service, "utc_now", lambda: next(clock))
    with pytest.raises(error):
        redeem(session, request.token, PASSWORD)

    expected = AccountStatus.ACTIVE if change == "already_active" else AccountStatus.PENDING_ACTIVATION
    assert set(session.exec(select(Client.account_status))) == {expected}
    identity = session.exec(select(Identity)).one()
    assert identity.password_hash == initial_hash
    assert identity.email_verified_at is None
    assert session.exec(select(AuthToken)).one().consumed_at is None
