"""Add a distinct email-change token purpose."""

import sqlalchemy as sa
from alembic import op

revision = "0004_email_change_token_purpose"
down_revision = "0003_account_transition"
branch_labels = None
depends_on = None

_PURPOSE_CHECK = (
    "purpose IN ('invitation', 'email_verification', 'email_change', 'password_reset')"
)


def upgrade() -> None:
    with op.batch_alter_table(
        "auth_token", table_kwargs={"sqlite_autoincrement": True}
    ) as batch:
        batch.drop_constraint(op.f("ck_auth_token_purpose"), type_="check")
        batch.create_check_constraint(op.f("ck_auth_token_purpose"), _PURPOSE_CHECK)


def downgrade() -> None:
    # Email-change tokens cannot be redeemed by older application versions.
    op.execute(
        sa.text(
            "UPDATE auth_token SET revoked_at = COALESCE(revoked_at, CURRENT_TIMESTAMP)"
            " WHERE purpose = 'email_change'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE auth_token SET purpose = 'email_verification'"
            " WHERE purpose = 'email_change'"
        )
    )
    with op.batch_alter_table(
        "auth_token", table_kwargs={"sqlite_autoincrement": True}
    ) as batch:
        batch.drop_constraint(op.f("ck_auth_token_purpose"), type_="check")
        batch.create_check_constraint(
            op.f("ck_auth_token_purpose"),
            "purpose IN ('invitation', 'email_verification', 'password_reset')",
        )
