import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class TradeCostAnalysis(Base):
    """Append-only persisted Trade Cost Analysis (TCA) record."""

    __tablename__ = "trade_cost_analyses"

    __table_args__ = (
        UniqueConstraint(
            "transaction_id",
            name="uq_trade_cost_analyses_transaction_id",
        ),
        CheckConstraint(
            "record_type IN ('SIMULATION', 'EXECUTED_TRADE')",
            name="valid_record_type",
        ),
        CheckConstraint(
            "(record_type = 'SIMULATION' AND transaction_id IS NULL AND is_simulated = true) "
            "OR (record_type = 'EXECUTED_TRADE' AND transaction_id IS NOT NULL AND is_simulated = false)",
            name="record_type_transaction_consistency",
        ),
        CheckConstraint(
            "side IN ('BUY', 'SELL')",
            name="valid_side",
        ),
        CheckConstraint(
            "execution_status IN ('FILLED', 'PARTIAL_FILL')",
            name="valid_execution_status",
        ),
        CheckConstraint(
            "benchmark_name = 'reference_price'",
            name="valid_benchmark_name",
        ),
        CheckConstraint(
            "cost_sign_convention = 'positive_adverse_cost'",
            name="valid_cost_sign_convention",
        ),
        CheckConstraint(
            "reference_price > 0",
            name="reference_price_positive",
        ),
        CheckConstraint(
            "bid_price > 0",
            name="bid_price_positive",
        ),
        CheckConstraint(
            "ask_price > 0",
            name="ask_price_positive",
        ),
        CheckConstraint(
            "base_execution_price > 0",
            name="base_execution_price_positive",
        ),
        CheckConstraint(
            "effective_execution_price > 0",
            name="effective_execution_price_positive",
        ),
        CheckConstraint(
            "requested_quantity > 0",
            name="requested_quantity_positive",
        ),
        CheckConstraint(
            "filled_quantity > 0",
            name="filled_quantity_positive",
        ),
        CheckConstraint(
            "remaining_quantity >= 0",
            name="remaining_quantity_non_negative",
        ),
        CheckConstraint(
            "filled_quantity <= requested_quantity",
            name="filled_lte_requested_quantity",
        ),
        CheckConstraint(
            "fill_ratio > 0 AND fill_ratio <= 1",
            name="fill_ratio_valid",
        ),
        CheckConstraint(
            "available_liquidity > 0",
            name="available_liquidity_positive",
        ),
        CheckConstraint(
            "adv_quantity > 0",
            name="adv_quantity_positive",
        ),
        CheckConstraint(
            "spread_bps >= 0",
            name="spread_bps_non_negative",
        ),
        CheckConstraint(
            "base_slippage_bps >= 0",
            name="base_slippage_bps_non_negative",
        ),
        CheckConstraint(
            "slippage_scale_bps >= 0",
            name="slippage_scale_bps_non_negative",
        ),
        CheckConstraint(
            "impact_coefficient_bps >= 0",
            name="impact_coefficient_bps_non_negative",
        ),
        CheckConstraint(
            "slippage_bps >= 0",
            name="slippage_bps_non_negative",
        ),
        CheckConstraint(
            "market_impact_bps >= 0",
            name="market_impact_bps_non_negative",
        ),
        CheckConstraint(
            "reference_notional > 0",
            name="reference_notional_positive",
        ),
        CheckConstraint(
            "executed_notional > 0",
            name="executed_notional_positive",
        ),
        CheckConstraint(
            "spread_cost >= 0",
            name="spread_cost_non_negative",
        ),
        CheckConstraint(
            "slippage_cost >= 0",
            name="slippage_cost_non_negative",
        ),
        CheckConstraint(
            "market_impact_cost >= 0",
            name="market_impact_cost_non_negative",
        ),
        CheckConstraint(
            "implementation_shortfall >= 0",
            name="implementation_shortfall_non_negative",
        ),
        CheckConstraint(
            "implementation_shortfall_bps >= 0",
            name="implementation_shortfall_bps_non_negative",
        ),
        CheckConstraint(
            "spread_cost + slippage_cost + market_impact_cost + price_rounding_adjustment "
            "= implementation_shortfall",
            name="tca_reconciliation_exact",
        ),
        Index(
            "ix_trade_cost_analyses_wallet_created_at",
            "wallet_id",
            "created_at",
        ),
        Index(
            "ix_trade_cost_analyses_wallet_record_type_created_at",
            "wallet_id",
            "record_type",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    wallet_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("assets.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("transactions.id", ondelete="RESTRICT"),
        nullable=True,
    )

    record_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="SIMULATION",
        server_default=text("'SIMULATION'"),
    )

    is_simulated: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )

    side: Mapped[str] = mapped_column(
        String(4),
        nullable=False,
    )

    execution_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )

    benchmark_name: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="reference_price",
        server_default=text("'reference_price'"),
    )

    cost_sign_convention: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="positive_adverse_cost",
        server_default=text("'positive_adverse_cost'"),
    )

    reference_price: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    bid_price: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    ask_price: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    base_execution_price: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    effective_execution_price: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )

    requested_quantity: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    filled_quantity: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    remaining_quantity: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    fill_ratio: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )

    spread_bps: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    base_slippage_bps: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    slippage_scale_bps: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    impact_coefficient_bps: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    available_liquidity: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    adv_quantity: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )

    slippage_bps: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )
    market_impact_bps: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )

    reference_notional: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
    )
    executed_notional: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
    )
    spread_cost: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
    )
    slippage_cost: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
    )
    market_impact_cost: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
    )
    price_rounding_adjustment: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
        default=Decimal("0.00000000"),
        server_default=text("0"),
    )
    implementation_shortfall: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
    )
    implementation_shortfall_bps: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
