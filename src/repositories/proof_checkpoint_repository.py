from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.proof_checkpoint import ProofCheckpoint


class ProofCheckpointRepository:
    """Database operations for Proof-of-Trade checkpoints."""

    async def create(
        self,
        checkpoint: ProofCheckpoint,
        session: AsyncSession,
    ) -> ProofCheckpoint:
        """Persist a new signed checkpoint within the active database transaction."""
        session.add(checkpoint)
        await session.flush()
        return checkpoint

    async def get_by_id(
        self,
        checkpoint_id: UUID,
        session: AsyncSession,
    ) -> ProofCheckpoint | None:
        """Retrieve a checkpoint by primary key."""
        statement = select(ProofCheckpoint).where(
            ProofCheckpoint.id == checkpoint_id
        )
        result = await session.execute(statement)
        return result.scalar_one_or_none()

    async def get_latest_for_wallet(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> ProofCheckpoint | None:
        """Retrieve the highest-sequence checkpoint for a specific wallet."""
        statement = (
            select(ProofCheckpoint)
            .where(ProofCheckpoint.wallet_id == wallet_id)
            .order_by(ProofCheckpoint.sequence_number.desc())
            .limit(1)
        )
        result = await session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_wallet_and_sequence(
        self,
        wallet_id: UUID,
        sequence_number: int,
        session: AsyncSession,
    ) -> ProofCheckpoint | None:
        """Retrieve a checkpoint for a wallet by exact sequence number."""
        statement = select(ProofCheckpoint).where(
            ProofCheckpoint.wallet_id == wallet_id,
            ProofCheckpoint.sequence_number == sequence_number,
        )
        result = await session.execute(statement)
        return result.scalar_one_or_none()

    async def list_for_wallet(
        self,
        wallet_id: UUID,
        session: AsyncSession,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ProofCheckpoint]:
        """List checkpoints belonging to a wallet ordered by sequence ascending."""
        statement = (
            select(ProofCheckpoint)
            .where(ProofCheckpoint.wallet_id == wallet_id)
            .order_by(ProofCheckpoint.sequence_number.asc())
            .limit(limit)
            .offset(offset)
        )
        result = await session.execute(statement)
        return list(result.scalars().all())

