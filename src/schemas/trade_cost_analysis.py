from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.schemas.execution import ExecutionSimulationRequest, ExecutionStatus
from src.schemas.trading import TradeType


class TradeCostAnalysisRecordType(str, Enum):
    """Distinguishes persisted standalone simulations from executed-trade TCA records."""

    SIMULATION = "SIMULATION"
    EXECUTED_TRADE = "EXECUTED_TRADE"


class SimulationCreateRequest(ExecutionSimulationRequest):
    """Request payload for running and persisting a standalone Execution Reality simulation."""

    asset_id: UUID | None = None


class TradeCostAnalysisRecordResponse(BaseModel):
    """Public serialized view of a persisted Trade Cost Analysis record."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    wallet_id: UUID
    asset_id: UUID | None = None
    transaction_id: UUID | None = None
    record_type: TradeCostAnalysisRecordType
    is_simulated: bool
    side: TradeType
    execution_status: ExecutionStatus
    benchmark_name: Literal["reference_price"] = "reference_price"
    cost_sign_convention: Literal["positive_adverse_cost"] = "positive_adverse_cost"
    reference_price: Decimal
    bid_price: Decimal
    ask_price: Decimal
    base_execution_price: Decimal
    effective_execution_price: Decimal
    requested_quantity: Decimal
    filled_quantity: Decimal
    remaining_quantity: Decimal
    fill_ratio: Decimal
    spread_bps: Decimal
    base_slippage_bps: Decimal
    slippage_scale_bps: Decimal
    impact_coefficient_bps: Decimal
    available_liquidity: Decimal
    adv_quantity: Decimal
    slippage_bps: Decimal
    market_impact_bps: Decimal
    reference_notional: Decimal
    executed_notional: Decimal
    spread_cost: Decimal
    slippage_cost: Decimal
    market_impact_cost: Decimal
    price_rounding_adjustment: Decimal
    implementation_shortfall: Decimal
    implementation_shortfall_bps: Decimal
    created_at: datetime


class TradeCostAnalysisListResponse(BaseModel):
    """Paginated list response of wallet Trade Cost Analysis records."""

    model_config = ConfigDict(from_attributes=True)

    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0)
    items: list[TradeCostAnalysisRecordResponse]
