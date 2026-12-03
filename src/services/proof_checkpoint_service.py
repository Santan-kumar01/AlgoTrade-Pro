from datetime import datetime, timezone
import json
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import (
    CheckpointIntegrityError,
    DuplicateCheckpointError,
    EmptyCheckpointRangeError,
    InvalidCheckpointSequenceError,
    ProofOfTradeError,
    WalletNotFoundError,
)
from src.models.proof_checkpoint import ProofCheckpoint
from src.models.transaction import Transaction
from src.repositories.proof_checkpoint_repository import ProofCheckpointRepository
from src.repositories.trading_repository import TradingRepository
from src.repositories.wallet_repository import WalletRepository
from src.schemas.proof import (
    CheckpointPayload,
    ProofCheckpointCreate,
    ProofCheckpointVerificationResponse,
)
from src.services.ledger_integrity_service import GENESIS_HASH, LedgerIntegrityService
from src.services.proof_signing_service import ProofSigningService


class ProofCheckpointService:
    """Service for verifying ledger hash chains and generating signed checkpoints."""

    def __init__(
        self,
        checkpoint_repo: ProofCheckpointRepository | None = None,
        trading_repo: TradingRepository | None = None,
        wallet_repo: WalletRepository | None = None,
        signing_service: ProofSigningService | None = None,
    ) -> None:
        self._checkpoint_repo = checkpoint_repo or ProofCheckpointRepository()
        self._trading_repo = trading_repo or TradingRepository()
        self._wallet_repo = wallet_repo or WalletRepository()
        self._signing_service = signing_service or ProofSigningService()

    @staticmethod
    def _normalize_timestamp(value: datetime | None) -> datetime:
        dt = value or datetime.now(timezone.utc)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    @staticmethod
    def _select_checkpoint_slice(
        *,
        all_transactions: list[Transaction],
        latest_checkpoint: ProofCheckpoint | None,
    ) -> list[Transaction]:
        """Extract the verified contiguous transaction range for the next checkpoint."""
        if not all_transactions:
            raise EmptyCheckpointRangeError(
                "Wallet has no verified transactions to checkpoint."
            )

        if not LedgerIntegrityService.verify_chain(all_transactions):
            raise CheckpointIntegrityError(
                "Wallet transaction hash chain verification failed; cannot generate checkpoint."
            )

        if latest_checkpoint is None:
            if all_transactions[0].previous_hash != GENESIS_HASH:
                raise CheckpointIntegrityError(
                    "First transaction in wallet ledger does not link to genesis hash."
                )
            return all_transactions

        anchor_index: int | None = None
        for idx, tx in enumerate(all_transactions):
            if tx.id == latest_checkpoint.last_transaction_id:
                anchor_index = idx
                break

        if anchor_index is None:
            raise CheckpointIntegrityError(
                "Previous checkpoint anchor transaction is missing from wallet ledger."
            )

        anchor_tx = all_transactions[anchor_index]
        if anchor_tx.transaction_hash != latest_checkpoint.last_transaction_hash:
            raise CheckpointIntegrityError(
                "Previous checkpoint anchor hash does not match wallet ledger."
            )

        tx_slice = all_transactions[anchor_index + 1 :]
        if not tx_slice:
            raise EmptyCheckpointRangeError(
                "No new verified transactions are available since the latest checkpoint."
            )

        if tx_slice[0].previous_hash != latest_checkpoint.last_transaction_hash:
            raise CheckpointIntegrityError(
                "Next uncheckpointed transaction does not link to previous checkpoint hash."
            )

        return tx_slice

    async def generate_checkpoint(
        self,
        *,
        wallet_id: UUID,
        session: AsyncSession,
        sequence_number: int | None = None,
        created_at: datetime | None = None,
    ) -> ProofCheckpoint:
        """Verify wallet hash chain, sign canonical payload, and store next checkpoint."""
        if sequence_number is not None and sequence_number < 1:
            raise InvalidCheckpointSequenceError(
                "Checkpoint sequence number must be at least 1."
            )

        wallet = await self._wallet_repo.get_wallet_for_update(wallet_id, session)
        if wallet is None:
            raise WalletNotFoundError(wallet_id)

        latest_checkpoint = await self._checkpoint_repo.get_latest_for_wallet(
            wallet_id,
            session,
        )
        expected_sequence = (
            1 if latest_checkpoint is None else latest_checkpoint.sequence_number + 1
        )

        if sequence_number is not None:
            existing = await self._checkpoint_repo.get_by_wallet_and_sequence(
                wallet_id,
                sequence_number,
                session,
            )
            if existing is not None:
                raise DuplicateCheckpointError(
                    f"Checkpoint sequence {sequence_number} already exists for wallet {wallet_id}."
                )
            if sequence_number != expected_sequence:
                raise InvalidCheckpointSequenceError(
                    f"Expected sequential checkpoint {expected_sequence}, got {sequence_number}."
                )
        else:
            existing = await self._checkpoint_repo.get_by_wallet_and_sequence(
                wallet_id,
                expected_sequence,
                session,
            )
            if existing is not None:
                raise DuplicateCheckpointError(
                    f"Checkpoint sequence {expected_sequence} already exists for wallet {wallet_id}."
                )

        all_transactions = await self._trading_repo.get_transactions_for_wallet(
            wallet_id,
            session,
        )
        tx_slice = self._select_checkpoint_slice(
            all_transactions=all_transactions,
            latest_checkpoint=latest_checkpoint,
        )

        first_tx = tx_slice[0]
        last_tx = tx_slice[-1]
        if first_tx.transaction_hash is None or last_tx.transaction_hash is None:
            raise CheckpointIntegrityError(
                "Transactions covered by checkpoint must have non-null transaction hashes."
            )

        checkpoint_created_at = self._normalize_timestamp(created_at)
        payload = CheckpointPayload(
            wallet_id=wallet_id,
            sequence_number=expected_sequence,
            first_transaction_id=first_tx.id,
            last_transaction_id=last_tx.id,
            first_transaction_hash=first_tx.transaction_hash,
            last_transaction_hash=last_tx.transaction_hash,
            transaction_count=len(tx_slice),
            created_at=checkpoint_created_at,
        )

        signed = self._signing_service.sign_payload(payload)
        validated_record = ProofCheckpointCreate(
            wallet_id=wallet_id,
            sequence_number=expected_sequence,
            first_transaction_id=first_tx.id,
            last_transaction_id=last_tx.id,
            first_transaction_hash=first_tx.transaction_hash,
            last_transaction_hash=last_tx.transaction_hash,
            transaction_count=len(tx_slice),
            canonical_payload=signed.canonical_payload,
            payload_hash=signed.payload_hash,
            signature=signed.signature,
            public_key=signed.public_key,
            key_id=signed.key_id,
            signing_algorithm="Ed25519",
            created_at=checkpoint_created_at,
        )

        checkpoint = ProofCheckpoint(
            id=uuid4(),
            wallet_id=validated_record.wallet_id,
            sequence_number=validated_record.sequence_number,
            first_transaction_id=validated_record.first_transaction_id,
            last_transaction_id=validated_record.last_transaction_id,
            first_transaction_hash=validated_record.first_transaction_hash,
            last_transaction_hash=validated_record.last_transaction_hash,
            transaction_count=validated_record.transaction_count,
            canonical_payload=validated_record.canonical_payload,
            payload_hash=validated_record.payload_hash,
            signature=validated_record.signature,
            public_key=validated_record.public_key,
            key_id=validated_record.key_id,
            signing_algorithm=validated_record.signing_algorithm,
            created_at=validated_record.created_at,
        )

        try:
            return await self._checkpoint_repo.create(checkpoint, session)
        except IntegrityError as exc:
            raise DuplicateCheckpointError(
                f"Checkpoint sequence {expected_sequence} already exists for wallet {wallet_id}."
            ) from exc

    async def verify_checkpoint(
        self,
        *,
        checkpoint_id: UUID,
        session: AsyncSession,
        verify_ledger: bool = True,
    ) -> ProofCheckpointVerificationResponse:
        """Verify stored checkpoint cryptographic signature and optional wallet ledger integrity."""
        checkpoint = await self._checkpoint_repo.get_by_id(checkpoint_id, session)
        if checkpoint is None:
            raise ProofOfTradeError(
                f"Checkpoint {checkpoint_id} was not found.",
                error_code="CHECKPOINT_NOT_FOUND",
            )

        actual_hash = self._signing_service.hash_payload(checkpoint.canonical_payload)
        payload_hash_valid = actual_hash == checkpoint.payload_hash
        signature_valid = self._signing_service.verify_signature(
            canonical_payload=checkpoint.canonical_payload,
            signature=checkpoint.signature,
            public_key=checkpoint.public_key,
            expected_payload_hash=checkpoint.payload_hash,
        )

        metadata_consistent = self._check_payload_matches_checkpoint(checkpoint)
        ledger_chain_valid: bool | None = None
        reason: str | None = None

        if not payload_hash_valid:
            reason = "Checkpoint canonical payload hash mismatch."
        elif not signature_valid:
            reason = "Checkpoint Ed25519 signature verification failed."
        elif not metadata_consistent:
            reason = "Checkpoint canonical payload does not match stored range metadata."

        if verify_ledger:
            transactions = await self._trading_repo.get_transactions_for_wallet(
                checkpoint.wallet_id,
                session,
            )
            chain_ok = bool(transactions) and LedgerIntegrityService.verify_chain(
                transactions
            )
            range_ok = chain_ok and self._verify_slice_in_ledger(
                checkpoint=checkpoint,
                transactions=transactions,
            )
            ledger_chain_valid = range_ok
            if not range_ok and reason is None:
                reason = "Wallet ledger hash chain or transaction range verification failed."

        is_valid = (
            payload_hash_valid
            and signature_valid
            and metadata_consistent
            and (ledger_chain_valid is not False)
        )

        return ProofCheckpointVerificationResponse(
            checkpoint_id=checkpoint.id,
            wallet_id=checkpoint.wallet_id,
            sequence_number=checkpoint.sequence_number,
            is_valid=is_valid,
            signature_valid=signature_valid,
            payload_hash_valid=payload_hash_valid,
            ledger_chain_valid=ledger_chain_valid,
            reason=reason,
        )

    @staticmethod
    def _check_payload_matches_checkpoint(checkpoint: ProofCheckpoint) -> bool:
        try:
            decoded = json.loads(checkpoint.canonical_payload)
        except json.JSONDecodeError:
            return False

        return (
            decoded.get("wallet_id") == str(checkpoint.wallet_id)
            and decoded.get("sequence_number") == checkpoint.sequence_number
            and decoded.get("first_transaction_id") == str(checkpoint.first_transaction_id)
            and decoded.get("last_transaction_id") == str(checkpoint.last_transaction_id)
            and decoded.get("first_transaction_hash") == checkpoint.first_transaction_hash
            and decoded.get("last_transaction_hash") == checkpoint.last_transaction_hash
            and decoded.get("transaction_count") == checkpoint.transaction_count
        )

    @staticmethod
    def _verify_slice_in_ledger(
        *,
        checkpoint: ProofCheckpoint,
        transactions: list[Transaction],
    ) -> bool:
        first_idx: int | None = None
        last_idx: int | None = None
        for idx, tx in enumerate(transactions):
            if tx.id == checkpoint.first_transaction_id:
                first_idx = idx
            if tx.id == checkpoint.last_transaction_id:
                last_idx = idx

        if first_idx is None or last_idx is None or last_idx < first_idx:
            return False

        first_tx = transactions[first_idx]
        last_tx = transactions[last_idx]
        if (
            first_tx.transaction_hash != checkpoint.first_transaction_hash
            or last_tx.transaction_hash != checkpoint.last_transaction_hash
        ):
            return False

        return (last_idx - first_idx + 1) == checkpoint.transaction_count

