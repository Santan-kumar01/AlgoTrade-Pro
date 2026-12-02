"""Add and backfill cryptographic transaction hash chains."""

import hashlib
import json
from decimal import Decimal
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "d75f559d8352"
down_revision: Union[str, Sequence[str], None] = "85cfc3538a48"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

GENESIS_HASH = "0" * 64


def _calculate_hash(row, previous_hash: str) -> str:
    payload = {
        "id": str(row.id),
        "wallet_id": str(row.wallet_id),
        "asset_id": str(row.asset_id),
        "transaction_type": row.transaction_type,
        "quantity": format(Decimal(row.quantity), "f"),
        "price": format(Decimal(row.price), "f"),
        "total_amount": format(Decimal(row.total_amount), "f"),
        "created_at": row.created_at.isoformat(),
        "previous_hash": previous_hash,
    }
    canonical_payload = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()


def upgrade() -> None:
    connection = op.get_bind()

    op.add_column(
        "transactions",
        sa.Column("previous_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "transactions",
        sa.Column("transaction_hash", sa.String(length=64), nullable=True),
    )

    rows = connection.execute(
        sa.text("""
            SELECT id, wallet_id, asset_id, transaction_type,
                   quantity, price, total_amount, created_at
            FROM transactions
            ORDER BY wallet_id, created_at, id
        """)
    ).all()

    trigger_exists = connection.execute(
        sa.text("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_trigger
                WHERE tgrelid = 'transactions'::regclass
                  AND tgname = 'trg_transactions_immutable'
                  AND NOT tgisinternal
            )
        """)
    ).scalar_one()

    if rows and trigger_exists:
        raise RuntimeError(
            "Historical transaction backfill cannot proceed because "
            "the immutable ledger trigger is already installed. "
            "No trigger bypass or mutation was attempted."
        )

    previous_hashes: dict[str, str] = {}

    for row in rows:
        wallet_key = str(row.wallet_id)
        previous_hash = previous_hashes.get(wallet_key, GENESIS_HASH)
        transaction_hash = _calculate_hash(row, previous_hash)

        connection.execute(
            sa.text("""
                UPDATE transactions
                SET previous_hash = :previous_hash,
                    transaction_hash = :transaction_hash
                WHERE id = :transaction_id
            """),
            {
                "previous_hash": previous_hash,
                "transaction_hash": transaction_hash,
                "transaction_id": row.id,
            },
        )

        previous_hashes[wallet_key] = transaction_hash

    op.alter_column(
        "transactions",
        "previous_hash",
        existing_type=sa.String(length=64),
        nullable=False,
    )
    op.alter_column(
        "transactions",
        "transaction_hash",
        existing_type=sa.String(length=64),
        nullable=False,
    )

    op.create_unique_constraint(
        op.f("uq_transactions_transaction_hash"),
        "transactions",
        ["transaction_hash"],
    )

    op.execute("""
        CREATE OR REPLACE FUNCTION prevent_transaction_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION
                'Transaction ledger is immutable: % operations are not allowed',
                TG_OP
                USING ERRCODE = '55000';
        END;
        $$ LANGUAGE plpgsql;
    """)

    op.execute("""
        CREATE TRIGGER trg_transactions_immutable
        BEFORE UPDATE OR DELETE ON transactions
        FOR EACH ROW
        EXECUTE FUNCTION prevent_transaction_mutation();
    """)


def downgrade() -> None:
    op.execute("""
        DROP TRIGGER IF EXISTS trg_transactions_immutable
        ON transactions;
    """)
    op.execute("""
        DROP FUNCTION IF EXISTS prevent_transaction_mutation();
    """)
    op.drop_constraint(
        op.f("uq_transactions_transaction_hash"),
        "transactions",
        type_="unique",
    )
    op.drop_column("transactions", "transaction_hash")
    op.drop_column("transactions", "previous_hash")
