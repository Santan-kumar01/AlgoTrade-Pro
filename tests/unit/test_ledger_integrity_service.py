from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from src.models import Transaction
from src.services.ledger_integrity_service import (
    GENESIS_HASH,
    LedgerIntegrityService,
)


def create_transaction(
    previous_hash: str,
    transaction_id=None,
    wallet_id=None,
) -> Transaction:
    transaction = Transaction(
        id=transaction_id or uuid4(),
        wallet_id=wallet_id or uuid4(),
        asset_id=uuid4(),
        transaction_type="BUY",
        quantity=Decimal("2.00000000"),
        price=Decimal("100.00000000"),
        total_amount=Decimal("200.00000000"),
    )
    transaction.created_at = datetime.now(timezone.utc)

    return LedgerIntegrityService.prepare_transaction(
        transaction,
        previous_hash,
    )


def test_genesis_hash_contains_64_zeroes():
    assert GENESIS_HASH == "0" * 64


def test_hash_generation_is_deterministic():
    transaction = create_transaction(GENESIS_HASH)

    first_hash = LedgerIntegrityService.calculate_hash(
        transaction,
        GENESIS_HASH,
    )
    second_hash = LedgerIntegrityService.calculate_hash(
        transaction,
        GENESIS_HASH,
    )

    assert first_hash == second_hash
    assert len(first_hash) == 64


def test_prepare_transaction_assigns_hashes():
    transaction = create_transaction(GENESIS_HASH)

    assert transaction.previous_hash == GENESIS_HASH
    assert len(transaction.transaction_hash) == 64


def test_prepare_transaction_rejects_invalid_previous_hash():
    transaction = create_transaction(GENESIS_HASH)

    try:
        LedgerIntegrityService.prepare_transaction(transaction, "invalid")
    except ValueError as exc:
        assert "64 characters" in str(exc)
    else:
        raise AssertionError("Expected ValueError was not raised.")


def test_verify_chain_accepts_valid_single_transaction():
    transaction = create_transaction(GENESIS_HASH)

    assert LedgerIntegrityService.verify_chain([transaction]) is True


def test_verify_chain_accepts_valid_multiple_transactions():
    wallet_id = uuid4()
    first = create_transaction(GENESIS_HASH, wallet_id=wallet_id)
    second = create_transaction(first.transaction_hash, wallet_id=wallet_id)
    third = create_transaction(second.transaction_hash, wallet_id=wallet_id)

    assert LedgerIntegrityService.verify_chain(
        [first, second, third]
    ) is True


def test_verify_chain_rejects_modified_transaction():
    first = create_transaction(GENESIS_HASH)
    first.quantity = Decimal("9.00000000")

    assert LedgerIntegrityService.verify_chain([first]) is False


def test_verify_chain_rejects_broken_previous_hash():
    first = create_transaction(GENESIS_HASH)
    second = create_transaction("a" * 64)

    assert LedgerIntegrityService.verify_chain(
        [first, second]
    ) is False


def test_verify_chain_rejects_transactions_from_multiple_wallets():
    wallet_id = uuid4()
    first = create_transaction(GENESIS_HASH, wallet_id=wallet_id)
    second = create_transaction(first.transaction_hash, wallet_id=wallet_id)
    second.wallet_id = uuid4()

    assert LedgerIntegrityService.verify_chain(
        [first, second]
    ) is False


def test_verify_chain_accepts_empty_ledger():
    assert LedgerIntegrityService.verify_chain([]) is True

async def make_transaction_stream(transactions):
    for transaction in transactions:
        yield transaction


async def test_verify_chain_stream_accepts_valid_chain():
    wallet_id = uuid4()
    first = create_transaction(GENESIS_HASH, wallet_id=wallet_id)
    second = create_transaction(first.transaction_hash, wallet_id=wallet_id)
    third = create_transaction(second.transaction_hash, wallet_id=wallet_id)

    result = await LedgerIntegrityService.verify_chain_stream(
        make_transaction_stream([first, second, third]),
        expected_wallet_id=wallet_id,
        expected_count=3,
    )

    assert result is True


async def test_verify_chain_stream_accepts_empty_ledger():
    result = await LedgerIntegrityService.verify_chain_stream(
        make_transaction_stream([]),
        expected_wallet_id=uuid4(),
        expected_count=0,
    )

    assert result is True


async def test_verify_chain_stream_rejects_tampered_transaction():
    wallet_id = uuid4()
    first = create_transaction(GENESIS_HASH, wallet_id=wallet_id)
    first.quantity = Decimal("9.00000000")

    result = await LedgerIntegrityService.verify_chain_stream(
        make_transaction_stream([first]),
        expected_wallet_id=wallet_id,
        expected_count=1,
    )

    assert result is False


async def test_verify_chain_stream_rejects_wrong_wallet():
    wallet_id = uuid4()
    first = create_transaction(GENESIS_HASH, wallet_id=uuid4())

    result = await LedgerIntegrityService.verify_chain_stream(
        make_transaction_stream([first]),
        expected_wallet_id=wallet_id,
        expected_count=1,
    )

    assert result is False


async def test_verify_chain_stream_rejects_broken_previous_hash():
    wallet_id = uuid4()
    first = create_transaction(GENESIS_HASH, wallet_id=wallet_id)
    second = create_transaction("a" * 64, wallet_id=wallet_id)

    result = await LedgerIntegrityService.verify_chain_stream(
        make_transaction_stream([first, second]),
        expected_wallet_id=wallet_id,
        expected_count=2,
    )

    assert result is False


async def test_verify_chain_stream_rejects_incomplete_stream():
    wallet_id = uuid4()
    first = create_transaction(GENESIS_HASH, wallet_id=wallet_id)

    result = await LedgerIntegrityService.verify_chain_stream(
        make_transaction_stream([first]),
        expected_wallet_id=wallet_id,
        expected_count=2,
    )

    assert result is False


async def test_verify_chain_stream_rejects_excess_transactions():
    wallet_id = uuid4()
    first = create_transaction(GENESIS_HASH, wallet_id=wallet_id)
    second = create_transaction(first.transaction_hash, wallet_id=wallet_id)

    result = await LedgerIntegrityService.verify_chain_stream(
        make_transaction_stream([first, second]),
        expected_wallet_id=wallet_id,
        expected_count=1,
    )

    assert result is False

