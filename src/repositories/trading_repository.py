from collections.abc import AsyncIterator
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import and_, case, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from src.models import Asset, Transaction


class TradingRepository:
    """Database operations for simulated trading."""

    async def get_asset_by_id(
        self,
        asset_id: UUID,
        session: AsyncSession,
    ) -> Asset | None:
        """Retrieve an asset by its ID."""

        statement = select(Asset).where(Asset.id == asset_id)
        result = await session.execute(statement)
        return result.scalar_one_or_none()
    async def get_assets_by_ids(
        self,
        asset_ids: set[UUID],
        session: AsyncSession,
    ) -> list[Asset]:
        """Retrieve multiple assets in a single database query."""

        if not asset_ids:
            return []

        statement = select(Asset).where(Asset.id.in_(asset_ids))
        result = await session.execute(statement)
        return list(result.scalars().all())

    async def get_asset_by_symbol(
        self,
        symbol: str,
        session: AsyncSession,
    ) -> Asset | None:
        """Retrieve an asset by its trading symbol."""

        statement = select(Asset).where(
            func.upper(Asset.symbol) == symbol.upper()
        )
        result = await session.execute(statement)
        return result.scalar_one_or_none()
    async def get_net_holdings(
        self,
        wallet_id: UUID,
        asset_id: UUID,
        session: AsyncSession,
    ) -> Decimal:
        """Calculate net asset holdings from the transaction ledger."""

        bought_quantity = (
            select(
                func.coalesce(
                    func.sum(Transaction.quantity),
                    Decimal("0"),
                )
            )
            .where(
                Transaction.wallet_id == wallet_id,
                Transaction.asset_id == asset_id,
                Transaction.transaction_type == "BUY",
            )
            .scalar_subquery()
        )

        sold_quantity = (
            select(
                func.coalesce(
                    func.sum(Transaction.quantity),
                    Decimal("0"),
                )
            )
            .where(
                Transaction.wallet_id == wallet_id,
                Transaction.asset_id == asset_id,
                Transaction.transaction_type == "SELL",
            )
            .scalar_subquery()
        )

        statement = select(bought_quantity - sold_quantity)
        result = await session.execute(statement)

        return result.scalar_one() or Decimal("0")

    async def get_latest_transaction_hash(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> str | None:
        """Find the hash-chain head using transaction hash linkage."""

        statement = (
            select(Transaction.transaction_hash)
            .where(
                Transaction.wallet_id == wallet_id,
                ~Transaction.transaction_hash.in_(
                    select(Transaction.previous_hash).where(
                        Transaction.wallet_id == wallet_id
                    )
                ),
            )
            .limit(2)
        )

        result = await session.execute(statement)
        heads = result.scalars().all()

        if len(heads) > 1:
            raise ValueError("Wallet ledger contains multiple chain heads.")

        return heads[0] if heads else None

    async def create_transaction(
        self,
        transaction: Transaction,
        session: AsyncSession,
    ) -> Transaction:
        """Stage a transaction in the caller's database transaction."""

        session.add(transaction)
        return transaction

    async def count_transactions_for_wallet(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> int:
        """Count all transactions belonging to a wallet."""

        statement = (
            select(func.count())
            .select_from(Transaction)
            .where(Transaction.wallet_id == wallet_id)
        )

        result = await session.execute(statement)
        return result.scalar_one()

    async def has_duplicate_previous_hash(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> bool:
        """Detect forks by checking duplicate predecessor hashes."""

        statement = (
            select(Transaction.previous_hash)
            .where(Transaction.wallet_id == wallet_id)
            .group_by(Transaction.previous_hash)
            .having(func.count() > 1)
            .limit(1)
        )

        result = await session.execute(statement)
        return result.scalar_one_or_none() is not None
    async def stream_transactions_for_wallet_chain(
        self,
        wallet_id: UUID,
        session: AsyncSession,
        *,
        genesis_hash: str,
        max_transactions: int,
        batch_size: int = 500,
    ) -> AsyncIterator[Transaction]:
        """Stream a wallet chain in predecessor-to-successor order."""

        if max_transactions < 0:
            raise ValueError("max_transactions cannot be negative.")

        if batch_size < 1:
            raise ValueError("batch_size must be greater than zero.")

        if max_transactions == 0:
            return

        chain = (
            select(
                Transaction.id.label("transaction_id"),
                literal(1).label("depth"),
            )
            .where(
                Transaction.wallet_id == wallet_id,
                Transaction.previous_hash == genesis_hash,
            )
            .cte("ledger_chain", recursive=True)
        )

        parent = aliased(Transaction)
        child = aliased(Transaction)

        recursive_term = (
            select(
                child.id.label("transaction_id"),
                (chain.c.depth + 1).label("depth"),
            )
            .select_from(chain)
            .join(
                parent,
                parent.id == chain.c.transaction_id,
            )
            .join(
                child,
                and_(
                    child.wallet_id == wallet_id,
                    child.previous_hash == parent.transaction_hash,
                ),
            )
            .where(chain.c.depth < max_transactions)
        )

        chain = chain.union_all(recursive_term)

        statement = (
            select(Transaction)
            .join(
                chain,
                Transaction.id == chain.c.transaction_id,
            )
            .where(Transaction.wallet_id == wallet_id)
            .order_by(chain.c.depth.asc())
            .execution_options(
                stream_results=True,
                yield_per=batch_size,
            )
        )

        result = await session.stream_scalars(statement)

        try:
            async for transaction in result:
                yield transaction
        finally:
            await result.close()
    async def get_transactions_for_wallet(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> list[Transaction]:
        """Retrieve wallet transactions in chronological order."""

        statement = (
            select(Transaction)
            .where(Transaction.wallet_id == wallet_id)
            .order_by(
                Transaction.created_at.asc(),
                Transaction.id.asc(),
            )
        )

        result = await session.execute(statement)
        return list(result.scalars().all())

    async def get_transaction_history(
        self,
        wallet_id: UUID,
        session: AsyncSession,
        *,
        asset_id: UUID | None = None,
        transaction_type: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[tuple[Transaction, Asset]]:
        """Retrieve paginated transaction records joined with asset details in descending order."""
        statement = (
            select(Transaction, Asset)
            .join(Asset, Transaction.asset_id == Asset.id)
            .where(Transaction.wallet_id == wallet_id)
        )

        if asset_id is not None:
            statement = statement.where(Transaction.asset_id == asset_id)

        if transaction_type is not None:
            statement = statement.where(
                Transaction.transaction_type == transaction_type.upper()
            )

        if start_at is not None:
            statement = statement.where(Transaction.created_at >= start_at)

        if end_at is not None:
            statement = statement.where(Transaction.created_at <= end_at)

        statement = (
            statement.order_by(
                Transaction.created_at.desc(),
                Transaction.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )

        result = await session.execute(statement)
        return list(result.tuples().all())

    async def count_transaction_history(
        self,
        wallet_id: UUID,
        session: AsyncSession,
        *,
        asset_id: UUID | None = None,
        transaction_type: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> int:
        """Count total transactions matching the specified criteria for pagination."""
        statement = (
            select(func.count(Transaction.id))
            .where(Transaction.wallet_id == wallet_id)
        )

        if asset_id is not None:
            statement = statement.where(Transaction.asset_id == asset_id)

        if transaction_type is not None:
            statement = statement.where(
                Transaction.transaction_type == transaction_type.upper()
            )

        if start_at is not None:
            statement = statement.where(Transaction.created_at >= start_at)

        if end_at is not None:
            statement = statement.where(Transaction.created_at <= end_at)

        result = await session.execute(statement)
        return result.scalar_one() or 0

    async def get_transaction_by_id(
        self,
        transaction_id: UUID,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> tuple[Transaction, Asset] | None:
        """Retrieve a single transaction with its asset metadata by ID and wallet ID."""
        statement = (
            select(Transaction, Asset)
            .join(Asset, Transaction.asset_id == Asset.id)
            .where(
                Transaction.id == transaction_id,
                Transaction.wallet_id == wallet_id,
            )
        )
        result = await session.execute(statement)
        row = result.tuples().first()
        return row if row is not None else None

    async def get_all_net_holdings(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> dict[UUID, Decimal]:
        """Aggregate net positive holdings across all assets for a wallet in SQL."""
        statement = (
            select(
                Transaction.asset_id,
                func.sum(
                    case(
                        (Transaction.transaction_type == "BUY", Transaction.quantity),
                        (Transaction.transaction_type == "SELL", -Transaction.quantity),
                        else_=Decimal("0"),
                    )
                ).label("net_quantity"),
            )
            .where(Transaction.wallet_id == wallet_id)
            .group_by(Transaction.asset_id)
            .having(
                func.sum(
                    case(
                        (Transaction.transaction_type == "BUY", Transaction.quantity),
                        (Transaction.transaction_type == "SELL", -Transaction.quantity),
                        else_=Decimal("0"),
                    )
                ) > Decimal("0")
            )
        )
        result = await session.execute(statement)
        return {asset_id: net_qty for asset_id, net_qty in result.tuples().all()}

    async def get_transaction_by_idempotency_key(
        self,
        wallet_id: UUID,
        idempotency_key: str,
        session: AsyncSession,
    ) -> Transaction | None:
        """Retrieve a transaction for a wallet by its client idempotency key."""
        if not idempotency_key:
            return None

        statement = select(Transaction).where(
            Transaction.wallet_id == wallet_id,
            Transaction.idempotency_key == idempotency_key,
        )
        result = await session.execute(statement)
        return result.scalar_one_or_none()
