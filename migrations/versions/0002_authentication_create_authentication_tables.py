"""Create the identity, auth_session, and auth_token tables."""

import sqlalchemy as sa
from alembic import op

revision = "0002_authentication"
down_revision = "0001_client"
branch_labels = None
depends_on = None

TOKEN_DIGEST_CHECK = "length(token_digest) = 64 AND token_digest NOT GLOB '*[^0-9a-f]*'"
CANONICAL_EMAIL_CHECK = "length(email) > 0 AND email = lower(trim(email))"


def upgrade() -> None:
    op.create_table(
        "identity",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(6), nullable=False),
        sa.Column("client_id", sa.Integer(), nullable=True),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("password_hash", sa.String(), nullable=True),
        sa.Column("email_verified_at", sa.DateTime(), nullable=True),
        sa.Column("session_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_identity")),
        sa.ForeignKeyConstraint(
            ["client_id"],
            ["client.id"],
            name=op.f("fk_identity_client_id_client"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("client_id", name=op.f("uq_identity_client_id")),
        sa.UniqueConstraint("email", name=op.f("uq_identity_email")),
        sa.CheckConstraint(
            "role IN ('owner', 'client')", name=op.f("ck_identity_role")
        ),
        sa.CheckConstraint(
            "(role = 'owner' AND client_id IS NULL AND email IS NOT NULL"
            " AND password_hash IS NOT NULL)"
            " OR (role = 'client' AND client_id IS NOT NULL AND email IS NULL)",
            name=op.f("ck_identity_role_shape"),
        ),
        sa.CheckConstraint(
            f"email IS NULL OR ({CANONICAL_EMAIL_CHECK})",
            name=op.f("ck_identity_email_canonical"),
        ),
        sa.CheckConstraint(
            "password_hash IS NULL OR substr(password_hash, 1, 10) = '$argon2id$'",
            name=op.f("ck_identity_password_hash_argon2id"),
        ),
        sa.CheckConstraint(
            "session_version >= 1", name=op.f("ck_identity_session_version_positive")
        ),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "uq_identity_single_owner",
        "identity",
        ["role"],
        unique=True,
        sqlite_where=sa.text("role = 'owner'"),
    )

    op.create_table(
        "auth_session",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("identity_id", sa.Integer(), nullable=False),
        sa.Column("token_digest", sa.String(), nullable=False),
        sa.Column("session_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_activity_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_session")),
        sa.ForeignKeyConstraint(
            ["identity_id"],
            ["identity.id"],
            name=op.f("fk_auth_session_identity_id_identity"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("token_digest", name=op.f("uq_auth_session_token_digest")),
        sa.CheckConstraint(
            TOKEN_DIGEST_CHECK, name=op.f("ck_auth_session_token_digest_sha256")
        ),
        sa.CheckConstraint(
            "session_version >= 1",
            name=op.f("ck_auth_session_session_version_positive"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name=op.f("ck_auth_session_expires_after_creation"),
        ),
        sa.CheckConstraint(
            "last_activity_at >= created_at",
            name=op.f("ck_auth_session_activity_not_before_creation"),
        ),
        sqlite_autoincrement=True,
    )
    op.create_index(
        op.f("ix_auth_session_identity_id"), "auth_session", ["identity_id"]
    )

    op.create_table(
        "auth_token",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("identity_id", sa.Integer(), nullable=False),
        sa.Column("purpose", sa.String(18), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("token_digest", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_token")),
        sa.ForeignKeyConstraint(
            ["identity_id"],
            ["identity.id"],
            name=op.f("fk_auth_token_identity_id_identity"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("token_digest", name=op.f("uq_auth_token_token_digest")),
        sa.CheckConstraint(
            "purpose IN ('invitation', 'email_verification', 'password_reset')",
            name=op.f("ck_auth_token_purpose"),
        ),
        sa.CheckConstraint(
            TOKEN_DIGEST_CHECK, name=op.f("ck_auth_token_token_digest_sha256")
        ),
        sa.CheckConstraint(
            CANONICAL_EMAIL_CHECK, name=op.f("ck_auth_token_email_canonical")
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_auth_token_expires_after_creation")
        ),
        sa.CheckConstraint(
            "consumed_at IS NULL OR revoked_at IS NULL",
            name=op.f("ck_auth_token_not_consumed_and_revoked"),
        ),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_auth_token_identity_id"), "auth_token", ["identity_id"])
    op.create_index(
        "uq_auth_token_active_invitation",
        "auth_token",
        ["identity_id"],
        unique=True,
        sqlite_where=sa.text(
            "purpose = 'invitation' AND consumed_at IS NULL AND revoked_at IS NULL"
        ),
    )


def downgrade() -> None:
    # Dropping a table also drops its indexes. This deletes all identities, sessions,
    # and tokens but leaves the client table untouched.
    op.drop_table("auth_token")
    op.drop_table("auth_session")
    op.drop_table("identity")
