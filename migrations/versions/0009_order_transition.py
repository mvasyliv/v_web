"""Record private order status transitions."""

import sqlalchemy as sa
from alembic import op

revision = "0009_order_transition"
down_revision = "0008_erasure_request"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "order_transition",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("previous_status", sa.String(11), nullable=False),
        sa.Column("new_status", sa.String(11), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_transition")),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["order.id"],
            name=op.f("fk_order_transition_order_id_order"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["identity.id"],
            name=op.f("fk_order_transition_actor_id_identity"),
        ),
        sa.CheckConstraint(
            "previous_status IN ('new', 'in_progress', 'completed', 'cancelled')",
            name=op.f("ck_order_transition_previous_order_status"),
        ),
        sa.CheckConstraint(
            "new_status IN ('new', 'in_progress', 'completed', 'cancelled')",
            name=op.f("ck_order_transition_new_order_status"),
        ),
        sqlite_autoincrement=True,
    )
    op.create_index(
        op.f("ix_order_transition_order_id"),
        "order_transition",
        ["order_id"],
    )


def downgrade() -> None:
    op.drop_table("order_transition")
