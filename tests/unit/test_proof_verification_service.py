from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from src.core.config import Settings
from src.core.exceptions import TransactionNotFoundError
from src.models.proof_checkpoint import ProofCheckpoint
from src.models.transaction import Transaction
from src.schemas.proof import CheckpointPayload
from src.services.ledger_integrity_service import GENESIS_HASH, LedgerIntegrityService
from src.services.proof_signing_service import ProofSigningService
from src.services.proof_verification_service import ProofVerificationService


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


def _build_verified_chain(wallet_id: UUID, count: int) -> list[Transaction]:
    base_time = datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc)
    asset_id = uuid4()
    prev_hash = GENESIS_HASH
    txs: list[Transaction] = []

    for idx in range(count):
        tx = Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_id,
            transaction_type="BUY" if idx % 2 == 0 else "SELL",
            quantity=Decimal("2.00000000"),
            price=Decimal("100.00000000"),
            total_amount=Decimal("200.00000000"),
            idempotency_key=f"verify-idem-{idx}",
            created_at=base_time + timedelta(seconds=idx),
        )
        LedgerIntegrityService.prepare_transaction(tx, prev_hash)
        prev_hash = tx.transaction_hash  # type: ignore[assignment]
        txs.append(tx)

    assert LedgerIntegrityService.verify_chain(txs)
    return txs


def _build_checkpoint(
    *,
    wallet_id: UUID,
    sequence_number: int,
    tx_slice: list[Transaction],
    signing_service: ProofSigningService,
    created_at: datetime | None = None,
) -> ProofCheckpoint:
    cp_time = created_at or (
        datetime(2026, 12, 6, 11, 0, 0, tzinfo=timezone.utc)
        + timedelta(minutes=sequence_number)
    )
    payload = CheckpointPayload(
        wallet_id=wallet_id,
        sequence_number=sequence_number,
        first_transaction_id=tx_slice[0].id,
        last_transaction_id=tx_slice[-1].id,
        first_transaction_hash=tx_slice[0].transaction_hash,  # type: ignore[arg-type]
        last_transaction_hash=tx_slice[-1].transaction_hash,  # type: ignore[arg-type]
        transaction_count=len(tx_slice),
        created_at=cp_time,
    )
    signed = signing_service.sign_payload(payload)
    return ProofCheckpoint(
        id=uuid4(),
        wallet_id=wallet_id,
        sequence_number=sequence_number,
        first_transaction_id=tx_slice[0].id,
        last_transaction_id=tx_slice[-1].id,
        first_transaction_hash=tx_slice[0].transaction_hash,  # type: ignore[arg-type]
        last_transaction_hash=tx_slice[-1].transaction_hash,  # type: ignore[arg-type]
        transaction_count=len(tx_slice),
        canonical_payload=signed.canonical_payload,
        payload_hash=signed.payload_hash,
        signature=signed.signature,
        public_key=signed.public_key,
        key_id=signed.key_id,
        signing_algorithm="Ed25519",
        created_at=cp_time,
    )


def _make_service(
    *,
    transactions: list[Transaction],
    checkpoints: list[ProofCheckpoint] | None = None,
    signing_service: ProofSigningService | None = None,
) -> tuple[ProofVerificationService, MagicMock, MagicMock, MagicMock]:
    session = MagicMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.delete = AsyncMock()

    trading_repo = MagicMock()
    trading_repo.get_transactions_for_wallet = AsyncMock(return_value=transactions)

    checkpoint_repo = MagicMock()
    checkpoint_repo.list_for_wallet = AsyncMock(return_value=checkpoints or [])

    svc = ProofVerificationService(
        trading_repo=trading_repo,
        checkpoint_repo=checkpoint_repo,
        signing_service=signing_service or _make_signing_service(),
    )
    return svc, session, trading_repo, checkpoint_repo


