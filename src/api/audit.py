from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_current_user
from src.core.database import get_db
from src.core.exceptions import WalletNotFoundError
from src.models import User
from src.repositories.ledger_audit_repository import LedgerAuditRepository
from src.repositories.wallet_repository import WalletRepository
from src.schemas import (
    LedgerAuditListResponse,
    LedgerAuditResponse,
    LedgerAuditStatus,
)
from src.services.ledger_audit_execution_service import (
    LedgerAuditExecutionService,
)


router = APIRouter(prefix="/wallets", tags=["Ledger Audits"])


def get_wallet_repository() -> WalletRepository:
    """Dependency provider for WalletRepository."""
    return WalletRepository()


def get_ledger_audit_repository() -> LedgerAuditRepository:
    """Dependency provider for LedgerAuditRepository."""
    return LedgerAuditRepository()


def get_ledger_audit_execution_service() -> LedgerAuditExecutionService:
    """Dependency provider for LedgerAuditExecutionService."""
    return LedgerAuditExecutionService()


async def _get_owned_wallet(
    wallet_id: UUID,
    current_user: User,
    db: AsyncSession,
    wallet_repo: WalletRepository,
):
    """Return the wallet only when it belongs to the authenticated user."""

    wallet = await wallet_repo.get_wallet_by_user_id(
        current_user.id,
        db,
    )

    if wallet is None or wallet.id != wallet_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Wallet not found.",
        )

    return wallet


@router.post(
    "/{wallet_id}/audits",
    response_model=LedgerAuditResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Execute wallet ledger integrity audit",
)
async def execute_wallet_ledger_audit(
    wallet_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    wallet_repo: WalletRepository = Depends(get_wallet_repository),
    audit_service: LedgerAuditExecutionService = Depends(
        get_ledger_audit_execution_service
    ),
) -> LedgerAuditResponse:
    """Execute an integrity audit for the authenticated user's wallet."""

    try:
        await _get_owned_wallet(
            wallet_id,
            current_user,
            db,
            wallet_repo,
        )
    except HTTPException:
        raise
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to validate wallet ownership.",
        ) from exc

    try:
        audit = await audit_service.execute_audit(
            wallet_id=wallet_id,
            session=db,
        )
        await db.commit()

    except WalletNotFoundError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Wallet not found.",
        ) from exc

    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to execute wallet ledger audit.",
        ) from exc

    return LedgerAuditResponse.model_validate(audit)


@router.get(
    "/{wallet_id}/audits",
    response_model=LedgerAuditListResponse,
    status_code=status.HTTP_200_OK,
    summary="List wallet ledger audit history",
)
async def list_wallet_ledger_audits(
    wallet_id: UUID,
    audit_status: LedgerAuditStatus | None = Query(
        default=None,
        alias="status",
    ),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    wallet_repo: WalletRepository = Depends(get_wallet_repository),
    audit_repo: LedgerAuditRepository = Depends(
        get_ledger_audit_repository
    ),
) -> LedgerAuditListResponse:
    """List audit records belonging to the authenticated user's wallet."""

    try:
        await _get_owned_wallet(
            wallet_id,
            current_user,
            db,
            wallet_repo,
        )

        audits = await audit_repo.list_for_wallet(
            wallet_id,
            db,
            status=audit_status,
            limit=limit,
            offset=offset,
        )

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve wallet ledger audit history.",
        ) from exc

    return LedgerAuditListResponse(
        items=[
            LedgerAuditResponse.model_validate(audit)
            for audit in audits
        ],
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{wallet_id}/audits/{audit_id}",
    response_model=LedgerAuditResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve wallet ledger audit details",
)
async def get_wallet_ledger_audit(
    wallet_id: UUID,
    audit_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    wallet_repo: WalletRepository = Depends(get_wallet_repository),
    audit_repo: LedgerAuditRepository = Depends(
        get_ledger_audit_repository
    ),
) -> LedgerAuditResponse:
    """Retrieve an audit only when it belongs to the authenticated wallet."""

    try:
        await _get_owned_wallet(
            wallet_id,
            current_user,
            db,
            wallet_repo,
        )

        audit = await audit_repo.get_by_id(
            audit_id,
            db,
        )

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve wallet ledger audit.",
        ) from exc

    if audit is None or audit.wallet_id != wallet_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ledger audit not found.",
        )

    return LedgerAuditResponse.model_validate(audit)
