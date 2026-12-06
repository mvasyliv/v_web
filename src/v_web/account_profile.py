from sqlmodel import Session

from v_web.models import Client
from v_web.models.types import utc_now
from v_web.schemas import ClientUpdate


def update_client_profile(
    session: Session, client: Client, update: ClientUpdate, *, now=None
) -> Client:
    """Apply a partial profile update without allowing lifecycle fields to change."""
    changes = update.model_dump(exclude_unset=True)
    if not changes:
        return client
    moment = now or utc_now()
    for field, value in changes.items():
        setattr(client, field, value)
    client.updated_at = moment
    session.flush()
    return client
