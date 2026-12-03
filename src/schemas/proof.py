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
