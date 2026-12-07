from decimal import Decimal
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.schemas.trading import TradeType, validate_decimal_precision


def _reject_float_and_bool(value: Any) -> Any:
    """Reject Python float and bool values before Pydantic Decimal coercion."""
    if isinstance(value, (bool, float)):
        raise ValueError(
            "Financial Decimal fields cannot be bool or binary float; provide Decimal, int, or string."
        )
    return value


class ExecutionStatus(str, Enum):
    """Deterministic simulated fill status for an order."""

    FILLED = "FILLED"
    PARTIAL_FILL = "PARTIAL_FILL"


class MarketMicrostructureParams(BaseModel):
    """Deterministic market microstructure parameters for simulated execution."""

    model_config = ConfigDict(frozen=True)

    spread_bps: Decimal = Field(default=Decimal("10.00000000"), ge=0)
    base_slippage_bps: Decimal = Field(default=Decimal("2.00000000"), ge=0)
    slippage_scale_bps: Decimal = Field(default=Decimal("15.00000000"), ge=0)
    impact_coefficient_bps: Decimal = Field(default=Decimal("25.00000000"), ge=0)
    available_liquidity: Decimal = Field(default=Decimal("1000.00000000"), gt=0)
    adv_quantity: Decimal = Field(default=Decimal("10000.00000000"), gt=0)

    @field_validator(
        "spread_bps",
        "base_slippage_bps",
        "slippage_scale_bps",
        "impact_coefficient_bps",
        "available_liquidity",
        "adv_quantity",
        mode="before",
    )
    @classmethod
    def reject_non_decimal_primitives(cls, value: Any) -> Any:
        """Reject Python bool and float inputs at the schema boundary."""
        return _reject_float_and_bool(value)

    @field_validator(
        "spread_bps",
        "base_slippage_bps",
        "slippage_scale_bps",
        "impact_coefficient_bps",
        "available_liquidity",
        "adv_quantity",
    )
    @classmethod
    def validate_decimal_fields(cls, value: Decimal) -> Decimal:
        """Enforce finite Decimal values within Numeric(24, 8) limits."""
        return validate_decimal_precision(value)


class ExecutionSimulationRequest(BaseModel):
    """Validated input request for deterministic Execution Reality simulation."""

    model_config = ConfigDict(frozen=True)

    side: TradeType
    reference_price: Decimal = Field(gt=0)
    requested_quantity: Decimal = Field(gt=0)
    microstructure: MarketMicrostructureParams = Field(
        default_factory=MarketMicrostructureParams
    )

    @field_validator("reference_price", "requested_quantity", mode="before")
    @classmethod
    def reject_non_decimal_primitives(cls, value: Any) -> Any:
        """Reject Python bool and float inputs at the schema boundary."""
        return _reject_float_and_bool(value)

    @field_validator("reference_price", "requested_quantity")
    @classmethod
    def validate_decimal_fields(cls, value: Decimal) -> Decimal:
        """Enforce finite positive Decimal values within Numeric(24, 8) limits."""
        return validate_decimal_precision(value)


class TradeCostAnalysisBreakdown(BaseModel):
    """Transparent simulated Trade Cost Analysis (TCA) breakdown.

    Benchmark: ``reference_price`` (pre-trade quote midpoint).
    Cost sign convention: positive values always represent adverse execution cost
    (higher execution price for BUY, lower execution price for SELL).
    """

    model_config = ConfigDict(frozen=True)

    side: TradeType
    benchmark_name: Literal["reference_price"] = "reference_price"
    cost_sign_convention: Literal["positive_adverse_cost"] = "positive_adverse_cost"
    reference_price: Decimal
    bid_price: Decimal
    ask_price: Decimal
    effective_execution_price: Decimal
    requested_quantity: Decimal
    filled_quantity: Decimal
    remaining_quantity: Decimal
    fill_ratio: Decimal
    execution_status: ExecutionStatus
    reference_notional: Decimal
    executed_notional: Decimal
    spread_bps: Decimal
    slippage_bps: Decimal
    market_impact_bps: Decimal
    spread_cost: Decimal
    slippage_cost: Decimal
    market_impact_cost: Decimal
    price_rounding_adjustment: Decimal = Decimal("0.00000000")
    implementation_shortfall: Decimal
    implementation_shortfall_bps: Decimal
    is_simulated: Literal[True] = True


class ExecutionSimulationResult(BaseModel):
    """Complete deterministic simulation output for a simulated trade execution."""

    model_config = ConfigDict(frozen=True)

    side: TradeType
    reference_price: Decimal
    bid_price: Decimal
    ask_price: Decimal
    base_execution_price: Decimal
    effective_execution_price: Decimal
    requested_quantity: Decimal
    filled_quantity: Decimal
    remaining_quantity: Decimal
    fill_ratio: Decimal
    execution_status: ExecutionStatus
    executed_notional: Decimal
    spread_bps: Decimal
    slippage_bps: Decimal
    market_impact_bps: Decimal
    tca: TradeCostAnalysisBreakdown
    is_simulated: Literal[True] = True
