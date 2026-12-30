"""Proteções de venda, login, liquidação e índices."""

import sqlalchemy as sa
from alembic import op

revision = "0002_reliability"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "login_rate_limits",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index(
        op.f("ix_login_rate_limits_expires_at"),
        "login_rate_limits",
        ["expires_at"],
        unique=False,
    )
    op.create_table(
        "finance_settlements",
        sa.Column("entry_id", sa.Integer(), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["entry_id"],
            ["finance_entries.id"],
        ),
        sa.PrimaryKeyConstraint("entry_id"),
    )
    op.create_index(
        op.f("ix_finance_settlements_paid_at"),
        "finance_settlements",
        ["paid_at"],
        unique=False,
    )
    op.create_table(
        "sale_request_keys",
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("sale_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
        ),
        sa.ForeignKeyConstraint(
            ["sale_id"],
            ["sales.id"],
        ),
        sa.PrimaryKeyConstraint("company_id", "key"),
    )
    op.create_index(
        "ix_finance_company_status_direction_date",
        "finance_entries",
        ["company_id", "status", "direction", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_sales_company_status_date",
        "sales",
        ["company_id", "status", "created_at"],
        unique=False,
    )
    op.create_index("ix_sessions_expires_at", "sessions", ["expires_at"], unique=False)


def downgrade():
    op.drop_index("ix_sessions_expires_at", table_name="sessions")
    op.drop_index("ix_sales_company_status_date", table_name="sales")
    op.drop_index(
        "ix_finance_company_status_direction_date", table_name="finance_entries"
    )
    op.drop_table("sale_request_keys")
    op.drop_index(
        op.f("ix_finance_settlements_paid_at"), table_name="finance_settlements"
    )
    op.drop_table("finance_settlements")
    op.drop_index(
        op.f("ix_login_rate_limits_expires_at"), table_name="login_rate_limits"
    )
    op.drop_table("login_rate_limits")
