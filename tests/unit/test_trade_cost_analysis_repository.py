from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import Numeric
from sqlalchemy.sql import Select

from src.models import TradeCostAnalysis
from src.repositories.trade_cost_analysis_repository import (
    TradeCostAnalysisRepository,
)
from src.schemas import (
    ExecutionStatus,
    MarketMicrostructureParams,
    SimulationCreateRequest,
    TradeCostAnalysisListResponse,
    TradeCostAnalysisRecordResponse,
    TradeCostAnalysisRecordType,
    TradeType,
)


def _make_tca_record(*, wallet_id=None, asset_id=None, side="BUY"):
    now = datetime.now(timezone.utc)
    return TradeCostAnalysis(
        id=uuid.uuid4(),
        wallet_id=wallet_id or uuid.uuid4(),
        asset_id=asset_id,
        transaction_id=None,
        record_type="SIMULATION",
        is_simulated=True,
        side=side,
        execution_status="FILLED",
        benchmark_name="reference_price",
        cost_sign_convention="positive_adverse_cost",
        reference_price=Decimal("100.00000000"),
        bid_price=Decimal("99.95000000"),
        ask_price=Decimal("100.05000000"),
        base_execution_price=Decimal("100.05000000"),
        effective_execution_price=Decimal("100.12000000"),
        requested_quantity=Decimal("2.00000000"),
        filled_quantity=Decimal("2.00000000"),
        remaining_quantity=Decimal("0.00000000"),
        fill_ratio=Decimal("1.00000000"),
        spread_bps=Decimal("10.00000000"),
        base_slippage_bps=Decimal("2.00000000"),
        slippage_scale_bps=Decimal("15.00000000"),
        impact_coefficient_bps=Decimal("25.00000000"),
        available_liquidity=Decimal("1000.00000000"),
        adv_quantity=Decimal("10000.00000000"),
        slippage_bps=Decimal("2.03000000"),
        market_impact_bps=Decimal("0.35355339"),
        reference_notional=Decimal("200.00000000"),
        executed_notional=Decimal("200.24000000"),
        spread_cost=Decimal("0.10000000"),
        slippage_cost=Decimal("0.04062030"),
        market_impact_cost=Decimal("0.00707460"),
        price_rounding_adjustment=Decimal("0.09230510"),
        implementation_shortfall=Decimal("0.24000000"),
        implementation_shortfall_bps=Decimal("12.00000000"),
        created_at=now,
    )


def test_tca_model_columns_constraints_and_indexes():
    table = TradeCostAnalysis.__table__
    cols = table.c

    assert cols.id.primary_key is True
    assert cols.id.default.arg.__name__ == uuid.uuid4.__name__

    assert cols.wallet_id.nullable is False
    assert next(iter(cols.wallet_id.foreign_keys)).target_fullname == "wallets.id"
    assert next(iter(cols.wallet_id.foreign_keys)).ondelete == "RESTRICT"

    assert cols.asset_id.nullable is True
    assert next(iter(cols.asset_id.foreign_keys)).target_fullname == "assets.id"
    assert next(iter(cols.asset_id.foreign_keys)).ondelete == "RESTRICT"

    assert cols.transaction_id.nullable is True
    assert next(iter(cols.transaction_id.foreign_keys)).target_fullname == "transactions.id"
    assert next(iter(cols.transaction_id.foreign_keys)).ondelete == "RESTRICT"

    assert "created_at" in cols
    assert "updated_at" not in cols

    for col_name in (
        "reference_price",
        "bid_price",
        "ask_price",
        "base_execution_price",
        "effective_execution_price",
        "requested_quantity",
        "filled_quantity",
        "remaining_quantity",
        "fill_ratio",
        "spread_bps",
        "base_slippage_bps",
        "slippage_scale_bps",
        "impact_coefficient_bps",
        "available_liquidity",
        "adv_quantity",
        "slippage_bps",
        "market_impact_bps",
    ):
        col_type = cols[col_name].type
        assert isinstance(col_type, Numeric)
        assert col_type.precision == 24
        assert col_type.scale == 8

    for col_name in (
        "reference_notional",
        "executed_notional",
        "spread_cost",
        "slippage_cost",
        "market_impact_cost",
        "price_rounding_adjustment",
        "implementation_shortfall",
        "implementation_shortfall_bps",
    ):
        col_type = cols[col_name].type
        assert isinstance(col_type, Numeric)
        assert col_type.precision == 28
        assert col_type.scale == 8

    constraint_names = {c.name for c in table.constraints}
    assert "uq_trade_cost_analyses_transaction_id" in constraint_names
    assert "ck_trade_cost_analyses_valid_record_type" in constraint_names
    assert "ck_trade_cost_analyses_record_type_transaction_consistency" in constraint_names
    assert "ck_trade_cost_analyses_tca_reconciliation_exact" in constraint_names
    assert "ck_trade_cost_analyses_price_rounding_adjustment_non_negative" not in constraint_names

    index_names = {ix.name for ix in table.indexes}
    assert "ix_trade_cost_analyses_wallet_created_at" in index_names
    assert "ix_trade_cost_analyses_wallet_record_type_created_at" in index_names


