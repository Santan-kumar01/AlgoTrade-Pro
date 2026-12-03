from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from src.core.config import Settings
from src.core.exceptions import (
    CheckpointIntegrityError,
    DuplicateCheckpointError,
    EmptyCheckpointRangeError,
    InvalidCheckpointSequenceError,
    WalletNotFoundError,
)
from src.models.proof_checkpoint import ProofCheckpoint
from src.models.transaction import Transaction
from src.models.wallet import Wallet
from src.services.ledger_integrity_service import GENESIS_HASH, LedgerIntegrityService
from src.services.proof_checkpoint_service import ProofCheckpointService
from src.services.proof_signing_service import ProofSigningService


def _make_signing_service() -> ProofSigningService:
    private_key = Ed25519PrivateKey.generate()
    priv_hex = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    ).hex()
    settings = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://user:pass@localhost:5432/algotrade",
        secret_key="unit-test-secret",
        proof_signing_private_key=priv_hex,
    )
    return ProofSigningService(settings)


def _build_verified_chain(
    wallet_id: UUID,
    count: int,
    *,
    start_time: datetime | None = None,
) -> list[Transaction]:
    base_time = start_time or datetime(2026, 12, 3, 10, 0, 0, tzinfo=timezone.utc)
    asset_id = uuid4()
    prev_hash = GENESIS_HASH
    txs: list[Transaction] = []

    for idx in range(count):
        tx = Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_id,
            transaction_type="BUY" if idx % 2 == 0 else "SELL",
            quantity=Decimal("1.00000000"),
            price=Decimal("100.00"),
            total_amount=Decimal("100.00"),
            idempotency_key=f"idem-{idx}",
            created_at=base_time + timedelta(seconds=idx),
        )
        LedgerIntegrityService.prepare_transaction(tx, prev_hash)
        prev_hash = tx.transaction_hash  # type: ignore[assignment]
        txs.append(tx)

    assert LedgerIntegrityService.verify_chain(txs)
    return txs


def _make_service(
    *,
    wallet: Wallet | None,
    latest_checkpoint: ProofCheckpoint | None = None,
    existing_by_sequence: ProofCheckpoint | None = None,
    transactions: list[Transaction] | None = None,
    signing_service: ProofSigningService | None = None,
) -> tuple[ProofCheckpointService, MagicMock, AsyncMock]:
    session = AsyncMock()
    checkpoint_repo = MagicMock()
    checkpoint_repo.get_latest_for_wallet = AsyncMock(return_value=latest_checkpoint)
    checkpoint_repo.get_by_wallet_and_sequence = AsyncMock(
        return_value=existing_by_sequence
    )
    checkpoint_repo.create = AsyncMock(side_effect=lambda cp, _sess: cp)

    trading_repo = MagicMock()
    trading_repo.get_transactions_for_wallet = AsyncMock(
        return_value=transactions or []
    )

    wallet_repo = MagicMock()
    wallet_repo.get_wallet_for_update = AsyncMock(return_value=wallet)

    service = ProofCheckpointService(
        checkpoint_repo=checkpoint_repo,
        trading_repo=trading_repo,
        wallet_repo=wallet_repo,
        signing_service=signing_service or _make_signing_service(),
    )
    return service, checkpoint_repo, session


