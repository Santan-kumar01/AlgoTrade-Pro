from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CheckpointPayload(BaseModel):
    """Canonical payload structure signed by the Ed25519 Proof-of-Trade key."""

    wallet_id: UUID
    sequence_number: int = Field(ge=1)
    first_transaction_id: UUID
    last_transaction_id: UUID
    first_transaction_hash: str = Field(min_length=64, max_length=64)
    last_transaction_hash: str = Field(min_length=64, max_length=64)
    transaction_count: int = Field(ge=1)
    created_at: datetime


class ProofCheckpointGenerateRequest(BaseModel):
    """Input parameters for generating a sequential wallet ledger checkpoint."""

    wallet_id: UUID
    sequence_number: int | None = Field(default=None, ge=1)


class ProofCheckpointCreate(BaseModel):
    """Internal validated record payload prior to ProofCheckpoint persistence."""

    wallet_id: UUID
    sequence_number: int = Field(ge=1)
    first_transaction_id: UUID
    last_transaction_id: UUID
    first_transaction_hash: str = Field(min_length=64, max_length=64)
    last_transaction_hash: str = Field(min_length=64, max_length=64)
    transaction_count: int = Field(ge=1)
    canonical_payload: str = Field(min_length=1)
    payload_hash: str = Field(min_length=64, max_length=64)
    signature: str = Field(min_length=1, max_length=256)
    public_key: str = Field(min_length=1, max_length=128)
    key_id: str = Field(min_length=1, max_length=64)
    signing_algorithm: Literal["Ed25519"] = "Ed25519"
    created_at: datetime


class ProofCheckpointResponse(BaseModel):
    """Public Proof-of-Trade checkpoint view (never exposes private key material)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    wallet_id: UUID
    sequence_number: int
    first_transaction_id: UUID
    last_transaction_id: UUID
    first_transaction_hash: str
    last_transaction_hash: str
    transaction_count: int
    canonical_payload: str
    payload_hash: str
    signature: str
    public_key: str
    key_id: str
    signing_algorithm: str
    created_at: datetime


class ProofCheckpointVerificationResponse(BaseModel):
    """Verification result for a persisted or reconstructed Proof-of-Trade checkpoint."""

    checkpoint_id: UUID
    wallet_id: UUID
    sequence_number: int
    is_valid: bool
    signature_valid: bool
    payload_hash_valid: bool
    ledger_chain_valid: bool | None = None
    reason: str | None = None


TamperFindingType = Literal[
    "MODIFIED_RECORD",
    "DELETED_OR_MISSING_RECORD",
    "REORDERED_RECORD",
    "BROKEN_HASH_CHAIN",
    "INVALID_SIGNATURE",
    "INVALID_PAYLOAD_HASH",
    "INCONSISTENT_CHECKPOINT",
    "SEQUENCE_GAP",
    "INVALID_CHECKPOINT_RANGE",
]


class TamperFinding(BaseModel):
    """Structured tamper-detection finding identifying affected records or checkpoints."""

    code: TamperFindingType
    message: str
    transaction_id: UUID | None = None
    checkpoint_id: UUID | None = None
    sequence_number: int | None = None


class TradeVerificationResponse(BaseModel):
    """Read-only cryptographic verification result for an individual trade record."""

    transaction_id: UUID
    wallet_id: UUID
    is_valid: bool
    hash_valid: bool
    chain_link_valid: bool
    chronological_order_valid: bool
    expected_hash: str | None = None
    actual_hash: str | None = None
    previous_hash: str | None = None
    checkpoint_id: UUID | None = None
    checkpoint_sequence_number: int | None = None
    checkpoint_valid: bool | None = None
    findings: list[TamperFinding] = Field(default_factory=list)
    reason: str | None = None


class LedgerVerificationResponse(BaseModel):
    """Read-only verification summary across a wallet's transaction ledger and checkpoints."""

    wallet_id: UUID
    is_valid: bool
    ledger_chain_valid: bool
    checkpoints_valid: bool
    transactions_checked: int = Field(ge=0)
    checkpoints_checked: int = Field(ge=0)
    latest_checkpoint_sequence: int | None = None
    findings: list[TamperFinding] = Field(default_factory=list)
    reason: str | None = None
