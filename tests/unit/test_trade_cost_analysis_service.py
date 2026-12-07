from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.core.exceptions import (
    AssetNotFoundError,
    InvalidTradeAmountError,
    WalletNotFoundError,
)
from src.models import Asset, TradeCostAnalysis, Wallet
from src.schemas import (
    MarketMicrostructureParams,
    SimulationCreateRequest,
    TradeType,
)
from src.services.trade_cost_analysis_service import TradeCostAnalysisService


def _make_service_setup():
    user_id = uuid4()
    wallet_id = uuid4()
    asset_id = uuid4()

    wallet = MagicMock(spec=Wallet)
    wallet.id = wallet_id
    wallet.user_id = user_id
    wallet.balance = Decimal("1000.00000000")
    wallet.currency = "USD"

    asset = MagicMock(spec=Asset)
    asset.id = asset_id
    asset.symbol = "AAPL"
    asset.currency = "USD"
    asset.is_active = True

    wallet_repo = MagicMock()
    wallet_repo.get_wallet_by_user_id = AsyncMock(return_value=wallet)
    wallet_repo.update_balance = AsyncMock()

    trading_repo = MagicMock()
    trading_repo.get_asset_by_id = AsyncMock(return_value=asset)
    trading_repo.create_transaction = AsyncMock()

    tca_repo = MagicMock()
    tca_repo.create = AsyncMock(side_effect=lambda rec, session: rec)
    tca_repo.list_for_wallet = AsyncMock(return_value=[])
    tca_repo.count_for_wallet = AsyncMock(return_value=0)
    tca_repo.get_by_id = AsyncMock(return_value=None)

    session = MagicMock()
    session.flush = AsyncMock()

    service = TradeCostAnalysisService(
        wallet_repo=wallet_repo,
        trading_repo=trading_repo,
        tca_repo=tca_repo,
    )

    return {
        "user_id": user_id,
        "wallet": wallet,
        "asset": asset,
        "wallet_repo": wallet_repo,
        "trading_repo": trading_repo,
        "tca_repo": tca_repo,
        "session": session,
        "service": service,
    }


@pytest.mark.asyncio
async def test_simulate_and_persist_creates_simulation_without_mutating_wallet_or_ledger():
    setup = _make_service_setup()
    req = SimulationCreateRequest(
        side=TradeType.BUY,
        reference_price=Decimal("100.00000000"),
        requested_quantity=Decimal("10.00000000"),
        asset_id=setup["asset"].id,
        microstructure=MarketMicrostructureParams(
            spread_bps=Decimal("10"),
            base_slippage_bps=Decimal("2"),
            slippage_scale_bps=Decimal("15"),
            impact_coefficient_bps=Decimal("25"),
            available_liquidity=Decimal("100"),
            adv_quantity=Decimal("1000"),
        ),
    )

    record = await setup["service"].simulate_and_persist(
        user_id=setup["user_id"],
        request=req,
        session=setup["session"],
    )

    assert isinstance(record, TradeCostAnalysis)
    assert record.wallet_id == setup["wallet"].id
    assert record.asset_id == setup["asset"].id
    assert record.transaction_id is None
    assert record.record_type == "SIMULATION"
    assert record.is_simulated is True
    assert record.side == "BUY"
    assert record.execution_status == "FILLED"
    assert (
        record.spread_cost
        + record.slippage_cost
        + record.market_impact_cost
        + record.price_rounding_adjustment
        == record.implementation_shortfall
    )
    assert setup["wallet"].balance == Decimal("1000.00000000")
    setup["wallet_repo"].update_balance.assert_not_called()
    setup["trading_repo"].create_transaction.assert_not_called()
    setup["tca_repo"].create.assert_awaited_once_with(record, setup["session"])


