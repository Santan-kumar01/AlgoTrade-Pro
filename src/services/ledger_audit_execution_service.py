from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import WalletNotFoundError
from src.models.ledger_audit import LedgerAudit
from src.repositories.ledger_audit_repository import LedgerAuditRepository
from src.repositories.trading_repository import TradingRepository
from src.repositories.wallet_repository import WalletRepository
from src.services.ledger_integrity_service import LedgerIntegrityService


class LedgerAuditExecutionService:
    """Execute and persist wallet ledger integrity audits."""

    def __init__(
        self,
        wallet_repo: WalletRepository | None = None,
        trading_repo: TradingRepository | None = None,
        audit_repo: LedgerAuditRepository | None = None,
    ) -> None:
        self._wallet_repo = wallet_repo or WalletRepository()
        self._trading_repo = trading_repo or TradingRepository()
        self._audit_repo = audit_repo or LedgerAuditRepository()

    async def execute_audit(
        self,
        *,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> LedgerAudit:
        """Verify a wallet ledger and stage its audit result."""

        wallet = await self._wallet_repo.get_wallet_for_update(
            wallet_id,
            session,
        )

        if wallet is None:
            raise WalletNotFoundError(wallet_id)

        audit = LedgerAudit(
            wallet_id=wallet_id,
            status="pending",
            transactions_checked=0,
        )

        await self._audit_repo.create(audit, session)

        transactions = await self._trading_repo.get_transactions_for_wallet(
            wallet_id,
            session,
        )

        audit.transactions_checked = len(transactions)

        chain_valid = LedgerIntegrityService.verify_chain(transactions)

        if chain_valid:
            audit.status = "passed"
            audit.failure_details = None
        else:
            audit.status = "failed"
            audit.failure_details = {
                "error_code": "LEDGER_INTEGRITY_FAILED",
                "message": (
                    "Wallet transaction hash chain verification failed."
                ),
            }

        audit.completed_at = datetime.now(timezone.utc)

        return audit
