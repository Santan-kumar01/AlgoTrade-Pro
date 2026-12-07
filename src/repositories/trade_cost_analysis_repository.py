from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.trade_cost_analysis import TradeCostAnalysis


class TradeCostAnalysisRepository:
    """Database operations for persisted Trade Cost Analysis (TCA) records."""

    VALID_RECORD_TYPES = {"SIMULATION", "EXECUTED_TRADE"}
    VALID_SIDES = {"BUY", "SELL"}
    MAX_LIMIT = 100

    @classmethod
    def _validate_and_apply_filters(
        cls,
        statement,
        *,
        wallet_id: UUID,
        record_type: str | None = None,
        asset_id: UUID | None = None,
        side: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ):
        """Validate filter parameters and attach ownership-scoped WHERE clauses."""
        statement = statement.where(TradeCostAnalysis.wallet_id == wallet_id)

        if record_type is not None:
            normalized_type = record_type.upper()
            if normalized_type not in cls.VALID_RECORD_TYPES:
                raise ValueError("Invalid TCA record type.")
            statement = statement.where(
                TradeCostAnalysis.record_type == normalized_type
            )

        if asset_id is not None:
            statement = statement.where(TradeCostAnalysis.asset_id == asset_id)

        if side is not None:
            normalized_side = side.upper()
            if normalized_side not in cls.VALID_SIDES:
                raise ValueError("Invalid trade side.")
            statement = statement.where(TradeCostAnalysis.side == normalized_side)

        if start_at is not None and end_at is not None and start_at > end_at:
            raise ValueError("start_at cannot be after end_at.")

        if start_at is not None:
            statement = statement.where(TradeCostAnalysis.created_at >= start_at)

        if end_at is not None:
            statement = statement.where(TradeCostAnalysis.created_at <= end_at)

        return statement

    async def create(
        self,
        record: TradeCostAnalysis,
        session: AsyncSession,
    ) -> TradeCostAnalysis:
        """Stage and flush a new TCA record within the active transaction."""
        session.add(record)
        await session.flush()
        return record

    async def get_by_id(
        self,
        tca_id: UUID,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> TradeCostAnalysis | None:
        """Retrieve a TCA record only when it belongs to the specified wallet."""
        statement = select(TradeCostAnalysis).where(
            TradeCostAnalysis.id == tca_id,
            TradeCostAnalysis.wallet_id == wallet_id,
        )
        result = await session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_transaction_id(
        self,
        transaction_id: UUID,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> TradeCostAnalysis | None:
        """Retrieve a TCA record linked to a specific transaction owned by the wallet."""
        statement = select(TradeCostAnalysis).where(
            TradeCostAnalysis.transaction_id == transaction_id,
            TradeCostAnalysis.wallet_id == wallet_id,
        )
        result = await session.execute(statement)
        return result.scalar_one_or_none()

    async def list_for_wallet(
        self,
        wallet_id: UUID,
        session: AsyncSession,
        *,
        record_type: str | None = None,
        asset_id: UUID | None = None,
        side: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[TradeCostAnalysis]:
        """List wallet TCA records, newest first, with filtering and pagination."""
        if not 1 <= limit <= self.MAX_LIMIT:
            raise ValueError(
                f"Limit must be between 1 and {self.MAX_LIMIT}."
            )

        if offset < 0:
            raise ValueError("Offset cannot be negative.")

        statement = self._validate_and_apply_filters(
            select(TradeCostAnalysis),
            wallet_id=wallet_id,
            record_type=record_type,
            asset_id=asset_id,
            side=side,
            start_at=start_at,
            end_at=end_at,
        )

        statement = (
            statement.order_by(
                TradeCostAnalysis.created_at.desc(),
                TradeCostAnalysis.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )

        result = await session.execute(statement)
        return list(result.scalars().all())

    async def count_for_wallet(
        self,
        wallet_id: UUID,
        session: AsyncSession,
        *,
        record_type: str | None = None,
        asset_id: UUID | None = None,
        side: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> int:
        """Count total wallet TCA records matching the given filters."""
        statement = self._validate_and_apply_filters(
            select(func.count(TradeCostAnalysis.id)),
            wallet_id=wallet_id,
            record_type=record_type,
            asset_id=asset_id,
            side=side,
            start_at=start_at,
            end_at=end_at,
        )

        result = await session.execute(statement)
        return result.scalar_one() or 0