def test_tca_record_type_transaction_consistency_constraint_definition():
    from pathlib import Path

    expected_sql = (
        "(record_type = 'SIMULATION' AND transaction_id IS NULL AND is_simulated = true) "
        "OR (record_type = 'EXECUTED_TRADE' AND transaction_id IS NOT NULL AND is_simulated = false)"
    )

    constraints_by_name = {
        c.name: c for c in TradeCostAnalysis.__table__.constraints
    }
    consistency_ck = constraints_by_name[
        "ck_trade_cost_analyses_record_type_transaction_consistency"
    ]
    assert consistency_ck.sqltext.text == expected_sql

    migration_source = Path(
        "alembic/versions/c4e8a1b2f903_add_trade_cost_analyses_table.py"
    ).read_text(encoding="utf-8")
    assert (
        "(record_type = 'SIMULATION' AND transaction_id IS NULL AND is_simulated = true)"
        in migration_source
    )
    assert (
        "OR (record_type = 'EXECUTED_TRADE' AND transaction_id IS NOT NULL AND is_simulated = false)"
        in migration_source
    )

    # Verify the 6 truth-table combinations against the exact constraint semantics:
    # (record_type, has_transaction_id, is_simulated) -> accepted
    def constraint_accepts(record_type: str, tx_id, is_simulated: bool) -> bool:
        return (
            record_type == "SIMULATION" and tx_id is None and is_simulated is True
        ) or (
            record_type == "EXECUTED_TRADE"
            and tx_id is not None
            and is_simulated is False
        )

    sample_tx_id = uuid.uuid4()
    truth_table = [
        ("SIMULATION", None, True, True),
        ("SIMULATION", sample_tx_id, True, False),
        ("SIMULATION", None, False, False),
        ("EXECUTED_TRADE", sample_tx_id, False, True),
        ("EXECUTED_TRADE", sample_tx_id, True, False),
        ("EXECUTED_TRADE", None, False, False),
    ]
    for record_type, tx_id, is_simulated, expected in truth_table:
        assert constraint_accepts(record_type, tx_id, is_simulated) is expected


