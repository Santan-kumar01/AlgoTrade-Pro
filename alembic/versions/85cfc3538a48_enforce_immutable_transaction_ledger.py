"""enforce immutable transaction ledger

Revision ID: 85cfc3538a48
Revises: 73a021bbe1b3
Create Date: 2026-12-02 00:21:12.607844

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '85cfc3538a48'
down_revision: Union[str, Sequence[str], None] = '73a021bbe1b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Prevent updates and deletes on the transaction ledger."""
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_transaction_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION
                'Transaction ledger is immutable: % operations are not allowed',
                TG_OP
                USING ERRCODE = '55000';
        END;
        $$ LANGUAGE plpgsql;
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_transactions_immutable
        BEFORE UPDATE OR DELETE ON transactions
        FOR EACH ROW
        EXECUTE FUNCTION prevent_transaction_mutation();
        """
    )


def downgrade() -> None:
    """Remove transaction immutability protection."""
    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_transactions_immutable
        ON transactions;
        """
    )

    op.execute(
        """
        DROP FUNCTION IF EXISTS prevent_transaction_mutation();
        """
    )
