
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.core.exceptions import WalletNotFoundError
from src.models import Transaction, Wallet
from src.models.ledger_audit import LedgerAudit
from src.services.ledger_integrity_service import (
    GENESIS_HASH,
    LedgerIntegrityService,
)
from src.services.ledger_audit_execution_service import (
    LedgerAuditExecutionService,
)


def build_chain(wallet_id, count=2):
    transactions = []
    previous_hash = GENESIS_HASH

    for _ in range(count):
        transaction = Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=uuid4(),
            transaction_type="BUY",
            quantity=Decimal("2.00000000"),
            price=Decimal("100.00000000"),
            total_amount=Decimal("200.00000000"),
        )
        transaction.created_at = datetime.now(timezone.utc)

        LedgerIntegrityService.prepare_transaction(
            transaction,
            previous_hash,
        )

        transactions.append(transaction)
        previous_hash = transaction.transaction_hash

    return transactions


async def iter_transactions(transactions):
    for transaction in transactions:
        yield transaction


def make_service(wallet=None, transactions=None):
    wallet_repo = MagicMock()
    wallet_repo.get_wallet_for_update = AsyncMock(
        return_value=wallet
    )

    trading_repo = MagicMock()
    trading_repo.count_transactions_for_wallet = AsyncMock(
        return_value=len(transactions or [])
    )
    trading_repo.has_duplicate_previous_hash = AsyncMock(
        return_value=False
    )
    trading_repo.stream_transactions_for_wallet_chain = MagicMock(
        side_effect=lambda *args, **kwargs: iter_transactions(
            transactions or []
        )
    )

    audit_repo = MagicMock()
    audit_repo.create = AsyncMock(
        side_effect=lambda audit, session: audit
    )

    service = LedgerAuditExecutionService(
        wallet_repo=wallet_repo,
        trading_repo=trading_repo,
        audit_repo=audit_repo,
    )

    session = MagicMock()

    return (
        service,
        wallet_repo,
        trading_repo,
        audit_repo,
        session,
    )


@pytest.mark.asyncio
async def test_valid_chain_creates_passed_audit():
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    transactions = build_chain(wallet_id, 3)

    service, wallet_repo, trading_repo, audit_repo, session = (
        make_service(wallet, transactions)
    )

    audit = await service.execute_audit(
        wallet_id=wallet_id,
        session=session,
    )

    wallet_repo.get_wallet_for_update.assert_awaited_once_with(
        wallet_id,
        session,
    )
    trading_repo.count_transactions_for_wallet.assert_awaited_once_with(
        wallet_id,
        session,
    )
    trading_repo.has_duplicate_previous_hash.assert_awaited_once_with(
        wallet_id,
        session,
    )
    trading_repo.stream_transactions_for_wallet_chain.assert_called_once()
    audit_repo.create.assert_awaited_once()

    assert audit.wallet_id == wallet_id
    assert audit.status == "passed"
    assert audit.transactions_checked == 3
    assert audit.failure_details is None
    assert audit.completed_at is not None


@pytest.mark.asyncio
async def test_empty_ledger_creates_passed_audit_with_zero_transactions():
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )

    service, _, _, _, session = make_service(
        wallet,
        [],
    )

    audit = await service.execute_audit(
        wallet_id=wallet_id,
        session=session,
    )

    assert audit.status == "passed"
    assert audit.transactions_checked == 0
    assert audit.failure_details is None
    assert audit.completed_at is not None


@pytest.mark.asyncio
async def test_tampered_chain_creates_failed_audit():
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    transactions = build_chain(wallet_id, 2)

    transactions[1].price = Decimal("999.00")

    service, _, _, audit_repo, session = make_service(
        wallet,
        transactions,
    )

    audit = await service.execute_audit(
        wallet_id=wallet_id,
        session=session,
    )

    assert audit.status == "failed"
    assert audit.transactions_checked == 2
    assert audit.failure_details is not None
    assert audit.completed_at is not None
    audit_repo.create.assert_awaited_once()


