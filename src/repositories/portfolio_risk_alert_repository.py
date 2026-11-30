from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PortfolioRiskAlert


class PortfolioRiskAlertRepository:
    """Database operations for persistent portfolio risk alerts."""

    async def create(
        self,
        alert: PortfolioRiskAlert,
        session: AsyncSession,
    ) -> PortfolioRiskAlert:
        """Add an alert to the caller-managed transaction."""

        session.add(alert)
        await session.flush()
        return alert

    async def create_many(
        self,
        alerts: list[PortfolioRiskAlert],
        session: AsyncSession,
    ) -> list[PortfolioRiskAlert]:
        """Add multiple alerts atomically."""

        if not alerts:
            return []

        session.add_all(alerts)
        await session.flush()
        return alerts

    async def get_by_wallet(
        self,
        wallet_id: UUID,
        session: AsyncSession,
        *,
        severity: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[PortfolioRiskAlert]:
        """Retrieve wallet alerts with filters and pagination."""

        if limit < 1 or limit > 500:
            raise ValueError("Limit must be between 1 and 500.")

        if offset < 0:
            raise ValueError("Offset cannot be negative.")

        if severity is not None:
            severity = severity.upper()
            if severity not in {"INFO", "WARNING", "CRITICAL"}:
                raise ValueError("Invalid alert severity.")

        if start_at is not None and end_at is not None:
            if start_at > end_at:
                raise ValueError("start_at cannot be after end_at.")

        statement = select(PortfolioRiskAlert).where(
            PortfolioRiskAlert.wallet_id == wallet_id,
        )

        if severity is not None:
            statement = statement.where(
                PortfolioRiskAlert.severity == severity,
            )

        if start_at is not None:
            statement = statement.where(
                PortfolioRiskAlert.created_at >= start_at,
            )

        if end_at is not None:
            statement = statement.where(
                PortfolioRiskAlert.created_at <= end_at,
            )

        statement = (
            statement
            .order_by(
                PortfolioRiskAlert.created_at.desc(),
                PortfolioRiskAlert.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )

        result = await session.execute(statement)
        return list(result.scalars().all())
