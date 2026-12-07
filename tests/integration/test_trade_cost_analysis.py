from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from src.models import TradeCostAnalysis, Transaction, Wallet
from src.schemas import MarketMicrostructureParams, SimulationCreateRequest, TradeType
from src.services.trade_cost_analysis_service import TradeCostAnalysisService
from src.services.trading_service import TradingService


def _build_raw_tca_record(*, wallet_id, asset_id=None, **overrides):
    defaults = {
        "id": uuid4(),
        "wallet_id": wallet_id,
        "asset_id": asset_id,
        "transaction_id": None,
        "record_type": "SIMULATION",
        "is_simulated": True,
        "side": "BUY",
        "execution_status": "FILLED",
        "benchmark_name": "reference_price",
        "cost_sign_convention": "positive_adverse_cost",
        "reference_price": Decimal("100.00000000"),
        "bid_price": Decimal("99.95000000"),
        "ask_price": Decimal("100.05000000"),
        "base_execution_price": Decimal("100.05000000"),
        "effective_execution_price": Decimal("100.12000000"),
        "requested_quantity": Decimal("2.00000000"),
        "filled_quantity": Decimal("2.00000000"),
        "remaining_quantity": Decimal("0.00000000"),
        "fill_ratio": Decimal("1.00000000"),
        "spread_bps": Decimal("10.00000000"),
        "base_slippage_bps": Decimal("2.00000000"),
        "slippage_scale_bps": Decimal("15.00000000"),
        "impact_coefficient_bps": Decimal("25.00000000"),
        "available_liquidity": Decimal("1000.00000000"),
        "adv_quantity": Decimal("10000.00000000"),
        "slippage_bps": Decimal("2.03000000"),
        "market_impact_bps": Decimal("0.35355339"),
        "reference_notional": Decimal("200.00000000"),
        "executed_notional": Decimal("200.24000000"),
        "spread_cost": Decimal("0.10000000"),
        "slippage_cost": Decimal("0.04062030"),
        "market_impact_cost": Decimal("0.00707460"),
        "price_rounding_adjustment": Decimal("0.09230510"),
        "implementation_shortfall": Decimal("0.24000000"),
        "implementation_shortfall_bps": Decimal("12.00000000"),
        "created_at": datetime.now(timezone.utc),
    }
    defaults.update(overrides)
    return TradeCostAnalysis(**defaults)


@pytest.mark.asyncio
async def test_simulation_persistence_is_atomic_and_leaves_wallet_and_ledger_untouched(
    db_session_factory,
    trading_user,
    trading_asset,
):
    """Verify simulated TCA persistence leaves wallet balances and transactions untouched."""
    user, wallet = trading_user
    service = TradeCostAnalysisService()

    async with db_session_factory() as count_session:
        initial_tx_count = await count_session.scalar(
            select(func.count(Transaction.id)).where(Transaction.wallet_id == wallet.id)
        )

    request = SimulationCreateRequest(
        side=TradeType.BUY,
        reference_price=Decimal("100.00000000"),
        requested_quantity=Decimal("10.00000000"),
        asset_id=trading_asset.id,
        microstructure=MarketMicrostructureParams(
            spread_bps=Decimal("20.00000000"),
            base_slippage_bps=Decimal("0.00004000"),
            slippage_scale_bps=Decimal("0"),
            impact_coefficient_bps=Decimal("0"),
            available_liquidity=Decimal("1000.00000000"),
            adv_quantity=Decimal("10000.00000000"),
        ),
    )

    async with db_session_factory() as session:
        persisted = await service.simulate_and_persist(
            user_id=user.id,
            request=request,
            session=session,
        )
        tca_id = persisted.id
        await session.commit()

    async with db_session_factory() as verify_session:
        saved = await verify_session.get(TradeCostAnalysis, tca_id)
        saved_wallet = await verify_session.get(Wallet, wallet.id)
        final_tx_count = await verify_session.scalar(
            select(func.count(Transaction.id)).where(Transaction.wallet_id == wallet.id)
        )

        assert saved is not None
        assert saved.record_type == "SIMULATION"
        assert saved.transaction_id is None
        assert saved.is_simulated is True
        assert saved.price_rounding_adjustment <= Decimal("0")
        assert (
            saved.spread_cost
            + saved.slippage_cost
            + saved.market_impact_cost
            + saved.price_rounding_adjustment
            == saved.implementation_shortfall
        )
        assert saved_wallet is not None
        assert saved_wallet.balance == wallet.balance
        assert final_tx_count == initial_tx_count