def test_tca_schema_validation_and_orm_serialization():
    asset_id = uuid.uuid4()
    req = SimulationCreateRequest(
        side=TradeType.BUY,
        reference_price=Decimal("100.00000000"),
        requested_quantity=Decimal("2.00000000"),
        asset_id=asset_id,
        microstructure=MarketMicrostructureParams(),
    )
    assert req.asset_id == asset_id

    with pytest.raises(ValidationError):
        SimulationCreateRequest(
            side=TradeType.BUY,
            reference_price=100.5,
            requested_quantity=Decimal("2"),
        )

    record = _make_tca_record(asset_id=asset_id)
    record.price_rounding_adjustment = Decimal("-0.00000001")
    serialized = TradeCostAnalysisRecordResponse.model_validate(record)
    assert serialized.record_type == TradeCostAnalysisRecordType.SIMULATION
    assert serialized.transaction_id is None
    assert serialized.is_simulated is True
    assert serialized.execution_status == ExecutionStatus.FILLED
    assert serialized.price_rounding_adjustment == Decimal("-0.00000001")

    listed = TradeCostAnalysisListResponse(
        total=1,
        limit=50,
        offset=0,
        items=[serialized],
    )
    assert listed.total == 1
    assert len(listed.items) == 1


@pytest.mark.asyncio
async def test_repository_create_and_ownership_lookups():
    wallet_id = uuid.uuid4()
    tx_id = uuid.uuid4()
    record = _make_tca_record(wallet_id=wallet_id)

    session = MagicMock()
    session.flush = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = record
    session.execute = AsyncMock(return_value=result)

    repo = TradeCostAnalysisRepository()
    created = await repo.create(record, session)
    assert created is record
    session.add.assert_called_once_with(record)
    session.flush.assert_awaited_once()

    by_id = await repo.get_by_id(record.id, wallet_id, session)
    assert by_id is record
    stmt_id = session.execute.await_args.args[0]
    assert isinstance(stmt_id, Select)
    assert "trade_cost_analyses.wallet_id" in str(stmt_id)

    by_tx = await repo.get_by_transaction_id(tx_id, wallet_id, session)
    assert by_tx is record
    stmt_tx = session.execute.await_args.args[0]
    assert "trade_cost_analyses.transaction_id" in str(stmt_tx)
    assert "trade_cost_analyses.wallet_id" in str(stmt_tx)


@pytest.mark.asyncio
async def test_repository_list_count_filters_and_validation():
    wallet_id = uuid.uuid4()
    asset_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    session = MagicMock()
    list_result = MagicMock()
    list_result.scalars.return_value.all.return_value = []
    count_result = MagicMock()
    count_result.scalar_one.return_value = 3
    session.execute = AsyncMock(side_effect=[list_result, count_result])

    repo = TradeCostAnalysisRepository()

    rows = await repo.list_for_wallet(
        wallet_id,
        session,
        record_type="simulation",
        asset_id=asset_id,
        side="buy",
        start_at=now - timedelta(hours=1),
        end_at=now,
        limit=25,
        offset=10,
    )
    assert rows == []
    list_stmt = session.execute.await_args_list[0].args[0]
    compiled_params = str(list_stmt.compile().params.values())
    assert "SIMULATION" in compiled_params
    assert "BUY" in compiled_params
    assert "ORDER BY trade_cost_analyses.created_at DESC, trade_cost_analyses.id DESC" in str(list_stmt)

    total = await repo.count_for_wallet(
        wallet_id,
        session,
        record_type="SIMULATION",
        side="BUY",
    )
    assert total == 3

    with pytest.raises(ValueError, match="Limit must be between"):
        await repo.list_for_wallet(wallet_id, session, limit=0)

    with pytest.raises(ValueError, match="Limit must be between"):
        await repo.list_for_wallet(wallet_id, session, limit=101)

    with pytest.raises(ValueError, match="Offset cannot be negative"):
        await repo.list_for_wallet(wallet_id, session, offset=-1)

    with pytest.raises(ValueError, match="Invalid TCA record type"):
        await repo.list_for_wallet(wallet_id, session, record_type="INVALID")

    with pytest.raises(ValueError, match="Invalid trade side"):
        await repo.list_for_wallet(wallet_id, session, side="HOLD")

    with pytest.raises(ValueError, match="start_at cannot be after end_at"):
        await repo.list_for_wallet(
            wallet_id,
            session,
            start_at=now,
            end_at=now - timedelta(minutes=1),
        )
