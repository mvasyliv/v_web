"""Record private owner block and unblock transitions."""

import sqlalchemy as sa
from alembic import op

revision = "0003_account_transition"
down_revision = "0002_authentication"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account_transition",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("client_id", sa.Integer(), sa.ForeignKey("client.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("identity.id"), nullable=False),
        sa.Column("previous_status", sa.String(18), nullable=False),
        sa.Column("new_status", sa.String(18), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("previous_status IN ('pending_activation', 'active', 'blocked')",
                           name="previous_status"),
        sa.CheckConstraint("new_status IN ('pending_activation', 'active', 'blocked')",
                           name="new_status"),
    )
    op.create_index("ix_account_transition_client_id", "account_transition", ["client_id"])


def downgrade() -> None:
    op.drop_table("account_transition")
