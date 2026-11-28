"""Create the client table."""

import sqlalchemy as sa
from alembic import op

revision = "0001_client"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "client",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("phone", sa.String(), nullable=True),
        sa.Column("company", sa.String(), nullable=True),
        sa.Column(
            "account_status",
            sa.String(18),
            server_default="pending_activation",
            nullable=False,
        ),
        sa.Column(
            "cooperation_status", sa.String(6), server_default="active", nullable=False
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("cooperation_ended_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_client")),
        sa.UniqueConstraint("email", name=op.f("uq_client_email")),
        sa.CheckConstraint(
            "length(trim(name)) > 0", name=op.f("ck_client_name_not_blank")
        ),
        sa.CheckConstraint(
            "length(email) > 0 AND email = lower(trim(email))",
            name=op.f("ck_client_email_canonical"),
        ),
        sa.CheckConstraint(
            "phone IS NULL OR length(trim(phone)) > 0",
            name=op.f("ck_client_phone_not_blank"),
        ),
        sa.CheckConstraint(
            "company IS NULL OR length(trim(company)) > 0",
            name=op.f("ck_client_company_not_blank"),
        ),
        sa.CheckConstraint(
            "account_status IN ('pending_activation', 'active', 'blocked')",
            name=op.f("ck_client_account_status"),
        ),
        sa.CheckConstraint(
            "cooperation_status IN ('active', 'ended')",
            name=op.f("ck_client_cooperation_status"),
        ),
        sa.CheckConstraint(
            "(cooperation_status = 'active' AND cooperation_ended_at IS NULL) OR "
            "(cooperation_status = 'ended' AND cooperation_ended_at IS NOT NULL)",
            name=op.f("ck_client_cooperation_ended_at_matches_status"),
        ),
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    op.drop_table("client")
