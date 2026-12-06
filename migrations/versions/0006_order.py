"""Create private client orders."""

import sqlalchemy as sa
from alembic import op

revision = "0006_order"
down_revision = "0005_project"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "order",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("status", sa.String(11), server_default="new", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order")),
        sa.ForeignKeyConstraint(
            ["client_id"],
            ["client.id"],
            name=op.f("fk_order_client_id_client"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["project.id"],
            name=op.f("fk_order_project_id_project"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('new', 'in_progress', 'completed', 'cancelled')",
            name=op.f("ck_order_order_status"),
        ),
        sa.CheckConstraint(
            "length(trim(title)) > 0", name=op.f("ck_order_title_not_blank")
        ),
        sa.CheckConstraint(
            "length(trim(description)) > 0",
            name=op.f("ck_order_description_not_blank"),
        ),
        sa.CheckConstraint(
            "(status IN ('new', 'in_progress') AND closed_at IS NULL) OR "
            "(status IN ('completed', 'cancelled') AND closed_at IS NOT NULL)",
            name=op.f("ck_order_closed_at_matches_status"),
        ),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_order_client_id"), "order", ["client_id"])
    op.create_index(op.f("ix_order_project_id"), "order", ["project_id"])


def downgrade() -> None:
    op.drop_table("order")
