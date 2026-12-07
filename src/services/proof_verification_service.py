from dataclasses import dataclass
from datetime import datetime, timezone
import hmac
import json
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import TransactionNotFoundError
from src.models.proof_checkpoint import ProofCheckpoint
from src.models.transaction import Transaction
from src.repositories.proof_checkpoint_repository import ProofCheckpointRepository
from src.repositories.trading_repository import TradingRepository
from src.schemas.proof import (
    LedgerVerificationResponse,
    TamperFinding,
    TradeVerificationResponse,
)
from src.services.ledger_integrity_service import GENESIS_HASH, LedgerIntegrityService
from src.services.proof_signing_service import ProofSigningService


def _is_lower_hex_64(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


def _normalize_utc_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass
class _TransactionInspection:
    expected_hash: str | None
    hash_valid: bool
    link_valid: bool
    chronological_order_valid: bool


@dataclass
class _CheckpointInspection:
    checkpoint: ProofCheckpoint
    is_valid: bool
    covered_transaction_ids: set[UUID]


@dataclass
class _LedgerAnalysis:
    transactions_by_id: dict[UUID, Transaction]
    tx_inspections: dict[UUID, _TransactionInspection]
    checkpoint_inspections: dict[UUID, _CheckpointInspection]
    ledger_chain_valid: bool
    checkpoints_valid: bool
    findings: list[TamperFinding]


class ProofVerificationService:
    """Read-only Proof-of-Trade verification and tamper-detection service."""

    _CHECKPOINT_PAGE_SIZE = 100

    def __init__(
        self,
        trading_repo: TradingRepository | None = None,
        checkpoint_repo: ProofCheckpointRepository | None = None,
        signing_service: ProofSigningService | None = None,
    ) -> None:
        self._trading_repo = trading_repo or TradingRepository()
        self._checkpoint_repo = checkpoint_repo or ProofCheckpointRepository()
        self._signing_service = signing_service or ProofSigningService()

    async def _list_all_checkpoints(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> list[ProofCheckpoint]:
        """Load all wallet checkpoints in ascending sequence order via pagination."""
        checkpoints: list[ProofCheckpoint] = []
        offset = 0
        while True:
            batch = await self._checkpoint_repo.list_for_wallet(
                wallet_id,
                session,
                limit=self._CHECKPOINT_PAGE_SIZE,
                offset=offset,
            )
            if not batch:
                break
            checkpoints.extend(batch)
            if len(batch) < self._CHECKPOINT_PAGE_SIZE:
                break
            offset += len(batch)
        return checkpoints

    def _analyze_ledger(
        self,
        *,
        wallet_id: UUID,
        transactions: list[Transaction],
        checkpoints: list[ProofCheckpoint],
    ) -> _LedgerAnalysis:
        findings: list[TamperFinding] = []
        transactions_by_id: dict[UUID, Transaction] = {tx.id: tx for tx in transactions}
        chron_index: dict[UUID, int] = {tx.id: idx for idx, tx in enumerate(transactions)}

        tx_inspections: dict[UUID, _TransactionInspection] = {}
        by_tx_hash: dict[str, list[Transaction]] = {}
        by_prev_hash: dict[str, list[Transaction]] = {}

        # 1. Validate individual transaction hashes and structural hash fields.
        for tx in transactions:
            prev_valid = _is_lower_hex_64(tx.previous_hash)
            curr_valid = _is_lower_hex_64(tx.transaction_hash)
            expected_hash: str | None = None
            hash_valid = False

            if prev_valid:
                try:
                    expected_hash = LedgerIntegrityService.calculate_hash(
                        tx,
                        tx.previous_hash,
                    )
                except (TypeError, ValueError, AttributeError):
                    expected_hash = None

            if (
                tx.wallet_id == wallet_id
                and prev_valid
                and curr_valid
                and expected_hash is not None
                and hmac.compare_digest(expected_hash, tx.transaction_hash)
            ):
                hash_valid = True
            else:
                findings.append(
                    TamperFinding(
                        code="MODIFIED_RECORD",
                        message=(
                            f"Transaction {tx.id} hash mismatch or malformed integrity fields."
                        ),
                        transaction_id=tx.id,
                    )
                )

            if curr_valid:
                by_tx_hash.setdefault(tx.transaction_hash, []).append(tx)
            if prev_valid:
                by_prev_hash.setdefault(tx.previous_hash, []).append(tx)

            tx_inspections[tx.id] = _TransactionInspection(
                expected_hash=expected_hash,
                hash_valid=hash_valid,
                link_valid=True,
                chronological_order_valid=True,
            )

        # 2. Detect duplicate transaction hashes or forked previous_hash links.
        for tx_hash, dupes in by_tx_hash.items():
            if len(dupes) > 1:
                for tx in dupes:
                    tx_inspections[tx.id].link_valid = False
                    findings.append(
                        TamperFinding(
                            code="BROKEN_HASH_CHAIN",
                            message=(
                                f"Duplicate transaction hash {tx_hash} detected at transaction {tx.id}."
                            ),
                            transaction_id=tx.id,
                        )
                    )

        for prev_hash, children in by_prev_hash.items():
            if len(children) > 1:
                for tx in children:
                    tx_inspections[tx.id].link_valid = False
                    findings.append(
                        TamperFinding(
                            code="BROKEN_HASH_CHAIN",
                            message=(
                                f"Forked hash chain: multiple transactions link to previous_hash {prev_hash}."
                            ),
                            transaction_id=tx.id,
                        )
                    )

        # 3. Detect missing/deleted predecessors (where persisted previous_hash has no source).
        for tx in transactions:
            if not _is_lower_hex_64(tx.previous_hash):
                tx_inspections[tx.id].link_valid = False
                continue
            if tx.previous_hash == GENESIS_HASH:
                continue
            if tx.previous_hash not in by_tx_hash:
                tx_inspections[tx.id].link_valid = False
                findings.append(
                    TamperFinding(
                        code="DELETED_OR_MISSING_RECORD",
                        message=(
                            f"Transaction {tx.id} references missing predecessor hash {tx.previous_hash}."
                        ),
                        transaction_id=tx.id,
                    )
                )

        # 4. Walk unique cryptographic chain starting at GENESIS_HASH and compare order.
        chain_order: list[Transaction] = []
        reachable_ids: set[UUID] = set()
        genesis_children = by_prev_hash.get(GENESIS_HASH, [])
        if len(genesis_children) == 1:
            current: Transaction | None = genesis_children[0]
            while current is not None and current.id not in reachable_ids:
                reachable_ids.add(current.id)
                chain_order.append(current)
                next_candidates = by_prev_hash.get(current.transaction_hash, [])
                if len(next_candidates) == 1 and _is_lower_hex_64(current.transaction_hash):
                    current = next_candidates[0]
                else:
                    current = None

        # Any transaction not reachable from genesis has a broken/disconnected ancestor chain.
        for tx in transactions:
            if tx.id not in reachable_ids:
                tx_inspections[tx.id].link_valid = False
                # Only emit BROKEN_HASH_CHAIN if we didn't already log its exact missing predecessor/fork.
                already_flagged = any(
                    f.transaction_id == tx.id
                    and f.code in {"DELETED_OR_MISSING_RECORD", "BROKEN_HASH_CHAIN", "MODIFIED_RECORD"}
                    for f in findings
                )
                if not already_flagged:
                    findings.append(
                        TamperFinding(
                            code="BROKEN_HASH_CHAIN",
                            message=(
                                f"Transaction {tx.id} is disconnected from the wallet genesis hash chain."
                            ),
                            transaction_id=tx.id,
                        )
                    )

        # Check adjacent parent -> child ordering against DB chronological order & timestamps.
        for tx in transactions:
            if not _is_lower_hex_64(tx.previous_hash) or tx.previous_hash == GENESIS_HASH:
                continue
            parents = by_tx_hash.get(tx.previous_hash, [])
            if len(parents) == 1:
                parent = parents[0]
                parent_idx = chron_index[parent.id]
                child_idx = chron_index[tx.id]
                parent_ts = _normalize_utc_datetime(parent.created_at)
                child_ts = _normalize_utc_datetime(tx.created_at)
                if child_idx < parent_idx or (
                    parent_ts is not None
                    and child_ts is not None
                    and child_ts < parent_ts
                ):
                    tx_inspections[tx.id].chronological_order_valid = False
                    findings.append(
                        TamperFinding(
                            code="REORDERED_RECORD",
                            message=(
                                f"Transaction {tx.id} precedes its hash-chain predecessor {parent.id}."
                            ),
                            transaction_id=tx.id,
                        )
                    )

        if len(chain_order) == len(transactions) and [
            tx.id for tx in chain_order
        ] != [tx.id for tx in transactions]:
            for idx, (chain_tx, chron_tx) in enumerate(zip(chain_order, transactions)):
                if chain_tx.id != chron_tx.id:
                    already_reordered = any(
                        f.transaction_id == chron_tx.id and f.code == "REORDERED_RECORD"
                        for f in findings
                    )
                    tx_inspections[chron_tx.id].chronological_order_valid = False
                    if not already_reordered:
                        findings.append(
                            TamperFinding(
                                code="REORDERED_RECORD",
                                message=(
                                    f"Transaction {chron_tx.id} at chronological position {idx} "
                                    f"does not match hash-chain position (expected {chain_tx.id})."
                                ),
                                transaction_id=chron_tx.id,
                            )
                        )

        ledger_chain_valid = (
            all(
                insp.hash_valid and insp.link_valid and insp.chronological_order_valid
                for insp in tx_inspections.values()
            )
            and len(reachable_ids) == len(transactions)
        )

        # 5. Inspect all checkpoints, signatures, payloads, ranges, and cross-checkpoint continuity.
        checkpoint_inspections: dict[UUID, _CheckpointInspection] = {}
        sorted_checkpoints = sorted(
            checkpoints,
            key=lambda cp: (cp.sequence_number, cp.id),
        )
        expected_sequence = 1
        previous_valid_cp: ProofCheckpoint | None = None

        for cp in sorted_checkpoints:
            cp_findings: list[TamperFinding] = []
            covered_ids: set[UUID] = set()

            # Sequence continuity checks
            if cp.sequence_number != expected_sequence:
                if cp.sequence_number < expected_sequence:
                    cp_findings.append(
                        TamperFinding(
                            code="INCONSISTENT_CHECKPOINT",
                            message=(
                                f"Duplicate or out-of-order checkpoint sequence {cp.sequence_number}."
                            ),
                            checkpoint_id=cp.id,
                            sequence_number=cp.sequence_number,
                        )
                    )
                else:
                    cp_findings.append(
                        TamperFinding(
                            code="SEQUENCE_GAP",
                            message=(
                                f"Missing checkpoint sequence(s) before sequence {cp.sequence_number} "
                                f"(expected {expected_sequence})."
                            ),
                            checkpoint_id=cp.id,
                            sequence_number=cp.sequence_number,
                        )
                    )
                expected_sequence = max(expected_sequence, cp.sequence_number) + 1
            else:
                expected_sequence += 1

            # Payload hash and signature checks
            actual_payload_hash = self._signing_service.hash_payload(cp.canonical_payload)
            payload_hash_valid = hmac.compare_digest(actual_payload_hash, cp.payload_hash)
            if not payload_hash_valid:
                cp_findings.append(
                    TamperFinding(
                        code="INVALID_PAYLOAD_HASH",
                        message=(
                            f"Checkpoint {cp.id} (sequence {cp.sequence_number}) payload hash mismatch."
                        ),
                        checkpoint_id=cp.id,
                        sequence_number=cp.sequence_number,
                    )
                )

            signature_valid = self._signing_service.verify_signature(
                canonical_payload=cp.canonical_payload,
                signature=cp.signature,
                public_key=cp.public_key,
            )
            if not signature_valid:
                cp_findings.append(
                    TamperFinding(
                        code="INVALID_SIGNATURE",
                        message=(
                            f"Checkpoint {cp.id} (sequence {cp.sequence_number}) has an invalid Ed25519 signature."
                        ),
                        checkpoint_id=cp.id,
                        sequence_number=cp.sequence_number,
                    )
                )

            # Canonical payload field consistency check
            if not self._canonical_payload_matches(cp):
                cp_findings.append(
                    TamperFinding(
                        code="INCONSISTENT_CHECKPOINT",
                        message=(
                            f"Checkpoint {cp.id} (sequence {cp.sequence_number}) canonical payload "
                            f"does not match stored checkpoint metadata."
                        ),
                        checkpoint_id=cp.id,
                        sequence_number=cp.sequence_number,
                    )
                )

            # Transaction range & deleted-record checks against ledger
            first_tx = transactions_by_id.get(cp.first_transaction_id)
            last_tx = transactions_by_id.get(cp.last_transaction_id)

            if first_tx is None or last_tx is None:
                missing_id = (
                    cp.first_transaction_id if first_tx is None else cp.last_transaction_id
                )
                cp_findings.append(
                    TamperFinding(
                        code="DELETED_OR_MISSING_RECORD",
                        message=(
                            f"Checkpoint {cp.id} (sequence {cp.sequence_number}) references "
                            f"missing transaction {missing_id}."
                        ),
                        transaction_id=missing_id,
                        checkpoint_id=cp.id,
                        sequence_number=cp.sequence_number,
                    )
                )
            else:
                if first_tx.transaction_hash != cp.first_transaction_hash:
                    cp_findings.append(
                        TamperFinding(
                            code="INCONSISTENT_CHECKPOINT",
                            message=(
                                f"Checkpoint {cp.id} first_transaction_hash does not match "
                                f"transaction {first_tx.id}."
                            ),
                            transaction_id=first_tx.id,
                            checkpoint_id=cp.id,
                            sequence_number=cp.sequence_number,
                        )
                    )
                if last_tx.transaction_hash != cp.last_transaction_hash:
                    cp_findings.append(
                        TamperFinding(
                            code="INCONSISTENT_CHECKPOINT",
                            message=(
                                f"Checkpoint {cp.id} last_transaction_hash does not match "
                                f"transaction {last_tx.id}."
                            ),
                            transaction_id=last_tx.id,
                            checkpoint_id=cp.id,
                            sequence_number=cp.sequence_number,
                        )
                    )

                first_idx = chron_index[first_tx.id]
                last_idx = chron_index[last_tx.id]
                if last_idx < first_idx:
                    cp_findings.append(
                        TamperFinding(
                            code="REORDERED_RECORD",
                            message=(
                                f"Checkpoint {cp.id} anchor transactions are reversed in ledger order."
                            ),
                            transaction_id=first_tx.id,
                            checkpoint_id=cp.id,
                            sequence_number=cp.sequence_number,
                        )
                    )
                else:
                    span_slice = transactions[first_idx : last_idx + 1]
                    covered_ids = {item.id for item in span_slice}
                    if len(span_slice) < cp.transaction_count:
                        cp_findings.append(
                            TamperFinding(
                                code="DELETED_OR_MISSING_RECORD",
                                message=(
                                    f"Checkpoint {cp.id} (sequence {cp.sequence_number}) expects "
                                    f"{cp.transaction_count} transactions, found {len(span_slice)}."
                                ),
                                checkpoint_id=cp.id,
                                sequence_number=cp.sequence_number,
                            )
                        )
                    elif len(span_slice) > cp.transaction_count:
                        cp_findings.append(
                            TamperFinding(
                                code="INVALID_CHECKPOINT_RANGE",
                                message=(
                                    f"Checkpoint {cp.id} (sequence {cp.sequence_number}) spans "
                                    f"{len(span_slice)} transactions instead of {cp.transaction_count}."
                                ),
                                checkpoint_id=cp.id,
                                sequence_number=cp.sequence_number,
                            )
                        )

                    # Also verify internal chain path connects first_tx -> last_tx cleanly
                    if not self._chain_slice_contiguous(
                        first_tx=first_tx,
                        last_tx=last_tx,
                        expected_count=cp.transaction_count,
                        by_prev_hash=by_prev_hash,
                    ):
                        already_range_flagged = any(
                            f.code in {"DELETED_OR_MISSING_RECORD", "INVALID_CHECKPOINT_RANGE"}
                            for f in cp_findings
                        )
                        if not already_range_flagged:
                            cp_findings.append(
                                TamperFinding(
                                    code="INVALID_CHECKPOINT_RANGE",
                                    message=(
                                        f"Checkpoint {cp.id} (sequence {cp.sequence_number}) hash chain "
                                        f"is not contiguous across {cp.transaction_count} transactions."
                                    ),
                                    checkpoint_id=cp.id,
                                    sequence_number=cp.sequence_number,
                                )
                            )

                # Cross-checkpoint anchor continuity check
                if cp.sequence_number == 1 and previous_valid_cp is None:
                    if first_tx.previous_hash != GENESIS_HASH:
                        cp_findings.append(
                            TamperFinding(
                                code="INCONSISTENT_CHECKPOINT",
                                message=(
                                    f"Checkpoint {cp.id} (sequence 1) does not start at genesis hash."
                                ),
                                transaction_id=first_tx.id,
                                checkpoint_id=cp.id,
                                sequence_number=cp.sequence_number,
                            )
                        )
                elif previous_valid_cp is not None and cp.sequence_number == previous_valid_cp.sequence_number + 1:
                    prev_last_idx = chron_index.get(previous_valid_cp.last_transaction_id)
                    if (
                        first_tx.previous_hash != previous_valid_cp.last_transaction_hash
                        or (prev_last_idx is not None and first_idx != prev_last_idx + 1)
                    ):
                        cp_findings.append(
                            TamperFinding(
                                code="INCONSISTENT_CHECKPOINT",
                                message=(
                                    f"Checkpoint {cp.id} (sequence {cp.sequence_number}) does not "
                                    f"continue cleanly from checkpoint sequence {previous_valid_cp.sequence_number}."
                                ),
                                transaction_id=first_tx.id,
                                checkpoint_id=cp.id,
                                sequence_number=cp.sequence_number,
                            )
                        )

            findings.extend(cp_findings)
            checkpoint_inspections[cp.id] = _CheckpointInspection(
                checkpoint=cp,
                is_valid=len(cp_findings) == 0,
                covered_transaction_ids=covered_ids,
            )
            previous_valid_cp = cp

        checkpoints_valid = all(insp.is_valid for insp in checkpoint_inspections.values())
        return _LedgerAnalysis(
            transactions_by_id=transactions_by_id,
            tx_inspections=tx_inspections,
            checkpoint_inspections=checkpoint_inspections,
            ledger_chain_valid=ledger_chain_valid,
            checkpoints_valid=checkpoints_valid,
            findings=findings,
        )

    @staticmethod
    def _canonical_payload_matches(checkpoint: ProofCheckpoint) -> bool:
        try:
            decoded = json.loads(checkpoint.canonical_payload)
        except json.JSONDecodeError:
            return False

        if not isinstance(decoded, dict):
            return False

        matches_core = (
            decoded.get("wallet_id") == str(checkpoint.wallet_id)
            and decoded.get("sequence_number") == checkpoint.sequence_number
            and decoded.get("first_transaction_id") == str(checkpoint.first_transaction_id)
            and decoded.get("last_transaction_id") == str(checkpoint.last_transaction_id)
            and decoded.get("first_transaction_hash") == checkpoint.first_transaction_hash
            and decoded.get("last_transaction_hash") == checkpoint.last_transaction_hash
            and decoded.get("transaction_count") == checkpoint.transaction_count
        )
        if not matches_core:
            return False

        payload_created_at = decoded.get("created_at")
        if payload_created_at is None or checkpoint.created_at is None:
            return False

        try:
            parsed_payload_dt = datetime.fromisoformat(str(payload_created_at))
        except ValueError:
            return False

        return _normalize_utc_datetime(parsed_payload_dt) == _normalize_utc_datetime(
            checkpoint.created_at
        )

    @staticmethod
    def _chain_slice_contiguous(
        *,
        first_tx: Transaction,
        last_tx: Transaction,
        expected_count: int,
        by_prev_hash: dict[str, list[Transaction]],
    ) -> bool:
        visited: set[UUID] = set()
        current: Transaction | None = first_tx
        steps = 0
        while current is not None and current.id not in visited and steps < expected_count:
            visited.add(current.id)
            steps += 1
            if current.id == last_tx.id:
                return steps == expected_count
            next_candidates = by_prev_hash.get(current.transaction_hash, [])
            if len(next_candidates) == 1:
                current = next_candidates[0]
            else:
                return False
        return False

    async def verify_trade(
        self,
        *,
        transaction_id: UUID,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> TradeVerificationResponse:
        """Verify an individual trade record against its hash, chain linkage, order, and checkpoint."""
        transactions = await self._trading_repo.get_transactions_for_wallet(
            wallet_id,
            session,
        )
        target_tx = next((tx for tx in transactions if tx.id == transaction_id), None)
        if target_tx is None:
            raise TransactionNotFoundError(transaction_id)

        checkpoints = await self._list_all_checkpoints(wallet_id, session)
        analysis = self._analyze_ledger(
            wallet_id=wallet_id,
            transactions=transactions,
            checkpoints=checkpoints,
        )
        tx_insp = analysis.tx_inspections[target_tx.id]

        # Locate covering checkpoint (if any).
        covering_cp_insp: _CheckpointInspection | None = None
        for cp_insp in analysis.checkpoint_inspections.values():
            cp = cp_insp.checkpoint
            if (
                target_tx.id in cp_insp.covered_transaction_ids
                or cp.first_transaction_id == target_tx.id
                or cp.last_transaction_id == target_tx.id
            ):
                covering_cp_insp = cp_insp
                break

        relevant_findings = [
            finding
            for finding in analysis.findings
            if finding.transaction_id == target_tx.id
            or (
                covering_cp_insp is not None
                and finding.checkpoint_id == covering_cp_insp.checkpoint.id
            )
        ]

        checkpoint_valid = (
            covering_cp_insp.is_valid if covering_cp_insp is not None else None
        )
        is_valid = (
            tx_insp.hash_valid
            and tx_insp.link_valid
            and tx_insp.chronological_order_valid
            and (checkpoint_valid is not False)
        )
        reason = relevant_findings[0].message if relevant_findings else None

        return TradeVerificationResponse(
            transaction_id=target_tx.id,
            wallet_id=wallet_id,
            is_valid=is_valid,
            hash_valid=tx_insp.hash_valid,
            chain_link_valid=tx_insp.link_valid,
            chronological_order_valid=tx_insp.chronological_order_valid,
            expected_hash=tx_insp.expected_hash,
            actual_hash=target_tx.transaction_hash,
            previous_hash=target_tx.previous_hash,
            checkpoint_id=(
                covering_cp_insp.checkpoint.id if covering_cp_insp is not None else None
            ),
            checkpoint_sequence_number=(
                covering_cp_insp.checkpoint.sequence_number
                if covering_cp_insp is not None
                else None
            ),
            checkpoint_valid=checkpoint_valid,
            findings=relevant_findings,
            reason=reason,
        )

    async def verify_ledger(
        self,
        *,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> LedgerVerificationResponse:
        """Verify complete wallet transaction hash chain and all sequential checkpoints."""
        transactions = await self._trading_repo.get_transactions_for_wallet(
            wallet_id,
            session,
        )
        checkpoints = await self._list_all_checkpoints(wallet_id, session)
        analysis = self._analyze_ledger(
            wallet_id=wallet_id,
            transactions=transactions,
            checkpoints=checkpoints,
        )

        is_valid = (
            analysis.ledger_chain_valid
            and analysis.checkpoints_valid
            and len(analysis.findings) == 0
        )
        latest_sequence = (
            max(cp.sequence_number for cp in checkpoints) if checkpoints else None
        )
        reason = analysis.findings[0].message if analysis.findings else None

        return LedgerVerificationResponse(
            wallet_id=wallet_id,
            is_valid=is_valid,
            ledger_chain_valid=analysis.ledger_chain_valid,
            checkpoints_valid=analysis.checkpoints_valid,
            transactions_checked=len(transactions),
            checkpoints_checked=len(checkpoints),
            latest_checkpoint_sequence=latest_sequence,
            findings=analysis.findings,
            reason=reason,
        )
