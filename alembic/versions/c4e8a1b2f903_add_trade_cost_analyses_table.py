"""add trade cost analyses table

Revision ID: c4e8a1b2f903
Revises: fa76fc6820e1
Create Date: 2026-12-07

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c4e8a1b2f903"
down_revision: Union[str, Sequence[str], None] = "fa76fc6820e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create persistent append-only Trade Cost Analysis records and immutability trigger."""
    op.create_table(
        "trade_cost_analyses",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("wallet_id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=True),
        sa.Column("transaction_id", sa.Uuid(), nullable=True),
        sa.Column(
            "record_type",
            sa.String(length=20),
            server_default=sa.text("'SIMULATION'"),
            nullable=False,
        ),
        sa.Column(
            "is_simulated",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("side", sa.String(length=4), nullable=False),
        sa.Column("execution_status", sa.String(length=16), nullable=False),
        sa.Column(
            "benchmark_name",
            sa.String(length=32),
            server_default=sa.text("'reference_price'"),
            nullable=False,
        ),
        sa.Column(
            "cost_sign_convention",
            sa.String(length=32),
            server_default=sa.text("'positive_adverse_cost'"),
            nullable=False,
        ),
        sa.Column("reference_price", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("bid_price", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("ask_price", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("base_execution_price", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("effective_execution_price", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("requested_quantity", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("filled_quantity", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("remaining_quantity", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("fill_ratio", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("spread_bps", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("base_slippage_bps", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("slippage_scale_bps", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("impact_coefficient_bps", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("available_liquidity", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("adv_quantity", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("slippage_bps", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("market_impact_bps", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("reference_notional", sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column("executed_notional", sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column("spread_cost", sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column("slippage_cost", sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column("market_impact_cost", sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column(
            "price_rounding_adjustment",
            sa.Numeric(precision=28, scale=8),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("implementation_shortfall", sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column("implementation_shortfall_bps", sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "record_type IN ('SIMULATION', 'EXECUTED_TRADE')",
            name=op.f("ck_trade_cost_analyses_valid_record_type"),
        ),
        sa.CheckConstraint(
            "(record_type = 'SIMULATION' AND transaction_id IS NULL AND is_simulated = true) "
            "OR (record_type = 'EXECUTED_TRADE' AND transaction_id IS NOT NULL AND is_simulated = false)",
            name=op.f("ck_trade_cost_analyses_record_type_transaction_consistency"),
        ),
        sa.CheckConstraint(
            "side IN ('BUY', 'SELL')",
            name=op.f("ck_trade_cost_analyses_valid_side"),
        ),
        sa.CheckConstraint(
            "execution_status IN ('FILLED', 'PARTIAL_FILL')",
            name=op.f("ck_trade_cost_analyses_valid_execution_status"),
        ),
        sa.CheckConstraint(
            "benchmark_name = 'reference_price'",
            name=op.f("ck_trade_cost_analyses_valid_benchmark_name"),
        ),
        sa.CheckConstraint(
            "cost_sign_convention = 'positive_adverse_cost'",
            name=op.f("ck_trade_cost_analyses_valid_cost_sign_convention"),
        ),
        sa.CheckConstraint(
            "reference_price > 0",
            name=op.f("ck_trade_cost_analyses_reference_price_positive"),
        ),
        sa.CheckConstraint(
            "bid_price > 0",
            name=op.f("ck_trade_cost_analyses_bid_price_positive"),
        ),
        sa.CheckConstraint(
            "ask_price > 0",
            name=op.f("ck_trade_cost_analyses_ask_price_positive"),
        ),
        sa.CheckConstraint(
            "base_execution_price > 0",
            name=op.f("ck_trade_cost_analyses_base_execution_price_positive"),
        ),
        sa.CheckConstraint(
            "effective_execution_price > 0",
            name=op.f("ck_trade_cost_analyses_effective_execution_price_positive"),
        ),
        sa.CheckConstraint(
            "requested_quantity > 0",
            name=op.f("ck_trade_cost_analyses_requested_quantity_positive"),
        ),
        sa.CheckConstraint(
            "filled_quantity > 0",
            name=op.f("ck_trade_cost_analyses_filled_quantity_positive"),
        ),
        sa.CheckConstraint(
            "remaining_quantity >= 0",
            name=op.f("ck_trade_cost_analyses_remaining_quantity_non_negative"),
        ),
        sa.CheckConstraint(
            "filled_quantity <= requested_quantity",
            name=op.f("ck_trade_cost_analyses_filled_lte_requested_quantity"),
        ),
        sa.CheckConstraint(
            "fill_ratio > 0 AND fill_ratio <= 1",
            name=op.f("ck_trade_cost_analyses_fill_ratio_valid"),
        ),
        sa.CheckConstraint(
            "available_liquidity > 0",
            name=op.f("ck_trade_cost_analyses_available_liquidity_positive"),
        ),
        sa.CheckConstraint(
            "adv_quantity > 0",
            name=op.f("ck_trade_cost_analyses_adv_quantity_positive"),
        ),
        sa.CheckConstraint(
            "spread_bps >= 0",
            name=op.f("ck_trade_cost_analyses_spread_bps_non_negative"),
        ),
        sa.CheckConstraint(
            "base_slippage_bps >= 0",
            name=op.f("ck_trade_cost_analyses_base_slippage_bps_non_negative"),
        ),
        sa.CheckConstraint(
            "slippage_scale_bps >= 0",
            name=op.f("ck_trade_cost_analyses_slippage_scale_bps_non_negative"),
        ),
        sa.CheckConstraint(
            "impact_coefficient_bps >= 0",
            name=op.f("ck_trade_cost_analyses_impact_coefficient_bps_non_negative"),
        ),
        sa.CheckConstraint(
            "slippage_bps >= 0",
            name=op.f("ck_trade_cost_analyses_slippage_bps_non_negative"),
        ),
        sa.CheckConstraint(
            "market_impact_bps >= 0",
            name=op.f("ck_trade_cost_analyses_market_impact_bps_non_negative"),
        ),
        sa.CheckConstraint(
            "reference_notional > 0",
            name=op.f("ck_trade_cost_analyses_reference_notional_positive"),
        ),
        sa.CheckConstraint(
            "executed_notional > 0",
            name=op.f("ck_trade_cost_analyses_executed_notional_positive"),
        ),
        sa.CheckConstraint(
            "spread_cost >= 0",
            name=op.f("ck_trade_cost_analyses_spread_cost_non_negative"),
        ),
        sa.CheckConstraint(
            "slippage_cost >= 0",
            name=op.f("ck_trade_cost_analyses_slippage_cost_non_negative"),
        ),
        sa.CheckConstraint(
            "market_impact_cost >= 0",
            name=op.f("ck_trade_cost_analyses_market_impact_cost_non_negative"),
        ),
        sa.CheckConstraint(
            "implementation_shortfall >= 0",
            name=op.f("ck_trade_cost_analyses_implementation_shortfall_non_negative"),
        ),
        sa.CheckConstraint(
            "implementation_shortfall_bps >= 0",
            name=op.f("ck_trade_cost_analyses_implementation_shortfall_bps_non_negative"),
        ),
        sa.CheckConstraint(
            "spread_cost + slippage_cost + market_impact_cost + price_rounding_adjustment "
            "= implementation_shortfall",
            name=op.f("ck_trade_cost_analyses_tca_reconciliation_exact"),
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name="fk_trade_cost_analyses_asset_id_assets",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["transactions.id"],
            name="fk_trade_cost_analyses_transaction_id_transactions",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["wallet_id"],
            ["wallets.id"],
            name="fk_trade_cost_analyses_wallet_id_wallets",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_trade_cost_analyses"),
        sa.UniqueConstraint(
            "transaction_id",
            name="uq_trade_cost_analyses_transaction_id",
        ),
    )

    op.create_index(
        "ix_trade_cost_analyses_wallet_id",
        "trade_cost_analyses",
        ["wallet_id"],
        unique=False,
    )
    op.create_index(
        "ix_trade_cost_analyses_asset_id",
        "trade_cost_analyses",
        ["asset_id"],
        unique=False,
    )
    op.create_index(
        "ix_trade_cost_analyses_wallet_created_at",
        "trade_cost_analyses",
        ["wallet_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_trade_cost_analyses_wallet_record_type_created_at",
        "trade_cost_analyses",
        ["wallet_id", "record_type", "created_at"],
        unique=False,
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_trade_cost_analysis_modification()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION 'Trade cost analysis records are immutable: UPDATE and DELETE operations are prohibited on trade_cost_analyses.'
                USING ERRCODE = 'integrity_constraint_violation';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_prevent_trade_cost_analysis_modification
        BEFORE UPDATE OR DELETE ON trade_cost_analyses
        FOR EACH ROW
        EXECUTE FUNCTION prevent_trade_cost_analysis_modification();
        """
    )


def downgrade() -> None:
    """Drop immutability trigger, indexes, and trade_cost_analyses table."""
    op.execute(
        "DROP TRIGGER IF EXISTS trg_prevent_trade_cost_analysis_modification ON trade_cost_analyses;"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS prevent_trade_cost_analysis_modification();"
    )
    op.drop_index(
        "ix_trade_cost_analyses_wallet_record_type_created_at",
        table_name="trade_cost_analyses",
    )
    op.drop_index(
        "ix_trade_cost_analyses_wallet_created_at",
        table_name="trade_cost_analyses",
    )
    op.drop_index(
        "ix_trade_cost_analyses_asset_id",
        table_name="trade_cost_analyses",
    )
    op.drop_index(
        "ix_trade_cost_analyses_wallet_id",
        table_name="trade_cost_analyses",
    )
    op.drop_table("trade_cost_analyses")
