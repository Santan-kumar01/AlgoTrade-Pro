from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import (
    AssetNotFoundError,
    InvalidTradeAmountError,
    WalletNotFoundError,
)
from src.models.trade_cost_analysis import TradeCostAnalysis
from src.repositories.trade_cost_analysis_repository import (
    TradeCostAnalysisRepository,
)
from src.repositories.trading_repository import TradingRepository
from src.repositories.wallet_repository import WalletRepository
from src.schemas.execution import ExecutionSimulationRequest
from src.schemas.trade_cost_analysis import (
    SimulationCreateRequest,
    TradeCostAnalysisRecordType,
)
from src.services.execution_reality_service import ExecutionRealityService


class TradeCostAnalysisService:
    """Application service for standalone simulated TCA persistence and retrieval.

    Note: During Day 2, this service persists only standalone ``SIMULATION`` records
    (``transaction_id=None``, ``is_simulated=True``) and never alters wallet balances,
    asset holdings, ledger transactions, transaction hashes, or RiskAuditLog entries.
    """

    def __init__(
        self,
        wallet_repo: WalletRepository | None = None,
        trading_repo: TradingRepository | None = None,
        tca_repo: TradeCostAnalysisRepository | None = None,
        execution_service: ExecutionRealityService | None = None,
    ) -> None:
        self._wallet_repo = (
            wallet_repo if wallet_repo is not None else WalletRepository()
        )
        self._trading_repo = (
            trading_repo if trading_repo is not None else TradingRepository()
        )
        self._tca_repo = (
            tca_repo if tca_repo is not None else TradeCostAnalysisRepository()
        )
        self._execution_service = (
            execution_service
            if execution_service is not None
            else ExecutionRealityService()
        )

    async def simulate_and_persist(
        self,
        *,
        user_id: UUID,
        request: SimulationCreateRequest | ExecutionSimulationRequest,
        session: AsyncSession,
    ) -> TradeCostAnalysis:
        """Run deterministic simulation for an authenticated user and stage a SIMULATION record."""
        if not isinstance(request, (SimulationCreateRequest, ExecutionSimulationRequest)):
            raise TypeError(
                "request must be a validated SimulationCreateRequest or ExecutionSimulationRequest."
            )

        wallet = await self._wallet_repo.get_wallet_by_user_id(user_id, session)
        if wallet is None:
            raise WalletNotFoundError(user_id)

        asset_id = getattr(request, "asset_id", None)
        if asset_id is not None:
            asset = await self._trading_repo.get_asset_by_id(asset_id, session)
            if asset is None:
                raise AssetNotFoundError(asset_id)

        sim_request = ExecutionSimulationRequest(
            side=request.side,
            reference_price=request.reference_price,
            requested_quantity=request.requested_quantity,
            microstructure=request.microstructure,
        )
        simulation = self._execution_service.simulate_execution(sim_request)
        params = request.microstructure
        tca = simulation.tca

        record = TradeCostAnalysis(
            id=uuid4(),
            wallet_id=wallet.id,
            asset_id=asset_id,
            transaction_id=None,
            record_type=TradeCostAnalysisRecordType.SIMULATION.value,
            is_simulated=True,
            side=simulation.side.value,
            execution_status=simulation.execution_status.value,
            benchmark_name=tca.benchmark_name,
            cost_sign_convention=tca.cost_sign_convention,
            reference_price=simulation.reference_price,
            bid_price=simulation.bid_price,
            ask_price=simulation.ask_price,
            base_execution_price=simulation.base_execution_price,
            effective_execution_price=simulation.effective_execution_price,
            requested_quantity=simulation.requested_quantity,
            filled_quantity=simulation.filled_quantity,
            remaining_quantity=simulation.remaining_quantity,
            fill_ratio=simulation.fill_ratio,
            spread_bps=simulation.spread_bps,
            base_slippage_bps=params.base_slippage_bps,
            slippage_scale_bps=params.slippage_scale_bps,
            impact_coefficient_bps=params.impact_coefficient_bps,
            available_liquidity=params.available_liquidity,
            adv_quantity=params.adv_quantity,
            slippage_bps=simulation.slippage_bps,
            market_impact_bps=simulation.market_impact_bps,
            reference_notional=tca.reference_notional,
            executed_notional=tca.executed_notional,
            spread_cost=tca.spread_cost,
            slippage_cost=tca.slippage_cost,
            market_impact_cost=tca.market_impact_cost,
            price_rounding_adjustment=tca.price_rounding_adjustment,
            implementation_shortfall=tca.implementation_shortfall,
            implementation_shortfall_bps=tca.implementation_shortfall_bps,
            created_at=datetime.now(timezone.utc),
        )

        return await self._tca_repo.create(record, session)

    async def list_tca_records(
        self,
        *,
        user_id: UUID,
        session: AsyncSession,
        record_type: str | None = None,
        asset_id: UUID | None = None,
        side: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[TradeCostAnalysis], int]:
        """List ownership-scoped TCA records and total count for the authenticated user."""
        wallet = await self._wallet_repo.get_wallet_by_user_id(user_id, session)
        if wallet is None:
            raise WalletNotFoundError(user_id)

        if start_at is not None and end_at is not None and start_at > end_at:
            raise InvalidTradeAmountError("start_at cannot be after end_at.")

        items = await self._tca_repo.list_for_wallet(
            wallet.id,
            session,
            record_type=record_type,
            asset_id=asset_id,
            side=side,
            start_at=start_at,
            end_at=end_at,
            limit=limit,
            offset=offset,
        )
        total = await self._tca_repo.count_for_wallet(
            wallet.id,
            session,
            record_type=record_type,
            asset_id=asset_id,
            side=side,
            start_at=start_at,
            end_at=end_at,
        )
        return items, total

    async def get_tca_record_by_id(
        self,
        *,
        tca_id: UUID,
        user_id: UUID,
        session: AsyncSession,
    ) -> TradeCostAnalysis | None:
        """Retrieve an ownership-scoped TCA record by ID for the authenticated user."""
        wallet = await self._wallet_repo.get_wallet_by_user_id(user_id, session)
        if wallet is None:
            raise WalletNotFoundError(user_id)

        return await self._tca_repo.get_by_id(tca_id, wallet.id, session)
