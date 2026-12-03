from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class ProofCheckpoint(Base):
    """Cryptographically signed, append-only Proof-of-Trade ledger checkpoint."""

    __tablename__ = "proof_checkpoints"
    __table_args__ = (
        UniqueConstraint(
            "wallet_id",
            "sequence_number",
            name="uq_proof_checkpoints_wallet_id_sequence_number",
        ),
        CheckConstraint(
            "sequence_number >= 1",
            name="ck_proof_checkpoints_sequence_positive",
        ),
        CheckConstraint(
            "transaction_count >= 1",
            name="ck_proof_checkpoints_transaction_count_positive",
        ),
        CheckConstraint(
            "length(first_transaction_hash) = 64",
            name="ck_proof_checkpoints_first_tx_hash_len",
        ),
        CheckConstraint(
            "length(last_transaction_hash) = 64",
            name="ck_proof_checkpoints_last_tx_hash_len",
        ),
        CheckConstraint(
            "length(payload_hash) = 64",
            name="ck_proof_checkpoints_payload_hash_len",
        ),
        CheckConstraint(
            "signing_algorithm = 'Ed25519'",
            name="ck_proof_checkpoints_signing_algorithm",
        ),
        Index(
            "ix_proof_checkpoints_wallet_created_at",
            "wallet_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    wallet_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    sequence_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    first_transaction_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("transactions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    last_transaction_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("transactions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    first_transaction_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    last_transaction_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    transaction_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    canonical_payload: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    payload_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
    )
    signature: Mapped[str] = mapped_column(
        String(256),
        nullable=False,
    )
    public_key: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
    )
    key_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    signing_algorithm: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="Ed25519",
        server_default="Ed25519",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        index=True,
    )

    def __repr__(self) -> str:
        return (
            f"ProofCheckpoint(id={self.id!r}, wallet_id={self.wallet_id!r}, "
            f"sequence_number={self.sequence_number!r}, "
            f"transaction_count={self.transaction_count!r}, "
            f"key_id={self.key_id!r})"
        )
