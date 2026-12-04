"""add proof checkpoints table

Revision ID: 77852db62356
Revises: 91213ee20a1b
Create Date: 2026-12-03 21:43:49.406237

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '77852db62356'
down_revision: Union[str, Sequence[str], None] = '91213ee20a1b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "proof_checkpoints",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("wallet_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("first_transaction_id", sa.Uuid(), nullable=False),
        sa.Column("last_transaction_id", sa.Uuid(), nullable=False),
        sa.Column("first_transaction_hash", sa.String(length=64), nullable=False),
        sa.Column("last_transaction_hash", sa.String(length=64), nullable=False),
        sa.Column("transaction_count", sa.Integer(), nullable=False),
        sa.Column("canonical_payload", sa.Text(), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("signature", sa.String(length=256), nullable=False),
        sa.Column("public_key", sa.String(length=128), nullable=False),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column(
            "signing_algorithm",
            sa.String(length=32),
            server_default="Ed25519",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "sequence_number >= 1",
            name="ck_proof_checkpoints_sequence_positive",
        ),
        sa.CheckConstraint(
            "transaction_count >= 1",
            name="ck_proof_checkpoints_transaction_count_positive",
        ),
        sa.CheckConstraint(
            "length(first_transaction_hash) = 64",
            name="ck_proof_checkpoints_first_tx_hash_len",
        ),
        sa.CheckConstraint(
            "length(last_transaction_hash) = 64",
            name="ck_proof_checkpoints_last_tx_hash_len",
        ),
        sa.CheckConstraint(
            "length(payload_hash) = 64",
            name="ck_proof_checkpoints_payload_hash_len",
        ),
        sa.CheckConstraint(
            "signing_algorithm = 'Ed25519'",
            name="ck_proof_checkpoints_signing_algorithm",
        ),
        sa.ForeignKeyConstraint(
            ["first_transaction_id"],
            ["transactions.id"],
            name="fk_proof_checkpoints_first_transaction_id_transactions",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["last_transaction_id"],
            ["transactions.id"],
            name="fk_proof_checkpoints_last_transaction_id_transactions",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["wallet_id"],
            ["wallets.id"],
            name="fk_proof_checkpoints_wallet_id_wallets",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_proof_checkpoints"),
        sa.UniqueConstraint(
            "payload_hash",
            name="uq_proof_checkpoints_payload_hash",
        ),
        sa.UniqueConstraint(
            "wallet_id",
            "sequence_number",
            name="uq_proof_checkpoints_wallet_id_sequence_number",
        ),
    )
    op.create_index(
        "ix_proof_checkpoints_created_at",
        "proof_checkpoints",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_proof_checkpoints_wallet_created_at",
        "proof_checkpoints",
        ["wallet_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_proof_checkpoints_wallet_id",
        "proof_checkpoints",
        ["wallet_id"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_proof_checkpoints_wallet_id", table_name="proof_checkpoints")
    op.drop_index(
        "ix_proof_checkpoints_wallet_created_at",
        table_name="proof_checkpoints",
    )
    op.drop_index("ix_proof_checkpoints_created_at", table_name="proof_checkpoints")
    op.drop_table("proof_checkpoints")
