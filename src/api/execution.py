from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.session import SessionTransactionOrigin

from src.api.deps import get_current_user
from src.core.database import get_db
from src.core.exceptions import (
    AssetNotFoundError,
    InvalidTradeAmountError,
    TradingEngineException,
    WalletNotFoundError,
)
from src.models import User
from src.schemas import (
    SimulationCreateRequest,
    TradeCostAnalysisListResponse,
    TradeCostAnalysisRecordResponse,
    TradeCostAnalysisRecordType,
    TradeType,
)
from src.services.trade_cost_analysis_service import TradeCostAnalysisService

router = APIRouter(prefix="/execution", tags=["Execution Reality"])


def get_trade_cost_analysis_service() -> TradeCostAnalysisService:
    """Dependency provider for TradeCostAnalysisService."""
    return TradeCostAnalysisService()


def _validate_tz_aware(value: datetime | None, field_name: str) -> None:
    """Reject naive datetimes lacking timezone offset information."""
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{field_name} must include a timezone.",
        )


def _has_caller_managed_transaction(db: AsyncSession) -> bool:
    """Return True when an external caller already opened a non-autobegin or nested transaction."""
    if not isinstance(db, AsyncSession):
        return False
    if db.sync_session.get_nested_transaction() is not None:
        return True
    sync_tx = db.sync_session.get_transaction()
    return (
        sync_tx is not None
        and isinstance(getattr(sync_tx, "origin", None), SessionTransactionOrigin)
        and sync_tx.origin is not SessionTransactionOrigin.AUTOBEGIN
    )


@router.post(
    "/simulations",
    response_model=TradeCostAnalysisRecordResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Run and persist simulated execution and TCA breakdown",
)
async def create_execution_simulation(
    request: SimulationCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    tca_service: TradeCostAnalysisService = Depends(
        get_trade_cost_analysis_service
    ),
) -> TradeCostAnalysisRecordResponse:
    """Run deterministic Execution Reality simulation and persist a SIMULATION TCA record."""
    caller_managed_tx = _has_caller_managed_transaction(db)
    try:
        if caller_managed_tx:
            async with db.begin_nested():
                record = await tca_service.simulate_and_persist(
                    user_id=current_user.id,
                    request=request,
                    session=db,
                )
        else:
            record = await tca_service.simulate_and_persist(
                user_id=current_user.id,
                request=request,
                session=db,
            )
            await db.commit()
    except (WalletNotFoundError, AssetNotFoundError) as exc:
        if not caller_managed_tx:
            await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc
    except (InvalidTradeAmountError, TradingEngineException) as exc:
        if not caller_managed_tx:
            await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.message,
        ) from exc
    except IntegrityError as exc:
        if not caller_managed_tx:
            await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Trade cost analysis record conflicts with existing constraints.",
        ) from exc
    except Exception as exc:
        if not caller_managed_tx:
            await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to execute and persist simulation.",
        ) from exc

    return TradeCostAnalysisRecordResponse.model_validate(record)


@router.get(
    "/tca",
    response_model=TradeCostAnalysisListResponse,
    status_code=status.HTTP_200_OK,
    summary="List Trade Cost Analysis records",
)
async def list_tca_records(
    record_type: TradeCostAnalysisRecordType | None = Query(default=None),
    asset_id: UUID | None = Query(default=None),
    side: TradeType | None = Query(default=None),
    start_at: datetime | None = Query(default=None),
    end_at: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    tca_service: TradeCostAnalysisService = Depends(
        get_trade_cost_analysis_service
    ),
) -> TradeCostAnalysisListResponse:
    """List TCA records belonging to the authenticated user's wallet."""
    _validate_tz_aware(start_at, "start_at")
    _validate_tz_aware(end_at, "end_at")

    if start_at is not None and end_at is not None and start_at > end_at:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="start_at cannot be after end_at.",
        )

    try:
        items, total = await tca_service.list_tca_records(
            user_id=current_user.id,
            session=db,
            record_type=record_type.value if record_type else None,
            asset_id=asset_id,
            side=side.value if side else None,
            start_at=start_at,
            end_at=end_at,
            limit=limit,
            offset=offset,
        )
    except WalletNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc
    except (InvalidTradeAmountError, TradingEngineException, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=getattr(exc, "message", str(exc)),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve trade cost analysis records.",
        ) from exc

    return TradeCostAnalysisListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[
            TradeCostAnalysisRecordResponse.model_validate(item)
            for item in items
        ],
    )


@router.get(
    "/tca/{tca_id}",
    response_model=TradeCostAnalysisRecordResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Trade Cost Analysis record by ID",
)
async def get_tca_record_by_id(
    tca_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    tca_service: TradeCostAnalysisService = Depends(
        get_trade_cost_analysis_service
    ),
) -> TradeCostAnalysisRecordResponse:
    """Retrieve a specific TCA record only when it belongs to the authenticated user's wallet."""
    try:
        record = await tca_service.get_tca_record_by_id(
            tca_id=tca_id,
            user_id=current_user.id,
            session=db,
        )
    except WalletNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve trade cost analysis record.",
        ) from exc

    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Trade cost analysis record not found.",
        )

    return TradeCostAnalysisRecordResponse.model_validate(record)