@pytest.mark.asyncio
async def test_verify_valid_empty_and_multi_checkpoint_ledger_is_readonly() -> None:
    wallet_id = uuid4()
    empty_svc, empty_session, _, _ = _make_service(transactions=[], checkpoints=[])
    empty_res = await empty_svc.verify_ledger(wallet_id=wallet_id, session=empty_session)
    assert empty_res.is_valid is True
    assert empty_res.ledger_chain_valid is True
    assert empty_res.checkpoints_valid is True
    assert empty_res.transactions_checked == 0
    assert empty_res.checkpoints_checked == 0
    assert empty_res.latest_checkpoint_sequence is None
    assert empty_res.findings == []

    signing = _make_signing_service()
    txs = _build_verified_chain(wallet_id, 5)
    cp1 = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=1,
        tx_slice=txs[:3],
        signing_service=signing,
    )
    cp2 = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=2,
        tx_slice=txs[3:],
        signing_service=signing,
    )

    svc, session, _, _ = _make_service(
        transactions=txs,
        checkpoints=[cp1, cp2],
        signing_service=signing,
    )

    ledger_res = await svc.verify_ledger(wallet_id=wallet_id, session=session)
    assert ledger_res.is_valid is True
    assert ledger_res.ledger_chain_valid is True
    assert ledger_res.checkpoints_valid is True
    assert ledger_res.transactions_checked == 5
    assert ledger_res.checkpoints_checked == 2
    assert ledger_res.latest_checkpoint_sequence == 2
    assert ledger_res.findings == []

    trade_res = await svc.verify_trade(
        transaction_id=txs[3].id,
        wallet_id=wallet_id,
        session=session,
    )
    assert trade_res.is_valid is True
    assert trade_res.hash_valid is True
    assert trade_res.chain_link_valid is True
    assert trade_res.chronological_order_valid is True
    assert trade_res.expected_hash == txs[3].transaction_hash
    assert trade_res.actual_hash == txs[3].transaction_hash
    assert trade_res.checkpoint_id == cp2.id
    assert trade_res.checkpoint_sequence_number == 2
    assert trade_res.checkpoint_valid is True
    assert trade_res.findings == []

    session.add.assert_not_called()
    session.flush.assert_not_awaited()
    session.commit.assert_not_awaited()
    session.rollback.assert_not_awaited()
    session.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_detect_modified_trade_record_identifies_transaction_id() -> None:
    wallet_id = uuid4()
    signing = _make_signing_service()
    txs = _build_verified_chain(wallet_id, 3)
    cp1 = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=1,
        tx_slice=txs,
        signing_service=signing,
    )

    # Modify persisted price on tx[1] after hash computation
    txs[1].price = Decimal("999.00000000")

    svc, session, _, _ = _make_service(
        transactions=txs,
        checkpoints=[cp1],
        signing_service=signing,
    )

    trade_res = await svc.verify_trade(
        transaction_id=txs[1].id,
        wallet_id=wallet_id,
        session=session,
    )
    assert trade_res.is_valid is False
    assert trade_res.hash_valid is False
    assert trade_res.expected_hash != trade_res.actual_hash
    assert any(
        f.code == "MODIFIED_RECORD" and f.transaction_id == txs[1].id
        for f in trade_res.findings
    )

    ledger_res = await svc.verify_ledger(wallet_id=wallet_id, session=session)
    assert ledger_res.is_valid is False
    assert ledger_res.ledger_chain_valid is False
    assert any(
        f.code == "MODIFIED_RECORD" and f.transaction_id == txs[1].id
        for f in ledger_res.findings
    )


@pytest.mark.asyncio
async def test_detect_deleted_record_evidence_and_no_false_claim_on_uncheckpointed_tail() -> None:
    wallet_id = uuid4()
    signing = _make_signing_service()
    txs = _build_verified_chain(wallet_id, 4)
    cp1 = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=1,
        tx_slice=txs[:3],
        signing_service=signing,
    )

    # Case A: Delete middle record txs[1] -> txs[2] predecessor missing + cp1 span shrunk
    missing_mid_txs = [txs[0], txs[2], txs[3]]
    svc_mid, session_mid, _, _ = _make_service(
        transactions=missing_mid_txs,
        checkpoints=[cp1],
        signing_service=signing,
    )
    ledger_mid = await svc_mid.verify_ledger(wallet_id=wallet_id, session=session_mid)
    assert ledger_mid.is_valid is False
    assert ledger_mid.ledger_chain_valid is False
    assert ledger_mid.checkpoints_valid is False
    assert any(
        f.code == "DELETED_OR_MISSING_RECORD" and f.transaction_id == txs[2].id
        for f in ledger_mid.findings
    )
    assert any(
        f.code == "DELETED_OR_MISSING_RECORD" and f.checkpoint_id == cp1.id
        for f in ledger_mid.findings
    )

    # Downstream uncheckpointed txs[3] has disconnected ancestor chain
    trade_res_tail = await svc_mid.verify_trade(
        transaction_id=txs[3].id,
        wallet_id=wallet_id,
        session=session_mid,
    )
    assert trade_res_tail.is_valid is False
    assert trade_res_tail.chain_link_valid is False

    # Case B: Ledger empty while checkpoint exists -> checkpoint evidence of deletion
    svc_empty_cp, session_empty_cp, _, _ = _make_service(
        transactions=[],
        checkpoints=[cp1],
        signing_service=signing,
    )
    ledger_empty_cp = await svc_empty_cp.verify_ledger(
        wallet_id=wallet_id,
        session=session_empty_cp,
    )
    assert ledger_empty_cp.is_valid is False
    assert ledger_empty_cp.checkpoints_valid is False
    assert any(
        f.code == "DELETED_OR_MISSING_RECORD" and f.checkpoint_id == cp1.id
        for f in ledger_empty_cp.findings
    )

    # Case C: Deleting uncheckpointed tail transaction txs[3] leaves NO persisted evidence
    svc_tail_gone, session_tail_gone, _, _ = _make_service(
        transactions=txs[:3],
        checkpoints=[cp1],
        signing_service=signing,
    )
    res_tail_gone = await svc_tail_gone.verify_ledger(
        wallet_id=wallet_id,
        session=session_tail_gone,
    )
    assert res_tail_gone.is_valid is True
    assert res_tail_gone.transactions_checked == 3
    assert res_tail_gone.findings == []


