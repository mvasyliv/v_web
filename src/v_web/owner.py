from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from v_web.email_address import normalize_email
from v_web.models import Client, Identity, IdentityRole
from v_web.models.types import utc_now
from v_web.passwords import hash_password


class OwnerCreationError(Exception):
    """Base class for refusals to create the owner account."""


class OwnerAlreadyExistsError(OwnerCreationError):
    """Raised when the site already has its single owner account."""


class OwnerEmailInUseError(OwnerCreationError):
    """Raised when the email address already belongs to a Client."""


def _owner_exists(session: Session) -> bool:
    statement = select(col(Identity.id)).where(Identity.role == IdentityRole.OWNER)
    return session.exec(statement).first() is not None


def create_owner(session: Session, *, email: str, password: str | SecretStr) -> Identity:
    """Create the single site-owner identity.

    This is the only code path that creates an owner. It is reached from the
    operator command line, never from an HTTP route or a request schema, so
    public registration cannot grant owner privileges.

    Raises InvalidEmailError or InvalidPasswordError for rejected input,
    OwnerAlreadyExistsError when an owner exists, and OwnerEmailInUseError when
    a Client already uses the email, since owner and Client emails must never
    overlap. Nothing is stored when an error is raised.
    """
    canonical_email = normalize_email(email)
    # Hash before opening the database transaction so no lock is held meanwhile.
    password_hash = hash_password(password)

    if _owner_exists(session):
        raise OwnerAlreadyExistsError("An owner account already exists.")
    client_statement = select(col(Client.id)).where(Client.email == canonical_email)
    if session.exec(client_statement).first() is not None:
        raise OwnerEmailInUseError("The email address already belongs to a client.")

    identity = Identity(
        role=IdentityRole.OWNER,
        email=canonical_email,
        password_hash=password_hash,
        # The operator supplies the address on the server, which is the trust anchor.
        email_verified_at=utc_now(),
    )
    session.add(identity)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        # The partial unique index lost a race against another creator.
        raise OwnerAlreadyExistsError("An owner account already exists.") from error
    return identity