@pytest.mark.asyncio
async def test_tca_check_constraints_enforce_reconciliation_and_record_type_consistency(
    db_session_factory,
    trading_user,
    trading_asset,
):
    """Verify PostgreSQL constraints enforce exact reconciliation and all 6 record_type combinations."""
    user, wallet = trading_user
    trading_service = TradingService()

    # Create two real persisted transactions via TradingService (never fake FKs)
    async with db_session_factory() as session:
        tx_for_rejection_checks = await trading_service.execute_buy(
            user_id=user.id,
            asset_id=trading_asset.id,
            quantity=Decimal("1.00000000"),
            price=Decimal("100.00000000"),
            session=session,
        )
    async with db_session_factory() as session:
        tx_for_executed_tca = await trading_service.execute_buy(
            user_id=user.id,
            asset_id=trading_asset.id,
            quantity=Decimal("1.00000000"),
            price=Decimal("100.00000000"),
            session=session,
        )

    # 1. SIMULATION + NULL + True -> Accepted
    sim_ok = _build_raw_tca_record(
        wallet_id=wallet.id,
        asset_id=trading_asset.id,
        record_type="SIMULATION",
        transaction_id=None,
        is_simulated=True,
    )
    async with db_session_factory() as session:
        session.add(sim_ok)
        await session.commit()

    # 2. SIMULATION + Non-NULL + True -> Rejected
    with pytest.raises(IntegrityError) as exc_sim_tx:
        async with db_session_factory() as session:
            session.add(
                _build_raw_tca_record(
                    wallet_id=wallet.id,
                    asset_id=trading_asset.id,
                    record_type="SIMULATION",
                    transaction_id=tx_for_rejection_checks.id,
                    is_simulated=True,
                )
            )
            await session.commit()
    assert "ck_trade_cost_analyses_record_type_transaction_consistency" in str(
        exc_sim_tx.value
    )

    # 3. SIMULATION + NULL + False -> Rejected
    with pytest.raises(IntegrityError) as exc_sim_not_sim:
        async with db_session_factory() as session:
            session.add(
                _build_raw_tca_record(
                    wallet_id=wallet.id,
                    asset_id=trading_asset.id,
                    record_type="SIMULATION",
                    transaction_id=None,
                    is_simulated=False,
                )
            )
            await session.commit()
    assert "ck_trade_cost_analyses_record_type_transaction_consistency" in str(
        exc_sim_not_sim.value
    )

    # 4. EXECUTED_TRADE + Non-NULL + True -> Rejected
    with pytest.raises(IntegrityError) as exc_exec_sim_true:
        async with db_session_factory() as session:
            session.add(
                _build_raw_tca_record(
                    wallet_id=wallet.id,
                    asset_id=trading_asset.id,
                    record_type="EXECUTED_TRADE",
                    transaction_id=tx_for_rejection_checks.id,
                    is_simulated=True,
                )
            )
            await session.commit()
    assert "ck_trade_cost_analyses_record_type_transaction_consistency" in str(
        exc_exec_sim_true.value
    )

    # 5. EXECUTED_TRADE + NULL + False -> Rejected
    with pytest.raises(IntegrityError) as exc_exec_null_tx:
        async with db_session_factory() as session:
            session.add(
                _build_raw_tca_record(
                    wallet_id=wallet.id,
                    asset_id=trading_asset.id,
                    record_type="EXECUTED_TRADE",
                    transaction_id=None,
                    is_simulated=False,
                )
            )
            await session.commit()
    assert "ck_trade_cost_analyses_record_type_transaction_consistency" in str(
        exc_exec_null_tx.value
    )

    # 6. EXECUTED_TRADE + Non-NULL + False -> Accepted by constraint & FK
    exec_ok = _build_raw_tca_record(
        wallet_id=wallet.id,
        asset_id=trading_asset.id,
        record_type="EXECUTED_TRADE",
        transaction_id=tx_for_executed_tca.id,
        is_simulated=False,
    )
    async with db_session_factory() as session:
        session.add(exec_ok)
        await session.commit()

    # 7. Broken reconciliation must fail
    with pytest.raises(IntegrityError) as exc_reconcile:
        async with db_session_factory() as session:
            session.add(
                _build_raw_tca_record(
                    wallet_id=wallet.id,
                    asset_id=trading_asset.id,
                    implementation_shortfall=Decimal("999.00000000"),
                )
            )
            await session.commit()
    assert "ck_trade_cost_analyses_tca_reconciliation_exact" in str(
        exc_reconcile.value
    )