@pytest.mark.asyncio
async def test_generate_sequential_checkpoints_and_verify_end_to_end() -> None:
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    all_txs = _build_verified_chain(wallet_id, 5)
    signing_service = _make_signing_service()

    # Checkpoint 1 covers first 3 transactions
    service_1, repo_1, session_1 = _make_service(
        wallet=wallet,
        latest_checkpoint=None,
        existing_by_sequence=None,
        transactions=all_txs[:3],
        signing_service=signing_service,
    )
    cp1 = await service_1.generate_checkpoint(wallet_id=wallet_id, session=session_1)

    assert cp1.wallet_id == wallet_id
    assert cp1.sequence_number == 1
    assert cp1.transaction_count == 3
    assert cp1.first_transaction_id == all_txs[0].id
    assert cp1.last_transaction_id == all_txs[2].id
    assert cp1.first_transaction_hash == all_txs[0].transaction_hash
    assert cp1.last_transaction_hash == all_txs[2].transaction_hash
    assert cp1.signing_algorithm == "Ed25519"
    assert signing_service.verify_signature(
        canonical_payload=cp1.canonical_payload,
        signature=cp1.signature,
        public_key=cp1.public_key,
        expected_payload_hash=cp1.payload_hash,
    )
    repo_1.create.assert_awaited_once()

    # Checkpoint 2 covers remaining 2 transactions strictly after cp1.last_transaction_id
    service_2, repo_2, session_2 = _make_service(
        wallet=wallet,
        latest_checkpoint=cp1,
        existing_by_sequence=None,
        transactions=all_txs,
        signing_service=signing_service,
    )
    cp2 = await service_2.generate_checkpoint(wallet_id=wallet_id, session=session_2)

    assert cp2.sequence_number == 2
    assert cp2.transaction_count == 2
    assert cp2.first_transaction_id == all_txs[3].id
    assert cp2.last_transaction_id == all_txs[4].id
    assert cp2.first_transaction_hash == all_txs[3].transaction_hash
    assert cp2.last_transaction_hash == all_txs[4].transaction_hash
    assert cp2.payload_hash != cp1.payload_hash
    repo_2.create.assert_awaited_once()

    # Verify stored cp2 against ledger and signature
    repo_2.get_by_id = AsyncMock(return_value=cp2)
    verification = await service_2.verify_checkpoint(
        checkpoint_id=cp2.id,
        session=session_2,
        verify_ledger=True,
    )
    assert verification.is_valid is True
    assert verification.signature_valid is True
    assert verification.payload_hash_valid is True
    assert verification.ledger_chain_valid is True
    assert verification.reason is None


@pytest.mark.asyncio
async def test_reject_invalid_checkpoint_sequence_numbers() -> None:
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    txs = _build_verified_chain(wallet_id, 2)
    service, _, session = _make_service(
        wallet=wallet,
        latest_checkpoint=None,
        transactions=txs,
    )

    with pytest.raises(InvalidCheckpointSequenceError):
        await service.generate_checkpoint(
            wallet_id=wallet_id,
            session=session,
            sequence_number=0,
        )

    with pytest.raises(InvalidCheckpointSequenceError):
        await service.generate_checkpoint(
            wallet_id=wallet_id,
            session=session,
            sequence_number=2,
        )

    # With existing sequence 1, sequence 3 skips sequence 2
    cp1 = ProofCheckpoint(
        id=uuid4(),
        wallet_id=wallet_id,
        sequence_number=1,
        first_transaction_id=txs[0].id,
        last_transaction_id=txs[0].id,
        first_transaction_hash=txs[0].transaction_hash,  # type: ignore[arg-type]
        last_transaction_hash=txs[0].transaction_hash,  # type: ignore[arg-type]
        transaction_count=1,
        canonical_payload="{}",
        payload_hash="a" * 64,
        signature="b" * 128,
        public_key="c" * 64,
        key_id="ed25519:test",
        signing_algorithm="Ed25519",
        created_at=datetime.now(timezone.utc),
    )
    service_seq3, _, session_seq3 = _make_service(
        wallet=wallet,
        latest_checkpoint=cp1,
        transactions=txs,
    )
    with pytest.raises(InvalidCheckpointSequenceError):
        await service_seq3.generate_checkpoint(
            wallet_id=wallet_id,
            session=session_seq3,
            sequence_number=3,
        )


