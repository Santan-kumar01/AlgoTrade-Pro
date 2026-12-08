from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_current_user
from src.core.database import get_db
from src.core.exceptions import (
    CheckpointIntegrityError,
    DuplicateCheckpointError,
    EmptyCheckpointRangeError,
    InvalidCheckpointSequenceError,
    ProofOfTradeError,
    ProofSigningConfigurationError,
    TransactionNotFoundError,
    WalletNotFoundError,
)
from src.models import User
from src.repositories.proof_checkpoint_repository import ProofCheckpointRepository
from src.repositories.wallet_repository import WalletRepository
from src.schemas import (
    LedgerVerificationResponse,
    ProofCheckpointGenerateRequest,
    ProofCheckpointResponse,
    ProofCheckpointVerificationResponse,
    TradeVerificationResponse,
)
from src.services.proof_checkpoint_service import ProofCheckpointService
from src.services.proof_verification_service import ProofVerificationService

router = APIRouter(prefix="/proof", tags=["Proof of Trade"])


def get_wallet_repository() -> WalletRepository:
    """Dependency provider for WalletRepository."""
    return WalletRepository()


def get_proof_checkpoint_repository() -> ProofCheckpointRepository:
    """Dependency provider for ProofCheckpointRepository."""
    return ProofCheckpointRepository()


def get_proof_checkpoint_service() -> ProofCheckpointService:
    """Dependency provider for ProofCheckpointService."""
    return ProofCheckpointService()


def get_proof_verification_service() -> ProofVerificationService:
    """Dependency provider for ProofVerificationService."""
    return ProofVerificationService()


@router.post(
    "/checkpoints",
    response_model=ProofCheckpointResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate signed Proof-of-Trade checkpoint",
)
async def generate_proof_checkpoint(
    request: ProofCheckpointGenerateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    wallet_repo: WalletRepository = Depends(get_wallet_repository),
    proof_checkpoint_service: ProofCheckpointService = Depends(
        get_proof_checkpoint_service
    ),
) -> ProofCheckpointResponse:
    """Generate and persist a signed checkpoint for the authenticated user's wallet."""
    try:
        wallet = await wallet_repo.get_wallet_by_user_id(current_user.id, db)
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to generate Proof-of-Trade checkpoint.",
        ) from exc

    if wallet is None or wallet.id != request.wallet_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Wallet not found.",
        )

    try:
        checkpoint = await proof_checkpoint_service.generate_checkpoint(
            wallet_id=request.wallet_id,
            sequence_number=request.sequence_number,
            session=db,
        )
        await db.commit()
    except WalletNotFoundError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Wallet not found.",
        ) from exc
    except (EmptyCheckpointRangeError, InvalidCheckpointSequenceError) as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.message,
        ) from exc
    except (DuplicateCheckpointError, CheckpointIntegrityError) as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=exc.message,
        ) from exc
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A checkpoint already exists for this wallet and sequence number.",
        ) from exc
    except ProofSigningConfigurationError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Proof-of-Trade signing service is unavailable.",
        ) from exc
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to generate Proof-of-Trade checkpoint.",
        ) from exc

    return ProofCheckpointResponse.model_validate(checkpoint)


@router.get(
    "/checkpoints/{checkpoint_id}/verify",
    response_model=ProofCheckpointVerificationResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify Proof-of-Trade checkpoint signature and ledger integrity",
)
async def verify_proof_checkpoint(
    checkpoint_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    wallet_repo: WalletRepository = Depends(get_wallet_repository),
    checkpoint_repo: ProofCheckpointRepository = Depends(
        get_proof_checkpoint_repository
    ),
    proof_checkpoint_service: ProofCheckpointService = Depends(
        get_proof_checkpoint_service
    ),
) -> ProofCheckpointVerificationResponse:
    """Verify a Proof-of-Trade checkpoint owned by the authenticated user."""
    try:
        wallet = await wallet_repo.get_wallet_by_user_id(current_user.id, db)
        checkpoint = await checkpoint_repo.get_by_id(checkpoint_id, db)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to verify Proof-of-Trade checkpoint.",
        ) from exc

    if (
        wallet is None
        or checkpoint is None
        or checkpoint.wallet_id != wallet.id
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Checkpoint not found.",
        )

    try:
        return await proof_checkpoint_service.verify_checkpoint(
            checkpoint_id=checkpoint_id,
            session=db,
            verify_ledger=True,
        )
    except ProofSigningConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Proof-of-Trade signing service is unavailable.",
        ) from exc
    except ProofOfTradeError as exc:
        if exc.error_code == "CHECKPOINT_NOT_FOUND":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Checkpoint not found.",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to verify Proof-of-Trade checkpoint.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to verify Proof-of-Trade checkpoint.",
        ) from exc


@router.get(
    "/trades/{transaction_id}/verify",
    response_model=TradeVerificationResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify individual trade integrity and hash-chain linkage",
)
async def verify_trade_record(
    transaction_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    wallet_repo: WalletRepository = Depends(get_wallet_repository),
    proof_verification_service: ProofVerificationService = Depends(
        get_proof_verification_service
    ),
) -> TradeVerificationResponse:
    """Verify a single trade belonging to the authenticated user's wallet."""
    try:
        wallet = await wallet_repo.get_wallet_by_user_id(current_user.id, db)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to verify trade record.",
        ) from exc

    if wallet is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found.",
        )

    try:
        return await proof_verification_service.verify_trade(
            transaction_id=transaction_id,
            wallet_id=wallet.id,
            session=db,
        )
    except TransactionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found.",
        ) from exc
    except ProofSigningConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Proof-of-Trade signing service is unavailable.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to verify trade record.",
        ) from exc


@router.get(
    "/ledger/verify",
    response_model=LedgerVerificationResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify wallet ledger hash chain and all checkpoints",
)
async def verify_wallet_ledger(
    wallet_id: UUID | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    wallet_repo: WalletRepository = Depends(get_wallet_repository),
    proof_verification_service: ProofVerificationService = Depends(
        get_proof_verification_service
    ),
) -> LedgerVerificationResponse:
    """Verify full transaction hash-chain and checkpoint integrity for the user's wallet."""
    try:
        wallet = await wallet_repo.get_wallet_by_user_id(current_user.id, db)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to verify wallet ledger.",
        ) from exc

    if wallet is None or (wallet_id is not None and wallet.id != wallet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Wallet not found.",
        )

    try:
        return await proof_verification_service.verify_ledger(
            wallet_id=wallet.id,
            session=db,
        )
    except ProofSigningConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Proof-of-Trade signing service is unavailable.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to verify wallet ledger.",
        ) from exc