@pytest.mark.asyncio
async def test_detect_reordered_records_identifies_affected_transaction() -> None:
    wallet_id = uuid4()
    signing = _make_signing_service()
    txs = _build_verified_chain(wallet_id, 3)

    # Swap timestamps & chronological position of txs[1] and txs[2]
    txs[1].created_at, txs[2].created_at = txs[2].created_at, txs[1].created_at
    # Note: changing created_at also invalidates hashes AND breaks chronological chain order.
    # Also test pure returned chronological reorder without changing timestamps:
    txs_pure = _build_verified_chain(wallet_id, 3)
    reordered_list = [txs_pure[0], txs_pure[2], txs_pure[1]]

    svc, session, _, _ = _make_service(
        transactions=reordered_list,
        checkpoints=[],
        signing_service=signing,
    )

    trade_res = await svc.verify_trade(
        transaction_id=txs_pure[2].id,
        wallet_id=wallet_id,
        session=session,
    )
    assert trade_res.is_valid is False
    assert trade_res.hash_valid is True
    assert trade_res.chronological_order_valid is False
    assert any(
        f.code == "REORDERED_RECORD" and f.transaction_id == txs_pure[2].id
        for f in trade_res.findings
    )

    ledger_res = await svc.verify_ledger(wallet_id=wallet_id, session=session)
    assert ledger_res.is_valid is False
    assert ledger_res.ledger_chain_valid is False
    assert any(
        f.code == "REORDERED_RECORD" and f.transaction_id == txs_pure[2].id
        for f in ledger_res.findings
    )


@pytest.mark.asyncio
async def test_detect_broken_hash_chain_fork_and_duplicate_hashes() -> None:
    wallet_id = uuid4()
    txs = _build_verified_chain(wallet_id, 2)
    fork_tx = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=txs[0].asset_id,
        transaction_type="BUY",
        quantity=Decimal("1.00000000"),
        price=Decimal("50.00000000"),
        total_amount=Decimal("50.00000000"),
        idempotency_key="fork-tx",
        created_at=txs[1].created_at + timedelta(seconds=1),
    )
    LedgerIntegrityService.prepare_transaction(fork_tx, txs[0].transaction_hash)  # type: ignore[arg-type]

    svc, session, _, _ = _make_service(transactions=[txs[0], txs[1], fork_tx])
    ledger_res = await svc.verify_ledger(wallet_id=wallet_id, session=session)
    assert ledger_res.is_valid is False
    assert ledger_res.ledger_chain_valid is False
    assert any(f.code == "BROKEN_HASH_CHAIN" for f in ledger_res.findings)


