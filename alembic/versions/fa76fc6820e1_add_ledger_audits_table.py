"""add ledger audits table

Revision ID: fa76fc6820e1
Revises: 77852db62356
Create Date: 2026-12-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "fa76fc6820e1"
down_revision: Union[str, Sequence[str], None] = "77852db62356"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create persistent ledger audit records."""

    op.create_table(
        "ledger_audits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("wallet_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=10),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "transactions_checked",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("failure_details", sa.JSON(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'passed', 'failed')",
            name=op.f("ck_ledger_audits_valid_status"),
        ),
        sa.CheckConstraint(
            "transactions_checked >= 0",
            name=op.f("ck_ledger_audits_transactions_checked_non_negative"),
        ),
        sa.CheckConstraint(
            "status != 'passed' OR completed_at IS NOT NULL",
            name=op.f("ck_ledger_audits_passed_audit_requires_completion"),
        ),
        sa.ForeignKeyConstraint(
            ["wallet_id"],
            ["wallets.id"],
            name="fk_ledger_audits_wallet_id_wallets",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ledger_audits"),
    )

    op.create_index(
        "ix_ledger_audits_wallet_id",
        "ledger_audits",
        ["wallet_id"],
        unique=False,
    )


def downgrade() -> None:
    """Drop persistent ledger audit records."""

    op.drop_index(
        "ix_ledger_audits_wallet_id",
        table_name="ledger_audits",
    )
    op.drop_table("ledger_audits")
