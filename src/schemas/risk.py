from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RiskDecision(str, Enum):
    """Structured decision returned by Risk Guardian rules."""

    ALLOW = "ALLOW"
    WARN = "WARN"
    BLOCK = "BLOCK"


class RiskReasonCode(str, Enum):
    """Standardized reason codes for Risk Guardian decisions."""

    ORDER_NOTIONAL_EXCEEDED = "ORDER_NOTIONAL_EXCEEDED"
    ORDER_NOTIONAL_APPROACHING_LIMIT = "ORDER_NOTIONAL_APPROACHING_LIMIT"
    ASSET_EXPOSURE_EXCEEDED = "ASSET_EXPOSURE_EXCEEDED"
    ASSET_EXPOSURE_APPROACHING_LIMIT = "ASSET_EXPOSURE_APPROACHING_LIMIT"
    DAILY_LOSS_LIMIT_EXCEEDED = "DAILY_LOSS_LIMIT_EXCEEDED"
    DAILY_LOSS_LIMIT_APPROACHING = "DAILY_LOSS_LIMIT_APPROACHING"
    TRADING_FREQUENCY_EXCEEDED = "TRADING_FREQUENCY_EXCEEDED"
    CONSECUTIVE_LOSS_COOLDOWN_ACTIVE = "CONSECUTIVE_LOSS_COOLDOWN_ACTIVE"
    DUPLICATE_ORDER_DETECTED = "DUPLICATE_ORDER_DETECTED"
    STALE_MARKET_PRICE = "STALE_MARKET_PRICE"
    PRICE_DEVIATION_EXCEEDED = "PRICE_DEVIATION_EXCEEDED"
    FAVORABLE_PRICE_ADJUSTED_TO_MARKET = "FAVORABLE_PRICE_ADJUSTED_TO_MARKET"


class RiskViolationDetail(BaseModel):
    """Detailed breakdown of an individual rule evaluation result."""

    rule_name: str
    reason_code: str
    message: str
    threshold: Decimal | int | None = None
    actual_value: Decimal | int | None = None


class RiskEvaluationResult(BaseModel):
    """Aggregate evaluation result across all rules."""

    decision: RiskDecision
    is_allowed: bool
    violations: list[RiskViolationDetail] = Field(default_factory=list)
    warnings: list[RiskViolationDetail] = Field(default_factory=list)
    execution_price: Decimal | None = None
    execution_notional: Decimal | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RiskPolicyBase(BaseModel):
    """Base schema for risk management policies."""

    max_order_notional: Decimal = Field(
        default=Decimal("50000.00000000"),
        gt=0,
        description="Maximum permitted notional per single order",
    )
    max_asset_exposure_pct: Decimal = Field(
        default=Decimal("30.00"),
        gt=0,
        le=100,
        description="Maximum portfolio allocation percentage for a single asset",
    )
    daily_loss_limit: Decimal = Field(
        default=Decimal("10000.00000000"),
        gt=0,
        description="Maximum cumulative net realized loss per UTC calendar day",
    )
    max_trades_per_minute: int = Field(
        default=10,
        gt=0,
        description="Maximum permitted transactions per 60-second window",
    )
    consecutive_loss_threshold: int = Field(
        default=3,
        gt=0,
        description="Number of consecutive losing lifecycles before triggering cooldown",
    )
    cooldown_period_seconds: int = Field(
        default=300,
        gt=0,
        description="Duration of mandatory cooldown in seconds",
    )
    duplicate_order_window_seconds: int = Field(
        default=5,
        ge=0,
        description="Time window in seconds to detect duplicate order executions",
    )
    max_price_deviation_pct: Decimal = Field(
        default=Decimal("5.00"),
        gt=0,
        le=100,
        description="Maximum adverse price deviation percentage against market quote",
    )
    max_quote_age_seconds: int = Field(
        default=60,
        gt=0,
        description="Maximum acceptable age of reference price quote in seconds",
    )
    is_active: bool = Field(default=True, description="Whether this policy is active")


class RiskPolicyCreate(RiskPolicyBase):
    """Schema for creating a user or global risk policy."""

    user_id: UUID | None = None
    is_global: bool = False


class RiskPolicyUpdate(BaseModel):
    """Schema for updating an existing risk policy."""

    max_order_notional: Decimal | None = Field(default=None, gt=0)
    max_asset_exposure_pct: Decimal | None = Field(default=None, gt=0, le=100)
    daily_loss_limit: Decimal | None = Field(default=None, gt=0)
    max_trades_per_minute: int | None = Field(default=None, gt=0)
    consecutive_loss_threshold: int | None = Field(default=None, gt=0)
    cooldown_period_seconds: int | None = Field(default=None, gt=0)
    duplicate_order_window_seconds: int | None = Field(default=None, ge=0)
    max_price_deviation_pct: Decimal | None = Field(default=None, gt=0, le=100)
    max_quote_age_seconds: int | None = Field(default=None, gt=0)
    is_active: bool | None = None


class RiskPolicyResponse(RiskPolicyBase):
    """Schema for risk policy responses."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID | None = None
    is_global: bool
    created_at: datetime
    updated_at: datetime


class RiskAuditLogResponse(BaseModel):
    """Schema for immutable risk audit records."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    wallet_id: UUID
    asset_id: UUID
    order_type: str
    requested_quantity: Decimal
    requested_price: Decimal
    execution_price: Decimal
    total_notional: Decimal
    decision: str
    violated_rules: list[str]
    risk_metadata: dict[str, Any]
    created_at: datetime