@pytest.mark.asyncio
async def test_detect_invalid_signature_payload_hash_sequence_gap_and_inconsistent_checkpoint() -> None:
    wallet_id = uuid4()
    signing = _make_signing_service()
    txs = _build_verified_chain(wallet_id, 4)

    cp1 = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=1,
        tx_slice=txs[:2],
        signing_service=signing,
    )
    cp2 = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=2,
        tx_slice=txs[2:],
        signing_service=signing,
    )

    # 1. Invalid signature on cp1
    orig_sig = cp1.signature
    cp1.signature = ("0" if orig_sig[0] != "0" else "1") + orig_sig[1:]
    svc_sig, session_sig, _, _ = _make_service(
        transactions=txs,
        checkpoints=[cp1, cp2],
        signing_service=signing,
    )
    trade_under_bad_cp = await svc_sig.verify_trade(
        transaction_id=txs[0].id,
        wallet_id=wallet_id,
        session=session_sig,
    )
    assert trade_under_bad_cp.is_valid is False
    assert trade_under_bad_cp.checkpoint_id == cp1.id
    assert trade_under_bad_cp.checkpoint_valid is False
    assert any(
        f.code == "INVALID_SIGNATURE" and f.checkpoint_id == cp1.id
        for f in trade_under_bad_cp.findings
    )
    cp1.signature = orig_sig

    # 2. Invalid payload hash + canonical payload mismatch on cp1
    cp1.payload_hash = "f" * 64
    svc_hash, session_hash, _, _ = _make_service(
        transactions=txs,
        checkpoints=[cp1, cp2],
        signing_service=signing,
    )
    ledger_bad_hash = await svc_hash.verify_ledger(wallet_id=wallet_id, session=session_hash)
    assert ledger_bad_hash.is_valid is False
    assert ledger_bad_hash.checkpoints_valid is False
    assert any(
        f.code == "INVALID_PAYLOAD_HASH" and f.checkpoint_id == cp1.id
        for f in ledger_bad_hash.findings
    )

    # 3. Sequence gap (skip seq 2 -> cp3 has sequence_number=3) & cross-checkpoint break
    cp3_gap = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=3,
        tx_slice=txs[2:],
        signing_service=signing,
    )
    cp1_clean = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=1,
        tx_slice=txs[:2],
        signing_service=signing,
    )
    svc_gap, session_gap, _, _ = _make_service(
        transactions=txs,
        checkpoints=[cp1_clean, cp3_gap],
        signing_service=signing,
    )
    ledger_gap = await svc_gap.verify_ledger(wallet_id=wallet_id, session=session_gap)
    assert ledger_gap.is_valid is False
    assert ledger_gap.checkpoints_valid is False
    assert any(
        f.code == "SEQUENCE_GAP" and f.checkpoint_id == cp3_gap.id and f.sequence_number == 3
        for f in ledger_gap.findings
    )

    # 4. Inconsistent checkpoint range count (cp covers [tx0, tx3] = 4 txs, claims 2)
    cp_bad_range = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=1,
        tx_slice=txs[:2],
        signing_service=signing,
    )
    cp_bad_range.last_transaction_id = txs[3].id
    cp_bad_range.last_transaction_hash = txs[3].transaction_hash  # type: ignore[assignment]
    svc_range, session_range, _, _ = _make_service(
        transactions=txs,
        checkpoints=[cp_bad_range],
        signing_service=signing,
    )
    ledger_range = await svc_range.verify_ledger(wallet_id=wallet_id, session=session_range)
    assert ledger_range.is_valid is False
    assert ledger_range.checkpoints_valid is False
    assert any(f.code == "INVALID_CHECKPOINT_RANGE" for f in ledger_range.findings)


@pytest.mark.asyncio
async def test_verify_trade_raises_not_found_for_missing_or_other_wallet_transaction() -> None:
    wallet_id = uuid4()
    other_wallet_tx = _build_verified_chain(uuid4(), 1)[0]
    svc, session, _, _ = _make_service(transactions=[])

    with pytest.raises(TransactionNotFoundError):
        await svc.verify_trade(
            transaction_id=other_wallet_tx.id,
            wallet_id=wallet_id,
            session=session,
        )


@pytest.mark.asyncio
async def test_verify_ledger_paginates_checkpoints_beyond_single_batch() -> None:
    wallet_id = uuid4()
    signing = _make_signing_service()
    txs = _build_verified_chain(wallet_id, 102)
    checkpoints = [
        _build_checkpoint(
            wallet_id=wallet_id,
            sequence_number=idx + 1,
            tx_slice=[txs[idx]],
            signing_service=signing,
        )
        for idx in range(102)
    ]

    session = MagicMock()
    trading_repo = MagicMock()
    trading_repo.get_transactions_for_wallet = AsyncMock(return_value=txs)
    checkpoint_repo = MagicMock()
    checkpoint_repo.list_for_wallet = AsyncMock(
        side_effect=[checkpoints[:100], checkpoints[100:]]
    )

    svc = ProofVerificationService(
        trading_repo=trading_repo,
        checkpoint_repo=checkpoint_repo,
        signing_service=signing,
    )
    res = await svc.verify_ledger(wallet_id=wallet_id, session=session)
    assert res.is_valid is True
    assert res.transactions_checked == 102
    assert res.checkpoints_checked == 102
    assert res.latest_checkpoint_sequence == 102
    assert checkpoint_repo.list_for_wallet.await_count == 2
