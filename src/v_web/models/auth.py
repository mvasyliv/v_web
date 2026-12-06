from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, Index, text
from sqlmodel import Field, SQLModel

from v_web.models import base as _base  # noqa: F401  # Applies naming conventions first.
from v_web.models.types import UTCDateTime, string_enum_type, utc_now

_CANONICAL_EMAIL = "length({column}) > 0 AND {column} = lower(trim({column}))"
# Tokens are stored as lowercase 64-character SHA-256 hex digests, never raw values.
_TOKEN_DIGEST = "length(token_digest) = 64 AND token_digest NOT GLOB '*[^0-9a-f]*'"


class IdentityRole(StrEnum):
    OWNER = "owner"
    CLIENT = "client"


class AuthTokenPurpose(StrEnum):
    INVITATION = "invitation"
    EMAIL_VERIFICATION = "email_verification"
    EMAIL_CHANGE = "email_change"
    PASSWORD_RESET = "password_reset"


class Identity(SQLModel, table=True):
    """An authenticated principal: the single site owner or one Client's login."""

    __tablename__ = "identity"
    __table_args__ = (
        CheckConstraint(
            f"(role = '{IdentityRole.OWNER.value}' AND client_id IS NULL"
            " AND email IS NOT NULL AND password_hash IS NOT NULL)"
            f" OR (role = '{IdentityRole.CLIENT.value}' AND client_id IS NOT NULL"
            " AND email IS NULL)",
            name="role_shape",
        ),
        CheckConstraint(
            f"email IS NULL OR ({_CANONICAL_EMAIL.format(column='email')})",
            name="email_canonical",
        ),
        # Backstop against storing a plaintext or non-Argon2id password.
        CheckConstraint(
            "password_hash IS NULL OR substr(password_hash, 1, 10) = '$argon2id$'",
            name="password_hash_argon2id",
        ),
        CheckConstraint("session_version >= 1", name="session_version_positive"),
        Index(
            "uq_identity_single_owner",
            "role",
            unique=True,
            sqlite_where=text(f"role = '{IdentityRole.OWNER.value}'"),
        ),
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    role: IdentityRole = Field(
        nullable=False, sa_type=string_enum_type(IdentityRole, "role")
    )
    # Mapping to the Client profile. RESTRICT forces erasure to remove the identity first.
    client_id: int | None = Field(
        default=None, foreign_key="client.id", unique=True, ondelete="RESTRICT"
    )
    # Login email of the owner only; a client's email lives solely in Client.email.
    email: str | None = Field(default=None, unique=True)
    password_hash: str | None = Field(default=None)
    email_verified_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    # Sessions issued under an older version are invalid; bump on password reset or block.
    session_version: int = Field(
        default=1, nullable=False, sa_column_kwargs={"server_default": "1"}
    )
    created_at: datetime = Field(
        default_factory=utc_now, nullable=False, sa_type=UTCDateTime
    )
    updated_at: datetime = Field(
        default_factory=utc_now,
        nullable=False,
        sa_type=UTCDateTime,
        sa_column_kwargs={"onupdate": utc_now},
    )


class AuthSession(SQLModel, table=True):
    """A database-backed login session identified by an opaque cookie token digest."""

    __tablename__ = "auth_session"
    __table_args__ = (
        CheckConstraint(_TOKEN_DIGEST, name="token_digest_sha256"),
        CheckConstraint("session_version >= 1", name="session_version_positive"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint(
            "last_activity_at >= created_at", name="activity_not_before_creation"
        ),
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    identity_id: int = Field(
        nullable=False, foreign_key="identity.id", index=True, ondelete="CASCADE"
    )
    token_digest: str = Field(nullable=False, unique=True)
    session_version: int = Field(nullable=False)
    created_at: datetime = Field(
        default_factory=utc_now, nullable=False, sa_type=UTCDateTime
    )
    last_activity_at: datetime = Field(
        default_factory=utc_now, nullable=False, sa_type=UTCDateTime
    )
    expires_at: datetime = Field(nullable=False, sa_type=UTCDateTime)
    revoked_at: datetime | None = Field(default=None, sa_type=UTCDateTime)


class AuthToken(SQLModel, table=True):
    """A single-use token for invitations, email verification, and password reset."""

    __tablename__ = "auth_token"
    __table_args__ = (
        CheckConstraint(_TOKEN_DIGEST, name="token_digest_sha256"),
        CheckConstraint(_CANONICAL_EMAIL.format(column="email"), name="email_canonical"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint(
            "consumed_at IS NULL OR revoked_at IS NULL",
            name="not_consumed_and_revoked",
        ),
        # Only the latest invitation of an identity may be redeemable.
        Index(
            "uq_auth_token_active_invitation",
            "identity_id",
            unique=True,
            sqlite_where=text(
                f"purpose = '{AuthTokenPurpose.INVITATION.value}'"
                " AND consumed_at IS NULL AND revoked_at IS NULL"
            ),
        ),
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    identity_id: int = Field(
        nullable=False, foreign_key="identity.id", index=True, ondelete="CASCADE"
    )
    purpose: AuthTokenPurpose = Field(
        nullable=False, sa_type=string_enum_type(AuthTokenPurpose, "purpose")
    )
    # Canonical email this token proves control of; it must match when redeemed.
    email: str = Field(nullable=False)
    token_digest: str = Field(nullable=False, unique=True)
    created_at: datetime = Field(
        default_factory=utc_now, nullable=False, sa_type=UTCDateTime
    )
    expires_at: datetime = Field(nullable=False, sa_type=UTCDateTime)
    consumed_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    revoked_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
