"""Create the portfolio project table."""

import sqlalchemy as sa
from alembic import op

revision = "0005_project"
down_revision = "0004_email_change_token_purpose"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("status", sa.String(9), nullable=False),
        sa.Column("visibility", sa.String(6), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project")),
        sa.CheckConstraint(
            "length(trim(title)) > 0", name=op.f("ck_project_title_not_blank")
        ),
        sa.CheckConstraint(
            "length(trim(description)) > 0",
            name=op.f("ck_project_description_not_blank"),
        ),
        sa.CheckConstraint(
            "status IN ('ongoing', 'completed')",
            name=op.f("ck_project_project_status"),
        ),
        sa.CheckConstraint(
            "visibility IN ('public', 'hidden')",
            name=op.f("ck_project_project_visibility"),
        ),
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    op.drop_table("project")
