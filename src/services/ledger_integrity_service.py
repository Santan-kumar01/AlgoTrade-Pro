import hashlib
import json
from collections.abc import AsyncIterable
from decimal import Decimal
from uuid import UUID

from src.models import Transaction


GENESIS_HASH = "0" * 64


class LedgerIntegrityService:
    """Generate and verify SHA-256 hash chains for wallet transactions."""

    @staticmethod
    def calculate_hash(
        transaction: Transaction,
        previous_hash: str,
    ) -> str:
        """Calculate a deterministic SHA-256 hash for a transaction."""

        payload = {
            "id": str(transaction.id),
            "wallet_id": str(transaction.wallet_id),
            "asset_id": str(transaction.asset_id),
            "transaction_type": transaction.transaction_type,
            "quantity": format(Decimal(transaction.quantity), "f"),
            "price": format(Decimal(transaction.price), "f"),
            "total_amount": format(Decimal(transaction.total_amount), "f"),
            "created_at": transaction.created_at.isoformat(),
            "previous_hash": previous_hash,
        }

        canonical_payload = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )

        return hashlib.sha256(
            canonical_payload.encode("utf-8")
        ).hexdigest()

    @classmethod
    def prepare_transaction(
        cls,
        transaction: Transaction,
        previous_hash: str,
    ) -> Transaction:
        """Attach the previous hash and calculate the transaction hash."""

        if (
            len(previous_hash) != 64
            or any(char not in "0123456789abcdef" for char in previous_hash)
        ):
            raise ValueError("Previous hash must contain exactly 64 characters (lowercase hexadecimal).")

        transaction.previous_hash = previous_hash
        transaction.transaction_hash = cls.calculate_hash(
            transaction,
            previous_hash,
        )

        return transaction

    @classmethod
    def verify_chain(
        cls,
        transactions: list[Transaction],
    ) -> bool:
        """Verify a wallet hash chain independently of input ordering."""

        if not transactions:
            return True

        wallet_ids = {transaction.wallet_id for transaction in transactions}

        if len(wallet_ids) != 1:
            return False

        transactions_by_previous_hash: dict[str, Transaction] = {}
        seen_transaction_hashes: set[str] = set()

        for transaction in transactions:
            previous_hash = transaction.previous_hash
            transaction_hash = transaction.transaction_hash

            if (
                not isinstance(previous_hash, str)
                or len(previous_hash) != 64
                or any(char not in "0123456789abcdef" for char in previous_hash)
            ):
                return False

            if (
                not isinstance(transaction_hash, str)
                or len(transaction_hash) != 64
                or any(char not in "0123456789abcdef" for char in transaction_hash)
            ):
                return False

            if transaction_hash in seen_transaction_hashes:
                return False

            if previous_hash in transactions_by_previous_hash:
                return False

            try:
                calculated_hash = cls.calculate_hash(
                    transaction,
                    previous_hash,
                )
            except (TypeError, ValueError, AttributeError):
                return False

            if calculated_hash != transaction_hash:
                return False

            seen_transaction_hashes.add(transaction_hash)
            transactions_by_previous_hash[previous_hash] = transaction

        expected_previous_hash = GENESIS_HASH
        verified_count = 0

        while expected_previous_hash in transactions_by_previous_hash:
            transaction = transactions_by_previous_hash[expected_previous_hash]
            expected_previous_hash = transaction.transaction_hash
            verified_count += 1

        return verified_count == len(transactions)

    @classmethod
    async def verify_chain_stream(
        cls,
        transactions: AsyncIterable[Transaction],
        *,
        expected_wallet_id: UUID,
        expected_count: int,
    ) -> bool:
        """Verify an ordered transaction stream using constant extra memory."""

        if expected_count < 0:
            return False

        expected_previous_hash = GENESIS_HASH
        verified_count = 0

        async for transaction in transactions:
            if verified_count >= expected_count:
                return False

            if transaction.wallet_id != expected_wallet_id:
                return False

            previous_hash = transaction.previous_hash
            transaction_hash = transaction.transaction_hash

            if (
                not isinstance(previous_hash, str)
                or len(previous_hash) != 64
                or any(char not in "0123456789abcdef" for char in previous_hash)
            ):
                return False

            if previous_hash != expected_previous_hash:
                return False

            if (
                not isinstance(transaction_hash, str)
                or len(transaction_hash) != 64
                or any(char not in "0123456789abcdef" for char in transaction_hash)
            ):
                return False

            try:
                calculated_hash = cls.calculate_hash(
                    transaction,
                    previous_hash,
                )
            except (TypeError, ValueError, AttributeError):
                return False

            if calculated_hash != transaction_hash:
                return False

            expected_previous_hash = transaction_hash
            verified_count += 1

        return verified_count == expected_count