@pytest.mark.asyncio
async def test_broken_chain_creates_failed_audit():
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    transactions = build_chain(wallet_id, 2)

    transactions[1].previous_hash = "a" * 64

    service, _, _, _, session = make_service(
        wallet,
        transactions,
    )

    audit = await service.execute_audit(
        wallet_id=wallet_id,
        session=session,
    )

    assert audit.status == "failed"
    assert audit.transactions_checked == 2
    assert audit.failure_details is not None


@pytest.mark.asyncio
async def test_missing_wallet_raises_error_without_creating_audit():
    wallet_id = uuid4()

    service, wallet_repo, _, audit_repo, session = make_service(
        wallet=None,
        transactions=[],
    )

    with pytest.raises(WalletNotFoundError):
        await service.execute_audit(
            wallet_id=wallet_id,
            session=session,
        )

    wallet_repo.get_wallet_for_update.assert_awaited_once()
    audit_repo.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_service_does_not_commit_or_rollback_session():
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )

    service, _, _, _, session = make_service(
        wallet,
        build_chain(wallet_id, 1),
    )

    await service.execute_audit(
        wallet_id=wallet_id,
        session=session,
    )

    session.commit.assert_not_called()
    session.rollback.assert_not_called()

@pytest.mark.asyncio
async def test_repository_error_propagates_to_caller():
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )

    service, _, trading_repo, audit_repo, session = make_service(
        wallet,
        [],
    )

    trading_repo.count_transactions_for_wallet.side_effect = RuntimeError(
        "Database connection failed"
    )

    with pytest.raises(RuntimeError, match="Database connection failed"):
        await service.execute_audit(
            wallet_id=wallet_id,
            session=session,
        )

    audit_repo.create.assert_awaited_once()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()


@pytest.mark.asyncio
async def test_audit_creation_error_prevents_transaction_retrieval():
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )

    service, _, trading_repo, audit_repo, session = make_service(
        wallet,
        [],
    )

    audit_repo.create.side_effect = RuntimeError(
        "Audit persistence failed"
    )

    with pytest.raises(RuntimeError, match="Audit persistence failed"):
        await service.execute_audit(
            wallet_id=wallet_id,
            session=session,
        )

    trading_repo.count_transactions_for_wallet.assert_not_awaited()
    trading_repo.has_duplicate_previous_hash.assert_not_awaited()
    trading_repo.stream_transactions_for_wallet_chain.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()

@pytest.mark.asyncio
async def test_forked_ledger_creates_failed_audit_without_streaming():
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    transactions = build_chain(wallet_id, 2)
    transactions[1].previous_hash = transactions[0].previous_hash

    service, _, trading_repo, _, session = make_service(
        wallet,
        transactions,
    )
    trading_repo.has_duplicate_previous_hash.return_value = True

    audit = await service.execute_audit(
        wallet_id=wallet_id,
        session=session,
    )

    assert audit.status == "failed"
    assert audit.transactions_checked == 2
    assert audit.failure_details is not None
    trading_repo.has_duplicate_previous_hash.assert_awaited_once()
    trading_repo.stream_transactions_for_wallet_chain.assert_not_called()


@pytest.mark.asyncio
async def test_disconnected_ledger_creates_failed_audit():
    wallet_id = uuid4()
    wallet = Wallet(
        id=wallet_id,
        user_id=uuid4(),
        balance=Decimal("1000.00"),
        currency="USD",
    )
    transactions = build_chain(wallet_id, 2)

    service, _, trading_repo, _, session = make_service(
        wallet,
        transactions,
    )
    trading_repo.stream_transactions_for_wallet_chain.side_effect = (
        lambda *args, **kwargs: iter_transactions(transactions[:1])
    )

    audit = await service.execute_audit(
        wallet_id=wallet_id,
        session=session,
    )

    assert audit.status == "failed"
    assert audit.transactions_checked == 2
    assert audit.failure_details is not None
    trading_repo.stream_transactions_for_wallet_chain.assert_called_once()