@pytest.mark.asyncio
async def test_simulate_and_persist_errors_and_no_swallowed_failures():
    setup = _make_service_setup()
    req = SimulationCreateRequest(
        side=TradeType.SELL,
        reference_price=Decimal("50.00000000"),
        requested_quantity=Decimal("5.00000000"),
    )

    with pytest.raises(TypeError, match="SimulationCreateRequest"):
        await setup["service"].simulate_and_persist(
            user_id=setup["user_id"],
            request={"side": "BUY"},
            session=setup["session"],
        )

    setup["wallet_repo"].get_wallet_by_user_id.return_value = None
    with pytest.raises(WalletNotFoundError):
        await setup["service"].simulate_and_persist(
            user_id=setup["user_id"],
            request=req,
            session=setup["session"],
        )

    setup["wallet_repo"].get_wallet_by_user_id.return_value = setup["wallet"]
    setup["trading_repo"].get_asset_by_id.return_value = None
    req_with_asset = SimulationCreateRequest(
        side=TradeType.BUY,
        reference_price=Decimal("50.00000000"),
        requested_quantity=Decimal("5.00000000"),
        asset_id=uuid4(),
    )
    with pytest.raises(AssetNotFoundError):
        await setup["service"].simulate_and_persist(
            user_id=setup["user_id"],
            request=req_with_asset,
            session=setup["session"],
        )

    setup["trading_repo"].get_asset_by_id.return_value = setup["asset"]
    setup["tca_repo"].create.side_effect = RuntimeError("db flush failure")
    with pytest.raises(RuntimeError, match="db flush failure"):
        await setup["service"].simulate_and_persist(
            user_id=setup["user_id"],
            request=req,
            session=setup["session"],
        )


@pytest.mark.asyncio
async def test_service_retrieval_ownership_and_date_validation():
    setup = _make_service_setup()
    now = datetime.now(timezone.utc)

    items, total = await setup["service"].list_tca_records(
        user_id=setup["user_id"],
        session=setup["session"],
        record_type="SIMULATION",
        side="BUY",
        limit=10,
        offset=5,
    )
    assert items == []
    assert total == 0
    setup["tca_repo"].list_for_wallet.assert_awaited_once_with(
        setup["wallet"].id,
        setup["session"],
        record_type="SIMULATION",
        asset_id=None,
        side="BUY",
        start_at=None,
        end_at=None,
        limit=10,
        offset=5,
    )

    with pytest.raises(InvalidTradeAmountError, match="start_at cannot be after end_at"):
        await setup["service"].list_tca_records(
            user_id=setup["user_id"],
            session=setup["session"],
            start_at=now,
            end_at=now - timedelta(seconds=1),
        )

    tca_id = uuid4()
    returned = await setup["service"].get_tca_record_by_id(
        tca_id=tca_id,
        user_id=setup["user_id"],
        session=setup["session"],
    )
    assert returned is None
    setup["tca_repo"].get_by_id.assert_awaited_once_with(
        tca_id,
        setup["wallet"].id,
        setup["session"],
    )

    setup["wallet_repo"].get_wallet_by_user_id.return_value = None
    with pytest.raises(WalletNotFoundError):
        await setup["service"].get_tca_record_by_id(
            tca_id=tca_id,
            user_id=setup["user_id"],
            session=setup["session"],
        )


@pytest.mark.asyncio
async def test_simulate_and_persist_preserves_exact_validated_decimal_inputs_and_caller_tx():
    setup = _make_service_setup()
    base_slip = Decimal("2.5")
    scale_slip = Decimal("15.125")
    impact_coeff = Decimal("0.00005000")
    avail_liq = Decimal("1000.25")
    adv_qty = Decimal("10000.5")

    req = SimulationCreateRequest(
        side=TradeType.BUY,
        reference_price=Decimal("100.00"),
        requested_quantity=Decimal("5.0"),
        microstructure=MarketMicrostructureParams(
            spread_bps=Decimal("10"),
            base_slippage_bps=base_slip,
            slippage_scale_bps=scale_slip,
            impact_coefficient_bps=impact_coeff,
            available_liquidity=avail_liq,
            adv_quantity=adv_qty,
        ),
    )

    record = await setup["service"].simulate_and_persist(
        user_id=setup["user_id"],
        request=req,
        session=setup["session"],
    )

    # Exact Decimal inputs preserved without cross-class _quantize_8 re-quantization
    assert record.base_slippage_bps == base_slip
    assert record.base_slippage_bps.as_tuple() == base_slip.as_tuple()
    assert record.slippage_scale_bps == scale_slip
    assert record.slippage_scale_bps.as_tuple() == scale_slip.as_tuple()
    assert record.impact_coefficient_bps == impact_coeff
    assert record.impact_coefficient_bps.as_tuple() == impact_coeff.as_tuple()
    assert record.available_liquidity == avail_liq
    assert record.available_liquidity.as_tuple() == avail_liq.as_tuple()
    assert record.adv_quantity == adv_qty
    assert record.adv_quantity.as_tuple() == adv_qty.as_tuple()

    # Service never commits or rolls back caller-owned session transactions
    setup["session"].commit.assert_not_called()
    setup["session"].rollback.assert_not_called()
    setup["session"].begin.assert_not_called()