@pytest.mark.asyncio
async def test_prevent_duplicate_checkpoint_creation() -> None:
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    txs = _build_verified_chain(wallet_id, 2)
    existing_cp1 = ProofCheckpoint(
        id=uuid4(),
        wallet_id=wallet_id,
        sequence_number=1,
        first_transaction_id=txs[0].id,
        last_transaction_id=txs[0].id,
        first_transaction_hash=txs[0].transaction_hash,  # type: ignore[arg-type]
        last_transaction_hash=txs[0].transaction_hash,  # type: ignore[arg-type]
        transaction_count=1,
        canonical_payload="{}",
        payload_hash="a" * 64,
        signature="b" * 128,
        public_key="c" * 64,
        key_id="ed25519:test",
        signing_algorithm="Ed25519",
        created_at=datetime.now(timezone.utc),
    )
    service, repo, session = _make_service(
        wallet=wallet,
        latest_checkpoint=existing_cp1,
        existing_by_sequence=existing_cp1,
        transactions=txs,
    )

    with pytest.raises(DuplicateCheckpointError):
        await service.generate_checkpoint(
            wallet_id=wallet_id,
            session=session,
            sequence_number=1,
        )
    repo.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_reject_broken_or_tampered_hash_chain() -> None:
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    txs = _build_verified_chain(wallet_id, 3)
    # Tamper with the second transaction price after hashing
    txs[1].price = Decimal("999.00")

    service, repo, session = _make_service(
        wallet=wallet,
        latest_checkpoint=None,
        transactions=txs,
    )

    with pytest.raises(CheckpointIntegrityError):
        await service.generate_checkpoint(wallet_id=wallet_id, session=session)
    repo.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_reject_empty_transaction_set_and_missing_wallet() -> None:
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )

    service_empty, repo_empty, session_empty = _make_service(
        wallet=wallet,
        transactions=[],
    )
    with pytest.raises(EmptyCheckpointRangeError):
        await service_empty.generate_checkpoint(
            wallet_id=wallet_id,
            session=session_empty,
        )
    repo_empty.create.assert_not_awaited()

    # Existing checkpoint already covers all wallet transactions -> no new tx slice
    txs = _build_verified_chain(wallet_id, 2)
    cp1 = ProofCheckpoint(
        id=uuid4(),
        wallet_id=wallet_id,
        sequence_number=1,
        first_transaction_id=txs[0].id,
        last_transaction_id=txs[1].id,
        first_transaction_hash=txs[0].transaction_hash,  # type: ignore[arg-type]
        last_transaction_hash=txs[1].transaction_hash,  # type: ignore[arg-type]
        transaction_count=2,
        canonical_payload="{}",
        payload_hash="a" * 64,
        signature="b" * 128,
        public_key="c" * 64,
        key_id="ed25519:test",
        signing_algorithm="Ed25519",
        created_at=datetime.now(timezone.utc),
    )
    service_caught_up, repo_caught_up, session_caught_up = _make_service(
        wallet=wallet,
        latest_checkpoint=cp1,
        transactions=txs,
    )
    with pytest.raises(EmptyCheckpointRangeError):
        await service_caught_up.generate_checkpoint(
            wallet_id=wallet_id,
            session=session_caught_up,
        )
    repo_caught_up.create.assert_not_awaited()

    # Missing wallet raises WalletNotFoundError
    service_no_wallet, _, session_no_wallet = _make_service(
        wallet=None,
        transactions=[],
    )
    with pytest.raises(WalletNotFoundError):
        await service_no_wallet.generate_checkpoint(
            wallet_id=wallet_id,
            session=session_no_wallet,
        )


@pytest.mark.asyncio
async def test_verify_checkpoint_reports_tampered_payload_or_ledger() -> None:
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    txs = _build_verified_chain(wallet_id, 2)
    signing_service = _make_signing_service()
    service, repo, session = _make_service(
        wallet=wallet,
        transactions=txs,
        signing_service=signing_service,
    )
    cp = await service.generate_checkpoint(wallet_id=wallet_id, session=session)

    # Tamper canonical_payload on stored checkpoint
    cp.canonical_payload = cp.canonical_payload.replace(
        '"transaction_count":2',
        '"transaction_count":99',
    )
    repo.get_by_id = AsyncMock(return_value=cp)

    result = await service.verify_checkpoint(
        checkpoint_id=cp.id,
        session=session,
        verify_ledger=True,
    )
    assert result.is_valid is False
    assert result.payload_hash_valid is False
    assert result.signature_valid is False
    assert result.reason is not None

