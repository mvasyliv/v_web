"""Record private end-of-cooperation transitions."""

import sqlalchemy as sa
from alembic import op

revision = "0007_cooperation_transition"
down_revision = "0006_order"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cooperation_transition",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_id", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("previous_status", sa.String(6), nullable=False),
        sa.Column("new_status", sa.String(6), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cooperation_transition")),
        sa.ForeignKeyConstraint(
            ["client_id"],
            ["client.id"],
            name=op.f("fk_cooperation_transition_client_id_client"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["identity.id"],
            name=op.f("fk_cooperation_transition_actor_id_identity"),
        ),
        sa.CheckConstraint(
            "previous_status IN ('active', 'ended')",
            name=op.f("ck_cooperation_transition_previous_cooperation_status"),
        ),
        sa.CheckConstraint(
            "new_status IN ('active', 'ended')",
            name=op.f("ck_cooperation_transition_new_cooperation_status"),
        ),
        sqlite_autoincrement=True,
    )
    op.create_index(
        op.f("ix_cooperation_transition_client_id"),
        "cooperation_transition",
        ["client_id"],
    )


def downgrade() -> None:
    op.drop_table("cooperation_transition")
