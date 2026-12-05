from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.ledger_audit import LedgerAudit


class LedgerAuditRepository:
    """Database operations for persistent wallet ledger audits."""

    VALID_STATUSES = {"pending", "passed", "failed"}
    MAX_LIMIT = 500

    async def create(
        self,
        audit: LedgerAudit,
        session: AsyncSession,
    ) -> LedgerAudit:
        """Stage and flush a new ledger audit in the active transaction."""
        session.add(audit)
        await session.flush()
        return audit

    async def get_by_id(
        self,
        audit_id: UUID,
        session: AsyncSession,
    ) -> LedgerAudit | None:
        """Retrieve a ledger audit by its primary key."""
        statement = select(LedgerAudit).where(
            LedgerAudit.id == audit_id
        )
        result = await session.execute(statement)
        return result.scalar_one_or_none()

    async def list_for_wallet(
        self,
        wallet_id: UUID,
        session: AsyncSession,
        *,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[LedgerAudit]:
        """List wallet audits, newest first, with optional status filtering."""
        if not 1 <= limit <= self.MAX_LIMIT:
            raise ValueError(
                f"Limit must be between 1 and {self.MAX_LIMIT}"
            )

        if offset < 0:
            raise ValueError("Offset cannot be negative")

        if status is not None:
            status = status.lower()
            if status not in self.VALID_STATUSES:
                raise ValueError("Invalid ledger audit status")

        statement = select(LedgerAudit).where(
            LedgerAudit.wallet_id == wallet_id
        )

        if status is not None:
            statement = statement.where(LedgerAudit.status == status)

        statement = (
            statement
            .order_by(
                LedgerAudit.started_at.desc(),
                LedgerAudit.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )

        result = await session.execute(statement)
        return list(result.scalars().all())