@pytest.mark.asyncio
async def test_tca_update_and_delete_blocked_by_postgresql_immutability_trigger(
    db_session_factory,
    trading_user,
    trading_asset,
):
    """Verify UPDATE and DELETE on trade_cost_analyses are rejected by the PostgreSQL trigger."""
    _, wallet = trading_user
    record = _build_raw_tca_record(
        wallet_id=wallet.id,
        asset_id=trading_asset.id,
        price_rounding_adjustment=Decimal("-0.00000001"),
        spread_cost=Decimal("0.10000000"),
        slippage_cost=Decimal("0.10000000"),
        market_impact_cost=Decimal("0.04000001"),
        implementation_shortfall=Decimal("0.24000000"),
    )

    async with db_session_factory() as session:
        session.add(record)
        await session.commit()

    with pytest.raises(DBAPIError) as update_exc:
        async with db_session_factory() as update_session:
            await update_session.execute(
                text(
                    "UPDATE trade_cost_analyses "
                    "SET implementation_shortfall = 0.00000000 "
                    "WHERE id = :tca_id"
                ),
                {"tca_id": record.id},
            )
            await update_session.commit()

    assert "Trade cost analysis records are immutable" in str(update_exc.value)

    with pytest.raises(DBAPIError) as delete_exc:
        async with db_session_factory() as delete_session:
            await delete_session.execute(
                text("DELETE FROM trade_cost_analyses WHERE id = :tca_id"),
                {"tca_id": record.id},
            )
            await delete_session.commit()

    assert "Trade cost analysis records are immutable" in str(delete_exc.value)

    async with db_session_factory() as verify_session:
        saved = await verify_session.get(TradeCostAnalysis, record.id)
        assert saved is not None
        assert saved.price_rounding_adjustment == Decimal("-0.00000001")


@pytest.mark.asyncio
async def test_simulation_persistence_rollback_leaves_no_tca_row(
    db_session_factory,
    trading_user,
    trading_asset,
):
    """Verify rolled-back simulation sessions persist no TCA records."""
    user, _ = trading_user
    service = TradeCostAnalysisService()
    request = SimulationCreateRequest(
        side=TradeType.SELL,
        reference_price=Decimal("50.00000000"),
        requested_quantity=Decimal("4.00000000"),
        asset_id=trading_asset.id,
    )

    tca_id = None
    with pytest.raises(RuntimeError, match="forced rollback"):
        async with db_session_factory() as session:
            persisted = await service.simulate_and_persist(
                user_id=user.id,
                request=request,
                session=session,
            )
            tca_id = persisted.id
            raise RuntimeError("forced rollback")

    assert tca_id is not None
    async with db_session_factory() as verify_session:
        saved = await verify_session.get(TradeCostAnalysis, tca_id)
        assert saved is None
