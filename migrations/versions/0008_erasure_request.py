"""Add pending client erasure requests."""

import sqlalchemy as sa
from alembic import op

revision = "0008_erasure_request"
down_revision = "0007_cooperation_transition"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "erasure_request",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_id", sa.Integer(), nullable=False),
        sa.Column("requested_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_erasure_request")),
        sa.ForeignKeyConstraint(
            ["client_id"],
            ["client.id"],
            name=op.f("fk_erasure_request_client_id_client"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("client_id", name=op.f("uq_erasure_request_client_id")),
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    op.drop_table("erasure_request")
